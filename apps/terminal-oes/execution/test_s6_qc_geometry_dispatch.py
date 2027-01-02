"""S6 (D-152 T-QC): QC discharge to the real vessel slot, OES dispatch side.

Contract: vault Dev Team Notes/Design/BE-T-QC-S6-S7-contract-2026-12-29.md (ded28ee,
accepted), sections 3-5, following GD-D-152-T-QC-S6-design-2026-12-29 sections 4,
6.1-6.4, 6.6, 7 and 9.2 ("OES dispatch").

- qc_discharge carries Command/PickHeightM, Command/TrolleyOffsetM and, for real
  geometry, Command/BelowDeck (Boolean, also false), Command/CoamingTopM and
  Command/NeighbourTopM; for fallback geometry Command/QcGeometryFallback instead.
- command.payload.data.qc_geometry stores the geometry and the QC lift speeds.
- leg_started carries a deep copy; invalid_command_metrics on started makes the
  event copy a fallback record, the command keeps its record.
"""

import copy
import math
import uuid
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from .models import (
    CommandResultReceipt,
    DispatchAssignment,
    EquipmentCommand,
    ExecutionOperation,
    Handoff,
    OutboxEvent,
)
from .services import dispatch
from .services.dispatch import COMMAND_QC_LOAD, _issue_leg_command, dispatch_next_operation
from .sparkplug import DATA_TYPE_NAMES, decode_payload
from .test_handoffs import HandoffTestBase
from .test_s2_qc_slot_geometry import VESSEL_PROFILES

SLOT_DECK_06 = {"bay": 33, "row": 6, "tier": 82, "stow": "0330682", "deck_or_hold": "deck"}
SLOT_HOLD_17 = {"bay": 33, "row": 17, "tier": 2, "stow": "0331702", "deck_or_hold": "hold"}
SLOT_DECK_20 = {"bay": 33, "row": 20, "tier": 82, "stow": "0332082", "deck_or_hold": "deck"}
SLOT_DECK_19 = {"bay": 33, "row": 19, "tier": 82, "stow": "0331982", "deck_or_hold": "deck"}
SLOT_DECK_35_06 = {"bay": 35, "row": 6, "tier": 82, "stow": "0350682", "deck_or_hold": "deck"}

GEOMETRY_METRICS = {
    "Command/PickHeightM", "Command/TrolleyOffsetM", "Command/BelowDeck",
    "Command/CoamingTopM", "Command/NeighbourTopM", "Command/QcGeometryFallback",
}
REAL_ONLY = {"Command/BelowDeck", "Command/CoamingTopM", "Command/NeighbourTopM"}
BOW_WEST = {"along_axis": "decreasing_chainage", "heading_deg": 270.0, "compass": "west"}
SCHEMA_PATH = (
    Path(__file__).resolve().parents[3] / "contracts" / "schemas"
    / "scms.execution.event.v1.schema.json"
)


def profiles(**visit_changes):
    section = copy.deepcopy(VESSEL_PROFILES)
    section["visits"][0].update(visit_changes)
    return section


