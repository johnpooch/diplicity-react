from django.conf import settings

from notification.models import NotificationDelivery
from notification.utils import build_push_tag

Channel = NotificationDelivery.Channel

ANONYMOUS_NAME = "Anonymous"
UNKNOWN_PLAYER_NAME = "Deleted User"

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


def join_names(names):
    names = list(names)
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


class NotificationSpec:
    event_type = None
    exclude_actor = False
    no_link_reason = None

    def __init__(self, context):
        self.context = context

    def get_audience(self):
        return self.context.payload.get("recipients", [])

    def get_recipients(self):
        recipients = {rid for rid in self.get_audience() if rid is not None}
        if self.exclude_actor:
            actor = self.context.actor
            actor_id = getattr(actor, "id", actor)
            recipients.discard(actor_id)
        return recipients

    def get_title(self):
        return self.context.game.name

    def get_body(self):
        raise NotImplementedError

    def get_link(self):
        return self._game_url()

    def get_tag(self):
        if self.context.game is None:
            return None
        return f"game-{self.context.game.id}"

    def _game_url(self):
        return f"{settings.FRONTEND_URL}/game/{self.context.game.id}"

    def _phase_url(self, suffix):
        phase = self.context.phase or self.context.game.current_phase
        if phase is None:
            return self._game_url()
        return f"{self._game_url()}/phase/{phase.id}/{suffix}"

    def render(self):
        link = None if self.no_link_reason else self.get_link()
        return {
            "channel": Channel.PUSH,
            "heading": self.get_title(),
            "body": self.get_body(),
            "link": link,
            "data": self._push_data(link),
            "tag": build_push_tag(self.get_tag()),
        }

    def _push_data(self, link):
        if self.context.game is None:
            return None
        data = {"game_id": str(self.context.game.id)}
        if link is not None:
            data["link"] = link
        return data

    def deadline_clause(self, phase):
        deadline = phase.formatted_deadline if phase else None
        return f" The new deadline is {deadline}." if deadline else ""

    def expired_draw_proposals_clause(self, phase):
        proposals = (
            phase.draw_proposals.pending()
            .select_related("created_by__nation")
            .order_by("created_at")
        )
        names = [
            self.player_name(nation=proposal.created_by.nation.name)
            for proposal in proposals
        ]
        if not names:
            return ""
        if len(names) == 1:
            return f" The draw proposal from {names[0]} has expired."
        return f" The draw proposals from {join_names(names)} have expired."

    def player_name(self, name=None, nation=None, anonymous=ANONYMOUS_NAME):
        if nation:
            return nation
        if self.context.game.anonymity_active:
            return anonymous
        if name:
            return name
        actor = self.context.actor
        return actor.profile.name if actor is not None else UNKNOWN_PLAYER_NAME


@register("channel_message")
class ChannelMessageSpec(NotificationSpec):
    exclude_actor = True

    def get_audience(self):
        return self.context.channel.notifiable_member_user_ids()

    def get_link(self):
        return f"{self._game_url()}/phase/{self.context.phase.id}/chat/channel/{self.context.channel.id}"

    def get_tag(self):
        return f"channel-{self.context.channel.id}"

    def get_body(self):
        return f"{self.player_name()}: {self._truncate(self.context.payload['body'])}"

    @staticmethod
    def _truncate(text: str, max_lines: int = 3, max_chars: int = 200) -> str:
        lines = text.split("\n")
        truncated = "\n".join(lines[:max_lines])
        if len(truncated) > max_chars:
            truncated = truncated[:max_chars].rstrip() + "…"
        elif len(lines) > max_lines:
            truncated += "…"
        return truncated


@register("draw_proposal")
class DrawProposalSpec(NotificationSpec):
    exclude_actor = True

    def get_audience(self):
        return self.context.game.active_member_user_ids()

    def get_link(self):
        return f"{self._game_url()}/phase/{self.context.phase.id}/draw-proposals"

    def get_body(self):
        return f"{self.player_name()} has proposed a draw."


