import contextvars
from contextlib import contextmanager

from django.utils import timezone

from execution.models import OutboxEvent
from execution.services.reset_epoch import stamp as stamp_reset_epoch
from execution.uns import execution_event_topic

# Slice 0 (K12): ``Sim/TimeMs`` of the Godot result being applied, or None
# outside the Sparkplug result path (dispatch, operator API).
_source_sim_time_ms = contextvars.ContextVar("source_sim_time_ms", default=None)


def plain_int_or_none(value):
    """``value`` if it is a plain int (never bool), else None."""
    return value if type(value) is int else None


@contextmanager
def source_sim_time(sim_time_ms):
    """Stamp execution events queued inside the block with ``sim_time_ms``.

    ``leg_dispatched`` is never stamped: it is OES's own dispatch, not a result.
    """
    token = _source_sim_time_ms.set(plain_int_or_none(sim_time_ms))
    try:
        yield
    finally:
        _source_sim_time_ms.reset(token)


def queue_execution_event(
    order, event, *, operation=None, equipment=None, extra=None,
    occurred_at=None, event_id=None,
):
    """Queue one ``scms.execution.event.v1`` business event.

    ``occurred_at`` is the event time (contract §2.1, from ``Event/TimeMs``)
    when the caller knows it; ``event_id`` lets a caller make the event id
    deterministic (``container_transferred`` uses uuid5 of the HandoffId).
    """
    data = {
        "event": event,
        "order_id": order.tos_order_id,
        "occurred_at": (occurred_at or timezone.now()).isoformat(),
    }
    if operation:
        data["leg_id"] = operation.tos_leg_id
    if equipment:
        data["che_id"] = equipment.tos_che_id
        # D-015: the CHE id people see is its name (QC01); the numeric
        # che_id stays for MiniTOS resolution.
        if equipment.name:
            data["che_name"] = equipment.name
    if extra:
        data.update(extra)
    identity = {"event_id": event_id} if event_id else {}
    payload = {
        "schema": "scms.execution.event.v1",
        "event_id": None,
        "enterprise": {
            "id": str(order.site.enterprise.source_id),
            "code": order.site.enterprise.code,
            "name": order.site.enterprise.name,
        },
        "site": {
            "id": str(order.site.source_id),
            "code": order.site.code,
            "name": order.site.name,
            "source_location_id": order.site.source_location_id,
            "configuration_revision": order.site.source_revision,
        },
        # B3: MiniTOS apply_execution_message reads terminal.id (its Location pk).
        "terminal": {
            "id": order.site.source_location_id,
            "code": order.site.code,
        },
        "data": data,
    }
    sim_time_ms = _source_sim_time_ms.get()
    if sim_time_ms is not None and event != "leg_dispatched":
        payload["source_sim_time_ms"] = sim_time_ms
    # QA M2: fence the envelope to the current scenario run (no-op outside one).
    stamp_reset_epoch(payload)
    return OutboxEvent.objects.create(
        **identity,
        topic=execution_event_topic(order.site, order.tos_order_id),
        schema="scms.execution.event.v1",
        payload=payload,
        qos=1,
    )


def finalize_outbox_event(event):
    event.payload["event_id"] = str(event.event_id)
    event.save(update_fields=["payload"])
    return event
