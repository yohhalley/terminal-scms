"""POL-1: session-auth live equipment snapshot for the OES console.

``GET /equipment/live.json`` is a cheap poll for Flycatcher's POL-3 refresh.
The payload mirrors the flags, telemetry and stale rule the console already
renders, plus structured ``current_action`` fields that POL-2 / POL-3 can
show. Operator wording follows Rabbid's POL-2 SME review (PR #79).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import F, Prefetch, Q, Subquery, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from execution.models import (
    CommandResultReceipt,
    DispatchAssignment,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    Handoff,
    SiteProjection,
)
from execution.services.dispatch import (
    COMMAND_CANCEL,
    QC_EQUIPMENT_TYPE_CODES,
    transfer_position_code,
)
from execution.services import stalled_leg
from execution.terminal_time import format_terminal_time, site_zone

ACTIVE_ASSIGNMENT_STATES = frozenset({
    DispatchAssignment.ASSIGNED,
    DispatchAssignment.ACCEPTED,
    DispatchAssignment.EXECUTING,
})
WAIT_RECEIPT_EVENTS = frozenset({
    "waiting_for_handoff",
    "arrived_at_destination",
})
ACCEPTED_RECEIPT_STATES = frozenset({
    CommandResultReceipt.APPLIED,
    CommandResultReceipt.INFORMATIONAL,
})

TAG_IDLE = "Idle"
TAG_ASSIGNED = "Assigned"
TAG_DISCHARGING = "Discharging"
TAG_LOADING = "Loading"
TAG_DRIVING = "Driving"
TAG_MOVING = "Moving"
TAG_STACKING = "Stacking"
TAG_WAITING = "Waiting"
TAG_HANDOFF = "Hand-off"
TAG_FAILED = "Failed"
TAG_CANCELLED = "Cancelled"
TAG_MAINTENANCE = "Maintenance"
TAG_POWERED_OFF = "Powered off"
TAG_UNAVAILABLE = "Unavailable"
TAG_WORKING = "Working"

KIND_QC = "QC"
KIND_TT = "TT"
KIND_RTG = "RTG"


def iso_utc(value):
    """Format a datetime as ISO 8601 UTC with a trailing Z, or None."""
    if value is None:
        return None
    if timezone.is_naive(value):
        value = timezone.make_aware(value, datetime_timezone.utc)
    value = value.astimezone(datetime_timezone.utc)
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def is_equipment_stale(item, *, now=None, stale_before=None):
    """Same stale rule the equipment console uses for dots and the map."""
    if stale_before is None:
        now = now or timezone.now()
        stale_before = now - timedelta(seconds=settings.EQUIPMENT_STALE_SECONDS)
    return (
        not item.device_connected
        or not item.data_valid
        or item.last_seen_at < stale_before
    )


def if_none_match(request, etag):
    """True when ``If-None-Match`` lists ``etag`` (or ``*``)."""
    header = request.headers.get("If-None-Match", "").strip()
    if not header:
        return False
    if header == "*":
        return True
    wanted = _normalize_etag(etag)
    return any(_normalize_etag(part) == wanted for part in header.split(","))


def build_live_equipment_payload(site_id=None, *, now=None):
    """Return ``(payload, etag)`` for the live equipment snapshot.

    ``generated_at`` is the request time and is not part of the ETag, so an
    unchanged fleet yields a stable ETag and a cheap 304.
    """
    now = now or timezone.now()
    stale_before = now - timedelta(seconds=settings.EQUIPMENT_STALE_SECONDS)
    queryset = prefetched_equipment_queryset(site_id)
    equipment = [
        _serialize_equipment(item, now=now, stale_before=stale_before)
        for item in queryset
    ]
    etag = _etag_for(equipment)
    payload = {
        "generated_at": iso_utc(now),
        "equipment": equipment,
    }
    return payload, etag


def build_equipment_live_detail_payload(equipment_id, *, now=None):
    """D-119 spike: ``(payload, etag)`` for one CHE, or ``None`` for an unknown id.

    ``equipment`` is the same object ``live.json`` lists for this CHE
    (``_serialize_equipment``); ``action_summary``, ``no_result`` and
    ``action_details`` are the helpers the server-rendered inspector uses, so the
    panel shows the same words. Only this CHE (and its assignment rows) is
    loaded, not the fleet. ``generated_at`` is the request time and is not part
    of the ETag, like ``live.json``; the ETag covers every other field,
    including ``site_zone``.
    """
    now = now or timezone.now()
    stale_before = now - timedelta(seconds=settings.EQUIPMENT_STALE_SECONDS)
    item = prefetched_equipment_queryset(equipment_id=equipment_id).first()
    if item is None:
        return None
    equipment = _serialize_equipment(item, now=now, stale_before=stale_before)
    action = equipment["current_action"]
    body = {
        "equipment": equipment,
        "action_summary": action_summary_for(action),
        "no_result": no_result_view_for(action),
        "action_details": action_details_for(action, item.site),
        "site_zone": site_zone(item.site)[0],
    }
    etag = _etag_for(body)
    return {"generated_at": iso_utc(now), **body}, etag


def prefetched_equipment_queryset(site_id=None, *, equipment_id=None):
    """CHE queryset with assignment/handoff prefetches for live.json and the console.

    ``equipment_id`` (D-119 detail endpoint) narrows the CHE rows and the
    assignment ranking to that one CHE; the default (None) builds the same
    queries as before.
    """
    # Accepted receipts of the CHE's current session only (QA m-2).
    # _is_waiting reads the wait events; the OT-1 (b) hint takes the latest
    # accepted one (stalled_leg.last_progress also filters in Python).
    receipts = CommandResultReceipt.objects.filter(
        status__in=ACCEPTED_RECEIPT_STATES,
        simulation_session_id=F(
            "command__assignment__equipment__simulation_session_id"
        ),
    ).only(
        "command_id", "event", "status", "sim_time_ms", "received_at",
        "simulation_session_id",
    )
    # POL-14 (c): only an active assignment reads its commands, receipts and
    # hand-offs (``_active_action``); the finished ones only give their status,
    # order and completion time. Load those three for the active legs alone, so
    active_operations = DispatchAssignment.objects.filter(
        status__in=ACTIVE_ASSIGNMENT_STATES,
    ).values("operation_id")
    # Of the finished ones, ``current_action_for`` reads only the CHE's latest
    # assignment (failed / cancelled line) and its latest completed one (idle
    # since). Load those two plus the active ones, not the whole history.
    #
    # The two "latest" rows are picked by ROW_NUMBER() over the CHE's
    # assignments, ordered newest first (``-assigned_at``, ties by ``-pk``),
    # once for all rows and once for the completed rows that have a
    # ``completed_at``. The window is computed once per poll; a correlated
    # ``pk = (SELECT ... LIMIT 1)`` was re-sorted for every assignment row
    # (QA S-1, quadratic in the history).
    newest_first = (F("assigned_at").desc(), F("pk").desc())

    def newest_pk(queryset):
        ranked = queryset.annotate(
            newest_rank=Window(
                expression=RowNumber(),
                partition_by=[F("equipment_id")],
                order_by=newest_first,
            ),
        ).values("pk", "newest_rank")
        return DispatchAssignment.objects.filter(
            pk__in=Subquery(ranked.filter(newest_rank=1).values("pk")),
        ).values("pk")
    # The window partitions by CHE, so ranking only one CHE's rows gives that
    # CHE the same two rows (D-119 detail endpoint).
    assignments = DispatchAssignment.objects.all()
    if equipment_id is not None:
        assignments = assignments.filter(equipment_id=equipment_id)
    latest_pk = newest_pk(assignments)
    latest_complete_pk = newest_pk(assignments.filter(
        status=DispatchAssignment.COMPLETE,
        completed_at__isnull=False,
    ))
    assignment_qs = DispatchAssignment.objects.filter(
        Q(status__in=ACTIVE_ASSIGNMENT_STATES)
        | Q(pk__in=Subquery(latest_pk))
        | Q(pk__in=Subquery(latest_complete_pk)),
    ).select_related(
        "operation__order",
        "operation",
        "equipment",
    ).prefetch_related(
        Prefetch(
            "commands",
            queryset=EquipmentCommand.objects.filter(
                assignment__status__in=ACTIVE_ASSIGNMENT_STATES,
            ).exclude(
                command_type=COMMAND_CANCEL,
            ).prefetch_related(
                Prefetch("result_receipts", queryset=receipts),
            ).order_by("-created_at"),
        ),
        "operation__order__operations",
        Prefetch(
            "operation__outgoing_handoffs",
            queryset=Handoff.objects.filter(
                giver_operation_id__in=active_operations,
            ).select_related(
                "receiver_equipment",
                "giver_equipment",
                "order",
                "giver_operation",
                "receiver_operation",
            ),
        ),
        Prefetch(
            "operation__incoming_handoffs",
            queryset=Handoff.objects.filter(
                receiver_operation_id__in=active_operations,
            ).select_related(
                "giver_equipment",
                "receiver_equipment",
                "order",
                "giver_operation",
                "receiver_operation",
            ),
        ),
    ).order_by(F("assigned_at").desc(), F("pk").desc())
    # POL-14 (c): a Site snapshot and a session bootstrap are ~150 KB JSON
    # each, and a join decodes its own copy per row. The session's bootstrap is
    # never read here (defer it). The Site (with its snapshot, read for the
    # terminal zone and the hand-off lane codes) is fetched once per request by
    # a prefetch, shared by every CHE, and by ``_share_site`` with the hand-offs.
    queryset = EquipmentState.objects.select_related(
        "simulation_session",
    ).defer(
        "simulation_session__bootstrap_payload",
    ).prefetch_related(
        Prefetch(
            "site",
            queryset=SiteProjection.objects.select_related("enterprise"),
        ),
        Prefetch("assignments", queryset=assignment_qs),
    ).order_by("site__enterprise__code", "site__code", "name")
    if site_id is not None:
        queryset = queryset.filter(site_id=site_id)
    if equipment_id is not None:
        queryset = queryset.filter(pk=equipment_id)
    return queryset


def stalled_legs_for_site(site_id):
    """OT-1 (b): the CHEs of one Site whose dispatched leg has no result for N s.

    Read only; the same ``current_action_for`` the console polls, so the list,
    the inspector and the auto-run status can never disagree. Returns
    ``[{"code", "no_result_summary", "no_result_detail"}, ...]`` by CHE name.
    """
    queryset = prefetched_equipment_queryset(site_id).filter(
        assignments__status__in=ACTIVE_ASSIGNMENT_STATES,
    ).distinct()
    rows = []
    for item in queryset:
        action = current_action_for(item)
        if action["no_result"]:
            rows.append({
                "code": item.name,
                "no_result_summary": action["no_result_summary"],
                "no_result_detail": action["no_result_detail"],
            })
    return sorted(rows, key=lambda row: row["code"])


def _serialize_equipment(item, *, now, stale_before):
    connected = bool(item.device_connected and item.data_valid)
    override = (
        item.state_source == EquipmentState.MANUAL
        or item.manual_override_at is not None
    )
    return {
        "id": item.pk,
        "tos_che_id": item.tos_che_id,
        "code": item.name,
        "name": item.name,
        "type": item.equipment_type_code or "CHE",
        "site_id": item.site_id,
        "site_code": item.site.code,
        "enterprise_code": item.site.enterprise.code,
        "powered_on": item.powered_on,
        "working": item.working,
        "available": item.is_available,
        "dispatched": item.is_dispatched,
        "in_maintenance": item.is_in_maintenance,
        "override": override,
        "manual_override_at": iso_utc(item.manual_override_at),
        "manual_override_by": item.manual_override_by or None,
        "state_source": item.state_source,
        "device_connected": item.device_connected,
        "data_valid": item.data_valid,
        "connected": connected,
        "stale": is_equipment_stale(item, stale_before=stale_before),
        "last_seen": iso_utc(item.last_seen_at),
        "latitude": item.latitude,
        "longitude": item.longitude,
        "heading": item.rotation,
        "speed_mps": item.speed_mps,
        "fuel_level": item.fuel_level,
        "energy_level": item.energy_level,
        "simulation_session_id": (
            str(item.simulation_session_id) if item.simulation_session_id else None
        ),
        "current_action": current_action_for(item),
    }


# Keep in sync with equipment_console_live.js TAG_CATEGORY. Colour only;
# operator wording is always tag + summary from current_action_for().
TAG_CATEGORY = {
    "Assigned": "work",
    "Discharging": "work",
    "Loading": "work",
    "Driving": "work",
    "Moving": "work",
    "Stacking": "work",
    "Hand-off": "work",
    "Working": "work",
    "Waiting": "wait",
    "Idle": "idle",
    "Failed": "alert",
    "Cancelled": "alert",
    "Maintenance": "off",
    "Powered off": "off",
    "Unavailable": "off",
}

NO_CURRENT_ACTION = "No current action reported."


def action_summary_for(action):
    """Same shape the console JS ``actionSummary()`` returns for first paint."""
    if not isinstance(action, dict):
        return {"tag": "", "summary": "", "category": "idle"}
    tag = _action_text(action.get("tag"))
    summary = _action_text(action.get("summary")) or tag
    return {"tag": tag, "summary": summary, "category": TAG_CATEGORY.get(tag, "idle")}


def no_result_view_for(action):
    """Same shape the console JS ``noResultView()`` returns for first paint, else ``None``.

    OT-1 (b): the badge, summary and detail are the backend's own words
    (``stalled_leg.no_result_fields``); the console only shows them.
    """
    if not isinstance(action, dict) or action.get("no_result") is not True:
        return None
    badge = _action_text(action.get("no_result_badge")) or stalled_leg.BADGE
    summary = _action_text(action.get("no_result_summary")) or badge
    return {
        "badge": badge,
        "summary": summary,
        "detail": _action_text(action.get("no_result_detail")),
    }


def action_details_for(action, site):
    """Same facts the console JS ``actionDetails()`` lists, in the same order."""
    if not isinstance(action, dict):
        return []
    details = []
    order_id = action.get("order_id")
    if order_id is not None and order_id != "":
        details.append({"label": "Order", "value": f"#{order_id}"})
    container = _action_text(action.get("container_number"))
    if container:
        details.append({"label": "Container", "value": container})
    step = _finite_number(action.get("step_number"))
    total = _finite_number(action.get("total_steps"))
    if step is not None and action.get("step_number") is not None and step > 0:
        step_label = _format_count(step)
        if total is not None and action.get("total_steps") is not None and total > 0:
            details.append({"label": "Step", "value": f"Step {step_label} of {_format_count(total)}"})
        else:
            details.append({"label": "Step", "value": f"Step {step_label}"})
    partner = _action_text(action.get("handoff_partner"))
    if partner:
        details.append({"label": "Hand-off partner", "value": partner})
    started = _parse_action_time(action.get("started_at"))
    if started is not None:
        details.append({"label": "Started", "value": format_terminal_time(started, site)})
    return details


def _action_text(value):
    return value.strip() if isinstance(value, str) else ""


def _finite_number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _format_count(number):
    return str(int(number)) if number == int(number) else str(number)


def _parse_action_time(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _share_site(item, assignments):
    """Point each prefetched hand-off's order at the CHE's own Site object.

    ``transfer_position_code`` reads ``handoff.order.site.snapshot_payload``.
    Joining ``order__site`` per hand-off decoded the whole Site snapshot once
    per hand-off row on every poll; the CHE's Site is the same row, already
    loaded, so reuse it (POL-14 (c)). A hand-off of another Site keeps its own: that
    costs up to two extra queries and a snapshot read per such hand-off (the
    outgoing and the incoming list), which is by design and does not occur
    with today's data, since dispatch only assigns CHEs of the order's Site.
    """
    for assignment in assignments:
        operation = assignment.operation
        for handoff in (
            *operation.outgoing_handoffs.all(),
            *operation.incoming_handoffs.all(),
        ):
            order = handoff.order
            if order.site_id == item.site_id:
                order.site = item.site


def current_action_for(item):
    """Structured current action for one CHE, always a complete object."""
    assignments = list(item.assignments.all())
    _share_site(item, assignments)
    active = next(
        (row for row in assignments if row.status in ACTIVE_ASSIGNMENT_STATES),
        None,
    )
    if active is None:
        return _inactive_action(item, assignments)
    return _active_action(item, active)


def _inactive_action(item, assignments):
    """Out-of-service and last-job states, else Idle.

    A stale or disconnected CHE keeps this last known line; POL-3 shows the
    stale / connection-lost treatment separately.
    """
    if item.is_in_maintenance:
        return _action_fields(
            status="maintenance",
            summary=TAG_MAINTENANCE,
            tag=TAG_MAINTENANCE,
        )
    if not item.powered_on:
        return _action_fields(
            status="powered_off",
            summary=TAG_POWERED_OFF,
            tag=TAG_POWERED_OFF,
        )
    if not item.is_available:
        return _action_fields(
            status="unavailable",
            summary=TAG_UNAVAILABLE,
            tag=TAG_UNAVAILABLE,
        )

    latest = assignments[0] if assignments else None
    if latest is not None and latest.status == DispatchAssignment.FAILED:
        reason = (latest.failure_reason or "").strip()
        summary = f"Job failed: {reason}" if reason else "Job failed"
        return _action_fields(
            status="failed",
            summary=summary,
            tag=TAG_FAILED,
            order_id=latest.operation.order.tos_order_id,
            container_number=latest.operation.order.container_number or None,
        )
    if latest is not None and latest.status == DispatchAssignment.CANCELLED:
        return _action_fields(
            status="cancelled",
            summary="Job cancelled",
            tag=TAG_CANCELLED,
            order_id=latest.operation.order.tos_order_id,
            container_number=latest.operation.order.container_number or None,
        )

    finished = next(
        (
            row for row in assignments
            if row.status == DispatchAssignment.COMPLETE and row.completed_at
        ),
        None,
    )
    idle_since = iso_utc(finished.completed_at) if finished else None
    if finished and finished.completed_at:
        clock = finished.completed_at.astimezone(datetime_timezone.utc).strftime("%H:%M")
        summary = f"Idle since {clock} UTC"
    else:
        summary = "Idle"
    return _action_fields(
        status="idle",
        summary=summary,
        tag=TAG_IDLE,
        idle_since=idle_since,
    )


def _active_action(item, assignment):
    operation = assignment.operation
    order = operation.order
    command = next(iter(assignment.commands.all()), None)
    handoff, role, partner = _handoff_context(item, operation)
    kind = _equipment_kind(item)
    dest_slot = _destination_code(operation)
    place = _action_place(operation, handoff, role=role, kind=kind)
    container = order.container_number or None
    command_type = command.command_type if command else None
    started = (
        assignment.status == DispatchAssignment.EXECUTING
        or assignment.started_at is not None
    )
    waiting = _is_waiting(command, handoff)
    stacking = _is_stacking(kind, role, handoff)
    loaded = _is_loaded_travel(kind, role, handoff, operation)
    summary, tag = _action_copy(
        kind=kind,
        command_type=command_type,
        started=started,
        waiting=waiting,
        stacking=stacking,
        loaded=loaded,
        container=container,
        place=place,
        dest_slot=dest_slot,
        partner=partner,
        role=role,
    )
    # A truck that has arrived and waits for OES to dispatch its next leg has
    # reported its result: it gets no "No result" hint (SME D-021 follow-up 4).
    # When it is not also in a hand-off wait, the line reads "Waiting for next
    # job since HH:MM" in the Site's zone (QA #127 m-2), not "Driving with {box}".
    parked_arrival = _parked_arrival(command, operation, item.simulation_session)
    parked = parked_arrival is not None
    if parked and not waiting:
        # D-120 (Yael, option A): a laden truck waiting for the yard crane
        # names the crane, the transfer-lane slot and the box. The old
        # "Waiting for next job since HH:MM" stays for every other parked truck.
        next_leg = _next_planned_leg(operation)
        if loaded and next_leg is not None and _is_rtg_leg(next_leg, item.site):
            summary, tag = _laden_waiting_for_rtg_line(
                parked_arrival.received_at,
                item.site,
                rtg=_rtg_name_for_leg(next_leg, item.site),
                lane_slot=_lane_slot_code(operation, item.site),
                container=container,
            )
        else:
            summary, tag = _waiting_for_next_job_line(
                parked_arrival.received_at, item.site,
            )
    no_result = None if parked else _no_result_for(
        item, assignment, command, kind=kind, tag=tag, role=role, container=container,
        waiting=waiting,
    )
    return _action_fields(
        status=assignment.status,
        summary=summary,
        tag=tag,
        order_id=order.tos_order_id,
        container_number=container,
        step_number=operation.sequence,
        total_steps=len(order.operations.all()),
        handoff_partner=partner,
        handoff_role=role,
        started_at=iso_utc(assignment.started_at),
        command_type=command_type,
        command_status=command.status if command else None,
        idle_since=None,
        no_result=no_result,
    )


_CLOSED_COMMAND_STATUSES = frozenset({
    EquipmentCommand.COMPLETE, EquipmentCommand.FAILED, EquipmentCommand.CANCELLED,
})


def _parked_arrival(command, operation, session=None):
    """The ``arrived_at_destination`` receipt if this machine waits for OES.

    A TT that has delivered at the block lane before the next leg (the RTG
    pick) is dispatched is waiting for a dispatch, not for a result of its
    own: that gap is by design (manual stepping, or an RTG still busy). It
    has already reported, so it gets no "No result" hint at all (the hint is
    for a leg that has not reported). The receipt's ``received_at`` is the
    arrival clock for "Waiting for next job since HH:MM".
    """
    if command is None:
        return None
    receipts = stalled_leg.progress_receipts(command, session)
    timed = [r for r in receipts if r.sim_time_ms is not None]
    if not timed:
        return None
    latest = max(timed, key=lambda r: (r.sim_time_ms, r.received_at))
    if latest.event != "arrived_at_destination":
        return None
    if any(
        row.sequence > operation.sequence and row.status == ExecutionOperation.PLANNED
        for row in operation.order.operations.all()
    ):
        return latest
    return None


def _parked_for_dispatch(command, operation, session=None):
    return _parked_arrival(command, operation, session) is not None


def _site_hhmm(value, site):
    """``HH:MM`` in the Site's zone, with no zone suffix.

    Uses ``terminal_time.site_zone`` (snapshot ``location.timezone``, else UTC).
    This is not the F1 / D-114 display-zone work: "Idle since … UTC" is unchanged.
    """
    if value is None:
        return None
    _, zone, _ = site_zone(site)
    return value.astimezone(zone).strftime("%H:%M")


def _waiting_for_next_job_line(arrived_at, site):
    """The parked-truck line: tag Waiting, summary with the arrival clock."""
    clock = _site_hhmm(arrived_at, site)
    if clock:
        return f"Waiting for next job since {clock}", TAG_WAITING
    return "Waiting for next job", TAG_WAITING


def _next_planned_leg(operation):
    """The first later leg of the order that is still PLANNED, else None.

    The same "later planned leg" that ``_parked_arrival`` requires.
    """
    later = [
        row for row in operation.order.operations.all()
        if row.sequence > operation.sequence and row.status == ExecutionOperation.PLANNED
    ]
    return min(later, key=lambda row: row.sequence) if later else None


def _site_ches(site):
    """The Site snapshot's CHE list (published TOS equipment), read only."""
    equipment = (getattr(site, "snapshot_payload", None) or {}).get("equipment") or {}
    if not isinstance(equipment, dict):
        return []
    return [row for row in equipment.get("ches") or () if isinstance(row, dict)]


