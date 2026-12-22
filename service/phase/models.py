import json
from contextlib import contextmanager
from functools import cached_property

from django.db import models, transaction
from django.db.models import F, Q, Exists, OuterRef, Count, Prefetch
from django.utils import timezone
from procrastinate.contrib.django import app as procrastinate_app
from common.models import BaseModel
from datetime import timedelta
from common.constants import (
    CommitmentEvent,
    PhaseStatus,
    PhaseType,
    GameStatus,
    DeadlineMode,
    OrderType,
    ResolutionJob,
    DeadlineWarningJob,
)
from adjudicator.service import resolve, start
from member.models import CommitmentEntry, Member
from order.models import OrderResolution, Order
from phase.utils import (
    transform_options,
    build_notification_body,
    compress_deadline,
    deadline_warning_offset,
    format_deadline,
)
from province.models import Province
from supply_center.models import SupplyCenter
from unit.models import Unit
from victory.utils import check_for_solo_winner
from victory.models import Victory
from emit import emit


class PhaseQuerySet(models.QuerySet):
    def with_related_data(self):
        return self.select_related("variant", "game").prefetch_related(
            "units__nation__flag",
            "units__province__parent",
            "units__province__named_coasts",
            "units__dislodged_from__parent",
            "supply_centers__nation__flag",
            "supply_centers__province__parent",
            "supply_centers__province__named_coasts",
            "variant__provinces__parent",
            "variant__nations",
            "phase_states__member__nation__flag",
            "phase_states__orders__source",
            "phase_states__orders__target",
            "phase_states__orders__aux",
            "phase_states__orders__named_coast",
            "phase_states__orders__resolution",
        )

    def with_retrieve_data(self):
        return self.select_related("variant", "game").prefetch_related(
            "units__nation__flag",
            "units__province__parent",
            "units__province__named_coasts",
            "units__dislodged_from__parent",
            "units__dislodged_from__named_coasts",
            "supply_centers__nation__flag",
            "supply_centers__province__parent",
            "supply_centers__province__named_coasts",
            "variant__nations",
        )

    def filter_armable(self):
        return self.filter(
            Q(status=PhaseStatus.ACTIVE)
            & Q(game__sandbox=False)
            & Q(game__paused_at__isnull=True)
            & ~Q(game__status=GameStatus.COMPLETED)
            & ~Q(game__status=GameStatus.ABANDONED)
        )

    def filter_due_phases(self):
        deadline_passed = Q(scheduled_resolution__isnull=False) & Q(
            scheduled_resolution__lte=timezone.now()
        )
        humans_confirmed = ~Exists(
            PhaseState.objects.filter(phase=OuterRef("pk"))
            .awaiting_orders()
            .of_humans()
        )
        return (
            self.filter_armable().filter(deadline_passed | humans_confirmed)
            | self.filter_finalized()
        )

    def filter_finalized(self):
        return self.filter(
            status=PhaseStatus.FINALIZING, game__status=GameStatus.ACTIVE
        ).exclude(
            Exists(
                PhaseState.objects.filter(phase=OuterRef("pk"))
                .awaiting_orders()
                .of_bots()
            )
        )


