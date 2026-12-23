"""Unit tests for D-133 Neo4j Knowledge Graph projection, attribution, isolation & demo Q1/Q2."""
from __future__ import annotations

import json
import random
import unittest
from pathlib import Path

from knowledge_graph.projection import (
    D133_NODE_LABELS,
    EDGE_TYPES,
    project_epoch_snapshot,
)
from knowledge_graph.store import GraphUnavailableError, InMemoryGraphStore

REPO_ROOT = Path(__file__).resolve().parents[3]
GOLDEN_ROOT = REPO_ROOT / "contracts" / "golden"

EPOCH_A = "20261223T120000Z-aaaa1111"
EPOCH_B = "20261223T120500Z-bbbb2222"


def _load_golden(rel_path: str) -> tuple[str, dict]:
    doc = json.loads((GOLDEN_ROOT / rel_path).read_text(encoding="utf-8"))
    return doc["topic"], doc["payload"]


def _make_uns_row(
    *,
    reset_epoch: str,
    event_id: str,
    schema: str,
    topic: str,
    occurred_at: str,
    payload: dict,
    order_id: int | None = None,
    leg_id: int | None = None,
    che_id: int | None = None,
    container_visit_id: int | None = None,
    carrier_visit_ids: list[int] | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    revision: int | None = None,
    event_name: str | None = None,
    sim_time_ms: int | None = None,
) -> dict:
    return {
        "reset_epoch": reset_epoch,
        "event_id": event_id,
        "schema": schema,
        "topic": topic,
        "occurred_at": occurred_at,
        "order_id": order_id,
        "leg_id": leg_id,
        "che_id": che_id,
        "container_visit_id": container_visit_id,
        "carrier_visit_ids": carrier_visit_ids,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "revision": revision,
        "event_name": event_name,
        "sim_time_ms": sim_time_ms,
        "payload": payload,
    }


def _make_che_row(
    *,
    reset_epoch: str,
    event_id: str,
    che_id: int,
    che_name: str,
    work_state: str,
    prev_work_state: str,
    sim_time_ms: int,
    sim_event_seq: int,
    occurred_at: str,
    order_id: int | None = 41,
    leg_id: int | None = 4102,
    container_visit_id: int | None = 101,
) -> dict:
    return {
        "reset_epoch": reset_epoch,
        "event_id": event_id,
        "che_id": che_id,
        "che_name": che_name,
        "work_state": work_state,
        "prev_work_state": prev_work_state,
        "sim_time_ms": sim_time_ms,
        "sim_event_seq": sim_event_seq,
        "occurred_at": occurred_at,
        "order_id": order_id,
        "leg_id": leg_id,
        "container_visit_id": container_visit_id,
        "payload": {"data": {"che_id": che_id, "che_name": che_name, "state": work_state}},
    }


