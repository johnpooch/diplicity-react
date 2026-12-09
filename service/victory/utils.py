from fractions import Fraction

from django.db.models import Count


def _supply_center_counts(phase):
    return {
        row["nation"]: row["count"]
        for row in phase.supply_centers.values("nation").annotate(count=Count("id"))
    }


def check_for_solo_winner(game, phase):
    counts_by_nation = _supply_center_counts(phase)

    ratios = {}
    for member in game.members.players().not_replaced().select_related("nation"):
        target = game.variant.solo_victory_supply_centers_for(member.nation.nation_id)
        if target is None:
            continue
        count = counts_by_nation.get(member.nation_id, 0)
        if count >= target:
            ratios[member] = Fraction(count, target)

    if not ratios:
        return None

    highest_ratio = max(ratios.values())
    leaders = [member for member, ratio in ratios.items() if ratio == highest_ratio]
    if len(leaders) == 1:
        return leaders[0]

    return None


def check_for_lead_winner(game, phase, year):
    target = game.variant.supply_center_lead_for(year)
    if target is None:
        return None

    counts_by_nation = _supply_center_counts(phase)
    standings = sorted(
        (
            (counts_by_nation.get(member.nation_id, 0), member)
            for member in game.members.players().not_replaced()
        ),
        key=lambda standing: standing[0],
        reverse=True,
    )
    if not standings:
        return None

    leader_count, leader = standings[0]
    second_count = standings[1][0] if len(standings) > 1 else 0
    if leader_count - second_count >= target:
        return leader

    return None
