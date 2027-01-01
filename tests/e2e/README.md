# tests/e2e: CI end-to-end slice (TCL-007)

`s1_slice.py` drives the S1 demo slice of `import_v1` (`docs/demo/S1_checklist.md`,
`docs/scenarios/import_v1.md`) against a live stack. It asserts the `scms/v2/...` UNS
events in strict order and enforces the D-037 / D-050 step time limits. The workflow is
`.github/workflows/e2e.yml` (job `s1-slice`).

Only `scms.order.released.v1` and `scms.execution.event.v1` for the slice's order are
in the strict order. Visit `scms.visit.status_changed.v1` events (TCL-003b, #37: one per
seeded visit at reset, one at visit-in-operation, container-visit changes during
execution) are recorded in `uns_messages.jsonl` but are neither matched nor "extra".

## What the job does

1. Build the core images and the `simulator-runner` image (`--profile simulation`).
   The official Godot import (#29, #35) runs at image build as the `godot` user
   (`.github/scripts/godot-import.sh`). The standalone `godot-simulator` service is
   not built or started. Bring the core stack up with `--wait`, then start the
   `simulator-runner` compose service, which claims the OES session and runs
   headless Godot as a child process (no Docker socket, no host-side runner).
2. Reset to the seeded state with `make scenario-reset SCENARIO=import_v1`. Then move the
   visit to InOperation with `make scenario-step SCENARIO=import_v1 STEP=visit-in-operation`,
   which creates (or adopts) the discharge orders (TCL-010). This step is untimed setup.
3. Run `python tests/e2e/s1_slice.py`. It does an untimed setup (health, Site ready,
   start-simulation, session `running`, QC01/TT01/TT02/RTG01 connected and available),
   then runs steps 3a, 3b, 3c, 3d and 4, then the end-state checks, then stops the session.
4. Reset again, repeat visit-in-operation, and rerun the slice with `--compare-with`
   (D-016). M2 is on main, so this pass is on (`E2E_RERUN=1`).
5. Always upload `e2e-report/` (`s1_slice.md`, `s1_slice.json`, `uns_messages.jsonl`,
   and the rerun copies). On failure, also upload the container logs. Then tear down
   with `down --volumes`.

The exit code is 0 only when every step passes.

## Timing rule (D-037, refined by D-050)

- A step's clock starts when its trigger is published and stops when the step's last
  expected event is received from the broker.
  - Release (3a): just before the MiniTOS release command is issued. The CLI's own run
    time is inside the clock and is reported as "Trigger (s)".
  - Dispatch (3b) and the second dispatch that starts step 4: just before the OES
    `dispatch-next` request is sent.
  - Simulator-driven steps (3c, 3d): the exact time the previous step's last event was
    received. Simulator envelope times (`data.occurred_at`, from Sparkplug
    `Event/TimeMs`) are sim time, not wall time.
- Every event's arrival time is taken in the MQTT thread, so the time the runner spends
  reading never counts. The report's "Clock from" column names the start point.
- **Reaction-only steps** (event happens, then MiniTOS/OES show it): 3a, 3b and 3c.
  These keep the 5 s wall-clock limit (`E2E_STEP_LIMIT_S`, D-037). An event that
  arrives after that deadline fails the step. 3c is in this group because the QC
  `leg_started` / `container_picked_up` events are published on command receipt;
  the QC lift and TT drive happen in step 3d.
- **Physical-work steps** (TT drive, crane cycle): 3d and 4. These are asserted in
  **sim time** (D-050, option (a) of the GD review of #32). The measured span
  is: for 3d, from this step's first envelope stamp (TT `leg_started`, when
  the drive begins) to its last stamp; for step 4, from the previous step's
  last stamp (H1 complete, when the remaining drive begins) to this step's
  last stamp. A short command-start gap after the QC pick is not counted as
  drive time. The span is checked against a bound derived at runtime from:
  - TT start points and transfer-lane positions in the `import_v1` seed
    (`apps/minitos/minitos_core/scenarios/import_v1.py`), with interface
    positions at `(index-0.5)/count` along the lane, matching
    `sync_interface_positions`;
  - straight-line distance at `SIMULATOR_DEFAULT_SPEED_MPS` (compose default
    4.0 m/s, same as HeadlessSimulator). The runner fails if the seed sets
    `driving_speed_empty_kmh`, which the simulator would prefer over this
    default;
  - the *effective* crane timings published on the session NBIRTH
    (`Sim/Timing/QcCycle{Min,Max}S`, `RtgHold{Min,Max}S` and
    `RtgPositioningS`, all required; the runner fails if one is missing).
    The reader uses the deprecated `Sim/Timing/QcHold{Min,Max}S` only when
    neither new QC key is present (older simulator or recorded NBIRTH); a
    partial new pair fails. D-152 dropped the fixed QC and RTG holds:
    `SIMULATOR_QC_[HOLD_]WAIT_*` and `SIMULATOR_RTG_[HOLD_]WAIT_*` are ignored
    with a warning. The QC values are cycle bounds from representative moves,
    and the RTG values are layout-based bounds. The runner does not
    parse `SimTiming.gd`. Slack is `2 × Sim/FixedStepMs` (else
    `SIMULATOR_FIXED_STEP_MS`, else `SimClock.DEFAULT_STEP_MS`).
  - Formulas (Δ is the configured tick; slack is 2 ticks, e.g. 0.2 s at 100 ms):
    - 3d: `TT drive from that TT's start to QC01-L1.01 + QC cycle maximum + 2Δ`
      (the QC lowers only when the TT is ready, so a late TT adds the lowering
      and unlocking time after arrival);
    - 4: `max(TT drive QC01-L1.01 -> BLOCK01-TL.01 + 2Δ, (RTG leg_started − H1) + 2Δ + RTG positioning) + RTG hold max`.
      Both branches carry 2Δ: with one tick, a late RTG (arrival branch
      active) measured exactly at the bound.
      Positioning is the NBIRTH `Sim/Timing/RtgPositioningS` bound: since
      D-152 (T-RTG) the worst gantry plus the worst empty trolley return for
      the bootstrapped layout (fast: 1 s; realistic: e.g. 42 s on a 4×3
      block, 140 s when no layout is known), no longer the fixed profile
      value (fast 0 s, realistic 30 s, TCL-034e / D-058). It must not be
      added on top of the drive. The
      second dispatch's wall-clock latency is not counted as sim time;
      that dispatch itself is still checked against the 5 s wall-clock
      reaction limit.
  - On the current `fast` profile and layout, with a prompt dispatch, that
    is **32.704 s** sim for 3d with TT02 (36.020 s with TT01) and
    **24.936 s** sim for step 4.
- Wall-clock time for 3d and 4 is logged in the report and the job summary.
  The physical work is not asserted on the wall clock. The runner waits
  only up to a generous safety timeout (`sim bound / time_scale + 30 s`)
  so a hung run still stops. Step 4's dispatch reaction (request to first
  `leg_dispatched`) is asserted against the 5 s wall-clock limit.
