"""D-151 walkthrough fixes: yard dwell counts AtYard; timeline events without sim time are placed in order.

Regression tests for findings 8 and 15 of the live walkthrough on 6152e42.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, skipUnlessDBFeature

from execution.services.analytics_kpis import compute_visit_kpis, query_visit_timeline_payload
from execution.test_d134_analytics_api import HISTORIAN_TEST_DDL, _insert_raw

EPOCH = "20261226T194925Z-d1510001"


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _insert(cur, *, occurred_at, schema, sim_time_ms=None, order_id=None, leg_id=None, che_id=None,
            container_visit_id=None, carrier_visit_ids=None, entity_type=None, entity_id=None,
            revision=None, event_name=None, payload=None):
    cur.execute(
        """
        INSERT INTO uns_event
          (occurred_at, reset_epoch, event_id, schema, topic, enterprise_code, site_code,
           order_id, leg_id, che_id, container_visit_id, carrier_visit_ids,
           entity_type, entity_id, revision, event_name, sim_time_ms, payload)
        VALUES (%s, %s, %s, %s, 'scms/v2/t', 'enterprise-a', 'site-a', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        """,
        (
            _dt(occurred_at), EPOCH, str(uuid.uuid4()), schema,
            order_id, leg_id, che_id, container_visit_id, carrier_visit_ids,
            entity_type, entity_id, revision, event_name, sim_time_ms,
            json.dumps(payload or {}),
        ),
    )


def _cvisit_status(cur, *, box, status, revision, sim_time_ms, occurred_at, visit=1):
    _insert(
        cur, occurred_at=occurred_at, schema="scms.visit.status_changed.v1",
        entity_type="container_visit", entity_id=box, container_visit_id=box,
        revision=revision, event_name=status, sim_time_ms=sim_time_ms,
        payload={"data": {"container_visit": {"ib_carrier": {"id": visit, "name": "V001"}}}},
    )


def _carrier_status(cur, *, status, sim_time_ms, occurred_at, visit=1, revision=1):
    _insert(
        cur, occurred_at=occurred_at, schema="scms.visit.status_changed.v1",
        entity_type="carrier_visit", entity_id=visit, revision=revision,
        event_name=status, sim_time_ms=sim_time_ms,
        payload={"data": {"entity_code": "V001"}},
    )


def _released(cur, *, order_id, box, occurred_at, sim_time_ms=None, visit=1):
    _insert(
        cur, occurred_at=occurred_at, schema="scms.order.released.v1",
        order_id=order_id, container_visit_id=box, carrier_visit_ids=[visit],
        event_name="released", sim_time_ms=sim_time_ms,
        payload={"data": {"order": {"id": order_id, "carrier_visit_ids": [visit]}, "legs": []}},
    )


def _exec(cur, *, order_id, leg_id, che_id, box, name, sim_time_ms, occurred_at):
    _insert(
        cur, occurred_at=occurred_at, schema="scms.execution.event.v1",
        order_id=order_id, leg_id=leg_id, che_id=che_id, container_visit_id=box,
        event_name=name, sim_time_ms=sim_time_ms,
        payload={"data": {"event": name}},
    )


@skipUnlessDBFeature("has_select_for_update")
class D151YardDwellAtYardTests(TestCase):
    """Finding 8: dwell showed '0 in yard' because it looked for 'InYard', but boxes are 'AtYard'."""

    def setUp(self):
        self.schema_name = f"hist_d151_{uuid.uuid4().hex[:12]}"
        with connection.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{self.schema_name}"')
            cur.execute(f'SET LOCAL search_path TO "{self.schema_name}", public')
            cur.execute(HISTORIAN_TEST_DDL)
        self.user = get_user_model().objects.create_user(username="ops_d151", password="pw")

    def _seed_epoch(self, cur):
        _insert_raw(cur, epoch=EPOCH, sec=1)
        _carrier_status(cur, status="InOperation", sim_time_ms=None, occurred_at="2026-12-27T13:44:10+00:00")

    def test_boxes_whose_latest_status_is_atyard_count_for_dwell(self):
        with connection.cursor() as cur:
            self._seed_epoch(cur)
            # Box 20 grounded at sim 160000 and still AtYard; box 40 grounded at 180000 and still AtYard.
            _cvisit_status(cur, box=20, status="OnEquipment", revision=1, sim_time_ms=120000,
                           occurred_at="2026-12-27T13:45:10+00:00")
            _cvisit_status(cur, box=20, status="AtYard", revision=2, sim_time_ms=160000,
                           occurred_at="2026-12-27T13:46:46+00:00")
            _cvisit_status(cur, box=40, status="AtYard", revision=1, sim_time_ms=180000,
                           occurred_at="2026-12-27T13:47:53+00:00")
            # Box 60 was grounded, then picked up again: no longer in the yard.
            _cvisit_status(cur, box=60, status="AtYard", revision=1, sim_time_ms=150000,
                           occurred_at="2026-12-27T13:45:00+00:00")
            _cvisit_status(cur, box=60, status="OnEquipment", revision=2, sim_time_ms=200000,
                           occurred_at="2026-12-27T13:50:48+00:00")
        payload, _ = compute_visit_kpis(connection, 1)
        comp = payload["companions"]
        self.assertEqual(payload["meta"]["period"]["end_sim_ms"], 200000)
        self.assertEqual(comp["dwell_so_far_count"], 2)
        # (200000-160000 + 200000-180000) / 2 = 30000 ms
        self.assertAlmostEqual(comp["dwell_so_far_s"], 30.0, places=2)

    def test_legacy_inyard_status_still_counts(self):
        with connection.cursor() as cur:
            self._seed_epoch(cur)
            _cvisit_status(cur, box=101, status="InYard", revision=1, sim_time_ms=160000,
                           occurred_at="2026-12-27T13:46:46+00:00")
            _cvisit_status(cur, box=102, status="OnEquipment", revision=1, sim_time_ms=200000,
                           occurred_at="2026-12-27T13:50:48+00:00")
        comp = compute_visit_kpis(connection, 1)[0]["companions"]
        self.assertEqual(comp["dwell_so_far_count"], 1)
        self.assertAlmostEqual(comp["dwell_so_far_s"], 40.0, places=2)


@skipUnlessDBFeature("has_select_for_update")
class D151TimelineNoSimTimeOrderTests(TestCase):
    """Finding 15: status, release and leg_dispatched events carry no sim time and sank to the bottom."""

    def setUp(self):
        self.schema_name = f"hist_d151_{uuid.uuid4().hex[:12]}"
        with connection.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{self.schema_name}"')
            cur.execute(f'SET LOCAL search_path TO "{self.schema_name}", public')
            cur.execute(HISTORIAN_TEST_DDL)

    def _seed_live_like_visit(self, cur):
        """Mixed clocks as on the live server: execution events carry sim-clock occurred_at
        (scenario date), MiniTOS status/release events carry wall-clock occurred_at."""
        _insert_raw(cur, epoch=EPOCH, sec=1)
        _carrier_status(cur, status="Arrived", sim_time_ms=None, occurred_at="2026-12-26T19:49:55.910+00:00")
        _cvisit_status(cur, box=20, status="Preadvised", revision=1, sim_time_ms=None,
                       occurred_at="2026-12-26T19:49:56.015+00:00")
        _carrier_status(cur, status="InOperation", sim_time_ms=None, revision=2,
                        occurred_at="2026-12-27T13:44:10.770+00:00")
        _released(cur, order_id=1, box=20, occurred_at="2026-12-27T13:44:16.588+00:00")
        _exec(cur, order_id=1, leg_id=11, che_id=1, box=20, name="leg_dispatched", sim_time_ms=None,
              occurred_at="2026-12-27T13:44:41.880+00:00")
        _exec(cur, order_id=1, leg_id=11, che_id=1, box=20, name="leg_started", sim_time_ms=64189400,
              occurred_at="2026-10-25T17:49:49.400+00:00")
        _exec(cur, order_id=1, leg_id=11, che_id=1, box=20, name="container_picked_up", sim_time_ms=64215500,
              occurred_at="2026-10-25T17:50:15.500+00:00")
        _cvisit_status(cur, box=20, status="OnEquipment", revision=2, sim_time_ms=64215500,
                       occurred_at="2026-12-27T13:45:10.503+00:00")
        _exec(cur, order_id=1, leg_id=13, che_id=6, box=20, name="container_dropped", sim_time_ms=64311300,
              occurred_at="2026-10-25T17:51:51.300+00:00")
        _cvisit_status(cur, box=20, status="AtYard", revision=3, sim_time_ms=64311300,
                       occurred_at="2026-12-27T13:46:46.374+00:00")
        # Rolling top-up release after box 20 was grounded.
        _released(cur, order_id=11, box=60, occurred_at="2026-12-27T13:46:47.860+00:00")
        _exec(cur, order_id=2, leg_id=21, che_id=1, box=40, name="leg_started", sim_time_ms=64317300,
              occurred_at="2026-10-25T17:51:57.300+00:00")
        _cvisit_status(cur, box=40, status="OnEquipment", revision=2, sim_time_ms=64317300,
                       occurred_at="2026-12-27T13:46:52.505+00:00")

    @staticmethod
    def _labels(entries):
        return [(e["kind"], e["name"], e["entity_id"]) for e in entries]

    def test_events_without_sim_time_are_placed_by_wall_clock_position(self):
        with connection.cursor() as cur:
            self._seed_live_like_visit(cur)
        payload, _ = query_visit_timeline_payload(connection, 1)
        labels = self._labels(payload["entries"])
        expected = [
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
        ]
        self.assertEqual(labels, expected)

    def test_entry_fields_are_unchanged(self):
        with connection.cursor() as cur:
            self._seed_live_like_visit(cur)
        payload, _ = query_visit_timeline_payload(connection, 1)
        self.assertEqual(set(payload), {"reset_epoch", "carrier_visit_id", "entries"})
        for entry in payload["entries"]:
            self.assertEqual(set(entry), {
                "kind", "occurred_at", "sim_time_ms", "end_sim_time_ms", "entity_type", "entity_id",
                "name", "che_id", "order_id", "leg_id", "session_id",
            })
        no_sim = [e for e in payload["entries"] if e["name"] in ("Arrived", "released", "leg_dispatched")]
        self.assertTrue(no_sim)
        self.assertTrue(all(e["sim_time_ms"] is None for e in no_sim))

    def test_single_clock_timeline_places_release_by_occurred_at(self):
        """When every event shares one clock (occurred_at follows sim time), a release without sim
        time is placed by its occurred_at among the sim-clock events."""
        with connection.cursor() as cur:
            _insert_raw(cur, epoch=EPOCH, sec=1)
            _carrier_status(cur, status="InOperation", sim_time_ms=100000,
                            occurred_at="2026-12-18T10:01:40+00:00")
            _released(cur, order_id=1, box=20, occurred_at="2026-12-18T10:01:42+00:00")
            _exec(cur, order_id=1, leg_id=11, che_id=1, box=20, name="leg_started", sim_time_ms=105000,
                  occurred_at="2026-12-18T10:01:45+00:00")
            _exec(cur, order_id=1, leg_id=11, che_id=1, box=20, name="leg_completed", sim_time_ms=118000,
                  occurred_at="2026-12-18T10:01:58+00:00")
        payload, _ = query_visit_timeline_payload(connection, 1)
        labels = self._labels(payload["entries"])
        self.assertEqual(labels, [
            ("visit_status", "InOperation", 1),
            ("order_released", "released", 1),
            ("execution", "leg_started", 1),
            ("execution", "leg_completed", 1),
        ])
