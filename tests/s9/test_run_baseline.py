import contextlib
import os
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_baseline as s9


def fixture():
    kpis = [{
        "meta": {"timing_profile": "realistic", "reset_epoch": "epoch-1"},
        "qc_moves": [
            {"order_id": 1, "crane": "QC01", "excluded": False, "t_actual_s": 40, "t_ideal_s": 30, "wait_s": 2},
            {"order_id": 2, "crane": "QC01", "excluded": False, "t_actual_s": 60, "t_ideal_s": 30, "wait_s": 3},
            {"order_id": 3, "crane": "QC01", "excluded": True, "t_actual_s": None, "t_ideal_s": None, "wait_s": None},
        ],
        "rtg_moves": [
            {"order_id": 1, "crane": "RTG01", "excluded": False, "t_actual_s": 45.6, "t_ideal_s": 32.9,
             "wait_s": 12.6, "destination_position_code": "BLOCK01.5.1.01"},
            {"order_id": 2, "crane": "RTG01", "excluded": False, "t_actual_s": 50, "t_ideal_s": 36,
             "wait_s": 11, "destination_position_code": "BLOCK01.5.2.01"},
            {"order_id": 3, "crane": "RTG01", "excluded": True, "t_actual_s": None, "t_ideal_s": None,
             "wait_s": None, "destination_position_code": "BLOCK01.5.3.01"},
        ],
    }]
    orders = [
        {"order_id": 1, "container_number": "TSTU0000001"},
        {"order_id": 2, "container_number": "TSTU0000002"},
        {"order_id": 3, "container_number": "TSTU0000003"},
    ]
    return kpis, orders


