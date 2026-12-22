import re
from io import StringIO

import psycopg
import pytest
from adjudicator import service as adjudication_service
from unittest.mock import patch
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from django.test.utils import CaptureQueriesContext, override_settings
from django.db import connection, connections
from django.utils import timezone
from datetime import time, timedelta
from zoneinfo import ZoneInfo
from rest_framework import status
from common.constants import (
    CommitmentBand,
    CommitmentEvent,
    PhaseStatus,
    PhaseType,
    GameStatus,
    MovementPhaseDuration,
    DeadlineMode,
    OrderType,
    PhaseFrequency,
    UnitType,
    CommitmentRequirement,
    PressType,
    MemberKind,
    MemberDeparture,
    MyGameResult,
    MyGamesSection,
    MyGameStateKind,
    GameBotKind,
)

from phase.models import Phase, PhaseState
from nation.models import Nation
from variant.models import Variant
from province.models import Province
from order.models import Order, OrderResolution
from notification.models import Notification, NotificationDelivery
from user_profile.models import UserProfile, UserProfilePicture
from report.models import ReportReview
from login.models import AuthUser
from member.models import CommitmentEntry, Member, NationPreference
from channel.models import ChannelMessage
from victory.models import Victory
from .management.commands.seed_staging import TESTER_EMAIL
from .models import Game

retrieve_viewname = "game-retrieve"
list_viewname = "game-list"
create_viewname = "game-create"
sandbox_create_viewname = "sandbox-game-create"
find_similar_viewname = "game-find-similar"
fastest_viewname = "game-fastest"

ORDER_STATUS_BY_SEAT = [
    ("orders_required", "orders_required"),
    ("orders_not_confirmed", "orders_not_confirmed"),
    ("orders_confirmed", "orders_submitted"),
    ("eliminated", "no_orders_required"),
    ("civil_disorder", None),
    ("withdrawn", None),
    ("removed", None),
    ("replaced", None),
    ("spectator", None),
    ("sandbox", None),
]


def queried_phase_ids(table):
    phase_ids = set()
    for query in connection.queries:
        for match in re.finditer(
            rf'"{table}"\."phase_id" IN \(([\d, ]+)\)', query["sql"]
        ):
            phase_ids |= {int(phase_id) for phase_id in match.group(1).split(", ")}
    return phase_ids


def channel_message_queries():
    return [
        q["sql"] for q in connection.queries if '"channel_channelmessage"' in q["sql"]
    ]


def game_queries():
    return [q["sql"] for q in connection.queries if 'FROM "game_game"' in q["sql"]]


def queried_unread_game_ids(sql):
    match = re.search(r'"channel_channel"\."game_id" IN \(([^)]*)\)', sql)
    return set(re.findall(r"'([^']+)'", match.group(1)))


def _action_keys(response, field="actions"):
    return [action["key"] for action in response.data[field]]


