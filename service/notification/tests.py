import re
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from fcm_django.types import FirebaseResponseDict

from adjudicator import service as adjudication_service
from channel.models import Channel, ChannelMember, ChannelMessage
from channel.serializers import ChannelMessageSerializer
from common.constants import DeadlineMode, GameStatus, PhaseFrequency, PhaseStatus
from draw_proposal.models import DrawProposal
from emit.dispatch import emit
from emit.context import build_context
from game.models import Game
from member.models import Member
from notification.models import Notification, NotificationDelivery
from notification.registry import REGISTRY as NOTIFICATION_REGISTRY
from notification.registry import ChannelMessageSpec
from notification.tasks import (
    DELIVER_MAX_AGE_HOURS,
    NO_RECIPIENT_ERROR,
    PRUNE_AFTER_DAYS,
    deliver,
    prune,
)
from notification.utils import (
    FIREBASE_UNCONFIGURED_ERROR,
    NO_ACTIVE_DEVICE_ERROR,
    PUSH_TAG_MAX_LENGTH,
    PUSH_TTL,
    build_push_tag,
    build_webpush_topic,
    build_push_message,
    push_results_by_user,
    send_notification_to_users,
    unexpected_rejections,
)
from phase.models import Phase
from victory.models import Victory

User = get_user_model()

_truncate = ChannelMessageSpec._truncate


def _push(event_type):
    return NotificationDelivery.objects.filter(
        notification__event_type=event_type, channel=NotificationDelivery.Channel.PUSH
    )


def _deliver_jobs(connector):
    return [
        j for j in connector.jobs.values() if j["task_name"] == "notification.deliver"
    ]


def _rendered_push(**overrides):
    content = {
        "channel": NotificationDelivery.Channel.PUSH,
        "heading": "Game",
        "body": "Started",
        "link": None,
        "data": None,
        "tag": None,
    }
    content.update(overrides)
    return content


def _push_delivery(user, status=NotificationDelivery.Status.PENDING):
    notification = Notification.objects.create(recipient=user, event_type="game_start")
    return NotificationDelivery.objects.create(
        notification=notification,
        channel=NotificationDelivery.Channel.PUSH,
        heading="Game",
        body="Started",
        status=status,
    )


def _fcm_result(registration_ids, rejections=None, deactivated=None):
    rejections = rejections or {}
    responses = [
        SimpleNamespace(exception=rejections.get(registration_id))
        for registration_id in registration_ids
    ]
    return FirebaseResponseDict(
        response=SimpleNamespace(
            responses=responses,
            success_count=len(registration_ids) - len(rejections),
            failure_count=len(rejections),
        ),
        registration_ids_sent=registration_ids,
        deactivated_registration_ids=deactivated or [],
    )


def _backdate(delivery, age):
    NotificationDelivery.objects.filter(id=delivery.id).update(
        created_at=timezone.now() - age
    )


class _StubSpec:
    def __init__(self, rendered):
        self._rendered = rendered

    def render(self):
        return self._rendered


def _send_channel_message(channel, member, body):
    serializer = ChannelMessageSerializer(
        context={"channel": channel, "current_game_member": member}
    )
    return serializer.create({"body": body})


def resolve_recipients(event_type, **kwargs):
    context = build_context(event_type, **kwargs)
    return NOTIFICATION_REGISTRY[event_type](context).get_recipients()


def render_push(event_type, **kwargs):
    context = build_context(event_type, **kwargs)
    spec = NOTIFICATION_REGISTRY[event_type](context)
    return spec.render()


def assert_notification(recipient, event_type, **expected):
    qs = Notification.objects.filter(recipient=recipient, event_type=event_type)
    assert qs.exists(), f"No {event_type} notification found for {recipient}"
    notification = qs.latest("created_at")
    delivery = _push(event_type).filter(notification=notification).first()
    assert (
        delivery is not None
    ), f"No push delivery found for {event_type} notification to {recipient}"
    field_map = {"title": "heading"}
    for field, value in expected.items():
        attr = field_map.get(field, field)
        assert (
            getattr(delivery, attr) == value
        ), f"{field}: {getattr(delivery, attr)!r} != {value!r}"
    return delivery


def _create_victory(state, winners):
    game = state["game"]
    phase = Phase.objects.create(
        game=game,
        variant=game.variant,
        season="Spring",
        year=1901,
        type="Movement",
        ordinal=1,
        status="Completed",
    )
    victory = Victory.objects.create(game=game, winning_phase=phase)
    victory.members.set(winners)
    return victory


class TestTruncateBody:
    def test_short_single_line_unchanged(self):
        assert _truncate("Hello world") == "Hello world"

    def test_exactly_three_lines_unchanged(self):
        text = "line1\nline2\nline3"
        assert _truncate(text) == "line1\nline2\nline3"

    def test_four_lines_truncated_to_three_with_ellipsis(self):
        text = "line1\nline2\nline3\nline4"
        assert _truncate(text) == "line1\nline2\nline3…"

    def test_many_lines_truncated_to_three_with_ellipsis(self):
        text = "\n".join(f"line{i}" for i in range(10))
        assert _truncate(text) == "line0\nline1\nline2…"

    def test_exceeds_max_chars_truncated_with_ellipsis(self):
        long_line = "x" * 250
        result = _truncate(long_line)
        assert result == "x" * 200 + "…"
        assert len(result) == 201

    def test_exceeds_max_chars_after_joining_lines(self):
        line = "x" * 70
        text = f"{line}\n{line}\n{line}"
        result = _truncate(text)
        assert result.endswith("…")
        assert len(result) <= 202

    def test_trailing_whitespace_stripped_before_ellipsis_on_char_limit(self):
        long_line = "x" * 199 + " " + "y" * 50
        result = _truncate(long_line)
        assert not result[:-1].endswith(" ")
        assert result.endswith("…")

    def test_empty_string_unchanged(self):
        assert _truncate("") == ""

    def test_custom_max_lines(self):
        text = "a\nb\nc\nd"
        assert _truncate(text, max_lines=2) == "a\nb…"

    def test_custom_max_chars(self):
        text = "x" * 50
        result = _truncate(text, max_chars=10)
        assert result == "x" * 10 + "…"

    def test_exactly_max_chars_no_ellipsis(self):
        text = "x" * 200
        assert _truncate(text) == "x" * 200


@pytest.fixture
def emit_game(db, game_factory, member_factory, user_factory, classical_variant):
    def _create(with_game_master=False):
        game_master = user_factory() if with_game_master else None
        game = game_factory(variant=classical_variant, game_master=game_master)
        active_one = member_factory(game=game, user=user_factory())
        active_two = member_factory(game=game, user=user_factory())
        eliminated = member_factory(
            game=game, user=user_factory(), eliminated_at=timezone.now()
        )
        kicked = member_factory(
            game=game, user=user_factory(), removed_at=timezone.now()
        )
        civil = member_factory(
            game=game, user=user_factory(), civil_disorder_at=timezone.now()
        )
        withdrawn = member_factory(
            game=game, user=user_factory(), withdrawn_at=timezone.now()
        )
        replaced = member_factory(game=game, user=user_factory())
        replacement = Member.objects.hand_over_seat(replaced, user_factory())
        return {
            "game": game,
            "game_master": game_master,
            "active_one": active_one,
            "active_two": active_two,
            "eliminated": eliminated,
            "kicked": kicked,
            "civil": civil,
            "withdrawn": withdrawn,
            "replaced": replaced,
            "replacement": replacement,
        }

    return _create


