from django.conf import settings

from harness.adapter import data_to_context
from harness.tasks import reply
from inference.constants import InferenceProvider
from inference.models import Inference


def run_reply(*, data, channel_id, phase, member, channel):
    context = data_to_context(data)
    inference = Inference.objects.run(
        provider=InferenceProvider.ANTHROPIC,
        model=settings.BOT_LLM_MODEL,
        task="reply",
        system=reply.system_prompt(),
        user_content=reply.user_prompt(context, channel_id),
        output_schema=reply.OUTPUT_SCHEMA,
        phase=phase,
        member=member,
        channel=channel,
    )
    return reply.parse_completion(inference.response)
