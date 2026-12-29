"""Pure unit tests for historian message parsing, dedup keys, and ack-after-commit."""
from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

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


class HistorianParserUnitTests(unittest.TestCase):
    def test_parse_order_released(self):
        from historian.ingest import parse_message

        topic, raw = make_order_released(carrier_visit_ids=[1, 2])
        parsed = parse_message(topic, raw, current_epoch="old-epoch")
        self.assertEqual(parsed.validation_status, "ok")
        self.assertEqual(parsed.reset_epoch, "20261218T100000Z-aaaa1111")
        self.assertEqual(parsed.dedup_key, "evt:11111111-1111-4111-8111-111111111101")
        self.assertEqual(parsed.target_table, "uns_event")
        self.assertEqual(parsed.event_row["order_id"], 41)
        self.assertEqual(parsed.event_row["container_visit_id"], 101)
        self.assertEqual(parsed.event_row["carrier_visit_ids"], [1, 2])
        self.assertEqual(parsed.event_row["event_name"], "released")

    def test_parse_execution_event_extracts_source_sim_time_ms(self):
        from historian.ingest import parse_message

        topic, raw = make_execution_event(source_sim_time_ms=105000)
        parsed = parse_message(topic, raw, current_epoch="")
        self.assertEqual(parsed.validation_status, "ok")
        self.assertEqual(parsed.target_table, "uns_event")
        self.assertEqual(parsed.event_row["sim_time_ms"], 105000)
        self.assertEqual(parsed.event_row["che_id"], 17)
        self.assertEqual(parsed.event_row["leg_id"], 4101)

    def test_parse_execution_event_rejects_bool_source_sim_time_ms(self):
        from historian.ingest import parse_message

        topic, raw = make_execution_event(source_sim_time_ms=None)
        doc = json.loads(raw)
        doc["source_sim_time_ms"] = True
        parsed = parse_message(topic, json.dumps(doc).encode("utf-8"), current_epoch="")
        self.assertEqual(parsed.validation_status, "ok")
        self.assertIsNone(parsed.event_row["sim_time_ms"])

    def test_parse_visit_status_changed(self):
        from historian.ingest import parse_message

        topic, raw = make_container_visit_status(sim_time_ms=120000)
        parsed = parse_message(topic, raw, current_epoch="")
        self.assertEqual(parsed.validation_status, "ok")
        self.assertEqual(parsed.target_table, "uns_event")
        self.assertEqual(parsed.event_row["entity_type"], "container_visit")
        self.assertEqual(parsed.event_row["entity_id"], 101)
        self.assertEqual(parsed.event_row["container_visit_id"], 101)
        self.assertEqual(parsed.event_row["revision"], 3)
        self.assertEqual(parsed.event_row["sim_time_ms"], 120000)

        ctopic, craw = make_carrier_visit_status()
        cparsed = parse_message(ctopic, craw, current_epoch="")
        self.assertEqual(cparsed.event_row["entity_type"], "carrier_visit")
        self.assertIsNone(cparsed.event_row["container_visit_id"])

    def test_parse_equipment_state_changed_matches_slice0_contract(self):
        from historian.ingest import parse_message

        topic, raw = make_equipment_state_changed(
            previous_state="holding",
            state="waiting_for_tt",
            sim_time_ms=110000,
            event_seq=2,
        )
        parsed = parse_message(topic, raw, current_epoch="")
        self.assertEqual(parsed.validation_status, "ok")
        self.assertEqual(parsed.target_table, "che_state_transition")
        self.assertEqual(parsed.che_row["che_id"], 17)
        self.assertEqual(parsed.che_row["che_name"], "QC01")
        self.assertEqual(parsed.che_row["prev_work_state"], "holding")
        self.assertEqual(parsed.che_row["work_state"], "waiting_for_tt")
        self.assertEqual(parsed.che_row["sim_time_ms"], 110000)
        self.assertEqual(parsed.che_row["sim_event_seq"], 2)
        self.assertEqual(parsed.che_row["session_id"], "44444444-4444-4444-8444-444444444401")

        # Nullable sim_time_ms is allowed by Slice 0 schema.
        topic2, raw2 = make_equipment_state_changed(sim_time_ms=None, event_seq=None)
        parsed2 = parse_message(topic2, raw2, current_epoch="")
        self.assertEqual(parsed2.validation_status, "ok")
        self.assertIsNone(parsed2.che_row["sim_time_ms"])

    def test_parse_sparkplug_command_result_and_birth_dedup_keys(self):
        from contracts.sparkplug.codec import encode_payload
        from historian.ingest import parse_message

        ddata = encode_payload(
            [
                {"name": "Command/Result/Id", "type": "String", "value": "99999999-9999-4999-8999-999999999999"},
                {"name": "Session/Id", "type": "String", "value": "44444444-4444-4444-8444-444444444401"},
                {"name": "Sim/TimeMs", "type": "Int64", "value": 105000},
                {"name": "Work/State", "type": "String", "value": "waiting_for_tt"},
            ],
            sequence=3,
            timestamp_ms=1792886400000,
        )
        parsed = parse_message(
            "spBv1.0/enterprise-a/DDATA/sim-1/QC01",
            ddata,
            current_epoch="20261218T100000Z-aaaa1111",
        )
        self.assertEqual(parsed.validation_status, "ok")
        self.assertEqual(parsed.reset_epoch, "20261218T100000Z-aaaa1111")
        self.assertEqual(parsed.dedup_key, "spr:99999999-9999-4999-8999-999999999999")
        self.assertEqual(parsed.session_id, "44444444-4444-4444-8444-444444444401")
        self.assertEqual(parsed.schema, "sparkplug.DDATA")

        nbirth = encode_payload(
            [{"name": "Session/Id", "type": "String", "value": "44444444-4444-4444-8444-444444444401"}],
            sequence=0,
            timestamp_ms=1792886400000,
        )
        parsed_birth = parse_message(
            "spBv1.0/enterprise-a/NBIRTH/sim-1",
            nbirth,
            current_epoch="20261218T100000Z-aaaa1111",
        )
        self.assertEqual(parsed_birth.validation_status, "ok")
        self.assertTrue(
            parsed_birth.dedup_key.startswith("spm:spBv1.0/enterprise-a/NBIRTH/sim-1:1792886400000:0:")
        )

    def test_parse_site_configuration_published_matches_minitos_schema(self):
        from historian.ingest import parse_message

        topic, raw = make_site_configuration_published()
        parsed = parse_message(topic, raw, current_epoch="")
        self.assertEqual(parsed.validation_status, "ok")
        self.assertEqual(parsed.target_table, "uns_event")
        self.assertEqual(parsed.event_row["schema"], "scms.site.configuration.published.v1")
        self.assertEqual(parsed.dedup_key, "evt:11111111-1111-4111-8111-111111111106")

    def test_known_schemas_cover_minitos_site_sync_emissions(self):
        """Drift guard (#165 m-1): every schema MiniTOS site_sync emits must be known."""
        import re

        from historian.ingest import KNOWN_UNS_EVENT_SCHEMAS

        src = (REPO_ROOT / "apps" / "minitos" / "minitos_core" / "services" / "site_sync.py").read_text()
        emitted = set(re.findall(r"schema = '(scms\.[a-z0-9_.-]+\.v\d+)'", src))
        self.assertIn("scms.site.configuration.published.v1", emitted)
        self.assertTrue(emitted <= KNOWN_UNS_EVENT_SCHEMAS, emitted - KNOWN_UNS_EVENT_SCHEMAS)
        self.assertNotIn("scms.configuration.published.v1", KNOWN_UNS_EVENT_SCHEMAS)


    def test_parse_site_execution_context_is_known_uns_event(self):
        from historian.ingest import KNOWN_UNS_EVENT_SCHEMAS, parse_message

        self.assertIn("scms.site.execution-context.v1", KNOWN_UNS_EVENT_SCHEMAS)
        env = {
            "schema": "scms.site.execution-context.v1",
            "event_id": "11111111-1111-4111-8111-111111111107",
            "occurred_at": "2026-12-27T10:00:00+00:00",
            "reset_epoch": "20261227T100000Z-abc123",
            "enterprise": {"code": "enterprise-a"},
            "site": {"code": "site-a"},
            "data": {
                "configuration_revision": 1,
                "snapshot_checksum": "abc",
                "storage_grids": [{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                "rtg_lift_speeds": [{"che_name": "RTG01", "lift_empty_m_per_min": 0.0, "lift_laden_m_per_min": 0.0}],
                "vessel_profiles": None,
            },
        }
        topic = "scms/v2/enterprise-a/site-a/tos/execution-context"
        parsed = parse_message(topic, json.dumps(env).encode("utf-8"), current_epoch="")
        self.assertEqual(parsed.validation_status, "ok")
        self.assertEqual(parsed.target_table, "uns_event")
        self.assertEqual(parsed.event_row["schema"], "scms.site.execution-context.v1")
        self.assertEqual(parsed.event_row["reset_epoch"], "20261227T100000Z-abc123")
        self.assertEqual(parsed.event_row["occurred_at"].isoformat(), "2026-12-27T10:00:00+00:00")

    def test_malformed_equipment_state_changed_is_undecodable(self):
        """#165 n-1: malformed state_changed payloads never become transitions."""
        from historian.ingest import parse_message

        cases = []
        t, raw = make_equipment_state_changed()
        env = json.loads(raw)
        for mutate in (
            lambda e: e["data"].update(state=""),
            lambda e: e["data"].pop("state"),
            lambda e: e["data"].update(che_id="QC01"),
            lambda e: e["data"].update(che_id=True),
            lambda e: e.pop("event_id"),
            lambda e: e.update(data="not-an-object"),
        ):
            e = json.loads(json.dumps(env))
            mutate(e)
            cases.append(json.dumps(e).encode())
        for body in cases:
            with self.subTest(body=body):
                parsed = parse_message(t, body, current_epoch="")
                self.assertEqual(parsed.validation_status, "undecodable")
                self.assertIsNone(parsed.target_table)
                self.assertIsNone(parsed.che_row)

    def test_unparseable_unknown_schema_and_reset_clear_go_to_raw(self):
        from historian.ingest import parse_message

        bad_json = parse_message("scms/v2/a/b/oes/orders/1/execution", b"{not-json", current_epoch="ep1")
        self.assertEqual(bad_json.validation_status, "undecodable")
        self.assertIsNone(bad_json.target_table)

        bad_sp = parse_message("spBv1.0/g/DDATA/n/QC01", b"\x80\x80\x80", current_epoch="ep1")
        self.assertEqual(bad_sp.validation_status, "undecodable")
        self.assertIsNone(bad_sp.target_table)

        unknown = parse_message(
            "scms/v2/a/b/custom/topic",
            json.dumps({"schema": "scms.future.v9", "event_id": "55555555-5555-4555-8555-555555555555"}).encode(),
            current_epoch="ep1",
        )
        self.assertEqual(unknown.validation_status, "unknown_schema")
        self.assertIsNone(unknown.target_table)
        self.assertEqual(unknown.dedup_key, "evt:55555555-5555-4555-8555-555555555555")

        cleared = parse_message("scms/v2/a/b/tos/site/created", b"", current_epoch="ep1")
        self.assertEqual(cleared.validation_status, "reset_clear")
        self.assertIsNone(cleared.target_table)
        self.assertEqual(cleared.reset_epoch, "ep1")


class SubscriberAckOrderingTests(unittest.TestCase):
    def test_ack_called_only_after_successful_ingest(self):
        from historian.config import HistorianConfig
        from historian.subscriber import HistorianSubscriber

        events: list[str] = []

        class FakeClient:
            def __init__(self):
                self.acked: list[int] = []
                self.subscribed: list[tuple[str, int]] = []
                self.manual_ack = False

            def manual_ack_set(self, enabled: bool):
                self.manual_ack = enabled

            def subscribe(self, topic: str, qos: int = 0):
                self.subscribed.append((topic, qos))

            def ack(self, mid: int, qos: int):
                # Same signature as paho-mqtt 2.x Client.ack(mid, qos).
                events.append(f"ack:{mid}")
                self.acked.append(mid)

        class FakeIngestor:
            def __init__(self, should_fail: bool = False):
                self.should_fail = should_fail

            def ingest_message(self, conn, *, topic: str, payload_bytes: bytes, retained: bool = False, received_at=None):
                events.append(f"ingest:{topic}")
                if self.should_fail:
                    raise RuntimeError("db down")
                return SimpleNamespace(duplicate=False, validation_status="ok")

        cfg = HistorianConfig(
            database_url="postgresql://unused",
            mqtt_host="hivemq",
            mqtt_port=1883,
            mqtt_client_id="scms-historian",
            topics=("scms/v2/#", "spBv1.0/#"),
            health_port=0,
        )
        client = FakeClient()
        sub = HistorianSubscriber(cfg, ingestor=FakeIngestor(should_fail=False), conn_factory=lambda: object())
        msg = SimpleNamespace(mid=77, qos=1, topic="scms/v2/a/b/t", payload=b"{}", retain=False)
        sub._handle_message(client, msg)
        self.assertEqual(events, ["ingest:scms/v2/a/b/t", "ack:77"])

        events.clear()
        client_fail = FakeClient()
        sub_fail = HistorianSubscriber(cfg, ingestor=FakeIngestor(should_fail=True), conn_factory=lambda: object())
        sub_fail._handle_message(client_fail, msg)
        self.assertEqual(events, ["ingest:scms/v2/a/b/t"])
        self.assertEqual(client_fail.acked, [])