class S9BaselineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.driver = s9.Driver.__new__(s9.Driver)
        self.driver.args = s9.parse_args([])
        self.driver.out = self.dir
        self.driver.sha = "a" * 40
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(s9, "log", lambda message: None).start()

    def test_defaults_and_timeouts(self):
        a = self.driver.args
        self.assertEqual((a.profile, a.seed, a.time_scale), ("realistic", 1, 10))
        self.assertEqual(s9.SCENARIOS, (("import_100_v1", 100), ("import_v1", 10), ("import_v1_hold", 10)))
        self.assertEqual(s9.SEED_SCENARIO, {"import_v1_hold": "import_v1"})
        self.assertEqual(self.driver.timeout_for(100), 1726)
        self.assertEqual(self.driver.timeout_for(10), 448)

    def test_timeout_cap_leaves_room_in_job(self):
        self.assertEqual(s9.parse_args(["--timeout", "1800"]).timeout, 1800)
        self.assertEqual(s9.parse_args(["--profile", "fast", "--timeout", "2700"]).timeout, 2700)
        for args in (["--timeout", "2701"], ["--timeout", "-1"], ["--time-scale", "1"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    s9.parse_args(args)

    def test_wait_reports_timeout_and_last_status(self):
        with self.assertRaisesRegex(s9.RunError, r"TIMEOUT: import_100_v1.*completed.*3"):
            self.driver.wait("import_100_v1", 0, lambda: (False, {"completed": 3}))

    def test_required_spreader_cranes_come_only_from_data(self):
        self.assertEqual(
            s9.required_spreader_cranes({"cranes": {"RTG09": {}, "QC02": {}}}), ["QC02", "RTG09"]
        )
        kpis, orders = fixture()
        self.assertEqual(s9.required_spreader_cranes(s9.summarize(kpis, orders)), ["QC01", "RTG01"])

    def test_wait_returns_when_done(self):
        self.assertEqual(self.driver.wait("x", 1, lambda: (True, 10)), 10)

    def test_summary_excludes_excluded_moves_from_cycle_times(self):
        kpis, orders = fixture()
        qc = s9.summarize(kpis, orders)["cranes"]["QC01"]
        self.assertEqual(qc["moves"], 3)
        self.assertEqual(qc["excluded"], 1)
        self.assertEqual(qc["actual_informational_s"]["mean"], 50)
        self.assertEqual(qc["actual_informational_s"]["sum"], 100)
        self.assertEqual(qc["wait_sum_informational_s"], 5)

    def test_per_crane_ideal_and_motion_statistics(self):
        kpis, orders = fixture()
        summary = s9.summarize(kpis, orders)
        rtg = summary["cranes"]["RTG01"]
        self.assertEqual(rtg["ideal_s"], {
            "count": 2, "min": 32.9, "median": 34.45, "mean": 34.45, "max": 36.0, "sum": 68.9,
        })
        self.assertEqual(rtg["motion_s"], {
            "count": 2, "min": 33.0, "median": 36.0, "mean": 36.0, "max": 39.0, "sum": 72.0,
        })
        self.assertEqual(summary["cranes"]["QC01"]["ideal_s"]["sum"], 60)
        self.assertIsNone(summary["cranes"]["QC01"]["motion_s"])
        self.assertEqual(summary["comparison"]["tolerance_s"], 0.2)
        self.assertEqual(summary["comparison"]["fields"], {"qc": ["ideal_s"], "rtg": ["ideal_s", "motion_s"]})
        self.assertEqual(
            summary["comparison"]["informational_fields"],
            ["actual_informational_s", "wait_informational_s"],
        )

    def test_per_move_values_and_stable_keys(self):
        kpis, orders = fixture()
        first = s9.summarize(kpis, orders)
        moves = {m["match_key"]: m for m in first["moves"]}
        self.assertEqual(set(moves), {
            "QC01|TSTU0000001|qc", "QC01|TSTU0000002|qc", "QC01|TSTU0000003|qc",
            "RTG01|TSTU0000001|rtg", "RTG01|TSTU0000002|rtg", "RTG01|TSTU0000003|rtg",
        })
        rtg = moves["RTG01|TSTU0000001|rtg"]
        self.assertEqual((rtg["ideal_s"], rtg["motion_s"]), (32.9, 33.0))
        self.assertEqual((rtg["actual_informational_s"], rtg["wait_informational_s"]), (45.6, 12.6))
        self.assertEqual(moves["QC01|TSTU0000001|qc"]["slot"], "BLOCK01.5.1.01")
        self.assertIsNone(moves["QC01|TSTU0000001|qc"]["motion_s"])

        # Different database ids and a different order must not change the keys.
        kpis2, orders2 = fixture()
        for row in kpis2[0]["qc_moves"] + kpis2[0]["rtg_moves"] + orders2:
            row["order_id"] += 100
        kpis2[0]["qc_moves"].reverse()
        kpis2[0]["rtg_moves"].reverse()
        second = s9.summarize(kpis2, orders2)
        self.assertEqual(
            [(m["match_key"], m["ideal_s"], m["motion_s"]) for m in first["moves"]],
            [(m["match_key"], m["ideal_s"], m["motion_s"]) for m in second["moves"]],
        )

    def test_missing_container_or_duplicate_key_fails(self):
        kpis, orders = fixture()
        with self.assertRaisesRegex(s9.RunError, "no container number"):
            s9.summarize(kpis, orders[:1])
        kpis[0]["qc_moves"].append(dict(kpis[0]["qc_moves"][0]))
        with self.assertRaisesRegex(s9.RunError, "duplicate move match key"):
            s9.summarize(kpis, orders)

    def test_markdown_contains_comparison_fields_and_labels(self):
        kpis, orders = fixture()
        summary = s9.summarize(kpis, orders)
        meta = {
            "scenario": "import_v1", "containers": 3, "measured_sha": "a" * 40,
            "profile": "realistic", "seed": 1, "time_scale": 10, "reset_epoch": "epoch-1",
        }
        path = self.dir / "summary.md"
        s9.write_summary_md(path, meta, summary)
        text = path.read_text(encoding="utf-8")
        self.assertIn("| RTG01 | 3 | 1 | 32.9 | 34.45 | 34.45 | 36 | 68.9 | 33 | 36 | 36 | 39 | 72 |", text)
        self.assertIn("| RTG01|TSTU0000001|rtg | 32.9 | 33 | 45.6 | 12.6 | no |", text)
        self.assertIn("Actual median s (informational)", text)
        self.assertIn("Wait s (informational)", text)
        self.assertIn("crane|container_number|kind", text)

    def analytics(self, qc, rtg):
        return {
            "visits": {"reset_epoch": "epoch-1", "visits": [{"carrier_visit_id": 1}]},
            "kpis": {"1": {"meta": {"reset_epoch": "epoch-1"}, "qc_moves": [{}] * qc, "rtg_moves": [{}] * rtg}},
            "timelines": {"1": {"entries": []}},
        }

    def test_export_waits_until_both_qc_and_rtg_are_complete(self):
        for qc, rtg in ((2, 1), (1, 2)):
            with self.subTest(qc=qc, rtg=rtg):
                partial = self.analytics(qc, rtg)
                complete = self.analytics(2, 2)
                self.driver.probe = mock.Mock(side_effect=[partial, complete])
                with mock.patch.object(s9.time, "sleep") as sleep:
                    result = self.driver.export_analytics(self.dir, "epoch-1", 2)
                self.assertIs(result, complete)
                self.assertEqual(self.driver.probe.call_count, 2)
                sleep.assert_called_once()
                saved = json.loads((self.dir / "kpis-visit-1.json").read_text(encoding="utf-8"))
                self.assertEqual(len(saved["rtg_moves"]), 2)
                self.assertEqual(len(saved["qc_moves"]), 2)

    def test_export_times_out_if_rtg_data_never_arrives(self):
        self.driver.probe = mock.Mock(return_value=self.analytics(2, 1))
        with mock.patch.object(s9.time, "monotonic", side_effect=[0, 121]):
            with self.assertRaisesRegex(s9.RunError, "TIMEOUT: Historian KPIs incomplete"):
                self.driver.export_analytics(self.dir, "epoch-1", 2)

    def run_stubbed_scenario(self, epoch_offset=False, scale=10.0):
        kpis, orders = fixture()
        kpis[0]["qc_moves"] = kpis[0]["qc_moves"][:2]
        kpis[0]["rtg_moves"] = kpis[0]["rtg_moves"][:2]
        state = {}

        def make(directory, *values):
            for value in values:
                if value.startswith("RESET_EPOCH="):
                    state["epoch"] = value.split("=", 1)[1]

        def oes(directory, action):
            return {
                "session": {
                    "actual_state": "running", "node_connected": True, "timing_profile": "realistic",
                    "time_scale": scale, "seed": 1,
                },
                "oes_released_orders": 2,
                "auto_dispatch": {"completed_orders": 2},
                "orders": orders,
            }

        def probe(directory, service, script, env=None, prefix="S9_JSON "):
            if service == "minitos":
                return {"ok": True, "released_count": 2}
            if env and env.get("S9_EXPORT") == "analytics":
                kpis[0]["meta"]["reset_epoch"] = "other-epoch" if epoch_offset else state["epoch"]
                return {"visits": {}, "kpis": {"1": kpis[0]}, "timelines": {"1": {}}}
            return {
                name: {
                    "equipment_id": idx,
                    "samples": [{"sim_time_ms": i} for i in range(10)],
                    "latest": {"working": True},
                }
                for idx, name in enumerate(("QC01", "RTG01"), 1)
            }

        self.driver.make = make
        self.driver.oes = oes
        self.driver.probe = probe
        self.driver.run_scenario("import_v1", 2)
        return json.loads((self.dir / "import_v1" / "metadata.json").read_text(encoding="utf-8"))

    def test_scenario_accepts_matching_kpis(self):
        meta = self.run_stubbed_scenario()
        self.assertEqual(meta["status"], "completed")
        self.assertEqual(meta["required_spreader_cranes"], ["QC01", "RTG01"])

    def test_scenario_rejects_kpi_epoch_mismatch(self):
        with self.assertRaisesRegex(s9.RunError, "KPI reset_epoch other-epoch"):
            self.run_stubbed_scenario(epoch_offset=True)
        meta = json.loads((self.dir / "import_v1" / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["status"], "failed")

    def test_kpi_profile_mismatch_fails(self):
        kpis, _ = fixture()
        s9.verify_kpis("import_v1", kpis, "epoch-1", "realistic")
        with self.assertRaisesRegex(s9.RunError, "KPI timing_profile"):
            s9.verify_kpis("import_v1", kpis, "epoch-1", "fast")

    def test_time_scale_comparison_uses_tolerance(self):
        self.driver.args = s9.parse_args(["--timeout", "1000"])
        args = self.driver.args
        args.time_scale = 0.1 + 0.2
        args.seed = 1
        session = {"timing_profile": "realistic", "time_scale": 0.3, "seed": 1}
        s9.verify_session("import_v1", session, args)
        for bad in (0.31, None, float("nan")):
            with self.subTest(bad=bad), self.assertRaises(s9.RunError):
                s9.verify_session("import_v1", dict(session, time_scale=bad), args)
        with self.assertRaisesRegex(s9.RunError, "session settings do not match"):
            self.driver.args = s9.parse_args([])
            self.run_stubbed_scenario(scale=5)

    def test_capture_saves_the_checked_active_payload_without_refetch(self):
        active = {
            "equipment_id": 1,
            "samples": [{"sim_time_ms": i} for i in range(10)],
            "latest": {"working": True, "phase": "hoist_up_clear"},
        }
        idle = {
            "equipment_id": 1,
            "samples": [{"sim_time_ms": 11}],
            "latest": {"working": False, "phase": "idle"},
        }
        self.driver.probe = mock.Mock(side_effect=[{"RTG01": active}, {"RTG01": idle}])
        seen = {}
        self.driver.capture(self.dir, seen)
        self.assertEqual(self.driver.probe.call_count, 1)
        saved = json.loads((self.dir / "spreader" / "RTG01-spreader.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, active)
        self.driver.capture(self.dir, seen, full=True)
        saved = json.loads((self.dir / "spreader" / "RTG01-spreader.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, active)
        final = json.loads((self.dir / "spreader" / "RTG01-spreader-final.json").read_text(encoding="utf-8"))
        self.assertEqual(final, idle)

    def test_probe_parses_prefixed_json(self):
        self.driver.compose = ["docker", "compose"]
        self.driver.command = mock.Mock(return_value='noise\nS9_JSON {"first": 1}\nS9_JSON {"last": 2}\n')
        self.assertEqual(self.driver.probe(self.dir, "terminal-oes", "export_oes.py"), {"last": 2})
        self.driver.command = mock.Mock(return_value="no result\n")
        with self.assertRaisesRegex(s9.RunError, "printed no"):
            self.driver.probe(self.dir, "terminal-oes", "export_oes.py")

    def test_realistic_100_box_timeout_covers_qc_cycle_bound(self):
        """#232 QA m-3: 100 deck boxes took about 10122 simulated seconds."""
        timeout = self.driver.timeout_for(100)
        observed_wall_s = 10122 / self.driver.args.time_scale
        self.assertGreater(timeout, observed_wall_s)
        self.assertGreater(timeout, 1006)

    def test_timeout_uses_qc_cycle_bound_plus_slack(self):
        realistic = s9.parse_args(["--profile", "realistic"])
        fast = s9.parse_args(["--profile", "fast"])
        self.assertEqual(s9.scenario_timeout(realistic, 100), 1726)
        self.assertEqual(s9.scenario_timeout(realistic, 10), 448)
        self.assertEqual(s9.scenario_timeout(fast, 100), 656)
        self.assertEqual(s9.scenario_timeout(fast, 10), 341)

    def test_fast_timeout_keeps_the_previous_allowance(self):
        """TL #234 m-1: fast must not drop below the previous 35 sim s per box."""
        for scale in (10, 2, 1):
            fast = s9.parse_args(["--profile", "fast", "--time-scale", str(scale), "--timeout", "1"])
            fast.timeout = 0
            for count in (10, 100):
                old = int((count * 35 + 60) / scale + 300)
                with self.subTest(scale=scale, count=count):
                    self.assertGreaterEqual(s9.scenario_timeout(fast, count), old)
        realistic = s9.parse_args(["--profile", "realistic"])
        # Realistic uses the QC-derived allowance, 132 + 10 sim s per box.
        self.assertEqual(s9.scenario_timeout(realistic, 100), int((100 * (132 + 10) + 60) / 10 + 300))
        self.assertEqual(s9.scenario_timeout(realistic, 10), int((10 * (132 + 10) + 60) / 10 + 300))

    def test_published_qc_cycle_max_raises_the_timeout(self):
        args = s9.parse_args([])
        base = s9.scenario_timeout(args, 100)
        raised = s9.scenario_timeout(args, 100, published_qc_cycle_max_s=200)
        self.assertGreater(raised, base)
        # max(published 200, profile 132) + 10 s slack, times 100, plus 60, / 10, + 300
        self.assertEqual(raised, 2406)
        lower = s9.scenario_timeout(args, 100, published_qc_cycle_max_s=40)
        self.assertEqual(lower, base)

    def test_unavailable_qc_cycle_bound_uses_profile_fallback(self):
        args = s9.parse_args([])
        self.assertEqual(
            s9.scenario_timeout(args, 100, published_qc_cycle_max_s=None),
            s9.scenario_timeout(args, 100),
        )
        self.assertEqual(s9.qc_cycle_max_s("realistic"), 132)
        self.assertEqual(s9.qc_cycle_max_s("fast"), 4)
        self.assertEqual(s9.qc_cycle_max_s("realistic", published=180), 180)

    def test_invalid_published_qc_cycle_max_falls_back(self):
        args = s9.parse_args([])
        base = s9.scenario_timeout(args, 100)
        for published in (0, -5, float("nan"), float("inf"), "nope"):
            with self.subTest(published=published):
                self.assertEqual(s9.qc_cycle_max_s("realistic", published), 132)
                self.assertEqual(
                    s9.scenario_timeout(args, 100, published_qc_cycle_max_s=published),
                    base,
                )

    def test_export_default_action_is_spreader_full(self):
        """#225 n-6: the default S9_EXPORT must be an accepted action."""
        import os
        import types
        source = (Path(s9.__file__).resolve().parent / "export_oes.py").read_text(encoding="utf-8")
        names = [
            "django", "django.contrib", "django.contrib.auth", "django.test", "django.urls",
            "execution", "execution.models", "execution.services", "execution.services.spreader_profile",
        ]
        saved = {name: sys.modules.get(name) for name in names}
        try:
            for name in names:
                sys.modules[name] = types.ModuleType(name)
            sys.modules["django.contrib.auth"].get_user_model = lambda: (lambda **kwargs: object())
            sys.modules["django.test"].RequestFactory = object
            sys.modules["django.urls"].resolve = lambda path: None
            class _Equipment:
                objects = types.SimpleNamespace(select_related=lambda *a, **k: types.SimpleNamespace(order_by=lambda *a, **k: []))
            sys.modules["execution.models"].EquipmentState = _Equipment
            sys.modules["execution.services.spreader_profile"].spreader_kind = lambda item: None
            env = os.environ.pop("S9_EXPORT", None)
            try:
                ns = {"__name__": "export_oes_under_test"}
                try:
                    exec(compile(source, "export_oes.py", "exec"), ns)
                except SystemExit as exc:
                    self.fail(f"default S9_EXPORT was rejected: {exc}")
            finally:
                if env is not None:
                    os.environ["S9_EXPORT"] = env
            self.assertEqual(ns["action"], "spreader-full")
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module



def hold_fixture():
    slots = {
        "slots": [
            {"container_visit_id": 1, "bay": 33, "row": 6, "tier": 18, "stow": "0330618", "deck_or_hold": "hold"},
            {"container_visit_id": 2, "bay": 33, "row": 6, "tier": 10, "stow": "0330610", "deck_or_hold": "hold"},
            {"container_visit_id": 3, "bay": 33, "row": 6, "tier": 2, "stow": "0330602", "deck_or_hold": "hold"},
            {"container_visit_id": 4, "bay": 33, "row": 6, "tier": 84, "stow": "0330684", "deck_or_hold": "deck"},
            {"container_visit_id": 5, "bay": 33, "row": 6, "tier": 82, "stow": "0330682", "deck_or_hold": "deck"},
            {"container_visit_id": 6, "bay": 33, "row": 4, "tier": 90, "stow": "0330490", "deck_or_hold": "deck"},
        ]
    }
    moves = []
    times = {1: 110.0, 2: 120.0, 3: 130.0, 4: 80.0, 5: 78.0, 6: 82.0}
    for cv, seconds in times.items():
        moves.append({
            "container_visit_id": cv,
            "order_id": cv,
            "excluded": False,
            "crane_controlled_s": seconds,
            "t_actual_s": seconds,
            "t_ideal_s": seconds,
            "p": 1.0,
            "ideal_source": "computed",
            "fallback_warning": False,
        })
    return [{"qc_moves": moves}], slots


def measured_hold_fixture():
    """Values measured by S9 run 53215770904."""
    kpis, slots = hold_fixture()
    for cv, seconds in {1: 80.4, 2: 92.6, 3: 104.8, 4: 96.3, 5: 99.3, 6: 120.0}.items():
        set_hold_time(kpis, cv, seconds)
    return kpis, slots


def set_hold_time(kpis, cv, seconds):
    for move in kpis[0]["qc_moves"]:
        if move["container_visit_id"] == cv:
            move["crane_controlled_s"] = seconds
            move["t_actual_s"] = seconds
            move["t_ideal_s"] = seconds


class HoldCoverageTests(unittest.TestCase):
    def test_mixed_hold_slots_pass_variation_deck_and_ideal_checks(self):
        kpis, slots = hold_fixture()
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertTrue(result["ok"], result["failures"])
        self.assertTrue(result["hold_times_vary"])
        self.assertEqual(len(result["hold_moves"]), 3)
        self.assertTrue(all(row["slower_than_deck"] for row in result["comparisons"]))
        self.assertAlmostEqual(result["hold_performance"], 1.0)

    def test_equal_hold_times_fail_the_variation_check(self):
        kpis, slots = hold_fixture()
        for move in kpis[0]["qc_moves"]:
            if move["container_visit_id"] in (1, 2, 3):
                move["crane_controlled_s"] = 120.0
                move["t_actual_s"] = 120.0
                move["t_ideal_s"] = 120.0
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertFalse(result["ok"])
        self.assertFalse(result["hold_times_vary"])
        self.assertTrue(any("do not vary" in item for item in result["failures"]))

    def test_fallback_ideal_fails_hold_ideal_check(self):
        kpis, slots = hold_fixture()
        for move in kpis[0]["qc_moves"]:
            if move["container_visit_id"] == 3:
                move["ideal_source"] = "fallback"
                move["fallback_warning"] = True
                move["t_ideal_s"] = 60
                move["p"] = 0.5
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertFalse(result["ok"])
        self.assertTrue(any("not computed" in item or "fallback" in item for item in result["failures"]))

    def test_hold_performance_away_from_one_fails(self):
        kpis, slots = hold_fixture()
        for move in kpis[0]["qc_moves"]:
            if move["container_visit_id"] == 2:
                move["p"] = 0.7
                move["t_actual_s"] = 160.0
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertFalse(result["ok"])
        self.assertTrue(any("performance" in item for item in result["failures"]))

    def test_rewrite_script_targets_mixed_hold_tiers_on_row_six(self):
        source = s9.hold_rewrite_script()
        self.assertIn("(33, 6, 90, 18)", source)
        self.assertIn("(33, 6, 88, 10)", source)
        self.assertIn("(33, 6, 86, 2)", source)
        compile(source, "hold_rewrite", "exec")


    def test_fallback_source_with_performance_one_fails(self):
        kpis, slots = hold_fixture()
        for move in kpis[0]["qc_moves"]:
            if move["container_visit_id"] == 3:
                move["ideal_source"] = "fallback"
                move["fallback_warning"] = True
                move["t_ideal_s"] = 60
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertFalse(result["ok"])
        self.assertTrue(any("not computed" in item for item in result["failures"]))

    def test_hold_move_performance_away_from_one_fails_even_if_totals_match(self):
        kpis, slots = hold_fixture()
        for move in kpis[0]["qc_moves"]:
            if move["container_visit_id"] == 2:
                move["p"] = 0.7
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertFalse(result["ok"])
        self.assertTrue(any("performance 0.7" in item for item in result["failures"]))

    def test_hold_total_performance_away_from_one_fails(self):
        kpis, slots = hold_fixture()
        for move in kpis[0]["qc_moves"]:
            if move["container_visit_id"] == 2:
                move["t_actual_s"] = 180.0
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertFalse(result["ok"])
        self.assertTrue(any("hold QC performance" in item for item in result["failures"]))



    def test_measured_values_pass_replacing_the_old_too_strict_check(self):
        kpis, slots = measured_hold_fixture()
        # The other-row deck container is slower (120 s), but only the same row counts.
        kpis[0]["qc_moves"].reverse()
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertTrue(result["ok"], result["failures"])
        self.assertEqual([m["time_s"] for m in sorted(result["hold_moves"], key=lambda m: -m["tier"])],
                         [80.4, 92.6, 104.8])
        comp = {row["hold_stow"]: row for row in result["comparisons"]}
        self.assertFalse(comp["0330618"]["slower_than_deck"])
        self.assertFalse(comp["0330610"]["slower_than_deck"])
        self.assertTrue(comp["0330602"]["slower_than_deck"])
        self.assertEqual([key for key, row in comp.items() if row["deepest"]], ["0330602"])
        self.assertEqual(len(result["depth_checks"]), 2)
        self.assertTrue(all(check["increases"] for check in result["depth_checks"]))

    def test_hold_time_must_increase_strictly_with_depth(self):
        cases = [
            ("tier 10 equals tier 18", {1: 80.4, 2: 80.4, 3: 104.8}, "0330618", "0330610"),
            ("tier 10 faster than tier 18", {1: 90.0, 2: 80.4, 3: 104.8}, "0330618", "0330610"),
            ("tier 02 equals tier 10", {1: 80.4, 2: 104.8, 3: 104.8}, "0330610", "0330602"),
            ("tier 02 faster than tier 10", {1: 80.4, 2: 110.0, 3: 104.8}, "0330610", "0330602"),
        ]
        for name, times, upper, lower in cases:
            with self.subTest(name):
                kpis, slots = measured_hold_fixture()
                for cv, seconds in times.items():
                    set_hold_time(kpis, cv, seconds)
                result = s9.evaluate_hold_coverage(kpis, slots)
                depth = [f for f in result["failures"] if "does not increase strictly with depth" in f]
                self.assertEqual(len(depth), 1, result["failures"])
                self.assertIn(upper, depth[0])
                self.assertIn(lower, depth[0])
                self.assertEqual(result["failures"], depth)

    def test_deepest_hold_must_be_slower_than_every_same_row_deck(self):
        for deck_tier_cv in (4, 5):
            with self.subTest(deck=deck_tier_cv):
                kpis, slots = measured_hold_fixture()
                set_hold_time(kpis, deck_tier_cv, 105.0)
                result = s9.evaluate_hold_coverage(kpis, slots)
                self.assertEqual(
                    result["failures"],
                    ["deepest hold 0330602 is not slower than deck at row 6"],
                )

    def test_deepest_hold_without_same_row_deck_fails(self):
        kpis, slots = measured_hold_fixture()
        for slot in slots["slots"]:
            if slot["container_visit_id"] in (4, 5):
                slot["row"] = 4
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertEqual(result["failures"], [
            "expected one eligible deck comparator 0330684 at bay 33 row 6, found 0",
            "expected one eligible deck comparator 0330682 at bay 33 row 6, found 0",
            "deepest hold 0330602 has no deck container at row 6",
        ])

    def test_every_hold_ideal_must_be_computed_not_fallback(self):
        cases = [
            {"ideal_source": "fallback", "t_ideal_s": 60, "fallback_warning": True},
            {"ideal_source": "fallback", "t_ideal_s": 60, "fallback_warning": False},
            {"ideal_source": "computed", "fallback_warning": True},
            {"ideal_source": None},
            {"ideal_source": "computed", "t_ideal_s": None},
        ]
        for cv in (1, 2, 3):
            for change in cases:
                with self.subTest(cv=cv, change=change):
                    kpis, slots = measured_hold_fixture()
                    for move in kpis[0]["qc_moves"]:
                        if move["container_visit_id"] == cv:
                            move.update(change)
                            if "t_ideal_s" not in change:
                                continue
                            if change["t_ideal_s"] is not None:
                                # Keep performance at 1.0 so only the ideal-source check can fail.
                                move["crane_controlled_s"] = change["t_ideal_s"]
                                move["t_actual_s"] = change["t_ideal_s"]
                    result = s9.evaluate_hold_coverage(kpis, slots)
                    stow = next(slot["stow"] for slot in slots["slots"] if slot["container_visit_id"] == cv)
                    self.assertIn(f"hold {stow} ideal is not computed", result["failures"])
                    self.assertFalse(result["ok"])

    def test_missing_hold_move_fails(self):
        kpis, slots = measured_hold_fixture()
        kpis[0]["qc_moves"] = [m for m in kpis[0]["qc_moves"] if m["container_visit_id"] != 3]
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertFalse(result["ok"])
        self.assertTrue(any("expected hold slots" in f for f in result["failures"]))


class HoldReviewFollowupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(s9, "log", lambda message: None).start()

    def run_driver(self, argv=(), s7=True):
        repo = self.dir / "repo"
        source = repo / "apps/terminal-oes/execution/services/oee_ideal_cycle.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(
            "def compute_qc_ideal_from_geometry(qc_geometry):\n    pass\n" if s7
            else "def compute_ideal_cycle(ctx):\n    pass\n",
            encoding="utf-8",
        )
        driver = s9.Driver.__new__(s9.Driver)
        driver.args = s9.parse_args(list(argv))
        driver.repo = repo
        driver.out = self.dir / "out"
        driver.out.mkdir(exist_ok=True)
        driver.sha = "a" * 40
        step = self.dir / "step-summary.md"
        ran = []

        def run_scenario(name, count):
            ran.append(name)
            directory = driver.out / name
            directory.mkdir(exist_ok=True)
            s9.save(directory / "metadata.json", {"scenario": name, "status": "completed"})
            (directory / "summary.md").write_text(f"## {name}\n", encoding="utf-8")

        driver.run_scenario = run_scenario
        driver.make = mock.Mock()
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(step)}), contextlib.redirect_stdout(output):
            code = driver.run()
        self.assertEqual(code, 0, output.getvalue())
        manifest = json.loads((driver.out / "metadata.json").read_text(encoding="utf-8"))
        summaries = [
            (driver.out / "summary.md").read_text(encoding="utf-8"),
            step.read_text(encoding="utf-8"),
            output.getvalue(),
        ]
        return ran, manifest, summaries

    def assert_hold_skipped(self, argv, s7, reason):
        ran, manifest, summaries = self.run_driver(argv, s7=s7)
        self.assertEqual(ran, ["import_100_v1", "import_v1"])
        self.assertEqual(manifest["status"], "completed")
        self.assertEqual(manifest.get("selected_scenarios"), ["import_100_v1", "import_v1"])
        skipped = manifest.get("skipped_scenarios") or []
        self.assertEqual([item["scenario"] for item in skipped], ["import_v1_hold"])
        self.assertIn(reason, skipped[0]["reason"])
        for text in summaries:
            self.assertIn("import_v1_hold", text)
            self.assertIn(reason, text)

    def test_m1_fast_profile_skips_hold_scenario_visibly(self):
        self.assert_hold_skipped(["--profile", "fast"], True, "fast profile")

    def test_m1_default_realistic_profile_runs_hold_scenario(self):
        ran, manifest, _ = self.run_driver(s7=True)
        self.assertEqual(ran, ["import_100_v1", "import_v1", "import_v1_hold"])
        self.assertFalse(manifest.get("skipped_scenarios"))
        kpis, slots = measured_hold_fixture()
        for move in kpis[0]["qc_moves"]:
            move["p"] = None
        result = s9.evaluate_hold_coverage(kpis, slots)
        self.assertFalse(result["ok"])

    def test_m2_ref_without_s7_skips_hold_scenario_visibly(self):
        self.assert_hold_skipped([], False, "#237")

    def test_m2_explicit_original_scenarios_are_reported(self):
        self.assert_hold_skipped(["--scenarios", "original"], True, "--scenarios original")

    def test_m2_current_source_supports_hold_checks(self):
        root = Path(__file__).resolve().parents[2]
        source = root / "apps/terminal-oes/execution/services/oee_ideal_cycle.py"
        self.assertIn("def compute_qc_ideal_from_geometry(", source.read_text(encoding="utf-8"))
        # A current ref whose KPI data falls back must still fail the ideal check.
        kpis, slots = measured_hold_fixture()
        for move in kpis[0]["qc_moves"][:3]:
            move.update(ideal_source="fallback", t_ideal_s=60, fallback_warning=True)
        self.assertFalse(s9.evaluate_hold_coverage(kpis, slots)["ok"])

    def test_m3_each_missing_deck_comparator_fails(self):
        for cv, code in ((4, "0330684"), (5, "0330682")):
            with self.subTest(excluded=code):
                kpis, slots = measured_hold_fixture()
                for move in kpis[0]["qc_moves"]:
                    if move["container_visit_id"] == cv:
                        move["excluded"] = True
                result = s9.evaluate_hold_coverage(kpis, slots)
                self.assertFalse(result["ok"])
                self.assertTrue(any(code in f and "deck comparator" in f for f in result["failures"]),
                                result["failures"])
            with self.subTest(wrong_bay=code):
                kpis, slots = measured_hold_fixture()
                for slot in slots["slots"]:
                    if slot["container_visit_id"] == cv:
                        slot["bay"] = 31
                result = s9.evaluate_hold_coverage(kpis, slots)
                self.assertFalse(result["ok"])
                self.assertTrue(any(code in f and "deck comparator" in f for f in result["failures"]),
                                result["failures"])
            with self.subTest(duplicate=code):
                kpis, slots = measured_hold_fixture()
                move = next(m for m in kpis[0]["qc_moves"] if m["container_visit_id"] == cv)
                kpis[0]["qc_moves"].append(dict(move, order_id=99))
                result = s9.evaluate_hold_coverage(kpis, slots)
                self.assertFalse(result["ok"])
                self.assertTrue(any(code in f and "found 2" in f for f in result["failures"]),
                                result["failures"])

    def test_m4_total_timeout_override_must_fit_job_budget(self):
        for argv in (
            ["--validate-only", "--timeout", "2700"],
            ["--validate-only", "--timeout", "1801"],
            ["--timeout", "2700"],
        ):
            with self.subTest(argv=argv):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    try:
                        s9.parse_args(argv)
                    except SystemExit as exc:
                        code = exc.code
                    else:
                        self.fail(f"{argv} was accepted although the total exceeds the job budget")
                self.assertEqual(code, 2)
                self.assertIn("completion timeouts total", err.getvalue())
                self.assertIn("5400", err.getvalue())

        self.assertEqual(s9.parse_args(["--validate-only", "--timeout", "1800"]).timeout, 1800)
        self.assertEqual(s9.parse_args(["--timeout", "2700", "--scenarios", "original"]).timeout, 2700)
        self.assertEqual(s9.parse_args([]).timeout, 0)

    def test_m4_timeout_budget_matches_workflow(self):
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/s9-baseline.yml").read_text(encoding="utf-8")
        self.assertIn("    timeout-minutes: 120", workflow)
        args = s9.parse_args(["--validate-only", "--timeout", "1800"])
        total = sum(s9.scenario_timeout(args, count) for _, count in s9.SCENARIOS)
        self.assertLessEqual(total + 1800, 120 * 60)

    def test_n2_invalid_actual_time_fails(self):
        for value in (float("nan"), float("inf"), 0, -1, None):
            with self.subTest(value=value):
                kpis, slots = measured_hold_fixture()
                kpis[0]["qc_moves"][1]["t_actual_s"] = value
                result = s9.evaluate_hold_coverage(kpis, slots)
                self.assertFalse(result["ok"])
                self.assertIsNone(result["hold_performance"])

    def test_n3_missing_crane_controlled_time_fails(self):
        for cv, code in ((1, "0330618"), (4, "0330684")):
            with self.subTest(code=code):
                kpis, slots = measured_hold_fixture()
                move = next(m for m in kpis[0]["qc_moves"] if m["container_visit_id"] == cv)
                del move["crane_controlled_s"]
                result = s9.evaluate_hold_coverage(kpis, slots)
                self.assertFalse(result["ok"])
                self.assertTrue(any(code in f and "crane_controlled_s" in f for f in result["failures"]))

    def test_n1_rewrite_rolls_back_collected_errors(self):
        import ast
        tree = ast.parse(s9.hold_rewrite_script())
        blocks = [n for n in ast.walk(tree) if isinstance(n, ast.With)]
        self.assertEqual(len(blocks), 1)
        self.assertEqual(ast.unparse(blocks[0].items[0].context_expr), "transaction.atomic()")
        body = ast.unparse(blocks[0])
        self.assertIn("pos.save(", body)
        self.assertIn("transaction.set_rollback(True)", body)


if __name__ == "__main__":
    unittest.main()
