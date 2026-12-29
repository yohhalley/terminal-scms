#!/usr/bin/env python3
"""Run the S9 before/after measurements on a disposable local Compose stack.

Uses the checklist procedure: reset, wait for the simulation, put the visit in
operation, release all discharge orders, enable auto-dispatch, and export before
the next reset. The harness is saved from the workflow's own commit so every
measured commit is driven and exported in exactly the same way.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCENARIOS = (("import_100_v1", 100), ("import_v1", 10))
# import_100_v1 uses both yard blocks; the 10-box import_v1 only uses BLOCK01.
REQUIRED_CRANES = {
    "import_100_v1": ("QC01", "RTG01", "RTG02"),
    "import_v1": ("QC01", "RTG01"),
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(message: str) -> None:
    print(f"[{now()}] {message}", flush=True)


def save(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, default=str) + "\n", encoding="utf-8")


class RunError(RuntimeError):
    pass


class Driver:
    def __init__(self, args):
        self.args = args
        self.repo = Path(args.repo).resolve()
        self.out = Path(args.out).resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        self.compose = shlex.split(os.environ.get("COMPOSE", "docker compose"))
        self.sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        if args.expected_sha and self.sha != args.expected_sha:
            raise RunError(f"checked out {self.sha}, expected {args.expected_sha}")
        self.env = os.environ.copy()
        self.env["SIMULATOR_TIMING_PROFILE"] = args.profile
        self.env["SIMULATOR_SEED"] = str(args.seed)

    def command(self, cmd, *, directory: Path, stdin: str | None = None, timeout: float = 180):
        try:
            proc = subprocess.run(
                cmd, cwd=self.repo, env=self.env, input=stdin,
                stdin=subprocess.DEVNULL if stdin is None else None,
                capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise RunError(f"command timed out after {timeout:g}s: {shlex.join(cmd)}") from exc
        if stdin is None or proc.returncode != 0:
            with (directory / "commands.log").open("a", encoding="utf-8") as fh:
                fh.write(f"[{now()}] $ {shlex.join(cmd)}\n")
                if stdin is None:
                    fh.write(proc.stdout)
                if proc.stderr:
                    fh.write(proc.stderr)
                fh.write(f"exit={proc.returncode}\n")
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout)[-3000:]
            raise RunError(f"command failed ({proc.returncode}): {shlex.join(cmd)}\n{detail}")
        return proc.stdout

    def probe(self, directory: Path, service: str, script: str, env: dict | None = None, prefix="S9_JSON "):
        cmd = self.compose + ["exec", "-T"]
        for key, value in (env or {}).items():
            cmd += ["-e", f"{key}={value}"]
        cmd += [service, "python", "manage.py", "shell"]
        source = (HERE / script).read_text(encoding="utf-8")
        stdout = self.command(cmd, directory=directory, stdin=source, timeout=120)
        lines = [line for line in stdout.splitlines() if line.startswith(prefix)]
        if not lines:
            raise RunError(f"{script} printed no {prefix.strip()} line:\n{stdout[-2000:]}")
        return json.loads(lines[-1][len(prefix):])

    def oes(self, directory: Path, action: str):
        result = self.probe(directory, "terminal-oes", "oes_probe.py", {"POL14_ACTION": action}, "POL14_JSON ")
        if not result.get("ok"):
            raise RunError(f"OES {action} failed: {result}")
        return result

    def wait(self, label: str, seconds: float, check, interval: float = 3):
        deadline = time.monotonic() + seconds
        last = None
        while True:
            done, last = check()
            if done:
                return last
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RunError(
                    f"TIMEOUT: {label} did not finish within {seconds:g}s. "
                    f"Last status: {json.dumps(last, default=str)}"
                )
            time.sleep(min(interval, remaining))

    def timeout_for(self, count: int) -> int:
        if self.args.timeout:
            return self.args.timeout
        # Same bound as tests/live/pol14_live.sh: realistic 60+10 sim s per box.
        sim = count * 70 + 60 if self.args.profile == "realistic" else count * 35 + 60
        return int(sim / self.args.time_scale + 300)

    def capture(self, directory: Path, seen: dict, full: bool = False) -> None:
        since = {}
        if not full:
            for key, state in seen.items():
                if state["last"] is not None:
                    since[key] = state["last"]
        data = self.probe(directory, "terminal-oes", "export_oes.py", {
            "S9_EXPORT": "spreader-full" if full else "spreader",
            "S9_SINCE": json.dumps({}),
        })
        captured = now()
        folder = directory / "spreader"
        folder.mkdir(exist_ok=True)
        for code, payload in data.items():
            key = str(payload["equipment_id"])
            state = seen.setdefault(key, {"last": None, "known": set(), "saved_active": False, "count": 0})
            fresh = []
            for sample in payload.get("samples", []):
                ident = json.dumps(sample, sort_keys=True)
                if ident not in state["known"]:
                    state["known"].add(ident)
                    fresh.append(sample)
                t = sample.get("sim_time_ms")
                if isinstance(t, int) and (state["last"] is None or t > state["last"]):
                    state["last"] = t
            safe = re.sub(r"[^A-Za-z0-9_.-]", "_", code)
            with (folder / f"{safe}-samples.jsonl").open("a", encoding="utf-8") as fh:
                for sample in fresh:
                    fh.write(json.dumps(sample, sort_keys=True) + "\n")
            state["count"] += len(fresh)
            if full:
                save(folder / f"{safe}-spreader-final.json", payload)
                if not state["saved_active"]:
                    save(folder / f"{safe}-spreader.json", payload)
                continue
            snapshot = dict(payload)
            snapshot["samples"] = fresh
            with (folder / f"{safe}-snapshots.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"captured_at": captured, "payload": snapshot}, default=str) + "\n")
            latest = payload.get("latest") or {}
            if fresh and latest.get("working") and state["count"] >= 10 and not state["saved_active"]:
                # Fetch an unmodified endpoint payload while the crane is active.
                active = self.probe(directory, "terminal-oes", "export_oes.py", {"S9_EXPORT": "spreader-full"})
                if code in active:
                    save(folder / f"{safe}-spreader.json", active[code])
                    state["saved_active"] = True

    def write_analytics(self, directory: Path, data: dict) -> None:
        save(directory / "visits.json", data["visits"])
        for vid, payload in data["kpis"].items():
            save(directory / f"kpis-visit-{vid}.json", payload)
        for vid, payload in data["timelines"].items():
            save(directory / f"timeline-visit-{vid}.json", payload)

    def export_analytics(self, directory: Path, epoch: str, count: int):
        deadline = time.monotonic() + 120
        data = None
        while True:
            try:
                data = self.probe(directory, "terminal-oes", "export_oes.py", {
                    "S9_EXPORT": "analytics", "S9_RESET_EPOCH": epoch,
                })
                kpis = list(data["kpis"].values())
                qc = sum(len(k.get("qc_moves") or []) for k in kpis)
                rtg = sum(len(k.get("rtg_moves") or []) for k in kpis)
                last_error = f"QC moves={qc}, RTG moves={rtg}, expected={count}"
                complete = qc >= count and rtg >= count
            except RunError as exc:
                complete = False
                last_error = str(exc)
            if complete:
                self.write_analytics(directory, data)
                return data
            if time.monotonic() >= deadline:
                if data is not None:
                    self.write_analytics(directory, data)
                raise RunError(f"TIMEOUT: Historian KPIs incomplete after 120s: {last_error}")
            log(f"Waiting for Historian: {last_error}")
            time.sleep(5)

    def make(self, directory: Path, *values: str):
        return self.command(
            ["make", "--no-print-directory", *values,
             "COMPOSE=" + os.environ.get("COMPOSE", "docker compose")],
            directory=directory, timeout=300,
        )

    def run_scenario(self, scenario: str, count: int) -> None:
        directory = self.out / scenario
        directory.mkdir(parents=True, exist_ok=True)
        epoch = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + os.urandom(4).hex()
        timeout = self.timeout_for(count)
        meta = {
            "measured_sha": self.sha,
            "requested_ref": self.args.ref,
            "harness_sha": os.environ.get("S9_HARNESS_SHA"),
            "scenario": scenario,
            "containers": count,
            "profile": self.args.profile,
            "seed": self.args.seed,
            "time_scale": self.args.time_scale,
            "reset_epoch": epoch,
            "completion_timeout_s": timeout,
            "started_at": now(),
            "status": "running",
        }
        save(directory / "metadata.json", meta)
        seen: dict = {}
        started = time.monotonic()
        try:
            log(f"{scenario}: resetting ({count} containers, {self.args.profile}, "
                f"seed {self.args.seed}, x{self.args.time_scale:g})")
            self.make(directory, "scenario-reset", f"SCENARIO={scenario}", f"SEED={self.args.seed}",
                      f"CONTAINERS={count}", "SIM=1", f"TIME_SCALE={self.args.time_scale:g}",
                      f"RESET_EPOCH={epoch}")

            def session_ready():
                st = self.oes(directory, "status")
                s = st.get("session") or {}
                brief = {k: s.get(k) for k in ("actual_state", "node_connected", "timing_profile", "time_scale", "seed")}
                return s.get("actual_state") == "running" and bool(s.get("node_connected")), brief

            self.wait(f"{scenario} simulation session", 180, session_ready)
            session = self.oes(directory, "status")["session"]
            meta["session_start"] = session
            if (session.get("timing_profile") != self.args.profile
                    or float(session.get("time_scale")) != self.args.time_scale
                    or int(session.get("seed")) != self.args.seed):
                raise RunError(f"{scenario}: simulation session settings do not match requested settings: {session}")

            self.make(directory, "scenario-step", f"SCENARIO={scenario}", "STEP=visit-in-operation")
            released = self.probe(directory, "minitos", "minitos_release_all.py", prefix="POL14_JSON ")
            save(directory / "release.json", released)
            if not released.get("ok") or released.get("released_count") != count:
                raise RunError(f"{scenario}: expected {count} released orders, got {released}")

            def orders_ready():
                n = self.oes(directory, "status").get("oes_released_orders")
                return n == count, {"oes_released_orders": n}

            self.wait(f"{scenario} release delivery to OES", 120, orders_ready)
            meta["dispatch_started_at"] = now()
            dispatch = time.monotonic()
            self.oes(directory, "enable")
            deadline = dispatch + timeout
            last_print = 0.0
            capture_errors = 0
            while True:
                st = self.oes(directory, "status")
                auto = st.get("auto_dispatch") or {}
                brief = {
                    "completed": auto.get("completed_orders"),
                    "active": auto.get("active_orders"),
                    "remaining": auto.get("remaining_orders"),
                    "failed": auto.get("failed_orders"),
                    "cancelled": auto.get("cancelled_orders"),
                    "state": auto.get("state"),
                    "waiting_reason": auto.get("waiting_reason"),
                }
                meta["last_status"] = brief
                if (brief["failed"] or 0) > 0 or (brief["cancelled"] or 0) > 0:
                    save(directory / "failure-status.json", st)
                    raise RunError(f"{scenario}: orders failed or were cancelled: {brief}")
                try:
                    self.capture(directory, seen)
                except RunError as exc:
                    capture_errors += 1
                    log(f"WARNING: spreader capture failed: {exc}")
                    if capture_errors >= 3:
                        raise
                if brief["completed"] == count:
                    break
                current = time.monotonic()
                if current >= deadline:
                    save(directory / "failure-status.json", st)
                    raise RunError(
                        f"TIMEOUT: {scenario} did not complete within {timeout}s "
                        f"wall time at x{self.args.time_scale:g}. Last status: {json.dumps(brief)}"
                    )
                if current - last_print >= 30:
                    log(f"{scenario}: {brief}")
                    last_print = current
                time.sleep(min(3, max(0, deadline - current)))

            meta["completed_at"] = now()
            meta["run_wall_s"] = round(time.monotonic() - dispatch, 1)
            log(f"{scenario}: {count}/{count} orders completed in {meta['run_wall_s']}s wall")
            self.capture(directory, seen, full=True)
            data = self.export_analytics(directory, epoch, count)
            collected = self.oes(directory, "collect")
            save(directory / "orders.json", collected)
            meta["session_end"] = collected.get("session")

            kpis = list(data["kpis"].values())
            for k in kpis:
                km = k.get("meta") or {}
                if km.get("reset_epoch") != epoch:
                    raise RunError(f"{scenario}: KPI reset_epoch {km.get('reset_epoch')} != {epoch}")
                if km.get("timing_profile") != self.args.profile:
                    raise RunError(f"{scenario}: KPI timing_profile {km.get('timing_profile')} != {self.args.profile}")
            summary = summarize(kpis)
            save(directory / "summary.json", summary)
            write_summary_md(directory / "summary.md", meta, summary)
            meta["spreader_samples"] = {
                p.name.removesuffix("-samples.jsonl"): sum(1 for _ in p.open(encoding="utf-8"))
                for p in sorted((directory / "spreader").glob("*-samples.jsonl"))
            }
            required = required_spreader_cranes(scenario, summary)
            meta["required_spreader_cranes"] = required
            missing = [c for c in required if not meta["spreader_samples"].get(c)]
            if missing:
                raise RunError(f"{scenario}: no spreader samples captured for {', '.join(missing)}")
            meta["status"] = "completed"
        except BaseException as exc:
            meta["status"] = "timeout" if str(exc).startswith("TIMEOUT:") else "failed"
            meta["error"] = str(exc)
            try:
                partial = self.probe(directory, "terminal-oes", "export_oes.py", {
                    "S9_EXPORT": "analytics", "S9_RESET_EPOCH": epoch,
                })
                self.write_analytics(directory, partial)
            except Exception as export_exc:  # noqa: BLE001 - preserve the original failure
                log(f"Partial analytics export failed: {export_exc}")
            raise
        finally:
            try:
                self.oes(directory, "disable")
            except Exception as exc:  # noqa: BLE001
                log(f"WARNING: could not disable auto-dispatch: {exc}")
            meta["finished_at"] = now()
            meta["total_wall_s"] = round(time.monotonic() - started, 1)
            save(directory / "metadata.json", meta)

    def run(self) -> int:
        manifest = {
            "measured_sha": self.sha,
            "requested_ref": self.args.ref,
            "harness_sha": os.environ.get("S9_HARNESS_SHA"),
            "profile": self.args.profile,
            "seed": self.args.seed,
            "time_scale": self.args.time_scale,
            "started_at": now(),
            "github_run_id": os.environ.get("GITHUB_RUN_ID"),
            "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
            "runs": [],
            "status": "running",
        }
        save(self.out / "metadata.json", manifest)
        try:
            for scenario, count in SCENARIOS:
                self.run_scenario(scenario, count)
                # Export is complete before stopping; the next run resets both services.
                self.make(self.out / scenario, "sim-stop")
            manifest["status"] = "completed"
            return 0
        except BaseException as exc:
            manifest["status"] = "failed"
            manifest["error"] = str(exc)
            print(f"::error::{exc}", flush=True)
            return 1
        finally:
            for scenario, _ in SCENARIOS:
                p = self.out / scenario / "metadata.json"
                if p.exists():
                    manifest["runs"].append(json.loads(p.read_text(encoding="utf-8")))
            manifest["finished_at"] = now()
            save(self.out / "metadata.json", manifest)
            parts = [f"# S9 measurement: {self.sha}\n"]
            for scenario, _ in SCENARIOS:
                p = self.out / scenario / "summary.md"
                if p.exists():
                    parts.append(p.read_text(encoding="utf-8"))
            text = "\n".join(parts)
            (self.out / "summary.md").write_text(text, encoding="utf-8")
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
                    fh.write(text)


def stats(values):
    nums = [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if not nums:
        return {"count": 0, "min": None, "median": None, "mean": None, "max": None, "sum": 0}
    return {
        "count": len(nums),
        "min": round(min(nums), 3),
        "median": round(statistics.median(nums), 3),
        "mean": round(statistics.fmean(nums), 3),
        "max": round(max(nums), 3),
        "sum": round(sum(nums), 3),
    }


def summarize(kpis: list[dict]) -> dict:
    cranes: dict = {}
    for k in kpis:
        for kind in ("qc", "rtg"):
            for move in k.get(f"{kind}_moves") or []:
                name = str(move.get("crane") or move.get("che_id"))
                cranes.setdefault(name, {"kind": kind, "moves": []})["moves"].append(move)
    out = {"cranes": {}, "visits": []}
    for name in sorted(cranes):
        moves = cranes[name]["moves"]
        scored = [m for m in moves if not m.get("excluded")]
        out["cranes"][name] = {
            "kind": cranes[name]["kind"],
            "moves": len(moves),
            "excluded": len(moves) - len(scored),
            "fallback": sum(1 for m in moves if m.get("fallback_warning")),
            "actual_s": stats(m.get("t_actual_s") for m in scored),
            "ideal_s": stats(m.get("t_ideal_s") for m in scored),
            "wait_sum_s": stats(m.get("wait_s") for m in moves)["sum"],
            "positioning_s": stats(m.get("positioning_s") for m in scored),
        }
    for k in kpis:
        out["visits"].append({
            "meta": k.get("meta"),
            "qc_moves": len(k.get("qc_moves") or []),
            "rtg_moves": len(k.get("rtg_moves") or []),
            "qc_oee": k.get("qc_oee"),
            "rtg_oee": k.get("rtg_oee"),
        })
    return out


def required_spreader_cranes(scenario: str, summary: dict) -> list[str]:
    """Require samples for the scenario's cranes and every crane with KPI moves."""
    return sorted(set(REQUIRED_CRANES[scenario]) | set(summary["cranes"]))


