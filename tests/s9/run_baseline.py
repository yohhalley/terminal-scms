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
import math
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
SCENARIOS = (("import_100_v1", 100), ("import_v1", 10), ("import_v1_hold", 10))
# The hold run resets the unchanged import_v1 seed, then moves three row-06
# containers into mixed hold tiers before discharge planning. The seed files
# themselves are not changed. Output is stored under import_v1_hold.
SEED_SCENARIO = {"import_v1_hold": "import_v1"}
# (bay, row, from_tier, to_tier). Top of the row-06 deck stack moves into the
# hold so the lower deck tiers on the same row stay for comparison.
HOLD_REWRITES = (
    (33, 6, 90, 18),
    (33, 6, 88, 10),
    (33, 6, 86, 2),
)
HOLD_TIME_TOLERANCE_S = 0.2
HOLD_PERFORMANCE_TOLERANCE = 0.02

# Expected deck comparators for the hold scenario: (bay, row, tier).
HOLD_DECK_COMPARATORS = ((33, 6, 84), (33, 6, 82))
S7_IDEAL_FILE = "apps/terminal-oes/execution/services/oee_ideal_cycle.py"

# Job limit is 120 minutes. The completion timeouts of all selected scenarios
# together may use 90 minutes, leaving 30 minutes for building and starting
# the stack, resets, exports, logs and cleanup.
JOB_TIMEOUT_S = 120 * 60
JOB_OVERHEAD_S = 30 * 60
COMPLETION_BUDGET_S = JOB_TIMEOUT_S - JOB_OVERHEAD_S
MAX_SCENARIO_TIMEOUT_S = 2700


