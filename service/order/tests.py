import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
from phase.utils import transform_options
import pytest
from django.urls import reverse
from django.utils import timezone
from django.test.utils import override_settings
from django.db import connection, transaction
from django.test import TestCase
from django.core import exceptions
from rest_framework import status
from common.constants import (
    PhaseStatus,
    OrderType,
    UnitType,
    OrderCreationStep,
    OrderResolutionStatus,
    PhaseType,
)
from phase.models import Phase
from province.models import Province

from .models import Order, OrderResolution
from .utils import (
    get_options_for_order,
    get_order_data_from_selected,
    flatten_options,
    FIELD_ORDER,
)


class TestOrderListView:

    @pytest.mark.django_db
    def test_list_orders_active_phase_primary_user_has_order(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_london_province,
        classical_english_channel_province,
    ):
        game = order_active_game
        phase = game.current_phase
        phase_state = phase.phase_states.get(member__user=primary_user)
        Order.objects.create(
            phase_state=phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )

        url = reverse("order-list", args=[game.id, game.current_phase.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 1

        assert response.data[0]["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data[0]["order_type"] == OrderType.MOVE

        assert response.data[0]["source"]["id"] == "lon"
        assert response.data[0]["source"]["name"] == "London"
        assert response.data[0]["source"]["type"] == "coastal"
        assert response.data[0]["source"]["supply_center"] == True

        assert response.data[0]["target"]["id"] == "eng"
        assert response.data[0]["target"]["name"] == "English Channel"
        assert response.data[0]["target"]["type"] == "sea"
        assert response.data[0]["target"]["supply_center"] == False

        assert response.data[0]["aux"] is None
        assert response.data[0]["resolution"] is None
        assert response.data[0]["unit_type"] is None

    @pytest.mark.django_db
    def test_list_orders_active_phase_secondary_user_has_order(
        self,
        authenticated_client,
        order_active_game,
        secondary_user,
        classical_paris_province,
        classical_burgundy_province,
    ):
        game = order_active_game
        phase = game.current_phase
        phase_state = phase.phase_states.get(member__user=secondary_user)
        Order.objects.create(
            phase_state=phase_state,
            order_type=OrderType.MOVE,
            source=classical_paris_province,
            target=classical_burgundy_province,
        )

        url = reverse("order-list", args=[game.id, game.current_phase.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 0

    @pytest.mark.django_db
    def test_list_orders_completed_phase_both_users_have_orders(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        secondary_user,
        classical_london_province,
        classical_english_channel_province,
        classical_paris_province,
        classical_burgundy_province,
    ):
        game = order_active_game
        phase = game.current_phase

        primary_phase_state = phase.phase_states.get(member__user=primary_user)
        secondary_phase_state = phase.phase_states.get(member__user=secondary_user)

        primary_order = Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )
        secondary_order = Order.objects.create(
            phase_state=secondary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_paris_province,
            target=classical_burgundy_province,
        )
        OrderResolution.objects.create(
            order=primary_order, status=OrderResolutionStatus.SUCCEEDED, by=None
        )
        OrderResolution.objects.create(
            order=secondary_order,
            status=OrderResolutionStatus.BOUNCED,
            by=classical_burgundy_province,
        )

        phase.status = PhaseStatus.COMPLETED
        phase.save()

        url = reverse("order-list", args=[game.id, phase.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 2

        orders_by_nation = {order["nation"]["name"]: order for order in response.data}

        england_order = orders_by_nation["England"]
        assert england_order["resolution"]["status"] == "Succeeded"
        assert england_order["resolution"]["by"] is None

        france_order = orders_by_nation["France"]
        assert france_order["resolution"]["status"] == "Bounced"
        assert france_order["resolution"]["by"]["id"] == "bur"

    @pytest.mark.django_db
    def test_list_orders_query_count(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_variant,
        django_assert_num_queries,
    ):
        game = order_active_game
        phase = game.current_phase
        phase_state = phase.phase_states.get(member__user=primary_user)
        provinces = list(classical_variant.provinces.filter(parent__isnull=True))
        for index in range(8):
            order = Order.objects.create(
                phase_state=phase_state,
                order_type=OrderType.SUPPORT,
                source=provinces[index],
                target=provinces[index + 8],
                aux=provinces[index + 16],
            )
            OrderResolution.objects.create(
                order=order,
                status=OrderResolutionStatus.BOUNCED,
                by=provinces[index + 24],
            )

        url = reverse("order-list", args=[game.id, phase.id])
        with django_assert_num_queries(10):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 8
        assert {order["resolution"]["by"]["id"] for order in response.data} == {
            province.province_id for province in provinces[24:32]
        }

    @pytest.mark.django_db
    def test_list_orders_invalid_phase(self, authenticated_client, order_active_game):
        game = order_active_game
        url = reverse("order-list", args=[game.id, 999])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_list_orders_unauthorized(self, unauthenticated_client, order_active_game):
        game = order_active_game
        url = reverse("order-list", args=[game.id, game.current_phase.id])
        response = unauthenticated_client.get(url)
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_list_orders_active_phase_non_member(
        self,
        authenticated_client_for_tertiary_user,
        order_active_game,
        primary_user,
        classical_london_province,
        classical_english_channel_province,
    ):
        game = order_active_game
        phase = game.current_phase
        Order.objects.create(
            phase_state=phase.phase_states.get(member__user=primary_user),
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )

        url = reverse("order-list", args=[game.id, phase.id])
        response = authenticated_client_for_tertiary_user.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 0

    @pytest.mark.django_db
    def test_list_orders_completed_phase_non_member(
        self,
        authenticated_client_for_tertiary_user,
        order_active_game,
        primary_user,
        classical_london_province,
        classical_english_channel_province,
    ):
        game = order_active_game
        phase = game.current_phase
        Order.objects.create(
            phase_state=phase.phase_states.get(member__user=primary_user),
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )
        phase.status = PhaseStatus.COMPLETED
        phase.save()

        url = reverse("order-list", args=[game.id, phase.id])
        response = authenticated_client_for_tertiary_user.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 1


class TestOrderListViewWarnings:

    @pytest.fixture
    def england_orders(
        self,
        order_active_game,
        primary_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_liverpool_province,
        classical_english_channel_province,
    ):
        phase = order_active_game.current_phase
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_english_channel_province,
        )
        phase.units.create(
            type=UnitType.ARMY,
            nation=classical_england_nation,
            province=classical_liverpool_province,
        )

        def _create(order_type, source, aux=None, target=None):
            return Order.objects.create(
                phase_state=primary_phase_state,
                order_type=order_type,
                source=source,
                aux=aux,
                target=target,
            )

        return _create

    def _warnings(self, client, game):
        url = reverse("order-list", args=[game.id, game.current_phase.id])
        response = client.get(url)
        assert response.status_code == status.HTTP_200_OK
        return {order["source"]["id"]: order["warning"] for order in response.data}

    @pytest.mark.django_db
    def test_support_of_unordered_move_is_flagged(
        self,
        authenticated_client,
        order_active_game,
        england_orders,
        classical_london_province,
        classical_liverpool_province,
        classical_wales_province,
    ):
        england_orders(
            OrderType.SUPPORT,
            classical_london_province,
            aux=classical_liverpool_province,
            target=classical_wales_province,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {"lon": "Liverpool is not ordered to move to Wales"}

    @pytest.mark.django_db
    def test_support_of_different_move_is_flagged(
        self,
        authenticated_client,
        order_active_game,
        england_orders,
        classical_london_province,
        classical_liverpool_province,
        classical_wales_province,
        classical_edinburgh_province,
    ):
        england_orders(
            OrderType.SUPPORT,
            classical_london_province,
            aux=classical_liverpool_province,
            target=classical_wales_province,
        )
        england_orders(
            OrderType.MOVE,
            classical_liverpool_province,
            target=classical_edinburgh_province,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {
            "lon": "Liverpool is not ordered to move to Wales",
            "lvp": None,
        }

    @pytest.mark.django_db
    def test_support_of_ordered_move_is_not_flagged(
        self,
        authenticated_client,
        order_active_game,
        england_orders,
        classical_london_province,
        classical_liverpool_province,
        classical_wales_province,
    ):
        england_orders(
            OrderType.SUPPORT,
            classical_london_province,
            aux=classical_liverpool_province,
            target=classical_wales_province,
        )
        england_orders(
            OrderType.MOVE,
            classical_liverpool_province,
            target=classical_wales_province,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {"lon": None, "lvp": None}

    @pytest.mark.django_db
    def test_support_to_hold_is_not_flagged(
        self,
        authenticated_client,
        order_active_game,
        england_orders,
        classical_london_province,
        classical_english_channel_province,
    ):
        england_orders(
            OrderType.SUPPORT,
            classical_london_province,
            aux=classical_english_channel_province,
            target=classical_english_channel_province,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {"lon": None}

    @pytest.mark.django_db
    def test_convoy_of_unordered_move_is_flagged(
        self,
        authenticated_client,
        order_active_game,
        england_orders,
        classical_english_channel_province,
        classical_liverpool_province,
        classical_wales_province,
    ):
        england_orders(
            OrderType.CONVOY,
            classical_english_channel_province,
            aux=classical_liverpool_province,
            target=classical_wales_province,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {"eng": "Liverpool is not ordered to move to Wales"}

    @pytest.mark.django_db
    def test_convoy_of_ordered_move_is_not_flagged(
        self,
        authenticated_client,
        order_active_game,
        england_orders,
        classical_english_channel_province,
        classical_liverpool_province,
        classical_wales_province,
    ):
        england_orders(
            OrderType.CONVOY,
            classical_english_channel_province,
            aux=classical_liverpool_province,
            target=classical_wales_province,
        )
        england_orders(
            OrderType.MOVE_VIA_CONVOY,
            classical_liverpool_province,
            target=classical_wales_province,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {"eng": None, "lvp": None}

    @pytest.mark.django_db
    def test_support_and_convoy_of_another_nations_unit_are_not_flagged(
        self,
        authenticated_client,
        order_active_game,
        england_orders,
        classical_france_nation,
        classical_london_province,
        classical_english_channel_province,
        classical_wales_province,
        classical_edinburgh_province,
    ):
        order_active_game.current_phase.units.create(
            type=UnitType.ARMY,
            nation=classical_france_nation,
            province=classical_wales_province,
        )
        england_orders(
            OrderType.SUPPORT,
            classical_london_province,
            aux=classical_wales_province,
            target=classical_edinburgh_province,
        )
        england_orders(
            OrderType.CONVOY,
            classical_english_channel_province,
            aux=classical_wales_province,
            target=classical_edinburgh_province,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {"lon": None, "eng": None}

    @pytest.mark.django_db
    def test_convoy_of_plain_move_is_not_flagged(
        self,
        authenticated_client,
        order_active_game,
        england_orders,
        classical_english_channel_province,
        classical_liverpool_province,
        classical_wales_province,
    ):
        england_orders(
            OrderType.CONVOY,
            classical_english_channel_province,
            aux=classical_liverpool_province,
            target=classical_wales_province,
        )
        england_orders(
            OrderType.MOVE,
            classical_liverpool_province,
            target=classical_wales_province,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {"eng": None, "lvp": None}

    @pytest.mark.django_db
    def test_support_of_move_via_convoy_is_not_flagged(
        self,
        authenticated_client,
        order_active_game,
        england_orders,
        classical_london_province,
        classical_liverpool_province,
        classical_wales_province,
    ):
        england_orders(
            OrderType.SUPPORT,
            classical_london_province,
            aux=classical_liverpool_province,
            target=classical_wales_province,
        )
        england_orders(
            OrderType.MOVE_VIA_CONVOY,
            classical_liverpool_province,
            target=classical_wales_province,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {"lon": None, "lvp": None}

    @pytest.mark.django_db
    def test_support_of_fleet_on_named_coast_checks_its_move(
        self,
        authenticated_client,
        order_active_game,
        primary_phase_state,
        classical_variant,
        classical_england_nation,
        classical_spain_province,
        classical_spain_sc_province,
    ):
        marseilles = Province.objects.get(province_id="mar", variant=classical_variant)
        gulf_of_lyon = Province.objects.get(
            province_id="gol", variant=classical_variant
        )
        western_med = Province.objects.get(province_id="wes", variant=classical_variant)
        phase = order_active_game.current_phase
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_spain_sc_province,
        )
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=gulf_of_lyon,
        )
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=western_med,
        )
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_spain_province,
            target=marseilles,
        )
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=gulf_of_lyon,
            aux=classical_spain_province,
            target=marseilles,
        )
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=western_med,
            aux=classical_spain_province,
            target=gulf_of_lyon,
        )

        warnings = self._warnings(authenticated_client, order_active_game)

        assert warnings == {
            "spa": None,
            "gol": None,
            "wes": "Spain is not ordered to move to Gulf of Lyon",
        }

    @pytest.mark.django_db
    def test_completed_phase_warnings_are_shown_to_other_players(
        self,
        authenticated_client_for_secondary_user,
        order_active_game,
        england_orders,
        secondary_user,
        classical_france_nation,
        classical_london_province,
        classical_liverpool_province,
        classical_wales_province,
        classical_paris_province,
        classical_burgundy_province,
    ):
        phase = order_active_game.current_phase
        phase.units.create(
            type=UnitType.ARMY,
            nation=classical_france_nation,
            province=classical_paris_province,
        )
        england_orders(
            OrderType.SUPPORT,
            classical_london_province,
            aux=classical_liverpool_province,
            target=classical_wales_province,
        )
        Order.objects.create(
            phase_state=phase.phase_states.get(member__user=secondary_user),
            order_type=OrderType.MOVE,
            source=classical_paris_province,
            target=classical_burgundy_province,
        )
        phase.status = PhaseStatus.COMPLETED
        phase.save()

        warnings = self._warnings(
            authenticated_client_for_secondary_user, order_active_game
        )

        assert warnings == {
            "lon": "Liverpool is not ordered to move to Wales",
            "par": None,
        }


class TestOrderListViewCompletedPhaseCaching:

    @pytest.mark.django_db
    def test_active_phase_response_is_not_cached(
        self, authenticated_client, order_active_game
    ):
        game = order_active_game
        phase = game.current_phase
        url = reverse("order-list", args=[game.id, phase.id])

        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "ETag" not in response
        assert "Cache-Control" not in response

    @pytest.mark.django_db
    def test_completed_phase_response_has_cache_headers(
        self, authenticated_client, order_active_game
    ):
        game = order_active_game
        phase = game.current_phase
        phase.status = PhaseStatus.COMPLETED
        phase.save()
        url = reverse("order-list", args=[game.id, phase.id])

        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"]
        assert response["Cache-Control"] == "private, max-age=604800"

    @pytest.mark.django_db
    def test_completed_phase_matching_etag_returns_304(
        self, authenticated_client, order_active_game
    ):
        game = order_active_game
        phase = game.current_phase
        phase.status = PhaseStatus.COMPLETED
        phase.save()
        url = reverse("order-list", args=[game.id, phase.id])

        first = authenticated_client.get(url)
        etag = first["ETag"]

        second = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert second.status_code == status.HTTP_304_NOT_MODIFIED
        assert second["ETag"] == etag
        assert second["Cache-Control"] == "private, max-age=604800"

    @pytest.mark.django_db
    def test_completed_phase_stale_etag_returns_200(
        self, authenticated_client, order_active_game
    ):
        game = order_active_game
        phase = game.current_phase
        phase.status = PhaseStatus.COMPLETED
        phase.save()
        url = reverse("order-list", args=[game.id, phase.id])

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH='"stale"')

        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"] != '"stale"'

    @pytest.mark.django_db
    def test_completed_phase_weakened_etag_returns_304(
        self, authenticated_client, order_active_game
    ):
        game = order_active_game
        phase = game.current_phase
        phase.status = PhaseStatus.COMPLETED
        phase.save()
        url = reverse("order-list", args=[game.id, phase.id])

        etag = authenticated_client.get(url)["ETag"]

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=f"W/{etag}")

        assert response.status_code == status.HTTP_304_NOT_MODIFIED

    @pytest.mark.django_db
    def test_sandbox_completed_phase_response_is_not_cached(
        self, authenticated_client, sandbox_game_with_three_phases
    ):
        game = sandbox_game_with_three_phases
        phase = game.phases.get(ordinal=1)
        url = reverse("order-list", args=[game.id, phase.id])

        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert "ETag" not in response
        assert "Cache-Control" not in response


class TestOrderCreateView:

    @pytest.mark.django_db
    def test_order_create_empty_selected(self, authenticated_client, game_with_options):
        url = reverse("order-create", args=[game_with_options.id])
        data = {"selected": []}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_order_create_source(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud"]}
        response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 0

        assert response.data["selected"] == ["bud"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is False
        assert response.data["order_type"] is None
        assert response.data["unit_type"] is None
        assert response.data["target"] is None
        assert response.data["aux"] is None
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.SELECT_ORDER_TYPE
        assert response.data["title"] == "Select order type for Budapest"

    @pytest.mark.django_db
    def test_order_create_invalid_source(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["invalid"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_order_create_invalid_order_type(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Invalid"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_order_create_move_with_source(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Move"]}
        response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 0

        assert response.data["selected"] == ["bud", "Move"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is False
        assert response.data["order_type"] == "Move"
        assert response.data["unit_type"] is None
        assert response.data["target"] is None
        assert response.data["aux"] is None
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.SELECT_TARGET
        assert response.data["title"] == "Select province to move Budapest to"

    @pytest.mark.django_db
    def test_order_create_succeeds_when_competing_submission_deletes_after_commit(
        self, authenticated_client, game_with_options, primary_user
    ):
        real_atomic = transaction.atomic

        @contextmanager
        def atomic_then_competing_delete():
            with real_atomic():
                yield
            Order.objects.all().delete()

        url = reverse("order-create", args=[game_with_options.id])
        data = {"selected": ["bud", "Move", "gal"]}
        with patch(
            "order.serializers.transaction",
            SimpleNamespace(atomic=atomic_then_competing_delete),
        ):
            response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["selected"] == ["bud", "Move", "gal"]

    def test_order_create_move_with_source_and_target(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Move", "gal"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

        assert response.data["selected"] == ["bud", "Move", "gal"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is True
        assert response.data["order_type"] == "Move"
        assert response.data["unit_type"] is None
        assert response.data["target"]["id"] == "gal"
        assert response.data["target"]["name"] == "Galicia"
        assert response.data["aux"] is None
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.COMPLETED
        assert response.data["title"] == "Budapest will move to Galicia"

    def test_order_create_move_with_invalid_target(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Move", "invalid"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_order_create_support_with_source(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Support"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 0

        assert response.data["selected"] == ["bud", "Support"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is False
        assert response.data["order_type"] == "Support"
        assert response.data["unit_type"] is None
        assert response.data["target"] is None
        assert response.data["aux"] is None
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.SELECT_AUX
        assert response.data["title"] == "Select province for Budapest to support"

    def test_order_create_support_with_source_and_aux(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Support", "vie"]}
        response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 0

        assert response.data["selected"] == ["bud", "Support", "vie"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is False
        assert response.data["order_type"] == "Support"
        assert response.data["unit_type"] is None
        assert response.data["target"] is None
        assert response.data["aux"]["id"] == "vie"
        assert response.data["aux"]["name"] == "Vienna"
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.SELECT_TARGET
        assert (
            response.data["title"]
            == "Select destination for Budapest to support Vienna to"
        )

    def test_order_create_support_with_invalid_aux(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Support", "invalid"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_order_create_convoy_from_convoy_product_options(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        phase = game.current_phase
        phase.options["England"]["bud"]["Next"]["Convoy"] = {
            "Type": "ConvoyProduct",
            "Aux": ["sev", "vie"],
            "Target": ["rum", "sev"],
        }
        phase.save()

        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Convoy", "sev", "rum"]}
        response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1
        assert response.data["complete"] is True
        assert response.data["order_type"] == "Convoy"
        assert response.data["aux"]["id"] == "sev"
        assert response.data["target"]["id"] == "rum"

    def test_order_create_convoy_to_own_source_rejected_by_convoy_product_options(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        phase = game.current_phase
        phase.options["England"]["bud"]["Next"]["Convoy"] = {
            "Type": "ConvoyProduct",
            "Aux": ["sev", "vie"],
            "Target": ["rum", "sev"],
        }
        phase.save()

        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Convoy", "sev", "sev"]}
        response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert Order.objects.count() == 0

    def test_order_create_support_with_source_and_aux_and_target(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Support", "vie", "tri"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

        assert response.data["selected"] == ["bud", "Support", "vie", "tri"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is True
        assert response.data["order_type"] == "Support"
        assert response.data["unit_type"] is None
        assert response.data["target"]["id"] == "tri"
        assert response.data["target"]["name"] == "Trieste"
        assert response.data["aux"]["id"] == "vie"
        assert response.data["aux"]["name"] == "Vienna"
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.COMPLETED
        assert response.data["title"] == "Budapest will support Vienna to Trieste"

    def test_order_create_support_hold_title(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Support", "vie", "vie"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["step"] == OrderCreationStep.COMPLETED
        assert response.data["title"] == "Budapest will support Vienna to hold"
        assert response.data["summary"] == "Support Vienna to hold"

    def test_order_create_support_hold_title_for_unit_on_named_coast(
        self,
        authenticated_client,
        game_with_options,
        primary_user,
        classical_england_nation,
        classical_spain_sc_province,
    ):
        game = game_with_options
        phase = game.current_phase
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_spain_sc_province,
        )
        phase.options = {
            "England": {
                "por": {
                    "Next": {
                        "Support": {
                            "Next": {
                                "por": {
                                    "Next": {
                                        "spa": {
                                            "Next": {
                                                "spa": {"Next": {}, "Type": "Province"}
                                            },
                                            "Type": "Province",
                                        },
                                    },
                                    "Type": "SrcProvince",
                                }
                            },
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.save()

        url = reverse("order-create", args=[game.id])
        data = {"selected": ["por", "Support", "spa", "spa"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["step"] == OrderCreationStep.COMPLETED
        assert response.data["title"] == "Portugal will support Spain (SC) to hold"
        assert response.data["summary"] == "Support Spain (SC) to hold"

    def test_order_create_hold_with_source(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Hold"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

        assert response.data["selected"] == ["bud", "Hold"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is True
        assert response.data["order_type"] == "Hold"
        assert response.data["unit_type"] is None
        assert response.data["target"] is None
        assert response.data["aux"] is None
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.COMPLETED
        assert response.data["title"] == "Budapest will hold"

    def test_order_create_build_with_source(
        self, authenticated_client, game_with_options, primary_user
    ):
        phase = game_with_options.current_phase
        sample_options = {
            "England": {
                "bud": {
                    "Next": {
                        "Build": {
                            "Next": {
                                "Army": {"Next": {}, "Type": "UnitType"},
                                "Fleet": {"Next": {}, "Type": "UnitType"},
                            },
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.options = sample_options
        phase.save()
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Build"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 0

        assert response.data["selected"] == ["bud", "Build"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is False
        assert response.data["order_type"] == "Build"
        assert response.data["unit_type"] is None
        assert response.data["target"] is None
        assert response.data["aux"] is None
        assert response.data["step"] == OrderCreationStep.SELECT_UNIT_TYPE
        assert response.data["title"] == "Select unit type to build in Budapest"

    def test_order_create_build_with_source_and_unit_type(
        self, authenticated_client, game_with_options, primary_user
    ):
        phase = game_with_options.current_phase
        sample_options = {
            "England": {
                "bud": {
                    "Next": {
                        "Build": {
                            "Next": {
                                "Army": {"Next": {}, "Type": "UnitType"},
                                "Fleet": {"Next": {}, "Type": "UnitType"},
                            },
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.options = sample_options
        phase.save()
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Build", "Army"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

        assert response.data["selected"] == ["bud", "Build", "Army"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is True
        assert response.data["order_type"] == "Build"
        assert response.data["unit_type"] == "Army"
        assert response.data["target"] is None
        assert response.data["aux"] is None
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.COMPLETED
        assert response.data["title"] == "Army will be built in Budapest"

    def test_order_create_move_via_convoy_with_source(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options

        # Update options to include MoveViaConvoy
        phase = game.current_phase
        sample_options = phase.options.copy()
        sample_options["England"]["bud"]["Next"]["MoveViaConvoy"] = sample_options[
            "England"
        ]["bud"]["Next"]["Move"]
        phase.options = sample_options
        phase.save()

        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "MoveViaConvoy"]}
        response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 0

        assert response.data["selected"] == ["bud", "MoveViaConvoy"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is False
        assert response.data["order_type"] == "MoveViaConvoy"
        assert response.data["unit_type"] is None
        assert response.data["target"] is None
        assert response.data["aux"] is None
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.SELECT_TARGET
        assert response.data["title"] == "Select province to move Budapest to"

    def test_order_create_move_via_convoy_with_source_and_target(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options

        # Update options to include MoveViaConvoy
        phase = game.current_phase
        sample_options = phase.options.copy()
        sample_options["England"]["bud"]["Next"]["MoveViaConvoy"] = sample_options[
            "England"
        ]["bud"]["Next"]["Move"]
        phase.options = sample_options
        phase.save()

        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "MoveViaConvoy", "gal"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

        assert response.data["selected"] == ["bud", "MoveViaConvoy", "gal"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is True
        assert response.data["order_type"] == "MoveViaConvoy"
        assert response.data["unit_type"] is None
        assert response.data["target"]["id"] == "gal"
        assert response.data["target"]["name"] == "Galicia"
        assert response.data["aux"] is None
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.COMPLETED
        assert response.data["title"] == "Budapest will move via convoy to Galicia"

    def test_order_create_move_via_convoy_with_invalid_target(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options

        # Update options to include MoveViaConvoy
        phase = game.current_phase
        sample_options = phase.options.copy()
        sample_options["England"]["bud"]["Next"]["MoveViaConvoy"] = sample_options[
            "England"
        ]["bud"]["Next"]["Move"]
        phase.options = sample_options
        phase.save()

        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "MoveViaConvoy", "invalid"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    def test_order_create_disband_with_source(
        self, authenticated_client, game_with_options, primary_user
    ):
        phase = game_with_options.current_phase
        sample_options = {
            "England": {
                "bud": {
                    "Next": {
                        "Disband": {
                            "Next": {
                                "bud": {"Next": {}, "Type": "SrcProvince"},
                            },
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.options = sample_options
        phase.save()
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Disband"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

        assert response.data["selected"] == ["bud", "Disband"]
        assert response.data["source"]["id"] == "bud"
        assert response.data["source"]["name"] == "Budapest"
        assert response.data["nation"] == {
            "nation_id": "england",
            "name": "England",
            "color": "#2196F3",
            "non_playable": False,
            "flag_url": "http://testserver/variants/classical/nations/england/flag/2da7f8c93e3ec840a5a045f3b62a65c06d0318a9cf6d13ac4f308e3e4103fe08.svg",
        }
        assert response.data["complete"] is True
        assert response.data["order_type"] == "Disband"
        assert response.data["unit_type"] is None
        assert response.data["target"] is None
        assert response.data["aux"] is None
        assert response.data["resolution"] is None
        assert response.data["step"] == OrderCreationStep.COMPLETED
        assert response.data["title"] == "Budapest will be disbanded"

    def test_order_create_replaces_existing_order_for_same_province(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])

        # Create first order for Budapest
        data = {"selected": ["bud", "Hold"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1
        first_order = Order.objects.first()
        assert first_order.order_type == "Hold"

        # Create second order for Budapest - should replace the first
        data = {"selected": ["bud", "Move", "gal"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1  # Still only one order

        # Verify the order was replaced
        second_order = Order.objects.first()
        assert second_order.order_type == "Move"
        assert second_order.target.province_id == "gal"
        assert second_order.id != first_order.id  # Different order instance

    def test_order_create_partial_order_does_not_replace_existing_complete_order(
        self, authenticated_client, game_with_options, primary_user
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])

        # Create complete order for Budapest
        data = {"selected": ["bud", "Move", "gal"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1
        first_order = Order.objects.first()
        assert first_order.complete is True

        # Start new order for same province - should NOT delete the complete order
        data = {"selected": ["bud"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert (
            Order.objects.count() == 1
        )  # Original order still exists since partial orders are not saved

        # Complete the new order - this should replace the existing order
        data = {"selected": ["bud", "Hold"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

        second_order = Order.objects.first()
        assert second_order.order_type == "Hold"
        assert second_order.id != first_order.id

    @pytest.mark.django_db
    def test_order_create_rejected_while_the_phase_is_processing(
        self, authenticated_client, game_with_options
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])

        response = authenticated_client.post(
            url, {"selected": ["bud", "Hold"]}, format="json"
        )
        assert response.status_code == status.HTTP_201_CREATED

        Phase.objects.filter(pk=game.current_phase.pk).update(
            status=PhaseStatus.PROCESSING
        )

        response = authenticated_client.post(
            url, {"selected": ["bud", "Move", "gal"]}, format="json"
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert Order.objects.count() == 1
        assert Order.objects.get().order_type == OrderType.HOLD

    @pytest.mark.django_db
    def test_order_create_sandbox_with_eliminated_nation(
        self,
        authenticated_client,
        sandbox_game_with_phase_options,
        classical_austria_nation,
    ):
        game = sandbox_game_with_phase_options
        game.members.filter(nation=classical_austria_nation).update(
            eliminated_at=timezone.now()
        )

        url = reverse("order-create", args=[game.id])
        response = authenticated_client.post(
            url, {"selected": ["bud", "Hold"]}, format="json"
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

    @pytest.mark.django_db
    def test_order_create_rejected_when_every_nation_eliminated(
        self, authenticated_client, sandbox_game_with_phase_options, primary_user
    ):
        game = sandbox_game_with_phase_options
        game.members.filter(user=primary_user).update(eliminated_at=timezone.now())

        url = reverse("order-create", args=[game.id])
        response = authenticated_client.post(
            url, {"selected": ["bud", "Hold"]}, format="json"
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert Order.objects.count() == 0

    @pytest.mark.django_db
    def test_order_create_rejected_for_eliminated_player(
        self, authenticated_client, game_with_options, primary_user
    ):
        game_with_options.members.filter(user=primary_user).update(
            eliminated_at=timezone.now()
        )

        url = reverse("order-create", args=[game_with_options.id])
        response = authenticated_client.post(
            url, {"selected": ["bud", "Hold"]}, format="json"
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert Order.objects.count() == 0

    @pytest.mark.django_db
    def test_order_create_rejected_for_kicked_player(
        self, authenticated_client, game_with_options, primary_user
    ):
        game_with_options.members.filter(user=primary_user).update(
            removed_at=timezone.now()
        )

        url = reverse("order-create", args=[game_with_options.id])
        response = authenticated_client.post(
            url, {"selected": ["bud", "Hold"]}, format="json"
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert Order.objects.count() == 0

    @pytest.mark.django_db
    def test_order_create_rejected_for_civil_disorder_player(
        self, authenticated_client, game_with_options, primary_user
    ):
        game_with_options.members.filter(user=primary_user).update(
            civil_disorder_at=timezone.now()
        )

        url = reverse("order-create", args=[game_with_options.id])
        response = authenticated_client.post(
            url, {"selected": ["bud", "Hold"]}, format="json"
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert Order.objects.count() == 0


class TestOrderDeleteView:
    @pytest.mark.django_db
    def test_delete_order_rejected_while_the_phase_is_processing(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_london_province,
    ):
        game = order_active_game
        phase = game.current_phase
        Order.objects.create(
            phase_state=phase.phase_states.get(member__user=primary_user),
            order_type=OrderType.HOLD,
            source=classical_london_province,
        )
        Phase.objects.filter(pk=phase.pk).update(status=PhaseStatus.PROCESSING)

        url = reverse("order-delete", args=[game.id, "lon"])
        response = authenticated_client.delete(url)

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert Order.objects.count() == 1

    @pytest.mark.django_db
    def test_delete_order_success(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_london_province,
    ):
        game = order_active_game
        phase = game.current_phase
        phase_state = phase.phase_states.get(member__user=primary_user)

        # Create an order to delete
        Order.objects.create(
            phase_state=phase_state,
            order_type=OrderType.HOLD,
            source=classical_london_province,
        )

        assert Order.objects.count() == 1

        url = reverse("order-delete", args=[game.id, "lon"])
        response = authenticated_client.delete(url)

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert Order.objects.count() == 0

    @pytest.mark.django_db
    def test_delete_order_not_found(
        self,
        authenticated_client,
        order_active_game,
    ):
        game = order_active_game

        url = reverse("order-delete", args=[game.id, "lon"])
        response = authenticated_client.delete(url)

        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_delete_order_unauthenticated(self, client, order_active_game):
        game = order_active_game

        url = reverse("order-delete", args=[game.id, "lon"])
        response = client.delete(url)

        assert response.status_code == status.HTTP_401_UNAUTHORIZED


class TestOrderListViewQueryPerformance:

    @pytest.mark.django_db
    def test_list_orders_query_count_with_one_order(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        secondary_user,
        classical_london_province,
        classical_english_channel_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )
        url = reverse("order-list", args=[game.id, phase.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert (
            len(connection.queries) == 8
        )  # was 8 before resolve_game cache + transformed_options cached_property

    @pytest.mark.django_db
    def test_list_orders_query_count_with_multiple_orders(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        secondary_user,
        classical_london_province,
        classical_english_channel_province,
        classical_paris_province,
        classical_burgundy_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)
        secondary_phase_state = phase.phase_states.get(member__user=secondary_user)
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )
        Order.objects.create(
            phase_state=secondary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_paris_province,
            target=classical_burgundy_province,
        )
        url = reverse("order-list", args=[game.id, phase.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(connection.queries) == 8

    @pytest.mark.django_db
    def test_list_orders_query_count_with_many_orders(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        secondary_user,
        classical_london_province,
        classical_liverpool_province,
        classical_edinburgh_province,
        classical_wales_province,
        classical_english_channel_province,
        classical_irish_sea_province,
        classical_paris_province,
        classical_burgundy_province,
        classical_budapest_province,
        classical_trieste_province,
        classical_vienna_province,
        classical_galicia_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)
        secondary_phase_state = phase.phase_states.get(member__user=secondary_user)

        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_liverpool_province,
            target=classical_irish_sea_province,
        )
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_edinburgh_province,
            target=classical_wales_province,
        )
        Order.objects.create(
            phase_state=secondary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_paris_province,
            target=classical_burgundy_province,
        )
        Order.objects.create(
            phase_state=secondary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_budapest_province,
            target=classical_trieste_province,
        )
        Order.objects.create(
            phase_state=secondary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_vienna_province,
            target=classical_galicia_province,
        )

        url = reverse("order-list", args=[game.id, phase.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)

        assert query_count == 8

    @pytest.mark.django_db
    def test_list_orders_query_count_with_many_orders_with_resolutions(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        secondary_user,
        classical_london_province,
        classical_liverpool_province,
        classical_edinburgh_province,
        classical_wales_province,
        classical_english_channel_province,
        classical_irish_sea_province,
        classical_paris_province,
        classical_burgundy_province,
        classical_budapest_province,
        classical_trieste_province,
        classical_vienna_province,
        classical_galicia_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)
        secondary_phase_state = phase.phase_states.get(member__user=secondary_user)

        order1 = Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )
        OrderResolution.objects.create(
            order=order1, status=OrderResolutionStatus.SUCCEEDED
        )

        order2 = Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_liverpool_province,
            target=classical_irish_sea_province,
        )
        OrderResolution.objects.create(
            order=order2, status=OrderResolutionStatus.SUCCEEDED
        )

        order3 = Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_edinburgh_province,
            target=classical_wales_province,
        )
        OrderResolution.objects.create(
            order=order3, status=OrderResolutionStatus.BOUNCED
        )

        order4 = Order.objects.create(
            phase_state=secondary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_paris_province,
            target=classical_burgundy_province,
        )
        OrderResolution.objects.create(
            order=order4, status=OrderResolutionStatus.SUCCEEDED
        )

        order5 = Order.objects.create(
            phase_state=secondary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_budapest_province,
            target=classical_trieste_province,
        )
        OrderResolution.objects.create(
            order=order5, status=OrderResolutionStatus.BOUNCED
        )

        order6 = Order.objects.create(
            phase_state=secondary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_vienna_province,
            target=classical_galicia_province,
        )
        OrderResolution.objects.create(
            order=order6, status=OrderResolutionStatus.SUCCEEDED
        )

        url = reverse("order-list", args=[game.id, phase.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)

        assert query_count == 8

    @pytest.mark.django_db
    def test_list_orders_no_n_plus_one_for_named_coast_fleet_moves(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_england_nation,
        classical_spain_province,
        classical_spain_nc_province,
        classical_spain_sc_province,
        classical_stp_province,
        classical_stp_nc_province,
    ):
        """Order.step's source_unit lookup must not add a query per order. It is reached
        by a fleet move toward a target that has named coasts (source_unit.type is
        evaluated before the named_coast check), which the other query-count tests never
        trigger. Orders are complete (named_coast set) to match what is actually
        persisted and listed. Regression guard for DIPLICITY-API-6W."""
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)

        # Fleets sit on named coasts; each order's source is the parent province.
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_spain_sc_province,
        )
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_stp_nc_province,
        )

        url = reverse("order-list", args=[game.id, phase.id])

        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_spain_province,
            target=classical_stp_province,
            named_coast=classical_stp_nc_province,
        )
        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        one_order_query_count = len(connection.queries)

        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_stp_province,
            target=classical_spain_province,
            named_coast=classical_spain_nc_province,
        )
        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        two_orders_query_count = len(connection.queries)

        assert two_orders_query_count == one_order_query_count

    @pytest.mark.django_db
    def test_list_orders_does_not_load_phase_options(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_london_province,
        classical_english_channel_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )
        url = reverse("order-list", args=[game.id, phase.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 1
        assert not any(
            '"phase_phase"."options"' in query["sql"] for query in connection.queries
        )


class TestOrderCreateViewQueryPerformance:

    @pytest.mark.django_db
    def test_order_create_query_count(self, authenticated_client, game_with_options):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Move", "gal"]}

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        query_count = len(connection.queries)

        assert query_count == 20

    @pytest.mark.django_db
    def test_order_create_query_count_with_support_order(
        self, authenticated_client, game_with_options
    ):
        game = game_with_options
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Support", "vie", "gal"]}

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        query_count = len(connection.queries)

        assert query_count == 20

    @pytest.mark.django_db
    def test_order_create_query_count_with_many_phase_states(
        self, authenticated_client, game_with_many_phase_states
    ):
        game = game_with_many_phase_states
        url = reverse("order-create", args=[game.id])
        data = {"selected": ["bud", "Move", "gal"]}

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        query_count = len(connection.queries)

        assert query_count == 20


class TestOrderDeleteViewQueryPerformance:

    @pytest.mark.django_db
    def test_delete_order_query_count(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_london_province,
        classical_english_channel_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)

        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )

        url = reverse("order-delete", args=[game.id, "lon"])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.delete(url)

        assert response.status_code == status.HTTP_204_NO_CONTENT
        query_count = len(connection.queries)

        assert query_count == 10


class TestGetOptionsForOrder:

    @pytest.mark.django_db
    def test_no_source_returns_nation_provinces(
        self, sample_options, primary_phase_state
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=None,
            order_type=None,
            target=None,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert "bud" in options
        assert "tri" in options
        assert len(options) == 2

    @pytest.mark.django_db
    def test_with_source_only_returns_order_types(
        self, sample_options, primary_phase_state, classical_budapest_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type=None,
            target=None,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert "Hold" in options
        assert "Move" in options
        assert "Support" in options
        assert len(options) == 3

    @pytest.mark.django_db
    def test_with_source_and_move_order_type_returns_targets(
        self, sample_options, primary_phase_state, classical_budapest_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type="Move",
            target=None,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert "gal" in options
        assert "rum" in options
        assert "ser" in options
        assert "tri" in options
        assert "vie" in options
        assert len(options) == 5

    @pytest.mark.django_db
    def test_hold_order_with_all_fields_returns_empty_list(
        self, sample_options, primary_phase_state, classical_budapest_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type="Hold",
            target=None,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert options == []

    @pytest.mark.django_db
    def test_move_order_with_all_fields_returns_empty_list(
        self,
        sample_options,
        primary_phase_state,
        classical_budapest_province,
        classical_trieste_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type="Move",
            target=classical_trieste_province,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert options == []

    @pytest.mark.django_db
    def test_support_order_with_all_fields_returns_empty_list(
        self,
        sample_options,
        primary_phase_state,
        classical_budapest_province,
        classical_trieste_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type="Support",
            target=classical_trieste_province,
            aux=classical_trieste_province,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert options == []

    @pytest.mark.django_db
    def test_invalid_source_raises_error(
        self, sample_options, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=None,
            target=None,
            aux=None,
        )
        with pytest.raises(
            ValueError, match="Source province lon not found in options"
        ):
            get_options_for_order(transform_options(sample_options), order)

    @pytest.mark.django_db
    def test_invalid_order_type_raises_error(
        self, sample_options, primary_phase_state, classical_budapest_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type="InvalidType",
            target=None,
            aux=None,
        )
        with pytest.raises(
            ValueError, match="Order type InvalidType not found in options"
        ):
            get_options_for_order(transform_options(sample_options), order)

    @pytest.mark.django_db
    def test_invalid_target_raises_error(
        self,
        sample_options,
        primary_phase_state,
        classical_budapest_province,
        classical_london_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type="Move",
            target=classical_london_province,
            aux=None,
        )
        with pytest.raises(
            ValueError, match="Target province lon not found in options"
        ):
            get_options_for_order(transform_options(sample_options), order)

    @pytest.mark.django_db
    def test_invalid_aux_raises_error(
        self,
        sample_options,
        primary_phase_state,
        classical_budapest_province,
        classical_trieste_province,
        classical_london_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type="Support",
            target=classical_trieste_province,
            aux=classical_london_province,
        )
        with pytest.raises(
            ValueError, match="Auxiliary province lon not found in options"
        ):
            get_options_for_order(transform_options(sample_options), order)

    @pytest.mark.django_db
    def test_nested_support_order_options(
        self, sample_options, primary_phase_state, classical_budapest_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type=OrderType.SUPPORT,
            target=None,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert "sev" in options
        assert "tri" in options
        assert "vie" in options
        assert len(options) == 3

    @pytest.mark.django_db
    def test_support_order_target_selection_after_aux(
        self,
        sample_options,
        primary_phase_state,
        classical_budapest_province,
        classical_vienna_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type=OrderType.SUPPORT,
            target=None,
            aux=classical_vienna_province,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert "gal" in options
        assert "tri" in options
        assert "vie" in options
        assert len(options) == 3

    @pytest.mark.django_db
    def test_empty_options_structure(
        self, primary_phase_state, classical_budapest_province
    ):
        empty_options = {}
        order = Order(
            phase_state=primary_phase_state,
            source=None,
            order_type=None,
            target=None,
            aux=None,
        )

        with pytest.raises(KeyError):
            get_options_for_order(transform_options(empty_options), order)

    @pytest.mark.django_db
    def test_convoy_order_structure(
        self, sample_options, primary_phase_state, classical_budapest_province
    ):
        sample_options["England"]["bud"]["Next"]["Convoy"] = {
            "Next": {
                "bud": {
                    "Next": {
                        "sev": {
                            "Next": {"rum": {"Next": {}, "Type": "Province"}},
                            "Type": "Province",
                        }
                    },
                    "Type": "SrcProvince",
                }
            },
            "Type": "OrderType",
        }
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type=OrderType.CONVOY,
            target=None,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert "sev" in options
        assert len(options) == 1

    @pytest.mark.django_db
    def test_convoy_product_order_structure(
        self, sample_options, primary_phase_state, classical_budapest_province
    ):
        sample_options["England"]["bud"]["Next"]["Convoy"] = {
            "Type": "ConvoyProduct",
            "Aux": ["sev", "vie"],
            "Target": ["rum", "sev"],
        }
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type=OrderType.CONVOY,
            target=None,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert options == ["sev", "vie"]

    @pytest.mark.django_db
    def test_build_order_structure(
        self, sample_options, primary_phase_state, classical_budapest_province
    ):
        sample_options["England"]["bud"]["Next"]["Build"] = {
            "Next": {
                "bud": {
                    "Next": {
                        "Army": {"Next": {}, "Type": "UnitType"},
                        "Fleet": {"Next": {}, "Type": "UnitType"},
                    },
                    "Type": "SrcProvince",
                }
            },
            "Type": "OrderType",
        }
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type=OrderType.BUILD,
            target=None,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert "Army" in options
        assert "Fleet" in options
        assert len(options) == 2

    @pytest.mark.django_db
    def test_disband_order_structure(
        self, sample_options, primary_phase_state, classical_budapest_province
    ):
        sample_options["England"]["bud"]["Next"]["Disband"] = {
            "Next": {"bud": {"Next": {}, "Type": "SrcProvince"}},
            "Type": "OrderType",
        }
        order = Order(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type=OrderType.DISBAND,
            target=None,
            aux=None,
        )
        options = get_options_for_order(transform_options(sample_options), order)
        assert options == []


class TestOrderManagerMethods:

    @pytest.mark.django_db
    def test_for_source_in_phase_returns_correct_orders(
        self,
        primary_phase_state,
        classical_budapest_province,
        classical_trieste_province,
    ):
        order1 = Order.objects.create(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type="Hold",
        )
        order2 = Order.objects.create(
            phase_state=primary_phase_state,
            source=classical_trieste_province,
            order_type="Hold",
        )

        budapest_orders = Order.objects.for_source_in_phase(
            primary_phase_state, classical_budapest_province
        )
        assert budapest_orders.count() == 1
        assert budapest_orders.first() == order1

        trieste_orders = Order.objects.for_source_in_phase(
            primary_phase_state, classical_trieste_province
        )
        assert trieste_orders.count() == 1
        assert trieste_orders.first() == order2

    @pytest.mark.django_db
    def test_delete_existing_for_source_removes_correct_orders(
        self,
        primary_phase_state,
        classical_budapest_province,
        classical_trieste_province,
    ):
        order1 = Order.objects.create(
            phase_state=primary_phase_state,
            source=classical_budapest_province,
            order_type="Hold",
        )
        order2 = Order.objects.create(
            phase_state=primary_phase_state,
            source=classical_trieste_province,
            order_type="Hold",
        )

        assert Order.objects.count() == 2

        Order.objects.delete_existing_for_source(
            primary_phase_state, classical_budapest_province
        )

        assert Order.objects.count() == 1
        remaining_order = Order.objects.first()
        assert remaining_order == order2
        assert remaining_order.source == classical_trieste_province


class TestOrderComplete:

    @pytest.mark.django_db
    def test_hold_order_is_always_complete(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.HOLD,
            source=classical_london_province,
        )
        assert order.complete is True

    @pytest.mark.django_db
    def test_disband_order_is_always_complete(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.DISBAND,
            source=classical_london_province,
        )
        assert order.complete is True

    @pytest.mark.django_db
    def test_move_order_complete_when_target_set(
        self,
        primary_phase_state,
        classical_london_province,
        classical_english_channel_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )
        assert order.complete is True

    @pytest.mark.django_db
    def test_move_fleet_order_complete_when_named_coast_set(
        self,
        primary_phase_state,
        classical_london_province,
        classical_spain_province,
        classical_spain_nc_province,
        classical_england_nation,
    ):
        """Test that MOVE Fleet orders are complete when named coast is selected."""
        phase = primary_phase_state.phase
        # Create a fleet unit at the source
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_spain_province,
            named_coast=classical_spain_nc_province,
        )
        assert order.complete is True

    @pytest.mark.django_db
    def test_move_fleet_order_incomplete_when_named_coast_missing(
        self,
        primary_phase_state,
        classical_london_province,
        classical_spain_province,
        classical_england_nation,
    ):
        """Test that MOVE Fleet orders are incomplete when named coast is missing."""
        phase = primary_phase_state.phase
        # Create a fleet unit at the source
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_spain_province,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_move_order_incomplete_when_target_none(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=None,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_build_order_complete_when_unit_type_set(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.BUILD,
            source=classical_london_province,
            unit_type=UnitType.FLEET,
        )
        assert order.complete is True

        order_army = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.BUILD,
            source=classical_london_province,
            unit_type=UnitType.ARMY,
        )
        assert order_army.complete is True

    @pytest.mark.django_db
    def test_build_fleet_order_complete_when_named_coast_set(
        self, primary_phase_state, classical_spain_province, classical_spain_nc_province
    ):
        """Test that BUILD Fleet orders are complete when named coast is selected."""
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.BUILD,
            source=classical_spain_province,
            unit_type=UnitType.FLEET,
            named_coast=classical_spain_nc_province,
        )
        assert order.complete is True

    @pytest.mark.django_db
    def test_build_fleet_order_incomplete_when_named_coast_missing(
        self, primary_phase_state, classical_spain_province
    ):
        """Test that BUILD Fleet orders are incomplete when named coast is missing."""
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.BUILD,
            source=classical_spain_province,
            unit_type=UnitType.FLEET,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_build_order_incomplete_when_unit_type_none(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.BUILD,
            source=classical_london_province,
            unit_type=None,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_support_order_complete_when_target_and_aux_set(
        self,
        primary_phase_state,
        classical_london_province,
        classical_english_channel_province,
        classical_spain_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=classical_london_province,
            target=classical_english_channel_province,
            aux=classical_spain_province,
        )
        assert order.complete is True

    @pytest.mark.django_db
    def test_support_order_incomplete_when_target_none(
        self, primary_phase_state, classical_london_province, classical_spain_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=classical_london_province,
            target=None,
            aux=classical_spain_province,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_support_order_incomplete_when_aux_none(
        self,
        primary_phase_state,
        classical_london_province,
        classical_english_channel_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=classical_london_province,
            target=classical_english_channel_province,
            aux=None,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_support_order_incomplete_when_both_target_and_aux_none(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=classical_london_province,
            target=None,
            aux=None,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_convoy_order_complete_when_target_and_aux_set(
        self,
        primary_phase_state,
        classical_english_channel_province,
        classical_london_province,
        classical_spain_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.CONVOY,
            source=classical_english_channel_province,
            target=classical_london_province,
            aux=classical_spain_province,
        )
        assert order.complete is True

    @pytest.mark.django_db
    def test_convoy_order_incomplete_when_target_none(
        self,
        primary_phase_state,
        classical_english_channel_province,
        classical_spain_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.CONVOY,
            source=classical_english_channel_province,
            target=None,
            aux=classical_spain_province,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_convoy_order_incomplete_when_aux_none(
        self,
        primary_phase_state,
        classical_english_channel_province,
        classical_london_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.CONVOY,
            source=classical_english_channel_province,
            target=classical_london_province,
            aux=None,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_move_via_convoy_order_complete_when_target_set(
        self,
        primary_phase_state,
        classical_london_province,
        classical_english_channel_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE_VIA_CONVOY,
            source=classical_london_province,
            target=classical_english_channel_province,
        )
        assert order.complete is True

    @pytest.mark.django_db
    def test_move_via_convoy_order_incomplete_when_target_none(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE_VIA_CONVOY,
            source=classical_london_province,
            target=None,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_convoy_order_incomplete_when_both_target_and_aux_none(
        self, primary_phase_state, classical_english_channel_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=OrderType.CONVOY,
            source=classical_english_channel_province,
            target=None,
            aux=None,
        )
        assert order.complete is False

    @pytest.mark.django_db
    def test_order_complete_with_none_order_type(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            order_type=None,
            source=classical_london_province,
        )
        assert order.complete is False


class TestGetOrderDataFromSelected:

    def test_empty_selected_returns_empty_dict(self):
        result = get_order_data_from_selected([])
        assert result == {}

    def test_none_selected_returns_empty_dict(self):
        result = get_order_data_from_selected(None)
        assert result == {}

    def test_only_source_returns_source(self):
        result = get_order_data_from_selected(["ber"])
        assert result == {"source": "ber"}

    def test_move_order_complete(self):
        result = get_order_data_from_selected(["ber", OrderType.MOVE, "kie"])
        expected = {"source": "ber", "order_type": OrderType.MOVE, "target": "kie"}
        assert result == expected

    def test_move_order_incomplete(self):
        result = get_order_data_from_selected(["ber", OrderType.MOVE])
        expected = {"source": "ber", "order_type": OrderType.MOVE}
        assert result == expected

    def test_build_order_complete(self):
        result = get_order_data_from_selected(["ber", OrderType.BUILD, UnitType.ARMY])
        expected = {
            "source": "ber",
            "order_type": OrderType.BUILD,
            "unit_type": UnitType.ARMY,
        }
        assert result == expected

    def test_build_order_incomplete(self):
        result = get_order_data_from_selected(["ber", OrderType.BUILD])
        expected = {"source": "ber", "order_type": OrderType.BUILD}
        assert result == expected

    def test_support_order_complete(self):
        result = get_order_data_from_selected(["ber", OrderType.SUPPORT, "pru", "war"])
        expected = {
            "source": "ber",
            "order_type": OrderType.SUPPORT,
            "aux": "pru",
            "target": "war",
        }
        assert result == expected

    def test_support_order_partial_aux_only(self):
        result = get_order_data_from_selected(["ber", OrderType.SUPPORT, "pru"])
        expected = {"source": "ber", "order_type": OrderType.SUPPORT, "aux": "pru"}
        assert result == expected

    def test_support_order_incomplete(self):
        result = get_order_data_from_selected(["ber", OrderType.SUPPORT])
        expected = {"source": "ber", "order_type": OrderType.SUPPORT}
        assert result == expected

    def test_convoy_order_complete(self):
        result = get_order_data_from_selected(["eng", OrderType.CONVOY, "lon", "bre"])
        expected = {
            "source": "eng",
            "order_type": OrderType.CONVOY,
            "aux": "lon",
            "target": "bre",
        }
        assert result == expected

    def test_convoy_order_partial_aux_only(self):
        result = get_order_data_from_selected(["eng", OrderType.CONVOY, "lon"])
        expected = {"source": "eng", "order_type": OrderType.CONVOY, "aux": "lon"}
        assert result == expected

    def test_convoy_order_incomplete(self):
        result = get_order_data_from_selected(["eng", OrderType.CONVOY])
        expected = {"source": "eng", "order_type": OrderType.CONVOY}
        assert result == expected

    def test_hold_order(self):
        result = get_order_data_from_selected(["ber", OrderType.HOLD])
        expected = {"source": "ber", "order_type": OrderType.HOLD}
        assert result == expected

    def test_move_via_convoy_order_complete(self):
        result = get_order_data_from_selected(["ber", OrderType.MOVE_VIA_CONVOY, "kie"])
        expected = {
            "source": "ber",
            "order_type": OrderType.MOVE_VIA_CONVOY,
            "target": "kie",
        }
        assert result == expected

    def test_move_via_convoy_order_incomplete(self):
        result = get_order_data_from_selected(["ber", OrderType.MOVE_VIA_CONVOY])
        expected = {"source": "ber", "order_type": OrderType.MOVE_VIA_CONVOY}
        assert result == expected

    def test_disband_order(self):
        result = get_order_data_from_selected(["ber", OrderType.DISBAND])
        expected = {"source": "ber", "order_type": OrderType.DISBAND}
        assert result == expected

    def test_build_order_with_named_coast(self):
        result = get_order_data_from_selected(
            ["spa", OrderType.BUILD, UnitType.FLEET, "spa/nc"]
        )
        expected = {
            "source": "spa",
            "order_type": OrderType.BUILD,
            "unit_type": UnitType.FLEET,
            "named_coast": "spa/nc",
        }
        assert result == expected

    def test_move_order_with_named_coast(self):
        result = get_order_data_from_selected(["lon", OrderType.MOVE, "spa", "spa/nc"])
        expected = {
            "source": "lon",
            "order_type": OrderType.MOVE,
            "target": "spa",
            "named_coast": "spa/nc",
        }
        assert result == expected

    def test_move_via_convoy_order_with_named_coast(self):
        result = get_order_data_from_selected(
            ["lon", OrderType.MOVE_VIA_CONVOY, "spa", "spa/nc"]
        )
        expected = {
            "source": "lon",
            "order_type": OrderType.MOVE_VIA_CONVOY,
            "target": "spa",
            "named_coast": "spa/nc",
        }
        assert result == expected


class TestOrderValidationLimits:
    """
    Test Order model validation for adjustment phase limits.
    """

    @pytest.mark.django_db
    def test_validation_allows_orders_under_limit(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        """Test that orders are allowed when under the adjustment phase limit."""
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.ordinal = phase.ordinal + 1
        phase.options = {
            "England": {
                "lon": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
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

        # Should be able to create one order without validation error
        order = Order(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
        )
        # This should not raise ValidationError
        order.clean()

    @pytest.mark.django_db
    def test_validation_prevents_orders_at_limit(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        """Test that ValidationError is raised when trying to create orders beyond the limit."""
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {
            "England": {
                "lon": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
                "par": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.ordinal = phase.ordinal + 1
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

        # Create first order (at limit)
        first_order = Order.objects.create(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
        )

        # Try to create second order - should raise ValidationError
        second_order = Order(
            phase_state=phase_state,
            source=classical_paris_province,
            order_type=OrderType.BUILD,
        )

        with pytest.raises(
            exceptions.ValidationError,
            match="Cannot create order: nation has reached maximum of 1 orders",
        ):
            second_order.clean()

    @pytest.mark.django_db
    def test_validation_balanced_nation_no_orders_allowed(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
    ):
        """Test that balanced nations cannot create any orders."""
        phase = active_game_with_phase_state.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.ordinal = phase.ordinal + 1
        phase.options = {
            "England": {
                "lon": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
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

        # Try to create order - should raise ValidationError
        order = Order(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
        )

        with pytest.raises(
            exceptions.ValidationError,
            match="Cannot create order: nation has reached maximum of 0 orders",
        ):
            order.clean()

    @pytest.mark.django_db
    def test_validation_allows_order_updates(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        """Test that existing orders can be updated without triggering validation errors."""
        phase = active_game_with_phase_state.current_phase
        phase.ordinal = phase.ordinal + 1
        phase.options = {
            "England": {
                "lon": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                        "Disband": {
                            "Next": {"bud": {"Next": {}, "Type": "SrcProvince"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.type = PhaseType.ADJUSTMENT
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

        # Create order (at limit)
        existing_order = Order.objects.create(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
        )

        # Update the existing order - should not raise ValidationError
        existing_order.order_type = OrderType.DISBAND
        existing_order.clean()  # This should pass

    @pytest.mark.django_db
    def test_validation_multiple_builds_allowed_under_limit(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
        classical_edinburgh_province,
    ):
        """Test that multiple orders are allowed when under the limit."""
        phase = active_game_with_phase_state.current_phase
        phase.ordinal = phase.ordinal + 1
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {
            "England": {
                "lon": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
                "par": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
                "edi": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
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

        # Should be able to create first order
        order1 = Order(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
        )
        order1.clean()  # Should pass
        order1.save()

        # Should be able to create second order
        order2 = Order(
            phase_state=phase_state,
            source=classical_paris_province,
            order_type=OrderType.BUILD,
        )
        order2.clean()  # Should pass
        order2.save()

        # Should be able to create third order
        order3 = Order(
            phase_state=phase_state,
            source=classical_edinburgh_province,
            order_type=OrderType.BUILD,
        )
        order3.clean()  # Should pass

    @pytest.mark.django_db
    def test_validation_disband_scenario(
        self,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        """Test validation for disband scenarios (surplus units)."""
        phase = active_game_with_phase_state.current_phase
        phase.ordinal = phase.ordinal + 1
        phase.type = PhaseType.ADJUSTMENT
        phase.options = {
            "England": {
                "lon": {
                    "Next": {
                        "Disband": {
                            "Next": {"bud": {"Next": {}, "Type": "SrcProvince"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
                "par": {
                    "Next": {
                        "Disband": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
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

        # Should be able to create one disband order
        order1 = Order(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.DISBAND,
        )
        order1.clean()  # Should pass
        order1.save()

        # Try to create second disband order - should raise ValidationError
        order2 = Order(
            phase_state=phase_state,
            source=classical_paris_province,
            order_type=OrderType.DISBAND,
        )

        with pytest.raises(
            exceptions.ValidationError,
            match="Cannot create order: nation has reached maximum of 1 orders",
        ):
            order2.clean()


class TestOrderCreateViewAdjustmentCap:
    """Test that the API enforces adjustment phase build/disband caps."""

    @pytest.mark.django_db
    def test_second_build_rejected_when_cap_reached(
        self,
        authenticated_client,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
        classical_paris_province,
    ):
        game = active_game_with_phase_state
        phase = game.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.ordinal = phase.ordinal + 1
        phase.options = {
            "England": {
                "lon": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
                "par": {
                    "Next": {
                        "Build": {
                            "Next": {"Army": {"Next": {}, "Type": "UnitType"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.save()
        # 3 SCs (edi from fixture, lon, par), 2 units (edi from fixture, lon) → 1 build allowed
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_london_province
        )
        phase.supply_centers.create(
            nation=classical_england_nation, province=classical_paris_province
        )
        phase.units.create(
            type="Army",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        url = reverse("order-create", args=[game.id])

        response = authenticated_client.post(
            url, {"selected": ["lon", "Build", "Army"]}, format="json"
        )
        assert response.status_code == status.HTTP_201_CREATED

        response = authenticated_client.post(
            url, {"selected": ["par", "Build", "Army"]}, format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_second_disband_rejected_when_cap_reached(
        self,
        authenticated_client,
        active_game_with_phase_state,
        classical_england_nation,
        classical_edinburgh_province,
        classical_london_province,
    ):
        game = active_game_with_phase_state
        phase = game.current_phase
        phase.type = PhaseType.ADJUSTMENT
        phase.ordinal = phase.ordinal + 1
        phase.options = {
            "England": {
                "edi": {
                    "Next": {
                        "Disband": {
                            "Next": {"edi": {"Next": {}, "Type": "SrcProvince"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
                "lon": {
                    "Next": {
                        "Disband": {
                            "Next": {"lon": {"Next": {}, "Type": "SrcProvince"}},
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.save()
        # 1 SC (edi from fixture), 2 units (edi from fixture, lon) → 1 disband needed
        phase.units.create(
            type="Army",
            nation=classical_england_nation,
            province=classical_london_province,
        )

        url = reverse("order-create", args=[game.id])

        response = authenticated_client.post(
            url, {"selected": ["edi", "Disband"]}, format="json"
        )
        assert response.status_code == status.HTTP_201_CREATED

        response = authenticated_client.post(
            url, {"selected": ["lon", "Disband"]}, format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST


class TestOrderNamedCoastStep:

    @pytest.mark.django_db
    def test_build_fleet_step_selects_named_coast_when_source_has_named_coasts(
        self, primary_phase_state, classical_spain_province
    ):
        """Test that BUILD Fleet orders require named coast selection when source has named coasts."""
        order = Order(
            phase_state=primary_phase_state,
            source=classical_spain_province,
            order_type=OrderType.BUILD,
            unit_type=UnitType.FLEET,
        )

        assert order.step == OrderCreationStep.SELECT_NAMED_COAST

    @pytest.mark.django_db
    def test_build_army_step_does_not_select_named_coast(
        self, primary_phase_state, classical_spain_province
    ):
        """Test that BUILD Army orders do not require named coast selection."""
        order = Order(
            phase_state=primary_phase_state,
            source=classical_spain_province,
            order_type=OrderType.BUILD,
            unit_type=UnitType.ARMY,
        )

        assert order.step == OrderCreationStep.COMPLETED

    @pytest.mark.django_db
    def test_build_fleet_step_completed_when_named_coast_selected(
        self, primary_phase_state, classical_spain_province, classical_spain_nc_province
    ):
        """Test that BUILD Fleet orders are completed when named coast is selected."""
        order = Order(
            phase_state=primary_phase_state,
            source=classical_spain_province,
            order_type=OrderType.BUILD,
            unit_type=UnitType.FLEET,
            named_coast=classical_spain_nc_province,
        )

        assert order.step == OrderCreationStep.COMPLETED

    @pytest.mark.django_db
    def test_build_fleet_step_does_not_select_named_coast_when_source_has_no_named_coasts(
        self, primary_phase_state, classical_london_province
    ):
        """Test that BUILD Fleet orders do not require named coast selection when source has no named coasts."""
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
            unit_type=UnitType.FLEET,
        )

        assert order.step == OrderCreationStep.COMPLETED

    @pytest.mark.django_db
    def test_move_fleet_step_selects_named_coast_when_target_has_named_coasts(
        self,
        primary_phase_state,
        classical_london_province,
        classical_spain_province,
        classical_england_nation,
    ):
        """Test that MOVE Fleet orders require named coast selection when target has named coasts."""
        phase = primary_phase_state.phase
        # Create a fleet unit at the source
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
            target=classical_spain_province,
        )

        assert order.step == OrderCreationStep.SELECT_NAMED_COAST

    @pytest.mark.django_db
    def test_move_army_step_does_not_select_named_coast(
        self,
        primary_phase_state,
        classical_london_province,
        classical_spain_province,
        classical_england_nation,
    ):
        """Test that MOVE Army orders do not require named coast selection."""
        phase = primary_phase_state.phase
        # Create an army unit at the source
        phase.units.create(
            type=UnitType.ARMY,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
            target=classical_spain_province,
        )

        assert order.step == OrderCreationStep.COMPLETED

    @pytest.mark.django_db
    def test_move_fleet_step_completed_when_named_coast_selected(
        self,
        primary_phase_state,
        classical_london_province,
        classical_spain_province,
        classical_spain_nc_province,
        classical_england_nation,
    ):
        """Test that MOVE Fleet orders are completed when named coast is selected."""
        phase = primary_phase_state.phase
        # Create a fleet unit at the source
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
            target=classical_spain_province,
            named_coast=classical_spain_nc_province,
        )

        assert order.step == OrderCreationStep.COMPLETED

    @pytest.mark.django_db
    def test_move_fleet_step_does_not_select_named_coast_when_target_has_no_named_coasts(
        self,
        primary_phase_state,
        classical_london_province,
        classical_paris_province,
        classical_england_nation,
    ):
        """Test that MOVE Fleet orders do not require named coast selection when target has no named coasts."""
        phase = primary_phase_state.phase
        # Create a fleet unit at the source
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
            target=classical_paris_province,
        )

        assert order.step == OrderCreationStep.COMPLETED

    @pytest.mark.django_db
    def test_move_fleet_step_selects_named_coast_when_fleet_on_named_coast(
        self,
        primary_phase_state,
        classical_spain_province,
        classical_spain_sc_province,
        classical_stp_province,
        classical_england_nation,
    ):
        """A fleet on a named coast must still be found when its order source is the
        parent province. Regression for DIPLICITY-API-6W where source_unit returned
        None and step raised AttributeError on source_unit.type."""
        phase = primary_phase_state.phase
        # Unit lives on the named coast child; the order source is the parent province.
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_spain_sc_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            source=classical_spain_province,
            order_type=OrderType.MOVE,
            target=classical_stp_province,
        )

        assert order.step == OrderCreationStep.SELECT_NAMED_COAST


class TestOrderNamedCoastTitles:

    @pytest.mark.django_db
    def test_build_named_coast_title(
        self, primary_phase_state, classical_spain_province
    ):
        """Test title generation for BUILD named coast selection."""
        order = Order(
            phase_state=primary_phase_state,
            source=classical_spain_province,
            order_type=OrderType.BUILD,
            unit_type=UnitType.FLEET,
        )

        assert order.title == "Select which coast of Spain to build a fleet on"

    @pytest.mark.django_db
    def test_move_named_coast_title(
        self,
        primary_phase_state,
        classical_london_province,
        classical_spain_province,
        classical_england_nation,
    ):
        """Test title generation for MOVE named coast selection."""
        phase = primary_phase_state.phase
        # Create a fleet unit at the source
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
            target=classical_spain_province,
        )

        assert order.title == "Select which coast of Spain to move to"


class TestOrderNamedCoastSelectedProperty:

    @pytest.mark.django_db
    def test_selected_includes_named_coast_for_build_order(
        self, primary_phase_state, classical_spain_province, classical_spain_nc_province
    ):
        """Test that selected property includes named_coast for BUILD orders."""
        order = Order(
            phase_state=primary_phase_state,
            source=classical_spain_province,
            order_type=OrderType.BUILD,
            unit_type=UnitType.FLEET,
            named_coast=classical_spain_nc_province,
        )

        expected = ["spa", "Build", "Fleet", "spa/nc"]
        assert order.selected == expected

    @pytest.mark.django_db
    def test_selected_includes_named_coast_for_move_order(
        self,
        primary_phase_state,
        classical_london_province,
        classical_spain_province,
        classical_spain_nc_province,
    ):
        """Test that selected property includes named_coast for MOVE orders."""
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
            target=classical_spain_province,
            named_coast=classical_spain_nc_province,
        )

        expected = ["lon", "Move", "spa", "spa/nc"]
        assert order.selected == expected

    @pytest.mark.django_db
    def test_selected_does_not_include_named_coast_when_none(
        self, primary_phase_state, classical_london_province, classical_paris_province
    ):
        """Test that selected property does not include named_coast when it's None."""
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
            target=classical_paris_province,
            named_coast=None,
        )

        expected = ["lon", "Move", "par"]
        assert order.selected == expected


class TestOrderNamedCoastCreation:

    @pytest.mark.django_db
    def test_order_create_build_fleet_with_named_coast(
        self,
        authenticated_client,
        game_with_options,
        primary_user,
        classical_spain_province,
        classical_spain_nc_province,
    ):
        """Test creating a BUILD Fleet order with named coast selection."""
        game = game_with_options
        phase = game.current_phase

        # Set up options for Spain with named coasts
        phase.options = {
            "England": {
                "spa": {
                    "Next": {
                        "Build": {
                            "Next": {
                                "Fleet": {
                                    "Next": {
                                        "spa/nc": {"Next": {}, "Type": "SrcProvince"},
                                        "spa/sc": {"Next": {}, "Type": "SrcProvince"},
                                    },
                                    "Type": "UnitType",
                                },
                            },
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.save()

        url = reverse("order-create", args=[game.id])
        data = {"selected": ["spa", "Build", "Fleet", "spa/nc"]}
        response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

        order = Order.objects.first()
        assert order.source == classical_spain_province
        assert order.order_type == OrderType.BUILD
        assert order.unit_type == UnitType.FLEET
        assert order.named_coast == classical_spain_nc_province
        assert order.complete is True

    @pytest.mark.django_db
    def test_order_create_move_fleet_with_named_coast(
        self,
        authenticated_client,
        game_with_options,
        primary_user,
        classical_london_province,
        classical_spain_province,
        classical_spain_nc_province,
        classical_england_nation,
    ):
        """Test creating a MOVE Fleet order with named coast selection."""
        game = game_with_options
        phase = game.current_phase

        # Create a fleet unit at London
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        # Set up options for London to move to Spain with named coasts
        phase.options = {
            "England": {
                "lon": {
                    "Next": {
                        "Move": {
                            "Next": {
                                "spa": {
                                    "Next": {
                                        "spa/nc": {"Next": {}, "Type": "Province"},
                                        "spa/sc": {"Next": {}, "Type": "Province"},
                                    },
                                    "Type": "Province",
                                },
                            },
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.save()

        url = reverse("order-create", args=[game.id])
        data = {"selected": ["lon", "Move", "spa", "spa/nc"]}
        response = authenticated_client.post(url, data, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        assert Order.objects.count() == 1

        order = Order.objects.first()
        assert order.source == classical_london_province
        assert order.order_type == OrderType.MOVE
        assert order.target == classical_spain_province
        assert order.named_coast == classical_spain_nc_province
        assert order.complete is True

    @pytest.mark.django_db
    def test_order_create_build_fleet_step_by_step(
        self,
        authenticated_client,
        game_with_options,
        primary_user,
        classical_spain_province,
    ):
        """Test creating a BUILD Fleet order step by step with named coast selection."""
        game = game_with_options
        phase = game.current_phase

        # Set up options for Spain with named coasts
        phase.options = {
            "England": {
                "spa": {
                    "Next": {
                        "Build": {
                            "Next": {
                                "Fleet": {
                                    "Next": {
                                        "spa/nc": {"Next": {}, "Type": "SrcProvince"},
                                        "spa/sc": {"Next": {}, "Type": "SrcProvince"},
                                    },
                                    "Type": "UnitType",
                                },
                            },
                            "Type": "OrderType",
                        },
                    },
                    "Type": "Province",
                },
            },
        }
        phase.save()

        url = reverse("order-create", args=[game.id])

        # Step 1: Select source
        data = {"selected": ["spa"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["step"] == OrderCreationStep.SELECT_ORDER_TYPE

        # Step 2: Select order type
        data = {"selected": ["spa", "Build"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["step"] == OrderCreationStep.SELECT_UNIT_TYPE

        # Step 3: Select unit type
        data = {"selected": ["spa", "Build", "Fleet"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["step"] == OrderCreationStep.SELECT_NAMED_COAST
        assert (
            response.data["title"] == "Select which coast of Spain to build a fleet on"
        )

        # Step 4: Select named coast
        data = {"selected": ["spa", "Build", "Fleet", "spa/nc"]}
        response = authenticated_client.post(url, data, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["step"] == OrderCreationStep.COMPLETED
        assert response.data["complete"] is True
        assert Order.objects.count() == 1


class TestOrderSummary:

    @pytest.mark.django_db
    def test_hold_order_summary(self, primary_phase_state, classical_london_province):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.HOLD,
        )
        assert order.summary == "Hold"

    @pytest.mark.django_db
    def test_disband_order_summary(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.DISBAND,
        )
        assert order.summary == "Disband"

    @pytest.mark.django_db
    def test_build_army_order_summary(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
            unit_type=UnitType.ARMY,
        )
        assert order.summary == "Build army"

    @pytest.mark.django_db
    def test_build_fleet_order_summary(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
            unit_type=UnitType.FLEET,
        )
        assert order.summary == "Build fleet"

    @pytest.mark.django_db
    def test_build_fleet_with_named_coast_summary(
        self, primary_phase_state, classical_spain_province, classical_spain_nc_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_spain_province,
            order_type=OrderType.BUILD,
            unit_type=UnitType.FLEET,
            named_coast=classical_spain_nc_province,
        )
        assert order.summary == "Build fleet"

    @pytest.mark.django_db
    def test_move_order_summary(
        self,
        primary_phase_state,
        classical_london_province,
        classical_english_channel_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
            target=classical_english_channel_province,
        )
        assert order.summary == "Move to English Channel"

    @pytest.mark.django_db
    def test_move_via_convoy_order_summary(
        self, primary_phase_state, classical_london_province, classical_paris_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE_VIA_CONVOY,
            target=classical_paris_province,
        )
        assert order.summary == "Move via convoy to Paris"

    @pytest.mark.django_db
    def test_support_hold_order_summary(
        self,
        primary_phase_state,
        classical_london_province,
        classical_english_channel_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.SUPPORT,
            aux=classical_english_channel_province,
            target=classical_english_channel_province,
        )
        assert order.summary == "Support English Channel to hold"

    @pytest.mark.django_db
    def test_support_move_order_summary(
        self,
        primary_phase_state,
        classical_london_province,
        classical_english_channel_province,
        classical_paris_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.SUPPORT,
            aux=classical_english_channel_province,
            target=classical_paris_province,
        )
        assert order.summary == "Support English Channel to Paris"

    @pytest.mark.django_db
    def test_convoy_order_summary(
        self,
        primary_phase_state,
        classical_english_channel_province,
        classical_london_province,
        classical_paris_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_english_channel_province,
            order_type=OrderType.CONVOY,
            aux=classical_london_province,
            target=classical_paris_province,
        )
        assert order.summary == "Convoy London to Paris"

    @pytest.mark.django_db
    def test_incomplete_order_summary_is_none(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
            target=None,
        )
        assert order.summary is None

    @pytest.mark.django_db
    def test_no_order_type_summary_is_none(
        self, primary_phase_state, classical_london_province
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=None,
        )
        assert order.summary is None


class TestOrderSourceUnit:

    @pytest.mark.django_db
    def test_source_unit_returns_unit_at_source_province(
        self,
        primary_phase_state,
        classical_london_province,
        classical_england_nation,
    ):
        phase = primary_phase_state.phase
        unit = phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.HOLD,
        )

        assert order.source_unit == unit
        assert order.source_unit.type == UnitType.FLEET
        assert order.source_unit.province == classical_london_province

    @pytest.mark.django_db
    def test_source_unit_returns_none_when_no_unit_at_source(
        self,
        primary_phase_state,
        classical_london_province,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.BUILD,
        )

        assert order.source_unit is None

    @pytest.mark.django_db
    def test_source_unit_returns_none_when_source_is_none(
        self,
        primary_phase_state,
    ):
        order = Order(
            phase_state=primary_phase_state,
            source=None,
            order_type=None,
        )

        assert order.source_unit is None

    @pytest.mark.django_db
    def test_source_unit_with_multiple_units_in_movement_phase_returns_first(
        self,
        primary_phase_state,
        classical_london_province,
        classical_england_nation,
        classical_france_nation,
    ):
        phase = primary_phase_state.phase
        assert phase.type == PhaseType.MOVEMENT

        fleet_unit = phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        army_unit = phase.units.create(
            type=UnitType.ARMY,
            nation=classical_france_nation,
            province=classical_london_province,
        )

        order = Order(
            phase_state=primary_phase_state,
            source=classical_london_province,
            order_type=OrderType.HOLD,
        )

        result = order.source_unit
        assert result is not None
        assert result in [fleet_unit, army_unit]

    @pytest.mark.django_db
    def test_source_unit_returns_dislodged_unit_during_retreat_phase(
        self,
        order_active_game,
        primary_user,
        retreat_phase,
        classical_london_province,
        classical_england_nation,
        classical_france_nation,
    ):
        phase = retreat_phase(order_active_game)
        phase_state = phase.phase_states.get(member__user=primary_user)

        army_unit = phase.units.create(
            type=UnitType.ARMY,
            nation=classical_england_nation,
            province=classical_london_province,
            dislodged=True,
        )

        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_france_nation,
            province=classical_london_province,
            dislodged=False,
        )

        order = Order(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.MOVE,
        )

        assert order.source_unit == army_unit
        assert order.source_unit.type == UnitType.ARMY
        assert order.source_unit.dislodged is True


class MockProvince:
    def __init__(self, name):
        self.name = name


MOCK_PROVINCES = {
    "lon": MockProvince("London"),
    "edi": MockProvince("Edinburgh"),
    "eng": MockProvince("English Channel"),
    "nth": MockProvince("North Sea"),
    "wal": MockProvince("Wales"),
    "yor": MockProvince("Yorkshire"),
    "bel": MockProvince("Belgium"),
    "mid": MockProvince("Mid-Atlantic Ocean"),
    "spa": MockProvince("Spain"),
    "spa/nc": MockProvince("Spain (NC)"),
    "spa/sc": MockProvince("Spain (SC)"),
    "mun": MockProvince("Munich"),
    "bre": MockProvince("Brest"),
    "stp": MockProvince("St. Petersburg"),
    "stp/nc": MockProvince("St. Petersburg (NC)"),
    "stp/sc": MockProvince("St. Petersburg (SC)"),
    "par": MockProvince("Paris"),
    "bur": MockProvince("Burgundy"),
    "sev": MockProvince("Sevastopol"),
    "rum": MockProvince("Rumania"),
    "gal": MockProvince("Galicia"),
    "tri": MockProvince("Trieste"),
    "vie": MockProvince("Vienna"),
    "bud": MockProvince("Budapest"),
    "ser": MockProvince("Serbia"),
}


class TestFlattenOptions:

    def test_hold(self):
        options = {"lon": {"Hold": {}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 1
        assert result[0]["source"] == {"id": "lon", "label": "London"}
        assert result[0]["order_type"] == {"id": "Hold", "label": "Hold"}
        assert result[0]["target"] is None
        assert result[0]["aux"] is None
        assert result[0]["unit_type"] is None
        assert result[0]["named_coast"] is None

    def test_disband(self):
        options = {"lon": {"Disband": {}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 1
        assert result[0]["order_type"] == {"id": "Disband", "label": "Disband"}
        assert result[0]["target"] is None
        assert result[0]["aux"] is None
        assert result[0]["unit_type"] is None
        assert result[0]["named_coast"] is None

    def test_move_simple(self):
        options = {"lon": {"Move": {"eng": {}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 1
        assert result[0]["source"] == {"id": "lon", "label": "London"}
        assert result[0]["order_type"] == {"id": "Move", "label": "Move"}
        assert result[0]["target"] == {"id": "eng", "label": "English Channel"}
        assert result[0]["named_coast"] is None

    def test_move_to_named_coast(self):
        options = {"mid": {"Move": {"spa": {"spa/nc": {}, "spa/sc": {}}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 2
        assert result[0]["target"] == {"id": "spa", "label": "Spain"}
        assert result[0]["named_coast"] == {"id": "spa/nc", "label": "Spain (NC)"}
        assert result[1]["target"] == {"id": "spa", "label": "Spain"}
        assert result[1]["named_coast"] == {"id": "spa/sc", "label": "Spain (SC)"}

    def test_move_via_convoy(self):
        options = {"lon": {"MoveViaConvoy": {"bel": {}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 1
        assert result[0]["order_type"] == {
            "id": "MoveViaConvoy",
            "label": "MoveViaConvoy",
        }
        assert result[0]["target"] == {"id": "bel", "label": "Belgium"}

    def test_support(self):
        options = {"lon": {"Support": {"wal": {"yor": {}}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 1
        assert result[0]["source"] == {"id": "lon", "label": "London"}
        assert result[0]["order_type"] == {"id": "Support", "label": "Support"}
        assert result[0]["aux"] == {"id": "wal", "label": "Wales"}
        assert result[0]["target"] == {"id": "yor", "label": "Yorkshire"}

    def test_convoy(self):
        options = {"nth": {"Convoy": {"yor": {"bel": {}}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 1
        assert result[0]["aux"] == {"id": "yor", "label": "Yorkshire"}
        assert result[0]["target"] == {"id": "bel", "label": "Belgium"}

    def test_build_army(self):
        options = {"mun": {"Build": {"Army": {}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 1
        assert result[0]["unit_type"] == {"id": "Army", "label": "Army"}
        assert result[0]["named_coast"] is None

    def test_build_fleet_no_coast(self):
        options = {"bre": {"Build": {"Fleet": {}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 1
        assert result[0]["unit_type"] == {"id": "Fleet", "label": "Fleet"}
        assert result[0]["named_coast"] is None

    def test_build_fleet_with_coast(self):
        options = {"stp": {"Build": {"Fleet": {"stp/nc": {}, "stp/sc": {}}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 2
        assert result[0]["unit_type"] == {"id": "Fleet", "label": "Fleet"}
        assert result[0]["named_coast"] == {
            "id": "stp/nc",
            "label": "St. Petersburg (NC)",
        }
        assert result[1]["named_coast"] == {
            "id": "stp/sc",
            "label": "St. Petersburg (SC)",
        }

    def test_multiple_order_types(self):
        options = {"lon": {"Hold": {}, "Move": {"eng": {}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 2
        order_types = {r["order_type"]["id"] for r in result}
        assert order_types == {"Hold", "Move"}

    def test_labels_populated(self):
        options = {"lon": {"Move": {"eng": {}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        order = result[0]
        for field in ["source", "order_type", "target"]:
            assert "id" in order[field]
            assert "label" in order[field]
            assert isinstance(order[field]["id"], str)
            assert isinstance(order[field]["label"], str)

    def test_unknown_province_uses_id_as_label(self):
        options = {"xyz": {"Hold": {}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert result[0]["source"] == {"id": "xyz", "label": "xyz"}

    def test_multiple_sources(self):
        options = {
            "lon": {"Hold": {}},
            "edi": {"Hold": {}},
        }
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 2
        sources = {r["source"]["id"] for r in result}
        assert sources == {"lon", "edi"}

    def test_support_multiple_targets(self):
        options = {"lon": {"Support": {"wal": {"yor": {}, "eng": {}}}}}
        result = flatten_options(options, MOCK_PROVINCES)
        assert len(result) == 2
        targets = {r["target"]["id"] for r in result}
        assert targets == {"yor", "eng"}

    def test_all_fields_present(self):
        options = {"lon": {"Hold": {}}}
        result = flatten_options(options, MOCK_PROVINCES)
        expected_keys = {
            "source",
            "order_type",
            "target",
            "aux",
            "unit_type",
            "named_coast",
        }
        assert set(result[0].keys()) == expected_keys

    def test_empty_options(self):
        result = flatten_options({}, MOCK_PROVINCES)
        assert result == []


class TestOrderOptionsView:

    @pytest.mark.django_db
    def test_auth_required(self, unauthenticated_client, game_with_options):
        url = reverse("order-options", args=[game_with_options.id])
        response = unauthenticated_client.get(url)
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_non_member_returns_no_options(
        self, game_with_options, tertiary_user, authenticated_client_factory
    ):
        client = authenticated_client_factory(tertiary_user)
        url = reverse("order-options", args=[game_with_options.id])
        response = client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["orders"] == []

    @pytest.mark.django_db
    def test_kicked_member_returns_no_options(
        self, authenticated_client, game_with_options, primary_user
    ):
        game_with_options.members.filter(user=primary_user).update(
            removed_at=timezone.now()
        )
        url = reverse("order-options", args=[game_with_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["orders"] == []

    @pytest.mark.django_db
    def test_eliminated_member_returns_no_options(
        self, authenticated_client, game_with_options, primary_user
    ):
        game_with_options.members.filter(user=primary_user).update(
            eliminated_at=timezone.now()
        )
        url = reverse("order-options", args=[game_with_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["orders"] == []

    @pytest.mark.django_db
    def test_civil_disorder_member_returns_no_options(
        self, authenticated_client, game_with_options, primary_user
    ):
        game_with_options.members.filter(user=primary_user).update(
            civil_disorder_at=timezone.now()
        )
        url = reverse("order-options", args=[game_with_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["orders"] == []

    @pytest.mark.django_db
    def test_returns_own_nation_options(self, authenticated_client, game_with_options):
        url = reverse("order-options", args=[game_with_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert "orders" in response.data
        assert "field_order" in response.data
        assert isinstance(response.data["orders"], list)
        assert len(response.data["orders"]) > 0
        sources = {o["source"]["id"] for o in response.data["orders"]}
        assert "bud" in sources

    @pytest.mark.django_db
    def test_response_shape(self, authenticated_client, game_with_options):
        url = reverse("order-options", args=[game_with_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        order = response.data["orders"][0]
        expected_keys = {
            "source",
            "order_type",
            "target",
            "aux",
            "unit_type",
            "named_coast",
        }
        assert set(order.keys()) == expected_keys

        assert "id" in order["source"]
        assert "label" in order["source"]

    @pytest.mark.django_db
    def test_null_fields_present(self, authenticated_client, game_with_options):
        url = reverse("order-options", args=[game_with_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        for order in response.data["orders"]:
            assert "source" in order
            assert "order_type" in order
            assert "target" in order
            assert "aux" in order
            assert "unit_type" in order
            assert "named_coast" in order

    @pytest.mark.django_db
    def test_field_order_present(self, authenticated_client, game_with_options):
        url = reverse("order-options", args=[game_with_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        field_order = response.data["field_order"]
        assert "Hold" in field_order
        assert "Move" in field_order
        assert "Support" in field_order
        assert "Build" in field_order

    @pytest.mark.django_db
    def test_labels_populated(self, authenticated_client, game_with_options):
        url = reverse("order-options", args=[game_with_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        for order in response.data["orders"]:
            for field_name in [
                "source",
                "order_type",
                "target",
                "aux",
                "unit_type",
                "named_coast",
            ]:
                field = order[field_name]
                if field is not None:
                    assert "id" in field
                    assert "label" in field
                    assert isinstance(field["id"], str)
                    assert isinstance(field["label"], str)

    @pytest.mark.django_db
    def test_convoy_product_options_match_expanded_convoy_tree(
        self, authenticated_client, game_with_options
    ):
        phase = game_with_options.current_phase
        url = reverse("order-options", args=[game_with_options.id])
        phase.options["England"]["bud"]["Next"]["Convoy"] = {
            "Next": {
                "bud": {
                    "Next": {
                        aux: {
                            "Next": {
                                target: {"Next": {}, "Type": "Province"}
                                for target in ("rum", "sev")
                                if target != aux
                            },
                            "Type": "Province",
                        }
                        for aux in ("sev", "vie")
                    },
                    "Type": "SrcProvince",
                }
            },
            "Type": "OrderType",
        }
        phase.save()
        expanded = authenticated_client.get(url).data["orders"]

        phase.options["England"]["bud"]["Next"]["Convoy"] = {
            "Type": "ConvoyProduct",
            "Aux": ["sev", "vie"],
            "Target": ["rum", "sev"],
        }
        phase.save()
        compact = authenticated_client.get(url).data["orders"]

        assert compact == expanded
        assert [
            (o["aux"]["id"], o["target"]["id"])
            for o in compact
            if o["order_type"]["id"] == "Convoy"
        ] == [("sev", "rum"), ("vie", "rum"), ("vie", "sev")]

    @pytest.mark.django_db
    def test_sandbox_returns_all_nations(
        self, authenticated_client, sandbox_game_with_phase_options
    ):
        url = reverse("order-options", args=[sandbox_game_with_phase_options.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["orders"]) > 0

    @pytest.mark.django_db
    def test_response_has_revalidation_headers(
        self, authenticated_client, game_with_options
    ):
        response = authenticated_client.get(
            reverse("order-options", args=[game_with_options.id])
        )
        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"]
        assert response["Cache-Control"] == "private, no-cache"

    @pytest.mark.django_db
    @pytest.mark.parametrize("weaken", [False, True])
    def test_unchanged_options_return_304(
        self, authenticated_client, game_with_options, weaken
    ):
        url = reverse("order-options", args=[game_with_options.id])
        etag = authenticated_client.get(url)["ETag"]

        response = authenticated_client.get(
            url, HTTP_IF_NONE_MATCH=f"W/{etag}" if weaken else etag
        )

        assert response.status_code == status.HTTP_304_NOT_MODIFIED
        assert response.content == b""
        assert response["ETag"] == etag
        assert response["Cache-Control"] == "private, no-cache"

    @pytest.mark.django_db
    def test_new_phase_returns_200_with_new_etag(
        self, authenticated_client, game_with_options, sample_options
    ):
        game = game_with_options
        url = reverse("order-options", args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        previous = game.current_phase
        previous.status = PhaseStatus.COMPLETED
        previous.save()
        game.phases.create(
            variant=game.variant,
            season="Fall",
            year=1901,
            type="Movement",
            status=PhaseStatus.ACTIVE,
            ordinal=previous.ordinal + 1,
            options=sample_options,
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_losing_a_nation_returns_200_with_new_etag(
        self, authenticated_client, game_with_options, primary_user
    ):
        url = reverse("order-options", args=[game_with_options.id])
        etag = authenticated_client.get(url)["ETag"]
        member = game_with_options.members.get(user=primary_user)
        member.eliminated_at = timezone.now()
        member.save()

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["orders"] == []
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_etag_differs_between_nations(
        self,
        authenticated_client,
        game_with_options,
        secondary_user,
        authenticated_client_factory,
    ):
        url = reverse("order-options", args=[game_with_options.id])
        etag = authenticated_client.get(url)["ETag"]

        response = authenticated_client_factory(secondary_user).get(
            url, HTTP_IF_NONE_MATCH=etag
        )

        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"] != etag


class TestSourceCoast:

    @pytest.mark.django_db
    def test_source_coast_returns_coast_for_fleet_on_named_coast(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_stp_province,
        classical_stp_sc_province,
        classical_russia_nation,
    ):
        game = order_active_game
        phase = game.current_phase
        phase_state = phase.phase_states.get(member__user=primary_user)

        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_russia_nation,
            province=classical_stp_sc_province,
        )

        Order.objects.create(
            phase_state=phase_state,
            order_type=OrderType.HOLD,
            source=classical_stp_province,
        )

        url = reverse("order-list", args=[game.id, phase.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        order_data = next(o for o in response.data if o["source"]["id"] == "stp")
        assert order_data["source_coast"] is not None
        assert order_data["source_coast"]["id"] == "stp/sc"

    @pytest.mark.django_db
    def test_source_coast_returns_null_for_regular_province(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_london_province,
        classical_english_channel_province,
    ):
        game = order_active_game
        phase = game.current_phase
        phase_state = phase.phase_states.get(member__user=primary_user)

        Order.objects.create(
            phase_state=phase_state,
            order_type=OrderType.MOVE,
            source=classical_london_province,
            target=classical_english_channel_province,
        )

        url = reverse("order-list", args=[game.id, phase.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        order_data = next(o for o in response.data if o["source"]["id"] == "lon")
        assert order_data["source_coast"] is None


class TestOrderNamedCoastDisplay:

    @pytest.mark.django_db
    def test_support_source_on_named_coast_exposes_source_coast(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_england_nation,
        classical_stp_province,
        classical_stp_nc_province,
        classical_wales_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)

        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_stp_nc_province,
        )
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=classical_stp_province,
            aux=classical_wales_province,
            target=classical_wales_province,
        )

        url = reverse("order-list", args=[game.id, phase.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        order_data = response.data[0]
        assert order_data["source_coast"]["id"] == "stp/nc"

    @pytest.mark.django_db
    def test_support_into_named_coast_shows_coast_when_known(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_england_nation,
        classical_spain_province,
        classical_spain_sc_province,
        classical_stp_province,
        classical_stp_nc_province,
        classical_wales_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)

        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_stp_nc_province,
        )
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_wales_province,
        )
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_stp_province,
            target=classical_spain_province,
            named_coast=classical_spain_sc_province,
        )
        support = Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=classical_wales_province,
            aux=classical_stp_province,
            target=classical_spain_province,
        )

        phase.status = PhaseStatus.COMPLETED
        phase.save()

        url = reverse("order-list", args=[game.id, phase.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        support_data = next(
            o for o in response.data if o["source"]["id"] == support.source.province_id
        )
        assert support_data["target_coast"]["id"] == "spa/sc"
        assert support_data["summary"] == "Support St. Petersburg (NC) to Spain (SC)"

    @pytest.mark.django_db
    def test_support_into_named_coast_falls_back_to_parent_when_unknown(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        secondary_user,
        classical_england_nation,
        classical_france_nation,
        classical_spain_province,
        classical_spain_sc_province,
        classical_stp_province,
        classical_wales_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)
        secondary_phase_state = phase.phase_states.get(member__user=secondary_user)

        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_france_nation,
            province=classical_stp_province,
        )
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_wales_province,
        )
        Order.objects.create(
            phase_state=secondary_phase_state,
            order_type=OrderType.MOVE,
            source=classical_stp_province,
            target=classical_spain_province,
            named_coast=classical_spain_sc_province,
        )
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=classical_wales_province,
            aux=classical_stp_province,
            target=classical_spain_province,
        )

        url = reverse("order-list", args=[game.id, phase.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data) == 1
        support_data = response.data[0]
        assert support_data["target_coast"] is None
        assert support_data["summary"] == "Support St. Petersburg to Spain"

    @pytest.mark.django_db
    def test_support_hold_shows_aux_current_coast(
        self,
        authenticated_client,
        order_active_game,
        primary_user,
        classical_england_nation,
        classical_spain_province,
        classical_spain_sc_province,
        classical_wales_province,
    ):
        game = order_active_game
        phase = game.current_phase
        primary_phase_state = phase.phase_states.get(member__user=primary_user)

        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_spain_sc_province,
        )
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_wales_province,
        )
        Order.objects.create(
            phase_state=primary_phase_state,
            order_type=OrderType.SUPPORT,
            source=classical_wales_province,
            aux=classical_spain_province,
            target=classical_spain_province,
        )

        url = reverse("order-list", args=[game.id, phase.id])
        response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        support_data = response.data[0]
        assert support_data["summary"] == "Support Spain (SC) to hold"
