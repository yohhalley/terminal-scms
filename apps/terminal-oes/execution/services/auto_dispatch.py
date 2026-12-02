"""POL-13 / D-101: OES auto-dispatch behind the "Run scenario" button.

Auto mode is a per-Site switch (``SiteProjection.auto_dispatch_enabled``, off
by default). While it is on, ``auto_dispatch_sweep`` dispatches every step that
can run right now, always through ``dispatch_next_operation``, so auto mode
keeps every manual-dispatch rule (``Design/POL-13-sim-check.md`` §5):

1. A CHE gets a new DCMD only after its last leg ended with a terminal result
   (``completed`` / ``failed`` / ``cancelled``): the ``_choose`` eligibility
   gate (available, not working, not dispatched, fresh, no pending hand-off)
   is the only gate, and auto mode never frees a CHE itself.
2. Every DCMD gets a fresh ``Command/Id`` (a new ``EquipmentCommand`` row).
3. Every transfer gets a fresh ``HandoffId`` (a new ``Handoff`` row).
4. A chained H2 that found RTG01 busy (``no_equipment``) is retried by the
   sweep that RTG01's terminal ``completed`` triggers, so the second truck never
   waits at the truck lane forever.
5. ``Command/ExpiresAtMs`` is stamped when the DCMD is built and queued, in the
   same transaction (no DCMD is built early and sent later).

Sweeps are triggered after commit (``schedule_auto_dispatch``) by: auto mode
switched on, a released order ingested from MiniTOS, an H1 hand-off that
transferred (the order is ready for H2, Q18), any terminal command result (the
CHE is free again), a hand-off time-out (both CHEs freed by the cancels), the
session becoming RUNNING (NBIRTH), and a CHE that becomes ready without a job
result (first valid data, back from stale / fault / maintenance, F2). Never by
``handoff_completed`` on its own (the giver QC/RTG is still busy until
``completed``) or by DDATA ``State/IsAvailable`` of a CHE that has a live leg.
A premature rejection ("equipment not ready") starts no sweep either.

The switch lives on the Site rather than on ``SimulationSession``: the Site
row matches the pages' ``?site_id=``, survives a simulator stop/start (a new
session row each time), is never written by Site sync, and is wiped by
``scenario_reset``, so a reset turns auto mode off again. It is never part of
``SIMULATOR_SIM_SETTING_NAMES``: the simulator has no use for it, and the
runner refuses unknown keys.
"""

import logging
from dataclasses import dataclass, field

from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from execution.models import (
    DispatchAssignment, ExecutionOrder, SimulationSession, SiteProjection,
)
from execution.services import dispatch as dispatch_service

logger = logging.getLogger(__name__)

AUTO_DISPATCH_DISABLED = "auto_dispatch_disabled"
DISPATCHABLE_ORDER_STATES = (ExecutionOrder.RELEASED, ExecutionOrder.IN_PROGRESS)
# Same order as ``scenario_step dispatch-next`` (``next_dispatchable_order``).
SWEEP_ORDERING = ("priority", "tos_order_id", "pk")


@dataclass
class SweepResult:
    site_id: int
    enabled: bool
    dispatched_order_ids: list = field(default_factory=list)
    # OES order pk -> refusal code (``no_equipment``, ``waiting_for_handoff``...)
    skipped: dict = field(default_factory=dict)
    # Why nothing was tried: ``auto_dispatch_disabled`` or ``no_simulation``.
    reason: str | None = None

    @property
    def dispatched_count(self):
        return len(self.dispatched_order_ids)


def _site_id(site_or_session):
    if isinstance(site_or_session, SiteProjection):
        return site_or_session.pk
    if isinstance(site_or_session, SimulationSession):
        return site_or_session.site_id
    return int(site_or_session)


