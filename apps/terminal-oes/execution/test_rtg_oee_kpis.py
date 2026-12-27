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
               states=True, positioning=30000):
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
        _exec(cur, order_id=order_id, leg_id=rtg_leg_id, che_id=rtg_id, che_name=rtg_name, event="leg_started", sim=start, cvid=cvid)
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
        self.assertAlmostEqual(m["t_ideal_s"], 22.2, places=1)
        self.assertAlmostEqual(m["t_actual_s"], 60.0, places=2)
        self.assertAlmostEqual(m["p"], round(22.2 / 60.0, 4), places=4)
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
        self.assertAlmostEqual(r["performance"], round(22.2 / 60.0, 4), places=4)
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
        self.assertAlmostEqual(m["t_ideal_s"], 28.8, places=1)

    def test_explicit_move_context_without_crane_type_is_read_as_rtg(self):
        ctx = {"move_type": "discharge", "set_down_row": 4, "set_down_tier": 1}
        with connection.cursor() as cur:
            self._visit(cur)
            self._order(cur, order_id=1, cvid=101, rtg_leg_id=3, dest_code=None, start=100000,
                        order_extra={"move_context": ctx})
        m = self._kpis()["rtg_moves"][0]
        self.assertEqual(m["ideal_source"], "computed")
        self.assertAlmostEqual(m["t_ideal_s"], 28.8, places=1)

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
                existing = {k: v for k, v in payload.items() if k not in ("rtg_oee", "rtg_moves")}
                self.assertEqual(
                    json.dumps(existing, sort_keys=True, default=str),
                    json.dumps(baseline[profile], sort_keys=True, default=str),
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
        existing = {k: v for k, v in payload.items() if k not in ("rtg_oee", "rtg_moves")}
        self.assertEqual(existing, baseline["empty"])
        self.assertEqual(payload["rtg_moves"], [])
        self.assertEqual(payload["rtg_oee"]["reason"], "no_data")
