from phase.models import Phase

from .models import Run
from .steps import STEPS


class Coordinator:
    def tick(self):
        for run in Run.objects.stale():
            Run.objects.skip(run)
        for run in Run.objects.overdue(STEPS):
            Run.objects.time_out(run)
        for run in Run.objects.ready():
            Run.objects.start(run)
        for phase in Phase.objects.filter_finalized():
            Phase.objects.arm_resolution(phase)
