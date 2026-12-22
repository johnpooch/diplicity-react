from . import models
from .constants import BotKind, RunStep


class Listener:
    event_type = None

    def create_runs(self, context):
        raise NotImplementedError


class PhaseFinalizingListener(Listener):
    event_type = "phase_finalizing"

    def create_runs(self, context):
        phase = context.phase
        phase_states = (
            phase.phase_states.awaiting_orders()
            .of_bots()
            .select_related("member__user__bot")
        )
        return models.Run.objects.bulk_create(
            models.Run(
                step=RunStep.ORDERS,
                bot=phase_state.member.user.bot,
                member=phase_state.member,
                phase=phase,
            )
            for phase_state in phase_states
        )


class DrawProposalListener(Listener):
    event_type = "draw_proposal"

    def create_runs(self, context):
        proposal = context.draw_proposal
        votes = proposal.votes.filter(
            member__user__bot__kind=BotKind.BASIC, accepted__isnull=True
        ).select_related("member__user__bot")
        return models.Run.objects.bulk_create(
            models.Run(
                step=RunStep.DRAW_DECISION,
                bot=vote.member.user.bot,
                member=vote.member,
                phase=proposal.phase,
                draw_proposal=proposal,
            )
            for vote in votes
        )


LISTENERS = {
    listener.event_type: listener
    for listener in (PhaseFinalizingListener(), DrawProposalListener())
}
