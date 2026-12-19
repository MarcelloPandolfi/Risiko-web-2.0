from django.contrib import admin

from .models import MatchResult, RankTier, UserProfile


@admin.register(RankTier)
class RankTierAdmin(admin.ModelAdmin):
    list_display = ('ordine_grado', 'nome_rango', 'min_lp', 'max_lp', 'badge_icon')
    ordering = ('ordine_grado',)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = (
        'user',
        'rank_tier',
        'lp_points',
        'wins',
        'losses',
        'matches_played',
        'totp_enabled',
        'updated_at',
    )
    list_filter = ('rank_tier', 'totp_enabled')
    search_fields = ('user__username', 'user__email')
    readonly_fields = ('totp_confirmed_at', 'updated_at')
    exclude = ('totp_secret', 'backup_codes_hashes')


@admin.register(MatchResult)
class MatchResultAdmin(admin.ModelAdmin):
    list_display = ('user', 'session', 'esito', 'delta_lp', 'territori_finali', 'durata_secondi', 'recorded_at')
    list_filter = ('esito',)
    search_fields = ('user__username',)
