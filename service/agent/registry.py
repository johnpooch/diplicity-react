from common.constants import UserKind

from agent.constants import AgentTaskKind

REGISTRY = {}


def register(event_type):
    def decorator(cls):
        cls.event_type = event_type
        REGISTRY[event_type] = cls
        return cls

    return decorator


def get_spec(event_type, context):
    spec_class = REGISTRY.get(event_type)
    if spec_class is None:
        return None
    return spec_class(context)


class AgentTaskSpec:
    event_type = None

    def __init__(self, context):
        self.context = context

    def get_tasks(self):
        raise NotImplementedError


@register("channel_message")
class ChannelMessageSpec(AgentTaskSpec):
    def get_tasks(self):
        actor = self.context.actor
        if actor is None or actor.profile.is_bot:
            return []
        bot_members = self.context.channel.members.filter(
            user__profile__kind=UserKind.LLM
        ).select_related("user")
        return [
            {
                "kind": AgentTaskKind.REPLY,
                "member": member,
                "phase": self.context.phase,
                "message": self.context.message,
            }
            for member in bot_members
        ]
