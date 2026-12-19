from django.urls import path

from . import views

app_name = 'lobby'

urlpatterns = [
    path('', views.home, name='home'),
    path('lobby/create/', views.create_lobby, name='create'),
    path('lobby/quick-demo/', views.quick_demo_match, name='quick_demo'),
    path('lobby/join-code/', views.join_by_code, name='join_by_code'),
    path('lobby/<int:lobby_id>/', views.lobby_detail, name='detail'),
    path('lobby/<int:lobby_id>/join/', views.join_lobby, name='join'),
    path('lobby/<int:lobby_id>/leave/', views.leave_lobby, name='leave'),
    path('lobby/<int:lobby_id>/ready/', views.toggle_ready_or_color, name='ready'),
    path('lobby/<int:lobby_id>/add-bot/', views.add_bot, name='add_bot'),
    path('lobby/<int:lobby_id>/remove-bot/<int:participant_id>/', views.remove_bot, name='remove_bot'),
    path('lobby/<int:lobby_id>/start/', views.start_match, name='start'),
    path('lobby/<int:lobby_id>/close/', views.close_lobby, name='close'),
]
