from django.contrib import admin

from .models import (
    Card,
    ChatMessage,
    Continent,
    GamePlayer,
    GameSession,
    PlayerCard,
    SecretMission,
    Territory,
    TerritoryAdjacency,
    TerritoryState,
)


@admin.register(Continent)
class ContinentAdmin(admin.ModelAdmin):
    list_display = ('nome', 'bonus_armate')


@admin.register(Territory)
class TerritoryAdmin(admin.ModelAdmin):
    list_display = ('nome', 'codice_svg', 'continent')
    list_filter = ('continent',)
    search_fields = ('nome', 'codice_svg')


@admin.register(TerritoryAdjacency)
class TerritoryAdjacencyAdmin(admin.ModelAdmin):
    list_display = ('territory_a', 'territory_b')
    search_fields = ('territory_a__nome', 'territory_b__nome')


@admin.register(SecretMission)
class SecretMissionAdmin(admin.ModelAdmin):
    list_display = ('codice', 'tipo_obiettivo', 'descrizione')
    list_filter = ('tipo_obiettivo',)


@admin.register(Card)
class CardAdmin(admin.ModelAdmin):
    list_display = ('id', 'territory', 'tipo_simbolo')
    list_filter = ('tipo_simbolo',)


@admin.register(GameSession)
class GameSessionAdmin(admin.ModelAdmin):
    list_display = ('id', 'lobby', 'modalita', 'stato', 'fase_turno', 'numero_turno', 'started_at', 'ended_at')
    list_filter = ('stato', 'modalita', 'fase_turno')


@admin.register(GamePlayer)
class GamePlayerAdmin(admin.ModelAdmin):
    list_display = ('session', 'ordine_turno', 'user', 'is_bot', 'colore_armata', 'armate_riserva', 'is_eliminated')
    list_filter = ('is_bot', 'colore_armata', 'is_eliminated')


@admin.register(TerritoryState)
class TerritoryStateAdmin(admin.ModelAdmin):
    list_display = ('session', 'territory', 'owner_player', 'armate_presenti')


@admin.register(PlayerCard)
class PlayerCardAdmin(admin.ModelAdmin):
    list_display = ('game_player', 'card', 'is_used')
    list_filter = ('is_used',)


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ('session', 'sender_user', 'testo', 'timestamp')