def _is_rtg_leg(leg, site):
    """True when the planned leg needs a yard crane (RTG).

    The leg only carries the TOS equipment-type id, so the type code comes
    from the Site snapshot (``equipment.types``), else from an OES equipment
    row of that type. Unknown type: not an RTG leg (the old line stays).
    """
    type_id = leg.required_equipment_type_id
    if type_id is None:
        return False
    equipment = (getattr(site, "snapshot_payload", None) or {}).get("equipment") or {}
    types = equipment.get("types") if isinstance(equipment, dict) else None
    for row in types or ():
        if isinstance(row, dict) and row.get("id") == type_id:
            code = str(row.get("equipment_type") or "").strip().upper()
            if code:
                return code == KIND_RTG
    codes = EquipmentState.objects.filter(
        site_id=site.pk, equipment_type_id=type_id,
    ).values_list("equipment_type_code", flat=True)
    return any((code or "").strip().upper() == KIND_RTG for code in codes)


def _rtg_name_for_leg(leg, site):
    """Name of the RTG the truck waits for, or None when it cannot be told.

    Before the yard leg is dispatched no RTG is assigned to it, so the RTG
    is named only when exactly one CHE of the leg's equipment type exists:
    in the OES equipment rows of the Site, else in the Site snapshot.
    """
    type_id = leg.required_equipment_type_id
    names = {
        name for name in EquipmentState.objects.filter(
            site_id=site.pk, equipment_type_id=type_id,
        ).values_list("name", flat=True)
        if name
    }
    if not names:
        names = {
            str(row.get("name")).strip()
            for row in _site_ches(site)
            if row.get("equipment_type_id") == type_id and str(row.get("name") or "").strip()
        }
    return next(iter(names)) if len(names) == 1 else None


