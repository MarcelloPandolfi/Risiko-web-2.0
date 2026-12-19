import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q


def generate_uuid():
    return uuid.uuid7() if hasattr(uuid, 'uuid7') else uuid.uuid4()


class Continent(models.Model):
    nome = models.CharField(max_length=60, unique=True)
    bonus_armate = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ['nome']
        constraints = [
            models.CheckConstraint(
                condition=Q(bonus_armate__gt=0),
                name='chk_continent_bonus_positive',
            ),
        ]

    def __str__(self):
        return f'{self.nome} (+{self.bonus_armate})'


class Territory(models.Model):
    codice_svg = models.CharField(max_length=64, unique=True)
    nome = models.CharField(max_length=80, unique=True)
    continent = models.ForeignKey(
        Continent,
        on_delete=models.PROTECT,
        related_name='territories',
    )

    class Meta:
        ordering = ['continent', 'nome']
        verbose_name_plural = 'Territories'

    def __str__(self):
        return f'{self.nome} ({self.codice_svg})'


class TerritoryAdjacency(models.Model):
    territory_a = models.ForeignKey(
        Territory,
        on_delete=models.CASCADE,
        related_name='adjacencies_from',
    )
    territory_b = models.ForeignKey(
        Territory,
        on_delete=models.CASCADE,
        related_name='adjacencies_to',
    )

    class Meta:
        verbose_name_plural = 'Territory Adjacencies'
        constraints = [
            models.UniqueConstraint(
                fields=['territory_a', 'territory_b'],
                name='uq_territory_adjacency_pair',
            ),
            models.CheckConstraint(
                condition=~Q(territory_a=F('territory_b')),
                name='chk_territory_adjacency_not_self',
            ),
        ]

    def __str__(self):
        return f'{self.territory_a.nome} <-> {self.territory_b.nome}'


class SecretMission(models.Model):
    class TipoObiettivo(models.TextChoices):
        CONQUISTA_CONTINENTI = 'CONQUISTA_CONTINENTI', 'Conquista Continenti'
        CONQUISTA_TERRITORI = 'CONQUISTA_TERRITORI', 'Conquista Territori'
        DISTRUGGI_ARMATA = 'DISTRUGGI_ARMATA', 'Distruggi Armata'

    codice = models.CharField(max_length=40, unique=True)
    descrizione = models.TextField()
    tipo_obiettivo = models.CharField(max_length=32, choices=TipoObiettivo.choices)
    parametri_json = models.JSONField(default=dict)

    class Meta:
        ordering = ['codice']

    def __str__(self):
        return f'{self.codice}: {self.descrizione[:50]}'


class Card(models.Model):
    class TipoSimbolo(models.TextChoices):
        FANTE = 'FANTE', 'Fante'
        CAVALIERE = 'CAVALIERE', 'Cavaliere'
        CANNONE = 'CANNONE', 'Cannone'
        JOLLY = 'JOLLY', 'Jolly'

    territory = models.OneToOneField(
        Territory,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='card',
    )
    tipo_simbolo = models.CharField(max_length=16, choices=TipoSimbolo.choices)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(tipo_simbolo__in=['FANTE', 'CAVALIERE', 'CANNONE', 'JOLLY']),
                name='chk_card_tipo_simbolo',
            ),
        ]

    def __str__(self):
        t_name = self.territory.nome if self.territory else 'Jolly'
        return f'{t_name} [{self.tipo_simbolo}]'


