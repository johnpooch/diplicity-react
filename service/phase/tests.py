from adjudicator.service import resolve
import json
import pytest
from django.db import IntegrityError, DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone
from django.test.utils import override_settings
from django.core.cache import cache
from django.db import connection
from datetime import timedelta, time
from unittest.mock import patch, Mock
from rest_framework import status
from common.constants import (
    CommitmentEvent,
    PhaseStatus,
    PhaseType,
    OrderType,
    OrderResolutionStatus,
    UnitType,
    GameStatus,
    DeadlineMode,
    ProvinceType,
    PhaseFrequency,
)
from game.models import Game
from .models import Phase, PhaseState
from .serializers import PhaseRetrieveSerializer, PhaseStateSerializer
from .utils import transform_options, phase_to_canonical_game_state
from order.models import Order, OrderResolution
from supply_center.models import SupplyCenter
from unit.models import Unit
from member.models import CommitmentEntry, Member
from nation.models import Nation
from notification.models import Notification, NotificationDelivery
from province.models import Province
from user_profile.models import UserProfile
from adjudicator.serializers import deserialize_variant, deserialize_game_state
from variant.utils import variant_to_canonical_dict

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def _admin_reassigned_notifications():
    return Notification.objects.filter(event_type="game_admin_reassigned")


@pytest.mark.django_db
def test_confirm_phase_success(
    authenticated_client,
    active_game_with_phase_state,
    secondary_user,
    classical_france_nation,
):
    # Add secondary user so that phase doesn't resolve
    secondary_member = active_game_with_phase_state.members.create(
        user=secondary_user, nation=classical_france_nation
    )
    active_game_with_phase_state.current_phase.phase_states.create(
        member=secondary_member
    )

    url = reverse("game-confirm-phase", args=[active_game_with_phase_state.id])
    response = authenticated_client.put(url)
    assert response.status_code == status.HTTP_200_OK

    phase_states = active_game_with_phase_state.current_phase.phase_states.all()
    phase_state = phase_states.first()
    phase_state.refresh_from_db()
    assert phase_state.orders_confirmed


@pytest.mark.django_db
def test_confirm_phase_already_confirmed(
    authenticated_client, active_game_with_confirmed_phase_state
):
    url = reverse(
        "game-confirm-phase", args=[active_game_with_confirmed_phase_state.id]
    )
    response = authenticated_client.put(url)
    assert response.status_code == status.HTTP_200_OK

    phase_state = (
        active_game_with_confirmed_phase_state.current_phase.phase_states.first()
    )
    assert not phase_state.orders_confirmed


@pytest.mark.django_db
def test_confirm_phase_query_count(
    authenticated_client,
    active_game_with_phase_state,
    primary_user,
    django_assert_num_queries,
):
    game = active_game_with_phase_state
    member = game.members.get(user=primary_user)
    nations = list(game.variant.nations.all())
    for rank, nation in enumerate(nations):
        member.nation_preferences.create(nation=nation, rank=rank)
    url = reverse("game-confirm-phase", args=[game.id])
    with django_assert_num_queries(23):
        response = authenticated_client.put(url)
    assert response.status_code == status.HTTP_200_OK
    assert "orderable_provinces" in response.data
    assert "max_orders" in response.data
    assert response.data["member"]["nation_preference_ids"] == [
        nation.nation_id for nation in nations
    ]


@pytest.mark.django_db
def test_confirm_phase_game_not_active(
    authenticated_client, pending_game_created_by_primary_user
):
    url = reverse("game-confirm-phase", args=[pending_game_created_by_primary_user.id])
    response = authenticated_client.post(url)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_confirm_phase_user_not_member(
    authenticated_client, active_game_created_by_secondary_user
):
    url = reverse("game-confirm-phase", args=[active_game_created_by_secondary_user.id])
    response = authenticated_client.post(url)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_confirm_phase_user_eliminated(
    authenticated_client_for_secondary_user, active_game_with_eliminated_member
):
    url = reverse("game-confirm-phase", args=[active_game_with_eliminated_member.id])
    response = authenticated_client_for_secondary_user.post(url)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_confirm_phase_user_kicked(
    authenticated_client_for_secondary_user, active_game_with_kicked_member
):
    url = reverse("game-confirm-phase", args=[active_game_with_kicked_member.id])
    response = authenticated_client_for_secondary_user.post(url)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_confirm_phase_user_in_civil_disorder(
    authenticated_client, active_game_with_phase_state, primary_user
):
    active_game_with_phase_state.members.filter(user=primary_user).update(
        civil_disorder_at=timezone.now()
    )
    url = reverse("game-confirm-phase", args=[active_game_with_phase_state.id])
    response = authenticated_client.post(url)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_confirm_phase_unauthenticated(
    unauthenticated_client, active_game_with_phase_state
):
    url = reverse("game-confirm-phase", args=[active_game_with_phase_state.id])
    response = unauthenticated_client.post(url)
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.django_db
def test_list_orderable_provinces_success(
    authenticated_client, active_game_with_phase_options
):
    url = reverse("phase-state-list", args=[active_game_with_phase_options.id])
    response = authenticated_client.get(url)
    assert response.status_code == status.HTTP_200_OK
    assert len(response.data) == 1
    assert "orderable_provinces" in response.data[0]


@pytest.mark.django_db
def test_list_orderable_provinces_sandbox_game(
    authenticated_client, sandbox_game_with_phase_options
):
    url = reverse("phase-state-list", args=[sandbox_game_with_phase_options.id])
    response = authenticated_client.get(url)
    assert response.status_code == status.HTTP_200_OK
    assert len(response.data) == 7


@pytest.mark.django_db
def test_list_phase_states_sandbox_game_query_count(
    authenticated_client, sandbox_game_with_phase_options, django_assert_num_queries
):
    game = sandbox_game_with_phase_options
    nations = list(game.variant.nations.all())
    for member in game.members.all():
        for rank, nation in enumerate(nations):
            member.nation_preferences.create(nation=nation, rank=rank)
    url = reverse("phase-state-list", args=[game.id])
    with django_assert_num_queries(9):
        response = authenticated_client.get(url)
    assert response.status_code == status.HTTP_200_OK
    assert len(response.data) == 7
    assert all(
        len(phase_state["member"]["nation_preference_ids"]) == len(nations)
        for phase_state in response.data
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "phase_type,query_count", [(PhaseType.MOVEMENT, 8), (PhaseType.ADJUSTMENT, 11)]
)
def test_list_phase_states_orderable_provinces_query_count(
    authenticated_client,
    sandbox_game_with_phase_options,
    django_assert_num_queries,
    phase_type,
    query_count,
):
    game = sandbox_game_with_phase_options
    phase = game.current_phase
    nations = list(game.variant.nations.all())
    phase.type = phase_type
    phase.options = {nation.name: phase.options["England"] for nation in nations}
    phase.save()
    for phase_state in phase.phase_states.all():
        Order.objects.create(
            phase_state=phase_state,
            source=Province.objects.get(variant=game.variant, province_id="bud"),
            order_type=OrderType.HOLD,
        )
    url = reverse("phase-state-list", args=[game.id])
    with django_assert_num_queries(query_count):
        response = authenticated_client.get(url)
    assert response.status_code == status.HTTP_200_OK
    assert len(response.data) == len(nations)
    assert all(
        len(phase_state["orderable_provinces"]) > 0 for phase_state in response.data
    )


@pytest.mark.django_db
def test_list_orderable_provinces_nation_without_options(
    authenticated_client, sandbox_game_with_phase_options
):
    url = reverse("phase-state-list", args=[sandbox_game_with_phase_options.id])
    response = authenticated_client.get(url)
    assert response.status_code == status.HTTP_200_OK
    provinces_by_nation = {
        phase_state["member"]["nation"]: phase_state["orderable_provinces"]
        for phase_state in response.data
    }
    assert provinces_by_nation["Austria"] == []
    assert len(provinces_by_nation["England"]) > 0


@pytest.mark.django_db
def test_list_orderable_provinces_not_member(
    authenticated_client, active_game_created_by_secondary_user
):
    url = reverse("phase-state-list", args=[active_game_created_by_secondary_user.id])
    response = authenticated_client.get(url)
    assert response.status_code == status.HTTP_200_OK
    assert response.data == []


@pytest.mark.django_db
@pytest.mark.parametrize("game_status", [GameStatus.PENDING, GameStatus.MUSTERING])
def test_list_phase_states_unstarted_game(
    authenticated_client, pending_game_created_by_primary_user, game_status
):
    game = pending_game_created_by_primary_user
    game.status = game_status
    game.save()
    url = reverse("phase-state-list", args=[game.id])
    response = authenticated_client.get(url)
    assert response.status_code == status.HTTP_200_OK
    assert response.data == []


@pytest.mark.django_db
def test_phase_with_no_actionable_states_is_due(active_game_with_phase_state):
    phase = active_game_with_phase_state.current_phase
    phase.phase_states.update(has_possible_orders=False)

    assert Phase.objects.filter_due_phases().filter(pk=phase.pk).exists()


@pytest.mark.django_db
def test_phase_is_due_once_every_actionable_state_is_confirmed(
    active_game_with_phase_state,
):
    phase = active_game_with_phase_state.current_phase

    assert not Phase.objects.filter_due_phases().filter(pk=phase.pk).exists()

    phase.phase_states.update(orders_confirmed=True)

    assert Phase.objects.filter_due_phases().filter(pk=phase.pk).exists()


@pytest.mark.django_db
def test_phase_is_not_due_with_partial_confirmation(
    active_game_with_phase_state, secondary_user, classical_france_nation
):
    phase = active_game_with_phase_state.current_phase
    secondary_member = active_game_with_phase_state.members.create(
        user=secondary_user, nation=classical_france_nation
    )
    phase.phase_states.create(member=secondary_member, has_possible_orders=True)
    phase.phase_states.filter(member__user=secondary_user).update(orders_confirmed=True)

    assert not Phase.objects.filter_due_phases().filter(pk=phase.pk).exists()


@pytest.mark.django_db
def test_nations_with_possible_orders_various_scenarios(
    godip_options_england_london_hold, godip_options_england_france_both_hold
):
    # Phase.transformed_options is a cached_property, so each scenario uses
    # a fresh Phase instance to avoid the cache carrying old options across
    # cases.
    empty = Phase(options={})
    assert len(empty.nations_with_possible_orders) == 0

    empty_nations = Phase(options={"England": {}, "France": {}})
    assert len(empty_nations.nations_with_possible_orders) == 0

    one_nation = Phase(options=godip_options_england_london_hold)
    nations = one_nation.nations_with_possible_orders
    assert len(nations) == 1
    assert "England" in nations

    two_nations = Phase(options=godip_options_england_france_both_hold)
    nations = two_nations.nations_with_possible_orders
    assert len(nations) == 2
    assert "England" in nations
    assert "France" in nations


@pytest.mark.django_db
def test_resolve_if_due_resolves_a_phase_past_its_deadline(
    active_game_with_phase_state,
):
    phase = active_game_with_phase_state.current_phase
    phase.scheduled_resolution = timezone.now() - timedelta(hours=1)
    phase.save()

    with patch.object(Phase.objects, "_resolve_claimed") as mock_resolve:
        Phase.objects.resolve_if_due(phase.id)

    mock_resolve.assert_called_once_with(phase)


@pytest.mark.django_db
def test_resolve_if_due_resolves_a_phase_with_no_actionable_states(
    active_game_with_phase_state,
):
    phase = active_game_with_phase_state.current_phase
    phase.scheduled_resolution = timezone.now() + timedelta(hours=24)
    phase.save()
    phase.phase_states.update(has_possible_orders=False)

    with patch.object(Phase.objects, "_resolve_claimed") as mock_resolve:
        Phase.objects.resolve_if_due(phase.id)

    mock_resolve.assert_called_once_with(phase)


@pytest.mark.django_db
def test_resolve_if_due_skips_a_phase_that_is_not_due(active_game_with_phase_state):
    phase = active_game_with_phase_state.current_phase
    phase.scheduled_resolution = timezone.now() + timedelta(hours=24)
    phase.save()

    with patch.object(Phase.objects, "_resolve_claimed") as mock_resolve:
        assert Phase.objects.resolve_if_due(phase.id) is None

    mock_resolve.assert_not_called()


@pytest.mark.django_db
def test_resolve_if_due_skips_sandbox_games(db, classical_variant, primary_user):
    from game.models import Game

    game = Game.objects.create_from_template(
        classical_variant,
        name="Sandbox Game",
        sandbox=True,
        private=True,
        movement_phase_duration=None,
    )
    for nation in classical_variant.nations.all():
        game.members.create(user=primary_user, sandbox=True)
    game.start()

    phase = game.current_phase
    assert phase.scheduled_resolution is None
    assert phase.status == PhaseStatus.ACTIVE

    with patch.object(Phase.objects, "_resolve_claimed") as mock_resolve:
        assert Phase.objects.resolve_if_due(phase.id) is None

    mock_resolve.assert_not_called()


@pytest.mark.django_db
def test_a_sandbox_phase_is_never_armed(db, classical_variant, primary_user):
    from game.models import Game

    game = Game.objects.create_from_template(
        classical_variant,
        name="Sandbox Game",
        sandbox=True,
        private=True,
        movement_phase_duration=None,
    )
    for nation in classical_variant.nations.all():
        game.members.create(user=primary_user, sandbox=True)
    game.start()

    assert game.current_phase.resolution_job_id is None


@pytest.mark.django_db
def test_sandbox_game_resolve_phase_success(
    authenticated_client, db, classical_variant, primary_user
):
    from game.models import Game
    from unittest.mock import MagicMock

    game = Game.objects.create_from_template(
        classical_variant,
        name="Sandbox Game",
        sandbox=True,
        private=True,
        movement_phase_duration=None,
    )
    for nation in classical_variant.nations.all():
        game.members.create(user=primary_user, sandbox=True)
    game.start()

    mock_new_phase = MagicMock()
    mock_new_phase.id = 12345
    mock_new_phase.ordinal = 2
    mock_new_phase.season = "Fall"
    mock_new_phase.year = 1901
    mock_new_phase.name = "Fall 1901, Movement"
    mock_new_phase.type = "Movement"
    mock_new_phase.status = "active"

    url = reverse("game-resolve-phase", args=[game.id])
    with patch.object(
        Phase.objects, "resolve", return_value=mock_new_phase
    ) as mock_resolve:
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == 12345
        mock_resolve.assert_called_once()


@pytest.mark.django_db
def test_sandbox_game_resolve_phase_unauthenticated(
    unauthenticated_client, db, classical_variant, primary_user
):
    from game.models import Game

    game = Game.objects.create_from_template(
        classical_variant,
        name="Sandbox Game",
        sandbox=True,
        private=True,
        movement_phase_duration=None,
    )
    for nation in classical_variant.nations.all():
        game.members.create(user=primary_user, sandbox=True)
    game.start()

    url = reverse("game-resolve-phase", args=[game.id])
    response = unauthenticated_client.post(url)
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.django_db
def test_regular_game_cannot_use_sandbox_resolve(
    authenticated_client, active_game_with_phase_state
):
    url = reverse("game-resolve-phase", args=[active_game_with_phase_state.id])
    response = authenticated_client.post(url)
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert "only available for sandbox games" in str(response.data).lower()


@pytest.mark.django_db
def test_sandbox_game_resolve_phase_non_member(
    authenticated_client_for_secondary_user, db, classical_variant, primary_user
):
    from game.models import Game

    game = Game.objects.create_from_template(
        classical_variant,
        name="Sandbox Game",
        sandbox=True,
        private=True,
        movement_phase_duration=None,
    )
    for nation in classical_variant.nations.all():
        game.members.create(user=primary_user, sandbox=True)
    game.start()

    url = reverse("game-resolve-phase", args=[game.id])
    response = authenticated_client_for_secondary_user.post(url)
    assert response.status_code == status.HTTP_403_FORBIDDEN


