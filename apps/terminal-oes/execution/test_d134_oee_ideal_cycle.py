"""Tests for D-139 / D-140 factor-based OEE ideal-cycle formula (Slice 2)."""
from __future__ import annotations

from django.test import SimpleTestCase

from execution.services.oee_ideal_cycle import (
    ABOVE_STANDARD_THRESHOLD,
    ABOVE_STANDARD_WARNING,
    ACTUAL_BASIS,
    FALLBACK_IDEAL_S,
    FALLBACK_POLICY,
    FORMULA_VERSION,
    IDEAL_SHORT_LABEL,
    K8_DEFINITION_TEXT,
    OEE_IDEAL_CYCLE_CONFIG,
    SPEED_BASIS,
    TT_FUEL_RATES_REALISTIC,
    WAIT_CAUSE_KINDS,
    WAIT_PHASES,
    MoveGeometryContext,
    _ceil_step,
    compute_ideal_cycle,
    compute_move_performance,
    compute_rollup_performance,
    estimate_tt_fuel_liters,
    format_fallback_warning_text,
    normalize_wait_attribution,
)


class LockedD140ConstantsTests(SimpleTestCase):
    """Verify every v1 locked constant matches SME-D-139 v0.2 and D-140."""

    def test_contract_metadata_constants(self):
        self.assertEqual(ACTUAL_BASIS, "includes_truck_waits")
        self.assertEqual(SPEED_BASIS, "telemetry_reference")
        self.assertEqual(FALLBACK_IDEAL_S, 60.0)
        self.assertEqual(FALLBACK_POLICY, "flat_60s_with_warning")
        self.assertEqual(ABOVE_STANDARD_THRESHOLD, 1.10)
        self.assertEqual(ABOVE_STANDARD_WARNING, "faster than standard — check geometry/inputs")
        self.assertEqual(IDEAL_SHORT_LABEL, "Ideal (per move)")
        self.assertTrue(FORMULA_VERSION)
        self.assertIn("including waits for trucks", K8_DEFINITION_TEXT)
        self.assertIn("60 s fallback", K8_DEFINITION_TEXT)
        self.assertIn("telemetry reference speeds", K8_DEFINITION_TEXT)

    def test_locked_telemetry_cruise_speeds_d140_2a(self):
        cfg = OEE_IDEAL_CYCLE_CONFIG
        self.assertAlmostEqual(cfg.qc_hoist_empty_up_mps, 2.27, places=4)
        self.assertAlmostEqual(cfg.qc_hoist_empty_down_mps, 1.44, places=4)
        self.assertAlmostEqual(cfg.qc_hoist_laden_up_mps, 2.06, places=4)
        self.assertAlmostEqual(cfg.qc_hoist_laden_down_mps, 1.63, places=4)
        self.assertAlmostEqual(cfg.qc_trolley_mps, 123.0 / 60.0, places=4)
        # D-140 2A: RTG hoist ~1.1 m/s empty and laden (replaces 0.43 m/s laden)
        self.assertAlmostEqual(cfg.rtg_hoist_mps, 1.1, places=4)
        self.assertAlmostEqual(cfg.rtg_trolley_mps, 76.0 / 60.0, places=4)
        self.assertAlmostEqual(cfg.rtg_gantry_mps, 130.0 / 60.0, places=4)

    def test_locked_dwells_and_geometry_placeholders(self):
        cfg = OEE_IDEAL_CYCLE_CONFIG
        self.assertEqual(cfg.lock_dwell_s, 3.0)
        self.assertEqual(cfg.unlock_dwell_s, 2.0)
        self.assertEqual(cfg.landing_s, 2.0)
        self.assertEqual(cfg.qc_cell_guide_s, 10.0)
        self.assertEqual(cfg.rtg_gantry_start_stop_s, 5.0)
        self.assertEqual(cfg.container_height_m, 2.59)
        self.assertEqual(cfg.qc_clearance_m, 1.5)
        self.assertEqual(cfg.qc_arc_rise_m, 2.0)
        self.assertEqual(cfg.rtg_clearance_m, 1.0)
        self.assertEqual(cfg.rtg_arc_rise_m, 1.5)
        self.assertEqual(cfg.tt_set_down_height_m, 4.1)
        self.assertEqual(cfg.qc_default_trolley_m, 45.0)
        self.assertEqual(cfg.rtg_row_pitch_m, 2.8)
        self.assertEqual(cfg.rtg_lane_to_row1_m, 4.0)
        self.assertEqual(cfg.rtg_bay_pitch_m, 6.4)
        self.assertEqual(cfg.qc_deck_tier1_top_m, 18.1)
        self.assertEqual(cfg.qc_hatch_coaming_top_m, 16.0)
        self.assertEqual(cfg.sim_step_s, 0.1)

    def test_locked_tt_fuel_rates_d140_4a(self):
        self.assertEqual(TT_FUEL_RATES_REALISTIC["driving_lph"], 3.5)
        self.assertEqual(TT_FUEL_RATES_REALISTIC["stationary_lph"], 1.8)
        self.assertEqual(
            TT_FUEL_RATES_REALISTIC["fast_profile_label"],
            "fast profile, not representative",
        )
        # 1 hour driving = 3.5 L; 1 hour stationary = 1.8 L
        self.assertAlmostEqual(
            estimate_tt_fuel_liters(driving_s=3600.0, stationary_s=0.0), 3.5, places=4
        )
        self.assertAlmostEqual(
            estimate_tt_fuel_liters(driving_s=0.0, stationary_s=3600.0), 1.8, places=4
        )
        # Combined 30 min driving + 30 min stationary = 2.65 L
        self.assertAlmostEqual(
            estimate_tt_fuel_liters(driving_s=1800.0, stationary_s=1800.0), 2.65, places=4
        )
        # Negative durations clamp safely to 0
        self.assertAlmostEqual(
            estimate_tt_fuel_liters(driving_s=-10.0, stationary_s=-5.0), 0.0, places=4
        )

    def test_wait_enums_match_sme_v02(self):
        self.assertEqual(
            WAIT_CAUSE_KINDS,
            ("tt_not_arrived", "tt_not_ready", "landing_blocked", "unknown"),
        )
        self.assertEqual(
            WAIT_PHASES,
            ("before_pick", "mid_carry", "before_set_down"),
        )


