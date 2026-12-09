from django.db import models


class BotQuerySet(models.QuerySet):
    def visible_to(self, actor):
        return self

    def unused_in(self, game):
        return self.filter(kind=game.bot_kind).exclude(user__members__game=game)
