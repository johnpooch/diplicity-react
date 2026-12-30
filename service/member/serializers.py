from rest_framework import serializers
from django.db import IntegrityError, transaction
from drf_spectacular.utils import extend_schema_field

from common.constants import (
    ActionBlockedReason,
    CommitmentBand,
    GameActionKey,
    GameStatus,
    MemberActionKey,
    ParticipationStatus,
    WithdrawalReason,
)
from bot.constants import BotKind
from emit import emit
from report.checks import HasNotReportedCheck
from report.policies import CanModerateGamePolicy
from user_profile.models import UserProfile

from .models import Member


class BaseMemberSerializer(serializers.Serializer):
    id = serializers.IntegerField(read_only=True)
    user_id = serializers.SerializerMethodField()
    name = serializers.SerializerMethodField()
    public_code = serializers.SerializerMethodField()
    picture = serializers.SerializerMethodField()
    is_current_user = serializers.SerializerMethodField()
    is_bot = serializers.SerializerMethodField()
    bot_kind = serializers.SerializerMethodField()

    def _is_current_user(self, obj):
        if obj.user is None:
            return False
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return False
        return obj.user == request.user

    def _is_bot(self, obj):
        return obj.is_bot

    def _is_masked(self, obj):
        game = self._get_game(obj)
        if not game.anonymous:
            return False
        if obj.is_game_master:
            return False
        if game.status == GameStatus.COMPLETED:
            return False
        if self._is_bot(obj):
            return False
        return not self._is_current_user(obj) and not self._is_moderating(game)

    def _is_moderating(self, game):
        request = self.context.get("request")
        if not request:
            return False
        moderated = self.context.setdefault("moderated_game_ids", {})
        if game.id not in moderated:
            moderated[game.id] = CanModerateGamePolicy.decide(
                game, request.user
            ).allowed
        return moderated[game.id]

    def _get_game(self, obj):
        if "game" in self.context:
            return self.context["game"]
        return obj.game

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_user_id(self, obj):
        if self._is_masked(obj):
            return None
        if obj.user is None:
            return None
        return obj.user_id

    @extend_schema_field(serializers.CharField)
    def get_name(self, obj):
        if self._is_masked(obj):
            return "Anonymous"
        if obj.user is None:
            return "Deleted User"
        return obj.user.profile.name

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_public_code(self, obj):
        if self._is_masked(obj):
            return None
        if obj.user is None:
            return None
        return obj.user.profile.public_code

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_picture(self, obj):
        if self._is_masked(obj):
            return None
        if obj.user is None:
            return None
        return obj.user.profile.picture_url(self.context.get("request"))

    @extend_schema_field(serializers.BooleanField)
    def get_is_current_user(self, obj):
        return self._is_current_user(obj)

    @extend_schema_field(serializers.BooleanField)
    def get_is_bot(self, obj):
        return self._is_bot(obj)

    @extend_schema_field(
        serializers.ChoiceField(choices=BotKind.KIND_CHOICES, allow_null=True)
    )
    def get_bot_kind(self, obj):
        if not self._is_bot(obj):
            return None
        return obj.user.bot.kind


