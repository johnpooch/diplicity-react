from django.apps import apps

from common.checks import Check

from .constants import RunStatus


class IsPendingCheck(Check):
    def check(self, run, actor):
        return run.status == RunStatus.PENDING


class IsRunningCheck(Check):
    def check(self, run, actor):
        return run.status == RunStatus.RUNNING


class IsUnfinishedCheck(Check):
    def check(self, run, actor):
        return run.status in (RunStatus.PENDING, RunStatus.RUNNING)


class HasUnusedBotCheck(Check):
    reason = "no_bot_available"

    def check(self, game, actor):
        return apps.get_model("bot", "Bot").objects.unused_in(game).exists()
