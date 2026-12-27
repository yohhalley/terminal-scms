#!/usr/bin/env python3
"""Run a CI test command and enforce its per-suite skip baseline (D-147).

Usage:
    python .github/scripts/check-skip-baseline.py --suite <suite-id> -- <command...>

Behavior:
- Streams the child process output live while capturing it for summary parsing.
- Preserves the child process's exact non-zero exit code on failure.
- Parses only the runner's final summary line (never fooled by "skipped" in logs).
- Fails loudly if the summary line cannot be found or if skipped > max_skipped.
- Emits a ::notice:: if skipped < max_skipped so baselines can be tightened.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Sequence

DEFAULT_BASELINES = Path(__file__).resolve().parent / "skip-baselines.json"
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

UNITTEST_RAN_RE = re.compile(r"^Ran\s+(\d+)\s+tests?\s+in\s+[\d.]+s\s*$")
UNITTEST_STATUS_RE = re.compile(r"^(OK|FAILED)(?:\s*\(([^)]+)\))?\s*$")

NODE_TESTS_RE = re.compile(r"^(?:#|ℹ)\s+tests\s+(\d+)\s*$")
NODE_SKIPPED_RE = re.compile(r"^(?:#|ℹ)\s+skipped\s+(\d+)\s*$")

VITEST_TESTS_RE = re.compile(r"^\s*Tests\s+(.+?)\s*\((\d+)\)\s*$")
VITEST_SKIPPED_RE = re.compile(r"(?:^|\|\s*)(\d+)\s+skipped\b")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def parse_python_unittest(output: str) -> tuple[int, int]:
    """Return (total_tests, skipped_count) from Python unittest / Django test output."""
    lines = [strip_ansi(line).rstrip("\r") for line in output.splitlines()]
    ran_idx = None
    total_tests = 0
    for idx in range(len(lines) - 1, -1, -1):
        m = UNITTEST_RAN_RE.match(lines[idx].strip())
        if m:
            ran_idx = idx
            total_tests = int(m.group(1))
            break
    if ran_idx is None:
        raise ValueError("Could not find python-unittest 'Ran N tests in ...s' summary line")

    status_match = None
    for idx in range(ran_idx + 1, len(lines)):
        stripped = lines[idx].strip()
        if not stripped:
            continue
        status_match = UNITTEST_STATUS_RE.match(stripped)
        break
    if status_match is None:
        raise ValueError("Could not find python-unittest 'OK' / 'FAILED' status line after 'Ran N tests'")

    details = status_match.group(2) or ""
    skipped = 0
    for part in details.split(","):
        part = part.strip()
        if part.startswith("skipped="):
            skipped = int(part.split("=", 1)[1].strip())
    return total_tests, skipped


def parse_node_test(output: str) -> tuple[int, int]:
    """Return (total_tests, skipped_count) from 'node --test' output (TAP or spec)."""
    lines = [strip_ansi(line).strip() for line in output.splitlines()]
    total_tests = None
    skipped = None
    for line in reversed(lines):
        if skipped is None:
            m_skip = NODE_SKIPPED_RE.match(line)
            if m_skip:
                skipped = int(m_skip.group(1))
                continue
        if total_tests is None:
            m_tests = NODE_TESTS_RE.match(line)
            if m_tests:
                total_tests = int(m_tests.group(1))
        if total_tests is not None and skipped is not None:
            break
    if total_tests is None or skipped is None:
        raise ValueError("Could not find node --test '# tests' / '# skipped' summary lines")
    return total_tests, skipped


def parse_vitest(output: str) -> tuple[int, int]:
    """Return (total_tests, skipped_count) from Vitest output."""
    lines = [strip_ansi(line).rstrip("\r") for line in output.splitlines()]
    for line in reversed(lines):
        m = VITEST_TESTS_RE.match(line)
        if m:
            body = m.group(1)
            total_tests = int(m.group(2))
            m_skip = VITEST_SKIPPED_RE.search(body)
            skipped = int(m_skip.group(1)) if m_skip else 0
            return total_tests, skipped
    raise ValueError("Could not find Vitest 'Tests ... (N)' summary line")


PARSERS = {
    "python-unittest": parse_python_unittest,
    "node-test": parse_node_test,
    "vitest": parse_vitest,
}


def load_suite_config(baselines_path: Path, suite: str) -> dict:
    data = json.loads(baselines_path.read_text(encoding="utf-8"))
    suites = data.get("suites")
    if not isinstance(suites, dict) or suite not in suites:
        raise KeyError(f"Unknown suite {suite!r} in {baselines_path}")
    cfg = suites[suite]
    if cfg.get("runner") not in PARSERS:
        raise ValueError(f"Unsupported runner {cfg.get('runner')!r} for suite {suite!r}")
    if not isinstance(cfg.get("max_skipped"), int) or cfg["max_skipped"] < 0:
        raise ValueError(f"Invalid max_skipped {cfg.get('max_skipped')!r} for suite {suite!r}")
    return cfg


def check_output(suite: str, runner: str, max_skipped: int, output: str) -> int:
    """Validate output against baseline. Returns 0 on pass, 1 on failure."""
    parser = PARSERS[runner]
    try:
        total_tests, actual_skipped = parser(output)
    except ValueError as exc:
        print(f"::error::[skip-guard] {suite}: {exc}", flush=True)
        return 1

    if total_tests <= 0:
        print(f"::error::[skip-guard] {suite}: parsed total_tests={total_tests} (must be > 0)", flush=True)
        return 1

    if actual_skipped > max_skipped:
        print(
            f"::error::[skip-guard] {suite}: skipped={actual_skipped} exceeds baseline max_skipped={max_skipped} "
            f"(total={total_tests}). Fix the unexpected skip or justify updating .github/scripts/skip-baselines.json.",
            flush=True,
        )
        return 1

    if actual_skipped < max_skipped:
        print(
            f"::notice::[skip-guard] {suite}: skipped={actual_skipped} is below baseline max_skipped={max_skipped} "
            f"(total={total_tests}); consider tightening .github/scripts/skip-baselines.json.",
            flush=True,
        )

    print(
        f"[skip-guard] {suite}: tests={total_tests}, skipped={actual_skipped} (baseline max={max_skipped}) -> OK",
        flush=True,
    )
    return 0


def run_command(command: Sequence[str]) -> tuple[int, str]:
    proc = subprocess.Popen(
        list(command),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    captured: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        captured.append(line)
    proc.wait()
    return proc.returncode, "".join(captured)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Enforce per-suite CI skip baselines (D-147).")
    parser.add_argument("--suite", required=True, help="Suite key in skip-baselines.json")
    parser.add_argument(
        "--baselines",
        type=Path,
        default=DEFAULT_BASELINES,
        help="Path to skip-baselines.json",
    )
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Command to execute (after --)")
    args = parser.parse_args(argv)

    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("::error::[skip-guard] No command specified after '--'", file=sys.stderr)
        return 2

    try:
        cfg = load_suite_config(args.baselines, args.suite)
    except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
        print(f"::error::[skip-guard] Configuration error: {exc}", file=sys.stderr)
        return 2

    rc, output = run_command(cmd)
    if rc != 0:
        return rc

    return check_output(args.suite, cfg["runner"], cfg["max_skipped"], output)


if __name__ == "__main__":
    raise SystemExit(main())
