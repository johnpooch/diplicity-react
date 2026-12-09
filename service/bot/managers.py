from django.db.models import Manager

from common.commands import command

from .policies import CanAddBotPolicy
from .querysets import BotQuerySet


class BotManager(Manager.from_queryset(BotQuerySet)):
    @command(requires=CanAddBotPolicy)
    def add_to_game(self, game, actor):
        bot = self.unused_in(game).order_by("?").first()
        member = game.seat(bot.user)
        game.start_if_full()
        return member
