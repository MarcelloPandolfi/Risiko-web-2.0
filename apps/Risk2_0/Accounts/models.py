from django.conf import settings
from django.db import models
from django.db.models import F, Q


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