class PhaseManager(models.Manager):
    def get_queryset(self):
        return PhaseQuerySet(self.model, using=self._db)

    def with_related_data(self):
        return self.get_queryset().with_related_data()

    def with_retrieve_data(self):
        return self.get_queryset().with_retrieve_data()

    def filter_armable(self):
        return self.get_queryset().filter_armable()

    def filter_due_phases(self):
        return self.get_queryset().filter_due_phases()

    def filter_finalized(self):
        return self.get_queryset().filter_finalized()

    def lock_if_active(self, phase_id):
        return (
            self.defer("options")
            .select_for_update()
            .filter(pk=phase_id, status=PhaseStatus.ACTIVE)
            .first()
        )

    @contextmanager
    def claim(self, phase_id, queryset):
        claimed = queryset.filter(pk=phase_id).update(
            status=PhaseStatus.PROCESSING, processing_started_at=timezone.now()
        )
        try:
            yield bool(claimed)
        except Exception:
            if claimed:
                self.release_from_processing(phase_id)
            raise

    def release_from_processing(self, phase_id):
        return self.filter(pk=phase_id, status=PhaseStatus.PROCESSING).update(
            status=PhaseStatus.ACTIVE, processing_started_at=None
        )

    def arm_resolution(self, phase, not_before=None):
        state = list(
            self.filter(pk=phase.pk)
            .annotate(
                armable=Exists(self.filter_armable().filter(pk=OuterRef("pk"))),
                finalized=Exists(self.filter_finalized().filter(pk=OuterRef("pk"))),
            )
            .values_list(
                "resolution_job_id", "scheduled_resolution", "armable", "finalized"
            )[:1]
        )
        if not state:
            return None
        current_job_id, scheduled_resolution, armable, finalized = state[0]

        should_arm, schedule_at = self._resolution_schedule(
            phase, scheduled_resolution, armable, finalized, not_before
        )

        if current_job_id is not None:
            armed = procrastinate_app.job_manager.list_jobs(id=current_job_id)
            if (
                should_arm
                and armed
                and armed[0].status == ResolutionJob.TODO
                and armed[0].scheduled_at == schedule_at
            ):
                return current_job_id
            procrastinate_app.job_manager.cancel_job_by_id(current_job_id)

        new_job_id = None
        if should_arm:
            new_job_id = procrastinate_app.configure_task(
                ResolutionJob.TASK_NAME,
                schedule_at=schedule_at,
                lock=ResolutionJob.lock_for_game(phase.game_id),
            ).defer(phase_id=phase.pk)

        if new_job_id != current_job_id:
            self.filter(pk=phase.pk).update(resolution_job_id=new_job_id)
            phase.resolution_job_id = new_job_id

        return new_job_id

    def _resolution_schedule(
        self, phase, scheduled_resolution, armable, finalized, not_before
    ):
        if finalized:
            return True, None

        if not armable:
            return False, None

        if self._is_resolvable(phase):
            return True, not_before

        if scheduled_resolution is None:
            return False, None

        if not_before is not None and not_before > scheduled_resolution:
            return True, not_before

        return True, scheduled_resolution

    def arm_warning(self, phase):
        state = list(
            self.filter(pk=phase.pk)
            .annotate(armable=Exists(self.filter_armable().filter(pk=OuterRef("pk"))))
            .values_list("warning_job_id", "scheduled_resolution", "armable")[:1]
        )
        if not state:
            return None
        current_job_id, scheduled_resolution, armable = state[0]

        schedule_at = None
        if armable and scheduled_resolution is not None:
            schedule_at = self._warning_at(phase, scheduled_resolution)

        if current_job_id is not None:
            armed = procrastinate_app.job_manager.list_jobs(id=current_job_id)
            if (
                schedule_at is not None
                and armed
                and armed[0].status in DeadlineWarningJob.LIVE_STATUSES
                and armed[0].scheduled_at == schedule_at
            ):
                return current_job_id
            procrastinate_app.job_manager.cancel_job_by_id(current_job_id)

        new_job_id = None
        if schedule_at is not None:
            new_job_id = procrastinate_app.configure_task(
                DeadlineWarningJob.TASK_NAME,
                schedule_at=schedule_at,
            ).defer(phase_id=phase.pk)

        if new_job_id != current_job_id:
            self.filter(pk=phase.pk).update(warning_job_id=new_job_id)
            phase.warning_job_id = new_job_id

        return new_job_id

    def _warning_at(self, phase, scheduled_resolution):
        duration_seconds = phase.game.get_effective_phase_duration_seconds(phase.type)
        return scheduled_resolution - deadline_warning_offset(duration_seconds)

    def _is_resolvable(self, phase):
        states = list(
            PhaseState.objects.filter(phase_id=phase.pk).values_list(
                "has_possible_orders", "orders_confirmed", "member__user__bot"
            )
        )
        if not states:
            return False
        return all(
            confirmed
            for has_possible_orders, confirmed, bot_id in states
            if has_possible_orders and bot_id is None
        )

    def backfill_resolution_jobs(self):
        armed = 0
        for phase in self.filter_armable().iterator():
            previous_job_id = phase.resolution_job_id
            if self.arm_resolution(phase) != previous_job_id:
                armed += 1
        return armed

    def resolve_if_due(self, phase_id):
        with self.claim(phase_id, self.filter_due_phases()) as claimed:
            if not claimed:
                return None
            phase = self.with_related_data().get(pk=phase_id)
            if self._apply_nmr_extensions(phase):
                return None
            if self._finalize(phase):
                return None
            return self._resolve_claimed(phase)

    def _finalize(self, phase):
        with transaction.atomic():
            if not phase.phase_states.awaiting_orders().of_bots().exists():
                return False
            self.filter(pk=phase.pk).update(
                status=PhaseStatus.FINALIZING, processing_started_at=None
            )
            phase.status = PhaseStatus.FINALIZING
            phase.processing_started_at = None
            emit("phase_finalizing", phase=phase)
        return True

    def _apply_nmr_extensions(self, phase):
        with transaction.atomic():
            if (
                self.defer("options").select_for_update().filter(pk=phase.pk).first()
                is None
            ):
                return None

            members_with_extensions = phase.members_that_require_nmr_extension
            if not members_with_extensions:
                return None

            new_resolution = phase.game.get_scheduled_resolution(phase.type)
            if not new_resolution:
                return None

            self.filter(pk=phase.pk).update(
                scheduled_resolution=new_resolution,
                status=PhaseStatus.ACTIVE,
                processing_started_at=None,
            )
            phase.scheduled_resolution = new_resolution
            phase.status = PhaseStatus.ACTIVE
            phase.processing_started_at = None

            for member in members_with_extensions:
                member.nmr_extensions_remaining -= 1
            Member.objects.bulk_update(
                members_with_extensions, ["nmr_extensions_remaining"]
            )

            self.arm_resolution(phase, not_before=new_resolution)
            self.arm_warning(phase)

            for member in members_with_extensions:
                if member.user_id is None:
                    continue
                emit("nmr_extension_used", phase=phase, actor=member.user)

            emit(
                "nmr_extension_applied",
                phase=phase,
                extended_user_ids=[
                    member.user_id for member in members_with_extensions
                ],
            )

        return members_with_extensions

    def send_deadline_warning(self, phase_id):
        now = timezone.now()
        with transaction.atomic():
            phase = (
                self.filter_armable()
                .filter(pk=phase_id, scheduled_resolution__gt=now)
                .select_for_update(of=("self",))
                .select_related("game")
                .prefetch_related(
                    "phase_states__member__user",
                    "phase_states__member__nation",
                    "phase_states__orders",
                    Prefetch("units", queryset=Unit.objects.select_related("nation")),
                    Prefetch(
                        "supply_centers",
                        queryset=SupplyCenter.objects.select_related("nation"),
                    ),
                )
                .first()
            )
            if (
                phase is None
                or self._warning_at(phase, phase.scheduled_resolution) > now
            ):
                return {"notifications_sent": 0}

            is_fixed_time = phase.game.deadline_mode == DeadlineMode.FIXED_TIME

            actionable_units = phase.actionable_units
            forced_nations = phase.nations_with_forced_orders

            is_adjustment = phase.type == PhaseType.ADJUSTMENT
            warned_states = []

            for ps in phase.phase_states.all():
                if not ps.has_possible_orders:
                    continue
                if ps.deadline_warning_sent_for == phase.scheduled_resolution:
                    continue
                if ps.member.nation_id in forced_nations:
                    continue

                total_units = actionable_units.get(ps.member.nation_id, 0)

                if total_units == 0:
                    continue

                deadline_extended = (
                    ps.deadline_warning_sent_for is not None
                    and ps.deadline_warning_sent_for < phase.scheduled_resolution
                )

                body = build_notification_body(
                    ps.orders_confirmed,
                    is_fixed_time,
                    len(ps.orders.all()),
                    total_units,
                    ps.member.nmr_extensions_remaining,
                    is_adjustment=is_adjustment,
                    deadline_extended=deadline_extended,
                )
                if body is None:
                    continue

                if ps.member.user_id is None:
                    continue

                emit(
                    "deadline_warning",
                    game=phase.game,
                    recipients=[ps.member.user_id],
                    body=body,
                )
                ps.deadline_warning_sent_for = phase.scheduled_resolution
                warned_states.append(ps)

            if warned_states:
                PhaseState.objects.bulk_update(
                    warned_states, ["deadline_warning_sent_for"]
                )

        return {"notifications_sent": len(warned_states)}

    def _set_orders_outcome(self, phase):
        base_qs = (
            phase.phase_states.filter(has_possible_orders=True)
            .exclude(member__nation_id__in=phase.nations_with_forced_orders)
            .exclude(member__removed_at__isnull=False)
            .exclude(member__replaced_by__isnull=False)
            .exclude(member__withdrawn_at__isnull=False)
            .annotate(order_count=Count("orders"))
        )

        received = Q(order_count__gt=0) | Q(
            orders_confirmed=True, member__civil_disorder_at__isnull=True
        )
        received_ids = list(base_qs.filter(received).values_list("id", flat=True))
        nmr_ids = list(base_qs.exclude(received).values_list("id", flat=True))

        if received_ids:
            PhaseState.objects.filter(id__in=received_ids).update(
                orders_outcome=PhaseState.OrdersOutcome.RECEIVED
            )
        if nmr_ids:
            PhaseState.objects.filter(id__in=nmr_ids).update(
                orders_outcome=PhaseState.OrdersOutcome.NMR
            )

    def _check_civil_disorder(self, phase):
        if phase.game.sandbox:
            return []
        if phase.type != PhaseType.MOVEMENT:
            return []

        current_nmr_members = []
        for phase_state in phase.phase_states.select_related("member").all():
            if phase_state.orders_outcome != PhaseState.OrdersOutcome.NMR:
                continue
            member = phase_state.member
            if not member.occupied or member.eliminated:
                continue
            current_nmr_members.append(member)

        if not current_nmr_members:
            return []

        prev_movement_states = PhaseState.objects.filter(
            member__in=current_nmr_members,
            phase__game=phase.game,
            phase__type=PhaseType.MOVEMENT,
            phase__status=PhaseStatus.COMPLETED,
            phase__ordinal__lt=phase.ordinal,
            has_possible_orders=True,
        ).order_by("member_id", "-phase__ordinal")

        latest_prev_by_member = {}
        for ps in prev_movement_states:
            if ps.member_id not in latest_prev_by_member:
                latest_prev_by_member[ps.member_id] = ps

        newly_cd_members = [
            m
            for m in current_nmr_members
            if m.id in latest_prev_by_member
            and latest_prev_by_member[m.id].orders_outcome
            == PhaseState.OrdersOutcome.NMR
        ]

        if not newly_cd_members:
            return []

        civil_disorder_at = timezone.now()
        for m in newly_cd_members:
            m.civil_disorder_at = civil_disorder_at
        Member.objects.bulk_update(newly_cd_members, ["civil_disorder_at"])

        if any(m.user_id == phase.game.admin_id for m in newly_cd_members):
            phase.game.reassign_admin()

        return newly_cd_members

    def _reconcile_civil_disorder_eliminations(
        self, newly_cd_members, adjudication_data
    ):
        if not newly_cd_members:
            return []

        surviving_nations = {u["nation"] for u in adjudication_data["units"]} | {
            sc["nation"] for sc in adjudication_data["supply_centers"]
        }

        eliminated = [
            m
            for m in newly_cd_members
            if m.nation is not None and m.nation.name not in surviving_nations
        ]
        surviving = [m for m in newly_cd_members if m not in eliminated]

        if eliminated:
            for m in eliminated:
                m.civil_disorder_at = None
            Member.objects.bulk_update(eliminated, ["civil_disorder_at"])

        return surviving

    def _playing_human_ids(self, phase):
        return set(phase.game.members.playing_humans().values_list("id", flat=True))

    def _record_commitment(self, phase, civil_disorder_members, playing_human_ids):
        if phase.game.sandbox or phase.game.private:
            return

        civil_disorder_member_ids = {m.id for m in civil_disorder_members}
        phase_states = phase.phase_states.filter(
            has_possible_orders=True,
            orders_outcome__isnull=False,
            member__user__bot__isnull=True,
        ).select_related("member")

        entries = []
        for phase_state in phase_states:
            member = phase_state.member
            entered_civil_disorder = member.id in civil_disorder_member_ids
            if member.civil_disorder and not entered_civil_disorder:
                continue
            if not playing_human_ids - {member.id}:
                if entered_civil_disorder:
                    entries.append(
                        CommitmentEntry(
                            member=member, kind=CommitmentEvent.AGAINST_BOTS_ONLY
                        )
                    )
                continue
            if phase_state.orders_outcome == PhaseState.OrdersOutcome.RECEIVED:
                entries.append(
                    CommitmentEntry(member=member, kind=CommitmentEvent.SUBMITTED)
                )
            else:
                entries.append(CommitmentEntry(member=member, kind=CommitmentEvent.NMR))
            if entered_civil_disorder:
                entries.append(
                    CommitmentEntry(member=member, kind=CommitmentEvent.CIVIL_DISORDER)
                )
        CommitmentEntry.objects.bulk_create(entries)

    def _notify_civil_disorder(self, phase, newly_cd_members):
        if not newly_cd_members:
            return

        cd_user_ids = [m.user_id for m in newly_cd_members if m.user_id is not None]

        nation_names = [m.nation.name for m in newly_cd_members if m.nation is not None]

        emit("entered_civil_disorder", game=phase.game, recipients=cd_user_ids)
        emit("civil_disorder", game=phase.game, nation_names=nation_names)

        self._remove_from_staging_games(cd_user_ids, phase.game)

    def _remove_from_staging_games(self, user_ids, active_game):
        if not user_ids:
            return

        staging_members = list(
            Member.objects.players()
            .filter(
                user_id__in=user_ids,
                game__status__in=[GameStatus.PENDING, GameStatus.MUSTERING],
            )
            .exclude(game__created_by_id=F("user_id"))
            .select_related("game")
        )

        if not staging_members:
            return

        game_ids = {m.game_id for m in staging_members}

        Member.objects.filter(id__in=[m.id for m in staging_members]).delete()

        for m in staging_members:
            if m.user_id is None:
                continue
            emit(
                "removed_from_staging",
                game=m.game,
                recipients=[m.user_id],
                active_game_name=active_game.name,
            )

        from game.models import Game

        for game in Game.objects.filter(
            id__in=game_ids, status__in=[GameStatus.PENDING, GameStatus.MUSTERING]
        ):
            game.return_to_pending()
            game.delete_if_empty_pending()

    def _check_eliminations(self, previous_phase, new_phase):
        units_by_nation = {}
        for unit in new_phase.units.all():
            units_by_nation[unit.nation_id] = units_by_nation.get(unit.nation_id, 0) + 1

        sc_by_nation = {}
        for sc in new_phase.supply_centers.all():
            sc_by_nation[sc.nation_id] = sc_by_nation.get(sc.nation_id, 0) + 1

        candidates = list(
            previous_phase.game.members.holding_seat()
            .filter(eliminated_at__isnull=True, nation__isnull=False)
            .select_related("user", "nation")
        )

        newly_eliminated = [
            m
            for m in candidates
            if units_by_nation.get(m.nation_id, 0) == 0
            and sc_by_nation.get(m.nation_id, 0) == 0
        ]

        if not newly_eliminated:
            return

        eliminated_at = timezone.now()
        for m in newly_eliminated:
            m.eliminated_at = eliminated_at
        Member.objects.bulk_update(newly_eliminated, ["eliminated_at"])

        game = previous_phase.game

        for member in newly_eliminated:
            if member.user_id is None:
                continue
            emit("elimination", game=game, recipients=[member.user_id])

    def resolve(self, phase):
        with self.claim(phase.pk, self.filter(status=PhaseStatus.ACTIVE)) as claimed:
            if not claimed:
                return phase
            phase.status = PhaseStatus.PROCESSING
            return self._resolve_claimed(phase)

    def _resolve_claimed(self, phase):
        with transaction.atomic():
            self._set_orders_outcome(phase)
            playing_human_ids = self._playing_human_ids(phase)
            newly_cd_members = self._check_civil_disorder(phase)

            if phase.game.should_abandon():
                self._notify_civil_disorder(phase, newly_cd_members)
                self._record_commitment(phase, newly_cd_members, playing_human_ids)
                phase.game.finish(GameStatus.ABANDONED)
                phase.refresh_from_db()
                return phase

            adjudication_data = resolve(phase)

            surviving_cd_members = self._reconcile_civil_disorder_eliminations(
                newly_cd_members, adjudication_data
            )
            new_phase = self.create_from_adjudication_data(phase, adjudication_data)
            self._check_eliminations(phase, new_phase)
            self._notify_civil_disorder(phase, surviving_cd_members)
            self._record_commitment(phase, surviving_cd_members, playing_human_ids)

            victory = Victory.objects.try_create_victory(
                new_phase, adjustment_year=adjudication_data.get("adjustment_year")
            )

            if victory:
                new_phase.game.finish(GameStatus.COMPLETED)
                new_phase.game.defer_rating()
                new_phase.game.emit_game_ended()
            elif new_phase.game.should_abandon():
                new_phase.game.finish(GameStatus.ABANDONED)

            new_phase.refresh_from_db()

            if new_phase.status == PhaseStatus.ACTIVE:
                emit("phase_started", phase=new_phase)

            return new_phase

    def _emit_phase_resolved(self, phase):
        resolved_early = (
            phase.game.deadline_mode == DeadlineMode.FIXED_TIME
            and phase.scheduled_resolution is not None
            and timezone.now() < phase.scheduled_resolution
        )
        event_type = "phase_resolved_early" if resolved_early else "phase_resolved"
        emit(event_type, phase=phase)

    def create_from_adjudication_data(self, previous_phase, adjudication_data):
        if previous_phase.game.status in (GameStatus.COMPLETED, GameStatus.ABANDONED):
            return previous_phase

        # Build lookup dictionaries once to avoid N+1 queries
        variant = previous_phase.variant
        province_lookup = {p.province_id: p for p in variant.provinces.all()}
        nation_lookup = {n.name: n for n in variant.nations.all()}

        # Process order resolutions
        existing_orders = list(previous_phase.all_orders)

        order_ids = [order.id for order in existing_orders]
        OrderResolution.objects.filter(order_id__in=order_ids).delete()

        unit_nation_by_province = {
            unit.province.province_id: unit.nation
            for unit in previous_phase.units.all()
        }
        phase_state_by_nation_name = {
            ps.member.nation.name: ps for ps in previous_phase.phase_states.all()
        }
        existing_order_provinces = {
            order.source.province_id for order in existing_orders
        }

        implicit_orders_to_create = []
        implicit_resolution_pairs = []
        for resolution_data in adjudication_data["resolutions"]:
            if (
                resolution_data["result"] != "OK"
                and resolution_data["province"] not in existing_order_provinces
            ):
                source_province = province_lookup.get(resolution_data["province"])
                nation = unit_nation_by_province.get(resolution_data["province"])
                if source_province and nation:
                    phase_state = phase_state_by_nation_name.get(nation.name)
                    if phase_state:
                        implicit_orders_to_create.append(
                            Order(
                                phase_state=phase_state,
                                source=source_province,
                                order_type=OrderType.HOLD,
                                is_implicit=True,
                            )
                        )
                        implicit_resolution_pairs.append(resolution_data)

        resolutions_to_create = []

        if implicit_orders_to_create:
            created_implicit_orders = Order.objects.bulk_create(
                implicit_orders_to_create
            )
            for implicit_order, resolution_data in zip(
                created_implicit_orders, implicit_resolution_pairs
            ):
                by_province = (
                    province_lookup.get(resolution_data["by"])
                    if resolution_data["by"]
                    else None
                )
                resolutions_to_create.append(
                    OrderResolution(
                        order=implicit_order,
                        status=resolution_data["result"],
                        by=by_province,
                    )
                )

        for order in existing_orders:
            resolution_data = next(
                (
                    r
                    for r in adjudication_data["resolutions"]
                    if r["province"] == order.source.province_id
                ),
                None,
            )
            if resolution_data:
                by_province = (
                    province_lookup.get(resolution_data["by"])
                    if resolution_data["by"]
                    else None
                )
                resolutions_to_create.append(
                    OrderResolution(
                        order=order,
                        status=resolution_data["result"],
                        by=by_province,
                    )
                )

        OrderResolution.objects.bulk_create(resolutions_to_create)

        # Calculate next phase details
        scheduled_resolution = previous_phase.game.get_scheduled_resolution(
            adjudication_data["type"],
            reference_time=previous_phase.scheduled_resolution,
        )
        if (
            scheduled_resolution is not None
            and previous_phase.game.deadline_mode == DeadlineMode.FIXED_TIME
        ):
            scheduled_resolution = compress_deadline(
                scheduled_resolution,
                previous_phase.game.get_phase_frequency(adjudication_data["type"]),
                timezone.now(),
            )
        new_ordinal = previous_phase.ordinal + 1

        # Create the new phase
        new_phase = self.create(
            game=previous_phase.game,
            variant=previous_phase.variant,
            ordinal=new_ordinal,
            season=adjudication_data["season"],
            year=adjudication_data["year"],
            type=adjudication_data["type"],
            options=adjudication_data["options"],
            contested_provinces=adjudication_data.get("contested_provinces", []),
            status=PhaseStatus.ACTIVE,
            scheduled_resolution=scheduled_resolution,
        )

        # Create supply centers
        supply_centers_to_create = []
        for supply_center in adjudication_data["supply_centers"]:
            province = province_lookup.get(supply_center["province"])
            nation = nation_lookup.get(supply_center["nation"])
            if province and nation:
                supply_centers_to_create.append(
                    SupplyCenter(
                        province=province,
                        nation=nation,
                        phase=new_phase,
                    )
                )

        # Bulk create all supply centers
        SupplyCenter.objects.bulk_create(supply_centers_to_create)

        # Create units
        units_to_create = []
        for unit in adjudication_data["units"]:
            is_dislodged = unit.get("dislodged", False)

            dislodger_origin = unit.get("dislodged_by", None)
            dislodged_from = None

            if is_dislodged and dislodger_origin:
                dislodged_from = province_lookup.get(dislodger_origin)

            province = province_lookup.get(unit["province"])
            nation = nation_lookup.get(unit["nation"])
            if province and nation:
                units_to_create.append(
                    Unit(
                        type=unit["type"],
                        nation=nation,
                        province=province,
                        phase=new_phase,
                        dislodged=is_dislodged,
                        dislodged_from=dislodged_from,
                    )
                )

        # Bulk create all units
        Unit.objects.bulk_create(units_to_create)

        # Create phase states
        nations_with_orders = new_phase.nations_with_possible_orders

        # Prefetch member nations to avoid N+1
        members = list(new_phase.game.members.players().select_related("nation"))

        phase_states_to_create = []
        for member in members:
            phase_states_to_create.append(
                new_phase.phase_states.model(
                    member=member,
                    phase=new_phase,
                    has_possible_orders=member.nation.name in nations_with_orders
                    and member.replaced_by_id is None,
                    orders_confirmed=member.vacant,
                )
            )

        # Bulk create all phase states
        new_phase.phase_states.model.objects.bulk_create(phase_states_to_create)

        self.arm_resolution(new_phase)

        # Mark previous phase as completed
        previous_phase.status = PhaseStatus.COMPLETED
        previous_phase.save()

        self._emit_phase_resolved(previous_phase)

        return new_phase