class TestRegistry:
    def test_all_live_notification_types_are_registered(self):
        expected = {
            "channel_message",
            "draw_proposal",
            "draw_proposal_rejected",
            "game_start",
            "game_draw",
            "game_solo_win",
            "game_solo_loss",
            "phase_resolved",
            "phase_resolved_early",
            "game_deleted",
            "game_admin_reassigned",
            "game_paused",
            "game_resumed",
            "game_deadline_extended",
            "kicked_from_staging",
            "removed_from_game",
            "removed_from_staging",
            "mustering_started",
            "muster_reminder",
            "removed_from_muster",
            "seat_filled",
            "entered_civil_disorder",
            "civil_disorder",
            "civil_disorder_recovery",
            "withdrawal",
            "elimination",
            "nmr_extension_used",
            "nmr_extension_applied",
            "deadline_warning",
        }
        assert set(NOTIFICATION_REGISTRY) == expected

    @pytest.mark.django_db
    @pytest.mark.parametrize("event_type", sorted(NOTIFICATION_REGISTRY))
    def test_every_spec_either_links_or_declares_why(self, active_game, event_type):
        channel = Channel.objects.create(game=active_game, name="Global", private=False)
        context = build_context(
            event_type,
            game=active_game,
            phase=active_game.current_phase,
            channel=channel,
        )
        spec = NOTIFICATION_REGISTRY[event_type](context)
        assert spec.no_link_reason or spec.get_link() is not None

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "event_type", sorted(set(NOTIFICATION_REGISTRY) - {"game_deleted"})
    )
    def test_every_spec_is_titled_with_the_game_name(self, active_game, event_type):
        channel = Channel.objects.create(game=active_game, name="Global", private=False)
        context = build_context(
            event_type,
            game=active_game,
            phase=active_game.current_phase,
            channel=channel,
        )
        assert (
            NOTIFICATION_REGISTRY[event_type](context).get_title() == active_game.name
        )

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        "event_type",
        sorted(
            set(NOTIFICATION_REGISTRY) - {"channel_message", "game_admin_reassigned"}
        ),
    )
    def test_every_spec_outside_chat_is_tagged_per_game(self, active_game, event_type):
        channel = Channel.objects.create(game=active_game, name="Global", private=False)
        context = build_context(
            event_type,
            game=active_game,
            phase=active_game.current_phase,
            channel=channel,
        )
        assert (
            NOTIFICATION_REGISTRY[event_type](context).get_tag()
            == f"game-{active_game.id}"
        )

    @pytest.mark.django_db
    def test_game_admin_reassigned_survives_the_resolution_push_it_is_emitted_with(
        self, active_game
    ):
        admin_tag = render_push("game_admin_reassigned", game=active_game)["tag"]
        resolution_tag = render_push("phase_resolved", phase=active_game.current_phase)[
            "tag"
        ]
        assert admin_tag != resolution_tag

    def test_game_deleted_is_the_only_declared_link_exception(self):
        declared = {
            event_type
            for event_type, spec_class in NOTIFICATION_REGISTRY.items()
            if spec_class.no_link_reason
        }
        assert declared == {"game_deleted"}


class TestNotificationLinks:
    @pytest.mark.django_db
    def test_civil_disorder_links_to_player_info(self, active_game):
        rendered = render_push(
            "civil_disorder", game=active_game, nation_names=["England"]
        )
        assert rendered["link"] == (
            f"{settings.FRONTEND_URL}/game/{active_game.id}"
            f"/phase/{active_game.current_phase.id}/player-info"
        )

    @pytest.mark.django_db
    def test_withdrawal_links_to_player_info(self, active_game, primary_user):
        rendered = render_push(
            "withdrawal", game=active_game, actor=primary_user, nation_name="England"
        )
        assert rendered["link"] == (
            f"{settings.FRONTEND_URL}/game/{active_game.id}"
            f"/phase/{active_game.current_phase.id}/player-info"
        )

    @pytest.mark.django_db
    def test_civil_disorder_recovery_links_to_player_info(
        self, active_game, primary_user
    ):
        rendered = render_push(
            "civil_disorder_recovery",
            game=active_game,
            actor=primary_user,
            nation_name="England",
        )
        assert rendered["link"] == (
            f"{settings.FRONTEND_URL}/game/{active_game.id}"
            f"/phase/{active_game.current_phase.id}/player-info"
        )

    @pytest.mark.django_db
    def test_civil_disorder_push_data_carries_the_link(self, active_game):
        rendered = render_push(
            "civil_disorder", game=active_game, nation_names=["England"]
        )
        assert rendered["data"] == {
            "game_id": str(active_game.id),
            "link": rendered["link"],
        }

    @pytest.mark.django_db
    def test_civil_disorder_falls_back_to_the_game_without_a_phase(self, emit_game):
        game = emit_game()["game"]
        rendered = render_push("civil_disorder", game=game, nation_names=["England"])
        assert rendered["link"] == f"{settings.FRONTEND_URL}/game/{game.id}"

    @pytest.mark.django_db
    def test_game_deleted_renders_no_link(self, primary_user):
        rendered = render_push(
            "game_deleted", recipients=[primary_user.id], game_name="Gone"
        )
        assert rendered["link"] is None
        assert rendered["data"] is None


