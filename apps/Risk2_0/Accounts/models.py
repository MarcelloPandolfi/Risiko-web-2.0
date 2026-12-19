from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.db import OperationalError, ProgrammingError, models, transaction
from django.db.models import Count, F, Q
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from .totp import (
    DEFAULT_BACKUP_CODE_COUNT,
    generate_backup_codes,
    verify_backup_code_hash,
    verify_totp_with_counter,
)


def ensure_rank_tiers_loaded() -> None:
    """Bootstrap RankTier rows from rank_tiers.json if the table is empty."""
    try:
        if RankTier.objects.count() == 0:
            call_command('loaddata', 'rank_tiers.json', verbosity=0)
    except (OperationalError, ProgrammingError):
        return


class RankTier(models.Model):
    nome_rango = models.CharField(max_length=50, unique=True)
    ordine_grado = models.PositiveSmallIntegerField(unique=True)
    min_lp = models.PositiveIntegerField()
    max_lp = models.PositiveIntegerField(null=True, blank=True)
    badge_icon = models.CharField(max_length=120, blank=True, default='')

    class Meta:
        ordering = ['ordine_grado']
        constraints = [
            models.CheckConstraint(
                condition=Q(max_lp__isnull=True) | Q(max_lp__gte=F('min_lp')),
                name='chk_ranktier_lp_range',
            ),
        ]

    def __str__(self):
        return f'{self.ordine_grado}. {self.nome_rango}'


class UserProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='profile',
    )
    avatar_icon = models.CharField(max_length=120, default='avatar_default.png')
    rank_tier = models.ForeignKey(
        RankTier,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='profiles',
    )
    lp_points = models.IntegerField(default=0)
    wins = models.PositiveIntegerField(default=0)
    losses = models.PositiveIntegerField(default=0)
    matches_played = models.PositiveIntegerField(default=0)
    totp_enabled = models.BooleanField(default=False)
    totp_secret = models.CharField(max_length=64, blank=True, default='')
    totp_confirmed_at = models.DateTimeField(null=True, blank=True)
    backup_codes_hashes = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['-lp_points'], name='idx_userprofile_leaderboard'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(lp_points__gte=0),
                name='chk_userprofile_lp_non_negative',
            ),
        ]

    def __str__(self):
        return f'{self.user.username} ({self.lp_points} LP)'

    @property
    def win_rate(self) -> float:
        if self.matches_played == 0:
            return 0.0
        return round((self.wins / self.matches_played) * 100.0, 1)

    @property
    def remaining_backup_codes_count(self) -> int:
        return len(self.backup_codes_hashes or [])

    def enable_2fa(self, secret: str, backup_count: int = DEFAULT_BACKUP_CODE_COUNT) -> list[str]:
        """Enable TOTP 2FA with the verified secret and generate fresh backup codes."""
        plaintext_codes, hashed_codes = generate_backup_codes(count=backup_count)
        self.totp_secret = secret.strip().replace(' ', '').upper()
        self.totp_enabled = True
        self.totp_confirmed_at = timezone.now()
        self.backup_codes_hashes = hashed_codes
        self.save(
            update_fields=[
                'totp_secret',
                'totp_enabled',
                'totp_confirmed_at',
                'backup_codes_hashes',
                'updated_at',
            ]
        )
        return plaintext_codes

    def regenerate_backup_codes(self, count: int = DEFAULT_BACKUP_CODE_COUNT) -> list[str]:
        """Replace stored backup recovery codes with a newly generated set."""
        plaintext_codes, hashed_codes = generate_backup_codes(count=count)
        self.backup_codes_hashes = hashed_codes
        self.save(update_fields=['backup_codes_hashes', 'updated_at'])
        return plaintext_codes

    def disable_2fa(self) -> None:
        """Disable 2FA and clear stored TOTP secret and backup recovery codes."""
        self.totp_enabled = False
        self.totp_secret = ''
        self.totp_confirmed_at = None
        self.backup_codes_hashes = []
        self.save(
            update_fields=[
                'totp_enabled',
                'totp_secret',
                'totp_confirmed_at',
                'backup_codes_hashes',
                'updated_at',
            ]
        )

    def verify_2fa_code(self, code: str, for_time: float | int | None = None) -> tuple[bool, bool]:
        """Verify either a TOTP code or a single-use backup recovery code.

        Rejects replayed TOTP codes within the validity window via Django cache.
        Returns (is_valid, used_backup_code).
        """
        if not self.totp_enabled or not self.totp_secret:
            return False, False
        is_valid, matched_counter = verify_totp_with_counter(
            self.totp_secret, code, for_time=for_time
        )
        if is_valid and matched_counter is not None:
            replay_key = f'totp_used:{self.user_id}:{matched_counter}'
            if not cache.add(replay_key, 1, timeout=120):
                return False, False
            return True, False
        if self.consume_backup_code(code):
            return True, True
        return False, False

    def consume_backup_code(self, code: str) -> bool:
        """Consume a matching single-use backup recovery code if valid."""
        hashes = list(self.backup_codes_hashes or [])
        match_idx = verify_backup_code_hash(code, hashes)
        if match_idx is None:
            return False
        hashes.pop(match_idx)
        self.backup_codes_hashes = hashes
        self.save(update_fields=['backup_codes_hashes', 'updated_at'])
        return True

    def sync_rank_tier(self) -> RankTier | None:
        """Update rank_tier to match current lp_points if RankTier rows exist."""
        if RankTier.objects.count() == 0:
            ensure_rank_tiers_loaded()
        tier = (
            RankTier.objects.filter(min_lp__lte=self.lp_points)
            .filter(Q(max_lp__isnull=True) | Q(max_lp__gte=self.lp_points))
            .order_by('-ordine_grado')
            .first()
        )
        if tier is not None and self.rank_tier_id != tier.pk:
            self.rank_tier = tier
            self.save(update_fields=['rank_tier', 'updated_at'])
        return tier


