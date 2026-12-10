#!/usr/bin/env python3
"""POL-14 (e): opt-in 10-box end-to-end test on a live compose stack (not a PR gate).

    make pol14-e2e PROFILE=realistic        # about 13-16 min at TIME_SCALE=1 (testing server 851-926 s)
    make pol14-e2e PROFILE=fast             # about 6-8 min (testing server 429-451 s)

Asserts, from the MiniTOS DB (minitos_probe.py, read-only). The expected values are
in expected.py, with their sources; this file does not repeat them:
  (a) the ten boxes are discharged in the M2 order (expected.M2_DISCHARGE_ORDER);
  (b) the BLOCK01 slots fill in the seeded order (expected.EXPECTED_YARD_SLOTS, tier 1);
  (c) every box ends At Yard.

Steps (each starts from the known seeded state, and checks it):
  S  make scenario-reset CONTAINERS=10 SIM=1, then probe: the seeded world (visit
     Arrived, ten pre-advised boxes in the ten spec vessel slots, no orders, BLOCK01
     empty, compact slot fill in the expected order).
  P  make scenario-step STEP=visit-in-operation, then probe: ten planned orders whose
     priorities follow M2 and whose reserved slots follow the expected fill order.
  L  make pol14-live (POL-14 (b), unchanged): its own scenario-reset CONTAINERS=10
     SIM=1, In Operation, Release all, auto-dispatch, wait, its own assertions.
  R  probe again: the run started from the same seeded plan as P (D-016), and (a),
     (b), (c) hold in the DB; OES's dispatch order is a cross-check of (a).

Writes report.md / report.json to POL14E_REPORT_DIR (default
pol14-report/e2e-<profile>-<UTC stamp>/; the harness report is in live/ below it).
Exit 0 = PASS, 1 = FAIL, 2 = could not run (bad arguments, stack down, a reset or
step command failed). Through make, any non-zero exit is make's exit 2:
read the verdict in report.json. Never reads .env or prints secrets. Never edits the seed.

--fake-dir DIR runs the same flow without a stack: probe answers come from
DIR/{seed,plan,post}.json, the harness result from DIR/live/{report,collect}.json
and DIR/live/rc. Used by test_checks.py only.
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
import checks as C  # noqa: E402
import expected as E  # noqa: E402

PROBE_PREFIX = "POL14E_JSON "


class Driver:
    def __init__(self, args):
        self.args = args
        self.fake = Path(args.fake_dir) if args.fake_dir else None
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        self.report_dir = Path(args.report_dir or REPO_ROOT / "pol14-report" / f"e2e-{args.profile}-{stamp}")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.report_dir / "e2e.log"
        self.log_path.write_text("")
        self.compose = shlex.split(args.compose)
        self.make = shlex.split(args.make)
        self.checks = []
        self.timings = {}

    def log(self, message):
        line = f"{time.strftime('%H:%M:%SZ', time.gmtime())} {message}"
        print(line, file=sys.stderr, flush=True)
        with self.log_path.open("a") as handle:
            handle.write(line + "\n")

    def run(self, argv, env=None):
        self.log("+ " + " ".join(shlex.quote(a) for a in argv))
        if self.fake:
            return 0
        with self.log_path.open("a") as handle:
            proc = subprocess.run(argv, cwd=REPO_ROOT, env=env, stdout=handle, stderr=subprocess.STDOUT)
        return proc.returncode

    def probe(self, label):
        self.log(f"+ {self.args.compose} exec -T -e POL14E_PROBE={label} minitos python manage.py shell "
                 "< tests/e2e/pol14_10box/minitos_probe.py")
        if self.fake:
            path = self.fake / f"{label}.json"
            data = json.loads(path.read_text()) if path.exists() else {"ok": False, "error": f"no {path.name}"}
        else:
            with (HERE / "minitos_probe.py").open("rb") as stdin:
                proc = subprocess.run(
                    self.compose + ["exec", "-T", "-e", f"POL14E_PROBE={label}", "minitos",
                                    "python", "manage.py", "shell"],
                    cwd=REPO_ROOT, stdin=stdin, capture_output=True, text=True)
            lines = [line for line in proc.stdout.splitlines() if line.startswith(PROBE_PREFIX)]
            data = (json.loads(lines[-1][len(PROBE_PREFIX):]) if lines
                    else {"ok": False, "error": f"no probe output (exit {proc.returncode}): {proc.stderr[-400:]}"})
        (self.report_dir / f"probe-{label}.json").write_text(json.dumps(data, indent=1, sort_keys=True))
        return data

    def preflight(self):
        if self.fake:
            return
        proc = subprocess.run(self.compose + ["--profile", "simulation", "ps", "--status", "running", "--services"],
                              cwd=REPO_ROOT, capture_output=True, text=True)
        running = set(proc.stdout.split())
        missing = [s for s in ("hivemq", "minitos", "terminal-oes", "simulator-runner") if s not in running]
        if missing:
            raise SystemExit(self.die(f"compose services not running: {missing} (start the stack first)"))

    def die(self, message):
        self.log(f"pol14-e2e: {message}")
        self.write_report(setup_error=message)
        return 2

    def common_make_vars(self):
        a = self.args
        return [f"SEED={a.seed}", f"TIME_SCALE={a.time_scale}", f"SITE={a.site}", f"COMPOSE={a.compose}"]

    def step(self, name, fn):
        t0 = time.time()
        result = fn()
        self.timings[name] = round(time.time() - t0, 1)
        return result

    def main(self):
        a = self.args
        self.log(f"POL-14 (e) 10-box e2e: PROFILE={a.profile} SEED={a.seed} TIME_SCALE={a.time_scale} "
                 f"SITE={a.site}; report dir {self.report_dir}")
        self.preflight()
        env = dict(os.environ, SIMULATOR_TIMING_PROFILE=a.profile)

        # S: seeded state.
        def phase_s():
            rc = self.run(self.make + ["--no-print-directory", "scenario-reset", "SCENARIO=import_v1",
                                       f"CONTAINERS={E.CONTAINERS}", "SIM=1"] + self.common_make_vars(), env=env)
            if rc != 0:
                raise SystemExit(self.die(f"scenario-reset failed (exit {rc})"))
            return self.probe("seed")
        seed = self.step("S", phase_s)
        self.checks += C.seed_checks(seed)

        # P: plan after In Operation.
        def phase_p():
            rc = self.run(self.make + ["--no-print-directory", "scenario-step", "SCENARIO=import_v1",
                                       "STEP=visit-in-operation", f"COMPOSE={a.compose}"], env=env)
            if rc != 0:
                raise SystemExit(self.die(f"visit-in-operation failed (exit {rc})"))
            return self.probe("plan")
        plan = self.step("P", phase_p)
        self.checks += C.plan_checks(plan)
        self.log("Phase S/P: " + ", ".join(f"{c.id} {'PASS' if c.ok else 'FAIL'}" for c in self.checks))

        # L: the POL-14 (b) live run, unchanged (it resets again from the seed).
        live_dir = self.report_dir / "live"
        def phase_l():
            rc = self.run(self.make + ["--no-print-directory", "pol14-live", f"PROFILE={a.profile}",
                                       f"POL14_CONTAINERS={E.CONTAINERS}", f"POL14_REPORT_DIR={live_dir}"]
                          + self.common_make_vars(), env=env)
            if self.fake:
                rc_file = self.fake / "live" / "rc"
                rc = int(rc_file.read_text().strip()) if rc_file.exists() else 0
            src = (self.fake / "live") if self.fake else live_dir
            report = _read_json(src / "report.json")
            collect = _read_json(src / "collect.json", prefixed=True)
            return rc, report, collect
        rc, report, collect = self.step("L", phase_l)
        self.checks += C.live_checks(rc, report)

        # R: result in the DB.
        post = self.step("R", lambda: self.probe("post"))
        self.checks += C.same_start_checks(plan, post)
        self.checks += C.result_checks(post, collect)
        return self.write_report(live_metrics=(report or {}).get("metrics"))

    def write_report(self, setup_error=None, live_metrics=None):
        verdict = "ERROR" if setup_error else C.verdict(self.checks)
        data = {"verdict": verdict, "setup_error": setup_error, "profile": self.args.profile,
                "seed": self.args.seed, "time_scale": self.args.time_scale,
                "expected": {"m2_discharge_order": list(E.M2_DISCHARGE_ORDER),
                             "yard_slots": list(E.EXPECTED_YARD_SLOTS)},
                "phase_wall_s": self.timings, "live_metrics": live_metrics,
                "warnings": [{"id": c.id, "name": c.name, "detail": c.detail} for c in C.warnings(self.checks)],
                "checks": [c.row() for c in self.checks]}
        (self.report_dir / "report.json").write_text(json.dumps(data, indent=1, sort_keys=True))
        lines = [f"# POL-14 (e) 10-box end-to-end ({self.args.profile})", "", f"**Verdict: {verdict}**", ""]
        if setup_error:
            lines += [f"Could not run: {setup_error}", ""]
        warned = C.warnings(self.checks)
        if warned:
            lines += ["Warnings (do not change the verdict):", ""]
            lines += [f"- {c.id} {c.name}: {c.detail}" for c in warned] + [""]
        lines += ["| Phase | Check | Result | Detail |", "|---|---|---|---|"]
        for c in self.checks:
            detail = c.detail.replace("|", "\\|")
            lines.append(f"| {c.phase} | {c.id} {c.name} | {C.status(c)} | {detail} |")
        lines += ["", f"Phase wall time (s): {self.timings}", ""]
        (self.report_dir / "report.md").write_text("\n".join(lines))
        print("\n".join(lines))
        self.log(f"Report: {self.report_dir / 'report.md'} (verdict {verdict}, warnings {len(warned)})")
        return {"PASS": 0, "FAIL": 1}.get(verdict, 2)


def _read_json(path, prefixed=False):
    try:
        text = Path(path).read_text()
    except OSError:
        return None
    if prefixed and "{" in text:
        text = text[text.index("{"):]
    try:
        return json.loads(text)
    except ValueError:
        return None


def parse(argv=None):
    env = os.environ
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--profile", default=env.get("PROFILE", ""))
    parser.add_argument("--seed", default=env.get("SEED") or "1")
    parser.add_argument("--time-scale", default=env.get("TIME_SCALE") or "1")
    parser.add_argument("--site", default=env.get("SITE") or "test-terminal")
    parser.add_argument("--compose", default=env.get("COMPOSE") or "docker compose")
    parser.add_argument("--make", default=env.get("MAKE") or "make")
    parser.add_argument("--report-dir", default=env.get("POL14E_REPORT_DIR") or None)
    parser.add_argument("--fake-dir", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.profile not in ("fast", "realistic"):
        parser.error(f"PROFILE=fast|realistic is required (got {args.profile!r})")
    return args


def main(argv=None):
    driver = Driver(parse(argv))
    try:
        return driver.main()
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 2
    except Exception as error:  # noqa: BLE001  (n-2: never exit 1 without a report)
        import traceback
        detail = f"{type(error).__name__}: {error}"
        try:
            driver.log("pol14-e2e: unexpected error, see report: " + detail)
            (driver.report_dir / "traceback.txt").write_text(traceback.format_exc())
            return driver.write_report(setup_error=f"unexpected error: {detail}")
        except Exception:  # the report itself failed
            print(f"pol14-e2e: unexpected error: {detail}", file=sys.stderr)
            return 2


if __name__ == "__main__":
    sys.exit(main())