class QcWorkedExamplesTests(SimpleTestCase):
    """Verify QC worked examples Q1-Q6 from SME-D-139 v0.2 section 6.1.

    Individual segments are rounded up to 100 ms steps (section 4.1), so
    totals sit within <= 0.6 s of the unrounded summary table in section 6.1.
    """

    def _seg_map(self, res):
        return {seg["name"]: seg["seconds"] for seg in res.segments}

    def test_q1_above_deck_tier1_quayside(self):
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_height_m=18.1,
            set_down_height_m=4.1,
            trolley_distance_m=45.0,
            obstacle_height_m=18.1,
            approach_distance_m=45.0,
            below_deck=False,
        )
        res = compute_ideal_cycle(ctx)
        self.assertEqual(res.ideal_source, "computed")
        self.assertFalse(res.fallback_warning)
        self.assertIsNone(res.fallback_warning_text)
        self.assertEqual(res.assumption_flags, ())
        self.assertAlmostEqual(res.h_top_m, 21.6, places=1)
        self.assertAlmostEqual(res.t_ideal_s, 73.5, delta=0.6)
        segs = self._seg_map(res)
        self.assertEqual(segs["cell_guide"], 0.0)
        self.assertEqual(segs["land"], 2.0)
        self.assertEqual(segs["lock"], 3.0)
        self.assertEqual(segs["unlock"], 2.0)
        # Sum of rounded segments equals t_ideal_s exactly
        self.assertAlmostEqual(sum(segs.values()), res.t_ideal_s, places=1)
        self.assertIsNotNone(res.deltas)
        self.assertEqual(res.deltas["reference_move"], "Q1")

    def test_q2_above_deck_with_3tier_obstacle(self):
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_height_m=18.1,
            set_down_height_m=4.1,
            trolley_distance_m=45.0,
            obstacle_height_m=18.1 + 3 * 2.59,
            approach_distance_m=45.0,
            below_deck=False,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.h_top_m, 29.4, places=1)
        self.assertAlmostEqual(res.t_ideal_s, 90.9, delta=0.6)
        labels = {item["label"]: item["seconds"] for item in res.deltas["items"]}
        self.assertIn("obstacle", labels)
        self.assertGreater(labels["obstacle"], 15.0)

    def test_q3_above_deck_tier4(self):
        h = 18.1 + 3 * 2.59
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_height_m=h,
            set_down_height_m=4.1,
            trolley_distance_m=45.0,
            obstacle_height_m=h,
            approach_distance_m=45.0,
            below_deck=False,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.h_top_m, 29.4, places=1)
        self.assertAlmostEqual(res.t_ideal_s, 81.7, delta=0.6)

    def test_q4_below_deck_upper_hold(self):
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_height_m=8.0,
            set_down_height_m=4.1,
            trolley_distance_m=45.0,
            obstacle_height_m=16.0,
            approach_distance_m=45.0,
            below_deck=True,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.h_top_m, 19.5, places=1)
        self.assertAlmostEqual(res.t_ideal_s, 90.7, delta=0.6)
        self.assertEqual(self._seg_map(res)["cell_guide"], 10.0)

    def test_q5_below_deck_deep_hold_with_high_deck_stack(self):
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_height_m=-4.0,
            set_down_height_m=4.1,
            trolley_distance_m=45.0,
            obstacle_height_m=18.1 + 3 * 2.59,
            approach_distance_m=45.0,
            below_deck=True,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.h_top_m, 29.4, places=1)
        self.assertAlmostEqual(res.t_ideal_s, 127.0, delta=0.6)
        self.assertEqual(self._seg_map(res)["cell_guide"], 10.0)

    def test_q6_above_deck_seaside_row_65m(self):
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_height_m=18.1,
            set_down_height_m=4.1,
            trolley_distance_m=65.0,
            obstacle_height_m=18.1,
            approach_distance_m=65.0,
            below_deck=False,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.h_top_m, 21.6, places=1)
        self.assertAlmostEqual(res.t_ideal_s, 93.0, delta=0.6)

    def test_qc_deck_tier_derivation_and_assumed_inputs_not_fallback(self):
        # Provide deck/tier only (no obstacle height, no approach distance, no trolley distance)
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_tier=1,
            below_deck=False,
        )
        res = compute_ideal_cycle(ctx)
        self.assertEqual(res.ideal_source, "computed")
        self.assertFalse(res.fallback_warning)
        self.assertIn("spreader_start_assumed", res.assumption_flags)
        self.assertIn("obstacle_estimated", res.assumption_flags)
        self.assertIn("trolley_distance_assumed", res.assumption_flags)
        self.assertAlmostEqual(res.t_ideal_s, 73.5, delta=0.6)

    def test_qc_step_rounding_rounds_up_to_100ms(self):
        # Every segment must be an exact multiple of 0.1 s
        ctx = MoveGeometryContext(
            crane_type="QC",
            move_type="discharge",
            pick_height_m=18.1,
            set_down_height_m=4.1,
            trolley_distance_m=45.0,
            obstacle_height_m=18.1,
            approach_distance_m=45.0,
            below_deck=False,
        )
        res = compute_ideal_cycle(ctx)
        for seg in res.segments:
            scaled = round(seg["seconds"] * 10, 6)
            self.assertEqual(scaled, round(scaled), msg=f"Segment {seg} not on 0.1s step")