class TestNotificationCopy:
    @pytest.mark.django_db
    def test_civil_disorder_names_one_nation_in_the_singular(self, active_game):
        rendered = render_push(
            "civil_disorder", game=active_game, nation_names=["England"]
        )
        assert rendered["heading"] == active_game.name
        assert rendered["body"] == "England has entered civil disorder."

    @pytest.mark.django_db
    def test_civil_disorder_names_several_nations_in_the_plural(self, active_game):
        rendered = render_push(
            "civil_disorder",
            game=active_game,
            nation_names=["England", "France", "Italy"],
        )
        assert (
            rendered["body"] == "England, France and Italy have entered civil disorder."
        )

    @pytest.mark.django_db
    def test_withdrawal_names_the_withdrawn_nation(self, active_game, primary_user):
        rendered = render_push(
            "withdrawal", game=active_game, actor=primary_user, nation_name="England"
        )
        assert rendered["heading"] == active_game.name
        assert (
            rendered["body"]
            == "England has withdrawn from the game. The seat is open for another player to take."
        )

    @pytest.mark.django_db
    def test_civil_disorder_recovery_names_the_returning_nation(
        self, active_game, primary_user
    ):
        rendered = render_push(
            "civil_disorder_recovery",
            game=active_game,
            actor=primary_user,
            nation_name="England",
        )
        assert rendered["heading"] == active_game.name
        assert (
            rendered["body"]
            == "England has returned from civil disorder and is playing again."
        )

    @pytest.mark.django_db
    def test_seat_filled_names_the_nation_in_the_body(self, active_game):
        rendered = render_push("seat_filled", game=active_game, nation_name="France")
        assert rendered["heading"] == active_game.name
        assert rendered["body"] == "France has a new player."

    @pytest.mark.django_db
    def test_removed_from_game_names_the_manager(self, active_game):
        rendered = render_push("removed_from_game", game=active_game)
        assert rendered["heading"] == active_game.name
        assert (
            rendered["body"]
            == "You have been removed from this game by the game creator."
        )

    @pytest.mark.django_db
    def test_draw_proposal_states_the_event_without_a_call_to_action(
        self, active_game, primary_user
    ):
        rendered = render_push(
            "draw_proposal",
            game=active_game,
            phase=active_game.current_phase,
            actor=primary_user,
        )
        assert rendered["body"] == f"{primary_user.profile.name} has proposed a draw."

    @pytest.mark.django_db
    def test_nmr_extension_used_omits_the_deadline_when_none_is_scheduled(
        self, active_game, primary_user
    ):
        rendered = render_push(
            "nmr_extension_used", phase=active_game.current_phase, actor=primary_user
        )
        assert (
            rendered["body"]
            == "An automatic extension has been used on your behalf (0 remaining)."
        )

    @pytest.mark.django_db
    def test_nmr_extension_applied_states_the_new_deadline_when_one_is_scheduled(
        self, active_game
    ):
        phase = active_game.current_phase
        phase.scheduled_resolution = timezone.now() + timedelta(hours=1)
        phase.save()

        rendered = render_push("nmr_extension_applied", phase=phase)
        assert rendered["body"].startswith(
            "An automatic extension has been used. The new deadline is "
        )

    @pytest.mark.django_db
    def test_solo_loss_omits_the_winner_when_there_is_none(self, active_game):
        rendered = render_push("game_solo_loss", game=active_game)
        assert (
            rendered["body"]
            == "The game has ended in a solo win. Better luck next time!"
        )


class TestActiveResolver:
    def test_civil_disorder_excludes_eliminated_kicked_replaced_civil_and_includes_game_master(
        self, emit_game
    ):
        state = emit_game(with_game_master=True)
        result = resolve_recipients("civil_disorder", game=state["game"])
        assert result == {
            state["active_one"].user_id,
            state["active_two"].user_id,
            state["replacement"].user_id,
            state["game_master"].id,
        }

    def test_civil_disorder_without_game_master(self, emit_game):
        state = emit_game(with_game_master=False)
        result = resolve_recipients("civil_disorder", game=state["game"])
        assert result == {
            state["active_one"].user_id,
            state["active_two"].user_id,
            state["replacement"].user_id,
        }


class TestSeatedResolver:
    @pytest.mark.parametrize(
        "event_type",
        ["game_start", "game_draw", "phase_resolved", "phase_resolved_early"],
    )
    def test_includes_eliminated_but_not_civil_disorder_kicked_or_replaced(
        self, emit_game, event_type
    ):
        state = emit_game(with_game_master=True)
        result = resolve_recipients(event_type, game=state["game"])
        assert result == {
            state["active_one"].user_id,
            state["active_two"].user_id,
            state["eliminated"].user_id,
            state["replacement"].user_id,
            state["game_master"].id,
        }

    @pytest.mark.parametrize(
        "event_type",
        [
            "game_start",
            "game_draw",
            "game_solo_loss",
            "phase_resolved",
            "phase_resolved_early",
            "game_paused",
            "game_resumed",
            "game_deadline_extended",
            "nmr_extension_applied",
            "seat_filled",
            "withdrawal",
        ],
    )
    def test_kicked_civil_disorder_withdrawn_and_replaced_members_are_not_notified(
        self, emit_game, event_type
    ):
        state = emit_game(with_game_master=True)
        result = resolve_recipients(
            event_type, game=state["game"], actor=state["active_one"].user
        )
        assert state["kicked"].user_id not in result
        assert state["civil"].user_id not in result
        assert state["withdrawn"].user_id not in result
        assert state["replaced"].user_id not in result


class TestSeatedExceptActorResolver:
    @pytest.mark.parametrize(
        "event_type",
        [
            "game_paused",
            "game_resumed",
            "game_deadline_extended",
            "seat_filled",
            "withdrawal",
        ],
    )
    def test_excludes_the_actor(self, emit_game, event_type):
        state = emit_game(with_game_master=True)
        actor = state["active_one"].user
        result = resolve_recipients(event_type, game=state["game"], actor=actor)
        assert actor.id not in result
        assert result == {
            state["active_two"].user_id,
            state["eliminated"].user_id,
            state["replacement"].user_id,
            state["game_master"].id,
        }

    def test_game_deleted_uses_explicit_recipients(self, emit_game):
        state = emit_game()
        result = resolve_recipients(
            "game_deleted",
            game=state["game"],
            recipients=[state["active_two"].user_id],
        )
        assert result == {state["active_two"].user_id}

    def test_game_deleted_excludes_the_actor(self, emit_game):
        state = emit_game()
        actor = state["active_one"].user
        result = resolve_recipients(
            "game_deleted",
            game=state["game"],
            actor=actor,
            recipients=[actor.id, state["active_two"].user_id],
        )
        assert result == {state["active_two"].user_id}


class TestActiveExceptActorResolver:
    @pytest.mark.django_db
    def test_draw_proposal_excludes_eliminated_kicked_replaced_civil_disorder_and_actor(
        self, emit_game
    ):
        state = emit_game(with_game_master=True)
        phase = Phase.objects.create(
            game=state["game"],
            variant=state["game"].variant,
            season="Spring",
            year=1901,
            type="Movement",
            ordinal=1,
            status="Active",
        )
        proposal = DrawProposal.objects.create(
            game=state["game"], created_by=state["active_one"], phase=phase
        )
        result = resolve_recipients("draw_proposal", draw_proposal=proposal)
        assert result == {
            state["active_two"].user_id,
            state["replacement"].user_id,
            state["game_master"].id,
        }


class TestWinnersResolver:
    @pytest.mark.django_db
    def test_solo_win_targets_only_the_winner(self, emit_game):
        state = emit_game(with_game_master=True)
        winner = state["active_one"]
        _create_victory(state, [winner])
        result = resolve_recipients("game_solo_win", game=state["game"])
        assert result == {winner.user_id}

    @pytest.mark.django_db
    def test_solo_loss_excludes_the_winner(self, emit_game):
        state = emit_game(with_game_master=True)
        winner = state["active_one"]
        _create_victory(state, [winner])
        result = resolve_recipients("game_solo_loss", game=state["game"])
        assert winner.user_id not in result
        assert result == {
            state["active_two"].user_id,
            state["eliminated"].user_id,
            state["replacement"].user_id,
            state["game_master"].id,
        }


class TestNmrExtensionAppliedResolver:
    def test_includes_all_players_and_game_master(self, emit_game):
        state = emit_game(with_game_master=True)
        result = resolve_recipients("nmr_extension_applied", game=state["game"])
        assert result == {
            state["active_one"].user_id,
            state["active_two"].user_id,
            state["eliminated"].user_id,
            state["replacement"].user_id,
            state["game_master"].id,
        }

    def test_excludes_players_whose_own_extension_was_used(self, emit_game):
        state = emit_game()
        result = resolve_recipients(
            "nmr_extension_applied",
            game=state["game"],
            extended_user_ids=[state["active_one"].user_id],
        )
        assert state["active_one"].user_id not in result
        assert state["active_two"].user_id in result


