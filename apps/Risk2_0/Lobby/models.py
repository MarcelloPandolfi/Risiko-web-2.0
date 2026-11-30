import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q


def generate_uuid():
    return uuid.uuid7() if hasattr(uuid, 'uuid7') else uuid.uuid4()


class Lobby(models.Model):
    class Modalita(models.TextChoices):
        CONQUISTA_TUTTO = 'CONQUISTA_TUTTO', 'Conquista Tutto'
        MISSIONE_SEGRETA = 'MISSIONE_SEGRETA', 'Missione Segreta'

    class Stato(models.TextChoices):
        IN_ATTESA = 'IN_ATTESA', 'In attesa'
        PIENA = 'PIENA', 'Piena'
        IN_CORSO = 'IN_CORSO', 'In corso'
        CHIUSA = 'CHIUSA', 'Chiusa'

    nome_stanza = models.CharField(max_length=100, db_index=True)
    codice_entrata = models.CharField(max_length=12, unique=True)
    host = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='hosted_lobbies',
    )
    max_giocatori = models.PositiveSmallIntegerField(default=4)
    num_bot = models.PositiveSmallIntegerField(default=0)
    modalita = models.CharField(
        max_length=24,
        choices=Modalita.choices,
        default=Modalita.CONQUISTA_TUTTO,
    )
    stato = models.CharField(
        max_length=16,
        choices=Stato.choices,
        default=Stato.IN_ATTESA,
        db_index=True,
    )
    session_id_univoco = models.UUIDField(
        default=generate_uuid,
        unique=True,
        editable=False,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=Q(max_giocatori__gte=2, max_giocatori__lte=6),
                name='chk_lobby_max_giocatori',
            ),
            models.CheckConstraint(
                condition=Q(num_bot__gte=0) & Q(num_bot__lt=F('max_giocatori')),
                name='chk_lobby_num_bot',
            ),
            models.CheckConstraint(
                condition=Q(modalita__in=['CONQUISTA_TUTTO', 'MISSIONE_SEGRETA']),
                name='chk_lobby_modalita',
            ),
            models.CheckConstraint(
                condition=Q(stato__in=['IN_ATTESA', 'PIENA', 'IN_CORSO', 'CHIUSA']),
                name='chk_lobby_stato',
            ),
        ]

    def __str__(self):
        return f'{self.nome_stanza} [{self.codice_entrata}] ({self.stato})'


class LobbyParticipant(models.Model):
    class BotDifficulty(models.TextChoices):
        FACILE = 'FACILE', 'Facile'
        MEDIO = 'MEDIO', 'Medio'
        DIFFICILE = 'DIFFICILE', 'Difficile'

    class ColoreArmata(models.TextChoices):
        ROSSO = 'ROSSO', 'Rosso'
        BLU = 'BLU', 'Blu'
        VERDE = 'VERDE', 'Verde'
        GIALLO = 'GIALLO', 'Giallo'
        NERO = 'NERO', 'Nero'
        VIOLA = 'VIOLA', 'Viola'

    lobby = models.ForeignKey(
        Lobby,
        on_delete=models.CASCADE,
        related_name='participants',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='lobby_participations',
    )
    is_bot = models.BooleanField(default=False)
    bot_difficulty = models.CharField(
        max_length=16,
        choices=BotDifficulty.choices,
        null=True,
        blank=True,
    )
    colore_armata = models.CharField(
        max_length=16,
        choices=ColoreArmata.choices,
        null=True,
        blank=True,
    )
    is_ready = models.BooleanField(default=False)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['joined_at']
        constraints = [
            models.UniqueConstraint(
                fields=['lobby', 'colore_armata'],
                condition=Q(colore_armata__isnull=False),
                name='uq_lobbyparticipant_lobby_colore',
            ),
            models.UniqueConstraint(
                fields=['lobby', 'user'],
                condition=Q(user__isnull=False),
                name='uq_lobbyparticipant_lobby_user',
            ),
            models.CheckConstraint(
                condition=(
                    Q(is_bot=True, user__isnull=True)
                    | Q(is_bot=False, user__isnull=False)
                ),
                name='chk_lobbyparticipant_bot_or_user',
            ),
        ]

    def __str__(self):
        label = f'Bot ({self.bot_difficulty})' if self.is_bot else self.user.username
        return f'{label} @ {self.lobby.codice_entrata}'
