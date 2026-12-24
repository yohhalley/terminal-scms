"""D-138 Track 2: OES configurable dispatch window (look-ahead horizon).

Spec: Dev Team Notes/Design/SME-D-138-look-ahead-spec.md (Rabbid Racoon).

With OES_DISPATCH_WINDOW_SECONDS = W > 0 (default 0 = off, today's behaviour),
auto-dispatch starts a released order whose first leg is not yet dispatched
only when its estimated dispatch time (EDT) is within W simulated seconds:

    EDT(order) = anchor + position_ahead(order) * qc_cycle_estimate

* position_ahead: open (released / in progress) orders of the same QC work
  queue that come before this order in sweep order (priority, tos_order_id,
  pk). The QC work queue comes from the released event's additive
  data.order.work_queue_id (D-098: one queue per QC per vessel visit), falling
  back to data.order.crane_id. Orders released before those fields existed
  carry neither, and are grouped per vessel visit as before.
* anchor: now when no order of the QC queue is in progress (QC idle), otherwise
  the estimated end of the current QC cycle: the simulated time at which the
  QC queue's in-progress work was first seen by a sweep, plus one cycle. That end
  is fixed while the work runs, so as simulated time passes later orders move
  into the window (and a retry sweep starts them).
* qc_cycle_estimate: OES_QC_CYCLE_ESTIMATE_SECONDS (default 60 s, the D-054
  demo QC cycle) until D-139 settles; a look-ahead estimate only.

The window is only an extra filter of auto_dispatch_sweep: it is applied after
the D-127/D-131 visit gate, never touches in_progress orders, and never limits
an explicit operator dispatch. Starvation guard: when no order of the QC
queue is in progress, the first released order of that queue is never held.
"""

from dataclasses import dataclass, field
import logging
import threading

from django.conf import settings

from execution.models import ExecutionOperation, ExecutionOrder, SimulationSession

logger = logging.getLogger(__name__)

DISPATCH_OUTSIDE_WINDOW = "dispatch_outside_window"
DEFAULT_QC_CYCLE_ESTIMATE_SECONDS = 60.0
OPEN_STATES = (ExecutionOrder.RELEASED, ExecutionOrder.IN_PROGRESS)
MIN_RETRY_WALL_SECONDS = 0.5
MAX_RETRY_WALL_SECONDS = 30.0

# (site_id, visit_key) -> (frozenset of in-progress order pks, sim seconds first seen)
_anchor_lock = threading.Lock()
_busy_anchors = {}