class Phase(BaseModel):

    objects = PhaseManager()

    game = models.ForeignKey(
        "game.Game",
        on_delete=models.CASCADE,
        related_name="phases",
        null=True,
        blank=True,
    )
    variant = models.ForeignKey(
        "variant.Variant",
        on_delete=models.CASCADE,
        related_name="phases",
        null=True,
        blank=True,
    )
    ordinal = models.PositiveIntegerField(editable=False)
    status = models.CharField(
        max_length=20, choices=PhaseStatus.STATUS_CHOICES, default=PhaseStatus.PENDING
    )
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    processing_started_at = models.DateTimeField(null=True, blank=True, editable=False)
    season = models.CharField(max_length=10)
    year = models.IntegerField()
    type = models.CharField(max_length=10)
    scheduled_resolution = models.DateTimeField(null=True, blank=True)
    resolution_job_id = models.BigIntegerField(null=True, blank=True, editable=False)
    warning_job_id = models.BigIntegerField(null=True, blank=True, editable=False)
    options = models.JSONField(default=dict)
    contested_provinces = models.JSONField(default=list)

    class Meta:
        ordering = ["ordinal", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["game", "ordinal"],
                condition=~Q(status=PhaseStatus.COMPLETED),
                name="unique_live_phase_ordinal_per_game",
            )
        ]
        indexes = [
            models.Index(fields=["game", "-ordinal", "-id"], name="phase_latest_idx"),
            models.Index(
                fields=["game", "-ordinal", "-id"],
                condition=Q(status=PhaseStatus.COMPLETED),
                name="phase_latest_completed_idx",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.game.name if self.game else '-'})"

    @property
    def name(self):
        return f"{self.season} {self.year}, {self.type}"

    @property
    def remaining_time(self):
        if self.scheduled_resolution and self.status == PhaseStatus.ACTIVE:
            delta = self.scheduled_resolution - timezone.now()
            return max(delta, timedelta(seconds=0))
        return None

    @property
    def remaining_time_seconds(self):
        if self.remaining_time:
            return self.remaining_time.total_seconds()
        return None

    @property
    def formatted_deadline(self):
        if not self.scheduled_resolution:
            return None
        return format_deadline(
            self.scheduled_resolution, self.game.fixed_deadline_timezone
        )

    @property
    def all_orders(self):
        return [
            order
            for phase_state in self.phase_states.all()
            for order in phase_state.orders.all()
        ]

    @cached_property
    def transformed_options(self):
        return transform_options(self.options or {})

    @property
    def actionable_units(self):
        unit_counts = {}
        dislodged_counts = {}
        for unit in self.units.all():
            unit_counts[unit.nation_id] = unit_counts.get(unit.nation_id, 0) + 1
            if unit.dislodged:
                dislodged_counts[unit.nation_id] = (
                    dislodged_counts.get(unit.nation_id, 0) + 1
                )

        if self.type == PhaseType.RETREAT:
            return dislodged_counts

        if self.type == PhaseType.ADJUSTMENT:
            sc_counts = {}
            nation_names = {
                unit.nation_id: unit.nation.name for unit in self.units.all()
            }
            for supply_center in self.supply_centers.all():
                sc_counts[supply_center.nation_id] = (
                    sc_counts.get(supply_center.nation_id, 0) + 1
                )
                nation_names[supply_center.nation_id] = supply_center.nation.name
            options = self.transformed_options
            return {
                nation_id: min(
                    abs(sc_counts.get(nation_id, 0) - unit_counts.get(nation_id, 0)),
                    len(options.get(nation_names[nation_id], {})),
                )
                for nation_id in set(sc_counts) | set(unit_counts)
            }

        return unit_counts

    @property
    def nations_with_forced_orders(self):
        if self.type != PhaseType.ADJUSTMENT:
            return set()

        unit_counts = {}
        for unit in self.units.all():
            unit_counts[unit.nation_id] = unit_counts.get(unit.nation_id, 0) + 1

        sc_counts = {}
        for supply_center in self.supply_centers.all():
            sc_counts[supply_center.nation_id] = (
                sc_counts.get(supply_center.nation_id, 0) + 1
            )

        return {
            nation_id
            for nation_id, unit_count in unit_counts.items()
            if unit_count > 0 and sc_counts.get(nation_id, 0) == 0
        }

    @property
    def members_that_require_nmr_extension(self):
        phase_states = (
            self.phase_states.of_humans()
            .filter(
                has_possible_orders=True,
                orders_confirmed=False,
                member__nmr_extensions_remaining__gt=0,
            )
            .exclude(member__in=Member.objects.vacant())
            .annotate(order_count=Count("orders"))
            .filter(order_count=0)
            .select_related("member")
        )
        actionable_units = self.actionable_units
        forced_nations = self.nations_with_forced_orders
        return [
            phase_state.member
            for phase_state in phase_states
            if actionable_units.get(phase_state.member.nation_id, 0) > 0
            and phase_state.member.nation_id not in forced_nations
        ]

    @property
    def nations_with_possible_orders(self):
        nations = set()
        for nation, options in (self.transformed_options or {}).items():
            if any(province_data for province_data in options.values()):
                nations.add(nation)
        return nations

    @property
    def phase_states_with_possible_orders(self):
        nations = self.nations_with_possible_orders
        return [
            phase_state
            for phase_state in self.phase_states.all()
            if phase_state.member.nation.name in nations
        ]

    @property
    def previous_phase_id(self):
        if not self.game:
            return None
        return (
            Phase.objects.filter(game=self.game, ordinal__lt=self.ordinal)
            .order_by("-ordinal")
            .values_list("id", flat=True)
            .first()
        )

    @property
    def next_phase_id(self):
        if not self.game:
            return None
        return (
            Phase.objects.filter(game=self.game, ordinal__gt=self.ordinal)
            .order_by("ordinal")
            .values_list("id", flat=True)
            .first()
        )

    def revert_to_this_phase(self):
        if self.game.status == GameStatus.COMPLETED:
            raise ValueError("Cannot revert phases in an ended game")

        self.game.phases.filter(ordinal__gt=self.ordinal).delete()

        orders = Order.objects.filter(phase_state__phase=self)
        orders.filter(is_implicit=True).delete()
        OrderResolution.objects.filter(order__in=orders).delete()

        self.status = PhaseStatus.ACTIVE
        self.options = start(self)["options"]
        self.scheduled_resolution = self.game.get_scheduled_resolution(self.type)
        self.save()

        self.phase_states.update(orders_confirmed=False)

        Phase.objects.arm_resolution(self)

        emit("phase_started", phase=self)


