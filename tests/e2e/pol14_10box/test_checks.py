"""POL-14 (e) unit tests: the check rules and a dry run of the driver on SYNTHETIC data.

No Docker, no database. Run with ``make pol14-e2e-selftest``. This folder has no
__init__.py on purpose, so ``unittest discover -s tests/e2e`` (the s1-slice job in
e2e.yml) does not collect these tests: the required PR gate is unchanged.
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import checks as C  # noqa: E402
import expected as E  # noqa: E402

BOXES = [f"QZXU{n:06d}{n % 10}" for n in range(100001, 100011)]  # synthetic numbers
# Seed index n stows at VESSEL_STOW_SLOTS[n]: row 06 tiers 82..90, then row 04 tiers 82..90.
STOWS = [f"03306{t}" for t in (82, 84, 86, 88, 90)] + [f"03304{t}" for t in (82, 84, 86, 88, 90)]


def slot_fill_metadata(slots=None):
    """BLOCK01 slot-fill metadata built from expected.EXPECTED_YARD_SLOTS (one entry per bay run)."""
    order = []
    for slot in (E.EXPECTED_YARD_SLOTS if slots is None else slots):
        bay, _, row = slot.partition(".")
        if not order or order[-1]["bay_label"] != bay:
            order.append({"bay_label": bay, "rows": []})
        order[-1]["rows"].append(int(row))
    return {"slot_fill": "compact", "slot_fill_order": order}


METADATA = slot_fill_metadata()


def _slot(label, reserved=True, occupied=False):
    bay, row = label.split(".")
    return {"grid": "BLOCK01", "bay": bay, "row": row, "tier": 1, "reserved": reserved, "occupied": occupied}


def seed_probe():
    return {"ok": True, "probe": "seed", "visit": {"name": "V001", "status": "Arrived"},
            "containers": [{"id": i + 1, "box": BOXES[i], "category": "I", "status": "Preadvised",
                            "current_che": None, "in_terminal": False, "stow": STOWS[i], "position": None}
                           for i in range(10)],
            "orders": [], "block": {"name": "BLOCK01", "metadata": METADATA, "positions": 120,
                                    "reserved": 0, "occupied": 0}}


def _cv_for_stow(stow):
    return STOWS.index(stow) + 1


def plan_probe():
    probe = seed_probe()
    probe["probe"] = "plan"
    probe["visit"]["status"] = "InOperation"
    probe["orders"] = [{"id": k + 1, "priority": 10 + k, "status": "planned",
                        "container_visit_id": _cv_for_stow(stow), "box": BOXES[_cv_for_stow(stow) - 1],
                        "from_stow": stow, "to": _slot(E.EXPECTED_YARD_SLOTS[k]),
                        "released_at": None, "completed_at": None}
                       for k, stow in enumerate(E.M2_DISCHARGE_ORDER)]
    probe["block"]["reserved"] = 10
    return probe


def post_probe():
    probe = plan_probe()
    probe["probe"] = "post"
    for k, order in enumerate(probe["orders"]):
        order["status"] = "complete"
        order["released_at"] = "2026-12-08T08:00:00+00:00"
        order["completed_at"] = f"2026-10-25T00:{2 + k:02d}:06+00:00"
        order["to"]["occupied"] = True
        cv = probe["containers"][order["container_visit_id"] - 1]
        cv.update(status="AtYard", in_terminal=True, position=_slot(E.EXPECTED_YARD_SLOTS[k], occupied=True))
        # crane lift (QC -> truck) before the yard drop; same order as the yard completion
        cv["discharged_at"] = f"2026-10-25T00:{2 + k:02d}:01+00:00"
    probe["block"]["occupied"] = 10
    return probe


def collect():
    return {"ok": True, "orders": [
        {"tos_order_id": k + 1, "order_id": k + 1, "status": "complete",
         "started_at": f"2026-12-08T08:{10 + k:02d}:00+00:00"} for k in range(10)]}


def live_report(verdict="PASS"):
    return {"verdict": verdict, "checks": [{"name": "1 orders complete", "ok": verdict == "PASS", "info_only": False}],
            "metrics": {"wall_s": 1.0}}


def failed_ids(rows):
    return sorted(c.id for c in rows if not c.ok)


class SeedAndPlanChecks(unittest.TestCase):
    def test_clean_seed_and_plan_pass(self):
        self.assertEqual(failed_ids(C.seed_checks(seed_probe()) + C.plan_checks(plan_probe())), [])

    def test_seed_with_orders_or_reserved_slots_fails(self):
        probe = seed_probe()
        probe["orders"] = plan_probe()["orders"][:1]
        probe["block"]["reserved"] = 1
        self.assertEqual(failed_ids(C.seed_checks(probe)), ["S4", "S5"])

    def test_seed_visit_not_arrived_or_box_in_terminal_fails(self):
        probe = seed_probe()
        probe["visit"]["status"] = "InOperation"
        probe["containers"][3]["in_terminal"] = True
        self.assertEqual(failed_ids(C.seed_checks(probe)), ["S1", "S2"])

    def test_seed_wrong_stowage_fails(self):
        probe = seed_probe()
        probe["containers"][0]["stow"] = "0330692"
        self.assertEqual(failed_ids(C.seed_checks(probe)), ["S3"])

    def test_seed_slot_fill_switched_off_or_reordered_fails(self):
        for meta in ({}, {"slot_fill": "compact", "slot_fill_order": list(reversed(METADATA["slot_fill_order"]))}):
            probe = seed_probe()
            probe["block"]["metadata"] = meta
            self.assertEqual(failed_ids(C.seed_checks(probe)), ["S6"], meta)

    def test_plan_in_another_discharge_order_fails(self):
        probe = plan_probe()
        probe["orders"][0]["from_stow"], probe["orders"][1]["from_stow"] = (
            probe["orders"][1]["from_stow"], probe["orders"][0]["from_stow"])
        self.assertEqual(failed_ids(C.plan_checks(probe)), ["P3"])

    def test_plan_in_another_slot_order_fails(self):
        probe = plan_probe()
        probe["orders"][3]["to"], probe["orders"][4]["to"] = probe["orders"][4]["to"], probe["orders"][3]["to"]
        self.assertEqual(failed_ids(C.plan_checks(probe)), ["P4"])

    def test_plan_on_tier_2_fails(self):
        probe = plan_probe()
        probe["orders"][9]["to"]["tier"] = 2
        self.assertEqual(failed_ids(C.plan_checks(probe)), ["P4"])

    def test_probe_error_is_a_failure(self):
        for fn in (C.seed_checks, C.plan_checks, C.result_checks):
            rows = fn({"ok": False, "error": "no visit 'V001'"})
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0].ok)

    def test_expand_slot_fill(self):
        self.assertEqual(tuple(C.expand_slot_fill(METADATA, 10)), E.EXPECTED_YARD_SLOTS)
        self.assertEqual(C.expand_slot_fill(None, 10), [])


class ResultChecks(unittest.TestCase):
    def test_clean_result_passes(self):
        rows = C.live_checks(0, live_report()) + C.same_start_checks(plan_probe(), post_probe()) \
            + C.result_checks(post_probe(), collect())
        self.assertEqual(failed_ids(rows), [])
        self.assertEqual(C.verdict(rows), "PASS")

    def test_discharge_order_broken_fails_a(self):
        probe = post_probe()
        # boxes 1 and 2 finish the other way round
        probe["orders"][0]["completed_at"], probe["orders"][1]["completed_at"] = (
            probe["orders"][1]["completed_at"], probe["orders"][0]["completed_at"])
        # each box still lands in its planned slot (B2 holds); the yard completion order
        # breaks (A1). B1 lists the yard slots in crane lift order, so it still holds.
        self.assertEqual(failed_ids(C.result_checks(probe, collect())), ["A1"])

    def test_oes_dispatch_order_mismatch_is_a_warning_not_a_failure(self):
        data = collect()
        data["orders"][0]["started_at"], data["orders"][1]["started_at"] = (
            data["orders"][1]["started_at"], data["orders"][0]["started_at"])
        rows = C.result_checks(post_probe(), data)
        a2 = [c for c in rows if c.id == "A2"][0]
        self.assertFalse(a2.ok)
        self.assertTrue(a2.warn_only)
        self.assertEqual(C.status(a2), "WARN")
        self.assertEqual([c.id for c in C.warnings(rows)], ["A2"])
        self.assertEqual(C.verdict(rows), "PASS")

    def test_slot_order_broken_fails_b(self):
        probe = post_probe()
        first = probe["containers"][probe["orders"][0]["container_visit_id"] - 1]
        fifth = probe["containers"][probe["orders"][4]["container_visit_id"] - 1]
        first["position"], fifth["position"] = fifth["position"], first["position"]
        self.assertEqual(failed_ids(C.result_checks(probe, collect())), ["B1", "B2"])

    def test_plan_and_landing_both_reordered_still_fails_b1(self):
        probe = post_probe()
        o0, o4 = probe["orders"][0], probe["orders"][4]
        o0["to"], o4["to"] = o4["to"], o0["to"]
        c0 = probe["containers"][o0["container_visit_id"] - 1]
        c4 = probe["containers"][o4["container_visit_id"] - 1]
        c0["position"], c4["position"] = c4["position"], c0["position"]
        self.assertEqual(failed_ids(C.result_checks(probe, collect())), ["B1"])

    def test_box_not_at_yard_fails_c(self):
        probe = post_probe()
        probe["containers"][2]["status"] = "OnEquipment"
        self.assertEqual(failed_ids(C.result_checks(probe, collect())), ["C1"])

    def test_box_still_on_che_or_not_in_block_fails_c2(self):
        probe = post_probe()
        probe["containers"][2]["current_che"] = 3
        self.assertEqual(failed_ids(C.result_checks(probe, collect())), ["C2"])

    def test_order_not_complete_fails(self):
        probe = post_probe()
        probe["orders"][9]["status"] = "in_progress"
        probe["orders"][9]["completed_at"] = None
        self.assertEqual(failed_ids(C.result_checks(probe, collect())), ["A1", "C3"])

    def test_harness_fail_or_nonzero_exit_fails_l1(self):
        self.assertFalse(C.live_checks(0, live_report("FAIL"))[0].ok)
        self.assertFalse(C.live_checks(1, live_report())[0].ok)
        self.assertFalse(C.live_checks(0, None)[0].ok)

    def test_different_start_fails_l2(self):
        post = post_probe()
        post["orders"][0]["box"] = "QZXU9999990"
        self.assertFalse(C.same_start_checks(plan_probe(), post)[0].ok)
        self.assertFalse(C.same_start_checks({"orders": []}, {"orders": []})[0].ok)


class DriverDryRun(unittest.TestCase):
    """pol14_10box_e2e.py --fake-dir: the whole flow and the report, no stack."""

    def run_driver(self, mutate=None, rc=0):
        tmp = Path(tempfile.mkdtemp(prefix="pol14e-test-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        fake, out = tmp / "fake", tmp / "out"
        (fake / "live").mkdir(parents=True)
        data = {"seed": seed_probe(), "plan": plan_probe(), "post": post_probe(),
                "report": live_report(), "collect": collect()}
        if mutate:
            mutate(data)
        for name in ("seed", "plan", "post"):
            (fake / f"{name}.json").write_text(json.dumps(data[name]))
        (fake / "live" / "report.json").write_text(json.dumps(data["report"]))
        if not data.get("drop_collect"):
            (fake / "live" / "collect.json").write_text("POL14_JSON " + json.dumps(data["collect"]))
        (fake / "live" / "rc").write_text(str(rc))
        proc = subprocess.run([sys.executable, str(HERE / "pol14_10box_e2e.py"), "--profile", "fast",
                               "--fake-dir", str(fake), "--report-dir", str(out)],
                              capture_output=True, text=True)
        report = json.loads((out / "report.json").read_text())
        return proc.returncode, report, (out / "report.md").read_text()

    def test_pass(self):
        code, report, md = self.run_driver()
        self.assertEqual((code, report["verdict"]), (0, "PASS"), md)
        self.assertEqual(len(report["checks"]), 20)  # S1-S6, P1-P4, L1-L2, A1-A3, B1-B2, C1-C3
        self.assertIn("**Verdict: PASS**", md)

    def test_dispatch_order_mismatch_only_passes_with_a_warning(self):
        def dispatch(d):
            o = d["collect"]["orders"]
            o[0]["started_at"], o[1]["started_at"] = o[1]["started_at"], o[0]["started_at"]

        code, report, md = self.run_driver(dispatch)
        self.assertEqual((code, report["verdict"]), (0, "PASS"), md)
        self.assertEqual([w["id"] for w in report["warnings"]], ["A2"])
        self.assertEqual([c["id"] for c in report["checks"] if not c["ok"]], ["A2"])
        self.assertIn("Warnings (do not change the verdict):", md)
        self.assertIn("| R | A2 ", md)
        self.assertIn("| WARN |", md)

    def test_completion_order_mismatch_fails(self):
        def completion(d):
            o = d["post"]["orders"]
            o[0]["completed_at"], o[1]["completed_at"] = o[1]["completed_at"], o[0]["completed_at"]

        code, report, md = self.run_driver(completion)
        self.assertEqual((code, report["verdict"]), (1, "FAIL"), md)
        self.assertIn("A1", [c["id"] for c in report["checks"] if not c["ok"] and not c["warn_only"]])
        self.assertEqual(report["warnings"], [])

    def test_each_assertion_fails_the_run(self):
        def discharge(d):
            o = d["post"]["orders"]
            o[0]["completed_at"], o[1]["completed_at"] = o[1]["completed_at"], o[0]["completed_at"]

        def slots(d):
            cvs = d["post"]["containers"]
            cvs[0]["position"], cvs[1]["position"] = cvs[1]["position"], cvs[0]["position"]

        def at_yard(d):
            d["post"]["containers"][5]["status"] = "OnEquipment"

        for mutate, expect in ((discharge, "A1"), (slots, "B1"), (at_yard, "C1")):
            code, report, md = self.run_driver(mutate)
            failed = [c["id"] for c in report["checks"] if not c["ok"]]
            self.assertEqual((code, report["verdict"]), (1, "FAIL"), md)
            self.assertIn(expect, failed)

    def test_harness_exit_code_fails_the_run(self):
        code, report, _md = self.run_driver(rc=1)
        self.assertEqual(code, 1)
        self.assertEqual([c["id"] for c in report["checks"] if not c["ok"]], ["L1"])

    def test_missing_probe_fails(self):
        code, report, _md = self.run_driver(lambda d: d.update(post={"ok": False, "error": "no visit"}))
        self.assertEqual(code, 1)
        self.assertIn("R0", [c["id"] for c in report["checks"] if not c["ok"]])

    def test_profile_is_required(self):
        proc = subprocess.run([sys.executable, str(HERE / "pol14_10box_e2e.py")], capture_output=True, text=True,
                              env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(proc.returncode, 2)
        self.assertIn("PROFILE=fast|realistic is required", proc.stderr)


class ExpectedValuesPinned(unittest.TestCase):
    """#150 m-1: expected.py is the yard fill order of D-121, written out here as literals.

    Every synthetic probe in this file is built from E.EXPECTED_YARD_SLOTS, so without
    this pin a reverted (7 -> 5 -> 9) or otherwise wrong expected.py would still pass.
    If D-121 changes, change the literal here in the same PR."""

    D121_YARD_SLOTS = (
        "5.1", "5.2", "5.3", "5.4",
        "7.1", "7.2", "7.3", "7.4",
        "9.1", "9.2",
    )

    def test_expected_yard_slots_are_the_d121_order(self):
        self.assertEqual(tuple(E.EXPECTED_YARD_SLOTS), self.D121_YARD_SLOTS)

    def test_expected_tier_is_ground_tier(self):
        self.assertEqual(E.EXPECTED_TIER, 1)

    def test_check_names_show_the_d121_order(self):
        rows = C.plan_checks(plan_probe()) + C.result_checks(post_probe(), collect())
        names = {c.id: c.name for c in rows}
        text = ", ".join(self.D121_YARD_SLOTS)
        self.assertIn(text, names["P4"])
        self.assertIn(text, names["B1"])


class ExpectedDataDrivesNames(unittest.TestCase):
    """S-1: check names and the unit-test metadata come from expected.py."""

    def names(self):
        rows = C.seed_checks(seed_probe()) + C.plan_checks(plan_probe()) + C.result_checks(post_probe(), collect())
        return {c.id: c.name for c in rows}

    def test_names_use_the_expected_values(self):
        names = self.names()
        self.assertIn(E.vessel_slots_text(), names["S3"])
        self.assertIn(E.yard_slots_text(), names["P4"])
        self.assertIn(E.yard_slots_text(), names["B1"])

    def test_changing_expected_py_changes_the_check_names(self):
        before = self.names()
        old_yard, old_m2 = E.EXPECTED_YARD_SLOTS, E.M2_DISCHARGE_ORDER
        try:
            E.EXPECTED_YARD_SLOTS = ("9.1", "9.2", "5.1", "5.2")
            E.M2_DISCHARGE_ORDER = ("0330482", "0330682")
            after = self.names()
        finally:
            E.EXPECTED_YARD_SLOTS, E.M2_DISCHARGE_ORDER = old_yard, old_m2
        self.assertIn("9.1, 9.2, 5.1, 5.2", after["P4"])
        self.assertIn("9.1, 9.2, 5.1, 5.2", after["B1"])
        self.assertNotEqual(before["P4"], after["P4"])
        self.assertNotEqual(before["B1"], after["B1"])
        self.assertNotEqual(before["S3"], after["S3"])
        self.assertEqual(self.names(), before)  # restored

    def test_metadata_is_built_from_expected_slots(self):
        self.assertEqual(tuple(C.expand_slot_fill(slot_fill_metadata(), 10)), E.EXPECTED_YARD_SLOTS)


class A2NotEvaluated(unittest.TestCase):
    """n-1: a missing or unreadable OES collect file is a warning, not a silent drop."""

    def test_missing_collect_is_a_warning(self):
        rows = C.result_checks(post_probe(), None)
        a2 = [c for c in rows if c.id == "A2"]
        self.assertEqual(len(a2), 1)
        self.assertFalse(a2[0].ok)
        self.assertTrue(a2[0].warn_only)
        self.assertIn("A2 not evaluated", a2[0].detail)
        self.assertEqual(C.verdict(rows), "PASS")

    def test_driver_reports_missing_collect(self):
        code, report, md = DriverDryRun.run_driver(self, lambda d: d.update(drop_collect=True))
        self.assertEqual((code, report["verdict"]), (0, "PASS"), md)
        self.assertEqual([w["id"] for w in report["warnings"]], ["A2"])
        self.assertIn("A2 not evaluated", md)


class UnexpectedError(unittest.TestCase):
    """n-2: an unexpected exception writes an ERROR report and exits 2."""

    def test_probe_without_keys_gives_error_report_exit_2(self):
        code, report, md = DriverDryRun.run_driver(self, lambda d: d.update(seed={"ok": True}))
        self.assertEqual(code, 2, md)
        self.assertEqual(report["verdict"], "ERROR")
        self.assertIn("unexpected error", report["setup_error"])
        self.assertIn("**Verdict: ERROR**", md)



def _swap_cv_discharge(probe, k, m):
    """Swap the crane lift times of the container visits of orders k and m."""
    a = probe["containers"][probe["orders"][k]["container_visit_id"] - 1]
    b = probe["containers"][probe["orders"][m]["container_visit_id"] - 1]
    a["discharged_at"], b["discharged_at"] = b["discharged_at"], a["discharged_at"]


def _row(rows, cid):
    found = [c for c in rows if c.id == cid]
    assert len(found) == 1, (cid, [c.id for c in rows])
    return found[0]


class DischargeByCraneLift(unittest.TestCase):
    """SME post-merge review of #142, #4: the hard (a) check A3 uses the crane lift
    time (ContainerVisit.discharged_at); A1 (Order.completed_at, yard drop) is the
    yard completion order."""

    def test_a3_reads_the_crane_lift_and_a1_the_yard_drop(self):
        rows = C.result_checks(post_probe(), collect())
        self.assertTrue(_row(rows, "A3").ok)
        self.assertIn("discharged_at", _row(rows, "A3").name)
        self.assertIn("crane lift", _row(rows, "A3").name)
        self.assertIn("yard completion order", _row(rows, "A1").name)
        self.assertIn("completed_at", _row(rows, "A1").name)
        self.assertNotIn("discharge order in the MiniTOS DB (orders by completed_at)", _row(rows, "A1").name)
        self.assertFalse(_row(rows, "A3").warn_only)
        self.assertFalse(_row(rows, "A1").warn_only)
        # #149 n-4: B1 is a hard check too
        self.assertFalse(_row(rows, "B1").warn_only)

    def test_a1_failure_says_why_it_is_hard_and_when_to_relax_it(self):
        probe = post_probe()
        o = probe["orders"]
        o[0]["completed_at"], o[1]["completed_at"] = o[1]["completed_at"], o[0]["completed_at"]
        a1 = _row(C.result_checks(probe, collect()), "A1")
        self.assertFalse(a1.ok)
        for text in ("hard only because the 10-box seed makes the yard completion order deterministic",
                     "drop to warn-only if the seed or the dispatch timing changes",
                     "A3 (crane lift order) is the real ops invariant"):
            self.assertIn(text, a1.detail)
        # a passing A1 keeps the plain detail
        ok = _row(C.result_checks(post_probe(), collect()), "A1")
        self.assertTrue(ok.ok)
        self.assertNotIn("hard only", ok.detail)

    def test_a1_failure_note_reaches_the_report(self):
        def drop(d):
            o = d["post"]["orders"]
            o[0]["completed_at"], o[1]["completed_at"] = o[1]["completed_at"], o[0]["completed_at"]

        code, report, md = DriverDryRun.run_driver(self, drop)
        self.assertEqual((code, report["verdict"]), (1, "FAIL"), md)
        self.assertIn("hard only because the 10-box seed", md)

    def test_crane_lift_order_wrong_fails_a3_and_b1(self):
        probe = post_probe()
        _swap_cv_discharge(probe, 0, 1)
        rows = C.result_checks(probe, collect())
        # B1 lists the yard slots in crane lift order too
        self.assertEqual(failed_ids(rows), ["A3", "B1"])
        self.assertEqual(C.verdict(rows), "FAIL")

    def test_yard_drop_order_wrong_but_crane_lift_right_fails_a1_not_a3(self):
        probe = post_probe()
        o = probe["orders"]
        o[0]["completed_at"], o[1]["completed_at"] = o[1]["completed_at"], o[0]["completed_at"]
        rows = C.result_checks(probe, collect())
        self.assertTrue(_row(rows, "A3").ok)
        self.assertFalse(_row(rows, "A1").ok)

    def test_missing_discharged_at_fails_a3(self):
        probe = post_probe()
        probe["containers"][probe["orders"][4]["container_visit_id"] - 1]["discharged_at"] = None
        self.assertEqual(failed_ids(C.result_checks(probe, collect())), ["A3", "B1"])
        for cv in probe["containers"]:  # an older probe output without the field
            cv.pop("discharged_at", None)
        self.assertIn("A3", failed_ids(C.result_checks(probe, collect())))

    def test_driver_fails_when_crane_lift_order_is_wrong(self):
        def lift(d):
            _swap_cv_discharge(d["post"], 2, 3)

        code, report, md = DriverDryRun.run_driver(self, lift)
        self.assertEqual((code, report["verdict"]), (1, "FAIL"), md)
        self.assertEqual([c["id"] for c in report["checks"] if not c["ok"]], ["A3", "B1"])
        self.assertIn("| R | A3 ", md)


class ProbeEmitsDischargedAt(unittest.TestCase):
    """The read-only probe (run inside minitos) must report each container visit's
    Discharged milestone, or A3 can never hold on a live run."""

    def test_probe_source_reports_container_visit_discharged_at(self):
        import ast
        tree = ast.parse((HERE / "minitos_probe.py").read_text())
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value == "discharged_at":
                        found.append(ast.unparse(value))
        self.assertEqual(found, ["_iso(cv.discharged_at)"])


class B1InCraneLiftOrder(unittest.TestCase):
    """B1 lists the yard slots in crane lift order (ContainerVisit.discharged_at), not in
    yard completion order (Order.completed_at). SME post-merge #142 #7, #144 #9."""

    def test_b1_name_says_crane_lift_order(self):
        b1 = _row(C.result_checks(post_probe(), collect()), "B1")
        self.assertIn("crane lift order (ContainerVisit.discharged_at)", b1.name)
        self.assertIn("landed in crane lift order", b1.detail)
        self.assertNotIn("completion order", b1.detail)

    def test_yard_drops_out_of_order_keep_b1(self):
        probe = post_probe()
        o = probe["orders"]
        o[0]["completed_at"], o[1]["completed_at"] = o[1]["completed_at"], o[0]["completed_at"]
        rows = C.result_checks(probe, collect())
        self.assertTrue(_row(rows, "B1").ok)
        self.assertEqual(failed_ids(rows), ["A1"])

    def test_crane_lifts_out_of_order_fail_b1(self):
        probe = post_probe()
        _swap_cv_discharge(probe, 3, 4)
        self.assertIn("B1", failed_ids(C.result_checks(probe, collect())))

    def test_slots_swapped_in_crane_lift_order_fail_b1(self):
        probe = post_probe()
        a = probe["containers"][probe["orders"][2]["container_visit_id"] - 1]
        b = probe["containers"][probe["orders"][5]["container_visit_id"] - 1]
        a["position"], b["position"] = b["position"], a["position"]
        self.assertEqual(failed_ids(C.result_checks(probe, collect())), ["B1", "B2"])

    def test_box_without_discharged_at_fails_b1(self):
        probe = post_probe()
        probe["containers"][probe["orders"][9]["container_visit_id"] - 1]["discharged_at"] = None
        self.assertIn("B1", failed_ids(C.result_checks(probe, collect())))

    def test_box_on_another_tier_fails_b1(self):
        probe = post_probe()
        probe["containers"][probe["orders"][9]["container_visit_id"] - 1]["position"]["tier"] = 2
        probe["orders"][9]["to"]["tier"] = 2  # planned there too, so B2 holds
        self.assertEqual(failed_ids(C.result_checks(probe, collect())), ["B1"])

    def test_driver_passes_b1_when_only_yard_drops_are_out_of_order(self):
        def drop(d):
            o = d["post"]["orders"]
            o[0]["completed_at"], o[1]["completed_at"] = o[1]["completed_at"], o[0]["completed_at"]

        code, report, md = DriverDryRun.run_driver(self, drop)
        failed = [c["id"] for c in report["checks"] if not c["ok"] and not c["warn_only"]]
        self.assertEqual(failed, ["A1"], md)


class VesselSlotsTextLengths(unittest.TestCase):
    """n-6: vessel_slots_text() does not assume 7-character slot names."""

    def test_seeded_seven_digit_slots_unchanged(self):
        self.assertEqual(E.vessel_slots_text(), "bay 033, rows 06/04, tiers 82-90")

    def test_six_digit_slots_read_from_the_right(self):
        # BBRRTT: bay 33, row 06/04, tier 90/82 (a fixed 3-2-2 split would say bay 330)
        self.assertEqual(E.vessel_slots_text(["330690", "330490", "330682", "330482"]),
                         "bay 33, rows 06/04, tiers 82-90")
        self.assertEqual(E.split_vessel_slot("330690"), ("33", "06", "90"))

    def test_empty_order_does_not_raise(self):
        self.assertEqual(E.vessel_slots_text([]), "no vessel slots")

    def test_non_slot_values_are_listed_not_sliced(self):
        self.assertEqual(E.vessel_slots_text(["0330690", None, "", "V001.CV3", "03306901"]),
                         "bay 033, rows 06, tiers 90-90, other: ?/V001.CV3/03306901")
        self.assertEqual(E.vessel_slots_text(["V001.CV3"]), "other: V001.CV3")


if __name__ == "__main__":
    unittest.main()
