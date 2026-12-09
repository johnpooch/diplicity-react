from django.db.models import Count, Max, Min

from common.checks import Check

MINIMUM_YEARS = 2
MINIMUM_HUMAN_SEATS = 2


class HasPlayedMinimumYearsCheck(Check):
    def check(self, game, actor):
        years = game.phases.aggregate(first=Min("year"), last=Max("year"))
        if years["first"] is None:
            return False
        return years["last"] - years["first"] >= MINIMUM_YEARS


class HasMinimumHumanSeatsCheck(Check):
    def check(self, game, actor):
        seats = (
            game.members.players()
            .humans()
            .aggregate(seats=Count("nation", distinct=True))
        )
        return seats["seats"] >= MINIMUM_HUMAN_SEATS


class IsUnratedCheck(Check):
    def check(self, game, actor):
        return not game.members.filter(rating_result__isnull=False).exists()


class IsRankedVariantCheck(Check):
    reason = "variant_not_ranked"

    def check(self, game, actor):
        return game.variant.ranked
