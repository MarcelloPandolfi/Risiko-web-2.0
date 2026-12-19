from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('', include('Lobby.urls')),
    path('accounts/', include('Accounts.urls')),
    path('game/', include('GameCore.urls')),
    path('admin/', admin.site.urls),
]