@register("draw_proposal_rejected")
class DrawProposalRejectedSpec(NotificationSpec):
    exclude_actor = True

    def get_link(self):
        return self._phase_url("draw-proposals")

    def get_body(self):
        return f"The draw proposal from {self.player_name(nation=self.context.payload['nation_name'])} has been rejected."


@register("game_start")
class GameStartSpec(NotificationSpec):
    def get_audience(self):
        recipients = self.context.payload.get("recipients")
        if recipients is not None:
            return recipients
        return self.context.game.seated_member_user_ids()

    def get_body(self):
        return "The game has started. You can now chat with other players and submit your orders. Good luck!"


@register("game_draw")
class GameDrawSpec(NotificationSpec):
    def get_audience(self):
        return self.context.game.seated_member_user_ids()

    def get_body(self):
        names = join_names(
            self.player_name(name=member.name)
            for member in self.context.game.winner_members()
        )
        return f"The game has ended in a draw between {names}. Well played!"


@register("game_solo_win")
class GameSoloWinSpec(NotificationSpec):
    def get_audience(self):
        return self.context.game.winner_user_ids()

    def get_body(self):
        return "The game has ended and you have achieved a solo win. Congratulations!"


@register("game_solo_loss")
class GameSoloLossSpec(NotificationSpec):
    def get_audience(self):
        return (
            self.context.game.seated_member_user_ids()
            - self.context.game.winner_user_ids()
        )

    def get_body(self):
        winners = self.context.game.winner_members()
        winner_clause = (
            f" for {self.player_name(name=winners[0].name)}" if winners else ""
        )
        return (
            f"The game has ended in a solo win{winner_clause}. Better luck next time!"
        )


@register("phase_resolved")
class PhaseResolvedSpec(NotificationSpec):
    def get_audience(self):
        return self.context.game.seated_member_user_ids()

    def get_body(self):
        clause = self.expired_draw_proposals_clause(self.context.phase)
        return f"{self.context.phase.name} has been resolved.{clause}"


@register("phase_resolved_early")
class PhaseResolvedEarlySpec(NotificationSpec):
    def get_audience(self):
        return self.context.game.seated_member_user_ids()

    def get_body(self):
        clause = self.expired_draw_proposals_clause(self.context.phase)
        return f"{self.context.phase.name} has been resolved early — all players have confirmed their orders.{clause}"


@register("game_deleted")
class GameDeletedSpec(NotificationSpec):
    exclude_actor = True
    no_link_reason = (
        "The game is deleted before the event is emitted, so no view of it remains."
    )

    def get_title(self):
        return self.context.payload["game_name"]

    def get_body(self):
        return "The game has been deleted by the Game Master."


@register("game_admin_reassigned")
class GameAdminReassignedSpec(NotificationSpec):
    def get_audience(self):
        admin_id = self.context.game.admin_id
        return {admin_id} if admin_id is not None else set()

    def get_tag(self):
        return f"game-{self.context.game.id}-admin"

    def get_body(self):
        return "The previous manager is no longer available, so you are now managing this game."


class GameManagementSpec(NotificationSpec):
    exclude_actor = True

    def get_audience(self):
        return self.context.game.seated_member_user_ids()

    def manager(self):
        label = self.context.game.manager_label
        name = self.player_name(anonymous=None)
        return f"{label} ({name})" if name else label

    def game_deadline_clause(self):
        return self.deadline_clause(self.context.game.current_phase)


@register("game_paused")
class GamePausedSpec(GameManagementSpec):
    def get_body(self):
        return f"The game has been paused by {self.manager()}."


@register("game_resumed")
class GameResumedSpec(GameManagementSpec):
    def get_body(self):
        return f"The game has been resumed by {self.manager()}.{self.game_deadline_clause()}"


@register("game_deadline_extended")
class GameDeadlineExtendedSpec(GameManagementSpec):
    def get_body(self):
        return f"The deadline has been extended by {self.manager()}.{self.game_deadline_clause()}"


@register("kicked_from_staging")
class KickedFromStagingSpec(NotificationSpec):
    def get_body(self):
        return f"You have been removed from this game by {self.context.game.manager_label}."


@register("removed_from_game")
class RemovedFromGameSpec(NotificationSpec):
    def get_body(self):
        return f"You have been removed from this game by {self.context.game.manager_label}."