class QcGeometryTestBase(HandoffTestBase):
    def freeze(self, vessel_profiles=VESSEL_PROFILES, *, lift=None, ches=None, types=None):
        projection = {"vessel_profiles": copy.deepcopy(vessel_profiles)}
        equipment = {
            "ches": ches if ches is not None else [
                {"id": 1, "name": "QC01", "equipment_type_id": 1},
                {"id": 21, "name": "RTG01", "equipment_type_id": 3},
            ],
            "types": types if types is not None else [
                {"id": 1, "equipment_type": "STS"},
                {"id": 3, "equipment_type": "RTG"},
            ],
        }
        if lift is not None:
            equipment["types"][0].update(lift)
        projection["equipment"] = equipment
        self.session.bootstrap_payload = {"projection": projection}
        self.session.save(update_fields=["bootstrap_payload"])

    def set_slot(self, slot, order=None, visits=(1,)):
        order = order or self.order
        if visits is not ...:
            payload = dict(order.source_payload or {})
            if visits is None:
                payload.pop("carrier_visit_ids", None)
            else:
                payload["carrier_visit_ids"] = list(visits) if isinstance(visits, (list, tuple)) else visits
            order.source_payload = payload
            order.save(update_fields=["source_payload"])
        leg = order.operations.get(sequence=1)
        leg_payload = dict(leg.source_payload or {})
        if slot is None:
            leg_payload.pop("vessel_slot", None)
        else:
            leg_payload["vessel_slot"] = copy.deepcopy(slot)
        leg.source_payload = leg_payload
        leg.save(update_fields=["source_payload"])

    def dispatch_qc(self, slot=SLOT_DECK_06, *, vessel_profiles=VESSEL_PROFILES, visits=(1,),
                    lift=None, order=None):
        self.freeze(vessel_profiles, lift=lift)
        self.set_slot(slot, order=order, visits=visits)
        order = order or self.order
        dispatch_next_operation(order.pk)
        qc = order.operations.get(sequence=1).assignment.equipment
        return EquipmentCommand.objects.filter(
            assignment__operation=order.operations.get(sequence=1),
        ).exclude(command_type="cancel").order_by("created_at").last(), qc

    def raw_metrics(self, command):
        event = OutboxEvent.objects.get(event_id=command.command_id)
        return {m["name"]: m for m in decode_payload(bytes(event.payload_bytes))["metrics"]}

    def geometry_metrics(self, command):
        raw = self.raw_metrics(command)
        return {name: (DATA_TYPE_NAMES.get(raw[name]["datatype"], raw[name]["datatype"]), raw[name]["value"]) for name in GEOMETRY_METRICS if name in raw}

    def stored(self, command):
        command.refresh_from_db()
        return command.payload["data"].get("qc_geometry")

    def leg_started_events(self, order=None):
        order = order or self.order
        return [
            e.payload for e in OutboxEvent.objects.filter(schema="scms.execution.event.v1").order_by("created_at", "event_id")
            if e.payload["data"]["event"] == "leg_started" and e.payload["data"]["order_id"] == order.tos_order_id
        ]

    def assert_fallback(self, command, flags):
        metrics = self.geometry_metrics(command)
        self.assertEqual(set(metrics), {
            "Command/PickHeightM", "Command/TrolleyOffsetM", "Command/QcGeometryFallback",
        })
        self.assertEqual(metrics["Command/PickHeightM"], ("Double", 18.1))
        self.assertEqual(metrics["Command/TrolleyOffsetM"], ("Double", 45.0))
        self.assertEqual(metrics["Command/QcGeometryFallback"], ("String", flags))
        stored = self.stored(command)
        self.assertEqual(stored["source"], "fallback")
        self.assertEqual(stored["pick_height_m"], 18.1)
        self.assertEqual(stored["trolley_offset_m"], 45.0)
        self.assertEqual(stored["obstacle_height_m"], 18.1)
        for key in ("below_deck", "coaming_top_m", "neighbour_top_m"):
            self.assertIsNone(stored[key], key)
        return stored