def _lane_slot_code(operation, site):
    """The transfer-lane slot the truck waits at (``BLOCK01-TL.01``), or None.

    The truck leg's own ``destination_position_code``; else the code of its
    destination position in the Site snapshot's layout.
    """
    code = _destination_code(operation)
    if code:
        return code
    position_id = operation.destination_position_id
    if position_id is None:
        return None
    layout = (getattr(site, "snapshot_payload", None) or {}).get("layout") or {}
    if not isinstance(layout, dict):
        return None
    for row in layout.get("operational_positions") or ():
        if isinstance(row, dict) and row.get("id") == position_id:
            return str(row.get("code") or "").strip() or None
    return None


def _laden_waiting_for_rtg_line(arrived_at, site, *, rtg, lane_slot, container):
    """D-120: "Waiting for RTG01 at BLOCK01-TL.01 with {box} since HH:MM".

    Same arrival clock and Site zone as the old parked-truck line. A part
    that the data does not give is left out rather than guessed: no RTG
    known reads "Waiting at {slot} with {box} since HH:MM".
    """
    parts = ["Waiting for", rtg] if rtg else ["Waiting"]
    if lane_slot:
        parts += ["at", lane_slot]
    if container:
        parts += ["with", container]
    clock = _site_hhmm(arrived_at, site)
    if clock:
        parts += ["since", clock]
    return " ".join(parts), TAG_WAITING


