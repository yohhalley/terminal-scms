# S9 baseline measurement

The S9 baseline measurement workflow runs import_100_v1, the 10-box import_v1 and, when supported, the 10-box import_v1_hold on a throwaway Compose stack and uploads the results in one artifact.

Each scenario's summary.json and summary.md report ideal time and RTG motion time per crane and per move. RTG motion_s is actual time minus wait time. QC motion_s is null.

## Matching moves across runs

For the same scenario, match moves by match_key, which is crane|container_number|kind:

- crane is the equipment name, for example QC01 or RTG01.
- container_number comes from orders.json, joined to the KPI move by order_id within the same run.
- kind is qc or rtg.

Example: RTG01|TSTU0000001|rtg. Database order ids are not part of the key. The harness fails if a move has no container number or if two moves have the same key.

For changes that must not affect timing, compare ideal_s for every matched move and motion_s for RTG moves, within ±0.2 s. actual_informational_s and wait_informational_s are for information only, because they vary between runs with the same seed.

## Unit tests

    python -m unittest discover -v -s tests/s9 -p 'test_*.py'

## Completion timeout

Unless --timeout is set, each scenario's completion timeout is derived from the QC cycle maximum for the timing profile:

- realistic: 132 simulated seconds, the default SimTiming.qc_cycle_bounds realistic maximum and the default NBIRTH Sim/Timing/QcCycleMaxS;
- fast: 4 simulated seconds.

The harness adds 10 simulated seconds of slack per box, then the existing 60 simulated seconds and 300 wall seconds. The simulated total is divided by the time scale.

The per-box allowance is the larger of that QC-derived value and the previous allowance: 70 simulated seconds per box for realistic, and 35 for fast. Realistic uses the QC-derived 142 seconds. Fast keeps the previous 35 seconds, because truck speed does not depend on the timing profile.

OES does not store the published QcCycleMaxS, and the timeout is checked before the stack starts, so the profile defaults are used. If a caller passes a published maximum, the larger of that value and the profile default is used. An unavailable or invalid published value falls back to the profile default.

At the default time scale of 10, the realistic 100-box timeout is 1726 wall seconds and the 10-box timeout is 448 wall seconds. The previous formula used about 70 simulated seconds per box and gave 1006 seconds for 100 boxes, which was shorter than the roughly 10122 simulated seconds of the deck scenario after real QC geometry.


The combined completion timeouts must not exceed 5400 wall seconds. The workflow job limit is 7200 seconds, and 1800 seconds are reserved for startup, resets, exports, logs and cleanup. The harness rejects a larger total before the stack starts. Each scenario also remains limited to 2700 seconds. An explicit --timeout may therefore be at most 1800 seconds when all three scenarios run, and at most 2700 seconds when only the two original scenarios run.

## Hold-container coverage

The workflow has no scenario input, so the harness runs a third scenario by default: import_v1_hold. It resets the unchanged import_v1 seed, then, after the simulation is running and before visit-in-operation, moves three row-06 deck containers into mixed hold tiers:

- 0330690 to 0330618
- 0330688 to 0330610
- 0330686 to 0330602

The lower deck containers on row 06, 0330684 and 0330682, stay on deck for comparison. import_v1 and import_100_v1 are still run unchanged, so their summaries stay comparable with earlier runs. The extra scenario is stored under import_v1_hold.

The rewrite is embedded in run_baseline.py because the workflow copies only that harness file and the existing probe scripts. It does not change MiniTOS seed data.

For the hold scenario the harness writes hold-coverage.json and fails the run unless:

- hold QC times vary by slot (spread greater than 0.2 s);
- all three expected hold slots have QC moves, and hold QC time increases strictly with depth at the same row: tier 18 < tier 10 < tier 02;
- the deepest hold tier at each row (tier 02) is slower than every deck move at the same row, by more than 0.2 s;
- each of the deck comparators 0330684 and 0330682 has exactly one eligible QC move, at bay 33 and row 6;
- each hold move has ideal_source computed, no fallback warning, and p within 0.02 of 1.0;
- hold QC performance, sum of ideal time divided by sum of actual time, is within 0.02 of 1.0.

Upper hold tiers are not required to be slower than every deck slot. Under D-152, timing is position-based: a top hold tier sits near deck level, below the deck tiers, which sit above the hatch cover. For example, in the first run hold tiers 18, 10 and 02 took 80.4 s, 92.6 s and 104.8 s, while deck tiers 84 and 82 at the same row took 96.3 s and 99.3 s. That passes the checks above.

Hold and deck times use crane_controlled_s only. The run fails if a hold move or a same-row deck move has no valid crane_controlled_s. Every hold move must also have a finite, positive t_actual_s. The slot rewrite runs in one database transaction and rolls back if any slot cannot be moved.

The completion timeout is unchanged. At the default realistic profile and time scale 10, a 10-box scenario gets 448 wall seconds. The per-box allowance is 142 simulated seconds, above the realistic QC cycle maximum of 132 s.

### When the hold scenario is skipped

The realistic profile runs all three scenarios on commits that support S7. The harness skips only import_v1_hold, and still runs import_100_v1 and import_v1, when:

- the profile is fast, because OES reports null QC performance in that profile;
- the measured commit does not contain compute_qc_ideal_from_geometry in apps/terminal-oes/execution/services/oee_ideal_cycle.py, which #237 added;
- the harness is started locally with --scenarios original.

The workflow uses the first two checks automatically. Detection for older refs uses the measured commit's source, not its KPI values: on a commit that supports S7, a fallback ideal still fails the hold check. Each skipped scenario and its reason are written to metadata.json (skipped_scenarios), summary.md, the GitHub step summary and the log.