class PhaseStateQuerySet(models.QuerySet):
    def awaiting_orders(self):
        return self.filter(has_possible_orders=True, orders_confirmed=False)

    def of_bots(self):
        return self.filter(member__user__bot__isnull=False)

    def of_humans(self):
        return self.filter(member__user__bot__isnull=True)

    def with_member_data(self):
        return self.select_related(
            "member__nation",
            "member__game",
            "member__user__profile__uploaded_picture",
            "member__user__bot",
            "member__rating_result",
        ).prefetch_related("member__nation_preferences__nation")


class PhaseStateManager(models.Manager.from_queryset(PhaseStateQuerySet)):
    def hydrate_orderable_provinces(self, phase_states):
        orderable_ids = {
            phase_state.id: phase_state.phase.transformed_options.get(
                phase_state.member.nation.name, {}
            ).keys()
            for phase_state in phase_states
        }
        provinces = (
            Province.objects.filter(
                variant_id__in={
                    phase_state.phase.variant_id for phase_state in phase_states
                },
                province_id__in=set().union(*orderable_ids.values()),
            )
            .select_related("parent")
            .prefetch_related("named_coasts")
        )
        provinces_by_variant = {}
        for province in provinces:
            provinces_by_variant.setdefault(province.variant_id, []).append(province)

        adjustment_phase_states = [
            phase_state
            for phase_state in phase_states
            if phase_state.phase.type == PhaseType.ADJUSTMENT
        ]
        adjustment_phase_ids = {
            phase_state.phase_id for phase_state in adjustment_phase_states
        }
        supply_center_counts = self._counts_by_phase_and_nation(
            SupplyCenter.objects.filter(phase_id__in=adjustment_phase_ids)
        )
        unit_counts = self._counts_by_phase_and_nation(
            Unit.objects.filter(phase_id__in=adjustment_phase_ids)
        )
        ordered_province_ids = {}
        for phase_state_id, province_id in Order.objects.filter(
            phase_state__in=adjustment_phase_states
        ).values_list("phase_state_id", "source__province_id"):
            ordered_province_ids.setdefault(phase_state_id, []).append(province_id)

        for phase_state in phase_states:
            orderable = orderable_ids[phase_state.id]
            phase_state.max_orders = None
            if phase_state.phase_id in adjustment_phase_ids:
                key = (phase_state.phase_id, phase_state.member.nation_id)
                phase_state.max_orders = abs(
                    supply_center_counts.get(key, 0) - unit_counts.get(key, 0)
                )
                ordered = ordered_province_ids.get(phase_state.id, [])
                if len(ordered) >= phase_state.max_orders:
                    orderable = orderable & set(ordered)
            phase_state.orderable_provinces = [
                province
                for province in provinces_by_variant.get(
                    phase_state.phase.variant_id, []
                )
                if province.province_id in orderable
            ]

    def _counts_by_phase_and_nation(self, queryset):
        return {
            (phase_id, nation_id): count
            for phase_id, nation_id, count in queryset.order_by()
            .values_list("phase_id", "nation_id")
            .annotate(count=Count("id"))
        }


