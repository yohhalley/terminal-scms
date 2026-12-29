"""Self-tests for .github/scripts/check-skip-baseline.py (D-147)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
GUARD_PATH = SCRIPTS_DIR / "check-skip-baseline.py"
BASELINES_PATH = SCRIPTS_DIR / "skip-baselines.json"

spec = importlib.util.spec_from_file_location("check_skip_baseline", GUARD_PATH)
assert spec is not None and spec.loader is not None
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class ParsePythonUnittestTests(unittest.TestCase):
    def test_zero_skips_ignores_skipped_in_logs(self):
        output = (
            "test_step_skipped (minitos_core.test_skip_events.Tests) ... ok\n"
            "WARNING: step was skipped=99 in log message\n"
            "OK (skipped=99) <-- fake line inside test output\n"
            "----------------------------------------------------------------------\n"
            "Ran 1221 tests in 12.345s\n"
            "\n"
            "OK\n"
            "Destroying test database for alias 'default'...\n"
        )
        self.assertEqual(guard.parse_python_unittest(output), (1221, 0))

    def test_nonzero_skips_and_expected_failures(self):
        output = (
            "Ran 902 tests in 93.171s\n"
            "\n"
            "OK (skipped=18, expected failures=2)\n"
        )
        self.assertEqual(guard.parse_python_unittest(output), (902, 18))

    def test_missing_summary_raises(self):
        with self.assertRaises(ValueError):
            guard.parse_python_unittest("all good, nothing to see here\n")


class ParseNodeTestTests(unittest.TestCase):
    def test_tap_summary_ignores_skipped_in_logs(self):
        output = (
            "ok 1 - handles skipped step cleanly\n"
            "# tests 214\n"
            "# suites 0\n"
            "# pass 214\n"
            "# fail 0\n"
            "# cancelled 0\n"
            "# skipped 0\n"
            "# todo 0\n"
        )
        self.assertEqual(guard.parse_node_test(output), (214, 0))

    def test_spec_summary_with_skips(self):
        output = "ℹ tests 10\nℹ pass 8\nℹ skipped 2\n"
        self.assertEqual(guard.parse_node_test(output), (10, 2))

    def test_missing_summary_raises(self):
        with self.assertRaises(ValueError):
            guard.parse_node_test("ok 1 - test\n")


class ParseVitestTests(unittest.TestCase):
    def test_ansi_output_zero_skips(self):
        output = (
            "\x1b[2m Test Files \x1b[22m \x1b[1m\x1b[32m12 passed\x1b[39m\x1b[22m\x1b[90m (12)\x1b[39m\n"
            "\x1b[2m      Tests \x1b[22m \x1b[1m\x1b[32m147 passed\x1b[39m\x1b[22m\x1b[90m (147)\x1b[39m\n"
        )
        self.assertEqual(guard.parse_vitest(output), (147, 0))

    def test_with_skips(self):
        output = "      Tests  145 passed | 2 skipped (147)\n"
        self.assertEqual(guard.parse_vitest(output), (147, 2))

    def test_missing_summary_raises(self):
        with self.assertRaises(ValueError):
            guard.parse_vitest("Test Files 1 passed (1)\n")


class EndToEndGuardCliTests(unittest.TestCase):
    def _run(self, baselines: dict, suite: str, py_code: str) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as tmp:
            bpath = Path(tmp) / "baselines.json"
            bpath.write_text(json.dumps(baselines), encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(GUARD_PATH), "--suite", suite, "--baselines", str(bpath), "--", sys.executable, "-c", py_code],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_preserves_nonzero_exit_code(self):
        res = self._run(
            {"suites": {"s": {"runner": "python-unittest", "max_skipped": 0}}},
            "s",
            "import sys; print('boom'); sys.exit(7)",
        )
        self.assertEqual(res.returncode, 7)

    def test_fails_when_skipped_exceeds_baseline(self):
        res = self._run(
            {"suites": {"s": {"runner": "python-unittest", "max_skipped": 1}}},
            "s",
            "print('Ran 10 tests in 0.010s'); print(); print('OK (skipped=2)')",
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("exceeds baseline", res.stdout)

    def test_fails_when_summary_missing(self):
        res = self._run(
            {"suites": {"s": {"runner": "python-unittest", "max_skipped": 0}}},
            "s",
            "print('completed without summary')",
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("Could not find", res.stdout)

    def test_passes_and_notices_when_below_baseline(self):
        res = self._run(
            {"suites": {"s": {"runner": "python-unittest", "max_skipped": 2}}},
            "s",
            "print('Ran 10 tests in 0.010s'); print(); print('OK (skipped=1)')",
        )
        self.assertEqual(res.returncode, 0)
        self.assertIn("::notice::", res.stdout)

    def test_committed_baselines_file_is_valid(self):
        data = json.loads(BASELINES_PATH.read_text(encoding="utf-8"))
        self.assertIn("suites", data)
        self.assertGreater(len(data["suites"]), 0)
        for name in data["suites"]:
            cfg = guard.load_suite_config(BASELINES_PATH, name)
            self.assertIn(cfg["runner"], guard.PARSERS)


if __name__ == "__main__":
    unittest.main()
