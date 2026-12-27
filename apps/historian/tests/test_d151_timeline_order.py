"""D-151 finding 15: Historian visit timeline places events without sim time in order."""
from __future__ import annotations

import json
import os
import sys
import unittest
import uuid
from datetime import datetime
from pathlib import Path

import psycopg

REPO_ROOT = Path(__file__).resolve().parents[3]
HISTORIAN_ROOT = REPO_ROOT / "apps" / "historian"
for _p in (str(REPO_ROOT), str(HISTORIAN_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

TEST_DB_URL = os.environ.get("HISTORIAN_TEST_DATABASE_URL", "")
EPOCH = "20261226T194925Z-d1510001"


def _insert(conn, *, occurred_at, schema, sim_time_ms=None, order_id=None, leg_id=None, che_id=None,
            container_visit_id=None, carrier_visit_ids=None, entity_type=None, entity_id=None,
            revision=None, event_name=None, payload=None):
    conn.execute(
        """
        INSERT INTO uns_event
          (occurred_at, reset_epoch, event_id, schema, topic, enterprise_code, site_code,
           order_id, leg_id, che_id, container_visit_id, carrier_visit_ids,
           entity_type, entity_id, revision, event_name, sim_time_ms, payload)
        VALUES (%s, %s, %s, %s, 'scms/v2/t', 'enterprise-a', 'site-a', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        """,
        (
            datetime.fromisoformat(occurred_at), EPOCH, str(uuid.uuid4()), schema,
            order_id, leg_id, che_id, container_visit_id, carrier_visit_ids,
            entity_type, entity_id, revision, event_name, sim_time_ms, json.dumps(payload or {}),
        ),
    )


def _cvisit(conn, box, status, revision, sim, occ):
    _insert(conn, occurred_at=occ, schema="scms.visit.status_changed.v1", entity_type="container_visit",
            entity_id=box, container_visit_id=box, revision=revision, event_name=status, sim_time_ms=sim,
            payload={"data": {"container_visit": {"ib_carrier": {"id": 1, "name": "V001"}}}})


@unittest.skipUnless(TEST_DB_URL, "Set HISTORIAN_TEST_DATABASE_URL to run PostgreSQL integration tests")
class HistorianD151TimelineOrderTests(unittest.TestCase):
    def setUp(self):
        from historian.schema import apply_migrations

        self.conn = psycopg.connect(TEST_DB_URL, autocommit=True)
        for tbl in ("che_state_transition", "uns_event", "uns_raw", "historian_inbox"):
            self.conn.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE")
        apply_migrations(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_events_without_sim_time_are_placed_by_wall_clock_position(self):
        from historian.timeline import query_visit_timeline

        c = self.conn
        c.execute(
            "INSERT INTO uns_raw (received_at, reset_epoch, topic, schema, dedup_key, payload_bytes, retained, validation_status)"
            " VALUES (now(), %s, 'scms/v2/enterprise-a/site-a/tos/x', 'scms.visit.status_changed.v1', %s, %s, false, 'ok')",
            (EPOCH, str(uuid.uuid4()), b"{}"),
        )
        _insert(c, occurred_at="2026-12-26T19:49:55.910+00:00", schema="scms.visit.status_changed.v1",
                entity_type="carrier_visit", entity_id=1, revision=1, event_name="Arrived")
        _cvisit(c, 20, "Preadvised", 1, None, "2026-12-26T19:49:56.015+00:00")
        _insert(c, occurred_at="2026-12-27T13:44:10.770+00:00", schema="scms.visit.status_changed.v1",
                entity_type="carrier_visit", entity_id=1, revision=2, event_name="InOperation")
        _insert(c, occurred_at="2026-12-27T13:44:16.588+00:00", schema="scms.order.released.v1", order_id=1,
                container_visit_id=20, carrier_visit_ids=[1], event_name="released")
        _insert(c, occurred_at="2026-12-27T13:44:41.880+00:00", schema="scms.execution.event.v1", order_id=1,
                leg_id=11, che_id=1, container_visit_id=20, event_name="leg_dispatched")
        _insert(c, occurred_at="2026-10-25T17:49:49.400+00:00", schema="scms.execution.event.v1", order_id=1,
                leg_id=11, che_id=1, container_visit_id=20, event_name="leg_started", sim_time_ms=64189400)
        _insert(c, occurred_at="2026-10-25T17:50:15.500+00:00", schema="scms.execution.event.v1", order_id=1,
                leg_id=11, che_id=1, container_visit_id=20, event_name="container_picked_up", sim_time_ms=64215500)
        _cvisit(c, 20, "OnEquipment", 2, 64215500, "2026-12-27T13:45:10.503+00:00")
        _insert(c, occurred_at="2026-10-25T17:51:51.300+00:00", schema="scms.execution.event.v1", order_id=1,
                leg_id=13, che_id=6, container_visit_id=20, event_name="container_dropped", sim_time_ms=64311300)
        _cvisit(c, 20, "AtYard", 3, 64311300, "2026-12-27T13:46:46.374+00:00")
        _insert(c, occurred_at="2026-12-27T13:46:47.860+00:00", schema="scms.order.released.v1", order_id=11,
                container_visit_id=60, carrier_visit_ids=[1], event_name="released")
        _insert(c, occurred_at="2026-10-25T17:51:57.300+00:00", schema="scms.execution.event.v1", order_id=2,
                leg_id=21, che_id=1, container_visit_id=40, event_name="leg_started", sim_time_ms=64317300)
        _cvisit(c, 40, "OnEquipment", 2, 64317300, "2026-12-27T13:46:52.505+00:00")

        entries = query_visit_timeline(c, 1, reset_epoch=EPOCH)
        labels = [(e.kind, e.name, e.entity_id) for e in entries]
        self.assertEqual(labels, [
            ("visit_status", "Arrived", 1),
            ("visit_status", "Preadvised", 20),
            ("visit_status", "InOperation", 1),
            ("order_released", "released", 1),
            ("execution", "leg_dispatched", 1),
            ("execution", "leg_started", 1),
            ("execution", "container_picked_up", 1),
            ("visit_status", "OnEquipment", 20),
            ("execution", "container_dropped", 1),
            ("visit_status", "AtYard", 20),
            ("order_released", "released", 11),
            ("execution", "leg_started", 2),
            ("visit_status", "OnEquipment", 40),
        ])
        self.assertIsNone(entries[0].sim_time_ms)