class TestGameRetrieveView:

    @pytest.mark.django_db
    def test_retrieve_game_success(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == pending_game_created_by_primary_user.id
        assert response.data["name"] == pending_game_created_by_primary_user.name
        assert response.data["status"] == pending_game_created_by_primary_user.status
        assert (
            response.data["movement_phase_duration"]
            == pending_game_created_by_primary_user.movement_phase_duration
        )
        assert response.data["can_join"] == False
        assert response.data["can_leave"] == True
        assert response.data["phase_confirmed"] == False
        assert len(response.data["phases"]) == len(
            pending_game_created_by_primary_user.phases.all()
        )
        assert (
            response.data["members"][0]["id"]
            == pending_game_created_by_primary_user.members.first().id
        )
        assert (
            response.data["variant_id"]
            == pending_game_created_by_primary_user.variant.id
        )

    @pytest.mark.django_db
    def test_retrieve_game_unauthenticated(
        self, unauthenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = unauthenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == pending_game_created_by_primary_user.id
        assert response.data["can_join"] is False
        assert response.data["can_leave"] is False
        assert response.data["phase_confirmed"] is False

    @pytest.mark.django_db
    def test_retrieve_game_reports_member_commitment_totals_across_games(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        primary_user,
        secondary_user,
        classical_variant,
    ):
        game = game_with_public_channel_and_messages
        other_game = Game.objects.create(
            variant=classical_variant, name="Other Game", status=GameStatus.ACTIVE
        )
        other_member = other_game.members.create(user=secondary_user)
        CommitmentEntry.objects.bulk_create(
            [
                CommitmentEntry(member=other_member, kind=CommitmentEvent.SUBMITTED)
                for _ in range(12)
            ]
        )
        CommitmentEntry.objects.create(
            member=game.members.get(user=secondary_user), kind=CommitmentEvent.SUBMITTED
        )

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        members = {m["user_id"]: m for m in response.data["members"]}
        assert members[secondary_user.id]["commitment_total"] == 13
        assert (
            members[secondary_user.id]["commitment_band"] == CommitmentBand.LIGHT_GREEN
        )
        assert members[primary_user.id]["commitment_total"] == 0
        assert members[primary_user.id]["commitment_band"] == CommitmentBand.NEUTRAL

    @pytest.mark.django_db
    def test_retrieve_game_masks_member_commitment_in_anonymous_game(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        primary_user,
        secondary_user,
    ):
        game = game_with_public_channel_and_messages
        Game.objects.filter(id=game.id).update(anonymous=True)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        members = {m["is_current_user"]: m for m in response.data["members"]}
        assert members[False]["commitment_total"] is None
        assert members[False]["commitment_band"] is None
        assert members[True]["commitment_total"] is None
        assert members[True]["commitment_band"] is None

    @pytest.mark.django_db
    def test_retrieve_game_masks_bot_commitment_in_anonymous_game(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        bot_user,
    ):
        game = game_with_public_channel_and_messages
        Game.objects.filter(id=game.id).update(anonymous=True)
        game.members.create(user=bot_user)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert [m["commitment_total"] for m in response.data["members"]] == [
            None
        ] * len(response.data["members"])

    @pytest.mark.django_db
    def test_retrieve_game_omits_bot_commitment(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        bot_user,
    ):
        game = game_with_public_channel_and_messages
        game.members.create(user=bot_user)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        members = {m["is_bot"]: m for m in response.data["members"]}
        assert members[True]["commitment_total"] is None
        assert members[True]["commitment_band"] is None
        assert members[False]["commitment_total"] == 0

    @pytest.mark.django_db
    def test_retrieve_game_omits_game_master_commitment(
        self,
        authenticated_client,
        pending_game_with_game_master_factory,
        primary_user,
        secondary_user,
    ):
        game = pending_game_with_game_master_factory()
        game.members.create(user=secondary_user)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert [m["user_id"] for m in response.data["members"]] == [secondary_user.id]
        assert response.data["members"][0]["commitment_total"] == 0
        assert response.data["game_master"]["user_id"] == primary_user.id
        assert "commitment_total" not in response.data["game_master"]

    @pytest.mark.django_db
    def test_retrieve_game_not_found(self, authenticated_client):
        url = reverse(retrieve_viewname, args=["non-existent-game"])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_retrieve_game_requires_revalidation_on_every_poll(
        self, authenticated_client, active_game_with_phase_state
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response["Cache-Control"] == "private, no-cache"
        assert response["ETag"].startswith('"')

    @pytest.mark.django_db
    def test_retrieve_game_returns_304_when_unchanged(
        self, authenticated_client, active_game_with_phase_state
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])
        etag = authenticated_client.get(url)["ETag"]

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_304_NOT_MODIFIED
        assert response.content == b""
        assert response["ETag"] == etag
        assert response["Cache-Control"] == "private, no-cache"

    @pytest.mark.django_db
    def test_retrieve_game_returns_304_when_weakened_etag_matches(
        self, authenticated_client, active_game_with_phase_state
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])
        etag = authenticated_client.get(url)["ETag"]

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=f"W/{etag}")

        assert response.status_code == status.HTTP_304_NOT_MODIFIED

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_game_changes(
        self,
        authenticated_client,
        authenticated_client_for_secondary_user,
        pending_game_created_by_primary_user,
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        etag = authenticated_client.get(url)["ETag"]
        authenticated_client_for_secondary_user.post(
            reverse("game-join", args=[pending_game_created_by_primary_user.id])
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["members"]) == 2
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_game_row_updated_in_place(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        Game.objects.filter(id=game.id).update(paused_at=timezone.now())

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["is_paused"] is True
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_member_departure(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        secondary_user,
    ):
        game = game_with_public_channel_and_messages
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        game.members.filter(user=secondary_user).update(
            civil_disorder_at=timezone.now()
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        member = next(
            m for m in response.data["members"] if m["user_id"] == secondary_user.id
        )
        assert member["civil_disorder"] is True
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_member_profile_change(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        secondary_user,
    ):
        game = game_with_public_channel_and_messages
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        UserProfile.objects.filter(user=secondary_user).update(name="Renamed Player")

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert "Renamed Player" in [m["name"] for m in response.data["members"]]
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_member_picture_change(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        secondary_user,
    ):
        game = game_with_public_channel_and_messages
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        UserProfilePicture.objects.store(
            secondary_user.profile, b"picture", "image/png"
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        member = next(
            m for m in response.data["members"] if m["user_id"] == secondary_user.id
        )
        assert "picture" in member["picture"]
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_game_master_profile_change(
        self, authenticated_client, active_game_with_phase_state, tertiary_user
    ):
        game = active_game_with_phase_state
        Game.objects.filter(id=game.id).update(game_master=tertiary_user)
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        UserProfile.objects.filter(user=tertiary_user).update(
            name="Renamed Game Master"
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["game_master"]["name"] == "Renamed Game Master"
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_requester_commitment_change(
        self,
        authenticated_client,
        pending_game_created_by_secondary_user,
        primary_user,
        set_commitment_total,
    ):
        game = pending_game_created_by_secondary_user
        game.commitment_requirement = CommitmentRequirement.COMMITTED
        game.save(update_fields=["commitment_requirement"])
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        set_commitment_total(primary_user, 10)

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["can_join"] is True
        assert response.data["join_blocked_reason"] is None
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_new_phase(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        previous = game.current_phase
        Phase.objects.filter(id=previous.id).update(status=PhaseStatus.COMPLETED)
        phase = game.phases.create(
            variant=game.variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            status=PhaseStatus.ACTIVE,
            ordinal=previous.ordinal + 1,
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["current_phase_id"] == phase.id
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_orders_confirmed(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        PhaseState.objects.filter(phase=game.current_phase).update(
            orders_confirmed=True
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["phase_confirmed"] is True
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_phase_starts_finalizing(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        Phase.objects.filter(pk=game.current_phase.pk).update(
            status=PhaseStatus.FINALIZING
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["current_phase_status"] == PhaseStatus.FINALIZING
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_current_phase_status_active(
        self, authenticated_client, active_game_with_phase_state
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])

        response = authenticated_client.get(url)

        assert response.data["current_phase_status"] == PhaseStatus.ACTIVE

    @pytest.mark.django_db
    def test_retrieve_game_current_phase_status_pending(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])

        response = authenticated_client.get(url)

        assert response.data["current_phase_status"] == PhaseStatus.PENDING

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_order_created(
        self,
        authenticated_client,
        active_game_with_phase_state,
        classical_edinburgh_province,
    ):
        game = active_game_with_phase_state
        url = reverse(retrieve_viewname, args=[game.id])
        first = authenticated_client.get(url)
        game.current_phase.phase_states.get().orders.create(
            source=classical_edinburgh_province, order_type=OrderType.HOLD
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])

        assert response.status_code == status.HTTP_200_OK
        assert response.data["order_status"] != first.data["order_status"]
        assert response["ETag"] != first["ETag"]

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_unread_message(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        secondary_user,
    ):
        game = game_with_public_channel_and_messages
        url = reverse(retrieve_viewname, args=[game.id])
        first = authenticated_client.get(url)
        ChannelMessage.objects.create(
            channel=game.channels.get(name="Public Press"),
            sender=game.members.get(user=secondary_user),
            body="Message 3",
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])

        assert response.status_code == status.HTTP_200_OK
        assert (
            response.data["total_unread_message_count"]
            == first.data["total_unread_message_count"] + 1
        )
        assert response["ETag"] != first["ETag"]

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_member_commitment_change(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        secondary_user,
        classical_variant,
    ):
        game = game_with_public_channel_and_messages
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        other_game = Game.objects.create(
            variant=classical_variant, name="Other Game", status=GameStatus.ACTIVE
        )
        CommitmentEntry.objects.create(
            member=other_game.members.create(user=secondary_user),
            kind=CommitmentEvent.NMR,
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        member = next(
            m for m in response.data["members"] if m["user_id"] == secondary_user.id
        )
        assert member["commitment_total"] == -2
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_nation_preference_change(
        self,
        authenticated_client,
        pending_game_created_by_primary_user,
        primary_user,
        classical_england_nation,
    ):
        game = pending_game_created_by_primary_user
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        NationPreference.objects.create(
            member=game.members.get(user=primary_user),
            nation=classical_england_nation,
            rank=1,
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        member = next(
            m for m in response.data["members"] if m["user_id"] == primary_user.id
        )
        assert member["nation_preference_ids"] == [classical_england_nation.nation_id]
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_200_after_victory(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        victory = Victory.objects.create(game=game, winning_phase=game.current_phase)
        victory.members.add(game.members.get())

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_200_OK
        assert response.data["victory"]["id"] == victory.id
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_etag_differs_between_users(
        self,
        authenticated_client,
        authenticated_client_for_secondary_user,
        game_with_two_members,
    ):
        url = reverse(retrieve_viewname, args=[game_with_two_members.id])
        etag = authenticated_client.get(url)["ETag"]

        response = authenticated_client_for_secondary_user.get(
            url, HTTP_IF_NONE_MATCH=etag
        )

        assert response.status_code == status.HTTP_200_OK
        assert response["ETag"] != etag

    @pytest.mark.django_db
    def test_retrieve_game_returns_304_after_unexposed_phase_change(
        self,
        authenticated_client,
        active_game_with_phase_state,
        classical_england_nation,
        classical_london_province,
    ):
        game = active_game_with_phase_state
        url = reverse(retrieve_viewname, args=[game.id])
        etag = authenticated_client.get(url)["ETag"]
        game.current_phase.units.create(
            type=UnitType.ARMY,
            nation=classical_england_nation,
            province=classical_london_province,
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_304_NOT_MODIFIED

    @pytest.mark.django_db
    def test_retrieve_game_returns_304_after_activity_in_another_game(
        self,
        authenticated_client,
        active_game_with_phase_state,
        pending_game_created_by_primary_user,
        secondary_user,
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])
        etag = authenticated_client.get(url)["ETag"]
        pending_game_created_by_primary_user.seat(secondary_user)
        Game.objects.filter(id=pending_game_created_by_primary_user.id).update(
            name="Renamed"
        )

        response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)

        assert response.status_code == status.HTTP_304_NOT_MODIFIED

    @pytest.mark.django_db
    def test_retrieve_game_response_structure(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        required_fields = [
            "id",
            "name",
            "status",
            "movement_phase_duration",
            "can_join",
            "can_leave",
            "phases",
            "members",
            "variant_id",
            "phase_confirmed",
        ]
        for field in required_fields:
            assert field in response.data

        assert isinstance(response.data["can_join"], bool)
        assert isinstance(response.data["can_leave"], bool)
        assert isinstance(response.data["phase_confirmed"], bool)
        assert isinstance(response.data["phases"], list)
        assert isinstance(response.data["members"], list)
        assert isinstance(response.data["variant_id"], str)

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        ("game_kwargs", "expected"),
        [
            (
                {
                    "deadline_mode": DeadlineMode.DURATION,
                    "movement_phase_duration": MovementPhaseDuration.ONE_HOUR,
                },
                True,
            ),
            (
                {
                    "deadline_mode": DeadlineMode.DURATION,
                    "movement_phase_duration": MovementPhaseDuration.TWELVE_HOURS,
                },
                True,
            ),
            (
                {
                    "deadline_mode": DeadlineMode.DURATION,
                    "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
                },
                False,
            ),
            (
                {
                    "deadline_mode": DeadlineMode.DURATION,
                    "movement_phase_duration": MovementPhaseDuration.ONE_WEEK,
                },
                False,
            ),
            (
                {
                    "deadline_mode": DeadlineMode.FIXED_TIME,
                    "movement_frequency": PhaseFrequency.HOURLY,
                },
                True,
            ),
            (
                {
                    "deadline_mode": DeadlineMode.FIXED_TIME,
                    "movement_frequency": PhaseFrequency.DAILY,
                },
                False,
            ),
            (
                {
                    "deadline_mode": DeadlineMode.DURATION,
                    "movement_phase_duration": None,
                },
                False,
            ),
        ],
    )
    def test_retrieve_game_shows_short_game_join_warning_for_phases_under_24_hours(
        self, authenticated_client, game_factory, game_kwargs, expected
    ):
        game = game_factory(status=GameStatus.PENDING, **game_kwargs)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["show_short_game_join_warning"] is expected

    @pytest.mark.django_db
    def test_retrieve_game_shows_short_game_join_warning_from_movement_duration_only(
        self, authenticated_client, game_factory
    ):
        game = game_factory(
            status=GameStatus.PENDING,
            deadline_mode=DeadlineMode.DURATION,
            movement_phase_duration=MovementPhaseDuration.FORTY_EIGHT_HOURS,
            retreat_phase_duration=MovementPhaseDuration.ONE_HOUR,
        )

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["show_short_game_join_warning"] is False

    @pytest.mark.django_db
    def test_can_join_true_pending_game_non_member(
        self,
        authenticated_client_for_secondary_user,
        pending_game_created_by_primary_user,
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client_for_secondary_user.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["can_join"] is True

    @pytest.mark.django_db
    def test_can_join_false_pending_game_already_member(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["can_join"] is False

    @pytest.mark.django_db
    def test_can_join_false_active_game(
        self,
        authenticated_client_for_secondary_user,
        active_game_created_by_primary_user,
    ):
        url = reverse(retrieve_viewname, args=[active_game_created_by_primary_user.id])
        response = authenticated_client_for_secondary_user.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["can_join"] is False

    @pytest.mark.django_db
    def test_can_leave_true_pending_game_member(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["can_leave"] is True

    @pytest.mark.django_db
    def test_can_leave_false_pending_game_non_member(
        self,
        authenticated_client_for_secondary_user,
        pending_game_created_by_primary_user,
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client_for_secondary_user.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["can_leave"] is False

    @pytest.mark.django_db
    def test_can_leave_false_active_game(
        self, authenticated_client, active_game_with_phase_state
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["can_leave"] is False

    @pytest.mark.django_db
    def test_can_create_channel_true_pending_game_player(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client.get(url)
        assert response.data["can_create_channel"] is True

    @pytest.mark.django_db
    def test_can_create_channel_true_active_game_player(
        self, authenticated_client, active_game_with_phase_state
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])
        response = authenticated_client.get(url)
        assert response.data["can_create_channel"] is True

    @pytest.mark.django_db
    def test_can_create_channel_false_unauthenticated(
        self, unauthenticated_client, active_game_with_phase_state
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])
        response = unauthenticated_client.get(url)
        assert response.data["can_create_channel"] is False

    @pytest.mark.django_db
    def test_can_create_channel_false_non_member(
        self,
        authenticated_client_for_secondary_user,
        pending_game_created_by_primary_user,
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client_for_secondary_user.get(url)
        assert response.data["can_create_channel"] is False

    @pytest.mark.django_db
    def test_can_create_channel_false_kicked_player(
        self, authenticated_client_for_secondary_user, active_game_with_kicked_member
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_kicked_member.id])
        response = authenticated_client_for_secondary_user.get(url)
        assert response.data["can_create_channel"] is False

    @pytest.mark.django_db
    def test_can_create_channel_false_game_master(
        self, authenticated_client, active_game_with_game_master_factory
    ):
        game = active_game_with_game_master_factory()
        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))
        assert response.data["can_create_channel"] is False

    @pytest.mark.django_db
    def test_can_create_channel_false_sandbox_game(
        self, authenticated_client, sandbox_game_factory
    ):
        game = sandbox_game_factory()
        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))
        assert response.data["can_create_channel"] is False

    @pytest.mark.django_db
    def test_can_create_channel_false_active_no_press_game(
        self, authenticated_client, active_game_with_phase_state
    ):
        active_game_with_phase_state.press_type = PressType.NO_PRESS
        active_game_with_phase_state.save(update_fields=["press_type"])
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])
        response = authenticated_client.get(url)
        assert response.data["can_create_channel"] is False

    @pytest.mark.django_db
    def test_phase_confirmed_true(
        self, authenticated_client, active_game_with_confirmed_phase_state
    ):
        url = reverse(
            retrieve_viewname, args=[active_game_with_confirmed_phase_state.id]
        )
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["phase_confirmed"] is True

    @pytest.mark.django_db
    def test_phase_confirmed_false(
        self, authenticated_client, active_game_with_phase_state
    ):
        url = reverse(retrieve_viewname, args=[active_game_with_phase_state.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["phase_confirmed"] is False

    @pytest.mark.django_db
    def test_phase_confirmed_false_other_user(
        self,
        authenticated_client_for_secondary_user,
        active_game_with_confirmed_phase_state,
    ):
        url = reverse(
            retrieve_viewname, args=[active_game_with_confirmed_phase_state.id]
        )
        response = authenticated_client_for_secondary_user.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["phase_confirmed"] is False

    @pytest.mark.django_db
    def test_phase_confirmed_false_no_phases(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["phase_confirmed"] is False

    @pytest.mark.django_db
    def test_game_with_multiple_members(
        self,
        authenticated_client,
        db,
        classical_variant,
        primary_user,
        secondary_user,
        classical_england_nation,
        classical_france_nation,
    ):
        game = Game.objects.create(
            name="Multi-Member Game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        game.members.create(user=primary_user, nation=classical_england_nation)
        game.members.create(user=secondary_user, nation=classical_france_nation)

        phase = game.phases.create(
            game=game,
            variant=game.variant,
            season="Spring",
            year=1901,
            type="Movement",
            status=PhaseStatus.ACTIVE,
            ordinal=1,
        )

        phase.phase_states.create(member=game.members.first())
        phase.phase_states.create(member=game.members.last())

        url = reverse(retrieve_viewname, args=[game.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        assert len(response.data["members"]) == 2
        assert response.data["can_join"] is False
        assert response.data["can_leave"] is False

        member_names = [member["name"] for member in response.data["members"]]
        assert primary_user.profile.name in member_names
        assert secondary_user.profile.name in member_names

    @pytest.mark.django_db
    def test_replaced_member_is_excluded_from_members(
        self,
        authenticated_client,
        db,
        classical_variant,
        primary_user,
        secondary_user,
        classical_england_nation,
        classical_france_nation,
        bot_user,
    ):
        game = Game.objects.create(
            name="Replaced Member Game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        game.members.create(user=primary_user, nation=classical_england_nation)
        replaced = game.members.create(
            user=secondary_user, nation=classical_france_nation
        )
        replacement = game.members.create(user=bot_user)
        replaced.removed_at = timezone.now()
        replaced.replaced_by = replacement
        replaced.save(update_fields=["removed_at", "replaced_by"])
        replacement.nation = classical_france_nation
        replacement.save(update_fields=["nation"])

        url = reverse(retrieve_viewname, args=[game.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        member_ids = [member["id"] for member in response.data["members"]]
        assert replaced.id not in member_ids
        assert replacement.id in member_ids
        assert len(response.data["members"]) == 2

    @pytest.mark.django_db
    def test_game_with_multiple_phases(
        self,
        authenticated_client,
        active_game_with_phase_state,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        game = active_game_with_phase_state

        second_phase = game.phases.create(
            game=game,
            variant=game.variant,
            season="Fall",
            year=1901,
            type="Movement",
            status=PhaseStatus.COMPLETED,
            ordinal=2,
        )
        second_phase.units.create(
            type="Fleet",
            nation=classical_england_nation,
            province=classical_edinburgh_province,
        )
        second_phase.supply_centers.create(
            nation=classical_england_nation, province=classical_edinburgh_province
        )

        url = reverse(retrieve_viewname, args=[game.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        assert len(response.data["phases"]) == 2

    @pytest.mark.django_db
    @pytest.mark.parametrize("phase_count,expected", [(1, True), (2, False)])
    def test_retrieve_game_reports_whether_game_is_in_first_year(
        self,
        authenticated_client,
        game_with_phase_history_factory,
        phase_count,
        expected,
    ):
        game = game_with_phase_history_factory(phase_count=phase_count)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["is_first_year"] is expected

    @pytest.mark.django_db
    def test_retrieve_game_reports_order_status_from_current_phase(
        self, authenticated_client, game_with_phase_history_factory
    ):
        game = game_with_phase_history_factory(phase_count=3)
        PhaseState.objects.filter(phase__game=game).exclude(
            phase=game.current_phase
        ).update(orders_confirmed=True)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["order_status"] == "orders_required"
        assert response.data["phase_confirmed"] is False

    @pytest.mark.django_db
    @pytest.mark.parametrize("seat,expected", ORDER_STATUS_BY_SEAT)
    def test_retrieve_game_reports_order_status_for_seat(
        self, authenticated_client, seated_game_factory, seat, expected
    ):
        game = seated_game_factory(seat)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["order_status"] == expected

    @pytest.mark.django_db
    def test_retrieve_game_reports_nmr_from_latest_completed_phase(
        self, authenticated_client, game_with_phase_history_factory
    ):
        game = game_with_phase_history_factory(phase_count=3)
        latest_completed_phase = list(game.phases.all())[-2]
        PhaseState.objects.filter(phase=latest_completed_phase).update(
            orders_outcome=PhaseState.OrdersOutcome.NMR
        )

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["member_status"] == ["nmr"]

    @pytest.mark.django_db
    def test_retrieve_game_reports_the_game_masters_member(
        self, authenticated_client, pending_game_with_game_master_factory
    ):
        game = pending_game_with_game_master_factory()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert (
            response.data["game_master_member_id"]
            == game.members.get(kind=MemberKind.GAME_MASTER).id
        )

    @pytest.mark.django_db
    def test_retrieve_game_reports_no_game_master_member_without_a_game_master(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        response = authenticated_client.get(
            reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        )

        assert response.data["game_master_member_id"] is None

    @pytest.mark.django_db
    def test_retrieve_game_offers_no_actions_to_anonymous_visitors(
        self, unauthenticated_client, pending_game_created_by_primary_user
    ):
        response = unauthenticated_client.get(
            reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        )

        assert response.data["actions"] == []

    @pytest.mark.django_db
    def test_retrieve_game_offers_join_to_an_outsider(
        self,
        authenticated_client_for_secondary_user,
        pending_game_created_by_primary_user,
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client_for_secondary_user.get(url)

        assert response.data["actions"] == [{"key": "join", "blocked_reason": None}]

    @pytest.mark.django_db
    def test_retrieve_game_offers_leave_to_a_pending_player(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        response = authenticated_client.get(
            reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        )

        assert _action_keys(response) == ["leave"]

    @pytest.mark.django_db
    def test_retrieve_game_offers_nation_preferences_on_the_player_list_to_a_pending_player(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        response = authenticated_client.get(
            reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        )

        assert _action_keys(response, "player_list_actions") == [
            "edit_nation_preferences"
        ]

    @pytest.mark.django_db
    def test_retrieve_game_offers_nation_preferences_on_the_player_list_to_a_mustering_player(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        game = pending_game_created_by_primary_user
        game.status = GameStatus.MUSTERING
        game.save()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert _action_keys(response, "player_list_actions") == [
            "edit_nation_preferences"
        ]

    @pytest.mark.django_db
    def test_retrieve_game_offers_no_player_list_actions_once_the_game_starts(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.data["player_list_actions"] == []

    @pytest.mark.django_db
    def test_retrieve_game_offers_add_bot_to_the_manager_of_a_game_that_allows_bots(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        game = pending_game_created_by_primary_user
        game.bot_kind = GameBotKind.BASIC
        game.save()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.data["open_seat_actions"] == [
            {"key": "add_bot", "blocked_reason": None}
        ]

    @pytest.mark.django_db
    def test_retrieve_game_offers_no_add_bot_in_a_game_without_bots(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        response = authenticated_client.get(
            reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        )

        assert response.data["open_seat_actions"] == []

    @pytest.mark.django_db
    def test_retrieve_game_offers_no_add_bot_to_a_player_who_is_not_the_manager(
        self,
        authenticated_client_for_secondary_user,
        pending_game_created_by_primary_user,
    ):
        game = pending_game_created_by_primary_user
        game.bot_kind = GameBotKind.BASIC
        game.save()

        response = authenticated_client_for_secondary_user.get(
            reverse(retrieve_viewname, args=[game.id])
        )

        assert response.data["open_seat_actions"] == []

    @pytest.mark.django_db
    def test_retrieve_game_offers_no_add_bot_in_a_full_game(
        self, authenticated_client, italy_vs_germany_variant, primary_user, user_factory
    ):
        game = Game.objects.create(
            name="Full Game",
            variant=italy_vs_germany_variant,
            status=GameStatus.PENDING,
            admin=primary_user,
            bot_kind=GameBotKind.BASIC,
        )
        game.channels.create(name="Public Press", private=False)
        game.seat(primary_user)
        game.seat(user_factory())

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.data["open_seat_actions"] == []

    @pytest.mark.django_db
    def test_retrieve_game_offers_no_add_bot_once_the_game_starts(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        game.bot_kind = GameBotKind.BASIC
        game.save()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.data["open_seat_actions"] == []

    @pytest.mark.django_db
    def test_retrieve_game_offers_confirm_seat_to_an_unconfirmed_player(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        game = pending_game_created_by_primary_user
        game.status = GameStatus.MUSTERING
        game.save()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert _action_keys(response) == ["confirm_seat", "leave"]

    @pytest.mark.django_db
    def test_retrieve_game_omits_confirm_seat_once_confirmed(
        self, authenticated_client, pending_game_created_by_primary_user, primary_user
    ):
        game = pending_game_created_by_primary_user
        game.status = GameStatus.MUSTERING
        game.save()
        game.members.filter(user=primary_user).update(mustered_at=timezone.now())

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert _action_keys(response) == ["leave"]

    @pytest.mark.django_db
    def test_retrieve_game_offers_nation_assignment_and_delete_to_the_game_master(
        self, authenticated_client, pending_game_with_game_master_factory
    ):
        game = pending_game_with_game_master_factory()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.data["player_list_actions"] == []
        assert _action_keys(response) == ["assign_nations", "delete"]

    @pytest.mark.django_db
    def test_retrieve_game_offers_management_and_withdraw_to_an_active_manager(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert _action_keys(response) == [
            "extend_deadline",
            "pause",
            "clone_to_sandbox",
            "withdraw",
        ]

    @pytest.mark.django_db
    def test_retrieve_game_omits_extend_deadline_without_a_deadline(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        game.phases.update(scheduled_resolution=None)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert _action_keys(response) == ["pause", "clone_to_sandbox", "withdraw"]

    @pytest.mark.django_db
    def test_retrieve_game_offers_unpause_to_the_manager_of_a_paused_game(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        game.paused_at = timezone.now()
        game.save()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert _action_keys(response) == ["unpause", "clone_to_sandbox", "withdraw"]

    @pytest.mark.django_db
    def test_retrieve_game_offers_clone_and_withdraw_to_an_active_player(
        self, authenticated_client_factory, active_game_factory, secondary_user
    ):
        game = active_game_factory(creator=secondary_user)
        member = game.members.exclude(user=secondary_user).first()

        response = authenticated_client_factory(member.user).get(
            reverse(retrieve_viewname, args=[game.id])
        )

        assert _action_keys(response) == ["clone_to_sandbox", "withdraw"]

    @pytest.mark.django_db
    def test_retrieve_game_offers_no_actions_to_an_outsider_of_an_active_game(
        self, authenticated_client_for_tertiary_user, active_game_factory
    ):
        game = active_game_factory()

        response = authenticated_client_for_tertiary_user.get(
            reverse(retrieve_viewname, args=[game.id])
        )

        assert response.data["actions"] == []

    @pytest.mark.django_db
    def test_retrieve_game_offers_delete_without_clone_on_a_sandbox_game(
        self, authenticated_client, sandbox_game_factory
    ):
        game = sandbox_game_factory()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert _action_keys(response) == ["delete"]

    @pytest.mark.django_db
    def test_retrieve_game_offers_no_actions_on_a_finished_game(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        game.status = GameStatus.COMPLETED
        game.paused_at = timezone.now()
        game.save()

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.data["actions"] == []


class TestGameRetrieveViewQueryPerformance:

    @pytest.mark.django_db
    def test_retrieve_game_query_count_simple(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)
        assert query_count == 15

    @pytest.mark.django_db
    def test_retrieve_game_query_count_multiple_phases_with_units(
        self,
        authenticated_client,
        active_game_with_phase_state,
        classical_england_nation,
        classical_france_nation,
        classical_edinburgh_province,
        classical_london_province,
        classical_paris_province,
    ):
        game = active_game_with_phase_state

        for i in range(3):
            phase = game.phases.create(
                game=game,
                variant=game.variant,
                season="Fall",
                year=1901 + i,
                type="Movement",
                status=PhaseStatus.COMPLETED,
                ordinal=2 + i,
            )
            phase.units.create(
                type="Fleet",
                nation=classical_england_nation,
                province=classical_edinburgh_province,
            )
            phase.units.create(
                type="Army",
                nation=classical_england_nation,
                province=classical_london_province,
            )
            phase.units.create(
                type="Army",
                nation=classical_france_nation,
                province=classical_paris_province,
            )

            phase.supply_centers.create(
                nation=classical_england_nation, province=classical_edinburgh_province
            )
            phase.supply_centers.create(
                nation=classical_england_nation, province=classical_london_province
            )
            phase.supply_centers.create(
                nation=classical_france_nation, province=classical_paris_province
            )

        url = reverse(retrieve_viewname, args=[game.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)
        assert query_count == 16

    @pytest.mark.django_db
    def test_retrieve_game_query_count_with_multiple_members(
        self,
        authenticated_client,
        db,
        classical_variant,
        primary_user,
        secondary_user,
        classical_england_nation,
        classical_france_nation,
        classical_germany_nation,
        classical_austria_nation,
        classical_italy_nation,
        classical_russia_nation,
        classical_turkey_nation,
    ):
        users = [primary_user, secondary_user]
        for i in range(5):
            user = type(primary_user).objects.create_user(
                username=f"user{i}", email=f"user{i}@test.com", password="testpass123"
            )
            UserProfile.objects.create(user=user, name=f"User {i}")
            users.append(user)

        game = Game.objects.create(
            name="Multi-Member Game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )

        nations = [
            classical_england_nation,
            classical_france_nation,
            classical_germany_nation,
            classical_austria_nation,
            classical_italy_nation,
            classical_russia_nation,
            classical_turkey_nation,
        ]

        for user, nation in zip(users, nations):
            game.members.create(user=user, nation=nation)

        phase = game.phases.create(
            game=game,
            variant=game.variant,
            season="Spring",
            year=1901,
            type="Movement",
            status=PhaseStatus.ACTIVE,
            ordinal=1,
        )

        # Create phase states for each member
        for member in game.members.all():
            phase.phase_states.create(member=member)

        url = reverse(retrieve_viewname, args=[game.id])
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)
        assert query_count == 15

    @pytest.mark.django_db
    def test_retrieve_game_does_not_select_latest_phases_across_all_games(
        self, authenticated_client, game_with_phase_history_factory
    ):
        game = game_with_phase_history_factory(phase_count=3)

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(
                reverse(retrieve_viewname, args=[game.id])
            )

        assert response.status_code == status.HTTP_200_OK
        assert all("DISTINCT ON" not in q["sql"] for q in connection.queries)

    @pytest.mark.django_db
    def test_unchanged_retrieve_query_count_does_not_grow_with_history(
        self, authenticated_client, game_with_phase_history_factory
    ):
        def conditional_query_count(game):
            url = reverse(retrieve_viewname, args=[game.id])
            etag = authenticated_client.get(url)["ETag"]
            with CaptureQueriesContext(connection) as queries:
                response = authenticated_client.get(url, HTTP_IF_NONE_MATCH=etag)
            assert response.status_code == status.HTTP_304_NOT_MODIFIED
            return len(queries)

        short_history = game_with_phase_history_factory(phase_count=2)
        long_history = game_with_phase_history_factory(phase_count=8)

        assert conditional_query_count(long_history) == conditional_query_count(
            short_history
        )

    @pytest.mark.django_db
    def test_retrieve_game_phase_state_query_only_current_and_latest_completed_phases(
        self, authenticated_client, game_with_phase_history_factory
    ):
        game_with_phase_history_factory(phase_count=3)
        game = game_with_phase_history_factory(phase_count=4)

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(
                reverse(retrieve_viewname, args=[game.id])
            )

        assert response.status_code == status.HTTP_200_OK
        phases = list(game.phases.all())
        assert queried_phase_ids("phase_phasestate") == {phases[-1].id, phases[-2].id}


class TestGameCurrentPhase:

    @pytest.mark.django_db
    def test_current_phase_returns_highest_ordinal(self, active_game_with_phase_state):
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

        assert game.current_phase.ordinal == 4

    @pytest.mark.django_db
    def test_current_phase_fetches_single_row(self, active_game_with_phase_state):
        """The non-prefetched fallback must not load every phase of the game
        to return the latest one — it issues a single ORDER BY / LIMIT query
        regardless of how many phases exist."""
        game = active_game_with_phase_state
        for i in range(5):
            game.phases.create(
                game=game,
                variant=game.variant,
                season="Fall",
                year=1901 + i,
                type="Movement",
                status=PhaseStatus.COMPLETED,
                ordinal=2 + i,
            )

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            phase = game.current_phase

        assert phase.ordinal == 6
        assert len(connection.queries) == 1

    @pytest.mark.django_db
    def test_current_phase_none_when_no_phases(self, base_active_game_for_primary_user):
        assert base_active_game_for_primary_user.current_phase is None


class TestGameListView:

    @pytest.mark.django_db
    def test_list_games_reports_a_players_total_on_every_seat(
        self, authenticated_client, secondary_user, classical_variant
    ):
        games = [
            Game.objects.create(
                variant=classical_variant, name=f"Seat {i}", status=GameStatus.ACTIVE
            )
            for i in range(2)
        ]
        seats = [game.members.create(user=secondary_user) for game in games]
        CommitmentEntry.objects.create(member=seats[0], kind=CommitmentEvent.SUBMITTED)
        CommitmentEntry.objects.create(member=seats[1], kind=CommitmentEvent.NMR)

        response = authenticated_client.get(reverse(list_viewname))

        totals = [
            member["commitment_total"]
            for game in response.data["results"]
            if game["id"] in {g.id for g in games}
            for member in game["members"]
        ]
        assert totals == [-1, -1]

    @pytest.mark.django_db
    def test_list_games_success(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(list_viewname)
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert isinstance(response.data["results"], list)

    @pytest.mark.django_db
    def test_list_excludes_replaced_member(
        self,
        authenticated_client,
        classical_variant,
        base_pending_phase,
        primary_user,
        classical_england_nation,
        bot_user,
    ):
        game = Game.objects.create(
            name="Replaced Member Game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        base_pending_phase(game)
        replaced = game.members.create(
            user=primary_user, nation=classical_england_nation
        )
        replacement = game.members.create(user=bot_user)
        replaced.removed_at = timezone.now()
        replaced.replaced_by = replacement
        replaced.save(update_fields=["removed_at", "replaced_by"])
        replacement.nation = classical_england_nation
        replacement.save(update_fields=["nation"])

        url = reverse(list_viewname)
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        listed = next(g for g in response.data["results"] if g["id"] == game.id)
        assert [member["id"] for member in listed["members"]] == [replacement.id]

    @pytest.mark.django_db
    def test_list_games_reports_short_game_join_warning(
        self, authenticated_client, game_factory
    ):
        short_game = game_factory(
            status=GameStatus.PENDING,
            deadline_mode=DeadlineMode.DURATION,
            movement_phase_duration=MovementPhaseDuration.FOUR_HOURS,
        )
        long_game = game_factory(
            status=GameStatus.PENDING,
            deadline_mode=DeadlineMode.DURATION,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )

        response = authenticated_client.get(reverse(list_viewname))

        assert response.status_code == status.HTTP_200_OK
        warnings = {
            g["id"]: g["show_short_game_join_warning"] for g in response.data["results"]
        }
        assert warnings[short_game.id] is True
        assert warnings[long_game.id] is False

    @pytest.mark.django_db
    def test_list_games_reports_order_status_from_current_phase(
        self, authenticated_client, game_with_phase_history_factory
    ):
        submitted_game = game_with_phase_history_factory(phase_count=3)
        required_game = game_with_phase_history_factory(phase_count=3)
        PhaseState.objects.filter(phase=submitted_game.current_phase).update(
            orders_confirmed=True
        )
        PhaseState.objects.filter(phase__game=required_game).exclude(
            phase=required_game.current_phase
        ).update(orders_confirmed=True)

        response = authenticated_client.get(reverse(list_viewname))

        assert response.status_code == status.HTTP_200_OK
        order_statuses = {g["id"]: g["order_status"] for g in response.data["results"]}
        assert order_statuses[submitted_game.id] == "orders_submitted"
        assert order_statuses[required_game.id] == "orders_required"

    @pytest.mark.django_db
    @pytest.mark.parametrize("seat,expected", ORDER_STATUS_BY_SEAT)
    def test_list_games_reports_order_status_for_seat(
        self, authenticated_client, seated_game_factory, seat, expected
    ):
        game = seated_game_factory(seat)

        response = authenticated_client.get(
            reverse(list_viewname), {"sandbox": game.sandbox}
        )

        assert response.status_code == status.HTTP_200_OK
        order_statuses = {g["id"]: g["order_status"] for g in response.data["results"]}
        assert order_statuses[game.id] == expected

    @pytest.mark.django_db
    def test_list_games_reports_nmr_from_latest_completed_phase(
        self, authenticated_client, game_with_phase_history_factory
    ):
        nmr_game = game_with_phase_history_factory(phase_count=3)
        earlier_nmr_game = game_with_phase_history_factory(phase_count=3)
        finished_nmr_game = game_with_phase_history_factory(
            phase_count=3, last_status=PhaseStatus.COMPLETED
        )
        nmr_phases = [
            list(nmr_game.phases.all())[-2],
            list(earlier_nmr_game.phases.all())[0],
            finished_nmr_game.current_phase,
        ]
        PhaseState.objects.filter(phase__in=nmr_phases).update(
            orders_outcome=PhaseState.OrdersOutcome.NMR
        )

        response = authenticated_client.get(reverse(list_viewname))

        assert response.status_code == status.HTTP_200_OK
        member_statuses = {
            g["id"]: g["member_status"] for g in response.data["results"]
        }
        assert member_statuses[nmr_game.id] == ["nmr"]
        assert member_statuses[earlier_nmr_game.id] == []
        assert member_statuses[finished_nmr_game.id] == ["nmr"]

    @pytest.mark.django_db
    def test_list_games_later_page_includes_current_phase_board(
        self, authenticated_client, game_with_phase_history_factory
    ):
        game = game_with_phase_history_factory(phase_count=3)
        game_with_phase_history_factory(phase_count=3)

        response = authenticated_client.get(
            reverse(list_viewname), {"page_size": 1, "page": 2}
        )

        assert response.status_code == status.HTTP_200_OK
        [result] = response.data["results"]
        assert result["id"] == game.id
        assert result["current_phase"]["id"] == game.current_phase.id
        assert len(result["current_phase"]["units"]) == 1
        assert len(result["current_phase"]["supply_centers"]) == 1

    @pytest.mark.django_db
    def test_list_games_counts_unread_messages_since_each_channel_was_read(
        self,
        authenticated_client,
        primary_user,
        secondary_user,
        classical_france_nation,
        game_with_phase_history_factory,
        channel_with_messages_factory,
    ):
        now = timezone.now()
        games = [game_with_phase_history_factory(phase_count=1) for _ in range(2)]
        readers = [game.members.get(user=primary_user) for game in games]
        senders = [
            game.members.create(user=secondary_user, nation=classical_france_nation)
            for game in games
        ]
        channel_with_messages_factory(
            readers[0], senders[0], now - timedelta(hours=3), read=1, unread=2
        )
        channel_with_messages_factory(
            readers[0], senders[0], now - timedelta(hours=1), read=2, unread=1
        )
        channel_with_messages_factory(
            readers[1], senders[1], now - timedelta(hours=2), read=1, unread=4
        )

        response = authenticated_client.get(reverse(list_viewname))

        assert response.status_code == status.HTTP_200_OK
        unread_counts = {
            g["id"]: g["total_unread_message_count"] for g in response.data["results"]
        }
        assert unread_counts == {games[0].id: 3, games[1].id: 4}

    @pytest.mark.django_db
    def test_list_games_unread_count_excludes_own_messages(
        self,
        authenticated_client,
        primary_user,
        secondary_user,
        classical_france_nation,
        game_with_phase_history_factory,
        channel_with_messages_factory,
    ):
        game = game_with_phase_history_factory(phase_count=1)
        reader = game.members.get(user=primary_user)
        sender = game.members.create(
            user=secondary_user, nation=classical_france_nation
        )
        channel_with_messages_factory(
            reader, sender, timezone.now() - timedelta(hours=1), unread=2, own_unread=3
        )

        response = authenticated_client.get(reverse(list_viewname))

        assert response.status_code == status.HTTP_200_OK
        [result] = response.data["results"]
        assert result["total_unread_message_count"] == 2

    @pytest.mark.django_db
    def test_list_games_unread_count_zero_when_all_messages_read(
        self,
        authenticated_client,
        primary_user,
        secondary_user,
        classical_france_nation,
        game_with_phase_history_factory,
        channel_with_messages_factory,
    ):
        unread_game = game_with_phase_history_factory(phase_count=1)
        read_game = game_with_phase_history_factory(phase_count=1)
        for game, unread in [(unread_game, 1), (read_game, 0)]:
            reader = game.members.get(user=primary_user)
            sender = game.members.create(
                user=secondary_user, nation=classical_france_nation
            )
            channel_with_messages_factory(
                reader,
                sender,
                timezone.now() - timedelta(hours=1),
                read=2,
                unread=unread,
            )

        response = authenticated_client.get(reverse(list_viewname))

        assert response.status_code == status.HTTP_200_OK
        unread_counts = {
            g["id"]: g["total_unread_message_count"] for g in response.data["results"]
        }
        assert unread_counts == {unread_game.id: 1, read_game.id: 0}

    @pytest.mark.django_db
    def test_list_games_unread_count_zero_for_unauthenticated_user(
        self,
        unauthenticated_client,
        primary_user,
        secondary_user,
        classical_france_nation,
        game_with_phase_history_factory,
        channel_with_messages_factory,
    ):
        game = game_with_phase_history_factory(phase_count=1)
        reader = game.members.get(user=primary_user)
        sender = game.members.create(
            user=secondary_user, nation=classical_france_nation
        )
        channel_with_messages_factory(
            reader, sender, timezone.now() - timedelta(hours=1), unread=2
        )

        response = unauthenticated_client.get(reverse(list_viewname))

        assert response.status_code == status.HTTP_200_OK
        [result] = response.data["results"]
        assert result["total_unread_message_count"] == 0

    @pytest.mark.django_db
    def test_list_games_joinable_games_report_zero_unread(
        self,
        authenticated_client,
        secondary_user,
        tertiary_user,
        classical_variant,
        classical_france_nation,
        classical_germany_nation,
        base_pending_phase,
        channel_with_messages_factory,
    ):
        game = Game.objects.create(
            name="Joinable Game", variant=classical_variant, status=GameStatus.PENDING
        )
        base_pending_phase(game)
        reader = game.members.create(
            user=secondary_user, nation=classical_france_nation
        )
        sender = game.members.create(
            user=tertiary_user, nation=classical_germany_nation
        )
        channel_with_messages_factory(
            reader, sender, timezone.now() - timedelta(hours=1), unread=2
        )

        response = authenticated_client.get(
            reverse(list_viewname), {"can_join": "true"}
        )

        assert response.status_code == status.HTTP_200_OK
        [result] = response.data["results"]
        assert result["id"] == game.id
        assert result["total_unread_message_count"] == 0

    @pytest.mark.django_db
    def test_list_games_unauthenticated(
        self, unauthenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(list_viewname)
        response = unauthenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert isinstance(response.data["results"], list)
        for game in response.data["results"]:
            assert game["can_join"] is False
            assert game["can_leave"] is False

    @pytest.mark.django_db
    def test_list_games_unauthenticated_excludes_private(
        self, unauthenticated_client, classical_variant, base_pending_phase
    ):
        from .models import Game

        public_game = Game.objects.create(
            name="Public Game", variant=classical_variant, status="pending"
        )
        base_pending_phase(public_game)
        private_game = Game.objects.create(
            name="Private Game",
            variant=classical_variant,
            status="pending",
            private=True,
        )
        base_pending_phase(private_game)

        url = reverse(list_viewname)
        response = unauthenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        game_ids = [g["id"] for g in response.data["results"]]
        assert public_game.id in game_ids
        assert private_game.id not in game_ids

    @pytest.mark.django_db
    def test_list_games_unauthenticated_mine_filter_returns_empty(
        self, unauthenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(list_viewname) + "?mine=true"
        response = unauthenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["results"] == []

    @pytest.mark.django_db
    def test_list_games_unauthenticated_can_join_filter(
        self, unauthenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(list_viewname) + "?can_join=true"
        response = unauthenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        # Should return joinable games without excluding any user's games (since no user)
        game_ids = [g["id"] for g in response.data["results"]]
        if not pending_game_created_by_primary_user.private:
            assert pending_game_created_by_primary_user.id in game_ids

    @pytest.mark.django_db
    def test_list_games_response_structure(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(list_viewname)
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert isinstance(response.data["results"], list)

        if len(response.data["results"]) > 0:
            game = response.data["results"][0]
            required_fields = [
                "id",
                "name",
                "status",
                "movement_phase_duration",
                "can_join",
                "can_leave",
                "phases",
                "members",
                "variant_id",
            ]
            for field in required_fields:
                assert field in game

    @pytest.mark.django_db
    def test_list_games_current_phase_includes_board(
        self,
        authenticated_client,
        primary_user,
        classical_variant,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        game = Game.objects.create(
            name="Active board game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        game.members.create(user=primary_user, nation=classical_england_nation)
        old_phase = game.phases.create(
            game=game,
            variant=game.variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            status=PhaseStatus.COMPLETED,
            ordinal=1,
        )
        old_phase.units.create(
            type=UnitType.ARMY,
            nation=classical_england_nation,
            province=classical_edinburgh_province,
        )
        current_phase = game.phases.create(
            game=game,
            variant=game.variant,
            season="Fall",
            year=1901,
            type=PhaseType.MOVEMENT,
            status=PhaseStatus.ACTIVE,
            ordinal=2,
        )
        current_phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_edinburgh_province,
        )
        current_phase.supply_centers.create(
            nation=classical_england_nation, province=classical_edinburgh_province
        )

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"mine": "true"})

        assert response.status_code == status.HTTP_200_OK
        result = next(g for g in response.data["results"] if g["id"] == game.id)
        assert len(result["current_phase"]["units"]) == 1
        assert result["current_phase"]["units"][0]["type"] == UnitType.FLEET
        assert (
            result["current_phase"]["units"][0]["province"]["id"]
            == classical_edinburgh_province.province_id
        )
        assert len(result["current_phase"]["supply_centers"]) == 1

    @pytest.mark.django_db
    def test_list_games_filter_mine_true(
        self,
        authenticated_client,
        pending_game_created_by_primary_user,
        pending_game_created_by_secondary_user,
    ):
        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"mine": "true"})
        assert response.status_code == status.HTTP_200_OK

        game_ids = [game["id"] for game in response.data["results"]]
        assert pending_game_created_by_primary_user.id in game_ids
        assert pending_game_created_by_secondary_user.id not in game_ids

    @pytest.mark.django_db
    def test_list_games_filter_mine_false(
        self,
        authenticated_client,
        pending_game_created_by_primary_user,
        pending_game_created_by_secondary_user,
    ):
        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"mine": "false"})
        assert response.status_code == status.HTTP_200_OK

        game_ids = [game["id"] for game in response.data["results"]]
        assert pending_game_created_by_secondary_user.id in game_ids

    @pytest.mark.django_db
    def test_list_games_filter_can_join_true(
        self,
        authenticated_client,
        pending_game_created_by_primary_user,
        pending_game_created_by_secondary_user,
    ):
        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"can_join": "true"})
        assert response.status_code == status.HTTP_200_OK

        for game in response.data["results"]:
            assert game["can_join"] is True

    @pytest.mark.django_db
    def test_list_games_combined_filters(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"mine": "true", "can_join": "false"})
        assert response.status_code == status.HTTP_200_OK

        for game in response.data["results"]:
            assert game["can_join"] is False

        if len(response.data["results"]) > 0:
            game_ids = [game["id"] for game in response.data["results"]]
            assert pending_game_created_by_primary_user.id in game_ids

    @pytest.mark.django_db
    def test_list_games_empty_filters(self, authenticated_client):
        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"mine": "", "can_join": ""})
        assert response.status_code == status.HTTP_200_OK


class TestGameListViewPagination:

    @pytest.mark.django_db
    def test_list_games_returns_paginated_response(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(list_viewname)
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        assert "count" in response.data
        assert "next" in response.data
        assert "previous" in response.data
        assert isinstance(response.data["results"], list)
        assert response.data["count"] == 1
        game_ids = [g["id"] for g in response.data["results"]]
        assert pending_game_created_by_primary_user.id in game_ids

    @pytest.mark.django_db
    def test_list_games_default_page_size(
        self, authenticated_client, classical_variant, base_pending_phase
    ):
        for i in range(25):
            game = Game.objects.create(
                name=f"Game {i}",
                variant=classical_variant,
                status=GameStatus.PENDING,
            )
            base_pending_phase(game)

        url = reverse(list_viewname)
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 20
        assert response.data["count"] == 25
        assert response.data["next"] is not None
        assert response.data["previous"] is None

    @pytest.mark.django_db
    def test_list_games_page_navigation(
        self, authenticated_client, classical_variant, base_pending_phase
    ):
        for i in range(25):
            game = Game.objects.create(
                name=f"Game {i}",
                variant=classical_variant,
                status=GameStatus.PENDING,
            )
            base_pending_phase(game)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"page": 2})
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 5
        assert response.data["previous"] is not None
        assert response.data["next"] is None

    @pytest.mark.django_db
    def test_list_games_custom_page_size(
        self, authenticated_client, classical_variant, base_pending_phase
    ):
        for i in range(10):
            game = Game.objects.create(
                name=f"Game {i}",
                variant=classical_variant,
                status=GameStatus.PENDING,
            )
            base_pending_phase(game)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"page_size": 5})
        assert response.status_code == status.HTTP_200_OK
        assert len(response.data["results"]) == 5
        assert response.data["count"] == 10

    @pytest.mark.django_db
    def test_list_games_page_size_capped_at_max(
        self, authenticated_client, classical_variant, base_pending_phase
    ):
        for i in range(5):
            game = Game.objects.create(
                name=f"Game {i}",
                variant=classical_variant,
                status=GameStatus.PENDING,
            )
            base_pending_phase(game)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"page_size": 200})
        assert response.status_code == status.HTTP_200_OK
        # max_page_size is 100, but only 5 games exist, so all are returned
        assert len(response.data["results"]) == 5

    @pytest.mark.django_db
    def test_list_games_filter_status_single(
        self, authenticated_client, classical_variant, base_pending_phase
    ):
        active_game = Game.objects.create(
            name="Active Game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        base_pending_phase(active_game)
        pending_game = Game.objects.create(
            name="Pending Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(pending_game)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"status": "active"})
        assert response.status_code == status.HTTP_200_OK
        game_ids = [g["id"] for g in response.data["results"]]
        assert active_game.id in game_ids
        assert pending_game.id not in game_ids

    @pytest.mark.django_db
    def test_list_games_filter_status_multiple(
        self, authenticated_client, classical_variant, base_pending_phase
    ):
        completed_game = Game.objects.create(
            name="Completed Game",
            variant=classical_variant,
            status=GameStatus.COMPLETED,
        )
        base_pending_phase(completed_game)
        abandoned_game = Game.objects.create(
            name="Abandoned Game",
            variant=classical_variant,
            status=GameStatus.ABANDONED,
        )
        base_pending_phase(abandoned_game)
        active_game = Game.objects.create(
            name="Active Game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        base_pending_phase(active_game)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"status": "completed,abandoned"})
        assert response.status_code == status.HTTP_200_OK
        game_ids = [g["id"] for g in response.data["results"]]
        assert completed_game.id in game_ids
        assert abandoned_game.id in game_ids
        assert active_game.id not in game_ids

    @pytest.mark.django_db
    def test_list_games_ordered_newest_first(
        self, authenticated_client, classical_variant, base_pending_phase
    ):
        first_game = Game.objects.create(
            name="First Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(first_game)
        second_game = Game.objects.create(
            name="Second Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(second_game)

        url = reverse(list_viewname)
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        results = response.data["results"]
        assert len(results) == 2
        assert results[0]["id"] == second_game.id
        assert results[1]["id"] == first_game.id

    @pytest.mark.django_db
    def test_list_games_existing_filters_with_pagination(
        self,
        authenticated_client,
        pending_game_created_by_primary_user,
        pending_game_created_by_secondary_user,
    ):
        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"mine": "true"})
        assert response.status_code == status.HTTP_200_OK
        assert "results" in response.data
        game_ids = [g["id"] for g in response.data["results"]]
        assert pending_game_created_by_primary_user.id in game_ids
        assert pending_game_created_by_secondary_user.id not in game_ids


class TestGameListViewFilters:

    @pytest.mark.django_db
    def test_list_games_filter_variant(
        self,
        authenticated_client,
        classical_variant,
        italy_vs_germany_variant,
        base_pending_phase,
    ):
        classical_game = Game.objects.create(
            name="Classical Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(classical_game)
        italy_vs_germany_game = Game.objects.create(
            name="Italy vs Germany Game",
            variant=italy_vs_germany_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(italy_vs_germany_game)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"variant": classical_variant.id})
        assert response.status_code == status.HTTP_200_OK
        game_ids = [g["id"] for g in response.data["results"]]
        assert classical_game.id in game_ids
        assert italy_vs_germany_game.id not in game_ids

    @pytest.mark.django_db
    def test_list_games_filter_movement_phase_duration(
        self, authenticated_client, classical_variant, base_pending_phase
    ):
        twenty_four_hour_game = Game.objects.create(
            name="24 Hour Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(twenty_four_hour_game)
        forty_eight_hour_game = Game.objects.create(
            name="48 Hour Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.FORTY_EIGHT_HOURS,
        )
        base_pending_phase(forty_eight_hour_game)

        url = reverse(list_viewname)
        response = authenticated_client.get(
            url, {"movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS}
        )
        assert response.status_code == status.HTTP_200_OK
        game_ids = [g["id"] for g in response.data["results"]]
        assert twenty_four_hour_game.id in game_ids
        assert forty_eight_hour_game.id not in game_ids

    @pytest.mark.django_db
    def test_list_games_filter_can_join_and_variant(
        self,
        authenticated_client,
        classical_variant,
        italy_vs_germany_variant,
        base_pending_phase,
        secondary_user,
    ):
        classical_joinable_game = Game.objects.create(
            name="Classical Joinable Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(classical_joinable_game)
        italy_vs_germany_joinable_game = Game.objects.create(
            name="Italy vs Germany Joinable Game",
            variant=italy_vs_germany_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(italy_vs_germany_joinable_game)

        url = reverse(list_viewname)
        response = authenticated_client.get(
            url, {"can_join": "true", "variant": classical_variant.id}
        )
        assert response.status_code == status.HTTP_200_OK
        game_ids = [g["id"] for g in response.data["results"]]
        assert classical_joinable_game.id in game_ids
        assert italy_vs_germany_joinable_game.id not in game_ids
        for game in response.data["results"]:
            assert game["can_join"] is True


class TestGameListViewLeftMember:

    @pytest.mark.django_db
    def test_mine_excludes_game_user_left(
        self, authenticated_client, pending_game_created_by_secondary_user, primary_user
    ):
        game = pending_game_created_by_secondary_user
        game.members.create(user=primary_user, left_at=timezone.now())

        response = authenticated_client.get(reverse(list_viewname), {"mine": "true"})

        assert game.id not in [g["id"] for g in response.data["results"]]

    @pytest.mark.django_db
    def test_can_join_includes_game_user_left(
        self, authenticated_client, pending_game_created_by_secondary_user, primary_user
    ):
        game = pending_game_created_by_secondary_user
        game.members.create(user=primary_user, left_at=timezone.now())

        response = authenticated_client.get(
            reverse(list_viewname), {"can_join": "true"}
        )

        assert game.id in [g["id"] for g in response.data["results"]]

    @pytest.mark.django_db
    def test_ordering_slots_remaining_ignores_left_members(
        self,
        authenticated_client,
        classical_variant,
        base_pending_phase,
        secondary_user,
        tertiary_user,
    ):
        left_game = Game.objects.create(
            name="Left Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(left_game)
        left_game.members.create(user=secondary_user)
        left_game.members.create(user=tertiary_user, left_at=timezone.now())

        two_member_game = Game.objects.create(
            name="Two Member Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(two_member_game)
        two_member_game.members.create(user=secondary_user)
        two_member_game.members.create(user=tertiary_user)
        Game.objects.filter(id=two_member_game.id).update(
            created_at=timezone.now() - timedelta(days=1)
        )

        response = authenticated_client.get(
            reverse(list_viewname), {"ordering": "slots_remaining"}
        )

        ordered_ids = [g["id"] for g in response.data["results"]]
        assert ordered_ids.index(two_member_game.id) < ordered_ids.index(left_game.id)


class TestGameListViewOrdering:

    @pytest.mark.django_db
    def test_ordering_slots_remaining_ascending(
        self,
        authenticated_client,
        classical_variant,
        base_pending_phase,
        secondary_user,
        tertiary_user,
    ):
        empty_game = Game.objects.create(
            name="Empty Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(empty_game)

        one_member_game = Game.objects.create(
            name="One Member Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(one_member_game)
        one_member_game.members.create(user=secondary_user)

        two_member_game = Game.objects.create(
            name="Two Member Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(two_member_game)
        two_member_game.members.create(user=secondary_user)
        two_member_game.members.create(user=tertiary_user)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"ordering": "slots_remaining"})
        assert response.status_code == status.HTTP_200_OK

        ordered_ids = [g["id"] for g in response.data["results"]]
        two_idx = ordered_ids.index(two_member_game.id)
        one_idx = ordered_ids.index(one_member_game.id)
        empty_idx = ordered_ids.index(empty_game.id)
        assert two_idx < one_idx < empty_idx

    @pytest.mark.django_db
    def test_ordering_slots_remaining_tiebreaker_created_at_desc(
        self, authenticated_client, classical_variant, base_pending_phase
    ):
        older_game = Game.objects.create(
            name="Older Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(older_game)
        newer_game = Game.objects.create(
            name="Newer Game",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(newer_game)

        Game.objects.filter(id=older_game.id).update(
            created_at=timezone.now() - timedelta(days=2)
        )
        Game.objects.filter(id=newer_game.id).update(
            created_at=timezone.now() - timedelta(days=1)
        )

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"ordering": "slots_remaining"})
        assert response.status_code == status.HTTP_200_OK

        ordered_ids = [g["id"] for g in response.data["results"]]
        assert ordered_ids.index(newer_game.id) < ordered_ids.index(older_game.id)

    @pytest.mark.django_db
    def test_ordering_slots_remaining_excludes_non_playable_nations(
        self,
        authenticated_client,
        classical_variant,
        italy_vs_germany_variant,
        base_pending_phase,
        pending_game_with_players,
    ):
        classical_variant.nations.create(
            nation_id="neutral", name="Neutral", color="#000000", non_playable=True
        )
        one_seat_game = pending_game_with_players(player_count=6)
        two_seat_game = Game.objects.create(
            name="Two Seat Game",
            variant=italy_vs_germany_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(two_seat_game)

        Game.objects.filter(id=one_seat_game.id).update(
            created_at=timezone.now() - timedelta(days=2)
        )
        Game.objects.filter(id=two_seat_game.id).update(
            created_at=timezone.now() - timedelta(days=1)
        )

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"ordering": "slots_remaining"})
        assert response.status_code == status.HTTP_200_OK

        ordered_ids = [g["id"] for g in response.data["results"]]
        assert ordered_ids.index(one_seat_game.id) < ordered_ids.index(two_seat_game.id)

    @pytest.mark.django_db
    def test_ordering_combined_with_can_join_and_variant(
        self,
        authenticated_client,
        classical_variant,
        italy_vs_germany_variant,
        base_pending_phase,
        secondary_user,
        tertiary_user,
    ):
        classical_full = Game.objects.create(
            name="Classical Fuller",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(classical_full)
        classical_full.members.create(user=secondary_user)
        classical_full.members.create(user=tertiary_user)

        classical_empty = Game.objects.create(
            name="Classical Empty",
            variant=classical_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(classical_empty)

        italy_game = Game.objects.create(
            name="Italy vs Germany",
            variant=italy_vs_germany_variant,
            status=GameStatus.PENDING,
        )
        base_pending_phase(italy_game)

        url = reverse(list_viewname)
        response = authenticated_client.get(
            url,
            {
                "can_join": "true",
                "variant": classical_variant.id,
                "ordering": "slots_remaining",
            },
        )
        assert response.status_code == status.HTTP_200_OK

        ordered_ids = [g["id"] for g in response.data["results"]]
        assert italy_game.id not in ordered_ids
        assert ordered_ids.index(classical_full.id) < ordered_ids.index(
            classical_empty.id
        )

    @pytest.mark.django_db
    def test_ordering_finished_most_recently_finished_first(
        self, authenticated_client, primary_user, classical_variant, base_pending_phase
    ):
        completed_first = Game.objects.create(
            name="Completed First",
            variant=classical_variant,
            status=GameStatus.COMPLETED,
        )
        base_pending_phase(completed_first)
        completed_first.members.create(user=primary_user)

        abandoned_later = Game.objects.create(
            name="Abandoned Later",
            variant=classical_variant,
            status=GameStatus.ABANDONED,
        )
        base_pending_phase(abandoned_later)
        abandoned_later.members.create(user=primary_user)

        Game.objects.filter(id=completed_first.id).update(
            finished_at=timezone.now() - timedelta(days=2)
        )
        Game.objects.filter(id=abandoned_later.id).update(
            finished_at=timezone.now() - timedelta(days=1)
        )

        url = reverse(list_viewname)
        response = authenticated_client.get(
            url,
            {"mine": "true", "status": "completed,abandoned", "ordering": "finished"},
        )
        assert response.status_code == status.HTTP_200_OK

        ordered_ids = [g["id"] for g in response.data["results"]]
        assert ordered_ids.index(abandoned_later.id) < ordered_ids.index(
            completed_first.id
        )


class TestGameListViewQueryPerformance:

    @pytest.mark.django_db
    def test_list_games_query_count_simple(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(list_viewname)
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)
        assert query_count == 10

    @pytest.mark.django_db
    def test_list_games_query_count_with_phases_and_units(
        self,
        authenticated_client,
        db,
        classical_variant,
        primary_user,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        for i in range(4):
            game = Game.objects.create(
                name=f"Game with Phases {i}",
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

        url = reverse(list_viewname)
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)
        assert query_count == 11

    @pytest.mark.django_db
    def test_list_games_query_count_with_different_nations(
        self,
        authenticated_client,
        db,
        classical_variant,
        primary_user,
        classical_england_nation,
        classical_france_nation,
        classical_germany_nation,
        classical_austria_nation,
        classical_edinburgh_province,
    ):
        nations = [
            classical_england_nation,
            classical_france_nation,
            classical_germany_nation,
            classical_austria_nation,
        ]

        for i in range(4):
            game = Game.objects.create(
                name=f"Game {i}",
                variant=classical_variant,
                status=GameStatus.ACTIVE,
            )
            game.members.create(user=primary_user, nation=nations[i])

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
                    nation=nations[i],
                    province=classical_edinburgh_province,
                )
                phase.supply_centers.create(
                    nation=nations[i], province=classical_edinburgh_province
                )

        url = reverse(list_viewname)
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)
        assert query_count == 11

    @pytest.mark.django_db
    def test_list_games_query_count_with_phase_states(
        self,
        authenticated_client,
        db,
        classical_variant,
        primary_user,
        secondary_user,
        tertiary_user,
        classical_england_nation,
        classical_france_nation,
        classical_edinburgh_province,
        classical_germany_nation,
    ):
        for i in range(2):
            game = Game.objects.create(
                name=f"Game {i}",
                variant=classical_variant,
                status=GameStatus.ACTIVE,
            )
            member1 = game.members.create(
                user=primary_user, nation=classical_england_nation
            )
            member2 = game.members.create(
                user=secondary_user, nation=classical_france_nation
            )
            member3 = game.members.create(
                user=tertiary_user, nation=classical_germany_nation
            )

            phase = game.phases.create(
                game=game,
                variant=game.variant,
                season="Spring",
                year=1901,
                type="Movement",
                status=PhaseStatus.ACTIVE,
                ordinal=1,
            )
            phase.units.create(
                type="Fleet",
                nation=classical_england_nation,
                province=classical_edinburgh_province,
            )
            phase.supply_centers.create(
                nation=classical_england_nation, province=classical_edinburgh_province
            )
            phase.phase_states.create(member=member1)
            phase.phase_states.create(member=member2)
            phase.phase_states.create(member=member3)

        url = reverse(list_viewname)
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == status.HTTP_200_OK
        query_count = len(connection.queries)

        assert query_count == 10

    @pytest.mark.django_db
    def test_list_games_hydrates_units_for_current_phase_only(
        self,
        django_assert_num_queries,
        primary_user,
        classical_variant,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        games_count = 2
        phases_per_game = 8
        units_per_phase = 3
        supply_centers_per_phase = 2

        created_game_ids = []
        for i in range(games_count):
            game = Game.objects.create(
                name=f"Deep history game {i}",
                variant=classical_variant,
                status=GameStatus.ACTIVE,
            )
            created_game_ids.append(game.id)
            game.members.create(user=primary_user, nation=classical_england_nation)

            for ordinal in range(1, phases_per_game + 1):
                phase = game.phases.create(
                    game=game,
                    variant=game.variant,
                    season="Spring",
                    year=1900 + ordinal,
                    type=PhaseType.MOVEMENT,
                    status=(
                        PhaseStatus.ACTIVE
                        if ordinal == phases_per_game
                        else PhaseStatus.COMPLETED
                    ),
                    ordinal=ordinal,
                )
                for _ in range(units_per_phase):
                    phase.units.create(
                        type=UnitType.FLEET,
                        nation=classical_england_nation,
                        province=classical_edinburgh_province,
                    )
                for _ in range(supply_centers_per_phase):
                    phase.supply_centers.create(
                        nation=classical_england_nation,
                        province=classical_edinburgh_province,
                    )

        queryset = (
            Game.objects.filter(id__in=created_game_ids)
            .with_list_data()
            .order_by("-created_at")
        )
        games = list(queryset)
        Game.objects.hydrate_list_phases(games)

        with django_assert_num_queries(0):
            hydrated_units = [len(game.current_phase.board_units) for game in games]
            hydrated_supply_centers = [
                len(game.current_phase.board_supply_centers) for game in games
            ]

        assert hydrated_units == [units_per_phase] * games_count
        assert hydrated_supply_centers == [supply_centers_per_phase] * games_count

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        ("client_name", "params", "expected_query_count"),
        [
            ("authenticated", {}, 11),
            ("authenticated", {"mine": "true"}, 11),
            ("authenticated", {"sandbox": "true"}, 10),
            ("unauthenticated", {}, 10),
        ],
    )
    def test_list_games_query_count_is_constant_as_games_and_phases_grow(
        self,
        authenticated_client,
        unauthenticated_client,
        game_with_phase_history_factory,
        client_name,
        params,
        expected_query_count,
    ):
        client = (
            authenticated_client
            if client_name == "authenticated"
            else unauthenticated_client
        )
        url = reverse(list_viewname)

        def list_query_count():
            connection.queries_log.clear()
            with override_settings(DEBUG=True):
                response = client.get(url, params)
            assert response.status_code == status.HTTP_200_OK
            return len(connection.queries)

        for _ in range(2):
            game_with_phase_history_factory(phase_count=2)
        assert list_query_count() == expected_query_count

        for _ in range(4):
            game_with_phase_history_factory(phase_count=8)
        assert list_query_count() == expected_query_count

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        ("client_name", "params"),
        [
            ("authenticated", {}),
            ("authenticated", {"mine": "true"}),
            ("authenticated", {"sandbox": "true"}),
            ("unauthenticated", {}),
        ],
    )
    def test_list_games_does_not_select_latest_phases_across_all_games(
        self,
        authenticated_client,
        unauthenticated_client,
        game_with_phase_history_factory,
        client_name,
        params,
    ):
        client = (
            authenticated_client
            if client_name == "authenticated"
            else unauthenticated_client
        )
        game_with_phase_history_factory(phase_count=3)

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = client.get(reverse(list_viewname), params)

        assert response.status_code == status.HTTP_200_OK
        assert all("DISTINCT ON" not in q["sql"] for q in connection.queries)

    @pytest.mark.django_db
    def test_list_joinable_games_skips_unread_message_subquery(
        self,
        authenticated_client,
        classical_variant,
        base_pending_phase,
        user_factory,
        game_with_public_channel_and_messages,
    ):
        games_by_member_count = {}
        for member_count in [0, 3, 1, 2]:
            game = Game.objects.create(
                name=f"{member_count} Member Game",
                variant=classical_variant,
                status=GameStatus.PENDING,
            )
            base_pending_phase(game)
            for _ in range(member_count):
                game.members.create(user=user_factory())
            games_by_member_count[member_count] = game

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(
                reverse(list_viewname),
                {"can_join": "true", "ordering": "slots_remaining"},
            )

        assert response.status_code == status.HTTP_200_OK
        assert [g["id"] for g in response.data["results"]] == [
            games_by_member_count[member_count].id for member_count in [3, 2, 1, 0]
        ]
        assert all(
            g["total_unread_message_count"] == 0 for g in response.data["results"]
        )
        game_queries = [
            q["sql"] for q in connection.queries if 'FROM "game_game"' in q["sql"]
        ]
        assert (
            len([sql for sql in game_queries if sql.startswith("SELECT COUNT(*)")]) == 1
        )
        assert (
            len([sql for sql in game_queries if not sql.startswith("SELECT COUNT(*)")])
            == 1
        )
        assert all("channel_channelmessage" not in sql for sql in game_queries)

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "can_join_params",
        [{"can_join": "false"}, {"can_join": "maybe"}, {}],
        ids=["false", "malformed", "absent"],
    )
    def test_list_games_counts_unread_messages_unless_can_join_is_true(
        self,
        authenticated_client,
        game_with_public_channel_and_messages,
        can_join_params,
    ):
        game = game_with_public_channel_and_messages

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(
                reverse(list_viewname),
                {**can_join_params, "ordering": "slots_remaining"},
            )

        assert response.status_code == status.HTTP_200_OK
        result = next(g for g in response.data["results"] if g["id"] == game.id)
        assert result["total_unread_message_count"] == 2
        assert len(game_queries()) == 2
        assert all("channel_channelmessage" not in sql for sql in game_queries())
        assert len(channel_message_queries()) == 1

    @pytest.mark.django_db
    def test_list_games_board_queries_only_current_phases_on_page(
        self, authenticated_client, game_with_phase_history_factory
    ):
        game_with_phase_history_factory(phase_count=4)
        page_games = [game_with_phase_history_factory(phase_count=4) for _ in range(2)]

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(
                reverse(list_viewname), {"page_size": 2}
            )

        assert response.status_code == status.HTTP_200_OK
        assert {g["id"] for g in response.data["results"]} == {
            game.id for game in page_games
        }
        current_phase_ids = {game.current_phase.id for game in page_games}
        assert queried_phase_ids("unit_unit") == current_phase_ids
        assert queried_phase_ids("supply_center_supplycenter") == current_phase_ids

    @pytest.mark.django_db
    def test_list_games_phase_state_query_only_current_and_latest_completed_phases_on_page(
        self, authenticated_client, game_with_phase_history_factory
    ):
        game_with_phase_history_factory(phase_count=4)
        active_game = game_with_phase_history_factory(phase_count=4)
        finished_game = game_with_phase_history_factory(
            phase_count=4, last_status=PhaseStatus.COMPLETED
        )

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(
                reverse(list_viewname), {"page_size": 2}
            )

        assert response.status_code == status.HTTP_200_OK
        active_phases = list(active_game.phases.all())
        assert queried_phase_ids("phase_phasestate") == {
            active_phases[-1].id,
            active_phases[-2].id,
            finished_game.current_phase.id,
        }

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "params",
        [{}, {"mine": "true"}, {"ordering": "slots_remaining"}],
    )
    def test_list_games_counts_unread_messages_outside_pagination_and_game_selection(
        self,
        authenticated_client,
        primary_user,
        secondary_user,
        classical_france_nation,
        game_with_phase_history_factory,
        channel_with_messages_factory,
        params,
    ):
        games = [game_with_phase_history_factory(phase_count=2) for _ in range(3)]
        for unread, game in enumerate(games, start=1):
            reader = game.members.get(user=primary_user)
            sender = game.members.create(
                user=secondary_user, nation=classical_france_nation
            )
            channel_with_messages_factory(
                reader, sender, timezone.now() - timedelta(hours=1), unread=unread
            )
            channel_with_messages_factory(
                reader, sender, timezone.now() - timedelta(hours=2), unread=unread
            )

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(reverse(list_viewname), params)

        assert response.status_code == status.HTTP_200_OK
        count_queries = [
            sql for sql in game_queries() if sql.startswith("SELECT COUNT(*)")
        ]
        assert len(count_queries) == 1
        assert len(game_queries()) == 2
        assert all('"channel_channelmessage"' not in sql for sql in game_queries())
        unread_counts = {
            g["id"]: g["total_unread_message_count"] for g in response.data["results"]
        }
        [unread_query] = channel_message_queries()
        assert queried_unread_game_ids(unread_query) == set(unread_counts)
        assert {game.id: unread_counts[game.id] for game in games} == {
            game.id: 2 * unread for unread, game in enumerate(games, start=1)
        }

    @pytest.mark.django_db
    def test_list_games_unread_query_only_counts_games_on_page(
        self,
        authenticated_client,
        primary_user,
        secondary_user,
        classical_france_nation,
        game_with_phase_history_factory,
        channel_with_messages_factory,
    ):
        games = [game_with_phase_history_factory(phase_count=2) for _ in range(3)]
        for game in games:
            reader = game.members.get(user=primary_user)
            sender = game.members.create(
                user=secondary_user, nation=classical_france_nation
            )
            channel_with_messages_factory(
                reader, sender, timezone.now() - timedelta(hours=1), unread=2
            )

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(
                reverse(list_viewname), {"page_size": 1, "page": 2}
            )

        assert response.status_code == status.HTTP_200_OK
        [result] = response.data["results"]
        assert result["id"] == games[1].id
        assert result["total_unread_message_count"] == 2
        [unread_query] = channel_message_queries()
        assert queried_unread_game_ids(unread_query) == {games[1].id}

    @pytest.mark.django_db
    def test_list_games_unauthenticated_does_not_query_unread_messages(
        self,
        unauthenticated_client,
        primary_user,
        secondary_user,
        classical_france_nation,
        game_with_phase_history_factory,
        channel_with_messages_factory,
    ):
        game = game_with_phase_history_factory(phase_count=2)
        reader = game.members.get(user=primary_user)
        sender = game.members.create(
            user=secondary_user, nation=classical_france_nation
        )
        channel_with_messages_factory(
            reader, sender, timezone.now() - timedelta(hours=1), unread=2
        )

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = unauthenticated_client.get(reverse(list_viewname))

        assert response.status_code == status.HTTP_200_OK
        assert [g["total_unread_message_count"] for g in response.data["results"]] == [
            0
        ]
        assert channel_message_queries() == []

    @pytest.mark.django_db
    @pytest.mark.parametrize("can_join", ["true", "True"])
    def test_list_games_can_join_does_not_query_unread_messages(
        self,
        authenticated_client,
        secondary_user,
        tertiary_user,
        classical_variant,
        classical_france_nation,
        classical_germany_nation,
        base_pending_phase,
        channel_with_messages_factory,
        can_join,
    ):
        game = Game.objects.create(
            name="Joinable Game", variant=classical_variant, status=GameStatus.PENDING
        )
        base_pending_phase(game)
        reader = game.members.create(
            user=secondary_user, nation=classical_france_nation
        )
        sender = game.members.create(
            user=tertiary_user, nation=classical_germany_nation
        )
        channel_with_messages_factory(
            reader, sender, timezone.now() - timedelta(hours=1), unread=2
        )

        connection.queries_log.clear()
        with override_settings(DEBUG=True):
            response = authenticated_client.get(
                reverse(list_viewname), {"can_join": can_join}
            )

        assert response.status_code == status.HTTP_200_OK
        assert [g["total_unread_message_count"] for g in response.data["results"]] == [
            0
        ]
        assert channel_message_queries() == []

    @pytest.mark.django_db
    def test_list_games_board_is_lean(
        self,
        authenticated_client,
        primary_user,
        classical_variant,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        game = Game.objects.create(
            name="Lean board game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        game.members.create(user=primary_user, nation=classical_england_nation)
        phase = game.phases.create(
            game=game,
            variant=game.variant,
            season="Spring",
            year=1901,
            type=PhaseType.MOVEMENT,
            status=PhaseStatus.ACTIVE,
            ordinal=1,
        )
        phase.units.create(
            type=UnitType.FLEET,
            nation=classical_england_nation,
            province=classical_edinburgh_province,
        )
        phase.supply_centers.create(
            nation=classical_england_nation,
            province=classical_edinburgh_province,
        )

        url = reverse(list_viewname)
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url, {"mine": "true"})

        assert response.status_code == status.HTTP_200_OK
        assert all("nation_nationflag" not in q["sql"] for q in connection.queries)

        result = next(g for g in response.data["results"] if g["id"] == game.id)
        unit = result["current_phase"]["units"][0]
        assert set(unit.keys()) == {"type", "nation", "province", "dislodged"}
        assert set(unit["nation"].keys()) == {"name"}
        assert set(unit["province"].keys()) == {"id"}
        assert unit["type"] == UnitType.FLEET
        assert unit["province"]["id"] == classical_edinburgh_province.province_id

        supply_center = result["current_phase"]["supply_centers"][0]
        assert set(supply_center.keys()) == {"nation", "province"}

        unit_queries = [
            q["sql"] for q in connection.queries if 'FROM "unit_unit"' in q["sql"]
        ]
        assert unit_queries
        assert all('"unit_unit"."created_at"' not in sql for sql in unit_queries)

    @pytest.mark.django_db
    def test_list_games_does_not_fetch_phase_options(
        self,
        authenticated_client,
        primary_user,
        classical_variant,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        game = Game.objects.create(
            name="Options game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        game.members.create(user=primary_user, nation=classical_england_nation)
        for ordinal in range(1, 4):
            phase = game.phases.create(
                game=game,
                variant=game.variant,
                season="Spring",
                year=1900 + ordinal,
                type=PhaseType.MOVEMENT,
                status=PhaseStatus.ACTIVE if ordinal == 3 else PhaseStatus.COMPLETED,
                ordinal=ordinal,
                options={"England": {"lon": {"Move": {}}}},
            )
            phase.units.create(
                type=UnitType.FLEET,
                nation=classical_england_nation,
                province=classical_edinburgh_province,
            )

        url = reverse(list_viewname)
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url, {"mine": "true"})

        assert response.status_code == status.HTTP_200_OK
        phase_queries = [
            q["sql"] for q in connection.queries if 'FROM "phase_phase"' in q["sql"]
        ]
        assert phase_queries
        assert all('"phase_phase"."options"' not in sql for sql in phase_queries)

    @pytest.mark.django_db
    def test_list_games_scopes_phase_states_to_current_and_latest_completed(
        self,
        django_assert_num_queries,
        primary_user,
        secondary_user,
        classical_variant,
        classical_england_nation,
        classical_france_nation,
        classical_edinburgh_province,
    ):
        phases_per_game = 5
        game = Game.objects.create(
            name="Phase state scope game",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
        )
        member1 = game.members.create(
            user=primary_user, nation=classical_england_nation
        )
        member2 = game.members.create(
            user=secondary_user, nation=classical_france_nation
        )
        phases = []
        for ordinal in range(1, phases_per_game + 1):
            phase = game.phases.create(
                game=game,
                variant=game.variant,
                season="Spring",
                year=1900 + ordinal,
                type=PhaseType.MOVEMENT,
                status=(
                    PhaseStatus.ACTIVE
                    if ordinal == phases_per_game
                    else PhaseStatus.COMPLETED
                ),
                ordinal=ordinal,
            )
            phase.phase_states.create(member=member1, has_possible_orders=True)
            phase.phase_states.create(member=member2, has_possible_orders=True)
            phases.append(phase)

        hydrated = list(Game.objects.filter(id=game.id).with_list_data())
        Game.objects.hydrate_list_phases(hydrated)
        game_obj = hydrated[0]

        with django_assert_num_queries(0):
            states_by_ordinal = {
                phase.ordinal: len(phase.phase_states.all())
                for phase in game_obj.phases.all()
            }

        assert states_by_ordinal == {4: 2, 5: 2}

    @pytest.mark.django_db
    def test_list_games_loads_only_current_and_latest_completed_phases(
        self, game_with_phase_history_factory
    ):
        active_game = game_with_phase_history_factory(phase_count=5)
        finished_game = game_with_phase_history_factory(
            phase_count=5, last_status=PhaseStatus.COMPLETED
        )
        new_game = game_with_phase_history_factory(phase_count=1)

        games = Game.objects.filter(
            id__in=[active_game.id, finished_game.id, new_game.id]
        ).with_list_data()

        assert {
            game.id: [phase.ordinal for phase in game.phases.all()] for game in games
        } == {active_game.id: [4, 5], finished_game.id: [5], new_game.id: [1]}

    @pytest.mark.django_db
    def test_list_games_returns_every_phase_id_in_order(
        self, authenticated_client, game_with_phase_history_factory
    ):
        game = game_with_phase_history_factory(phase_count=5)

        response = authenticated_client.get(reverse(list_viewname))

        assert response.status_code == status.HTTP_200_OK
        result = next(g for g in response.data["results"] if g["id"] == game.id)
        assert result["phases"] == list(
            game.phases.order_by("ordinal").values_list("id", flat=True)
        )
        assert result["current_phase_id"] == result["phases"][-1]


class TestGameCreateView:

    @pytest.mark.django_db
    def test_create_game_success(self, authenticated_client, classical_variant):
        url = reverse(create_viewname)
        payload = {
            "name": "New Test Game",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert "id" in response.data
        assert response.data["name"] == payload["name"]
        assert response.data["status"] == GameStatus.PENDING

        required_fields = [
            "id",
            "name",
            "status",
            "movement_phase_duration",
            "can_join",
            "can_leave",
            "phases",
            "members",
            "variant_id",
            "phase_confirmed",
        ]
        for field in required_fields:
            assert field in response.data

    @pytest.mark.django_db
    def test_create_game_unauthenticated(
        self, unauthenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "New Test Game",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = unauthenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_create_game_missing_name(self, authenticated_client, classical_variant):
        url = reverse(create_viewname)
        payload = {
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "name" in response.data

    @pytest.mark.django_db
    def test_create_game_missing_variant_id(self, authenticated_client):
        url = reverse(create_viewname)
        payload = {
            "name": "Test Game",
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "variant_id" in response.data

    @pytest.mark.django_db
    def test_create_game_invalid_variant_id(self, authenticated_client):
        url = reverse(create_viewname)
        payload = {
            "name": "Test Game",
            "variant_id": "non-existent-variant",
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "variant_id" in response.data

    @pytest.mark.django_db
    def test_create_game_empty_name(self, authenticated_client, classical_variant):
        url = reverse(create_viewname)
        payload = {
            "name": "",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_create_game_creates_membership(
        self, authenticated_client, classical_variant, primary_user
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Membership Test Game",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.members.filter(user=primary_user).exists()
        assert game.members.count() == 1

    @pytest.mark.django_db
    def test_create_game_creates_public_channel(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Channel Test Game",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        channel = game.channels.filter(private=False).first()
        assert channel is not None
        assert channel.name == "Public Press"

    @pytest.mark.django_db
    def test_create_game_creates_template_phase(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Phase Test Game",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        phase = game.phases.first()
        assert phase is not None
        assert phase.status == PhaseStatus.PENDING
        assert phase.ordinal == 1
        assert phase.variant == classical_variant

    @pytest.mark.django_db
    def test_create_game_unique_ids(self, authenticated_client, classical_variant):
        url = reverse(create_viewname)
        payload = {
            "name": "Unique ID Test",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }

        response1 = authenticated_client.post(url, payload, format="json")
        response2 = authenticated_client.post(url, payload, format="json")

        assert response1.status_code == status.HTTP_201_CREATED
        assert response2.status_code == status.HTTP_201_CREATED
        assert response1.data["id"] != response2.data["id"]

    @pytest.mark.django_db
    def test_create_game_special_characters_in_name(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Test Game! @#$%^&*()",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["name"] == payload["name"]

    @pytest.mark.django_db
    def test_create_game_unicode_name(self, authenticated_client, classical_variant):
        url = reverse(create_viewname)
        payload = {
            "name": "Тест Игра 测试游戏 🎮",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["name"] == payload["name"]

    @pytest.mark.django_db
    def test_create_multiple_games_isolated_channels(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)

        payload1 = {
            "name": "Game 1",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        payload2 = {
            "name": "Game 2",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }

        response1 = authenticated_client.post(url, payload1, format="json")
        response2 = authenticated_client.post(url, payload2, format="json")

        assert response1.status_code == status.HTTP_201_CREATED
        assert response2.status_code == status.HTTP_201_CREATED

        game1 = Game.objects.get(id=response1.data["id"])
        game2 = Game.objects.get(id=response2.data["id"])

        channel1 = game1.channels.filter(private=False).first()
        channel2 = game2.channels.filter(private=False).first()

        assert channel1.id != channel2.id
        assert channel1.name == "Public Press"
        assert channel2.name == "Public Press"

    @pytest.mark.django_db
    def test_create_game_can_join_can_leave_values(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Join Leave Test Game",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        # Since the user created the game, they should be a member
        # can_join should be False (already a member)
        # can_leave should be True (PENDING game + is a member)
        assert response.data["can_join"] is False
        assert response.data["can_leave"] is True
        assert response.data["phase_confirmed"] is False

    @pytest.mark.django_db
    def test_create_private_game_success(self, authenticated_client, classical_variant):
        url = reverse(create_viewname)
        payload = {
            "name": "Private Test Game",
            "variant_id": classical_variant.id,
            "private": True,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["private"] is True

        # Verify game is created as private in database
        game = Game.objects.get(id=response.data["id"])
        assert game.private is True

    @pytest.mark.django_db
    def test_create_public_game_default(self, authenticated_client, classical_variant):
        url = reverse(create_viewname)
        payload = {
            "name": "Public Test Game",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["private"] is False

    @pytest.mark.django_db
    def test_create_game_default_deadline_mode_is_fixed_time(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Default Deadline Mode Game",
            "variant_id": classical_variant.id,
            "private": False,
            "fixed_deadline_time": "21:00:00",
            "fixed_deadline_timezone": "America/New_York",
            "movement_frequency": PhaseFrequency.DAILY,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["deadline_mode"] == DeadlineMode.FIXED_TIME

        game = Game.objects.get(id=response.data["id"])
        assert game.deadline_mode == DeadlineMode.FIXED_TIME
        assert game.fixed_deadline_time == time(21, 0, 0)
        assert game.fixed_deadline_timezone == "America/New_York"
        assert game.movement_frequency == PhaseFrequency.DAILY

    @pytest.mark.django_db
    def test_create_game_fixed_time_mode_requires_time(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Fixed Time Game Missing Time",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.FIXED_TIME,
            "fixed_deadline_timezone": "America/New_York",
            "movement_frequency": PhaseFrequency.DAILY,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "fixed_deadline_time" in response.data

    @pytest.mark.django_db
    def test_create_game_fixed_time_mode_requires_timezone(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Fixed Time Game Missing Timezone",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.FIXED_TIME,
            "fixed_deadline_time": "21:00:00",
            "movement_frequency": PhaseFrequency.DAILY,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "fixed_deadline_timezone" in response.data

    @pytest.mark.django_db
    def test_create_game_fixed_time_mode_requires_movement_frequency(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Fixed Time Game Missing Frequency",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.FIXED_TIME,
            "fixed_deadline_time": "21:00:00",
            "fixed_deadline_timezone": "America/New_York",
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "movement_frequency" in response.data

    @pytest.mark.django_db
    def test_create_game_fixed_time_mode_invalid_timezone(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Fixed Time Game Invalid Timezone",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.FIXED_TIME,
            "fixed_deadline_time": "21:00:00",
            "fixed_deadline_timezone": "Invalid/Timezone",
            "movement_frequency": PhaseFrequency.DAILY,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "fixed_deadline_timezone" in response.data

    @pytest.mark.django_db
    def test_create_game_fixed_time_mode_success(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Fixed Time Game Success",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.FIXED_TIME,
            "fixed_deadline_time": "21:00:00",
            "fixed_deadline_timezone": "America/New_York",
            "movement_frequency": PhaseFrequency.DAILY,
            "retreat_frequency": PhaseFrequency.HOURLY,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["deadline_mode"] == DeadlineMode.FIXED_TIME
        assert response.data["fixed_deadline_time"] == "21:00:00"
        assert response.data["fixed_deadline_timezone"] == "America/New_York"
        assert response.data["movement_frequency"] == PhaseFrequency.DAILY
        assert response.data["retreat_frequency"] == PhaseFrequency.HOURLY

        game = Game.objects.get(id=response.data["id"])
        assert game.deadline_mode == DeadlineMode.FIXED_TIME
        assert game.fixed_deadline_time == time(21, 0, 0)
        assert game.fixed_deadline_timezone == "America/New_York"
        assert game.movement_frequency == PhaseFrequency.DAILY
        assert game.retreat_frequency == PhaseFrequency.HOURLY

    @pytest.mark.django_db
    def test_create_game_duration_mode_clears_fixed_time_fields(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Duration Mode Clears Fixed Fields",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
            "fixed_deadline_time": "21:00:00",
            "fixed_deadline_timezone": "America/New_York",
            "movement_frequency": PhaseFrequency.DAILY,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["deadline_mode"] == DeadlineMode.DURATION
        assert response.data["fixed_deadline_time"] is None
        assert response.data["fixed_deadline_timezone"] is None
        assert response.data["movement_frequency"] is None
        assert response.data["retreat_frequency"] is None

        game = Game.objects.get(id=response.data["id"])
        assert game.fixed_deadline_time is None
        assert game.fixed_deadline_timezone is None
        assert game.movement_frequency is None
        assert game.retreat_frequency is None

    @pytest.mark.django_db
    def test_retrieve_game_includes_fixed_deadline_fields(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Test Fixed Deadline Fields In Response",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.FIXED_TIME,
            "fixed_deadline_time": "09:00:00",
            "fixed_deadline_timezone": "Europe/London",
            "movement_frequency": PhaseFrequency.WEEKLY,
        }
        create_response = authenticated_client.post(url, payload, format="json")
        assert create_response.status_code == status.HTTP_201_CREATED
        game_id = create_response.data["id"]

        retrieve_url = reverse(retrieve_viewname, args=[game_id])
        response = authenticated_client.get(retrieve_url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["deadline_mode"] == DeadlineMode.FIXED_TIME
        assert response.data["fixed_deadline_time"] == "09:00:00"
        assert response.data["fixed_deadline_timezone"] == "Europe/London"
        assert response.data["movement_frequency"] == PhaseFrequency.WEEKLY
        assert response.data["retreat_frequency"] is None

    @pytest.mark.django_db
    def test_effective_retreat_frequency_property_fallback(self, classical_variant, db):
        game = Game.objects.create(
            name="Test Effective Retreat Frequency",
            variant=classical_variant,
            deadline_mode=DeadlineMode.FIXED_TIME,
            fixed_deadline_time=time(21, 0, 0),
            fixed_deadline_timezone="America/New_York",
            movement_frequency=PhaseFrequency.DAILY,
            retreat_frequency=None,
        )
        assert game.effective_retreat_frequency == PhaseFrequency.DAILY

        game.retreat_frequency = PhaseFrequency.HOURLY
        game.save()
        assert game.effective_retreat_frequency == PhaseFrequency.HOURLY


class TestGameCreateViewPerformance:

    @pytest.mark.django_db
    def test_create_game_query_count_small_variant(
        self, authenticated_client, italy_vs_germany_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Performance Test Game",
            "variant_id": italy_vs_germany_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }

        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.post(url, payload, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        query_count = len(connection.queries)
        assert query_count == 49

    @pytest.mark.django_db
    def test_create_game_query_count_large_variant(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Classical Performance Test",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }

        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.post(url, payload, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        query_count = len(connection.queries)
        assert query_count == 49


class TestRankedGameCreation:
    def _payload(self, variant_id="classical", **kwargs):
        payload = {
            "name": "Ranked Game",
            "variant_id": variant_id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
            "ranked": True,
        }
        payload.update(kwargs)
        return payload

    @pytest.mark.django_db
    def test_creates_ranked_game(self, authenticated_client):
        response = authenticated_client.post(
            reverse(create_viewname), self._payload(), format="json"
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["ranked"] is True
        assert Game.objects.get(id=response.data["id"]).ranked is True

    @pytest.mark.django_db
    def test_game_is_not_ranked_when_omitted(self, authenticated_client):
        payload = self._payload()
        del payload["ranked"]

        response = authenticated_client.post(
            reverse(create_viewname), payload, format="json"
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["ranked"] is False

    @pytest.mark.django_db
    def test_refuses_ranked_private_game(self, authenticated_client):
        response = authenticated_client.post(
            reverse(create_viewname), self._payload(private=True), format="json"
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert response.data == {"code": "private_game"}
        assert not Game.objects.filter(name="Ranked Game").exists()

    @pytest.mark.django_db
    def test_refuses_ranked_game_on_unranked_variant(self, authenticated_client):
        response = authenticated_client.post(
            reverse(create_viewname),
            self._payload(variant_id="vietnam-war"),
            format="json",
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert response.data == {"code": "variant_not_ranked"}
        assert not Game.objects.filter(name="Ranked Game").exists()

    @pytest.mark.django_db
    def test_refuses_ranked_game_on_handicapped_variant_not_yet_ranked(
        self, authenticated_client
    ):
        Variant.objects.filter(id="classical").update(ranked=False)

        response = authenticated_client.post(
            reverse(create_viewname), self._payload(), format="json"
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert response.data == {"code": "variant_not_ranked"}

    @pytest.mark.django_db
    def test_creates_unranked_game_on_unranked_variant(self, authenticated_client):
        response = authenticated_client.post(
            reverse(create_viewname),
            self._payload(variant_id="vietnam-war", ranked=False),
            format="json",
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["ranked"] is False

    @pytest.mark.django_db
    def test_retrieve_includes_ranked(self, authenticated_client, game_factory):
        game = game_factory(ranked=True)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.data["ranked"] is True

    @pytest.mark.django_db
    def test_list_includes_ranked(self, authenticated_client, game_factory):
        game = game_factory(ranked=True)

        response = authenticated_client.get(reverse(list_viewname))

        assert {g["id"]: g["ranked"] for g in response.data["results"]}[game.id]


class TestGameBotKind:
    def _payload(self, **kwargs):
        payload = {
            "name": "Bot Game",
            "variant_id": "classical",
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        payload.update(kwargs)
        return payload

    @pytest.mark.django_db
    @pytest.mark.parametrize("bot_kind", [GameBotKind.NONE, GameBotKind.BASIC])
    def test_creates_game_with_bot_kind(self, authenticated_client, bot_kind):
        response = authenticated_client.post(
            reverse(create_viewname), self._payload(bot_kind=bot_kind), format="json"
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["bot_kind"] == bot_kind
        assert Game.objects.get(id=response.data["id"]).bot_kind == bot_kind

    @pytest.mark.django_db
    def test_game_has_no_bots_when_omitted(self, authenticated_client):
        response = authenticated_client.post(
            reverse(create_viewname), self._payload(), format="json"
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["bot_kind"] == GameBotKind.NONE

    @pytest.mark.django_db
    def test_refuses_unknown_bot_kind(self, authenticated_client):
        response = authenticated_client.post(
            reverse(create_viewname), self._payload(bot_kind="ai"), format="json"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "bot_kind" in response.data
        assert not Game.objects.filter(name="Bot Game").exists()

    @pytest.mark.django_db
    def test_creates_ranked_game_with_basic_bots(self, authenticated_client):
        response = authenticated_client.post(
            reverse(create_viewname),
            self._payload(ranked=True, bot_kind=GameBotKind.BASIC),
            format="json",
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["ranked"] is True
        assert response.data["bot_kind"] == GameBotKind.BASIC

    @pytest.mark.django_db
    def test_sandbox_game_ignores_bot_kind(self, authenticated_client):
        response = authenticated_client.post(
            reverse(sandbox_create_viewname),
            {
                "name": "My Sandbox Game",
                "variant_id": "classical",
                "bot_kind": GameBotKind.BASIC,
            },
            format="json",
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert Game.objects.get(id=response.data["id"]).bot_kind == GameBotKind.NONE

    @pytest.mark.django_db
    def test_retrieve_includes_bot_kind(self, authenticated_client, game_factory):
        game = game_factory(bot_kind=GameBotKind.BASIC)

        response = authenticated_client.get(reverse(retrieve_viewname, args=[game.id]))

        assert response.data["bot_kind"] == GameBotKind.BASIC

    @pytest.mark.django_db
    def test_list_includes_bot_kind(self, authenticated_client, game_factory):
        game = game_factory(bot_kind=GameBotKind.BASIC)

        response = authenticated_client.get(reverse(list_viewname))

        assert {g["id"]: g["bot_kind"] for g in response.data["results"]}[
            game.id
        ] == GameBotKind.BASIC


class TestGamePrivateFiltering:

    @pytest.mark.django_db
    def test_private_games_excluded_from_can_join_filter(
        self, authenticated_client, secondary_user, classical_variant
    ):
        # Create a private game by secondary user
        private_game = Game.objects.create_from_template(
            classical_variant,
            name="Private Game",
            private=True,
        )
        private_game.members.create(user=secondary_user)

        # Create a public game by secondary user
        public_game = Game.objects.create_from_template(
            classical_variant,
            name="Public Game",
            private=False,
        )
        public_game.members.create(user=secondary_user)

        # Request games with can_join=true (should exclude private games)
        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"can_join": "true"})
        assert response.status_code == status.HTTP_200_OK

        game_ids = [game["id"] for game in response.data["results"]]
        assert public_game.id in game_ids
        assert private_game.id not in game_ids

    @pytest.mark.django_db
    def test_private_games_visible_in_mine_filter(
        self, authenticated_client, primary_user, classical_variant
    ):
        # Create a private game by primary user
        private_game = Game.objects.create_from_template(
            classical_variant,
            name="My Private Game",
            private=True,
        )
        private_game.members.create(user=primary_user)

        # Request games with mine=true (should include private games for user)
        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"mine": "true"})
        assert response.status_code == status.HTTP_200_OK

        game_ids = [game["id"] for game in response.data["results"]]
        assert private_game.id in game_ids

    @pytest.mark.django_db
    def test_private_game_accessible_via_direct_link(
        self, authenticated_client, secondary_user, classical_variant
    ):
        # Create a private game by secondary user
        private_game = Game.objects.create_from_template(
            classical_variant,
            name="Private Game",
            private=True,
        )
        private_game.members.create(user=secondary_user)

        # Authenticated user should be able to access private game via direct link
        url = reverse(retrieve_viewname, args=[private_game.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["id"] == private_game.id
        assert response.data["private"] is True

    @pytest.mark.django_db
    def test_game_with_48_hour_phase_duration(
        self, authenticated_client, classical_variant, primary_user
    ):
        game = Game.objects.create(
            name="48 Hour Game",
            variant=classical_variant,
            movement_phase_duration=MovementPhaseDuration.FORTY_EIGHT_HOURS,
        )
        game.members.create(user=primary_user)

        assert game.movement_phase_duration_seconds == 48 * 60 * 60

        game.status = GameStatus.PENDING
        game.save()

        phase = game.phases.create(
            game=game,
            variant=game.variant,
            season="Spring",
            year=1901,
            type="Movement",
            status=PhaseStatus.PENDING,
            ordinal=1,
        )

        game.status = GameStatus.ACTIVE
        phase.status = PhaseStatus.ACTIVE
        now = timezone.now()
        phase.scheduled_resolution = now + timedelta(
            seconds=game.movement_phase_duration_seconds
        )
        phase.save()
        game.save()

        expected_resolution = now + timedelta(hours=48)
        assert (
            abs((phase.scheduled_resolution - expected_resolution).total_seconds()) < 1
        )

        url = reverse(retrieve_viewname, args=[game.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["movement_phase_duration"] == "48 hours"

    @pytest.mark.django_db
    def test_game_with_one_week_phase_duration(
        self, authenticated_client, active_game_with_phase_state
    ):
        game = active_game_with_phase_state
        phase = game.current_phase
        now = timezone.now()

        game.movement_phase_duration = MovementPhaseDuration.ONE_WEEK
        phase.scheduled_resolution = now + timedelta(
            seconds=game.movement_phase_duration_seconds
        )
        phase.save()
        game.save()

        expected_resolution = now + timedelta(weeks=1)
        assert (
            abs((phase.scheduled_resolution - expected_resolution).total_seconds()) < 1
        )

        url = reverse(retrieve_viewname, args=[game.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["movement_phase_duration"] == "1 week"


class TestGameDurationOptions:

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "duration,expected_seconds",
        [
            ("1 hour", 3600),
            ("12 hours", 43200),
            ("24 hours", 86400),
            ("48 hours", 172800),
            ("3 days", 259200),
            ("4 days", 345600),
            ("1 week", 604800),
            ("2 weeks", 1209600),
        ],
    )
    def test_game_duration_options(
        self, authenticated_client, classical_variant, duration, expected_seconds
    ):
        url = reverse(create_viewname)
        payload = {
            "name": f"Test Game {duration}",
            "variant_id": classical_variant.id,
            "movement_phase_duration": duration,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.movement_phase_duration == duration
        assert game.movement_phase_duration_seconds == expected_seconds

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "duration,expected_seconds",
        [
            (MovementPhaseDuration.FIVE_MINUTES, 300),
            (MovementPhaseDuration.FIFTEEN_MINUTES, 900),
            (MovementPhaseDuration.THIRTY_MINUTES, 1800),
        ],
    )
    def test_private_game_short_duration_options(
        self, authenticated_client, classical_variant, duration, expected_seconds
    ):
        url = reverse(create_viewname)
        payload = {
            "name": f"Private Game {duration}",
            "variant_id": classical_variant.id,
            "movement_phase_duration": duration,
            "private": True,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.movement_phase_duration == duration
        assert game.movement_phase_duration_seconds == expected_seconds
        assert game.private is True

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "duration",
        [
            MovementPhaseDuration.FIVE_MINUTES,
            MovementPhaseDuration.FIFTEEN_MINUTES,
            MovementPhaseDuration.THIRTY_MINUTES,
        ],
    )
    def test_public_game_rejects_short_duration(
        self, authenticated_client, classical_variant, duration
    ):
        url = reverse(create_viewname)
        payload = {
            "name": f"Public Game {duration}",
            "variant_id": classical_variant.id,
            "movement_phase_duration": duration,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "movement_phase_duration" in response.data

    @pytest.mark.django_db
    def test_public_game_rejects_short_retreat_duration(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Public Game Short Retreat",
            "variant_id": classical_variant.id,
            "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            "retreat_phase_duration": MovementPhaseDuration.FIFTEEN_MINUTES,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "retreat_phase_duration" in response.data

    @pytest.mark.django_db
    def test_private_game_accepts_short_retreat_duration(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Private Game Short Retreat",
            "variant_id": classical_variant.id,
            "movement_phase_duration": MovementPhaseDuration.THIRTY_MINUTES,
            "retreat_phase_duration": MovementPhaseDuration.FIVE_MINUTES,
            "private": True,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.movement_phase_duration == MovementPhaseDuration.THIRTY_MINUTES
        assert game.retreat_phase_duration == MovementPhaseDuration.FIVE_MINUTES
        assert game.retreat_phase_duration_seconds == 300


class TestRetreatPhaseDuration:

    @pytest.mark.django_db
    def test_create_game_with_retreat_phase_duration(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Game with Retreat Duration",
            "variant_id": classical_variant.id,
            "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            "retreat_phase_duration": MovementPhaseDuration.TWELVE_HOURS,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.movement_phase_duration == MovementPhaseDuration.TWENTY_FOUR_HOURS
        assert game.retreat_phase_duration == MovementPhaseDuration.TWELVE_HOURS
        assert (
            response.data["retreat_phase_duration"]
            == MovementPhaseDuration.TWELVE_HOURS
        )

    @pytest.mark.django_db
    def test_create_game_retreat_duration_defaults_to_none(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Game without Retreat Duration",
            "variant_id": classical_variant.id,
            "movement_phase_duration": MovementPhaseDuration.FORTY_EIGHT_HOURS,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.retreat_phase_duration is None
        assert (
            game.retreat_phase_duration_seconds == game.movement_phase_duration_seconds
        )

    @pytest.mark.django_db
    def test_retreat_phase_duration_seconds_fallback(self, classical_variant):
        game = Game.objects.create(
            name="Fallback Test Game",
            variant=classical_variant,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            retreat_phase_duration=None,
        )
        assert (
            game.retreat_phase_duration_seconds == game.movement_phase_duration_seconds
        )
        assert game.retreat_phase_duration_seconds == 24 * 60 * 60

    @pytest.mark.django_db
    def test_retreat_phase_duration_seconds_override(self, classical_variant):
        game = Game.objects.create(
            name="Override Test Game",
            variant=classical_variant,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            retreat_phase_duration=MovementPhaseDuration.TWELVE_HOURS,
        )
        assert game.movement_phase_duration_seconds == 24 * 60 * 60
        assert game.retreat_phase_duration_seconds == 12 * 60 * 60

    @pytest.mark.django_db
    def test_get_phase_duration_seconds_movement(self, classical_variant):
        game = Game.objects.create(
            name="Phase Duration Test",
            variant=classical_variant,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            retreat_phase_duration=MovementPhaseDuration.TWELVE_HOURS,
        )
        assert game.get_phase_duration_seconds(PhaseType.MOVEMENT) == 24 * 60 * 60

    @pytest.mark.django_db
    def test_get_phase_duration_seconds_retreat(self, classical_variant):
        game = Game.objects.create(
            name="Phase Duration Test",
            variant=classical_variant,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            retreat_phase_duration=MovementPhaseDuration.TWELVE_HOURS,
        )
        assert game.get_phase_duration_seconds(PhaseType.RETREAT) == 12 * 60 * 60

    @pytest.mark.django_db
    def test_get_phase_duration_seconds_adjustment(self, classical_variant):
        game = Game.objects.create(
            name="Phase Duration Test",
            variant=classical_variant,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            retreat_phase_duration=MovementPhaseDuration.TWELVE_HOURS,
        )
        assert game.get_phase_duration_seconds(PhaseType.ADJUSTMENT) == 12 * 60 * 60

    @pytest.mark.django_db
    def test_retreat_phase_duration_in_api_response(
        self, authenticated_client, classical_variant
    ):
        game = Game.objects.create_from_template(
            classical_variant,
            name="API Response Test",
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            retreat_phase_duration=MovementPhaseDuration.TWELVE_HOURS,
            private=False,
        )
        url = reverse(retrieve_viewname, args=[game.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert (
            response.data["retreat_phase_duration"]
            == MovementPhaseDuration.TWELVE_HOURS
        )


class TestGameInfinitePhaseDuration:

    @pytest.mark.django_db
    def test_movement_phase_duration_can_be_none(self, classical_variant):
        game = Game.objects.create(
            name="Infinite Duration Game",
            variant=classical_variant,
            movement_phase_duration=None,
        )
        assert game.movement_phase_duration is None

    @pytest.mark.django_db
    def test_movement_phase_duration_seconds_returns_none_when_duration_is_none(
        self, classical_variant
    ):
        game = Game.objects.create(
            name="Infinite Duration Game",
            variant=classical_variant,
            movement_phase_duration=None,
        )
        assert game.movement_phase_duration_seconds is None

    @pytest.mark.django_db
    def test_game_start_with_infinite_duration_sets_scheduled_resolution_to_none(
        self, classical_variant, primary_user
    ):

        game = Game.objects.create(
            name="Infinite Duration Game",
            variant=classical_variant,
            movement_phase_duration=None,
            status=GameStatus.PENDING,
        )
        game.members.create(user=primary_user)

        phase = game.phases.create(
            game=game,
            variant=game.variant,
            season="Spring",
            year=1901,
            type="Movement",
            status=PhaseStatus.PENDING,
            ordinal=1,
        )

        with patch.object(adjudication_service, "start", return_value={"options": {}}):
            game.start()

        phase.refresh_from_db()
        assert phase.scheduled_resolution is None
        assert phase.status == PhaseStatus.ACTIVE
        assert game.status == GameStatus.ACTIVE

    @pytest.mark.django_db
    def test_game_sandbox_field_defaults_to_false(self, classical_variant):
        game = Game.objects.create(
            name="Regular Game",
            variant=classical_variant,
        )
        assert game.sandbox is False

    @pytest.mark.django_db
    def test_game_can_be_created_as_sandbox(self, classical_variant):
        game = Game.objects.create(
            name="Sandbox Game",
            variant=classical_variant,
            sandbox=True,
        )
        assert game.sandbox is True


class TestSandboxGameCreation:

    @pytest.mark.django_db
    def test_create_sandbox_game_success(
        self, authenticated_client, classical_variant, primary_user
    ):
        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "My Sandbox Game",
            "variant_id": classical_variant.id,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.sandbox is True
        assert game.private is True
        assert game.movement_phase_duration is None
        assert game.members.count() == 7
        assert all(member.user == primary_user for member in game.members.all())
        assert game.channels.count() == 0
        assert game.status == GameStatus.ACTIVE
        assert game.current_phase.phase_states.count() == 7

    @pytest.mark.django_db
    def test_create_sandbox_game_preserves_template_dislodged_units(
        self, authenticated_client, classical_variant, classical_wales_province
    ):
        template_unit = classical_variant.template_phase.units.first()
        template_unit.dislodged = True
        template_unit.dislodged_from = classical_wales_province
        template_unit.save()

        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "My Sandbox Game",
            "variant_id": classical_variant.id,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        phase_url = reverse(
            "phase-retrieve",
            args=[response.data["id"], response.data["current_phase_id"]],
        )
        phase_response = authenticated_client.get(phase_url)

        assert phase_response.status_code == status.HTTP_200_OK
        dislodged_units = [
            unit for unit in phase_response.data["units"] if unit["dislodged"]
        ]
        assert len(dislodged_units) == 1
        assert (
            dislodged_units[0]["province"]["id"] == template_unit.province.province_id
        )
        assert dislodged_units[0]["dislodged_from"]["id"] == "wal"

    @pytest.mark.django_db
    def test_create_sandbox_game_does_not_notify(
        self, authenticated_client, classical_variant, in_memory_procrastinate
    ):
        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "My Sandbox Game",
            "variant_id": classical_variant.id,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED
        assert Notification.objects.count() == 0
        assert NotificationDelivery.objects.count() == 0

    @pytest.mark.django_db
    def test_recreated_sandbox_game_does_not_reuse_deleted_id(
        self, authenticated_client, classical_variant
    ):
        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "My Sandbox Game",
            "variant_id": classical_variant.id,
        }

        first = authenticated_client.post(url, payload, format="json")
        assert first.status_code == status.HTTP_201_CREATED

        delete_response = authenticated_client.delete(
            reverse("game-delete", args=[first.data["id"]])
        )
        assert delete_response.status_code == status.HTTP_204_NO_CONTENT

        second = authenticated_client.post(url, payload, format="json")
        assert second.status_code == status.HTTP_201_CREATED
        assert second.data["id"] != first.data["id"]

    @pytest.mark.django_db
    def test_create_sandbox_game_missing_name(
        self, authenticated_client, classical_variant
    ):
        url = reverse(sandbox_create_viewname)
        payload = {
            "variant_id": classical_variant.id,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "name" in response.data

    @pytest.mark.django_db
    def test_create_sandbox_game_missing_variant_id(self, authenticated_client):
        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "My Sandbox Game",
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "variant_id" in response.data

    @pytest.mark.django_db
    def test_create_sandbox_game_invalid_variant_id(self, authenticated_client):
        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "My Sandbox Game",
            "variant_id": "non-existent-variant",
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "variant_id" in response.data

    @pytest.mark.django_db
    def test_create_sandbox_game_unauthenticated(
        self, unauthenticated_client, classical_variant
    ):
        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "My Sandbox Game",
            "variant_id": classical_variant.id,
        }
        response = unauthenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_401_UNAUTHORIZED


class TestSandboxGameCreateViewPerformance:

    @pytest.mark.django_db
    def test_create_sandbox_game_query_count_small_variant(
        self,
        authenticated_client,
        italy_vs_germany_variant,
        adjudication_data_italy_vs_germany,
    ):
        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "Sandbox Performance Test",
            "variant_id": italy_vs_germany_variant.id,
        }

        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            with patch("adjudicator.service.start") as mock_start:
                mock_start.return_value = adjudication_data_italy_vs_germany
                response = authenticated_client.post(url, payload, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        query_count = len(connection.queries)
        assert query_count == 56

    @pytest.mark.django_db
    def test_create_sandbox_game_query_count_large_variant(
        self, authenticated_client, classical_variant, adjudication_data_classical
    ):
        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "Classical Sandbox Performance Test",
            "variant_id": classical_variant.id,
        }

        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            with patch("adjudicator.service.start") as mock_start:
                mock_start.return_value = adjudication_data_classical
                response = authenticated_client.post(url, payload, format="json")

        assert response.status_code == status.HTTP_201_CREATED
        query_count = len(connection.queries)
        assert query_count == 56


class TestSandboxGameFiltering:

    @pytest.mark.django_db
    def test_sandbox_games_excluded_from_default_list(
        self, authenticated_client, primary_user, classical_variant
    ):
        regular_game = Game.objects.create_from_template(
            classical_variant,
            name="Regular Game",
            private=False,
        )
        regular_game.members.create(user=primary_user)

        sandbox_game = Game.objects.create_from_template(
            classical_variant,
            name="Sandbox Game",
            sandbox=True,
            private=True,
            movement_phase_duration=None,
        )
        sandbox_game.members.create(user=primary_user)

        url = reverse(list_viewname)
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        game_ids = [game["id"] for game in response.data["results"]]
        assert regular_game.id in game_ids
        assert sandbox_game.id not in game_ids

    @pytest.mark.django_db
    def test_sandbox_games_included_when_mine_filter(
        self, authenticated_client, primary_user, classical_variant
    ):
        regular_game = Game.objects.create_from_template(
            classical_variant,
            name="Regular Game",
            private=False,
        )
        regular_game.members.create(user=primary_user)

        sandbox_game = Game.objects.create_from_template(
            classical_variant,
            name="Sandbox Game",
            sandbox=True,
            private=True,
            movement_phase_duration=None,
        )
        sandbox_game.members.create(user=primary_user)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"mine": "true"})
        assert response.status_code == status.HTTP_200_OK

        game_ids = [game["id"] for game in response.data["results"]]
        assert regular_game.id in game_ids
        assert sandbox_game.id in game_ids

    @pytest.mark.django_db
    def test_sandbox_games_included_when_filter_true(
        self, authenticated_client, primary_user, classical_variant
    ):
        regular_game = Game.objects.create_from_template(
            classical_variant,
            name="Regular Game",
            private=False,
        )
        regular_game.members.create(user=primary_user)

        sandbox_game = Game.objects.create_from_template(
            classical_variant,
            name="Sandbox Game",
            sandbox=True,
            private=True,
            movement_phase_duration=None,
        )
        sandbox_game.members.create(user=primary_user)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"sandbox": "true"})
        assert response.status_code == status.HTTP_200_OK

        game_ids = [game["id"] for game in response.data["results"]]
        assert sandbox_game.id in game_ids
        assert regular_game.id not in game_ids

    @pytest.mark.django_db
    def test_sandbox_filter_false_excludes_sandbox_games(
        self, authenticated_client, primary_user, classical_variant
    ):
        regular_game = Game.objects.create_from_template(
            classical_variant,
            name="Regular Game",
            private=False,
        )
        regular_game.members.create(user=primary_user)

        sandbox_game = Game.objects.create_from_template(
            classical_variant,
            name="Sandbox Game",
            sandbox=True,
            private=True,
            movement_phase_duration=None,
        )
        sandbox_game.members.create(user=primary_user)

        url = reverse(list_viewname)
        response = authenticated_client.get(url, {"sandbox": "false"})
        assert response.status_code == status.HTTP_200_OK

        game_ids = [game["id"] for game in response.data["results"]]
        assert regular_game.id in game_ids
        assert sandbox_game.id not in game_ids


class TestGameAdminQueryPerformance:

    @pytest.mark.django_db
    def test_admin_changelist_query_count_simple(
        self, authenticated_client, pending_game_created_by_primary_user, primary_user
    ):
        primary_user.is_staff = True
        primary_user.is_superuser = True
        primary_user.save()
        authenticated_client.force_login(primary_user)

        url = "/admin/game/game/"
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == 200
        query_count = len(connection.queries)
        assert query_count == 7

    @pytest.mark.django_db
    def test_admin_changelist_query_count_with_multiple_games_and_phases(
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

        for i in range(4):
            game = Game.objects.create(
                name=f"Game with Phases {i}",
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

        url = "/admin/game/game/"
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == 200
        query_count = len(connection.queries)
        assert query_count == 7

    @pytest.mark.django_db
    def test_admin_changelist_query_count_with_many_games(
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

        for i in range(10):
            game = Game.objects.create(
                name=f"Game {i}",
                variant=classical_variant,
                status=GameStatus.ACTIVE,
            )
            game.members.create(user=primary_user, nation=classical_england_nation)

            phase_count = i % 4
            for j in range(phase_count):
                phase = game.phases.create(
                    game=game,
                    variant=game.variant,
                    season="Spring" if j % 2 == 0 else "Fall",
                    year=1901 + (j // 2),
                    type="Movement",
                    status=(
                        PhaseStatus.ACTIVE
                        if j == phase_count - 1
                        else PhaseStatus.COMPLETED
                    ),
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

        url = "/admin/game/game/"
        connection.queries_log.clear()

        with override_settings(DEBUG=True):
            response = authenticated_client.get(url)

        assert response.status_code == 200
        query_count = len(connection.queries)
        assert query_count <= 7


class TestGameCreator:

    @pytest.mark.django_db
    def test_create_game_sets_created_by(
        self, authenticated_client, classical_variant, primary_user
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Game Creator Test Game",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.created_by == primary_user
        assert game.members.filter(user=primary_user).exists()

    @pytest.mark.django_db
    def test_create_game_api_response_includes_is_game_creator(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        payload = {
            "name": "Game Creator API Test",
            "variant_id": classical_variant.id,
            "private": False,
            "deadline_mode": DeadlineMode.DURATION,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        assert len(response.data["members"]) == 1
        assert response.data["members"][0]["is_game_creator"] is True

    @pytest.mark.django_db
    def test_retrieve_game_shows_game_creator_in_members(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(retrieve_viewname, args=[pending_game_created_by_primary_user.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        assert len(response.data["members"]) == 1
        assert response.data["members"][0]["is_game_creator"] is True

    @pytest.mark.django_db
    def test_sandbox_game_has_no_creator(
        self, authenticated_client, classical_variant, primary_user
    ):
        url = reverse(sandbox_create_viewname)
        payload = {
            "name": "Sandbox No GM Test",
            "variant_id": classical_variant.id,
        }
        response = authenticated_client.post(url, payload, format="json")
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.created_by is None

    @pytest.mark.django_db
    def test_clone_to_sandbox_has_no_creator(
        self,
        authenticated_client,
        active_game_with_phase_state,
        adjudication_data_classical,
        primary_user,
    ):
        url = reverse("game-clone-to-sandbox", args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED

        game = Game.objects.get(id=response.data["id"])
        assert game.created_by is None


clone_to_sandbox_viewname = "game-clone-to-sandbox"


class TestGameCloneToSandbox:

    @pytest.mark.django_db
    def test_clone_to_sandbox_success(
        self,
        authenticated_client,
        active_game_with_phase_state,
        adjudication_data_classical,
    ):
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["sandbox"] is True
        assert response.data["private"] is True

    @pytest.mark.django_db
    def test_clone_to_sandbox_creates_correct_name(
        self,
        authenticated_client,
        active_game_with_phase_state,
        adjudication_data_classical,
    ):
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED
        expected_name = f"{active_game_with_phase_state.name} (Sandbox)"
        assert response.data["name"] == expected_name

    @pytest.mark.django_db
    def test_clone_to_sandbox_copies_units(
        self,
        authenticated_client,
        active_game_with_phase_state,
        adjudication_data_classical,
    ):
        source_units_count = active_game_with_phase_state.current_phase.units.count()
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED
        new_game = Game.objects.get(id=response.data["id"])
        assert new_game.current_phase.units.count() == source_units_count

    @pytest.mark.django_db
    def test_clone_to_sandbox_copies_supply_centers(
        self,
        authenticated_client,
        active_game_with_phase_state,
        adjudication_data_classical,
    ):
        source_sc_count = (
            active_game_with_phase_state.current_phase.supply_centers.count()
        )
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED
        new_game = Game.objects.get(id=response.data["id"])
        assert new_game.current_phase.supply_centers.count() == source_sc_count

    @pytest.mark.django_db
    def test_clone_to_sandbox_preserves_phase_info(
        self,
        authenticated_client,
        active_game_with_phase_state,
        adjudication_data_classical,
    ):
        source_phase = active_game_with_phase_state.current_phase
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED
        new_game = Game.objects.get(id=response.data["id"])
        new_phase = new_game.current_phase
        assert new_phase.season == source_phase.season
        assert new_phase.year == source_phase.year
        assert new_phase.type == source_phase.type

    @pytest.mark.django_db
    def test_clone_to_sandbox_creates_all_members_for_user(
        self,
        authenticated_client,
        active_game_with_phase_state,
        primary_user,
        adjudication_data_classical,
    ):
        nations_count = active_game_with_phase_state.variant.nations.count()
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED
        new_game = Game.objects.get(id=response.data["id"])
        assert new_game.members.count() == nations_count
        assert all(m.user == primary_user for m in new_game.members.all())

    @pytest.mark.django_db
    def test_clone_to_sandbox_game_is_active(
        self,
        authenticated_client,
        active_game_with_phase_state,
        adjudication_data_classical,
    ):
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["status"] == GameStatus.ACTIVE

    @pytest.mark.django_db
    def test_clone_to_sandbox_deletes_oldest_when_at_limit(
        self,
        authenticated_client,
        primary_user,
        classical_variant,
        adjudication_data_classical,
        active_game_with_phase_state,
    ):
        existing_sandboxes = list(
            Game.objects.filter(sandbox=True, members__user=primary_user)
            .distinct()
            .order_by("created_at")
            .values_list("id", flat=True)
        )

        while len(existing_sandboxes) < 3:
            sandbox = Game.objects.create_from_template(
                classical_variant,
                name=f"Existing Sandbox {len(existing_sandboxes)}",
                sandbox=True,
                private=True,
                movement_phase_duration=None,
            )
            sandbox.members.create(user=primary_user)
            existing_sandboxes.append(sandbox.id)

        oldest_sandbox_id = existing_sandboxes[0]

        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)

        assert response.status_code == status.HTTP_201_CREATED
        assert not Game.objects.filter(id=oldest_sandbox_id).exists()

    @pytest.mark.django_db
    def test_clone_to_sandbox_does_not_notify(
        self,
        authenticated_client,
        active_game_with_phase_state,
        adjudication_data_classical,
        in_memory_procrastinate,
    ):
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED
        assert Notification.objects.count() == 0
        assert NotificationDelivery.objects.count() == 0

    @pytest.mark.django_db
    def test_clone_to_sandbox_unauthenticated(
        self, unauthenticated_client, active_game_with_phase_state
    ):
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        response = unauthenticated_client.post(url)
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_clone_to_sandbox_non_member(
        self, authenticated_client_for_secondary_user, active_game_with_phase_state
    ):
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        response = authenticated_client_for_secondary_user.post(url)
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_clone_to_sandbox_pending_game(
        self, authenticated_client, pending_game_created_by_primary_user
    ):
        url = reverse(
            clone_to_sandbox_viewname, args=[pending_game_created_by_primary_user.id]
        )
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_clone_to_sandbox_game_not_found(self, authenticated_client):
        url = reverse(clone_to_sandbox_viewname, args=["non-existent-game"])
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_clone_to_sandbox_query_count_independent_of_history_length(
        self, classical_variant, primary_user, adjudication_data_classical
    ):
        nation = Nation.objects.filter(variant=classical_variant).first()
        provinces = list(Province.objects.filter(variant=classical_variant)[:20])

        def build_source_phase(name, completed_phases):
            game = Game.objects.create(
                name=name, variant=classical_variant, status=GameStatus.ACTIVE
            )
            member = game.members.create(user=primary_user, nation=nation)
            for ordinal in range(1, completed_phases + 2):
                phase = game.phases.create(
                    variant=classical_variant,
                    season="Spring",
                    year=1900 + ordinal,
                    type=PhaseType.MOVEMENT,
                    status=(
                        PhaseStatus.ACTIVE
                        if ordinal == completed_phases + 1
                        else PhaseStatus.COMPLETED
                    ),
                    ordinal=ordinal,
                )
                phase_state = phase.phase_states.create(member=member)
                for province in provinces[: ordinal * 3]:
                    phase.units.create(
                        type=UnitType.ARMY, nation=nation, province=province
                    )
                    phase.supply_centers.create(nation=nation, province=province)
                    order = phase_state.orders.create(
                        source=province, order_type=OrderType.HOLD
                    )
                    OrderResolution.objects.create(order=order, status="OK")
            return phase

        short_phase = build_source_phase("Short Source", 1)
        long_phase = build_source_phase("Long Source", 4)

        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical

            connection.queries_log.clear()
            with override_settings(DEBUG=True):
                Game.objects.clone_to_sandbox(
                    primary_user, source_phase=short_phase, name="Short (Sandbox)"
                )
            short_query_count = len(connection.queries)

            connection.queries_log.clear()
            with override_settings(DEBUG=True):
                Game.objects.clone_to_sandbox(
                    primary_user, source_phase=long_phase, name="Long (Sandbox)"
                )
            long_query_count = len(connection.queries)

        assert long_query_count == short_query_count

    @pytest.mark.django_db
    def test_clone_to_sandbox_copies_completed_phases(
        self, authenticated_client, game_with_three_phases
    ):
        url = reverse(clone_to_sandbox_viewname, args=[game_with_three_phases.id])
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED

        sandbox = Game.objects.get(id=response.data["id"])
        assert [
            (phase.ordinal, phase.season, phase.year, phase.status)
            for phase in sandbox.phases.all()
        ] == [
            (1, "Spring", 1901, PhaseStatus.COMPLETED),
            (2, "Fall", 1901, PhaseStatus.COMPLETED),
            (3, "Spring", 1902, PhaseStatus.ACTIVE),
        ]
        assert [
            sorted(unit.province.province_id for unit in phase.units.all())
            for phase in sandbox.phases.all()
        ] == [
            ["ber", "kie", "mun", "nap", "rom", "ven"],
            ["ber", "kie", "mun", "nap", "rom", "ven"],
            ["ber", "kie", "nap", "rom", "ven"],
        ]

    @pytest.mark.django_db
    def test_clone_to_sandbox_copies_orders_of_completed_phases(
        self, authenticated_client, game_with_three_phases
    ):
        url = reverse(clone_to_sandbox_viewname, args=[game_with_three_phases.id])
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED

        orders = Order.objects.filter(
            phase_state__phase__game_id=response.data["id"]
        ).order_by("phase_state__phase__ordinal", "source__province_id")
        assert [
            (
                order.phase_state.phase.ordinal,
                order.phase_state.member.nation.name,
                order.source.province_id,
                order.order_type,
                order.resolution.status,
            )
            for order in orders
        ] == [
            (1, "Germany", "kie", OrderType.HOLD, "OK"),
            (1, "Italy", "ven", OrderType.HOLD, "OK"),
            (2, "Italy", "ven", OrderType.HOLD, "OK"),
        ]
        assert all(
            order.phase_state.member.user_id
            == game_with_three_phases.members.get(nation__name="Italy").user_id
            for order in orders
        )

    @pytest.mark.django_db
    def test_clone_to_sandbox_creates_phase_states_for_every_member_in_completed_phases(
        self, authenticated_client, game_with_three_phases
    ):
        url = reverse(clone_to_sandbox_viewname, args=[game_with_three_phases.id])
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED

        sandbox = Game.objects.get(id=response.data["id"])
        assert [
            sorted(ps.member.nation.name for ps in phase.phase_states.all())
            for phase in sandbox.phases.all()
        ] == [["Germany", "Italy"], ["Germany", "Italy"], ["Germany", "Italy"]]

    @pytest.mark.django_db
    def test_clone_to_sandbox_does_not_copy_current_phase_orders(
        self, authenticated_client, game_with_three_phases
    ):
        url = reverse(clone_to_sandbox_viewname, args=[game_with_three_phases.id])
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED

        sandbox = Game.objects.get(id=response.data["id"])
        assert not Order.objects.filter(
            phase_state__phase=sandbox.current_phase
        ).exists()

    @pytest.mark.django_db
    def test_cloned_sandbox_resolves_after_revert_to_first_phase(
        self,
        authenticated_client,
        primary_user,
        secondary_user,
        italy_vs_germany_variant,
        in_memory_procrastinate,
    ):
        source = Game.objects.create_from_template(
            italy_vs_germany_variant,
            name="Played Game",
            deadline_mode=DeadlineMode.DURATION,
        )
        source.members.create(user=primary_user)
        source.members.create(user=secondary_user)
        source.start()
        Phase.objects.resolve(source.current_phase)

        response = authenticated_client.post(
            reverse(clone_to_sandbox_viewname, args=[source.id])
        )
        assert response.status_code == status.HTTP_201_CREATED
        sandbox = Game.objects.get(id=response.data["id"])
        first_phase = sandbox.phases.get(ordinal=1)

        revert_response = authenticated_client.put(
            reverse("game-revert-phase", args=[sandbox.id, first_phase.id])
        )
        assert revert_response.status_code == status.HTTP_200_OK

        options_response = authenticated_client.get(
            reverse("order-options", args=[sandbox.id])
        )
        assert options_response.status_code == status.HTTP_200_OK
        assert options_response.data["orders"]

        resolve_response = authenticated_client.post(
            reverse("game-resolve-phase", args=[sandbox.id])
        )
        assert resolve_response.status_code == status.HTTP_200_OK
        assert [(phase.ordinal, phase.status) for phase in sandbox.phases.all()] == [
            (1, PhaseStatus.COMPLETED),
            (2, PhaseStatus.ACTIVE),
        ]

    @pytest.mark.django_db
    def test_clone_to_sandbox_does_not_copy_options_of_completed_phases(
        self,
        authenticated_client,
        primary_user,
        secondary_user,
        italy_vs_germany_variant,
        in_memory_procrastinate,
    ):
        source = Game.objects.create_from_template(
            italy_vs_germany_variant,
            name="Played Game",
            deadline_mode=DeadlineMode.DURATION,
        )
        source.members.create(user=primary_user)
        source.members.create(user=secondary_user)
        source.start()
        Phase.objects.resolve(source.current_phase)

        response = authenticated_client.post(
            reverse(clone_to_sandbox_viewname, args=[source.id])
        )
        assert response.status_code == status.HTTP_201_CREATED

        assert source.phases.get(ordinal=1).options
        assert (
            Game.objects.get(id=response.data["id"]).phases.get(ordinal=1).options == {}
        )

    @pytest.mark.django_db
    def test_clone_to_sandbox_keeps_possible_orders_of_completed_phases(
        self,
        authenticated_client,
        primary_user,
        secondary_user,
        italy_vs_germany_variant,
        in_memory_procrastinate,
    ):
        source = Game.objects.create_from_template(
            italy_vs_germany_variant,
            name="Played Game",
            deadline_mode=DeadlineMode.DURATION,
        )
        source.members.create(user=primary_user)
        source.members.create(user=secondary_user)
        source.start()
        Phase.objects.resolve(source.current_phase)

        response = authenticated_client.post(
            reverse(clone_to_sandbox_viewname, args=[source.id])
        )
        assert response.status_code == status.HTTP_201_CREATED

        sandbox = Game.objects.get(id=response.data["id"])
        assert sorted(
            (ps.member.nation.name, ps.has_possible_orders)
            for ps in sandbox.phases.get(ordinal=1).phase_states.all()
        ) == [("Germany", True), ("Italy", True)]

    @pytest.mark.django_db
    def test_clone_to_sandbox_preserves_dislodged_unit_origin(
        self, authenticated_client, active_retreat_game_with_dislodged_unit
    ):
        url = reverse(
            clone_to_sandbox_viewname, args=[active_retreat_game_with_dislodged_unit.id]
        )
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED

        phase_url = reverse(
            "phase-retrieve",
            args=[response.data["id"], response.data["current_phase_id"]],
        )
        phase_response = authenticated_client.get(phase_url)

        assert phase_response.status_code == status.HTTP_200_OK
        dislodged_units = [
            unit for unit in phase_response.data["units"] if unit["dislodged"]
        ]
        assert len(dislodged_units) == 1
        assert dislodged_units[0]["province"]["id"] == "lon"
        assert dislodged_units[0]["dislodged_from"]["id"] == "wal"

    @pytest.mark.django_db
    def test_clone_to_sandbox_forbids_retreat_to_attacker_origin(
        self, authenticated_client, active_retreat_game_with_dislodged_unit
    ):
        url = reverse(
            clone_to_sandbox_viewname, args=[active_retreat_game_with_dislodged_unit.id]
        )
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED

        options_url = reverse("order-options", args=[response.data["id"]])
        options_response = authenticated_client.get(options_url)

        assert options_response.status_code == status.HTTP_200_OK
        retreat_targets = {
            option["target"]["id"]
            for option in options_response.data["orders"]
            if option["source"]["id"] == "lon"
            and option["order_type"]["id"] == OrderType.MOVE
        }
        assert "wal" not in retreat_targets
        assert "yor" in retreat_targets

    @pytest.mark.django_db
    def test_clone_to_sandbox_forbids_retreat_into_standoff(
        self, authenticated_client, active_retreat_game_with_dislodged_unit
    ):
        active_retreat_game_with_dislodged_unit.phases.update(
            contested_provinces=["yor"]
        )
        url = reverse(
            clone_to_sandbox_viewname, args=[active_retreat_game_with_dislodged_unit.id]
        )
        response = authenticated_client.post(url)
        assert response.status_code == status.HTTP_201_CREATED

        options_url = reverse("order-options", args=[response.data["id"]])
        options_response = authenticated_client.get(options_url)

        assert options_response.status_code == status.HTTP_200_OK
        retreat_targets = {
            option["target"]["id"]
            for option in options_response.data["orders"]
            if option["source"]["id"] == "lon"
            and option["order_type"]["id"] == OrderType.MOVE
        }
        assert "yor" not in retreat_targets

    @pytest.mark.django_db
    def test_clone_to_sandbox_twice_creates_two_games(
        self,
        authenticated_client,
        active_game_with_phase_state,
        adjudication_data_classical,
    ):
        url = reverse(clone_to_sandbox_viewname, args=[active_game_with_phase_state.id])
        with patch("adjudicator.service.start") as mock_start:
            mock_start.return_value = adjudication_data_classical
            first_response = authenticated_client.post(url)
            second_response = authenticated_client.post(url)

        assert first_response.status_code == status.HTTP_201_CREATED
        assert second_response.status_code == status.HTTP_201_CREATED
        assert first_response.data["id"] != second_response.data["id"]


class TestGameIdGeneration:

    @pytest.mark.django_db
    def test_id_is_suffixed_slug(self, classical_variant):
        game = Game.objects.create(name="A Unique Name", variant=classical_variant)

        assert game.id != "a-unique-name"
        assert game.id.startswith("a-unique-name-")

    @pytest.mark.django_db
    def test_duplicate_name_gets_distinct_id(self, classical_variant):
        first = Game.objects.create(name="Shared Name", variant=classical_variant)
        second = Game.objects.create(name="Shared Name", variant=classical_variant)

        assert first.id != second.id
        assert Game.objects.filter(name="Shared Name").count() == 2


pause_viewname = "game-pause"
unpause_viewname = "game-unpause"


class TestGamePauseUnpause:

    @pytest.mark.django_db
    def test_pause_game_success(self, authenticated_client, active_game_factory):
        game = active_game_factory()
        url = reverse(pause_viewname, args=[game.id])
        response = authenticated_client.patch(url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["is_paused"] is True
        assert response.data["paused_at"] is not None

    @pytest.mark.django_db
    def test_pause_game_non_game_master_forbidden(
        self, api_client, active_game_factory, secondary_user
    ):
        game = active_game_factory()
        game.members.create(user=secondary_user)
        api_client.force_authenticate(user=secondary_user)
        url = reverse(pause_viewname, args=[game.id])
        response = api_client.patch(url)
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_pause_game_non_member_forbidden(
        self, api_client, active_game_factory, secondary_user
    ):
        game = active_game_factory()
        api_client.force_authenticate(user=secondary_user)
        url = reverse(pause_viewname, args=[game.id])
        response = api_client.patch(url)
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_pause_game_unauthenticated(
        self, unauthenticated_client, active_game_factory
    ):
        game = active_game_factory()
        url = reverse(pause_viewname, args=[game.id])
        response = unauthenticated_client.patch(url)
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_pause_pending_game_forbidden(
        self, authenticated_client, pending_game_factory
    ):
        game = pending_game_factory()
        url = reverse(pause_viewname, args=[game.id])
        response = authenticated_client.patch(url)
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_pause_already_paused_game_returns_400(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        url = reverse(pause_viewname, args=[game.id])
        authenticated_client.patch(url)
        response = authenticated_client.patch(url)
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_unpause_game_success(self, authenticated_client, active_game_factory):
        game = active_game_factory()
        pause_url = reverse(pause_viewname, args=[game.id])
        authenticated_client.patch(pause_url)
        unpause_url = reverse(unpause_viewname, args=[game.id])
        response = authenticated_client.patch(unpause_url)
        assert response.status_code == status.HTTP_200_OK
        assert response.data["is_paused"] is False
        assert response.data["paused_at"] is None

    @pytest.mark.django_db
    def test_unpause_game_recalculates_deadline(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        phase = game.current_phase
        original_deadline = phase.scheduled_resolution

        pause_url = reverse(pause_viewname, args=[game.id])
        authenticated_client.patch(pause_url)

        game.refresh_from_db()
        paused_time = game.paused_at

        simulated_unpause_time = paused_time + timedelta(hours=2)
        with patch("game.models.timezone.now") as mock_now:
            mock_now.return_value = simulated_unpause_time
            unpause_url = reverse(unpause_viewname, args=[game.id])
            authenticated_client.patch(unpause_url)

        phase.refresh_from_db()
        expected_deadline = original_deadline + timedelta(hours=2)
        assert abs((phase.scheduled_resolution - expected_deadline).total_seconds()) < 1

    @pytest.mark.django_db
    def test_unpause_not_paused_game_returns_400(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        url = reverse(unpause_viewname, args=[game.id])
        response = authenticated_client.patch(url)
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_unpause_game_non_game_master_forbidden(
        self, authenticated_client, api_client, active_game_factory, secondary_user
    ):
        game = active_game_factory()
        pause_url = reverse(pause_viewname, args=[game.id])
        authenticated_client.patch(pause_url)
        game.members.create(user=secondary_user)
        api_client.force_authenticate(user=secondary_user)
        unpause_url = reverse(unpause_viewname, args=[game.id])
        response = api_client.patch(unpause_url)
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_paused_game_excluded_from_due_phases(self, db, active_game_factory):
        game = active_game_factory()
        phase = game.current_phase
        phase.scheduled_resolution = timezone.now() - timedelta(minutes=5)
        phase.save()

        assert phase in Phase.objects.filter_due_phases()

        game.paused_at = timezone.now()
        game.save()

        assert phase not in Phase.objects.filter_due_phases()

    @pytest.mark.django_db
    def test_is_paused_property(self, db, classical_variant):
        game = Game.objects.create_from_template(
            classical_variant,
            name="Pause Property Test",
        )
        assert game.is_paused is False

        game.paused_at = timezone.now()
        game.save()
        assert game.is_paused is True

        game.paused_at = None
        game.save()
        assert game.is_paused is False

    @pytest.mark.django_db
    def test_pause_fields_in_game_list_response(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        url = reverse(list_viewname)
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK

        game_data = next(
            (g for g in response.data["results"] if g["id"] == game.id), None
        )
        assert game_data is not None
        assert "is_paused" in game_data
        assert "paused_at" in game_data
        assert game_data["is_paused"] is False
        assert game_data["paused_at"] is None

    @pytest.mark.django_db
    def test_pause_fields_in_game_retrieve_response(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        url = reverse(retrieve_viewname, args=[game.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert "is_paused" in response.data
        assert "paused_at" in response.data
        assert response.data["is_paused"] is False
        assert response.data["paused_at"] is None


extend_deadline_viewname = "game-extend-deadline"


class TestGameExtendDeadline:

    @pytest.mark.django_db
    def test_extend_deadline_success(self, authenticated_client, active_game_factory):
        game = active_game_factory()
        phase = game.current_phase
        original_deadline = phase.scheduled_resolution

        url = reverse(extend_deadline_viewname, args=[game.id])
        response = authenticated_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )

        assert response.status_code == status.HTTP_200_OK
        phase.refresh_from_db()
        expected_deadline = original_deadline + timedelta(hours=1)
        assert abs((phase.scheduled_resolution - expected_deadline).total_seconds()) < 1

    @pytest.mark.django_db
    def test_extend_deadline_24_hours(self, authenticated_client, active_game_factory):
        game = active_game_factory()
        phase = game.current_phase
        original_deadline = phase.scheduled_resolution

        url = reverse(extend_deadline_viewname, args=[game.id])
        response = authenticated_client.patch(
            url, {"duration": MovementPhaseDuration.TWENTY_FOUR_HOURS}, format="json"
        )

        assert response.status_code == status.HTTP_200_OK
        phase.refresh_from_db()
        expected_deadline = original_deadline + timedelta(hours=24)
        assert abs((phase.scheduled_resolution - expected_deadline).total_seconds()) < 1

    @pytest.mark.django_db
    def test_extend_deadline_non_game_master_forbidden(
        self, api_client, active_game_factory, secondary_user
    ):
        game = active_game_factory()
        game.members.create(user=secondary_user)
        api_client.force_authenticate(user=secondary_user)
        url = reverse(extend_deadline_viewname, args=[game.id])
        response = api_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_extend_deadline_non_member_forbidden(
        self, api_client, active_game_factory, secondary_user
    ):
        game = active_game_factory()
        api_client.force_authenticate(user=secondary_user)
        url = reverse(extend_deadline_viewname, args=[game.id])
        response = api_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_extend_deadline_unauthenticated(
        self, unauthenticated_client, active_game_factory
    ):
        game = active_game_factory()
        url = reverse(extend_deadline_viewname, args=[game.id])
        response = unauthenticated_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_extend_deadline_pending_game_forbidden(
        self, authenticated_client, pending_game_factory
    ):
        game = pending_game_factory()
        url = reverse(extend_deadline_viewname, args=[game.id])
        response = authenticated_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.django_db
    def test_extend_deadline_paused_game_returns_400(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        pause_url = reverse(pause_viewname, args=[game.id])
        authenticated_client.patch(pause_url)

        url = reverse(extend_deadline_viewname, args=[game.id])
        response = authenticated_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_extend_deadline_invalid_duration_returns_400(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        url = reverse(extend_deadline_viewname, args=[game.id])
        response = authenticated_client.patch(
            url, {"duration": "invalid_duration"}, format="json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_extend_deadline_missing_duration_returns_400(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        url = reverse(extend_deadline_viewname, args=[game.id])
        response = authenticated_client.patch(url, {}, format="json")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_extend_deadline_multiple_times(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        phase = game.current_phase
        original_deadline = phase.scheduled_resolution

        url = reverse(extend_deadline_viewname, args=[game.id])
        authenticated_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )
        authenticated_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )

        phase.refresh_from_db()
        expected_deadline = original_deadline + timedelta(hours=2)
        assert abs((phase.scheduled_resolution - expected_deadline).total_seconds()) < 1


pause_viewname = "game-pause"
unpause_viewname = "game-unpause"


class TestGamePauseNotification:

    @pytest.mark.django_db
    def test_pause_game_sends_notification(
        self,
        authenticated_client,
        active_game_factory,
        primary_user,
        mock_send_notification_to_users,
        mock_immediate_on_commit,
    ):
        game = active_game_factory()
        mock_send_notification_to_users.reset_mock()

        url = reverse(pause_viewname, args=[game.id])
        response = authenticated_client.patch(url)
        assert response.status_code == status.HTTP_200_OK

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args[1]
        assert call_kwargs["notification_type"] == "game_paused"
        assert "The game has been paused by the game creator" in call_kwargs["body"]
        assert f"({primary_user.profile.name})" in call_kwargs["body"]
        assert call_kwargs["data"]["game_id"] == str(game.id)

    @pytest.mark.django_db
    def test_pause_anonymous_game_omits_actor_identity(
        self,
        authenticated_client,
        active_game_factory,
        primary_user,
        mock_send_notification_to_users,
        mock_immediate_on_commit,
    ):
        game = active_game_factory()
        game.anonymous = True
        game.save()
        mock_send_notification_to_users.reset_mock()

        url = reverse(pause_viewname, args=[game.id])
        response = authenticated_client.patch(url)
        assert response.status_code == status.HTTP_200_OK

        mock_send_notification_to_users.assert_called_once()
        body = mock_send_notification_to_users.call_args[1]["body"]
        assert body == "The game has been paused by the game creator."
        assert primary_user.profile.name not in body


class TestGameUnpauseNotification:

    @pytest.mark.django_db
    def test_unpause_game_sends_notification(
        self,
        authenticated_client,
        active_game_factory,
        primary_user,
        mock_send_notification_to_users,
        mock_immediate_on_commit,
    ):
        game = active_game_factory()
        game.pause()
        game.save()
        mock_send_notification_to_users.reset_mock()

        url = reverse(unpause_viewname, args=[game.id])
        response = authenticated_client.patch(url)
        assert response.status_code == status.HTTP_200_OK

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args[1]
        assert call_kwargs["notification_type"] == "game_resumed"
        assert "The game has been resumed by the game creator" in call_kwargs["body"]
        assert f"({primary_user.profile.name})" in call_kwargs["body"]
        assert "The new deadline is" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_unpause_anonymous_game_omits_actor_identity(
        self,
        authenticated_client,
        active_game_factory,
        primary_user,
        mock_send_notification_to_users,
        mock_immediate_on_commit,
    ):
        game = active_game_factory()
        game.anonymous = True
        game.pause()
        game.save()
        mock_send_notification_to_users.reset_mock()

        url = reverse(unpause_viewname, args=[game.id])
        response = authenticated_client.patch(url)
        assert response.status_code == status.HTTP_200_OK

        mock_send_notification_to_users.assert_called_once()
        body = mock_send_notification_to_users.call_args[1]["body"]
        assert body.startswith(
            "The game has been resumed by the game creator. The new deadline is"
        )
        assert primary_user.profile.name not in body


class TestGameExtendDeadlineNotification:

    @pytest.mark.django_db
    def test_extend_deadline_sends_notification(
        self,
        authenticated_client,
        active_game_factory,
        primary_user,
        mock_send_notification_to_users,
        mock_immediate_on_commit,
    ):
        game = active_game_factory()
        mock_send_notification_to_users.reset_mock()

        url = reverse(extend_deadline_viewname, args=[game.id])
        response = authenticated_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )
        assert response.status_code == status.HTTP_200_OK

        mock_send_notification_to_users.assert_called_once()
        call_kwargs = mock_send_notification_to_users.call_args[1]
        assert call_kwargs["notification_type"] == "game_deadline_extended"
        assert (
            "The deadline has been extended by the game creator" in call_kwargs["body"]
        )
        assert f"({primary_user.profile.name})" in call_kwargs["body"]

    @pytest.mark.django_db
    def test_extend_deadline_anonymous_game_omits_actor_identity(
        self,
        authenticated_client,
        active_game_factory,
        primary_user,
        mock_send_notification_to_users,
        mock_immediate_on_commit,
    ):
        game = active_game_factory()
        game.anonymous = True
        game.save()
        mock_send_notification_to_users.reset_mock()

        url = reverse(extend_deadline_viewname, args=[game.id])
        response = authenticated_client.patch(
            url, {"duration": MovementPhaseDuration.ONE_HOUR}, format="json"
        )
        assert response.status_code == status.HTTP_200_OK

        mock_send_notification_to_users.assert_called_once()
        body = mock_send_notification_to_users.call_args[1]["body"]
        assert body.startswith(
            "The deadline has been extended by the game creator. The new deadline is"
        )
        assert primary_user.profile.name not in body


class TestGameNmrExtensions:

    @pytest.mark.django_db
    def test_create_game_with_nmr_extensions(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        response = authenticated_client.post(
            url,
            {
                "name": "Test Game",
                "variant_id": classical_variant.id,
                "movement_phase_duration": "24 hours",
                "private": False,
                "nmr_extensions_allowed": 2,
                "deadline_mode": DeadlineMode.DURATION,
            },
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["nmr_extensions_allowed"] == 2

    @pytest.mark.django_db
    def test_create_game_without_nmr_extensions_defaults_to_zero(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        response = authenticated_client.post(
            url,
            {
                "name": "Test Game",
                "variant_id": classical_variant.id,
                "movement_phase_duration": "24 hours",
                "private": False,
                "deadline_mode": DeadlineMode.DURATION,
            },
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED
        assert response.data["nmr_extensions_allowed"] == 0

    @pytest.mark.django_db
    def test_create_game_nmr_extensions_over_max_rejected(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        response = authenticated_client.post(
            url,
            {
                "name": "Test Game",
                "variant_id": classical_variant.id,
                "movement_phase_duration": "24 hours",
                "private": False,
                "nmr_extensions_allowed": 3,
                "deadline_mode": DeadlineMode.DURATION,
            },
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_create_game_nmr_extensions_negative_rejected(
        self, authenticated_client, classical_variant
    ):
        url = reverse(create_viewname)
        response = authenticated_client.post(
            url,
            {
                "name": "Test Game",
                "variant_id": classical_variant.id,
                "movement_phase_duration": "24 hours",
                "private": False,
                "nmr_extensions_allowed": -1,
                "deadline_mode": DeadlineMode.DURATION,
            },
            format="json",
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.django_db
    def test_game_start_initializes_member_extensions(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory(nmr_extensions_allowed=2)
        for member in game.members.all():
            assert member.nmr_extensions_remaining == 2

    @pytest.mark.django_db
    def test_game_start_with_zero_extensions(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory(nmr_extensions_allowed=0)
        for member in game.members.all():
            assert member.nmr_extensions_remaining == 0

    @pytest.mark.django_db
    def test_member_serializer_includes_extensions_remaining(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory(nmr_extensions_allowed=1)
        url = reverse(retrieve_viewname, args=[game.id])
        response = authenticated_client.get(url)
        assert response.status_code == status.HTTP_200_OK
        for member in response.data["members"]:
            assert "nmr_extensions_remaining" in member
            assert member["nmr_extensions_remaining"] == 1


class TestFixedTimeDeadlines:

    @pytest.mark.django_db
    def test_fixed_time_game_start_sets_scheduled_resolution(
        self, authenticated_client, fixed_deadline_game_factory
    ):
        game = fixed_deadline_game_factory()
        current_phase = game.current_phase
        assert current_phase.scheduled_resolution is not None
        local_deadline = current_phase.scheduled_resolution.astimezone(
            ZoneInfo("America/New_York")
        )
        assert local_deadline.hour == 21
        assert local_deadline.minute == 0

    @pytest.mark.django_db
    def test_fixed_time_game_with_custom_time(
        self, authenticated_client, fixed_deadline_game_factory
    ):
        game = fixed_deadline_game_factory(target_time=time(15, 30))
        current_phase = game.current_phase
        local_deadline = current_phase.scheduled_resolution.astimezone(
            ZoneInfo("America/New_York")
        )
        assert local_deadline.hour == 15
        assert local_deadline.minute == 30

    @pytest.mark.django_db
    def test_fixed_time_game_with_hourly_frequency(
        self, authenticated_client, fixed_deadline_game_factory
    ):
        game = fixed_deadline_game_factory(movement_frequency=PhaseFrequency.HOURLY)
        current_phase = game.current_phase
        assert current_phase.scheduled_resolution is not None
        assert current_phase.scheduled_resolution.minute == 0

    @pytest.mark.django_db
    def test_fixed_time_game_respects_timezone(
        self, authenticated_client, fixed_deadline_game_factory
    ):
        game = fixed_deadline_game_factory(timezone_name="Europe/London")
        current_phase = game.current_phase
        local_deadline = current_phase.scheduled_resolution.astimezone(
            ZoneInfo("Europe/London")
        )
        assert local_deadline.hour == 21

    @pytest.mark.django_db
    def test_duration_mode_game_still_works(
        self, authenticated_client, active_game_factory
    ):
        game = active_game_factory()
        current_phase = game.current_phase
        assert current_phase.scheduled_resolution is not None
        expected = timezone.now() + timedelta(hours=24)
        diff = abs((current_phase.scheduled_resolution - expected).total_seconds())
        assert diff < 60

    @pytest.mark.django_db
    def test_get_scheduled_resolution_returns_none_for_sandbox(
        self, db, classical_variant
    ):
        game = Game.objects.create_from_template(
            classical_variant,
            name="Sandbox Game",
            movement_phase_duration=None,
            deadline_mode=DeadlineMode.DURATION,
        )
        result = game.get_scheduled_resolution("Movement")
        assert result is None

    @pytest.mark.django_db
    def test_get_phase_frequency_returns_movement_for_movement_phase(
        self, db, classical_variant
    ):
        game = Game.objects.create_from_template(
            classical_variant,
            name="Fixed Time Game",
            deadline_mode=DeadlineMode.FIXED_TIME,
            movement_frequency=PhaseFrequency.DAILY,
            retreat_frequency=PhaseFrequency.WEEKLY,
        )
        assert game.get_phase_frequency(PhaseType.MOVEMENT) == PhaseFrequency.DAILY

    @pytest.mark.django_db
    def test_get_phase_frequency_returns_retreat_for_retreat_phase(
        self, db, classical_variant
    ):
        game = Game.objects.create_from_template(
            classical_variant,
            name="Fixed Time Game",
            deadline_mode=DeadlineMode.FIXED_TIME,
            movement_frequency=PhaseFrequency.DAILY,
            retreat_frequency=PhaseFrequency.WEEKLY,
        )
        assert game.get_phase_frequency(PhaseType.RETREAT) == PhaseFrequency.WEEKLY

    @pytest.mark.django_db
    def test_get_phase_frequency_falls_back_to_movement_for_retreat(
        self, db, classical_variant
    ):
        game = Game.objects.create_from_template(
            classical_variant,
            name="Fixed Time Game",
            deadline_mode=DeadlineMode.FIXED_TIME,
            movement_frequency=PhaseFrequency.DAILY,
            retreat_frequency=None,
        )
        assert game.get_phase_frequency(PhaseType.RETREAT) == PhaseFrequency.DAILY


class TestCreateSandboxManagerMethod:

    @pytest.mark.django_db
    def test_creates_active_sandbox_game_with_members(
        self, primary_user, classical_variant, adjudication_data_classical
    ):
        with patch.object(
            adjudication_service, "start", return_value=adjudication_data_classical
        ):
            game = Game.objects.create_sandbox(
                user=primary_user,
                name="Test Sandbox",
                variant=classical_variant,
            )

        assert game.sandbox is True
        assert game.private is True
        assert game.status == GameStatus.ACTIVE
        assert game.movement_phase_duration is None
        assert game.name == "Test Sandbox"
        assert game.variant == classical_variant

        nation_count = classical_variant.nations.count()
        assert game.members.count() == nation_count
        assert all(m.user == primary_user for m in game.members.all())
        assert all(m.nation is not None for m in game.members.all())

    @pytest.mark.django_db
    def test_accepts_custom_parameters(
        self, primary_user, italy_vs_germany_variant, adjudication_data_italy_vs_germany
    ):
        with patch.object(
            adjudication_service,
            "start",
            return_value=adjudication_data_italy_vs_germany,
        ):
            game = Game.objects.create_sandbox(
                user=primary_user,
                name="Custom Sandbox",
                variant=italy_vs_germany_variant,
                anonymous=True,
            )

        assert game.name == "Custom Sandbox"
        assert game.variant == italy_vs_germany_variant
        assert game.anonymous is True
        assert game.members.count() == italy_vs_germany_variant.nations.count()

    @pytest.mark.django_db
    def test_creates_phase_states_for_all_members(
        self, primary_user, classical_variant, adjudication_data_classical
    ):
        with patch.object(
            adjudication_service, "start", return_value=adjudication_data_classical
        ):
            game = Game.objects.create_sandbox(
                user=primary_user,
                name="Phase State Test",
                variant=classical_variant,
            )

        current_phase = game.phases.first()
        assert current_phase.status == PhaseStatus.ACTIVE
        assert current_phase.phase_states.count() == classical_variant.nations.count()


class TestGameFindSimilarView:

    @pytest.mark.django_db
    def test_unauthenticated(self, unauthenticated_client, classical_variant):
        url = reverse(find_similar_viewname)
        response = unauthenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_no_match_returns_null(self, authenticated_client, classical_variant):
        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_missing_variant_returns_null(self, authenticated_client):
        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url, {"movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS}
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_missing_duration_returns_null(
        self, authenticated_client, classical_variant
    ):
        url = reverse(find_similar_viewname)
        response = authenticated_client.get(url, {"variant": classical_variant.id})
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_returns_matching_game(
        self,
        authenticated_client,
        secondary_user,
        classical_variant,
        base_pending_phase,
    ):
        match = Game.objects.create(
            name="Match",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(match)
        match.members.create(user=secondary_user)

        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data["game"]["id"] == match.id

    @pytest.mark.django_db
    def test_picks_smallest_slots_remaining(
        self,
        authenticated_client,
        secondary_user,
        tertiary_user,
        classical_variant,
        base_pending_phase,
    ):
        less_ready = Game.objects.create(
            name="Less Ready",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(less_ready)
        less_ready.members.create(user=secondary_user)

        most_ready = Game.objects.create(
            name="Most Ready",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(most_ready)
        most_ready.members.create(user=secondary_user)
        most_ready.members.create(user=tertiary_user)

        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data["game"]["id"] == most_ready.id

    @pytest.mark.django_db
    def test_tie_break_by_created_at_desc(
        self,
        authenticated_client,
        secondary_user,
        classical_variant,
        base_pending_phase,
    ):
        older = Game.objects.create(
            name="Older",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(older)
        older.members.create(user=secondary_user)
        Game.objects.filter(pk=older.pk).update(
            created_at=timezone.now() - timedelta(days=2)
        )

        newer = Game.objects.create(
            name="Newer",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(newer)
        newer.members.create(user=secondary_user)

        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data["game"]["id"] == newer.id

    @pytest.mark.django_db
    def test_excludes_private_game(
        self,
        authenticated_client,
        secondary_user,
        classical_variant,
        base_pending_phase,
    ):
        game = Game.objects.create(
            name="Private",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            private=True,
        )
        base_pending_phase(game)
        game.members.create(user=secondary_user)

        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_excludes_sandbox_game(
        self,
        authenticated_client,
        secondary_user,
        classical_variant,
        base_pending_phase,
    ):
        game = Game.objects.create(
            name="Sandbox",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            sandbox=True,
        )
        base_pending_phase(game)
        game.members.create(user=secondary_user)

        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_excludes_non_pending_game(
        self,
        authenticated_client,
        secondary_user,
        classical_variant,
        base_pending_phase,
    ):
        game = Game.objects.create(
            name="Active",
            variant=classical_variant,
            status=GameStatus.ACTIVE,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(game)
        game.members.create(user=secondary_user)

        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_excludes_different_variant(
        self,
        authenticated_client,
        secondary_user,
        classical_variant,
        italy_vs_germany_variant,
        base_pending_phase,
    ):
        game = Game.objects.create(
            name="Wrong Variant",
            variant=italy_vs_germany_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(game)
        game.members.create(user=secondary_user)

        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_excludes_different_duration(
        self,
        authenticated_client,
        secondary_user,
        classical_variant,
        base_pending_phase,
    ):
        game = Game.objects.create(
            name="Wrong Duration",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWELVE_HOURS,
        )
        base_pending_phase(game)
        game.members.create(user=secondary_user)

        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_excludes_game_user_is_member_of(
        self, authenticated_client, primary_user, classical_variant, base_pending_phase
    ):
        game = Game.objects.create(
            name="Already Joined",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(game)
        game.members.create(user=primary_user)

        url = reverse(find_similar_viewname)
        response = authenticated_client.get(
            url,
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_includes_game_user_left(
        self, authenticated_client, primary_user, classical_variant, base_pending_phase
    ):
        game = Game.objects.create(
            name="Left",
            variant=classical_variant,
            status=GameStatus.PENDING,
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
        )
        base_pending_phase(game)
        game.members.create(user=primary_user, left_at=timezone.now())

        response = authenticated_client.get(
            reverse(find_similar_viewname),
            {
                "variant": classical_variant.id,
                "movement_phase_duration": MovementPhaseDuration.TWENTY_FOUR_HOURS,
            },
        )
        assert response.data["game"]["id"] == game.id


def fixed_time_fields(frequency):
    return {
        "deadline_mode": DeadlineMode.FIXED_TIME,
        "movement_frequency": frequency,
        "fixed_deadline_time": time(12, 0),
        "fixed_deadline_timezone": "UTC",
    }


class TestGameFastestView:

    @pytest.mark.django_db
    def test_unauthenticated(self, unauthenticated_client):
        response = unauthenticated_client.get(reverse(fastest_viewname))
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_no_games_returns_null(self, authenticated_client):
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_returns_daily_duration_game(
        self, authenticated_client, pending_game_with_players
    ):
        game = pending_game_with_players()
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.status_code == status.HTTP_200_OK
        assert response.data["game"]["id"] == game.id

    @pytest.mark.django_db
    def test_returns_longer_duration_game(
        self, authenticated_client, pending_game_with_players
    ):
        game = pending_game_with_players(
            movement_phase_duration=MovementPhaseDuration.ONE_WEEK
        )
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data["game"]["id"] == game.id

    @pytest.mark.django_db
    def test_excludes_short_duration_game(
        self, authenticated_client, pending_game_with_players
    ):
        pending_game_with_players(
            movement_phase_duration=MovementPhaseDuration.TWELVE_HOURS
        )
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data == {"game": None}

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "frequency",
        [PhaseFrequency.DAILY, PhaseFrequency.EVERY_2_DAYS, PhaseFrequency.WEEKLY],
    )
    def test_returns_daily_or_slower_fixed_time_game(
        self, authenticated_client, pending_game_with_players, frequency
    ):
        game = pending_game_with_players(**fixed_time_fields(frequency))
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data["game"]["id"] == game.id

    @pytest.mark.django_db
    def test_excludes_hourly_fixed_time_game(
        self, authenticated_client, pending_game_with_players
    ):
        pending_game_with_players(
            movement_phase_duration=MovementPhaseDuration.TWENTY_FOUR_HOURS,
            **fixed_time_fields(PhaseFrequency.HOURLY),
        )
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_ignores_short_retreat_phase(
        self, authenticated_client, pending_game_with_players
    ):
        game = pending_game_with_players(
            retreat_phase_duration=MovementPhaseDuration.ONE_HOUR
        )
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data["game"]["id"] == game.id

    @pytest.mark.django_db
    def test_excludes_game_with_fewer_than_three_players(
        self, authenticated_client, pending_game_with_players
    ):
        pending_game_with_players(player_count=2)
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_game_master_does_not_count_as_player(
        self, authenticated_client, pending_game_with_players, tertiary_user
    ):
        game = pending_game_with_players(player_count=2, game_master=tertiary_user)
        game.members.create(user=tertiary_user, kind=MemberKind.GAME_MASTER)
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_excludes_game_user_is_in(
        self, authenticated_client, pending_game_with_players, primary_user
    ):
        game = pending_game_with_players()
        game.members.create(user=primary_user)
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_includes_game_user_left(
        self, authenticated_client, pending_game_with_players, primary_user
    ):
        game = pending_game_with_players()
        game.members.create(user=primary_user, left_at=timezone.now())
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data["game"]["id"] == game.id

    @pytest.mark.django_db
    def test_does_not_count_left_members_toward_minimum(
        self, authenticated_client, pending_game_with_players, user_factory
    ):
        game = pending_game_with_players(player_count=2)
        game.members.create(user=user_factory(), left_at=timezone.now())
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_excludes_private_game(
        self, authenticated_client, pending_game_with_players
    ):
        pending_game_with_players(private=True)
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_excludes_sandbox_game(
        self, authenticated_client, pending_game_with_players
    ):
        pending_game_with_players(sandbox=True)
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_excludes_non_pending_game(
        self, authenticated_client, pending_game_with_players
    ):
        pending_game_with_players(status=GameStatus.ACTIVE)
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data == {"game": None}

    @pytest.mark.django_db
    def test_returns_game_user_lacks_commitment_for(
        self, authenticated_client, pending_game_with_players
    ):
        game = pending_game_with_players(
            commitment_requirement=CommitmentRequirement.COMMITTED
        )
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data["game"]["id"] == game.id

    @pytest.mark.django_db
    def test_picks_fewest_slots_remaining(
        self, authenticated_client, pending_game_with_players
    ):
        pending_game_with_players(player_count=3)
        most_ready = pending_game_with_players(player_count=5)
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data["game"]["id"] == most_ready.id

    @pytest.mark.django_db
    def test_skips_short_game_closer_to_starting(
        self, authenticated_client, pending_game_with_players
    ):
        pending_game_with_players(
            player_count=6, movement_phase_duration=MovementPhaseDuration.ONE_HOUR
        )
        long_game = pending_game_with_players(player_count=3)
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data["game"]["id"] == long_game.id

    @pytest.mark.django_db
    def test_tie_break_by_created_at_desc(
        self, authenticated_client, pending_game_with_players
    ):
        older = pending_game_with_players()
        Game.objects.filter(pk=older.pk).update(
            created_at=timezone.now() - timedelta(days=2)
        )
        newer = pending_game_with_players()
        response = authenticated_client.get(reverse(fastest_viewname))
        assert response.data["game"]["id"] == newer.id

    @pytest.mark.django_db
    def test_query_count_does_not_scale_with_skipped_games(
        self, authenticated_client, pending_game_with_players
    ):
        def query_count():
            with CaptureQueriesContext(connection) as context:
                authenticated_client.get(reverse(fastest_viewname))
            return len(context.captured_queries)

        pending_game_with_players()
        pending_game_with_players(
            player_count=5, movement_phase_duration=MovementPhaseDuration.ONE_HOUR
        )
        baseline = query_count()

        for _ in range(3):
            pending_game_with_players(
                player_count=5, movement_phase_duration=MovementPhaseDuration.ONE_HOUR
            )

        assert query_count() == baseline


@pytest.mark.django_db
class TestSeedStagingCommand:
    @pytest.fixture
    def staging(self, settings):
        settings.DEBUG = False
        settings.ENVIRONMENT = "staging"

    def _seed(self, *args):
        call_command("seed_staging", *args, stdout=StringIO())

    def _games_by_name(self, client, query):
        response = client.get(f"{reverse(list_viewname)}?{query}&page_size=100")
        assert response.status_code == status.HTTP_200_OK
        return {game["name"]: game for game in response.data["results"]}

    def _current_member(self, game):
        return next(member for member in game["members"] if member["is_current_user"])

    def _mustered_user_ids(self, game):
        members = Member.objects.filter(game_id=game["id"], mustered_at__isnull=False)
        return set(members.values_list("user_id", flat=True))

    def test_refuses_to_run_outside_staging(self, settings):
        settings.DEBUG = False
        settings.ENVIRONMENT = "production"

        with pytest.raises(CommandError):
            self._seed()

        assert not AuthUser.objects.filter(email=TESTER_EMAIL).exists()

    def test_skip_if_seeded_leaves_existing_tester_untouched(
        self, staging, authenticated_client_factory
    ):
        tester = AuthUser.objects.create(email=TESTER_EMAIL, username="test-user")
        UserProfile.objects.create(user=tester, name="Existing")

        self._seed("--skip-if-seeded")

        response = authenticated_client_factory(tester).get(
            f"{reverse(list_viewname)}?mine=true"
        )
        assert response.data["results"] == []

    def test_reseeding_replaces_previously_seeded_games(
        self, staging, authenticated_client_factory
    ):
        self._seed()
        self._seed()

        client = authenticated_client_factory(AuthUser.objects.get(email=TESTER_EMAIL))
        response = client.get(f"{reverse(list_viewname)}?mine=true&page_size=100")
        assert response.data["count"] == 24

    def test_seeds_loginable_tester_with_games_in_each_state(
        self, staging, authenticated_client_factory, unauthenticated_client
    ):
        self._seed()

        tester = AuthUser.objects.get(email=TESTER_EMAIL)
        client = authenticated_client_factory(tester)
        finished = self._games_by_name(client, "mine=true&status=completed,abandoned")
        active = self._games_by_name(client, "mine=true&status=active")
        pending = self._games_by_name(client, "mine=true&status=pending")
        mustering = self._games_by_name(client, "mine=true&status=mustering")
        spectating = self._games_by_name(client, "status=active")
        joinable = self._games_by_name(client, "can_join=true")

        login = unauthenticated_client.post(
            reverse("email-login"),
            {"email": TESTER_EMAIL, "password": "password"},
            format="json",
        )
        assert login.status_code == status.HTTP_201_CREATED
        profile = client.get(reverse("user-profile"))
        assert profile.data["can_create_committed_game"]
        assert (
            len(finished),
            len(active),
            len(pending),
            len(mustering),
            len(joinable),
        ) == (4, 14, 3, 3, 3)

        won = finished["Finished: you won solo"]
        assert won["victory"]["type"] == "solo"
        assert won["victory"]["members"][0]["is_current_user"]

        lost = finished["Finished: another player won solo"]
        assert lost["victory"]["type"] == "solo"
        assert not lost["victory"]["members"][0]["is_current_user"]

        draw = finished["Finished: five-way draw"]
        assert draw["victory"]["type"] == "draw"
        assert len(draw["victory"]["members"]) == 5

        assert finished["Finished: abandoned"]["status"] == GameStatus.ABANDONED

        assert active["Active: you are in civil disorder"]["member_status"] == [
            "civil_disorder",
            "nmr",
        ]
        assert active["Active: you missed the last deadline"]["member_status"] == [
            "nmr"
        ]

        players_in_disorder = active["Active: players in civil disorder"]["members"]
        assert [
            member["name"] for member in players_in_disorder if member["civil_disorder"]
        ] == ["Bruno Keller"]
        assert "Gustav Lind" in [member["name"] for member in players_in_disorder]

        replaceable = spectating["Active: take over an abandoned seat"]["members"]
        assert not any(member["is_current_user"] for member in replaceable)
        assert [member["name"] for member in replaceable if member["replaceable"]] == [
            "Dmitri Volkov"
        ]

        assert self._current_member(active["Active: you were eliminated"])["eliminated"]

        retreat = active["Active: retreat phase"]
        assert retreat["current_phase"]["type"] == PhaseType.RETREAT
        assert retreat["order_status"] == "orders_required"

        adjustment = active["Active: adjustment phase"]
        assert adjustment["current_phase"]["type"] == PhaseType.ADJUSTMENT
        assert adjustment["order_status"] == "orders_required"

        mid_game = active["Active: mid-game with messages"]
        assert (
            mid_game["current_phase"]["season"],
            mid_game["current_phase"]["year"],
        ) == ("Fall", 1902)
        assert mid_game["total_unread_message_count"] == 4
        assert mid_game["nmr_extensions_allowed"] == 2

        proposals = client.get(
            reverse("draw-proposal-list", args=[active["Active: draw proposed"]["id"]])
        ).data
        assert sorted(
            (proposal["status"], proposal["my_vote"]["accepted"])
            for proposal in proposals
        ) == [
            ("pending", None),
            ("rejected", None),
        ]

        orders_required = active["Active: orders required"]
        assert orders_required["order_status"] == "orders_required"
        assert [
            member["name"] for member in orders_required["members"] if member["is_bot"]
        ] == ["Staging Bot"]
        assert (
            active["Active: orders not confirmed"]["order_status"]
            == "orders_not_confirmed"
        )
        assert active["Active: orders not confirmed"]["anonymous"]
        assert active["Active: orders confirmed"]["order_status"] == "orders_submitted"
        assert active["Active: orders confirmed"]["press_type"] == PressType.NO_PRESS
        assert active["Active: paused"]["is_paused"]
        assert active["Sandbox: practice game"]["sandbox"]

        not_confirmed = mustering["Mustering: you have not confirmed"]
        assert tester.id not in self._mustered_user_ids(not_confirmed)
        assert len(self._mustered_user_ids(not_confirmed)) == 3

        confirmed = mustering["Mustering: waiting for other players"]
        assert tester.id in self._mustered_user_ids(confirmed)
        assert len(self._mustered_user_ids(confirmed)) == 5

        last_seat = mustering["Mustering: yours is the last seat to confirm"]
        assert tester.id not in self._mustered_user_ids(last_seat)
        assert len(self._mustered_user_ids(last_seat)) == 6

        waiting = self._current_member(pending["Pending: waiting for players"])
        assert waiting["nation_preference_ids"] == ["france", "england", "germany"]
        assert (
            pending["Pending: you are the game master"]["game_master"]["name"]
            == "Staging Tester"
        )
        assert pending["Pending: joined another player's game"]["can_leave"]

        assert len(joinable["Open: one seat left"]["members"]) == 6
        assert (
            joinable["Open: committed players only"]["commitment_requirement"]
            == CommitmentRequirement.COMMITTED
        )
        assert (
            joinable["Open: gunboat Italy vs Germany"]["variant_id"]
            == "italy-vs-germany"
        )

    def test_seeds_moderator_tester_with_reports_in_every_state(
        self, staging, authenticated_client_factory
    ):
        self._seed()

        tester = AuthUser.objects.get(email=TESTER_EMAIL)
        client = authenticated_client_factory(tester)
        queue = {
            report_status: client.get(
                reverse("moderation-report-list"), {"status": report_status}
            ).data
            for report_status in ("pending", "approved", "rejected")
        }
        tester_game_ids = set(
            Member.objects.filter(user=tester).values_list("game_id", flat=True)
        )
        anonymous_game_ids = set(
            Game.objects.filter(anonymous=True).values_list("id", flat=True)
        )

        assert client.get(reverse("user-profile")).data["is_moderator"]
        assert (
            len(queue["pending"]),
            len(queue["approved"]),
            len(queue["rejected"]),
        ) == (5, 1, 1)
        assert len({row["reason"] for row in queue["pending"]}) >= 3
        created = [row["created_at"] for row in queue["pending"]]
        assert created == sorted(created)
        assert len(set(created)) == len(created)
        rows = [row for rows in queue.values() for row in rows]
        assert [row["game_id"] in tester_game_ids for row in rows].count(True) == 1
        assert [row["game_id"] in anonymous_game_ids for row in rows].count(True) == 1
        assert set(
            ReportReview.objects.values_list("reviewed_by_id", flat=True)
        ) == {tester.id}
        assert all(
            row["review"]["note"] for row in queue["approved"] + queue["rejected"]
        )

    def test_every_seeded_deadline_is_at_least_two_weeks_away(self, staging):
        self._seed()

        horizon = timezone.now() + timedelta(days=13)
        games = Game.objects.exclude(
            status__in=[GameStatus.COMPLETED, GameStatus.ABANDONED]
        ).exclude(sandbox=True)
        assert games.count() > 0
        for game in games:
            assert game.deadline_mode == DeadlineMode.DURATION, game.name
            assert (
                game.get_effective_phase_duration_seconds(PhaseType.MOVEMENT)
                >= 14 * 24 * 60 * 60
            ), game.name
            if game.muster_deadline:
                assert game.muster_deadline > horizon, game.name
        phases = Phase.objects.filter(
            status=PhaseStatus.ACTIVE, scheduled_resolution__isnull=False
        )
        assert phases.count() > 0
        assert not phases.filter(scheduled_resolution__lte=horizon).exists()


@pytest.mark.django_db
class TestResetStagingGuard:
    @pytest.mark.parametrize("debug", [True, False])
    @pytest.mark.parametrize("environment", ["development", "production"])
    def test_refuses_to_run_outside_staging(self, settings, debug, environment):
        settings.DEBUG = debug
        settings.ENVIRONMENT = environment
        AuthUser.objects.create(email="survivor@example.com", username="survivor")

        with pytest.raises(CommandError):
            call_command("reset_staging", stdout=StringIO())

        assert AuthUser.objects.filter(email="survivor@example.com").exists()


class TestResetStaging:
    @pytest.fixture
    def scratch_database(self, django_db_blocker):
        with django_db_blocker.unblock():
            settings_dict = dict(connection.settings_dict)
        name = f"{settings_dict['NAME']}_reset_scratch"
        parameters = {
            "dbname": settings_dict["NAME"],
            "user": settings_dict["USER"],
            "password": settings_dict["PASSWORD"],
            "host": settings_dict["HOST"],
            "port": settings_dict["PORT"],
        }
        parameters = {key: value for key, value in parameters.items() if value}

        def connect(dbname):
            return psycopg.connect(**{**parameters, "dbname": dbname}, autocommit=True)

        with connect(settings_dict["NAME"]) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
            admin.execute(f'CREATE DATABASE "{name}"')
        connections.databases["reset_scratch"] = {**settings_dict, "NAME": name}
        yield lambda: connect(name)
        connections["reset_scratch"].close()
        del connections.databases["reset_scratch"]
        del connections["reset_scratch"]
        with connect(settings_dict["NAME"]) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')

    def _reset(self):
        call_command("reset_staging", "--database=reset_scratch", stdout=StringIO())

    def _tables(self, connect):
        with connect() as scratch:
            return scratch.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()

    def test_drops_everything_in_the_public_schema(
        self, settings, scratch_database, django_db_blocker
    ):
        settings.ENVIRONMENT = "staging"
        with scratch_database() as scratch:
            scratch.execute("CREATE TABLE leftover (id integer)")
        assert self._tables(scratch_database) == [("leftover",)]

        with django_db_blocker.unblock():
            self._reset()

        assert self._tables(scratch_database) == []

    def test_is_safe_on_an_empty_database(
        self, settings, scratch_database, django_db_blocker
    ):
        settings.ENVIRONMENT = "staging"

        with django_db_blocker.unblock():
            self._reset()
            self._reset()

        assert self._tables(scratch_database) == []

    def test_terminates_other_connections(
        self, settings, scratch_database, django_db_blocker
    ):
        settings.ENVIRONMENT = "staging"
        with scratch_database() as bystander:
            with django_db_blocker.unblock():
                self._reset()

            with pytest.raises(psycopg.OperationalError):
                bystander.execute("SELECT 1")


my_games_current_viewname = "my-games-current"


def my_games_sections(response):
    return [
        (section["key"], [game["id"] for game in section["games"]])
        for section in response.data["sections"]
    ]


def my_game(response, game_id):
    return next(
        game
        for section in response.data["sections"]
        for game in section["games"]
        if game["id"] == game_id
    )


def my_game_section(response, game_id):
    return next(
        section["key"]
        for section in response.data["sections"]
        if any(game["id"] == game_id for game in section["games"])
    )


@pytest.mark.usefixtures("primary_user_without_sandbox_games")
class TestMyGamesCurrentView:

    @pytest.mark.django_db
    def test_my_games_current_requires_authentication(self, unauthenticated_client):
        response = unauthenticated_client.get(reverse(my_games_current_viewname))
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_my_games_current_returns_empty_sections_without_games(
        self, authenticated_client
    ):
        response = authenticated_client.get(reverse(my_games_current_viewname))
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"sections": []}

    @pytest.mark.django_db
    def test_my_games_current_only_includes_games_with_a_member_row(
        self, authenticated_client, my_game_factory, primary_user, secondary_user
    ):
        mine = my_game_factory()
        my_game_factory(user=secondary_user)
        game_master_without_member_row = my_game_factory(user=secondary_user)
        game_master_without_member_row.game_master = primary_user
        game_master_without_member_row.save(update_fields=["game_master"])

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (MyGamesSection.NEEDS_ATTENTION, [mine.id])
        ]

    @pytest.mark.django_db
    def test_my_games_current_includes_the_current_phase_board(
        self,
        authenticated_client,
        game_with_phase_history_factory,
        classical_england_nation,
        classical_edinburgh_province,
    ):
        game = game_with_phase_history_factory(phase_count=3)

        response = authenticated_client.get(reverse(my_games_current_viewname))

        current_phase = my_game(response, game.id)["current_phase"]
        assert current_phase["id"] == game.phases.order_by("ordinal").last().id
        assert current_phase["units"] == [
            {
                "type": UnitType.FLEET,
                "nation": {"name": classical_england_nation.name},
                "province": {"id": classical_edinburgh_province.province_id},
                "dislodged": False,
            }
        ]
        assert current_phase["supply_centers"] == [
            {
                "nation": {"name": classical_england_nation.name},
                "province": {"id": classical_edinburgh_province.province_id},
            }
        ]

    @pytest.mark.django_db
    def test_my_games_current_does_not_read_the_commitment_ledger(
        self, authenticated_client, my_game_factory, primary_user
    ):
        game = my_game_factory()
        CommitmentEntry.objects.create(
            member=game.members.get(user=primary_user), kind=CommitmentEvent.SUBMITTED
        )

        with CaptureQueriesContext(connection) as queries:
            response = authenticated_client.get(reverse(my_games_current_viewname))

        assert response.status_code == status.HTTP_200_OK
        assert not [
            query for query in queries if CommitmentEntry._meta.db_table in query["sql"]
        ]

    @pytest.mark.django_db
    def test_my_games_current_places_sandbox_game_in_sandbox(
        self, authenticated_client, sandbox_game_factory
    ):
        game = sandbox_game_factory()

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.SANDBOX
        assert my_game(response, game.id)["state"]["kind"] == MyGameStateKind.SANDBOX
        assert my_game(response, game.id)["nation"] is None

    @pytest.mark.django_db
    def test_my_games_current_lists_sandbox_game_once_despite_several_member_rows(
        self, authenticated_client, sandbox_game_factory, primary_user
    ):
        game = sandbox_game_factory()
        game.members.create(user=primary_user, sandbox=True)

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [(MyGamesSection.SANDBOX, [game.id])]

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "status,paused,kind",
        [
            (GameStatus.PENDING, False, MyGameStateKind.WAITING_FOR_PLAYERS),
            (GameStatus.MUSTERING, False, MyGameStateKind.MUSTERING),
            (GameStatus.ACTIVE, True, MyGameStateKind.PAUSED),
            (GameStatus.ACTIVE, False, MyGameStateKind.RESOLVING),
        ],
    )
    def test_my_games_current_places_game_master_game_in_managing(
        self, authenticated_client, my_game_factory, status, paused, kind
    ):
        game = my_game_factory(
            status=status,
            seat={"kind": MemberKind.GAME_MASTER},
            paused_at=timezone.now() if paused else None,
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.MANAGING
        assert my_game(response, game.id)["state"]["kind"] == kind

    @pytest.mark.django_db
    def test_my_games_current_places_pending_game_in_pending(
        self, authenticated_client, my_game_factory, member_factory
    ):
        game = my_game_factory(status=GameStatus.PENDING)
        member_factory(game=game, nation=None)

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.PENDING
        assert (
            my_game(response, game.id)["state"]["kind"]
            == MyGameStateKind.WAITING_FOR_PLAYERS
        )
        assert my_game(response, game.id)["seats"] == {"filled": 2, "total": 7}

    @pytest.mark.django_db
    def test_my_games_current_asks_unmustered_player_to_confirm_seat(
        self, authenticated_client, my_game_factory, member_factory
    ):
        game = my_game_factory(
            status=GameStatus.MUSTERING,
            muster_deadline=timezone.now() + timedelta(hours=4),
        )
        member_factory(game=game, nation=None, mustered_at=timezone.now())

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.NEEDS_ATTENTION
        assert (
            my_game(response, game.id)["state"]["kind"] == MyGameStateKind.CONFIRM_SEAT
        )
        assert my_game(response, game.id)["seats"] == {"filled": 1, "total": 7}

    @pytest.mark.django_db
    def test_my_games_current_places_mustered_player_in_mustering(
        self, authenticated_client, my_game_factory
    ):
        game = my_game_factory(
            status=GameStatus.MUSTERING, seat={"mustered_at": timezone.now()}
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.MUSTERING
        assert (
            my_game(response, game.id)["state"]["kind"]
            == MyGameStateKind.SEAT_CONFIRMED
        )

    @pytest.mark.django_db
    def test_my_games_current_treats_bot_seat_as_confirmed(
        self, authenticated_client_factory, my_game_factory, bot_user
    ):
        game = my_game_factory(status=GameStatus.MUSTERING, user=bot_user)

        response = authenticated_client_factory(bot_user).get(
            reverse(my_games_current_viewname)
        )

        assert my_game_section(response, game.id) == MyGamesSection.MUSTERING
        assert (
            my_game(response, game.id)["state"]["kind"]
            == MyGameStateKind.SEAT_CONFIRMED
        )

    @pytest.mark.django_db
    def test_my_games_current_places_paused_game_in_active(
        self, authenticated_client, my_game_factory
    ):
        game = my_game_factory(paused_at=timezone.now())

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.ACTIVE
        assert my_game(response, game.id)["state"]["kind"] == MyGameStateKind.PAUSED

    @pytest.mark.django_db
    def test_my_games_current_asks_player_without_orders_to_submit_orders(
        self, authenticated_client, my_game_factory, classical_england_nation
    ):
        game = my_game_factory()

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.NEEDS_ATTENTION
        assert (
            my_game(response, game.id)["state"]["kind"] == MyGameStateKind.SUBMIT_ORDERS
        )
        assert my_game(response, game.id)["nation"] == classical_england_nation.name

    @pytest.mark.django_db
    def test_my_games_current_asks_player_with_pending_draw_vote_to_vote(
        self,
        authenticated_client,
        my_game_factory,
        member_factory,
        draw_proposal_factory,
    ):
        game = my_game_factory(has_possible_orders=False)
        draw_proposal_factory(
            game=game, created_by=member_factory(game=game), phase=game.current_phase
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.NEEDS_ATTENTION
        assert (
            my_game(response, game.id)["state"]["kind"] == MyGameStateKind.VOTE_ON_DRAW
        )

    @pytest.mark.django_db
    def test_my_games_current_ignores_rejected_and_cancelled_draw_proposals(
        self,
        authenticated_client,
        my_game_factory,
        member_factory,
        draw_proposal_factory,
    ):
        game = my_game_factory(has_possible_orders=False)
        draw_proposal_factory(
            game=game,
            created_by=member_factory(game=game),
            phase=game.current_phase,
            cancelled_at=timezone.now(),
        )
        rejected = draw_proposal_factory(
            game=game, created_by=member_factory(game=game), phase=game.current_phase
        )
        rejected.votes.exclude(member__user=game.members.first().user).update(
            accepted=False
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game(response, game.id)["state"]["kind"] == MyGameStateKind.RESOLVING

    @pytest.mark.django_db
    def test_my_games_current_shows_submit_orders_before_draw_vote(
        self,
        authenticated_client,
        my_game_factory,
        member_factory,
        draw_proposal_factory,
    ):
        game = my_game_factory()
        draw_proposal_factory(
            game=game, created_by=member_factory(game=game), phase=game.current_phase
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))
        assert (
            my_game(response, game.id)["state"]["kind"] == MyGameStateKind.SUBMIT_ORDERS
        )

        game.current_phase.phase_states.get(
            member__user=game.members.first().user
        ).orders.create()

        response = authenticated_client.get(reverse(my_games_current_viewname))
        assert (
            my_game(response, game.id)["state"]["kind"] == MyGameStateKind.VOTE_ON_DRAW
        )

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "deadline_mode", [DeadlineMode.DURATION, DeadlineMode.FIXED_TIME]
    )
    def test_my_games_current_places_unconfirmed_orders_in_active(
        self, authenticated_client, my_game_factory, deadline_mode
    ):
        game = my_game_factory(orders=1, deadline_mode=deadline_mode)

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.ACTIVE
        assert (
            my_game(response, game.id)["state"]["kind"]
            == MyGameStateKind.ORDERS_UNCONFIRMED
        )

    @pytest.mark.django_db
    def test_my_games_current_places_confirmed_orders_in_active(
        self, authenticated_client, my_game_factory
    ):
        game = my_game_factory(orders=1, orders_confirmed=True)

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.ACTIVE
        assert (
            my_game(response, game.id)["state"]["kind"]
            == MyGameStateKind.ORDERS_CONFIRMED
        )

    @pytest.mark.django_db
    def test_my_games_current_shows_resolving_when_no_orders_are_possible(
        self, authenticated_client, my_game_factory
    ):
        game = my_game_factory(has_possible_orders=False)

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.ACTIVE
        assert my_game(response, game.id)["state"]["kind"] == MyGameStateKind.RESOLVING

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "game_kwargs",
        [{}, {"orders": 1}, {"orders": 1, "orders_confirmed": True}],
    )
    def test_my_games_current_shows_finalizing_while_the_phase_finalizes(
        self, authenticated_client, my_game_factory, game_kwargs
    ):
        game = my_game_factory(
            scheduled_resolution=timezone.now() + timedelta(hours=1), **game_kwargs
        )
        Phase.objects.filter(pk=game.current_phase.pk).update(
            status=PhaseStatus.FINALIZING
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.ACTIVE
        state = my_game(response, game.id)["state"]
        assert state["kind"] == MyGameStateKind.FINALIZING
        assert state["deadline"] is None

    @pytest.mark.django_db
    def test_my_games_current_shows_finalizing_to_the_game_master(
        self, authenticated_client, my_game_factory
    ):
        game = my_game_factory(seat={"kind": MemberKind.GAME_MASTER})
        Phase.objects.filter(pk=game.current_phase.pk).update(
            status=PhaseStatus.FINALIZING
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.MANAGING
        assert (
            my_game(response, game.id)["state"]["kind"] == MyGameStateKind.FINALIZING
        )

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "departure",
        ["eliminated_at", "civil_disorder_at", "withdrawn_at", "removed_at"],
    )
    def test_my_games_current_excludes_active_games_the_user_departed(
        self, authenticated_client, my_game_factory, departure
    ):
        my_game_factory(seat={departure: timezone.now()})

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert response.data == {"sections": []}

    @pytest.mark.django_db
    @pytest.mark.parametrize("status", [GameStatus.COMPLETED, GameStatus.ABANDONED])
    def test_my_games_current_includes_game_finished_within_three_days(
        self, authenticated_client, my_game_factory, status
    ):
        game = my_game_factory(
            status=status, finished_at=timezone.now() - timedelta(days=2)
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.RECENTLY_FINISHED
        assert my_game(response, game.id)["state"]["kind"] == MyGameStateKind.FINISHED

    @pytest.mark.django_db
    def test_my_games_current_excludes_game_finished_more_than_three_days_ago(
        self, authenticated_client, my_game_factory
    ):
        my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=timezone.now() - timedelta(days=3, minutes=1),
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert response.data == {"sections": []}

    @pytest.mark.django_db
    def test_my_games_current_includes_recently_finished_game_for_eliminated_user(
        self, authenticated_client, my_game_factory
    ):
        game = my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=timezone.now(),
            seat={"eliminated_at": timezone.now(), "civil_disorder_at": timezone.now()},
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game_section(response, game.id) == MyGamesSection.RECENTLY_FINISHED
        assert (
            my_game(response, game.id)["state"]["departure"]
            == MemberDeparture.ELIMINATED
        )

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "departure", ["civil_disorder_at", "withdrawn_at", "removed_at"]
    )
    def test_my_games_current_excludes_recently_finished_game_the_user_left(
        self, authenticated_client, my_game_factory, departure
    ):
        my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=timezone.now(),
            seat={departure: timezone.now()},
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert response.data == {"sections": []}

    @pytest.mark.django_db
    def test_my_games_current_reports_solo_victory_for_the_winner(
        self, authenticated_client, my_game_factory, victory_factory
    ):
        game = my_game_factory(status=GameStatus.COMPLETED, finished_at=timezone.now())
        victory_factory(game=game, winning_phase=game.current_phase).members.add(
            game.members.first()
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game(response, game.id)["state"] == {
            "kind": MyGameStateKind.FINISHED,
            "deadline": None,
            "result": MyGameResult.SOLO_VICTORY,
            "winner": None,
            "departure": None,
        }

    @pytest.mark.django_db
    def test_my_games_current_reports_winner_nation_for_other_players(
        self,
        authenticated_client,
        my_game_factory,
        victory_factory,
        member_factory,
        classical_france_nation,
    ):
        game = my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=timezone.now(),
            seat={"eliminated_at": timezone.now()},
        )
        winner = member_factory(game=game, nation=classical_france_nation)
        victory_factory(game=game, winning_phase=game.current_phase).members.add(winner)

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game(response, game.id)["state"] == {
            "kind": MyGameStateKind.FINISHED,
            "deadline": None,
            "result": MyGameResult.WON_BY,
            "winner": classical_france_nation.name,
            "departure": MemberDeparture.ELIMINATED,
        }

    @pytest.mark.django_db
    def test_my_games_current_reports_draw(
        self, authenticated_client, my_game_factory, victory_factory, member_factory
    ):
        game = my_game_factory(status=GameStatus.COMPLETED, finished_at=timezone.now())
        victory = victory_factory(game=game, winning_phase=game.current_phase)
        victory.members.add(game.members.first(), member_factory(game=game))

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game(response, game.id)["state"]["result"] == MyGameResult.DRAW

    @pytest.mark.django_db
    def test_my_games_current_reports_abandoned(
        self, authenticated_client, my_game_factory
    ):
        game = my_game_factory(status=GameStatus.ABANDONED, finished_at=timezone.now())

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game(response, game.id)["state"]["result"] == MyGameResult.ABANDONED

    @pytest.mark.django_db
    def test_my_games_current_omits_empty_sections(
        self, authenticated_client, my_game_factory
    ):
        my_game_factory(status=GameStatus.PENDING)
        my_game_factory(orders=1)

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert [key for key, _ in my_games_sections(response)] == [
            MyGamesSection.ACTIVE,
            MyGamesSection.PENDING,
        ]

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "kind,game_kwargs,deadline_source",
        [
            (MyGameStateKind.CONFIRM_SEAT, {"status": GameStatus.MUSTERING}, "muster"),
            (
                MyGameStateKind.SEAT_CONFIRMED,
                {
                    "status": GameStatus.MUSTERING,
                    "seat": {"mustered_at": timezone.now()},
                },
                "muster",
            ),
            (
                MyGameStateKind.MUSTERING,
                {
                    "status": GameStatus.MUSTERING,
                    "seat": {"kind": MemberKind.GAME_MASTER},
                },
                "muster",
            ),
            (MyGameStateKind.SUBMIT_ORDERS, {}, "phase"),
            (
                MyGameStateKind.ORDERS_CONFIRMED,
                {"orders": 1, "orders_confirmed": True},
                "phase",
            ),
            (MyGameStateKind.RESOLVING, {"has_possible_orders": False}, "phase"),
            (MyGameStateKind.ORDERS_UNCONFIRMED, {"orders": 1}, None),
            (MyGameStateKind.PAUSED, {"paused_at": timezone.now()}, None),
            (MyGameStateKind.WAITING_FOR_PLAYERS, {"status": GameStatus.PENDING}, None),
        ],
    )
    def test_my_games_current_takes_deadline_from_the_state(
        self, authenticated_client, my_game_factory, kind, game_kwargs, deadline_source
    ):
        muster_deadline = timezone.now() + timedelta(hours=6)
        scheduled_resolution = timezone.now() + timedelta(hours=12)
        game = my_game_factory(
            muster_deadline=muster_deadline,
            scheduled_resolution=scheduled_resolution,
            **game_kwargs,
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        state = my_game(response, game.id)["state"]
        expected = {
            "muster": muster_deadline,
            "phase": scheduled_resolution,
            None: None,
        }[deadline_source]
        assert state["kind"] == kind
        assert state["deadline"] == (
            expected.isoformat().replace("+00:00", "Z") if expected else None
        )

    @pytest.mark.django_db
    def test_my_games_current_reports_unread_message_count(
        self,
        authenticated_client,
        my_game_factory,
        member_factory,
        channel_with_messages_factory,
    ):
        game = my_game_factory()
        channel_with_messages_factory(
            game.members.first(),
            member_factory(game=game),
            timezone.now() - timedelta(hours=1),
            unread=3,
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_game(response, game.id)["unread_count"] == 3


@pytest.mark.usefixtures("primary_user_without_sandbox_games")
class TestMyGamesCurrentViewOrdering:

    @pytest.mark.django_db
    def test_my_games_current_returns_sections_in_order(
        self, authenticated_client, my_game_factory, sandbox_game_factory
    ):
        sandbox_game_factory()
        my_game_factory(status=GameStatus.COMPLETED, finished_at=timezone.now())
        my_game_factory(status=GameStatus.PENDING)
        my_game_factory(
            status=GameStatus.MUSTERING, seat={"mustered_at": timezone.now()}
        )
        my_game_factory(orders=1)
        my_game_factory(seat={"kind": MemberKind.GAME_MASTER})
        my_game_factory()

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert [key for key, _ in my_games_sections(response)] == [
            MyGamesSection.NEEDS_ATTENTION,
            MyGamesSection.MANAGING,
            MyGamesSection.ACTIVE,
            MyGamesSection.MUSTERING,
            MyGamesSection.PENDING,
            MyGamesSection.RECENTLY_FINISHED,
            MyGamesSection.SANDBOX,
        ]

    @pytest.mark.django_db
    def test_my_games_current_orders_needs_attention_by_missed_deadline_then_deadline(
        self, authenticated_client, my_game_factory
    ):
        now = timezone.now()
        later = my_game_factory(scheduled_resolution=now + timedelta(hours=8))
        no_deadline = my_game_factory()
        sooner = my_game_factory(
            status=GameStatus.MUSTERING, muster_deadline=now + timedelta(hours=2)
        )
        missed = my_game_factory(
            scheduled_resolution=now + timedelta(hours=20), missed_deadline=True
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (
                MyGamesSection.NEEDS_ATTENTION,
                [missed.id, sooner.id, later.id, no_deadline.id],
            )
        ]

    @pytest.mark.django_db
    def test_my_games_current_orders_managing_by_deadline_then_pending(
        self, authenticated_client, my_game_factory
    ):
        now = timezone.now()
        game_master = {"kind": MemberKind.GAME_MASTER}
        pending = my_game_factory(status=GameStatus.PENDING, seat=game_master)
        later = my_game_factory(
            seat=game_master, scheduled_resolution=now + timedelta(hours=8)
        )
        sooner = my_game_factory(
            status=GameStatus.MUSTERING,
            seat=game_master,
            muster_deadline=now + timedelta(hours=2),
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (MyGamesSection.MANAGING, [sooner.id, later.id, pending.id])
        ]

    @pytest.mark.django_db
    def test_my_games_current_orders_active_unconfirmed_first_and_paused_last(
        self, authenticated_client, my_game_factory
    ):
        now = timezone.now()
        paused = my_game_factory(paused_at=now)
        later = my_game_factory(
            has_possible_orders=False, scheduled_resolution=now + timedelta(hours=8)
        )
        unconfirmed = my_game_factory(
            orders=1, scheduled_resolution=now + timedelta(hours=20)
        )
        sooner = my_game_factory(
            orders=1,
            orders_confirmed=True,
            scheduled_resolution=now + timedelta(hours=2),
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (MyGamesSection.ACTIVE, [unconfirmed.id, sooner.id, later.id, paused.id])
        ]

    @pytest.mark.django_db
    def test_my_games_current_orders_mustering_by_deadline(
        self, authenticated_client, my_game_factory
    ):
        now = timezone.now()
        mustered = {"mustered_at": now}
        later = my_game_factory(
            status=GameStatus.MUSTERING,
            seat=mustered,
            muster_deadline=now + timedelta(hours=8),
        )
        sooner = my_game_factory(
            status=GameStatus.MUSTERING,
            seat=mustered,
            muster_deadline=now + timedelta(hours=2),
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (MyGamesSection.MUSTERING, [sooner.id, later.id])
        ]

    @pytest.mark.django_db
    def test_my_games_current_orders_pending_by_players_joined(
        self, authenticated_client, my_game_factory, member_factory
    ):
        fewer = my_game_factory(status=GameStatus.PENDING)
        more = my_game_factory(status=GameStatus.PENDING)
        member_factory(game=more, nation=None)

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (MyGamesSection.PENDING, [more.id, fewer.id])
        ]

    @pytest.mark.django_db
    def test_my_games_current_orders_recently_finished_by_finished_at(
        self, authenticated_client, my_game_factory
    ):
        now = timezone.now()
        earlier = my_game_factory(
            status=GameStatus.COMPLETED, finished_at=now - timedelta(days=1)
        )
        latest = my_game_factory(
            status=GameStatus.ABANDONED, finished_at=now - timedelta(hours=1)
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (MyGamesSection.RECENTLY_FINISHED, [latest.id, earlier.id])
        ]

    @pytest.mark.django_db
    def test_my_games_current_orders_sandbox_by_newest(
        self, authenticated_client, sandbox_game_factory
    ):
        older = sandbox_game_factory()
        newer = sandbox_game_factory()

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (MyGamesSection.SANDBOX, [newer.id, older.id])
        ]

    @pytest.mark.django_db
    def test_my_games_current_breaks_ties_by_newest(
        self, authenticated_client, my_game_factory
    ):
        now = timezone.now()
        older = my_game_factory(created_at=now - timedelta(days=2))
        newer = my_game_factory(created_at=now - timedelta(days=1))

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (MyGamesSection.NEEDS_ATTENTION, [newer.id, older.id])
        ]

    @pytest.mark.django_db
    def test_my_games_current_ignores_unread_counts_when_ordering(
        self,
        authenticated_client,
        my_game_factory,
        member_factory,
        channel_with_messages_factory,
    ):
        now = timezone.now()
        sooner = my_game_factory(scheduled_resolution=now + timedelta(hours=2))
        later = my_game_factory(scheduled_resolution=now + timedelta(hours=8))
        channel_with_messages_factory(
            later.members.first(), member_factory(game=later), now, unread=5
        )

        response = authenticated_client.get(reverse(my_games_current_viewname))

        assert my_games_sections(response) == [
            (MyGamesSection.NEEDS_ATTENTION, [sooner.id, later.id])
        ]


@pytest.mark.usefixtures("primary_user_without_sandbox_games")
class TestMyGamesCurrentViewQueryPerformance:

    def _create_games(
        self,
        my_game_factory,
        sandbox_game_factory,
        member_factory,
        draw_proposal_factory,
        victory_factory,
    ):
        now = timezone.now()
        active = my_game_factory(scheduled_resolution=now + timedelta(hours=4))
        for _ in range(2):
            other = member_factory(game=active)
            active.current_phase.phase_states.create(
                member=other, has_possible_orders=True
            )
        my_game_factory(
            status=GameStatus.MUSTERING, muster_deadline=now + timedelta(hours=2)
        )
        my_game_factory(seat={"kind": MemberKind.GAME_MASTER})
        sandbox_game_factory()
        finished = my_game_factory(status=GameStatus.COMPLETED, finished_at=now)
        victory_factory(
            game=finished, winning_phase=finished.current_phase
        ).members.add(finished.members.first())
        drawing = my_game_factory(has_possible_orders=False)
        draw_proposal_factory(
            game=drawing,
            created_by=member_factory(game=drawing),
            phase=drawing.current_phase,
        )
        my_game_factory(missed_deadline=True)

    def _count_queries(self, client):
        with CaptureQueriesContext(connection) as context:
            response = client.get(reverse(my_games_current_viewname))
        assert response.status_code == status.HTTP_200_OK
        return len(context.captured_queries)

    @pytest.mark.django_db
    def test_my_games_current_query_count_is_constant(
        self,
        authenticated_client,
        my_game_factory,
        sandbox_game_factory,
        member_factory,
        draw_proposal_factory,
        victory_factory,
    ):
        factories = (
            my_game_factory,
            sandbox_game_factory,
            member_factory,
            draw_proposal_factory,
            victory_factory,
        )
        self._create_games(*factories)
        assert self._count_queries(authenticated_client) == 13

        self._create_games(*factories)
        self._create_games(*factories)
        assert self._count_queries(authenticated_client) == 13


my_games_finished_viewname = "my-games-finished"


def my_games_finished_ids(response):
    return [game["id"] for game in response.data["results"]]


@pytest.mark.usefixtures("primary_user_without_sandbox_games")
class TestMyGamesFinishedView:

    @pytest.mark.django_db
    def test_my_games_finished_requires_authentication(self, unauthenticated_client):
        response = unauthenticated_client.get(reverse(my_games_finished_viewname))
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.django_db
    def test_my_games_finished_lists_completed_abandoned_and_departed_games(
        self, authenticated_client, my_game_factory
    ):
        now = timezone.now()
        completed = my_game_factory(
            status=GameStatus.COMPLETED, finished_at=now - timedelta(days=1)
        )
        abandoned = my_game_factory(
            status=GameStatus.ABANDONED, finished_at=now - timedelta(days=2)
        )
        departed = my_game_factory(seat={"withdrawn_at": now - timedelta(days=3)})
        my_game_factory()
        my_game_factory(status=GameStatus.PENDING)
        my_game_factory(status=GameStatus.MUSTERING)

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert response.status_code == status.HTTP_200_OK
        assert my_games_finished_ids(response) == [
            completed.id,
            abandoned.id,
            departed.id,
        ]

    @pytest.mark.django_db
    def test_my_games_finished_excludes_sandbox_games(
        self, authenticated_client, sandbox_game_factory
    ):
        game = sandbox_game_factory()
        Game.objects.filter(id=game.id).update(
            status=GameStatus.COMPLETED, finished_at=timezone.now()
        )

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert my_games_finished_ids(response) == []

    @pytest.mark.django_db
    def test_my_games_finished_only_includes_games_with_a_member_row(
        self, authenticated_client, my_game_factory, secondary_user
    ):
        mine = my_game_factory(status=GameStatus.COMPLETED, finished_at=timezone.now())
        my_game_factory(
            status=GameStatus.COMPLETED, finished_at=timezone.now(), user=secondary_user
        )

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert my_games_finished_ids(response) == [mine.id]

    @pytest.mark.django_db
    def test_my_games_finished_lists_game_master_game_without_a_seat(
        self, authenticated_client, my_game_factory
    ):
        game = my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=timezone.now(),
            seat={"kind": MemberKind.GAME_MASTER},
        )

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert response.data["results"][0]["id"] == game.id
        assert response.data["results"][0]["nation"] is None
        assert response.data["results"][0]["state"]["departure"] is None

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "departure_field,departure",
        [
            ("eliminated_at", MemberDeparture.ELIMINATED),
            ("civil_disorder_at", MemberDeparture.CIVIL_DISORDER),
            ("withdrawn_at", MemberDeparture.WITHDRAWN),
            ("removed_at", MemberDeparture.REMOVED),
        ],
    )
    def test_my_games_finished_reports_departure_from_an_active_game(
        self,
        authenticated_client,
        my_game_factory,
        classical_england_nation,
        departure_field,
        departure,
    ):
        my_game_factory(seat={departure_field: timezone.now()})

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        game = response.data["results"][0]
        assert game["nation"] == classical_england_nation.name
        assert game["state"] == {
            "kind": MyGameStateKind.FINISHED,
            "deadline": None,
            "result": MyGameResult.ONGOING,
            "winner": None,
            "departure": departure,
        }

    @pytest.mark.django_db
    def test_my_games_finished_reports_solo_victory_for_the_winner(
        self, authenticated_client, my_game_factory, victory_factory
    ):
        game = my_game_factory(status=GameStatus.COMPLETED, finished_at=timezone.now())
        victory_factory(game=game, winning_phase=game.current_phase).members.add(
            game.members.first()
        )

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert (
            response.data["results"][0]["state"]["result"] == MyGameResult.SOLO_VICTORY
        )
        assert response.data["results"][0]["state"]["winner"] is None

    @pytest.mark.django_db
    def test_my_games_finished_reports_winner_nation_for_other_players(
        self,
        authenticated_client,
        my_game_factory,
        victory_factory,
        member_factory,
        classical_france_nation,
    ):
        game = my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=timezone.now(),
            seat={"eliminated_at": timezone.now()},
        )
        winner = member_factory(game=game, nation=classical_france_nation)
        victory_factory(game=game, winning_phase=game.current_phase).members.add(winner)

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert response.data["results"][0]["state"] == {
            "kind": MyGameStateKind.FINISHED,
            "deadline": None,
            "result": MyGameResult.WON_BY,
            "winner": classical_france_nation.name,
            "departure": MemberDeparture.ELIMINATED,
        }

    @pytest.mark.django_db
    def test_my_games_finished_reports_draw(
        self, authenticated_client, my_game_factory, victory_factory, member_factory
    ):
        game = my_game_factory(status=GameStatus.COMPLETED, finished_at=timezone.now())
        victory = victory_factory(game=game, winning_phase=game.current_phase)
        victory.members.add(game.members.first(), member_factory(game=game))

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert response.data["results"][0]["state"]["result"] == MyGameResult.DRAW

    @pytest.mark.django_db
    def test_my_games_finished_reports_abandoned(
        self, authenticated_client, my_game_factory
    ):
        my_game_factory(status=GameStatus.ABANDONED, finished_at=timezone.now())

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert response.data["results"][0]["state"]["result"] == MyGameResult.ABANDONED

    @pytest.mark.django_db
    def test_my_games_finished_lists_withdrawn_game_after_the_seat_is_taken_over(
        self, authenticated_client, my_game_factory, member_factory, primary_user
    ):
        game = my_game_factory(seat={"withdrawn_at": timezone.now()})
        Member.objects.filter(game=game, user=primary_user).update(
            replaced_by=member_factory(game=game)
        )

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert my_games_finished_ids(response) == [game.id]
        assert (
            response.data["results"][0]["state"]["departure"]
            == MemberDeparture.WITHDRAWN
        )

    @pytest.mark.django_db
    def test_my_games_finished_orders_by_when_the_game_ended_for_the_user(
        self, authenticated_client, my_game_factory
    ):
        now = timezone.now()
        finished_yesterday = my_game_factory(
            status=GameStatus.COMPLETED, finished_at=now - timedelta(days=1)
        )
        departed_by_earliest_timestamp = my_game_factory(
            seat={
                "withdrawn_at": now - timedelta(days=2),
                "civil_disorder_at": now - timedelta(days=3),
            }
        )
        finished_four_days_ago = my_game_factory(
            status=GameStatus.COMPLETED, finished_at=now - timedelta(days=4)
        )
        eliminated_before_it_finished = my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=now,
            seat={"eliminated_at": now - timedelta(days=5)},
        )

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert my_games_finished_ids(response) == [
            finished_yesterday.id,
            departed_by_earliest_timestamp.id,
            finished_four_days_ago.id,
            eliminated_before_it_finished.id,
        ]

    @pytest.mark.django_db
    def test_my_games_finished_breaks_ties_by_newest(
        self, authenticated_client, my_game_factory
    ):
        now = timezone.now()
        older = my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=now,
            created_at=now - timedelta(days=2),
        )
        newer = my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=now,
            created_at=now - timedelta(days=1),
        )

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert my_games_finished_ids(response) == [newer.id, older.id]


@pytest.mark.usefixtures("primary_user_without_sandbox_games")
class TestMyGamesFinishedViewPagination:

    @pytest.mark.django_db
    def test_my_games_finished_returns_paginated_response(
        self, authenticated_client, my_game_factory
    ):
        game = my_game_factory(status=GameStatus.COMPLETED, finished_at=timezone.now())

        response = authenticated_client.get(reverse(my_games_finished_viewname))

        assert response.status_code == status.HTTP_200_OK
        assert response.data["count"] == 1
        assert response.data["next"] is None
        assert response.data["previous"] is None
        assert my_games_finished_ids(response) == [game.id]

    @pytest.mark.django_db
    def test_my_games_finished_default_page_size(
        self, authenticated_client, my_game_factory
    ):
        for _ in range(21):
            my_game_factory(status=GameStatus.COMPLETED, finished_at=timezone.now())

        response = authenticated_client.get(reverse(my_games_finished_viewname))
        next_page = authenticated_client.get(
            reverse(my_games_finished_viewname), {"page": 2}
        )

        assert response.data["count"] == 21
        assert len(response.data["results"]) == 20
        assert response.data["next"] is not None
        assert len(next_page.data["results"]) == 1


@pytest.mark.usefixtures("primary_user_without_sandbox_games")
class TestMyGamesFinishedViewQueryPerformance:

    def _create_games(
        self,
        my_game_factory,
        sandbox_game_factory,
        member_factory,
        draw_proposal_factory,
        victory_factory,
    ):
        now = timezone.now()
        active = my_game_factory(scheduled_resolution=now + timedelta(hours=4))
        for _ in range(2):
            other = member_factory(game=active)
            active.current_phase.phase_states.create(
                member=other, has_possible_orders=True
            )
        my_game_factory(
            status=GameStatus.MUSTERING, muster_deadline=now + timedelta(hours=2)
        )
        my_game_factory(
            status=GameStatus.COMPLETED,
            finished_at=now,
            seat={"kind": MemberKind.GAME_MASTER},
        )
        sandbox_game_factory()
        finished = my_game_factory(status=GameStatus.COMPLETED, finished_at=now)
        victory_factory(
            game=finished, winning_phase=finished.current_phase
        ).members.add(finished.members.first())
        drawing = my_game_factory(seat={"eliminated_at": now})
        draw_proposal_factory(
            game=drawing,
            created_by=member_factory(game=drawing),
            phase=drawing.current_phase,
        )
        my_game_factory(missed_deadline=True, seat={"civil_disorder_at": now})

    def _count_queries(self, client):
        with CaptureQueriesContext(connection) as context:
            response = client.get(reverse(my_games_finished_viewname))
        assert response.status_code == status.HTTP_200_OK
        return len(context.captured_queries)

    @pytest.mark.django_db
    def test_my_games_finished_query_count_is_constant(
        self,
        authenticated_client,
        my_game_factory,
        sandbox_game_factory,
        member_factory,
        draw_proposal_factory,
        victory_factory,
    ):
        factories = (
            my_game_factory,
            sandbox_game_factory,
            member_factory,
            draw_proposal_factory,
            victory_factory,
        )
        self._create_games(*factories)
        assert self._count_queries(authenticated_client) == 12

        self._create_games(*factories)
        self._create_games(*factories)
        assert self._count_queries(authenticated_client) == 12