def _no_result_for(item, assignment, command, *, kind, tag, role, container, waiting):
    """OT-1 (b): the additive "No result" fields for one CHE, else ``None``.

    Read only. The clock is the simulator's (``Sim/TimeMs``): the session's
    ``last_sim_time_ms`` against the last accepted result on the live command
    that belongs to this session, so a paused or stopped sim never trips it
    and wall time is never mixed in. See ``services.stalled_leg``.
    """
    session = item.simulation_session
    if command is None or session is None or not session.is_active:
        return None
    if command.status in _CLOSED_COMMAND_STATUSES:
        return None
    since_sim_ms, since_wall = stalled_leg.last_progress(command, session)
    elapsed = stalled_leg.elapsed_ms(session.last_sim_time_ms, since_sim_ms)
    if not stalled_leg.is_overdue(kind, elapsed, waiting=waiting):
        return None
    return stalled_leg.no_result_fields(
        machine=item.name, tag=tag, role=role,
        order_id=assignment.operation.order.tos_order_id, container=container,
        elapsed=elapsed, since_sim_ms=since_sim_ms, since_wall=since_wall,
    )


def _equipment_kind(item):
    code = (item.equipment_type_code or "").upper()
    if code in QC_EQUIPMENT_TYPE_CODES:
        return KIND_QC
    if code == "RTG":
        return KIND_RTG
    return KIND_TT


