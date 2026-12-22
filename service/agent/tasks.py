import logging

from django.conf import settings
from procrastinate.contrib.django import app

from agent.api_client import ApiClient, ApiClientError
from agent.constants import AgentTaskKind, AgentTaskStatus
from agent.context import fetch_context
from agent.models import AgentTask
from agent.orchestration import run_reply
from channel.models import Channel
from harness.exceptions import ContextError, ParsingError
from inference.exceptions import InferenceError
from member.models import Member
from phase.models import Phase

logger = logging.getLogger(__name__)


def _phase(data):
    phase_id = data["game"].get("current_phase_id")
    if phase_id is None:
        return None
    return Phase.objects.filter(id=phase_id).first()


def _member(game_id, user_id):
    return Member.objects.filter(game_id=game_id, user_id=user_id).first()


def reply(user_id, game_id, channel_id):
    label = f"agent.reply user={user_id} game={game_id} channel={channel_id}"
    logger.info(f"[{label}] invoked")

    api = ApiClient.for_user(user_id)
    try:
        data = fetch_context(api, game_id)
    except ApiClientError as e:
        logger.error(f"[{label}] aborting: {e}")
        return

    try:
        reply_text = run_reply(
            data=data,
            channel_id=channel_id,
            phase=_phase(data),
            member=_member(game_id, user_id),
            channel=Channel.objects.filter(id=channel_id).first(),
        )
    except (ContextError, InferenceError, ParsingError) as e:
        logger.info(f"[{label}] {e}; staying silent")
        return

    if not reply_text:
        logger.info(f"[{label}] no reply composed; staying silent")
        return

    max_chars = settings.CHAT_MESSAGE_MAX_CHARS
    if len(reply_text) > max_chars:
        logger.info(
            f"[{label}] reply is {len(reply_text)} chars; truncating to {max_chars}"
        )
        reply_text = reply_text[:max_chars].rstrip()

    try:
        api.post_message(game_id, channel_id, reply_text)
    except ApiClientError as e:
        logger.error(f"[{label}] aborting: {e}")
        return

    logger.info(f"[{label}] completed")


def _dispatch(task):
    member = task.member
    if task.kind == AgentTaskKind.REPLY:
        reply(member.user_id, member.game_id, task.message.channel_id)


@app.task(name="agent.run", retry=3)
def run(agent_task_id):
    label = f"agent.run task={agent_task_id}"
    task = (
        AgentTask.objects.select_related("member", "message")
        .filter(id=agent_task_id)
        .first()
    )
    if task is None:
        logger.warning("[%s] no agent task found; skipping", label)
        return
    if task.status == AgentTaskStatus.SUCCEEDED:
        logger.info(f"[{label}] already succeeded; skipping")
        return

    logger.info(f"[{label}] running {task.kind} for member {task.member_id}")
    task.mark_running()
    try:
        _dispatch(task)
    except Exception as e:
        task.mark_failed(e)
        logger.error(f"[{label}] failed: {e}")
        raise
    task.mark_succeeded()
    logger.info(f"[{label}] completed")


@app.periodic(cron="* * * * *")
@app.task(name="agent.reconcile")
def reconcile(timestamp):
    tasks = AgentTask.objects.reconcile()
    if tasks:
        logger.info(f"[agent.reconcile] re-drove {len(tasks)} stalled task(s)")
