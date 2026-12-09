import random

import pytest
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from agent.api_client import ApiClient
from agent.context import fetch_context
from agent.orders import option_to_selected
from bot.constants import BotKind
from bot.core.basic import BasicBot
from bot.models import Bot
from common.constants import (
    DeadlineMode,
    GameStatus,
    MovementPhaseDuration,
    PhaseStatus,
)
from game.models import Game
from harness.adapter import data_to_context
from integration.utils import run_due_resolution_jobs
from variant.models import Variant

VARIANT_IDS = [
    "canton",
    "classical",
    "hundred",
    "italy-vs-germany",
    "vietnam-war",
    "youngstown-redux",
]

DRAW_AFTER_PHASES = 40


@pytest.fixture
def game_master_client(authenticated_client, primary_user, settings):
    settings.BOT_OPPONENT_ALLOWLIST = [primary_user.email.lower()]
    return authenticated_client


def _create_basic_bot_game(client, variant):
    response = client.post(
        reverse("game-create"),
        {
            "name": f"Basic bots on {variant.name}",
            "variant_id": variant.id,
            "private": True,
            "game_master": True,
            "deadline_mode": DeadlineMode.DURATION,
            "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
        },
        format="json",
    )
    assert response.status_code == status.HTTP_201_CREATED
    game = Game.objects.get(id=response.data["id"])

    nation_count = variant.nations.filter(non_playable=False).count()
    bots = list(Bot.objects.filter(kind=BotKind.BASIC).order_by("id")[:nation_count])
    assert len(bots) == nation_count
    for bot in bots:
        add_response = client.post(
            reverse("game-member-create", args=[game.id]),
            {"user_id": bot.user_id},
            format="json",
        )
        assert add_response.status_code == status.HTTP_201_CREATED

    game.refresh_from_db()
    assert game.status == GameStatus.ACTIVE
    return game


def _client(member):
    client = APIClient()
    client.force_authenticate(user=member.user)
    return client


def _basic_bot(game, member, rng):
    data = fetch_context(ApiClient.for_user(member.user_id), game.id)
    context = {**data_to_context(data), "member_id": member.id, "nations": []}
    return BasicBot(context, rng)


def _play_orders(game, member, rng):
    orders = _basic_bot(game, member, rng).select_orders()

    client = _client(member)
    for order in orders:
        selected = option_to_selected(order)
        response = client.post(
            reverse("order-create", args=[game.id]),
            {"selected": selected},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED, (
            selected,
            response.data,
        )

    response = client.put(reverse("game-confirm-phase", args=[game.id]))
    assert response.status_code == status.HTTP_200_OK


def _agree_draw(game, rngs):
    members = {
        member.id: member
        for member in game.members.players().filter(eliminated_at__isnull=True)
    }
    proposer = members[min(members)]
    response = _client(proposer).post(
        reverse("draw-proposal-create", args=[game.id]), format="json"
    )
    assert response.status_code == status.HTTP_201_CREATED, response.data

    for member_id in response.data["included_member_ids"]:
        if member_id == proposer.id:
            continue
        member = members[member_id]
        vote = _client(member).put(
            reverse("draw-proposal-vote", args=[game.id, response.data["id"]]),
            {"accepted": _basic_bot(game, member, rngs[member_id]).decide_draw()},
            format="json",
        )
        assert vote.status_code == status.HTTP_200_OK, vote.data


def _play_to_completion(game):
    rngs = {
        member.id: random.Random(index)
        for index, member in enumerate(game.members.players().order_by("id"))
    }
    for _ in range(DRAW_AFTER_PHASES):
        game.refresh_from_db()
        if game.status != GameStatus.ACTIVE:
            return
        phase = game.current_phase
        phase_states = (
            phase.phase_states.filter(has_possible_orders=True)
            .select_related("member__user")
            .order_by("member_id")
        )
        for phase_state in phase_states:
            _play_orders(game, phase_state.member, rngs[phase_state.member_id])

        assert run_due_resolution_jobs() == 1, phase
        game.refresh_from_db()
        assert game.current_phase.id != phase.id, phase

    game.refresh_from_db()
    if game.status == GameStatus.ACTIVE:
        _agree_draw(game, rngs)


@pytest.mark.django_db
def test_covers_every_variant():
    assert sorted(Variant.objects.values_list("id", flat=True)) == VARIANT_IDS


@pytest.mark.django_db
@pytest.mark.parametrize("variant_id", VARIANT_IDS)
def test_basic_bots_play_variant_to_completion(game_master_client, variant_id):
    game = _create_basic_bot_game(
        game_master_client, Variant.objects.get(id=variant_id)
    )

    _play_to_completion(game)

    game.refresh_from_db()
    assert game.status == GameStatus.COMPLETED
    assert game.victory.members.exists()
    assert game.current_phase.status == PhaseStatus.COMPLETED
