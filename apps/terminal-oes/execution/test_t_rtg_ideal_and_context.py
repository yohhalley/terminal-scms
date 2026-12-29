"""D-152 / T-RTG unit tests: RTG ideal arc overlap, fractional bay steps,
lift-speed overrides, bay_naming/initial_bay, execution-context selection,
and QC ideal regression check.

Runs on both SQLite and PostgreSQL (no Historian DDL required).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from execution.services.oee_ideal_cycle import (
    FORMULA_VERSION,
    MoveGeometryContext,
    compute_ideal_cycle,
)


class TRtgIdealFormulaTests(SimpleTestCase):
    def _seg_map(self, res):
        return {seg["name"]: seg["seconds"] for seg in res.segments}

    def test_formula_version_bumped_for_d152(self):
        self.assertNotEqual(FORMULA_VERSION, "d139-v0.2-d140")
        self.assertIn("d152", FORMULA_VERSION)

    def test_rtg_ideal_uses_h_clear_for_clear_up_and_lower(self):
        # D-152 design §4 table: 3-tier block, discharge to row 1 tier 1 -> 32.9 s.
        ctx = MoveGeometryContext(
            crane_type="RTG",
            move_type="discharge",
            set_down_row=1,
            set_down_tier=1,
            max_block_tier=3,
            approach_distance_m=0.0,
            spreader_start_known=True,
        )
        res = compute_ideal_cycle(ctx)
        segs = self._seg_map(res)
        self.assertEqual(res.ideal_source, "computed")
        self.assertAlmostEqual(res.h_top_m, 10.3, places=1)
        self.assertEqual(segs["approach"], 5.7)
        self.assertEqual(segs["land"], 2.0)
        self.assertEqual(segs["lock"], 3.0)
        self.assertEqual(segs["clear_up"], 4.3)
        self.assertEqual(segs["traverse"], 3.2)
        self.assertEqual(segs["lower"], 5.7)
        self.assertEqual(segs["unlock"], 2.0)
        self.assertEqual(segs["hoist_clear"], 7.0)
        self.assertAlmostEqual(res.t_ideal_s, 32.9, places=1)
        self.assertNotIn("spreader_start_assumed", res.assumption_flags)

    def test_rtg_ideal_matches_design_table_across_rows_and_tiers(self):
        expected = {
            (1, 1): 32.9,
            (1, 3): 23.5,
            (4, 1): 39.5,
            (4, 3): 30.1,
        }
        for (row, tier), want in expected.items():
            with self.subTest(row=row, tier=tier):
                res = compute_ideal_cycle(
                    MoveGeometryContext(
                        crane_type="RTG",
                        move_type="discharge",
                        set_down_row=row,
                        set_down_tier=tier,
                        max_block_tier=3,
                        approach_distance_m=0.0,
                        spreader_start_known=True,
                    )
                )
                self.assertAlmostEqual(res.t_ideal_s, want, places=1)

    def test_rtg_traverse_uses_max_of_trolley_and_arc_hoist(self):
        # 1-row reshuffle: trolley = 2.8 / (76/60) = 2.21 s; arc = 1.5/1.1 + 1.5/1.1 = 2.73 s -> 2.8 s.
        res = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="RTG",
                move_type="reshuffle",
                pick_row=1,
                pick_tier=1,
                set_down_row=2,
                set_down_tier=1,
                max_block_tier=3,
                approach_distance_m=0.0,
                spreader_start_known=True,
            )
        )
        self.assertEqual(self._seg_map(res)["traverse"], 2.8)

    def test_fractional_bay_change_count_for_even_40ft_bays(self):
        # 0.5 step -> ceil_0.1(5.0 + 0.5 * 6.4 / (130/60)) = 6.5 s.
        res_half = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="RTG",
                move_type="discharge",
                set_down_row=1,
                set_down_tier=1,
                max_block_tier=3,
                bay_change_count=0.5,
            )
        )
        self.assertEqual(self._seg_map(res_half)["gantry"], 6.5)
        # Integer input still works identically.
        res_one = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="RTG",
                move_type="discharge",
                set_down_row=1,
                set_down_tier=1,
                max_block_tier=3,
                bay_change_count=1,
            )
        )
        self.assertEqual(self._seg_map(res_one)["gantry"], 8.0)
        # from_mapping preserves fractional bay_change_count instead of truncating.
        ctx = MoveGeometryContext.from_mapping(
            {
                "crane_type": "RTG",
                "move_type": "discharge",
                "set_down_row": 1,
                "set_down_tier": 1,
                "bay_change_count": 0.5,
            }
        )
        self.assertIsNotNone(ctx)
        self.assertAlmostEqual(ctx.bay_change_count, 0.5, places=4)

    def test_configured_lift_speeds_override_default_hoist(self):
        default_res = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="RTG",
                move_type="discharge",
                set_down_row=1,
                set_down_tier=1,
                max_block_tier=3,
            )
        )
        # Zero means "not configured" -> identical to default.
        zero_res = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="RTG",
                move_type="discharge",
                set_down_row=1,
                set_down_tier=1,
                max_block_tier=3,
                lift_empty_m_per_min=0.0,
                lift_laden_m_per_min=0.0,
            )
        )
        self.assertEqual(zero_res.t_ideal_s, default_res.t_ideal_s)
        # Faster empty (90 m/min = 1.5 m/s) and slower laden (45 m/min = 0.75 m/s).
        custom_res = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="RTG",
                move_type="discharge",
                set_down_row=1,
                set_down_tier=1,
                max_block_tier=3,
                lift_empty_m_per_min=90.0,
                lift_laden_m_per_min=45.0,
            )
        )
        segs = self._seg_map(custom_res)
        # approach_lower = ceil_0.1((10.27-4.1)/1.5) = 4.2
        self.assertEqual(segs["approach"], 4.2)
        # clear_up = ceil_0.1((8.77-4.1)/0.75) = 6.3
        self.assertEqual(segs["clear_up"], 6.3)
        # arc = 1.5/0.75 + 1.5/0.75 = 4.0 s > trolley 3.16 s -> traverse = 4.0
        self.assertEqual(segs["traverse"], 4.0)
        # lower = ceil_0.1((8.77-2.59)/0.75) = 8.3
        self.assertEqual(segs["lower"], 8.3)
        # hoist_clear = ceil_0.1((10.27-2.59)/1.5) = 5.2
        self.assertEqual(segs["hoist_clear"], 5.2)

    def test_qc_ideal_output_is_unchanged_regression(self):
        # Regression guard: D-152 T-RTG arc change must not alter QC ideal outputs.
        above = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="QC",
                move_type="discharge",
                pick_height_m=20.0,
                set_down_height_m=4.1,
                trolley_distance_m=45.0,
                obstacle_height_m=25.0,
                below_deck=False,
            )
        )
        self.assertEqual(above.ideal_source, "computed")
        self.assertAlmostEqual(above.h_top_m, 28.5, places=1)
        self.assertEqual(
            self._seg_map(above),
            {
                "approach": 28.0,
                "land": 2.0,
                "lock": 3.0,
                "clear_up": 4.2,
                "traverse": 22.0,
                "lower": 15.0,
                "unlock": 2.0,
                "hoist_clear": 10.8,
                "cell_guide": 0.0,
            },
        )
        self.assertAlmostEqual(above.t_ideal_s, 87.0, places=1)

        below = compute_ideal_cycle(
            MoveGeometryContext(
                crane_type="QC",
                move_type="discharge",
                pick_height_m=8.0,
                set_down_height_m=4.1,
                trolley_distance_m=45.0,
                obstacle_height_m=25.0,
                below_deck=True,
            )
        )
        self.assertAlmostEqual(below.t_ideal_s, 111.1, places=1)


class TRtgBayNamingAndContextSelectionTests(SimpleTestCase):
    def test_bay_steps_with_explicit_bay_naming_and_initial_bay(self):
        from execution.services.rtg_oee import bay_steps

        # Odd numbering: 5 -> 7 is 1.0 step; 5 -> 6 (40 ft even bay) is 0.5 step.
        self.assertAlmostEqual(bay_steps("5", "7", bay_naming="1,3,5...", initial_bay="1"), 1.0)
        self.assertAlmostEqual(bay_steps("5", "6", bay_naming="1,3,5...", initial_bay="1"), 0.5)
        self.assertAlmostEqual(bay_steps("5", "8", bay_naming="1,3,5...", initial_bay="1"), 1.5)
        # Sequential numbering: 5 -> 7 is 2.0 steps even though both labels are odd.
        self.assertAlmostEqual(bay_steps("5", "7", bay_naming="1,2,3...", initial_bay="1"), 2.0)
        # Letter numbering with initial_bay.
        self.assertAlmostEqual(bay_steps("A", "C", bay_naming="A,B,C...", initial_bay="A"), 2.0)
        # Missing bay_naming falls back to label inference.
        self.assertAlmostEqual(bay_steps("5", "7", bay_naming=None, initial_bay=None), 1.0)

    def test_select_execution_context_by_occurred_at_with_earliest_fallback(self):
        from execution.services.rtg_oee import select_execution_context

        t0 = datetime(2026, 12, 27, 10, 0, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(seconds=100)
        t2 = t0 + timedelta(seconds=300)
        c1 = {"occurred_at": t1, "event_id": "1", "data": {"configuration_revision": 1}}
        c2 = {"occurred_at": t2, "event_id": "2", "data": {"configuration_revision": 2}}
        contexts = [c1, c2]

        # Move before all context events in the epoch -> earliest in epoch (c1).
        self.assertEqual(select_execution_context(contexts, t0)["data"]["configuration_revision"], 1)
        # Move between c1 and c2 -> c1.
        self.assertEqual(
            select_execution_context(contexts, t1 + timedelta(seconds=50))["data"]["configuration_revision"],
            1,
        )
        # Move at or after c2 -> c2.
        self.assertEqual(select_execution_context(contexts, t2)["data"]["configuration_revision"], 2)
        self.assertIsNone(select_execution_context([], t1))