class TestActorResolver:
    def test_nmr_extension_used_targets_only_the_actor(self, emit_game):
        state = emit_game(with_game_master=True)
        actor = state["active_one"].user
        result = resolve_recipients(
            "nmr_extension_used", game=state["game"], actor=actor
        )
        assert result == {actor.id}


class TestAdminResolver:
    def test_game_admin_reassigned_targets_only_the_admin(self, emit_game):
        state = emit_game()
        game = state["game"]
        game.admin = state["active_one"].user
        game.save(update_fields=["admin"])
        result = resolve_recipients("game_admin_reassigned", game=game)
        assert result == {state["active_one"].user_id}


class TestExplicitResolvers:
    @pytest.mark.parametrize(
        "event_type",
        [
            "kicked_from_staging",
            "removed_from_game",
            "removed_from_staging",
            "entered_civil_disorder",
            "elimination",
            "deadline_warning",
        ],
    )
    def test_returns_recipients_from_context(self, emit_game, event_type):
        state = emit_game()
        target = state["active_one"].user_id
        result = resolve_recipients(event_type, game=state["game"], recipients=[target])
        assert result == {target}

    def test_empty_when_no_recipients_provided(self, emit_game):
        state = emit_game()
        result = resolve_recipients("elimination", game=state["game"])
        assert result == set()


class TestChannelMessageResolver:
    def test_public_channel_notifies_all_game_members_except_sender(self, emit_game):
        state = emit_game()
        channel = Channel.objects.create(
            game=state["game"], name="Global", private=False
        )
        sender = state["active_one"]
        message = ChannelMessage.objects.create(
            channel=channel, sender=sender, body="hi"
        )
        result = resolve_recipients("channel_message", message=message)
        assert sender.user_id not in result
        assert state["active_two"].user_id in result
        assert state["eliminated"].user_id in result

    def test_private_channel_notifies_only_channel_members_except_sender(
        self, emit_game
    ):
        state = emit_game()
        channel = Channel.objects.create(
            game=state["game"], name="Private", private=True
        )
        sender = state["active_one"]
        channel.members.set([sender, state["active_two"]])
        message = ChannelMessage.objects.create(
            channel=channel, sender=sender, body="hi"
        )
        result = resolve_recipients("channel_message", message=message)
        assert result == {state["active_two"].user_id}

    def test_public_channel_does_not_notify_kicked_civil_disorder_withdrawn_or_replaced_members(
        self, emit_game
    ):
        state = emit_game()
        channel = Channel.objects.create(
            game=state["game"], name="Global", private=False
        )
        message = ChannelMessage.objects.create(
            channel=channel, sender=state["active_one"], body="hi"
        )
        result = resolve_recipients("channel_message", message=message)
        assert state["kicked"].user_id not in result
        assert state["civil"].user_id not in result
        assert state["withdrawn"].user_id not in result
        assert state["replaced"].user_id not in result
        assert state["replacement"].user_id in result

    def test_private_channel_does_not_notify_a_civil_disorder_member(self, emit_game):
        state = emit_game()
        channel = Channel.objects.create(
            game=state["game"], name="Private", private=True
        )
        sender = state["active_one"]
        channel.members.set([sender, state["civil"], state["active_two"]])
        message = ChannelMessage.objects.create(
            channel=channel, sender=sender, body="hi"
        )
        result = resolve_recipients("channel_message", message=message)
        assert result == {state["active_two"].user_id}

    def test_private_channel_does_not_notify_a_replaced_member(self, emit_game):
        state = emit_game()
        channel = Channel.objects.create(
            game=state["game"], name="Private", private=True
        )
        sender = state["active_one"]
        channel.members.set([sender, state["replaced"], state["replacement"]])
        message = ChannelMessage.objects.create(
            channel=channel, sender=sender, body="hi"
        )
        result = resolve_recipients("channel_message", message=message)
        assert result == {state["replacement"].user_id}

    def test_muted_channel_member_is_not_notified(self, emit_game):
        state = emit_game()
        channel = Channel.objects.create(
            game=state["game"], name="Global", private=False
        )
        sender = state["active_one"]
        ChannelMember.objects.create(
            channel=channel,
            member=state["active_two"],
            muted_indefinitely=True,
        )
        message = ChannelMessage.objects.create(
            channel=channel, sender=sender, body="hi"
        )

        result = resolve_recipients("channel_message", message=message)

        assert state["active_two"].user_id not in result
        assert state["eliminated"].user_id in result

    def test_expired_channel_mute_does_not_suppress_notification(self, emit_game):
        state = emit_game()
        channel = Channel.objects.create(
            game=state["game"], name="Global", private=False
        )
        sender = state["active_one"]
        ChannelMember.objects.create(
            channel=channel,
            member=state["active_two"],
            muted_until=timezone.now() - timedelta(minutes=1),
        )
        message = ChannelMessage.objects.create(
            channel=channel, sender=sender, body="hi"
        )

        result = resolve_recipients("channel_message", message=message)

        assert state["active_two"].user_id in result


@pytest.mark.django_db
def test_channel_message_notification_uses_display_name(
    active_game, in_memory_procrastinate
):
    sender_member = active_game.members.first()
    recipient_member = active_game.members.exclude(id=sender_member.id).first()
    channel = Channel.objects.create(
        game=active_game, name="Global Press", private=False
    )

    _send_channel_message(channel, sender_member, "Hello everyone")

    notification = assert_notification(recipient_member.user, "channel_message")
    expected_prefix = f"{sender_member.name}: "
    assert notification.body.startswith(
        expected_prefix
    ), f"Expected notification body to start with display name '{expected_prefix}', got: '{notification.body}'"
    assert (
        notification.body.split(": ", 1)[0] != sender_member.user.username
    ), f"Notification body should not use username '{sender_member.user.username}' as the sender prefix"


@pytest.mark.django_db
def test_channel_message_notification_is_tagged_with_the_channel(
    active_game, in_memory_procrastinate
):
    sender_member = active_game.members.first()
    recipient_member = active_game.members.exclude(id=sender_member.id).first()
    channel = Channel.objects.create(
        game=active_game, name="Global Press", private=False
    )

    _send_channel_message(channel, sender_member, "Hello everyone")

    assert_notification(
        recipient_member.user, "channel_message", tag=f"channel-{channel.id}"
    )


@pytest.mark.django_db
def test_channel_message_notifications_in_different_channels_are_tagged_apart(
    active_game, in_memory_procrastinate
):
    sender_member = active_game.members.first()
    recipient_member = active_game.members.exclude(id=sender_member.id).first()
    one = Channel.objects.create(game=active_game, name="Global Press", private=False)
    two = Channel.objects.create(game=active_game, name="Back Channel", private=False)

    _send_channel_message(one, sender_member, "Hello everyone")
    _send_channel_message(two, sender_member, "Psst")

    tags = set(
        _push("channel_message")
        .filter(notification__recipient=recipient_member.user)
        .values_list("tag", flat=True)
    )
    assert tags == {f"channel-{one.id}", f"channel-{two.id}"}


