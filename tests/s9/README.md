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
