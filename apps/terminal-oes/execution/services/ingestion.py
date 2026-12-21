import re
import uuid
from datetime import timezone as datetime_timezone

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from execution.models import (
    CarrierVisitProjection, ExecutionOperation, ExecutionOrder, InboxEvent, SiteProjection,
)


def _timestamp(value, *, required=False):
    if value is None or value == "":
        if required:
            raise ValidationError("A timestamp is required.")
        return None
    if hasattr(value, "tzinfo"):
        parsed = value
    else:
        parsed = parse_datetime(str(value))
    if parsed is None:
        raise ValidationError(f"Invalid ISO-8601 timestamp: {value}")
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, datetime_timezone.utc)
    return parsed


CONTAINER_NUMBER_PATTERN = re.compile(r"^[A-Z]{3}[UJZ][0-9]{7}$")


def _container_number(source_order):
    """D-010: carry the ISO 6346 box number. OES checks the format only (R4.5)."""
    value = str(source_order.get("container_unit_number") or "").strip()
    if value and not CONTAINER_NUMBER_PATTERN.match(value):
        raise ValidationError(f"Invalid container number format: {value}")
    return value


def _event_id(payload):
    try:
        return uuid.UUID(str(payload["event_id"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValidationError("The event envelope requires a valid event_id UUID.") from exc


def _terminal(payload):
    terminal = payload.get("terminal") or {}
    try:
        return int(terminal["id"]), str(terminal["code"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValidationError("The event envelope requires terminal.id and terminal.code.") from exc


def _site(payload):
    site_payload = payload.get("site") or {}
    source_id = site_payload.get("id")
    if source_id:
        try:
            return SiteProjection.objects.get(source_id=uuid.UUID(str(source_id)))
        except (TypeError, ValueError, SiteProjection.DoesNotExist) as exc:
            raise ValidationError("The event references an unknown Site UUID.") from exc

    terminal_id, terminal_code = _terminal(payload)
    candidates = SiteProjection.objects.filter(source_location_id=terminal_id)
    exact = candidates.filter(code=terminal_code).first()
    if exact:
        return exact
    if candidates.count() == 1:
        return candidates.first()
    raise ValidationError(
        "A legacy terminal envelope cannot be resolved to exactly one Site projection."
    )


def _record_failure(event_id, topic, payload, exc):
    InboxEvent.objects.update_or_create(
        event_id=event_id,
        defaults={
            "topic": topic,
            "schema": payload.get("schema", ""),
            "payload": payload,
            "status": InboxEvent.FAILED,
            "error": str(exc),
            "processed_at": timezone.now(),
        },
    )


def ingest_released_order(topic, payload):
    event_id = _event_id(payload)
    existing = InboxEvent.objects.filter(event_id=event_id, status=InboxEvent.PROCESSED).first()
    if existing:
        order_id = (existing.payload.get("data") or {}).get("order", {}).get("id")
        return ExecutionOrder.objects.get(site=_site(existing.payload), tos_order_id=order_id)

    try:
        with transaction.atomic():
            site = _site(payload)
            data = payload.get("data") or {}
            source_order = data.get("order") or {}
            legs = data.get("legs") or []
            if payload.get("schema") != "scms.order.released.v1":
                raise ValidationError("Unsupported released-order schema.")
            if source_order.get("status") != ExecutionOrder.RELEASED:
                raise ValidationError("Only released TOS orders can enter the OES.")
            if not legs:
                raise ValidationError("A released order requires at least one operation.")

            order_id = int(source_order["id"])
            order, created = ExecutionOrder.objects.select_for_update().get_or_create(
                site=site,
                tos_order_id=order_id,
                defaults={
                    "released_at": _timestamp(source_order.get("released_at"), required=True),
                },
            )
            if order.status not in {ExecutionOrder.RELEASED, ExecutionOrder.PLANNED}:
                return order

            order.site = site
            order.status = ExecutionOrder.RELEASED
            order.priority = int(source_order.get("priority", 100))
            # Legacy key: "container_number" holds the MiniTOS ContainerVisit pk.
            order.container_visit_id = source_order.get("container_number")
            order.container_number = _container_number(source_order)
            order.from_position_id = source_order.get("from_position")
            order.to_position_id = source_order.get("to_position")
            order.released_at = _timestamp(source_order.get("released_at"), required=True)
            order.source_payload = source_order
            order.save()

            seen_sequences = set()
            for leg in legs:
                sequence = int(leg["sequence"])
                if sequence in seen_sequences:
                    raise ValidationError(f"Duplicate operation sequence {sequence}.")
                seen_sequences.add(sequence)
                ExecutionOperation.objects.update_or_create(
                    order=order,
                    tos_leg_id=int(leg["id"]),
                    defaults={
                        "sequence": sequence,
                        "kind": leg.get("leg_kind", ExecutionOperation.MOVE),
                        "status": ExecutionOperation.PLANNED,
                        "required_equipment_type_id": leg.get("equipment_type"),
                        "required_movement_mode": leg.get("movement_mode", ""),
                        "source_position_id": leg.get("start_position"),
                        "destination_position_id": leg.get("end_position"),
                        "source_inventory_position_id": leg.get("source_inventory_position_id"),
                        "destination_inventory_position_id": leg.get(
                            "destination_inventory_position_id"
                        ),
                        "source_latitude": leg.get("source_latitude"),
                        "source_longitude": leg.get("source_longitude"),
                        "destination_latitude": leg.get("destination_latitude"),
                        "destination_longitude": leg.get("destination_longitude"),
                        "planned_start": _timestamp(leg.get("planned_start")),
                        "planned_end": _timestamp(leg.get("planned_end")),
                        "source_payload": leg,
                    },
                )
            order.operations.exclude(sequence__in=seen_sequences).delete()
            InboxEvent.objects.update_or_create(
                event_id=event_id,
                defaults={
                    "topic": topic,
                    "schema": payload["schema"],
                    "payload": payload,
                    "status": InboxEvent.PROCESSED,
                    "error": "",
                    "processed_at": timezone.now(),
                },
            )
            # POL-13: with auto mode on, dispatch the new order after commit.
            from execution.services.auto_dispatch import schedule_auto_dispatch

            schedule_auto_dispatch(site.pk)
            return order
    except Exception as exc:
        _record_failure(event_id, topic, payload, exc)
        raise


VISIT_STATUS_SCHEMA = "scms.visit.status_changed.v1"
CARRIER_VISIT = "carrier_visit"


def ingest_visit_status_changed(topic, payload):
    """D-127: keep the latest status of a MiniTOS carrier visit.

    Container-visit events (same schema) are ignored and return None. Idempotent
    on ``event_id``; an event with an older ``aggregate.revision`` than the stored
    one (a late or replayed event) does not move the status back.
    """
    data = payload.get("data") or {}
    if data.get("entity_type") != CARRIER_VISIT:
        return None
    event_id = _event_id(payload)
    if InboxEvent.objects.filter(event_id=event_id, status=InboxEvent.PROCESSED).exists():
        return CarrierVisitProjection.objects.filter(
            site=_site(payload), source_visit_id=int(data["entity_id"]),
        ).first()
    try:
        with transaction.atomic():
            if payload.get("schema") != VISIT_STATUS_SCHEMA:
                raise ValidationError("Unsupported visit status schema.")
            site = _site(payload)
            try:
                visit_id = int(data["entity_id"])
                status = str(data["to_status"])
                revision = int((payload.get("aggregate") or {}).get("revision") or 0)
            except (KeyError, TypeError, ValueError) as exc:
                raise ValidationError(
                    "A carrier visit status event requires data.entity_id and data.to_status."
                ) from exc
            projection, created = CarrierVisitProjection.objects.select_for_update().get_or_create(
                site=site, source_visit_id=visit_id,
                defaults={"status": status, "revision": revision},
            )
            if not created and revision >= projection.revision:
                projection.status = status
                projection.revision = revision
                projection.save(update_fields=["status", "revision", "updated_at"])
            InboxEvent.objects.update_or_create(
                event_id=event_id,
                defaults={
                    "topic": topic,
                    "schema": payload["schema"],
                    "payload": payload,
                    "status": InboxEvent.PROCESSED,
                    "error": "",
                    "processed_at": timezone.now(),
                },
            )
            # The stored status, not the event's: a stale In Operation event that
            # the revision guard rejected leaves a closed visit closed and must
            # not schedule a sweep (#171 QA n-2).
            if projection.status == CarrierVisitProjection.IN_OPERATION:
                # D-131 (D-127 Q2 C): orders released early are held until the
                # visit is In Operation; sweep them once it is (no-op while
                # auto mode is off).
                from execution.services.auto_dispatch import schedule_auto_dispatch
                schedule_auto_dispatch(site.pk)
            return projection
    except Exception as exc:
        _record_failure(event_id, topic, payload, exc)
        raise

