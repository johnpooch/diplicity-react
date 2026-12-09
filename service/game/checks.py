from common.checks import Check
from common.constants import GameBotKind, GameStatus, PhaseStatus

from .models import Game


def game_of(instance):
    return instance if isinstance(instance, Game) else instance.game


class IsActiveGameCheck(Check):
    reason = "game_not_active"

    def check(self, instance, actor):
        return game_of(instance).status == GameStatus.ACTIVE


class IsPendingGameCheck(Check):
    reason = "game_not_pending"

    def check(self, instance, actor):
        return game_of(instance).status == GameStatus.PENDING


class IsGameManagerCheck(Check):
    reason = "not_game_manager"

    def check(self, instance, actor):
        return actor.pk is not None and game_of(instance).admin_id == actor.pk


class AllowsBotsCheck(Check):
    reason = "bots_not_allowed"

    def check(self, instance, actor):
        return game_of(instance).bot_kind != GameBotKind.NONE


class HasOpenSeatCheck(Check):
    reason = "game_full"

    def check(self, instance, actor):
        game = game_of(instance)
        return (
            game.members.players().count()
            < game.variant.nations.filter(non_playable=False).count()
        )


class IsGamePlayerCheck(Check):
    reason = "not_player"

    def check(self, instance, actor):
        return game_of(instance).members.seat_of(actor) is not None


class IsGameMemberCheck(Check):
    reason = "not_member"

    def check(self, instance, actor):
        if actor.pk is None:
            return False
        return any(
            member.user_id == actor.pk for member in game_of(instance).members.all()
        )


class IsActivePlayerCheck(Check):
    reason = "inactive_player"

    def check(self, instance, actor):
        member = game_of(instance).members.seat_of(actor)
        return member is not None and not member.eliminated


class IsRankedGameCheck(Check):
    def check(self, instance, actor):
        return game_of(instance).ranked


class IsCompletedGameCheck(Check):
    def check(self, instance, actor):
        return game_of(instance).status == GameStatus.COMPLETED


class IsNotSandboxGameCheck(Check):
    reason = "sandbox_game"

    def check(self, instance, actor):
        return not game_of(instance).sandbox


class IsPublicGameCheck(Check):
    reason = "private_game"

    def check(self, instance, actor):
        return not game_of(instance).private


class IsCurrentPhaseActiveCheck(Check):
    reason = "phase_not_active"

    def check(self, instance, actor):
        phase = game_of(instance).current_phase
        return phase is not None and phase.status == PhaseStatus.ACTIVE


class IsNotGameMemberCheck(Check):
    reason = "game_member"

    def check(self, instance, actor):
        return all(
            member.user_id != actor.pk for member in game_of(instance).members.all()
        )


class HasNoSharedGamesCheck(Check):
    reason = "variant_has_games"

    def check(self, variant, actor):
        return not variant.games.filter(sandbox=False).exists()