def _sample_epoch_inputs(reset_epoch: str = EPOCH_A) -> tuple[list[dict], list[dict]]:
    order_payload = {
        "schema": "scms.order.released.v1",
        "event_id": "10000000-0000-4000-8000-000000000001",
        "reset_epoch": reset_epoch,
        "occurred_at": "2026-12-23T10:00:00+00:00",
        "data": {
            "order": {
                "id": 41,
                "status": "RELEASED",
                "container_number": 101,
                "container_unit_number": "QZXU1234568",
                "from_position": 10,
                "to_position": 20,
                "carrier_visit_ids": [1],
            },
            "legs": [
                {"id": 4101, "sequence": 1, "leg_kind": "QC_DISCHARGE"},
                {"id": 4102, "sequence": 2, "leg_kind": "TT_TRANSPORT"},
                {"id": 4103, "sequence": 3, "leg_kind": "RTG_GROUND"},
            ],
        },
    }
    carrier_payload = {
        "schema": "scms.visit.status_changed.v1",
        "event_id": "10000000-0000-4000-8000-000000000002",
        "reset_epoch": reset_epoch,
        "occurred_at": "2026-12-23T10:00:01+00:00",
        "aggregate": {"type": "carrier_visit", "id": 1, "revision": 2},
        "data": {
            "entity_type": "carrier_visit",
            "entity_id": 1,
            "entity_code": "V001",
            "from_status": "Arrived",
            "to_status": "InOperation",
            "sim_time_ms": 1000,
            "carrier_visit": {"vessel_name": "MV TESTER", "visit_type": "Vessel"},
        },
    }
    cvisit_topic, cvisit_payload = _load_golden("scms.visit.status_changed.v1/01_discharged_synthetic.json")
    h1_topic, h1_payload = _load_golden("scms.execution.event.v1/handoff/01_container_transferred_qc_to_tt.json")
    h2_topic, h2_payload = _load_golden("scms.execution.event.v1/handoff/02_container_transferred_tt_to_rtg.json")
    skip_topic, skip_payload = _load_golden("scms.execution.event.v1/skip/01_step_skipped_wait_w1.json")
    fail_topic, fail_payload = _load_golden("scms.execution.event.v1/failure/01_leg_failed_with_detail.json")

    uns_events = [
        _make_uns_row(
            reset_epoch=reset_epoch,
            event_id=order_payload["event_id"],
            schema="scms.order.released.v1",
            topic="scms/v2/ent/site/tos/orders/41/released",
            occurred_at=order_payload["occurred_at"],
            payload=order_payload,
            order_id=41,
            container_visit_id=101,
            carrier_visit_ids=[1],
            event_name="released",
            sim_time_ms=0,
        ),
        _make_uns_row(
            reset_epoch=reset_epoch,
            event_id=carrier_payload["event_id"],
            schema="scms.visit.status_changed.v1",
            topic="scms/v2/ent/site/tos/carrier-visits/1/status-changed",
            occurred_at=carrier_payload["occurred_at"],
            payload=carrier_payload,
            entity_type="carrier_visit",
            entity_id=1,
            revision=2,
            event_name="InOperation",
            sim_time_ms=1000,
        ),
        _make_uns_row(
            reset_epoch=reset_epoch,
            event_id=h1_payload["event_id"],
            schema="scms.execution.event.v1",
            topic=h1_topic,
            occurred_at=h1_payload["data"]["occurred_at"],
            payload=h1_payload,
            order_id=41,
            leg_id=4102,
            che_id=12,
            container_visit_id=101,
            event_name="container_transferred",
            sim_time_ms=20000,
        ),
        _make_uns_row(
            reset_epoch=reset_epoch,
            event_id=h2_payload["event_id"],
            schema="scms.execution.event.v1",
            topic=h2_topic,
            occurred_at=h2_payload["data"]["occurred_at"],
            payload=h2_payload,
            order_id=41,
            leg_id=4103,
            che_id=21,
            container_visit_id=101,
            event_name="container_transferred",
            sim_time_ms=95000,
        ),
        _make_uns_row(
            reset_epoch=reset_epoch,
            event_id=cvisit_payload["event_id"],
            schema="scms.visit.status_changed.v1",
            topic=cvisit_topic,
            occurred_at=cvisit_payload["occurred_at"],
            payload=cvisit_payload,
            container_visit_id=101,
            entity_type="container_visit",
            entity_id=101,
            revision=3,
            event_name="OnEquipment",
            sim_time_ms=96000,
        ),
        _make_uns_row(
            reset_epoch=reset_epoch,
            event_id=skip_payload["event_id"],
            schema="scms.execution.event.v1",
            topic=skip_topic,
            occurred_at=skip_payload["data"]["occurred_at"],
            payload=skip_payload,
            order_id=41,
            leg_id=4102,
            che_id=1,
            container_visit_id=101,
            event_name="step_skipped",
            sim_time_ms=110000,
        ),
        _make_uns_row(
            reset_epoch=reset_epoch,
            event_id=fail_payload["event_id"],
            schema="scms.execution.event.v1",
            topic=fail_topic,
            occurred_at=fail_payload["data"]["occurred_at"],
            payload=fail_payload,
            order_id=41,
            leg_id=4101,
            che_id=17,
            container_visit_id=101,
            event_name="leg_failed",
            sim_time_ms=115000,
        ),
    ]

    che_transitions = [
        # TT02 drives to QC, waits 15 s (B5 -> QC01), drives laden, waits 8 s (B7 -> RTG01), goes idle.
        _make_che_row(
            reset_epoch=reset_epoch, event_id="20000000-0000-4000-8000-000000000001",
            che_id=12, che_name="TT02", prev_work_state="idle", work_state="driving_to_source",
            sim_time_ms=5000, sim_event_seq=1, occurred_at="2026-12-23T10:00:05+00:00",
        ),
        _make_che_row(
            reset_epoch=reset_epoch, event_id="20000000-0000-4000-8000-000000000002",
            che_id=12, che_name="TT02", prev_work_state="driving_to_source", work_state="at_source_waiting",
            sim_time_ms=10000, sim_event_seq=2, occurred_at="2026-12-23T10:00:10+00:00",
        ),
        _make_che_row(
            reset_epoch=reset_epoch, event_id="20000000-0000-4000-8000-000000000003",
            che_id=12, che_name="TT02", prev_work_state="at_source_waiting", work_state="driving_to_destination",
            sim_time_ms=25000, sim_event_seq=3, occurred_at="2026-12-23T10:00:25+00:00",
        ),
        _make_che_row(
            reset_epoch=reset_epoch, event_id="20000000-0000-4000-8000-000000000004",
            che_id=12, che_name="TT02", prev_work_state="driving_to_destination", work_state="at_destination_waiting",
            sim_time_ms=80000, sim_event_seq=4, occurred_at="2026-12-23T10:01:20+00:00",
        ),
        _make_che_row(
            reset_epoch=reset_epoch, event_id="20000000-0000-4000-8000-000000000005",
            che_id=12, che_name="TT02", prev_work_state="at_destination_waiting", work_state="idle",
            sim_time_ms=88000, sim_event_seq=5, occurred_at="2026-12-23T10:01:28+00:00",
        ),
        # Zero-duration wait must NOT produce a Delay node.
        _make_che_row(
            reset_epoch=reset_epoch, event_id="20000000-0000-4000-8000-000000000006",
            che_id=12, che_name="TT02", prev_work_state="idle", work_state="at_source_waiting",
            sim_time_ms=90000, sim_event_seq=6, occurred_at="2026-12-23T10:01:30+00:00",
        ),
        _make_che_row(
            reset_epoch=reset_epoch, event_id="20000000-0000-4000-8000-000000000007",
            che_id=12, che_name="TT02", prev_work_state="at_source_waiting", work_state="idle",
            sim_time_ms=90000, sim_event_seq=7, occurred_at="2026-12-23T10:01:30+00:00",
        ),
        # QC01 waiting_for_tt for 6 s -> caused by TT02.
        _make_che_row(
            reset_epoch=reset_epoch, event_id="20000000-0000-4000-8000-000000000008",
            che_id=1, che_name="QC01", prev_work_state="holding", work_state="waiting_for_tt",
            sim_time_ms=12000, sim_event_seq=1, occurred_at="2026-12-23T10:00:12+00:00",
            leg_id=4101,
        ),
        _make_che_row(
            reset_epoch=reset_epoch, event_id="20000000-0000-4000-8000-000000000009",
            che_id=1, che_name="QC01", prev_work_state="waiting_for_tt", work_state="idle",
            sim_time_ms=18000, sim_event_seq=2, occurred_at="2026-12-23T10:00:18+00:00",
            leg_id=4101,
        ),
    ]
    return uns_events, che_transitions


