# TCL-034: simulation timing parameters, no-show time-outs and leg stall clock

> **TCL-034e update (D-051 to D-060):** see `NOTES-TCL-034e.md`. The realistic
> profile is now a 60 s QC and RTG cycle (hold = cycle - simulated motion; the
> RTG positions 30 s before the pick, D-058). W4 starts at ready-to-pick, after
> positioning. A global no-show switch
> `SIMULATOR_NO_SHOW_TIMEOUT_ENABLED` / `Sim/Timing/NoShowTimeoutEnabled`
> (default true) is back; when off, the stall clock is the backstop (D-060).
> A no-show is reported again every period while the CHE keeps waiting
> (D-059). `ContractVersion` is `tcl-002.5` since D-056 GD-1 ("Godot
> applies D-056 skips", documented by CT-1 in
> `apps/terminal-oes/docs/UNS_CONTRACT.md` and
> `contracts/sparkplug/tcl-002.5-skip.json`). The values below that say
> otherwise are historical.

Implements the Godot side of the TCL-011 hand-off design (§6.1 to §6.3) and D-027
(every CHE has the same failure logic; the time-out is a user parameter at
simulation initialisation).

## Parameters

Precedence: environment variable > timing profile > built-in default.

| Environment variable | NBIRTH metric | Default |
|---|---|---|
| `SIMULATOR_TIMING_PROFILE` | `Sim/Timing/Profile` (String) | `realistic` |
| `SIMULATOR_TT_NO_SHOW_TIMEOUT_S` | `Sim/Timing/TtNoShowTimeoutS` | 300 |
| `SIMULATOR_QC_NO_SHOW_TIMEOUT_S` | `Sim/Timing/QcNoShowTimeoutS` | 300 |
| `SIMULATOR_RTG_NO_SHOW_TIMEOUT_S` | `Sim/Timing/RtgNoShowTimeoutS` | 300 |
| `SIMULATOR_LEG_STALL_TIMEOUT_S` | `Sim/Timing/LegStallTimeoutS` | 600 |

The `SIMULATOR_{QC,RTG}_WAIT_MIN_S/_MAX_S` and `..._HOLD_WAIT_MIN_S/_MAX_S` keys
still apply and win over the profile. `SIMULATOR_RTG_NO_SHOW_TIMEOUT_ENABLED` and
`Sim/Timing/RtgNoShowTimeoutEnabled` are retired: the RTG side is always on.

BE (Archer) confirmed these names on 15 Nov 2026; OES will persist those
five on SimulationSession. The NBIRTH `ContractVersion` stays `tcl-002.2`
until the contract revision is bumped.

## Profiles (values pending E3/Q22)

* `realistic` (default, D-039: the testing server is the demo): QC hold of 90
  to 120 s, RTG hold of 60 to 120 s. Only the holds change. Drive times still
  come from distance and speed.
* `fast`: QC and RTG holds of 2 to 5 s. Every fast step is at most 5 s. CI, the
  Godot test harness (`.github/scripts/run-godot-test.sh`), the CI workflow env
  (`godot` and `godot-mqtt-broker` jobs, with a check step) and the runner tests
  set `SIMULATOR_TIMING_PROFILE=fast` explicitly; `test_headless_sim.gd` fails
  if the harness does not pass it.
* `compose.yaml` / `.env.example` pass `SIMULATOR_TIMING_PROFILE` (default
  `realistic`) to OES, which forwards it in the claim environment.

## Waits and time-outs

| Wait | Who waits | For | Time-out | Reported on |
|---|---|---|---|---|
| W1 | QC | TT | TtNoShow | QC leg |
| W2 | TT at the QC lane | QC | QcNoShow | TT leg |
| W3 | TT at the block lane (H2) | RTG | RtgNoShow | TT `assign_handoff` command |
| W4 | RTG | TT | TtNoShow (always on) | RTG leg |

Each fires once per hand-off as `handoff_timed_out` (`SIMULATOR_FAILURE`), with
`handoff_role` and the counterpart. After that, the waiting CHE no longer
completes that HandoffId. W3 is reported on the TT `assign_handoff` command
id (confirmed by Archer, 15 Nov 2026). A later leg stall's `failed` /
`SIMULATOR_FAILURE` is reported on the live leg command id, not the assign id.

Leg stall clock (TCL-011 rev 2, B1): it measures unexplained silence only. It
runs only while the leg is in a motion or work state (driving, gantrying,
holding, picking, dropping), restarts on every progress result, and is
**paused** in `STALL_PAUSED_STATES`:

* hand-off waits with their own no-show clock: TT `at_source_waiting` (W2), TT
  `at_destination_waiting` with H2 (W3), QC / RTG `waiting_for_tt` (W1, W4),
  including after the no-show fired while OES has not cancelled yet;
