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

from .models import ExecutionOrder, SiteProjection
from .services.auto_dispatch import auto_dispatch_sweep, running_session_exists
from .services.dispatch import (
    FAILURE_CATEGORY_DISPATCH_REJECTED, failure_category, failure_label,
)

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


def auto_dispatch_status(site):
    """Status counts for the "Running / Idle" display (OES order states)."""
    orders = ExecutionOrder.objects.filter(site=site)
    counts = orders.aggregate(
        remaining=Count("pk", filter=Q(status=ExecutionOrder.RELEASED)),
        active=Count("pk", filter=Q(status=ExecutionOrder.IN_PROGRESS)),
        completed=Count("pk", filter=Q(status=ExecutionOrder.COMPLETE)),
        failed_total=Count("pk", filter=Q(status=ExecutionOrder.FAILED)),
        cancelled=Count("pk", filter=Q(status=ExecutionOrder.CANCELLED)),
    )
    failures = [
        {
            "order_id": order.pk,
            "tos_order_id": order.tos_order_id,
            "container_number": order.container_number or None,
            "status": order.status,
            "failure_reason": order.failure_reason,
            "failure_category": failure_category(order.failure_reason),
            "failure_label": failure_label(order.failure_reason),
        }
        for order in orders.filter(
            status__in=[ExecutionOrder.FAILED, ExecutionOrder.CANCELLED],
        ).order_by("priority", "tos_order_id", "pk")
    ]
    dispatch_rejected = sum(
        1 for item in failures
        if item["status"] == ExecutionOrder.FAILED
        and item["failure_category"] == FAILURE_CATEGORY_DISPATCH_REJECTED
    )
    simulation_running = running_session_exists(site.pk)
    open_orders = counts["remaining"] + counts["active"]
    if not site.auto_dispatch_enabled:
        state = STATE_OFF
    elif open_orders and simulation_running:
        state = STATE_RUNNING
    else:
        state = STATE_IDLE
    return {
        "site_id": site.pk,
        "site_code": site.code,
        "auto_dispatch_enabled": site.auto_dispatch_enabled,
        "state": state,
        "simulation_running": simulation_running,
        "remaining_orders": counts["remaining"],
        "active_orders": counts["active"],
        "completed_orders": counts["completed"],
        # D-103(1): equipment failures only; premature DCMD rejections are
        # counted apart in dispatch_rejected_orders.
        "failed_orders": counts["failed_total"] - dispatch_rejected,
        "dispatch_rejected_orders": dispatch_rejected,
        "cancelled_orders": counts["cancelled"],
        "failures": failures,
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
