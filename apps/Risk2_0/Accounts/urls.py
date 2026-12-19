from django.urls import path

from . import views

app_name = 'accounts'

urlpatterns = [
    path('register/', views.register_view, name='register'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('profile/', views.profile_view, name='profile'),
    path('leaderboard/', views.leaderboard_view, name='leaderboard'),
    path('2fa/verify/', views.verify_2fa_view, name='verify_2fa'),
    path('2fa/setup/', views.setup_2fa_view, name='setup_2fa'),
    path('2fa/disable/', views.disable_2fa_view, name='disable_2fa'),
    path('2fa/backup-codes/', views.backup_codes_view, name='backup_codes'),
]
