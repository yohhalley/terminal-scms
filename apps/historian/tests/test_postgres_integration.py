"""PostgreSQL integration tests for Historian v1 (schema, dedup, epochs, timeline, CLI)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

REPO_ROOT = Path(__file__).resolve().parents[3]
HISTORIAN_ROOT = REPO_ROOT / "apps" / "historian"
for _p in (str(REPO_ROOT), str(HISTORIAN_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests.fixtures import (  # noqa: E402
    make_carrier_visit_status,
    make_container_visit_status,
    make_equipment_state_changed,
    make_execution_event,
    make_order_released,
    make_site_configuration_published,
)

TEST_DB_URL = os.environ.get("HISTORIAN_TEST_DATABASE_URL", "")


@unittest.skipUnless(TEST_DB_URL, "Set HISTORIAN_TEST_DATABASE_URL to run PostgreSQL integration tests")
class HistorianPostgresIntegrationTests(unittest.TestCase):
    def setUp(self):
        from historian.schema import apply_migrations

        self.conn = psycopg.connect(TEST_DB_URL, autocommit=False)
        with self.conn.transaction():
            for tbl in ("che_state_transition", "uns_event", "uns_raw", "historian_inbox"):
                self.conn.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE")
        self.migration_result = apply_migrations(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_migrations_idempotent_and_timescaledb_guard(self):
        from historian.schema import apply_migrations

        second = apply_migrations(self.conn)
        self.assertEqual(second.timescaledb_enabled, self.migration_result.timescaledb_enabled)

        if not self.migration_result.timescaledb_enabled:
            with self.assertRaises(RuntimeError):
                apply_migrations(self.conn, require_timescaledb=True)

    def test_transactional_dedup_and_cross_epoch_acceptance(self):
        from historian.ingest import HistorianIngestor

        ingestor = HistorianIngestor()
        t1, p1 = make_execution_event(
            event_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
            reset_epoch="20261218T100000Z-aaaa1111",
        )
        r1 = ingestor.ingest_message(self.conn, topic=t1, payload_bytes=p1)
        r2 = ingestor.ingest_message(self.conn, topic=t1, payload_bytes=p1)
        self.assertFalse(r1.duplicate)
        self.assertTrue(r2.duplicate)

        # Same event_id in a NEW reset_epoch is accepted and stored separately.
        t2, p2 = make_execution_event(
            event_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
            reset_epoch="20261218T110000Z-bbbb2222",
        )
        r3 = ingestor.ingest_message(self.conn, topic=t2, payload_bytes=p2)
        self.assertFalse(r3.duplicate)

        with self.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM historian_inbox")
            self.assertEqual(cur.fetchone()[0], 2)
            cur.execute("SELECT COUNT(*) FROM uns_raw")
            self.assertEqual(cur.fetchone()[0], 2)
            cur.execute("SELECT COUNT(*) FROM uns_event")
            self.assertEqual(cur.fetchone()[0], 2)

    def test_site_config_published_and_malformed_state_changed(self):
        from historian.ingest import HistorianIngestor

        ingestor = HistorianIngestor()
        t_cfg, p_cfg = make_site_configuration_published()
        r_cfg = ingestor.ingest_message(self.conn, topic=t_cfg, payload_bytes=p_cfg)
        self.assertEqual(r_cfg.validation_status, "ok")
        self.assertEqual(r_cfg.target_table, "uns_event")

        t_bad, p_ok = make_equipment_state_changed(event_id="11111111-1111-4111-8111-1111111111bb")
        env = json.loads(p_ok)
        env["data"]["state"] = ""
        env["data"]["che_id"] = "QC01"
        r_bad = ingestor.ingest_message(self.conn, topic=t_bad, payload_bytes=json.dumps(env).encode())
        self.assertFalse(r_bad.duplicate)
        self.assertEqual(r_bad.validation_status, "undecodable")
        self.assertIsNone(r_bad.target_table)

        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT validation_status FROM uns_raw WHERE schema = 'scms.site.configuration.published.v1'"
            )
            self.assertEqual(cur.fetchall(), [("ok",)])
            cur.execute("SELECT COUNT(*) FROM uns_event WHERE schema = 'scms.site.configuration.published.v1'")
            self.assertEqual(cur.fetchone()[0], 1)
            cur.execute(
                "SELECT validation_status FROM uns_raw WHERE schema = 'scms.equipment.state_changed.v1'"
            )
            self.assertEqual(cur.fetchall(), [("undecodable",)])
            cur.execute("SELECT COUNT(*) FROM che_state_transition")
            self.assertEqual(cur.fetchone()[0], 0)

    def test_unparseable_and_sparkplug_capture_with_epoch_and_session_id(self):
        from contracts.sparkplug.codec import encode_payload
        from historian.ingest import HistorianIngestor

        ingestor = HistorianIngestor()
        base = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)

        # Seed epoch 1 via an scms/v2 envelope.
        t_rel, p_rel = make_order_released(reset_epoch="20261218T100000Z-aaaa1111")
        ingestor.ingest_message(self.conn, topic=t_rel, payload_bytes=p_rel, received_at=base)

        # Sparkplug DDATA result gets stamped with current epoch + Session/Id.
        sp_bytes = encode_payload(
            [
                {"name": "Command/Result/Id", "type": "String", "value": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"},
                {"name": "Session/Id", "type": "String", "value": "44444444-4444-4444-8444-444444444401"},
                {"name": "Sim/TimeMs", "type": "Int64", "value": 105000},
                {"name": "Work/State", "type": "String", "value": "waiting_for_tt"},
            ],
            sequence=1,
            timestamp_ms=1792886400000,
        )
        res_sp1 = ingestor.ingest_message(
            self.conn,
            topic="spBv1.0/enterprise-a/DDATA/sim-1/QC01",
            payload_bytes=sp_bytes,
            received_at=base + timedelta(seconds=1),
        )
        res_sp_dup = ingestor.ingest_message(
            self.conn,
            topic="spBv1.0/enterprise-a/DDATA/sim-1/QC01",
            payload_bytes=sp_bytes,
            received_at=base + timedelta(seconds=2),
        )
        self.assertFalse(res_sp1.duplicate)
        self.assertTrue(res_sp_dup.duplicate)

        # Unparseable JSON is persisted in uns_raw, never dropped.
        res_bad = ingestor.ingest_message(
            self.conn,
            topic="scms/v2/enterprise-a/site-a/oes/orders/41/execution",
            payload_bytes=b"{corrupt-json",
            received_at=base + timedelta(seconds=3),
        )
        self.assertEqual(res_bad.validation_status, "undecodable")

        # Zero-byte retained clear recorded as reset_clear.
        res_clr = ingestor.ingest_message(
            self.conn,
            topic="scms/v2/enterprise-a/site-a/tos/site/created",
            payload_bytes=b"",
            retained=True,
            received_at=base + timedelta(seconds=4),
        )
        self.assertEqual(res_clr.validation_status, "reset_clear")

        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT reset_epoch, session_id, validation_status FROM uns_raw WHERE schema = 'sparkplug.DDATA'"
            )
            row = cur.fetchone()
            self.assertEqual(
                row,
                ("20261218T100000Z-aaaa1111", "44444444-4444-4444-8444-444444444401", "ok"),
            )
            cur.execute("SELECT COUNT(*) FROM uns_raw WHERE validation_status = 'undecodable'")
            self.assertEqual(cur.fetchone()[0], 1)
            cur.execute("SELECT COUNT(*) FROM uns_raw WHERE validation_status = 'reset_clear'")
            self.assertEqual(cur.fetchone()[0], 1)

    def test_visit_timeline_lead_intervals_multi_epoch_and_cli(self):
        from historian.ingest import HistorianIngestor
        from historian.timeline import current_reset_epoch, query_visit_timeline

        ingestor = HistorianIngestor()
        ep1 = "20261218T100000Z-aaaa1111"
        ep2 = "20261218T110000Z-bbbb2222"
        t0 = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)

        # Epoch 1: vessel visit 1 (box 101, order 41, QC 17) + unrelated vessel visit 2 (box 202, order 99, QC 18).
        ep1_msgs = [
            make_carrier_visit_status(
                event_id="10000000-0000-4000-8000-000000000001",
                carrier_visit_id=1,
                to_status="In Operation",
                sim_time_ms=100000,
                occurred_at="2026-12-18T10:00:01+00:00",
                reset_epoch=ep1,
            ),
            make_order_released(
                event_id="10000000-0000-4000-8000-000000000002",
                order_id=41,
                container_visit_id=101,
                carrier_visit_ids=[1],
                occurred_at="2026-12-18T10:00:02+00:00",
                reset_epoch=ep1,
            ),
            make_execution_event(
                event_id="10000000-0000-4000-8000-000000000003",
                order_id=41,
                leg_id=4101,
                che_id=17,
                container_visit_id=101,
                event_name="container_picked_up",
                source_sim_time_ms=105000,
                occurred_at="2026-12-18T10:00:05+00:00",
                reset_epoch=ep1,
            ),
            make_equipment_state_changed(
                event_id="10000000-0000-4000-8000-000000000004",
                che_id=17,
                previous_state="idle",
                state="holding",
                sim_time_ms=105000,
                event_seq=1,
                result_id="20000000-0000-4000-8000-000000000001",
                order_id=41,
                leg_id=4101,
                occurred_at="2026-12-18T10:00:05+00:00",
                reset_epoch=ep1,
            ),
            make_equipment_state_changed(
                event_id="10000000-0000-4000-8000-000000000005",
                che_id=17,
                previous_state="holding",
                state="waiting_for_tt",
                sim_time_ms=110000,
                event_seq=2,
                result_id="20000000-0000-4000-8000-000000000002",
                order_id=41,
                leg_id=4101,
                occurred_at="2026-12-18T10:00:10+00:00",
                reset_epoch=ep1,
            ),
            make_equipment_state_changed(
                event_id="10000000-0000-4000-8000-000000000006",
                che_id=17,
                previous_state="waiting_for_tt",
                state="done",
                sim_time_ms=118000,
                event_seq=3,
                result_id="20000000-0000-4000-8000-000000000003",
                order_id=41,
                leg_id=4101,
                occurred_at="2026-12-18T10:00:18+00:00",
                reset_epoch=ep1,
            ),
            make_execution_event(
                event_id="10000000-0000-4000-8000-000000000007",
                order_id=41,
                leg_id=4101,
                che_id=17,
                container_visit_id=101,
                event_name="leg_completed",
                source_sim_time_ms=118000,
                occurred_at="2026-12-18T10:00:18+00:00",
                reset_epoch=ep1,
            ),
            make_container_visit_status(
                event_id="10000000-0000-4000-8000-000000000008",
                container_visit_id=101,
                ib_carrier_id=1,
                to_status="InYard",
                sim_time_ms=120000,
                occurred_at="2026-12-18T10:00:20+00:00",
                reset_epoch=ep1,
            ),
            # Unrelated vessel visit 2 must NOT appear in visit 1 timeline.
            make_carrier_visit_status(
                event_id="10000000-0000-4000-8000-000000000009",
                carrier_visit_id=2,
                to_status="In Operation",
                sim_time_ms=101000,
                occurred_at="2026-12-18T10:00:01+00:00",
                reset_epoch=ep1,
            ),
            make_order_released(
                event_id="10000000-0000-4000-8000-000000000010",
                order_id=99,
                container_visit_id=202,
                carrier_visit_ids=[2],
                occurred_at="2026-12-18T10:00:02+00:00",
                reset_epoch=ep1,
            ),
        ]
        for idx, (topic, payload) in enumerate(ep1_msgs):
            ingestor.ingest_message(
                self.conn,
                topic=topic,
                payload_bytes=payload,
                received_at=t0 + timedelta(seconds=idx),
            )

        # Epoch 2: reset happened; visit 1 starts fresh (prior epoch untouched).
        t_ep2, p_ep2 = make_carrier_visit_status(
            event_id="20000000-0000-4000-8000-000000000099",
            carrier_visit_id=1,
            to_status="Arrived",
            sim_time_ms=5000,
            occurred_at="2026-12-18T11:00:01+00:00",
            reset_epoch=ep2,
        )
        ingestor.ingest_message(
            self.conn,
            topic=t_ep2,
            payload_bytes=p_ep2,
            received_at=t0 + timedelta(hours=1),
        )

        self.assertEqual(current_reset_epoch(self.conn), ep2)

        # Default epoch returns Epoch 2 only (1 row).
        tl_default = query_visit_timeline(self.conn, 1)
        self.assertEqual(len(tl_default), 1)
        self.assertEqual(tl_default[0].name, "Arrived")
        self.assertEqual(tl_default[0].sim_time_ms, 5000)

        # Explicit Epoch 1 returns all 8 visit-1 rows (never wiped) and excludes visit 2.
        tl_ep1 = query_visit_timeline(self.conn, 1, reset_epoch=ep1)
        self.assertEqual(len(tl_ep1), 8)
        self.assertTrue(all(e.entity_id != 99 and e.entity_id != 202 for e in tl_ep1))

        # Check lead() CHE state intervals.
        che_rows = [e for e in tl_ep1 if e.kind == "che_state"]
        self.assertEqual(
            [(e.name, e.sim_time_ms, e.end_sim_time_ms) for e in che_rows],
            [
                ("holding", 105000, 110000),
                ("waiting_for_tt", 110000, 118000),
                ("done", 118000, None),
            ],
        )

        # Ordering: sim_time_ms ascending; D-151 places order_released (sim_time_ms=None,
        # occurred_at 10:00:02) right after In Operation (10:00:01) instead of last.
        sim_times = [e.sim_time_ms for e in tl_ep1]
        non_null = [t for t in sim_times if t is not None]
        self.assertEqual(non_null, sorted(non_null))
        self.assertEqual([(e.kind, e.sim_time_ms) for e in tl_ep1[:2]],
                         [("visit_status", 100000), ("order_released", None)])

        # CLI produces valid JSON and table output.
        env = dict(os.environ, PYTHONPATH=f"{HISTORIAN_ROOT}:{REPO_ROOT}")
        proc_json = subprocess.run(
            [
                sys.executable,
                "-m",
                "historian.timeline",
                "1",
                "--reset-epoch",
                ep1,
                "--database-url",
                TEST_DB_URL,
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        cli_rows = json.loads(proc_json.stdout)
        self.assertEqual(len(cli_rows), 8)
        self.assertEqual(cli_rows[0]["kind"], "visit_status")

        proc_table = subprocess.run(
            [
                sys.executable,
                "-m",
                "historian.timeline",
                "1",
                "--reset-epoch",
                ep1,
                "--database-url",
                TEST_DB_URL,
                "--format",
                "table",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertIn("waiting_for_tt", proc_table.stdout)