class QcDischargeRealGeometryTests(QcGeometryTestBase):
    def test_deck_row_06_tier_82_exact_metrics(self):
        command, _qc = self.dispatch_qc(SLOT_DECK_06)
        self.assertEqual(command.command_type, "qc_discharge")
        self.assertEqual(self.geometry_metrics(command), {
            "Command/PickHeightM": ("Double", 16.59),
            "Command/TrolleyOffsetM": ("Double", 40.85),
            "Command/BelowDeck": ("Boolean", False),
            "Command/CoamingTopM": ("Double", 14.0),
            "Command/NeighbourTopM": ("Double", 32.13),
        })

    def test_deck_row_06_stored_qc_geometry(self):
        command, _qc = self.dispatch_qc(SLOT_DECK_06)
        self.assertEqual(self.stored(command), {
            "source": "vessel_slot",
            "configuration_revision": 1,
            "vessel_slot": SLOT_DECK_06,
            "pick_height_m": 16.59,
            "trolley_offset_m": 40.85,
            "below_deck": False,
            "coaming_top_m": 14.0,
            "neighbour_top_m": 32.13,
            "obstacle_height_m": 32.13,
            "lift_empty_m_per_min": 0.0,
            "lift_laden_m_per_min": 0.0,
            "bay_size": "20ft",
            "bay_offset_m": 99.975,
            "bow_direction": BOW_WEST,
            "flags": [],
        })

    def test_hold_slot_negative_height_and_below_deck_true(self):
        command, _qc = self.dispatch_qc(SLOT_HOLD_17)
        self.assertEqual(self.geometry_metrics(command), {
            "Command/PickHeightM": ("Double", -13.91),
            "Command/TrolleyOffsetM": ("Double", 68.35),
            "Command/BelowDeck": ("Boolean", True),
            "Command/CoamingTopM": ("Double", 14.0),
            "Command/NeighbourTopM": ("Double", 14.0),
        })
        stored = self.stored(command)
        self.assertIs(stored["below_deck"], True)
        self.assertEqual(stored["obstacle_height_m"], 14.0)

    def test_nearest_deck_row_to_the_quay_uses_the_coaming(self):
        command, _qc = self.dispatch_qc(SLOT_DECK_20)
        metrics = self.geometry_metrics(command)
        self.assertEqual(metrics["Command/TrolleyOffsetM"], ("Double", 23.35))
        self.assertEqual(metrics["Command/NeighbourTopM"], ("Double", 14.0))
        self.assertEqual(self.stored(command)["obstacle_height_m"], 16.59)

    def test_starboard_visit_mirrors_trolley_and_nearest_row(self):
        starboard = profiles(side_alongside="starboard")
        command, _qc = self.dispatch_qc(SLOT_DECK_06, vessel_profiles=starboard)
        metrics = self.geometry_metrics(command)
        self.assertEqual(metrics["Command/TrolleyOffsetM"], ("Double", 53.35))
        self.assertEqual(metrics["Command/NeighbourTopM"], ("Double", 32.13))

    def test_starboard_far_deck_row_clears_the_highest_deck_tier(self):
        # Row 20 is the far row on starboard; row 19 is nearest the quay.
        far, _ = self.dispatch_qc(
            SLOT_DECK_20, vessel_profiles=profiles(side_alongside="starboard"),
        )
        metrics = self.geometry_metrics(far)
        self.assertEqual(metrics["Command/TrolleyOffsetM"], ("Double", 70.85))
        self.assertEqual(metrics["Command/NeighbourTopM"], ("Double", 32.13))

    def test_starboard_nearest_deck_row_uses_the_coaming(self):
        command, _qc = self.dispatch_qc(
            SLOT_DECK_19, vessel_profiles=profiles(side_alongside="starboard"),
        )
        metrics = self.geometry_metrics(command)
        self.assertEqual(metrics["Command/TrolleyOffsetM"], ("Double", 23.35))
        self.assertEqual(metrics["Command/NeighbourTopM"], ("Double", 14.0))

    def test_two_bays_same_row_and_tier_same_metrics_different_bay_offsets(self):
        first, _ = self.dispatch_qc(SLOT_DECK_06)
        from execution.services.qc_geometry import resolve_qc_geometry

        second = resolve_qc_geometry(SLOT_DECK_35_06, [1], VESSEL_PROFILES)
        first_stored = self.stored(first)
        for key in ("pick_height_m", "trolley_offset_m", "below_deck", "coaming_top_m", "neighbour_top_m"):
            self.assertEqual(first_stored[key], second[key], key)
        second = dict(second, vessel_slot=SLOT_DECK_35_06)
        self.assertEqual(self.stored(first)["bay_offset_m"], 99.975)
        self.assertEqual(second["bay_offset_m"], 106.425)
        self.assertEqual(second["vessel_slot"], SLOT_DECK_35_06)
        self.assertEqual(self.stored(first)["bay_offset_m"], 99.975)


    def test_both_bow_directions_are_recorded(self):
        east = {"along_axis": "increasing_chainage", "heading_deg": 90.0, "compass": "east"}
        command, _ = self.dispatch_qc(SLOT_DECK_06)
        self.assertEqual(self.stored(command)["bow_direction"], BOW_WEST)

    def test_east_bow_direction_is_recorded(self):
        east = {"along_axis": "increasing_chainage", "heading_deg": 90.0, "compass": "east"}
        other, _ = self.dispatch_qc(SLOT_DECK_06, vessel_profiles=profiles(bow_direction=east))
        self.assertEqual(self.stored(other)["bow_direction"], east)
        self.assertEqual(self.geometry_metrics(other)["Command/TrolleyOffsetM"], ("Double", 40.85))

    def test_reach_only_flags_keep_real_geometry(self):
        section = copy.deepcopy(VESSEL_PROFILES)
        section["quay"]["qc_reach"]["outreach_m"] = 5.0
        command, _ = self.dispatch_qc(SLOT_DECK_06, vessel_profiles=section)
        metrics = self.geometry_metrics(command)
        self.assertNotIn("Command/QcGeometryFallback", metrics)
        self.assertEqual(metrics["Command/PickHeightM"], ("Double", 16.59))
        self.assertEqual(self.stored(command)["flags"], ["beyond_outreach"])

    def test_metres_are_rounded_to_3_decimals(self):
        command, _ = self.dispatch_qc(SLOT_DECK_06)
        for name, (_type, value) in self.geometry_metrics(command).items():
            if isinstance(value, float):
                self.assertEqual(value, round(value, 3), name)
                self.assertTrue(math.isfinite(value), name)

    def test_codec_round_trip_keeps_below_deck_false(self):
        command, _ = self.dispatch_qc(SLOT_DECK_06)
        raw = self.raw_metrics(command)["Command/BelowDeck"]
        self.assertEqual(DATA_TYPE_NAMES.get(raw["datatype"], raw["datatype"]), "Boolean")
        self.assertIs(raw["value"], False)
        self.assertFalse(raw.get("is_null", False))

    def test_helper_is_called_once_per_qc_discharge(self):
        from execution.services import qc_geometry

        with mock.patch.object(
            qc_geometry, "resolve_qc_geometry", wraps=qc_geometry.resolve_qc_geometry,
        ) as helper:
            self.dispatch_qc(SLOT_DECK_06)
        self.assertEqual(helper.call_count, 1)

    def test_session_frozen_snapshot_is_used_not_the_live_site(self):
        self.freeze(VESSEL_PROFILES)
        live = copy.deepcopy(VESSEL_PROFILES)
        live["visits"][0]["side_alongside"] = "starboard"
        self.site.snapshot_payload = {"vessel_profiles": live}
        self.site.save(update_fields=["snapshot_payload"])
        self.set_slot(SLOT_DECK_06)
        dispatch_next_operation(self.order.pk)
        command = self.command_for(self.qc)
        self.assertEqual(self.geometry_metrics(command)["Command/TrolleyOffsetM"], ("Double", 40.85))


