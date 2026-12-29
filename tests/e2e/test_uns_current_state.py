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
    collect_broker_snapshot,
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
            {"name": "Location/CurrentBlockId", "type": "Int32", "value": che["raw_state"]["Location/CurrentBlockId"]},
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
            # OES EquipmentState has no current_block_id column (TL m-1): the last
            # device metrics, including Location/CurrentBlockId, live in raw_state.
            "raw_state": {"Location/CurrentBlockId": block_id},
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
            container_visits={100: {"id": 100, "status": "OnVessel"}},
            minitos_orders={},
            oes_orders={},
            equipment=fleet,
            minitos_state_loaded=True,
        )
        retained = [
            _host_online(),
            _json_msg(f"{ROOT}/tos/carrier-visits/10/state", {"status": "arrived", "reset_epoch": epoch}, retain=True),
            _json_msg(f"{ROOT}/tos/container-visits/100/state", {"status": "OnVessel", "reset_epoch": epoch}, retain=True),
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
            carrier_visits={10: {"id": 10, "status": "InOperation"}},
            container_visits={100: {"id": 100, "status": "OnEquipment"}},
            minitos_orders={501: {"id": 501, "status": "in_progress"}},
            oes_orders={501: {"id": 501, "status": "in_progress"}},
            equipment=fleet,
            minitos_state_loaded=True,
        )
        retained = [
            _host_online(),
            _json_msg(f"{ROOT}/tos/carrier-visits/10/state", {"status": "InOperation", "reset_epoch": epoch}, retain=True),
            _json_msg(f"{ROOT}/tos/container-visits/100/state", {"status": "OnEquipment", "reset_epoch": epoch}, retain=True),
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
            carrier_visits={10: {"id": 10, "status": "Complete"}},
            container_visits={100: {"id": 100, "status": "AtYard"}},
            minitos_orders={501: {"id": 501, "status": "complete"}},
            oes_orders={501: {"id": 501, "status": "completed"}},
            equipment=fleet,
            minitos_state_loaded=True,
        )
        retained = [
            _host_online(),
            # CarrierVisit 'Complete' (Work complete) is still at berth: stays retained
            # until 'Departed' (SME post-merge review of PR #177, D-117/D-130).
            _json_msg(f"{ROOT}/tos/carrier-visits/10/state", {"status": "Complete", "reset_epoch": epoch}, retain=True),
            # Completed orders are tombstoned (empty retained payload)
            _tombstone(f"{ROOT}/tos/orders/501/state"),
            _tombstone(f"{ROOT}/oes/orders/501/state"),
            _json_msg(f"{ROOT}/tos/container-visits/100/state", {"status": "AtYard", "reset_epoch": epoch}, retain=True),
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
            container_visits={200: {"id": 200, "status": "OnVessel"}},
            minitos_orders={},
            oes_orders={},
            equipment=fleet,
            minitos_state_loaded=True,
        )
        retained = [
            _host_online(),
            _json_msg(f"{ROOT}/tos/carrier-visits/20/state", {"status": "arrived", "reset_epoch": epoch}, retain=True),
            _json_msg(f"{ROOT}/tos/container-visits/200/state", {"status": "OnVessel", "reset_epoch": epoch}, retain=True),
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

    def test_retained_execution_context_with_current_epoch_is_expected_at_post_reset(self):
        # D-152 / TL B-1: tos/execution-context is retained so a late Historian receives it.
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RESET)
        topic = f"{ROOT}/tos/execution-context"
        snap.retained_messages[topic] = _json_msg(
            topic,
            {"schema": "scms.site.execution-context.v1", "reset_epoch": db.reset_epoch},
            retain=True,
        )
        findings = check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_POST_RESET)
        self.assertEqual([f for f in findings if f.topic == topic and f.severity == "error"], [])
        policy = audit_retain_policy(snap)
        self.assertEqual([f for f in policy if f.topic == topic], [])
        rule, _ = classify_topic(topic)
        self.assertIsNotNone(rule)
        self.assertTrue(rule.expected_retain)

    def test_retained_execution_context_with_stale_or_missing_epoch_fails_post_reset(self):
        topic = f"{ROOT}/tos/execution-context"
        for body in (
            {"schema": "scms.site.execution-context.v1", "reset_epoch": "epoch-0"},
            {"schema": "scms.site.execution-context.v1"},
        ):
            snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RESET)
            snap.retained_messages[topic] = _json_msg(topic, body, retain=True)
            findings = check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_POST_RESET)
            stale = [f for f in findings if f.topic == topic and f.code == "stale_reset_epoch_retained"]
            self.assertEqual(len(stale), 1, body)

    def test_flags_foreign_site_and_stale_epoch_retained(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RE_RESET)
        snap.retained_messages["scms/v2/other-ent/other-site/oes/orders/1/state"] = _json_msg(
            "scms/v2/other-ent/other-site/oes/orders/1/state",
            {"status": "in_progress", "reset_epoch": "epoch-2"},
            retain=True,
        )
        snap.retained_messages[f"{ROOT}/tos/container-visits/200/state"] = _json_msg(
            f"{ROOT}/tos/container-visits/200/state",
            {"status": "OnVessel", "reset_epoch": "epoch-1"},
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
            f"{ROOT}/tos/execution-context",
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
                # TL m-3: a live update of a retained state topic is delivered with retain=0.
                _json_msg(f"{ROOT}/oes/orders/1/state", {"status": "released"}, retain=False),
                _json_msg(f"{ROOT}/unclassified/custom", {"x": 1}, retain=False),
            ],
        )
        findings = audit_retain_policy(snap)
        by_topic = {f.topic: f.code for f in findings}
        self.assertEqual(by_topic[f"{ROOT}/oes/orders/1/execution"], "retain_flag_violation")
        self.assertNotIn(f"{ROOT}/oes/orders/1/state", by_topic)
        self.assertEqual(by_topic[f"{ROOT}/unclassified/custom"], "unclassified_topic")

    def test_runtime_retain_audit_flags_live_event_delivered_with_retain_true(self):
        snap = BrokerSnapshot.from_messages(
            live=[_json_msg(f"{ROOT}/oes/orders/1/execution", {"ok": True}, retain=True)],
        )
        self.assertEqual([f.code for f in audit_retain_policy(snap)], ["retain_flag_violation"])

    def test_runtime_retain_audit_flags_state_topic_retained_delivery_without_retain(self):
        # A retained-state topic present in the retained snapshot but delivered retain=0 is drift.
        snap = BrokerSnapshot(retained_messages={
            f"{ROOT}/oes/orders/1/state": _json_msg(f"{ROOT}/oes/orders/1/state", {"status": "released"}, retain=False),
        })
        self.assertEqual([f.code for f in audit_retain_policy(snap)], ["retain_flag_violation"])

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




