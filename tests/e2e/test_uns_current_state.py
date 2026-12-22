"""Automated QA tests for the UNS Current-State Verification Suite (Plan 1).

Covers all four required pillars and all four lifecycle checkpoints:
  (a) Cold-subscriber broker snapshot vs live MiniTOS + OES DB parity at
      post-reset, mid-run, post-completion, and post-re-reset.
  (b) Stale / ghost retained topic detection after completion, cancellation,
      or reset, plus tombstone clearing verification.
  (c) Per-CHE Sparkplug B DBIRTH/DDATA vs OES EquipmentState parity (using real
      Sparkplug B protobuf payloads via contracts.sparkplug.codec).
  (d) Automated retain-flag policy audit (runtime messages + live static audit
      of MiniTOS, OES, and Godot publishers in this repository).
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parents[1]
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from sparkplug_codec import encode_payload  # noqa: E402
from uns_current_state import (  # noqa: E402
    CHECKPOINT_MID_RUN,
    CHECKPOINT_POST_COMPLETION,
    CHECKPOINT_POST_RE_RESET,
    CHECKPOINT_POST_RESET,
    PILLAR_A,
    PILLAR_B,
    PILLAR_C,
    PILLAR_D,
    BrokerMessage,
    BrokerSnapshot,
    DbSnapshot,
    audit_retain_policy,
    audit_source_publishers,
    check_che_sparkplug_parity,
    check_cold_subscriber_parity,
    check_stale_ghost_retained,
    classify_topic,
    main as cli_main,
    verify_uns_current_state,
)

ENT = "terminal-velocity"
SITE = "test-terminal"
ROOT = f"scms/v2/{ENT}/{SITE}"
GROUP = "terminal-velocity"
NODE = "test-terminal"
HOST_ID = "TERMINAL-OES"
SESSION_1 = "11111111-1111-1111-1111-111111111111"
SESSION_2 = "22222222-2222-2222-2222-222222222222"


def _json_msg(topic: str, body: dict, *, retain: bool) -> BrokerMessage:
    return BrokerMessage(
        topic=topic,
        payload=json.dumps(body, separators=(",", ":")).encode("utf-8"),
        retain=retain,
    )


def _tombstone(topic: str) -> BrokerMessage:
    return BrokerMessage(topic=topic, payload=b"", retain=True)


def _host_online(host_id: str = HOST_ID, state: str = "ONLINE", *, retain: bool = True) -> BrokerMessage:
    return BrokerMessage(
        topic=f"spBv1.0/STATE/{host_id}",
        payload=state.encode("utf-8"),
        retain=retain,
    )


def _spb_che_msg(
    msg_type: str,
    che: dict,
    *,
    session_id: str = SESSION_1,
    seq: int = 1,
    retain: bool = False,
    overrides: dict | None = None,
) -> BrokerMessage:
    device_id = che["sparkplug_device_id"]
    if msg_type == "DDEATH":
        payload = encode_payload([], sequence=seq)
    else:
        metrics = [
            {"name": "Identity/Id", "type": "Int32", "value": che["tos_che_id"]},
            {"name": "Identity/Name", "type": "String", "value": che["name"]},
            {"name": "Identity/EquipmentType", "type": "String", "value": che["equipment_type_code"]},
            {"name": "Session/Id", "type": "String", "value": session_id},
            {"name": "State/PoweredOn", "type": "Boolean", "value": che["powered_on"]},
            {"name": "State/Working", "type": "Boolean", "value": che["working"]},
            {"name": "State/IsAvailable", "type": "Boolean", "value": che["is_available"]},
            {"name": "State/IsDispatched", "type": "Boolean", "value": che["is_dispatched"]},
            {"name": "State/InMaintenance", "type": "Boolean", "value": che["is_in_maintenance"]},
            {"name": "Position/Latitude", "type": "Double", "value": che["latitude"]},
            {"name": "Position/Longitude", "type": "Double", "value": che["longitude"]},
            {"name": "Position/HeadingTrueNorthDeg", "type": "Float", "value": che["rotation"]},
            {"name": "Fuel/LevelPercent", "type": "Float", "value": che["fuel_level"]},
            {"name": "Energy/LevelPercent", "type": "Float", "value": che["energy_level"]},
            {"name": "Motion/DrivingSpeedMps", "type": "Float", "value": che["speed_mps"]},
            {"name": "Work/State", "type": "String", "value": che["work_state"]},
            {"name": "Location/CurrentBlockId", "type": "Int32", "value": che["current_block_id"]},
        ]
        if overrides:
            by_name = {m["name"]: m for m in metrics}
            for k, v in overrides.items():
                if k in by_name:
                    by_name[k]["value"] = v
                else:
                    metrics.append({"name": k, "type": "String", "value": str(v)})
        payload = encode_payload(metrics, sequence=seq)
    return BrokerMessage(
        topic=f"spBv1.0/{GROUP}/{msg_type}/{NODE}/{device_id}",
        payload=payload,
        retain=retain,
    )


def _fleet_equipment(*, working_ids: set[int] | None = None) -> dict[int, dict]:
    working_ids = working_ids or set()
    specs = [
        (1, "QC01", "QC", 36.1201, -5.4301, 0),
        (2, "TT01", "TT", 36.1211, -5.4311, 1),
        (3, "TT02", "TT", 36.1212, -5.4312, 1),
        (4, "TT03", "TT", 36.1213, -5.4313, 2),
        (5, "TT04", "TT", 36.1214, -5.4314, 2),
        (6, "RTG01", "RTG", 36.1221, -5.4321, 1),
        (7, "RTG02", "RTG", 36.1222, -5.4322, 2),
    ]
    fleet: dict[int, dict] = {}
    for che_id, name, code, lat, lon, block_id in specs:
        busy = che_id in working_ids
        fleet[che_id] = {
            "tos_che_id": che_id,
            "name": name,
            "sparkplug_device_id": name,
            "equipment_type_code": code,
            "powered_on": True,
            "working": busy,
            "is_available": not busy,
            "is_dispatched": busy,
            "is_in_maintenance": False,
            "device_connected": True,
            "data_valid": True,
            "latitude": lat,
            "longitude": lon,
            "rotation": 90.0,
            "fuel_level": 88.5,
            "energy_level": 100.0 if code in ("QC", "RTG") else 0.0,
            "speed_mps": 4.2 if (busy and code == "TT") else 0.0,
            "work_state": "working" if busy else "idle",
            "current_block_id": block_id,
        }
    return fleet


def _build_checkpoint_fixture(checkpoint: str) -> tuple[BrokerSnapshot, DbSnapshot]:
    """Build a fully consistent broker + DB pair for any of the 4 lifecycle checkpoints."""
    if checkpoint == CHECKPOINT_POST_RESET:
        epoch = "epoch-1"
        fleet = _fleet_equipment(working_ids=set())
        db = DbSnapshot(
            enterprise_code=ENT,
            site_code=SITE,
            host_id=HOST_ID,
            reset_epoch=epoch,
            session_id=SESSION_1,
            session_active=True,
            carrier_visits={10: {"id": 10, "status": "arrived"}},
            container_visits={100: {"id": 100, "status": "on_vessel"}},
            minitos_orders={},
            oes_orders={},
            equipment=fleet,
        )
        retained = [
            _host_online(),
            _json_msg(f"{ROOT}/tos/carrier-visits/10/state", {"status": "arrived", "reset_epoch": epoch}, retain=True),
            _json_msg(f"{ROOT}/tos/container-visits/100/state", {"status": "on_vessel", "reset_epoch": epoch}, retain=True),
            *[
                _json_msg(f"{ROOT}/oes/equipment/{cid}/state", {"status": "idle", "reset_epoch": epoch}, retain=True)
                for cid in fleet
            ],
        ]
        live = [_spb_che_msg("DBIRTH", che, session_id=SESSION_1, seq=idx) for idx, che in enumerate(fleet.values(), 1)]
        return BrokerSnapshot.from_messages(retained=retained, live=live), db

    if checkpoint == CHECKPOINT_MID_RUN:
        epoch = "epoch-1"
        fleet = _fleet_equipment(working_ids={1, 2, 6})
        db = DbSnapshot(
            enterprise_code=ENT,
            site_code=SITE,
            host_id=HOST_ID,
            reset_epoch=epoch,
            session_id=SESSION_1,
            session_active=True,
            carrier_visits={10: {"id": 10, "status": "in_operation"}},
            container_visits={100: {"id": 100, "status": "in_transit"}},
            minitos_orders={501: {"id": 501, "status": "in_progress"}},
            oes_orders={501: {"id": 501, "status": "in_progress"}},
            equipment=fleet,
        )
        retained = [
            _host_online(),
            _json_msg(f"{ROOT}/tos/carrier-visits/10/state", {"status": "in_operation", "reset_epoch": epoch}, retain=True),
            _json_msg(f"{ROOT}/tos/container-visits/100/state", {"status": "in_transit", "reset_epoch": epoch}, retain=True),
            _json_msg(f"{ROOT}/tos/orders/501/state", {"status": "in_progress", "reset_epoch": epoch}, retain=True),
            _json_msg(f"{ROOT}/oes/orders/501/state", {"status": "in_progress", "reset_epoch": epoch}, retain=True),
            *[
                _json_msg(
                    f"{ROOT}/oes/equipment/{cid}/state",
                    {"status": "working" if che["working"] else "idle", "reset_epoch": epoch},
                    retain=True,
                )
                for cid, che in fleet.items()
            ],
        ]
        live = [
            _json_msg(f"{ROOT}/tos/orders/501/released", {"schema": "scms.order.released.v1"}, retain=False),
            _json_msg(f"{ROOT}/oes/orders/501/execution", {"schema": "scms.execution.event.v1"}, retain=False),
            *[_spb_che_msg("DDATA", che, session_id=SESSION_1, seq=idx) for idx, che in enumerate(fleet.values(), 10)],
        ]
        return BrokerSnapshot.from_messages(retained=retained, live=live), db

    if checkpoint == CHECKPOINT_POST_COMPLETION:
        epoch = "epoch-1"
        fleet = _fleet_equipment(working_ids=set())
        db = DbSnapshot(
            enterprise_code=ENT,
            site_code=SITE,
            host_id=HOST_ID,
            reset_epoch=epoch,
            session_id=SESSION_1,
            session_active=True,
            carrier_visits={10: {"id": 10, "status": "complete"}},
            container_visits={100: {"id": 100, "status": "in_yard"}},
            minitos_orders={501: {"id": 501, "status": "completed"}},
            oes_orders={501: {"id": 501, "status": "completed"}},
            equipment=fleet,
        )
        retained = [
            _host_online(),
            # Terminal visit & completed orders are tombstoned (empty retained payload)
            _tombstone(f"{ROOT}/tos/carrier-visits/10/state"),
            _tombstone(f"{ROOT}/tos/orders/501/state"),
            _tombstone(f"{ROOT}/oes/orders/501/state"),
            _json_msg(f"{ROOT}/tos/container-visits/100/state", {"status": "in_yard", "reset_epoch": epoch}, retain=True),
            *[
                _json_msg(f"{ROOT}/oes/equipment/{cid}/state", {"status": "idle", "reset_epoch": epoch}, retain=True)
                for cid in fleet
            ],
        ]
        live = [_spb_che_msg("DDATA", che, session_id=SESSION_1, seq=idx) for idx, che in enumerate(fleet.values(), 20)]
        return BrokerSnapshot.from_messages(retained=retained, live=live), db

    if checkpoint == CHECKPOINT_POST_RE_RESET:
        epoch = "epoch-2"
        fleet = _fleet_equipment(working_ids=set())
        db = DbSnapshot(
            enterprise_code=ENT,
            site_code=SITE,
            host_id=HOST_ID,
            reset_epoch=epoch,
            session_id=SESSION_2,
            session_active=True,
            carrier_visits={20: {"id": 20, "status": "arrived"}},
            container_visits={200: {"id": 200, "status": "on_vessel"}},
            minitos_orders={},
            oes_orders={},
            equipment=fleet,
        )
        retained = [
            _host_online(),
            _json_msg(f"{ROOT}/tos/carrier-visits/20/state", {"status": "arrived", "reset_epoch": epoch}, retain=True),
            _json_msg(f"{ROOT}/tos/container-visits/200/state", {"status": "on_vessel", "reset_epoch": epoch}, retain=True),
            *[
                _json_msg(f"{ROOT}/oes/equipment/{cid}/state", {"status": "idle", "reset_epoch": epoch}, retain=True)
                for cid in fleet
            ],
        ]
        live = [_spb_che_msg("DBIRTH", che, session_id=SESSION_2, seq=idx) for idx, che in enumerate(fleet.values(), 1)]
        return BrokerSnapshot.from_messages(retained=retained, live=live), db

    raise AssertionError(f"Unexpected checkpoint {checkpoint}")


class TestLifecycleCheckpointsEndToEnd(unittest.TestCase):
    """All 4 pillars pass cleanly across all 4 lifecycle checkpoints."""

    def test_all_four_checkpoints_pass_cleanly(self):
        for cp in (
            CHECKPOINT_POST_RESET,
            CHECKPOINT_MID_RUN,
            CHECKPOINT_POST_COMPLETION,
            CHECKPOINT_POST_RE_RESET,
        ):
            with self.subTest(checkpoint=cp):
                snap, db = _build_checkpoint_fixture(cp)
                report = verify_uns_current_state(snap, db, checkpoint=cp, include_source_audit=True)
                self.assertTrue(report.passed, msg=report.to_markdown())
                self.assertEqual(len(report.errors), 0)
                self.assertEqual(len(report.warnings), 0)
                summary = report.summary_by_pillar()
                for pillar in (PILLAR_A, PILLAR_B, PILLAR_C, PILLAR_D):
                    self.assertTrue(summary[pillar]["passed"])


class TestPillarAColdSubscriberParity(unittest.TestCase):
    """Pillar (a): cold-subscriber broker snapshot vs live MiniTOS + OES DB parity."""

    def test_fails_when_host_state_missing_or_offline(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RESET)
        snap.retained_messages.pop(f"spBv1.0/STATE/{HOST_ID}")
        snap.host_states.pop(HOST_ID, None)
        findings = check_cold_subscriber_parity(snap, db, checkpoint=CHECKPOINT_POST_RESET)
        self.assertIn("missing_host_state_retained", {f.code for f in findings})

        snap2, db2 = _build_checkpoint_fixture(CHECKPOINT_POST_RESET)
        snap2 = BrokerSnapshot.from_messages(
            retained=[_host_online(state="OFFLINE"), *[m for t, m in snap2.retained_messages.items() if t != f"spBv1.0/STATE/{HOST_ID}"]],
            live=snap2.live_messages,
        )
        findings2 = check_cold_subscriber_parity(snap2, db2, checkpoint=CHECKPOINT_POST_RESET)
        self.assertIn("host_state_not_online", {f.code for f in findings2})

    def test_fails_on_missing_retained_entity_in_strict_mode_warns_in_baseline_mode(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        snap.retained_messages.pop(f"{ROOT}/oes/orders/501/state")

        strict = check_cold_subscriber_parity(snap, db, checkpoint=CHECKPOINT_MID_RUN, require_retained_business_state=True)
        self.assertEqual([f.code for f in strict], ["missing_retained_entity_state"])
        self.assertEqual(strict[0].severity, "error")

        compat = check_cold_subscriber_parity(snap, db, checkpoint=CHECKPOINT_MID_RUN, require_retained_business_state=False)
        self.assertEqual([f.code for f in compat], ["missing_retained_entity_state"])
        self.assertEqual(compat[0].severity, "warning")

    def test_fails_on_status_mismatch_between_broker_and_db(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        snap.retained_messages[f"{ROOT}/oes/orders/501/state"] = _json_msg(
            f"{ROOT}/oes/orders/501/state",
            {"status": "released", "reset_epoch": "epoch-1"},
            retain=True,
        )
        findings = check_cold_subscriber_parity(snap, db, checkpoint=CHECKPOINT_MID_RUN)
        self.assertIn("entity_status_mismatch", {f.code for f in findings})

    def test_fails_on_stale_reset_epoch_after_re_reset(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RE_RESET)
        snap.retained_messages[f"{ROOT}/tos/carrier-visits/20/state"] = _json_msg(
            f"{ROOT}/tos/carrier-visits/20/state",
            {"status": "arrived", "reset_epoch": "epoch-1"},
            retain=True,
        )
        findings = check_cold_subscriber_parity(snap, db, checkpoint=CHECKPOINT_POST_RE_RESET)
        self.assertIn("reset_epoch_mismatch", {f.code for f in findings})


class TestPillarBStaleGhostRetained(unittest.TestCase):
    """Pillar (b): stale/ghost retained topic detection after completion, cancellation, or reset."""

    def test_flags_ghost_entity_not_in_db(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RE_RESET)
        snap.retained_messages[f"{ROOT}/oes/orders/999/state"] = _json_msg(
            f"{ROOT}/oes/orders/999/state",
            {"status": "in_progress", "reset_epoch": "epoch-2"},
            retain=True,
        )
        findings = check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_POST_RE_RESET)
        self.assertIn("ghost_retained_entity", {f.code for f in findings})

    def test_flags_un_tombstoned_completed_and_cancelled_entities(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_COMPLETION)
        # Re-inject un-tombstoned retained state for completed order 501
        snap.retained_messages[f"{ROOT}/oes/orders/501/state"] = _json_msg(
            f"{ROOT}/oes/orders/501/state",
            {"status": "completed", "reset_epoch": "epoch-1"},
            retain=True,
        )
        # Also add a cancelled order still retained
        db.oes_orders[502] = {"id": 502, "status": "cancelled"}
        snap.retained_messages[f"{ROOT}/oes/orders/502/state"] = _json_msg(
            f"{ROOT}/oes/orders/502/state",
            {"status": "cancelled", "reset_epoch": "epoch-1"},
            retain=True,
        )
        findings = check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_POST_COMPLETION)
        stale_topics = {f.topic for f in findings if f.code == "stale_terminal_retained_entity"}
        self.assertEqual(stale_topics, {f"{ROOT}/oes/orders/501/state", f"{ROOT}/oes/orders/502/state"})

    def test_flags_retained_event_or_sparkplug_device_topic(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        snap.retained_messages[f"{ROOT}/oes/orders/501/execution"] = _json_msg(
            f"{ROOT}/oes/orders/501/execution", {"schema": "scms.execution.event.v1"}, retain=True
        )
        snap.retained_messages[f"spBv1.0/{GROUP}/DBIRTH/{NODE}/QC01"] = _spb_che_msg(
            "DBIRTH", db.equipment[1], retain=True
        )
        findings = check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_MID_RUN)
        illegal = {f.topic for f in findings if f.code == "illegal_retained_non_state_topic"}
        self.assertEqual(
            illegal,
            {f"{ROOT}/oes/orders/501/execution", f"spBv1.0/{GROUP}/DBIRTH/{NODE}/QC01"},
        )

    def test_flags_foreign_site_and_stale_epoch_retained(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RE_RESET)
        snap.retained_messages["scms/v2/other-ent/other-site/oes/orders/1/state"] = _json_msg(
            "scms/v2/other-ent/other-site/oes/orders/1/state",
            {"status": "in_progress", "reset_epoch": "epoch-2"},
            retain=True,
        )
        snap.retained_messages[f"{ROOT}/tos/container-visits/200/state"] = _json_msg(
            f"{ROOT}/tos/container-visits/200/state",
            {"status": "on_vessel", "reset_epoch": "epoch-1"},
            retain=True,
        )
        findings = check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_POST_RE_RESET)
        codes = {f.code for f in findings}
        self.assertIn("foreign_site_retained_topic", codes)
        self.assertIn("stale_reset_epoch_retained", codes)


class TestPillarCCheSparkplugParity(unittest.TestCase):
    """Pillar (c): per-CHE Sparkplug B DBIRTH/DDATA vs OES EquipmentState parity."""

    def test_flags_missing_che_in_sparkplug(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        snap.che_sparkplug_by_device.pop("RTG02")
        findings = check_che_sparkplug_parity(snap, db, checkpoint=CHECKPOINT_MID_RUN)
        self.assertEqual([f.code for f in findings], ["missing_che_sparkplug"])
        self.assertIn("RTG02", findings[0].entity)

    def test_flags_ghost_che_in_sparkplug(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        ghost_che = dict(db.equipment[7], tos_che_id=99, name="RTG99", sparkplug_device_id="RTG99")
        snap = BrokerSnapshot.from_messages(
            retained=list(snap.retained_messages.values()),
            live=snap.live_messages + [_spb_che_msg("DBIRTH", ghost_che, seq=99)],
        )
        findings = check_che_sparkplug_parity(snap, db, checkpoint=CHECKPOINT_MID_RUN)
        self.assertIn("ghost_che_sparkplug", {f.code for f in findings})

    def test_flags_session_id_boolean_numeric_work_state_and_block_drift(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        corrupted = _spb_che_msg(
            "DDATA",
            db.equipment[2],
            session_id="99999999-9999-9999-9999-999999999999",
            seq=42,
            overrides={
                "State/IsAvailable": True,  # DB has False
                "Position/Latitude": 36.9999,  # DB has 36.1211
                "Work/State": "idle",  # DB has "working"
                "Location/CurrentBlockId": 2,  # DB has 1
            },
        )
        snap2 = BrokerSnapshot.from_messages(
            retained=list(snap.retained_messages.values()),
            live=snap.live_messages + [corrupted],
        )
        findings = check_che_sparkplug_parity(snap2, db, checkpoint=CHECKPOINT_MID_RUN)
        codes = {f.code for f in findings}
        self.assertEqual(
            codes,
            {
                "che_session_id_mismatch",
                "che_boolean_metric_drift",
                "che_numeric_metric_drift",
                "che_work_state_drift",
                "che_block_mismatch",
            },
        )

    def test_flags_ddeath_connection_state_mismatch(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        ddeath = _spb_che_msg("DDEATH", db.equipment[6], seq=55)
        snap2 = BrokerSnapshot.from_messages(
            retained=list(snap.retained_messages.values()),
            live=snap.live_messages + [ddeath],
        )
        findings = check_che_sparkplug_parity(snap2, db, checkpoint=CHECKPOINT_MID_RUN)
        self.assertEqual([f.code for f in findings], ["che_connection_state_mismatch"])


class TestPillarDRetainPolicyAudit(unittest.TestCase):
    """Pillar (d): runtime retain-flag policy audit + live static codebase publisher audit."""

    def test_classify_all_known_topic_families(self):
        must_retain = [
            f"spBv1.0/STATE/{HOST_ID}",
            f"{ROOT}/tos/site/state",
            f"{ROOT}/tos/carrier-visits/1/state",
            f"{ROOT}/tos/container-visits/2/state",
            f"{ROOT}/tos/orders/3/state",
            f"{ROOT}/oes/orders/4/state",
            f"{ROOT}/oes/equipment/5/state",
        ]
        must_not_retain = [
            f"{ROOT}/tos/site/created",
            f"{ROOT}/tos/configuration/published",
            f"{ROOT}/tos/orders/3/released",
            f"{ROOT}/tos/carrier-visits/1/status-changed",
            f"{ROOT}/tos/container-visits/2/status-changed",
            f"{ROOT}/oes/orders/4/execution",
            f"{ROOT}/oes/equipment/5/state-changed",
            f"spBv1.0/{GROUP}/NBIRTH/{NODE}",
            f"spBv1.0/{GROUP}/NDEATH/{NODE}",
            f"spBv1.0/{GROUP}/NDATA/{NODE}",
            f"spBv1.0/{GROUP}/NCMD/{NODE}",
            f"spBv1.0/{GROUP}/DBIRTH/{NODE}/QC01",
            f"spBv1.0/{GROUP}/DDEATH/{NODE}/QC01",
            f"spBv1.0/{GROUP}/DDATA/{NODE}/QC01",
            f"spBv1.0/{GROUP}/DCMD/{NODE}/QC01",
        ]
        for topic in must_retain:
            rule, _ = classify_topic(topic)
            self.assertIsNotNone(rule, msg=topic)
            self.assertTrue(rule.expected_retain, msg=topic)
        for topic in must_not_retain:
            rule, _ = classify_topic(topic)
            self.assertIsNotNone(rule, msg=topic)
            self.assertFalse(rule.expected_retain, msg=topic)

        unknown_rule, _ = classify_topic(f"{ROOT}/mystery/topic")
        self.assertIsNone(unknown_rule)

    def test_runtime_retain_audit_catches_violations_and_unclassified_topics(self):
        snap = BrokerSnapshot.from_messages(
            retained=[
                _host_online(),
                _json_msg(f"{ROOT}/oes/orders/1/execution", {"ok": True}, retain=True),
            ],
            live=[
                _json_msg(f"{ROOT}/oes/orders/1/state", {"status": "released"}, retain=False),
                _json_msg(f"{ROOT}/unclassified/custom", {"x": 1}, retain=False),
            ],
        )
        findings = audit_retain_policy(snap)
        by_topic = {f.topic: f.code for f in findings}
        self.assertEqual(by_topic[f"{ROOT}/oes/orders/1/execution"], "retain_flag_violation")
        self.assertEqual(by_topic[f"{ROOT}/oes/orders/1/state"], "retain_flag_violation")
        self.assertEqual(by_topic[f"{ROOT}/unclassified/custom"], "unclassified_topic")

    def test_static_codebase_publisher_audit_passes_on_current_repo(self):
        findings = audit_source_publishers(_REPO_ROOT)
        self.assertEqual(findings, [], msg=f"Unexpected static retain audit findings: {findings}")

    def test_cli_audit_source_only_writes_json_and_md_reports(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            jpath = Path(tmpdir) / "report.json"
            mpath = Path(tmpdir) / "report.md"
            rc = cli_main([
                "--audit-source-only",
                "--checkpoint", CHECKPOINT_POST_RESET,
                "--report-json", str(jpath),
                "--report-md", str(mpath),
            ])
            self.assertEqual(rc, 0)
            doc = json.loads(jpath.read_text(encoding="utf-8"))
            self.assertTrue(doc["passed"])
            self.assertEqual(doc["error_count"], 0)
            self.assertIn("UNS Current-State Verification Report", mpath.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