class QcDischargeFallbackTests(QcGeometryTestBase):
    def test_missing_vessel_slot(self):
        command, _ = self.dispatch_qc(None)
        stored = self.assert_fallback(command, "vessel_slot_missing")
        self.assertIsNone(stored["vessel_slot"])
        self.assertEqual(stored["flags"], ["vessel_slot_missing"])

    def test_malformed_vessel_slot(self):
        command, _ = self.dispatch_qc({"bay": "x"})
        self.assert_fallback(command, "vessel_slot_malformed")

    def test_side_alongside_unknown(self):
        command, _ = self.dispatch_qc(vessel_profiles=profiles(side_alongside=None))
        stored = self.assert_fallback(command, "side_alongside_unknown")
        self.assertIn("side_alongside_unknown", stored["flags"])

    def test_fender_gap_unknown(self):
        command, _ = self.dispatch_qc(vessel_profiles=profiles(quay_face_to_side_gap_m=None))
        self.assert_fallback(command, "fender_gap_unknown")

    def test_side_and_gap_unknown_keep_s2_order(self):
        command, _ = self.dispatch_qc(
            vessel_profiles=profiles(side_alongside="x", quay_face_to_side_gap_m=-1),
        )
        self.assert_fallback(command, "side_alongside_unknown,fender_gap_unknown")

    def test_visit_unknown_and_ambiguous(self):
        command, _ = self.dispatch_qc(visits=[9])
        self.assert_fallback(command, "vessel_visit_unknown")

    def test_visit_ambiguous(self):
        command, _ = self.dispatch_qc(visits=[1, 2])
        self.assert_fallback(command, "vessel_visit_ambiguous")

    def test_missing_carrier_visit_ids(self):
        command, _ = self.dispatch_qc(visits=None)
        self.assert_fallback(command, "vessel_visit_unknown")

    def test_vessel_and_quay_profile_missing(self):
        section = copy.deepcopy(VESSEL_PROFILES)
        section["vessels"] = []
        command, _ = self.dispatch_qc(vessel_profiles=section)
        self.assert_fallback(command, "vessel_profile_missing")
        section = copy.deepcopy(VESSEL_PROFILES)
        section["quay"] = None

    def test_quay_profile_missing(self):
        section = copy.deepcopy(VESSEL_PROFILES)
        section["quay"] = None
        command, _ = self.dispatch_qc(vessel_profiles=section)
        self.assert_fallback(command, "quay_profile_missing")

    def test_slot_outside_profile(self):
        command, _ = self.dispatch_qc(
            {"bay": 33, "row": 6, "tier": 96, "stow": "0330696", "deck_or_hold": "deck"},
        )
        self.assert_fallback(command, "slot_outside_profile")

    def test_fallback_record_keeps_every_s2_flag_and_lift_speeds(self):
        section = profiles(side_alongside=None)
        section["quay"]["qc_reach"] = None
        command, _ = self.dispatch_qc(
            vessel_profiles=section,
            lift={"lifting_speed_empty_m_per_min": 60.0, "lifting_speed_full_load_m_per_min": 45.0},
        )
        stored = self.assert_fallback(command, "side_alongside_unknown")
        self.assertEqual(stored["flags"], ["side_alongside_unknown", "reach_unknown"])
        self.assertEqual(stored["lift_empty_m_per_min"], 60.0)
        self.assertEqual(stored["lift_laden_m_per_min"], 45.0)
        self.assertEqual(stored["configuration_revision"], 1)

    def test_conversion_error_falls_back_and_dispatch_continues(self):
        from execution.services import qc_geometry

        with mock.patch.object(qc_geometry.SG, "convert_vessel_slot", side_effect=RuntimeError("boom")), \
                self.assertLogs("execution.services.qc_geometry", level="ERROR"):
            command, _ = self.dispatch_qc(SLOT_DECK_06)
        self.assert_fallback(command, "vessel_profile_missing")
        self.assertEqual(command.status, EquipmentCommand.PENDING)
        self.assertTrue(OutboxEvent.objects.filter(event_id=command.command_id).exists())

    def test_unreadable_leg_record_falls_back_with_vessel_slot_missing(self):
        from execution.services import qc_geometry

        with mock.patch.object(qc_geometry, "_leg_vessel_slot", side_effect=TypeError("bad leg")), \
                self.assertLogs("execution.services.qc_geometry", level="ERROR"):
            command, _ = self.dispatch_qc(SLOT_DECK_06)
        self.assert_fallback(command, "vessel_slot_missing")

    def test_snapshot_read_failure_is_not_swallowed(self):
        self.freeze(VESSEL_PROFILES)
        self.set_slot(SLOT_DECK_06)
        with mock.patch.object(
            dispatch, "_session_site_snapshot", side_effect=RuntimeError("snapshot read failed"),
        ):
            with self.assertRaisesMessage(RuntimeError, "snapshot read failed"):
                dispatch_next_operation(self.order.pk)
        self.assertFalse(EquipmentCommand.objects.filter(command_type="qc_discharge").exists())