class GameSession(models.Model):
    class Modalita(models.TextChoices):
        CONQUISTA_TUTTO = 'CONQUISTA_TUTTO', 'Conquista Tutto'
        MISSIONE_SEGRETA = 'MISSIONE_SEGRETA', 'Missione Segreta'

    class Stato(models.TextChoices):
        SETUP = 'SETUP', 'Setup'
        IN_CORSO = 'IN_CORSO', 'In corso'
        TERMINATA = 'TERMINATA', 'Terminata'

    class FaseTurno(models.TextChoices):
        RINFORZO = 'RINFORZO', 'Rinforzo'
        ATTACCO = 'ATTACCO', 'Attacco'
        SPOSTAMENTO = 'SPOSTAMENTO', 'Spostamento'

    id = models.UUIDField(primary_key=True, default=generate_uuid, editable=False)
    lobby = models.OneToOneField(
        'Lobby.Lobby',
        on_delete=models.CASCADE,
        related_name='game_session',
    )
    modalita = models.CharField(
        max_length=24,
        choices=Modalita.choices,
        default=Modalita.CONQUISTA_TUTTO,
    )
    stato = models.CharField(
        max_length=16,
        choices=Stato.choices,
        default=Stato.SETUP,
        db_index=True,
    )
    fase_turno = models.CharField(
        max_length=16,
        choices=FaseTurno.choices,
        default=FaseTurno.RINFORZO,
    )
    turno_corrente_player = models.ForeignKey(
        'GamePlayer',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='active_turn_sessions',
    )
    numero_turno = models.PositiveIntegerField(default=1)
    conquered_this_turn = models.BooleanField(default=False)
    action_log = models.JSONField(default=list, blank=True)
    winner = models.ForeignKey(
        'GamePlayer',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='won_sessions',
    )
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-started_at']
        constraints = [
            models.CheckConstraint(
                condition=Q(modalita__in=['CONQUISTA_TUTTO', 'MISSIONE_SEGRETA']),
                name='chk_gamesession_modalita',
            ),
            models.CheckConstraint(
                condition=Q(stato__in=['SETUP', 'IN_CORSO', 'TERMINATA']),
                name='chk_gamesession_stato',
            ),
            models.CheckConstraint(
                condition=Q(fase_turno__in=['RINFORZO', 'ATTACCO', 'SPOSTAMENTO']),
                name='chk_gamesession_fase_turno',
            ),
            models.CheckConstraint(
                condition=Q(numero_turno__gte=1),
                name='chk_gamesession_numero_turno',
            ),
        ]

    def __str__(self):
        return f'Session {self.id} ({self.stato} - T{self.numero_turno})'


class GamePlayer(models.Model):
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

    session = models.ForeignKey(
        GameSession,
        on_delete=models.CASCADE,
        related_name='players',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='game_players',
    )
    is_bot = models.BooleanField(default=False)
    bot_difficulty = models.CharField(
        max_length=16,
        choices=BotDifficulty.choices,
        null=True,
        blank=True,
    )
    colore_armata = models.CharField(max_length=16, choices=ColoreArmata.choices)
    armate_riserva = models.PositiveIntegerField(default=0)
    missione_segreta = models.ForeignKey(
        SecretMission,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_players',
    )
    is_eliminated = models.BooleanField(default=False)
    eliminated_by = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='eliminations',
    )
    ordine_turno = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ['session', 'ordine_turno']
        constraints = [
            models.UniqueConstraint(
                fields=['session', 'ordine_turno'],
                name='uq_gameplayer_session_ordine',
            ),
            models.UniqueConstraint(
                fields=['session', 'colore_armata'],
                name='uq_gameplayer_session_colore',
            ),
            models.UniqueConstraint(
                fields=['session', 'user'],
                condition=Q(user__isnull=False),
                name='uq_gameplayer_session_user',
            ),
            models.CheckConstraint(
                condition=Q(ordine_turno__gte=1),
                name='chk_gameplayer_ordine_positive',
            ),
        ]

    def __str__(self):
        who = f'Bot ({self.bot_difficulty})' if self.is_bot else (self.user.username if self.user else 'Unknown')
        return f'{who} [{self.colore_armata}]'


class TerritoryState(models.Model):
    session = models.ForeignKey(
        GameSession,
        on_delete=models.CASCADE,
        related_name='territory_states',
    )
    territory = models.ForeignKey(
        Territory,
        on_delete=models.PROTECT,
        related_name='session_states',
    )
    owner_player = models.ForeignKey(
        GamePlayer,
        on_delete=models.CASCADE,
        related_name='controlled_territories',
    )
    armate_presenti = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['session', 'territory'],
                name='uq_territorystate_session_territory',
            ),
            models.CheckConstraint(
                condition=Q(armate_presenti__gte=1),
                name='chk_territorystate_armate_min_1',
            ),
        ]

    def __str__(self):
        return f'{self.territory.nome}: {self.armate_presenti} ({self.owner_player.colore_armata})'


class PlayerCard(models.Model):
    game_player = models.ForeignKey(
        GamePlayer,
        on_delete=models.CASCADE,
        related_name='cards_in_hand',
    )
    card = models.ForeignKey(
        Card,
        on_delete=models.PROTECT,
        related_name='player_instances',
    )
    is_used = models.BooleanField(default=False)

    def __str__(self):
        return f'{self.game_player} - {self.card}'


class ChatMessage(models.Model):
    session = models.ForeignKey(
        GameSession,
        on_delete=models.CASCADE,
        related_name='chat_messages',
    )
    sender_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='sent_chat_messages',
    )
    testo = models.TextField()
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['timestamp']
        indexes = [
            models.Index(fields=['session', 'timestamp'], name='idx_chatmessage_session_ts'),
        ]

    def __str__(self):
        return f'[{self.timestamp:%H:%M}] {self.sender_user.username}: {self.testo[:40]}'
