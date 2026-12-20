"""Local unit and integration test fixtures for Slice 1 (Historian v1).

Matches the agreed Slice 0 contract (scms.equipment.state_changed.v1 and
top-level source_sim_time_ms on scms.execution.event.v1) without stacking on
the Slice 0 branch.
"""
from __future__ import annotations

import json


ENTERPRISE = {
    "id": "0a0a0a0a-0000-4000-8000-000000000001",
    "code": "enterprise-a",
    "name": "Enterprise A",
}
SITE = {
    "id": "0b0b0b0b-0000-4000-8000-000000000002",
    "code": "site-a",
    "name": "Site A",
    "source_location_id": 1,
    "configuration_revision": 1,
}
TERMINAL = {"id": 1, "code": "site-a"}


def make_order_released(
    *,
    event_id: str = "11111111-1111-4111-8111-111111111101",
    order_id: int = 41,
    container_visit_id: int = 101,
    carrier_visit_ids: list[int] | None = None,
    occurred_at: str = "2026-12-18T10:00:00+00:00",
    reset_epoch: str | None = "20261218T100000Z-aaaa1111",
) -> tuple[str, bytes]:
    payload: dict = {
        "schema": "scms.order.released.v1",
        "event_id": event_id,
        "occurred_at": occurred_at,
        "enterprise": ENTERPRISE,
        "site": SITE,
        "terminal": TERMINAL,
        "data": {
            "order": {
                "id": order_id,
                "status": "RELEASED",
                "priority": 1,
                "container_number": container_visit_id,
                "container_unit_number": "QZXU1234568",
                "from_position": 10,
                "to_position": 20,
                "released_at": occurred_at,
                "carrier_visit_ids": [1] if carrier_visit_ids is None else carrier_visit_ids,
            },
            "legs": [
                {"id": order_id * 100 + 1, "sequence": 1, "leg_kind": "QC_DISCHARGE"},
            ],
        },
    }
    if reset_epoch is not None:
        payload["reset_epoch"] = reset_epoch
    topic = f"scms/v2/enterprise-a/site-a/tos/orders/{order_id}/released"
    return topic, json.dumps(payload).encode("utf-8")


def make_carrier_visit_status(
    *,
    event_id: str = "11111111-1111-4111-8111-111111111102",
    carrier_visit_id: int = 1,
    to_status: str = "In Operation",
    from_status: str = "Arrived",
    revision: int = 2,
    sim_time_ms: int | None = 100000,
    occurred_at: str = "2026-12-18T10:00:01+00:00",
    reset_epoch: str | None = "20261218T100000Z-aaaa1111",
) -> tuple[str, bytes]:
    payload: dict = {
        "schema": "scms.visit.status_changed.v1",
        "event_id": event_id,
        "occurred_at": occurred_at,
        "enterprise": ENTERPRISE,
        "site": SITE,
        "terminal": TERMINAL,
        "aggregate": {
            "type": "carrier_visit",
            "id": carrier_visit_id,
            "revision": revision,
        },
        "correlation_id": "corr-1",
        "causation_id": "cause-1",
        "data": {
            "entity_type": "carrier_visit",
            "entity_id": carrier_visit_id,
            "entity_code": f"V{carrier_visit_id:03d}",
            "from_status": from_status,
            "to_status": to_status,
            "sim_time_ms": sim_time_ms,
            "source": "tos.admin",
        },
    }
    if reset_epoch is not None:
        payload["reset_epoch"] = reset_epoch
    topic = f"scms/v2/enterprise-a/site-a/tos/carrier-visits/{carrier_visit_id}/status-changed"
    return topic, json.dumps(payload).encode("utf-8")


def make_container_visit_status(
    *,
    event_id: str = "11111111-1111-4111-8111-111111111103",
    container_visit_id: int = 101,
    ib_carrier_id: int = 1,
    to_status: str = "InYard",
    from_status: str = "OnEquipment",
    revision: int = 3,
    sim_time_ms: int | None = 120000,
    occurred_at: str = "2026-12-18T10:00:20+00:00",
    reset_epoch: str | None = "20261218T100000Z-aaaa1111",
) -> tuple[str, bytes]:
    payload: dict = {
        "schema": "scms.visit.status_changed.v1",
        "event_id": event_id,
        "occurred_at": occurred_at,
        "enterprise": ENTERPRISE,
        "site": SITE,
        "terminal": TERMINAL,
        "aggregate": {
            "type": "container_visit",
            "id": container_visit_id,
            "revision": revision,
        },
        "correlation_id": "corr-1",
        "causation_id": "cause-2",
        "data": {
            "entity_type": "container_visit",
            "entity_id": container_visit_id,
            "entity_code": f"QZXU{container_visit_id:07d}",
            "from_status": from_status,
            "to_status": to_status,
            "sim_time_ms": sim_time_ms,
            "source": "oes.execution",
            "container_visit": {
                "container_number": f"QZXU{container_visit_id:07d}",
                "category": "I",
                "ib_carrier": {
                    "id": ib_carrier_id,
                    "name": f"V{ib_carrier_id:03d}",
                    "visit_type": "Vessel",
                },
                "ob_carrier": None,
            },
        },
    }
    if reset_epoch is not None:
        payload["reset_epoch"] = reset_epoch
    topic = f"scms/v2/enterprise-a/site-a/tos/container-visits/{container_visit_id}/status-changed"
    return topic, json.dumps(payload).encode("utf-8")