class QcLiftSpeedStorageTests(QcGeometryTestBase):
    def test_configured_qc_lift_speeds_are_stored(self):
        command, _ = self.dispatch_qc(
            lift={"lifting_speed_empty_m_per_min": 75.0, "lifting_speed_full_load_m_per_min": 50},
        )
        stored = self.stored(command)
        self.assertEqual(stored["lift_empty_m_per_min"], 75.0)
        self.assertEqual(stored["lift_laden_m_per_min"], 50.0)

    def test_invalid_lift_speeds_store_zero(self):
        from execution.services.qc_geometry import qc_lift_speeds

        for bad in (None, "60", True, -5.0, 0.0, float("nan"), float("inf")):
            with self.subTest(bad=bad):
                snapshot = {"equipment": {
                    "ches": [{"id": 1, "equipment_type_id": 1}],
                    "types": [{"id": 1, "lifting_speed_empty_m_per_min": bad,
                               "lifting_speed_full_load_m_per_min": bad}],
                }}
                self.assertEqual(qc_lift_speeds(snapshot, 1), (0.0, 0.0))
        command, _ = self.dispatch_qc(
            lift={"lifting_speed_empty_m_per_min": "60", "lifting_speed_full_load_m_per_min": -5.0},
        )
        stored = self.stored(command)
        self.assertEqual(stored["lift_empty_m_per_min"], 0.0)
        self.assertEqual(stored["lift_laden_m_per_min"], 0.0)

    def test_qc_missing_from_snapshot_stores_zero(self):
        self.freeze(VESSEL_PROFILES, ches=[{"id": 21, "name": "RTG01", "equipment_type_id": 3}],
                    lift={"lifting_speed_empty_m_per_min": 75.0})
        self.set_slot(SLOT_DECK_06)
        dispatch_next_operation(self.order.pk)
        stored = self.stored(self.command_for(self.qc))
        self.assertEqual(stored["lift_empty_m_per_min"], 0.0)
        self.assertEqual(stored["lift_laden_m_per_min"], 0.0)


class QcGeometryOtherCommandsTests(QcGeometryTestBase):
    def assert_no_geometry(self, command):
        self.assertEqual(set(self.geometry_metrics(command)), set(), command.command_type)
        command.refresh_from_db()
        self.assertNotIn("qc_geometry", command.payload.get("data", {}))

    def test_tt_and_rtg_commands_and_assign_handoff_carry_no_geometry(self):
        self.freeze(VESSEL_PROFILES)
        self.set_slot(SLOT_DECK_06)
        tt, tt_cmd, h2_cmd, rtg_cmd = self.run_h2()
        for command in (tt_cmd, h2_cmd, rtg_cmd):
            self.assert_no_geometry(command)
        self.assertEqual(h2_cmd.command_type, "assign_handoff")

    def test_cancel_carries_no_geometry(self):
        self.freeze(VESSEL_PROFILES)
        self.set_slot(SLOT_DECK_06)
        qc_cmd, tt, tt_cmd = self.run_h1(tt_ready_ms=12_000)
        self.result(tt_cmd, "handoff_timed_out", 400_000)
        cancels = list(EquipmentCommand.objects.filter(command_type="cancel"))
        self.assertTrue(cancels)
        for command in cancels:
            self.assertEqual(set(self.geometry_metrics(command)), set())

    def test_qc_load_carries_no_geometry(self):
        self.freeze(VESSEL_PROFILES)
        self.set_slot(SLOT_DECK_06)
        operation = self.order.operations.get(sequence=1)
        assignment = DispatchAssignment.objects.create(
            operation=operation, equipment=self.qc, status=DispatchAssignment.ASSIGNED,
        )
        handoff = Handoff.objects.create(
            handoff_id=uuid.uuid4(), simulation_session=self.session, order=self.order,
            giver_operation=self.order.operations.get(sequence=2), receiver_operation=operation,
            giver_equipment=self.tts[0], receiver_equipment=self.qc, container_number="QZXU1234568",
            status=Handoff.PENDING,
        )
        command = _issue_leg_command(
            self.session, self.order, operation, self.qc, assignment,
            handoffs=[(handoff, Handoff.RECEIVER, self.tts[0])],
        )
        self.assertEqual(command.command_type, COMMAND_QC_LOAD)
        self.assert_no_geometry(command)


