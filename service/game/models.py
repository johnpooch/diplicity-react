from collections import defaultdict
from datetime import timedelta
from functools import cached_property
import hashlib
import json
import random
import re
import uuid

from django.conf import settings
from django.contrib.postgres.expressions import ArraySubquery
from django.db import models, transaction
from django.http import Http404
from django.utils import timezone
from django.db.models import (
    Count,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Value,
    prefetch_related_objects,
)
from django.db.models.functions import Coalesce
from procrastinate.contrib.django import app as procrastinate_app
from common.constants import (
    CommitmentEvent,
    CommitmentRequirement,
    DeadlineMode,
    GameActionKey,
    GameBotKind,
    GameStatus,
    MemberKind,
    MovementPhaseDuration,
    MusterJob,
    MusterReminderJob,
    MusterStatus,
    PhaseFrequency,
    PhaseStatus,
    PhaseType,
    PressType,
    RatingJob,
    duration_to_seconds,
)
from common.checks import Decision
from common.models import BaseModel
from emit import emit
from phase.models import Phase, PhaseState
from phase.utils import (
    calculate_next_fixed_deadline,
    deadline_warning_offset,
    FREQUENCY_INTERVALS,
)
from member.checks import MeetsCommitmentRequirementCheck
from member.models import CommitmentEntry, Member, NationPreference
from order.models import Order, OrderResolution
from unit.models import Unit
from supply_center.models import SupplyCenter
from victory.models import Victory
from channel.models import ChannelMessage
from user_profile.models import UserProfile
from adjudicator import service as adjudication_service
from game.utils import assign_nations

FASTEST_START_MIN_PLAYERS = 3

GAME_RETRIEVE_REPRESENTATION_VERSION = 4


class GameQuerySet(models.QuerySet):

    def with_zero_unread_counts(self):
        return self.annotate(
            total_unread_message_count=Value(0, output_field=IntegerField())
        )

    def with_total_unread_counts(self, user):
        if not user.is_authenticated:
            return self.with_zero_unread_counts()
        unread_count_subquery = (
            ChannelMessage.objects.unread_by(user)
            .filter(channel__game=OuterRef("pk"))
            .order_by()
            .values("channel__game")
            .annotate(count=Count("id", distinct=True))
            .values("count")
        )
        return self.annotate(
            total_unread_message_count=Coalesce(
                Subquery(unread_count_subquery, output_field=IntegerField()),
                Value(0),
            )
        )

    def with_list_data(self):
        members_prefetch = Prefetch(
            "members",
            queryset=Member.objects.players()
            .not_replaced()
            .select_related(
                "nation",
                "user__profile__uploaded_picture",
                "user__bot",
                "rating_result",
            )
            .prefetch_related("nation_preferences__nation"),
        )

        victory_members_prefetch = Prefetch(
            "victory__members",
            queryset=Member.objects.select_related(
                "user__profile__uploaded_picture",
                "user__bot",
                "nation",
                "rating_result",
            ),
        )

        latest_phase = (
            Phase.objects.filter(game=OuterRef("game"))
            .order_by("-ordinal", "-id")
            .values("id")[:1]
        )
        latest_completed_phase = (
            Phase.objects.filter(game=OuterRef("game"), status=PhaseStatus.COMPLETED)
            .order_by("-ordinal", "-id")
            .values("id")[:1]
        )
        phases_prefetch = Prefetch(
            "phases",
            queryset=Phase.objects.filter(
                Q(id=Subquery(latest_phase)) | Q(id=Subquery(latest_completed_phase))
            ).only(
                "id",
                "ordinal",
                "season",
                "year",
                "type",
                "status",
                "scheduled_resolution",
                "game_id",
                "variant_id",
            ),
        )

        phase_ids = ArraySubquery(
            Phase.objects.filter(game=OuterRef("pk"))
            .order_by("ordinal", "id")
            .values("id")
        )

        return (
            self.select_related(
                "variant", "victory", "game_master__profile__uploaded_picture"
            )
            .prefetch_related(
                members_prefetch,
                victory_members_prefetch,
                phases_prefetch,
            )
            .annotate(phase_ids=phase_ids)
        )

    def with_retrieve_data(self):
        members_prefetch = Prefetch(
            "members",
            queryset=Member.objects.players()
            .not_replaced()
            .select_related(
                "nation__flag",
                "user__profile__uploaded_picture",
                "user__bot",
                "rating_result",
            )
            .prefetch_related("nation_preferences__nation"),
        )

        victory_members_prefetch = Prefetch(
            "victory__members",
            queryset=Member.objects.select_related(
                "user__profile__uploaded_picture",
                "user__bot",
                "nation__flag",
                "rating_result",
            ),
        )

        phases_prefetch = Prefetch("phases", queryset=Phase.objects.defer("options"))

        game_master_member_subquery = Member.objects.filter(
            game=OuterRef("pk"), kind=MemberKind.GAME_MASTER
        ).values("id")[:1]

        return (
            self.select_related(
                "variant", "victory", "game_master__profile__uploaded_picture"
            )
            .prefetch_related(
                members_prefetch,
                victory_members_prefetch,
                phases_prefetch,
            )
            .annotate(game_master_member_id=Subquery(game_master_member_subquery))
        )

    def filter_musterable(self):
        return self.filter(
            status=GameStatus.MUSTERING,
            sandbox=False,
            muster_deadline__isnull=False,
        )

    def filter_mine(self, user):
        return self.filter(id__in=Member.objects.filter(user=user).values("game_id"))

    def exclude_mine(self, user):
        return self.exclude(id__in=Member.objects.filter(user=user).values("game_id"))

    def with_my_games_data(self):
        return self.with_list_data().prefetch_related("variant__nations")

    def with_related_data(self):

        units_prefetch = Prefetch(
            "units",
            queryset=Unit.objects.select_related(
                "nation__flag",
                "province__parent",
                "dislodged_from",
            ).prefetch_related("province__named_coasts"),
        )

        supply_centers_prefetch = Prefetch(
            "supply_centers",
            queryset=SupplyCenter.objects.select_related(
                "nation__flag",
                "province__parent",
            ).prefetch_related("province__named_coasts"),
        )

        phase_states_prefetch = Prefetch(
            "phase_states",
            queryset=PhaseState.objects.select_related(
                "member__nation__flag",
                "member__user__profile__uploaded_picture",
                "member__user__bot",
            ).annotate(order_count=Count("orders")),
        )

        template_phase_prefetch = Prefetch(
            "variant__phases",
            queryset=Phase.objects.filter(
                game=None, status=PhaseStatus.TEMPLATE
            ).prefetch_related(
                units_prefetch,
                supply_centers_prefetch,
                phase_states_prefetch,
            ),
            to_attr="template_phases",
        )

        game_phases_prefetch = Prefetch(
            "phases",
            queryset=Phase.objects.prefetch_related(
                units_prefetch,
                supply_centers_prefetch,
                phase_states_prefetch,
            ),
        )

        members_prefetch = Prefetch(
            "members",
            queryset=Member.objects.players()
            .not_replaced()
            .select_related(
                "nation__flag",
                "user__profile__uploaded_picture",
                "user__bot",
                "rating_result",
            )
            .prefetch_related("nation_preferences__nation"),
        )

        victory_members_prefetch = Prefetch(
            "victory__members",
            queryset=Member.objects.select_related(
                "user__profile__uploaded_picture",
                "user__bot",
                "nation__flag",
                "rating_result",
            ),
        )

        return self.select_related(
            "victory", "game_master__profile__uploaded_picture"
        ).prefetch_related(
            # Variant data with optimized template phase
            "variant__provinces__parent",
            "variant__provinces__named_coasts",
            "variant__nations__flag",
            template_phase_prefetch,
            # Game phases data
            game_phases_prefetch,
            # Members data
            members_prefetch,
            # Victory data
            victory_members_prefetch,
        )