@pytest.mark.django_db
def test_channel_message_notification_deleted_user(
    active_game, in_memory_procrastinate
):
    sender_member = active_game.members.first()
    recipient_member = active_game.members.exclude(id=sender_member.id).first()
    channel = Channel.objects.create(
        game=active_game, name="Global Press", private=False
    )

    sender_member.user = None
    sender_member.save()

    _send_channel_message(channel, sender_member, "Ghost message")

    assert_notification(
        recipient_member.user, "channel_message", body="Deleted User: Ghost message"
    )


@pytest.mark.django_db
def test_channel_message_notification_masks_sender_in_anonymous_game(
    active_game, in_memory_procrastinate
):
    active_game.anonymous = True
    active_game.save()
    sender_member = active_game.members.first()
    recipient_member = active_game.members.exclude(id=sender_member.id).first()
    channel = Channel.objects.create(
        game=active_game, name="Global Press", private=False
    )

    _send_channel_message(channel, sender_member, "Hello everyone")

    notification = assert_notification(recipient_member.user, "channel_message")
    assert notification.body.startswith("Anonymous: ")
    assert sender_member.name not in notification.body


class TestDrawProposalNotification:

    @pytest.mark.django_db
    def test_active_member_notified_with_correct_content(
        self,
        draw_notification_game_factory,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = draw_notification_game_factory()
        DrawProposal.objects.propose(game, italy.user)

        notification = assert_notification(
            secondary_user, "draw_proposal", title=game.name
        )
        assert italy.name in notification.body

    @pytest.mark.django_db
    def test_proposer_masked_in_anonymous_game(
        self,
        draw_notification_game_factory,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = draw_notification_game_factory()
        game.anonymous = True
        game.save()
        DrawProposal.objects.propose(game, italy.user)

        notification = assert_notification(
            secondary_user, "draw_proposal", body="Anonymous has proposed a draw."
        )
        assert italy.name not in notification.body

    @pytest.mark.django_db
    def test_proposer_excluded_from_notification(
        self,
        draw_notification_game_factory,
        primary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = draw_notification_game_factory()
        DrawProposal.objects.propose(game, italy.user)

        assert not Notification.objects.filter(
            recipient=primary_user, event_type="draw_proposal"
        ).exists()

    @pytest.mark.django_db
    def test_eliminated_member_not_notified(
        self,
        draw_notification_game_factory,
        tertiary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = draw_notification_game_factory()
        game.members.create(user=tertiary_user, eliminated_at=timezone.now())

        DrawProposal.objects.propose(game, italy.user)

        assert not Notification.objects.filter(
            recipient=tertiary_user, event_type="draw_proposal"
        ).exists()

    @pytest.mark.django_db
    def test_civil_disorder_member_not_notified(
        self,
        draw_notification_game_factory,
        tertiary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = draw_notification_game_factory()
        game.members.create(user=tertiary_user, civil_disorder_at=timezone.now())

        DrawProposal.objects.propose(game, italy.user)

        assert not Notification.objects.filter(
            recipient=tertiary_user, event_type="draw_proposal"
        ).exists()

    @pytest.mark.django_db
    def test_kicked_member_not_notified(
        self,
        draw_notification_game_factory,
        tertiary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = draw_notification_game_factory()
        game.members.create(user=tertiary_user, removed_at=timezone.now())

        DrawProposal.objects.propose(game, italy.user)

        assert not Notification.objects.filter(
            recipient=tertiary_user, event_type="draw_proposal"
        ).exists()

    @pytest.mark.django_db
    def test_rejection_names_the_proposer_nation_and_links_to_proposals(
        self,
        draw_notification_game_factory,
        tertiary_user,
    ):
        game, italy, germany = draw_notification_game_factory()
        game.anonymous = True
        game.save()

        rendered = render_push(
            "draw_proposal_rejected",
            game=game,
            phase=game.current_phase,
            actor=tertiary_user,
            nation_name=italy.nation.name,
        )

        assert (
            rendered["body"]
            == f"The draw proposal from {italy.nation.name} has been rejected."
        )
        assert rendered["link"].endswith(
            f"/phase/{game.current_phase.id}/draw-proposals"
        )

    @pytest.mark.django_db
    def test_rejection_excludes_the_voter(
        self,
        draw_notification_game_factory,
        primary_user,
        secondary_user,
    ):
        game, italy, germany = draw_notification_game_factory()

        result = resolve_recipients(
            "draw_proposal_rejected",
            game=game,
            phase=game.current_phase,
            actor=secondary_user,
            recipients=[primary_user.id, secondary_user.id],
        )

        assert result == {primary_user.id}

    @pytest.mark.django_db
    def test_phase_resolution_reports_proposals_left_without_an_outcome(
        self,
        draw_notification_game_factory,
        primary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = draw_notification_game_factory()
        phase = game.current_phase
        DrawProposal.objects.propose(game, italy.user)

        Phase.objects._emit_phase_resolved(phase)

        assert_notification(
            primary_user,
            "phase_resolved",
            body=f"{phase.name} has been resolved. The draw proposal from {italy.nation.name} has expired.",
        )

    @pytest.mark.django_db
    def test_phase_resolution_lists_every_expired_proposal(
        self,
        draw_notification_game_factory,
        draw_proposal_factory,
        primary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = draw_notification_game_factory()
        phase = game.current_phase
        for proposer in (italy, germany):
            draw_proposal_factory(
                game=game,
                created_by=proposer,
                phase=phase,
                included_member_ids=[italy.id, germany.id],
            )

        Phase.objects._emit_phase_resolved(phase)

        assert_notification(
            primary_user,
            "phase_resolved",
            body=(
                f"{phase.name} has been resolved. "
                f"The draw proposals from {italy.nation.name} and {germany.nation.name} have expired."
            ),
        )

    @pytest.mark.django_db
    def test_phase_resolution_omits_rejected_and_cancelled_proposals(
        self,
        draw_notification_game_factory,
        primary_user,
        in_memory_procrastinate,
    ):
        game, italy, germany = draw_notification_game_factory()
        phase = game.current_phase
        rejected = DrawProposal.objects.propose(game, italy.user)
        rejected.votes.filter(member=germany).update(accepted=False)
        cancelled = DrawProposal.objects.propose(game, germany.user)
        cancelled.cancelled_at = timezone.now()
        cancelled.save()

        Phase.objects._emit_phase_resolved(phase)

        assert_notification(
            primary_user, "phase_resolved", body=f"{phase.name} has been resolved."
        )


class TestGameEndNotifications:

    @pytest.mark.django_db
    def test_draw_notifies_all_members_with_draw_body(
        self,
        end_game_notification_game_factory,
        primary_user,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, phase, italy, germany = end_game_notification_game_factory()
        victory = Victory.objects.create(game=game, winning_phase=phase)
        victory.members.add(italy, germany)

        game.emit_game_ended()

        for recipient in (primary_user, secondary_user):
            notification = assert_notification(recipient, "game_draw")
            assert italy.name in notification.body
            assert germany.name in notification.body

    @pytest.mark.django_db
    def test_solo_win_sends_congratulations_to_winner(
        self,
        end_game_notification_game_factory,
        primary_user,
        in_memory_procrastinate,
    ):
        game, phase, italy, germany = end_game_notification_game_factory()
        victory = Victory.objects.create(game=game, winning_phase=phase)
        victory.members.add(italy)

        game.emit_game_ended()

        notification = assert_notification(primary_user, "game_solo_win")
        assert "Congratulations" in notification.body

    @pytest.mark.django_db
    def test_solo_win_sends_loser_message_to_non_winners(
        self,
        end_game_notification_game_factory,
        secondary_user,
        in_memory_procrastinate,
    ):
        game, phase, italy, germany = end_game_notification_game_factory()
        victory = Victory.objects.create(game=game, winning_phase=phase)
        victory.members.add(italy)

        game.emit_game_ended()

        notification = assert_notification(secondary_user, "game_solo_loss")
        assert italy.name in notification.body
        assert "Better luck" in notification.body


class TestPhaseResolvedNotification:

    def _make_active_phase(self, variant, scheduled_resolution, member_user):
        game = Game.objects.create(
            variant=variant,
            name="Notify Test",
            status=GameStatus.ACTIVE,
            deadline_mode=DeadlineMode.FIXED_TIME,
            movement_frequency=PhaseFrequency.DAILY,
        )
        game.members.create(user=member_user)
        return Phase.objects.create(
            game=game,
            variant=variant,
            season="Spring",
            year=1901,
            type="Movement",
            ordinal=1,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=scheduled_resolution,
        )

    @pytest.mark.django_db
    def test_resolution_before_deadline_sends_phase_resolved_early(
        self,
        classical_variant,
        primary_user,
        in_memory_procrastinate,
    ):
        phase = self._make_active_phase(
            classical_variant, timezone.now() + timedelta(hours=12), primary_user
        )

        Phase.objects._emit_phase_resolved(phase)

        assert_notification(
            primary_user,
            "phase_resolved_early",
            body=f"{phase.name} has been resolved early — all players have confirmed their orders.",
        )

    @pytest.mark.django_db
    def test_resolution_at_deadline_sends_phase_resolved(
        self,
        classical_variant,
        primary_user,
        in_memory_procrastinate,
    ):
        phase = self._make_active_phase(
            classical_variant, timezone.now() - timedelta(minutes=1), primary_user
        )

        Phase.objects._emit_phase_resolved(phase)

        assert_notification(
            primary_user, "phase_resolved", body=f"{phase.name} has been resolved."
        )

    @pytest.mark.django_db
    def test_game_ending_phase_without_deadline_sends_phase_resolved(
        self,
        classical_variant,
        primary_user,
        in_memory_procrastinate,
    ):
        phase = self._make_active_phase(classical_variant, None, primary_user)

        Phase.objects._emit_phase_resolved(phase)

        assert_notification(primary_user, "phase_resolved")

    @pytest.mark.django_db
    def test_duration_game_early_resolution_still_sends_phase_resolved(
        self,
        classical_variant,
        primary_user,
        in_memory_procrastinate,
    ):
        game = Game.objects.create(
            variant=classical_variant,
            name="Duration Notify Test",
            status=GameStatus.ACTIVE,
            deadline_mode=DeadlineMode.DURATION,
        )
        game.members.create(user=primary_user)
        phase = Phase.objects.create(
            game=game,
            variant=classical_variant,
            season="Spring",
            year=1901,
            type="Movement",
            ordinal=1,
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=timezone.now() + timedelta(hours=12),
        )

        Phase.objects._emit_phase_resolved(phase)

        assert_notification(primary_user, "phase_resolved")


class TestEnteredCivilDisorderNotification:

    @staticmethod
    def _game_with_member(variant, user):
        game = Game.objects.create(
            variant=variant,
            name="Civil Disorder Notify Test",
            status=GameStatus.ACTIVE,
        )
        game.members.create(user=user)
        return game

    @pytest.mark.django_db
    def test_notification_is_headed_by_the_game_name(
        self, classical_variant, primary_user, in_memory_procrastinate
    ):
        game = self._game_with_member(classical_variant, primary_user)

        emit("entered_civil_disorder", game=game, recipients=[primary_user.id])

        assert_notification(primary_user, "entered_civil_disorder", title=game.name)

    @pytest.mark.django_db
    def test_notification_body_names_the_game(
        self, classical_variant, primary_user, in_memory_procrastinate
    ):
        game = self._game_with_member(classical_variant, primary_user)

        emit("entered_civil_disorder", game=game, recipients=[primary_user.id])

        delivery = _push("entered_civil_disorder").first()
        assert delivery.body == (
            f"You have entered civil disorder in {game.name} and have left the game. "
            "Your units hold each turn and your seat is open for another player."
        )

    @pytest.mark.django_db
    def test_notification_links_to_the_game(
        self, classical_variant, primary_user, in_memory_procrastinate
    ):
        game = self._game_with_member(classical_variant, primary_user)

        emit("entered_civil_disorder", game=game, recipients=[primary_user.id])

        delivery = _push("entered_civil_disorder").first()
        assert delivery.link == f"{settings.FRONTEND_URL}/game/{game.id}"


class TestNotificationDeliveryBroadcast:
    @pytest.mark.django_db
    def test_creates_pending_row_per_recipient(
        self, user_factory, in_memory_procrastinate
    ):
        one, two = user_factory(), user_factory()
        notifications = Notification.objects.bulk_create(
            [
                Notification(recipient_id=u.id, event_type="phase_resolved")
                for u in (one, two)
            ]
        )

        NotificationDelivery.objects.broadcast(
            notifications,
            _StubSpec(
                _rendered_push(
                    body="Spring 1901 has been resolved.",
                    link="https://example.test/game/1",
                )
            ),
        )

        assert _push("phase_resolved").count() == 2
        for user in (one, two):
            delivery = _push("phase_resolved").get(notification__recipient=user)
            assert delivery.status == NotificationDelivery.Status.PENDING
            assert delivery.body == "Spring 1901 has been resolved."
            assert delivery.link == "https://example.test/game/1"

    @pytest.mark.django_db
    def test_defers_single_batched_deliver_job(
        self, user_factory, in_memory_procrastinate
    ):
        one, two = user_factory(), user_factory()
        notifications = Notification.objects.bulk_create(
            [
                Notification(recipient_id=u.id, event_type="game_start")
                for u in (one, two)
            ]
        )

        NotificationDelivery.objects.broadcast(
            notifications, _StubSpec(_rendered_push())
        )

        jobs = _deliver_jobs(in_memory_procrastinate)
        assert len(jobs) == 1
        assert set(jobs[0]["args"]["delivery_ids"]) == set(
            NotificationDelivery.objects.filter(
                notification__in=notifications
            ).values_list("id", flat=True)
        )


class TestCreateFromEvent:
    @pytest.mark.django_db
    def test_empty_recipients_is_noop(
        self, game_factory, classical_variant, in_memory_procrastinate
    ):
        game = game_factory(variant=classical_variant)

        created = Notification.objects.create_from_event(
            "elimination", build_context("elimination", game=game, recipients=[])
        )

        assert created == []
        assert Notification.objects.filter(event_type="elimination").count() == 0
        assert _deliver_jobs(in_memory_procrastinate) == []

    @pytest.mark.django_db
    def test_none_recipient_ids_are_filtered(
        self, user_factory, game_factory, classical_variant, in_memory_procrastinate
    ):
        one = user_factory()
        game = game_factory(variant=classical_variant)

        Notification.objects.create_from_event(
            "elimination",
            build_context("elimination", game=game, recipients=[one.id, None]),
        )

        assert Notification.objects.filter(event_type="elimination").count() == 1


class TestNotificationDeliver:
    @pytest.mark.django_db
    def test_marks_recipients_sent(
        self, user_factory, mock_send_notification_to_users, in_memory_procrastinate
    ):
        one = user_factory()
        notifications = Notification.objects.bulk_create(
            [Notification(recipient_id=one.id, event_type="game_start")]
        )
        NotificationDelivery.objects.broadcast(
            notifications, _StubSpec(_rendered_push())
        )
        deliveries = NotificationDelivery.objects.filter(notification__in=notifications)

        deliver(delivery_ids=[d.id for d in deliveries])

        for delivery in deliveries:
            delivery.refresh_from_db()
            assert delivery.status == NotificationDelivery.Status.SENT

    @pytest.mark.django_db
    def test_sends_one_batched_push_to_all_recipients(
        self, user_factory, mock_send_notification_to_users, in_memory_procrastinate
    ):
        one, two = user_factory(), user_factory()
        notifications = Notification.objects.bulk_create(
            [
                Notification(recipient_id=u.id, event_type="game_start")
                for u in (one, two)
            ]
        )
        NotificationDelivery.objects.broadcast(
            notifications, _StubSpec(_rendered_push(data={"game_id": "1"}))
        )
        deliveries = NotificationDelivery.objects.filter(notification__in=notifications)

        deliver(delivery_ids=[d.id for d in deliveries])

        call = mock_send_notification_to_users.call_args
        assert set(call.kwargs["user_ids"]) == {one.id, two.id}
        assert call.kwargs["notification_type"] == "game_start"
        assert call.kwargs["body"] == "Started"

    @pytest.mark.django_db
    def test_passes_the_delivery_tag_to_the_transport(
        self, user_factory, mock_send_notification_to_users, in_memory_procrastinate
    ):
        one = user_factory()
        notifications = Notification.objects.bulk_create(
            [Notification(recipient_id=one.id, event_type="channel_message")]
        )
        NotificationDelivery.objects.broadcast(
            notifications, _StubSpec(_rendered_push(tag="channel-7"))
        )
        deliveries = NotificationDelivery.objects.filter(notification__in=notifications)

        deliver(delivery_ids=[d.id for d in deliveries])

        assert mock_send_notification_to_users.call_args.kwargs["tag"] == "channel-7"

    @pytest.mark.django_db
    def test_missing_ids_is_noop(
        self, mock_send_notification_to_users, in_memory_procrastinate
    ):
        deliver(delivery_ids=[9999])

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_already_sent_delivery_is_not_resent(
        self, user_factory, mock_send_notification_to_users
    ):
        delivery = _push_delivery(
            user_factory(), status=NotificationDelivery.Status.SENT
        )

        deliver(delivery_ids=[delivery.id])

        mock_send_notification_to_users.assert_not_called()

    @pytest.mark.django_db
    def test_pending_delivery_in_a_partly_sent_batch_is_still_sent(
        self, user_factory, mock_send_notification_to_users
    ):
        one, two = user_factory(), user_factory()
        sent = _push_delivery(one, status=NotificationDelivery.Status.SENT)
        pending = _push_delivery(two)

        deliver(delivery_ids=[sent.id, pending.id])

        assert mock_send_notification_to_users.call_args.kwargs["user_ids"] == [two.id]

    @pytest.mark.django_db
    def test_delivery_older_than_max_age_is_expired_not_sent(
        self, user_factory, mock_send_notification_to_users
    ):
        delivery = _push_delivery(user_factory())
        _backdate(delivery, timedelta(hours=DELIVER_MAX_AGE_HOURS, minutes=1))

        deliver(delivery_ids=[delivery.id])

        mock_send_notification_to_users.assert_not_called()
        delivery.refresh_from_db()
        assert delivery.status == NotificationDelivery.Status.EXPIRED

    @pytest.mark.django_db
    def test_fresh_delivery_in_a_partly_stale_batch_is_still_sent(
        self, user_factory, mock_send_notification_to_users
    ):
        one, two = user_factory(), user_factory()
        stale = _push_delivery(one)
        _backdate(stale, timedelta(hours=DELIVER_MAX_AGE_HOURS, minutes=1))
        fresh = _push_delivery(two)

        deliver(delivery_ids=[stale.id, fresh.id])

        assert mock_send_notification_to_users.call_args.kwargs["user_ids"] == [two.id]
        stale.refresh_from_db()
        fresh.refresh_from_db()
        assert stale.status == NotificationDelivery.Status.EXPIRED
        assert fresh.status == NotificationDelivery.Status.SENT

    @pytest.mark.django_db
    def test_undispatched_recipient_is_marked_failed_with_the_reason(
        self, user_factory, mock_send_notification_to_users
    ):
        delivery = _push_delivery(user_factory())
        mock_send_notification_to_users.side_effect = lambda user_ids, **kwargs: {
            user_id: NO_ACTIVE_DEVICE_ERROR for user_id in user_ids
        }

        deliver(delivery_ids=[delivery.id])

        delivery.refresh_from_db()
        assert delivery.status == NotificationDelivery.Status.FAILED
        assert delivery.error == NO_ACTIVE_DEVICE_ERROR

    @pytest.mark.django_db
    def test_dispatched_recipient_in_a_partly_failed_batch_is_still_sent(
        self, user_factory, mock_send_notification_to_users
    ):
        one, two = user_factory(), user_factory()
        failed = _push_delivery(one)
        sent = _push_delivery(two)
        mock_send_notification_to_users.side_effect = lambda user_ids, **kwargs: {
            one.id: NO_ACTIVE_DEVICE_ERROR,
            two.id: None,
        }

        deliver(delivery_ids=[failed.id, sent.id])

        failed.refresh_from_db()
        sent.refresh_from_db()
        assert failed.status == NotificationDelivery.Status.FAILED
        assert failed.error == NO_ACTIVE_DEVICE_ERROR
        assert sent.status == NotificationDelivery.Status.SENT
        assert sent.error is None

    @pytest.mark.django_db
    def test_transport_error_marks_every_recipient_failed(
        self, user_factory, mock_send_notification_to_users
    ):
        one, two = user_factory(), user_factory()
        first = _push_delivery(one)
        second = _push_delivery(two)
        mock_send_notification_to_users.side_effect = RuntimeError(
            "firebase unreachable"
        )

        deliver(delivery_ids=[first.id, second.id])

        for delivery in (first, second):
            delivery.refresh_from_db()
            assert delivery.status == NotificationDelivery.Status.FAILED
            assert delivery.error == "firebase unreachable"

    @pytest.mark.django_db
    def test_delivery_whose_recipient_was_deleted_is_marked_failed(
        self, user_factory, mock_send_notification_to_users
    ):
        delivery = _push_delivery(user_factory())
        Notification.objects.filter(id=delivery.notification_id).update(recipient=None)

        deliver(delivery_ids=[delivery.id])

        delivery.refresh_from_db()
        assert delivery.status == NotificationDelivery.Status.FAILED
        assert delivery.error == NO_RECIPIENT_ERROR


class TestSendNotificationToUsers:
    @pytest.mark.django_db
    @override_settings(FIREBASE_APP=None)
    def test_reports_every_user_as_failed_when_firebase_is_not_configured(
        self, user_factory
    ):
        one, two = user_factory(), user_factory()

        results = send_notification_to_users(
            user_ids=[one.id, two.id],
            title="Game",
            body="Started",
            notification_type="game_start",
        )

        assert results == {
            one.id: FIREBASE_UNCONFIGURED_ERROR,
            two.id: FIREBASE_UNCONFIGURED_ERROR,
        }

    def test_reports_nothing_for_an_empty_recipient_list(self):
        results = send_notification_to_users(
            user_ids=[], title="Game", body="Started", notification_type="game_start"
        )

        assert results == {}


class TestPushResultsByUser:
    def test_user_whose_token_fcm_accepted_is_dispatched(self):
        results = push_results_by_user([1], {1: ["token-1"]}, _fcm_result(["token-1"]))

        assert results == {1: None}

    def test_user_without_an_active_device_is_reported_as_failed(self):
        results = push_results_by_user(
            [1, 2], {1: ["token-1"]}, _fcm_result(["token-1"])
        )

        assert results == {1: None, 2: NO_ACTIVE_DEVICE_ERROR}

    def test_user_whose_only_token_fcm_rejected_carries_the_rejection_reason(self):
        result = _fcm_result(
            ["token-1"], {"token-1": Exception("Requested entity was not found")}
        )

        results = push_results_by_user([1], {1: ["token-1"]}, result)

        assert results == {1: "Requested entity was not found"}

    def test_user_with_one_accepted_token_is_dispatched_despite_another_being_rejected(
        self,
    ):
        result = _fcm_result(
            ["token-1", "token-2"],
            {"token-1": Exception("Requested entity was not found")},
        )

        results = push_results_by_user([1], {1: ["token-1", "token-2"]}, result)

        assert results == {1: None}

    def test_user_is_failed_only_when_every_one_of_their_tokens_is_rejected(self):
        result = _fcm_result(
            ["token-1", "token-2", "token-3"],
            {
                "token-1": Exception("Requested entity was not found"),
                "token-2": Exception("Requested entity was not found"),
            },
        )

        results = push_results_by_user(
            [1, 2], {1: ["token-1", "token-2"], 2: ["token-3"]}, result
        )

        assert results == {1: "Requested entity was not found", 2: None}


class TestUnexpectedRejections:
    def test_rejection_of_a_deactivated_token_is_expected(self):
        result = _fcm_result(
            ["token-1"],
            {"token-1": Exception("NotRegistered")},
            deactivated=["token-1"],
        )

        assert unexpected_rejections(result) == []

    def test_rejection_of_a_token_left_active_is_unexpected(self):
        invalid_argument = Exception("Request contains an invalid argument.")
        result = _fcm_result(
            ["token-1", "token-2"],
            {"token-1": Exception("NotRegistered"), "token-2": invalid_argument},
            deactivated=["token-1"],
        )

        assert unexpected_rejections(result) == [invalid_argument]


class TestNotificationPrune:
    @pytest.mark.django_db
    def test_prunes_rows_older_than_cutoff(self, user_factory, in_memory_procrastinate):
        one = user_factory()
        old = Notification.objects.bulk_create(
            [Notification(recipient_id=one.id, event_type="game_start")]
        )[0]
        Notification.objects.filter(id=old.id).update(
            created_at=timezone.now() - timedelta(days=PRUNE_AFTER_DAYS + 1)
        )
        recent = Notification.objects.bulk_create(
            [Notification(recipient_id=one.id, event_type="game_start")]
        )[0]

        prune(timestamp=0)

        assert not Notification.objects.filter(id=old.id).exists()
        assert Notification.objects.filter(id=recent.id).exists()


class TestBuildPushMessage:
    def test_sets_matching_expiry_on_every_transport(self):
        now = timezone.now()
        with patch("notification.utils.timezone.now", return_value=now):
            message = build_push_message("Game", "Started", "game_start")

        assert message.android.ttl == PUSH_TTL
        assert message.apns.headers["apns-expiration"] == str(
            int((now + PUSH_TTL).timestamp())
        )
        assert message.webpush.headers["TTL"] == str(int(PUSH_TTL.total_seconds()))

    def test_adds_event_type_to_data_without_mutating_the_delivery_payload(self):
        data = {"game_id": "1"}

        message = build_push_message("Game", "Started", "game_start", data)

        assert message.data == {"game_id": "1", "type": "game_start"}
        assert data == {"game_id": "1"}

    def test_collapses_on_the_tag_across_every_transport(self):
        message = build_push_message(
            "Game", "Hello", "channel_message", tag="channel-7"
        )

        assert message.android.notification.tag == "channel-7"
        assert message.android.collapse_key == "channel-7"
        assert message.apns.headers["apns-collapse-id"] == "channel-7"
        assert message.apns.payload.aps.thread_id == "channel-7"
        assert message.webpush.headers["Topic"] == build_webpush_topic("channel-7")

    def test_untagged_message_carries_no_collapse_instruction(self):
        message = build_push_message("Game", "Started", "game_start")

        assert message.android.notification is None
        assert message.android.collapse_key is None
        assert "apns-collapse-id" not in message.apns.headers
        assert message.apns.payload is None
        assert "Topic" not in message.webpush.headers

    def test_different_tags_collapse_separately(self):
        one = build_push_message("Game", "Started", "game_start", tag="game-a")
        two = build_push_message("Game", "Started", "game_start", tag="game-b")

        assert (
            one.apns.headers["apns-collapse-id"] != two.apns.headers["apns-collapse-id"]
        )
        assert one.webpush.headers["Topic"] != two.webpush.headers["Topic"]

    def test_push_tag_keeps_a_tag_that_fits(self):
        assert build_push_tag(
            "game-the-assault-of-the-adroit-advertisement-65162925"
        ) == ("game-the-assault-of-the-adroit-advertisement-65162925")

    def test_push_tag_shortens_a_tag_that_does_not_fit(self):
        tag = "game-the-contest-of-the-contumacious-comb-mirror-reality-ffd02c0a"

        assert len(build_push_tag(tag)) <= PUSH_TAG_MAX_LENGTH
        assert build_push_tag(tag) == build_push_tag(tag)
        assert build_push_tag(tag) != build_push_tag(f"{tag}-admin")

    def test_webpush_topic_fits_the_header_limit(self):
        topic = build_webpush_topic(
            "game-the-assault-of-the-adroit-advertisement-65162925"
        )

        assert len(topic) <= 32
        assert re.fullmatch(r"[A-Za-z0-9_-]+", topic)