def _handoff_context(item, operation):
    handoffs = list(operation.outgoing_handoffs.all()) + list(
        operation.incoming_handoffs.all(),
    )
    if not handoffs:
        return None, None, None
    pending = [row for row in handoffs if row.status == Handoff.PENDING]
    chosen = pending[0] if pending else handoffs[-1]
    if chosen.giver_equipment_id == item.pk:
        return chosen, Handoff.GIVER, chosen.receiver_equipment.name
    if chosen.receiver_equipment_id == item.pk:
        return chosen, Handoff.RECEIVER, chosen.giver_equipment.name
    return chosen, None, None


MALFORMED_POSITION_CODE = "malformed_position_code"


class MalformedPositionCodeError(ValidationError):
    """A stored ``source_payload`` or position code has the wrong JSON type.

    Raised instead of the old ``AttributeError`` (which made ``live.json``
    answer 500). The bad value is refused explicitly, never read as "no code".
    """

    def __init__(self, message):
        super().__init__(message, code=MALFORMED_POSITION_CODE)


def _payload_code(payload, key):
    """The stripped string ``payload[key]``, or ``None`` when it is missing or blank.

    A ``None`` payload is an empty one, as before. Any other non-object payload,
    or a value that is not a string (and not ``None``), raises
    ``MalformedPositionCodeError``.
    """
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise MalformedPositionCodeError(
            f"source_payload must be a JSON object, got {type(payload).__name__}."
        )
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise MalformedPositionCodeError(
            f"{key} must be a string, got {type(value).__name__}."
        )
    return value.strip() or None


