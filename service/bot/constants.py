class BotKind:
    BASIC = "basic"
    AI = "ai"

    KIND_CHOICES = (
        (BASIC, "Basic"),
        (AI, "AI"),
    )


class RunStep:
    ORDERS = "orders"
    DRAW_DECISION = "draw_decision"

    STEP_CHOICES = (
        (ORDERS, "Orders"),
        (DRAW_DECISION, "Draw decision"),
    )


class RunStatus:
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    SKIPPED = "skipped"

    STATUS_CHOICES = (
        (PENDING, "Pending"),
        (RUNNING, "Running"),
        (SUCCEEDED, "Succeeded"),
        (FAILED, "Failed"),
        (TIMED_OUT, "Timed out"),
        (SKIPPED, "Skipped"),
    )


RUN_MAX_ATTEMPTS = 3

COORDINATE_TASK = "bot.coordinate"