class RtgWorkedExamplesTests(SimpleTestCase):
    """Verify RTG worked examples R1-R7 from SME-D-139 v0.2 section 6.2."""

    def _seg_map(self, res):
        return {seg["name"]: seg["seconds"] for seg in res.segments}

    def test_r1_lane_to_row1_tier1_starts_over_lane(self):
        ctx = MoveGeometryContext(
            crane_type="RTG",
            move_type="discharge",
            pick_height_m=4.1,
            set_down_height_m=2.59,
            trolley_distance_m=4.0,
            obstacle_height_m=2.59,
            approach_distance_m=0.0,
        )
        res = compute_ideal_cycle(ctx)
        self.assertEqual(res.ideal_source, "computed")
        # Per SME-D-139 v0.2 section 4.2, obstacle height includes pick top (4.1 m chassis).
        self.assertAlmostEqual(res.h_top_m, 6.6, places=1)
        self.assertAlmostEqual(res.t_ideal_s, 22.2, delta=0.6)
        self.assertEqual(self._seg_map(res)["gantry"], 0.0)

    def test_r2_lane_to_row4_tier3_over_3high(self):
        d = 4.0 + 3 * 2.8
        ctx = MoveGeometryContext(
            crane_type="RTG",
            move_type="discharge",
            pick_height_m=4.1,
            set_down_height_m=3 * 2.59,
            trolley_distance_m=d,
            obstacle_height_m=3 * 2.59,
            approach_distance_m=d,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.h_top_m, 10.3, places=1)
        self.assertAlmostEqual(res.t_ideal_s, 42.3, delta=0.6)

    def test_r3_lane_to_row4_tier1_over_3high(self):
        d = 4.0 + 3 * 2.8
        ctx = MoveGeometryContext(
            crane_type="RTG",
            move_type="discharge",
            pick_height_m=4.1,
            set_down_height_m=2.59,
            trolley_distance_m=d,
            obstacle_height_m=3 * 2.59,
            approach_distance_m=d,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.t_ideal_s, 51.8, delta=0.6)

    def test_r4_lane_to_row6_tier4_over_5high(self):
        d = 4.0 + 5 * 2.8
        ctx = MoveGeometryContext(
            crane_type="RTG",
            move_type="discharge",
            pick_height_m=4.1,
            set_down_height_m=4 * 2.59,
            trolley_distance_m=d,
            obstacle_height_m=5 * 2.59,
            approach_distance_m=d,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.h_top_m, 15.5, delta=0.1)
        self.assertAlmostEqual(res.t_ideal_s, 65.3, delta=0.7)

    def test_r5_stack_to_stack_reshuffle(self):
        ctx = MoveGeometryContext(
            crane_type="RTG",
            move_type="reshuffle",
            pick_height_m=3 * 2.59,
            set_down_height_m=2.59,
            trolley_distance_m=2 * 2.8,
            obstacle_height_m=3 * 2.59,
            approach_distance_m=0.0,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.t_ideal_s, 29.9, delta=0.6)

    def test_r6_with_3bay_gantry(self):
        ctx = MoveGeometryContext(
            crane_type="RTG",
            move_type="discharge",
            pick_height_m=4.1,
            set_down_height_m=3 * 2.59,
            trolley_distance_m=4.0 + 3 * 2.8,
            obstacle_height_m=3 * 2.59,
            approach_distance_m=0.0,
            bay_change_count=3,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(self._seg_map(res)["gantry"], 13.9, delta=0.1)
        self.assertAlmostEqual(res.t_ideal_s, 46.4, delta=0.6)

    def test_r7_load_row4_tier1_to_lane(self):
        d = 4.0 + 3 * 2.8
        ctx = MoveGeometryContext(
            crane_type="RTG",
            move_type="load",
            pick_height_m=2.59,
            set_down_height_m=4.1,
            trolley_distance_m=d,
            obstacle_height_m=3 * 2.59,
            approach_distance_m=d,
        )
        res = compute_ideal_cycle(ctx)
        self.assertAlmostEqual(res.t_ideal_s, 51.8, delta=0.6)


class FallbackAndPerformanceTests(SimpleTestCase):
    """Verify D-140 3A fallback, 1B waits, uncapped P, and roll-up math."""

    def test_missing_geometry_triggers_60s_fallback_with_warning(self):
        res = compute_ideal_cycle(None)
        self.assertEqual(res.ideal_source, "fallback")
        self.assertEqual(res.t_ideal_s, 60.0)
        self.assertTrue(res.fallback_warning)
        self.assertEqual(
            res.fallback_warning_text,
            "Computed ideal not available for 1 move(s): move geometry is missing, so a 60 s fallback ideal is used.",
        )
        self.assertEqual(res.segments, ())
        self.assertIsNone(res.deltas)
        self.assertEqual(res.assumption_flags, ())

    def test_empty_context_triggers_fallback(self):
        res = compute_ideal_cycle(MoveGeometryContext(crane_type="QC"))
        self.assertEqual(res.ideal_source, "fallback")
        self.assertEqual(res.t_ideal_s, 60.0)
        self.assertTrue(res.fallback_warning)

    def test_format_fallback_warning_text_exact(self):
        self.assertEqual(
            format_fallback_warning_text(3),
            "Computed ideal not available for 3 move(s): move geometry is missing, so a 60 s fallback ideal is used.",
        )
        self.assertIsNone(format_fallback_warning_text(0))

    def test_performance_not_capped_and_above_standard_strictly_gt_110pct(self):
        # Exactly 1.10 -> NOT flagged
        p_exact, flag_exact = compute_move_performance(55.0, 50.0)
        self.assertAlmostEqual(p_exact, 1.10, places=4)
        self.assertFalse(flag_exact)

        # 1.20 -> NOT capped and flagged
        p_high, flag_high = compute_move_performance(60.0, 50.0)
        self.assertAlmostEqual(p_high, 1.20, places=4)
        self.assertTrue(flag_high)

        # Zero / negative / None actual -> (None, False)
        self.assertEqual(compute_move_performance(60.0, 0.0), (None, False))
        self.assertEqual(compute_move_performance(60.0, -5.0), (None, False))
        self.assertEqual(compute_move_performance(60.0, None), (None, False))

    def test_rollup_is_sum_ratio_not_mean_of_per_move_p(self):
        # Move 1: 60 / 60 = 1.0
        # Move 2: 60 / 120 = 0.5
        # Arithmetic mean would be 0.75; true roll-up = 120 / 180 = 0.6667
        rollup, sum_ideal, sum_actual = compute_rollup_performance([(60.0, 60.0), (60.0, 120.0)])
        self.assertAlmostEqual(sum_ideal, 120.0, places=2)
        self.assertAlmostEqual(sum_actual, 180.0, places=2)
        self.assertAlmostEqual(rollup, 120.0 / 180.0, places=4)
        self.assertNotAlmostEqual(rollup, 0.75, places=2)

    def test_rollup_empty_or_zero_actual(self):
        self.assertEqual(compute_rollup_performance([]), (None, None, None))
        self.assertEqual(compute_rollup_performance([(60.0, 0.0)]), (None, None, None))

    def test_normalize_wait_attribution(self):
        che, kind, phase = normalize_wait_attribution("TT03", "tt_not_arrived", "before_pick")
        self.assertEqual((che, kind, phase), ("TT03", "tt_not_arrived", "before_pick"))

        # Unknown cause kind coerces to "unknown", never blames crane
        che2, kind2, phase2 = normalize_wait_attribution(None, "bogus_kind", "bad_phase")
        self.assertEqual((che2, kind2, phase2), (None, "unknown", None))

        # Blank CHE name becomes None
        che3, kind3, phase3 = normalize_wait_attribution("   ", "landing_blocked", "before_set_down")
        self.assertEqual((che3, kind3, phase3), (None, "landing_blocked", "before_set_down"))


class ObstacleClampingAndRoundingRegressionTests(SimpleTestCase):
    """Regression tests for TL m1 (obstacle clamping) and QA M19 (100 ms ceil rounding)."""

    def test_ceil_step_rounds_up_to_100ms(self):
        self.assertEqual(_ceil_step(0.0, 0.1), 0.0)
        self.assertEqual(_ceil_step(-0.5, 0.1), 0.0)
        self.assertEqual(_ceil_step(1.0, 0.1), 1.0)
        self.assertEqual(_ceil_step(1.01, 0.1), 1.1)
        self.assertEqual(_ceil_step(1.09, 0.1), 1.1)
        # Q1 exact segments confirm ceiling, not floor:
        # clear_up = (21.6 - 18.1) / 2.06 = 1.6990 -> 1.7 (floor would give 1.6)
        # traverse = 45.0 / (123/60) = 21.9512 -> 22.0 (floor would give 21.9)
        res = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="QC",
                move_type="discharge",
                pick_height_m=18.1,
                set_down_height_m=4.1,
                trolley_distance_m=45.0,
                obstacle_height_m=18.1,
                approach_distance_m=45.0,
                below_deck=False,
            )
        )
        segs = {s["name"]: s["seconds"] for s in res.segments}
        self.assertEqual(segs["clear_up"], 1.7)
        self.assertEqual(segs["traverse"], 22.0)

    def test_explicit_low_obstacle_height_clamped_qc_above_deck(self):
        res = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="QC",
                move_type="discharge",
                pick_height_m=18.1,
                set_down_height_m=4.1,
                trolley_distance_m=45.0,
                obstacle_height_m=0.0,
                approach_distance_m=45.0,
                below_deck=False,
            )
        )
        self.assertAlmostEqual(res.h_top_m, 21.6, places=1)
        segs = {s["name"]: s["seconds"] for s in res.segments}
        self.assertGreater(segs["clear_up"], 0.0)
        self.assertGreater(segs["lower"], 0.0)

    def test_explicit_low_obstacle_height_clamped_qc_below_deck_to_coaming(self):
        res = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="QC",
                move_type="discharge",
                pick_height_m=8.0,
                set_down_height_m=4.1,
                trolley_distance_m=45.0,
                obstacle_height_m=0.0,
                approach_distance_m=45.0,
                below_deck=True,
            )
        )
        # Coaming 16.0 + clearance 1.5 + arc 2.0 = 19.5 m
        self.assertAlmostEqual(res.h_top_m, 19.5, places=1)

    def test_explicit_low_obstacle_height_clamped_rtg(self):
        d = 4.0 + 3 * 2.8
        res = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="RTG",
                move_type="discharge",
                pick_height_m=4.1,
                set_down_height_m=3 * 2.59,
                trolley_distance_m=d,
                obstacle_height_m=0.0,
                approach_distance_m=d,
            )
        )
        # Clamps to set_down_height 7.77 + 1.0 + 1.5 = 10.27 -> 10.3 m
        self.assertAlmostEqual(res.h_top_m, 10.3, places=1)
        segs = {s["name"]: s["seconds"] for s in res.segments}
        self.assertGreater(segs["clear_up"], 0.0)
        self.assertGreater(segs["lower"], 0.0)
