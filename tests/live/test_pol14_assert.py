"""Unit tests for the POL-14 (b) live harness (no Docker, no Godot).

    python3 -m unittest discover -s tests/live -p 'test_*.py'

Fixtures under fixtures/ are SYNTHETIC (built for these tests), not measured.
"""
import copy
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import pol14_assert as pa  # noqa: E402

FIXTURES = HERE / "fixtures"
COLLECT = FIXTURES / "synthetic_collect_realistic_clean.json"
RUNNER_LOG = FIXTURES / "synthetic_runner_realistic_clean.log"
# A line exactly as HeadlessSimulator._log_checkpoint_stats prints it (copied
# from a local headless suite run), with a compose log prefix.
REAL_FORMAT_LINE = (
    "simulator-runner-1  | HEADLESS checkpoint stats: sim_ms=60000 writes=65 periodic=59 "
    "max_gap_ms=1000 wall_us=14982 last_chars=11529 chars_total=724552"
)


def clean_collect():
    return pa.extract_marked_json(COLLECT.read_text())


def stats_rows():
    return pa.parse_checkpoint_stats(RUNNER_LOG.read_text())


def failed_names(report):
    return [c.name for c in report.checks if not c.ok and not c.info_only]


def live(collect=None, stats=None, **kwargs):
    options = dict(profile="realistic", containers=10, time_scale=1.0, wall_s=712.0, stats_start_index=1)
    options.update(kwargs)
    return pa.evaluate_live(collect if collect is not None else clean_collect(),
                            stats if stats is not None else stats_rows(), **options)


class ParsingTests(unittest.TestCase):
    def test_marker_takes_last_line_and_ignores_noise(self):
        text = "noise\nPOL14_JSON {\"a\": 1}\n>>> shell echo\nPOL14_JSON {\"a\": 2}\n"
        self.assertEqual(pa.extract_marked_json(text), {"a": 2})

    def test_marker_missing_or_not_object(self):
        with self.assertRaises(ValueError):
            pa.extract_marked_json("nothing here")
        with self.assertRaises(ValueError):
            pa.extract_marked_json("POL14_JSON [1, 2]")

    def test_stats_line_format_from_the_simulator(self):
        rows = pa.parse_checkpoint_stats("junk\n" + REAL_FORMAT_LINE + "\n")
        self.assertEqual(rows, [{
            "sim_ms": 60000, "writes": 65, "periodic": 59, "max_gap_ms": 1000, "wall_us": 14982,
            "last_chars": 11529, "chars_total": 724552,
        }])

    def test_hs_prints_the_format_the_parser_reads(self):
        source = (HERE.parents[1] / "clients/godot-open-terminal/source/headless/HeadlessSimulator.gd").read_text()
        self.assertIn(
            '"HEADLESS checkpoint stats: sim_ms=%d writes=%d periodic=%d max_gap_ms=%d wall_us=%d '
            'last_chars=%d chars_total=%d"', source)
        self.assertIn("const SIM_TIME_CHECKPOINT_MS := %d" % pa.SIM_TIME_CHECKPOINT_MS, source)


class WindowTests(unittest.TestCase):
    def rows(self):
        return [
            {"sim_ms": 60000, "writes": 60, "periodic": 60, "max_gap_ms": 1000, "wall_us": 6000, "last_chars": 10, "chars_total": 600},
            {"sim_ms": 120000, "writes": 130, "periodic": 115, "max_gap_ms": 1000, "wall_us": 20000, "last_chars": 20, "chars_total": 2000},
            {"sim_ms": 180000, "writes": 200, "periodic": 170, "max_gap_ms": 1000, "wall_us": 34000, "last_chars": 30, "chars_total": 4000},
        ]

    def test_delta_from_the_line_before_the_run(self):
        window = pa.checkpoint_window(self.rows(), 1)
        self.assertEqual((window["sim_ms"], window["writes"], window["periodic_writes"], window["wall_us"]),
                         (120000, 140, 110, 28000))
        self.assertFalse(window["restarted"])
        self.assertEqual(window["lines"], 2)

    def test_from_zero_when_no_line_before_the_run(self):
        window = pa.checkpoint_window(self.rows(), 0)
        self.assertEqual((window["sim_ms"], window["writes"]), (180000, 200))

    def test_no_line_in_the_window(self):
        self.assertIsNone(pa.checkpoint_window(self.rows(), 3))
        self.assertIsNone(pa.checkpoint_window([], 0))

    def test_restart_inside_the_window_counts_the_new_process_only(self):
        rows = self.rows() + [
            {"sim_ms": 60000, "writes": 61, "periodic": 60, "max_gap_ms": 1000, "wall_us": 7000, "last_chars": 5, "chars_total": 300},
        ]
        window = pa.checkpoint_window(rows, 1)
        self.assertTrue(window["restarted"])
        self.assertEqual((window["sim_ms"], window["writes"]), (60000, 61))

    def test_cost_pct(self):
        self.assertAlmostEqual(pa.cost_pct(1_000_000, 660_000), 100 / 660)
        self.assertIsNone(pa.cost_pct(1, 0))


