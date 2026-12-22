from rest_framework import permissions, generics, views, status
from drf_spectacular.utils import extend_schema
from opentelemetry import trace
from common.permissions import (
    IsActiveGame,
    IsActiveGamePlayer,
    IsCurrentPhaseActive,
    IsUserPhaseStateExists,
    IsNotSandboxGame,
    IsSandboxGame,
)
from common.views import (
    CompletedPhaseCacheMixin,
    SelectedGameMixin,
    SelectedPhaseMixin,
    CurrentGameMemberMixin,
)
from rest_framework.response import Response
from member.models import Member
from province.models import Province
from .models import Phase, PhaseState
from .serializers import (
    PhaseStateSerializer,
    PhaseRetrieveSerializer,
    PhaseListSerializer,
    PhaseRevertSerializer,
)

tracer = trace.get_tracer(__name__)


class PhaseStateUpdateView(
    SelectedGameMixin, CurrentGameMemberMixin, generics.UpdateAPIView
):
    permission_classes = [
        permissions.IsAuthenticated,
        IsActiveGame,
        IsActiveGamePlayer,
        IsCurrentPhaseActive,
        IsUserPhaseStateExists,
        IsNotSandboxGame,
    ]
    serializer_class = PhaseStateSerializer

    def get_object(self):
        game = self.get_game()
        member = self.get_current_game_member()
        current_phase = game.current_phase
        phase_state = current_phase.phase_states.with_member_data().get(member=member)
        PhaseState.objects.hydrate_orderable_provinces([phase_state])
        return phase_state


class PhaseStateListView(SelectedGameMixin, generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = PhaseStateSerializer

    def get_queryset(self):
        game = self.get_game()
        current_phase = game.current_phase
        return current_phase.phase_states.filter(
            member__user=self.request.user
        ).with_member_data()

    def list(self, request, *args, **kwargs):
        phase_states = list(self.get_queryset())
        Member.objects.hydrate_commitment_totals(
            [phase_state.member for phase_state in phase_states]
        )
        PhaseState.objects.hydrate_orderable_provinces(phase_states)
        serializer = self.get_serializer(phase_states, many=True)
        return Response(serializer.data)


class PhaseListView(SelectedGameMixin, generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = PhaseListSerializer

    def get_queryset(self):
        game = self.get_game()
        return (
            Phase.objects.filter(game=game)
            .only(
                "id",
                "ordinal",
                "season",
                "year",
                "type",
                "status",
                "game_id",
                "variant_id",
            )
            .order_by("ordinal")
        )


class PhaseRetrieveView(
    CompletedPhaseCacheMixin, SelectedPhaseMixin, generics.RetrieveAPIView
):
    """Retrieve a phase with its units, supply centers and province ownership."""

    permission_classes = [permissions.AllowAny]
    serializer_class = PhaseRetrieveSerializer
    lookup_field = "id"
    lookup_url_kwarg = "phase_id"
    completed_phase_etag_salt = "phase"

    def get_queryset(self):
        return Phase.objects.with_retrieve_data()

    def get_object(self):
        phase = super().get_object()
        phase.variant_provinces = Province.objects.cached_for_variant(phase.variant)
        return phase


class PhaseResolveView(SelectedGameMixin, views.APIView):
    permission_classes = [
        permissions.IsAuthenticated,
        IsActiveGame,
        IsActiveGamePlayer,
        IsCurrentPhaseActive,
        IsSandboxGame,
    ]

    @extend_schema(request=None, responses=PhaseListSerializer)
    def post(self, request, *args, **kwargs):
        game = self.get_game()
        current_phase = Phase.objects.with_related_data().get(pk=game.current_phase.pk)
        with tracer.start_as_current_span("phase.resolve_view") as span:
            span.set_attribute("phase.id", current_phase.id)
            span.set_attribute("game.id", str(game.id))
            new_phase = Phase.objects.resolve(current_phase)
        serializer = PhaseListSerializer(new_phase)
        return Response(serializer.data, status=status.HTTP_200_OK)


@extend_schema(request=None, responses={200: PhaseListSerializer})
class PhaseRevertView(SelectedGameMixin, SelectedPhaseMixin, generics.UpdateAPIView):
    """Revert a sandbox game to this phase, deleting every later phase. This phase's orders are kept and their results cleared."""

    permission_classes = [
        permissions.IsAuthenticated,
        IsActiveGame,
        IsActiveGamePlayer,
        IsSandboxGame,
    ]
    serializer_class = PhaseRevertSerializer

    def get_object(self):
        return self.get_phase()
