"""Slice 0 (K12): per-CHE equipment-state transitions on the UNS.

Godot reports a CHE's ``Work/State`` on its command results (Sparkplug DDATA /
NDATA). OES keeps the last reported state per CHE in ``EquipmentState.work_state``
and, for every accepted ``CommandResultReceipt`` whose ``Work/State`` is present,
non-empty and different from the tracked state, queues one
``scms.equipment.state_changed.v1`` outbox row in the same transaction as the
receipt. The value is passed through unchanged. A missing or empty
``Work/State`` is no state change and never clears the tracked state.

Informational results record Work/State only while the command is open. If the
command was already closed (complete, failed or cancelled) when an
informational result arrived, the receipt stays informational and is not
rejected, but its Work/State is ignored and no state-changed event is queued.
Rejected and duplicate receipts never reach this module. NBIRTH resets every CHE of the
site to ``idle`` (see ``reset_work_states``).

Topic: ``scms/v2/{enterprise}/{site}/oes/equipment/{che_id}/state-changed``.
"""

from django.utils import timezone

from execution.models import EquipmentState, OutboxEvent
from execution.services.dispatch import event_time
from execution.services.events import finalize_outbox_event, plain_int_or_none
from execution.services.reset_epoch import stamp as stamp_reset_epoch
from execution.uns import equipment_state_topic

SCHEMA = "scms.equipment.state_changed.v1"
IDLE = "idle"
WORK_STATE_METRIC = "Work/State"


def reported_work_state(metrics):
    """The result's ``Work/State`` if it is a non-empty string, else None."""
    value = metrics.get(WORK_STATE_METRIC)
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def reset_work_states(site):
    """NBIRTH: every CHE of the site restarts ``idle`` (D-014/D-016)."""
    return EquipmentState.objects.filter(site=site).update(work_state=IDLE)


def record_work_state(receipt, command, metrics, session=None):
    """Track the accepted receipt's ``Work/State``; queue an event on a change."""
    state = reported_work_state(metrics)
    if state is None:
        return None
    assignment = command.assignment
    equipment = EquipmentState.objects.select_for_update().get(pk=assignment.equipment_id)
    previous = equipment.work_state
    if state == previous:
        return None
    equipment.work_state = state
    equipment.save(update_fields=["work_state"])

    operation = assignment.operation
    order = operation.order
    site = equipment.site
    session = session or receipt.simulation_session
    occurred_at = event_time(_optional_metric_int(metrics, "Event/TimeMs")) or timezone.now()
    data = {
        "che_id": equipment.tos_che_id,
        "previous_state": previous,
        "state": state,
        "sim_time_ms": plain_int_or_none(receipt.sim_time_ms),
        "event_seq": plain_int_or_none(receipt.event_seq),
        "result_id": str(receipt.result_id),
        "command_id": str(command.pk),
        "session_id": str(session.pk) if session is not None else None,
        "occurred_at": occurred_at.isoformat(),
    }
    if equipment.name:
        data["che_name"] = equipment.name
    if order is not None:
        data["order_id"] = order.tos_order_id
        data["leg_id"] = operation.tos_leg_id
    payload = {
        "schema": SCHEMA,
        "event_id": None,
        "enterprise": {
            "id": str(site.enterprise.source_id),
            "code": site.enterprise.code,
            "name": site.enterprise.name,
        },
        "site": {
            "id": str(site.source_id),
            "code": site.code,
            "name": site.name,
            "source_location_id": site.source_location_id,
            "configuration_revision": site.source_revision,
        },
        "terminal": {
            "id": site.source_location_id,
            "code": site.code,
        },
        "data": data,
    }
    stamp_reset_epoch(payload)
    event = OutboxEvent.objects.create(
        topic=equipment_state_topic(site, equipment.tos_che_id),
        schema=SCHEMA,
        payload=payload,
        qos=1,
    )
    return finalize_outbox_event(event)


def _optional_metric_int(metrics, name):
    value = metrics.get(name)
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