class MemberSerializer(BaseMemberSerializer):
    nation = serializers.CharField(
        allow_null=True, read_only=True, source="nation.name"
    )
    eliminated = serializers.BooleanField(read_only=True)
    kicked = serializers.BooleanField(read_only=True, source="left_seat")
    is_game_creator = serializers.SerializerMethodField()
    is_admin = serializers.SerializerMethodField()
    nmr_extensions_remaining = serializers.IntegerField(read_only=True)
    civil_disorder = serializers.BooleanField(read_only=True)
    withdrawn = serializers.BooleanField(read_only=True)
    seeking_replacement = serializers.BooleanField(read_only=True)
    replaceable = serializers.BooleanField(read_only=True)
    seat_confirmed = serializers.BooleanField(read_only=True, allow_null=True)
    removable = serializers.SerializerMethodField()
    nation_preference_ids = serializers.SerializerMethodField()
    commitment_total = serializers.SerializerMethodField()
    commitment_band = serializers.SerializerMethodField()
    rating_change = serializers.SerializerMethodField()
    rating_before = serializers.SerializerMethodField()
    rating_after = serializers.SerializerMethodField()

    def _rating_result(self, obj):
        if self._get_game(obj).status != GameStatus.COMPLETED:
            return None
        return getattr(obj, "rating_result", None)

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_rating_change(self, obj):
        result = self._rating_result(obj)
        if result is None:
            return None
        return round(result.rating_after) - round(result.rating_before)

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_rating_before(self, obj):
        result = self._rating_result(obj)
        if result is None:
            return None
        return round(result.rating_before)

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_rating_after(self, obj):
        result = self._rating_result(obj)
        if result is None:
            return None
        return round(result.rating_after)

    def _has_commitment(self, obj):
        return (
            obj.user is not None
            and not self._is_bot(obj)
            and not self._get_game(obj).anonymous
        )

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_commitment_total(self, obj):
        if not self._has_commitment(obj):
            return None
        return obj.commitment_total

    @extend_schema_field(
        serializers.ChoiceField(choices=CommitmentBand.BAND_CHOICES, allow_null=True)
    )
    def get_commitment_band(self, obj):
        if not self._has_commitment(obj):
            return None
        return CommitmentBand.for_total(obj.commitment_total)

    @extend_schema_field(serializers.BooleanField)
    def get_removable(self, obj):
        return self._get_game(obj).can_remove_member(obj)

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_nation_preference_ids(self, obj):
        if not self._is_current_user(obj):
            return []
        return [
            preference.nation.nation_id for preference in obj.nation_preferences.all()
        ]

    @extend_schema_field(serializers.BooleanField)
    def get_is_game_creator(self, obj):
        if self._is_masked(obj):
            return False
        game = self._get_game(obj)
        return obj.user_id is not None and obj.user_id == game.created_by_id

    @extend_schema_field(serializers.BooleanField)
    def get_is_admin(self, obj):
        if self._is_masked(obj):
            return False
        game = self._get_game(obj)
        return obj.user_id is not None and obj.user_id == game.admin_id


class MemberActionSerializer(serializers.Serializer):
    key = serializers.ChoiceField(
        choices=GameActionKey.KEY_CHOICES + MemberActionKey.KEY_CHOICES, read_only=True
    )
    blocked_reason = serializers.ChoiceField(
        choices=ActionBlockedReason.REASON_CHOICES, allow_null=True, read_only=True
    )


class MemberDetailSerializer(BaseMemberSerializer):
    is_admin = serializers.SerializerMethodField()
    nation = serializers.CharField(
        allow_null=True, read_only=True, source="nation.name"
    )
    participation_status = serializers.ChoiceField(
        choices=ParticipationStatus.STATUS_CHOICES, read_only=True
    )
    supply_center_count = serializers.SerializerMethodField()
    unit_count = serializers.SerializerMethodField()
    nmr_extensions_remaining = serializers.IntegerField(read_only=True)
    nmr_extensions_allowed = serializers.IntegerField(
        read_only=True, source="game.nmr_extensions_allowed"
    )
    nation_preferences = serializers.SerializerMethodField()
    actions = serializers.SerializerMethodField()
    can_report = serializers.SerializerMethodField()
    already_reported = serializers.SerializerMethodField()
    rated = serializers.SerializerMethodField()

    def _counted_phase(self, obj):
        game = self._get_game(obj)
        if obj.nation_id is None or game.status in (
            GameStatus.PENDING,
            GameStatus.MUSTERING,
        ):
            return None
        return game.current_phase

    @extend_schema_field(serializers.BooleanField)
    def get_is_admin(self, obj):
        if self._is_masked(obj):
            return False
        game = self._get_game(obj)
        return obj.user_id is not None and obj.user_id == game.admin_id

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_supply_center_count(self, obj):
        phase = self._counted_phase(obj)
        if phase is None:
            return None
        return phase.supply_centers.filter(nation_id=obj.nation_id).count()

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_unit_count(self, obj):
        phase = self._counted_phase(obj)
        if phase is None:
            return None
        return phase.units.filter(nation_id=obj.nation_id).count()

    @extend_schema_field(
        serializers.ListField(child=serializers.CharField(), allow_null=True)
    )
    def get_nation_preferences(self, obj):
        if (
            not self._is_current_user(obj)
            or obj.is_game_master
            or self._get_game(obj).status != GameStatus.PENDING
        ):
            return None
        return [preference.nation.name for preference in obj.nation_preferences.all()]

    @extend_schema_field(MemberActionSerializer(many=True))
    def get_actions(self, obj):
        return MemberActionSerializer(
            obj.actions_for(self.context["request"].user), many=True
        ).data

    @extend_schema_field(serializers.BooleanField)
    def get_can_report(self, obj):
        return obj.report_decision.allowed

    @extend_schema_field(serializers.BooleanField)
    def get_already_reported(self, obj):
        return obj.report_decision.reason == HasNotReportedCheck.reason

    @extend_schema_field(serializers.BooleanField)
    def get_rated(self, obj):
        return hasattr(obj, "rating_result")