- A flaky or slow run gets a ticket, with the uploaded report and logs attached.
  **Never raise the 5 s reaction limit or loosen a layout bound to make a run green.**

## Fast timings (TCL-034) and CI speed

CI and this job set `SIMULATOR_TIMING_PROFILE=fast` in `.env` so OES forwards it on
the session claim (D-039). The bounds use the crane cycle bounds (and positioning) the
running session publishes on NBIRTH, currently a QC cycle of 3..4 sim seconds on `fast`.
The live demo is ×1 (D-040). This job keeps `E2E_TIME_SCALE=10`
because the TT drives on import_v1 are 20–32 sim seconds (QC/RTG holds add ≤ 5
sim seconds and are not on the 3d critical path). At ×1 those drives cannot
finish in 5 s of wall-clock: run 43690094196 failed step 3d at 5.0 s after
`leg_started(leg 2, TT02)` — waiting for `container_transferred` (the TT drive,
not the QC hold). D-050 (closes Q24) keeps this scale and moves the 3d/4
assertion onto sim time, so the 5 s wall-clock limit no longer applies to those
steps. **The 5 s reaction limit was not raised.** Do not tighten holds or the
timing profile to make CI green (Q22). There is no `compose.e2e.yaml` override;
the interim QC-wait knobs were replaced by this profile.

## Local use

