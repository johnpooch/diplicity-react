from common.policies import Policy
from game.checks import (
    AllowsBotsCheck,
    HasOpenSeatCheck,
    IsGameManagerCheck,
    IsPendingGameCheck,
)

from .checks import HasUnusedBotCheck


class CanAddBotPolicy(Policy):
    checks = [
        IsPendingGameCheck,
        IsGameManagerCheck,
        AllowsBotsCheck,
        HasOpenSeatCheck,
        HasUnusedBotCheck,
    ]