class MatchResult(models.Model):
    class Esito(models.TextChoices):
        VITTORIA = 'VITTORIA', 'Vittoria'
        SCONFITTA = 'SCONFITTA', 'Sconfitta'

    session = models.ForeignKey(
        'GameCore.GameSession',
        on_delete=models.CASCADE,
        related_name='match_results',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='match_results',
    )
    esito = models.CharField(max_length=16, choices=Esito.choices)
    delta_lp = models.IntegerField()
    territori_finali = models.PositiveSmallIntegerField(default=0)
    durata_secondi = models.PositiveIntegerField(default=0)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-recorded_at']
        constraints = [
            models.UniqueConstraint(
                fields=['session', 'user'],
                name='uq_matchresult_session_user',
            ),
            models.CheckConstraint(
                condition=Q(esito__in=['VITTORIA', 'SCONFITTA']),
                name='chk_matchresult_esito',
            ),
        ]

    def __str__(self):
        return f'{self.user.username} - {self.esito} ({self.delta_lp:+d} LP)'


def get_or_create_profile(user) -> UserProfile:
    """Ensure a UserProfile exists for the given user, assigning default RankTier if available."""
    profile, created = UserProfile.objects.get_or_create(user=user)
    if created or profile.rank_tier_id is None:
        profile.sync_rank_tier()
    return profile


def record_match_results(orm_session) -> list[MatchResult]:
    """Persist MatchResult rows and update LP/stats/rank_tier for human players on match end."""
    with transaction.atomic():
        ensure_rank_tiers_loaded()
        if orm_session.winner_id is None:
            return []

        players = list(orm_session.players.select_related('user'))
        terr_counts = {
            row['owner_player_id']: row['c']
            for row in orm_session.territory_states.values('owner_player_id').annotate(c=Count('id'))
        }

        human_players = [gp for gp in players if not gp.is_bot and gp.user_id is not None]
        if not human_players:
            return []

        only_bots_opponents = len(human_players) == 1
        durata_secondi = max(
            0,
            int(((orm_session.ended_at or timezone.now()) - orm_session.started_at).total_seconds()),
        )

        created_results: list[MatchResult] = []
        for gp in human_players:
            if MatchResult.objects.filter(session=orm_session, user_id=gp.user_id).exists():
                continue

            profile = get_or_create_profile(gp.user)
            profile = UserProfile.objects.select_for_update().get(pk=profile.pk)

            if gp.id == orm_session.winner_id:
                esito = MatchResult.Esito.VITTORIA
                human_opponents = sum(1 for other in human_players if other.id != gp.id)
                raw_win = 25 + min(15, 3 * human_opponents)
                delta_lp = max(1, int(round(raw_win * 0.5))) if only_bots_opponents else raw_win
                profile.wins += 1
            else:
                esito = MatchResult.Esito.SCONFITTA
                delta_lp = -15
                profile.losses += 1

            profile.matches_played += 1
            profile.lp_points = max(0, profile.lp_points + delta_lp)
            profile.save(
                update_fields=['lp_points', 'wins', 'losses', 'matches_played', 'updated_at']
            )
            profile.sync_rank_tier()

            result = MatchResult.objects.create(
                session=orm_session,
                user=gp.user,
                esito=esito,
                delta_lp=delta_lp,
                territori_finali=terr_counts.get(gp.id, 0),
                durata_secondi=durata_secondi,
            )
            created_results.append(result)

        return created_results


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def _ensure_user_profile(sender, instance, created, **kwargs):
    if created:
        get_or_create_profile(instance)
