from common.policies import Policy
from game.checks import IsGameMemberCheck, IsNotGameMemberCheck, IsNotSandboxGameCheck
from member.checks import HasUserCheck, IsHumanMemberCheck, IsNotOwnMemberCheck
from user_profile.checks import IsModeratorCheck

from .checks import (
    HasNotReportedCheck,
    IsAssignedInGameCheck,
    IsAssigneeCheck,
    IsPendingCheck,
    IsReviewedCheck,
    IsUnassignedCheck,
)


class CanReportPolicy(Policy):
    checks = [
        IsNotSandboxGameCheck,
        IsGameMemberCheck,
        HasUserCheck,
        IsHumanMemberCheck,
        IsNotOwnMemberCheck,
        HasNotReportedCheck,
    ]


class ModeratorPolicy(Policy):
    checks = [
        IsModeratorCheck,
    ]


class CanAssignPolicy(Policy):
    checks = [
        ModeratorPolicy,
        IsPendingCheck,
        IsUnassignedCheck,
        IsNotGameMemberCheck,
    ]


class CanUnassignPolicy(Policy):
    checks = [
        ModeratorPolicy,
        IsPendingCheck,
        IsAssigneeCheck,
    ]


class CanViewReportedGamePolicy(Policy):
    checks = [
        CanUnassignPolicy,
        IsNotGameMemberCheck,
    ]


class CanDecidePolicy(Policy):
    checks = [
        ModeratorPolicy,
        IsPendingCheck,
        IsAssigneeCheck,
        IsNotGameMemberCheck,
    ]


class CanReopenPolicy(Policy):
    checks = [
        ModeratorPolicy,
        IsReviewedCheck,
        IsNotGameMemberCheck,
    ]


class MarkablePolicy(Policy):
    checks = []


class CanModerateGamePolicy(Policy):
    checks = [
        ModeratorPolicy,
        IsNotGameMemberCheck,
        IsAssignedInGameCheck,
    ]
