from zoneinfo import ZoneInfo

from rest_framework import serializers
from django.db import transaction
from django.apps import apps
from drf_spectacular.utils import extend_schema_field
from common.constants import (
    ActionBlockedReason,
    CommitmentRequirement,
    DeadlineMode,
    GameActionKey,
    GameBotKind,
    MemberDeparture,
    MemberKind,
    MovementPhaseDuration,
    MusterStatus,
    MyGameResult,
    MyGamesSection,
    MyGameStateKind,
    PhaseFrequency,
    PhaseStatus,
    PressType,
    VariantStatus,
)
from member.serializers import MemberSerializer
from channel.policies import can_create_channel
from unit.models import Unit
from supply_center.models import SupplyCenter
from emit import emit

from victory.serializers import VictorySerializer
from variant.models import Variant
from common.policies import Refused
from member.checks import MeetsCommitmentRequirementCheck
from member.models import Member
from rating.policies import RankablePolicy
from .models import Game

ChannelMessage = apps.get_model("channel", "ChannelMessage")


def _phase_state_order_count(phase_state):
    count = getattr(phase_state, "order_count", None)
    if count is None:
        count = phase_state.orders.count()
    return count


class GameMasterSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(source="id", read_only=True)
    name = serializers.CharField(source="profile.name", read_only=True)
    public_code = serializers.CharField(source="profile.public_code", read_only=True)
    picture = serializers.SerializerMethodField()

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_picture(self, obj):
        return obj.profile.picture_url(self.context.get("request"))


class GameListBoardNationSerializer(serializers.Serializer):
    name = serializers.CharField(read_only=True)


class GameListBoardProvinceSerializer(serializers.Serializer):
    id = serializers.CharField(source="province_id", read_only=True)


class GameListUnitSerializer(serializers.Serializer):
    type = serializers.CharField(read_only=True)
    nation = GameListBoardNationSerializer(read_only=True)
    province = GameListBoardProvinceSerializer(read_only=True)
    dislodged = serializers.BooleanField(read_only=True)


class GameListSupplyCenterSerializer(serializers.Serializer):
    nation = GameListBoardNationSerializer(read_only=True)
    province = GameListBoardProvinceSerializer(read_only=True)


class GameListCurrentPhaseSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    ordinal = serializers.IntegerField(read_only=True)
    season = serializers.CharField(read_only=True)
    year = serializers.IntegerField(read_only=True)
    name = serializers.CharField(read_only=True)
    type = serializers.CharField(read_only=True)
    status = serializers.CharField(read_only=True)
    scheduled_resolution = serializers.DateTimeField(read_only=True, allow_null=True)
    remaining_time = serializers.IntegerField(
        source="remaining_time_seconds", read_only=True
    )
    units = serializers.SerializerMethodField()
    supply_centers = serializers.SerializerMethodField()

    @extend_schema_field(GameListUnitSerializer(many=True))
    def get_units(self, obj):
        return [
            {
                "type": unit["type"],
                "nation": {"name": unit["nation__name"]},
                "province": {"id": unit["province__province_id"]},
                "dislodged": unit["dislodged"],
            }
            for unit in obj.board_units
        ]

    @extend_schema_field(GameListSupplyCenterSerializer(many=True))
    def get_supply_centers(self, obj):
        return [
            {
                "nation": {"name": supply_center["nation__name"]},
                "province": {"id": supply_center["province__province_id"]},
            }
            for supply_center in obj.board_supply_centers
        ]


class GameListSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)
    status = serializers.CharField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
    can_join = serializers.SerializerMethodField()
    can_leave = serializers.SerializerMethodField()
    can_withdraw = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    game_master = GameMasterSerializer(allow_null=True, read_only=True)
    variant_id = serializers.CharField(source="variant.id", read_only=True)
    phases = serializers.SerializerMethodField()
    current_phase_id = serializers.SerializerMethodField()
    current_phase = serializers.SerializerMethodField()
    phase_confirmed = serializers.SerializerMethodField()
    order_status = serializers.SerializerMethodField()
    member_status = serializers.SerializerMethodField()
    private = serializers.BooleanField(read_only=True)
    anonymous = serializers.BooleanField(read_only=True)
    ranked = serializers.BooleanField(read_only=True)
    bot_kind = serializers.CharField(read_only=True)
    movement_phase_duration = serializers.CharField(read_only=True, allow_null=True)
    retreat_phase_duration = serializers.CharField(read_only=True, allow_null=True)
    show_short_game_join_warning = serializers.BooleanField(read_only=True)
    members = MemberSerializer(many=True, read_only=True)
    victory = VictorySerializer(read_only=True, allow_null=True)
    sandbox = serializers.BooleanField(read_only=True)
    is_paused = serializers.BooleanField(read_only=True)
    paused_at = serializers.DateTimeField(read_only=True, allow_null=True)
    nmr_extensions_allowed = serializers.IntegerField(read_only=True)
    deadline_mode = serializers.CharField(read_only=True)
    fixed_deadline_time = serializers.TimeField(read_only=True, allow_null=True)
    fixed_deadline_timezone = serializers.CharField(read_only=True, allow_null=True)
    movement_frequency = serializers.CharField(read_only=True, allow_null=True)
    retreat_frequency = serializers.CharField(read_only=True, allow_null=True)
    press_type = serializers.CharField(read_only=True)
    commitment_requirement = serializers.CharField(read_only=True)
    join_blocked_reason = serializers.SerializerMethodField()
    muster_required = serializers.BooleanField(read_only=True)
    muster_deadline = serializers.DateTimeField(read_only=True, allow_null=True)
    muster_status = serializers.SerializerMethodField()
    total_unread_message_count = serializers.IntegerField(read_only=True, default=0)

    @extend_schema_field(serializers.BooleanField)
    def get_can_join(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_join(user)

    @extend_schema_field(serializers.BooleanField)
    def get_can_leave(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_leave(user)

    @extend_schema_field(serializers.BooleanField)
    def get_can_withdraw(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_withdraw(user)

    @extend_schema_field(serializers.BooleanField)
    def get_can_delete(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_delete(user)

    @extend_schema_field(serializers.BooleanField)
    def get_can_manage(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_manage(user)

    @extend_schema_field(
        serializers.ChoiceField(
            choices=ActionBlockedReason.REASON_CHOICES, allow_null=True
        )
    )
    def get_join_blocked_reason(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return None
        return obj.join_decision(user).reason

    @extend_schema_field(
        serializers.ChoiceField(
            choices=[MusterStatus.CONFIRMATION_REQUIRED, MusterStatus.CONFIRMED],
            allow_null=True,
        )
    )
    def get_muster_status(self, obj):
        return obj.muster_status(self.context["request"].user)

    @extend_schema_field(serializers.ListField(child=serializers.IntegerField()))
    def get_phases(self, obj):
        return obj.phase_ids

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_current_phase_id(self, obj):
        current = obj.current_phase
        return current.id if current else None

    @extend_schema_field(GameListCurrentPhaseSerializer(allow_null=True))
    def get_current_phase(self, obj):
        current = obj.current_phase
        return GameListCurrentPhaseSerializer(current).data if current else None

    @extend_schema_field(serializers.BooleanField)
    def get_phase_confirmed(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.phase_confirmed(user)

    @extend_schema_field(
        serializers.ChoiceField(
            choices=[
                "orders_required",
                "orders_submitted",
                "orders_not_confirmed",
                "no_orders_required",
            ],
            allow_null=True,
        )
    )
    def get_order_status(self, obj):
        if obj.sandbox:
            return None
        user = self.context["request"].user
        if not user.is_authenticated or obj.status != "active":
            return None
        current_phase = obj.current_phase
        if current_phase is None:
            return None
        for phase_state in current_phase.phase_states.all():
            if phase_state.member.user_id == user.id:
                if not phase_state.member.occupied:
                    return None
                if phase_state.orders_confirmed:
                    return "orders_submitted"
                if not phase_state.has_possible_orders:
                    return "no_orders_required"
                if _phase_state_order_count(phase_state) == 0:
                    return "orders_required"
                if obj.deadline_mode == DeadlineMode.FIXED_TIME:
                    return "orders_submitted"
                return "orders_not_confirmed"
        return None

    @extend_schema_field(
        serializers.ListField(
            child=serializers.ChoiceField(choices=["nmr", "civil_disorder"]),
            allow_null=True,
        )
    )
    def get_member_status(self, obj):
        if obj.sandbox:
            return None
        user = self.context["request"].user
        if not user.is_authenticated:
            return []
        current_member = next(
            (m for m in obj.members.all() if m.user_id == user.id), None
        )
        if current_member is None:
            return []
        statuses = []
        if current_member.civil_disorder:
            statuses.append("civil_disorder")
        phases = list(obj.phases.all())
        completed_phases = [p for p in phases if p.status == "completed"]
        if completed_phases:
            prev_phase = max(completed_phases, key=lambda p: p.ordinal)
            for phase_state in prev_phase.phase_states.all():
                if phase_state.member.user_id == user.id:
                    if phase_state.orders_outcome == "nmr":
                        statuses.append("nmr")
                    break
        return statuses


class MyGameStateSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=MyGameStateKind.KIND_CHOICES, read_only=True)
    deadline = serializers.DateTimeField(read_only=True, allow_null=True)
    result = serializers.ChoiceField(
        choices=MyGameResult.RESULT_CHOICES, read_only=True, allow_null=True
    )
    winner = serializers.CharField(read_only=True, allow_null=True)
    departure = serializers.ChoiceField(
        choices=MemberDeparture.DEPARTURE_CHOICES, read_only=True, allow_null=True
    )


class MyGameSeatsSerializer(serializers.Serializer):
    filled = serializers.IntegerField(read_only=True)
    total = serializers.IntegerField(read_only=True)


class MyGameSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)
    status = serializers.CharField(read_only=True)
    variant_id = serializers.CharField(read_only=True)
    sandbox = serializers.BooleanField(read_only=True)
    current_phase_id = serializers.IntegerField(read_only=True, allow_null=True)
    current_phase = GameListCurrentPhaseSerializer(read_only=True, allow_null=True)
    nation = serializers.CharField(read_only=True, allow_null=True)
    seats = MyGameSeatsSerializer(read_only=True, allow_null=True)
    unread_count = serializers.IntegerField(read_only=True)
    state = MyGameStateSerializer(read_only=True)


class MyGamesSectionSerializer(serializers.Serializer):
    key = serializers.ChoiceField(
        choices=MyGamesSection.SECTION_CHOICES, read_only=True
    )
    games = MyGameSerializer(many=True, read_only=True)


class MyGamesCurrentSerializer(serializers.Serializer):
    sections = MyGamesSectionSerializer(many=True, read_only=True)


class GameFindSimilarSerializer(serializers.Serializer):
    game = GameListSerializer(allow_null=True)


class GameFastestSerializer(serializers.Serializer):
    game = GameListSerializer(allow_null=True)


class GameActionSerializer(serializers.Serializer):
    key = serializers.ChoiceField(choices=GameActionKey.KEY_CHOICES, read_only=True)
    blocked_reason = serializers.ChoiceField(
        choices=ActionBlockedReason.REASON_CHOICES, allow_null=True, read_only=True
    )


class GameRetrieveSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)
    status = serializers.CharField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
    can_join = serializers.SerializerMethodField()
    can_leave = serializers.SerializerMethodField()
    can_withdraw = serializers.SerializerMethodField()
    is_first_year = serializers.BooleanField(source="in_first_year", read_only=True)
    can_delete = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    can_create_channel = serializers.SerializerMethodField()
    game_master = GameMasterSerializer(allow_null=True, read_only=True)
    game_master_member_id = serializers.SerializerMethodField()
    phases = serializers.SerializerMethodField()
    current_phase_id = serializers.SerializerMethodField()
    current_phase_status = serializers.SerializerMethodField()
    members = MemberSerializer(many=True, read_only=True)
    sandbox = serializers.BooleanField(read_only=True)
    victory = VictorySerializer(read_only=True, allow_null=True)
    variant_id = serializers.CharField(source="variant.id", read_only=True)
    phase_confirmed = serializers.SerializerMethodField()
    order_status = serializers.SerializerMethodField()
    member_status = serializers.SerializerMethodField()
    movement_phase_duration = serializers.CharField(read_only=True, allow_null=True)
    retreat_phase_duration = serializers.CharField(read_only=True, allow_null=True)
    show_short_game_join_warning = serializers.BooleanField(read_only=True)
    private = serializers.BooleanField(read_only=True)
    anonymous = serializers.BooleanField(read_only=True)
    ranked = serializers.BooleanField(read_only=True)
    bot_kind = serializers.CharField(read_only=True)
    is_paused = serializers.BooleanField(read_only=True)
    paused_at = serializers.DateTimeField(read_only=True, allow_null=True)
    nmr_extensions_allowed = serializers.IntegerField(read_only=True)
    deadline_mode = serializers.CharField(read_only=True)
    fixed_deadline_time = serializers.TimeField(read_only=True, allow_null=True)
    fixed_deadline_timezone = serializers.CharField(read_only=True, allow_null=True)
    movement_frequency = serializers.CharField(read_only=True, allow_null=True)
    retreat_frequency = serializers.CharField(read_only=True, allow_null=True)
    press_type = serializers.CharField(read_only=True)
    commitment_requirement = serializers.CharField(read_only=True)
    join_blocked_reason = serializers.SerializerMethodField()
    muster_required = serializers.BooleanField(read_only=True)
    muster_deadline = serializers.DateTimeField(read_only=True, allow_null=True)
    muster_status = serializers.SerializerMethodField()
    total_unread_message_count = serializers.SerializerMethodField()
    actions = serializers.SerializerMethodField()
    player_list_actions = serializers.SerializerMethodField()
    orders_actions = serializers.SerializerMethodField()
    open_seat_actions = serializers.SerializerMethodField()

    @extend_schema_field(
        serializers.ChoiceField(
            choices=ActionBlockedReason.REASON_CHOICES, allow_null=True
        )
    )
    def get_join_blocked_reason(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return None
        return obj.join_decision(user).reason

    @extend_schema_field(
        serializers.ChoiceField(
            choices=[MusterStatus.CONFIRMATION_REQUIRED, MusterStatus.CONFIRMED],
            allow_null=True,
        )
    )
    def get_muster_status(self, obj):
        return obj.muster_status(self.context["request"].user)

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_game_master_member_id(self, obj):
        if obj.game_master_id is None:
            return None
        annotated = getattr(obj, "game_master_member_id", None)
        if annotated is not None:
            return annotated
        return (
            Member.objects.filter(game=obj, kind=MemberKind.GAME_MASTER)
            .values_list("id", flat=True)
            .first()
        )

    @extend_schema_field(GameActionSerializer(many=True))
    def get_actions(self, obj):
        return GameActionSerializer(
            obj.actions_for(self.context["request"].user), many=True
        ).data

    @extend_schema_field(GameActionSerializer(many=True))
    def get_player_list_actions(self, obj):
        return GameActionSerializer(
            obj.player_list_actions_for(self.context["request"].user), many=True
        ).data

    @extend_schema_field(GameActionSerializer(many=True))
    def get_orders_actions(self, obj):
        return GameActionSerializer(
            obj.orders_actions_for(self.context["request"].user), many=True
        ).data

    @extend_schema_field(GameActionSerializer(many=True))
    def get_open_seat_actions(self, obj):
        return GameActionSerializer(
            obj.open_seat_actions_for(self.context["request"].user), many=True
        ).data

    @extend_schema_field(serializers.IntegerField)
    def get_total_unread_message_count(self, obj):
        annotated = getattr(obj, "total_unread_message_count", None)
        if annotated is not None:
            return annotated
        user = self.context["request"].user
        if not user.is_authenticated:
            return 0
        return (
            ChannelMessage.objects.unread_by(user)
            .filter(channel__game=obj)
            .distinct()
            .count()
        )

    @extend_schema_field(serializers.BooleanField)
    def get_can_join(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_join(user)

    @extend_schema_field(serializers.BooleanField)
    def get_can_leave(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_leave(user)

    @extend_schema_field(serializers.BooleanField)
    def get_can_withdraw(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_withdraw(user)

    @extend_schema_field(serializers.BooleanField)
    def get_can_delete(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_delete(user)

    @extend_schema_field(serializers.BooleanField)
    def get_can_manage(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.can_manage(user)

    @extend_schema_field(serializers.BooleanField)
    def get_can_create_channel(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        member = next(
            (
                member
                for member in obj.members.all()
                if member.user_id == user.id and not member.left_seat
            ),
            None,
        )
        return can_create_channel(obj, member)

    @extend_schema_field(serializers.ListField(child=serializers.IntegerField()))
    def get_phases(self, obj):
        return [phase.id for phase in obj.phases.all()]

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_current_phase_id(self, obj):
        current = obj.current_phase
        return current.id if current else None

    @extend_schema_field(
        serializers.ChoiceField(choices=PhaseStatus.STATUS_CHOICES, allow_null=True)
    )
    def get_current_phase_status(self, obj):
        current = obj.current_phase
        return current.status if current else None

    @extend_schema_field(serializers.BooleanField)
    def get_phase_confirmed(self, obj):
        user = self.context["request"].user
        if not user.is_authenticated:
            return False
        return obj.phase_confirmed(user)

    @extend_schema_field(
        serializers.ChoiceField(
            choices=[
                "orders_required",
                "orders_submitted",
                "orders_not_confirmed",
                "no_orders_required",
            ],
            allow_null=True,
        )
    )
    def get_order_status(self, obj):
        if obj.sandbox:
            return None
        user = self.context["request"].user
        if not user.is_authenticated or obj.status != "active":
            return None
        current_phase = obj.current_phase
        if current_phase is None:
            return None
        for phase_state in current_phase.phase_states.all():
            if phase_state.member.user_id == user.id:
                if not phase_state.member.occupied:
                    return None
                if phase_state.orders_confirmed:
                    return "orders_submitted"
                if not phase_state.has_possible_orders:
                    return "no_orders_required"
                if _phase_state_order_count(phase_state) == 0:
                    return "orders_required"
                if obj.deadline_mode == DeadlineMode.FIXED_TIME:
                    return "orders_submitted"
                return "orders_not_confirmed"
        return None

    @extend_schema_field(
        serializers.ListField(
            child=serializers.ChoiceField(choices=["nmr", "civil_disorder"]),
            allow_null=True,
        )
    )
    def get_member_status(self, obj):
        if obj.sandbox:
            return None
        user = self.context["request"].user
        if not user.is_authenticated:
            return []
        current_member = next(
            (m for m in obj.members.all() if m.user_id == user.id), None
        )
        if current_member is None:
            return []
        statuses = []
        if current_member.civil_disorder:
            statuses.append("civil_disorder")
        phases = list(obj.phases.all())
        completed_phases = [p for p in phases if p.status == "completed"]
        if completed_phases:
            prev_phase = max(completed_phases, key=lambda p: p.ordinal)
            for phase_state in prev_phase.phase_states.all():
                if phase_state.member.user_id == user.id:
                    if phase_state.orders_outcome == "nmr":
                        statuses.append("nmr")
                    break
        return statuses


class GameCreateSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    name = serializers.CharField()
    variant_id = serializers.CharField()
    movement_phase_duration = serializers.ChoiceField(
        choices=MovementPhaseDuration.MOVEMENT_PHASE_DURATION_CHOICES,
        default=MovementPhaseDuration.TWENTY_FOUR_HOURS,
    )
    retreat_phase_duration = serializers.ChoiceField(
        choices=MovementPhaseDuration.MOVEMENT_PHASE_DURATION_CHOICES,
        required=False,
        allow_null=True,
        default=None,
    )
    private = serializers.BooleanField()
    anonymous = serializers.BooleanField(default=False)
    ranked = serializers.BooleanField(default=False)
    bot_kind = serializers.ChoiceField(
        choices=GameBotKind.BOT_KIND_CHOICES,
        default=GameBotKind.NONE,
    )
    game_master = serializers.BooleanField(default=False)
    deadline_mode = serializers.ChoiceField(
        choices=DeadlineMode.DEADLINE_MODE_CHOICES,
        default=DeadlineMode.FIXED_TIME,
    )
    fixed_deadline_time = serializers.TimeField(
        required=False, allow_null=True, default=None
    )
    fixed_deadline_timezone = serializers.CharField(
        required=False, allow_null=True, default=None, max_length=50
    )
    movement_frequency = serializers.ChoiceField(
        choices=PhaseFrequency.PHASE_FREQUENCY_CHOICES,
        required=False,
        allow_null=True,
        default=None,
    )
    retreat_frequency = serializers.ChoiceField(
        choices=PhaseFrequency.PHASE_FREQUENCY_CHOICES,
        required=False,
        allow_null=True,
        default=None,
    )
    nmr_extensions_allowed = serializers.IntegerField(
        required=False,
        default=0,
        min_value=0,
        max_value=2,
    )
    press_type = serializers.ChoiceField(
        choices=PressType.PRESS_TYPE_CHOICES,
        default=PressType.FULL_PRESS,
    )
    commitment_requirement = serializers.ChoiceField(
        choices=CommitmentRequirement.COMMITMENT_REQUIREMENT_CHOICES,
        default=CommitmentRequirement.OPEN,
    )

    def validate_variant_id(self, value):
        try:
            self._validated_variant = Variant.objects.get(
                id=value,
                status__in=[VariantStatus.PUBLISHED, VariantStatus.DRAFT],
            )
        except Variant.DoesNotExist:
            raise serializers.ValidationError("Variant with this ID does not exist.")
        return value

    def validate_fixed_deadline_timezone(self, value):
        if value is not None:
            try:
                ZoneInfo(value)
            except KeyError:
                raise serializers.ValidationError(f"Invalid timezone: {value}")
        return value

    def validate(self, attrs):
        variant = self._validated_variant
        if variant.status == VariantStatus.DRAFT:
            request = self.context["request"]
            if not attrs.get("private"):
                raise serializers.ValidationError(
                    {"variant_id": "Draft variants can only be used for private games."}
                )
            if variant.owner_id is None or variant.owner_id != request.user.id:
                raise serializers.ValidationError(
                    {
                        "variant_id": "You can only create games with your own draft variants."
                    }
                )

        if attrs.get("game_master") and not attrs.get("private"):
            raise serializers.ValidationError(
                {"game_master": "A Game Master is only available in private games."}
            )

        if not attrs.get("game_master"):
            decision = MeetsCommitmentRequirementCheck.decide(
                Game(commitment_requirement=attrs["commitment_requirement"]),
                self.context["request"].user,
            )
            if not decision:
                raise Refused(decision)

        if attrs["ranked"]:
            decision = RankablePolicy.decide(
                Game(variant=variant, private=attrs["private"]),
                self.context["request"].user,
            )
            if not decision:
                raise Refused(decision)

        deadline_mode = attrs["deadline_mode"]

        if deadline_mode == DeadlineMode.FIXED_TIME:
            if not attrs.get("fixed_deadline_time"):
                raise serializers.ValidationError(
                    {
                        "fixed_deadline_time": "Required when deadline_mode is 'fixed_time'."
                    }
                )
            if not attrs.get("fixed_deadline_timezone"):
                raise serializers.ValidationError(
                    {
                        "fixed_deadline_timezone": "Required when deadline_mode is 'fixed_time'."
                    }
                )
            if not attrs.get("movement_frequency"):
                raise serializers.ValidationError(
                    {
                        "movement_frequency": "Required when deadline_mode is 'fixed_time'."
                    }
                )
            attrs["movement_phase_duration"] = None
            attrs["retreat_phase_duration"] = None
        else:
            attrs["fixed_deadline_time"] = None
            attrs["fixed_deadline_timezone"] = None
            attrs["movement_frequency"] = None
            attrs["retreat_frequency"] = None
            if not attrs.get("private"):
                private_only_error = (
                    "Short phase durations are only available in private games."
                )
                errors = {}
                if (
                    attrs.get("movement_phase_duration")
                    in MovementPhaseDuration.PRIVATE_ONLY_DURATIONS
                ):
                    errors["movement_phase_duration"] = private_only_error
                if (
                    attrs.get("retreat_phase_duration")
                    in MovementPhaseDuration.PRIVATE_ONLY_DURATIONS
                ):
                    errors["retreat_phase_duration"] = private_only_error
                if errors:
                    raise serializers.ValidationError(errors)

        return attrs

    def create(self, validated_data):
        request = self.context["request"]
        variant = Variant.objects.with_game_creation_data().get(
            id=validated_data["variant_id"]
        )

        with_game_master = validated_data["game_master"]

        with transaction.atomic():
            game = Game.objects.create_from_template(
                variant,
                name=validated_data["name"],
                created_by=request.user,
                game_master=request.user if with_game_master else None,
                admin=request.user,
                movement_phase_duration=validated_data["movement_phase_duration"],
                retreat_phase_duration=validated_data.get("retreat_phase_duration"),
                private=validated_data["private"],
                anonymous=validated_data["anonymous"],
                ranked=validated_data["ranked"],
                bot_kind=validated_data["bot_kind"],
                deadline_mode=validated_data["deadline_mode"],
                fixed_deadline_time=validated_data.get("fixed_deadline_time"),
                fixed_deadline_timezone=validated_data.get("fixed_deadline_timezone"),
                movement_frequency=validated_data.get("movement_frequency"),
                retreat_frequency=validated_data.get("retreat_frequency"),
                nmr_extensions_allowed=validated_data["nmr_extensions_allowed"],
                press_type=validated_data["press_type"],
                commitment_requirement=validated_data["commitment_requirement"],
                muster_required=not validated_data["private"],
            )

            public_channel = game.channels.create(name="Public Press", private=False)
            creator_member = game.members.create(
                user=request.user,
                kind=MemberKind.GAME_MASTER if with_game_master else MemberKind.PLAYER,
            )
            public_channel.member_channels.create(member=creator_member)

            game.start_if_full()

            if hasattr(game, "_created_phase"):
                delattr(game, "_created_phase")

        game = Game.objects.all().with_related_data().get(id=game.id)
        Game.objects.hydrate_member_commitment_totals([game])
        return game

    def to_representation(self, instance):
        return GameRetrieveSerializer(instance, context=self.context).data


class GameCreateSandboxSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    name = serializers.CharField()
    variant_id = serializers.CharField()

    def validate_variant_id(self, value):
        if not Variant.objects.filter(id=value).exists():
            raise serializers.ValidationError("Variant with this ID does not exist.")
        return value

    def create(self, validated_data):
        request = self.context["request"]
        variant = Variant.objects.with_game_creation_data().get(
            id=validated_data["variant_id"]
        )

        game = Game.objects.create_sandbox(
            user=request.user,
            name=validated_data["name"],
            variant=variant,
        )

        game = Game.objects.all().with_related_data().get(id=game.id)
        Game.objects.hydrate_member_commitment_totals([game])
        return game

    def to_representation(self, instance):
        return GameRetrieveSerializer(instance, context=self.context).data


class GameCloneToSandboxSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)

    def create(self, validated_data):
        request = self.context["request"]
        source_game = self.context["game"]
        source_phase = source_game.current_phase
        user = request.user

        with transaction.atomic():
            user_sandboxes = (
                Game.objects.filter(sandbox=True, members__user=user)
                .distinct()
                .order_by("created_at")
            )

            if user_sandboxes.count() >= 3:
                oldest_sandbox = user_sandboxes.first()
                oldest_sandbox.delete()

            game = Game.objects.clone_to_sandbox(
                user,
                source_phase=source_phase,
                name=f"{source_game.name} (Sandbox)",
            )

        game = Game.objects.all().with_retrieve_data().get(id=game.id)
        Game.objects.hydrate_retrieve_phases([game])
        Game.objects.hydrate_member_commitment_totals([game])
        return game

    def to_representation(self, instance):
        return GameRetrieveSerializer(instance, context=self.context).data


class GamePauseSerializer(serializers.Serializer):
    def validate(self, attrs):
        if self.instance.is_paused:
            raise serializers.ValidationError("Game is already paused")
        if self.instance.is_finalizing:
            raise serializers.ValidationError(
                "Game cannot be paused while its phase is finalizing"
            )
        return attrs

    def update(self, instance, validated_data):
        actor = self.context["request"].user
        instance.pause()
        emit("game_paused", game=instance, actor=actor)
        return instance

    def to_representation(self, instance):
        return GameRetrieveSerializer(instance, context=self.context).data


class GameUnpauseSerializer(serializers.Serializer):
    def validate(self, attrs):
        if not self.instance.is_paused:
            raise serializers.ValidationError("Game is not paused")
        return attrs

    def update(self, instance, validated_data):
        actor = self.context["request"].user
        instance.unpause()
        emit("game_resumed", game=instance, actor=actor)
        return instance

    def to_representation(self, instance):
        return GameRetrieveSerializer(instance, context=self.context).data


class GameExtendDeadlineSerializer(serializers.Serializer):
    duration = serializers.ChoiceField(
        choices=MovementPhaseDuration.MOVEMENT_PHASE_DURATION_CHOICES,
    )

    def validate(self, attrs):
        if "duration" not in attrs:
            raise serializers.ValidationError({"duration": ["This field is required."]})
        if self.instance.is_paused:
            raise serializers.ValidationError(
                "Cannot extend deadline while game is paused"
            )
        current_phase = self.instance.current_phase
        if not current_phase or not current_phase.scheduled_resolution:
            raise serializers.ValidationError(
                "No active phase with a scheduled resolution"
            )
        return attrs

    def update(self, instance, validated_data):
        actor = self.context["request"].user
        instance.extend_deadline(validated_data["duration"])
        emit("game_deadline_extended", game=instance, actor=actor)
        return instance

    def to_representation(self, instance):
        return GameRetrieveSerializer(instance, context=self.context).data