class GameManager(models.Manager):
    def get_queryset(self):
        return GameQuerySet(self.model, using=self._db)

    def with_total_unread_counts(self, user):
        return self.get_queryset().with_total_unread_counts(user)

    def with_list_data(self):
        return self.get_queryset().with_list_data()

    def with_retrieve_data(self):
        return self.get_queryset().with_retrieve_data()

    def with_related_data(self):
        return self.get_queryset().with_related_data()

    def hydrate_list_phases(self, games):
        phases, current_phases, latest_completed_phases = self._latest_phases(games)
        self._prefetch_for_phases(
            phases,
            current_phases + latest_completed_phases,
            "phase_states",
            PhaseState.objects.select_related("member").annotate(
                order_count=Count("orders")
            ),
        )
        self._hydrate_boards(current_phases)
        self._hydrate_nmrd_member_ids(games, latest_completed_phases)

    def hydrate_total_unread_counts(self, games, user):
        games_without_counts = [
            game for game in games if not hasattr(game, "total_unread_message_count")
        ]
        counts = {}
        if games_without_counts and user.is_authenticated:
            counts = dict(
                ChannelMessage.objects.unread_by(user)
                .filter(channel__game__in=[game.id for game in games_without_counts])
                .order_by()
                .values_list("channel__game")
                .annotate(count=Count("id", distinct=True))
            )
        for game in games_without_counts:
            game.total_unread_message_count = counts.get(game.id, 0)

    def hydrate_member_commitment_totals(self, games):
        members = [member for game in games for member in game.members.all()]
        members += [
            member
            for game in games
            if hasattr(game, "victory")
            for member in game.victory.members.all()
        ]
        Member.objects.hydrate_commitment_totals(members)

    def hydrate_retrieve_phases(self, games):
        phases, current_phases, latest_completed_phases = self._latest_phases(games)
        self._prefetch_for_phases(
            phases,
            current_phases + latest_completed_phases,
            "phase_states",
            PhaseState.objects.select_related("member__user").annotate(
                order_count=Count("orders")
            ),
        )
        self._hydrate_nmrd_member_ids(games, latest_completed_phases)

    def retrieve_fingerprint(self, game_id, request):
        user = request.user
        game = self.filter(id=game_id).with_total_unread_counts(user).values().first()
        if game is None:
            raise Http404
        members = list(Member.objects.filter(game_id=game_id).order_by("id").values())
        user_ids = {member["user_id"] for member in members} | {
            game["game_master_id"],
            user.id,
        }
        profiles = list(
            UserProfile.objects.filter(user_id__in=user_ids - {None})
            .annotate(uploaded_picture_hash=F("uploaded_picture__content_hash"))
            .order_by("id")
            .values()
        )
        phase_fields = [
            field.attname
            for field in Phase._meta.concrete_fields
            if field.name != "options"
        ]
        phases = list(
            Phase.objects.filter(game_id=game_id)
            .order_by("ordinal", "id")
            .values(*phase_fields)
        )
        completed_phases = [
            phase for phase in phases if phase["status"] == PhaseStatus.COMPLETED
        ]
        hydrated_phase_ids = {
            phase["id"] for phase in phases[-1:] + completed_phases[-1:]
        }
        phase_states = list(
            PhaseState.objects.filter(phase_id__in=hydrated_phase_ids)
            .annotate(order_count=Count("orders"))
            .order_by("id")
            .values()
        )
        nation_preferences = list(
            NationPreference.objects.filter(member__game_id=game_id)
            .order_by("id")
            .values()
        )
        victory_members = list(
            Victory.members.through.objects.filter(victory__game_id=game_id)
            .order_by("id")
            .values("id", "victory_id", "member_id", "victory__winning_phase_id")
        )
        rated_member_ids = list(
            Member.objects.filter(game_id=game_id, rating_result__isnull=False)
            .order_by("id")
            .values_list("id", flat=True)
        )
        assigned_reports = (
            list(
                Member.objects.filter(
                    game_id=game_id, reports_received__assigned_to_id=user.id
                )
                .order_by("reports_received__id")
                .values("reports_received__id", "reports_received__review__id")
            )
            if any(
                profile["user_id"] == user.id and profile["is_moderator"]
                for profile in profiles
            )
            else []
        )
        projection = [
            GAME_RETRIEVE_REPRESENTATION_VERSION,
            user.id,
            request.build_absolute_uri("/"),
            game,
            members,
            profiles,
            phases,
            phase_states,
            nation_preferences,
            victory_members,
            rated_member_ids,
            assigned_reports,
            sorted(Member.objects.commitment_totals(user_ids - {None}).items()),
        ]
        canonical = json.dumps(projection, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()[:32]

    def _latest_phases(self, games):
        phases, current_phases, latest_completed_phases = [], [], []
        for game in games:
            game_phases = list(game.phases.all())
            completed_phases = [
                phase for phase in game_phases if phase.status == PhaseStatus.COMPLETED
            ]
            phases += game_phases
            current_phases += game_phases[-1:]
            latest_completed_phases += completed_phases[-1:]
        return phases, current_phases, latest_completed_phases

    def nmrd_member_ids_by_game(self, game_ids):
        latest_orders_outcome = (
            PhaseState.objects.filter(
                member=OuterRef("pk"),
                phase__status=PhaseStatus.COMPLETED,
                orders_outcome__isnull=False,
            )
            .order_by("-phase__ordinal")
            .values("orders_outcome")[:1]
        )
        nmrd_members = (
            Member.objects.filter(game_id__in=game_ids)
            .annotate(latest_orders_outcome=Subquery(latest_orders_outcome))
            .filter(latest_orders_outcome=PhaseState.OrdersOutcome.NMR)
            .values_list("game_id", "id")
        )
        nmrd_member_ids = defaultdict(set)
        for game_id, member_id in nmrd_members:
            nmrd_member_ids[game_id].add(member_id)
        return nmrd_member_ids

    def _hydrate_nmrd_member_ids(self, games, latest_completed_phases):
        game_ids = {phase.game_id for phase in latest_completed_phases}
        nmrd_member_ids = (
            self.nmrd_member_ids_by_game(game_ids) if game_ids else defaultdict(set)
        )
        for game in games:
            game.nmrd_member_ids = nmrd_member_ids[game.id]

    def _hydrate_boards(self, phases):
        phase_ids = [phase.id for phase in phases]
        units = defaultdict(list)
        for unit in Unit.objects.filter(phase_id__in=phase_ids).values(
            "phase_id", "type", "dislodged", "nation__name", "province__province_id"
        ):
            units[unit["phase_id"]].append(unit)
        supply_centers = defaultdict(list)
        for supply_center in SupplyCenter.objects.filter(
            phase_id__in=phase_ids
        ).values("phase_id", "nation__name", "province__province_id"):
            supply_centers[supply_center["phase_id"]].append(supply_center)
        for phase in phases:
            phase.board_units = units[phase.id]
            phase.board_supply_centers = supply_centers[phase.id]

    def _prefetch_for_phases(self, phases, target_phases, lookup, queryset):
        target_ids = {phase.id for phase in target_phases}
        prefetch_related_objects(
            [phase for phase in phases if phase.id in target_ids],
            Prefetch(lookup, queryset=queryset),
        )
        prefetch_related_objects(
            [phase for phase in phases if phase.id not in target_ids],
            Prefetch(lookup, queryset=queryset.none()),
        )

    def filter_musterable(self):
        return self.get_queryset().filter_musterable()

    def filter_mine(self, user):
        return self.get_queryset().filter_mine(user)

    def fastest_start(self, user):
        candidates = (
            self.filter(status=GameStatus.PENDING, private=False, sandbox=False)
            .exclude_mine(user)
            .annotate(
                player_count=Count(
                    "members",
                    filter=Q(
                        members__kind=MemberKind.PLAYER,
                        members__left_at__isnull=True,
                    ),
                    distinct=True,
                ),
                seat_count=Count(
                    "variant__nations",
                    filter=Q(variant__nations__non_playable=False),
                    distinct=True,
                ),
            )
            .filter(player_count__gte=FASTEST_START_MIN_PLAYERS)
            .order_by(F("seat_count") - F("player_count"), "-created_at")
        )
        fastest = next(
            (
                game
                for game in candidates.iterator()
                if not game.show_short_game_join_warning
            ),
            None,
        )
        if fastest is None:
            return None
        game = self.with_list_data().get(pk=fastest.pk)
        self.hydrate_list_phases([game])
        self.hydrate_member_commitment_totals([game])
        return game

    def arm_muster(self, game):
        state = list(
            self.filter(pk=game.pk)
            .annotate(
                musterable=Exists(self.filter_musterable().filter(pk=OuterRef("pk")))
            )
            .values_list(
                "muster_job_id",
                "muster_reminder_job_id",
                "muster_deadline",
                "musterable",
            )[:1]
        )
        if not state:
            return None
        current_job_id, current_reminder_job_id, muster_deadline, musterable = state[0]

        should_arm, schedule_at, reminder_at = False, None, None
        if musterable:
            should_arm = True
            if not game.is_mustered():
                schedule_at = muster_deadline
                reminder_at = self._muster_reminder_at(game, muster_deadline)

        new_job_id = self._arm_muster_job(
            game,
            current_job_id,
            should_arm,
            schedule_at,
            MusterJob.TASK_NAME,
            MusterJob.LIVE_STATUSES,
            lock=MusterJob.lock_for_game(game.pk),
        )
        new_reminder_job_id = self._arm_muster_job(
            game,
            current_reminder_job_id,
            reminder_at is not None,
            reminder_at,
            MusterReminderJob.TASK_NAME,
            MusterReminderJob.LIVE_STATUSES,
        )

        updates = {}
        if new_job_id != current_job_id:
            updates["muster_job_id"] = new_job_id
        if new_reminder_job_id != current_reminder_job_id:
            updates["muster_reminder_job_id"] = new_reminder_job_id
        if updates:
            self.filter(pk=game.pk).update(**updates)
            for field, value in updates.items():
                setattr(game, field, value)

        return new_job_id

    def _muster_reminder_at(self, game, muster_deadline):
        window_seconds = game.get_effective_phase_duration_seconds(PhaseType.MOVEMENT)
        return muster_deadline - deadline_warning_offset(window_seconds)

    def _arm_muster_job(
        self,
        game,
        current_job_id,
        should_arm,
        schedule_at,
        task_name,
        live_statuses,
        lock=None,
    ):
        if current_job_id is not None:
            armed = procrastinate_app.job_manager.list_jobs(id=current_job_id)
            if (
                should_arm
                and armed
                and armed[0].status in live_statuses
                and armed[0].scheduled_at == schedule_at
            ):
                return current_job_id
            procrastinate_app.job_manager.cancel_job_by_id(current_job_id)

        if not should_arm:
            return None

        return procrastinate_app.configure_task(
            task_name,
            schedule_at=schedule_at,
            lock=lock,
        ).defer(game_id=game.pk)

    def send_muster_reminder(self, game_id):
        now = timezone.now()
        game = (
            self.filter_musterable().filter(pk=game_id, muster_deadline__gt=now).first()
        )
        if game is None or self._muster_reminder_at(game, game.muster_deadline) > now:
            return

        recipients = list(game.unmustered_members().values_list("user_id", flat=True))
        if recipients:
            emit("muster_reminder", game=game, recipients=recipients)

    def start_if_mustered(self, game_id):
        with transaction.atomic():
            game = (
                self.select_for_update()
                .filter(pk=game_id, status=GameStatus.MUSTERING)
                .first()
            )
            if game is None:
                return None

            unmustered = list(game.unmustered_members().select_related("user"))
            if unmustered and (
                game.muster_deadline is None or game.muster_deadline > timezone.now()
            ):
                return None

            unmustered_user_ids = {
                member.user_id for member in unmustered if member.user_id is not None
            }
            recipients = list(game.seated_member_user_ids() - unmustered_user_ids)

            no_show_kind = (
                CommitmentEvent.MUSTER_NO_SHOW
                if game.members.playing_humans()
                .exclude(id__in=[m.id for m in unmustered])
                .exists()
                else CommitmentEvent.AGAINST_BOTS_ONLY
            )

            game.start(notify_user_ids=recipients)

            for member in unmustered:
                Member.objects.remove(member)
                CommitmentEntry.objects.record(member, no_show_kind)

            if unmustered_user_ids:
                emit(
                    "removed_from_muster",
                    game=game,
                    recipients=list(unmustered_user_ids),
                )

            return game

    def create_from_template(self, variant, **kwargs):
        template_phase = variant.template_phase
        game = self.create(variant=variant, **kwargs)

        phase = game.phases.create(
            game=game,
            variant=variant,
            season=template_phase.season,
            year=template_phase.year,
            type=template_phase.type,
            status=PhaseStatus.PENDING,
            ordinal=1,
        )

        from unit.models import Unit

        units_to_create = [
            Unit(
                phase=phase,
                type=template_unit.type,
                nation=template_unit.nation,
                province=template_unit.province,
                dislodged=template_unit.dislodged,
                dislodged_from=template_unit.dislodged_from,
            )
            for template_unit in template_phase.units.all()
        ]
        Unit.objects.bulk_create(units_to_create)

        from supply_center.models import SupplyCenter

        supply_centers_to_create = [
            SupplyCenter(
                phase=phase,
                nation=template_sc.nation,
                province=template_sc.province,
            )
            for template_sc in template_phase.supply_centers.all()
        ]
        SupplyCenter.objects.bulk_create(supply_centers_to_create)

        # Store phase on game object to avoid querying for it later
        game._created_phase = phase
        return game

    def create_sandbox(self, user, *, name, variant, **kwargs):
        kwargs.setdefault("sandbox", True)
        kwargs.setdefault("private", True)
        kwargs.setdefault("movement_phase_duration", None)

        with transaction.atomic():
            game = self.create_from_template(variant, name=name, **kwargs)

            nations_list = [n for n in variant.nations.all() if not n.non_playable]
            members_to_create = [
                Member(game=game, user=user, sandbox=True) for _ in nations_list
            ]
            created_members = Member.objects.bulk_create(members_to_create)

            current_phase = getattr(game, "_created_phase", None)
            if current_phase is None:
                current_phase = game.phases.first()

            game.start(current_phase=current_phase, members=created_members)

            if hasattr(game, "_created_phase"):
                delattr(game, "_created_phase")

        return game

    def clone_to_sandbox(self, user, *, source_phase, name):
        source_game = source_phase.game
        variant = source_game.variant
        history = list(
            source_game.phases.filter(
                ordinal__lt=source_phase.ordinal, status=PhaseStatus.COMPLETED
            ).prefetch_related(
                "units",
                "supply_centers",
                "phase_states__member__nation",
                "phase_states__orders__resolution",
            )
        )

        with transaction.atomic():
            game = self.create(
                variant=variant,
                name=name,
                sandbox=True,
                private=True,
                movement_phase_duration=None,
            )

            phases = Phase.objects.bulk_create(
                [
                    Phase(
                        game=game,
                        variant=variant,
                        season=phase.season,
                        year=phase.year,
                        type=phase.type,
                        status=PhaseStatus.COMPLETED,
                        ordinal=phase.ordinal,
                        started_at=phase.started_at,
                        completed_at=phase.completed_at,
                        options=phase.options,
                        contested_provinces=phase.contested_provinces,
                    )
                    for phase in history
                ]
                + [
                    Phase(
                        game=game,
                        variant=variant,
                        season=source_phase.season,
                        year=source_phase.year,
                        type=source_phase.type,
                        status=PhaseStatus.PENDING,
                        ordinal=source_phase.ordinal,
                        contested_provinces=source_phase.contested_provinces,
                    )
                ]
            )
            current_phase = phases[-1]
            phase_pairs = list(zip(history + [source_phase], phases))

            Unit.objects.bulk_create(
                [
                    Unit(
                        phase=phase,
                        type=unit.type,
                        nation_id=unit.nation_id,
                        province_id=unit.province_id,
                        dislodged=unit.dislodged,
                        dislodged_from_id=unit.dislodged_from_id,
                    )
                    for source, phase in phase_pairs
                    for unit in source.units.all()
                ]
            )
            SupplyCenter.objects.bulk_create(
                [
                    SupplyCenter(
                        phase=phase,
                        nation_id=supply_center.nation_id,
                        province_id=supply_center.province_id,
                    )
                    for source, phase in phase_pairs
                    for supply_center in source.supply_centers.all()
                ]
            )

            nations = [n for n in variant.nations.all() if not n.non_playable]
            members = Member.objects.bulk_create(
                [Member(game=game, user=user, sandbox=True) for _ in nations]
            )

            game.start(current_phase=current_phase, members=members)

            phase_states = []
            source_orders = []
            for source, phase in zip(history, phases):
                source_phase_states = defaultdict(list)
                for phase_state in source.phase_states.all():
                    source_phase_states[phase_state.member.nation_id].append(
                        phase_state
                    )

                nations_with_orders = phase.nations_with_possible_orders
                for member in members:
                    matches = source_phase_states[member.nation_id]
                    primary = next(
                        (ps for ps in matches if ps.has_possible_orders),
                        matches[0] if matches else None,
                    )
                    phase_states.append(
                        PhaseState(
                            phase=phase,
                            member=member,
                            has_possible_orders=member.nation.name
                            in nations_with_orders,
                            orders_confirmed=True,
                            eliminated=primary.eliminated if primary else False,
                            orders_outcome=primary.orders_outcome if primary else None,
                        )
                    )
                    source_orders.append(
                        [order for ps in matches for order in ps.orders.all()]
                    )

            PhaseState.objects.bulk_create(phase_states)

            order_pairs = [
                (
                    order,
                    Order(
                        phase_state=phase_state,
                        order_type=order.order_type,
                        source_id=order.source_id,
                        target_id=order.target_id,
                        aux_id=order.aux_id,
                        unit_type=order.unit_type,
                        named_coast_id=order.named_coast_id,
                        is_implicit=order.is_implicit,
                    ),
                )
                for phase_state, orders in zip(phase_states, source_orders)
                for order in orders
            ]
            Order.objects.bulk_create([order for _, order in order_pairs])

            resolutions = []
            for source, order in order_pairs:
                resolution = getattr(source, "resolution", None)
                if resolution is not None:
                    resolutions.append(
                        OrderResolution(
                            order=order,
                            status=resolution.status,
                            by_id=resolution.by_id,
                        )
                    )
            OrderResolution.objects.bulk_create(resolutions)

        return game


class Game(BaseModel):

    objects = GameManager()

    id = models.CharField(max_length=150, primary_key=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_games",
    )
    game_master = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="game_master_games",
    )
    admin = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="administered_games",
    )
    variant = models.ForeignKey(
        "variant.Variant", on_delete=models.CASCADE, related_name="games"
    )
    name = models.CharField(max_length=100)
    status = models.CharField(
        max_length=20, choices=GameStatus.STATUS_CHOICES, default=GameStatus.PENDING
    )
    sandbox = models.BooleanField(default=False)
    private = models.BooleanField(default=False)
    anonymous = models.BooleanField(default=False)
    ranked = models.BooleanField(default=False, db_default=False)
    bot_kind = models.CharField(
        max_length=20,
        choices=GameBotKind.BOT_KIND_CHOICES,
        default=GameBotKind.NONE,
        db_default=GameBotKind.NONE,
    )
    press_type = models.CharField(
        max_length=20,
        choices=PressType.PRESS_TYPE_CHOICES,
        default=PressType.FULL_PRESS,
    )
    commitment_requirement = models.CharField(
        max_length=20,
        choices=CommitmentRequirement.COMMITMENT_REQUIREMENT_CHOICES,
        default=CommitmentRequirement.OPEN,
    )
    movement_phase_duration = models.CharField(
        max_length=20,
        choices=MovementPhaseDuration.MOVEMENT_PHASE_DURATION_CHOICES,
        null=True,
        blank=True,
        default=MovementPhaseDuration.TWENTY_FOUR_HOURS,
    )
    retreat_phase_duration = models.CharField(
        max_length=20,
        choices=MovementPhaseDuration.MOVEMENT_PHASE_DURATION_CHOICES,
        null=True,
        blank=True,
    )
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    paused_at = models.DateTimeField(null=True, blank=True)
    nmr_extensions_allowed = models.PositiveSmallIntegerField(default=0)
    deadline_mode = models.CharField(
        max_length=20,
        choices=DeadlineMode.DEADLINE_MODE_CHOICES,
        default=DeadlineMode.FIXED_TIME,
    )
    fixed_deadline_time = models.TimeField(null=True, blank=True)
    fixed_deadline_timezone = models.CharField(max_length=50, null=True, blank=True)
    movement_frequency = models.CharField(
        max_length=20,
        choices=PhaseFrequency.PHASE_FREQUENCY_CHOICES,
        null=True,
        blank=True,
    )
    retreat_frequency = models.CharField(
        max_length=20,
        choices=PhaseFrequency.PHASE_FREQUENCY_CHOICES,
        null=True,
        blank=True,
    )
    muster_required = models.BooleanField(default=False)
    muster_deadline = models.DateTimeField(null=True, blank=True)
    muster_job_id = models.BigIntegerField(null=True, blank=True, editable=False)
    muster_reminder_job_id = models.BigIntegerField(
        null=True, blank=True, editable=False
    )

    def save(self, *args, **kwargs):
        if self.id:
            super().save(*args, **kwargs)
            return

        self.id = self._suffixed_id(self._generate_base_id())
        kwargs.setdefault("force_insert", True)
        super().save(*args, **kwargs)

    def _generate_base_id(self):
        base_id = re.sub(r"[^a-z0-9]+", "-", self.name.lower())
        return re.sub(r"^-+|-+$", "", base_id)

    def _suffixed_id(self, base_id):
        return f"{base_id}-{str(uuid.uuid4())[:8]}"

    @property
    def current_phase(self):
        # Use prefetched data if available
        if hasattr(self, "active_phases_list"):
            return self.active_phases_list[-1] if self.active_phases_list else None

        if "phases" in getattr(self, "_prefetched_objects_cache", {}):
            phases = list(self.phases.all())
            return phases[-1] if phases else None

        return self.phases.order_by("ordinal", "id").last()

    @property
    def is_finalizing(self):
        current_phase = self.current_phase
        return (
            current_phase is not None and current_phase.status == PhaseStatus.FINALIZING
        )

    @property
    def in_first_year(self):
        if "phases" in getattr(self, "_prefetched_objects_cache", {}):
            phases = list(self.phases.all())
            first_phase = phases[0] if phases else None
        else:
            first_phase = self.phases.order_by("ordinal", "id").first()
        current_phase = self.current_phase
        if current_phase is None or first_phase is None:
            return False
        return current_phase.year == first_phase.year

    @property
    def movement_phase_duration_seconds(self):
        return duration_to_seconds(self.movement_phase_duration)

    @property
    def retreat_phase_duration_seconds(self):
        duration = self.retreat_phase_duration or self.movement_phase_duration
        return duration_to_seconds(duration)

    @property
    def show_short_game_join_warning(self):
        seconds = self.get_effective_phase_duration_seconds(PhaseType.MOVEMENT)
        return seconds is not None and seconds < duration_to_seconds(
            MovementPhaseDuration.TWENTY_FOUR_HOURS
        )

    @property
    def effective_retreat_frequency(self):
        return self.retreat_frequency or self.movement_frequency

    @property
    def is_paused(self):
        return self.paused_at is not None

    @property
    def manager_label(self):
        return (
            "the Game Master" if self.game_master_id is not None else "the game creator"
        )

    @property
    def anonymity_active(self):
        return self.anonymous and self.status != GameStatus.COMPLETED

    @cached_property
    def nmrd_member_ids(self):
        if not any(p.status == PhaseStatus.COMPLETED for p in self.phases.all()):
            return set()
        return Game.objects.nmrd_member_ids_by_game([self.id])[self.id]

    def get_phase_duration_seconds(self, phase_type):
        if phase_type == PhaseType.MOVEMENT:
            return self.movement_phase_duration_seconds
        else:
            return self.retreat_phase_duration_seconds

    def get_effective_phase_duration_seconds(self, phase_type):
        if self.deadline_mode == DeadlineMode.FIXED_TIME:
            frequency = self.get_phase_frequency(phase_type)
            interval = FREQUENCY_INTERVALS.get(frequency) if frequency else None
            return int(interval.total_seconds()) if interval else None
        return self.get_phase_duration_seconds(phase_type)

    def get_phase_frequency(self, phase_type):
        if phase_type == PhaseType.MOVEMENT:
            return self.movement_frequency
        else:
            return self.effective_retreat_frequency

    def get_scheduled_resolution(
        self, phase_type, is_first_phase=False, reference_time=None
    ):
        if self.deadline_mode == DeadlineMode.FIXED_TIME:
            frequency = self.get_phase_frequency(phase_type)
            if (
                not frequency
                or not self.fixed_deadline_time
                or not self.fixed_deadline_timezone
            ):
                return None
            return calculate_next_fixed_deadline(
                target_time=self.fixed_deadline_time,
                frequency=frequency,
                tz_name=self.fixed_deadline_timezone,
                reference_time=reference_time,
                is_first_phase=is_first_phase,
            )
        else:
            phase_duration_seconds = self.get_phase_duration_seconds(phase_type)
            if phase_duration_seconds:
                return timezone.now() + timedelta(seconds=phase_duration_seconds)
            return None

    def join_decision(self, user):
        if self.game_master_id is not None and self.game_master_id == user.id:
            return Decision(False)
        user_is_member = any(
            member.user_id is not None and member.user_id == user.id
            for member in self.members.all()
        )
        if user_is_member or self.status != GameStatus.PENDING:
            return Decision(False)
        return MeetsCommitmentRequirementCheck.decide(self, user)

    def can_join(self, user):
        return self.join_decision(user).allowed

    def can_leave(self, user):
        user_is_player = any(
            member.user_id is not None and member.user_id == user.id
            for member in self.members.all()
            if not member.is_game_master
        )
        game_is_unstarted = self.status in (
            GameStatus.PENDING,
            GameStatus.MUSTERING,
        )
        return user_is_player and game_is_unstarted

    def can_withdraw(self, user):
        if self.status != GameStatus.ACTIVE or self.sandbox:
            return False
        return any(
            member.user_id is not None
            and member.user_id == user.id
            and not member.is_game_master
            and not member.eliminated
            and member.occupied
            for member in self.members.all()
        )

    def can_delete(self, user):
        if (
            self.status in (GameStatus.PENDING, GameStatus.MUSTERING)
            and self.game_master_id is not None
            and self.game_master_id == user.id
        ):
            return True
        if not self.sandbox:
            return False
        return any(
            member.user_id is not None and member.user_id == user.id
            for member in self.members.all()
        )

    def can_manage(self, user):
        return self.admin_id == user.id

    def can_remove_member(self, member):
        if member.is_game_master or member.left_seat or member.withdrawn:
            return False
        if self.status in (GameStatus.PENDING, GameStatus.MUSTERING):
            return True
        if self.status != GameStatus.ACTIVE:
            return False
        if member.is_bot:
            return True
        return member.civil_disorder or member.id in self.nmrd_member_ids

    def actions_for(self, user):
        return self._actions_from(user, GameActionKey.GAME_INFO_KEYS)

    def player_list_actions_for(self, user):
        return self._actions_from(user, GameActionKey.PLAYER_LIST_KEYS)

    def seat_actions_for(self, user):
        return self._actions_from(user, GameActionKey.SEAT_KEYS)

    def orders_actions_for(self, user):
        return self._actions_from(user, GameActionKey.ORDERS_KEYS)

    def open_seat_actions_for(self, user):
        return self._actions_from(user, GameActionKey.OPEN_SEAT_KEYS)

    def _actions_from(self, user, keys):
        if not user.is_authenticated:
            return []
        join = self.join_decision(user)
        available = self._action_availability(user, join)
        blocked = {GameActionKey.JOIN: join.reason}
        return [
            {"key": key, "blocked_reason": blocked.get(key)}
            for key in keys
            if available[key] or blocked.get(key)
        ]

    def _action_availability(self, user, join):
        manages = self.can_manage(user)
        active = self.status == GameStatus.ACTIVE
        current_phase = self.current_phase
        is_player = any(
            member.user_id is not None
            and member.user_id == user.id
            and not member.is_game_master
            for member in self.members.all()
        )
        is_game_master = (
            self.game_master_id is not None and self.game_master_id == user.id
        )
        return {
            GameActionKey.JOIN: join.allowed,
            GameActionKey.CONFIRM_SEAT: self.muster_status(user)
            == MusterStatus.CONFIRMATION_REQUIRED,
            GameActionKey.EDIT_NATION_PREFERENCES: self.status
            in (GameStatus.PENDING, GameStatus.MUSTERING)
            and is_player,
            GameActionKey.ASSIGN_NATIONS: self.status == GameStatus.PENDING
            and is_game_master,
            GameActionKey.EXTEND_DEADLINE: (
                manages
                and active
                and not self.is_paused
                and current_phase is not None
                and current_phase.scheduled_resolution is not None
            ),
            GameActionKey.PAUSE: manages
            and active
            and not self.is_paused
            and not self.is_finalizing,
            GameActionKey.UNPAUSE: manages and active and self.is_paused,
            GameActionKey.CLONE_TO_SANDBOX: active and not self.sandbox and is_player,
            GameActionKey.LEAVE: self.can_leave(user),
            GameActionKey.WITHDRAW: self.can_withdraw(user),
            GameActionKey.RECLAIM_SEAT: active
            and any(
                member.user_id == user.id and member.reclaimable
                for member in self.members.all()
            ),
            GameActionKey.DELETE: self.can_delete(user),
            GameActionKey.ADD_BOT: self.status == GameStatus.PENDING
            and manages
            and self.bot_kind != GameBotKind.NONE
            and self.has_open_seat(),
        }

    def get_public_press(self):
        return self.channels.get(private=False)

    def seat(self, user, kind=MemberKind.PLAYER):
        previous = Member.all_objects.filter(game=self, user=user).first()
        if previous is not None and previous.left:
            return Member.objects.rejoin(previous, kind)
        member = self.members.create(user=user, kind=kind)
        self.get_public_press().member_channels.create(member=member)
        return member

    def reassign_admin(self):
        candidates = [
            member
            for member in self.members.players()
            .humans()
            .exclude(user_id=self.admin_id)
            if member.occupied
        ]
        if not candidates:
            return

        new_admin = random.choice(candidates).user
        self.admin = new_admin
        self.save(update_fields=["admin"])

        emit("game_admin_reassigned", game=self)

    def _with_game_master(self, user_ids):
        result = set(user_ids)
        if self.game_master_id is not None:
            result.add(self.game_master_id)
        return result

    def seated_member_user_ids(self):
        ids = {
            m.user_id
            for m in self.members.all()
            if m.user_id is not None and m.occupied
        }
        return self._with_game_master(ids)

    def active_member_user_ids(self):
        active = self.members.filter(eliminated_at__isnull=True)
        ids = {m.user_id for m in active if m.user_id is not None and m.occupied}
        return self._with_game_master(ids)

    def should_abandon(self):
        if self.sandbox:
            return False

        remaining = list(
            self.members.players()
            .not_replaced()
            .filter(eliminated_at__isnull=True)
            .select_related("user__bot")
        )
        if not remaining:
            return False

        human_game_master = self.game_master_id is not None and not hasattr(
            self.game_master, "bot"
        )
        return all(m.vacant or (m.is_bot and not human_game_master) for m in remaining)

    def winner_members(self):
        victory = Victory.objects.filter(game=self).prefetch_related("members").first()
        return list(victory.members.all()) if victory is not None else []

    def winner_user_ids(self):
        return {m.user_id for m in self.winner_members() if m.user_id is not None}

    def phase_confirmed(self, user):
        current_phase = self.current_phase
        if current_phase is None:
            return False
        for phase_state in current_phase.phase_states.all():
            if (
                phase_state.member.user_id is not None
                and phase_state.member.user_id == user.id
                and phase_state.orders_confirmed
            ):
                return True
        return False

    def start(self, current_phase=None, members=None, notify_user_ids=None):
        if self.status not in (GameStatus.PENDING, GameStatus.MUSTERING):
            raise ValueError("Game is not pending")

        with transaction.atomic():
            # Use provided phase/members to avoid unnecessary queries, or fetch if not provided
            if current_phase is None:
                current_phase = self.current_phase
            if members is None:
                members = list(self.members.players())
            prefetch_related_objects(members, "nation_preferences")

            adjudication_data = adjudication_service.start(current_phase)

            current_phase.status = PhaseStatus.ACTIVE
            current_phase.options = adjudication_data["options"]
            current_phase.scheduled_resolution = self.get_scheduled_resolution(
                current_phase.type, is_first_phase=True
            )
            current_phase.save()

            # Use prefetched nations if available, otherwise fetch
            # variant.nations.all() is already prefetched via with_game_creation_data()
            # Accessing .all() on a prefetched queryset doesn't trigger a new query
            nations = [n for n in self.variant.nations.all() if not n.non_playable]

            assignments = assign_nations(self.id, members, nations)

            now = timezone.now()
            for member in members:
                member.nation = assignments[member.id]
                member.nmr_extensions_remaining = self.nmr_extensions_allowed
                member.updated_at = now

            # Use bulk_update to avoid n+1 queries
            Member.objects.bulk_update(
                members, ["nation", "nmr_extensions_remaining", "updated_at"]
            )

            nations_with_orders = current_phase.nations_with_possible_orders
            phase_states_to_create = [
                PhaseState(
                    phase=current_phase,
                    member=member,
                    has_possible_orders=member.nation.name in nations_with_orders,
                )
                for member in members
            ]
            PhaseState.objects.bulk_create(phase_states_to_create)

            self.status = GameStatus.ACTIVE
            self.started_at = timezone.now()
            self.muster_deadline = None
            self.save()

            if notify_user_ids is None:
                emit("game_start", game=self)
            else:
                emit("game_start", game=self, recipients=notify_user_ids)
            emit("phase_started", phase=current_phase)

    def finish(self, status):
        with transaction.atomic():
            self.status = status
            self.finished_at = timezone.now()
            self.save()

            for phase in self.phases.exclude(status=PhaseStatus.COMPLETED):
                phase.status = PhaseStatus.COMPLETED
                phase.scheduled_resolution = None
                phase.save()

    def finish_with_draw(self, phase, members):
        victory = Victory.objects.create(game=self, winning_phase=phase)
        victory.members.set(members)
        self.finish(GameStatus.COMPLETED)
        self.defer_rating()
        return victory

    def defer_rating(self):
        transaction.on_commit(
            lambda: procrastinate_app.configure_task(RatingJob.TASK_NAME).defer(
                game_id=self.pk
            )
        )

    def emit_game_ended(self):
        try:
            victory = Victory.objects.prefetch_related("members").get(game=self)
        except Victory.DoesNotExist:
            return

        if victory.members.count() >= 2:
            emit("game_draw", game=self)
        else:
            emit("game_solo_win", game=self)
            emit("game_solo_loss", game=self)

    def has_open_seat(self):
        return (
            self.members.players().count()
            < self.variant.nations.filter(non_playable=False).count()
        )

    def start_if_full(self):
        if self.status != GameStatus.PENDING:
            return False
        playable_nations = self.variant.nations.filter(non_playable=False).count()
        if self.members.players().count() != playable_nations:
            return False

        if self.muster_required:
            window_seconds = self.get_effective_phase_duration_seconds(
                PhaseType.MOVEMENT
            )
            if window_seconds is not None:
                self.enter_mustering(window_seconds)
                return True

        self.start()
        return True

    def unmustered_members(self):
        return (
            self.members.players()
            .filter(mustered_at__isnull=True)
            .filter(user__bot__isnull=True)
        )

    def is_mustered(self):
        return not self.unmustered_members().exists()

    def muster_status(self, user):
        if self.status != GameStatus.MUSTERING or not user.is_authenticated:
            return None
        current_member = next(
            (
                member
                for member in self.members.all()
                if member.user_id == user.id and not member.is_game_master
            ),
            None,
        )
        if current_member is None:
            return None
        if current_member.seat_confirmed:
            return MusterStatus.CONFIRMED
        return MusterStatus.CONFIRMATION_REQUIRED

    def enter_mustering(self, window_seconds):
        self.status = GameStatus.MUSTERING
        self.muster_deadline = timezone.now() + timedelta(seconds=window_seconds)
        self.save()

        emit("mustering_started", game=self)

    def return_to_pending(self):
        if self.status != GameStatus.MUSTERING:
            return False
        self.status = GameStatus.PENDING
        self.muster_deadline = None
        self.save()
        return True

    def pause(self):
        if self.status != GameStatus.ACTIVE:
            raise ValueError("Can only pause an active game")
        if self.is_paused:
            raise ValueError("Game is already paused")
        self.paused_at = timezone.now()
        self.save()

        current_phase = self.current_phase
        if current_phase:
            Phase.objects.arm_resolution(current_phase)
            Phase.objects.arm_warning(current_phase)

    @transaction.atomic
    def unpause(self):
        if self.status != GameStatus.ACTIVE:
            raise ValueError("Can only unpause an active game")
        if not self.is_paused:
            raise ValueError("Game is not paused")

        pause_duration = timezone.now() - self.paused_at
        current_phase = self.current_phase

        if current_phase and current_phase.scheduled_resolution:
            current_phase.scheduled_resolution += pause_duration
            current_phase.save()

        self.paused_at = None
        self.save()

        if current_phase:
            Phase.objects.arm_resolution(current_phase)
            Phase.objects.arm_warning(current_phase)

    def delete_if_empty_pending(self):
        human_members = self.members.players().filter(user__bot__isnull=True)
        if (
            self.status in (GameStatus.PENDING, GameStatus.MUSTERING)
            and not human_members.exists()
        ):
            self.delete()
            return True
        return False

    def extend_deadline(self, duration):
        if self.status != GameStatus.ACTIVE:
            raise ValueError("Can only extend deadline for an active game")
        if self.is_paused:
            raise ValueError("Cannot extend deadline while game is paused")

        current_phase = self.current_phase
        if not current_phase or not current_phase.scheduled_resolution:
            raise ValueError("No active phase with a scheduled resolution")

        extension_seconds = duration_to_seconds(duration)
        if not extension_seconds:
            raise ValueError("Invalid duration")

        current_phase.scheduled_resolution += timedelta(seconds=extension_seconds)
        current_phase.save()

    class Meta:
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["variant"]),
            models.Index(fields=["muster_deadline"]),
        ]