class PhaseState(BaseModel):
    objects = PhaseStateManager()

    class OrdersOutcome(models.TextChoices):
        RECEIVED = "received"
        NMR = "nmr"

    member = models.ForeignKey(
        "member.Member", on_delete=models.CASCADE, related_name="phase_states"
    )
    phase = models.ForeignKey(
        Phase, on_delete=models.CASCADE, related_name="phase_states"
    )
    orders_confirmed = models.BooleanField(default=False)
    eliminated = models.BooleanField(default=False)
    has_possible_orders = models.BooleanField(default=False)
    deadline_warning_sent_for = models.DateTimeField(null=True, blank=True)
    orders_outcome = models.CharField(
        max_length=8, choices=OrdersOutcome, null=True, blank=True, default=None
    )

    def __str__(self):
        username = self.member.user.username if self.member.user else "Deleted User"
        return f"{username} - {self.phase.name}"

    def replace_orders(self, selections):
        self.orders.all().delete()
        province_lookup = {
            province.province_id: province
            for province in self.phase.variant.provinces.all()
        }
        for selected in selections:
            Order.objects.create_from_selected(
                self.member.user, self.phase, selected, province_lookup=province_lookup
            ).save()

    def confirm_orders(self):
        self.orders_confirmed = True
        self.save(update_fields=["orders_confirmed", "updated_at"])

    def max_allowed_adjustment_orders(self):
        if self.phase.type != PhaseType.ADJUSTMENT:
            return float("inf")

        nation = self.member.nation
        supply_centers_count = self.phase.supply_centers.filter(nation=nation).count()
        units_count = self.phase.units.filter(nation=nation).count()
        return abs(supply_centers_count - units_count)
