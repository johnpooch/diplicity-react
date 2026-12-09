from django.apps import apps

from common.checks import Check


class HasUnusedBotCheck(Check):
    reason = "no_bot_available"

    def check(self, game, actor):
        return apps.get_model("bot", "Bot").objects.unused_in(game).exists()