class LegStartedQcGeometryTests(QcGeometryTestBase):
    def start(self, command, **extra):
        self.result(command, "acknowledged", 0)
        return self.result(command, "started", 0, **extra)

    def test_leg_started_carries_a_copy_of_the_stored_geometry(self):
        command, _ = self.dispatch_qc(SLOT_DECK_06)
        receipt = self.start(command)
        self.assertEqual(receipt.status, CommandResultReceipt.APPLIED)
        events = self.leg_started_events()
        qc_events = [e for e in events if e["data"].get("che_id") == 1]
        self.assertEqual(len(qc_events), 1)
        self.assertEqual(qc_events[0]["data"]["qc_geometry"], self.stored(command))

    def test_leg_started_copy_is_deep(self):
        command, _ = self.dispatch_qc(SLOT_DECK_06)
        self.start(command)
        event = [e for e in self.leg_started_events() if e["data"].get("che_id") == 1][0]
        event["data"]["qc_geometry"]["vessel_slot"]["bay"] = 99
        event["data"]["qc_geometry"]["flags"].append("changed")
        stored = self.stored(command)
        self.assertEqual(stored["vessel_slot"]["bay"], 33)
        self.assertEqual(stored["flags"], [])

    def test_non_qc_leg_started_has_no_copy(self):
        command, _ = self.dispatch_qc(SLOT_DECK_06)
        self.start(command)
        tt_cmd = self.command_for(self.chosen_tt())
        self.result(tt_cmd, "acknowledged", 0)
        self.result(tt_cmd, "started", 0)
        others = [e for e in self.leg_started_events() if e["data"].get("che_id") != 1]
        self.assertTrue(others)
        for event in others:
            self.assertNotIn("qc_geometry", event["data"])

    def test_invalid_command_metrics_makes_the_event_copy_a_fallback(self):
        command, _ = self.dispatch_qc(
            SLOT_DECK_06,
            lift={"lifting_speed_empty_m_per_min": 75.0, "lifting_speed_full_load_m_per_min": 50.0},
        )
        receipt = self.start(command, **{"Command/Result/QcGeometryFallback": "invalid_command_metrics"})
        self.assertEqual(receipt.status, CommandResultReceipt.APPLIED)
        self.assertEqual(
            receipt.raw_metrics.get("Command/Result/QcGeometryFallback"), "invalid_command_metrics",
        )
        event = [e for e in self.leg_started_events() if e["data"].get("che_id") == 1][0]
        copied = event["data"]["qc_geometry"]
        self.assertEqual(copied["source"], "fallback")
        self.assertIn("invalid_command_metrics", copied["flags"])
        self.assertEqual(copied["pick_height_m"], 18.1)
        self.assertEqual(copied["trolley_offset_m"], 45.0)
        self.assertEqual(copied["obstacle_height_m"], 18.1)
        for key in ("below_deck", "coaming_top_m", "neighbour_top_m"):
            self.assertIsNone(copied[key], key)
        self.assertEqual(copied["lift_empty_m_per_min"], 75.0)
        self.assertEqual(copied["lift_laden_m_per_min"], 50.0)
        self.assertEqual(copied["vessel_slot"], SLOT_DECK_06)
        stored = self.stored(command)
        self.assertEqual(stored["source"], "vessel_slot")
        self.assertNotIn("invalid_command_metrics", stored["flags"])
        self.assertEqual(stored["pick_height_m"], 16.59)

    def test_reported_fallback_code_keeps_the_stored_copy(self):
        command, _ = self.dispatch_qc(None)
        receipt = self.start(command, **{"Command/Result/QcGeometryFallback": "vessel_slot_missing"})
        self.assertEqual(receipt.status, CommandResultReceipt.APPLIED)
        event = [e for e in self.leg_started_events() if e["data"].get("che_id") == 1][0]
        self.assertEqual(event["data"]["qc_geometry"], self.stored(command))
        self.assertEqual(event["data"]["qc_geometry"]["source"], "fallback")

    def test_leg_started_with_qc_geometry_matches_the_schema(self):
        import json

        import jsonschema

        command, _ = self.dispatch_qc(SLOT_DECK_06)
        self.start(command)
        schema = json.loads(SCHEMA_PATH.read_text())
        event = [e for e in self.leg_started_events() if e["data"].get("che_id") == 1][0]
        jsonschema.validate(event, schema)
        qc_schema = schema["properties"]["data"]["properties"]["qc_geometry"]
        self.assertEqual(qc_schema["properties"]["source"]["enum"], ["vessel_slot", "fallback"])


class ResolveQcGeometryUnitTests(SimpleTestCase):
    def test_real_geometry_values(self):
        from execution.services.qc_geometry import resolve_qc_geometry

        resolved = resolve_qc_geometry(SLOT_DECK_06, [1], VESSEL_PROFILES)
        self.assertEqual(resolved["source"], "vessel_slot")
        self.assertEqual(resolved["neighbour_top_m"], 32.13)
        self.assertEqual(resolved["obstacle_height_m"], 32.13)
        self.assertIsNone(resolved["fallback"])

    def test_fallback_values(self):
        from execution.services.qc_geometry import resolve_qc_geometry

        resolved = resolve_qc_geometry(None, [1], VESSEL_PROFILES)
        self.assertEqual(resolved["source"], "fallback")
        self.assertEqual(resolved["fallback"], "vessel_slot_missing")


