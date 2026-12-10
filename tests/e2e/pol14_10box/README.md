# tests/e2e/pol14_10box: POL-14 (e) 10-box end-to-end test (opt-in)

Spec: vault `Design/POL-14 10-box seed.md` §4 row (e) and §5e; QA plan
`reviews/QA-POL-14e-10box-e2e-plan-2026-12-08.md`. **Not a PR gate.** The required
check stays the 1-box `s1-slice` job (`.github/workflows/e2e.yml`). This folder has
no `__init__.py`, so that job's `unittest discover -s tests/e2e` does not collect it,
and no workflow runs it.

```
make pol14-e2e PROFILE=realistic     # about 13-16 min at TIME_SCALE=1 (testing server 851-926 s; the demo profile)
make pol14-e2e PROFILE=fast          # about 6-8 min (testing server 429-451 s; test-only profile, D-039)
make pol14-e2e-selftest              # unit tests + driver dry run, no Docker, ~1 s
```

Same knobs as `make pol14-live`: `COMPOSE` (the testing server uses
`COMPOSE="docker compose -f compose.yaml -f compose.staging.yaml"`), `SEED` (1),
`TIME_SCALE` (1), `SITE` (`test-terminal`), plus `POL14E_REPORT_DIR`. The stack must
be up (core services and the `simulator-runner` service). The run **wipes the demo
data** (it runs `scenario-reset` twice), so pick a slot the product owner is not using.

## What it asserts

| # | Assertion | Source in the DB | Expected (and where it is written down) |
|---|---|---|---|
| (a) | M2 discharge order | MiniTOS `Order` (MOVE_IN, V001): planned priority order (P3) and crane lift order, `ContainerVisit.discharged_at` (A3); yard completion order, `Order.completed_at` at the yard drop (A1); OES dispatch `started_at` order as a **warn-only** cross-check (A2) | the ten vessel slots of `expected.M2_DISCHARGE_ORDER` (seed spec §3 and §5a M2; the ops SME review's M2) |
| (b) | Yard fill order | MiniTOS `Position` of each box in crane lift order (`ContainerVisit.discharged_at`, B1), each box in its planned `to_position` slot (B2); planned slots at In Operation (P4) | the seeded fill order, tier 1 (seeded `BLOCK01` `LayoutAsset.metadata`, D-115 PR2 / #139; PROVISIONAL in the seed) |
| (c) | Every box At Yard | MiniTOS `ContainerVisit.status = AtYard` (C1), off the CHE, in an occupied `BLOCK01` slot, unit in terminal (C2), all ten orders `complete` (C3) | D-012/D-013 end state; seed spec §5e |

**Discharge order vs yard completion order.** `Order.completed_at` is set at the yard
drop, so A1 is the order the boxes reach the yard, not the order the crane lifts them.
The discharge order is the crane lift order, the Discharged milestone
`ContainerVisit.discharged_at` (quay crane to truck), which A3 checks. With several
trucks and bays at different distances a box can reach the yard before one lifted
ahead of it without anything being wrong (ops SME post-merge review of #142, #4).
A1 stays hard while the seed makes the yard completion order deterministic; if it
stops being deterministic, it becomes warn-only like A2.

B1 lists the yard slots in the same crane lift order as A3 (not in yard completion
order). Before, it used `completed_at`, so yard drops out of order failed B1 even when
every box sat in its planned slot. Whether each box is in its planned slot is B2's check
(ops SME post-merge reviews of #142 #7 and of #144 #9).

**Hard checks vs warning.** The hard checks for (a) are the plan priority order (P3),
the crane lift order (A3) and the yard completion order (A1). A2 (OES dispatch order) is a cross-check only
(agreed in review): two trucks can dispatch out of step with completion. If A2 does not
hold, the row shows `WARN`, a "Warnings (do not change the verdict)" list appears in
`report.md`, and `report.json` lists it under `warnings`. The verdict and exit code
are unchanged. All other 19 checks are hard (20 checks in all).

The expected values live in `expected.py`, each with its source. The check names in
`report.md` (S3, P4, B1) are built from it, and the README and the driver docstring
do not repeat the orders, so changing either order is a one-file edit. The test does not
invent an order: if the spec or the seed changes, change `expected.py` in the same PR.

## Steps

| Phase | Action | Checks |
|---|---|---|
| S | `make scenario-reset SCENARIO=import_v1 CONTAINERS=10 SIM=1` (profile exported) | S1 V001 Arrived; S2 ten pre-advised import boxes, none in the terminal; S3 vessel slots = the ten of the spec; S4 no discharge orders (TCL-010b); S5 BLOCK01 has no reserved/occupied slot; S6 compact slot fill in the expected order |
| P | `make scenario-step STEP=visit-in-operation` | P1 V001 InOperation; P2 ten planned orders; P3 (a) by priority; P4 (b) planned slots, tier 1, reserved |
| L | `make pol14-live PROFILE=… POL14_CONTAINERS=10` (POL-14 (b), unchanged): its own reset, In Operation, Release all, auto-dispatch, wait, collect, assert | L1 harness exit 0 and verdict PASS; L2 the run's world and plan equal phase S/P (same boxes, vessel slots and planned slots, D-016) |
| R | read-only MiniTOS probe | A3, A1, A2, B1, B2, C1, C2, C3 |

Phase S/P failures do not stop the run, so one report shows everything. A failed
reset or step command stops it with exit 2 (the state is unknown).

Exit codes of the driver: 0 PASS, 1 FAIL, 2 could not run. Through `make`, any
non-zero exit shows as make's own exit 2 (`make: *** [pol14-e2e] Error 1`), so read
the verdict in `report.md` / `report.json` (`PASS`, `FAIL` or `ERROR`).

## Files

| File | What |
|---|---|
| `pol14_10box_e2e.py` | Driver. Writes `report.md`, `report.json`, `e2e.log`, `probe-{seed,plan,post}.json`; the harness report is in `live/`. Exit 0 PASS, 1 FAIL, 2 could not run |
| `minitos_probe.py` | Runs inside `minitos` (`manage.py shell` on stdin). Read-only. One `POL14E_JSON` line, with each container visit's `discharged_at` |
| `checks.py` | The pass/fail rules (standard library only) |
| `expected.py` | The expected M2 order and slot order, with sources |
| `test_checks.py` | Unit tests and a driver dry run on synthetic data (`--fake-dir`) |

## Seed and repeat runs

Only `SEED=1` is validated. Repeat runs of each profile (realistic and fast) are done
separately on the testing server, by the Tech Lead, not by QA. The run times at the
top are from five testing-server runs of `6b0ba00` (Tech Lead delta review of #142,
8 Dec 2026: 3 fast, 2 realistic, all PASS, 19 checks, 0 warnings). The whole run,
including both resets, took 429-451 s fast and 851-926 s realistic. On a faster host
it can be shorter (QA box: 318 s fast, 741 s realistic). For a demo rehearsal, plan
the realistic run as at least 16 min; the figures depend on the host.
