from common.policies import Policy
from game.checks import (
    AllowsBotsCheck,
    HasOpenSeatCheck,
    IsGameManagerCheck,
    IsPendingGameCheck,
)

from .checks import HasAttemptsLeftCheck, HasUnusedBotCheck, IsUnsuccessfulCheck


class CanAddBotPolicy(Policy):
    checks = [
        IsPendingGameCheck,
        IsGameManagerCheck,
        AllowsBotsCheck,
        HasOpenSeatCheck,
        HasUnusedBotCheck,
    ]


class CanRetryPolicy(Policy):
    checks = [
        IsUnsuccessfulCheck,
        HasAttemptsLeftCheck,
    ]