class TestSmeCarrierVisitTerminalStatuses(unittest.TestCase):
    """SME post-merge review of PR #177 (Rabbid, D-021): CarrierVisit 'Complete'
    ("Work complete") is still at berth and stays retained until 'Departed'
    (D-117/D-130). ContainerVisit 'Completed'/'Departed' are terminal."""

    CV_TOPIC = f"{ROOT}/tos/carrier-visits/10/state"
    CTV_TOPIC = f"{ROOT}/tos/container-visits/100/state"

    def _post_completion(self, carrier_status, *, carrier_retained=True, container_status=None,
                         container_retained=True):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_COMPLETION)
        db.carrier_visits[10]["status"] = carrier_status
        if carrier_retained:
            snap.retained_messages[self.CV_TOPIC] = _json_msg(
                self.CV_TOPIC, {"status": carrier_status, "reset_epoch": "epoch-1"}, retain=True)
        else:
            # A tombstone clears the retained topic (BrokerSnapshot.from_messages drops it).
            snap.retained_messages.pop(self.CV_TOPIC, None)
        if container_status is not None:
            db.container_visits[100]["status"] = container_status
            if container_retained:
                snap.retained_messages[self.CTV_TOPIC] = _json_msg(
                    self.CTV_TOPIC, {"status": container_status, "reset_epoch": "epoch-1"}, retain=True)
            else:
                snap.retained_messages.pop(self.CTV_TOPIC, None)
        return snap, db

    @staticmethod
    def _errors(findings):
        return [f for f in findings if f.severity == "error"]

    def _pillar_a(self, snap, db, strict=True):
        return check_cold_subscriber_parity(
            snap, db, checkpoint=CHECKPOINT_POST_COMPLETION, require_retained_business_state=strict)

    def _pillar_b(self, snap, db):
        return check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_POST_COMPLETION)

    def test_terminal_sets_are_split(self):
        self.assertNotIn("complete", uns.TERMINAL_CARRIER_VISIT_STATUSES)
        self.assertNotIn("completed", uns.TERMINAL_CARRIER_VISIT_STATUSES)
        self.assertIn("departed", uns.TERMINAL_CARRIER_VISIT_STATUSES)
        self.assertIn("completed", uns.TERMINAL_CONTAINER_VISIT_STATUSES)
        self.assertIn("departed", uns.TERMINAL_CONTAINER_VISIT_STATUSES)

    def test_carrier_visit_complete_retained_is_active(self):
        snap, db = self._post_completion("Complete")
        a = self._pillar_a(snap, db, strict=True)
        self.assertEqual(self._errors(a), [], [f.message for f in a])
        self.assertNotIn("missing_retained_entity_state", {f.code for f in a if self.CV_TOPIC == f.topic})
        b = self._pillar_b(snap, db)
        self.assertNotIn("stale_terminal_retained_entity", {f.code for f in b if f.topic == self.CV_TOPIC})
        self.assertEqual(self._errors(b), [], [f.message for f in b])

    def test_carrier_visit_complete_missing_retained_state_is_flagged_in_strict_mode(self):
        snap, db = self._post_completion("Complete", carrier_retained=False)
        a = self._pillar_a(snap, db, strict=True)
        missing = {f.topic for f in a if f.code == "missing_retained_entity_state" and f.severity == "error"}
        self.assertIn(self.CV_TOPIC, missing)

    def test_carrier_visit_departed_retained_is_stale_terminal(self):
        snap, db = self._post_completion("Departed")
        b = self._pillar_b(snap, db)
        stale = {f.topic for f in b if f.code == "stale_terminal_retained_entity"}
        self.assertEqual(stale, {self.CV_TOPIC})

    def test_carrier_visit_departed_tombstoned_passes(self):
        snap, db = self._post_completion("Departed", carrier_retained=False)
        b = self._pillar_b(snap, db)
        self.assertEqual(self._errors(b), [], [f.message for f in b])
        a = self._pillar_a(snap, db, strict=True)
        self.assertNotIn(self.CV_TOPIC, {f.topic for f in a if f.code == "missing_retained_entity_state"})

    def test_carrier_visit_cancelled_retained_is_stale_terminal(self):
        for status in ("cancelled", "canceled"):
            snap, db = self._post_completion(status)
            stale = {f.topic for f in self._pillar_b(snap, db) if f.code == "stale_terminal_retained_entity"}
            self.assertEqual(stale, {self.CV_TOPIC}, status)

    def test_container_visit_terminal_statuses_still_flagged_when_retained(self):
        for status in ("Completed", "completed", "Departed", "cancelled"):
            snap, db = self._post_completion("Complete", container_status=status)
            stale = {f.topic for f in self._pillar_b(snap, db) if f.code == "stale_terminal_retained_entity"}
            self.assertEqual(stale, {self.CTV_TOPIC}, status)

    def test_container_visit_terminal_tombstoned_passes(self):
        for status in ("Completed", "Departed"):
            snap, db = self._post_completion("Complete", container_status=status, container_retained=False)
            self.assertEqual(self._errors(self._pillar_b(snap, db)), [], status)

    def test_container_visit_active_statuses_are_not_terminal(self):
        for status in ("Preadvised", "OnEquipment", "AtYard", "OnVessel"):
            snap, db = self._post_completion("Complete", container_status=status)
            self.assertEqual(self._errors(self._pillar_b(snap, db)), [], status)
            a = self._pillar_a(snap, db, strict=True)
            self.assertEqual(self._errors(a), [], (status, [f.message for f in a]))

    def test_post_completion_fixture_keeps_carrier_visit_complete_retained(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_COMPLETION)
        self.assertEqual(db.carrier_visits[10]["status"], "Complete")
        msg = snap.retained_messages[self.CV_TOPIC]
        self.assertTrue(msg.payload)
        report = verify_uns_current_state(
            snap, db, checkpoint=CHECKPOINT_POST_COMPLETION, require_retained_business_state=True)
        self.assertTrue(report.passed, [f.message for f in report.findings if f.severity == "error"])

