import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_baseline as s9


class S9BaselineTests(unittest.TestCase):
    def setUp(self):
        self.driver = s9.Driver.__new__(s9.Driver)
        self.driver.args = s9.parse_args([])

    def test_defaults_and_timeouts(self):
        a = self.driver.args
        self.assertEqual((a.profile, a.seed, a.time_scale), ("realistic", 1, 10))
        self.assertEqual(s9.SCENARIOS, (("import_100_v1", 100), ("import_v1", 10)))
        self.assertEqual(self.driver.timeout_for(100), 1006)
        self.assertEqual(self.driver.timeout_for(10), 376)

    def test_wait_reports_timeout_and_last_status(self):
        with self.assertRaisesRegex(s9.RunError, r"TIMEOUT: import_100_v1.*completed.*3"):
            self.driver.wait("import_100_v1", 0, lambda: (False, {"completed": 3}))

    def test_required_spreader_cranes_depend_on_scenario_and_moves(self):
        ten = {"cranes": {"QC01": {}, "RTG01": {}}}
        self.assertEqual(s9.required_spreader_cranes("import_v1", ten), ["QC01", "RTG01"])
        self.assertEqual(
            s9.required_spreader_cranes("import_100_v1", ten), ["QC01", "RTG01", "RTG02"]
        )
        extra = {"cranes": {"QC01": {}, "RTG01": {}, "RTG02": {}}}
        self.assertEqual(s9.required_spreader_cranes("import_v1", extra), ["QC01", "RTG01", "RTG02"])

    def test_wait_returns_when_done(self):
        self.assertEqual(self.driver.wait("x", 1, lambda: (True, 10)), 10)

    def test_summary_excludes_excluded_moves_from_cycle_times(self):
        kpis = [{
            "meta": {"timing_profile": "realistic"},
            "qc_moves": [
                {"crane": "QC01", "excluded": False, "t_actual_s": 40, "t_ideal_s": 30, "wait_s": 2},
                {"crane": "QC01", "excluded": False, "t_actual_s": 60, "t_ideal_s": 30, "wait_s": 3},
                {"crane": "QC01", "excluded": True, "t_actual_s": None, "t_ideal_s": None, "wait_s": None},
            ],
            "rtg_moves": [],
        }]
        qc = s9.summarize(kpis)["cranes"]["QC01"]
        self.assertEqual(qc["moves"], 3)
        self.assertEqual(qc["excluded"], 1)
        self.assertEqual(qc["actual_s"]["mean"], 50)
        self.assertEqual(qc["actual_s"]["sum"], 100)
        self.assertEqual(qc["wait_sum_s"], 5)


if __name__ == "__main__":
    unittest.main()
