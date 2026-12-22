import json

import pytest
from django.core.management import call_command
from django.urls import reverse
from rest_framework import status

from common.constants import DeadlineMode, GameStatus, PhaseStatus
from game.models import Game
from province.models import Province
from bot.orders import option_to_selected
from integration.utils import muster, run_bot_orders, run_due_resolution_jobs
from harness.adapter import orders_to_options
from user_profile.models import UserProfile


def first_legal_options(options):
    first_by_source = {}
    for option in options:
        first_by_source.setdefault(option["source"], option)
    return list(first_by_source.values())


def _submit_first_legal_orders(client, game_id):
    options = orders_to_options(
        client.get(reverse("order-options", args=[game_id])).data["orders"]
    )
    create_url = reverse("order-create", args=[game_id])
    for option in first_legal_options(options):
        client.post(create_url, {"selected": option_to_selected(option)}, format="json")


def _create_bot_game(client, variant_id):
    response = client.post(
        reverse("game-create"),
        {
            "name": "Bot Integration Game",
            "variant_id": variant_id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        },
        format="json",
    )
    assert response.status_code == status.HTTP_201_CREATED
    game = Game.objects.get(id=response.data["id"])

    bot_user = UserProfile.objects.addable_to_game(game).first().user
    add_response = client.post(
        reverse("game-member-create", args=[game.id]),
        {"user_id": bot_user.id},
        format="json",
    )
    assert add_response.status_code == status.HTTP_201_CREATED
    muster(game.id, client)

    game.refresh_from_db()
    return game, bot_user


@pytest.fixture
def allowlisted_human(authenticated_client, primary_user, settings):
    settings.BOT_OPPONENT_ALLOWLIST = [primary_user.email.lower()]
    return authenticated_client


@pytest.mark.django_db
def test_bot_game_starts_on_creation_and_plays_phase(
    allowlisted_human, italy_vs_germany_variant
):
    human_client = allowlisted_human
    game, bot_user = _create_bot_game(human_client, italy_vs_germany_variant.id)

    assert game.status == GameStatus.ACTIVE
    first_phase = game.current_phase
    assert first_phase.status == PhaseStatus.ACTIVE

    bot_phase_state = first_phase.phase_states.get(member__user=bot_user)
    assert not bot_phase_state.orders.exists()

    _submit_first_legal_orders(human_client, game.id)
    confirm_response = human_client.put(reverse("game-confirm-phase", args=[game.id]))
    assert confirm_response.status_code == status.HTTP_200_OK

    assert run_due_resolution_jobs() >= 1
    first_phase.refresh_from_db()
    assert first_phase.status == PhaseStatus.FINALIZING

    run_bot_orders()
    bot_phase_state.refresh_from_db()
    assert bot_phase_state.orders.exists()
    assert bot_phase_state.orders_confirmed is True

    assert run_due_resolution_jobs() >= 1

    game.refresh_from_db()
    second_phase = game.current_phase
    assert second_phase.id != first_phase.id
    assert second_phase.status == PhaseStatus.ACTIVE


@pytest.mark.django_db
def test_dump_phase_writes_render_state_and_fixture_stubs(
    allowlisted_human, italy_vs_germany_variant, tmp_path
):
    human_client = allowlisted_human
    game, bot_user = _create_bot_game(human_client, italy_vs_germany_variant.id)
    phase = game.current_phase
    _submit_first_legal_orders(human_client, game.id)

    call_command("dump_phase", game=game.id, out=str(tmp_path))

    prefix = f"{game.id}_p{phase.ordinal}_{phase.season}{phase.year}"

    render = json.loads((tmp_path / f"{prefix}_render.json").read_text())
    assert render["units"]
    assert render["nationColors"]
    assert any(order["source"] for order in render["orders"])

    fixtures = list(tmp_path.glob(f"{prefix}_*.json"))
    fixtures = [path for path in fixtures if not path.name.endswith("_render.json")]
    assert fixtures
    fixture = json.loads(fixtures[0].read_text())
    assert fixture["variant"] == italy_vs_germany_variant.id
    assert fixture["nation"]
    assert fixture["order_options"]
    assert "ranked_options" not in fixture


@pytest.mark.django_db
def test_bot_gives_orders_when_variant_has_no_adjacencies(
    allowlisted_human, italy_vs_germany_variant
):
    Province.objects.filter(variant=italy_vs_germany_variant).update(adjacencies=[])
    human_client = allowlisted_human
    game, bot_user = _create_bot_game(human_client, italy_vs_germany_variant.id)

    human_client.put(reverse("game-confirm-phase", args=[game.id]))
    run_due_resolution_jobs()
    run_bot_orders()

    bot_phase_state = game.current_phase.phase_states.get(member__user=bot_user)
    assert bot_phase_state.orders.exists()


@pytest.mark.django_db
def test_bot_can_play_the_next_phase(allowlisted_human, italy_vs_germany_variant):
    human_client = allowlisted_human
    game, bot_user = _create_bot_game(human_client, italy_vs_germany_variant.id)
    first_phase = game.current_phase

    _submit_first_legal_orders(human_client, game.id)
    human_client.put(reverse("game-confirm-phase", args=[game.id]))
    run_due_resolution_jobs()
    run_bot_orders()
    run_due_resolution_jobs()

    game.refresh_from_db()
    second_phase = game.current_phase
    assert second_phase.id != first_phase.id

    human_client.put(reverse("game-confirm-phase", args=[game.id]))
    run_due_resolution_jobs()
    run_bot_orders()

    bot_phase_state = second_phase.phase_states.filter(member__user=bot_user).first()
    if bot_phase_state is not None and bot_phase_state.has_possible_orders:
        assert bot_phase_state.orders.exists()
