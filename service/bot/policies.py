from common.policies import Policy
from game.checks import (
    AllowsBotsCheck,
    HasOpenSeatCheck,
    IsGameManagerCheck,
    IsPendingGameCheck,
)

from .checks import (
    HasAttemptsLeftCheck,
    HasNoAttemptsLeftCheck,
    HasUnusedBotCheck,
    IsOrdersRunCheck,
    IsPhaseFinalizingCheck,
    IsRunningCheck,
    IsUnsuccessfulCheck,
)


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


class CanGiveOrdersPolicy(Policy):
    checks = [
        IsRunningCheck,
        IsPhaseFinalizingCheck,
    ]


class CanGiveUpPolicy(Policy):
    checks = [
        IsOrdersRunCheck,
        IsUnsuccessfulCheck,
        HasNoAttemptsLeftCheck,
        IsPhaseFinalizingCheck,
    ]
