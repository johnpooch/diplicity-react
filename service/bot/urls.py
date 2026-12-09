from django.urls import path

from . import views

urlpatterns = [
    path(
        "game/<str:game_id>/bots/",
        views.GameBotCreateView.as_view(),
        name="game-bot-create",
    ),
]
