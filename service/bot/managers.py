from django.db import transaction
from django.db.models import Manager
from procrastinate.contrib.django import app

from common.commands import command
from draw_proposal.models import DrawProposal

from .checks import IsPendingCheck, IsRunningCheck, IsUnfinishedCheck
from .constants import COORDINATE_TASK
from .listeners import LISTENERS
from .orders import option_to_selected
from .policies import (
    CanAddBotPolicy,
    CanGiveOrdersPolicy,
    CanGiveUpPolicy,
    CanRetryPolicy,
)
from .querysets import BotQuerySet, RunQuerySet
from .steps import STEPS


def defer_tick():
    app.configure_task(COORDINATE_TASK).defer()


class BotManager(Manager.from_queryset(BotQuerySet)):
    @command(requires=CanAddBotPolicy)
    def add_to_game(self, game, actor):
        bot = self.unused_in(game).order_by("?").first()
        member = game.seat(bot.user)
        game.start_if_full()
        return member


class RunManager(Manager.from_queryset(RunQuerySet)):
    def create_from_event(self, event_type, context):
        listener = LISTENERS.get(event_type)
        if listener is None:
            return []
        runs = listener.create_runs(context)
        if runs:
            transaction.on_commit(defer_tick)
        return runs

    @command(only_if=IsPendingCheck)
    def start(self, run):
        run.mark_running()
        app.configure_task(STEPS[run.step].task, lock=f"bot-run-{run.pk}").defer(
            pk=run.pk
        )
        return run

    @command(only_if=IsRunningCheck)
    def begin(self, run):
        run.mark_started()
        return run

    @command(only_if=CanGiveOrdersPolicy, locks=["phase"])
    def give_orders(self, run, orders):
        phase_state = run.phase.phase_states.get(member=run.member)
        phase_state.replace_orders([option_to_selected(order) for order in orders])
        phase_state.confirm_orders()
        run.mark_succeeded()
        transaction.on_commit(defer_tick)
        return run

    @command(only_if=CanGiveUpPolicy, locks=["phase"])
    def give_up(self, run):
        run.phase.phase_states.get(member=run.member).confirm_orders()
        transaction.on_commit(defer_tick)
        return run

    @command(only_if=IsRunningCheck, locks=["phase"])
    def vote_on_draw(self, run, accepted):
        DrawProposal.objects.vote(
            run.draw_proposal, actor=run.bot.user, accepted=accepted
        )
        run.mark_succeeded()
        return run

    @command(only_if=IsUnfinishedCheck)
    def skip(self, run):
        run.mark_skipped()
        return run

    @command(only_if=IsRunningCheck, locks=["phase"])
    def fail(self, run, error):
        run.mark_failed(error)
        self.give_up(run)
        self.retry(run)
        return run

    @command(only_if=IsRunningCheck, locks=["phase"])
    def time_out(self, run):
        run.mark_timed_out()
        self.give_up(run)
        self.retry(run)
        return run

    @command(only_if=CanRetryPolicy)
    def retry(self, run):
        return run.retry()
