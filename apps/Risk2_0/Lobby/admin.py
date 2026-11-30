from django.contrib import admin

from .models import Lobby, LobbyParticipant


@admin.register(Lobby)
class LobbyAdmin(admin.ModelAdmin):
    list_display = ('nome_stanza', 'codice_entrata', 'host', 'modalita', 'stato', 'max_giocatori', 'num_bot', 'created_at')
    list_filter = ('stato', 'modalita')
    search_fields = ('nome_stanza', 'codice_entrata', 'host__username')


@admin.register(LobbyParticipant)
class LobbyParticipantAdmin(admin.ModelAdmin):
    list_display = ('lobby', 'user', 'is_bot', 'bot_difficulty', 'colore_armata', 'is_ready', 'joined_at')
    list_filter = ('is_bot', 'is_ready', 'colore_armata')