if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# TL review of PR #177 (f3a04c3): M-1, M-2, m-1, m-2, n-1, n-2, n-3
# ---------------------------------------------------------------------------

import uns_current_state as uns  # noqa: E402


def _copy_repo_sources(tmp_repo: Path) -> None:
    import shutil
    for scan_root in ("apps/minitos", "apps/terminal-oes", "apps/historian", "apps/simulator-runner",
                      "clients/godot-open-terminal"):
        src = _REPO_ROOT / scan_root
        if src.is_dir():
            shutil.copytree(src, tmp_repo / scan_root, ignore=shutil.ignore_patterns(
                "__pycache__", "node_modules", ".godot"))


class TestTlReviewFixes(unittest.TestCase):
    # ---- M-1: MiniTOS state loading ----
    def test_m1_probe_output_parser_reads_marker_line(self):
        out = "some banner\nUNS_MINITOS_JSON {\"ok\": true, \"reset_epoch\": \"e1\"}\n"
        self.assertEqual(uns.parse_minitos_probe_output(out)["reset_epoch"], "e1")
        with self.assertRaises(uns.MinitosStateError):
            uns.parse_minitos_probe_output("no marker here\n")

    def test_m1_apply_minitos_state_fills_entities_and_epoch(self):
        db = DbSnapshot(enterprise_code=ENT, site_code=SITE)
        uns.apply_minitos_state(db, {
            "ok": True, "reset_epoch": "epoch-9",
            "site": {"lifecycle_status": "published"},
            "carrier_visits": [{"id": 10, "status": "Arrived"}],
            "container_visits": [{"id": 100, "status": "OnVessel"}, {"id": 101, "status": "OnVessel"}],
            "orders": [{"id": 501, "status": "released"}],
        }, "test")
        self.assertTrue(db.minitos_state_loaded)
        self.assertEqual(db.reset_epoch, "epoch-9")
        self.assertEqual(set(db.carrier_visits), {10})
        self.assertEqual(set(db.container_visits), {100, 101})
        self.assertEqual(set(db.minitos_orders), {501})
        self.assertEqual(db.site_lifecycle_status, "published")

    def test_m1_retained_minitos_state_is_not_ghost_when_minitos_not_loaded(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        db.minitos_state_loaded = False
        db.minitos_orders = {}
        findings = check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_MID_RUN)
        codes = [f.code for f in findings]
        self.assertNotIn("ghost_retained_entity", codes)
        self.assertIn("minitos_state_not_loaded", codes)

    def test_m1_retained_minitos_state_for_unknown_order_is_ghost_when_loaded(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        snap.retained_messages[f"{ROOT}/tos/orders/999/state"] = _json_msg(
            f"{ROOT}/tos/orders/999/state", {"status": "released", "reset_epoch": "epoch-1"}, retain=True)
        findings = check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_MID_RUN)
        self.assertIn("ghost_retained_entity", [f.code for f in findings])

    def test_m1_probe_script_is_read_only(self):
        text = (_THIS_DIR / "probe_minitos_state.py").read_text(encoding="utf-8")
        for forbidden in (".save(", ".delete(", ".update(", ".create(", "reset_scenario"):
            self.assertNotIn(forbidden, text)
        self.assertIn("UNS_MINITOS_JSON", text)
        self.assertIn("ScenarioResetEpoch", text)

    # ---- M-2: pillar (c) never silently passes with 0 CHEs observed ----
    def test_m2_no_sparkplug_observed_is_not_observed_not_pass(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RESET)
        db.session_active = False
        snap = BrokerSnapshot.from_messages(retained=list(snap.retained_messages.values()), live=[])
        report = verify_uns_current_state(snap, db, checkpoint=CHECKPOINT_POST_RESET,
                                          require_retained_business_state=False)
        self.assertEqual(report.summary_by_pillar()[PILLAR_C]["status"], "NOT_OBSERVED")
        self.assertIn("sparkplug_not_observed", [f.code for f in report.findings])
        self.assertTrue(report.passed)  # warning in baseline mode
        self.assertIn("NOT_OBSERVED", report.to_markdown())

    def test_m2_no_sparkplug_observed_is_error_in_strict_mode(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        snap = BrokerSnapshot.from_messages(retained=list(snap.retained_messages.values()), live=[])
        report = verify_uns_current_state(snap, db, checkpoint=CHECKPOINT_MID_RUN,
                                          require_retained_business_state=True)
        self.assertFalse(report.passed)
        self.assertEqual(report.summary_by_pillar()[PILLAR_C]["status"], "FAIL")

    def test_m2_observed_sparkplug_reports_pillar_c_pass(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        report = verify_uns_current_state(snap, db, checkpoint=CHECKPOINT_MID_RUN)
        self.assertEqual(report.summary_by_pillar()[PILLAR_C]["status"], "PASS")
        self.assertEqual(report.metadata["sparkplug_che_count"], 7)
        self.assertTrue(report.metadata["session_active"])

    def test_m2_rebirth_requested_without_active_session_warns(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RESET)
        report = verify_uns_current_state(snap, db, checkpoint=CHECKPOINT_POST_RESET,
                                          require_retained_business_state=False,
                                          rebirth_requested=True, rebirth_target=None)
        self.assertIn("rebirth_requested_without_active_session", [f.code for f in report.findings])
        self.assertIs(report.metadata["rebirth_answered"], False)

    def test_m2_rebirth_requested_but_unanswered_warns(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        snap = BrokerSnapshot.from_messages(retained=list(snap.retained_messages.values()), live=[])
        report = verify_uns_current_state(snap, db, checkpoint=CHECKPOINT_MID_RUN,
                                          require_retained_business_state=False,
                                          rebirth_requested=True, rebirth_target=("g", "n"))
        self.assertIn("rebirth_not_answered", [f.code for f in report.findings])

    # ---- m-1: block parity from OES raw_state ----
    def test_m1minor_block_parity_reads_raw_state(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        db.equipment[2]["raw_state"] = {"Location/CurrentBlockId": 2}  # Sparkplug says 1
        findings = check_che_sparkplug_parity(snap, db, checkpoint=CHECKPOINT_MID_RUN)
        self.assertEqual([f.code for f in findings], ["che_block_mismatch"])

    def test_m1minor_oes_current_block_id_helper(self):
        self.assertEqual(uns.oes_current_block_id({"raw_state": {"Location/CurrentBlockId": 3}}), 3)
        self.assertIsNone(uns.oes_current_block_id({"raw_state": {}}))

    # ---- n-1 / n-2 / n-3 ----
    def test_n1_missing_reset_epoch_in_retained_state_warns_or_errors(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_POST_RE_RESET)
        snap.retained_messages[f"{ROOT}/tos/carrier-visits/20/state"] = _json_msg(
            f"{ROOT}/tos/carrier-visits/20/state", {"status": "arrived"}, retain=True)
        compat = check_cold_subscriber_parity(snap, db, checkpoint=CHECKPOINT_POST_RE_RESET,
                                              require_retained_business_state=False)
        hit = [f for f in compat if f.code == "missing_reset_epoch_in_retained_state"]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0].severity, "warning")
        strict = check_cold_subscriber_parity(snap, db, checkpoint=CHECKPOINT_POST_RE_RESET,
                                              require_retained_business_state=True)
        self.assertEqual([f.severity for f in strict if f.code == "missing_reset_epoch_in_retained_state"], ["error"])
        b = check_stale_ghost_retained(snap, db, checkpoint=CHECKPOINT_POST_RE_RESET)
        self.assertIn("missing_reset_epoch_in_retained_state", [f.code for f in b])

    def test_n2_undecodable_sparkplug_payload_is_reported(self):
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        bad = BrokerMessage(topic=f"spBv1.0/{GROUP}/DDATA/{NODE}/QC01", payload=b"\xff\xff\xffnot-protobuf", retain=False)
        snap2 = BrokerSnapshot.from_messages(retained=list(snap.retained_messages.values()),
                                             live=snap.live_messages + [bad])
        self.assertEqual(len(snap2.sparkplug_decode_failures), 1)
        findings = check_che_sparkplug_parity(snap2, db, checkpoint=CHECKPOINT_MID_RUN)
        self.assertIn("sparkplug_decode_failed", [f.code for f in findings])

    def test_n3_equipment_status_is_derived_from_flags(self):
        self.assertEqual(uns.derived_equipment_status({"device_connected": False}), "offline")
        self.assertEqual(uns.derived_equipment_status(
            {"device_connected": True, "powered_on": True, "working": True}), "working")
        self.assertEqual(uns.derived_equipment_status(
            {"device_connected": True, "powered_on": True, "working": False}), "idle")
        snap, db = _build_checkpoint_fixture(CHECKPOINT_MID_RUN)
        snap.retained_messages[f"{ROOT}/oes/equipment/2/state"] = _json_msg(
            f"{ROOT}/oes/equipment/2/state", {"status": "idle", "reset_epoch": "epoch-1"}, retain=True)
        findings = check_cold_subscriber_parity(snap, db, checkpoint=CHECKPOINT_MID_RUN)
        self.assertIn("entity_status_mismatch", [f.code for f in findings])  # TT01 is working mid-run
        snap2, db2 = _build_checkpoint_fixture(CHECKPOINT_POST_RESET)
        snap2.retained_messages.pop(f"{ROOT}/oes/equipment/1/state")
        msg = [f for f in check_cold_subscriber_parity(snap2, db2, checkpoint=CHECKPOINT_POST_RESET)
               if f.code == "missing_retained_entity_state"][0].message
        self.assertNotIn("status=active", msg)


class TestStaticAuditHardening(unittest.TestCase):
    """TL m-2: AST-based static retain audit."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "repo"
        _copy_repo_sources(self.repo)
        self.assertEqual(audit_source_publishers(self.repo), [])

    def tearDown(self):
        self._tmp.cleanup()

    def _mutate(self, rel, text, *, append=False):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if append:
            path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")
        else:
            path.write_text(text, encoding="utf-8")

    def _codes(self):
        return [f.code for f in audit_source_publishers(self.repo)]

    def test_comment_with_retain_true_is_not_flagged(self):
        self._mutate("apps/minitos/minitos_core/services/order_execution.py",
                     "\n# never publish with retain=True here\n", append=True)
        self.assertEqual(self._codes(), [])

    def test_retain_true_in_new_module_is_caught(self):
        self._mutate("apps/terminal-oes/execution/services/uns_events.py",
                     "def emit(client):\n"
                     "    client.publish('scms/v2/e/s/oes/orders/1/execution', b'{}', qos=1, retain=True)\n")
        self.assertIn("static_retain_true_on_non_state_topic", self._codes())

    def test_variable_retain_flag_is_caught(self):
        self._mutate("apps/minitos/minitos_core/services/uns_extra.py",
                     "def emit(client):\n"
                     "    retain_flag = True\n"
                     "    topic = 'scms/v2/e/s/tos/orders/1/released'\n"
                     "    client.publish(topic, b'{}', qos=1, retain=retain_flag)\n")
        self.assertIn("static_retain_true_on_non_state_topic", self._codes())

    def test_dict_unpacked_retain_is_caught(self):
        self._mutate("apps/terminal-oes/execution/services/uns_extra.py",
                     "def emit(client):\n"
                     "    client.publish('scms/v2/e/s/oes/orders/1/execution', b'{}', **{'retain': True})\n")
        self.assertIn("static_retain_true_on_non_state_topic", self._codes())

    def test_outbox_create_retain_true_on_event_is_caught(self):
        self._mutate("apps/minitos/minitos_core/services/uns_extra.py",
                     "def emit(topic):\n"
                     "    IntegrationOutbox.objects.create(topic=f'{topic}/tos/orders/1/released', retain=True)\n")
        self.assertIn("static_retain_true_on_non_state_topic", self._codes())

    def test_future_retained_state_publisher_is_allowed(self):
        self._mutate("apps/minitos/minitos_core/services/status_events.py",
                     "\ndef publish_state(client, topic):\n"
                     "    client.publish(f'{topic}/tos/container-visits/1/state', b'{}', qos=1, retain=True)\n"
                     "\ndef queue_state():\n"
                     "    IntegrationOutbox.objects.create(topic='scms/v2/e/s/tos/orders/1/state', retain=True)\n",
                     append=True)
        self.assertEqual(self._codes(), [])

    def test_godot_comment_ignored_and_retained_publish_caught(self):
        rel = "clients/godot-open-terminal/source/sparkplugB/SparkPlugMQTTManager.gd"
        self._mutate(rel, "\n# example: mqtt.publish(topic, payload, true, qos)\n", append=True)
        self.assertEqual(self._codes(), [])
        self._mutate(rel, "\nfunc leak(topic, payload):\n\treturn _publish(\"DDATA\", topic, payload, 0, true)\n",
                     append=True)
        self.assertIn("godot_sparkplug_message_retained", self._codes())


# ---------------------------------------------------------------------------
# D-147 broker-outage follow-up: collect_broker_snapshot() must wait for a
# successful MQTT CONNACK and fail clearly on broker faults.
# ---------------------------------------------------------------------------

import socket
import subprocess
import threading
import time


def _closed_local_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length:
            byte |= 0x80
        out.append(byte)
        if not length:
            return bytes(out)


def _read_mqtt_packet(conn: socket.socket) -> tuple[int, bytes] | None:
    header = conn.recv(1)
    if not header:
        return None
    multiplier = 1
    remaining = 0
    while True:
        encoded = conn.recv(1)
        if not encoded:
            return None
        remaining += (encoded[0] & 127) * multiplier
        if not (encoded[0] & 128):
            break
        multiplier *= 128
    body = b""
    while len(body) < remaining:
        chunk = conn.recv(remaining - len(body))
        if not chunk:
            return None
        body += chunk
    return header[0], body


def _retained_publish(topic: str, payload: bytes) -> bytes:
    topic_b = topic.encode("utf-8")
    body = len(topic_b).to_bytes(2, "big") + topic_b + payload
    return bytes([0x31]) + _encode_remaining_length(len(body)) + body


class _FaultBroker:
    """Local TCP listener that accepts MQTT clients and misbehaves before CONNACK."""

    def __init__(self, mode: str):
        self.mode = mode
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(5)
        self._srv.settimeout(0.2)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()
        self._held: list[socket.socket] = []
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if self.mode == "drop":
                try:
                    conn.recv(64)
                except OSError:
                    pass
                conn.close()
            elif self.mode == "hang":
                self._held.append(conn)
            elif self.mode == "ok":
                threading.Thread(target=self._serve_ok, args=(conn,), daemon=True).start()
            elif self.mode == "refuse_connack":
                threading.Thread(target=self._serve_refuse, args=(conn,), daemon=True).start()

    def _serve_refuse(self, conn: socket.socket) -> None:
        try:
            _read_mqtt_packet(conn)
            # CONNACK, return code 5 = not authorized
            conn.sendall(b"\x20\x02\x00\x05")
            while not self._stop.is_set():
                if _read_mqtt_packet(conn) is None:
                    break
        except OSError:
            pass
        finally:
            conn.close()

    def _serve_ok(self, conn: socket.socket) -> None:
        try:
            packet = _read_mqtt_packet(conn)
            if packet is None:
                return
            conn.sendall(b"\x20\x02\x00\x00")
            published = False
            conn.settimeout(0.5)
            while not self._stop.is_set():
                try:
                    packet = _read_mqtt_packet(conn)
                except socket.timeout:
                    continue
                if packet is None:
                    break
                ptype = packet[0] >> 4
                if ptype == 8 and not published:  # SUBSCRIBE
                    body = packet[1]
                    packet_id = body[0:2]
                    # count subscriptions roughly: remaining payload after packet id
                    grants = b""
                    idx = 2
                    while idx < len(body):
                        tlen = int.from_bytes(body[idx:idx + 2], "big")
                        idx += 2 + tlen + 1
                        grants += b"\x00"
                    suback_body = packet_id + (grants or b"\x00")
                    conn.sendall(b"\x90" + _encode_remaining_length(len(suback_body)) + suback_body)
                    conn.sendall(_retained_publish("spBv1.0/STATE/TERMINAL-OES", b"ONLINE"))
                    published = True
                elif ptype == 12:  # PINGREQ
                    conn.sendall(b"\xd0\x00")
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        for conn in self._held:
            try:
                conn.close()
            except OSError:
                pass
        try:
            self._srv.close()
        except OSError:
            pass
        self._thread.join(timeout=2)


class TestCollectBrokerSnapshotConnack(unittest.TestCase):
    """D-147: broker faults must fail clearly instead of returning an empty snapshot."""

    def test_refused_connection_raises_clear_connack_error(self):
        port = _closed_local_port()
        started = time.monotonic()
        with self.assertRaises(RuntimeError) as ctx:
            collect_broker_snapshot(host="127.0.0.1", port=port, settle_seconds=0.2)
        self.assertLess(time.monotonic() - started, 5.0)
        message = str(ctx.exception)
        self.assertIn("CONNACK", message)
        self.assertIn(str(port), message)

    def test_accept_and_drop_raises_clear_connack_error(self):
        with _FaultBroker("drop") as broker:
            started = time.monotonic()
            with self.assertRaises(RuntimeError) as ctx:
                collect_broker_snapshot(host="127.0.0.1", port=broker.port, settle_seconds=0.3)
            self.assertLess(time.monotonic() - started, 5.0)
            self.assertIn("CONNACK", str(ctx.exception))

    def test_accept_and_hang_times_out_waiting_for_connack(self):
        with _FaultBroker("hang") as broker:
            started = time.monotonic()
            with self.assertRaises(RuntimeError) as ctx:
                collect_broker_snapshot(
                    host="127.0.0.1",
                    port=broker.port,
                    settle_seconds=0.2,
                )
            elapsed = time.monotonic() - started
            self.assertGreaterEqual(elapsed, 0.4)
            self.assertLess(elapsed, 12.0)
            self.assertIn("CONNACK", str(ctx.exception))

    def test_rejected_connack_raises_clear_error(self):
        with _FaultBroker("refuse_connack") as broker:
            with self.assertRaises(RuntimeError) as ctx:
                collect_broker_snapshot(host="127.0.0.1", port=broker.port, settle_seconds=0.2)
            self.assertIn("CONNACK", str(ctx.exception))

    def test_successful_connack_collects_retained_state(self):
        with _FaultBroker("ok") as broker:
            snapshot = collect_broker_snapshot(
                host="127.0.0.1",
                port=broker.port,
                settle_seconds=0.4,
            )
        self.assertIn("spBv1.0/STATE/TERMINAL-OES", snapshot.retained_messages)
        self.assertEqual(snapshot.host_states.get("TERMINAL-OES"), "ONLINE")

    def test_cli_surfaces_connack_failure_for_accept_and_drop(self):
        import http.server
        import json as json_mod

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path.startswith("/api/sites/"):
                    body = [{"id": 1, "code": "test-terminal", "enterprise_code": "terminal-velocity"}]
                elif self.path.startswith(("/api/simulation-sessions/", "/api/equipment/", "/api/orders/")):
                    body = []
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json_mod.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp, _FaultBroker("drop") as broker:
                state = Path(tmp) / "minitos_state.json"
                state.write_text(json_mod.dumps({
                    "ok": True,
                    "site_code": "test-terminal",
                    "reset_epoch": "20261227T000000Z-connack",
                    "carrier_visits": [],
                    "container_visits": [],
                    "orders": [],
                }), encoding="utf-8")
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(_THIS_DIR / "uns_current_state.py"),
                        "--checkpoint", "post-reset",
                        "--mqtt-host", "127.0.0.1",
                        "--mqtt-port", str(broker.port),
                        "--settle-seconds", "0.3",
                        "--oes-url", f"http://127.0.0.1:{httpd.server_address[1]}",
                        "--minitos-state-json", str(state),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
        finally:
            httpd.shutdown()
            httpd.server_close()
        combined = proc.stdout + proc.stderr
        self.assertNotEqual(proc.returncode, 0, combined)
        self.assertIn("CONNACK", combined)
        self.assertNotIn("missing_host_state_retained", combined)