@register("seat_filled")
class SeatFilledSpec(NotificationSpec):
    exclude_actor = True

    def get_audience(self):
        return self.context.game.seated_member_user_ids()

    def get_body(self):
        return f"{self.player_name(nation=self.context.payload['nation_name'])} has a new player."


@register("removed_from_staging")
class RemovedFromStagingSpec(NotificationSpec):
    def get_body(self):
        return (
            "You have been removed from this game because you entered "
            f"civil disorder in {self.context.payload['active_game_name']}."
        )


@register("entered_civil_disorder")
class EnteredCivilDisorderSpec(NotificationSpec):
    def get_body(self):
        return (
            f"You have entered civil disorder in {self.context.game.name} and have left the game. "
            "Your units hold each turn and your seat is open for another player."
        )


@register("mustering_started")
class MusteringStartedSpec(NotificationSpec):
    def get_audience(self):
        return self.context.game.seated_member_user_ids()

    def get_body(self):
        return (
            "This game is full and mustering has begun. Seats that are not "
            "confirmed as ready before the deadline will be opened to other players."
        )


@register("muster_reminder")
class MusterReminderSpec(NotificationSpec):
    def get_body(self):
        return (
            "Mustering ends soon and your seat has not been confirmed. Seats that "
            "are not confirmed by the deadline will be opened to other players."
        )


@register("removed_from_muster")
class RemovedFromMusterSpec(NotificationSpec):
    def get_body(self):
        return (
            "You have lost your seat in this game. The seat is open for "
            "another player to take."
        )


@register("civil_disorder")
class CivilDisorderSpec(NotificationSpec):
    def get_audience(self):
        return self.context.game.active_member_user_ids()

    def get_link(self):
        return self._phase_url("player-info")

    def get_body(self):
        nation_names = self.context.payload["nation_names"]
        names = [self.player_name(nation=nation_name) for nation_name in nation_names]
        verb = "has" if len(names) == 1 else "have"
        return f"{join_names(names)} {verb} entered civil disorder."


@register("withdrawal")
class WithdrawalSpec(NotificationSpec):
    exclude_actor = True

    def get_audience(self):
        return self.context.game.seated_member_user_ids()

    def get_link(self):
        return self._phase_url("player-info")

    def get_body(self):
        nation = self.player_name(nation=self.context.payload["nation_name"])
        return f"{nation} has withdrawn from the game. The seat is open for another player to take."


@register("civil_disorder_recovery")
class CivilDisorderRecoverySpec(NotificationSpec):
    exclude_actor = True

    def get_audience(self):
        return self.context.game.seated_member_user_ids()

    def get_link(self):
        return self._phase_url("player-info")

    def get_body(self):
        nation = self.player_name(nation=self.context.payload["nation_name"])
        return f"{nation} has returned from civil disorder and is playing again."


@register("elimination")
class EliminationSpec(NotificationSpec):
    def get_body(self):
        return (
            "You have been eliminated. You no longer need to submit orders, "
            "but you can still chat with other players. Better luck next time!"
        )


@register("nmr_extension_used")
class NmrExtensionUsedSpec(NotificationSpec):
    def get_audience(self):
        actor = self.context.actor
        actor_id = getattr(actor, "id", actor)
        return {actor_id} if actor_id is not None else set()

    def get_body(self):
        member = self.context.game.members.filter(user=self.context.actor).first()
        remaining = member.nmr_extensions_remaining if member else 0
        clause = self.deadline_clause(self.context.phase)
        return f"An automatic extension has been used on your behalf ({remaining} remaining).{clause}"


@register("nmr_extension_applied")
class NmrExtensionAppliedSpec(NotificationSpec):
    def get_audience(self):
        extended_user_ids = set(self.context.payload.get("extended_user_ids", []))
        return self.context.game.seated_member_user_ids() - extended_user_ids

    def get_body(self):
        return f"An automatic extension has been used.{self.deadline_clause(self.context.phase)}"


@register("deadline_warning")
class DeadlineWarningSpec(NotificationSpec):
    def get_body(self):
        return self.context.payload["body"]