* waiting on OES: the TT in `at_destination_waiting` with no hand-off (the S2
  manual-dispatch gap before `dispatch-next` #2), and finished legs.

After `LegStallTimeoutS` of running sim time the leg is reported as `failed`,
reason `SIMULATOR_FAILURE`, detail `no progress on <CHE> within N s`. The CHE
is then idle and free, because OES treats `failed` as terminal. (Under
`tcl-002.5` this is the §2.5 fallback only; see GD-2 below.)

Under `tcl-002.5` (D-056, contract in CT-1; Godot behaviour in GD-1/GD-2), a
stuck wait or a stall in a motion/work phase is skipped instead: the box is
handed to the next machine as if the step had completed, every result of the
skip carries the optional skip metrics in `UNS_CONTRACT.md` (including
`StuckSinceMs` and the same `SkipId`), and Godot does not send
`handoff_timed_out` or the stall `failed`. A synthetic `arrived_at_source`
or `arrived_at_destination` must not be followed by `waiting_for_handoff`
(E7). `SkipWait` (`W1`–`W4`, `STALL`) is informational and is not part of
`SkipId` (E6). If the skip does not apply, today's outputs stay exactly as
above (both switch states). `SkippedStep` is the closed list
`tt_drive_to_source`, `qc_cycle` (QC discharge cycle, never `qc_hold`),
`rtg_positioning`, `tt_drive_to_destination`, `rtg_drop`.

**GD-1 (done): hand-off wait skips W1–W4.** When a wait falls due (switch on:
the absent type's no-show time-out; switch off: the waiter's leg stall clock
at `LegStallTimeoutS`, D-060) and the skip applies, Godot makes the absent
machine arrive or finish (W1 TT snap to the QC lane, W2 the rest of the QC
discharge cycle, W3 the RTG positioning timer, W4 TT snap to the block lane)
and runs the normal pairing in the same tick. Results, in order, all
`Synthetic=true` with one `SkipId`:

| Wait | Results | `SkippedStep` | `SkippedCommandId` | `StuckSinceMs` |
| --- | --- | --- | --- | --- |
| W1 | TT `arrived_at_source`, QC `handoff_completed` (giver), QC `completed`, TT `handoff_completed` (receiver) | `tt_drive_to_source` | TT leg | QC `waiting_since_ms` |
| W2 | QC `handoff_completed` (giver), QC `completed`, TT `handoff_completed` (receiver) | `qc_cycle` | QC leg | TT `handoff_wait_since_ms` |
| W3 | TT `handoff_completed` (giver, assign id), TT `completed` (leg id), RTG `handoff_completed` (receiver) | `rtg_positioning` | RTG leg | TT `handoff_wait_since_ms` |
| W4 | TT `arrived_at_destination`, then as W3 | `tt_drive_to_destination` | TT leg | RTG `ready_to_pick_at_ms` |

`SkipDetail` is `no <TT|QC|RTG> within <N> s` (N = the no-show time-out, or
`LegStallTimeoutS` with the switch off). The skip applies only when the
opposite side of the HandoffId is held, both counterpart names match (the
pairing gates with `ignore_phase`), the absent machine is in the state above
and the session id is a uuid (E11); otherwise today's outputs stay
(`handoff_timed_out` + repeats, or the stall `failed`). A skip is one
checkpoint: all results are journaled in one write before any goes on the
wire, then the CHE states follow. One skip per HandoffId per tick; the
switch-off waits are checked before motion/work stalls (sorted HandoffIds,
giver first, then sorted CHE ids).

**GD-2 (done): stall skips in the five motion/work phases** (v0.3 §2.2).
When a leg's stall clock reaches `LegStallTimeoutS` in a motion or work
phase and the skip applies, the stuck machine finishes its step in that
tick and keeps the box; Godot sends no `failed` and clears nothing. Every
result is `Synthetic=true` with `SkipWait` `STALL`, `SkipDetail`
`no progress on <CHE> within <LegStallTimeoutS> s`, `SkippedCommandId` the
stuck leg and `StuckSinceMs` its last progress (`stall_progress_at_ms`, §2.6):

| Phase (`SkippedStep`) | Skip | Then |
| --- | --- | --- |
| TT empty drive (`tt_drive_to_source`) | snap to the QC lane, `arrived_at_source` (no `waiting_for_handoff`) | a QC already in W1 hands over in the same tick; else W2 opens (fresh clock) |
| QC discharge cycle (`qc_cycle`) | the cycle ends | hand-off to a TT at the lane in the same tick; else W1 opens (`waiting_for_handoff`) |
| RTG positioning (`rtg_positioning`) | positioning ends | pick from a TT at the lane (TT giver on the assign id, TT `completed`, RTG receiver); else W4 opens at ready-to-pick |
| TT loaded drive (`tt_drive_to_destination`) | snap to the block lane, `arrived_at_destination` (no `waiting_for_handoff`) | an RTG already in W4 picks in the same tick; else W3 opens; before the H2 assign the TT waits in the manual-dispatch gap (paused, raises nothing; SkipId on H1) |
| RTG post-pick cycle and set-down (`rtg_drop`) | `container_dropped` (planned slot), `completed` | RTG in service |

The stall skip applies when the leg holds an open HandoffId, is in one of
those phases (Source lat/lon present for the empty drive), the session id is
a uuid (E11), and the counterpart guard passes: a command holding the
opposite side of the HandoffId must have its hand-off open and match the
counterpart names in both directions (the pairing gates with
`ignore_phase`). Otherwise (§2.5) today's `failed` / `SIMULATOR_FAILURE`
stays exactly, `Carrying/ContainerVisitId = 0`, CHE idle (also for a legacy
straight TT move without a hand-off phase). GD N4: a skip that moves the
counterpart publishes on the counterpart's live leg or assign id, which
restarts its stall clock, and marks the HandoffId for the tick, so the
counterpart cannot fire in the same pass.

The retired `SIMULATOR_RTG_NO_SHOW_TIMEOUT_ENABLED` only triggers a deprecation
warning (louder when it is off); it is no longer allowlisted.

## Margin check

`SimTiming.margin_violations()` requires each no-show time-out to be at least 2×
the worst normal wait, and the stall to be at least 2× the longest single
motion/work phase (a crane hold or the TT drive; N2). No-show waits no longer
count for the stall, since the stall clock is paused there. Worst
normal waits: W1 = RTG hold max (one TT cycle, about 60 to 120 s), W2 = QC hold
max, W3 = RTG hold max, W4 = the TT drive over `DEMO_MAX_TT_DRIVE_M` = 200 m
(assumption, pending E22). The defaults pass for both profiles (unit test). Overrides
that break the margin are logged as warnings and are not rejected.

## Open points (for BE / TL)

* BE: OES accepts `handoff_timed_out` from either side (QC or TT at H1, TT
  or RTG at H2; W1–W4). Landed in #42 (TCL-034 BE): the first report wins
  and raises `SIMULATOR_FAILURE` with detail `no <QC|TT|RTG> within N s`
  (N from the absent CHE type's session timeout); a late or duplicate
  report on `exception` or `cancelled` is an INFORMATIONAL no-op; a report
  after `transferred` is rejected and flagged, and does not undo the
  transfer. Stall-clock `failed` + `SIMULATOR_FAILURE` (TCL-011 §8 d)
  landed in #43 (TCL-034b): the result arrives on the live leg command
  id (including while the TT holds an H2 `assign_handoff`); a pending
  hand-off is closed as `handoff_exception`, otherwise OES emits
  `leg_exception`; both complete the order by exception and cancel
  remaining live legs. The stall detail is `no progress on <CHE>
  within N s` (N from the session's `leg_stall_timeout_s`).
* BE: OES persists the five confirmed NBIRTH fields on SimulationSession
  (`tt_no_show_timeout_s`, already present, plus `qc_no_show_timeout_s`,
  `rtg_no_show_timeout_s`, `leg_stall_timeout_s` and `timing_profile`).
  Landed in #42 (migration `0012_session_timing_timeout_params`; Archer
  confirmed the names on 15 Nov 2026).
* Same-tick giver-first rule (TCL-011 rev 2, S1): if the giver and receiver
  no-show clocks expire in the same tick, Godot publishes only the giver's
  `handoff_timed_out` and closes the hand-off locally. The receiver publishes
  only if its clock expired and the giver's did not. One reporter per
  HandoffId, independent of CHE iteration order (D-059: that reporter repeats
  every period while it keeps waiting; see NOTES-TCL-034e). Covered by W3+W4 and W1+W2 regression
  tests (including reversed CHE maps) and a receiver-due-first case.
* A stall on one side of an open hand-off closes it locally so the counterpart
  no-show cannot later publish a second `handoff_timed_out`.
* QA: the built-in holds are now `realistic` (QC 90 to 120 s, RTG 60 to 120 s);
  tests and CI run `fast` (2 to 5 s). The old 10 to 30 s holds are gone. Survey
  cases that assume [10, 30] need explicit hold keys.
* D-056 skip-step: the UNS contract, schemas and goldens for `tcl-002.5`
  (result metrics, `step_skipped`, F2 fields, `Sim/FaultInject`, E6–E8)
  land in CT-1. Godot applies the W1–W4 skips since GD-1
  (`CONTRACT_VERSION` `tcl-002.5`) and the five stall skips since GD-2. OES and MiniTOS apply
  the results in BE-0/BE-1/BE-2 (separate PRs). Until those land, the
  002.4 `handoff_timed_out` / stall `failed` path above is unchanged.

## Tests

`tests/unit/test_headless_sim.gd` covers both profiles, precedence (env >
profile > default), determinism per profile, fast steps ≤ 5 s, margins for both
profiles, W1 to W4, giver-first same-tick publication of W3+W4 and W1+W2
(including reversed CHE iteration order), a receiver-due-first case, and the
stall clock: a manual H2 dispatch wait of more than 600 s (and of 10 × the
clock) raises nothing, a stall while driving or while holding fails after
600 s, the clock stays paused in W1 to W4 even when the no-show time-out is
longer than the stall clock, and a stall on one side closes the hand-off so the
counterpart does not later publish `handoff_timed_out`.
`apps/simulator-runner/test_runner.py` and
`apps/terminal-oes/execution/test_handoffs.py` check both ways that the keys
Godot reads, the OES settings list and the runner allowlist match.