def make_execution_event(
    *,
    event_id: str = "11111111-1111-4111-8111-111111111104",
    order_id: int = 41,
    leg_id: int = 4101,
    che_id: int = 17,
    che_name: str = "QC01",
    container_visit_id: int = 101,
    event_name: str = "container_picked_up",
    source_sim_time_ms: int | None = 105000,
    occurred_at: str = "2026-12-18T10:00:05+00:00",
    reset_epoch: str | None = "20261218T100000Z-aaaa1111",
) -> tuple[str, bytes]:
    payload: dict = {
        "schema": "scms.execution.event.v1",
        "event_id": event_id,
        "enterprise": ENTERPRISE,
        "site": SITE,
        "terminal": TERMINAL,
        "data": {
            "order_id": order_id,
            "leg_id": leg_id,
            "che_id": che_id,
            "che_name": che_name,
            "container_visit_id": container_visit_id,
            "event": event_name,
            "occurred_at": occurred_at,
        },
    }
    if source_sim_time_ms is not None:
        payload["source_sim_time_ms"] = source_sim_time_ms
    if reset_epoch is not None:
        payload["reset_epoch"] = reset_epoch
    topic = f"scms/v2/enterprise-a/site-a/oes/orders/{order_id}/execution"
    return topic, json.dumps(payload).encode("utf-8")


def make_equipment_state_changed(
    *,
    event_id: str = "11111111-1111-4111-8111-111111111105",
    che_id: int = 17,
    che_name: str = "QC01",
    previous_state: str = "idle",
    state: str = "holding",
    sim_time_ms: int | None = 105000,
    event_seq: int | None = 1,
    result_id: str = "22222222-2222-4222-8222-222222222201",
    command_id: str = "33333333-3333-4333-8333-333333333301",
    order_id: int | None = 41,
    leg_id: int | None = 4101,
    session_id: str | None = "44444444-4444-4444-8444-444444444401",
    occurred_at: str = "2026-12-18T10:00:05+00:00",
    reset_epoch: str | None = "20261218T100000Z-aaaa1111",
) -> tuple[str, bytes]:
    data: dict = {
        "che_id": che_id,
        "che_name": che_name,
        "previous_state": previous_state,
        "state": state,
        "sim_time_ms": sim_time_ms,
        "event_seq": event_seq,
        "result_id": result_id,
        "command_id": command_id,
        "session_id": session_id,
        "occurred_at": occurred_at,
    }
    if order_id is not None:
        data["order_id"] = order_id
    if leg_id is not None:
        data["leg_id"] = leg_id
    payload: dict = {
        "schema": "scms.equipment.state_changed.v1",
        "event_id": event_id,
        "enterprise": ENTERPRISE,
        "site": SITE,
        "terminal": TERMINAL,
        "data": data,
    }
    if reset_epoch is not None:
        payload["reset_epoch"] = reset_epoch
    topic = f"scms/v2/enterprise-a/site-a/oes/equipment/{che_id}/state-changed"
    return topic, json.dumps(payload).encode("utf-8")


def make_site_configuration_published(
    *,
    event_id: str = "11111111-1111-4111-8111-111111111106",
    configuration_revision: int = 3,
    reset_epoch: str | None = "20261218T100000Z-aaaa1111",
) -> tuple[str, bytes]:
    """Mirror of MiniTOS site_sync.publish_site_configuration() outbox payload."""
    payload: dict = {
        "schema": "scms.site.configuration.published.v1",
        "event_id": event_id,
        "occurred_at": "2026-12-18T10:00:06+00:00",
        "enterprise": ENTERPRISE,
        "site": SITE,
        "data": {
            "configuration_revision": configuration_revision,
            "layout_version_id": 7,
            "lifecycle_status": "published",
            "simulation_enabled": True,
            "snapshot_schema": "scms.site.execution_snapshot.v1",
            "snapshot_checksum": "0" * 64,
        },
    }
    if reset_epoch is not None:
        payload["reset_epoch"] = reset_epoch
    topic = "scms/v2/enterprise-a/site-a/tos/configuration/published"
    return topic, json.dumps(payload).encode("utf-8")