class LiveTests(unittest.TestCase):
    def test_clean_synthetic_run_passes(self):
        report = live()
        self.assertTrue(report.passed, failed_names(report))
        self.assertEqual(report.metrics["legs_per_equipment"]["TT01"], 5)
        self.assertAlmostEqual(report.metrics["sim_span_s"], 705.0)
        self.assertLess(report.metrics["checkpoint"]["cost_pct"], 5.0)

    def test_probe_error_fails(self):
        report = live(collect={"ok": False, "error": "no SiteProjection"})
        self.assertFalse(report.passed)
        self.assertEqual(failed_names(report), ["OES probe"])

    def test_bad_results_fail(self):
        for event, reason in (("failed", "che_busy"), ("handoff_timed_out", ""), ("completed", "che_busy"), ("handoff_skipped", "")):
            collect = clean_collect()
            collect["receipts"]["bad"] = [{"event": event, "reason": reason, "status": "applied", "sim_time_ms": 1}]
            self.assertIn("no failed / handoff_timed_out / che_busy / skip results", failed_names(live(collect)), event)

    def test_incomplete_or_failed_orders_fail(self):
        collect = clean_collect()
        collect["orders"][3]["status"] = "failed"
        collect["auto_dispatch"]["completed_orders"] = 9
        collect["auto_dispatch"]["failed_orders"] = 1
        names = failed_names(live(collect))
        self.assertIn("10 orders complete", names)
        self.assertIn("auto-dispatch counts", names)

    def test_one_truck_only_fails(self):
        collect = clean_collect()
        for order in collect["orders"]:
            order["operations"][1]["equipment"] = "TT01"
        self.assertIn("both trucks used", failed_names(live(collect)))

    def test_one_box_does_not_require_both_trucks(self):
        # S-1: POL14_CONTAINERS=1 uses a single TT; both-trucks is INFO, not FAIL.
        collect = clean_collect()
        collect["orders"] = [collect["orders"][1]]  # TT02 only
        collect["auto_dispatch"]["completed_orders"] = 1
        collect["oes_orders"] = 1
        collect["handoffs"] = {"transferred": 2}
        collect["receipts"]["total"] = 19
        collect["receipts"]["last_completed_sim_ms"] = collect["receipts"]["first_sim_ms"] + 80_000
        stats = [{
            "sim_ms": 120000, "writes": 130, "periodic": 110, "max_gap_ms": 1000,
            "wall_us": 20000, "last_chars": 20, "chars_total": 2000,
        }]
        report = live(collect, stats=stats, containers=1, stats_start_index=0, wall_s=90)
        self.assertTrue(report.passed, failed_names(report))
        check = next(c for c in report.checks if c.name == "both trucks used")
        self.assertTrue(check.info_only and check.ok)
        self.assertIn("TT02", check.detail)
        self.assertIn("N ≥ 2", check.detail)

    def test_missing_second_handoff_fails(self):
        # n-1: 2N-1 transferred, no exception (a missing H2). The exception
        # case is test_handoff_exception_fails; this one kills a `>= N` mutant.
        collect = clean_collect()
        collect["handoffs"] = {"transferred": 19}
        self.assertIn("H1 and H2 transferred for every box", failed_names(live(collect)))

    def test_skipped_or_unfinished_leg_fails(self):
        collect = clean_collect()
        collect["orders"][0]["operations"][1]["skipped_step"] = "W2"
        self.assertIn("every leg complete, none skipped", failed_names(live(collect)))
        collect = clean_collect()
        collect["orders"][0]["operations"][2]["status"] = "working"
        self.assertIn("every leg complete, none skipped", failed_names(live(collect)))

    def test_handoff_exception_fails(self):
        collect = clean_collect()
        collect["handoffs"] = {"transferred": 19, "exception": 1}
        self.assertIn("H1 and H2 transferred for every box", failed_names(live(collect)))

    def test_profile_or_scale_mismatch_fails(self):
        self.assertIn("session timing profile", failed_names(live(profile="fast")))
        self.assertIn("session time scale", failed_names(live(time_scale=10.0)))

    def test_realistic_over_the_bound_fails(self):
        collect = clean_collect()
        collect["receipts"]["last_completed_sim_ms"] = collect["receipts"]["first_sim_ms"] + 761_000
        self.assertIn("realistic duration within bound", failed_names(live(collect)))
        self.assertTrue(live(collect, per_box_allowance_s=12).passed)

    def test_fast_duration_is_recorded_not_bounded(self):
        collect = clean_collect()
        collect["session"]["timing_profile"] = "fast"
        collect["receipts"]["last_completed_sim_ms"] = collect["receipts"]["first_sim_ms"] + 5_000_000
        report = live(collect, profile="fast")
        self.assertTrue(report.passed, failed_names(report))
        check = next(c for c in report.checks if c.name == "fast duration recorded")
        self.assertTrue(check.info_only)

    def test_missing_stats_fails(self):
        self.assertIn("checkpoint stats present", failed_names(live(stats=[])))
        self.assertIn("checkpoint stats present", failed_names(live(stats_start_index=len(stats_rows()))))

    def test_gap_over_the_cadence_fails(self):
        rows = copy.deepcopy(stats_rows())
        rows[-1]["max_gap_ms"] = 2000
        self.assertIn("checkpoint cadence (1 s)", failed_names(live(stats=rows)))

    def test_uncoalesced_writes_fail(self):
        rows = copy.deepcopy(stats_rows())
        rows[-1]["writes"] = rows[0]["writes"] + 7200
        self.assertIn("checkpoint writes coalesced", failed_names(live(stats=rows)))

    def test_cost_over_five_percent_fails_at_x1_and_is_info_elsewhere(self):
        rows = copy.deepcopy(stats_rows())
        rows[-1]["wall_us"] = rows[0]["wall_us"] + 40_000_000  # 40 s over 720 s = 5.6 %
        name = "checkpoint cost < 5 % of sim time (x1)"
        self.assertIn(name, failed_names(live(stats=rows)))
        collect = clean_collect()
        collect["session"]["time_scale"] = 10.0
        report = live(collect, stats=rows, time_scale=10.0)
        check = next(c for c in report.checks if c.name == name)
        self.assertFalse(check.ok)
        self.assertTrue(check.info_only)
        self.assertTrue(report.passed, failed_names(report))


