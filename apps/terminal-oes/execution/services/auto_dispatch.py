"""POL-13 / D-101 / D-138: OES auto-dispatch behind the "Run scenario" button.

Auto mode is a per-Site switch (``SiteProjection.auto_dispatch_enabled``, off
by default). While it is on, ``auto_dispatch_sweep`` dispatches every step that
can run right now, always through ``dispatch_next_operation``, so auto mode
keeps every manual-dispatch rule (``Design/POL-13-sim-check.md`` §5).

D-138 Track 1 scaling & burst-coalescing:
- When ``run_mqtt_consumer`` is active, it registers a
  ``CoalescingAutoDispatchWorker`` via ``use_coalescing_dispatcher``. Burst
  order releases and CHE events only enqueue ``site_id`` into a dirty set on
  the worker thread, collapsing N burst messages into 1-2 background sweeps and
  keeping paho's single-threaded network/keepalive loop unblocked.
- Inside ``auto_dispatch_sweep``, a small fixed set of bulk read-only queries
  pre-classifies undispatchable orders (visit not InOperation, next leg waiting
  on hand-off or already active, or required CHE type pool exhausted) in memory
  so only dispatchable orders enter ``dispatch_next_operation``'s transaction.
"""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
import logging
import threading
import time

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connections, transaction
from django.utils import timezone

from execution.models import (
    CarrierVisitProjection,
    DispatchAssignment,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    SimulationSession,
    SiteProjection,
)
from execution.services import dispatch as dispatch_service
from execution.services import dispatch_window

logger = logging.getLogger(__name__)

AUTO_DISPATCH_DISABLED = "auto_dispatch_disabled"
# D-138 Track 2: auto-dispatch held a released order outside the dispatch window.
DISPATCH_OUTSIDE_WINDOW = dispatch_window.DISPATCH_OUTSIDE_WINDOW
DISPATCHABLE_ORDER_STATES = (ExecutionOrder.RELEASED, ExecutionOrder.IN_PROGRESS)
# Same order as ``scenario_step dispatch-next`` (``next_dispatchable_order``).
SWEEP_ORDERING = ("priority", "tos_order_id", "pk")