def _destination_code(operation):
    if operation is None:
        return None
    return _payload_code(operation.source_payload, "destination_position_code")


def _transfer_place(handoff):
    """Incoming/outgoing transfer point: slot code if known, else lane code."""
    if handoff is None:
        return None
    # The giver's destination is the transfer slot (QC01-L1.01, BLOCK01-TL.01).
    # Do not use the receiver's destination: on the truck's quay trip that is
    # the yard transfer point, the wrong end of the journey.
    slot = _destination_code(getattr(handoff, "giver_operation", None))
    if slot:
        return slot
    payload = getattr(getattr(handoff, "receiver_operation", None), "source_payload", None)
    source = _payload_code(payload, "source_position_code")
    if source:
        return source
    return transfer_position_code(handoff) or None


def _action_place(operation, handoff, *, role, kind):
    if _is_stacking(kind, role, handoff) or _is_loaded_travel(kind, role, handoff, operation):
        return _destination_code(operation)
    if role in {Handoff.RECEIVER, Handoff.GIVER}:
        return _transfer_place(handoff) or (
            _destination_code(operation) if role == Handoff.GIVER else None
        )
    return _destination_code(operation)


def _is_waiting(command, handoff):
    """True only when a wait receipt exists and the hand-off is still pending."""
    if command is None or handoff is None or handoff.status != Handoff.PENDING:
        return False
    return any(
        receipt.event in WAIT_RECEIPT_EVENTS
        for receipt in command.result_receipts.all()
    )


