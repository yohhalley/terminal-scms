"""POL-13 / D-101: session endpoint behind the OES "Run scenario" control.

Kept in its own module so it does not overlap the POL-1 / POL-12 views.

``GET  /equipment/auto-dispatch.json?site_id=<SiteProjection pk>``: status.
``POST /equipment/auto-dispatch.json`` with ``{"site_id": <pk>, "enabled": true}``
(or ``"action": "start" | "stop"``): switch auto mode; switching it on runs one
sweep at once and reports what it dispatched.
"""

import json

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

from .models import EquipmentState, ExecutionOperation, ExecutionOrder, SiteProjection
from .services.auto_dispatch import (
    SWEEP_ORDERING, auto_dispatch_sweep, equipment_is_ready, running_session_exists,
)
from .services.dispatch import (
    FAILURE_CATEGORY_DISPATCH_REJECTED, failure_category, failure_label,
)
from .services.live_equipment import stalled_legs_for_site

ACTIONS = {"start": True, "stop": False}
BOOLEAN_STRINGS = {"true": True, "1": True, "false": False, "0": False}
STATE_OFF = "off"
STATE_RUNNING = "running"
STATE_IDLE = "idle"


class BadRequest(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _error(code, detail, status):
    return JsonResponse({"code": code, "detail": detail}, status=status)


def _site_pk(value):
    if value is None or value == "":
        raise BadRequest("invalid_request", "site_id is required.")
    if isinstance(value, bool):
        raise BadRequest("invalid_request", "site_id must be an integer.")
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise BadRequest("invalid_request", "site_id must be an integer.") from None
    if number < 1:
        raise BadRequest("invalid_request", "site_id must be a positive integer.")
    return number


def _post_payload(request):
    content_type = request.content_type or ""
    if "application/json" in content_type:
        try:
            data = json.loads(request.body or b"{}")
        except ValueError:
            raise BadRequest("invalid_json", "Request body is not valid JSON.") from None
        if not isinstance(data, dict):
            raise BadRequest("invalid_json", "Request body must be a JSON object.")
        return data
    return request.POST.dict()


def _enabled_from(payload):
    has_enabled = "enabled" in payload
    has_action = "action" in payload
    if not has_enabled and not has_action:
        raise BadRequest("invalid_request", "Send enabled (true/false) or action (start/stop).")
    enabled = None
    if has_enabled:
        value = payload["enabled"]
        if isinstance(value, str):
            value = BOOLEAN_STRINGS.get(value.strip().lower(), value)
        if not isinstance(value, bool):
            raise BadRequest("invalid_request", "enabled must be true or false.")
        enabled = value
    if has_action:
        action = payload["action"]
        if not isinstance(action, str) or action.strip().lower() not in ACTIONS:
            raise BadRequest("invalid_request", 'action must be "start" or "stop".')
        from_action = ACTIONS[action.strip().lower()]
        if enabled is not None and enabled != from_action:
            raise BadRequest("invalid_request", "enabled and action disagree.")
        enabled = from_action
    return enabled


WAITING_NO_SIMULATION = "no_simulation"
WAITING_NO_READY_EQUIPMENT = "no_ready_equipment"
WAITING_EQUIPMENT_BUSY = "equipment_busy"
STATE_WAITING = "waiting"


def _waiting_reason(site, *, remaining, active, simulation_running):
    """Why auto mode is on, orders are open and nothing is moving, else ``None``.

    * ``no_simulation``: no running, connected simulation session.
    * ``no_ready_equipment``: running, nothing in flight, and no CHE of the type
      the next released order needs is ready (not reporting yet, stale, powered
      off, in maintenance).
    * ``equipment_busy``: as above, but such a CHE exists and is busy or
      dispatched (an in-flight job in the simulator that OES has no order for).
    With a leg in flight, or a ready CHE for the next order (the next sweep
    dispatches it), auto mode is ``running``.
    """
    if not (remaining or active):
        return None
    if not simulation_running:
        return WAITING_NO_SIMULATION
    if active:
        return None
    next_order = (
        ExecutionOrder.objects.filter(site=site, status=ExecutionOrder.RELEASED)
        .order_by(*SWEEP_ORDERING).first()
    )
    operation = (
        next_order.operations.filter(status=ExecutionOperation.PLANNED).order_by("sequence").first()
        if next_order is not None else None
    )
    machines = EquipmentState.objects.filter(site=site, powered_on=True, is_in_maintenance=False)
    if operation is not None and operation.required_equipment_type_id:
        machines = machines.filter(equipment_type_id=operation.required_equipment_type_id)
    machines = list(machines)
    if any(equipment_is_ready(machine) for machine in machines):
        return None
    if any(machine.device_connected and (machine.working or machine.is_dispatched)
           for machine in machines):
        return WAITING_EQUIPMENT_BUSY
    return WAITING_NO_READY_EQUIPMENT


def auto_dispatch_status(site):
    """Status counts, ``state`` and ``waiting_reason`` (OES order states).

    ``state``: ``off`` (switch off), ``running`` (a leg is in flight or a ready
    machine can take the next order), ``waiting`` (on, orders open, nothing
    moving or dispatchable: ``waiting_reason`` is ``no_simulation``,
    ``no_ready_equipment`` or ``equipment_busy``; a sweep starts by itself when
    that changes), ``idle`` (on, no open orders). ``waiting_reason`` is ``null``
    outside ``waiting``. ``failures[]`` lists failed / cancelled orders and open
    orders waiting for a retry (``will_retry`` true, "equipment not ready").

    OT-1 (b), additive and read only: ``no_result`` is true when any CHE of the
    Site has a dispatched leg with no result for that kind's limit in
    ``STALLED_LEG_HINT_SECONDS_BY_KIND`` of sim time (``STALLED_LEG_HINT_SECONDS``
    is only the fallback for a kind that is not listed), and
    ``no_result_equipment`` lists ``{code, no_result_summary, no_result_detail}``
    for each. It never changes ``state``.
    """
    orders = ExecutionOrder.objects.filter(site=site)
    counts = orders.aggregate(
        remaining=Count("pk", filter=Q(status=ExecutionOrder.RELEASED)),
        active=Count("pk", filter=Q(status=ExecutionOrder.IN_PROGRESS)),
        completed=Count("pk", filter=Q(status=ExecutionOrder.COMPLETE)),
        failed_total=Count("pk", filter=Q(status=ExecutionOrder.FAILED)),
        cancelled=Count("pk", filter=Q(status=ExecutionOrder.CANCELLED)),
    )
    # Orders that ended failed / cancelled, plus (F1) open orders that have a leg
    # waiting for a retry after "equipment not ready" (will_retry).
    items = []
    retrying_ids = set(
        ExecutionOperation.objects.filter(
            order__site=site,
            order__status__in=[ExecutionOrder.RELEASED, ExecutionOrder.IN_PROGRESS],
            status=ExecutionOperation.PLANNED,
        ).exclude(failure_reason="").values_list("order_id", flat=True)
    )
    for order in orders.filter(
        Q(status__in=[ExecutionOrder.FAILED, ExecutionOrder.CANCELLED]) | Q(pk__in=retrying_ids),
    ).order_by("priority", "tos_order_id", "pk"):
        reason = order.failure_reason
        will_retry = order.pk in retrying_ids
        if will_retry:
            reason = next(
                (
                    operation.failure_reason
                    for operation in order.operations.order_by("sequence")
                    if operation.status == ExecutionOperation.PLANNED and operation.failure_reason
                ),
                "",
            )
        items.append({
            "order_id": order.pk,
            "tos_order_id": order.tos_order_id,
            "container_number": order.container_number or None,
            "status": order.status,
            "failure_reason": reason,
            "failure_category": failure_category(reason),
            "failure_label": failure_label(reason),
            "will_retry": will_retry,
        })
    dispatch_rejected = sum(
        1 for item in items
        if item["failure_category"] == FAILURE_CATEGORY_DISPATCH_REJECTED
    )
    failed_rejected = sum(
        1 for item in items
        if item["status"] == ExecutionOrder.FAILED
        and item["failure_category"] == FAILURE_CATEGORY_DISPATCH_REJECTED
    )
    simulation_running = running_session_exists(site.pk)
    # OT-1 (b): read-only. ``state`` is not changed by it: a leg in flight keeps
    # the run ``running``; these two keys say why it may not be moving.
    stalled = stalled_legs_for_site(site.pk)
    waiting_reason = None
    if not site.auto_dispatch_enabled:
        state = STATE_OFF
    else:
        waiting_reason = _waiting_reason(
            site, remaining=counts["remaining"], active=counts["active"],
            simulation_running=simulation_running,
        )
        if waiting_reason:
            state = STATE_WAITING
        elif counts["remaining"] or counts["active"]:
            state = STATE_RUNNING
        else:
            state = STATE_IDLE
    return {
        "site_id": site.pk,
        "site_code": site.code,
        "auto_dispatch_enabled": site.auto_dispatch_enabled,
        "state": state,
        "waiting_reason": waiting_reason,
        "simulation_running": simulation_running,
        "remaining_orders": counts["remaining"],
        "active_orders": counts["active"],
        "completed_orders": counts["completed"],
        # D-103(1): equipment failures only; "equipment not ready" rejections
        # are counted apart in dispatch_rejected_orders (orders retrying or
        # that ended failed with such a reason).
        "failed_orders": counts["failed_total"] - failed_rejected,
        "dispatch_rejected_orders": dispatch_rejected,
        "cancelled_orders": counts["cancelled"],
        "failures": items,
        "no_result": bool(stalled),
        "no_result_equipment": stalled,
    }


@login_required
@require_http_methods(["GET", "POST"])
def equipment_auto_dispatch(request):
    """POL-13 / D-101: read or switch OES auto-dispatch for one Site.

    Session login + CSRF (POST). ``site_id`` is the ``SiteProjection`` pk, as
    on the equipment console (``?site_id=``).

    - GET 200: status (see ``auto_dispatch_status``).
    - POST 200: status plus ``dispatched_count``, ``dispatched_order_ids``
      (OES order pks), ``dispatched_tos_order_ids`` and ``sweep_reason``
      (``null``, ``no_simulation`` or ``auto_dispatch_disabled``). Switching on
      runs one sweep right away; switching off dispatches nothing and leaves
      in-flight legs alone. Repeating either is a harmless no-op.
    - 400 ``invalid_request`` / ``invalid_json``: missing or bad ``site_id``,
      ``enabled`` or ``action``, or a body that is not a JSON object.
    - 404 ``site_not_found``: unknown Site. 405: other methods.
    - 302: anonymous (login redirect). 403: POST without a CSRF token.
    """
    try:
        if request.method == "GET":
            site_pk = _site_pk(request.GET.get("site_id"))
            enabled = None
        else:
            payload = _post_payload(request)
            site_pk = _site_pk(payload.get("site_id"))
            enabled = _enabled_from(payload)
    except BadRequest as exc:
        return _error(exc.code, exc.detail, 400)
    site = SiteProjection.objects.filter(pk=site_pk).first()
    if site is None:
        return _error("site_not_found", f"Unknown site_id {site_pk}.", 404)
    if request.method == "GET":
        return JsonResponse(auto_dispatch_status(site))

    # Autocommit update, outside any lock the sweep takes (the sweep locks
    # session -> order -> CHE, like every other dispatch).
    SiteProjection.objects.filter(pk=site.pk).update(auto_dispatch_enabled=enabled)
    site.refresh_from_db()
    dispatched = []
    sweep_reason = None
    if enabled:
        sweep = auto_dispatch_sweep(site)
        dispatched = sweep.dispatched_order_ids
        sweep_reason = sweep.reason
    tos_ids = dict(
        ExecutionOrder.objects.filter(pk__in=dispatched).values_list("pk", "tos_order_id")
    )
    data = auto_dispatch_status(site)
    data.update(
        dispatched_count=len(dispatched),
        dispatched_order_ids=dispatched,
        dispatched_tos_order_ids=[tos_ids[pk] for pk in dispatched],
        sweep_reason=sweep_reason,
    )
    return JsonResponse(data)