class S6ContractCoverageTests(SimpleTestCase):
    def setUp(self):
        from execution.services import qc_geometry

        self.qg = qc_geometry
        self.profiles = copy.deepcopy(VESSEL_PROFILES)
        self.converted = self.qg.SG.convert_vessel_slot(SLOT_DECK_06, [1], self.profiles)
        self.cross = self.qg.SG.vessel_cross_section([1], self.profiles)

    def resolve(self, converted=None, cross=None):
        with mock.patch.object(
            self.qg.SG, "convert_vessel_slot",
            return_value=self.converted if converted is None else converted,
        ), mock.patch.object(
            self.qg.SG, "vessel_cross_section",
            return_value=self.cross if cross is None else cross,
        ):
            return self.qg.resolve_qc_geometry(SLOT_DECK_06, [1], self.profiles)

    def test_unrounded_geometry_is_rounded_to_three_decimals(self):
        converted = dict(self.converted, pick_height_m=16.5946, trolley_offset_m=40.8514)
        cross = copy.deepcopy(self.cross)
        cross["cross_section"]["coaming_top_m"] = 14.0004
        cross["cross_section"]["deck_tiers"][-1]["top_m"] = 32.1236
        result = self.resolve(converted, cross)
        self.assertEqual(result["source"], "vessel_slot")
        self.assertEqual(result["pick_height_m"], 16.595)
        self.assertEqual(result["trolley_offset_m"], 40.851)
        self.assertEqual(result["coaming_top_m"], 14.0)
        self.assertEqual(result["neighbour_top_m"], 32.124)
        self.assertEqual(result["obstacle_height_m"], 32.124)

    def test_partial_s2_geometry_falls_back_with_its_flags(self):
        converted = dict(self.converted, flags=["side_alongside_unknown", "reach_unknown"])
        result = self.resolve(converted)
        self.assertEqual(result["source"], "fallback")
        self.assertEqual(result["fallback"], "side_alongside_unknown")
        self.assertEqual(result["flags"], ["side_alongside_unknown", "reach_unknown"])

    def test_null_clearance_falls_back(self):
        cases = [
            {"cross_section": None, "flags": ["vessel_profile_missing"]},
            dict(copy.deepcopy(self.cross), flags=[]),
        ]
        cases[1]["cross_section"]["coaming_top_m"] = None
        for cross in cases:
            with self.subTest(cross_missing=cross["cross_section"] is None):
                result = self.resolve(cross=cross)
                self.assertEqual(result["source"], "fallback")
                self.assertEqual(result["fallback"], "vessel_profile_missing")
                self.assertEqual(
                    [m["name"] for m in self.qg.qc_geometry_metrics(result, result["fallback"])],
                    ["Command/PickHeightM", "Command/TrolleyOffsetM", "Command/QcGeometryFallback"],
                )

    def test_null_bow_direction_keeps_real_geometry(self):
        result = self.qg.resolve_qc_geometry(
            SLOT_DECK_06, [1], profiles(bow_direction=None),
        )
        self.assertEqual(result["source"], "vessel_slot")
        self.assertIsNone(result["bow_direction"])

    def test_lift_speeds_select_the_qc_when_another_che_comes_first(self):
        snapshot = {"equipment": {
            "ches": [
                {"id": 21, "equipment_type_id": 3},
                {"id": 1, "equipment_type_id": 1},
            ],
            "types": [
                {"id": 3, "lifting_speed_empty_m_per_min": 90.0,
                 "lifting_speed_full_load_m_per_min": 80.0},
                {"id": 1, "lifting_speed_empty_m_per_min": 75.0,
                 "lifting_speed_full_load_m_per_min": 50.0},
            ],
        }}
        self.assertEqual(self.qg.qc_lift_speeds(snapshot, 1), (75.0, 50.0))
        self.assertEqual(self.qg.qc_lift_speeds(snapshot, 21), (90.0, 80.0))
        snapshot["equipment"]["types"][1].pop("lifting_speed_empty_m_per_min")
        snapshot["equipment"]["types"][1].pop("lifting_speed_full_load_m_per_min")
        self.assertEqual(self.qg.qc_lift_speeds(snapshot, 1), (0.0, 0.0))

    def test_event_copy_does_not_share_nested_objects_before_saving(self):
        from types import SimpleNamespace

        record = self.qg.resolve_qc_geometry(SLOT_DECK_06, [1], self.profiles)
        record.pop("fallback")
        command = SimpleNamespace(payload={"data": {"qc_geometry": record}})
        before = copy.deepcopy(record)
        event = self.qg.leg_started_qc_geometry(command, None)
        event["vessel_slot"]["bay"] = 99
        event["flags"].append("changed")
        event["bow_direction"]["compass"] = "changed"
        self.assertEqual(command.payload["data"]["qc_geometry"], before)
        old = SimpleNamespace(payload={"data": {}})
        self.assertIsNone(self.qg.leg_started_qc_geometry(old, "invalid_command_metrics"))

    def test_sparkplug_pin_matches_both_modes(self):
        import json

        pin_path = SCHEMA_PATH.parents[1] / "sparkplug" / "tcl-002.7-qc-geometry.json"
        pin = json.loads(pin_path.read_text())
        self.assertEqual(pin["contract_version"], "tcl-002.7")
        expected = {
            "Command/PickHeightM": "Double",
            "Command/TrolleyOffsetM": "Double",
            "Command/BelowDeck": "Boolean",
            "Command/CoamingTopM": "Double",
            "Command/NeighbourTopM": "Double",
            "Command/QcGeometryFallback": "String",
        }
        self.assertEqual({m["name"]: m["type"] for m in pin["command_metrics"]}, expected)
        for slot in (SLOT_DECK_06, None):
            result = self.qg.resolve_qc_geometry(slot, [1], self.profiles)
            metrics = self.qg.qc_geometry_metrics(result, result["fallback"])
            for metric in metrics:
                self.assertEqual(metric["type"], expected[metric["name"]])
        self.assertEqual(
            [(m["name"], m["type"]) for m in pin["result_metrics"]],
            [("Command/Result/QcGeometryFallback", "String")],
        )

    def test_event_schema_declares_and_checks_numeric_geometry_fields(self):
        import json

        from .test_contract_execution_events import check_schema

        schema = json.loads(SCHEMA_PATH.read_text())
        qc_schema = schema["properties"]["data"]["properties"]["qc_geometry"]
        nullable = {"coaming_top_m", "neighbour_top_m", "bay_offset_m"}
        numeric = [
            "pick_height_m", "trolley_offset_m", "coaming_top_m", "neighbour_top_m",
            "obstacle_height_m", "lift_empty_m_per_min", "lift_laden_m_per_min",
            "bay_offset_m",
        ]
        for slot in (SLOT_DECK_06, None):
            record = self.qg.resolve_qc_geometry(slot, [1], self.profiles)
            record.pop("fallback")
            self.assertEqual(check_schema(record, qc_schema), [])
            for key in numeric:
                with self.subTest(slot=slot, key=key):
                    field = qc_schema["properties"][key]
                    self.assertEqual(
                        field.get("type"), ["number", "null"] if key in nullable else "number",
                    )
                    for good in (0, -13.91, 18.1):
                        self.assertEqual(check_schema(good, field), [])
                    for bad in ("18.1", True, False, [], {}):
                        self.assertNotEqual(check_schema(bad, field), [])
                    errors = check_schema(None, field)
                    if key in nullable:
                        self.assertEqual(errors, [])
                    else:
                        self.assertNotEqual(errors, [])

    def test_negative_trolley_offset_warns_and_falls_back(self):
        converted = dict(self.converted, trolley_offset_m=-5.0)
        with self.assertLogs("execution.services.qc_geometry", level="WARNING"):
            result = self.resolve(converted)
        self.assertEqual(result["source"], "fallback")
        self.assertEqual(result["fallback"], "trolley_offset_negative")
        self.assertIn("trolley_offset_negative", result["flags"])

    def test_oversized_vessel_profile_and_huge_int_rejected_as_profile_missing(self):
        for bad_patch in (
            {"deck_rows": 5000},
            {"hold_rows": 5000},
            {"deck_tier_max": 500},
            {"beam_m": 1e9},
            {"beam_m": 10 ** 400},
            {"tier_pitch_m": 0.0},
            {"row_pitch_m": -2.5},
        ):
            with self.subTest(bad_patch=bad_patch):
                profiles = copy.deepcopy(self.profiles)
                profiles["vessels"][0].update(bad_patch)
                result = self.qg.resolve_qc_geometry(SLOT_DECK_06, [1], profiles)
                self.assertEqual(result["source"], "fallback")
                self.assertEqual(result["fallback"], "vessel_profile_missing")

    def test_event_schema_enforces_qc_geometry_constraints_by_mode(self):
        import json

        import jsonschema

        schema = json.loads(SCHEMA_PATH.read_text())
        qc_schema = schema["properties"]["data"]["properties"]["qc_geometry"]

        valid_slot = self.qg.resolve_qc_geometry(SLOT_DECK_06, [1], self.profiles)
        valid_slot.pop("fallback")
        valid_slot.update({"configuration_revision": 1, "lift_empty_m_per_min": 0.0, "lift_laden_m_per_min": 0.0})
        jsonschema.validate(valid_slot, qc_schema)

        for bad_patch in (
            {"below_deck": None},
            {"coaming_top_m": None},
            {"neighbour_top_m": None},
            {"trolley_offset_m": -1.0},
        ):
            with self.subTest(mode="vessel_slot", bad_patch=bad_patch):
                bad = dict(valid_slot, **bad_patch)
                with self.assertRaises(jsonschema.ValidationError):
                    jsonschema.validate(bad, qc_schema)

        valid_fb = self.qg.resolve_qc_geometry(None, [1], self.profiles)
        valid_fb.pop("fallback")
        valid_fb.update({"configuration_revision": 1, "lift_empty_m_per_min": 0.0, "lift_laden_m_per_min": 0.0})
        jsonschema.validate(valid_fb, qc_schema)

        for bad_patch in (
            {"below_deck": False},
            {"coaming_top_m": 14.0},
            {"neighbour_top_m": 32.13},
        ):
            with self.subTest(mode="fallback", bad_patch=bad_patch):
                bad = dict(valid_fb, **bad_patch)
                with self.assertRaises(jsonschema.ValidationError):
                    jsonschema.validate(bad, qc_schema)