class TestAdjustmentPhaseOrderLimits:

    @pytest.mark.django_db
    def test_max_allowed_orders_non_adjustment_phase(
        self, active_game_with_phase_state
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.MOVEMENT
        phase.save()

        phase_state = phase.phase_states.first()
        assert phase_state.max_allowed_adjustment_orders() == float("inf")

    @pytest.mark.django_db
    def test_max_allowed_orders_can_build_surplus(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.save()

        # Nation has 2 supply centers but only 1 unit (can build 1)
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_paris_province
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        phase_state = phase.phase_states.first()
        assert phase_state.max_allowed_adjustment_orders() == 1

    @pytest.mark.django_db
    def test_max_allowed_orders_must_disband_surplus(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.save()

        # Nation has 1 supply center but 2 units (must disband 1)
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )
        phase.units.create(
            type="Army",
            nation=classical_england_nation,
            province=classical_paris_province,
        )

        phase_state = phase.phase_states.first()
        assert phase_state.max_allowed_adjustment_orders() == 1

    @pytest.mark.django_db
    def test_max_allowed_orders_balanced(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.save()

        # Nation has 1 supply center and 1 unit (balanced)
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        phase_state = phase.phase_states.first()
        assert phase_state.max_allowed_adjustment_orders() == 0

    @pytest.mark.django_db
    def test_max_allowed_orders_no_supply_centers_no_units(
        self, active_game_with_phase_state
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.save()

        # Nation has 0 supply centers and 0 units (balanced)
        phase_state = phase.phase_states.first()
        assert phase_state.max_allowed_adjustment_orders() == 0

    @pytest.mark.django_db
    def test_orderable_provinces_movement_phase_no_limit(
        self, active_game_with_phase_state
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.MOVEMENT
        phase.options = {"England": {"lon": {}, "par": {}}}
        phase.save()

        phase_state = phase.phase_states.first()
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 2

    @pytest.mark.django_db
    def test_orderable_provinces_adjustment_under_limit(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {"England": {"lon": {}, "par": {}}}
        phase.save()

        # Nation can build 1 order (2 supply centers, 1 unit)
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_paris_province
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        phase_state = phase.phase_states.first()
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 2

    @pytest.mark.django_db
    def test_orderable_provinces_adjustment_at_limit_no_orders(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {"England": {"lon": {}, "par": {}}}
        phase.save()

        # Nation can build 1 order (2 supply centers, 1 unit)
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_paris_province
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        # Create 1 order (at limit)
        phase_state = phase.phase_states.first()
        Order.objects.create(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
        )

        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 1
        assert orderable[0].province_id == "lon"

    @pytest.mark.django_db
    def test_orderable_provinces_adjustment_at_limit_with_order(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {"England": {"lon": {}, "par": {}}}
        phase.save()

        # Nation has balanced supply centers and units (0 orders allowed)
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        phase_state = phase.phase_states.first()
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 0

    @pytest.mark.django_db
    def test_orderable_provinces_adjustment_balanced_no_orders_allowed(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {"England": {"lon": {}, "par": {}}}
        phase.save()

        # Nation has balanced supply centers and units (0 orders allowed)
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        phase_state = phase.phase_states.first()
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 0

    @pytest.mark.django_db
    def test_orderable_provinces_can_edit_existing_orders_at_limit(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {"England": {"lon": {}, "par": {}}}
        phase.save()

        # Nation can build 1 order
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_paris_province
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        phase_state = phase.phase_states.first()

        # Before creating order: can see all provinces
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 2

        # Create order for london
        Order.objects.create(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
        )

        # After creating order (at limit): can only see provinces with existing orders
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 1
        assert orderable[0].province_id == "lon"

        # Delete the order
        Order.objects.filter(phase_state=phase_state).delete()

        # After deleting: can see all provinces again
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 2

    @pytest.mark.django_db
    def test_large_surplus_multiple_builds_allowed(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
        classical_edinburgh_province,
    ):
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {"England": {"lon": {}, "par": {}, "edi": {}}}
        phase.save()

        # Nation has 3 supply centers but 0 units (can build 3)
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_paris_province
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_edinburgh_province
        )

        phase_state = phase.phase_states.first()
        assert phase_state.max_allowed_adjustment_orders() == 3

        # All provinces should be orderable initially
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 3

        # Create 2 orders
        Order.objects.create(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
        )
        Order.objects.create(
            phase_state=phase_state,
            source=classical_paris_province,
            order_type=OrderType.BUILD,
        )

        # Still under limit, should see all provinces
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 3

        # Create 3rd order (at limit)
        Order.objects.create(
            phase_state=phase_state,
            source=classical_edinburgh_province,
            order_type=OrderType.BUILD,
        )

        # At limit, should only see provinces with orders
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        orderable = phase_state.orderable_provinces
        assert len(orderable) == 3
        assert set(p.province_id for p in orderable) == {"lon", "par", "edi"}

    @pytest.mark.django_db
    def test_max_orders_in_api_response_non_adjustment(
        self,
        authenticated_client,
        active_game_with_phase_options,
    ):
        url = reverse("phase-state-list", args=[active_game_with_phase_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data[0]["max_orders"] is None

    @pytest.mark.django_db
    def test_max_orders_in_api_response_adjustment(
        self,
        authenticated_client,
        active_game_with_phase_options,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        phase = active_game_with_phase_options.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.save()
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_paris_province
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        url = reverse("phase-state-list", args=[active_game_with_phase_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data[0]["max_orders"] == 1


class TestOptionsTransformation:

    @pytest.mark.django_db
    def test_transform_simple_hold_order(self):
        raw_options = {
            "England": {
                "lon": {
                    "Next": {
                        "Hold": {
                            "Next": {"lon": {"Next": {}, "Type": "SrcProvince"}},
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {"England": {"lon": {"Hold": {}}}}

        assert result == expected

    @pytest.mark.django_db
    def test_transform_simple_move_order(self):
        raw_options = {
            "England": {
                "lon": {
                    "Next": {
                        "Move": {
                            "Next": {
                                "lon": {
                                    "Next": {
                                        "eng": {"Next": {}, "Type": "Province"},
                                        "nth": {"Next": {}, "Type": "Province"},
                                        "wal": {"Next": {}, "Type": "Province"},
                                    },
                                    "Type": "SrcProvince",
                                }
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {"England": {"lon": {"Move": {"eng": {}, "nth": {}, "wal": {}}}}}

        assert result == expected

    @pytest.mark.django_db
    def test_transform_simple_support_order(self):
        raw_options = {
            "England": {
                "lon": {
                    "Next": {
                        "Support": {
                            "Next": {
                                "lon": {
                                    "Next": {
                                        "wal": {
                                            "Next": {
                                                "yor": {"Next": {}, "Type": "Province"}
                                            },
                                            "Type": "Province",
                                        },
                                        "yor": {
                                            "Next": {
                                                "wal": {"Next": {}, "Type": "Province"}
                                            },
                                            "Type": "Province",
                                        },
                                    },
                                    "Type": "SrcProvince",
                                }
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {
            "England": {"lon": {"Support": {"wal": {"yor": {}}, "yor": {"wal": {}}}}}
        }

        assert result == expected

    @pytest.mark.django_db
    def test_transform_simple_convoy_order(self):
        raw_options = {
            "England": {
                "nth": {
                    "Next": {
                        "Convoy": {
                            "Next": {
                                "nth": {
                                    "Next": {
                                        "yor": {
                                            "Next": {
                                                "bel": {"Next": {}, "Type": "Province"},
                                                "hol": {"Next": {}, "Type": "Province"},
                                            },
                                            "Type": "Province",
                                        }
                                    },
                                    "Type": "SrcProvince",
                                }
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {"England": {"nth": {"Convoy": {"yor": {"bel": {}, "hol": {}}}}}}

        assert result == expected

    @pytest.mark.django_db
    def test_transform_convoy_product(self):
        raw_options = {
            "England": {
                "nth": {
                    "Next": {
                        "Convoy": {
                            "Type": "ConvoyProduct",
                            "Aux": ["edi", "yor"],
                            "Target": ["bel", "edi", "hol"],
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {
            "England": {
                "nth": {
                    "Convoy": {
                        "edi": {"bel": {}, "hol": {}},
                        "yor": {"bel": {}, "edi": {}, "hol": {}},
                    }
                }
            }
        }

        assert result == expected
        assert "lon" not in result["England"]["nth"]["Convoy"]
        with pytest.raises(KeyError):
            result["England"]["nth"]["Convoy"]["lon"]

    @pytest.mark.django_db
    def test_transform_army_move_to_named_coast_province(self):
        raw_options = {
            "France": {
                "mar": {
                    "Next": {
                        "Move": {
                            "Next": {
                                "mar": {
                                    "Next": {
                                        "bur": {"Next": {}, "Type": "Province"},
                                        "gas": {"Next": {}, "Type": "Province"},
                                        "spa": {"Next": {}, "Type": "Province"},
                                    },
                                    "Type": "SrcProvince",
                                }
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {"France": {"mar": {"Move": {"bur": {}, "gas": {}, "spa": {}}}}}

        assert result == expected

    @pytest.mark.django_db
    def test_transform_army_move_from_named_coast_province(self):
        raw_options = {
            "France": {
                "spa": {
                    "Next": {
                        "Hold": {
                            "Next": {"spa": {"Next": {}, "Type": "SrcProvince"}},
                            "Type": "OrderType",
                        },
                        "Move": {
                            "Next": {
                                "spa": {
                                    "Next": {
                                        "bre": {"Next": {}, "Type": "Province"},
                                        "gas": {"Next": {}, "Type": "Province"},
                                        "mar": {"Next": {}, "Type": "Province"},
                                        "por": {"Next": {}, "Type": "Province"},
                                    },
                                    "Type": "SrcProvince",
                                }
                            },
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {
            "France": {
                "spa": {
                    "Hold": {},
                    "Move": {"bre": {}, "gas": {}, "mar": {}, "por": {}},
                }
            }
        }

        assert result == expected

    @pytest.mark.django_db
    def test_transform_fleet_move_from_named_coast_province(self):
        raw_options = {
            "Russia": {
                "stp": {
                    "Next": {
                        "Hold": {
                            "Next": {"stp/sc": {"Next": {}, "Type": "SrcProvince"}},
                            "Type": "OrderType",
                        },
                        "Move": {
                            "Next": {
                                "stp/sc": {
                                    "Next": {
                                        "bot": {"Next": {}, "Type": "Province"},
                                        "fin": {"Next": {}, "Type": "Province"},
                                        "lvn": {"Next": {}, "Type": "Province"},
                                    },
                                    "Type": "SrcProvince",
                                }
                            },
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {
            "Russia": {"stp": {"Hold": {}, "Move": {"bot": {}, "fin": {}, "lvn": {}}}}
        }

        assert result == expected

    @pytest.mark.django_db
    def test_transform_fleet_move_to_named_coast_province(self):
        raw_options = {
            "France": {
                "mid": {
                    "Next": {
                        "Move": {
                            "Next": {
                                "mid": {
                                    "Next": {
                                        "bre": {"Next": {}, "Type": "Province"},
                                        "eng": {"Next": {}, "Type": "Province"},
                                        "spa/nc": {"Next": {}, "Type": "Province"},
                                        "spa/sc": {"Next": {}, "Type": "Province"},
                                    },
                                    "Type": "SrcProvince",
                                }
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {
            "France": {
                "mid": {
                    "Move": {"bre": {}, "eng": {}, "spa": {"spa/nc": {}, "spa/sc": {}}}
                }
            }
        }

        assert result == expected

    @pytest.mark.django_db
    def test_transform_fleet_move_to_single_named_coast(self):
        raw_options = {
            "Russia": {
                "bot": {
                    "Next": {
                        "Move": {
                            "Next": {
                                "bot": {
                                    "Next": {
                                        "bal": {"Next": {}, "Type": "Province"},
                                        "fin": {"Next": {}, "Type": "Province"},
                                        "stp/sc": {"Next": {}, "Type": "Province"},
                                    },
                                    "Type": "SrcProvince",
                                }
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {
            "Russia": {"bot": {"Move": {"bal": {}, "fin": {}, "stp": {"stp/sc": {}}}}}
        }

        assert result == expected

    @pytest.mark.django_db
    def test_transform_simple_build_army(self):
        raw_options = {
            "Germany": {
                "mun": {
                    "Next": {
                        "Build": {
                            "Next": {
                                "Army": {
                                    "Next": {
                                        "mun": {"Next": {}, "Type": "SrcProvince"}
                                    },
                                    "Type": "UnitType",
                                }
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {"Germany": {"mun": {"Build": {"Army": {}}}}}

        assert result == expected

    @pytest.mark.django_db
    def test_transform_coastal_build_army_and_fleet(self):
        raw_options = {
            "France": {
                "bre": {
                    "Next": {
                        "Build": {
                            "Next": {
                                "Army": {
                                    "Next": {
                                        "bre": {"Next": {}, "Type": "SrcProvince"}
                                    },
                                    "Type": "UnitType",
                                },
                                "Fleet": {
                                    "Next": {
                                        "bre": {"Next": {}, "Type": "SrcProvince"}
                                    },
                                    "Type": "UnitType",
                                },
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                }
            }
        }

        result = transform_options(raw_options)

        expected = {"France": {"bre": {"Build": {"Army": {}, "Fleet": {}}}}}

        assert result == expected

    @pytest.mark.django_db
    def test_transform_build_with_named_coasts(self):
        raw_options = {
            "Russia": {
                "stp/nc": {
                    "Next": {
                        "Build": {
                            "Next": {
                                "Army": {
                                    "Next": {
                                        "stp": {"Next": {}, "Type": "SrcProvince"}
                                    },
                                    "Type": "UnitType",
                                },
                                "Fleet": {
                                    "Next": {
                                        "stp/nc": {"Next": {}, "Type": "SrcProvince"}
                                    },
                                    "Type": "UnitType",
                                },
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                },
                "stp/sc": {
                    "Next": {
                        "Build": {
                            "Next": {
                                "Army": {
                                    "Next": {
                                        "stp": {"Next": {}, "Type": "SrcProvince"}
                                    },
                                    "Type": "UnitType",
                                },
                                "Fleet": {
                                    "Next": {
                                        "stp/sc": {"Next": {}, "Type": "SrcProvince"}
                                    },
                                    "Type": "UnitType",
                                },
                            },
                            "Type": "OrderType",
                        }
                    },
                    "Type": "Province",
                },
            }
        }

        result = transform_options(raw_options)

        expected = {
            "Russia": {
                "stp": {"Build": {"Army": {}, "Fleet": {"stp/nc": {}, "stp/sc": {}}}}
            }
        }

        assert result == expected


class TestCreateFromAdjudicationData:

    @pytest.mark.django_db
    def test_create_from_adjudication_data_basic(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        initial_phase_count = Phase.objects.count()

        new_phase = Phase.objects.create_from_adjudication_data(
            phase, mock_adjudication_data_basic
        )

        assert Phase.objects.count() == initial_phase_count + 1
        assert new_phase.season == "Spring"
        assert new_phase.year == 1901
        assert new_phase.type == "Retreat"
        assert new_phase.ordinal == phase.ordinal + 1
        assert new_phase.status == PhaseStatus.ACTIVE
        assert new_phase.game == phase.game
        assert new_phase.variant == phase.variant

        assert new_phase.units.count() == 6
        assert new_phase.supply_centers.count() == 6

        italy_units = new_phase.units.filter(nation__name="Italy")
        assert italy_units.count() == 3

        germany_units = new_phase.units.filter(nation__name="Germany")
        assert germany_units.count() == 3

        ven_unit = new_phase.units.get(province__province_id="ven")
        assert ven_unit.type == UnitType.ARMY
        assert ven_unit.nation.name == "Italy"
        assert not ven_unit.dislodged
        assert ven_unit.dislodged_from is None

    @pytest.mark.django_db
    def test_create_from_adjudication_data_with_dislodged_unit(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_with_dislodged_unit,
    ):
        phase = italy_vs_germany_phase_with_orders

        new_phase = Phase.objects.create_from_adjudication_data(
            phase, mock_adjudication_data_with_dislodged_unit
        )

        assert new_phase.units.count() == 4

        dislodged_unit = new_phase.units.get(
            province__province_id="kie", nation__name="Germany"
        )
        assert dislodged_unit.dislodged
        assert dislodged_unit.dislodged_from.province_id == "ven"

        attacker_unit = new_phase.units.get(
            province__province_id="kie", nation__name="Italy"
        )
        assert not attacker_unit.dislodged
        assert attacker_unit.dislodged_from is None

    @pytest.mark.django_db
    def test_create_from_adjudication_data_marks_previous_phase_completed(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        assert phase.status == PhaseStatus.ACTIVE

        Phase.objects.create_from_adjudication_data(phase, mock_adjudication_data_basic)

        phase.refresh_from_db()
        assert phase.status == PhaseStatus.COMPLETED

    @pytest.mark.django_db
    def test_create_from_adjudication_data_creates_phase_states(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        member_count = phase.game.members.count()

        new_phase = Phase.objects.create_from_adjudication_data(
            phase, mock_adjudication_data_basic
        )

        assert new_phase.phase_states.count() == member_count
        assert new_phase.phase_states.count() == 2

        for phase_state in new_phase.phase_states.all():
            assert phase_state.orders_confirmed is False
            assert phase_state.eliminated is False

    @pytest.mark.django_db
    def test_create_from_adjudication_data_scheduled_resolution_time(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        duration_seconds = phase.game.movement_phase_duration_seconds

        new_phase = Phase.objects.create_from_adjudication_data(
            phase, mock_adjudication_data_basic
        )

        assert new_phase.scheduled_resolution is not None

        time_diff = (new_phase.scheduled_resolution - timezone.now()).total_seconds()
        assert abs(time_diff - duration_seconds) < 2

    @pytest.mark.django_db
    def test_create_from_adjudication_data_creates_order_resolutions(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        orders_count = len(phase.all_orders)

        Phase.objects.create_from_adjudication_data(phase, mock_adjudication_data_basic)

        resolved_orders = [
            order for order in phase.all_orders if hasattr(order, "resolution")
        ]
        assert len(resolved_orders) == orders_count

    @pytest.mark.django_db
    def test_create_from_adjudication_data_creates_implicit_hold_for_failed_resolution_without_explicit_order(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_with_failed_implicit_hold,
    ):
        phase = italy_vs_germany_phase_with_orders

        Phase.objects.create_from_adjudication_data(
            phase, mock_adjudication_data_with_failed_implicit_hold
        )

        implicit_order = Order.objects.get(
            phase_state__phase=phase,
            phase_state__member__nation__name="Germany",
            source__province_id="ber",
            is_implicit=True,
        )
        assert implicit_order.order_type == OrderType.HOLD
        assert implicit_order.resolution.status == "ErrBounce"

    @pytest.mark.django_db
    def test_create_from_adjudication_data_does_not_create_implicit_hold_for_successful_resolution_without_explicit_order(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders

        Phase.objects.create_from_adjudication_data(phase, mock_adjudication_data_basic)

        assert not Order.objects.filter(
            phase_state__phase=phase,
            is_implicit=True,
        ).exists()

    @pytest.mark.django_db
    def test_create_from_adjudication_data_creates_implicit_hold_for_dislodged_unit_without_explicit_order(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_with_dislodged_implicit_hold,
    ):
        phase = italy_vs_germany_phase_with_orders

        Phase.objects.create_from_adjudication_data(
            phase, mock_adjudication_data_with_dislodged_implicit_hold
        )

        implicit_order = Order.objects.get(
            phase_state__phase=phase,
            phase_state__member__nation__name="Germany",
            source__province_id="ber",
            is_implicit=True,
        )
        assert implicit_order.order_type == OrderType.HOLD
        assert implicit_order.resolution.status == "ErrForcedDisband"

    @pytest.mark.django_db
    def test_create_from_adjudication_data_persists_contested_provinces(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        adjudication_data = {
            **mock_adjudication_data_basic,
            "contested_provinces": ["bur", "ruh"],
        }

        new_phase = Phase.objects.create_from_adjudication_data(
            phase, adjudication_data
        )

        new_phase.refresh_from_db()
        assert new_phase.contested_provinces == ["bur", "ruh"]

    @pytest.mark.django_db
    def test_create_from_adjudication_data_without_contested_provinces(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders

        new_phase = Phase.objects.create_from_adjudication_data(
            phase, mock_adjudication_data_basic
        )

        new_phase.refresh_from_db()
        assert new_phase.contested_provinces == []


class TestCreateFromAdjudicationDataPerformance:

    @pytest.mark.django_db
    def test_create_from_adjudication_data_query_count_with_small_game(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = Phase.objects.with_related_data().get(
            pk=italy_vs_germany_phase_with_orders.pk
        )

        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            Phase.objects.create_from_adjudication_data(
                phase, mock_adjudication_data_basic
            )

        query_count = len(connection.queries)

        assert query_count == 29

    @pytest.mark.django_db
    def test_create_from_adjudication_data_query_count_with_full_game(
        self,
        classical_variant,
        user_factory,
        classical_england_nation,
        classical_france_nation,
        classical_germany_nation,
        classical_italy_nation,
        classical_austria_nation,
        classical_russia_nation,
        classical_turkey_nation,
        classical_london_province,
        classical_paris_province,
    ):
        from game.models import Game
        from province.models import Province

        game = Game.objects.create(
            name="Full Classical Game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )

        nations = [
            classical_england_nation,
            classical_france_nation,
            classical_germany_nation,
            classical_italy_nation,
            classical_austria_nation,
            classical_russia_nation,
            classical_turkey_nation,
        ]

        for nation in nations:
            game.members.create(user=user_factory(), nation=nation)

        berlin = Province.objects.get(province_id="ber", variant=classical_variant)
        rome = Province.objects.get(province_id="rom", variant=classical_variant)
        vienna = Province.objects.get(province_id="vie", variant=classical_variant)
        moscow = Province.objects.get(province_id="mos", variant=classical_variant)
        constantinople = Province.objects.get(
            province_id="con", variant=classical_variant
        )

        phase = game.phases.create(
            variant=classical_variant,
            season="Spring",
            year=1901,
            type="Movement",
            status=PhaseStatus.ACTIVE,
            ordinal=1,
            scheduled_resolution=timezone.now() - timedelta(hours=1),
            options={},
        )

        supply_centers_data = [
            (classical_london_province, classical_england_nation),
            (classical_paris_province, classical_france_nation),
            (berlin, classical_germany_nation),
            (rome, classical_italy_nation),
            (vienna, classical_austria_nation),
            (moscow, classical_russia_nation),
            (constantinople, classical_turkey_nation),
        ]

        for province, nation in supply_centers_data:
            phase.supply_centers.create(province=province, nation=nation)

        units_data = [
            (classical_london_province, classical_england_nation, UnitType.FLEET),
            (classical_paris_province, classical_france_nation, UnitType.ARMY),
            (berlin, classical_germany_nation, UnitType.ARMY),
            (rome, classical_italy_nation, UnitType.FLEET),
            (vienna, classical_austria_nation, UnitType.ARMY),
            (moscow, classical_russia_nation, UnitType.ARMY),
            (constantinople, classical_turkey_nation, UnitType.FLEET),
        ]

        for province, nation, unit_type in units_data:
            phase.units.create(province=province, nation=nation, type=unit_type)

        for member in game.members.all():
            phase_state = phase.phase_states.create(
                member=member,
                has_possible_orders=True,
            )
            phase_state.orders.create(
                source=supply_centers_data[nations.index(member.nation)][0],
                order_type=OrderType.HOLD,
            )

        # Create mock adjudication data for full game
        mock_adjudication_data = {
            "season": "Spring",
            "year": 1901,
            "type": "Retreat",
            "options": {},
            "supply_centers": [
                {"province": sc[0].province_id, "nation": sc[1].name}
                for sc in supply_centers_data
            ],
            "units": [
                {
                    "province": u[0].province_id,
                    "nation": u[1].name,
                    "type": u[2],
                    "dislodged_by": None,
                }
                for u in units_data
            ],
            "resolutions": [
                {"province": sc[0].province_id, "result": "OK", "by": None}
                for sc in supply_centers_data
            ],
        }

        phase = Phase.objects.with_related_data().get(pk=phase.pk)

        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            Phase.objects.create_from_adjudication_data(phase, mock_adjudication_data)

        query_count = len(connection.queries)

        assert query_count == 29


class TestPhaseReversion:

    @pytest.mark.django_db
    def test_revert_to_phase_success(self, game_with_three_phases):
        game = game_with_three_phases
        phase1 = game.phases.get(ordinal=1)

        initial_phase_count = game.phases.count()
        assert initial_phase_count == 3

        phase1.revert_to_this_phase()

        assert game.phases.count() == 1
        assert not game.phases.filter(ordinal=2).exists()
        assert not game.phases.filter(ordinal=3).exists()

        phase1.refresh_from_db()
        assert phase1.status == PhaseStatus.ACTIVE
        assert phase1.scheduled_resolution is not None
        assert phase1.scheduled_resolution > timezone.now()

        for phase_state in phase1.phase_states.all():
            assert phase_state.orders_confirmed is False

    @pytest.mark.django_db
    def test_revert_to_phase_deletes_related_objects(self, game_with_three_phases):
        game = game_with_three_phases
        phase1 = game.phases.get(ordinal=1)
        phase2 = game.phases.get(ordinal=2)
        phase3 = game.phases.get(ordinal=3)

        phase1_units_count = phase1.units.count()
        phase1_supply_centers_count = phase1.supply_centers.count()
        phase2_units_count = phase2.units.count()
        phase3_units_count = phase3.units.count()

        assert phase1_units_count > 0
        assert phase2_units_count > 0
        assert phase3_units_count > 0

        phase1.revert_to_this_phase()

        phase1.refresh_from_db()
        assert phase1.units.count() == phase1_units_count
        assert phase1.supply_centers.count() == phase1_supply_centers_count

        assert not Phase.objects.filter(id=phase2.id).exists()
        assert not Phase.objects.filter(id=phase3.id).exists()

    @pytest.mark.django_db
    def test_revert_to_phase_multiple_later_phases(
        self,
        game_with_three_phases,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
    ):
        game = game_with_three_phases

        phase4 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1902,
            type="Movement",
            ordinal=4,
            status=PhaseStatus.ACTIVE,
        )
        phase4.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )

        assert game.phases.count() == 4

        phase2 = game.phases.get(ordinal=2)
        phase2.revert_to_this_phase()

        assert game.phases.count() == 2
        assert game.phases.filter(ordinal=1).exists()
        assert game.phases.filter(ordinal=2).exists()
        assert not game.phases.filter(ordinal=3).exists()
        assert not game.phases.filter(ordinal=4).exists()

    @pytest.mark.django_db
    def test_revert_to_last_phase_no_deletion(self, game_with_three_phases):
        game = game_with_three_phases
        phase3 = game.phases.get(ordinal=3)

        initial_phase_count = game.phases.count()
        phase3_orders_count = Order.objects.filter(phase_state__phase=phase3).count()
        assert phase3_orders_count > 0

        phase3.revert_to_this_phase()

        assert game.phases.count() == initial_phase_count

        phase3.refresh_from_db()
        assert phase3.status == PhaseStatus.ACTIVE

        assert (
            Order.objects.filter(phase_state__phase=phase3).count()
            == phase3_orders_count
        )

    @pytest.mark.django_db
    def test_revert_to_phase_recalculates_scheduled_resolution(
        self, game_with_three_phases
    ):
        game = game_with_three_phases
        phase1 = game.phases.get(ordinal=1)

        duration_seconds = game.movement_phase_duration_seconds
        before_revert = timezone.now()

        phase1.revert_to_this_phase()

        phase1.refresh_from_db()
        assert phase1.scheduled_resolution is not None

        expected_resolution = before_revert + timedelta(seconds=duration_seconds)
        time_diff = abs(
            (phase1.scheduled_resolution - expected_resolution).total_seconds()
        )
        assert time_diff < 2

    @pytest.mark.django_db
    def test_revert_to_phase_resets_phase_state_flags(self, game_with_three_phases):
        game = game_with_three_phases
        phase3 = game.phases.get(ordinal=3)

        phase_state_confirmed = phase3.phase_states.filter(
            orders_confirmed=True
        ).first()
        assert phase_state_confirmed is not None

        phase3.revert_to_this_phase()

        for phase_state in phase3.phase_states.all():
            phase_state.refresh_from_db()
            assert phase_state.orders_confirmed is False

    @pytest.mark.django_db
    def test_revert_to_phase_ended_game_raises_error(
        self,
        game_with_three_phases,
    ):
        game = game_with_three_phases
        game.status = GameStatus.COMPLETED
        game.save()

        phase1 = game.phases.get(ordinal=1)

        with pytest.raises(ValueError, match="Cannot revert phases in an ended game"):
            phase1.revert_to_this_phase()

        assert game.phases.count() == 3

    @pytest.mark.django_db
    def test_revert_to_phase_with_order_resolutions(self, game_with_three_phases):
        game = game_with_three_phases
        phase1 = game.phases.get(ordinal=1)
        phase2 = game.phases.get(ordinal=2)

        order_resolutions_phase2 = [
            order.resolution
            for order in phase2.all_orders
            if hasattr(order, "resolution")
        ]
        assert len(order_resolutions_phase2) > 0

        phase1.revert_to_this_phase()

        from order.models import OrderResolution

        for resolution in order_resolutions_phase2:
            assert not OrderResolution.objects.filter(id=resolution.id).exists()

    @pytest.mark.django_db
    def test_revert_to_completed_phase_makes_active(self, game_with_three_phases):
        game = game_with_three_phases
        phase1 = game.phases.get(ordinal=1)

        assert phase1.status == PhaseStatus.COMPLETED

        phase1.revert_to_this_phase()

        phase1.refresh_from_db()
        assert phase1.status == PhaseStatus.ACTIVE


class TestPhaseRevertView:

    @pytest.mark.django_db
    def test_sandbox_player_can_revert_to_previous_phase(
        self, authenticated_client, sandbox_game_with_three_phases
    ):
        game = sandbox_game_with_three_phases
        phase1 = game.phases.get(ordinal=1)

        response = authenticated_client.put(
            reverse("game-revert-phase", args=[game.id, phase1.id])
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == phase1.id
        assert response.data["status"] == PhaseStatus.ACTIVE

        phases_response = authenticated_client.get(
            reverse("phase-list", args=[game.id])
        )
        assert [p["id"] for p in phases_response.data] == [phase1.id]

    @pytest.mark.django_db
    def test_revert_keeps_orders_of_reverted_phase(
        self, authenticated_client, sandbox_game_with_three_phases
    ):
        game = sandbox_game_with_three_phases
        phase1 = game.phases.get(ordinal=1)

        authenticated_client.put(
            reverse("game-revert-phase", args=[game.id, phase1.id])
        )

        orders_response = authenticated_client.get(
            reverse("order-list", args=[game.id, phase1.id])
        )
        assert orders_response.status_code == status.HTTP_200_OK
        assert [
            (order["source"]["id"], order["order_type"], order["resolution"])
            for order in orders_response.data
        ] == [("ven", OrderType.HOLD, None)]

    @pytest.mark.django_db
    def test_revert_removes_implicit_orders_of_reverted_phase(
        self,
        authenticated_client,
        sandbox_game_with_three_phases,
        italy_vs_germany_rome_province,
    ):
        game = sandbox_game_with_three_phases
        phase1 = game.phases.get(ordinal=1)
        implicit_order = phase1.phase_states.get(
            member__nation__name="Italy"
        ).orders.create(
            source=italy_vs_germany_rome_province,
            order_type=OrderType.HOLD,
            is_implicit=True,
        )
        OrderResolution.objects.create(
            order=implicit_order, status=OrderResolutionStatus.BOUNCED
        )

        authenticated_client.put(
            reverse("game-revert-phase", args=[game.id, phase1.id])
        )

        orders_response = authenticated_client.get(
            reverse("order-list", args=[game.id, phase1.id])
        )
        assert [
            (order["source"]["id"], order["is_implicit"])
            for order in orders_response.data
        ] == [("ven", False)]

    @pytest.mark.django_db
    def test_revert_to_middle_phase_keeps_earlier_phases(
        self, authenticated_client, sandbox_game_with_three_phases
    ):
        game = sandbox_game_with_three_phases
        phase1 = game.phases.get(ordinal=1)
        phase2 = game.phases.get(ordinal=2)

        authenticated_client.put(
            reverse("game-revert-phase", args=[game.id, phase2.id])
        )

        phases_response = authenticated_client.get(
            reverse("phase-list", args=[game.id])
        )
        assert [(p["id"], p["status"]) for p in phases_response.data] == [
            (phase1.id, PhaseStatus.COMPLETED),
            (phase2.id, PhaseStatus.ACTIVE),
        ]

    @pytest.mark.django_db
    def test_cannot_revert_non_sandbox_game(
        self, authenticated_client, game_with_three_phases
    ):
        game = game_with_three_phases
        phase1 = game.phases.get(ordinal=1)

        response = authenticated_client.put(
            reverse("game-revert-phase", args=[game.id, phase1.id])
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert game.phases.count() == 3

    @pytest.mark.django_db
    def test_cannot_revert_completed_sandbox_game(
        self, authenticated_client, sandbox_game_with_three_phases
    ):
        game = sandbox_game_with_three_phases
        game.status = GameStatus.COMPLETED
        game.save()
        phase1 = game.phases.get(ordinal=1)

        response = authenticated_client.put(
            reverse("game-revert-phase", args=[game.id, phase1.id])
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert game.phases.count() == 3

    @pytest.mark.django_db
    def test_non_member_cannot_revert(
        self,
        authenticated_client_factory,
        tertiary_user,
        sandbox_game_with_three_phases,
    ):
        game = sandbox_game_with_three_phases
        phase1 = game.phases.get(ordinal=1)
        client = authenticated_client_factory(tertiary_user)

        response = client.put(reverse("game-revert-phase", args=[game.id, phase1.id]))

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert game.phases.count() == 3

    @pytest.mark.django_db
    def test_revert_unauthenticated(
        self, unauthenticated_client, sandbox_game_with_three_phases
    ):
        game = sandbox_game_with_three_phases
        phase1 = game.phases.get(ordinal=1)

        response = unauthenticated_client.put(
            reverse("game-revert-phase", args=[game.id, phase1.id])
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_cannot_revert_to_phase_of_another_game(
        self, authenticated_client, sandbox_game_with_three_phases, sandbox_game_factory
    ):
        game = sandbox_game_with_three_phases
        other_phase = sandbox_game_factory().phases.first()

        response = authenticated_client.put(
            reverse("game-revert-phase", args=[game.id, other_phase.id])
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert game.phases.count() == 3


class TestPhaseRetrieveView:

    @pytest.mark.django_db
    def test_retrieve_phase_success(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        phase = game.current_phase
        url = reverse("phase-retrieve", args=[game.id, phase.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == phase.id
        assert response.data["ordinal"] == phase.ordinal
        assert response.data["season"] == phase.season
        assert response.data["year"] == phase.year
        assert response.data["type"] == phase.type
        assert response.data["status"] == phase.status

    @pytest.mark.django_db
    def test_retrieve_phase_unauthenticated(
        self, unauthenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        phase = game.current_phase
        url = reverse("phase-retrieve", args=[game.id, phase.id])
        response = unauthenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == phase.id

    @pytest.mark.django_db
    def test_retrieve_phase_not_found(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        url = reverse("phase-retrieve", args=[game.id, 99999])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_retrieve_phase_of_another_game_not_found(
        self, authenticated_client, active_game_with_phase_state, game_with_three_phases
    ):
        phase = game_with_three_phases.phases.get(ordinal=1)
        url = reverse(
            "phase-retrieve", args=[active_game_with_phase_state.id, phase.id]
        )
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_active_phase_response_is_not_cached(
        self, authenticated_client, game_with_three_phases
    ):
        game = game_with_three_phases
        phase = game.phases.get(ordinal=3)
        response = authenticated_client.get(
            reverse("phase-retrieve", args=[game.id, phase.id])
        )
        assert response.status_code == status.HTTP_200_OK
        assert "ETag" not in response
        assert "Cache-Control" not in response

    @pytest.mark.django_db
    def test_completed_phase_response_has_cache_headers(
        self, authenticated_client, game_with_three_phases
    ):
        game = game_with_three_phases
        phase = game.phases.get(ordinal=1)
        response = authenticated_client.get(
            reverse("phase-retrieve", args=[game.id, phase.id])
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == phase.id
        assert response["ETag"]
        assert response["Cache-Control"] == "private, max-age=604800"

    @pytest.mark.django_db
    @pytest.mark.parametrize("weaken", [False, True])
    def test_completed_phase_matching_etag_returns_304(
        self, authenticated_client, game_with_three_phases, weaken
    ):
        game = game_with_three_phases
        phase = game.phases.get(ordinal=1)
        url = reverse("phase-retrieve", args=[game.id, phase.id])
        etag = authenticated_client.get(url)["ETag"]

        response = authenticated_client.get(
            url, HTTP_IF_NONE_MATCH=f"W/{etag}" if weaken else etag
        )

        assert response.status_code == status.HTTP_304_NOT_MODIFIED
        assert response.content == b""
        assert response["ETag"] == etag
        assert response["Cache-Control"] == "private, max-age=604800"

    @pytest.mark.django_db
    def test_completed_phase_etag_differs_per_phase(
        self, authenticated_client, game_with_three_phases
    ):
        game = game_with_three_phases
        first, second = game.phases.filter(ordinal__in=[1, 2]).order_by("ordinal")
        first_etag = authenticated_client.get(
            reverse("phase-retrieve", args=[game.id, first.id])
        )["ETag"]

        response = authenticated_client.get(
            reverse("phase-retrieve", args=[game.id, second.id]),
            HTTP_IF_NONE_MATCH=first_etag,
        )

        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"] != first_etag

    @pytest.mark.django_db
    def test_sandbox_completed_phase_response_is_not_cached(
        self, authenticated_client, sandbox_game_with_three_phases
    ):
        game = sandbox_game_with_three_phases
        phase = game.phases.get(ordinal=1)
        response = authenticated_client.get(
            reverse("phase-retrieve", args=[game.id, phase.id])
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data["status"] == PhaseStatus.COMPLETED
        assert "ETag" not in response
        assert "Cache-Control" not in response

    @pytest.mark.django_db
    def test_retrieve_phase_response_structure(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        phase = game.current_phase
        url = reverse("phase-retrieve", args=[game.id, phase.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        required_fields = [
            "id",
            "ordinal",
            "season",
            "year",
            "name",
            "type",
            "remaining_time",
            "scheduled_resolution",
            "status",
            "units",
            "supply_centers",
        ]
        for field in required_fields:
            assert field in response.data

        assert isinstance(response.data["units"], list)
        assert isinstance(response.data["supply_centers"], list)

    @pytest.mark.django_db
    def test_retrieve_phase_with_units_and_supply_centers(
        self,
        authenticated_client,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
    ):
        game = active_game_with_phase_state
        phase = game.current_phase

        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )

        url = reverse("phase-retrieve", args=[game.id, phase.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        assert len(response.data["units"]) > 0
        assert len(response.data["supply_centers"]) > 0

        unit = response.data["units"][0]
        assert "type" in unit
        assert "nation" in unit
        assert "province" in unit

        supply_center = response.data["supply_centers"][0]
        assert "nation" in supply_center
        assert "province" in supply_center


class TestPhaseListView:

    @pytest.mark.django_db
    def test_list_phases_success(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state

        for i in range(3):
            game.phases.create(
                game=game,
                variant=game.variant,
                season="Fall",
                year=1901 + i,
                type="Movement",
                status=PhaseStatus.COMPLETED,
                ordinal=2 + i,
            )

        url = reverse("phase-list", args=[game.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 4
        assert response.data[0]["ordinal"] == 1

    @pytest.mark.django_db
    def test_list_phases_ordered_by_ordinal(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state

        for i in range(3):
            game.phases.create(
                game=game,
                variant=game.variant,
                season="Fall",
                year=1901 + i,
                type="Movement",
                status=PhaseStatus.COMPLETED,
                ordinal=2 + i,
            )

        url = reverse("phase-list", args=[game.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        ordinals = [phase["ordinal"] for phase in response.data]
        assert ordinals == sorted(ordinals)

    @pytest.mark.django_db
    def test_list_phases_excludes_units_and_supply_centers(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state

        url = reverse("phase-list", args=[game.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "units" not in response.data[0]
        assert "supply_centers" not in response.data[0]

    @pytest.mark.django_db
    def test_list_phases_unauthenticated(
        self, unauthenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state

        url = reverse("phase-list", args=[game.id])
        response = unauthenticated_client.get(url)

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_list_phases_not_member(
        self, authenticated_client, active_game_created_by_secondary_user
    ):
        url = reverse("phase-list", args=[active_game_created_by_secondary_user.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 1

    @pytest.mark.django_db
    @pytest.mark.parametrize("game_status", [GameStatus.PENDING, GameStatus.MUSTERING])
    def test_list_phases_unstarted_game(
        self, authenticated_client, pending_game_created_by_primary_user, game_status
    ):
        game = pending_game_created_by_primary_user
        game.status = game_status
        game.save()

        url = reverse("phase-list", args=[game.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 1
        assert response.data[0]["id"] == game.current_phase.id


class TestPhaseListViewPerformance:

    @pytest.mark.django_db
    def test_list_phases_query_count(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state

        for i in range(10):
            game.phases.create(
                game=game,
                variant=game.variant,
                season="Fall",
                year=1901 + i,
                type="Movement",
                status=PhaseStatus.COMPLETED,
                ordinal=2 + i,
            )

        url = reverse("phase-list", args=[game.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)
        assert query_count == 2


class TestPhaseRetrieveViewQueryPerformance:

    @pytest.mark.django_db
    def test_retrieve_phase_query_count(
        self,
        authenticated_client,
        active_game_with_phase_state,
        classical_england_nation,
        classical_france_nation,
        classical_london_province,
        classical_paris_province,
        classical_edinburgh_province,
    ):
        game = active_game_with_phase_state
        phase = game.current_phase

        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )
        phase.units.create(
            type="Army",
            nation=classical_france_nation,
            province=classical_paris_province,
        )
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_edinburgh_province,
        )

        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.supply_centers.create(
            nation=classical_france_nation, province=classical_paris_province
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_edinburgh_province
        )

        url = reverse("phase-retrieve", args=[game.id, phase.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)

        assert query_count == 16

    @pytest.mark.django_db
    def test_retrieve_phase_warm_cache_query_count(
        self,
        authenticated_client,
        active_game_with_phase_state,
        django_assert_num_queries,
    ):
        game = active_game_with_phase_state
        phase = game.current_phase
        url = reverse("phase-retrieve", args=[game.id, phase.id])

        with override_settings(CACHES=LOCMEM_CACHE):
            cache.clear()
            try:
                Province.objects.cached_for_variant(phase.variant)
                with django_assert_num_queries(15):
                    response = authenticated_client.get(url)
            finally:
                cache.clear()

        assert response.status_code == status.HTTP_200_OK

    @pytest.mark.django_db
    def test_retrieve_serializer_uses_prefetched_relations(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_spain_province,
        classical_spain_nc_province,
        classical_stp_nc_province,
        classical_london_province,
        django_assert_num_queries,
    ):
        phase = active_game_with_phase_state.current_phase
        for province, dislodged_from in [
            (classical_spain_nc_province, classical_stp_nc_province),
            (classical_london_province, classical_spain_province),
        ]:
            phase.units.create(
                type=UnitType.FLEET,
                nation=classical_england_nation,
                province=province,
                dislodged=True,
                dislodged_from=dislodged_from,
            )
            phase.supply_centers.create(
                nation=classical_england_nation, province=province.parent or province
            )
        phase = Phase.objects.with_retrieve_data().get(pk=phase.pk)
        phase.variant_provinces = Province.objects.cached_for_variant(phase.variant)

        with django_assert_num_queries(2):
            data = PhaseRetrieveSerializer(phase).data

        dislodged_units = [unit for unit in data["units"] if unit["dislodged"]]
        assert dislodged_units[0]["province"]["parent_id"] == "spa"
        assert dislodged_units[0]["dislodged_from"]["parent_id"] == "stp"
        assert set(dislodged_units[1]["dislodged_from"]["named_coast_ids"]) == {
            "spa/nc",
            "spa/sc",
        }
        assert len(data["supply_centers"]) == 3


class TestPhaseRetrieveProvinceNations:

    @pytest.mark.django_db
    @pytest.mark.parametrize("through_view", [False, True])
    def test_province_owned_by_surrounding_nation(
        self,
        authenticated_client,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_edinburgh_province,
        classical_liverpool_province,
        through_view,
    ):
        game = active_game_with_phase_state
        phase = game.current_phase
        for province in [
            classical_london_province,
            classical_edinburgh_province,
            classical_liverpool_province,
        ]:
            phase.supply_centers.create(
                nation=classical_england_nation, province=province
            )

        if through_view:
            response = authenticated_client.get(
                reverse("phase-retrieve", args=[game.id, phase.id])
            )
            assert response.status_code == status.HTTP_200_OK
            data = response.data
        else:
            data = PhaseRetrieveSerializer(phase).data

        assert data["province_nations"]["yor"] == "England"
        assert data["province_nations"]["wal"] == "England"


class TestResolveTransactionSafety:

    @pytest.mark.django_db
    def test_resolve_rollback_on_database_error(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        initial_phase_count = Phase.objects.count()
        initial_phase_status = phase.status

        with patch("phase.models.resolve") as mock_resolve:
            mock_resolve.return_value = mock_adjudication_data_basic

            original_save = phase.save

            def fail_on_save(*args, **kwargs):
                raise IntegrityError("Simulated database integrity error")

            with patch.object(phase, "save", side_effect=fail_on_save):
                with pytest.raises(
                    IntegrityError, match="Simulated database integrity error"
                ):
                    Phase.objects.resolve(phase)

        assert Phase.objects.count() == initial_phase_count
        phase.refresh_from_db()
        assert phase.status == initial_phase_status
        assert phase.status == PhaseStatus.ACTIVE

        from order.models import OrderResolution

        resolution_count = OrderResolution.objects.filter(
            order__phase_state__phase=phase
        ).count()
        assert resolution_count == 0

    @pytest.mark.django_db
    def test_resolve_rollback_after_phase_created(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        game = phase.game
        initial_phase_count = Phase.objects.count()
        initial_active_phases = Phase.objects.filter(status=PhaseStatus.ACTIVE).count()

        with patch("phase.models.resolve") as mock_resolve:
            mock_resolve.return_value = mock_adjudication_data_basic

            original_create_from_adj = Phase.objects.create_from_adjudication_data

            def create_then_fail(*args, **kwargs):
                result = original_create_from_adj(*args, **kwargs)
                raise DatabaseError("Simulated database error after creation")

            with patch.object(
                Phase.objects,
                "create_from_adjudication_data",
                side_effect=create_then_fail,
            ):
                with pytest.raises(
                    DatabaseError, match="Simulated database error after creation"
                ):
                    Phase.objects.resolve(phase)

        assert Phase.objects.count() == initial_phase_count

        active_phases = Phase.objects.filter(status=PhaseStatus.ACTIVE).count()
        assert active_phases == initial_active_phases

        phase.refresh_from_db()
        assert phase.status == PhaseStatus.ACTIVE

    @pytest.mark.django_db
    def test_resolve_rollback_during_supply_center_creation(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):

        phase = italy_vs_germany_phase_with_orders
        initial_phase_count = Phase.objects.count()
        initial_sc_count = SupplyCenter.objects.count()

        with patch("phase.models.resolve") as mock_resolve:
            mock_resolve.return_value = mock_adjudication_data_basic

            original_create_from_adj = Phase.objects.create_from_adjudication_data

            def failing_create(*args, **kwargs):
                phase_obj = args[0]
                adj_data = args[1]

                new_phase = Phase.objects.create(
                    game=phase_obj.game,
                    variant=phase_obj.variant,
                    ordinal=phase_obj.ordinal + 1,
                    season=adj_data["season"],
                    year=adj_data["year"],
                    type=adj_data["type"],
                    options=adj_data["options"],
                    status=PhaseStatus.ACTIVE,
                    scheduled_resolution=None,
                )

                raise Exception("Simulated failure during supply center creation")

            with patch.object(
                Phase.objects,
                "create_from_adjudication_data",
                side_effect=failing_create,
            ):
                with pytest.raises(
                    Exception, match="Simulated failure during supply center creation"
                ):
                    Phase.objects.resolve(phase)

        assert Phase.objects.count() == initial_phase_count
        assert SupplyCenter.objects.count() == initial_sc_count

        phase.refresh_from_db()
        assert phase.status == PhaseStatus.ACTIVE

    @pytest.mark.django_db
    def test_resolve_rollback_during_unit_creation(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):

        phase = italy_vs_germany_phase_with_orders
        initial_phase_count = Phase.objects.count()
        initial_unit_count = Unit.objects.count()

        with patch("phase.models.resolve") as mock_resolve:
            mock_resolve.return_value = mock_adjudication_data_basic

            original_method = Phase.objects.create_from_adjudication_data

            call_count = [0]

            def failing_on_units(*args, **kwargs):
                call_count[0] += 1
                if call_count[0] == 1:
                    original_method(*args, **kwargs)
                    raise Exception("Simulated failure after phase creation")
                return original_method(*args, **kwargs)

            with patch.object(
                Phase.objects,
                "create_from_adjudication_data",
                side_effect=failing_on_units,
            ):
                with pytest.raises(
                    Exception, match="Simulated failure after phase creation"
                ):
                    Phase.objects.resolve(phase)

        assert Phase.objects.count() == initial_phase_count
        assert Unit.objects.count() == initial_unit_count

        phase.refresh_from_db()
        assert phase.status == PhaseStatus.ACTIVE

    @pytest.mark.django_db
    def test_resolve_no_partial_data_on_failure(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders

        initial_counts = {
            "phases": Phase.objects.count(),
            "order_resolutions": OrderResolution.objects.count(),
            "supply_centers": SupplyCenter.objects.count(),
            "units": Unit.objects.count(),
            "phase_states": PhaseState.objects.count(),
        }

        with patch("phase.models.resolve") as mock_resolve:
            mock_resolve.return_value = mock_adjudication_data_basic

            original_method = Phase.objects.create_from_adjudication_data

            def fail_mid_process(*args, **kwargs):
                original_method(*args, **kwargs)
                raise Exception("Simulated mid-process failure")

            with patch.object(
                Phase.objects,
                "create_from_adjudication_data",
                side_effect=fail_mid_process,
            ):
                with pytest.raises(Exception, match="Simulated mid-process failure"):
                    Phase.objects.resolve(phase)

        assert Phase.objects.count() == initial_counts["phases"]
        assert OrderResolution.objects.count() == initial_counts["order_resolutions"]
        assert SupplyCenter.objects.count() == initial_counts["supply_centers"]
        assert Unit.objects.count() == initial_counts["units"]
        assert PhaseState.objects.count() == initial_counts["phase_states"]

    @pytest.mark.django_db
    def test_resolve_commits_all_data_on_success(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        orders_count = len(phase.all_orders)
        member_count = phase.game.members.count()

        initial_counts = {
            "phases": Phase.objects.count(),
            "order_resolutions": OrderResolution.objects.count(),
            "supply_centers": SupplyCenter.objects.count(),
            "units": Unit.objects.count(),
            "phase_states": PhaseState.objects.count(),
        }

        with patch("phase.models.resolve") as mock_resolve:
            mock_resolve.return_value = mock_adjudication_data_basic

            Phase.objects.resolve(phase)

        assert Phase.objects.count() == initial_counts["phases"] + 1

        assert (
            OrderResolution.objects.count()
            == initial_counts["order_resolutions"] + orders_count
        )

        new_phase = phase.game.phases.last()
        assert new_phase.ordinal == phase.ordinal + 1

        expected_sc_count = len(mock_adjudication_data_basic["supply_centers"])
        assert SupplyCenter.objects.filter(phase=new_phase).count() == expected_sc_count

        expected_unit_count = len(mock_adjudication_data_basic["units"])
        assert Unit.objects.filter(phase=new_phase).count() == expected_unit_count

        assert PhaseState.objects.filter(phase=new_phase).count() == member_count

        phase.refresh_from_db()
        assert phase.status == PhaseStatus.COMPLETED

    @pytest.mark.django_db
    def test_resolve_can_retry_after_rollback(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        initial_phase_count = Phase.objects.count()

        with patch("phase.models.resolve") as mock_resolve:
            mock_resolve.return_value = mock_adjudication_data_basic

            original_method = Phase.objects.create_from_adjudication_data
            call_count = [0]

            def fail_first_time(*args, **kwargs):
                call_count[0] += 1
                if call_count[0] == 1:
                    raise Exception("Simulated first attempt failure")
                return original_method(*args, **kwargs)

            with patch.object(
                Phase.objects,
                "create_from_adjudication_data",
                side_effect=fail_first_time,
            ):
                with pytest.raises(Exception, match="Simulated first attempt failure"):
                    Phase.objects.resolve(phase)

                assert Phase.objects.count() == initial_phase_count
                phase.refresh_from_db()
                assert phase.status == PhaseStatus.ACTIVE

                Phase.objects.resolve(phase)

        assert Phase.objects.count() == initial_phase_count + 1
        new_phase = phase.game.phases.last()
        assert new_phase is not None
        assert new_phase.status == PhaseStatus.ACTIVE

        phase.refresh_from_db()
        assert phase.status == PhaseStatus.COMPLETED

    @pytest.mark.django_db
    def test_resolve_prevents_duplicate_active_phases(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        game = phase.game

        assert Phase.objects.filter(game=game, status=PhaseStatus.ACTIVE).count() == 1

        with patch("phase.models.resolve") as mock_resolve:
            mock_resolve.return_value = mock_adjudication_data_basic

            original_method = Phase.objects.create_from_adjudication_data

            def fail_before_marking_complete(*args, **kwargs):
                result = original_method(*args, **kwargs)
                raise Exception(
                    "Simulated failure before marking previous phase complete"
                )

            with patch.object(
                Phase.objects,
                "create_from_adjudication_data",
                side_effect=fail_before_marking_complete,
            ):
                with pytest.raises(
                    Exception,
                    match="Simulated failure before marking previous phase complete",
                ):
                    Phase.objects.resolve(phase)

        active_phases = Phase.objects.filter(game=game, status=PhaseStatus.ACTIVE)
        assert active_phases.count() == 1
        assert active_phases.first().id == phase.id


class TestUniqueLivePhaseOrdinal:

    def _duplicate(self, phase, status):
        return Phase.objects.create(
            game=phase.game,
            variant=phase.variant,
            season=phase.season,
            year=phase.year,
            type=phase.type,
            ordinal=phase.ordinal,
            status=status,
        )

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "status", [PhaseStatus.ACTIVE, PhaseStatus.PROCESSING, PhaseStatus.PENDING]
    )
    def test_second_live_phase_at_same_ordinal_is_rejected(
        self, italy_vs_germany_phase_with_orders, status
    ):
        phase = italy_vs_germany_phase_with_orders

        with pytest.raises(IntegrityError):
            with transaction.atomic():
                self._duplicate(phase, status)

    @pytest.mark.django_db
    def test_completed_phase_at_same_ordinal_is_allowed(
        self, italy_vs_germany_phase_with_orders
    ):
        phase = italy_vs_germany_phase_with_orders

        duplicate = self._duplicate(phase, PhaseStatus.COMPLETED)

        assert Phase.objects.filter(game=phase.game, ordinal=phase.ordinal).count() == 2
        assert phase.game.current_phase.id == max(phase.id, duplicate.id)


class TestGameEndingFinalisesPhases:

    def _stale_active_phase(self, game, ordinal):
        return Phase.objects.create(
            game=game,
            variant=game.variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=ordinal,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=timezone.now() + timedelta(days=1),
        )

    @pytest.mark.django_db
    def test_victory_completes_every_phase(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        game = phase.game
        stale_phase = self._stale_active_phase(game, ordinal=phase.ordinal + 2)

        with patch("phase.models.resolve", return_value=mock_adjudication_data_basic):
            with patch(
                "phase.models.Victory.objects.try_create_victory", return_value=Mock()
            ):
                Phase.objects.resolve(phase)

        game.refresh_from_db()
        assert game.status == GameStatus.COMPLETED
        assert not game.phases.exclude(status=PhaseStatus.COMPLETED).exists()

        stale_phase.refresh_from_db()
        assert stale_phase.status == PhaseStatus.COMPLETED
        assert stale_phase.scheduled_resolution is None

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "adjustment_year,expected_status",
        [
            pytest.param(1901, GameStatus.COMPLETED, id="adjustment_passed"),
            pytest.param(None, GameStatus.ACTIVE, id="no_adjustment"),
        ],
    )
    def test_supply_center_lead_checked_at_adjustment_year(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
        adjustment_year,
        expected_status,
    ):
        phase = italy_vs_germany_phase_with_orders
        game = phase.game
        game.variant.victory_conditions = [
            {"type": "supply-center-lead", "schedule": [{"in": 1901, "lead": 1}]}
        ]
        game.variant.save()
        data = {
            **mock_adjudication_data_basic,
            "adjustment_year": adjustment_year,
            "supply_centers": [
                sc
                for sc in mock_adjudication_data_basic["supply_centers"]
                if sc["province"] != "mun"
            ],
        }

        with patch("phase.models.resolve", return_value=data):
            Phase.objects.resolve(phase)

        game.refresh_from_db()
        assert game.status == expected_status

    @pytest.mark.django_db
    def test_abandonment_completes_every_phase(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
    ):
        phase = italy_vs_germany_phase_with_orders
        game = phase.game
        stale_phase = self._stale_active_phase(game, ordinal=phase.ordinal + 2)

        for member in game.members.all():
            member.civil_disorder_at = timezone.now()
            member.save()

        with patch("phase.models.resolve", return_value=mock_adjudication_data_basic):
            with patch(
                "phase.models.Victory.objects.try_create_victory", return_value=None
            ):
                Phase.objects.resolve(phase)

        game.refresh_from_db()
        assert game.status == GameStatus.ABANDONED
        assert not game.phases.exclude(status=PhaseStatus.COMPLETED).exists()

        stale_phase.refresh_from_db()
        assert stale_phase.status == PhaseStatus.COMPLETED
        assert stale_phase.scheduled_resolution is None

    @pytest.mark.django_db
    def test_abandonment_ends_game_without_adjudicating(
        self,
        italy_vs_germany_phase_with_orders,
    ):
        phase = italy_vs_germany_phase_with_orders
        game = phase.game

        for member in game.members.all():
            member.civil_disorder_at = timezone.now()
            member.save()

        with patch("phase.models.resolve") as mock_resolve:
            result = Phase.objects.resolve(phase)

        mock_resolve.assert_not_called()
        game.refresh_from_db()
        assert game.status == GameStatus.ABANDONED
        assert result.id == phase.id
        assert result.status == PhaseStatus.COMPLETED
        assert game.phases.count() == 1

    @pytest.mark.django_db
    def test_finish_cancels_armed_resolution_job(
        self, phase_factory, in_memory_procrastinate, classical_england_nation
    ):
        phase = phase_factory(
            scheduled_resolution=timezone.now() + timedelta(hours=24),
            phase_states_config=[
                {
                    "nation": classical_england_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": False,
                },
            ],
        )
        phase.refresh_from_db()
        job_id = phase.resolution_job_id

        phase.game.finish(GameStatus.COMPLETED)

        assert in_memory_procrastinate.jobs[job_id]["status"] == "cancelled"

        phase.refresh_from_db()
        assert phase.status == PhaseStatus.COMPLETED
        assert phase.scheduled_resolution is None
        assert phase.resolution_job_id is None


class TestFilterDuePhasesBasicFiltering:

    @pytest.mark.django_db
    def test_filter_due_phases_past_scheduled_resolution(
        self, phase_factory, classical_england_nation
    ):
        phase = phase_factory(
            scheduled_resolution=timezone.now() - timedelta(hours=1),
            phase_states_config=[
                {
                    "nation": classical_england_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": False,
                }
            ],
        )

        phases = Phase.objects.filter_due_phases()

        assert phase in phases

    @pytest.mark.django_db
    def test_filter_due_phases_future_scheduled_resolution_not_confirmed(
        self, phase_factory, classical_england_nation, classical_france_nation
    ):
        phase = phase_factory(
            scheduled_resolution=timezone.now() + timedelta(hours=24),
            phase_states_config=[
                {
                    "nation": classical_england_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": True,
                },
                {
                    "nation": classical_france_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": False,
                },
            ],
        )

        phases = Phase.objects.filter_due_phases()

        assert phase not in phases

    @pytest.mark.django_db
    def test_filter_due_phases_future_scheduled_resolution_all_confirmed(
        self, phase_factory, classical_england_nation, classical_france_nation
    ):
        phase = phase_factory(
            scheduled_resolution=timezone.now() + timedelta(hours=24),
            phase_states_config=[
                {
                    "nation": classical_england_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": True,
                },
                {
                    "nation": classical_france_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": True,
                },
            ],
        )

        phases = Phase.objects.filter_due_phases()

        assert phase in phases

    @pytest.mark.django_db
    def test_filter_due_phases_fixed_time_all_confirmed_resolves_early(
        self,
        phase_factory,
        classical_variant,
        classical_england_nation,
        classical_france_nation,
    ):
        game = Game.objects.create(
            variant=classical_variant,
            name="Fixed Time Game",
            status=GameStatus.ACTIVE,
            deadline_mode=DeadlineMode.FIXED_TIME,
        )
        phase = phase_factory(
            game=game,
            scheduled_resolution=timezone.now() + timedelta(hours=24),
            phase_states_config=[
                {
                    "nation": classical_england_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": True,
                },
                {
                    "nation": classical_france_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": True,
                },
            ],
        )

        phases = Phase.objects.filter_due_phases()

        assert phase in phases

    @pytest.mark.django_db
    def test_filter_due_phases_fixed_time_resolves_at_scheduled_time(
        self,
        phase_factory,
        classical_variant,
        classical_england_nation,
        classical_france_nation,
    ):
        game = Game.objects.create(
            variant=classical_variant,
            name="Fixed Time Game",
            status=GameStatus.ACTIVE,
            deadline_mode=DeadlineMode.FIXED_TIME,
        )
        phase = phase_factory(
            game=game,
            scheduled_resolution=timezone.now() - timedelta(seconds=1),
            phase_states_config=[
                {
                    "nation": classical_england_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": True,
                },
                {
                    "nation": classical_france_nation,
                    "has_possible_orders": True,
                    "orders_confirmed": True,
                },
            ],
        )

        phases = Phase.objects.filter_due_phases()

        assert phase in phases

    @pytest.mark.django_db
    def test_filter_due_phases_duration_game_no_phase_states_is_due(
        self, phase_factory
    ):
        # A duration-mode phase with no phase states is vacuously "all confirmed"
        # (the Exists() subquery returns no rows, so ~Exists is True), making it
        # appear immediately resolvable. This is the intermediate DB state that
        # exists inside game.start() between current_phase.save() and
        # PhaseState.objects.bulk_create(). Wrapping game.start() in
        # transaction.atomic() ensures this intermediate state is never committed
        # and therefore never visible to concurrent sweep tasks.
        phase = phase_factory(
            scheduled_resolution=timezone.now() + timedelta(hours=24),
            phase_states_config=None,
        )

        phases = Phase.objects.filter_due_phases()

        assert phase in phases


class TestPhaseAdminQueryPerformance:

    @pytest.mark.django_db
    def test_admin_changelist_query_count_simple(
        self, authenticated_client, active_game_with_phase_state, primary_user
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        url = "/admin/phase/phase/"
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == 200
        query_count = len(connection.queries)
        assert query_count == 10

    @pytest.mark.django_db
    def test_admin_changelist_query_count_with_multiple_phases(
        self,
        authenticated_client,
        db,
        classical_variant,
        primary_user,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        for i in range(3):
            game = Game.objects.create(
                name=f"Game {i}",
                variant=classical_variant,
                status=GameStatus.ACTIVE,
            )
            game.members.create(user=primary_user, nation=classical_england_nation)

            for j in range(2):
                phase = game.phases.create(
                    game=game,
                    variant=game.variant,
                    season="Spring" if j == 0 else "Fall",
                    year=1901,
                    type="Movement",
                    status=PhaseStatus.ACTIVE if j == 1 else PhaseStatus.COMPLETED,
                    ordinal=j + 1,
                )
                phase.units.create(
                    type="Fleet",
                    nation=classical_england_nation,
                    province=classical_edinburgh_province,
                )
                phase.supply_centers.create(
                    nation=classical_england_nation,
                    province=classical_edinburgh_province,
                )

        url = "/admin/phase/phase/"
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == 200
        query_count = len(connection.queries)
        assert query_count == 10

    @pytest.mark.django_db
    def test_admin_changelist_query_count_with_many_phases(
        self,
        authenticated_client,
        db,
        classical_variant,
        primary_user,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        for i in range(5):
            game = Game.objects.create(
                name=f"Game {i}",
                variant=classical_variant,
                status=GameStatus.ACTIVE,
            )
            game.members.create(user=primary_user, nation=classical_england_nation)

            for j in range(4):
                phase = game.phases.create(
                    game=game,
                    variant=game.variant,
                    season="Spring" if j % 2 == 0 else "Fall",
                    year=1901 + (j // 2),
                    type="Movement",
                    status=PhaseStatus.ACTIVE if j == 3 else PhaseStatus.COMPLETED,
                    ordinal=j + 1,
                )
                phase.units.create(
                    type="Fleet",
                    nation=classical_england_nation,
                    province=classical_edinburgh_province,
                )
                phase.supply_centers.create(
                    nation=classical_england_nation,
                    province=classical_edinburgh_province,
                )

                # Create phase states to test prefetch
                for member in game.members.all():
                    phase.phase_states.create(member=member)

        url = "/admin/phase/phase/"
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == 200
        query_count = len(connection.queries)
        assert query_count == 10


class TestPhaseAdminNavigationLinks:

    @pytest.mark.django_db
    def test_view_units_link_with_units(
        self,
        authenticated_client,
        active_game_with_phase_state,
        primary_user,
        classical_england_nation,
        classical_london_province,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        phase = active_game_with_phase_state.current_phase
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        url = "/admin/phase/phase/"
        response = authenticated_client.get(url)
        assert response.status_code == 200

        # Check that the link is in the response
        content = response.content.decode()
        assert f'href="/admin/unit/unit/?phase__id__exact={phase.id}"' in content
        assert f"{phase.units.count()} units" in content

    @pytest.mark.django_db
    def test_view_units_link_without_units(
        self,
        authenticated_client,
        active_game_with_phase_state,
        primary_user,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        url = "/admin/phase/phase/"
        response = authenticated_client.get(url)
        assert response.status_code == 200

        # Should show "-" when no units
        content = response.content.decode()
        assert "-" in content

    @pytest.mark.django_db
    def test_view_supply_centers_link_with_supply_centers(
        self,
        authenticated_client,
        active_game_with_phase_state,
        primary_user,
        classical_england_nation,
        classical_london_province,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        phase = active_game_with_phase_state.current_phase
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )

        url = "/admin/phase/phase/"
        response = authenticated_client.get(url)
        assert response.status_code == 200

        # Check that the link is in the response
        content = response.content.decode()
        assert (
            f'href="/admin/supply_center/supplycenter/?phase__id__exact={phase.id}"'
            in content
        )
        assert f"{phase.supply_centers.count()} supply centers" in content

    @pytest.mark.django_db
    def test_view_phase_states_link_with_phase_states(
        self,
        authenticated_client,
        active_game_with_phase_state,
        primary_user,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        phase = active_game_with_phase_state.current_phase

        url = "/admin/phase/phase/"
        response = authenticated_client.get(url)
        assert response.status_code == 200

        # Check that the link is in the response
        assert (
            f'href="/admin/phase/phasestate/?phase__id__exact={phase.id}"'
            in response.content.decode()
        )
        phase_states_count = phase.phase_states.count()
        assert f"{phase_states_count} phase states" in response.content.decode()

    @pytest.mark.django_db
    def test_navigation_links_follow_to_filtered_pages(
        self,
        authenticated_client,
        active_game_with_phase_state,
        primary_user,
        classical_england_nation,
        classical_london_province,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        phase = active_game_with_phase_state.current_phase
        phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        # Follow the units link
        url = f"/admin/unit/unit/?phase__id__exact={phase.id}"
        response = authenticated_client.get(url)
        assert response.status_code == 200

        # Verify the unit is shown in the filtered list
        assert classical_london_province.name in response.content.decode()


class TestPhaseAdminCustomActions:

    @pytest.mark.django_db
    def test_dry_run_resolution_action_success(
        self,
        authenticated_client,
        active_game_with_phase_state,
        primary_user,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        phase = active_game_with_phase_state.current_phase

        with patch("phase.admin.resolve") as mock_resolve:
            mock_resolve.return_value = {
                "season": "Spring",
                "year": 1901,
                "type": "Movement",
                "resolutions": [],
                "units": [],
                "supply_centers": [],
            }

            url = "/admin/phase/phase/"
            data = {
                "action": "dry_run_resolution",
                "_selected_action": [str(phase.id)],
            }
            response = authenticated_client.post(url, data, follow=True)

            assert response.status_code == 200
            mock_resolve.assert_called_once_with(phase)

    @pytest.mark.django_db
    def test_dry_run_resolution_requires_single_phase(
        self,
        authenticated_client,
        db,
        classical_variant,
        primary_user,
        classical_england_nation,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        # Create two phases
        game = Game.objects.create(
            name="Test Game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        game.members.create(user=primary_user, nation=classical_england_nation)

        phase1 = game.phases.create(
            game=game,
            variant=game.variant,
            season="Spring",
            year=1901,
            type="Movement",
            status=PhaseStatus.ACTIVE,
            ordinal=1,
        )

        phase2 = game.phases.create(
            game=game,
            variant=game.variant,
            season="Fall",
            year=1901,
            type="Movement",
            status=PhaseStatus.COMPLETED,
            ordinal=2,
        )

        url = "/admin/phase/phase/"
        data = {
            "action": "dry_run_resolution",
            "_selected_action": [str(phase1.id), str(phase2.id)],
        }
        response = authenticated_client.post(url, data, follow=True)

        assert response.status_code == 200
        assert "Please select exactly one phase" in response.content.decode()

    @pytest.mark.django_db
    def test_revert_to_phase_action_success(
        self,
        authenticated_client,
        game_with_three_phases,
        primary_user,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        phase1 = game_with_three_phases.phases.get(ordinal=1)

        url = "/admin/phase/phase/"
        data = {
            "action": "revert_to_phase",
            "_selected_action": [str(phase1.id)],
        }
        response = authenticated_client.post(url, data, follow=True)

        assert response.status_code == 200
        assert "Successfully reverted" in response.content.decode()

        # Verify phases 2 and 3 were deleted
        assert not game_with_three_phases.phases.filter(ordinal=2).exists()
        assert not game_with_three_phases.phases.filter(ordinal=3).exists()

    @pytest.mark.django_db
    def test_show_all_orders_action(
        self,
        authenticated_client,
        italy_vs_germany_phase_with_orders,
        primary_user,
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        phase = italy_vs_germany_phase_with_orders

        url = "/admin/phase/phase/"
        data = {
            "action": "show_all_orders",
            "_selected_action": [str(phase.id)],
        }
        response = authenticated_client.post(url, data, follow=True)

        assert response.status_code == 200
        content = response.content.decode()

        # Should show orders as JSON
        assert "Orders for" in content
        assert "Total:" in content


@pytest.mark.django_db
class TestPhaseNavigationProperties:
    def test_first_phase_has_no_previous(self, game_with_three_phases):
        phase1 = game_with_three_phases.phases.get(ordinal=1)
        assert phase1.previous_phase_id is None

    def test_first_phase_has_next(self, game_with_three_phases):
        phase1 = game_with_three_phases.phases.get(ordinal=1)
        phase2 = game_with_three_phases.phases.get(ordinal=2)
        assert phase1.next_phase_id == phase2.id

    def test_middle_phase_has_both(self, game_with_three_phases):
        phase1 = game_with_three_phases.phases.get(ordinal=1)
        phase2 = game_with_three_phases.phases.get(ordinal=2)
        phase3 = game_with_three_phases.phases.get(ordinal=3)
        assert phase2.previous_phase_id == phase1.id
        assert phase2.next_phase_id == phase3.id

    def test_last_phase_has_no_next(self, game_with_three_phases):
        phase3 = game_with_three_phases.phases.get(ordinal=3)
        assert phase3.next_phase_id is None

    def test_last_phase_has_previous(self, game_with_three_phases):
        phase2 = game_with_three_phases.phases.get(ordinal=2)
        phase3 = game_with_three_phases.phases.get(ordinal=3)
        assert phase3.previous_phase_id == phase2.id

    def test_phase_without_game_returns_none(self, classical_variant):
        phase = Phase.objects.create(
            game=None,
            variant=classical_variant,
            season="Spring",
            year=1901,
            type="Movement",
            ordinal=1,
            status=PhaseStatus.ACTIVE,
        )
        assert phase.previous_phase_id is None
        assert phase.next_phase_id is None


@pytest.mark.django_db
def test_phase_retrieve_includes_navigation_ids(
    authenticated_client, game_with_three_phases
):
    phase2 = game_with_three_phases.phases.get(ordinal=2)
    phase1 = game_with_three_phases.phases.get(ordinal=1)
    phase3 = game_with_three_phases.phases.get(ordinal=3)

    url = reverse("phase-retrieve", args=[game_with_three_phases.id, phase2.id])
    response = authenticated_client.get(url)

    assert response.status_code == status.HTTP_200_OK
    assert response.data["previous_phase_id"] == phase1.id
    assert response.data["next_phase_id"] == phase3.id


@pytest.mark.django_db
def test_phase_retrieve_first_phase_has_null_previous(
    authenticated_client, game_with_three_phases
):
    phase1 = game_with_three_phases.phases.get(ordinal=1)
    phase2 = game_with_three_phases.phases.get(ordinal=2)

    url = reverse("phase-retrieve", args=[game_with_three_phases.id, phase1.id])
    response = authenticated_client.get(url)

    assert response.status_code == status.HTTP_200_OK
    assert response.data["previous_phase_id"] is None
    assert response.data["next_phase_id"] == phase2.id


@pytest.mark.django_db
def test_phase_retrieve_last_phase_has_null_next(
    authenticated_client, game_with_three_phases
):
    phase3 = game_with_three_phases.phases.get(ordinal=3)
    phase2 = game_with_three_phases.phases.get(ordinal=2)

    url = reverse("phase-retrieve", args=[game_with_three_phases.id, phase3.id])
    response = authenticated_client.get(url)

    assert response.status_code == status.HTTP_200_OK
    assert response.data["previous_phase_id"] == phase2.id
    assert response.data["next_phase_id"] is None


class TestAbandonmentDetection:

    @staticmethod
    def _make_game(
        variant,
        italy_nation,
        germany_nation,
        primary_user,
        secondary_user,
        italy_cd=False,
        germany_cd=False,
        italy_eliminated=False,
        italy_kicked=False,
        germany_eliminated=False,
        germany_kicked=False,
        sandbox=False,
        game_master=None,
    ):
        game = Game.objects.create(
            variant=variant,
            name="Abandonment Test",
            status=GameStatus.ACTIVE,
            sandbox=sandbox,
            game_master=game_master,
        )
        Member.objects.create(
            nation=italy_nation,
            user=primary_user,
            game=game,
            civil_disorder_at=timezone.now() if italy_cd else None,
            eliminated_at=timezone.now() if italy_eliminated else None,
            removed_at=timezone.now() if italy_kicked else None,
        )
        Member.objects.create(
            nation=germany_nation,
            user=secondary_user,
            game=game,
            civil_disorder_at=timezone.now() if germany_cd else None,
            eliminated_at=timezone.now() if germany_eliminated else None,
            removed_at=timezone.now() if germany_kicked else None,
        )
        return game

    @pytest.mark.django_db
    def test_abandonment_when_all_active_members_in_cd(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            italy_cd=True,
            germany_cd=True,
        )
        assert game.should_abandon() is True

    @pytest.mark.django_db
    def test_no_abandonment_when_one_active_member_not_in_cd(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            italy_cd=True,
            germany_cd=False,
        )
        assert game.should_abandon() is False

    @pytest.mark.django_db
    def test_no_abandonment_when_no_members_in_cd(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        assert game.should_abandon() is False

    @pytest.mark.django_db
    def test_no_abandonment_in_sandbox(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            italy_cd=True,
            germany_cd=True,
            sandbox=True,
        )
        assert game.should_abandon() is False

    @pytest.mark.django_db
    def test_no_abandonment_when_no_active_members(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            italy_eliminated=True,
            germany_eliminated=True,
        )
        assert game.should_abandon() is False

    @pytest.mark.django_db
    def test_abandonment_when_every_remaining_member_removed(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            italy_kicked=True,
            germany_kicked=True,
        )
        assert game.should_abandon() is True

    @pytest.mark.django_db
    def test_abandonment_when_remaining_members_removed_or_in_cd(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            italy_cd=True,
            germany_kicked=True,
        )
        assert game.should_abandon() is True

    @pytest.mark.django_db
    def test_abandonment_ignores_eliminated_members(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            italy_cd=True,
            germany_eliminated=True,
        )
        assert game.should_abandon() is True

    @pytest.mark.django_db
    def test_abandonment_when_only_bots_remain(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        bot_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            bot_user,
            italy_cd=True,
        )
        assert game.should_abandon() is True

    @pytest.mark.django_db
    def test_no_abandonment_when_human_remains_with_bots(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        bot_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            bot_user,
        )
        assert game.should_abandon() is False

    @pytest.mark.django_db
    def test_no_abandonment_when_human_game_master_runs_bots_only_game(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        bot_user,
        tertiary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            bot_user,
            italy_cd=True,
            game_master=tertiary_user,
        )
        assert game.should_abandon() is False

    @pytest.mark.django_db
    def test_abandonment_when_human_game_master_has_only_vacant_seats(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
        tertiary_user,
    ):
        game = self._make_game(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            italy_cd=True,
            germany_kicked=True,
            game_master=tertiary_user,
        )
        assert game.should_abandon() is True

    @pytest.mark.django_db
    def test_abandoned_game_excluded_from_filter_due_phases(
        self,
        db,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        from member.models import Member

        game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="Abandoned Game",
            status=GameStatus.ABANDONED,
        )

        member_italy = Member.objects.create(
            nation=italy_vs_germany_italy_nation,
            user=primary_user,
            game=game,
        )

        member_germany = Member.objects.create(
            nation=italy_vs_germany_germany_nation,
            user=secondary_user,
            game=game,
        )

        phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type="Movement",
            ordinal=1,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=timezone.now() - timedelta(hours=1),
        )
        phase.phase_states.create(
            member=member_italy, orders_confirmed=True, has_possible_orders=True
        )
        phase.phase_states.create(
            member=member_germany, orders_confirmed=True, has_possible_orders=True
        )

        due_phases = Phase.objects.filter_due_phases()
        assert phase not in due_phases


class TestCivilDisorderDetection:

    @staticmethod
    def _setup_game_with_two_members(
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
        sandbox=False,
    ):
        game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="CD Test Game",
            status=GameStatus.ACTIVE,
            sandbox=sandbox,
        )
        member_italy = Member.objects.create(
            nation=italy_vs_germany_italy_nation,
            user=primary_user,
            game=game,
        )
        member_germany = Member.objects.create(
            nation=italy_vs_germany_germany_nation,
            user=secondary_user,
            game=game,
        )
        return game, member_italy, member_germany

    @staticmethod
    def _setup_two_consecutive_nmrs(
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_kiel_province,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = TestCivilDisorderDetection._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1_germany = phase1.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase1_germany.orders.create(
            source=italy_vs_germany_kiel_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase1)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2_germany = phase2.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase2_germany.orders.create(
            source=italy_vs_germany_kiel_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase2)

        return phase2, italy, germany

    @pytest.mark.django_db
    def test_cd_triggered_after_two_consecutive_movement_phase_nmrs(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1_germany = phase1.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase1_germany.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase1)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2_germany = phase2.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase2_germany.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase2)

        result = Phase.objects._check_civil_disorder(phase2)

        assert [m.id for m in result] == [italy.id]
        italy.refresh_from_db()
        germany.refresh_from_db()
        assert italy.civil_disorder is True
        assert germany.civil_disorder is False

    @pytest.mark.django_db
    def test_cd_not_triggered_after_single_nmr(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_kiel_province,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1_italy = phase1.phase_states.create(
            member=italy, has_possible_orders=True
        )
        phase1_italy.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        phase1_germany = phase1.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase1_germany.orders.create(
            source=italy_vs_germany_kiel_province, order_type=OrderType.HOLD
        )

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2.phase_states.create(member=germany, has_possible_orders=True)

        result = Phase.objects._check_civil_disorder(phase2)

        assert result == []
        italy.refresh_from_db()
        germany.refresh_from_db()
        assert italy.civil_disorder is False
        assert germany.civil_disorder is False

    @pytest.mark.django_db
    def test_cd_not_triggered_when_orders_submitted_in_prior_movement(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1_italy = phase1.phase_states.create(
            member=italy, has_possible_orders=True
        )
        phase1_italy.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        phase1.phase_states.create(member=germany, has_possible_orders=True)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2.phase_states.create(member=germany, has_possible_orders=True)

        result = Phase.objects._check_civil_disorder(phase2)

        assert italy not in result

    @pytest.mark.django_db
    def test_cd_ignores_intervening_retreat_phase(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1.phase_states.create(member=germany, has_possible_orders=True)
        Phase.objects._set_orders_outcome(phase1)

        phase_retreat = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.RETREAT,
            ordinal=2,
            status=PhaseStatus.COMPLETED,
        )
        phase_retreat.phase_states.create(member=italy, has_possible_orders=False)
        phase_retreat.phase_states.create(member=germany, has_possible_orders=False)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=3,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2.phase_states.create(member=germany, has_possible_orders=True)
        Phase.objects._set_orders_outcome(phase2)

        result = Phase.objects._check_civil_disorder(phase2)

        assert italy in result
        assert germany in result

    @pytest.mark.django_db
    def test_game_abandoned_before_adjudication_when_last_players_enter_cd(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1.phase_states.create(member=germany, has_possible_orders=True)
        Phase.objects._set_orders_outcome(phase1)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2.phase_states.create(member=germany, has_possible_orders=True)

        with patch("phase.models.resolve") as mock_resolve:
            Phase.objects.resolve(phase2)

        mock_resolve.assert_not_called()
        game.refresh_from_db()
        italy.refresh_from_db()
        germany.refresh_from_db()
        assert game.status == GameStatus.ABANDONED
        assert italy.civil_disorder
        assert germany.civil_disorder
        assert game.phases.count() == 2

    @pytest.mark.django_db
    def test_cd_ignores_phase_states_with_has_possible_orders_false(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=False)
        phase1.phase_states.create(member=germany, has_possible_orders=False)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=False)
        phase2.phase_states.create(member=germany, has_possible_orders=False)

        result = Phase.objects._check_civil_disorder(phase2)
        assert result == []

    @pytest.mark.django_db
    def test_cd_skipped_in_sandbox_games(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            sandbox=True,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1.phase_states.create(member=germany, has_possible_orders=True)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2.phase_states.create(member=germany, has_possible_orders=True)

        result = Phase.objects._check_civil_disorder(phase2)
        assert result == []
        italy.refresh_from_db()
        assert italy.civil_disorder is False

    @pytest.mark.django_db
    def test_cd_skipped_for_non_movement_current_phase(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)

        retreat_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.RETREAT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        retreat_phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._check_civil_disorder(retreat_phase)
        assert result == []

    @pytest.mark.django_db
    def test_cd_skipped_when_member_already_in_cd(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        italy.civil_disorder_at = timezone.now()
        italy.save()

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1.phase_states.create(member=germany, has_possible_orders=True)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2.phase_states.create(member=germany, has_possible_orders=True)

        result = Phase.objects._check_civil_disorder(phase2)
        assert italy not in result

    @pytest.mark.django_db
    def test_cd_notification_sent_to_active_members_excluding_cd_member(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_kiel_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        phase2, italy, germany = self._setup_two_consecutive_nmrs(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_kiel_province,
            primary_user,
            secondary_user,
        )

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        assert [m.id for m in newly_cd_members] == [italy.id]
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        recipients = set(
            Notification.objects.filter(event_type="civil_disorder").values_list(
                "recipient_id", flat=True
            )
        )
        assert recipients == {secondary_user.id}
        assert primary_user.id not in recipients

    @pytest.mark.django_db
    def test_cd_member_is_notified_that_they_entered_civil_disorder(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_kiel_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        phase2, italy, germany = self._setup_two_consecutive_nmrs(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_kiel_province,
            primary_user,
            secondary_user,
        )

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        recipients = set(
            Notification.objects.filter(
                event_type="entered_civil_disorder"
            ).values_list("recipient_id", flat=True)
        )
        assert recipients == {primary_user.id}

    @pytest.mark.django_db
    def test_cd_member_notification_names_the_game(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_kiel_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        phase2, italy, germany = self._setup_two_consecutive_nmrs(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_kiel_province,
            primary_user,
            secondary_user,
        )

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        delivery = NotificationDelivery.objects.get(
            notification__event_type="entered_civil_disorder",
            channel=NotificationDelivery.Channel.PUSH,
        )
        assert phase2.game.name in delivery.body
        assert delivery.heading == phase2.game.name

    @pytest.mark.django_db
    def test_cd_no_notification_when_no_one_enters_cd(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_kiel_province,
        primary_user,
        secondary_user,
        mock_send_notification_to_users,
        mock_immediate_on_commit,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1_italy = phase1.phase_states.create(
            member=italy, has_possible_orders=True
        )
        phase1_italy.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        phase1_germany = phase1.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase1_germany.orders.create(
            source=italy_vs_germany_kiel_province, order_type=OrderType.HOLD
        )

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2.phase_states.create(member=germany, has_possible_orders=True)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_cd_reassigns_admin_when_admin_enters_civil_disorder(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        game.admin = primary_user
        game.save()

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1_germany = phase1.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase1_germany.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase1)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2_germany = phase2.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase2_germany.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase2)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        game.refresh_from_db()
        assert game.admin == secondary_user
        assert _admin_reassigned_notifications().exists()

    @pytest.mark.django_db
    def test_cd_does_not_reassign_admin_when_non_admin_enters_civil_disorder(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = self._setup_game_with_two_members(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        game.admin = secondary_user
        game.save()

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1_germany = phase1.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase1_germany.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase1)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2_germany = phase2.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase2_germany.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase2)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        game.refresh_from_db()
        assert game.admin == secondary_user
        assert not _admin_reassigned_notifications().exists()


class TestCivilDisorderStagingRemoval:

    def _setup_cd_scenario(
        self,
        variant,
        italy_nation,
        germany_nation,
        venice_province,
        primary_user,
        secondary_user,
    ):
        game = Game.objects.create(
            variant=variant,
            name="Active CD Game",
            status=GameStatus.ACTIVE,
        )
        italy = Member.objects.create(
            nation=italy_nation,
            user=primary_user,
            game=game,
        )
        germany = Member.objects.create(
            nation=germany_nation,
            user=secondary_user,
            game=game,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1_germany = phase1.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase1_germany.orders.create(source=venice_province, order_type=OrderType.HOLD)

        phase2 = Phase.objects.create(
            game=game,
            variant=variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2_germany = phase2.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase2_germany.orders.create(source=venice_province, order_type=OrderType.HOLD)

        Phase.objects._set_orders_outcome(phase1)
        Phase.objects._set_orders_outcome(phase2)

        return game, italy, germany, phase2

    @pytest.mark.django_db
    def test_cd_removes_player_from_staging_games(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany, phase2 = self._setup_cd_scenario(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )

        staging_game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="Staging Game",
            status=GameStatus.PENDING,
            created_by=secondary_user,
        )
        staging_game.members.create(user=primary_user)
        staging_game.members.create(user=secondary_user)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        assert not staging_game.members.filter(user=primary_user).exists()
        assert staging_game.members.filter(user=secondary_user).exists()

    @pytest.mark.django_db
    def test_cd_does_not_remove_from_active_games(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany, phase2 = self._setup_cd_scenario(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )

        other_active_game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="Other Active Game",
            status=GameStatus.ACTIVE,
        )
        other_active_game.members.create(user=primary_user)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        assert other_active_game.members.filter(user=primary_user).exists()

    @pytest.mark.django_db
    def test_cd_staging_removal_deletes_empty_pending_game(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany, phase2 = self._setup_cd_scenario(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )

        staging_game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="Solo Staging Game",
            status=GameStatus.PENDING,
        )
        staging_game.members.create(user=primary_user)
        staging_id = staging_game.id

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        assert not Game.objects.filter(id=staging_id).exists()

    @pytest.mark.django_db
    def test_cd_staging_removal_sends_notification(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany, phase2 = self._setup_cd_scenario(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )

        staging_game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="Staging Game",
            status=GameStatus.PENDING,
            created_by=secondary_user,
        )
        staging_game.members.create(user=primary_user)
        staging_game.members.create(user=secondary_user)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        staging_removal_notifications = Notification.objects.filter(
            event_type="removed_from_staging"
        )
        assert staging_removal_notifications.count() == 1
        assert list(
            staging_removal_notifications.values_list("recipient_id", flat=True)
        ) == [primary_user.id]

        delivery = NotificationDelivery.objects.get(
            notification=staging_removal_notifications.get(),
            channel=NotificationDelivery.Channel.PUSH,
        )
        assert delivery.heading == "Staging Game"
        assert delivery.body == (
            "You have been removed from this game because you entered civil disorder in Active CD Game."
        )

    @pytest.mark.django_db
    def test_cd_does_not_remove_game_creator_from_staging(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany, phase2 = self._setup_cd_scenario(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )

        staging_game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="GM Staging Game",
            status=GameStatus.PENDING,
            created_by=primary_user,
        )
        staging_game.members.create(user=primary_user)
        staging_game.members.create(user=secondary_user)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        assert staging_game.members.filter(user=primary_user).exists()
        assert staging_game.members.filter(user=secondary_user).exists()

    @pytest.mark.django_db
    def test_cd_staging_removal_notification_names_the_active_game_for_every_staging_game(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany, phase2 = self._setup_cd_scenario(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )

        for name in ["First Staging Game", "Second Staging Game"]:
            staging_game = Game.objects.create(
                variant=italy_vs_germany_variant,
                name=name,
                status=GameStatus.PENDING,
                created_by=secondary_user,
            )
            staging_game.members.create(user=primary_user)
            staging_game.members.create(user=secondary_user)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        deliveries = NotificationDelivery.objects.filter(
            notification__event_type="removed_from_staging",
            notification__recipient=primary_user,
            channel=NotificationDelivery.Channel.PUSH,
        )
        assert sorted(deliveries.values_list("heading", flat=True)) == [
            "First Staging Game",
            "Second Staging Game",
        ]
        assert set(deliveries.values_list("body", flat=True)) == {
            "You have been removed from this game because you entered civil disorder in Active CD Game."
        }


class TestCivilDisorderExcludesEliminatedMembers:

    @pytest.mark.django_db
    def test_cd_notification_excludes_eliminated_members(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
        tertiary_user,
        in_memory_procrastinate,
    ):
        game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="CD Excludes Eliminated Test",
            status=GameStatus.ACTIVE,
            game_master=tertiary_user,
        )
        italy = Member.objects.create(
            nation=italy_vs_germany_italy_nation,
            user=primary_user,
            game=game,
        )
        germany = Member.objects.create(
            nation=italy_vs_germany_germany_nation,
            user=secondary_user,
            game=game,
            eliminated_at=timezone.now(),
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1.phase_states.create(member=germany, has_possible_orders=False)
        Phase.objects._set_orders_outcome(phase1)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2.phase_states.create(member=germany, has_possible_orders=False)
        Phase.objects._set_orders_outcome(phase2)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        assert [m.id for m in newly_cd_members] == [italy.id]

        Phase.objects._notify_civil_disorder(phase2, newly_cd_members)

        broadcast_recipients = set(
            Notification.objects.filter(event_type="civil_disorder").values_list(
                "recipient_id", flat=True
            )
        )
        assert secondary_user.id not in broadcast_recipients
        assert broadcast_recipients == {tertiary_user.id}

        entered_recipients = set(
            Notification.objects.filter(
                event_type="entered_civil_disorder"
            ).values_list("recipient_id", flat=True)
        )
        assert entered_recipients == {primary_user.id}


class TestCivilDisorderEliminationReconciliation:

    @staticmethod
    def _setup_and_flag_cd(
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
    ):
        game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="CD Elimination Reconciliation Test",
            status=GameStatus.ACTIVE,
        )
        italy = Member.objects.create(
            nation=italy_vs_germany_italy_nation,
            user=primary_user,
            game=game,
        )
        germany = Member.objects.create(
            nation=italy_vs_germany_germany_nation,
            user=secondary_user,
            game=game,
        )

        phase1 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        phase1.phase_states.create(member=italy, has_possible_orders=True)
        phase1_germany = phase1.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase1_germany.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase1)

        phase2 = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        phase2.phase_states.create(member=italy, has_possible_orders=True)
        phase2_germany = phase2.phase_states.create(
            member=germany, has_possible_orders=True
        )
        phase2_germany.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        Phase.objects._set_orders_outcome(phase2)

        newly_cd_members = Phase.objects._check_civil_disorder(phase2)
        assert [m.id for m in newly_cd_members] == [italy.id]

        return game, italy, germany, phase2, newly_cd_members

    @pytest.mark.django_db
    def test_member_eliminated_same_turn_is_not_flagged_civil_disorder(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
    ):
        game, italy, germany, phase2, newly_cd_members = self._setup_and_flag_cd(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )
        italy.refresh_from_db()
        assert italy.civil_disorder is True

        adjudication_data = {
            "units": [{"nation": "Germany", "province": "kie"}],
            "supply_centers": [{"nation": "Germany", "province": "kie"}],
        }

        surviving = Phase.objects._reconcile_civil_disorder_eliminations(
            newly_cd_members, adjudication_data
        )

        assert surviving == []
        italy.refresh_from_db()
        assert italy.civil_disorder is False

    @pytest.mark.django_db
    def test_surviving_cd_member_is_unaffected_by_reconciliation(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
    ):
        game, italy, germany, phase2, newly_cd_members = self._setup_and_flag_cd(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )

        adjudication_data = {
            "units": [{"nation": "Italy", "province": "ven"}],
            "supply_centers": [{"nation": "Italy", "province": "ven"}],
        }

        surviving = Phase.objects._reconcile_civil_disorder_eliminations(
            newly_cd_members, adjudication_data
        )

        assert [m.id for m in surviving] == [italy.id]
        italy.refresh_from_db()
        assert italy.civil_disorder is True

    @pytest.mark.django_db
    def test_member_eliminated_same_turn_is_not_removed_from_staging(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany, phase2, newly_cd_members = self._setup_and_flag_cd(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )

        staging_game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="Staging Game",
            status=GameStatus.PENDING,
            created_by=secondary_user,
        )
        staging_game.members.create(user=primary_user)
        staging_game.members.create(user=secondary_user)

        adjudication_data = {
            "units": [{"nation": "Germany", "province": "kie"}],
            "supply_centers": [{"nation": "Germany", "province": "kie"}],
        }

        surviving = Phase.objects._reconcile_civil_disorder_eliminations(
            newly_cd_members, adjudication_data
        )
        Phase.objects._notify_civil_disorder(phase2, surviving)

        assert staging_game.members.filter(user=primary_user).exists()

    @pytest.mark.django_db
    def test_member_eliminated_same_turn_is_not_notified_of_civil_disorder(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany, phase2, newly_cd_members = self._setup_and_flag_cd(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            italy_vs_germany_venice_province,
            primary_user,
            secondary_user,
        )

        adjudication_data = {
            "units": [{"nation": "Germany", "province": "kie"}],
            "supply_centers": [{"nation": "Germany", "province": "kie"}],
        }

        surviving = Phase.objects._reconcile_civil_disorder_eliminations(
            newly_cd_members, adjudication_data
        )
        Phase.objects._notify_civil_disorder(phase2, surviving)

        assert not Notification.objects.filter(
            event_type="entered_civil_disorder"
        ).exists()


class TestSetOrdersOutcome:

    def _setup_phase(
        self,
        variant,
        italy_nation,
        germany_nation,
        primary_user,
        secondary_user,
        phase_type=PhaseType.MOVEMENT,
    ):
        game = Game.objects.create(
            variant=variant,
            name="Orders Outcome Test",
            status=GameStatus.ACTIVE,
        )
        italy = Member.objects.create(nation=italy_nation, user=primary_user, game=game)
        germany = Member.objects.create(
            nation=germany_nation, user=secondary_user, game=game
        )
        phase = Phase.objects.create(
            game=game,
            variant=variant,
            season="Spring",
            year=1901,
            type=phase_type,
            ordinal=1,
            status=PhaseStatus.ACTIVE,
        )
        return phase, italy, germany

    @pytest.mark.django_db
    def test_no_possible_orders_stays_null(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        phase, italy, _ = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        ps = phase.phase_states.create(member=italy, has_possible_orders=False)

        Phase.objects._set_orders_outcome(phase)

        ps.refresh_from_db()
        assert ps.orders_outcome is None

    @pytest.mark.django_db
    def test_orders_submitted_gets_received(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
    ):
        phase, italy, _ = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        ps = phase.phase_states.create(member=italy, has_possible_orders=True)
        ps.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )

        Phase.objects._set_orders_outcome(phase)

        ps.refresh_from_db()
        assert ps.orders_outcome == PhaseState.OrdersOutcome.RECEIVED

    @pytest.mark.django_db
    def test_no_orders_gets_nmr(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        phase, italy, _ = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        ps = phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects._set_orders_outcome(phase)

        ps.refresh_from_db()
        assert ps.orders_outcome == PhaseState.OrdersOutcome.NMR

    @pytest.mark.django_db
    def test_civil_disorder_member_with_no_orders_gets_nmr(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        phase, italy, _ = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        italy.civil_disorder_at = timezone.now()
        italy.save()
        ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=True
        )

        Phase.objects._set_orders_outcome(phase)

        ps.refresh_from_db()
        assert ps.orders_outcome == PhaseState.OrdersOutcome.NMR

    @pytest.mark.django_db
    def test_confirmed_with_no_orders_gets_received(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        phase, italy, _ = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=True
        )

        Phase.objects._set_orders_outcome(phase)

        ps.refresh_from_db()
        assert ps.orders_outcome == PhaseState.OrdersOutcome.RECEIVED

    @pytest.mark.django_db
    def test_unconfirmed_with_no_orders_gets_nmr(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        phase, italy, _ = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )

        Phase.objects._set_orders_outcome(phase)

        ps.refresh_from_db()
        assert ps.orders_outcome == PhaseState.OrdersOutcome.NMR

    @pytest.mark.django_db
    def test_adjustment_forced_full_disband_stays_null(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        primary_user,
        secondary_user,
    ):
        phase, italy, _ = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            phase_type=PhaseType.ADJUSTMENT,
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        ps = phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects._set_orders_outcome(phase)

        ps.refresh_from_db()
        assert ps.orders_outcome is None

    @pytest.mark.django_db
    def test_adjustment_partial_disband_gets_nmr(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        primary_user,
        secondary_user,
    ):
        phase, italy, _ = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            phase_type=PhaseType.ADJUSTMENT,
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_rome_province,
            nation=italy_vs_germany_italy_nation,
        )
        ps = phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects._set_orders_outcome(phase)

        ps.refresh_from_db()
        assert ps.orders_outcome == PhaseState.OrdersOutcome.NMR

    @pytest.mark.django_db
    def test_adjustment_forced_full_disband_does_not_mask_another_nation(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_kiel_province,
        italy_vs_germany_berlin_province,
        primary_user,
        secondary_user,
    ):
        phase, italy, germany = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
            phase_type=PhaseType.ADJUSTMENT,
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_kiel_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_germany_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_kiel_province,
            nation=italy_vs_germany_germany_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_berlin_province,
            nation=italy_vs_germany_germany_nation,
        )
        italy_state = phase.phase_states.create(member=italy, has_possible_orders=True)
        germany_state = phase.phase_states.create(
            member=germany, has_possible_orders=True
        )

        Phase.objects._set_orders_outcome(phase)

        italy_state.refresh_from_db()
        germany_state.refresh_from_db()
        assert italy_state.orders_outcome is None
        assert germany_state.orders_outcome == PhaseState.OrdersOutcome.NMR

    @pytest.mark.django_db
    def test_movement_phase_with_no_supply_centers_still_gets_nmr(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
    ):
        phase, italy, _ = self._setup_phase(
            italy_vs_germany_variant,
            italy_vs_germany_italy_nation,
            italy_vs_germany_germany_nation,
            primary_user,
            secondary_user,
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        ps = phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects._set_orders_outcome(phase)

        ps.refresh_from_db()
        assert ps.orders_outcome == PhaseState.OrdersOutcome.NMR


class TestCivilDisorderAutoConfirm:

    @pytest.mark.django_db
    def test_new_phase_state_orders_confirmed_true_for_cd_member(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
    ):
        game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="CD Auto-Confirm Test",
            status=GameStatus.ACTIVE,
        )
        cd_member = Member.objects.create(
            nation=italy_vs_germany_italy_nation,
            user=primary_user,
            game=game,
            civil_disorder_at=timezone.now(),
        )
        active_member = Member.objects.create(
            nation=italy_vs_germany_germany_nation,
            user=secondary_user,
            game=game,
        )

        prev_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.ACTIVE,
        )
        prev_phase.phase_states.create(member=cd_member, has_possible_orders=True)
        prev_phase.phase_states.create(member=active_member, has_possible_orders=True)
        prev_phase.units.create(
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
            province=italy_vs_germany_venice_province,
        )
        prev_phase.supply_centers.create(
            nation=italy_vs_germany_italy_nation,
            province=italy_vs_germany_venice_province,
        )

        adjudication_data = {
            "season": "Fall",
            "year": 1901,
            "type": PhaseType.MOVEMENT,
            "options": {},
            "resolutions": [],
            "supply_centers": [{"province": "ven", "nation": "Italy"}],
            "units": [{"type": UnitType.ARMY, "nation": "Italy", "province": "ven"}],
        }

        new_phase = Phase.objects.create_from_adjudication_data(
            prev_phase, adjudication_data
        )

        cd_ps = new_phase.phase_states.get(member=cd_member)
        active_ps = new_phase.phase_states.get(member=active_member)
        assert cd_ps.orders_confirmed is True
        assert active_ps.orders_confirmed is False

    @pytest.mark.django_db
    def test_cd_phase_qualifies_for_early_resolution(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        primary_user,
        secondary_user,
    ):
        game = Game.objects.create(
            variant=italy_vs_germany_variant,
            name="CD Early Resolution",
            status=GameStatus.ACTIVE,
            deadline_mode=DeadlineMode.DURATION,
        )
        cd_member = Member.objects.create(
            nation=italy_vs_germany_italy_nation,
            user=primary_user,
            game=game,
            civil_disorder_at=timezone.now(),
        )
        active_member = Member.objects.create(
            nation=italy_vs_germany_germany_nation,
            user=secondary_user,
            game=game,
        )

        phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=timezone.now() + timedelta(days=1),
        )
        phase.phase_states.create(
            member=cd_member,
            has_possible_orders=True,
            orders_confirmed=True,
        )
        active_ps = phase.phase_states.create(
            member=active_member,
            has_possible_orders=True,
            orders_confirmed=False,
        )

        assert phase not in Phase.objects.filter_due_phases()

        active_ps.orders_confirmed = True
        active_ps.save()

        assert phase in Phase.objects.filter_due_phases()


class TestCommitmentLedger:

    @staticmethod
    def _rate(phase):
        phase.phase_states.update(has_possible_orders=True)
        return phase.game.members.get(nation__name="Italy"), phase.game.members.get(
            nation__name="Germany"
        )

    @staticmethod
    def _resolve(phase, adjudication_data):
        with patch("phase.models.resolve", return_value=adjudication_data):
            Phase.objects.resolve(phase)

    @staticmethod
    def _ledger(member):
        kinds = list(
            member.commitment_entries.order_by("id").values_list("kind", flat=True)
        )
        square = (
            Member.objects.with_commitment_square().get(id=member.id).commitment_square
        )
        total = (
            UserProfile.objects.with_commitment_total()
            .get(user_id=member.user_id)
            .commitment_total
        )
        return kinds, square, total

    @staticmethod
    def _add_previous_nmr(phase, member):
        previous = Phase.objects.create(
            game=phase.game,
            variant=phase.variant,
            season="Fall",
            year=1900,
            type=PhaseType.MOVEMENT,
            ordinal=phase.ordinal - 1,
            status=PhaseStatus.COMPLETED,
        )
        previous.phase_states.create(
            member=member,
            has_possible_orders=True,
            orders_outcome=PhaseState.OrdersOutcome.NMR,
        )

    @pytest.mark.django_db
    def test_submitted_phase_credits_one_point(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)

        self._resolve(italy_vs_germany_phase_with_orders, mock_adjudication_data_basic)

        assert self._ledger(italy) == ([CommitmentEvent.SUBMITTED], 1, 1)
        assert self._ledger(germany) == ([CommitmentEvent.SUBMITTED], 1, 1)

    @pytest.mark.django_db
    def test_nmr_debits_two_points(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)
        Order.objects.filter(phase_state__member=italy).delete()

        self._resolve(italy_vs_germany_phase_with_orders, mock_adjudication_data_basic)

        assert self._ledger(italy) == ([CommitmentEvent.NMR], -2, -2)

    @pytest.mark.django_db
    def test_entering_civil_disorder_debits_ten_on_top_of_the_nmr(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)
        self._add_previous_nmr(italy_vs_germany_phase_with_orders, italy)
        Order.objects.filter(phase_state__member=italy).delete()

        self._resolve(italy_vs_germany_phase_with_orders, mock_adjudication_data_basic)

        assert self._ledger(italy) == (
            [CommitmentEvent.NMR, CommitmentEvent.CIVIL_DISORDER],
            -12,
            -12,
        )

    @pytest.mark.django_db
    def test_civil_disorder_is_recorded_when_it_abandons_the_game(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic
    ):
        phase = italy_vs_germany_phase_with_orders
        italy, germany = self._rate(phase)
        self._add_previous_nmr(phase, italy)
        phase.game.phases.get(ordinal=phase.ordinal - 1).phase_states.create(
            member=germany,
            has_possible_orders=True,
            orders_outcome=PhaseState.OrdersOutcome.NMR,
        )
        Order.objects.filter(phase_state__phase=phase).delete()

        self._resolve(phase, mock_adjudication_data_basic)

        phase.game.refresh_from_db()
        assert phase.game.status == GameStatus.ABANDONED
        assert self._ledger(italy) == (
            [CommitmentEvent.NMR, CommitmentEvent.CIVIL_DISORDER],
            -12,
            -12,
        )
        assert self._ledger(germany) == (
            [CommitmentEvent.NMR, CommitmentEvent.CIVIL_DISORDER],
            -12,
            -12,
        )

    @pytest.mark.django_db
    def test_player_eliminated_as_they_enter_civil_disorder_is_only_debited_the_nmr(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)
        self._add_previous_nmr(italy_vs_germany_phase_with_orders, italy)
        Order.objects.filter(phase_state__member=italy).delete()
        adjudication_data = {
            **mock_adjudication_data_basic,
            "units": [
                u
                for u in mock_adjudication_data_basic["units"]
                if u["nation"] != "Italy"
            ],
            "supply_centers": [
                sc
                for sc in mock_adjudication_data_basic["supply_centers"]
                if sc["nation"] != "Italy"
            ],
            "resolutions": [
                r
                for r in mock_adjudication_data_basic["resolutions"]
                if r["province"] != "ven"
            ],
        }

        self._resolve(italy_vs_germany_phase_with_orders, adjudication_data)

        assert self._ledger(italy) == ([CommitmentEvent.NMR], -2, -2)

    @pytest.mark.django_db
    def test_player_already_in_civil_disorder_is_not_debited_again(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)
        Order.objects.filter(phase_state__member=italy).delete()
        Member.objects.filter(id=italy.id).update(civil_disorder_at=timezone.now())

        self._resolve(italy_vs_germany_phase_with_orders, mock_adjudication_data_basic)

        assert self._ledger(italy) == ([], 0, 0)

    @pytest.mark.django_db
    def test_reclaimed_player_who_misses_again_is_debited_again(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)
        self._add_previous_nmr(italy_vs_germany_phase_with_orders, italy)
        Order.objects.filter(phase_state__member=italy).delete()
        Member.objects.filter(id=italy.id).update(civil_disorder_at=timezone.now())
        italy.refresh_from_db()
        Member.objects.reclaim_seat(italy)

        self._resolve(italy_vs_germany_phase_with_orders, mock_adjudication_data_basic)

        italy.refresh_from_db()
        assert italy.civil_disorder is True
        assert self._ledger(italy) == (
            [CommitmentEvent.NMR, CommitmentEvent.CIVIL_DISORDER],
            -12,
            -12,
        )

    @pytest.mark.django_db
    def test_civil_disorder_square_stays_after_the_seat_is_taken_over(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
        tertiary_user,
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)
        self._add_previous_nmr(italy_vs_germany_phase_with_orders, italy)
        Order.objects.filter(phase_state__member=italy).delete()
        self._resolve(italy_vs_germany_phase_with_orders, mock_adjudication_data_basic)
        italy.refresh_from_db()

        Member.objects.hand_over_seat(italy, tertiary_user)

        assert self._ledger(italy) == (
            [CommitmentEvent.NMR, CommitmentEvent.CIVIL_DISORDER],
            -12,
            -12,
        )

    @pytest.mark.django_db
    @pytest.mark.parametrize("excluded", ["private", "sandbox"])
    def test_private_and_sandbox_games_are_not_recorded(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic, excluded
    ):
        phase = italy_vs_germany_phase_with_orders
        italy, germany = self._rate(phase)
        Game.objects.filter(id=phase.game_id).update(**{excluded: True})
        phase.game.refresh_from_db()

        self._resolve(phase, mock_adjudication_data_basic)

        assert self._ledger(italy) == ([], 0, 0)

    @pytest.mark.django_db
    def test_bot_players_are_not_recorded(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic, bot_user
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)
        Member.objects.filter(id=germany.id).update(user=bot_user)

        self._resolve(italy_vs_germany_phase_with_orders, mock_adjudication_data_basic)

        assert self._ledger(germany) == ([], 0, 0)
        assert self._ledger(italy) == ([], 0, 0)

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "departure", ["civil_disorder_at", "withdrawn_at", "eliminated_at"]
    )
    def test_phase_with_no_other_human_playing_is_not_recorded(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
        departure,
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)
        Member.objects.filter(id=germany.id).update(**{departure: timezone.now()})
        Order.objects.filter(phase_state__member=italy).delete()

        self._resolve(italy_vs_germany_phase_with_orders, mock_adjudication_data_basic)

        assert self._ledger(italy) == ([], 0, 0)

    @pytest.mark.django_db
    def test_civil_disorder_with_no_other_human_playing_records_against_bots_only(
        self, italy_vs_germany_phase_with_orders, mock_adjudication_data_basic
    ):
        phase = italy_vs_germany_phase_with_orders
        italy, germany = self._rate(phase)
        Member.objects.filter(id=germany.id).update(withdrawn_at=timezone.now())
        self._add_previous_nmr(phase, italy)
        Order.objects.filter(phase_state__member=italy).delete()

        self._resolve(phase, mock_adjudication_data_basic)

        assert self._ledger(italy) == ([CommitmentEvent.AGAINST_BOTS_ONLY], 0, 0)

    @pytest.mark.django_db
    def test_total_sums_squares_across_games(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
        primary_user,
    ):
        italy, germany = self._rate(italy_vs_germany_phase_with_orders)
        other_game = Game.objects.create(
            variant=italy.game.variant, name="Other Game", status=GameStatus.ACTIVE
        )
        other_member = other_game.members.create(user=primary_user, nation=italy.nation)
        CommitmentEntry.objects.create(member=other_member, kind=CommitmentEvent.NMR)
        CommitmentEntry.objects.create(
            member=other_member, kind=CommitmentEvent.CIVIL_DISORDER
        )

        self._resolve(italy_vs_germany_phase_with_orders, mock_adjudication_data_basic)

        assert self._ledger(italy) == ([CommitmentEvent.SUBMITTED], 1, -11)
        assert self._ledger(other_member) == (
            [CommitmentEvent.NMR, CommitmentEvent.CIVIL_DISORDER],
            -12,
            -11,
        )


class TestPhaseDurationByPhaseType:

    @pytest.mark.django_db
    def test_phase_resolution_uses_retreat_duration_for_retreat_phase(
        self,
        primary_user,
        classical_variant,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        from common.constants import MovementPhaseDuration
        from member.models import Member

        game = Game.objects.create(
            name="Retreat Duration Test",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
            deadline_mode=DeadlineMode.DURATION,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            retreat_phase_duration=MovementPhaseDuration.TWELVE_HOURS,
        )

        member = Member.objects.create(
            nation=classical_england_nation,
            user=primary_user,
            game=game,
        )

        movement_phase = Phase.objects.create(
            game=game,
            variant=classical_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.ACTIVE,
        )
        movement_phase.phase_states.create(
            member=member, orders_confirmed=True, has_possible_orders=True
        )
        movement_phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_edinburgh_province,
        )
        movement_phase.supply_centers.create(
            nation=classical_england_nation, province=classical_edinburgh_province
        )

        adjudication_data = {
            "season": "Spring",
            "year": 1901,
            "type": PhaseType.RETREAT,
            "options": {},
            "resolutions": [],
            "supply_centers": [{"province": "Edi", "nation": "England"}],
            "units": [{"type": UnitType.FLEET, "nation": "England", "province": "Edi"}],
        }

        now = timezone.now()
        new_phase = Phase.objects.create_from_adjudication_data(
            movement_phase, adjudication_data
        )

        expected_seconds = 12 * 60 * 60
        actual_seconds = (new_phase.scheduled_resolution - now).total_seconds()
        assert abs(actual_seconds - expected_seconds) < 5

    @pytest.mark.django_db
    def test_phase_resolution_uses_movement_duration_for_movement_phase(
        self,
        primary_user,
        classical_variant,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        from common.constants import MovementPhaseDuration
        from member.models import Member

        game = Game.objects.create(
            name="Movement Duration Test",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
            deadline_mode=DeadlineMode.DURATION,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            retreat_phase_duration=MovementPhaseDuration.TWELVE_HOURS,
        )

        member = Member.objects.create(
            nation=classical_england_nation,
            user=primary_user,
            game=game,
        )

        prev_phase = Phase.objects.create(
            game=game,
            variant=classical_variant,
            season="Fall",
            year=1901,
            type=PhaseType.ADJUSTMENT,
            ordinal=1,
            status=PhaseStatus.ACTIVE,
        )
        prev_phase.phase_states.create(
            member=member, orders_confirmed=True, has_possible_orders=True
        )
        prev_phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_edinburgh_province,
        )
        prev_phase.supply_centers.create(
            nation=classical_england_nation, province=classical_edinburgh_province
        )

        adjudication_data = {
            "season": "Spring",
            "year": 1902,
            "type": PhaseType.MOVEMENT,
            "options": {},
            "resolutions": [],
            "supply_centers": [{"province": "Edi", "nation": "England"}],
            "units": [{"type": UnitType.FLEET, "nation": "England", "province": "Edi"}],
        }

        now = timezone.now()
        new_phase = Phase.objects.create_from_adjudication_data(
            prev_phase, adjudication_data
        )

        expected_seconds = 24 * 60 * 60
        actual_seconds = (new_phase.scheduled_resolution - now).total_seconds()
        assert abs(actual_seconds - expected_seconds) < 5

    @pytest.mark.django_db
    def test_phase_resolution_retreat_duration_fallback(
        self,
        primary_user,
        classical_variant,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        from common.constants import MovementPhaseDuration
        from member.models import Member

        game = Game.objects.create(
            name="Fallback Duration Test",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
            deadline_mode=DeadlineMode.DURATION,
            movement_phase_duration=MovementPhaseDuration.FORTY_EIGHT_HOURS,
            retreat_phase_duration=None,
        )

        member = Member.objects.create(
            nation=classical_england_nation,
            user=primary_user,
            game=game,
        )

        movement_phase = Phase.objects.create(
            game=game,
            variant=classical_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.ACTIVE,
        )
        movement_phase.phase_states.create(
            member=member, orders_confirmed=True, has_possible_orders=True
        )
        movement_phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_edinburgh_province,
        )
        movement_phase.supply_centers.create(
            nation=classical_england_nation, province=classical_edinburgh_province
        )

        adjudication_data = {
            "season": "Spring",
            "year": 1901,
            "type": PhaseType.RETREAT,
            "options": {},
            "resolutions": [],
            "supply_centers": [{"province": "Edi", "nation": "England"}],
            "units": [{"type": UnitType.FLEET, "nation": "England", "province": "Edi"}],
        }

        now = timezone.now()
        new_phase = Phase.objects.create_from_adjudication_data(
            movement_phase, adjudication_data
        )

        expected_seconds = 48 * 60 * 60
        actual_seconds = (new_phase.scheduled_resolution - now).total_seconds()
        assert abs(actual_seconds - expected_seconds) < 5


class TestPhaseToCanonicalGameState:

    def _game_with_members(self, variant, primary_user, secondary_user):
        game = Game.objects.create(
            name="Converter Test Game", variant=variant, status=GameStatus.ACTIVE
        )
        england = Member.objects.create(
            game=game,
            user=primary_user,
            nation=Nation.objects.get(name="England", variant=variant),
        )
        france = Member.objects.create(
            game=game,
            user=secondary_user,
            nation=Nation.objects.get(name="France", variant=variant),
        )
        return game, england, france

    @pytest.mark.django_db
    def test_movement_phase_round_trips(
        self, classical_variant, primary_user, secondary_user
    ):
        game, england, france = self._game_with_members(
            classical_variant, primary_user, secondary_user
        )
        provinces = {p.province_id: p for p in classical_variant.provinces.all()}
        phase = Phase.objects.create(
            game=game,
            variant=classical_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            status=PhaseStatus.ACTIVE,
            ordinal=1,
        )
        phase.units.create(
            type=UnitType.FLEET, nation=england.nation, province=provinces["edi"]
        )
        phase.units.create(
            type=UnitType.ARMY, nation=england.nation, province=provinces["lon"]
        )
        phase.units.create(
            type=UnitType.ARMY, nation=england.nation, province=provinces["yor"]
        )
        phase.units.create(
            type=UnitType.FLEET, nation=france.nation, province=provinces["bre"]
        )
        phase.units.create(
            type=UnitType.ARMY, nation=france.nation, province=provinces["par"]
        )
        phase.units.create(
            type=UnitType.FLEET, nation=france.nation, province=provinces["mar"]
        )

        for province_id in ("edi", "lon"):
            phase.supply_centers.create(
                nation=england.nation, province=provinces[province_id]
            )
        for province_id in ("bre", "par", "mar"):
            phase.supply_centers.create(
                nation=france.nation, province=provinces[province_id]
            )

        england_state = phase.phase_states.create(member=england)
        france_state = phase.phase_states.create(member=france)
        england_state.orders.create(
            source=provinces["edi"], order_type=OrderType.MOVE, target=provinces["nth"]
        )
        england_state.orders.create(source=provinces["lon"], order_type=OrderType.HOLD)
        england_state.orders.create(
            source=provinces["yor"],
            order_type=OrderType.SUPPORT,
            aux=provinces["edi"],
            target=provinces["nth"],
        )
        france_state.orders.create(
            source=provinces["bre"],
            order_type=OrderType.CONVOY,
            aux=provinces["par"],
            target=provinces["lon"],
        )
        france_state.orders.create(
            source=provinces["par"],
            order_type=OrderType.MOVE_VIA_CONVOY,
            target=provinces["lon"],
        )
        france_state.orders.create(
            source=provinces["mar"],
            order_type=OrderType.MOVE,
            target=provinces["spa"],
            named_coast=provinces["spa/sc"],
        )

        data = phase_to_canonical_game_state(phase)
        domain_variant = deserialize_variant(
            variant_to_canonical_dict(classical_variant)
        )
        deserialize_game_state(data, domain_variant)

        assert data["phase"] == {"season": "Spring", "year": 1901, "type": "Movement"}
        assert len(data["units"]) == 6
        assert len(data["supplyCenters"]) == 5

        orders_by_source = {o["source"]: o for o in data["orders"]}
        # MoveViaConvoy collapses to a Move carrying viaConvoy.
        assert orders_by_source["par"]["orderType"] == "Move"
        assert orders_by_source["par"]["viaConvoy"] is True
        assert orders_by_source["edi"]["viaConvoy"] is False
        # A named-coast move addresses the coast as its target.
        assert orders_by_source["mar"]["target"] == "spa/sc"

    @pytest.mark.django_db
    def test_retreat_phase_round_trips(
        self, classical_variant, primary_user, secondary_user
    ):
        game, england, france = self._game_with_members(
            classical_variant, primary_user, secondary_user
        )
        provinces = {p.province_id: p for p in classical_variant.provinces.all()}
        phase = Phase.objects.create(
            game=game,
            variant=classical_variant,
            season="Spring",
            year=1901,
            type=PhaseType.RETREAT,
            status=PhaseStatus.ACTIVE,
            ordinal=1,
        )
        phase.units.create(
            type=UnitType.ARMY, nation=france.nation, province=provinces["wal"]
        )
        phase.units.create(
            type=UnitType.ARMY,
            nation=england.nation,
            province=provinces["lon"],
            dislodged=True,
            dislodged_from=provinces["wal"],
        )
        # A unit dislodged by a convoyed army has no recorded dislodger.
        phase.units.create(
            type=UnitType.ARMY,
            nation=france.nation,
            province=provinces["lvp"],
            dislodged=True,
        )

        phase.supply_centers.create(nation=england.nation, province=provinces["lon"])
        phase.supply_centers.create(nation=france.nation, province=provinces["lvp"])

        england_state = phase.phase_states.create(member=england)
        france_state = phase.phase_states.create(member=france)
        # Django records a retreat as a Move order in a retreat phase.
        england_state.orders.create(
            source=provinces["lon"], order_type=OrderType.MOVE, target=provinces["yor"]
        )
        france_state.orders.create(
            source=provinces["lvp"], order_type=OrderType.DISBAND
        )

        data = phase_to_canonical_game_state(phase)
        domain_variant = deserialize_variant(
            variant_to_canonical_dict(classical_variant)
        )
        deserialize_game_state(data, domain_variant)

        units_by_location = {u["location"]: u for u in data["units"]}
        assert units_by_location["lon"]["dislodged"] is True
        assert units_by_location["lon"]["dislodgedFrom"] == "wal"
        assert units_by_location["lvp"]["dislodgedFrom"] is None
        assert units_by_location["wal"]["dislodged"] is False

        orders_by_source = {o["source"]: o for o in data["orders"]}
        assert orders_by_source["lon"]["orderType"] == "Retreat"
        assert orders_by_source["lvp"]["orderType"] == "Disband"

    @pytest.mark.django_db
    def test_adjustment_phase_round_trips(
        self, classical_variant, primary_user, secondary_user
    ):
        game, england, france = self._game_with_members(
            classical_variant, primary_user, secondary_user
        )
        provinces = {p.province_id: p for p in classical_variant.provinces.all()}
        phase = Phase.objects.create(
            game=game,
            variant=classical_variant,
            season="Fall",
            year=1901,
            type=PhaseType.ADJUSTMENT,
            status=PhaseStatus.ACTIVE,
            ordinal=1,
        )
        phase.units.create(
            type=UnitType.FLEET, nation=england.nation, province=provinces["lon"]
        )
        phase.units.create(
            type=UnitType.ARMY, nation=france.nation, province=provinces["par"]
        )

        for province_id in ("lon", "edi"):
            phase.supply_centers.create(
                nation=england.nation, province=provinces[province_id]
            )
        for province_id in ("par", "bre", "mar"):
            phase.supply_centers.create(
                nation=france.nation, province=provinces[province_id]
            )

        england_state = phase.phase_states.create(member=england)
        france_state = phase.phase_states.create(member=france)
        england_state.orders.create(
            source=provinces["edi"], order_type=OrderType.BUILD, unit_type=UnitType.ARMY
        )
        england_state.orders.create(
            source=provinces["stp"],
            order_type=OrderType.BUILD,
            unit_type=UnitType.FLEET,
            named_coast=provinces["stp/nc"],
        )
        france_state.orders.create(
            source=provinces["par"], order_type=OrderType.DISBAND
        )

        data = phase_to_canonical_game_state(phase)
        domain_variant = deserialize_variant(
            variant_to_canonical_dict(classical_variant)
        )
        deserialize_game_state(data, domain_variant)

        assert data["phase"] == {"season": "Fall", "year": 1901, "type": "Adjustment"}
        orders_by_unit_type = {
            o["unitType"]: o for o in data["orders"] if o["orderType"] == "Build"
        }
        # A fleet build on a multi-coast province addresses the coast as its source.
        assert orders_by_unit_type["Fleet"]["source"] == "stp/nc"
        assert orders_by_unit_type["Army"]["source"] == "edi"

    @pytest.mark.django_db
    def test_contested_provinces_round_trip(
        self, classical_variant, primary_user, secondary_user
    ):
        game, england, france = self._game_with_members(
            classical_variant, primary_user, secondary_user
        )
        provinces = {p.province_id: p for p in classical_variant.provinces.all()}
        phase = Phase.objects.create(
            game=game,
            variant=classical_variant,
            season="Spring",
            year=1901,
            type=PhaseType.RETREAT,
            status=PhaseStatus.ACTIVE,
            ordinal=1,
            contested_provinces=["bur", "ruh"],
        )
        phase.units.create(
            type=UnitType.ARMY, nation=france.nation, province=provinces["wal"]
        )
        phase.units.create(
            type=UnitType.ARMY,
            nation=england.nation,
            province=provinces["lon"],
            dislodged=True,
            dislodged_from=provinces["wal"],
        )
        phase.supply_centers.create(nation=england.nation, province=provinces["lon"])

        data = phase_to_canonical_game_state(phase)
        domain_variant = deserialize_variant(
            variant_to_canonical_dict(classical_variant)
        )
        state = deserialize_game_state(data, domain_variant)

        assert data["contestedProvinces"] == ["bur", "ruh"]
        assert state.contested_provinces == ("bur", "ruh")


class TestPhaseToCanonicalGameStatePerformance:

    def _game_with_members(self, variant, primary_user, secondary_user):
        game = Game.objects.create(
            name="Converter Perf Game", variant=variant, status=GameStatus.ACTIVE
        )
        england = Member.objects.create(
            game=game,
            user=primary_user,
            nation=Nation.objects.get(name="England", variant=variant),
        )
        france = Member.objects.create(
            game=game,
            user=secondary_user,
            nation=Nation.objects.get(name="France", variant=variant),
        )
        return game, england, france

    def _build_phase(self, variant, game, england, france, units_per_nation):
        provinces = [
            p
            for p in variant.provinces.all().order_by("province_id")
            if p.type != ProvinceType.NAMED_COAST
        ]
        phase = Phase.objects.create(
            game=game,
            variant=variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            status=PhaseStatus.ACTIVE,
            ordinal=1,
        )
        england_state = phase.phase_states.create(member=england)
        france_state = phase.phase_states.create(member=france)
        assignments = [
            (england.nation, england_state, provinces[:units_per_nation]),
            (
                france.nation,
                france_state,
                provinces[units_per_nation : units_per_nation * 2],
            ),
        ]
        for nation, phase_state, nation_provinces in assignments:
            for province in nation_provinces:
                phase.units.create(type=UnitType.ARMY, nation=nation, province=province)
                phase.supply_centers.create(nation=nation, province=province)
                phase_state.orders.create(source=province, order_type=OrderType.HOLD)
        return phase

    def _count_queries(self, phase):
        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            phase_to_canonical_game_state(phase)
        return len(connection.queries)

    @pytest.mark.django_db
    def test_query_count_small_game(
        self, classical_variant, primary_user, secondary_user
    ):
        game, england, france = self._game_with_members(
            classical_variant, primary_user, secondary_user
        )
        phase = self._build_phase(classical_variant, game, england, france, 3)

        assert self._count_queries(phase) == 21

    @pytest.mark.django_db
    def test_query_count_does_not_scale_with_units_and_orders(
        self, classical_variant, primary_user, secondary_user
    ):
        game, england, france = self._game_with_members(
            classical_variant, primary_user, secondary_user
        )
        small_phase = self._build_phase(classical_variant, game, england, france, 3)
        small_count = self._count_queries(small_phase)

        large_game, large_england, large_france = self._game_with_members(
            classical_variant, primary_user, secondary_user
        )
        large_phase = self._build_phase(
            classical_variant, large_game, large_england, large_france, 15
        )
        large_count = self._count_queries(large_phase)

        assert small_count == large_count


class TestSendDeadlineWarning:

    @pytest.mark.django_db
    def test_adjustment_forced_full_disband_gets_no_warning(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        phase.type = PhaseType.ADJUSTMENT
        phase.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_fixed_time_all_orders_not_confirmed_no_notification(
        self,
        deadline_warning_game_factory,
        add_italy_germany_units,
        italy_vs_germany_venice_province,
        italy_vs_germany_kiel_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        add_italy_germany_units(phase)
        italy_ps = phase.phase_states.create(member=italy, has_possible_orders=True)
        germany_ps = phase.phase_states.create(member=germany, has_possible_orders=True)
        italy_ps.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        germany_ps.orders.create(
            source=italy_vs_germany_kiel_province, order_type=OrderType.HOLD
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_fixed_time_all_orders_confirmed_no_notification(
        self,
        deadline_warning_game_factory,
        add_italy_germany_units,
        italy_vs_germany_venice_province,
        italy_vs_germany_kiel_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        add_italy_germany_units(phase)
        italy_ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=True
        )
        germany_ps = phase.phase_states.create(
            member=germany, has_possible_orders=True, orders_confirmed=True
        )
        italy_ps.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        germany_ps.orders.create(
            source=italy_vs_germany_kiel_province, order_type=OrderType.HOLD
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_fixed_time_confirmed_no_orders_no_notification(
        self,
        deadline_warning_game_factory,
        add_italy_germany_units,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        add_italy_germany_units(phase)
        phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=True
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_fixed_time_confirmed_some_orders_no_notification(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        italy_ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=True
        )
        italy_ps.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_fixed_time_some_orders_sends_partial_notification(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        italy_ps = phase.phase_states.create(member=italy, has_possible_orders=True)
        italy_ps.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert call_kwargs["title"] == game.name
        assert "1/2" in call_kwargs["body"]
        assert "orders incomplete" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_fixed_time_no_orders_sends_no_orders_notification(
        self,
        deadline_warning_game_factory,
        add_italy_germany_units,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        add_italy_germany_units(phase)
        phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "no orders given" in call_kwargs["body"]
        assert "stop waiting for you" in call_kwargs["body"]

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "deadline_mode, orders_to_give",
        [
            (DeadlineMode.FIXED_TIME, 0),
            (DeadlineMode.FIXED_TIME, 1),
            (DeadlineMode.DURATION, 0),
            (DeadlineMode.DURATION, 1),
            (DeadlineMode.DURATION, 2),
        ],
    )
    def test_warning_body_states_no_time_figure(
        self,
        deadline_mode,
        orders_to_give,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            deadline_mode, now + timedelta(minutes=10)
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        italy_ps = phase.phase_states.create(member=italy, has_possible_orders=True)
        for province in [
            italy_vs_germany_venice_province,
            italy_vs_germany_rome_province,
        ][:orders_to_give]:
            italy_ps.orders.create(source=province, order_type=OrderType.HOLD)

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        body = mock_send_notification_to_users.call_args.kwargs["body"]
        for fragment in ["hour", "minute", "remaining", "less than"]:
            assert fragment not in body

    @pytest.mark.django_db
    def test_warning_after_an_extended_deadline_names_the_extension(
        self,
        deadline_warning_game_factory,
        add_italy_germany_units,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now + timedelta(minutes=10)
        )
        add_italy_germany_units(phase)
        phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects.send_deadline_warning(phase.id)

        phase.scheduled_resolution = now + timedelta(minutes=30)
        phase.save()

        Phase.objects.send_deadline_warning(phase.id)

        assert mock_send_notification_to_users.call_count == 2
        first, second = [
            call.kwargs["body"]
            for call in mock_send_notification_to_users.call_args_list
        ]
        assert first.startswith("Deadline approaching - no orders given.")
        assert second.startswith(
            "The deadline has been extended - still no orders given."
        )

    @pytest.mark.django_db
    def test_warning_after_an_extended_deadline_reports_partial_orders(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now + timedelta(minutes=10)
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        italy_ps = phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects.send_deadline_warning(phase.id)

        italy_ps.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )
        phase.scheduled_resolution = now + timedelta(minutes=30)
        phase.save()

        Phase.objects.send_deadline_warning(phase.id)

        body = mock_send_notification_to_users.call_args.kwargs["body"]
        assert body.startswith(
            "The deadline has been extended - orders still incomplete."
        )
        assert "1/2" in body

    @pytest.mark.django_db
    def test_duration_confirmed_no_notification(
        self,
        deadline_warning_game_factory,
        add_italy_germany_units,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now + timedelta(minutes=10)
        )
        add_italy_germany_units(phase)
        phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=True
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_duration_all_orders_unconfirmed_sends_ready_notification(
        self,
        deadline_warning_game_factory,
        add_italy_germany_units,
        italy_vs_germany_venice_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now + timedelta(minutes=10)
        )
        add_italy_germany_units(phase)
        italy_ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )
        italy_ps.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert call_kwargs["title"] == game.name
        assert "orders ready" in call_kwargs["body"]
        assert "waiting confirmation" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_duration_some_orders_unconfirmed_sends_partial_notification(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now + timedelta(minutes=10)
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        italy_ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )
        italy_ps.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "1/2" in call_kwargs["body"]
        assert "orders incomplete" in call_kwargs["body"]
        assert "standing orders will execute" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_duration_no_orders_sends_no_orders_notification(
        self,
        deadline_warning_game_factory,
        add_italy_germany_units,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now + timedelta(minutes=10)
        )
        add_italy_germany_units(phase)
        phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "no orders given" in call_kwargs["body"]
        assert "stop waiting for you" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_marker_set_to_scheduled_resolution_after_send(
        self,
        deadline_warning_game_factory,
        add_italy_germany_units,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now + timedelta(minutes=10)
        )
        add_italy_germany_units(phase)
        ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )

        Phase.objects.send_deadline_warning(phase.id)

        ps.refresh_from_db()
        assert ps.deadline_warning_sent_for == phase.scheduled_resolution

    @pytest.mark.django_db
    def test_fixed_time_no_orders_with_extensions_shows_extension_message(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        italy.nmr_extensions_remaining = 2
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects.send_deadline_warning(phase.id)

        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "deadline will extend" in call_kwargs["body"]
        assert "lose an extension" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_fixed_time_no_orders_no_extensions_shows_stop_waiting_message(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects.send_deadline_warning(phase.id)

        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "stop waiting for you" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_duration_no_orders_with_extensions_shows_extension_message(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now + timedelta(minutes=10)
        )
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )

        Phase.objects.send_deadline_warning(phase.id)

        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "deadline will extend" in call_kwargs["body"]
        assert "lose an extension" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_duration_no_orders_no_extensions_shows_stop_waiting_message(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now + timedelta(minutes=10)
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )

        Phase.objects.send_deadline_warning(phase.id)

        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "stop waiting for you" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_no_notification_when_member_has_no_units_in_movement_phase(
        self,
        deadline_warning_game_factory,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now + timedelta(minutes=10)
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_no_notification_when_adjustment_phase_has_zero_net_builds(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        primary_user,
        secondary_user,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game = Game.objects.create(
            name="Adjustment Zero Test",
            variant=italy_vs_germany_variant,
            deadline_mode=DeadlineMode.FIXED_TIME,
            movement_phase_duration="24h",
        )
        italy = game.members.create(
            nation=italy_vs_germany_italy_nation, user=primary_user
        )
        phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.ADJUSTMENT,
            ordinal=1,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=now + timedelta(minutes=10),
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_venice_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_retreat_phase_denominator_is_dislodged_units_not_all_units(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        primary_user,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game = Game.objects.create(
            name="Retreat Denominator Test",
            variant=italy_vs_germany_variant,
            deadline_mode=DeadlineMode.DURATION,
            movement_phase_duration="24h",
        )
        italy = game.members.create(
            nation=italy_vs_germany_italy_nation, user=primary_user
        )
        phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.RETREAT,
            ordinal=1,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=now + timedelta(minutes=10),
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        dislodged_unit = phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
            dislodged=True,
        )
        italy_ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )
        italy_ps.orders.create(
            source=dislodged_unit.province,
            order_type=OrderType.MOVE,
            target=italy_vs_germany_rome_province,
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "orders ready" in call_kwargs["body"]
        assert "waiting confirmation" in call_kwargs["body"]
        assert "1/2" not in call_kwargs["body"]

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "deadline_mode, orders_to_give, expected_fragment",
        [
            (DeadlineMode.FIXED_TIME, 1, "1/2 units have an order"),
            (DeadlineMode.DURATION, 1, "1/2 units have an order"),
            (DeadlineMode.DURATION, 2, "orders ready"),
        ],
    )
    def test_adjustment_phase_denominator_is_capped_by_buildable_provinces(
        self,
        deadline_mode,
        orders_to_give,
        expected_fragment,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        italy_vs_germany_naples_province,
        primary_user,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game = Game.objects.create(
            name="Adjustment Build Cap Test",
            variant=italy_vs_germany_variant,
            deadline_mode=deadline_mode,
            movement_phase_duration="24h",
        )
        italy = game.members.create(
            nation=italy_vs_germany_italy_nation, user=primary_user
        )
        phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.ADJUSTMENT,
            ordinal=1,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=now + timedelta(minutes=10),
            options={"Italy": {"rom": {}, "nap": {}}},
        )
        phase.supply_centers.create(
            province=italy_vs_germany_venice_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_rome_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_naples_province,
            nation=italy_vs_germany_italy_nation,
        )
        italy_ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )
        for province in [
            italy_vs_germany_rome_province,
            italy_vs_germany_naples_province,
        ][:orders_to_give]:
            italy_ps.orders.create(source=province, order_type=OrderType.BUILD)

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        body = mock_send_notification_to_users.call_args.kwargs["body"]
        assert expected_fragment in body
        assert "/3" not in body

    @pytest.mark.django_db
    def test_adjustment_phase_with_every_buildable_province_ordered_gets_no_fixed_time_warning(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        italy_vs_germany_naples_province,
        primary_user,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game = Game.objects.create(
            name="Adjustment Build Cap Fixed Time Test",
            variant=italy_vs_germany_variant,
            deadline_mode=DeadlineMode.FIXED_TIME,
            movement_phase_duration="24h",
        )
        italy = game.members.create(
            nation=italy_vs_germany_italy_nation, user=primary_user
        )
        phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.ADJUSTMENT,
            ordinal=1,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=now + timedelta(minutes=10),
            options={"Italy": {"rom": {}, "nap": {}}},
        )
        phase.supply_centers.create(
            province=italy_vs_germany_venice_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_rome_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_naples_province,
            nation=italy_vs_germany_italy_nation,
        )
        italy_ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )
        italy_ps.orders.create(
            source=italy_vs_germany_rome_province, order_type=OrderType.BUILD
        )
        italy_ps.orders.create(
            source=italy_vs_germany_naples_province, order_type=OrderType.BUILD
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_adjustment_phase_no_orders_omits_stop_waiting_framing(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        primary_user,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game = Game.objects.create(
            name="Adjustment Optional Build Test",
            variant=italy_vs_germany_variant,
            deadline_mode=DeadlineMode.DURATION,
            movement_phase_duration="24h",
        )
        italy = game.members.create(
            nation=italy_vs_germany_italy_nation, user=primary_user
        )
        phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.ADJUSTMENT,
            options={"Italy": {"rom": {}}},
            ordinal=1,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=now + timedelta(minutes=10),
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_venice_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_rome_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "no orders given" in call_kwargs["body"]
        assert "stop waiting for you" not in call_kwargs["body"]
        assert "adjustments will be made automatically" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_adjustment_phase_no_orders_with_extensions_shows_extension_message(
        self,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
        primary_user,
        mock_send_notification_to_users,
    ):
        now = timezone.now()
        game = Game.objects.create(
            name="Adjustment Extension Test",
            variant=italy_vs_germany_variant,
            deadline_mode=DeadlineMode.DURATION,
            movement_phase_duration="24h",
        )
        italy = game.members.create(
            nation=italy_vs_germany_italy_nation, user=primary_user
        )
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.ADJUSTMENT,
            options={"Italy": {"rom": {}}},
            ordinal=1,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=now + timedelta(minutes=10),
        )
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_venice_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_rome_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )

        Phase.objects.send_deadline_warning(phase.id)

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args.kwargs
        assert "deadline will extend" in call_kwargs["body"]
        assert "lose an extension" in call_kwargs["body"]
        assert "adjustments will be made automatically" not in call_kwargs["body"]


class TestNMRExtensionsFixedTime:

    @pytest.mark.django_db
    def test_fixed_time_no_orders_applies_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now - timedelta(minutes=1)
        )
        game.movement_frequency = PhaseFrequency.EVERY_2_DAYS
        game.fixed_deadline_time = time(12, 0)
        game.fixed_deadline_timezone = "UTC"
        game.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is not None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 0
        phase.refresh_from_db()
        assert phase.scheduled_resolution > now + timedelta(hours=24)

    @pytest.mark.django_db
    def test_player_whose_extension_is_used_is_told_once(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now - timedelta(minutes=1)
        )
        game.movement_frequency = PhaseFrequency.EVERY_2_DAYS
        game.fixed_deadline_time = time(12, 0)
        game.fixed_deadline_timezone = "UTC"
        game.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        Phase.objects._apply_nmr_extensions(phase)

        italy_events = set(
            Notification.objects.filter(recipient=italy.user).values_list(
                "event_type", flat=True
            )
        )
        germany_events = set(
            Notification.objects.filter(recipient=germany.user).values_list(
                "event_type", flat=True
            )
        )
        assert italy_events == {"nmr_extension_used"}
        assert germany_events == {"nmr_extension_applied"}

    @pytest.mark.django_db
    def test_fixed_time_orders_submitted_unconfirmed_skips_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now - timedelta(minutes=1)
        )
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        ps = phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=False
        )
        ps.orders.create(
            source=italy_vs_germany_venice_province, order_type=OrderType.HOLD
        )

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 1

    @pytest.mark.django_db
    def test_fixed_time_confirmed_with_no_orders_skips_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now - timedelta(minutes=1)
        )
        game.movement_frequency = PhaseFrequency.EVERY_2_DAYS
        game.fixed_deadline_time = time(12, 0)
        game.fixed_deadline_timezone = "UTC"
        game.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=True
        )

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 1

    @pytest.mark.django_db
    def test_fixed_time_civil_disorder_member_does_not_consume_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.FIXED_TIME, now - timedelta(minutes=1)
        )
        game.movement_frequency = PhaseFrequency.EVERY_2_DAYS
        game.fixed_deadline_time = time(12, 0)
        game.fixed_deadline_timezone = "UTC"
        game.save()
        italy.nmr_extensions_remaining = 1
        italy.civil_disorder_at = timezone.now()
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(
            member=italy, has_possible_orders=True, orders_confirmed=True
        )

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 1


class TestNMRExtensionsNothingToOrder:

    @pytest.mark.django_db
    def test_movement_phase_with_no_units_does_not_consume_extension(
        self,
        deadline_warning_game_factory,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now - timedelta(minutes=1)
        )
        game.movement_phase_duration = "48 hours"
        game.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 1
        phase.refresh_from_db()
        assert phase.scheduled_resolution == now - timedelta(minutes=1)

    @pytest.mark.django_db
    def test_adjustment_phase_with_balanced_supply_centers_does_not_consume_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now - timedelta(minutes=1)
        )
        game.movement_phase_duration = "48 hours"
        game.save()
        phase.type = PhaseType.ADJUSTMENT
        phase.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_rome_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 1
        phase.refresh_from_db()
        assert phase.scheduled_resolution == now - timedelta(minutes=1)

    @pytest.mark.django_db
    def test_adjustment_phase_with_no_units_and_no_supply_centers_does_not_consume_extension(
        self,
        deadline_warning_game_factory,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now - timedelta(minutes=1)
        )
        game.movement_phase_duration = "48 hours"
        game.save()
        phase.type = PhaseType.ADJUSTMENT
        phase.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 1

    @pytest.mark.django_db
    def test_adjustment_phase_with_build_available_consumes_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_rome_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now - timedelta(minutes=1)
        )
        game.movement_phase_duration = "48 hours"
        game.save()
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {"Italy": {"rom": {}}}
        phase.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.supply_centers.create(
            province=italy_vs_germany_rome_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is not None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 0
        phase.refresh_from_db()
        assert phase.scheduled_resolution > now

    @pytest.mark.django_db
    def test_retreat_phase_with_no_dislodged_units_does_not_consume_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now - timedelta(minutes=1)
        )
        game.movement_phase_duration = "48 hours"
        game.save()
        phase.type = PhaseType.RETREAT
        phase.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 1

    @pytest.mark.django_db
    def test_retreat_phase_with_dislodged_unit_consumes_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now - timedelta(minutes=1)
        )
        game.movement_phase_duration = "48 hours"
        game.save()
        phase.type = PhaseType.RETREAT
        phase.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
            dislodged=True,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is not None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 0

    @pytest.mark.django_db
    def test_only_members_with_something_to_order_consume_extensions(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_kiel_province,
        italy_vs_germany_berlin_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now - timedelta(minutes=1)
        )
        game.movement_phase_duration = "48 hours"
        game.save()
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {"Italy": {"ven": {}}, "Germany": {"kie": {}, "ber": {}}}
        phase.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        germany.nmr_extensions_remaining = 1
        germany.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_venice_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_kiel_province,
            nation=italy_vs_germany_germany_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_berlin_province,
            nation=italy_vs_germany_germany_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)
        phase.phase_states.create(member=germany, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result == [germany]
        italy.refresh_from_db()
        germany.refresh_from_db()
        assert italy.nmr_extensions_remaining == 1
        assert germany.nmr_extensions_remaining == 0

    @pytest.mark.django_db
    def test_adjustment_forced_full_disband_does_not_consume_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now - timedelta(minutes=1)
        )
        game.movement_phase_duration = "48 hours"
        game.save()
        phase.type = PhaseType.ADJUSTMENT
        phase.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 1
        phase.refresh_from_db()
        assert phase.scheduled_resolution == now - timedelta(minutes=1)

    @pytest.mark.django_db
    def test_adjustment_partial_disband_consumes_extension(
        self,
        deadline_warning_game_factory,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_rome_province,
    ):
        now = timezone.now()
        game, italy, germany, phase = deadline_warning_game_factory(
            DeadlineMode.DURATION, now - timedelta(minutes=1)
        )
        game.movement_phase_duration = "48 hours"
        game.save()
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {"Italy": {"ven": {}, "rom": {}}}
        phase.save()
        italy.nmr_extensions_remaining = 1
        italy.save()
        phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.units.create(
            province=italy_vs_germany_rome_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        phase.supply_centers.create(
            province=italy_vs_germany_rome_province,
            nation=italy_vs_germany_italy_nation,
        )
        phase.phase_states.create(member=italy, has_possible_orders=True)

        result = Phase.objects._apply_nmr_extensions(phase)

        assert result is not None
        italy.refresh_from_db()
        assert italy.nmr_extensions_remaining == 0


def _elimination_notifications():
    return Notification.objects.filter(event_type="elimination")


class TestCheckEliminations:

    @pytest.mark.django_db
    def test_member_eliminated_when_no_units_and_no_sc(
        self,
        elimination_game_factory,
        italy_vs_germany_variant,
        italy_vs_germany_germany_nation,
        italy_vs_germany_kiel_province,
        in_memory_procrastinate,
    ):
        game, italy, germany = elimination_game_factory()
        previous_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        new_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        new_phase.units.create(
            province=italy_vs_germany_kiel_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_germany_nation,
        )
        new_phase.supply_centers.create(
            province=italy_vs_germany_kiel_province,
            nation=italy_vs_germany_germany_nation,
        )

        Phase.objects._check_eliminations(previous_phase, new_phase)

        italy.refresh_from_db()
        germany.refresh_from_db()
        assert italy.eliminated is True
        assert germany.eliminated is False

    @pytest.mark.django_db
    def test_member_not_eliminated_when_has_unit(
        self,
        elimination_game_factory,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        in_memory_procrastinate,
    ):
        game, italy, germany = elimination_game_factory()
        previous_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        new_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        new_phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )

        Phase.objects._check_eliminations(previous_phase, new_phase)

        italy.refresh_from_db()
        assert italy.eliminated is False

    @pytest.mark.django_db
    def test_member_not_eliminated_when_has_sc_only(
        self,
        elimination_game_factory,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_venice_province,
        in_memory_procrastinate,
    ):
        game, italy, germany = elimination_game_factory()
        previous_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.ADJUSTMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        new_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1902,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        new_phase.supply_centers.create(
            province=italy_vs_germany_venice_province,
            nation=italy_vs_germany_italy_nation,
        )

        Phase.objects._check_eliminations(previous_phase, new_phase)

        italy.refresh_from_db()
        assert italy.eliminated is False

    @pytest.mark.django_db
    def test_already_eliminated_member_skipped(
        self,
        elimination_game_factory,
        italy_vs_germany_variant,
        italy_vs_germany_germany_nation,
        italy_vs_germany_kiel_province,
        in_memory_procrastinate,
    ):
        game, italy, germany = elimination_game_factory()
        italy.eliminated_at = timezone.now()
        italy.save()

        previous_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        new_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        new_phase.units.create(
            province=italy_vs_germany_kiel_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_germany_nation,
        )

        Phase.objects._check_eliminations(previous_phase, new_phase)

        assert not _elimination_notifications().exists()

    @pytest.mark.django_db
    def test_civil_disorder_member_eliminated_later_keeps_their_civil_disorder(
        self,
        elimination_game_factory,
        italy_vs_germany_variant,
        italy_vs_germany_germany_nation,
        italy_vs_germany_kiel_province,
        in_memory_procrastinate,
    ):
        game, italy, germany = elimination_game_factory()
        italy.civil_disorder_at = timezone.now()
        italy.save()
        previous_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        new_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        new_phase.units.create(
            province=italy_vs_germany_kiel_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_germany_nation,
        )

        Phase.objects._check_eliminations(previous_phase, new_phase)

        italy.refresh_from_db()
        assert italy.eliminated is True
        assert italy.civil_disorder is True

    @pytest.mark.django_db
    def test_sends_elimination_notification_to_eliminated_member(
        self,
        elimination_game_factory,
        italy_vs_germany_variant,
        italy_vs_germany_germany_nation,
        italy_vs_germany_kiel_province,
        primary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = elimination_game_factory()
        previous_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        new_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        new_phase.units.create(
            province=italy_vs_germany_kiel_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_germany_nation,
        )
        new_phase.supply_centers.create(
            province=italy_vs_germany_kiel_province,
            nation=italy_vs_germany_germany_nation,
        )

        Phase.objects._check_eliminations(previous_phase, new_phase)

        notifications = _elimination_notifications()
        assert notifications.count() == 1
        notification = notifications.first()
        assert notification.recipient_id == primary_user.id
        delivery = NotificationDelivery.objects.get(
            notification=notification, channel=NotificationDelivery.Channel.PUSH
        )
        assert delivery.heading == game.name

    @pytest.mark.django_db
    def test_no_notification_when_no_new_eliminations(
        self,
        elimination_game_factory,
        italy_vs_germany_variant,
        italy_vs_germany_italy_nation,
        italy_vs_germany_germany_nation,
        italy_vs_germany_venice_province,
        italy_vs_germany_kiel_province,
        in_memory_procrastinate,
    ):
        game, italy, germany = elimination_game_factory()
        previous_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=1,
            status=PhaseStatus.COMPLETED,
        )
        new_phase = Phase.objects.create(
            game=game,
            variant=italy_vs_germany_variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            ordinal=2,
            status=PhaseStatus.ACTIVE,
        )
        new_phase.units.create(
            province=italy_vs_germany_venice_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_italy_nation,
        )
        new_phase.units.create(
            province=italy_vs_germany_kiel_province,
            type=UnitType.ARMY,
            nation=italy_vs_germany_germany_nation,
        )

        Phase.objects._check_eliminations(previous_phase, new_phase)

        assert not _elimination_notifications().exists()


class TestKickedMemberPhaseStates:

    @pytest.mark.django_db
    def test_kicked_member_is_confirmed_in_the_next_phase(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
        adjudication_data_italy_vs_germany,
    ):
        phase = italy_vs_germany_phase_with_orders
        kicked = phase.game.members.get(nation__name="Italy")
        kicked.removed_at = timezone.now()
        kicked.save(update_fields=["removed_at"])

        new_phase = Phase.objects.create_from_adjudication_data(
            phase,
            {
                **mock_adjudication_data_basic,
                "options": adjudication_data_italy_vs_germany["options"],
            },
        )

        kicked_state = new_phase.phase_states.get(member=kicked)
        germany_state = new_phase.phase_states.get(member__nation__name="Germany")
        assert kicked_state.has_possible_orders is True
        assert kicked_state.orders_confirmed is True
        assert germany_state.has_possible_orders is True
        assert germany_state.orders_confirmed is False

    @pytest.mark.django_db
    def test_replaced_member_has_no_possible_orders_in_the_next_phase(
        self,
        italy_vs_germany_phase_with_orders,
        mock_adjudication_data_basic,
        adjudication_data_italy_vs_germany,
        tertiary_user,
    ):
        phase = italy_vs_germany_phase_with_orders
        replaced = phase.game.members.get(nation__name="Italy")
        replaced.civil_disorder_at = timezone.now()
        replaced.save(update_fields=["civil_disorder_at"])
        replacement = Member.objects.hand_over_seat(replaced, tertiary_user)

        new_phase = Phase.objects.create_from_adjudication_data(
            phase,
            {
                **mock_adjudication_data_basic,
                "options": adjudication_data_italy_vs_germany["options"],
            },
        )

        replaced_state = new_phase.phase_states.get(member=replaced)
        replacement_state = new_phase.phase_states.get(member=replacement)
        assert replaced_state.has_possible_orders is False
        assert replacement_state.has_possible_orders is True
        assert replacement_state.orders_confirmed is False
