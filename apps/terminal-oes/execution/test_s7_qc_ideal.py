"""S7 (D-152 T-QC): QC ideal cycle from stored qc_geometry and aligned durations.

Contract: vault Dev Team Notes/Design/BE-T-QC-S6-S7-contract-2026-12-29.md (ded28ee,
accepted), sections 5-6, following GD-D-152-T-QC-S6-design-2026-12-29 sections 4,
5.2, 5.3, 6.5, 6.6 and 9.2 ("OES ideal / S7").
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone

from django.test import SimpleTestCase

from execution.services.analytics_kpis import (
    _extract_leg_started_qc_geometry,
    _resolve_qc_leg_ideal,
    compute_visit_kpis,
)
from execution.services.oee_ideal_cycle import (
    FALLBACK_IDEAL_S,
    FORMULA_VERSION,
    OEE_IDEAL_CYCLE_CONFIG,
    MoveGeometryContext,
    _compute_qc_reference_q1,
    compute_ideal_cycle,
    compute_qc_ideal_from_geometry,
    format_fallback_warning_text,
)
from execution.services.qc_geometry import resolve_qc_geometry
from execution.test_s2_qc_slot_geometry import VESSEL_PROFILES


def _tv_profiles(side: str = "port"):
    p = copy.deepcopy(VESSEL_PROFILES)
    p["visits"][0]["side_alongside"] = side
    return p


def _geom_for_slot(
    bay: int,
    row: int,
    tier: int,
    deck_or_hold: str = "deck",
    *,
    side: str = "port",
    lift_empty: float = 0.0,
    lift_laden: float = 0.0,
):
    slot = {
        "bay": bay,
        "row": row,
        "tier": tier,
        "stow": f"{bay:03d}{row:02d}{tier:02d}",
        "deck_or_hold": deck_or_hold,
    }
    rec = resolve_qc_geometry(slot, [1], _tv_profiles(side))
    rec["configuration_revision"] = 1
    rec["lift_empty_m_per_min"] = lift_empty
    rec["lift_laden_m_per_min"] = lift_laden
    rec.pop("fallback", None)
    return rec


def _seg_map(res):
    return {seg["name"]: seg["seconds"] for seg in res.segments}


class S7FormulaVersionAndWorkedExamplesTests(SimpleTestCase):
    """Exact 0.1 s segment and total parity with GD design note sections 5.2, 5.3 and 6.6."""

    def test_formula_version_is_d139_v04_d152_tqc(self):
        self.assertEqual(FORMULA_VERSION, "d139-v0.4-d152-tqc")

    def test_reference_q1_uses_aligned_formula(self):
        self.assertEqual(_compute_qc_reference_q1(OEE_IDEAL_CYCLE_CONFIG), 70.3)

    def test_placeholder_geometry_matches_note_5_3(self):
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_height_m=18.1,
            set_down_height_m=4.1,
            trolley_distance_m=45.0,
            obstacle_height_m=18.1,
            approach_distance_m=45.0,
            below_deck=False,
            spreader_start_known=True,
            obstacle_from_profile=True,
        )
        res = compute_ideal_cycle(ctx)
        self.assertEqual(res.ideal_source, "computed")
        self.assertAlmostEqual(res.h_clear_m, 19.6, places=2)
        self.assertAlmostEqual(res.h_top_m, 21.6, places=2)
        self.assertEqual(
            _seg_map(res),
            {
                "approach": 23.1,
                "land": 2.0,
                "lock": 3.0,
                "clear_up": 0.8,
                "traverse": 22.0,
                "lower": 9.6,
                "unlock": 2.0,
                "hoist_clear": 7.8,
                "cell_guide": 0.0,
            },
        )
        self.assertEqual(res.t_ideal_s, 70.3)
        self.assertEqual(res.deltas["reference_ideal_s"], 70.3)
        self.assertEqual(res.deltas["total_delta_s"], 0.0)

    def test_tv_pioneer_worked_examples_port_alongside(self):
        # GD design note section 5.3 worked examples (TV PIONEER, port alongside).
        cases = [
            # (label, bay, row, tier, deck_or_hold, expected_total, expected_h_clear, expected_h_top, seg_checks)
            (
                "row 06 tier 82",
                33, 6, 82, "deck",
                99.3, 33.63, 35.63,
                {"approach": 31.9, "clear_up": 8.3, "traverse": 20.0, "lower": 18.2, "hoist_clear": 13.9, "cell_guide": 0.0},
            ),
            ("row 02 tier 90", 33, 2, 90, "deck", 91.9, 33.63, 35.63, {"cell_guide": 0.0}),
            ("row 08 tier 90", 33, 8, 90, "deck", 84.7, 33.63, 35.63, {"cell_guide": 0.0}),
            ("row 20 tier 94", 33, 20, 94, "deck", 63.8, 33.63, 35.63, {"cell_guide": 0.0}),
            (
                "row 20 tier 82 (shortest)",
                33, 20, 82, "deck",
                47.4, 18.09, 20.09,
                {"approach": 12.5, "clear_up": 0.8, "traverse": 11.4, "lower": 8.6, "hoist_clear": 7.1, "cell_guide": 0.0},
            ),
            (
                "row 18 tier 22 (shortest hold)",
                33, 18, 22, "hold",
                59.7, 15.5, 17.5,
                {"cell_guide": 10.0},
            ),
            ("row 19 tier 82 (longest deck)", 33, 19, 82, "deck", 128.5, 33.63, 35.63, {"cell_guide": 0.0}),
            (
                "row 17 tier 02 (longest hold)",
                33, 17, 2, "hold",
                131.6, 15.5, 17.5,
                {"approach": 53.9, "clear_up": 14.3, "traverse": 33.4, "lower": 7.0, "hoist_clear": 6.0, "cell_guide": 10.0},
            ),
        ]
        for label, bay, row, tier, doh, want_total, want_hc, want_ht, seg_checks in cases:
            with self.subTest(label=label):
                geom = _geom_for_slot(bay, row, tier, doh, side="port")
                self.assertEqual(geom["source"], "vessel_slot")
                res = compute_qc_ideal_from_geometry(geom)
                self.assertEqual(res.ideal_source, "computed")
                self.assertFalse(res.fallback_warning)
                self.assertNotIn("deck_inferred_from_height", res.assumption_flags)
                self.assertNotIn("obstacle_estimated", res.assumption_flags)
                self.assertNotIn("spreader_start_assumed", res.assumption_flags)
                self.assertAlmostEqual(res.h_clear_m, want_hc, places=2)
                self.assertAlmostEqual(res.h_top_m, want_ht, places=2)
                self.assertEqual(res.t_ideal_s, want_total)
                segs = _seg_map(res)
                for seg_name, want_s in seg_checks.items():
                    self.assertEqual(segs[seg_name], want_s, f"{label} segment {seg_name}")

    def test_starboard_mirror_matches_port_ranges(self):
        # Row 19 tier 82 starboard is nearest row to quay (mirrors port row 20 tier 82 = 47.4 s).
        stbd_near = compute_qc_ideal_from_geometry(_geom_for_slot(33, 19, 82, "deck", side="starboard"))
        self.assertEqual(stbd_near.t_ideal_s, 47.4)
        # Row 20 tier 82 starboard is farthest row from quay (mirrors port row 19 tier 82 = 128.5 s).
        stbd_far = compute_qc_ideal_from_geometry(_geom_for_slot(33, 20, 82, "deck", side="starboard"))
        self.assertEqual(stbd_far.t_ideal_s, 128.5)
        # Hold row 18 tier 02 starboard mirrors port row 17 tier 02 = 131.6 s.
        stbd_hold = compute_qc_ideal_from_geometry(_geom_for_slot(33, 18, 2, "hold", side="starboard"))
        self.assertEqual(stbd_hold.t_ideal_s, 131.6)

    def test_all_100_import_100_v1_seeded_slots(self):
        # import_100_v1 seeds 100 deck containers across rows 02, 04, 06, 08 and tiers 82..90.
        totals = []
        for bay in (29, 31, 33, 35, 37):
            for row in (6, 4, 2, 8):
                for tier in (82, 84, 86, 88, 90):
                    geom = _geom_for_slot(bay, row, tier, "deck", side="port")
                    res = compute_qc_ideal_from_geometry(geom)
                    self.assertEqual(res.ideal_source, "computed")
                    self.assertEqual(res.assumption_flags, ())
                    totals.append(res.t_ideal_s)
        self.assertEqual(len(totals), 100)
        self.assertEqual(min(totals), 84.7)
        self.assertEqual(max(totals), 104.1)
        self.assertAlmostEqual(sum(totals), 9440.0, places=1)

    def test_traverse_arc_and_approach_arc_dominate_short_trolley(self):
        # Trolley = 1.0 m -> trolley time 0.488 s;
        # approach phase 1 arc = 2.0 / 1.44 = 1.389 -> 1.4 s;
        # traverse arc = 2.0 / 2.06 + 2.0 / 1.63 = 2.198 -> 2.2 s.
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_height_m=18.1,
            set_down_height_m=4.1,
            trolley_distance_m=1.0,
            obstacle_height_m=18.1,
            approach_distance_m=1.0,
            below_deck=False,
            spreader_start_known=True,
            obstacle_from_profile=True,
        )
        res = compute_ideal_cycle(ctx)
        segs = _seg_map(res)
        # approach = phase1 (1.4) + phase2 ((19.6 - 18.1)/1.44 = 1.042 -> 1.1) = 2.5
        self.assertEqual(segs["approach"], 2.5)
        self.assertEqual(segs["traverse"], 2.2)

    def test_lift_speed_overrides_and_deltas(self):
        # GD design note section 6.6 example: row 06 tier 82 with both overrides at 60 m/min -> 142.4 s.
        geom = _geom_for_slot(33, 6, 82, "deck", side="port", lift_empty=60.0, lift_laden=60.0)
        res = compute_qc_ideal_from_geometry(geom)
        segs = _seg_map(res)
        self.assertEqual(segs["approach"], 37.1)
        self.assertEqual(segs["clear_up"], 17.1)
        self.assertEqual(segs["traverse"], 20.0)
        self.assertEqual(segs["lower"], 29.6)
        self.assertEqual(segs["hoist_clear"], 31.6)
        self.assertEqual(res.t_ideal_s, 142.4)
        # Effective speeds used in deltas: obs_delta = 32.13 - 18.1 = 14.03 m, 4 passes at 1.0 m/s = 56.1 s.
        obs_delta = {i["label"]: i["seconds"] for i in res.deltas["items"]}["obstacle"]
        self.assertEqual(obs_delta, 56.1)

    def test_independent_empty_and_laden_overrides(self):
        default_segs = _seg_map(compute_qc_ideal_from_geometry(_geom_for_slot(33, 6, 82, "deck")))
        empty_only = _seg_map(compute_qc_ideal_from_geometry(_geom_for_slot(33, 6, 82, "deck", lift_empty=60.0)))
        laden_only = _seg_map(compute_qc_ideal_from_geometry(_geom_for_slot(33, 6, 82, "deck", lift_laden=60.0)))

        # Empty override changes only approach & hoist_clear.
        self.assertEqual(empty_only["approach"], 37.1)
        self.assertEqual(empty_only["hoist_clear"], 31.6)
        self.assertEqual(empty_only["clear_up"], default_segs["clear_up"])
        self.assertEqual(empty_only["lower"], default_segs["lower"])

        # Laden override changes only clear_up & lower (and traverse when arc dominates).
        self.assertEqual(laden_only["clear_up"], 17.1)
        self.assertEqual(laden_only["lower"], 29.6)
        self.assertEqual(laden_only["approach"], default_segs["approach"])
        self.assertEqual(laden_only["hoist_clear"], default_segs["hoist_clear"])

    def test_invalid_lift_speed_overrides_fall_back_to_defaults(self):
        default_res = compute_qc_ideal_from_geometry(_geom_for_slot(33, 6, 82, "deck"))
        for bad in (0.0, -30.0, None, float("nan"), float("inf"), True, "60"):
            with self.subTest(bad=bad):
                geom = _geom_for_slot(33, 6, 82, "deck")
                geom["lift_empty_m_per_min"] = bad
                geom["lift_laden_m_per_min"] = bad
                res = compute_qc_ideal_from_geometry(geom)
                self.assertEqual(res.t_ideal_s, default_res.t_ideal_s)

    def test_legacy_explicit_move_context_keeps_16m_coaming_while_profile_does_not(self):
        # Legacy explicit move_context (obstacle_from_profile=False) still enforces 16.0 m coaming below deck.
        legacy = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="QC",
                move_type="discharge",
                pick_height_m=8.0,
                set_down_height_m=4.1,
                trolley_distance_m=45.0,
                obstacle_height_m=14.0,
                approach_distance_m=45.0,
                below_deck=True,
                spreader_start_known=True,
            )
        )
        self.assertAlmostEqual(legacy.h_clear_m, 17.5, places=2)

        # Stored profile geometry (source=vessel_slot) uses 14.0 m coaming without imposing 16.0 m.
        profile = compute_qc_ideal_from_geometry(
            {
                "source": "vessel_slot",
                "pick_height_m": 8.0,
                "trolley_offset_m": 45.0,
                "below_deck": True,
                "obstacle_height_m": 14.0,
                "lift_empty_m_per_min": 0.0,
                "lift_laden_m_per_min": 0.0,
                "flags": [],
            }
        )
        self.assertAlmostEqual(profile.h_clear_m, 15.5, places=2)
        self.assertLess(profile.t_ideal_s, legacy.t_ideal_s)


class S7FallbackAndFlagsTests(SimpleTestCase):
    def test_fallback_qc_geometry_returns_60s_with_warning_and_flags(self):
        geom = {
            "source": "fallback",
            "pick_height_m": 18.1,
            "trolley_offset_m": 45.0,
            "below_deck": None,
            "coaming_top_m": None,
            "neighbour_top_m": None,
            "obstacle_height_m": 18.1,
            "lift_empty_m_per_min": 0.0,
            "lift_laden_m_per_min": 0.0,
            "flags": ["vessel_profile_missing", "invalid_command_metrics"],
        }
        res = compute_qc_ideal_from_geometry(geom)
        self.assertEqual(res.t_ideal_s, FALLBACK_IDEAL_S)
        self.assertEqual(res.ideal_source, "fallback")
        self.assertTrue(res.fallback_warning)
        self.assertEqual(res.fallback_warning_text, format_fallback_warning_text(1))
        self.assertEqual(res.assumption_flags, ("vessel_profile_missing", "invalid_command_metrics"))
        self.assertEqual(res.segments, ())
        self.assertIsNone(res.deltas)
        # Even if numeric/bool fields are populated, source != "vessel_slot" must still fall back.
        geom_with_bool = dict(geom, below_deck=False)
        res2 = compute_qc_ideal_from_geometry(geom_with_bool)
        self.assertEqual(res2.ideal_source, "fallback")
        self.assertEqual(res2.t_ideal_s, FALLBACK_IDEAL_S)

    def test_missing_qc_geometry_returns_60s_with_empty_flags(self):
        res = compute_qc_ideal_from_geometry(None)
        self.assertEqual(res.t_ideal_s, FALLBACK_IDEAL_S)
        self.assertEqual(res.ideal_source, "fallback")
        self.assertTrue(res.fallback_warning)
        self.assertEqual(res.assumption_flags, ())

    def test_reach_flags_on_vessel_slot_copied_into_assumption_flags(self):
        geom = _geom_for_slot(33, 6, 82, "deck")
        geom["flags"] = ["beyond_outreach", "above_lift_limit"]
        res = compute_qc_ideal_from_geometry(geom)
        self.assertEqual(res.ideal_source, "computed")
        self.assertFalse(res.fallback_warning)
        self.assertEqual(res.t_ideal_s, 99.3)
        self.assertEqual(res.assumption_flags, ("beyond_outreach", "above_lift_limit"))

    def test_malformed_vessel_slot_geometry_falls_back_safely(self):
        for bad_patch in (
            {"pick_height_m": None},
            {"trolley_offset_m": "bad"},
            {"obstacle_height_m": float("nan")},
            {"below_deck": None},
            {"below_deck": "false"},
        ):
            with self.subTest(bad_patch=bad_patch):
                geom = _geom_for_slot(33, 6, 82, "deck")
                geom["flags"] = ["reach_unknown"]
                geom.update(bad_patch)
                res = compute_qc_ideal_from_geometry(geom)
                self.assertEqual(res.ideal_source, "fallback")
                self.assertEqual(res.t_ideal_s, FALLBACK_IDEAL_S)
                self.assertTrue(res.fallback_warning)
                self.assertEqual(res.assumption_flags, ("reach_unknown", "qc_geometry_malformed"))


class _FakeCursor:
    """Minimal cursor stub for running compute_visit_kpis in SimpleTestCase (no PG skip)."""

    def __init__(self, responses):
        self._responses = list(responses)
        self._current = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        sql_l = " ".join(sql.lower().split())
        for matcher, rows in self._responses:
            if matcher(sql_l):
                self._current = list(rows)
                return
        self._current = []

    def fetchone(self):
        return self._current[0] if self._current else None

    def fetchall(self):
        return list(self._current)


class _FakeConn:
    def __init__(self, responses):
        self._responses = responses

    def cursor(self):
        return _FakeCursor(self._responses)


class S7AnalyticsKpisIntegrationTests(SimpleTestCase):
    """Verify analytics_kpis.py reads leg_started.data.qc_geometry with proper precedence."""

    def _run_kpis(self, *, leg_started_data, leg_kind="handle", order_move_context=None, profile="realistic", che_name="QC01"):
        t0 = datetime(2027, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2027, 1, 1, 10, 2, 0, tzinfo=timezone.utc)
        order_obj = {"order_id": 10}
        if order_move_context is not None:
            order_obj["move_context"] = order_move_context

        # Rows match the SELECT column order in analytics_kpis.py.
        order_rows = [
            (
                10,
                501,
                0,
                {"data": {"order": order_obj, "legs": [{"id": 100, "leg_kind": leg_kind}]}},
            )
        ]
        exec_rows = [
            (
                10,
                100,
                1,
                501,
                "leg_started",
                0,
                t0,
                {"data": {"che_name": che_name, **leg_started_data}, "session_id": "sess-1"},
                t0,
            ),
            (
                10,
                100,
                1,
                501,
                "leg_completed",
                120000,
                t1,
                {"data": {"che_name": che_name}, "session_id": "sess-1"},
                t1,
            ),
        ]
        responses = [
            (lambda s: "select 1 from uns_event" in s, [(1,)]),
            (lambda s: "sim/timing/profile" in s, [(profile,)]),
            (lambda s: "scms.visit.status_changed.v1" in s, []),
            (lambda s: "scms.order.released.v1" in s, order_rows),
            (lambda s: "scms.execution.event.v1" in s and "e.event_name" in s, exec_rows),
            (lambda s: "scms.site.execution-context.v1" in s, []),
            (lambda s: "from che_state_transition" in s, []),
            (lambda s: "reset_epoch" in s and "limit" in s, [("ep-1",)]),
            (lambda s: "select distinct reset_epoch" in s or "group by reset_epoch" in s, [("ep-1", t0)]),
        ]
        payload, _ = compute_visit_kpis(_FakeConn(responses), 1, reset_epoch="ep-1")
        return payload

    def test_qc_geometry_on_leg_started_computes_ideal_and_sets_discharge(self):
        geom = _geom_for_slot(33, 6, 82, "deck")
        payload = self._run_kpis(leg_started_data={"qc_geometry": geom}, leg_kind="handle")
        self.assertEqual(payload["qc_oee"]["formula_version"], "d139-v0.4-d152-tqc")
        self.assertEqual(payload["qc_oee"]["fallback_count"], 0)
        self.assertEqual(len(payload["qc_moves"]), 1)
        m = payload["qc_moves"][0]
        self.assertEqual(m["move_type"], "discharge")
        self.assertEqual(m["ideal_source"], "computed")
        self.assertFalse(m["fallback_warning"])
        self.assertEqual(m["t_ideal_s"], 99.3)
        self.assertEqual(m["t_actual_s"], 120.0)
        self.assertAlmostEqual(m["p"], round(99.3 / 120.0, 4), places=4)

    def test_explicit_move_context_wins_over_qc_geometry(self):
        geom = _geom_for_slot(33, 6, 82, "deck")  # 99.3 s
        explicit = {
            "crane_type": "QC",
            "move_type": "discharge",
            "pick_height_m": 18.1,
            "set_down_height_m": 4.1,
            "trolley_distance_m": 45.0,
            "obstacle_height_m": 18.1,
            "approach_distance_m": 45.0,
            "below_deck": False,
        }  # 70.3 s
        payload = self._run_kpis(
            leg_started_data={"qc_geometry": geom},
            order_move_context=explicit,
        )
        m = payload["qc_moves"][0]
        self.assertEqual(m["ideal_source"], "computed")
        self.assertEqual(m["t_ideal_s"], 70.3)

    def test_fallback_qc_geometry_uses_60s_and_copies_flags(self):
        geom = {
            "source": "fallback",
            "pick_height_m": 18.1,
            "trolley_offset_m": 45.0,
            "below_deck": None,
            "obstacle_height_m": 18.1,
            "lift_empty_m_per_min": 0.0,
            "lift_laden_m_per_min": 0.0,
            "flags": ["vessel_slot_missing"],
        }
        payload = self._run_kpis(leg_started_data={"qc_geometry": geom})
        self.assertEqual(payload["qc_oee"]["fallback_count"], 1)
        m = payload["qc_moves"][0]
        self.assertEqual(m["move_type"], "discharge")
        self.assertEqual(m["ideal_source"], "fallback")
        self.assertEqual(m["t_ideal_s"], 60.0)
        self.assertTrue(m["fallback_warning"])
        self.assertEqual(m["assumption_flags"], ["vessel_slot_missing"])

    def test_legacy_run_without_qc_geometry_uses_60s_fallback(self):
        payload = self._run_kpis(leg_started_data={})
        self.assertEqual(payload["qc_oee"]["fallback_count"], 1)
        m = payload["qc_moves"][0]
        self.assertEqual(m["move_type"], "unknown")
        self.assertEqual(m["ideal_source"], "fallback")
        self.assertEqual(m["t_ideal_s"], 60.0)
        self.assertEqual(m["assumption_flags"], [])

    def test_fast_profile_keeps_realistic_ideal_and_suppresses_performance(self):
        geom = _geom_for_slot(33, 6, 82, "deck")
        payload = self._run_kpis(leg_started_data={"qc_geometry": geom}, profile="fast")
        self.assertIsNone(payload["qc_oee"]["performance"])
        self.assertEqual(payload["qc_oee"]["reason"], "fast_profile_not_representative")
        m = payload["qc_moves"][0]
        self.assertEqual(m["t_ideal_s"], 99.3)
        self.assertIsNone(m["p"])

    def test_helper_extract_and_resolve_directly(self):
        geom = _geom_for_slot(33, 20, 82, "deck")
        events = [
            {"event_name": "leg_dispatched", "payload": {"data": {"qc_geometry": _geom_for_slot(33, 6, 82, "deck")}}},
            {"event_name": "leg_started", "payload": {"data": {"qc_geometry": geom}}},
        ]
        self.assertEqual(_extract_leg_started_qc_geometry(events), geom)
        res, resolved_move_type = _resolve_qc_leg_ideal(None, None, events, "unknown")
        self.assertEqual(resolved_move_type, "discharge")
        self.assertEqual(res.t_ideal_s, 47.4)

    def test_renamed_qc_with_handle_leg_kind_and_qc_geometry_is_counted(self):
        geom = _geom_for_slot(33, 6, 82, "deck")
        payload = self._run_kpis(
            leg_started_data={"qc_geometry": geom},
            leg_kind="handle",
            che_name="QUAY-A",
        )
        self.assertEqual(len(payload["qc_moves"]), 1)
        m = payload["qc_moves"][0]
        self.assertEqual(m["crane"], "QUAY-A")
        self.assertEqual(m["move_type"], "discharge")
        self.assertEqual(m["ideal_source"], "computed")
        self.assertEqual(m["t_ideal_s"], 99.3)

    def test_renamed_non_qc_leg_without_qc_geometry_is_not_counted(self):
        payload = self._run_kpis(
            leg_started_data={},
            leg_kind="handle",
            che_name="QUAY-A",
        )
        self.assertEqual(len(payload["qc_moves"]), 0)


class S7DefensiveGuardsTests(SimpleTestCase):
    """QA m-2, m-3, m-5 and SME 2d563a1 #5/#7: range, overflow, extreme speeds."""

    def test_oversized_overflow_and_negative_trolley_geometry_fall_back_safely(self):
        for bad_patch in (
            {"pick_height_m": 1e9},
            {"trolley_offset_m": 1e9},
            {"obstacle_height_m": 1e9},
            {"obstacle_height_m": -3.0},
            {"pick_height_m": 10 ** 400},
            {"trolley_offset_m": -40.85},
        ):
            with self.subTest(bad_patch=bad_patch):
                geom = _geom_for_slot(33, 6, 82, "deck")
                geom.update(bad_patch)
                res = compute_qc_ideal_from_geometry(geom)
                self.assertEqual(res.ideal_source, "fallback")
                self.assertEqual(res.t_ideal_s, FALLBACK_IDEAL_S)
                self.assertTrue(res.fallback_warning)
                self.assertIn("qc_geometry_malformed", res.assumption_flags)

    def test_extreme_and_subnormal_lift_speeds_match_godot_and_flag_implausible(self):
        # 0.3 m/min -> floored to 0.01 m/s like Godot SpreaderModel.gd -> 10121.0 s.
        slow = _geom_for_slot(33, 6, 82, "deck", lift_empty=0.3, lift_laden=0.3)
        res_slow = compute_qc_ideal_from_geometry(slow)
        self.assertEqual(res_slow.ideal_source, "computed")
        self.assertEqual(res_slow.t_ideal_s, 10121.0)
        self.assertIn("lift_speed_implausible", res_slow.assumption_flags)

        # Positive subnormal 5e-324 m/min must not raise ZeroDivisionError; matches 0.01 m/s floor.
        sub = _geom_for_slot(33, 6, 82, "deck", lift_empty=5e-324, lift_laden=5e-324)
        res_sub = compute_qc_ideal_from_geometry(sub)
        self.assertEqual(res_sub.ideal_source, "computed")
        self.assertEqual(res_sub.t_ideal_s, 10121.0)
        self.assertIn("lift_speed_implausible", res_sub.assumption_flags)

        # 1e20 m/min -> each nonzero phase floored at 0.1 s like Godot -> 47.4 s.
        fast = _geom_for_slot(33, 6, 82, "deck", lift_empty=1e20, lift_laden=1e20)
        res_fast = compute_qc_ideal_from_geometry(fast)
        self.assertEqual(res_fast.ideal_source, "computed")
        self.assertEqual(res_fast.t_ideal_s, 47.4)
        self.assertIn("lift_speed_implausible", res_fast.assumption_flags)

        # 100,000 m/min flags implausible.
        fast2 = _geom_for_slot(33, 20, 82, "deck", lift_empty=100000.0, lift_laden=100000.0)
        res_fast2 = compute_qc_ideal_from_geometry(fast2)
        self.assertIn("lift_speed_implausible", res_fast2.assumption_flags)

    def test_invalid_non_zero_lift_speeds_flag_lift_speed_invalid_while_zero_does_not(self):
        # 0.0 and None mean default (no flag).
        for unset in (0.0, None):
            geom = _geom_for_slot(33, 6, 82, "deck")
            geom["lift_empty_m_per_min"] = unset
            geom["lift_laden_m_per_min"] = unset
            res = compute_qc_ideal_from_geometry(geom)
            self.assertNotIn("lift_speed_invalid", res.assumption_flags)
            self.assertNotIn("lift_speed_implausible", res.assumption_flags)

        for bad in (-30.0, float("nan"), float("inf"), True, "60"):
            with self.subTest(bad=bad):
                geom = _geom_for_slot(33, 6, 82, "deck")
                geom["lift_empty_m_per_min"] = bad
                res = compute_qc_ideal_from_geometry(geom)
                self.assertEqual(res.t_ideal_s, 99.3)
                self.assertIn("lift_speed_invalid", res.assumption_flags)
