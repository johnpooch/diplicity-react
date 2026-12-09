from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field
from django.core import exceptions
from django.db import transaction
from common.permissions import IsCurrentPhaseActive
from order.utils import get_options_for_order
from phase.models import Phase
from province.serializers import ProvinceSerializer
from nation.serializers import NationSerializer
from .models import Order
from common.constants import OrderType, UnitType, OrderCreationStep, PhaseType


class FieldValueSerializer(serializers.Serializer):
    id = serializers.CharField()
    label = serializers.CharField()


class FlatOrderOptionSerializer(serializers.Serializer):
    source = FieldValueSerializer(allow_null=True)
    order_type = FieldValueSerializer(allow_null=True)
    target = FieldValueSerializer(allow_null=True)
    aux = FieldValueSerializer(allow_null=True)
    unit_type = FieldValueSerializer(allow_null=True)
    named_coast = FieldValueSerializer(allow_null=True)


class OrderOptionsResponseSerializer(serializers.Serializer):
    orders = FlatOrderOptionSerializer(many=True)
    field_order = serializers.DictField(
        child=serializers.ListField(child=serializers.CharField())
    )


class OrderResolutionSerializer(serializers.Serializer):
    status = serializers.CharField(source="get_status_display")
    by = ProvinceSerializer(allow_null=True)


class OrderSerializer(serializers.Serializer):
    source = ProvinceSerializer(read_only=True)
    source_coast = ProvinceSerializer(read_only=True, allow_null=True)
    target = ProvinceSerializer(read_only=True)
    target_coast = ProvinceSerializer(read_only=True, allow_null=True)
    aux = ProvinceSerializer(read_only=True)
    named_coast = ProvinceSerializer(read_only=True)
    resolution = OrderResolutionSerializer(read_only=True)
    order_type = serializers.ChoiceField(
        choices=OrderType.ORDER_TYPE_CHOICES, read_only=True
    )
    unit_type = serializers.ChoiceField(
        choices=UnitType.UNIT_TYPE_CHOICES, read_only=True
    )
    nation = NationSerializer(read_only=True)
    is_implicit = serializers.BooleanField(read_only=True)
    complete = serializers.BooleanField(allow_null=True, read_only=True)
    step = serializers.ChoiceField(
        choices=OrderCreationStep.ORDER_CREATION_STEP_CHOICES,
        allow_null=True,
        read_only=True,
    )
    title = serializers.CharField(allow_null=True, read_only=True)
    summary = serializers.CharField(allow_null=True, read_only=True)
    warning = serializers.SerializerMethodField()

    selected = serializers.ListField(
        child=serializers.CharField(),
        allow_empty=False,
        required=False,
    )

    def to_representation(self, instance):
        instance._move_coast_lookup = self.context.get("move_coast_lookup", {})
        return super().to_representation(instance)

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_warning(self, obj):
        return self.context.get("order_warnings", {}).get(obj.id)

    def validate_selected(self, value):
        phase = self.context["phase"]
        province_lookup = {p.province_id: p for p in phase.variant.provinces.all()}
        self.context["_province_lookup"] = province_lookup

        order = Order.objects.create_from_selected(
            self.context["request"].user, phase, value, province_lookup=province_lookup
        )
        try:
            get_options_for_order(order.phase.transformed_options, order)
        except Exception as e:
            raise exceptions.ValidationError(e)
        # Stash the validated order so create() doesn't have to re-run
        # create_from_selected (which would re-query phase_states and
        # rebuild province_lookup).
        self.context["_validated_order"] = order
        return order.selected

    def create(self, validated_data):
        order = self.context.get("_validated_order")
        if order is None:
            province_lookup = self.context.get("_province_lookup")
            if province_lookup is None:
                province_lookup = {
                    p.province_id: p
                    for p in self.context["phase"].variant.provinces.all()
                }
            order = Order.objects.create_from_selected(
                self.context["request"].user,
                self.context["phase"],
                validated_data["selected"],
                province_lookup=province_lookup,
            )

        if order.complete:
            with transaction.atomic():
                if Phase.objects.lock_if_active(self.context["phase"].id) is None:
                    raise serializers.ValidationError(IsCurrentPhaseActive.message)
                Order.objects.delete_existing_for_source(
                    order.phase_state, order.source
                )
                if self.context["phase"].type == PhaseType.ADJUSTMENT:
                    try:
                        order.clean()
                    except exceptions.ValidationError as e:
                        raise serializers.ValidationError(e.messages)
                order.save()
                return Order.objects.with_related_data().get(id=order.id)

        return order
