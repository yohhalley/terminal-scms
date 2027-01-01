# S9 baseline measurement

The S9 baseline measurement workflow runs import_100_v1 and the 10-box import_v1 on a throwaway Compose stack and uploads both results in one artifact.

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
