from django.db import models
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone

from common.constants import GameStatus
from phase.models import Phase

from .constants import RunStatus


class BotQuerySet(models.QuerySet):
    def visible_to(self, actor):
        return self

    def unused_in(self, game):
        return self.filter(kind=game.bot_kind).exclude(user__members__game=game)


class RunQuerySet(models.QuerySet):
    def visible_to(self, actor):
        return self

    def pending(self):
        return self.filter(status=RunStatus.PENDING)

    def running(self):
        return self.filter(status=RunStatus.RUNNING)

    def ready(self):
        return self.pending().filter(earliest_start_at__lte=timezone.now())

    def stale(self):
        current_phase = Phase.objects.filter(game=OuterRef("phase__game")).order_by(
            "-ordinal", "-id"
        )
        return self.pending().exclude(
            Q(phase=Subquery(current_phase.values("pk")[:1]))
            & Q(phase__game__status=GameStatus.ACTIVE)
        )

    def attempts_of(self, run):
        return self.filter(
            step=run.step,
            member=run.member_id,
            phase=run.phase_id,
            draw_proposal=run.draw_proposal_id,
        )

    def overdue(self, steps):
        now = timezone.now()
        condition = Q(pk__in=[])
        for name, step in steps.items():
            condition |= Q(step=name, started_at__lt=now - step.timeout)
            condition |= Q(
                step=name,
                started_at__isnull=True,
                updated_at__lt=now - step.queue_timeout,
            )
        return self.running().filter(condition)