class MemberJoinSerializer(MemberSerializer):
    def create(self, validated_data):
        return self.context["game"].seat(self.context["request"].user)


class MemberWithdrawSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(
        choices=WithdrawalReason.REASON_CHOICES, required=False, write_only=True
    )

    def update(self, instance, validated_data):
        return Member.objects.withdraw(instance, validated_data.get("reason", ""))

    def to_representation(self, instance):
        return MemberSerializer(instance, context=self.context).data


class MemberReclaimSerializer(serializers.Serializer):

    def update(self, instance, validated_data):
        with transaction.atomic():
            member = Member.objects.select_for_update().get(pk=instance.pk)
            if not member.reclaimable:
                raise serializers.ValidationError("This seat can no longer be reclaimed.")
            reclaimed = Member.objects.reclaim_seat(member)
            if reclaimed is None:
                raise serializers.ValidationError(
                    "This phase is resolving. Try again in a moment."
                )
        return reclaimed

    def to_representation(self, instance):
        return MemberSerializer(instance, context=self.context).data


class MemberCreateSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(write_only=True)

    def _resolve_addable_user(self, user_id):
        profile = (
            UserProfile.objects.addable_to_game(self.context["game"])
            .filter(user_id=user_id)
            .first()
        )
        if profile is None:
            raise serializers.ValidationError("This user cannot be added to this game.")
        return profile.user

    def validate_user_id(self, value):
        self._resolve_addable_user(value)
        return value

    def create(self, validated_data):
        return self.context["game"].seat(
            self._resolve_addable_user(validated_data["user_id"])
        )

    def to_representation(self, instance):
        return MemberSerializer(instance, context=self.context).data


class MemberNationPreferenceSerializer(serializers.Serializer):
    nation_ids = serializers.ListField(child=serializers.CharField())

    def validate_nation_ids(self, value):
        if len(value) != len(set(value)):
            raise serializers.ValidationError("Duplicate nations in preference list.")
        game = self.context["game"]
        nations = {
            n.nation_id: n for n in game.variant.nations.all() if not n.non_playable
        }
        invalid = [nation_id for nation_id in value if nation_id not in nations]
        if invalid:
            raise serializers.ValidationError(
                f"Invalid nations for this variant: {', '.join(invalid)}."
            )
        self._validated_nations = [nations[nation_id] for nation_id in value]
        return value

    def update(self, instance, validated_data):
        Member.objects.set_nation_preferences(instance, self._validated_nations)
        return instance

    def to_representation(self, instance):
        return {
            "nation_ids": [
                preference.nation.nation_id
                for preference in instance.nation_preferences.select_related("nation")
            ]
        }


class MemberNationAssignSerializer(serializers.Serializer):
    nation_id = serializers.CharField(write_only=True)

    def validate_nation_id(self, value):
        game = self.context["game"]
        nations = {
            n.nation_id: n for n in game.variant.nations.all() if not n.non_playable
        }
        nation = nations.get(value)
        if nation is None:
            raise serializers.ValidationError("Invalid nation for this variant.")
        taken = (
            game.members.not_replaced()
            .filter(nation=nation)
            .exclude(id=self.instance.id)
            .exists()
        )
        if taken:
            raise serializers.ValidationError(
                "This nation is already assigned to another player."
            )
        self._validated_nation = nation
        return value

    def update(self, instance, validated_data):
        try:
            with transaction.atomic():
                Member.objects.assign_nation(instance, self._validated_nation)
        except IntegrityError:
            raise serializers.ValidationError(
                {"nation_id": "This nation is already assigned to another player."}
            )
        return instance

    def to_representation(self, instance):
        return MemberSerializer(instance, context=self.context).data


class MemberReplaceSerializer(serializers.Serializer):

    def create(self, validated_data):
        game = self.context["game"]
        user = self.context["request"].user

        with transaction.atomic():
            member = Member.objects.select_for_update().get(
                pk=self.context["replaced_member"].pk
            )
            if not member.replaceable:
                raise serializers.ValidationError(
                    "This seat is not open for replacement."
                )
            nation_name = member.nation.name if member.nation else None
            replacement = Member.objects.hand_over_seat(member, user)
            emit("seat_filled", game=game, actor=user, nation_name=nation_name)

        return replacement

    def to_representation(self, instance):
        return MemberSerializer(instance, context=self.context).data
