from procrastinate.contrib.django import app

from .constants import COORDINATE_TASK
from .coordinator import Coordinator
from .models import Run
from .steps import STEPS, DrawDecisionStep, OrdersStep


@app.periodic(cron="* * * * *")
@app.task(name=COORDINATE_TASK, lock=COORDINATE_TASK)
def coordinate(timestamp=None):
    Coordinator().tick()


@app.task(name=OrdersStep.task)
def select_orders(pk):
    STEPS[OrdersStep.name].execute(Run.objects.get(pk=pk))


@app.task(name=DrawDecisionStep.task)
def decide_draw(pk):
    STEPS[DrawDecisionStep.name].execute(Run.objects.get(pk=pk))