# Optional process-wide coalescing dispatcher registered by ``run_mqtt_consumer``.
# None means ``schedule_auto_dispatch`` runs ``run_scheduled_sweep`` inline on
# commit (preserving deterministic synchronous behavior for unit tests and views).
_dispatcher_lock = threading.Lock()
_active_dispatcher = None
_active_worker = None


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
    never seen is ready now (first valid data, or back in service)."""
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


def _visit_refusal_code(order, visit_statuses):
    if order.status != ExecutionOrder.RELEASED or not visit_statuses:
        return None
    visit_ids = (order.source_payload or {}).get("carrier_visit_ids") or []
    try:
        visit_ids = [int(vid) for vid in visit_ids]
    except (TypeError, ValueError):
        return None
    for vid in visit_ids:
        status = visit_statuses.get(vid)
        if status is not None and status != CarrierVisitProjection.IN_OPERATION:
            return dispatch_service.DISPATCH_VISIT_NOT_IN_OPERATION
    return None


def _plan_step_in_memory(operations, incoming_statuses, outgoing_ops):
    """Mirror ``dispatch._plan_dispatch`` on pre-fetched rows (zero queries).

    Returns ``(first_op, receiver_op, chained, refusal_code)``.
    """
    for index, operation in enumerate(operations):
        status = operation["status"]
        if status in dispatch_service.DONE_OPERATION_STATES:
            continue
        if status in dispatch_service.ACTIVE_OPERATION_STATES:
            continue
        if status != ExecutionOperation.PLANNED:
            return None, None, False, dispatch_service.DISPATCH_OPERATION_NOT_PLANNABLE
        previous = operations[index - 1] if index else None
        following = operations[index + 1] if index + 1 < len(operations) else None
        if previous is None or previous["status"] == ExecutionOperation.COMPLETE:
            if any(
                earlier["status"] not in dispatch_service.DONE_OPERATION_STATES
                for earlier in operations[:index]
            ):
                return None, None, False, dispatch_service.DISPATCH_EARLIER_INCOMPLETE
            if following is not None and operation["destination_inventory_position_id"] is None:
                if following["status"] != ExecutionOperation.PLANNED:
                    return None, None, False, dispatch_service.DISPATCH_OPERATION_NOT_PLANNABLE
                return operation, following, False, None
            return operation, None, False, None
        if (
            previous["status"] in dispatch_service.ACTIVE_OPERATION_STATES
            and previous["destination_inventory_position_id"] is None
        ):
            inc_status = incoming_statuses.get(previous["pk"])
            if inc_status is not None and inc_status != Handoff.TRANSFERRED:
                return None, None, False, dispatch_service.DISPATCH_WAITING_FOR_HANDOFF
            if previous["pk"] in outgoing_ops:
                return None, None, False, dispatch_service.DISPATCH_ALREADY_DISPATCHED
            return previous, operation, True, None
        return None, None, False, dispatch_service.DISPATCH_EARLIER_INCOMPLETE
    return None, None, False, dispatch_service.DISPATCH_NOTHING_TO_DISPATCH


def _has_equipment_for_step(first_op, receiver_op, chained, available_by_type, all_available):
    if chained:
        req = receiver_op["required_equipment_type_id"]
        pool = available_by_type.get(req, set()) if req else all_available
        return bool(pool)
    req1 = first_op["required_equipment_type_id"]
    pool1 = available_by_type.get(req1, set()) if req1 else all_available
    if not pool1:
        return False
    if receiver_op is None:
        return True
    req2 = receiver_op["required_equipment_type_id"]
    pool2 = available_by_type.get(req2, set()) if req2 else all_available
    if not pool2:
        return False
    if req1 == req2:
        return len(pool1) >= 2
    return len(pool1 | pool2) >= 2


def auto_dispatch_sweep(site_or_session):
    """Dispatch every step of the Site's orders that can run right now.

    Idempotent and bounded: one pass over the released / in-progress orders in
    priority order, at most one ``dispatch_next_operation`` call per dispatchable
    order, so it never busy-loops. Undispatchable orders (closed/pre-planned
    visit, waiting on hand-off, no idle CHE of the required type) are skipped
    in memory from a small fixed number of bulk read-only queries so 100+
    queued orders do not thrash session/order row locks.
    """
    site_id = _site_id(site_or_session)
    enabled = SiteProjection.objects.filter(pk=site_id, auto_dispatch_enabled=True).exists()
    result = SweepResult(site_id=site_id, enabled=enabled)
    if not enabled:
        result.reason = AUTO_DISPATCH_DISABLED
        return result
    session = (
        SimulationSession.objects.filter(
            site_id=site_id,
            desired_state=SimulationSession.RUNNING_DESIRED,
            actual_state=SimulationSession.RUNNING,
            node_connected=True,
        )
        .only("pk", "last_sim_time_ms", "time_scale")
        .first()
    )
    session_id = session.pk if session is not None else None
    if session_id is None:
        result.reason = dispatch_service.DISPATCH_NO_SIMULATION
        return result

    orders = list(
        ExecutionOrder.objects.filter(site_id=site_id, status__in=DISPATCHABLE_ORDER_STATES)
        .order_by(*SWEEP_ORDERING)
        .only("pk", "status", "source_payload", "site_id")
    )
    if not orders:
        return result

    order_ids = [order.pk for order in orders]
    visit_statuses = dict(
        CarrierVisitProjection.objects.filter(site_id=site_id).values_list(
            "source_visit_id", "status",
        )
    )

    ops_by_order = defaultdict(list)
    for op in (
        ExecutionOperation.objects.filter(order_id__in=order_ids)
        .order_by("order_id", "sequence")
        .values(
            "pk",
            "order_id",
            "sequence",
            "status",
            "destination_inventory_position_id",
            "required_equipment_type_id",
        )
    ):
        ops_by_order[op["order_id"]].append(op)

    incoming_statuses = {}
    outgoing_ops = set()
    for giver_op_id, receiver_op_id, h_status in Handoff.objects.filter(
        order_id__in=order_ids,
    ).order_by("pk").values_list("giver_operation_id", "receiver_operation_id", "status"):
        outgoing_ops.add(giver_op_id)
        incoming_statuses.setdefault(receiver_op_id, h_status)

    stale_seconds = int(getattr(settings, "EQUIPMENT_STALE_SECONDS", 60))
    cutoff = timezone.now() - timedelta(seconds=stale_seconds)
    busy_handoff_che_ids = set()
    for g_id, r_id in Handoff.objects.filter(
        status=Handoff.PENDING, simulation_session_id=session_id,
    ).values_list("giver_equipment_id", "receiver_equipment_id"):
        busy_handoff_che_ids.add(g_id)
        busy_handoff_che_ids.add(r_id)

    available_by_type = defaultdict(set)
    all_available = set()
    for che_pk, type_id in EquipmentState.objects.filter(
        site_id=site_id,
        simulation_session_id=session_id,
        powered_on=True,
        is_available=True,
        working=False,
        is_dispatched=False,
        is_in_maintenance=False,
        device_connected=True,
        data_valid=True,
        last_seen_at__gte=cutoff,
    ).values_list("pk", "equipment_type_id"):
        if che_pk in busy_handoff_che_ids:
            continue
        all_available.add(che_pk)
        if type_id is not None:
            available_by_type[type_id].add(che_pk)

    sweep_context = dispatch_service.SweepContext(session_id=session_id, site_id=site_id)
    # D-138 Track 2: optional dispatch window (off by default, no extra query).
    window_plan = dispatch_window.build_plan(
        site_id, session=session, orders=orders, ops_by_order=ops_by_order,
    )

    for order in orders:
        visit_refusal = _visit_refusal_code(order, visit_statuses)
        if visit_refusal is not None:
            result.skipped[order.pk] = visit_refusal
            continue
        if (
            window_plan is not None
            and order.status == ExecutionOrder.RELEASED
            and order.pk in window_plan.outside_order_ids
        ):
            result.skipped[order.pk] = DISPATCH_OUTSIDE_WINDOW
            continue
        first_op, receiver_op, chained, plan_refusal = _plan_step_in_memory(
            ops_by_order.get(order.pk, ()), incoming_statuses, outgoing_ops,
        )
        if plan_refusal is not None:
            result.skipped[order.pk] = plan_refusal
            continue
        if not _has_equipment_for_step(
            first_op, receiver_op, chained, available_by_type, all_available,
        ):
            result.skipped[order.pk] = dispatch_service.DISPATCH_NO_EQUIPMENT
            continue

        sweep_context.last_assigned_equipment_ids = []
        try:
            dispatch_service.dispatch_next_operation(order.pk, _sweep_context=sweep_context)
        except ValidationError as exc:
            result.skipped[order.pk] = getattr(exc, "code", None) or "dispatch_refused"
            continue
        result.dispatched_order_ids.append(order.pk)
        for che_pk in sweep_context.last_assigned_equipment_ids:
            all_available.discard(che_pk)
            for pool in available_by_type.values():
                pool.discard(che_pk)

    if window_plan is not None:
        _schedule_window_retry(site_id, window_plan.next_retry_wall_seconds())

    if result.dispatched_order_ids:
        logger.info(
            "Auto-dispatch site %s: dispatched orders %s; skipped %s.",
            site_id, result.dispatched_order_ids, result.skipped,
        )
    return result


def dispatch_window_plan(site_id):
    # D-138 Track 2: current window plan of a site (None when the window is off).
    return dispatch_window.build_plan(_site_id(site_or_session=site_id))


def next_window_retry_delay(site_id):
    # D-138 Track 2: wall seconds until a held order enters the window, or None.
    return dispatch_window.next_retry_delay(_site_id(site_or_session=site_id))


def window_retry_delays():
    # Sites whose dispatch window holds orders, with the wall delay to retry.
    if not dispatch_window.enabled():
        return {}
    delays = {}
    for site_id in SiteProjection.objects.filter(auto_dispatch_enabled=True).values_list(
        "pk", flat=True,
    ):
        try:
            delay = dispatch_window.next_retry_delay(site_id)
        except Exception:  # noqa: BLE001 - a retry check must never kill the worker.
            logger.exception("Dispatch-window retry check for site %s failed.", site_id)
            continue
        if delay is not None:
            delays[site_id] = delay
    return delays


def _schedule_window_retry(site_id, delay):
    # Ask the consumer's coalescing worker (if any) to sweep again later.

    with _dispatcher_lock:
        worker = _active_worker
    if worker is not None:
        worker.schedule_window_retry(site_id, delay)


def run_scheduled_sweep(site_id):
    """``on_commit`` body: a failing sweep is logged, never raised into the
    committer (the MQTT consumer or an API request that already committed)."""
    try:
        return auto_dispatch_sweep(site_id)
    except Exception:  # noqa: BLE001 - logged; the trigger already committed.
        logger.exception("Auto-dispatch sweep for site %s failed.", site_id)
        return None


class CoalescingAutoDispatchWorker:
    """D-138: background worker that coalesces burst auto-dispatch triggers.

    Multiple ``enqueue(site_id)`` calls within the debounce window collapse
    into a single ``sweep_fn(site_id)`` execution off the MQTT consumer thread.
    An enqueue that arrives while a sweep is already running marks ``site_id``
    pending again so one follow-up sweep runs immediately after (no lost wakes).
    """

    def __init__(
        self,
        *,
        sweep_fn=None,
        debounce_seconds=None,
        max_delay_seconds=None,
    ):
        self._sweep_fn = sweep_fn or run_scheduled_sweep
        self.debounce_seconds = float(
            getattr(settings, "AUTO_DISPATCH_COALESCE_DELAY_SECONDS", 0.05)
            if debounce_seconds is None else debounce_seconds
        )
        self.max_delay_seconds = float(
            getattr(settings, "AUTO_DISPATCH_COALESCE_MAX_DELAY_SECONDS", 0.25)
            if max_delay_seconds is None else max_delay_seconds
        )
        self._cond = threading.Condition()
        self._pending = set()
        self._in_flight = set()
        self._first_enqueued_at = None
        self._last_enqueued_at = None
        self._stopping = False
        self._thread = None
        self.enqueue_count = 0
        self.sweep_count = 0
        # D-138 Track 2: site_id -> monotonic time of a due window retry sweep.
        self._window_retries = {}
        self._window_retry_source = None
        # Bumped whenever the retry source changes, so a refresh that read the
        # old source outside the lock can drop its (stale) result.
        self._window_retry_generation = 0
        self._refresh_retries_pending = False
        self.window_retry_count = 0

    def set_window_retry_source(self, source):
        # Test hook: callable returning {site_id: delay_seconds} to retry.
        with self._cond:
            self._window_retry_source = source
            self._window_retry_generation += 1

    def schedule_window_retry(self, site_id, delay):
        # Run a sweep for site_id after delay wall seconds (None cancels).
        sid = int(site_id)
        with self._cond:
            if delay is None or self._stopping:
                self._window_retries.pop(sid, None)
                return
            due = time.monotonic() + max(0.0, float(delay))
            current = self._window_retries.get(sid)
            if current is None or due < current:
                self._window_retries[sid] = due
            self._cond.notify_all()

    def _poll_window_retry_source(self):
        """Ask the retry source for delays, never while holding the condition.

        The source (window_retry_delays) runs DB queries; running it under
        the worker condition could block enqueue() on the MQTT thread
        (QA PR #184 m2). Returns (generation, delays); delays is None when
        there is no source or it failed. Background-thread DB access is
        wrapped in close_old_connections as Django requires. Must be called
        without holding self._cond.
        """
        with self._cond:
            source = self._window_retry_source
            generation = self._window_retry_generation
            if source is None or self._stopping:
                return generation, None
        try:
            close_old_connections()
            return generation, (source() or {})
        except Exception:  # noqa: BLE001 - a retry check must never kill the worker.
            logger.exception("Dispatch-window retry source failed.")
            return generation, None
        finally:
            close_old_connections()

    def _apply_window_retries_locked(self, generation, delays):
        """Merge polled delays into self._window_retries (condition held).

        Drops the result if the worker stopped or the source changed while the
        lock was released, and keeps any earlier retry a sweep scheduled
        meanwhile (setdefault).
        """
        if delays is None or self._stopping:
            return
        if generation != self._window_retry_generation:
            return
        now = time.monotonic()
        for sid, delay in delays.items():
            try:
                self._window_retries.setdefault(int(sid), now + max(0.0, float(delay)))
            except (TypeError, ValueError):
                logger.warning("Ignoring invalid dispatch-window retry %r: %r.", sid, delay)

    def _refresh_window_retries(self):
        """Poll the retry source outside the condition, then merge under it."""
        generation, delays = self._poll_window_retry_source()
        with self._cond:
            self._apply_window_retries_locked(generation, delays)

    def start(self):
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopping = False
            self._thread = threading.Thread(
                target=self._run, name="oes-auto-dispatch-worker", daemon=True,
            )
            self._thread.start()

    def enqueue(self, site_id):
        if site_id is None:
            return
        sid = int(site_id)
        now = time.monotonic()
        with self._cond:
            if self._stopping:
                return
            if not self._pending:
                self._first_enqueued_at = now
            self._pending.add(sid)
            self._last_enqueued_at = now
            self.enqueue_count += 1
            self._cond.notify_all()

    def drain(self, timeout=5.0):
        """Block until all enqueued and in-flight sweeps have completed."""
        deadline = time.monotonic() + float(timeout)
        with self._cond:
            while self._pending or self._in_flight:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=remaining)
            return True

    def stop(self, timeout=5.0):
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        with self._cond:
            self._thread = None

    def _run(self):
        try:
            self._run_loop()
        finally:
            connections.close_all()

    def _run_loop(self):
        while True:
            # Window-retry refresh: the source's DB queries run with the
            # condition released; only the in-memory merge takes it again.
            with self._cond:
                refresh = (
                    not self._pending and not self._stopping
                    and self._refresh_retries_pending
                )
                self._refresh_retries_pending = False
            if refresh:
                self._refresh_window_retries()
            with self._cond:
                while not self._pending and not self._stopping:
                    due = [sid for sid, at in self._window_retries.items() if at <= time.monotonic()]
                    if due:
                        break
                    waits = [at - time.monotonic() for at in self._window_retries.values()]
                    self._cond.wait(timeout=min(waits) if waits else (1.0 if self._window_retry_source is not None else None))
                    if not self._pending and self._window_retry_source is not None:
                        self._refresh_retries_pending = True
                        break
                if self._refresh_retries_pending and not self._pending:
                    continue
                if self._stopping:
                    return
                due = [sid for sid, at in self._window_retries.items() if at <= time.monotonic()]
                if due and not self._pending:
                    for sid in due:
                        self._window_retries.pop(sid, None)
                        self._pending.add(sid)
                        self.window_retry_count += 1
                    now = time.monotonic()
                    self._first_enqueued_at = now
                    self._last_enqueued_at = now - self.debounce_seconds
                while self._pending and not self._stopping and self.debounce_seconds > 0:
                    now = time.monotonic()
                    quiet_left = (self._last_enqueued_at + self.debounce_seconds) - now
                    cap_left = (
                        (self._first_enqueued_at + self.max_delay_seconds) - now
                        if self.max_delay_seconds > 0 else quiet_left
                    )
                    wait_for = min(quiet_left, cap_left)
                    if wait_for <= 0:
                        break
                    self._cond.wait(timeout=wait_for)
                if self._stopping:
                    return
                batch = sorted(self._pending)
                self._pending.clear()
                self._first_enqueued_at = None
                self._last_enqueued_at = None
                self._in_flight.update(batch)

            for sid in batch:
                try:
                    close_old_connections()
                    self._sweep_fn(sid)
                except Exception:  # noqa: BLE001 - worker must never die on one sweep.
                    logger.exception("Coalesced auto-dispatch sweep for site %s failed.", sid)
                finally:
                    close_old_connections()
                    with self._cond:
                        self._in_flight.discard(sid)
                        self.sweep_count += 1
                        self._cond.notify_all()


@contextmanager
def use_coalescing_dispatcher(worker):
    """Route ``schedule_auto_dispatch`` commits to ``worker.enqueue``."""
    global _active_dispatcher, _active_worker
    with _dispatcher_lock:
        previous = _active_dispatcher
        previous_worker = _active_worker
        _active_dispatcher = worker.enqueue
        _active_worker = worker
    try:
        yield worker
    finally:
        with _dispatcher_lock:
            _active_dispatcher = previous
            _active_worker = previous_worker


def schedule_auto_dispatch(site_id):
    """Run (or coalesce) a sweep for ``site_id`` after the current transaction commits.

    Registered unconditionally (no extra query inside the caller's
    transaction); the sweep itself returns at once while auto mode is off.
    Nothing runs if the transaction rolls back.
    """
    if site_id is None:
        return
    with _dispatcher_lock:
        dispatcher = _active_dispatcher
    if dispatcher is not None:
        transaction.on_commit(lambda: dispatcher(site_id))
    else:
        transaction.on_commit(lambda: run_scheduled_sweep(site_id))