class BenchTests(unittest.TestCase):
    BENCH = {
        "all_done": True, "bad": 0, "boxes": 10, "chars_total": 126175289, "checkpoint_wall_us": 1009615,
        "fixed_step_ms": 100, "hs_max_gap_ms": 1000, "last_chars": 290004, "max_gap_ms": 1000, "min_gap_ms": 0,
        "paced_x1": False, "per_tt": {"2": 5, "4": 5}, "periodic_writes": 639, "profile": "realistic",
        "results": 190, "sim_checkpoint_ms": 1000, "sim_ms": 660000, "sleep_ms": 0, "steps": 6600,
        "wall_ms": 1552.2, "writes": 839,
    }

    def test_bench_passes_and_notes_unpaced(self):
        report = pa.evaluate_bench(dict(self.BENCH))
        self.assertTrue(report.passed, failed_names(report))
        self.assertTrue(report.notes)

    def test_pre_103_write_count_fails(self):
        # Before #103 the same run wrote 2122 checkpoints (QA delta of #103).
        report = pa.evaluate_bench(dict(self.BENCH, writes=2122, periodic_writes=0))
        self.assertIn("checkpoint writes coalesced", failed_names(report))

    def test_bench_fails_on_constant_or_incomplete_run(self):
        self.assertIn("SIM_TIME_CHECKPOINT_MS is 1000", failed_names(pa.evaluate_bench(dict(self.BENCH, sim_checkpoint_ms=500))))
        self.assertIn("bench run 10/10 clean", failed_names(pa.evaluate_bench(dict(self.BENCH, all_done=False))))


class CliTests(unittest.TestCase):
    def test_live_cli_writes_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc = pa.main(["live", "--collect", str(COLLECT), "--runner-log", str(RUNNER_LOG), "--profile", "realistic",
                          "--stats-start-index", "1", "--wall-s", "712", "--report-dir", tmp])
            self.assertEqual(rc, 0)
            data = json.loads((Path(tmp) / "report.json").read_text())
            self.assertEqual(data["verdict"], "PASS")
            self.assertIn("**Verdict: PASS**", (Path(tmp) / "report.md").read_text())

    def test_bench_cli_and_missing_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "bench.log"
            log.write_text("Godot noise\nPOL14_BENCH " + json.dumps(BenchTests.BENCH) + "\n")
            self.assertEqual(pa.main(["bench", "--bench-log", str(log)]), 0)
            log.write_text("no marker\n")
            self.assertEqual(pa.main(["bench", "--bench-log", str(log)]), 2)


