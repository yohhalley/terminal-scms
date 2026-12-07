# tests/live: POL-14 (b) live compose 10-box auto run

Spec: vault `Design/POL-14 10-box seed.md` §5b (Squirrel / GD). Not a PR gate:
the required check stays the 1-box `s1-slice` job in `.github/workflows/e2e.yml`.
Run it by hand (`make pol14-live`) on a Docker host, or from the manual
`POL-14 live 10-box run (manual)` workflow (`.github/workflows/pol14-live.yml`,
`workflow_dispatch` only).

| File | What |
|---|---|
| `pol14_live.sh` | The driver: reset with `CONTAINERS=10 SIM=1` and the asked timing profile, In Operation, Release all, Run scenario (auto-dispatch), wait, collect, assert. `DRY_RUN=1` prints the steps and runs nothing |
| `oes_probe.py` | Runs inside `terminal-oes` (`manage.py shell` on stdin): auto-dispatch status / switch, session, orders, result receipts, hand-offs. One `POL14_JSON` line out |
| `minitos_release_all.py` | Runs inside `minitos`: the "Run scenario (Release all)" service for V001 |
| `pol14_assert.py` | Pass/fail on the collected JSON and the simulator-runner log (also the headless bench, `bench` mode). Standard library only |
| `test_pol14_assert.py` | Unit tests incl. a dry run of `pol14_live.sh` against SYNTHETIC fixtures (`fixtures/`) |

The checkpoint figures come from a line the simulator prints every 60 s of sim
time (and on exit), added in this PR:

```
HEADLESS checkpoint stats: sim_ms=<n> writes=<n> periodic=<n> max_gap_ms=<n> wall_us=<n> last_chars=<n> chars_total=<n>
```

Cumulative per Godot process. The harness takes the delta from the last line
before auto-dispatch is switched on to the first line after the run ends, so
the window includes up to about a minute of idle simulator on each side.

## What a run asserts

PASS needs every one of these (INFO rows are recorded, never fail):

1. Session timing profile = `PROFILE`, time scale = `TIME_SCALE`.
2. All N OES orders `complete`; auto-dispatch shows N completed, 0 failed, 0 cancelled, 0 remaining, 0 active.
3. No result with event `failed` or `handoff_timed_out`, reason `che_busy` / `handoff_already_active` / `handoff_timed_out`, or a skip.
4. 2N hand-offs `transferred` (H1 QC01→TT, H2 TT→RTG01), 0 `exception`.
5. Both TT01 and TT02 ran legs; every leg `complete`, none skipped.
6. Realistic only: sim time from the first result to the last `completed` ≤ N·60 + 60 s + N × `POL14_PER_BOX_ALLOWANCE_S` (default 10 s, so 760 s for N = 10; the D-102 figure is 660 s). Fast: recorded only (D-039).
7. Checkpoint: stats lines present; longest sim gap between writes ≤ 1100 ms (`SIM_TIME_CHECKPOINT_MS` 1000 + one 100 ms step); writes ≤ sim seconds + 2 × results + 10 (write-ahead per result or command plus the 1 s cadence; the pre-#103 scheme wrote about 2.5 times the throttled count); wall-clock write cost < 5 % of sim time (a hard check at `TIME_SCALE=1`, INFO at other scales).

Not covered here: console perf probes m-2 / m-3 (§5c, Archer / Flycatcher) and the
nightly e2e (§5e, Moon Unit).

## Procedure for the testing server (Tech Lead)

Times below are run time; add 1–2 min of set-up per run. The harness **wipes the
demo data** (it runs `scenario-reset`), so pick a slot Yael is not using.
Do not record the server's address, host name or login anywhere.

0. **Prerequisites.** The POL-14 (a) seed is on the checked-out ref (main after
   it merges, or the seed branch merged locally with this branch), because
   `CONTAINERS=10` is refused by the seed on `4b0d495`. `make` and `python3` on
   the host. The stack is up as usual.

1. **Check out and rebuild** (the simulator-runner image must be rebuilt so
   the simulator prints the checkpoint stats line):

   ```
   cd <repo on the testing server>
   git fetch origin && git checkout <ref> && git log -1 --oneline
   export COMPOSE="docker compose -f compose.yaml -f compose.staging.yaml"
   $COMPOSE up -d --build --wait
   make up-runner COMPOSE="$COMPOSE"
   ```

2. **Self-test, no Docker** (about 1 s):

   ```
   make pol14-live-selftest
   ```

   Expected: `Ran 32 tests ... OK` (shellcheck is used if installed).

3. **Fast run** (~5 min):

   ```
   make pol14-live PROFILE=fast COMPOSE="$COMPOSE"
   ```

   Expected: `progress: completed=k/10 ...` lines every 5 s, then
   `Run outcome: complete`, then a table ending in `**Verdict: PASS**`, and
   exit code 0. Report: `pol14-report/fast-<UTC stamp>/report.md`.

4. **Realistic run** (~11 min):

   ```
   make pol14-live PROFILE=realistic COMPOSE="$COMPOSE"
   ```

   Same expectations; the realistic duration row shows the measured sim span
   against the 760 s bound.

5. **Leave a clean demo seed.** The harness puts `terminal-oes` back on the
   `.env` profile when it exits, and turns auto-dispatch off; the session it
   started keeps the run's profile until the next reset. Then:

   ```
   make scenario-reset SIM=1 COMPOSE="$COMPOSE"      # add CONTAINERS=10 once Yael wants it on stage
   $COMPOSE exec -T terminal-oes printenv SIMULATOR_TIMING_PROFILE   # expect: realistic
   ```

6. **Send back** (vault, not GitHub comments): for each run, `report.md` (or
   its Measurements section), the verdict and exit code, the checked-out SHA,
   and on a FAIL also `harness.log` and `simulator-runner.log` from the report
   folder. Fill the live rows of `Dev Team Notes/POL-14-5b-measurements.md`.

**If it fails**

- `scenario-reset failed` with `CONTAINERS=10`: the seed on the ref is still capped at 5.
- `checkpoint stats present` FAIL: the simulator-runner image was not rebuilt from this branch.
- `session not ready`: check `make logs-runner COMPOSE="$COMPOSE"`; the runner must claim the new session. If the session reports the wrong profile, something (for example a compose override file) pins `SIMULATOR_TIMING_PROFILE` for `terminal-oes`, so the exported value cannot win.
- Timeout: default is the sim bound / `TIME_SCALE` + 300 s; `POL14_TIMEOUT_S=...` overrides.

**Knobs** (environment or make variables): `POL14_CONTAINERS` (1–10, default 10),
`SEED` (1), `TIME_SCALE` (1), `SITE` (`test-terminal`), `POL14_REPORT_DIR`,
`POL14_UP=1` (build and start the stack first), `POL14_POLL_S` (5),
`POL14_PER_BOX_ALLOWANCE_S` (10), `POL14_RESTORE_PROFILE` (1), `POL14_TIMEOUT_S`, `DRY_RUN=1`.

## Headless bench (no Docker)

```
make pol14-checkpoint-bench GODOT_BIN=/path/to/Godot_v4.2.1 BENCH_PROFILE=realistic BENCH_PACE=0
```

Runs the D-102 10-box scenario (headless test layout, not `import_v1`
distances) with checkpoints on (`tests/perf/bench_checkpoint_d102.gd`) and
applies the same checkpoint limits. `BENCH_PACE=1` paces the loop to wall clock
at x1.