def equipment_is_ready(equipment, *, now=None):
    """The ``_eligible_equipment`` gate, read on one CHE row (no query)."""
    now = now or timezone.now()
    stale_seconds = int(getattr(settings, "EQUIPMENT_STALE_SECONDS", 60))
    return bool(
        equipment.powered_on and equipment.is_available and not equipment.working
        and not equipment.is_dispatched and not equipment.is_in_maintenance
        and equipment.device_connected and equipment.data_valid
        and equipment.last_seen_at is not None
        and equipment.last_seen_at >= now - timedelta(seconds=stale_seconds)
    )


def schedule_if_equipment_became_ready(equipment, was_ready):
    """POL-13 / F2: a CHE that was unavailable, stale, faulted, in maintenance or
    never seen is ready now (first valid data, or back in service).

    Not a CHE that merely finished a job: while OES still has a live leg on it,
    only its terminal result frees it (``SC`` rule 1; never ``IsAvailable``
    alone). ``was_ready`` is ``equipment_is_ready`` before the telemetry applied.
    """
    if was_ready or not equipment_is_ready(equipment):
        return
    if DispatchAssignment.objects.filter(
        equipment=equipment, operation__status__in=dispatch_service.ACTIVE_OPERATION_STATES,
    ).exists():
        return
    schedule_auto_dispatch(equipment.site_id)


def running_session_exists(site_id):
    return SimulationSession.objects.filter(
        site_id=site_id,
        desired_state=SimulationSession.RUNNING_DESIRED,
        actual_state=SimulationSession.RUNNING,
        node_connected=True,
    ).exists()


def sweep_order_ids(site_id):
    """Released and in-progress orders of the Site, in dispatch priority order."""
    return list(
        ExecutionOrder.objects.filter(site_id=site_id, status__in=DISPATCHABLE_ORDER_STATES)
        .order_by(*SWEEP_ORDERING)
        .values_list("pk", flat=True)
    )


def auto_dispatch_sweep(site_or_session):
    """Dispatch every step of the Site's orders that can run right now.

    Idempotent and bounded: one pass over the released / in-progress orders in
    priority order, at most one ``dispatch_next_operation`` call per order, so
    it never busy-loops. A refusal (``no_equipment`` because a CHE is busy,
    ``waiting_for_handoff`` for Q18, an in-flight step...) skips only that
    order: ``dispatch_next_operation`` is atomic, so a refused step leaves no
    hand-off, assignment or command behind, and a blocked H2 never starves an
    H1 that can run (or the other way round). Does nothing while auto mode is
    off or no session is running and connected.
    """
    site_id = _site_id(site_or_session)
    enabled = SiteProjection.objects.filter(pk=site_id, auto_dispatch_enabled=True).exists()
    result = SweepResult(site_id=site_id, enabled=enabled)
    if not enabled:
        result.reason = AUTO_DISPATCH_DISABLED
        return result
    if not running_session_exists(site_id):
        result.reason = dispatch_service.DISPATCH_NO_SIMULATION
        return result
    for order_id in sweep_order_ids(site_id):
        try:
            dispatch_service.dispatch_next_operation(order_id)
        except ValidationError as exc:
            result.skipped[order_id] = getattr(exc, "code", None) or "dispatch_refused"
            continue
        result.dispatched_order_ids.append(order_id)
    if result.dispatched_order_ids:
        logger.info(
            "Auto-dispatch site %s: dispatched orders %s; skipped %s.",
            site_id, result.dispatched_order_ids, result.skipped,
        )
    return result


def run_scheduled_sweep(site_id):
    """``on_commit`` body: a failing sweep is logged, never raised into the
    committer (the MQTT consumer or an API request that already committed)."""
    try:
        return auto_dispatch_sweep(site_id)
    except Exception:  # noqa: BLE001 - logged; the trigger already committed.
        logger.exception("Auto-dispatch sweep for site %s failed.", site_id)
        return None


def schedule_auto_dispatch(site_id):
    """Run a sweep for ``site_id`` after the current transaction commits.

    Registered unconditionally (no extra query inside the caller's
    transaction); the sweep itself returns at once while auto mode is off.
    Nothing runs if the transaction rolls back.
    """
    if site_id is None:
        return
    transaction.on_commit(lambda: run_scheduled_sweep(site_id))