def _is_stacking(kind, role, handoff):
    return (
        kind == KIND_RTG
        and role == Handoff.RECEIVER
        and handoff is not None
        and handoff.status == Handoff.TRANSFERRED
    )


def _is_loaded_travel(kind, role, handoff, operation):
    """True only in the G2 window: incoming transferred, no outgoing hand-off yet.

    After the QC→TT hand-off transfers and before the yard hand-off is
    created, ``_handoff_context`` still returns the completed receive, and
    the truck should read "Driving to {destination} with {box}". Once an
    outgoing hand-off exists, leave later wording on the transfer point it
    already used (QA m-1: after H2 transfers, do not move
    "Receiving … from QC01" onto BLOCK01-TL.01).
    """
    if not (
        kind == KIND_TT
        and role == Handoff.RECEIVER
        and handoff is not None
        and handoff.status == Handoff.TRANSFERRED
    ):
        return False
    return not list(operation.outgoing_handoffs.all())


def _action_copy(
    *,
    kind,
    command_type,
    started,
    waiting,
    stacking,
    loaded,
    container,
    place,
    dest_slot,
    partner,
    role,
):
    """Operator wording for tag and summary (POL-2 SME review)."""
    box = container or "the container"
    if waiting:
        where = f" at {place}" if place else ""
        if partner:
            return f"Waiting for {partner}{where}", TAG_WAITING
        return (f"Waiting{where}" if where else "Waiting"), TAG_WAITING

    if command_type == "qc_discharge":
        if not started:
            return f"Assigned to discharge {box}", TAG_ASSIGNED
        return f"Discharging {box} from the vessel", TAG_DISCHARGING
    if command_type == "qc_load":
        if not started:
            return f"Assigned to load {box}", TAG_ASSIGNED
        return f"Loading {box} onto the vessel", TAG_LOADING
    if command_type == "assign_handoff":
        if role == Handoff.GIVER and partner:
            where = f" at {place}" if place else ""
            return f"Handing over {box} to {partner}{where}", TAG_HANDOFF
        if role == Handoff.RECEIVER and partner:
            where = f" at {place}" if place else ""
            return f"Receiving {box} from {partner}{where}", TAG_HANDOFF
        return f"Hand-off: {box}", TAG_HANDOFF

    if kind == KIND_RTG:
        if stacking:
            slot = dest_slot or place
            if slot:
                return f"Stacking {box} in {slot}", TAG_STACKING
            return f"Stacking {box}", TAG_STACKING
        if role == Handoff.RECEIVER and partner:
            destination = f" to {place}" if place else ""
            return (
                f"Moving{destination} to receive {box} from {partner}",
                TAG_MOVING,
            )
        if place:
            return f"Moving to {place}", TAG_MOVING
        if partner:
            return f"Assigned to collect {box} from {partner}", TAG_ASSIGNED
        if not started:
            return f"Assigned to collect {box}", TAG_ASSIGNED
        return _working_line(box, place)

    if loaded:
        if place:
            return f"Driving to {place} with {box}", TAG_DRIVING
        return f"Driving with {box}", TAG_DRIVING

    if role == Handoff.RECEIVER and partner:
        destination = f" to {place}" if place else ""
        return (
            f"Driving{destination} to receive {box} from {partner}",
            TAG_DRIVING,
        )
    if role == Handoff.GIVER and partner:
        destination = f" to {place}" if place else ""
        return (
            f"Driving{destination} to hand over {box} to {partner}",
            TAG_DRIVING,
        )
    if place and container:
        return f"Driving to {place} with {box}", TAG_DRIVING
    if place:
        return f"Driving to {place}", TAG_DRIVING
    if not started:
        if partner:
            return f"Assigned to collect {box} from {partner}", TAG_ASSIGNED
        return f"Assigned to collect {box}", TAG_ASSIGNED
    return _working_line(box, place)


