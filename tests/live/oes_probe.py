"""POL-14 (b): read / switch OES state for the live 10-box harness.

Runs INSIDE the terminal-oes container, fed on stdin to the Django shell:

    docker compose exec -T -e POL14_ACTION=status terminal-oes \
        python manage.py shell < tests/live/oes_probe.py

Prints exactly one line ``POL14_JSON {...}`` on stdout. Actions (POL14_ACTION):

* ``status``  - auto-dispatch status (the same dict as GET
  /equipment/auto-dispatch.json), the Site's newest simulation session, and the
  OES order counts. Read only.
* ``enable``  - the body of POST /equipment/auto-dispatch.json with
  ``enabled: true`` ("Run scenario (auto-dispatch)"): set the switch and run one
  sweep. Bypasses only the console's login/CSRF, which the harness has no user
  for.
* ``disable`` - the same switch, off (no sweep; in-flight legs are left alone).
* ``collect`` - everything the assert step needs: orders with their operations
  and the CHE that ran each, the session's result receipts (counts by event,
  reason and status, sim-time span, the bad ones), and hand-offs by status.
  Read only.

POL14_SITE picks the Site by code (default ``test-terminal``). No secrets are
read or printed.
"""
import json
import os
from collections import Counter

from django.db.models import Max, Min

from execution.auto_dispatch_views import auto_dispatch_status
from execution.models import (
    CommandResultReceipt, ExecutionOrder, Handoff, SimulationSession, SiteProjection,
)
from execution.services.auto_dispatch import auto_dispatch_sweep

ACTION = os.environ.get("POL14_ACTION", "status").strip().lower()
SITE_CODE = os.environ.get("POL14_SITE", "test-terminal").strip()
# Results that must not appear in a clean run (spec section 5b).
BAD_EVENTS = {"failed", "handoff_timed_out"}
BAD_REASONS = {"che_busy", "handoff_already_active", "handoff_timed_out"}


def _iso(value):
    return value.isoformat() if value is not None else None


def _site():
    site = SiteProjection.objects.filter(code=SITE_CODE).first()
    if site is None and SiteProjection.objects.count() == 1:
        site = SiteProjection.objects.first()
    return site


def _session(site):
    session = (
        SimulationSession.objects.filter(site=site).order_by("-created_at").first()
        if site is not None else None
    )
    if session is None:
        return None, None
    return session, {
        "id": str(session.id),
        "actual_state": session.actual_state,
        "desired_state": session.desired_state,
        "runner_status": session.runner_status,
        "node_connected": session.node_connected,
        "timing_profile": session.timing_profile,
        "time_scale": session.time_scale,
        "seed": session.seed,
        "last_sim_time_ms": session.last_sim_time_ms,
        "contract_version": session.contract_version,
        "created_at": _iso(session.created_at),
    }


def _orders(site):
    rows = []
    orders = ExecutionOrder.objects.filter(site=site).order_by("priority", "tos_order_id", "pk")
    for order in orders.prefetch_related("operations__assignment__equipment"):
        operations = []
        for operation in order.operations.all().order_by("sequence"):
            assignment = getattr(operation, "assignment", None)
            operations.append({
                "sequence": operation.sequence,
                "kind": operation.kind,
                "status": operation.status,
                "equipment": assignment.equipment.name if assignment is not None else None,
                "skipped_step": operation.skipped_step,
                "failure_reason": operation.failure_reason,
            })
        rows.append({
            "order_id": order.pk,
            "tos_order_id": order.tos_order_id,
            "container_number": order.container_number,
            "status": order.status,
            "failure_reason": order.failure_reason,
            "released_at": _iso(order.released_at),
            "started_at": _iso(order.started_at),
            "completed_at": _iso(order.completed_at),
            "operations": operations,
        })
    return rows


def _receipts(session):
    if session is None:
        return {}
    receipts = CommandResultReceipt.objects.filter(simulation_session=session)
    span = receipts.aggregate(first=Min("sim_time_ms"), last=Max("sim_time_ms"))
    completed = receipts.filter(event="completed").aggregate(last=Max("sim_time_ms"))
    bad = []
    for receipt in receipts.order_by("pk"):
        if receipt.event in BAD_EVENTS or receipt.reason in BAD_REASONS or "skip" in receipt.event:
            bad.append({
                "event": receipt.event, "reason": receipt.reason, "status": receipt.status,
                "sim_time_ms": receipt.sim_time_ms,
            })
    return {
        "total": receipts.count(),
        "by_event": dict(Counter(receipts.values_list("event", flat=True))),
        "by_status": dict(Counter(receipts.values_list("status", flat=True))),
        "by_reason": dict(Counter(r for r in receipts.values_list("reason", flat=True) if r)),
        "first_sim_ms": span["first"],
        "last_sim_ms": span["last"],
        "last_completed_sim_ms": completed["last"],
        "bad": bad,
    }


def main():
    site = _site()
    if site is None:
        return {"ok": False, "action": ACTION, "error": f"no SiteProjection with code {SITE_CODE!r}"}
    out = {"ok": True, "action": ACTION, "site_code": site.code, "site_id": site.pk}
    if ACTION in ("enable", "disable"):
        enabled = ACTION == "enable"
        SiteProjection.objects.filter(pk=site.pk).update(auto_dispatch_enabled=enabled)
        site.refresh_from_db()
        if enabled:
            sweep = auto_dispatch_sweep(site)
            out["dispatched_order_ids"] = sweep.dispatched_order_ids
            out["sweep_reason"] = sweep.reason
    elif ACTION not in ("status", "collect"):
        return {"ok": False, "action": ACTION, "error": "POL14_ACTION must be status, enable, disable or collect"}
    session, session_info = _session(site)
    out["auto_dispatch"] = auto_dispatch_status(site)
    out["session"] = session_info
    out["oes_orders"] = ExecutionOrder.objects.filter(site=site).count()
    out["oes_released_orders"] = ExecutionOrder.objects.filter(site=site, status=ExecutionOrder.RELEASED).count()
    if ACTION == "collect":
        out["orders"] = _orders(site)
        out["receipts"] = _receipts(session)
        out["handoffs"] = dict(Counter(
            Handoff.objects.filter(order__site=site).values_list("status", flat=True)
        ))
    return out


print("POL14_JSON " + json.dumps(main(), sort_keys=True, default=str))