class DryRunTests(unittest.TestCase):
    """Walks tests/live/pol14_live.sh with DRY_RUN=1 (no Docker is touched)."""

    SCRIPT = HERE / "pol14_live.sh"

    def run_script(self, env_extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("POL14_", "PROFILE", "CONTAINERS"))}
        env.update(env_extra)
        return subprocess.run(["bash", str(self.SCRIPT)], env=env, capture_output=True, text=True, timeout=120)

    def test_profile_is_required(self):
        result = self.run_script({"DRY_RUN": "1"})
        self.assertEqual(result.returncode, 2)
        self.assertIn("PROFILE=fast|realistic is required", result.stderr)

    def test_containers_range(self):
        result = self.run_script({"DRY_RUN": "1", "PROFILE": "fast", "CONTAINERS": "11"})
        self.assertEqual(result.returncode, 2)

    def test_dry_run_walks_every_step_and_asserts_the_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_script({
                "DRY_RUN": "1", "PROFILE": "realistic", "POL14_REPORT_DIR": tmp, "POL14_POLL_S": "1",
                "POL14_FAKE_COLLECT": str(COLLECT), "POL14_FAKE_RUNNER_LOG": str(RUNNER_LOG),
                "POL14_FAKE_STATS_START": "1",
                "COMPOSE": "docker compose -f compose.yaml -f compose.staging.yaml",
            })
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            log = (Path(tmp) / "harness.log").read_text()
            for expected in (
                "scenario-reset SCENARIO=import_v1 SEED=1 CONTAINERS=10 SIM=1 TIME_SCALE=1 SITE=test-terminal",
                "COMPOSE=docker compose -f compose.yaml -f compose.staging.yaml",
                "STEP=visit-in-operation",
                "minitos_release_all.py",
                "POL14_ACTION=enable",
                "POL14_ACTION=collect",
                "POL14_ACTION=disable",
                "progress: completed=10/10",
                "Verdict: PASS",
            ):
                self.assertIn(expected, log)
            self.assertTrue((Path(tmp) / "report.md").exists())

    def test_dry_run_without_fixture_skips_the_assert(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_script({"DRY_RUN": "1", "PROFILE": "fast", "POL14_REPORT_DIR": tmp})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("skipping the assert step", (Path(tmp) / "harness.log").read_text())

    def test_sigint_during_poll_runs_cleanup_once(self):
        # S-2: SIGINT in the 5 s poll must run cleanup once, restore auto-dispatch
        # and the profile, and exit 130. DRY_RUN, no Docker: HOLD_POLL keeps
        # status incomplete so the script is blocked in poll_sleep.
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if not k.startswith(("POL14_", "PROFILE", "CONTAINERS"))}
            env.update({
                "DRY_RUN": "1",
                "PROFILE": "fast",
                "POL14_REPORT_DIR": tmp,
                "POL14_POLL_S": "30",
                "POL14_TEST_HOLD_POLL": "1",
                "POL14_TEST_ORIGINAL_PROFILE": "realistic",
                "COMPOSE": "docker compose",
            })
            proc = subprocess.Popen(
                ["bash", str(self.SCRIPT)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            log_path = Path(tmp) / "harness.log"
            deadline = time.time() + 15
            in_poll = False
            while time.time() < deadline:
                if log_path.exists() and "progress:" in log_path.read_text():
                    in_poll = True
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            if not in_poll:
                proc.kill()
                out, err = proc.communicate()
                self.fail("script never reached the poll loop: rc=%s\n%s\n%s" % (
                    proc.returncode, err, log_path.read_text() if log_path.exists() else ""))
            time.sleep(0.2)
            proc.send_signal(signal.SIGINT)
            try:
                stdout, stderr = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                self.fail("script did not exit after SIGINT")
            self.assertEqual(proc.returncode, 130, "stdout=%r stderr=%r log=%r" % (
                stdout, stderr, log_path.read_text() if log_path.exists() else ""))
            log = log_path.read_text()
            self.assertEqual(log.count("cleanup: ran"), 1, log)
            self.assertIn("Auto-dispatch restored to off", log)
            self.assertIn("Restoring terminal-oes to the .env timing profile (realistic)", log)


if __name__ == "__main__":
    unittest.main()
