import json
from datetime import timedelta
from unittest.mock import Mock, patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from agent import tasks
from agent.api_client import ApiClient, bot_request_host
from agent.constants import AgentTaskKind, AgentTaskStatus
from agent.models import AgentTask
from channel.models import ChannelMessage
from common.constants import OrderType, UserKind
from inference.clients.base import InferenceResult
from inference.models import Inference
from order.models import Order
from user_profile.models import UserProfile


def _inference_result(text):
    return InferenceResult(
        text=text,
        model="test-model",
        input_tokens=100,
        output_tokens=20,
        cache_read_tokens=50,
        cache_write_tokens=5,
    )


def _mock_inference_client(text):
    client = Mock()
    client.complete.return_value = _inference_result(text)
    return client


def _reply_response(message):
    return json.dumps({"reasoning": "because", "message": message})


class TestDumbbotRouting:

    @pytest.mark.django_db
    def test_human_message_does_not_defer_reply_for_dumbbot(
        self, bot_public_channel_factory, in_memory_procrastinate, bot_user
    ):
        game, channel = bot_public_channel_factory()
        UserProfile.objects.filter(user=bot_user).update(kind=UserKind.DUMBBOT)

        human_client = APIClient()
        human_client.force_authenticate(user=game.created_by)
        response = human_client.post(
            reverse("channel-message-create", args=[game.id, channel.id]),
            {"body": "Hello bot"},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED

        assert not AgentTask.objects.filter(kind=AgentTaskKind.REPLY).exists()


class TestBotRequestHost:

    def test_returns_first_concrete_host(self, settings):
        settings.ALLOWED_HOSTS = ["example.com", "localhost"]
        assert bot_request_host() == "example.com"

    def test_strips_leading_dot(self, settings):
        settings.ALLOWED_HOSTS = [".railway.app"]
        assert bot_request_host() == "railway.app"

    def test_falls_back_to_testserver_for_wildcard(self, settings):
        settings.ALLOWED_HOSTS = ["*"]
        assert bot_request_host() == "testserver"


class TestGetChannels:

    @pytest.mark.django_db
    def test_returns_every_readable_channel_with_its_full_history(
        self, bot_game_with_channel_history, bot_user
    ):
        game = bot_game_with_channel_history

        channels = ApiClient(bot_user).get_channels(game.id)

        resolved = "Spring 1901, Movement has been resolved"
        assert [
            (
                channel["name"],
                channel["title"],
                channel["muted"],
                len(channel["messages"]),
                [event["text"] for event in channel["events"]],
            )
            for channel in channels
        ] == [
            ("Public Press", "", False, 230, [resolved]),
            ("Empty", "", False, 0, [resolved]),
            (
                "Germany, Italy",
                "Allies",
                True,
                150,
                [resolved, "Italy renamed the channel to Allies"],
            ),
        ]


def _agent_run_jobs(connector):
    return [j for j in connector.jobs.values() if j["task_name"] == "agent.run"]


def _run_jobs_for(connector, task):
    return [
        j for j in _agent_run_jobs(connector) if j["args"] == {"agent_task_id": task.id}
    ]


class TestReplyTask:

    @pytest.mark.django_db
    def test_reply_posts_message_in_private_channel(
        self,
        bot_private_channel_factory,
        in_memory_procrastinate,
        settings,
        bot_user,
    ):
        settings.BOT_ANTHROPIC_API_KEY = "test-key"
        game, channel = bot_private_channel_factory()
        bot_member = game.members.get(user=bot_user)
        human_member = game.members.get(user=game.created_by)
        ChannelMessage.objects.create(
            channel=channel, sender=human_member, body="Just between us"
        )

        client = _mock_inference_client(_reply_response("Understood."))
        with patch("inference.models.get_inference_client", return_value=client):
            tasks.reply(user_id=bot_user.id, game_id=game.id, channel_id=channel.id)

        assert channel.messages.filter(sender=bot_member, body="Understood.").exists()

    @pytest.mark.django_db
    def test_reply_records_inference_with_channel(
        self, bot_public_channel_factory, in_memory_procrastinate, settings, bot_user
    ):
        settings.BOT_ANTHROPIC_API_KEY = "test-key"
        game, channel = bot_public_channel_factory()
        human_member = game.members.get(user=game.created_by)
        ChannelMessage.objects.create(
            channel=channel, sender=human_member, body="Hi bot"
        )

        client = _mock_inference_client(_reply_response("Hello, human!"))
        with patch("inference.models.get_inference_client", return_value=client):
            tasks.reply(user_id=bot_user.id, game_id=game.id, channel_id=channel.id)

        inference = Inference.objects.get(task="reply")
        assert inference.channel_id == channel.id
        assert inference.member == game.members.get(user=bot_user)

    @pytest.mark.django_db
    def test_reply_truncates_message_over_char_limit(
        self,
        bot_public_channel_factory,
        in_memory_procrastinate,
        settings,
        bot_user,
    ):
        settings.BOT_ANTHROPIC_API_KEY = "test-key"
        game, channel = bot_public_channel_factory()
        bot_member = game.members.get(user=bot_user)
        human_member = game.members.get(user=game.created_by)
        ChannelMessage.objects.create(
            channel=channel, sender=human_member, body="Hi bot"
        )

        overlong = "x" * (settings.CHAT_MESSAGE_MAX_CHARS + 50)
        client = _mock_inference_client(_reply_response(overlong))
        with patch("inference.models.get_inference_client", return_value=client):
            tasks.reply(user_id=bot_user.id, game_id=game.id, channel_id=channel.id)

        message = channel.messages.get(sender=bot_member)
        assert len(message.body) == settings.CHAT_MESSAGE_MAX_CHARS

    @pytest.mark.django_db
    def test_reply_posts_nothing_when_message_empty(
        self,
        bot_public_channel_factory,
        in_memory_procrastinate,
        settings,
        bot_user,
    ):
        settings.BOT_ANTHROPIC_API_KEY = "test-key"
        game, channel = bot_public_channel_factory()
        human_member = game.members.get(user=game.created_by)
        ChannelMessage.objects.create(
            channel=channel, sender=human_member, body="Hi bot"
        )

        client = _mock_inference_client(_reply_response("   "))
        with patch("inference.models.get_inference_client", return_value=client):
            tasks.reply(user_id=bot_user.id, game_id=game.id, channel_id=channel.id)

        assert channel.messages.filter(sender__user=bot_user).count() == 0

    @pytest.mark.django_db
    def test_reply_posts_nothing_when_inference_fails(
        self,
        bot_public_channel_factory,
        in_memory_procrastinate,
        settings,
        bot_user,
    ):
        settings.BOT_ANTHROPIC_API_KEY = "test-key"
        game, channel = bot_public_channel_factory()
        human_member = game.members.get(user=game.created_by)
        ChannelMessage.objects.create(
            channel=channel, sender=human_member, body="Hi bot"
        )

        with patch("inference.clients.anthropic.Anthropic") as mock_anthropic:
            mock_anthropic.return_value.messages.create.side_effect = RuntimeError(
                "boom"
            )
            tasks.reply(user_id=bot_user.id, game_id=game.id, channel_id=channel.id)

        assert channel.messages.filter(sender__user=bot_user).count() == 0


class TestReplyTrigger:

    @pytest.mark.django_db
    def test_human_public_message_creates_task_and_defers_run(
        self,
        bot_public_channel_factory,
        in_memory_procrastinate,
        bot_user,
    ):
        game, channel = bot_public_channel_factory()
        bot_member = game.members.get(user=bot_user)

        human_client = APIClient()
        human_client.force_authenticate(user=game.created_by)
        response = human_client.post(
            reverse("channel-message-create", args=[game.id, channel.id]),
            {"body": "Hello bot"},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED

        task = AgentTask.objects.get(kind=AgentTaskKind.REPLY, member=bot_member)
        assert task.message_id == response.data["id"]
        assert task.message.channel_id == channel.id
        assert task.status == AgentTaskStatus.PENDING

        jobs = _run_jobs_for(in_memory_procrastinate, task)
        assert len(jobs) == 1
        assert jobs[0]["lock"] == f"agent-task-{task.id}"

    @pytest.mark.django_db
    def test_bot_message_does_not_defer_reply(
        self, bot_public_channel_factory, in_memory_procrastinate, bot_user
    ):
        game, channel = bot_public_channel_factory()

        bot_client = APIClient()
        bot_client.force_authenticate(user=bot_user)
        response = bot_client.post(
            reverse("channel-message-create", args=[game.id, channel.id]),
            {"body": "Hi all"},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED

        assert not AgentTask.objects.filter(kind=AgentTaskKind.REPLY).exists()

    @pytest.mark.django_db
    def test_private_channel_message_defers_reply(
        self, bot_public_channel_factory, in_memory_procrastinate, bot_user
    ):
        game, _ = bot_public_channel_factory()
        bot_member = game.members.get(user=bot_user)
        human_member = game.members.get(user=game.created_by)
        private = game.channels.create(name="Private", private=True)
        private.member_channels.create(member=bot_member)
        private.member_channels.create(member=human_member)

        human_client = APIClient()
        human_client.force_authenticate(user=game.created_by)
        response = human_client.post(
            reverse("channel-message-create", args=[game.id, private.id]),
            {"body": "Just between us"},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED

        task = AgentTask.objects.get(kind=AgentTaskKind.REPLY, member=bot_member)
        assert task.message_id == response.data["id"]
        assert task.message.channel_id == private.id

        jobs = _run_jobs_for(in_memory_procrastinate, task)
        assert len(jobs) == 1
        assert jobs[0]["lock"] == f"agent-task-{task.id}"

    @pytest.mark.django_db
    def test_private_channel_without_bot_member_does_not_defer_reply(
        self, bot_public_channel_factory, in_memory_procrastinate, secondary_user
    ):
        game, _ = bot_public_channel_factory()
        human_member = game.members.get(user=game.created_by)
        other_member = game.members.create(user=secondary_user)
        private = game.channels.create(name="Private", private=True)
        private.member_channels.create(member=human_member)
        private.member_channels.create(member=other_member)

        human_client = APIClient()
        human_client.force_authenticate(user=game.created_by)
        response = human_client.post(
            reverse("channel-message-create", args=[game.id, private.id]),
            {"body": "No bots here"},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED

        assert not AgentTask.objects.filter(kind=AgentTaskKind.REPLY).exists()

    @pytest.mark.django_db
    def test_non_bot_game_does_not_defer_reply(
        self, active_game_factory, in_memory_procrastinate
    ):
        game = active_game_factory()
        channel = game.channels.create(name="Public Press", private=False)
        member = game.members.get(user=game.created_by)
        channel.member_channels.create(member=member)

        human_client = APIClient()
        human_client.force_authenticate(user=game.created_by)
        response = human_client.post(
            reverse("channel-message-create", args=[game.id, channel.id]),
            {"body": "Anyone there?"},
            format="json",
        )
        assert response.status_code == status.HTTP_201_CREATED

        assert not AgentTask.objects.exists()
        assert len(_agent_run_jobs(in_memory_procrastinate)) == 0


class TestAgentTaskRun:

    @pytest.mark.django_db
    def test_run_marks_failed_and_reraises_on_error(
        self, bot_public_channel_factory, in_memory_procrastinate, bot_user
    ):
        game, channel = bot_public_channel_factory()
        bot_member = game.members.get(user=bot_user)
        message = ChannelMessage.objects.create(
            channel=channel, sender=game.members.get(user=game.created_by), body="Hi"
        )
        task = AgentTask.objects.enqueue(
            kind=AgentTaskKind.REPLY,
            member=bot_member,
            phase=game.current_phase,
            message=message,
        )

        with patch("agent.tasks.reply", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError):
                tasks.run(agent_task_id=task.id)

        task.refresh_from_db()
        assert task.status == AgentTaskStatus.FAILED
        assert task.last_error == "boom"
        assert task.attempts == 1

    @pytest.mark.django_db
    def test_run_skips_when_task_missing(self, in_memory_procrastinate):
        tasks.run(agent_task_id=999999)

    @pytest.mark.django_db
    def test_enqueue_is_idempotent_for_same_message_and_member(
        self, bot_public_channel_factory, in_memory_procrastinate, bot_user
    ):
        game, channel = bot_public_channel_factory()
        bot_member = game.members.get(user=bot_user)
        message = ChannelMessage.objects.create(
            channel=channel, sender=game.members.get(user=game.created_by), body="Hi"
        )

        for _ in range(2):
            task = AgentTask.objects.enqueue(
                kind=AgentTaskKind.REPLY,
                member=bot_member,
                phase=game.current_phase,
                message=message,
            )

        assert AgentTask.objects.filter(member=bot_member).count() == 1
        assert len(_run_jobs_for(in_memory_procrastinate, task)) == 1

    @pytest.mark.django_db
    def test_run_skips_already_succeeded_task(
        self, member_factory, in_memory_procrastinate
    ):
        task = AgentTask.objects.create(
            kind=AgentTaskKind.REPLY,
            member=member_factory(),
            status=AgentTaskStatus.SUCCEEDED,
            attempts=1,
        )

        with patch("agent.tasks._dispatch") as dispatch:
            tasks.run(agent_task_id=task.id)
            dispatch.assert_not_called()

        task.refresh_from_db()
        assert task.status == AgentTaskStatus.SUCCEEDED
        assert task.attempts == 1


class TestAgentTaskReconcile:

    @pytest.mark.django_db
    def test_redrives_stale_pending_task(self, member_factory, in_memory_procrastinate):
        task = AgentTask.objects.create(
            kind=AgentTaskKind.REPLY, member=member_factory()
        )
        AgentTask.objects.filter(pk=task.pk).update(
            created_at=timezone.now() - timedelta(minutes=5)
        )

        redriven = AgentTask.objects.reconcile()

        assert [t.id for t in redriven] == [task.id]
        assert len(_run_jobs_for(in_memory_procrastinate, task)) == 1

    @pytest.mark.django_db
    def test_repeated_reconcile_queues_one_job_per_task(
        self, member_factory, in_memory_procrastinate
    ):
        task = AgentTask.objects.create(
            kind=AgentTaskKind.REPLY, member=member_factory()
        )
        AgentTask.objects.filter(pk=task.pk).update(
            created_at=timezone.now() - timedelta(minutes=5)
        )

        AgentTask.objects.reconcile()
        AgentTask.objects.reconcile()

        assert len(_run_jobs_for(in_memory_procrastinate, task)) == 1

    @pytest.mark.django_db
    def test_skips_fresh_pending_task(self, member_factory, in_memory_procrastinate):
        task = AgentTask.objects.create(
            kind=AgentTaskKind.REPLY, member=member_factory()
        )

        assert AgentTask.objects.reconcile() == []
        assert _run_jobs_for(in_memory_procrastinate, task) == []

    @pytest.mark.django_db
    def test_redrives_stuck_running_task(self, member_factory, in_memory_procrastinate):
        task = AgentTask.objects.create(
            kind=AgentTaskKind.REPLY,
            member=member_factory(),
            status=AgentTaskStatus.RUNNING,
        )
        AgentTask.objects.filter(pk=task.pk).update(
            started_at=timezone.now() - timedelta(minutes=15)
        )

        redriven = AgentTask.objects.reconcile()

        assert [t.id for t in redriven] == [task.id]
        assert len(_run_jobs_for(in_memory_procrastinate, task)) == 1

    @pytest.mark.django_db
    def test_skips_recent_running_task(self, member_factory, in_memory_procrastinate):
        task = AgentTask.objects.create(
            kind=AgentTaskKind.REPLY,
            member=member_factory(),
            status=AgentTaskStatus.RUNNING,
        )
        AgentTask.objects.filter(pk=task.pk).update(
            started_at=timezone.now() - timedelta(minutes=1)
        )

        assert AgentTask.objects.reconcile() == []

    @pytest.mark.django_db
    def test_skips_succeeded_and_failed_tasks(
        self, member_factory, in_memory_procrastinate
    ):
        for status_value in (AgentTaskStatus.SUCCEEDED, AgentTaskStatus.FAILED):
            task = AgentTask.objects.create(
                kind=AgentTaskKind.REPLY, member=member_factory(), status=status_value
            )
            AgentTask.objects.filter(pk=task.pk).update(
                created_at=timezone.now() - timedelta(minutes=30)
            )

        assert AgentTask.objects.reconcile() == []


class TestReplaceMemberWithBotCommand:

    def _replace(self, game, member, bot="dealmakerbot"):
        call_command(
            "replace_member_with_bot",
            "--game",
            game.id,
            "--nation",
            member.nation.name,
            "--bot",
            bot,
        )

    @pytest.mark.django_db
    def test_seats_the_bot_in_a_new_member_and_removes_the_original(
        self, active_game_factory, in_memory_procrastinate
    ):
        game = active_game_factory()
        member = game.members.first()

        self._replace(game, member)

        replacement = game.members.get(user__username="dealmakerbot")
        assert replacement.nation == member.nation
        assert replacement.left_seat is False

        member.refresh_from_db()
        assert member.removed_at is not None
        assert member.replaced_by == replacement
        assert member.user is not None

    @pytest.mark.django_db
    def test_replacement_joins_every_channel_the_original_was_in(
        self, active_game_factory, in_memory_procrastinate
    ):
        game = active_game_factory()
        member = game.members.first()
        public = game.channels.create(name="Public Press", private=False)
        private = game.channels.create(name="Private", private=True)
        for channel in (public, private):
            channel.member_channels.create(member=member)

        self._replace(game, member)

        replacement = game.members.get(user__username="dealmakerbot")
        assert set(
            replacement.member_channels.values_list("channel_id", flat=True)
        ) == {public.id, private.id}
        assert set(member.member_channels.values_list("channel_id", flat=True)) == {
            public.id,
            private.id,
        }

    @pytest.mark.django_db
    def test_moves_the_current_phase_state_to_the_replacement(
        self, active_game_factory, in_memory_procrastinate
    ):
        game = active_game_factory()
        member = game.members.first()

        self._replace(game, member)

        phase = game.current_phase
        replacement = game.members.get(user__username="dealmakerbot")
        assert phase.phase_states.get(member=member).has_possible_orders is False
        assert phase.phase_states.get(member=replacement).has_possible_orders is True

    @pytest.mark.django_db
    def test_discards_orders_the_replaced_member_left_behind(
        self, active_game_factory, in_memory_procrastinate, classical_london_province
    ):
        game = active_game_factory()
        member = game.members.first()
        phase_state = game.current_phase.phase_states.get(member=member)
        Order.objects.create(
            phase_state=phase_state,
            source=classical_london_province,
            order_type=OrderType.HOLD,
        )

        self._replace(game, member)

        assert not Order.objects.filter(phase_state__member=member).exists()

    @pytest.mark.django_db
    def test_matches_nation_case_insensitively(
        self, active_game_factory, in_memory_procrastinate
    ):
        game = active_game_factory()
        member = game.members.first()

        call_command(
            "replace_member_with_bot",
            "--game",
            game.id,
            "--nation",
            member.nation.name.lower(),
            "--bot",
            "dealmakerbot",
        )

        assert game.members.filter(
            user__username="dealmakerbot", nation=member.nation
        ).exists()

    @pytest.mark.django_db
    def test_replaces_a_seat_abandoned_by_account_deletion(
        self, active_game_factory, in_memory_procrastinate
    ):
        game = active_game_factory()
        member = game.members.first()
        member.user = None
        member.removed_at = timezone.now()
        member.save(update_fields=["user", "removed_at"])

        self._replace(game, member)

        member.refresh_from_db()
        assert member.replaced_by == game.members.get(user__username="dealmakerbot")

    @pytest.mark.django_db
    def test_rejects_a_seat_already_played_by_a_bot(
        self, active_game_factory, in_memory_procrastinate
    ):
        game = active_game_factory()
        member = game.members.first()
        self._replace(game, member)

        with pytest.raises(CommandError, match="already played by a bot"):
            self._replace(game, member, bot="bearbot")

        assert not game.members.filter(user__username="bearbot").exists()

    @pytest.mark.django_db
    def test_rejects_bot_already_in_the_game(
        self, active_game_factory, in_memory_procrastinate
    ):
        game = active_game_factory()
        seated, other = game.members.all()[:2]
        self._replace(game, seated)

        with pytest.raises(CommandError, match="available"):
            self._replace(game, other)

        assert game.members.filter(user__username="dealmakerbot").count() == 1

    @pytest.mark.django_db
    def test_rejects_unknown_nation(self, active_game_factory, in_memory_procrastinate):
        game = active_game_factory()

        with pytest.raises(CommandError, match="no member for nation"):
            call_command(
                "replace_member_with_bot",
                "--game",
                game.id,
                "--nation",
                "Atlantis",
                "--bot",
                "dealmakerbot",
            )

    @pytest.mark.django_db
    def test_rejects_unknown_game(self, active_game_factory, in_memory_procrastinate):
        active_game_factory()

        with pytest.raises(CommandError, match="no game with id"):
            call_command(
                "replace_member_with_bot",
                "--game",
                "not-a-game",
                "--nation",
                "England",
                "--bot",
                "dealmakerbot",
            )
