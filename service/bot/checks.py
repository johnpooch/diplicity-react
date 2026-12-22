from django.apps import apps

from common.checks import Check

from common.constants import PhaseStatus

from .constants import RUN_MAX_ATTEMPTS, RunStatus, RunStep


class IsPendingCheck(Check):
    def check(self, run, actor):
        return run.status == RunStatus.PENDING


class IsRunningCheck(Check):
    def check(self, run, actor):
        return run.status == RunStatus.RUNNING


class IsUnfinishedCheck(Check):
    def check(self, run, actor):
        return run.status in (RunStatus.PENDING, RunStatus.RUNNING)


class IsUnsuccessfulCheck(Check):
    def check(self, run, actor):
        return run.status in (RunStatus.FAILED, RunStatus.TIMED_OUT)


class HasAttemptsLeftCheck(Check):
    def check(self, run, actor):
        return type(run).objects.attempts_of(run).count() < RUN_MAX_ATTEMPTS


class HasNoAttemptsLeftCheck(Check):
    def check(self, run, actor):
        return type(run).objects.attempts_of(run).count() >= RUN_MAX_ATTEMPTS


class IsOrdersRunCheck(Check):
    def check(self, run, actor):
        return run.step == RunStep.ORDERS


class IsPhaseFinalizingCheck(Check):
    def check(self, run, actor):
        return run.phase.status == PhaseStatus.FINALIZING


class HasUnusedBotCheck(Check):
    reason = "no_bot_available"

    def check(self, game, actor):
        return apps.get_model("bot", "Bot").objects.unused_in(game).exists()
