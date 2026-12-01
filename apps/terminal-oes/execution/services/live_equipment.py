"""POL-1: session-auth live equipment snapshot for the OES console.

``GET /equipment/live.json`` is a cheap poll for Flycatcher's POL-3 refresh.
The payload mirrors the flags, telemetry and stale rule the console already
renders, plus structured ``current_action`` fields that POL-2 / POL-3 can
show. Human wording is preliminary; Rabbid refines it in POL-2.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from datetime import timezone as datetime_timezone

from django.conf import settings
from django.db.models import Prefetch
from django.utils import timezone

from execution.models import (
    DispatchAssignment,
    EquipmentCommand,
    EquipmentState,
    Handoff,
)
from execution.services.dispatch import COMMAND_CANCEL, transfer_position_code

ACTIVE_ASSIGNMENT_STATES = frozenset({
    DispatchAssignment.ASSIGNED,
    DispatchAssignment.ACCEPTED,
    DispatchAssignment.EXECUTING,
})
FINISHED_ASSIGNMENT_STATES = frozenset({
    DispatchAssignment.COMPLETE,
    DispatchAssignment.FAILED,
    DispatchAssignment.CANCELLED,
})

# Preliminary tags (POL-2 will settle the operator wording).
TAG_IDLE = "Idle"
TAG_ASSIGNED = "Assigned"
TAG_DISCHARGING = "Hoisting"
TAG_LOADING = "Loading"
TAG_DRIVING = "Driving"
TAG_HANDOFF = "Hand-off"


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
    queryset = _equipment_queryset(site_id)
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


def _equipment_queryset(site_id=None):
    assignment_qs = DispatchAssignment.objects.select_related(
        "operation__order",
        "operation",
    ).prefetch_related(
        Prefetch(
            "commands",
            queryset=EquipmentCommand.objects.exclude(
                command_type=COMMAND_CANCEL,
            ).order_by("-created_at"),
        ),
        "operation__order__operations",
        Prefetch(
            "operation__outgoing_handoffs",
            queryset=Handoff.objects.select_related("receiver_equipment"),
        ),
        Prefetch(
            "operation__incoming_handoffs",
            queryset=Handoff.objects.select_related("giver_equipment"),
        ),
    ).order_by("-assigned_at")
    queryset = EquipmentState.objects.select_related(
        "site__enterprise", "simulation_session",
    ).prefetch_related(
        Prefetch("assignments", queryset=assignment_qs),
    ).order_by("site__enterprise__code", "site__code", "name")
    if site_id:
        queryset = queryset.filter(site_id=site_id)
    return queryset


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


def current_action_for(item):
    """Structured current action for one CHE, always a complete object."""
    assignments = list(item.assignments.all())
    active = next(
        (row for row in assignments if row.status in ACTIVE_ASSIGNMENT_STATES),
        None,
    )
    if active is None:
        return _idle_action(assignments)
    return _active_action(item, active)


def _idle_action(assignments):
    finished = next(
        (
            row for row in assignments
            if row.status in FINISHED_ASSIGNMENT_STATES and row.completed_at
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
    place = _action_place(operation, handoff)
    container = order.container_number or None
    command_type = command.command_type if command else None
    summary, tag = _action_copy(
        command_type=command_type,
        assignment_status=assignment.status,
        container=container,
        place=place,
        partner=partner,
        role=role,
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
    )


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


def _action_place(operation, handoff):
    payload = operation.source_payload or {}
    code = (payload.get("destination_position_code") or "").strip()
    if code:
        return code
    if handoff is not None:
        return transfer_position_code(handoff) or None
    return None


def _action_copy(*, command_type, assignment_status, container, place, partner, role):
    """Preliminary operator wording. POL-2 / Rabbid own the final phrases."""
    container = container or "container"
    if command_type == "qc_discharge":
        return f"Hoisting {container} off the vessel", TAG_DISCHARGING
    if command_type == "qc_load":
        return f"Lowering {container} onto the vessel", TAG_LOADING
    if command_type == "assign_handoff":
        if role == Handoff.GIVER and partner:
            where = f" at {place}" if place else ""
            return f"Handing {container} to {partner}{where}", TAG_HANDOFF
        if role == Handoff.RECEIVER and partner:
            where = f" at {place}" if place else ""
            return f"Receiving {container} from {partner}{where}", TAG_HANDOFF
        return f"Hand-off of {container}", TAG_HANDOFF
    if command_type == "execute_order_leg" or command_type is None:
        if role == Handoff.RECEIVER and partner:
            destination = f" to {place}" if place else ""
            return (
                f"Driving{destination} to receive {container} from {partner}",
                TAG_DRIVING,
            )
        if role == Handoff.GIVER and partner:
            destination = f" to {place}" if place else ""
            return (
                f"Driving{destination} to hand {container} to {partner}",
                TAG_DRIVING,
            )
        if place and container != "container":
            return f"Driving to {place} with {container}", TAG_DRIVING
        if place:
            return f"Driving to {place}", TAG_DRIVING
        if assignment_status == DispatchAssignment.ASSIGNED:
            return "Assigned", TAG_ASSIGNED
        return "Working", TAG_DRIVING
    if place:
        return f"{command_type} to {place}", command_type
    return command_type or "Working", command_type or TAG_ASSIGNED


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