def _working_line(box, place):
    """Last-resort wording. Never include raw command names."""
    if place:
        return f"Working on {box} to {place}", TAG_WORKING
    return f"Working on {box}", TAG_WORKING


def _action_fields(
    *,
    status,
    summary,
    tag,
    order_id=None,
    container_number=None,
    step_number=None,
    total_steps=None,
    handoff_partner=None,
    handoff_role=None,
    started_at=None,
    command_type=None,
    command_status=None,
    idle_since=None,
    no_result=None,
):
    return {
        "status": status,
        "summary": summary,
        "tag": tag,
        "order_id": order_id,
        "container_number": container_number,
        "step_number": step_number,
        "total_steps": total_steps,
        "handoff_partner": handoff_partner,
        "handoff_role": handoff_role,
        "started_at": started_at,
        "command_type": command_type,
        "command_status": command_status,
        "idle_since": idle_since,
        # OT-1 (b): additive, always present (all null / false when not overdue).
        **(no_result or stalled_leg.NO_RESULT_OFF),
    }


def _etag_for(equipment):
    canonical = json.dumps(equipment, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f'"{digest}"'


def _normalize_etag(value):
    text = value.strip()
    if text.startswith("W/") or text.startswith("w/"):
        text = text[2:].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        text = text[1:-1]
    return text