def fmt(value):
    return "-" if value is None else f"{value:g}"


def write_summary_md(path: Path, meta: dict, summary: dict) -> None:
    lines = [
        f"## {meta['scenario']} ({meta['containers']} containers)",
        "",
        f"Commit {meta['measured_sha']}, profile {meta['profile']}, seed {meta['seed']}, "
        f"time scale x{meta['time_scale']:g}, reset epoch {meta['reset_epoch']}. "
        f"Run wall time {meta.get('run_wall_s')} s (informational only).",
        "",
    ]
    for v in summary["visits"]:
        m = v.get("meta") or {}
        period = m.get("period") or {}
        start, end = period.get("start_sim_ms"), period.get("end_sim_ms")
        span = (end - start) / 1000 if isinstance(start, (int, float)) and isinstance(end, (int, float)) else None
        lines.append(
            f"- Visit {m.get('carrier_visit_id')}: {v['qc_moves']} QC moves, {v['rtg_moves']} RTG moves, "
            f"sim time {fmt(span)} s."
        )
    lines += [
        "",
        "| Crane | Moves | Excluded | Actual min s | Actual median s | Actual mean s | Actual max s | Actual sum s | Ideal median s | Ideal sum s | Wait sum s |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, c in summary["cranes"].items():
        a, i = c["actual_s"], c["ideal_s"]
        lines.append(
            f"| {name} | {c['moves']} | {c['excluded']} | {fmt(a['min'])} | {fmt(a['median'])} | "
            f"{fmt(a['mean'])} | {fmt(a['max'])} | {fmt(a['sum'])} | {fmt(i['median'])} | "
            f"{fmt(i['sum'])} | {fmt(c['wait_sum_s'])} |"
        )
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", default=".")
    p.add_argument("--out", default="s9-baseline")
    p.add_argument("--ref", default="")
    p.add_argument("--expected-sha", default="")
    p.add_argument("--profile", choices=("realistic", "fast"), default="realistic")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--time-scale", type=float, default=10)
    p.add_argument("--timeout", type=int, default=0,
                   help="Completion timeout in seconds per scenario; 0 = derived bound")
    p.add_argument("--validate-only", action="store_true")
    args = p.parse_args(argv)
    if not (0.01 <= args.time_scale <= 100):
        p.error("time scale must be between 0.01 and 100")
    if args.seed < 0:
        p.error("seed must be a non-negative integer")
    if args.timeout < 0 or args.timeout > 7200:
        p.error("timeout must be between 0 and 7200 seconds")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.validate_only:
        return 0

    def terminate(signum, _frame):
        raise RunError(f"terminated by signal {signum}")

    signal.signal(signal.SIGTERM, terminate)
    return Driver(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
