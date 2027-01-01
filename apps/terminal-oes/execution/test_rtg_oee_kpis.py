"""RTG OEE (Performance) tests for the rtg_oee / rtg_moves KPI contract.

Contract: vault ``Dev Team Notes/Design/BE-rtg-oee-contract-2026-12-27.md``.
The Historian-backed tests run on PostgreSQL only (same as the D-134 KPI tests);
the pure geometry tests run on SQLite too.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from django.db import connection
from django.test import TestCase, skipUnlessDBFeature

from execution import test_d134_analytics_api as d134
from execution.services.analytics_kpis import compute_visit_kpis

EPOCH = d134.EPOCH
BASELINE = Path(__file__).resolve().parent / "fixtures" / "d134_kpis_baseline_main_6152e42.json"

QC_ID = 1
RTG1_ID = 6
RTG2_ID = 7
TT_ID = 5


def _released(cur, *, order_id, cvid, legs, order_extra=None, sec=0):
    order = {"id": order_id, "carrier_visit_ids": [1]}
    order.update(order_extra or {})
    d134._insert_event(
        cur, schema="scms.order.released.v1", order_id=order_id, container_visit_id=cvid,
        carrier_visit_ids=[1], event_name="released",
        payload={"data": {"order": order, "legs": legs}}, sec=sec,
    )


def _exec(cur, *, order_id, leg_id, che_id, che_name, event, sim, cvid=None, extra=None, sec=0):
    data = {"che_name": che_name, "event": event}
    data.update(extra or {})
    d134._insert_event(
        cur, schema="scms.execution.event.v1", order_id=order_id, leg_id=leg_id, che_id=che_id,
        container_visit_id=cvid, event_name=event, sim_time_ms=sim, payload={"data": data}, sec=sec,
    )


def _state(cur, *, che_id, che_name, state, prev, sim, order_id, leg_id, seq):
    d134._insert_che_state(
        cur, che_id=che_id, che_name=che_name, work_state=state, prev_work_state=prev,
        sim_time_ms=sim, seq=seq, order_id=order_id, leg_id=leg_id,
    )


def _rtg_leg(order_id, leg_id, dest_code, *, dest_inv=None, source_inv=None, leg_extra=None):
    leg = {
        "id": leg_id, "sequence": 3, "leg_kind": "handle",
        "start_position": 121, "end_position": dest_inv or 25,
        "source_inventory_position_id": source_inv,
        "destination_inventory_position_id": dest_inv,
        "destination_position_code": dest_code,
    }
    leg.update(leg_extra or {})
    return leg


def _qc_leg(leg_id):
    return {"id": leg_id, "sequence": 1, "leg_kind": "handle", "destination_position_code": "QC01-L1.01"}


class RtgGeometryPureTests(TestCase):
    def test_parse_slot_codes_dot_and_dash(self):
        from execution.services.rtg_oee import parse_yard_slot_code

        self.assertEqual(
            parse_yard_slot_code("BLOCK01.5.1.01"),
            {"block": "BLOCK01", "bay_label": "5", "row": 1, "tier": 1},
        )
        self.assertEqual(
            parse_yard_slot_code("BLOCK02-03-02-1"),
            {"block": "BLOCK02", "bay_label": "03", "row": 2, "tier": 1},
        )

    def test_non_slot_codes_are_not_slots(self):
        from execution.services.rtg_oee import parse_yard_slot_code

        for code in ("BLOCK01-TL.01", "QC01-L1.01", "BLOCK01-DUMMY-03", "", None, 17):
            self.assertIsNone(parse_yard_slot_code(code), code)

    def test_bay_steps_odd_labels(self):
        from execution.services.rtg_oee import bay_steps

        self.assertEqual(bay_steps("5", "7"), 1)
        self.assertEqual(bay_steps("5", "5"), 0)
        self.assertEqual(bay_steps("1", "7"), 3)
        self.assertEqual(bay_steps("2", "4"), 2)

    def test_bay_steps_on_physical_bay_index_for_sequential_and_letter_labels(self):
        from execution.services.rtg_oee import bay_steps

        # Sequential numbering: labels step by 1, even when both are odd.
        self.assertEqual(bay_steps("1", "2"), 1)
        self.assertEqual(bay_steps("2", "5"), 3)
        # Letter numbering.
        self.assertEqual(bay_steps("A", "C"), 2)
        self.assertEqual(bay_steps("Z", "AA"), 1)
        # Mixed or unreadable labels cannot be placed on one index.
        self.assertIsNone(bay_steps("5", "A"))
        self.assertIsNone(bay_steps("x", "1"))

    def test_letter_bay_slot_code_is_parsed(self):
        from execution.services.rtg_oee import parse_yard_slot_code

        self.assertEqual(
            parse_yard_slot_code("BLOCK01.C.2.01"),
            {"block": "BLOCK01", "bay_label": "C", "row": 2, "tier": 1},
        )

    def test_lane_dummy_and_malformed_codes_are_rejected_not_defaulted(self):
        from execution.services.rtg_oee import parse_yard_slot_code

        for code in (
            "BLOCK01-TL.01", "BLOCK01.TL", "BLOCK01-DUMMY-03", "BLOCK01.5.1", "BLOCK01.5.1.01.2",
            "BLOCK01.5.1.", "BLOCK01.5..01", "BLOCK01.5.0.01", "BLOCK01.5.1.00", "BLOCK01.5.A.01",
            "BLOCK01-TL-01-1", "QC01-L1.01", "  ",
        ):
            self.assertIsNone(parse_yard_slot_code(code), code)


@skipUnlessDBFeature("has_select_for_update")
class RtgOeeKpiTests(TestCase):
    def setUp(self):
        self.schema_name = f"hist_rtg_test_{uuid.uuid4().hex[:12]}"
        with connection.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{self.schema_name}"')
            cur.execute(f'SET LOCAL search_path TO "{self.schema_name}", public')
            cur.execute(d134.HISTORIAN_TEST_DDL)

    def _visit(self, cur, *, profile="realistic"):
        d134._insert_raw(
            cur, topic="spBv1.0/enterprise-a/NBIRTH/site-a/sim-1", schema="sparkplug.NBIRTH",
            session_id="sess-1", payload={"metrics_by_name": {"Sim/Timing/Profile": profile}}, sec=1,
        )
        d134._insert_event(
            cur, schema="scms.visit.status_changed.v1", entity_type="carrier_visit", entity_id=1,
            revision=1, event_name="In Operation", sim_time_ms=0,
            payload={"data": {"entity_code": "V001"}}, sec=2,
        )

    def _box(self, cur, cvid):
        d134._insert_event(
            cur, schema="scms.visit.status_changed.v1", entity_type="container_visit", entity_id=cvid,
            container_visit_id=cvid, revision=1, event_name="OnEquipment", sim_time_ms=1000,
            payload={"data": {"container_visit": {"ib_carrier": {"id": 1}}}}, sec=3,
        )

    def _order(self, cur, *, order_id, cvid, rtg_leg_id, dest_code, rtg_id=RTG1_ID, rtg_name="RTG01",
               start=None, duration=60000, dest_inv=None, source_inv=None, rtg_leg_extra=None,
               order_extra=None, complete=True, drop_position_id=None, excluded_event=None,
               states=True, positioning=30000, sec=0):
        self._box(cur, cvid)
        legs = [
            _qc_leg(rtg_leg_id - 2),
            {"id": rtg_leg_id - 1, "sequence": 2, "leg_kind": "move", "destination_position_code": "BLOCK01-TL.01"},
            _rtg_leg(order_id, rtg_leg_id, dest_code, dest_inv=dest_inv, source_inv=source_inv, leg_extra=rtg_leg_extra),
        ]
        _released(cur, order_id=order_id, cvid=cvid, legs=legs, order_extra=order_extra)
        qc_leg = rtg_leg_id - 2
        _exec(cur, order_id=order_id, leg_id=qc_leg, che_id=QC_ID, che_name="QC01", event="leg_started", sim=start - 60000, cvid=cvid)
        _exec(cur, order_id=order_id, leg_id=qc_leg, che_id=QC_ID, che_name="QC01", event="leg_completed", sim=start, cvid=cvid)
        _exec(cur, order_id=order_id, leg_id=rtg_leg_id, che_id=rtg_id, che_name=rtg_name, event="leg_started", sim=start, cvid=cvid, sec=sec)
        if excluded_event:
            _exec(cur, order_id=order_id, leg_id=rtg_leg_id, che_id=rtg_id, che_name=rtg_name, event=excluded_event, sim=start + 10000, cvid=cvid)
            return
        if not complete:
            return
        _exec(cur, order_id=order_id, leg_id=rtg_leg_id, che_id=rtg_id, che_name=rtg_name, event="container_transferred", sim=start + positioning, cvid=cvid)
        drop_extra = {"position_id": drop_position_id} if drop_position_id is not None else {}
        _exec(cur, order_id=order_id, leg_id=rtg_leg_id, che_id=rtg_id, che_name=rtg_name, event="container_dropped", sim=start + duration, cvid=cvid, extra=drop_extra)
        _exec(cur, order_id=order_id, leg_id=rtg_leg_id, che_id=rtg_id, che_name=rtg_name, event="leg_completed", sim=start + duration, cvid=cvid)
        if states:
            seq = order_id * 10
            _state(cur, che_id=rtg_id, che_name=rtg_name, state="gantry_to_bay", prev="idle", sim=start, order_id=order_id, leg_id=rtg_leg_id, seq=seq + 1)
            _state(cur, che_id=rtg_id, che_name=rtg_name, state="picking_from_tt", prev="gantry_to_bay", sim=start + positioning, order_id=order_id, leg_id=rtg_leg_id, seq=seq + 2)
            _state(cur, che_id=rtg_id, che_name=rtg_name, state="idle", prev="picking_from_tt", sim=start + duration, order_id=order_id, leg_id=rtg_leg_id, seq=seq + 3)

    def _kpis(self):
        payload, _ = compute_visit_kpis(connection, 1)
        return payload

    def test_payload_has_rtg_blocks_and_slot_geometry_is_computed(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000)
        p = self._kpis()
        self.assertIn("rtg_oee", p)
        self.assertIn("rtg_moves", p)
        keys = list(p.keys())
        self.assertEqual(keys.index("rtg_oee"), keys.index("qc_moves") + 1)
        self.assertEqual(keys.index("rtg_moves"), keys.index("rtg_oee") + 1)
        self.assertEqual(len(p["rtg_moves"]), 1)
        m = p["rtg_moves"][0]
        self.assertEqual((m["order_id"], m["leg_id"], m["crane"]), (1, 3, "RTG01"))
        self.assertEqual(m["move_type"], "discharge")
        self.assertEqual(m["ideal_source"], "computed")
        self.assertEqual(m["geometry_source"], "released_leg_slot_code")
        self.assertAlmostEqual(m["t_ideal_s"], 19.5, places=1)
        self.assertAlmostEqual(m["t_actual_s"], 60.0, places=2)
        self.assertAlmostEqual(m["p"], round(19.5 / 60.0, 4), places=4)
        self.assertEqual(m["destination_position_code"], "BLOCK01.5.1.01")
        self.assertEqual(m["slot"], {"block": "BLOCK01", "bay_label": "5", "row": 1, "tier": 1})
        self.assertIn("obstacle_estimated", m["assumption_flags"])
        self.assertIn("spreader_start_assumed", m["assumption_flags"])
        self.assertIn("bay_change_unknown", m["assumption_flags"])
        self.assertEqual([s["name"] for s in m["segments"]][0], "gantry")
        self.assertIsNone(m["deltas"])
        self.assertAlmostEqual(m["positioning_s"], 30.0, places=2)
        self.assertEqual(m["wait_s"], 0.0)
        r = p["rtg_oee"]
        self.assertEqual(r["availability"], "not_yet_measured")
        self.assertEqual(r["quality"], "not_yet_measured")
        self.assertEqual(r["fallback_count"], 0)
        self.assertFalse(r["fallback_warning"])
        self.assertAlmostEqual(r["performance"], round(19.5 / 60.0, 4), places=4)
        self.assertEqual(r["actual_basis"], "includes_truck_waits")

    def test_missing_or_unreadable_slot_falls_back_to_60s_with_warning(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code=None, start=100000)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01-DUMMY-03", start=300000)
        p = self._kpis()
        for m in p["rtg_moves"]:
            self.assertEqual(m["ideal_source"], "fallback")
            self.assertEqual(m["t_ideal_s"], 60.0)
            self.assertTrue(m["fallback_warning"])
            self.assertIsNone(m["geometry_source"])
            self.assertEqual(m["segments"], [])
        r = p["rtg_oee"]
        self.assertEqual(r["fallback_count"], 2)
        self.assertTrue(r["fallback_warning"])
        self.assertIn("Computed ideal not available for 2 move(s)", r["fallback_warning_text"])

    def test_explicit_move_context_wins_over_slot_code(self):
        ctx = {"crane_type": "RTG", "move_type": "discharge", "set_down_row": 4, "set_down_tier": 1}
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000,
                        rtg_leg_extra={"move_context": ctx})
        m = self._kpis()["rtg_moves"][0]
        self.assertEqual(m["geometry_source"], "move_context")
        self.assertAlmostEqual(m["t_ideal_s"], 26.1, places=1)

    def test_explicit_move_context_without_crane_type_is_read_as_rtg(self):
        ctx = {"move_type": "discharge", "set_down_row": 4, "set_down_tier": 1}
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code=None, start=100000,
                        order_extra={"move_context": ctx})
        m = self._kpis()["rtg_moves"][0]
        self.assertEqual(m["ideal_source"], "computed")
        self.assertAlmostEqual(m["t_ideal_s"], 26.1, places=1)

    def test_leg_starting_from_a_yard_slot_is_not_scored_as_discharge(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.2.01", start=100000,
                        source_inv=40, dest_inv=41)
        m = self._kpis()["rtg_moves"][0]
        self.assertNotEqual(m["move_type"], "discharge")
        self.assertEqual(m["ideal_source"], "fallback")
        self.assertTrue(m["fallback_warning"])

    def test_bay_change_uses_sim_time_order_not_order_id_order(self):
        # RTG01 works order 1 (bay 5), then order 3 (bay 7), then order 2 (bay 5).
        # (order_id, leg_id) order would be 1, 2, 3 and give different gantry counts.
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000)
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK01.7.1.01", start=200000)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.5.2.01", start=300000)
        p = self._kpis()
        moves = {m["order_id"]: m for m in p["rtg_moves"]}
        self.assertEqual([m["order_id"] for m in p["rtg_moves"]], [1, 2, 3])
        g = {oid: next(s["seconds"] for s in m["segments"] if s["name"] == "gantry") for oid, m in moves.items()}
        self.assertEqual(g[1], 0.0)
        self.assertGreater(g[3], 0.0)  # bay 5 -> 7
        self.assertGreater(g[2], 0.0)  # bay 7 -> 5
        self.assertNotIn("bay_change_unknown", moves[3]["assumption_flags"])
        self.assertNotIn("bay_change_unknown", moves[2]["assumption_flags"])

    def test_drop_at_a_different_slot_than_released_is_flagged_and_falls_back(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000,
                        dest_inv=25, drop_position_id=31)
        m = self._kpis()["rtg_moves"][0]
        self.assertEqual(m["ideal_source"], "fallback")
        self.assertIn("slot_code_stale", m["assumption_flags"])

    def test_drop_at_the_released_slot_is_not_flagged(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000,
                        dest_inv=25, drop_position_id=25)
        m = self._kpis()["rtg_moves"][0]
        self.assertEqual(m["ideal_source"], "computed")
        self.assertNotIn("slot_code_stale", m["assumption_flags"])

    def test_rtg_wait_for_tt_is_shown_beside_p_and_attributed_to_the_tt(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000,
                        duration=80000, states=False)
            _state(cur, che_id=RTG1_ID, che_name="RTG01", state="gantry_to_bay", prev="idle", sim=100000, order_id=1, leg_id=3, seq=1)
            _state(cur, che_id=RTG1_ID, che_name="RTG01", state="waiting_for_tt", prev="gantry_to_bay", sim=130000, order_id=1, leg_id=3, seq=2)
            _state(cur, che_id=RTG1_ID, che_name="RTG01", state="picking_from_tt", prev="waiting_for_tt", sim=150000, order_id=1, leg_id=3, seq=3)
            _state(cur, che_id=RTG1_ID, che_name="RTG01", state="idle", prev="picking_from_tt", sim=180000, order_id=1, leg_id=3, seq=4)
            # The RTG pick from the TT is recorded as container_transferred when the wait ends.
            cur.execute("UPDATE uns_event SET sim_time_ms = 150000 WHERE event_name = 'container_transferred' AND leg_id = 3")
            _state(cur, che_id=TT_ID, che_name="TT01", state="driving_to_destination", prev="at_source_waiting", sim=120000, order_id=1, leg_id=2, seq=1)
            _state(cur, che_id=TT_ID, che_name="TT01", state="at_destination_waiting", prev="driving_to_destination", sim=150000, order_id=1, leg_id=2, seq=2)
        p = self._kpis()
        m = p["rtg_moves"][0]
        self.assertAlmostEqual(m["wait_s"], 20.0, places=2)
        self.assertEqual(m["wait_cause_che"], "TT01")
        self.assertEqual(m["wait_cause_kind"], "tt_not_arrived")
        self.assertEqual(m["wait_phase"], "before_pick")
        self.assertAlmostEqual(m["crane_controlled_s"], 60.0, places=2)
        self.assertAlmostEqual(p["rtg_oee"]["wait_s"], 20.0, places=2)
        self.assertEqual(p["rtg_oee"]["wait_by_cause"][0]["wait_cause_che"], "TT01")

    def test_by_crane_splits_rtg01_and_rtg02(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK02.5.1.01", start=150000,
                        rtg_id=RTG2_ID, rtg_name="RTG02")
        by = self._kpis()["rtg_oee"]["by_crane"]
        self.assertEqual([b["crane"] for b in by], ["RTG01", "RTG02"])
        self.assertEqual([b["moves"] for b in by], [1, 1])
        self.assertEqual([b["che_id"] for b in by], [RTG1_ID, RTG2_ID])

    def test_excluded_and_in_progress_rtg_legs(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000,
                        excluded_event="step_skipped")
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK02.5.1.01", start=300000, complete=False)
        p = self._kpis()
        moves = {m["order_id"]: m for m in p["rtg_moves"]}
        self.assertTrue(moves[1]["excluded"])
        self.assertEqual(moves[1]["excluded_reason"], "step_skipped")
        self.assertIsNone(moves[1]["t_ideal_s"])
        self.assertIsNone(moves[2]["t_actual_s"])
        self.assertIsNone(moves[2]["p"])
        self.assertEqual(p["rtg_oee"]["excluded_count"], 1)
        self.assertIsNone(p["rtg_oee"]["performance"])
        self.assertEqual(p["rtg_oee"]["reason"], "missing_cycle_times")

    def test_no_rtg_legs_gives_empty_rtg_block(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._box(cur, 101)
            _released(cur, order_id=1, cvid=101, legs=[_qc_leg(1)])
            _exec(cur, order_id=1, leg_id=1, che_id=QC_ID, che_name="QC01", event="leg_started", sim=1000, cvid=101)
            _exec(cur, order_id=1, leg_id=1, che_id=QC_ID, che_name="QC01", event="leg_completed", sim=61000, cvid=101)
        p = self._kpis()
        self.assertEqual(p["rtg_moves"], [])
        self.assertEqual(p["rtg_oee"]["reason"], "no_data")
        self.assertIsNone(p["rtg_oee"]["performance"])
        self.assertEqual(p["rtg_oee"]["by_crane"], [])

    def test_fast_profile_rtg_not_scored(self):
        with connection.cursor() as cur:
            self._visit(cur, profile="fast")
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000)
        p = self._kpis()
        self.assertIsNone(p["rtg_oee"]["performance"])
        self.assertEqual(p["rtg_oee"]["reason"], "fast_profile_not_representative")
        self.assertIsNone(p["rtg_moves"][0]["p"])

    def test_fast_profile_ignores_configured_lift_speeds(self):
        # QA #220 n-4 (M17): configured lift speeds apply on the realistic profile only.
        speeds = [{"che_id": RTG1_ID, "che_name": "RTG01", "lift_empty_m_per_min": 90.0, "lift_laden_m_per_min": 45.0}]
        grids = [{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}]
        with connection.cursor() as cur:
            self._visit(cur, profile="fast")
            self._insert_exec_context(cur, storage_grids=grids, rtg_lift_speeds=speeds, sec=1)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, sec=10)
        p = self._kpis()
        m = p["rtg_moves"][0]
        self.assertEqual(p["rtg_oee"]["reason"], "fast_profile_not_representative")
        segs = {s["name"]: s["seconds"] for s in m["segments"]}
        # Default hoist 1.1 m/s, not 90/45 m/min (which would give approach 4.2, clear_up 6.3,
        # traverse 4.0, lower 8.3, hoist_clear 5.2 and 35.0 s in total).
        self.assertEqual(segs["approach"], 5.7)
        self.assertEqual(segs["clear_up"], 4.3)
        self.assertEqual(segs["traverse"], 3.2)
        self.assertEqual(segs["lower"], 5.7)
        self.assertEqual(segs["hoist_clear"], 7.0)
        self.assertAlmostEqual(m["t_ideal_s"], 32.9, places=1)

    def test_actual_boundary_is_isolated_and_coupled_to_ideal_gantry(self):
        from execution.services import rtg_oee

        self.assertEqual(rtg_oee.RTG_ACTUAL_BOUNDARY, rtg_oee.BOUNDARY_LEG_STARTED)
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.7.1.01", start=100000)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.5.1.01", start=300000)
        before = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        self.assertAlmostEqual(before[2]["t_actual_s"], 60.0, places=2)
        gantry = next(s["seconds"] for s in before[2]["segments"] if s["name"] == "gantry")
        self.assertGreater(gantry, 0.0)
        original = rtg_oee.RTG_ACTUAL_BOUNDARY
        try:
            rtg_oee.RTG_ACTUAL_BOUNDARY = rtg_oee.BOUNDARY_AFTER_POSITIONING
            after = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        finally:
            rtg_oee.RTG_ACTUAL_BOUNDARY = original
        self.assertAlmostEqual(after[2]["t_actual_s"], 30.0, places=2)
        self.assertEqual(next(s["seconds"] for s in after[2]["segments"] if s["name"] == "gantry"), 0.0)
        self.assertAlmostEqual(after[2]["t_ideal_s"], round(before[2]["t_ideal_s"] - gantry, 1), places=1)

    def test_lane_dummy_and_malformed_destination_codes_fall_back(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01-TL.01", start=100000)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK02-DUMMY-03", start=200000)
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK01.5.1", start=300000)
            self._order(cur, order_id=4, cvid=104, rtg_leg_id=12, dest_code="BLOCK01.5.A.01", start=400000)
        p = self._kpis()
        self.assertEqual(len(p["rtg_moves"]), 4)
        for m in p["rtg_moves"]:
            self.assertEqual(m["ideal_source"], "fallback", m["destination_position_code"])
            self.assertEqual(m["t_ideal_s"], 60.0)
            self.assertIsNone(m["slot"])
            self.assertIsNone(m["geometry_source"])
        self.assertEqual(p["rtg_oee"]["fallback_count"], 4)

    def test_move_to_another_block_is_bay_change_unknown(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK02.7.1.01", start=200000)
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK02.5.1.01", start=300000)
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        self.assertIn("bay_change_unknown", moves[2]["assumption_flags"])
        self.assertEqual(next(s["seconds"] for s in moves[2]["segments"] if s["name"] == "gantry"), 0.0)
        # Next move stays in BLOCK02 and is compared with the BLOCK02 move.
        self.assertNotIn("bay_change_unknown", moves[3]["assumption_flags"])
        self.assertGreater(next(s["seconds"] for s in moves[3]["segments"] if s["name"] == "gantry"), 0.0)

    def test_wait_phase_uses_container_transferred_as_rtg_pick_marker(self):
        # RTG picks from the TT at 150 s (container_transferred), then waits 160-170 s.
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000,
                        duration=90000, positioning=50000, states=False)
            _state(cur, che_id=RTG1_ID, che_name="RTG01", state="gantry_to_bay", prev="idle", sim=100000, order_id=1, leg_id=3, seq=1)
            _state(cur, che_id=RTG1_ID, che_name="RTG01", state="picking_from_tt", prev="gantry_to_bay", sim=150000, order_id=1, leg_id=3, seq=2)
            _state(cur, che_id=RTG1_ID, che_name="RTG01", state="waiting_for_tt", prev="holding", sim=160000, order_id=1, leg_id=3, seq=3)
            _state(cur, che_id=RTG1_ID, che_name="RTG01", state="holding", prev="waiting_for_tt", sim=170000, order_id=1, leg_id=3, seq=4)
            _state(cur, che_id=RTG1_ID, che_name="RTG01", state="idle", prev="holding", sim=190000, order_id=1, leg_id=3, seq=5)
        m = self._kpis()["rtg_moves"][0]
        self.assertAlmostEqual(m["wait_s"], 10.0, places=2)
        self.assertEqual(m["wait_phase"], "before_set_down")

    def test_in_progress_rtg_leg_after_pick_has_no_actual_yet(self):
        # Picked from the TT (container_transferred) but not yet dropped.
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, complete=False)
            _exec(cur, order_id=1, leg_id=3, che_id=RTG1_ID, che_name="RTG01", event="container_transferred", sim=130000, cvid=101)
        p = self._kpis()
        m = p["rtg_moves"][0]
        self.assertIsNone(m["t_actual_s"])
        self.assertIsNone(m["p"])
        self.assertIsNone(p["rtg_oee"]["performance"])
        self.assertEqual(p["rtg_oee"]["reason"], "missing_cycle_times")

    def _insert_exec_context(self, cur, *, storage_grids, rtg_lift_speeds=None, vessel_profiles=None,
                             rev=1, sec=0, epoch=EPOCH):
        d134._insert_event(
            cur,
            epoch=epoch,
            schema="scms.site.execution-context.v1",
            event_name="execution_context",
            payload={
                "data": {
                    "configuration_revision": rev,
                    "snapshot_checksum": f"chk-{rev}",
                    "storage_grids": storage_grids,
                    "rtg_lift_speeds": rtg_lift_speeds or [],
                    "vessel_profiles": vessel_profiles,
                }
            },
            sec=sec,
        )

    def test_execution_context_provides_max_block_tier_bay_naming_and_lift_speeds(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._insert_exec_context(
                cur,
                storage_grids=[
                    {"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"},
                    {"code": "BLOCK02", "max_block_tier": 5, "bay_naming": "1,2,3...", "initial_bay": "1"},
                ],
                rtg_lift_speeds=[
                    {"che_id": RTG1_ID, "che_name": "RTG01", "lift_empty_m_per_min": 66.0, "lift_laden_m_per_min": 66.0},
                    {"che_id": RTG2_ID, "che_name": "RTG02", "lift_empty_m_per_min": 90.0, "lift_laden_m_per_min": 45.0},
                ],
                sec=1,
            )
            # RTG01 on BLOCK01 (odd numbering, 3-tier): bay 5 -> even 40 ft bay 6 = 0.5 step (6.5 s gantry).
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, sec=10)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.6.1.01", start=200000, sec=20)
            # RTG02 on BLOCK02 (sequential numbering, 5-tier, custom lift speeds): bay 5 -> 7 = 2.0 steps (11.0 s gantry).
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK02.5.1.01",
                        rtg_id=RTG2_ID, rtg_name="RTG02", start=100000, sec=10)
            self._order(cur, order_id=4, cvid=104, rtg_leg_id=12, dest_code="BLOCK02.7.1.01",
                        rtg_id=RTG2_ID, rtg_name="RTG02", start=200000, sec=20)
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        # Order 1: 3-tier block, row 1 tier 1, lane start -> 32.9 s.
        self.assertAlmostEqual(moves[1]["t_ideal_s"], 32.9, places=1)
        # Order 2: 0.5 bay step = 6.5 s gantry + 3.2 s return from row 1 + 32.9 s = 42.6 s.
        segs2 = {s["name"]: s["seconds"] for s in moves[2]["segments"]}
        self.assertEqual(segs2["gantry"], 6.5)
        self.assertAlmostEqual(moves[2]["t_ideal_s"], 42.6, places=1)
        # Order 4: sequential 5 -> 7 = 2.0 steps -> 11.0 s gantry, and RTG02 custom lift speeds on 5-tier block.
        segs4 = {s["name"]: s["seconds"] for s in moves[4]["segments"]}
        self.assertEqual(segs4["gantry"], 11.0)
        # 5-tier h_clear = 13.95, h_top = 15.45; clear_up with 45 m/min (0.75 m/s) = ceil_0.1((13.95-4.1)/0.75) = 13.2.
        self.assertEqual(segs4["clear_up"], 13.2)

    def test_execution_context_selected_by_occurred_at_and_earliest_fallback(self):
        with connection.cursor() as cur:
            self._visit(cur)
            # Context rev 1 at sec=200 (3-tier), rev 2 at sec=500 (5-tier).
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                rev=1, sec=20,
            )
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 5, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                rev=2, sec=40,
            )
            # Move 1 at sec=100 (earlier than both -> uses earliest in epoch, rev 1 = 3-tier).
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, sec=10)
            # Move 2 at sec=600 (after rev 2 -> uses rev 2 = 5-tier).
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.5.1.01", start=200000, sec=50)
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        self.assertAlmostEqual(moves[1]["t_ideal_s"], 32.9, places=1)
        # Move 2: 5-tier block (h_clear 13.95, h_top 15.45) + 3.2 s return from row 1 -> much larger than 32.9.
        self.assertGreater(moves[2]["t_ideal_s"], 50.0)

    def _stamp_received(self, cur, *, schema, received_sec, order_id=None, leg_id=None, event_name=None):
        sql = "SELECT event_id FROM uns_event WHERE schema = %s"
        params = [schema]
        if order_id is not None:
            sql += " AND order_id = %s"
            params.append(order_id)
        if leg_id is not None:
            sql += " AND leg_id = %s"
            params.append(leg_id)
        if event_name is not None:
            sql += " AND event_name = %s"
            params.append(event_name)
        cur.execute(sql, params)
        ids = [row[0] for row in cur.fetchall()]
        self.assertTrue(ids)
        for event_id in ids:
            d134._insert_raw(cur, schema=schema, dedup_key="evt:" + str(event_id), sec=received_sec)

    def test_context_selection_uses_received_at_when_sim_clock_runs_ahead(self):
        with connection.cursor() as cur:
            self._visit(cur)
            # rev 1 (3-tier) received at wall sec 5; rev 2 (5-tier) received at wall sec 40.
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                rev=1, sec=5,
            )
            self._stamp_received(cur, schema="scms.site.execution-context.v1", received_sec=5)
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 5, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                rev=2, sec=40,
            )
            cur.execute(
                "SELECT event_id FROM uns_event WHERE schema = %s ORDER BY occurred_at DESC LIMIT 1",
                ["scms.site.execution-context.v1"],
            )
            rev2_id = cur.fetchone()[0]
            d134._insert_raw(
                cur, schema="scms.site.execution-context.v1", dedup_key="evt:" + str(rev2_id), sec=40,
            )
            # Move occurred_at is sim-clock stamped at sec 50, ahead of wall time.
            # Historian received it at wall sec 20, between rev 1 and rev 2.
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, sec=50)
            self._stamp_received(
                cur, schema="scms.execution.event.v1", received_sec=20,
                order_id=1, leg_id=3, event_name="leg_started",
            )
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        # received_at 20 is before rev 2 at 40, so the 3-tier context (32.9 s) applies.
        # Comparing the sim-clock occurred_at 50 would wrongly pick the 5-tier revision (> 50 s).
        self.assertAlmostEqual(moves[1]["t_ideal_s"], 32.9, places=1)

    def test_no_reset_epoch_keeps_fallback(self):
        with connection.cursor() as cur:
            # Un-epoched context event (published outside a reset epoch) must NOT leak into a run.
            self._insert_exec_context(
                cur, epoch="",
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 5, "bay_naming": "1,2,3...", "initial_bay": "1"}],
                rev=1, sec=1,
            )
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, sec=10)
        p = self._kpis()
        m = p["rtg_moves"][0]
        # Without an execution-context event in this epoch, obstacle is estimated (h_clear 6.6 -> 19.5 s < 25 s).
        self.assertLess(m["t_ideal_s"], 25.0)
        self.assertIn("obstacle_estimated", m["assumption_flags"])

    def test_run_with_empty_reset_epoch_returns_no_kpi_payload(self):
        # QA #220 n-3: a run whose resolved reset_epoch is "" returns no KPI payload,
        # even when an execution-context event is stored with reset_epoch "".
        with connection.cursor() as cur:
            self._visit(cur)
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                sec=1,
            )
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, sec=10)
            for table in ("uns_raw", "uns_event", "che_state_transition"):
                cur.execute(f'UPDATE "{table}" SET reset_epoch = %s', [""])
            cur.execute("SELECT count(*) FROM uns_event WHERE reset_epoch <> ''")
            self.assertEqual(cur.fetchone()[0], 0)
            cur.execute(
                "SELECT count(*) FROM uns_event WHERE reset_epoch = '' AND schema = 'scms.site.execution-context.v1'"
            )
            self.assertEqual(cur.fetchone()[0], 1)
        # compute_visit_kpis returns None when the resolved epoch is "" (D-134,
        # before the execution-context load), so no context can reach the RTG ideal.
        self.assertIsNone(compute_visit_kpis(connection, 1))

    def test_approach_distance_follows_previous_set_down_and_reset_rules(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                sec=1,
            )
            # Move 1: first move -> row 4, tier 1. Starts over lane (assumed).
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.4.01", start=100000, sec=10)
            # Move 2: discharge to row 1, tier 1. Starts from previous set-down row 4 (12.4 m -> 9.8 s return).
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.5.1.01", start=200000, sec=20)
            # Move 3: cancelled leg in bay 7 row 4 -> restores bay to 5, parks spreader at lane (0 m, known).
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK01.7.4.01", start=300000, complete=False, sec=30)
            _exec(cur, order_id=3, leg_id=9, che_id=RTG1_ID, che_name="RTG01", event="order_cancelled", sim=310000, cvid=103, sec=31)
            # Move 4: bay 5 row 1 -> 0 bay steps from Move 2, and 0 m approach from lane (known, not assumed).
            self._order(cur, order_id=4, cvid=104, rtg_leg_id=12, dest_code="BLOCK01.5.1.01", start=400000, sec=40)
            # Move 5: drop-skipped leg in bay 7 row 4 -> restores bay to 5, parks spreader at lane (0 m, known).
            self._order(cur, order_id=5, cvid=105, rtg_leg_id=15, dest_code="BLOCK01.7.4.01", start=500000, sec=50)
            _exec(cur, order_id=5, leg_id=15, che_id=RTG1_ID, che_name="RTG01", event="step_skipped", sim=550000, cvid=105,
                  extra={"skipped_step": "rtg_drop"}, sec=55)
            # Move 6: bay 5 row 1 -> 0 bay steps from Move 4, and 0 m approach from lane (known).
            self._order(cur, order_id=6, cvid=106, rtg_leg_id=18, dest_code="BLOCK01.5.1.01", start=600000, sec=60)
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        self.assertIn("spreader_start_assumed", moves[1]["assumption_flags"])
        self.assertAlmostEqual(moves[1]["t_ideal_s"], 39.5, places=1)
        # Move 2: 32.9 + 9.8 return from row 4 = 42.7 s, spreader_start_known -> no assumed flag.
        self.assertNotIn("spreader_start_assumed", moves[2]["assumption_flags"])
        self.assertAlmostEqual(moves[2]["t_ideal_s"], 42.7, places=1)
        # Move 4 after cancel: bay restored to 5 (0 gantry), trolley parked at lane (0 return, known).
        self.assertEqual(next(s["seconds"] for s in moves[4]["segments"] if s["name"] == "gantry"), 0.0)
        self.assertNotIn("spreader_start_assumed", moves[4]["assumption_flags"])
        self.assertAlmostEqual(moves[4]["t_ideal_s"], 32.9, places=1)
        # Move 6 after drop skip: bay restored to 5 (0 gantry), trolley parked at lane (0 return, known).
        self.assertEqual(next(s["seconds"] for s in moves[6]["segments"] if s["name"] == "gantry"), 0.0)
        self.assertNotIn("spreader_start_assumed", moves[6]["assumption_flags"])
        self.assertAlmostEqual(moves[6]["t_ideal_s"], 32.9, places=1)

    def test_positioning_skip_restores_bay_but_keeps_real_set_down_offset(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                sec=1,
            )
            # Move 1: bay 5, row 1.
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, sec=10)
            # Move 2: positioning skip (skipped_step="rtg_positioning"), then drops normally at bay 7, row 3!
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.7.3.01", start=200000, sec=20)
            _exec(cur, order_id=2, leg_id=6, che_id=RTG1_ID, che_name="RTG01", event="step_skipped", sim=210000, cvid=102,
                  extra={"skipped_step": "rtg_positioning"}, sec=21)
            # Move 3: bay 5, row 1 -> bay compared with Move 1 (0 steps), trolley starts from Move 2's row 3 (9.6 m -> 7.6 s)!
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK01.5.1.01", start=300000, sec=30)
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        self.assertTrue(moves[2]["excluded"])
        segs3 = {s["name"]: s["seconds"] for s in moves[3]["segments"]}
        self.assertEqual(segs3["gantry"], 0.0)
        self.assertNotIn("spreader_start_assumed", moves[3]["assumption_flags"])
        # 32.9 + 7.6 return from row 3 = 40.5 s.
        self.assertAlmostEqual(moves[3]["t_ideal_s"], 40.5, places=1)

    def test_unfinished_positioning_skip_leaves_stored_spreader_position_unchanged(self):
        # QA #220 n-5 (M15): a positioning skip that has not ended has not set down,
        # so the next scored move starts from the earlier set-down offset.
        with connection.cursor() as cur:
            self._visit(cur)
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                sec=1,
            )
            # Move 1: bay 5, row 4 set-down. Stored trolley offset 12.4 m.
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.4.01", start=100000, sec=10)
            # Move 2: positioning skip at bay 7 row 3 that has not ended (no drop, no leg_completed).
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.7.3.01", start=200000, complete=False, sec=20)
            _exec(cur, order_id=2, leg_id=6, che_id=RTG1_ID, che_name="RTG01", event="step_skipped", sim=210000, cvid=102,
                  extra={"skipped_step": "rtg_positioning"}, sec=21)
            # Move 3: bay 5 row 1 -> bay restored to Move 1 (0 steps), trolley still Move 1's row 4 (9.8 s return).
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK01.5.1.01", start=300000, sec=30)
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        self.assertTrue(moves[2]["excluded"])
        segs3 = {s["name"]: s["seconds"] for s in moves[3]["segments"]}
        self.assertEqual(segs3["gantry"], 0.0)
        self.assertNotIn("spreader_start_assumed", moves[3]["assumption_flags"])
        # 32.9 + 9.8 s return from row 4 = 42.7 s. Parked at the lane it would be 32.9 s.
        self.assertAlmostEqual(moves[3]["t_ideal_s"], 42.7, places=1)

    def test_no_show_leaves_stored_spreader_position_unchanged(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                sec=1,
            )
            # Move 1: bay 5, row 4 set-down. Stored trolley offset 12.4 m.
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.4.01", start=100000, sec=10)
            # Move 2: no-show (handoff_timed_out) at bay 5 row 1. The leg does not end and the spreader has not set down.
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.5.1.01", start=200000, complete=False, sec=20)
            _exec(cur, order_id=2, leg_id=6, che_id=RTG1_ID, che_name="RTG01", event="handoff_timed_out", sim=210000, cvid=102, sec=21)
            # Move 3: bay 5 row 1. Starts from Move 1's row 4 (12.4 m -> 9.8 s return), same as if the no-show had not happened.
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK01.5.1.01", start=300000, sec=30)
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        self.assertNotIn("spreader_start_assumed", moves[3]["assumption_flags"])
        # 32.9 + 9.8 s return from row 4 = 42.7 s.
        self.assertAlmostEqual(moves[3]["t_ideal_s"], 42.7, places=1)

    def test_normal_dummy_slot_leaves_trolley_at_4m_for_next_move(self):
        with connection.cursor() as cur:
            self._visit(cur)
            self._insert_exec_context(
                cur,
                storage_grids=[{"code": "BLOCK01", "max_block_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}],
                sec=1,
            )
            # Move 1: bay 5, row 4.
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.4.01", start=100000, sec=10)
            # Move 2: normal completed dummy slot -> falls back, leaves prev bay at 5, leaves trolley at 4.0 m (row 1).
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01-DUMMY-01", start=200000, sec=20)
            # Move 3: bay 7, row 1 -> 1 bay step from Move 1 (8.0 s) + 3.2 s return from 4.0 m + 32.9 s = 44.1 s.
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK01.7.1.01", start=300000, sec=30)
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        self.assertEqual(moves[2]["ideal_source"], "fallback")
        segs3 = {s["name"]: s["seconds"] for s in moves[3]["segments"]}
        self.assertEqual(segs3["gantry"], 8.0)
        self.assertNotIn("spreader_start_assumed", moves[3]["assumption_flags"])
        self.assertAlmostEqual(moves[3]["t_ideal_s"], 44.1, places=1)

    def test_excluded_leg_between_two_scored_legs_does_not_replace_previous_bay(self):
        # QA #208 n-2: excluded leg in bay 7 between bay 5 and bay 7 must not erase the 5 -> 7 bay step.
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, sec=10)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.7.1.01", start=200000, complete=False, sec=20)
            _exec(cur, order_id=2, leg_id=6, che_id=RTG1_ID, che_name="RTG01", event="leg_failed", sim=210000, cvid=102, sec=21)
            self._order(cur, order_id=3, cvid=103, rtg_leg_id=9, dest_code="BLOCK01.7.1.01", start=300000, sec=30)
        moves = {m["order_id"]: m for m in self._kpis()["rtg_moves"]}
        self.assertTrue(moves[2]["excluded"])
        self.assertEqual(next(s["seconds"] for s in moves[3]["segments"] if s["name"] == "gantry"), 8.0)

    def test_zero_length_actual_beside_scored_move_does_not_break_cycle_s(self):
        # QA #208 n-3: a leg with t_actual_s == 0.0 beside a scored move must not be counted in cycle_s / implied_moves_per_h.
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, duration=0, sec=10)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.5.1.01", start=200000, duration=60000, sec=20)
        p = self._kpis()
        moves = {m["order_id"]: m for m in p["rtg_moves"]}
        self.assertEqual(moves[1]["t_actual_s"], 0.0)
        self.assertIsNone(moves[1]["p"])
        self.assertEqual(p["rtg_oee"]["cycle_s"], 60.0)
        self.assertEqual(p["rtg_oee"]["implied_moves_per_h"], 60.0)

    def test_rollup_p_is_time_weighted_not_mean_of_per_move_p(self):
        # QA #208 n-4: two moves with different actuals -> roll-up P = sum(ideal)/sum(actual), not mean(P).
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code="BLOCK01.5.1.01", start=100000, duration=40000, sec=10)
            self._order(cur, order_id=2, cvid=102, rtg_leg_id=6, dest_code="BLOCK01.5.1.01", start=200000, duration=120000, sec=20)
        p = self._kpis()
        moves = {m["order_id"]: m for m in p["rtg_moves"]}
        expected_weighted = round((moves[1]["t_ideal_s"] + moves[2]["t_ideal_s"]) / (40.0 + 120.0), 4)
        mean_of_p = round((moves[1]["p"] + moves[2]["p"]) / 2.0, 4)
        self.assertNotEqual(expected_weighted, mean_of_p)
        self.assertEqual(p["rtg_oee"]["performance"], expected_weighted)


@skipUnlessDBFeature("has_select_for_update")
class ExistingKpiPayloadUnchangedTests(TestCase):
    """Existing keys, QC values and attribution stay identical to main 6152e42."""

    def setUp(self):
        self.schema_name = f"hist_base_test_{uuid.uuid4().hex[:12]}"
        with connection.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{self.schema_name}"')
            cur.execute(f'SET LOCAL search_path TO "{self.schema_name}", public')
            cur.execute(d134.HISTORIAN_TEST_DDL)

    def _seed_profile(self, profile):
        with connection.cursor() as cur:
            d134.AnalyticsHistorianPostgresIntegrationTests("test_unknown_visit_returns_none")._seed_full_visit(
                cur, timing_profile=profile
            )

    def _reset_schema(self, cur):
        cur.execute(f'DROP SCHEMA "{self.schema_name}" CASCADE')
        self.schema_name = f"hist_base_test_{uuid.uuid4().hex[:12]}"
        cur.execute(f'CREATE SCHEMA "{self.schema_name}"')
        cur.execute(f'SET LOCAL search_path TO "{self.schema_name}", public')
        cur.execute(d134.HISTORIAN_TEST_DDL)

    def test_existing_payload_matches_main_baseline(self):
        baseline = json.loads(BASELINE.read_text())
        for profile in ("realistic", "fast"):
            with self.subTest(profile=profile):
                self._seed_profile(profile)
                payload, _ = compute_visit_kpis(connection, 1)
                from execution.services.oee_ideal_cycle import FORMULA_VERSION
                existing = {k: v for k, v in payload.items() if k not in ("rtg_oee", "rtg_moves")}
                expected = json.loads(json.dumps(baseline[profile]))
                # S7 (D-152 T-QC) bumps formula_version and aligns Q1 ideal (73.8 -> 70.3 s);
                # every other QC/TT/visit field stays identical.
                self.assertEqual(existing["qc_oee"]["formula_version"], FORMULA_VERSION)
                expected["qc_oee"]["formula_version"] = FORMULA_VERSION
                q1 = expected["qc_moves"][0]
                q1["t_ideal_s"] = 70.3
                q1["deltas"]["reference_ideal_s"] = 70.3
                for seg in q1["segments"]:
                    if seg["name"] == "approach":
                        seg["seconds"] = 23.1
                    elif seg["name"] == "clear_up":
                        seg["seconds"] = 0.8
                    elif seg["name"] == "lower":
                        seg["seconds"] = 9.6
                if profile == "realistic":
                    q1["p"] = 0.703
                    expected["qc_oee"]["sum_ideal_s"] = 130.3
                    expected["qc_oee"]["effective_mean_ideal_cycle_s"] = 65.15
                    expected["qc_oee"]["performance"] = 0.8687
                    expected["qc_oee"]["value"] = 0.8687
                self.assertEqual(
                    json.dumps(existing, sort_keys=True, default=str),
                    json.dumps(expected, sort_keys=True, default=str),
                )
                with connection.cursor() as cur:
                    self._reset_schema(cur)

    def test_empty_visit_matches_main_baseline(self):
        baseline = json.loads(BASELINE.read_text())
        with connection.cursor() as cur:
            d134._insert_raw(cur, epoch=EPOCH, sec=1)
            d134._insert_event(
                cur, schema="scms.visit.status_changed.v1", entity_type="carrier_visit", entity_id=5,
                revision=1, event_name="Arrived", sim_time_ms=0, payload={"data": {"entity_code": "V005"}}, sec=2,
            )
        payload, _ = compute_visit_kpis(connection, 5)
        from execution.services.oee_ideal_cycle import FORMULA_VERSION
        existing = {k: v for k, v in payload.items() if k not in ("rtg_oee", "rtg_moves")}
        expected = json.loads(json.dumps(baseline["empty"]))
        expected["qc_oee"]["formula_version"] = FORMULA_VERSION
        self.assertEqual(existing, expected)
        self.assertEqual(payload["rtg_moves"], [])
        self.assertEqual(payload["rtg_oee"]["reason"], "no_data")