class ProjectionModelTests(unittest.TestCase):
    def test_d133_labels_and_process_step_model_present(self):
        events, transitions = _sample_epoch_inputs()
        snap = project_epoch_snapshot(EPOCH_A, events, transitions)

        labels_present = {n["label"] for n in snap.nodes}
        for label in D133_NODE_LABELS:
            self.assertIn(label, labels_present, f"Missing D-133 label {label}")

        rel_types = {e["type"] for e in snap.edges}
        for required_rel in ("PART_OF", "OF", "FOR_VISIT", "OF_VESSEL", "ARRIVES_ON", "HAS_DELAY", "OWNED_BY", "CAUSED_BY", "NEXT_MOVE", "FROM_CHE", "TO_CHE", "AT_CHE"):
            self.assertIn(required_rel, rel_types, f"Missing relationship {required_rel}")
            self.assertIn(required_rel, EDGE_TYPES)

    def test_wait_delays_attributed_and_zero_duration_dropped(self):
        events, transitions = _sample_epoch_inputs()
        snap = project_epoch_snapshot(EPOCH_A, events, transitions)
        delays = [n for n in snap.nodes if n["label"] == "Delay"]
        real_delays = [d for d in delays if d["category"] == "real_delay"]
        self.assertEqual(len(real_delays), 3)

        by_bucket = {(d["bucket_code"], d["owner_che_id"]): d for d in real_delays}
        b5 = by_bucket[("B5", 12)]
        self.assertEqual(b5["duration_ms"], 15000)
        self.assertEqual(b5["wait_cause_che_id"], 1)
        self.assertEqual(b5["wait_cause_che_name"], "QC01")
        self.assertFalse(b5["is_simulator_failure"])
        self.assertFalse(b5["excluded"])

        b7 = by_bucket[("B7", 12)]
        self.assertEqual(b7["duration_ms"], 8000)
        self.assertEqual(b7["wait_cause_che_id"], 21)
        self.assertEqual(b7["wait_cause_che_name"], "RTG01")

        qc_wait = by_bucket[("QC_WAIT_TT", 1)]
        self.assertEqual(qc_wait["duration_ms"], 6000)
        self.assertEqual(qc_wait["wait_cause_che_id"], 12)
        self.assertEqual(qc_wait["wait_cause_che_name"], "TT02")

        # CAUSED_BY edges point to counterpart CHEs.
        node_by_key = {n["key"]: n for n in snap.nodes}
        caused_by = [e for e in snap.edges if e["type"] == "CAUSED_BY"]
        caused_pairs = {
            (node_by_key[e["source"]]["bucket_code"], node_by_key[e["target"]]["che_id"])
            for e in caused_by
        }
        self.assertIn(("B5", 1), caused_pairs)
        self.assertIn(("B7", 21), caused_pairs)
        self.assertIn(("QC_WAIT_TT", 12), caused_pairs)

    def test_simulator_failure_and_synthetic_skip_flagged_separately(self):
        events, transitions = _sample_epoch_inputs()
        snap = project_epoch_snapshot(EPOCH_A, events, transitions)
        delays = [n for n in snap.nodes if n["label"] == "Delay"]
        skips = [d for d in delays if d["category"] == "synthetic_skip"]
        failures = [d for d in delays if d["category"] == "simulator_failure"]
        self.assertEqual(len(skips), 1)
        self.assertTrue(skips[0]["is_simulator_failure"])
        self.assertTrue(skips[0]["synthetic"])
        self.assertTrue(skips[0]["excluded"])
        self.assertEqual(skips[0]["cause"], "SIMULATOR_FAILURE")
        node_by_key = {n["key"]: n for n in snap.nodes}
        skip_caused = [
            node_by_key[e["target"]]["che_id"]
            for e in snap.edges
            if e["type"] == "CAUSED_BY" and e["source"] == skips[0]["key"]
        ]
        self.assertEqual(skip_caused, [12])

        self.assertEqual(len(failures), 1)
        self.assertTrue(failures[0]["is_simulator_failure"])
        self.assertFalse(failures[0]["synthetic"])
        self.assertTrue(failures[0]["excluded"])
        self.assertEqual(failures[0]["cause"], "che_busy")

    def test_idempotent_and_order_independent_digest(self):
        events, transitions = _sample_epoch_inputs()
        snap1 = project_epoch_snapshot(EPOCH_A, events, transitions)

        rng = random.Random(42)
        ev_shuffled = list(events)
        tr_shuffled = list(transitions)
        rng.shuffle(ev_shuffled)
        rng.shuffle(tr_shuffled)
        snap2 = project_epoch_snapshot(EPOCH_A, ev_shuffled, tr_shuffled)

        self.assertEqual(snap1.digest, snap2.digest)
        self.assertEqual(
            [n["key"] for n in snap1.nodes],
            [n["key"] for n in snap2.nodes],
        )
        self.assertEqual(
            [(e["source"], e["type"], e["target"]) for e in snap1.edges],
            [(e["source"], e["type"], e["target"]) for e in snap2.edges],
        )

    def test_reset_epoch_isolation_strict(self):
        ev_a, tr_a = _sample_epoch_inputs(EPOCH_A)
        ev_b, tr_b = _sample_epoch_inputs(EPOCH_B)
        # Mutate epoch B container id (columns + payload) to detect leaks.
        for row in ev_b:
            if row["container_visit_id"] == 101:
                row["container_visit_id"] = 999
                if row["entity_type"] == "container_visit":
                    row["entity_id"] = 999
            data = row["payload"].get("data", {})
            if data.get("container_visit_id") == 101:
                data["container_visit_id"] = 999
            if data.get("entity_type") == "container_visit" and data.get("entity_id") == 101:
                data["entity_id"] = 999
            if isinstance(data.get("order"), dict) and data["order"].get("container_number") == 101:
                data["order"]["container_number"] = 999
            agg = row["payload"].get("aggregate", {})
            if agg.get("type") == "container_visit" and agg.get("id") == 101:
                agg["id"] = 999
        for tr in tr_b:
            if tr.get("container_visit_id") == 101:
                tr["container_visit_id"] = 999
        snap_a = project_epoch_snapshot(EPOCH_A, ev_a + ev_b, tr_a + tr_b)
        snap_b = project_epoch_snapshot(EPOCH_B, ev_a + ev_b, tr_a + tr_b)

        a_keys = {n["key"] for n in snap_a.nodes}
        b_keys = {n["key"] for n in snap_b.nodes}
        self.assertTrue(a_keys.isdisjoint(b_keys))
        self.assertTrue(all(n["reset_epoch"] == EPOCH_A for n in snap_a.nodes))
        self.assertTrue(all(n["reset_epoch"] == EPOCH_B for n in snap_b.nodes))
        c_ids_a = {n["container_visit_id"] for n in snap_a.nodes if n["label"] == "Container"}
        c_ids_b = {n["container_visit_id"] for n in snap_b.nodes if n["label"] == "Container"}
        self.assertEqual(c_ids_a, {101})
        self.assertEqual(c_ids_b, {999})

    def test_malformed_strings_and_nul_bytes_sanitized(self):
        events, transitions = _sample_epoch_inputs()
        events[0]["payload"]["data"]["order"]["container_unit_number"] = "AB\x00CD' OR 1=1 //" + "X" * 500
        events[-1]["payload"]["data"]["detail"] = "bad\x00detail" + "Z" * 2000
        snap = project_epoch_snapshot(EPOCH_A, events, transitions)
        containers = [n for n in snap.nodes if n["label"] == "Container"]
        self.assertEqual(len(containers), 1)
        self.assertNotIn("\x00", containers[0]["container_number"])
        self.assertLessEqual(len(containers[0]["container_number"]), 64)
        failures = [n for n in snap.nodes if n["label"] == "Delay" and n["category"] == "simulator_failure"]
        self.assertNotIn("\x00", failures[0]["detail"])
        self.assertLessEqual(len(failures[0]["detail"]), 512)

    def test_demo_q1_and_q2_via_in_memory_store(self):
        events, transitions = _sample_epoch_inputs()
        snap = project_epoch_snapshot(EPOCH_A, events, transitions)
        store = InMemoryGraphStore()
        store.ensure_schema()
        store.replace_epoch(snap)

        # Q1 default excludes simulator failures & synthetic skips.
        q1_real = store.query_container_delays(EPOCH_A, 101, include_excluded=False)
        self.assertIsNotNone(q1_real)
        self.assertEqual(len(q1_real["delays"]), 3)
        self.assertEqual(q1_real["delays"][0]["duration_ms"], 15000)
        self.assertEqual(q1_real["delays"][0]["wait_cause_che_name"], "QC01")
        self.assertEqual(q1_real["excluded_count"], 2)

        q1_all = store.query_container_delays(EPOCH_A, 101, include_excluded=True)
        self.assertEqual(len(q1_all["delays"]), 5)

        # Q2 custody chain ordered QC01 -> TT02 -> RTG01.
        q2 = store.query_container_custody(EPOCH_A, 101)
        self.assertIsNotNone(q2)
        self.assertEqual(q2["container"]["current_che_id"], 21)
        self.assertEqual(q2["container"]["current_che_name"], "RTG01")
        self.assertEqual(q2["visit"]["carrier_visit_id"], 1)
        self.assertEqual(q2["vessel"]["name"], "MV TESTER")
        chain_che_ids = [m["che_id"] for m in q2["moves"]]
        self.assertEqual(chain_che_ids, [12, 21])
        self.assertEqual(q2["moves"][0]["from_che_name"], "QC01")
        self.assertEqual(q2["moves"][0]["to_che_name"], "TT02")
        self.assertEqual(q2["moves"][0]["process_step"], "tt_transport")
        self.assertEqual(q2["moves"][0]["process_type"], "vessel_discharge")
        self.assertEqual(q2["moves"][1]["from_che_name"], "TT02")
        self.assertEqual(q2["moves"][1]["to_che_name"], "RTG01")
        self.assertTrue(q2["container"]["synthetic"])

        # Summary & unknown container & epoch clear.
        summary = store.query_summary(EPOCH_A)
        self.assertEqual(summary["counts"]["Container"], 1)
        self.assertEqual(summary["real_delay_count"], 3)
        self.assertEqual(summary["excluded_delay_count"], 2)
        self.assertIsNone(store.query_container_custody(EPOCH_A, 999999))
        self.assertIsNone(store.query_container_delays(EPOCH_A, 999999))

        # Reset clears only EPOCH_A.
        snap_b = project_epoch_snapshot(EPOCH_B, _sample_epoch_inputs(EPOCH_B)[0], [])
        store.replace_epoch(snap_b)
        store.clear_epoch(EPOCH_A)
        self.assertEqual(store.query_summary(EPOCH_A)["node_count"], 0)
        self.assertGreater(store.query_summary(EPOCH_B)["node_count"], 0)

    def test_replace_epoch_prunes_stale_nodes(self):
        ev1, tr1 = _sample_epoch_inputs(EPOCH_A)
        store = InMemoryGraphStore()
        store.replace_epoch(project_epoch_snapshot(EPOCH_A, ev1, tr1))
        self.assertEqual(store.query_summary(EPOCH_A)["real_delay_count"], 3)
        # Re-sync with no transitions -> old Delay nodes for real waits are pruned.
        store.replace_epoch(project_epoch_snapshot(EPOCH_A, ev1, []))
        self.assertEqual(store.query_summary(EPOCH_A)["real_delay_count"], 0)

    def test_subgraph_respects_node_and_edge_caps(self):
        events, transitions = _sample_epoch_inputs(EPOCH_A)
        store = InMemoryGraphStore()
        store.replace_epoch(project_epoch_snapshot(EPOCH_A, events, transitions))
        sub = store.query_subgraph(EPOCH_A, max_nodes=4, max_edges=2)
        self.assertLessEqual(len(sub["nodes"]), 4)
        self.assertLessEqual(len(sub["edges"]), 2)
        self.assertTrue(sub["truncated"])

    def test_missing_neo4j_error_type(self):
        self.assertTrue(issubclass(GraphUnavailableError, RuntimeError))


    def test_pickup_before_h1_sets_at_che(self):
        pickup_topic, pickup_payload = _load_golden("scms.execution.event.v1/03_container_picked_up.json")
        pickup_payload["data"]["che_id"] = 1
        pickup_payload["data"]["che_name"] = "QC01"
        events = [
            _make_uns_row(
                reset_epoch=EPOCH_A,
                event_id=pickup_payload["event_id"],
                schema="scms.execution.event.v1",
                topic=pickup_topic,
                occurred_at=pickup_payload["data"]["occurred_at"],
                payload=pickup_payload,
                order_id=41,
                leg_id=4101,
                che_id=1,
                container_visit_id=101,
                event_name="container_picked_up",
                sim_time_ms=5000,
            ),
        ]
        snap = project_epoch_snapshot(EPOCH_A, events, [])
        store = InMemoryGraphStore()
        store.replace_epoch(snap)
        q2 = store.query_container_custody(EPOCH_A, 101)
        self.assertIsNotNone(q2)
        self.assertEqual(q2["container"]["current_che_id"], 1)
        self.assertEqual(q2["container"]["current_che_name"], "QC01")
        self.assertEqual(q2["container"]["last_event"], "container_picked_up")
        self.assertIsNotNone(q2["current_che"])
        self.assertEqual(q2["current_che"]["che_id"], 1)
        self.assertIsNone(q2["container"]["yard_position_id"])

    def test_yard_drop_clears_at_che_and_records_yard_position(self):
        events, transitions = _sample_epoch_inputs(EPOCH_A)
        pickup_topic, pickup_payload = _load_golden("scms.execution.event.v1/03_container_picked_up.json")
        pickup_payload["data"]["che_id"] = 1
        pickup_payload["data"]["che_name"] = "QC01"
        drop_topic, drop_payload = _load_golden("scms.execution.event.v1/04_container_dropped.json")
        drop_payload["data"]["che_id"] = 21
        drop_payload["data"]["che_name"] = "RTG01"
        drop_payload["data"]["leg_id"] = 4103
        drop_payload["data"]["position_id"] = 112
        inyard_payload = {
            "schema": "scms.visit.status_changed.v1",
            "event_id": "30000000-0000-4000-8000-000000000099",
            "reset_epoch": EPOCH_A,
            "occurred_at": "2026-09-21T14:15:30+00:00",
            "aggregate": {"type": "container_visit", "id": 101, "revision": 4},
            "data": {
                "entity_type": "container_visit",
                "entity_id": 101,
                "entity_code": "QZXU1234568",
                "from_status": "OnEquipment",
                "to_status": "InYard",
                "sim_time_ms": 130000,
                "milestone": "Discharged",
            },
        }
        events = list(events) + [
            _make_uns_row(
                reset_epoch=EPOCH_A,
                event_id=pickup_payload["event_id"],
                schema="scms.execution.event.v1",
                topic=pickup_topic,
                occurred_at=pickup_payload["data"]["occurred_at"],
                payload=pickup_payload,
                order_id=41,
                leg_id=4101,
                che_id=1,
                container_visit_id=101,
                event_name="container_picked_up",
                sim_time_ms=5000,
            ),
            _make_uns_row(
                reset_epoch=EPOCH_A,
                event_id=drop_payload["event_id"],
                schema="scms.execution.event.v1",
                topic=drop_topic,
                occurred_at="2026-09-21T14:15:25+00:00",
                payload=drop_payload,
                order_id=41,
                leg_id=4103,
                che_id=21,
                container_visit_id=None,  # resolved via order_to_container like real golden 04
                event_name="container_dropped",
                sim_time_ms=125000,
            ),
            _make_uns_row(
                reset_epoch=EPOCH_A,
                event_id=inyard_payload["event_id"],
                schema="scms.visit.status_changed.v1",
                topic="scms/v2/ent/site/tos/container-visits/101/status-changed",
                occurred_at=inyard_payload["occurred_at"],
                payload=inyard_payload,
                container_visit_id=101,
                entity_type="container_visit",
                entity_id=101,
                revision=4,
                event_name="InYard",
                sim_time_ms=130000,
            ),
        ]
        snap = project_epoch_snapshot(EPOCH_A, events, transitions)
        at_che_edges = [e for e in snap.edges if e["type"] == "AT_CHE"]
        self.assertEqual(at_che_edges, [], "Grounded container must not retain AT_CHE")
        next_move_edges = [e for e in snap.edges if e["type"] == "NEXT_MOVE"]
        self.assertEqual(len(next_move_edges), 1, "NEXT_MOVE custody history must stay intact")

        store = InMemoryGraphStore()
        store.replace_epoch(snap)
        q2 = store.query_container_custody(EPOCH_A, 101)
        self.assertIsNotNone(q2)
        self.assertIsNone(q2["current_che"])
        self.assertIsNone(q2["container"]["current_che_id"])
        self.assertEqual(q2["container"]["current_che_name"], "")
        self.assertEqual(q2["container"]["yard_position_id"], 112)
        self.assertEqual(q2["container"]["last_event"], "container_dropped")
        self.assertEqual([m["che_id"] for m in q2["moves"]], [12, 21])
        self.assertEqual(q2["moves"][0]["from_che_name"], "QC01")
        self.assertEqual(q2["moves"][1]["to_che_name"], "RTG01")

        # Also assert container_dropped clears AT_CHE even without a trailing InYard event.
        events_no_inyard = [e for e in events if e.get("event_name") != "InYard"]
        snap_drop_only = project_epoch_snapshot(EPOCH_A, events_no_inyard, transitions)
        self.assertEqual([e for e in snap_drop_only.edges if e["type"] == "AT_CHE"], [])

    def test_rtg_wait_tt_attributed_to_tt(self):
        events, transitions = _sample_epoch_inputs(EPOCH_A)
        transitions = list(transitions) + [
            _make_che_row(
                reset_epoch=EPOCH_A,
                event_id="20000000-0000-4000-8000-000000000010",
                che_id=21,
                che_name="RTG01",
                prev_work_state="gantry_to_bay",
                work_state="waiting_for_tt",
                sim_time_ms=70000,
                sim_event_seq=1,
                occurred_at="2026-12-23T10:01:10+00:00",
                leg_id=4103,
            ),
            _make_che_row(
                reset_epoch=EPOCH_A,
                event_id="20000000-0000-4000-8000-000000000011",
                che_id=21,
                che_name="RTG01",
                prev_work_state="waiting_for_tt",
                work_state="picking_from_tt",
                sim_time_ms=77000,
                sim_event_seq=2,
                occurred_at="2026-12-23T10:01:17+00:00",
                leg_id=4103,
            ),
        ]
        snap = project_epoch_snapshot(EPOCH_A, events, transitions)
        rtg_waits = [
            n for n in snap.nodes
            if n["label"] == "Delay" and n.get("bucket_code") == "RTG_WAIT_TT"
        ]
        self.assertEqual(len(rtg_waits), 1)
        w = rtg_waits[0]
        self.assertEqual(w["owner_che_id"], 21)
        self.assertEqual(w["duration_ms"], 7000)
        self.assertEqual(w["wait_cause_che_id"], 12)
        self.assertEqual(w["wait_cause_che_name"], "TT02")
        self.assertFalse(w["excluded"])
        node_by_key = {n["key"]: n for n in snap.nodes}
        caused = [
            node_by_key[e["target"]]["che_id"]
            for e in snap.edges
            if e["type"] == "CAUSED_BY" and e["source"] == w["key"]
        ]
        self.assertEqual(caused, [12])

    def test_summary_top_causes_excludes_simulator_failures_and_skips(self):
        events, _ = _sample_epoch_inputs(EPOCH_A)
        # No CHE wait transitions -> only excluded skip/failure delays exist.
        snap = project_epoch_snapshot(EPOCH_A, events, [])
        store = InMemoryGraphStore()
        store.replace_epoch(snap)
        summary = store.query_summary(EPOCH_A)
        self.assertEqual(summary["real_delay_count"], 0)
        self.assertEqual(summary["excluded_delay_count"], 2)
        self.assertEqual(summary["top_causes"], [])


if __name__ == "__main__":
    unittest.main()
