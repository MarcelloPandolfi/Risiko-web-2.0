from django.urls import path

from . import views

app_name = 'gamecore'

urlpatterns = [
    path('<uuid:session_id>/', views.match_board, name='match_board'),
    path('<uuid:session_id>/reinforce/', views.action_reinforce, name='reinforce'),
    path('<uuid:session_id>/trade-cards/', views.action_trade_cards, name='trade_cards'),
    path('<uuid:session_id>/attack/', views.action_attack, name='attack'),
    path('<uuid:session_id>/fortify/', views.action_fortify, name='fortify'),
    path('<uuid:session_id>/end-phase/', views.action_end_phase, name='end_phase'),
    path('<uuid:session_id>/run-ai/', views.action_run_ai, name='run_ai'),
    path('<uuid:session_id>/chat/', views.action_chat, name='chat'),
]