def select_scenarios(args, repo: Path | None = None):
    reason = None
    if getattr(args, "scenarios", "all") == "original":
        reason = "only the original scenarios were requested with --scenarios original"
    elif args.profile == "fast":
        reason = (
            "the fast profile does not report QC performance (OES sets p to null), "
            "and its short QC cycles are not comparable with the realistic position-based ideal"
        )
    elif repo is not None:
        source = Path(repo) / S7_IDEAL_FILE
        text = source.read_text(encoding="utf-8") if source.is_file() else ""
        if not re.search(r"^def compute_qc_ideal_from_geometry\(", text, re.MULTILINE):
            reason = (
                "the measured commit does not compute S7 position-based QC ideals "
                f"({S7_IDEAL_FILE} has no compute_qc_ideal_from_geometry, added in #237); "
                "the hold checks are not applied to this commit"
            )
    selected, skipped = [], []
    for scenario, count in SCENARIOS:
        if reason and scenario in SEED_SCENARIO:
            skipped.append({"scenario": scenario, "reason": reason})
        else:
            selected.append((scenario, count))
    return tuple(selected), skipped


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
        return self.probe_source(directory, service, (HERE / script).read_text(encoding="utf-8"), env, prefix)

    def probe_source(self, directory: Path, service: str, source: str, env: dict | None = None, prefix="S9_JSON "):
        cmd = self.compose + ["exec", "-T"]
        for key, value in (env or {}).items():
            cmd += ["-e", f"{key}={value}"]
        cmd += [service, "python", "manage.py", "shell"]
        stdout = self.command(cmd, directory=directory, stdin=source, timeout=120)
        lines = [line for line in stdout.splitlines() if line.startswith(prefix)]
        if not lines:
            raise RunError(f"{service} probe printed no {prefix.strip()} line:\n{stdout[-2000:]}")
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
        return scenario_timeout(self.args, count)

    def capture(self, directory: Path, seen: dict, full: bool = False) -> None:
        data = self.probe(directory, "terminal-oes", "export_oes.py", {
            "S9_EXPORT": "spreader-full",
        })
        captured = now()
        folder = directory / "spreader"
        folder.mkdir(exist_ok=True)
        for code, payload in data.items():
            key = str(payload["equipment_id"])
            state = seen.setdefault(key, {"known": set(), "saved_active": False, "count": 0})
            fresh = []
            for sample in payload.get("samples", []):
                ident = json.dumps(sample, sort_keys=True)
                if ident not in state["known"]:
                    state["known"].add(ident)
                    fresh.append(sample)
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
                # Save this exact unmodified payload, which was observed while working.
                save(folder / f"{safe}-spreader.json", payload)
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
            seed_scenario = SEED_SCENARIO.get(scenario, scenario)
            meta["seed_scenario"] = seed_scenario
            self.make(directory, "scenario-reset", f"SCENARIO={seed_scenario}", f"SEED={self.args.seed}",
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
            verify_session(scenario, session, self.args)

            if scenario in SEED_SCENARIO:
                slots = self.probe_source(directory, "minitos", hold_rewrite_script(), prefix="S9_JSON ")
                save(directory / "vessel-slots.json", slots)
                meta["hold_rewrite"] = slots
                if not slots.get("ok"):
                    raise RunError(f"{scenario}: hold slot rewrite failed: {slots}")
            self.make(directory, "scenario-step", f"SCENARIO={seed_scenario}", "STEP=visit-in-operation")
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
            verify_kpis(scenario, kpis, epoch, self.args.profile)
            summary = summarize(kpis, collected.get("orders") or [])
            if scenario in SEED_SCENARIO:
                slots = json.loads((directory / "vessel-slots.json").read_text(encoding="utf-8"))
                hold = evaluate_hold_coverage(kpis, slots)
                summary["hold_coverage"] = hold
                save(directory / "hold-coverage.json", hold)
                if not hold["ok"]:
                    save(directory / "summary.json", summary)
                    write_summary_md(directory / "summary.md", meta, summary)
                    raise RunError(f"{scenario}: hold coverage failed: {hold['failures']}")
            save(directory / "summary.json", summary)
            write_summary_md(directory / "summary.md", meta, summary)
            meta["spreader_samples"] = {
                p.name.removesuffix("-samples.jsonl"): len(p.read_text(encoding="utf-8").splitlines())
                for p in sorted((directory / "spreader").glob("*-samples.jsonl"))
            }
            required = required_spreader_cranes(summary)
            if not required:
                raise RunError(f"{scenario}: no cranes with KPI moves for spreader validation")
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
        selected, skipped = (), []
        try:
            selected, skipped = select_scenarios(self.args, self.repo)
            manifest["selected_scenarios"] = [name for name, _ in selected]
            manifest["skipped_scenarios"] = skipped
            save(self.out / "metadata.json", manifest)
            for item in skipped:
                message = f"{item['scenario']} skipped: {item['reason']}"
                log(message)
                print(f"::notice::{message}", flush=True)
            for scenario, count in selected:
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
            for scenario, _ in selected:
                p = self.out / scenario / "metadata.json"
                if p.exists():
                    manifest["runs"].append(json.loads(p.read_text(encoding="utf-8")))
            manifest["finished_at"] = now()
            save(self.out / "metadata.json", manifest)
            parts = [f"# S9 measurement: {self.sha}\n"]
            for item in skipped:
                parts.append(f"## {item['scenario']}: skipped\n\n{item['reason']}\n")
            for scenario, _ in selected:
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


def numeric(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)



def hold_rewrite_script() -> str:
    """Django shell source that moves selected import_v1 deck slots into the hold."""
    rewrites = repr(list(HOLD_REWRITES))
    return f"""
import json
from django.db import transaction
from minitos_core.models import OperationalPosition

rewrites = {rewrites}
changed = []
errors = []
with transaction.atomic():
    for bay, row, from_tier, to_tier in rewrites:
        old = f"{{bay:03d}}{{row:02d}}{{from_tier:02d}}"
        new = f"{{bay:03d}}{{row:02d}}{{to_tier:02d}}"
        matches = list(OperationalPosition.objects.filter(
            position_kind=OperationalPosition.VESSEL_SLOT,
            logical_address__stow=old,
        ))
        if len(matches) != 1:
            errors.append(f"expected one slot {{old}}, found {{len(matches)}}")
            continue
        if OperationalPosition.objects.filter(
            position_kind=OperationalPosition.VESSEL_SLOT,
            logical_address__stow=new,
        ).exists():
            errors.append(f"target slot {{new}} is already occupied")
            continue
        pos = matches[0]
        address = dict(pos.logical_address or {{}})
        address["bay"] = bay
        address["row"] = row
        address["tier"] = to_tier
        address["stow"] = new
        pos.logical_address = address
        pos.code = f"V001.{{new}}"
        pos.name = f"V001 slot {{new}}"
        pos.save(update_fields=["logical_address", "code", "name"])
        changed.append({{
            "container_visit_id": address.get("container_visit_id"),
            "from_stow": old,
            "stow": new,
            "bay": bay,
            "row": row,
            "tier": to_tier,
        }})
    if errors:
        transaction.set_rollback(True)
        changed = []

slots = []
for pos in OperationalPosition.objects.filter(position_kind=OperationalPosition.VESSEL_SLOT):
    address = pos.logical_address or {{}}
    if address.get("container_visit_id") is None or address.get("stow") is None:
        continue
    tier = int(address["tier"])
    slots.append({{
        "container_visit_id": address.get("container_visit_id"),
        "bay": int(address["bay"]),
        "row": int(address["row"]),
        "tier": tier,
        "stow": address["stow"],
        "deck_or_hold": "deck" if tier >= 80 else "hold",
    }})
print("S9_JSON " + json.dumps({{
    "ok": not errors and len(changed) == len(rewrites),
    "changed": changed,
    "errors": errors,
    "slots": slots,
}}))
"""


def _positive_time(value) -> bool:
    return numeric(value) and math.isfinite(value) and value > 0


def _move_time(move: dict):
    value = move.get("crane_controlled_s")
    if _positive_time(value):
        return float(value)
    return None


def evaluate_hold_coverage(kpis: list[dict], slot_export: dict) -> dict:
    """Check hold QC times against deck times and the S7 position-based ideal."""
    slots = {}
    for slot in slot_export.get("slots") or []:
        if slot.get("container_visit_id") is not None:
            slots[slot["container_visit_id"]] = slot
    moves = []
    for payload in kpis:
        for move in payload.get("qc_moves") or []:
            if move.get("excluded"):
                continue
            slot = slots.get(move.get("container_visit_id"))
            moves.append({
                "container_visit_id": move.get("container_visit_id"),
                "order_id": move.get("order_id"),
                "stow": None if slot is None else slot.get("stow"),
                "bay": None if slot is None else slot.get("bay"),
                "row": None if slot is None else slot.get("row"),
                "tier": None if slot is None else slot.get("tier"),
                "deck_or_hold": None if slot is None else slot.get("deck_or_hold"),
                "time_s": _move_time(move),
                "t_actual_s": move.get("t_actual_s"),
                "t_ideal_s": move.get("t_ideal_s"),
                "p": move.get("p"),
                "ideal_source": move.get("ideal_source"),
                "fallback_warning": bool(move.get("fallback_warning")),
            })
    holds = [m for m in moves if m["deck_or_hold"] == "hold"]
    decks = [m for m in moves if m["deck_or_hold"] == "deck"]
    failures = []
    if len(holds) < 2:
        failures.append(f"expected at least 2 hold moves, found {len(holds)}")
    if any(m["stow"] is None for m in moves):
        failures.append("a QC move has no vessel slot")

    hold_times = [m["time_s"] for m in holds if m["time_s"] is not None]
    varies = len(hold_times) >= 2 and (max(hold_times) - min(hold_times)) > HOLD_TIME_TOLERANCE_S
    if not varies:
        failures.append("hold QC times do not vary by slot")

    expected = {f"{bay:03d}{row:02d}{to_tier:02d}" for bay, row, _from, to_tier in HOLD_REWRITES}
    actual = [h["stow"] for h in holds]
    if sorted(str(x) for x in actual) != sorted(expected):
        failures.append(f"expected hold slots {sorted(expected)}, found {sorted(str(x) for x in actual)}")

    for bay, row, tier in HOLD_DECK_COMPARATORS:
        code = f"{bay:03d}{row:02d}{tier:02d}"
        found = [
            d for d in decks
            if d["stow"] == code and d["bay"] == bay and d["row"] == row and d["tier"] == tier
        ]
        if len(found) != 1:
            failures.append(
                f"expected one eligible deck comparator {code} at bay {bay} row {row}, found {len(found)}"
            )

    for move in holds + [
        d for d in decks
        if any((d["bay"], d["row"]) == (bay, row) for bay, row, _ in HOLD_DECK_COMPARATORS)
    ]:
        if move["time_s"] is None:
            failures.append(f"{move['deck_or_hold']} {move['stow']} has no valid crane_controlled_s")

    depth_checks = []
    deepest = set()
    for row in sorted({h["row"] for h in holds}):
        ordered = sorted((h for h in holds if h["row"] == row), key=lambda h: h["tier"], reverse=True)
        deepest.add(ordered[-1]["stow"])
        for upper, lower in zip(ordered, ordered[1:]):
            increases = (
                upper["tier"] > lower["tier"]
                and numeric(upper["time_s"]) and numeric(lower["time_s"])
                and math.isfinite(upper["time_s"]) and math.isfinite(lower["time_s"])
                and lower["time_s"] > upper["time_s"]
            )
            depth_checks.append({
                "row": row,
                "upper_stow": upper["stow"],
                "upper_time_s": upper["time_s"],
                "lower_stow": lower["stow"],
                "lower_time_s": lower["time_s"],
                "increases": increases,
            })
            if not increases:
                failures.append(
                    f"hold time does not increase strictly with depth at row {row}: "
                    f"{upper['stow']}={upper['time_s']} s, {lower['stow']}={lower['time_s']} s"
                )

    comparisons = []
    for hold in holds:
        same_row = [d for d in decks if d["row"] == hold["row"] and d["bay"] == hold["bay"]]
        is_deepest = hold["stow"] in deepest
        slower = bool(same_row) and numeric(hold["time_s"]) and all(
            numeric(d["time_s"]) and hold["time_s"] > d["time_s"] + HOLD_TIME_TOLERANCE_S
            for d in same_row
        )
        comparisons.append({
            "hold_stow": hold["stow"],
            "row": hold["row"],
            "hold_time_s": hold["time_s"],
            "deck_times_s": [
                {"stow": d["stow"], "time_s": d["time_s"]} for d in same_row
            ],
            "deepest": is_deepest,
            "slower_than_deck": slower,
        })
        if is_deepest:
            if not same_row:
                failures.append(f"deepest hold {hold['stow']} has no deck container at row {hold['row']}")
            elif not slower:
                failures.append(f"deepest hold {hold['stow']} is not slower than deck at row {hold['row']}")

    ideals = []
    for hold in holds:
        computed = (
            hold["ideal_source"] == "computed"
            and not hold["fallback_warning"]
            and numeric(hold["t_ideal_s"])
            and math.isfinite(hold["t_ideal_s"])
            and hold["t_ideal_s"] > 0
        )
        performance_ok = (
            isinstance(hold["p"], (int, float))
            and not isinstance(hold["p"], bool)
            and abs(float(hold["p"]) - 1.0) <= HOLD_PERFORMANCE_TOLERANCE
        )
        ideals.append({
            "stow": hold["stow"],
            "t_ideal_s": hold["t_ideal_s"],
            "t_actual_s": hold["t_actual_s"],
            "p": hold["p"],
            "ideal_source": hold["ideal_source"],
            "fallback_warning": hold["fallback_warning"],
            "computed": computed,
            "performance_ok": performance_ok,
        })
        if not computed:
            failures.append(f"hold {hold['stow']} ideal is not computed")
        if not performance_ok:
            failures.append(f"hold {hold['stow']} performance {hold['p']} is not about 1.0")
        if hold["ideal_source"] == "fallback":
            failures.append(f"hold {hold['stow']} used the 60 s fallback")

    valid_totals = bool(holds)
    for hold in holds:
        if not _positive_time(hold["t_actual_s"]):
            failures.append(f"hold {hold['stow']} actual time {hold['t_actual_s']} is not finite and positive")
            valid_totals = False
        if not _positive_time(hold["t_ideal_s"]):
            valid_totals = False
    hold_performance = None
    if valid_totals:
        ideal_sum = sum(float(m["t_ideal_s"]) for m in holds)
        actual_sum = sum(float(m["t_actual_s"]) for m in holds)
        if math.isfinite(ideal_sum) and math.isfinite(actual_sum) and actual_sum > 0:
            ratio = ideal_sum / actual_sum
            if math.isfinite(ratio):
                hold_performance = round(ratio, 4)
    if hold_performance is None or not math.isfinite(hold_performance) or abs(hold_performance - 1.0) > HOLD_PERFORMANCE_TOLERANCE:
        failures.append(f"hold QC performance {hold_performance} is not about 1.0")

    return {
        "ok": not failures,
        "failures": failures,
        "hold_moves": holds,
        "deck_moves": decks,
        "hold_times_vary": varies,
        "depth_checks": depth_checks,
        "comparisons": comparisons,
        "ideals": ideals,
        "hold_performance": hold_performance,
        "time_basis": "crane_controlled_s",
    }


def slot_code(move: dict):
    if move.get("destination_position_code"):
        return str(move["destination_position_code"])
    slot = move.get("slot")
    if isinstance(slot, dict) and slot:
        return ".".join(str(slot.get(k)) for k in ("block", "bay_label", "row", "tier"))
    if slot:
        return str(slot)
    return None


def summarize(kpis: list[dict], orders: list[dict] | None = None) -> dict:
    cranes: dict = {}
    per_move = []
    containers = {o.get("order_id"): o.get("container_number") for o in (orders or [])}
    for k in kpis:
        # QC moves have no slot of their own; use the yard slot of the RTG move
        # that delivered the same order.
        rtg_slots = {}
        for move in k.get("rtg_moves") or []:
            code = slot_code(move)
            if code is not None and move.get("order_id") is not None:
                rtg_slots[move["order_id"]] = code
        for kind in ("qc", "rtg"):
            for move in k.get(f"{kind}_moves") or []:
                name = str(move.get("crane") or move.get("che_id"))
                cranes.setdefault(name, {"kind": kind, "moves": []})["moves"].append(move)
                code = slot_code(move) or rtg_slots.get(move.get("order_id"))
                container = containers.get(move.get("order_id"))
                if not container:
                    raise RunError(
                        f"cannot build a stable key for {kind} move on {name}: "
                        f"no container number for order {move.get('order_id')}"
                    )
                actual, wait = move.get("t_actual_s"), move.get("wait_s")
                motion = None
                if kind == "rtg" and numeric(actual) and numeric(wait):
                    motion = round(float(actual) - float(wait), 3)
                per_move.append({
                    "match_key": f"{name}|{container}|{kind}",
                    "kind": kind,
                    "crane": name,
                    "order_id": move.get("order_id"),
                    "leg_id": move.get("leg_id"),
                    "container_number": container,
                    "slot": code,
                    "excluded": bool(move.get("excluded")),
                    "ideal_s": move.get("t_ideal_s"),
                    "motion_s": motion,
                    "actual_informational_s": actual,
                    "wait_informational_s": wait,
                })

    counts = set()
    for m in per_move:
        if m["match_key"] in counts:
            raise RunError(f"duplicate move match key: {m['match_key']}")
        counts.add(m["match_key"])
    per_move.sort(key=lambda m: (0 if m["kind"] == "qc" else 1, m["crane"], m["match_key"]))

    out = {
        "comparison": {
            "match_by": "match_key",
            "match_key_definition": "crane|container_number|kind, where kind is qc or rtg and container_number comes from orders.json by order_id.",
            "tolerance_s": 0.2,
            "fields": {"qc": ["ideal_s"], "rtg": ["ideal_s", "motion_s"]},
            "informational_fields": ["actual_informational_s", "wait_informational_s"],
            "motion_definition": "RTG actual time minus wait time; not recorded for QC.",
        },
        "cranes": {},
        "moves": per_move,
        "visits": [],
    }
    for name in sorted(cranes):
        moves = cranes[name]["moves"]
        scored = [m for m in moves if not m.get("excluded")]
        scored_rows = [m for m in per_move if m["crane"] == name and not m["excluded"]]
        crane = {
            "kind": cranes[name]["kind"],
            "moves": len(moves),
            "excluded": len(moves) - len(scored),
            "fallback": sum(1 for m in moves if m.get("fallback_warning")),
            "ideal_s": stats(m.get("t_ideal_s") for m in scored),
            "motion_s": stats(m["motion_s"] for m in scored_rows) if cranes[name]["kind"] == "rtg" else None,
            "actual_informational_s": stats(m.get("t_actual_s") for m in scored),
            "wait_informational_s": stats(m.get("wait_s") for m in moves),
            "wait_sum_informational_s": stats(m.get("wait_s") for m in moves)["sum"],
            "positioning_s": stats(m.get("positioning_s") for m in scored),
        }
        out["cranes"][name] = crane
    for k in kpis:
        out["visits"].append({
            "meta": k.get("meta"),
            "qc_moves": len(k.get("qc_moves") or []),
            "rtg_moves": len(k.get("rtg_moves") or []),
            "qc_oee": k.get("qc_oee"),
            "rtg_oee": k.get("rtg_oee"),
        })
    return out


def verify_kpis(scenario: str, kpis: list[dict], epoch: str, profile: str) -> None:
    for k in kpis:
        km = k.get("meta") or {}
        if km.get("reset_epoch") != epoch:
            raise RunError(f"{scenario}: KPI reset_epoch {km.get('reset_epoch')} != {epoch}")
        if km.get("timing_profile") != profile:
            raise RunError(f"{scenario}: KPI timing_profile {km.get('timing_profile')} != {profile}")


def verify_session(scenario: str, session: dict, args) -> None:
    scale = session.get("time_scale")
    seed = session.get("seed")
    if (session.get("timing_profile") != args.profile
            or scale is None
            or not math.isclose(float(scale), args.time_scale, rel_tol=0.0, abs_tol=1e-6)
            or seed is None
            or int(seed) != args.seed):
        raise RunError(f"{scenario}: simulation session settings do not match requested settings: {session}")


def required_spreader_cranes(summary: dict) -> list[str]:
    """Require spreader samples for every crane that has KPI moves in this run."""
    return sorted(summary["cranes"])


# Copies of the simulator defaults of SimTiming.qc_cycle_bounds, published as
# NBIRTH Sim/Timing/QcCycleMaxS. Sources:
# clients/godot-open-terminal/source/headless/SimTiming.gd (qc_cycle_bounds)
# and the documented defaults in apps/terminal-oes/docs/UNS_CONTRACT.md and
# contracts/README.md (realistic 132 s, fast 4 s). No test checks that these
# copies stay in sync with the simulator.
# OES does not store the published value, and the timeout is validated before the
# stack starts, so these profile defaults are the reliable source. A published
# value, when a caller has one, is used if it is larger.
QC_CYCLE_MAX_S = {"realistic": 132, "fast": 4}
# Extra simulated seconds per box above the reference cycle bound, as a margin
# for truck waits. It is not a guarantee for every slot or lift speed:
# QcCycleMaxS is a reference over five representative moves, and slower
# configured lift speeds raise the published value, which this harness does not
# read. The seeded default scenarios are covered. The longest observed deck
# cycle on import_100_v1 was 104.1 s, below 132 s.
QC_CYCLE_SLACK_S = 10
# Previous per-box allowances, kept as a floor so a profile never gets a
# shorter timeout than before. Fast crane cycles are short, but truck speed
# does not depend on the timing profile.
PREVIOUS_PER_BOX_S = {"realistic": 70, "fast": 35}


def qc_cycle_max_s(profile: str, published=None) -> float:
    fallback = QC_CYCLE_MAX_S.get(profile, QC_CYCLE_MAX_S["realistic"])
    if published is None:
        return fallback
    try:
        value = float(published)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(value) or value <= 0:
        return fallback
    return max(fallback, value)


def scenario_timeout(args, count: int, published_qc_cycle_max_s=None) -> int:
    if args.timeout:
        return args.timeout
    # Completion timeout: (QC cycle maximum + slack) per box, plus the existing
    # 60 simulated seconds and 300 wall seconds of start-up slack.
    qc_per_box = qc_cycle_max_s(args.profile, published_qc_cycle_max_s) + QC_CYCLE_SLACK_S
    previous_per_box = PREVIOUS_PER_BOX_S.get(args.profile, PREVIOUS_PER_BOX_S["realistic"])
    per_box = max(previous_per_box, qc_per_box)
    sim = count * per_box + 60
    return int(sim / args.time_scale + 300)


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
        span = (end - start) / 1000 if numeric(start) and numeric(end) else None
        lines.append(
            f"- Visit {m.get('carrier_visit_id')}: {v['qc_moves']} QC moves, {v['rtg_moves']} RTG moves, "
            f"sim time {fmt(span)} s."
        )
    lines += [
        "",
        "Comparison rule: compare ideal time and RTG motion time (RTG actual time minus wait time) "
        "for each matched move within ±0.2 s. Actual time and wait time are informational. "
        "Match key: crane|container_number|kind (kind is qc or rtg).",
        "",
        "| Crane | Moves | Excluded | Ideal min s | Ideal median s | Ideal mean s | Ideal max s | Ideal sum s "
        "| RTG motion min s | RTG motion median s | RTG motion mean s | RTG motion max s | RTG motion sum s |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, c in summary["cranes"].items():
        i = c["ideal_s"]
        mo = c["motion_s"] or {}
        lines.append(
            f"| {name} | {c['moves']} | {c['excluded']} | "
            + " | ".join(fmt(i.get(f)) for f in ("min", "median", "mean", "max", "sum")) + " | "
            + " | ".join(fmt(mo.get(f)) for f in ("min", "median", "mean", "max", "sum")) + " |"
        )
    lines += [
        "",
        "| Crane | Actual min s (informational) | Actual median s (informational) | Actual mean s (informational) "
        "| Actual max s (informational) | Actual sum s (informational) | Wait sum s (informational) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, c in summary["cranes"].items():
        a = c["actual_informational_s"]
        lines.append(
            f"| {name} | " + " | ".join(fmt(a.get(f)) for f in ("min", "median", "mean", "max", "sum"))
            + f" | {fmt(c['wait_sum_informational_s'])} |"
        )
    lines += [
        "",
        f"### {meta['scenario']}: moves",
        "",
        "| Match key | Ideal s | RTG motion s | Actual s (informational) | Wait s (informational) | Excluded |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for m in summary["moves"]:
        lines.append(
            f"| {m['match_key']} | {fmt(m['ideal_s'])} | {fmt(m['motion_s'])} | "
            f"{fmt(m['actual_informational_s'])} | {fmt(m['wait_informational_s'])} | "
            f"{'yes' if m['excluded'] else 'no'} |"
        )
    hold = summary.get("hold_coverage")
    if hold:
        lines += [
            "",
            f"### {meta['scenario']}: hold coverage",
            "",
            f"Hold performance {hold.get('hold_performance')}, hold times vary: {hold.get('hold_times_vary')}, ok: {hold.get('ok')}.",
            f"Time basis: {hold.get('time_basis')}.",
            "",
            "| Hold stow | Row | Hold time s | Deck times at same row | Deepest hold tier | Slower than deck (required only for deepest) | Ideal s | p | Ideal source |",
            "| --- | ---: | ---: | --- | --- | --- | ---: | ---: | --- |",
        ]
        ideals = {item["stow"]: item for item in hold.get("ideals") or []}
        for row in hold.get("comparisons") or []:
            ideal = ideals.get(row["hold_stow"]) or {}
            decks = ", ".join(f"{d['stow']}={fmt(d['time_s'])}" for d in row.get("deck_times_s") or [])
            lines.append(
                f"| {row['hold_stow']} | {row['row']} | {fmt(row['hold_time_s'])} | {decks} | "
                f"{'yes' if row.get('deepest') else 'no'} | {'yes' if row['slower_than_deck'] else 'no'} | {fmt(ideal.get('t_ideal_s'))} | "
                f"{fmt(ideal.get('p'))} | {ideal.get('ideal_source')} |"
            )
        if hold.get("depth_checks"):
            lines.append("")
        for check in hold.get("depth_checks") or []:
            result = "yes" if check["increases"] else "no"
            lines.append(
                f"- Row {check['row']}: {check['upper_stow']}={fmt(check['upper_time_s'])} s, "
                f"deeper {check['lower_stow']}={fmt(check['lower_time_s'])} s; strictly increases: {result}."
            )
        if hold.get("failures"):
            lines += ["", "Failures: " + "; ".join(hold["failures"])]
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
    p.add_argument("--scenarios", choices=("all", "original"), default="all",
                   help="all = both original scenarios and the hold scenario (default); "
                        "original = only import_100_v1 and import_v1")
    p.add_argument("--validate-only", action="store_true")
    args = p.parse_args(argv)
    if not (0.01 <= args.time_scale <= 100):
        p.error("time scale must be between 0.01 and 100")
    if args.seed < 0:
        p.error("seed must be a non-negative integer")
    if args.timeout < 0 or args.timeout > MAX_SCENARIO_TIMEOUT_S:
        p.error(f"timeout must be between 0 and {MAX_SCENARIO_TIMEOUT_S} seconds per scenario")
    selected, _ = select_scenarios(args)
    # The workflow validates before checking out the measured ref, so validation
    # counts every scenario that the profile and --scenarios would run.
    for scenario, count in selected:
        timeout = scenario_timeout(args, count)
        if timeout > MAX_SCENARIO_TIMEOUT_S:
            p.error(
                f"derived timeout for {scenario} is {timeout} seconds, above the "
                f"{MAX_SCENARIO_TIMEOUT_S}-second limit per scenario; use a higher time scale "
                f"or set an explicit timeout of at most {MAX_SCENARIO_TIMEOUT_S} seconds"
            )
    timeouts = [(scenario, scenario_timeout(args, count)) for scenario, count in selected]
    total = sum(timeout for _, timeout in timeouts)
    if total > COMPLETION_BUDGET_S:
        details = ", ".join(f"{scenario}={timeout}s" for scenario, timeout in timeouts)
        p.error(
            f"completion timeouts total {total} seconds ({details}), above the "
            f"{COMPLETION_BUDGET_S}-second budget: the job limit is {JOB_TIMEOUT_S} seconds "
            f"minus {JOB_OVERHEAD_S} seconds for startup and cleanup. "
            f"Use --timeout of at most {min(MAX_SCENARIO_TIMEOUT_S, COMPLETION_BUDGET_S // max(1, len(selected)))} seconds "
            f"for these {len(selected)} scenarios, leave --timeout at 0 for derived timeouts, "
            f"or increase the time scale"
        )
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