def _number(name, default):
    raw = getattr(settings, name, default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        logger.warning("%s %r is not a number; using %s (D-138 Track 2).", name, raw, default)
        return float(default)


def window_seconds():
    value = _number("OES_DISPATCH_WINDOW_SECONDS", 0)
    return value if value > 0 else 0.0


def cycle_estimate_seconds():
    value = _number("OES_QC_CYCLE_ESTIMATE_SECONDS", DEFAULT_QC_CYCLE_ESTIMATE_SECONDS)
    return value if value > 0 else DEFAULT_QC_CYCLE_ESTIMATE_SECONDS


def enabled():
    return window_seconds() > 0


def _visit_key(order):
    visit_ids = (order.source_payload or {}).get("carrier_visit_ids") or []
    try:
        ids = tuple(sorted(int(v) for v in visit_ids))
    except (TypeError, ValueError):
        ids = ()
    return ids or ("site", order.site_id)


def _optional_id(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _queue_key(order):
    """EDT group of an order: its QC work queue, else its crane, else its visit.

    Keyed together with the vessel visit so a queue id reused across visits
    (or orders of different visits without queue identity) never merges.
    """
    visit = _visit_key(order)
    payload = order.source_payload if isinstance(order.source_payload, dict) else {}
    work_queue_id = _optional_id(payload.get("work_queue_id"))
    if work_queue_id is not None:
        return (visit, "wq", work_queue_id)
    crane_id = _optional_id(payload.get("crane_id"))
    if crane_id is not None:
        return (visit, "crane", crane_id)
    return (visit, "visit")


def sim_now_seconds(session):
    return float(session.last_sim_time_ms or 0) / 1000.0


@dataclass
class WindowPlan:
    site_id: int
    window_seconds: float
    cycle_seconds: float
    now_sim_seconds: float
    time_scale: float
    outside_order_ids: set = field(default_factory=set)
    # order pk -> simulated seconds until it enters the window (None: only a
    # queue change can bring it in, e.g. QC idle with anchor == now).
    enters_in_sim_seconds: dict = field(default_factory=dict)

    def next_retry_wall_seconds(self):
        waits = [w for w in self.enters_in_sim_seconds.values() if w is not None and w > 0]
        if not waits:
            return None
        wall = min(waits) / (self.time_scale if self.time_scale > 0 else 1.0)
        return min(MAX_RETRY_WALL_SECONDS, max(MIN_RETRY_WALL_SECONDS, wall))


def _first_leg_started(order_pk, ops_by_order):
    ops = ops_by_order.get(order_pk)
    if ops is None:
        return ExecutionOperation.objects.filter(order_id=order_pk).exclude(
            status=ExecutionOperation.PLANNED,
        ).exists()
    return any(op["status"] != ExecutionOperation.PLANNED for op in ops)


def build_plan(site_id, *, session=None, orders=None, ops_by_order=None):
    """Window plan for site_id; None when the window is off or no sim runs."""
    window = window_seconds()
    if window <= 0:
        return None
    if session is None:
        session = (
            SimulationSession.objects.filter(
                site_id=site_id,
                desired_state=SimulationSession.RUNNING_DESIRED,
                actual_state=SimulationSession.RUNNING,
                node_connected=True,
            )
            .only("pk", "last_sim_time_ms", "time_scale")
            .order_by("-pk")
            .first()
        )
    if session is None:
        return None
    if orders is None:
        from execution.services.auto_dispatch import SWEEP_ORDERING

        orders = list(
            ExecutionOrder.objects.filter(site_id=site_id, status__in=OPEN_STATES)
            .order_by(*SWEEP_ORDERING)
            .only("pk", "status", "source_payload", "site_id")
        )
    ops_by_order = ops_by_order or {}
    cycle = cycle_estimate_seconds()
    now = sim_now_seconds(session)
    plan = WindowPlan(
        site_id=site_id, window_seconds=window, cycle_seconds=cycle,
        now_sim_seconds=now, time_scale=float(session.time_scale or 1.0),
    )

    groups = {}
    for order in orders:
        groups.setdefault(_queue_key(order), []).append(order)

    seen_keys = set()
    for key, group in groups.items():
        anchor_key = (site_id, key)
        seen_keys.add(anchor_key)
        in_progress = frozenset(o.pk for o in group if o.status == ExecutionOrder.IN_PROGRESS)
        busy = bool(in_progress)
        if busy:
            with _anchor_lock:
                cached = _busy_anchors.get(anchor_key)
                if cached is None or not (cached[0] & in_progress):
                    cached = (in_progress, now)
                elif cached[0] != in_progress:
                    cached = (in_progress, cached[1])
                _busy_anchors[anchor_key] = cached
            anchor = max(now, cached[1] + cycle)
        else:
            with _anchor_lock:
                _busy_anchors.pop(anchor_key, None)
            anchor = now

        ahead = 0
        first_released_seen = False
        for order in group:
            position = ahead
            ahead += 1
            if order.status != ExecutionOrder.RELEASED:
                continue
            if _first_leg_started(order.pk, ops_by_order):
                continue
            starvation = not busy and not first_released_seen
            first_released_seen = True
            if starvation:
                continue
            edt = anchor + position * cycle
            limit = now + window
            if edt > limit:
                plan.outside_order_ids.add(order.pk)
                # A busy anchor is fixed while the current work runs, so time
                # alone brings the order in; an idle anchor moves with now.
                plan.enters_in_sim_seconds[order.pk] = (edt - limit) if busy else None
    with _anchor_lock:
        for stale in [k for k in _busy_anchors if k[0] == site_id and k not in seen_keys]:
            _busy_anchors.pop(stale, None)
    return plan


def next_retry_delay(site_id):
    """Wall seconds until the next held order enters the window, or None."""
    plan = build_plan(site_id)
    if plan is None or not plan.outside_order_ids:
        return None
    return plan.next_retry_wall_seconds()


def reset_anchors():
    with _anchor_lock:
        _busy_anchors.clear()