```sh
pip install -r tests/e2e/requirements.txt
python -m unittest discover -s tests/e2e -p 'test_*.py'      # self-test, no stack needed
# .env: SIMULATOR_TIMING_PROFILE=fast
docker compose up --detach --wait
docker compose --profile simulation up --detach --wait simulator-runner
make scenario-reset SCENARIO=import_v1
make scenario-step SCENARIO=import_v1 STEP=visit-in-operation # TCL-010: creates/adopts the orders
OES_API_TOKEN=... python tests/e2e/s1_slice.py --report-dir e2e-report
```

Options:

- `--no-step4` stops after the first hand-off.
- `--keep-simulation` leaves the session running.
- `--compare-with <earlier s1_slice.json>` checks the D-016 rerun after another reset. Events, equipment and order must match per step, except within the unordered groups defined by unordered_group in s1_plan (step 3d: TT leg_started and QC container_picked_up before the transfer).

Tokens come only from the environment. The runner never reads `.env`.

## Status

The job is not a required check. It stays allowed to fail until it has been green on
main 3 runs in a row.

## UNS Current-State Verification Suite (Plan 1)

`tests/e2e/uns_current_state.py` verifies that the MQTT Unified Namespace
(`scms/v2/...` and `spBv1.0/...`) matches live MiniTOS + Terminal OES state
across four pillars:

1. **(a) Cold-subscriber parity** at `post-reset`, `mid-run`, `post-completion`, and `post-re-reset`.
2. **(b) Stale / ghost retained topic detection** after completion, cancellation, or reset (including tombstone checks).
   Terminal statuses are per entity type: a CarrierVisit is terminal only at
   `Departed` (or cancelled); `Complete` ("Work complete") still means the vessel is
   at berth, so its retained state stays until `Departed` (D-117/D-130). A
   ContainerVisit is terminal at `Completed` or `Departed` (or cancelled).
3. **(c) Per-CHE Sparkplug B `DBIRTH`/`DDATA` vs OES `EquipmentState` parity** (zero missing CHEs, zero ghost CHEs, zero metric drift).
4. **(d) Automated retain-flag policy audit** (runtime traffic + static audit of MiniTOS, OES, and Godot publishers).

```sh
# Offline CI & static publisher audit (no broker needed)
SCMS_CONTRACT_STRICT=1 python3 -m unittest discover -v -s tests/e2e -p 'test_*.py'
python3 tests/e2e/uns_current_state.py --audit-source-only

# Live broker + OES + MiniTOS check. MiniTOS state (visits, container visits,
# orders, reset_epoch) is loaded by default through the read-only probe
# tests/e2e/probe_minitos_state.py via docker compose exec -T minitos python manage.py shell
# (override with --minitos-state-json FILE; --minitos-probe none skips it and is reported).
# A failed MiniTOS load is an error (minitos_state_load_failed).
# Add --strict-retained-state once retained scms/v2/.../state publishers land.
OES_API_TOKEN=... python3 tests/e2e/uns_current_state.py \
  --checkpoint post-reset --include-source-audit

# mid-run: while a simulation session is active, ask Godot for a rebirth so every
# CHE's DBIRTH/DDATA is observed; fail if none is observed.
OES_API_TOKEN=... python3 tests/e2e/uns_current_state.py \
  --checkpoint mid-run --request-rebirth --require-sparkplug
```

Pillar status is PASS, FAIL, or NOT_OBSERVED. Pillar (c) is NOT_OBSERVED
(with a sparkplug_not_observed warning, or an error in strict mode) when no
Sparkplug DBIRTH/DDATA was seen, e.g. at post-reset / post-completion /
post-re-reset when no simulation session is active. --request-rebirth without an
active session is reported as rebirth_requested_without_active_session.

In CI (s1-slice), the workflow runs the verifier at post-reset,
post-completion and post-re-reset; mid-run runs inside s1_slice.py
before it stops the session when UNS_VERIFY_MID_RUN=1 (set in e2e.yml), and
writes uns_mid_run.json / uns_mid_run.md to the report dir. Each run prints a
one-line UNS_SUMMARY {...} with reset_epoch, MiniTOS entity counts,
session_active, sparkplug_che_count and the pillar statuses.
