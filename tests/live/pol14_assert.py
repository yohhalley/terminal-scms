#!/usr/bin/env python3
"""POL-14 (b): assert a live compose 10-box auto run, or a checkpoint bench.

Pure standard library, so it runs on the testing server's host Python and in
the unit tests (``tests/live/test_pol14_assert.py``) without Docker.

Live mode (called by ``tests/live/pol14_live.sh``)::

    pol14_assert.py live --collect collect.json --runner-log runner.log \
        --profile realistic --containers 10 --time-scale 1 --wall-s 702 \
        --stats-start-index 3 --report-dir pol14-report/realistic

``collect.json`` is the ``POL14_JSON`` line of ``oes_probe.py`` (action
``collect``). ``runner.log`` is ``docker compose logs simulator-runner``; the
simulator prints a cumulative ``HEADLESS checkpoint stats: ...`` line every 60 s
of sim time (HeadlessSimulator.CHECKPOINT_STATS_LOG_MS). ``--stats-start-index``
is how many such lines existed before auto-dispatch was switched on, so the
checkpoint figures are the delta over the run window.

Bench mode (``make pol14-checkpoint-bench``)::

    pol14_assert.py bench --bench-log bench.log [--report-dir DIR]

reads the ``POL14_BENCH {json}`` line of tests/perf/bench_checkpoint_d102.gd.

Exit code 0 only when every check passed. Writes ``report.json`` and
``report.md`` to ``--report-dir`` when given.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

# HeadlessSimulator.gd SIM_TIME_CHECKPOINT_MS and the default fixed step.
SIM_TIME_CHECKPOINT_MS = 1000
FIXED_STEP_MS = 100
# Spec 5b: wall-clock checkpoint cost under 5 % of sim time at TIME_SCALE=1.
MAX_CHECKPOINT_COST_PCT = 5.0
# D-102 / POL-14-sim-bounds: realistic T = N*60 + 60 s of sim time (QC and RTG
# cycles 60 s), plus a per-box OES/latency allowance (a harness default, not a
# product decision; override with --per-box-allowance-s).
REALISTIC_CYCLE_S = 60.0
REALISTIC_TAIL_S = 60.0
DEFAULT_PER_BOX_ALLOWANCE_S = 10.0
# Write-ahead: about one write per published result or accepted command plus
# the 1 s cadence. The bound allows two writes per result (DCMD flushes, skip
# batches) plus slack; the pre-#103 scheme wrote ~2.5x the throttled count
# (2122 vs 839 on the D-102 realistic run), well over it.
WRITES_PER_RESULT = 2
WRITES_SLACK = 10
TRUCKS = ("TT01", "TT02")
ORDER_COMPLETE = "complete"
OPERATION_COMPLETE = "complete"
HANDOFF_TRANSFERRED = "transferred"
HANDOFF_EXCEPTION = "exception"

JSON_MARKER = "POL14_JSON "
BENCH_MARKER = "POL14_BENCH "
STATS_RE = re.compile(
    r"HEADLESS checkpoint stats: sim_ms=(?P<sim_ms>\d+) writes=(?P<writes>\d+) "
    r"periodic=(?P<periodic>\d+) max_gap_ms=(?P<max_gap_ms>\d+) wall_us=(?P<wall_us>\d+) "
    r"last_chars=(?P<last_chars>\d+) chars_total=(?P<chars_total>\d+)"
)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    info_only: bool = False


@dataclass
class Report:
    mode: str
    checks: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)

    def add(self, name, ok, detail, info_only=False):
        self.checks.append(Check(name, bool(ok), detail, info_only))

    @property
    def passed(self) -> bool:
        return all(c.ok for c in self.checks if not c.info_only)

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "verdict": "PASS" if self.passed else "FAIL",
            "checks": [asdict(c) for c in self.checks],
            "metrics": self.metrics,
            "notes": self.notes,
        }


def extract_marked_json(text: str, marker: str = JSON_MARKER) -> dict:
    """The last ``<marker>{json}`` line in ``text`` (the probes print one)."""
    found = None
    for line in text.splitlines():
        index = line.find(marker)
        if index >= 0:
            found = line[index + len(marker):].strip()
    if found is None:
        raise ValueError(f"no {marker.strip()} line found")
    value = json.loads(found)
    if not isinstance(value, dict):
        raise ValueError(f"{marker.strip()} is not a JSON object")
    return value


def parse_checkpoint_stats(log_text: str) -> list[dict]:
    """Every ``HEADLESS checkpoint stats`` line, in log order (compose prefixes ok)."""
    rows = []
    for line in log_text.splitlines():
        match = STATS_RE.search(line)
        if match:
            rows.append({key: int(value) for key, value in match.groupdict().items()})
    return rows


def checkpoint_window(stats: list[dict], start_index: int) -> dict | None:
    """Delta between the last line before the run and the last line overall.

    ``start_index`` = number of stats lines seen before auto-dispatch was
    switched on. Lines are cumulative per Godot process; a counter that goes
    down means the simulator restarted inside the window, and the window then
    starts at that restart (from zero).
    """
    if not stats or start_index >= len(stats):
        return None
    end = stats[-1]
    base = stats[start_index - 1] if start_index > 0 else None
    restarted = False
    for index in range(max(start_index, 1), len(stats)):
        row, previous = stats[index], stats[index - 1]
        if row["writes"] < previous["writes"] or row["sim_ms"] < previous["sim_ms"]:
            restarted = True
            base = None
    zero = {"sim_ms": 0, "writes": 0, "periodic": 0, "wall_us": 0, "chars_total": 0}
    base = base or zero
    sim_ms = end["sim_ms"] - base["sim_ms"]
    return {
        "sim_ms": sim_ms,
        "writes": end["writes"] - base["writes"],
        "periodic_writes": end["periodic"] - base["periodic"],
        "wall_us": end["wall_us"] - base["wall_us"],
        "chars_total": end["chars_total"] - base["chars_total"],
        "max_gap_ms": end["max_gap_ms"],
        "last_chars": end["last_chars"],
        "restarted": restarted,
        "lines": len(stats) - start_index,
    }


def cost_pct(wall_us: float, sim_ms: float) -> float | None:
    if sim_ms <= 0:
        return None
    return 100.0 * (wall_us / 1000.0) / sim_ms


def realistic_bound_s(containers: int, per_box_allowance_s: float) -> float:
    return containers * REALISTIC_CYCLE_S + REALISTIC_TAIL_S + containers * per_box_allowance_s


def add_checkpoint_checks(report: Report, window: dict | None, *, time_scale: float,
                          results: int | None, max_cost_pct: float) -> None:
    if window is None:
        report.add("checkpoint stats present", False,
                   "no 'HEADLESS checkpoint stats' line in the run window of the runner log "
                   "(simulator image older than POL-14 (b), or the run ended before the next 60 s line)")
        return
    sim_s = window["sim_ms"] / 1000.0
    pct = cost_pct(window["wall_us"], window["sim_ms"])
    per_s = window["writes"] / sim_s if sim_s > 0 else None
    report.metrics["checkpoint"] = dict(window, cost_pct=pct, writes_per_sim_s=per_s)
    report.add("checkpoint stats present", True,
               f"{window['lines']} stats line(s) in the window; window {sim_s:.1f} s sim"
               + ("; simulator restarted inside the window" if window["restarted"] else ""))
    gap_limit = SIM_TIME_CHECKPOINT_MS + FIXED_STEP_MS
    report.add("checkpoint cadence (1 s)", window["max_gap_ms"] <= gap_limit,
               f"longest sim gap between writes {window['max_gap_ms']} ms (limit {gap_limit} ms = "
               f"SIM_TIME_CHECKPOINT_MS {SIM_TIME_CHECKPOINT_MS} + one {FIXED_STEP_MS} ms step)")
    if results is not None and sim_s > 0:
        limit = int(sim_s) + WRITES_PER_RESULT * results + WRITES_SLACK
        report.add("checkpoint writes coalesced", window["writes"] <= limit,
                   f"{window['writes']} writes ({window['periodic_writes']} periodic) in {sim_s:.1f} s sim with "
                   f"{results} results; limit sim seconds + {WRITES_PER_RESULT} x results + {WRITES_SLACK} = {limit}")
    if pct is None:
        report.add("checkpoint cost < %.0f %% of sim time" % max_cost_pct, False, "no sim time in the window")
        return
    detail = (f"{window['wall_us'] / 1000.0:.1f} ms wall in checkpoint writes over {sim_s:.1f} s sim "
              f"= {pct:.3f} % (limit {max_cost_pct} %)")
    if abs(time_scale - 1.0) < 1e-9:
        report.add("checkpoint cost < %.0f %% of sim time (x1)" % max_cost_pct, pct < max_cost_pct, detail)
    else:
        report.add("checkpoint cost < %.0f %% of sim time (x1)" % max_cost_pct, pct < max_cost_pct,
                   detail + f"; TIME_SCALE={time_scale:g}, so this is info only (the 5 % target is at x1)",
                   info_only=True)


def evaluate_live(collect: dict, stats: list[dict], *, profile: str, containers: int,
                  time_scale: float, wall_s: float | None, stats_start_index: int = 0,
                  per_box_allowance_s: float = DEFAULT_PER_BOX_ALLOWANCE_S,
                  max_cost_pct: float = MAX_CHECKPOINT_COST_PCT) -> Report:
    report = Report(mode="live")
    report.metrics.update(profile=profile, containers=containers, time_scale=time_scale, wall_s=wall_s)
    if not collect.get("ok"):
        report.add("OES probe", False, str(collect.get("error", "probe failed")))
        return report
    session = collect.get("session") or {}
    auto = collect.get("auto_dispatch") or {}
    orders = collect.get("orders") or []
    receipts = collect.get("receipts") or {}
    handoffs = collect.get("handoffs") or {}
    report.metrics["session"] = session

    report.add("session timing profile", session.get("timing_profile") == profile,
               f"session reports {session.get('timing_profile')!r}, expected {profile!r}")
    scale = session.get("time_scale")
    report.add("session time scale", scale is not None and abs(float(scale) - time_scale) < 1e-6,
               f"session time_scale {scale}, expected {time_scale:g}")

    statuses = [o.get("status") for o in orders]
    complete = sum(1 for s in statuses if s == ORDER_COMPLETE)
    report.metrics["orders_complete"] = complete
    report.add(f"{containers} orders complete", len(orders) == containers and complete == containers,
               f"{complete}/{len(orders)} OES orders complete (expected {containers}/{containers}); statuses {sorted(set(statuses))}")
    report.add("auto-dispatch counts", auto.get("completed_orders") == containers
               and not auto.get("failed_orders") and not auto.get("cancelled_orders")
               and not auto.get("remaining_orders") and not auto.get("active_orders"),
               "completed %s, failed %s, cancelled %s, remaining %s, active %s, state %s" % (
                   auto.get("completed_orders"), auto.get("failed_orders"), auto.get("cancelled_orders"),
                   auto.get("remaining_orders"), auto.get("active_orders"), auto.get("state")))
    rejected = auto.get("dispatch_rejected_orders") or 0
    report.add("dispatch rejections (equipment not ready)", rejected == 0,
               f"{rejected} order(s) with a dispatch rejection (retried by auto-dispatch)", info_only=True)

    bad = receipts.get("bad") or []
    report.add("no failed / handoff_timed_out / che_busy / skip results", not bad,
               "none" if not bad else f"{len(bad)} bad result(s): " + ", ".join(
                   f"{b.get('event')}/{b.get('reason') or '-'}" for b in bad[:10]))

    transferred = int(handoffs.get(HANDOFF_TRANSFERRED, 0))
    exceptions = int(handoffs.get(HANDOFF_EXCEPTION, 0))
    report.add("H1 and H2 transferred for every box", transferred == 2 * containers and exceptions == 0,
               f"hand-offs {handoffs} (expected {2 * containers} transferred, 0 exception)")

    per_equipment: dict[str, int] = {}
    unfinished, skipped = [], []
    for order in orders:
        for operation in order.get("operations") or []:
            name = operation.get("equipment")
            if name:
                per_equipment[name] = per_equipment.get(name, 0) + 1
            if operation.get("status") != OPERATION_COMPLETE:
                unfinished.append(f"{order.get('tos_order_id')}#{operation.get('sequence')}={operation.get('status')}")
            if operation.get("skipped_step"):
                skipped.append(f"{order.get('tos_order_id')}#{operation.get('sequence')}")
    report.metrics["legs_per_equipment"] = per_equipment
    trucks = {name: per_equipment.get(name, 0) for name in TRUCKS}
    both = all(count > 0 for count in trucks.values())
    if containers >= 2:
        report.add("both trucks used", both, f"TT legs {trucks}")
    else:
        report.add(
            "both trucks used", True,
            f"N={containers}: TT legs {trucks} (both trucks required only when N ≥ 2)",
            info_only=True,
        )
    report.add("every leg complete, none skipped", not unfinished and not skipped,
               "all legs complete" if not unfinished and not skipped
               else f"unfinished {unfinished[:10]}, skipped {skipped[:10]}")

    first, last = receipts.get("first_sim_ms"), receipts.get("last_completed_sim_ms")
    sim_span_s = (last - first) / 1000.0 if first is not None and last is not None else None
    report.metrics["sim_span_s"] = sim_span_s
    if wall_s is not None:
        report.metrics["wall_per_sim"] = (wall_s / sim_span_s) if sim_span_s else None
    if sim_span_s is None:
        report.add("run duration", False, "no result receipts with sim time")
    elif profile == "realistic":
        bound = realistic_bound_s(containers, per_box_allowance_s)
        report.add("realistic duration within bound", sim_span_s <= bound,
                   f"{sim_span_s:.1f} s sim, first result to last completed (bound N*60+60 + N*{per_box_allowance_s:g} s "
                   f"allowance = {bound:.0f} s; D-102 figure {containers * REALISTIC_CYCLE_S + REALISTIC_TAIL_S:.0f} s)"
                   + (f"; wall {wall_s:.1f} s" if wall_s is not None else ""))
    else:
        report.add(f"{profile} duration recorded", True,
                   f"{sim_span_s:.1f} s sim, first result to last completed (no ops meaning, D-039)"
                   + (f"; wall {wall_s:.1f} s" if wall_s is not None else ""), info_only=True)

    add_checkpoint_checks(report, checkpoint_window(stats, stats_start_index), time_scale=time_scale,
                          results=receipts.get("total"), max_cost_pct=max_cost_pct)
    return report


def evaluate_bench(bench: dict, max_cost_pct: float = MAX_CHECKPOINT_COST_PCT) -> Report:
    report = Report(mode="bench")
    report.metrics.update(bench)
    report.add("bench run 10/10 clean", bool(bench.get("all_done")) and bench.get("bad") == 0 and bench.get("boxes") == 10,
               f"all_done {bench.get('all_done')}, boxes {bench.get('boxes')}, bad {bench.get('bad')}, per TT {bench.get('per_tt')}")
    report.add("SIM_TIME_CHECKPOINT_MS is 1000", bench.get("sim_checkpoint_ms") == SIM_TIME_CHECKPOINT_MS,
               f"HeadlessSimulator.SIM_TIME_CHECKPOINT_MS = {bench.get('sim_checkpoint_ms')}")
    window = {
        "sim_ms": int(bench.get("sim_ms", 0)), "writes": int(bench.get("writes", 0)),
        "periodic_writes": int(bench.get("periodic_writes", 0)), "wall_us": int(bench.get("checkpoint_wall_us", 0)),
        "chars_total": int(bench.get("chars_total", 0)), "max_gap_ms": int(bench.get("max_gap_ms", 0)),
        "last_chars": int(bench.get("last_chars", 0)), "restarted": False, "lines": 1,
    }
    add_checkpoint_checks(report, window, time_scale=1.0, results=bench.get("results"), max_cost_pct=max_cost_pct)
    if not bench.get("paced_x1"):
        report.notes.append("Unpaced: fixed steps run back to back. The per-write work is the same as at x1; "
                            "only the idle time between steps is missing.")
    return report


def render_markdown(report: Report, title: str) -> str:
    data = report.as_dict()
    lines = [f"# {title}", "", f"**Verdict: {data['verdict']}**", "", "| Check | Result | Detail |", "|---|---|---|"]
    for check in data["checks"]:
        result = "PASS" if check["ok"] else ("INFO" if check["info_only"] else "FAIL")
        if check["info_only"] and check["ok"]:
            result = "INFO"
        lines.append(f"| {check['name']} | {result} | {check['detail'].replace('|', '/')} |")
    checkpoint = report.metrics.get("checkpoint")
    lines += ["", "## Measurements", ""]
    for key in ("profile", "containers", "time_scale", "wall_s", "sim_span_s", "wall_per_sim",
                "orders_complete", "legs_per_equipment"):
        if key in report.metrics:
            lines.append(f"- {key}: {report.metrics[key]}")
    if checkpoint:
        lines.append(
            "- checkpoint: {writes} writes ({periodic_writes} periodic), {wall_us} us wall, {sim_ms} ms sim, "
            "max gap {max_gap_ms} ms, cost {pct}, last file {last_chars} chars".format(
                pct=("%.3f %%" % checkpoint["cost_pct"]) if checkpoint.get("cost_pct") is not None else "n/a",
                **checkpoint))
    for note in data["notes"]:
        lines.append(f"- note: {note}")
    return "\n".join(lines) + "\n"


def write_report(report: Report, report_dir: str | None, title: str) -> None:
    text = render_markdown(report, title)
    print(text)
    if report_dir:
        path = Path(report_dir)
        path.mkdir(parents=True, exist_ok=True)
        (path / "report.json").write_text(json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n")
        (path / "report.md").write_text(text)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    live = sub.add_parser("live", help="assert a live compose run")
    live.add_argument("--collect", required=True, help="file with the oes_probe.py collect output")
    live.add_argument("--runner-log", required=True, help="docker compose logs of simulator-runner")
    live.add_argument("--profile", required=True, choices=["fast", "realistic"])
    live.add_argument("--containers", type=int, default=10)
    live.add_argument("--time-scale", type=float, default=1.0)
    live.add_argument("--wall-s", type=float, default=None)
    live.add_argument("--stats-start-index", type=int, default=0)
    live.add_argument("--per-box-allowance-s", type=float, default=DEFAULT_PER_BOX_ALLOWANCE_S)
    live.add_argument("--max-cost-pct", type=float, default=MAX_CHECKPOINT_COST_PCT)
    live.add_argument("--report-dir", default="")
    bench = sub.add_parser("bench", help="assert a checkpoint bench run")
    bench.add_argument("--bench-log", required=True)
    bench.add_argument("--max-cost-pct", type=float, default=MAX_CHECKPOINT_COST_PCT)
    bench.add_argument("--report-dir", default="")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        if args.mode == "live":
            collect = extract_marked_json(Path(args.collect).read_text())
            stats = parse_checkpoint_stats(Path(args.runner_log).read_text(errors="replace"))
            report = evaluate_live(
                collect, stats, profile=args.profile, containers=args.containers,
                time_scale=args.time_scale, wall_s=args.wall_s, stats_start_index=args.stats_start_index,
                per_box_allowance_s=args.per_box_allowance_s, max_cost_pct=args.max_cost_pct,
            )
            title = f"POL-14 (b) live {args.profile} {args.containers}-box run"
        else:
            bench = extract_marked_json(Path(args.bench_log).read_text(errors="replace"), BENCH_MARKER)
            report = evaluate_bench(bench, max_cost_pct=args.max_cost_pct)
            title = "POL-14 (b) checkpoint bench ({}, {})".format(
                bench.get("profile"), "paced x1" if bench.get("paced_x1") else "unpaced")
    except (OSError, ValueError) as error:
        print(f"pol14_assert: {error}", file=sys.stderr)
        return 2
    write_report(report, args.report_dir or None, title)
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
