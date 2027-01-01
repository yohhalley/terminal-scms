import contextlib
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
        self.assertEqual(s9.SCENARIOS, (("import_100_v1", 100), ("import_v1", 10)))
        self.assertEqual(self.driver.timeout_for(100), 1006)
        self.assertEqual(self.driver.timeout_for(10), 376)

    def test_timeout_cap_leaves_room_in_job(self):
        self.assertEqual(s9.parse_args(["--timeout", "2700"]).timeout, 2700)
        self.assertLessEqual(2 * s9.MAX_SCENARIO_TIMEOUT_S + 30 * 60, 120 * 60)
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


if __name__ == "__main__":
    unittest.main()
