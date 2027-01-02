# Demo scenarios: seed, reset and steps (TCL-006)

`import_v1` is the Sprint 1 demo world: one vessel discharge into one yard block.
A reset puts both service databases back into exactly the same state, so a demo
can be rerun with the same IDs and the same order of events (D-016: identical
states and order, not byte-identical messages).

## Commands

| What | Make | Without Make |
| --- | --- | --- |
| Reset and seed | `make scenario-reset` (`SCENARIO=import_v1`, `SEED=n` default 1, `CONTAINERS=1..10`, `RESET_EPOCH=` optional) | see the steps below; pass the same `--reset-epoch` to both services, **OES first** |
| Move V001 to InOperation (plans the discharge orders, TCL-010/TCL-010b) | `make scenario-step STEP=visit-in-operation` | `docker compose exec -T minitos python manage.py scenario_step import_v1 visit-in-operation` |
| Release the discharge order | `make scenario-step STEP=release-discharge [ORDER=id]` | `docker compose exec -T minitos python manage.py scenario_step import_v1 release-discharge` |
| Dispatch the next step | `make scenario-step STEP=dispatch-next [ORDER=tos-id]` | `docker compose exec -T terminal-oes python manage.py scenario_step import_v1 dispatch-next` |
| Reset, then start the simulator | `make scenario-reset SIM=1` | `simulation_stop --wait 30` before step 1, `simulation_start` after step 4 (in `terminal-oes`) |
| Start / stop a simulation | `make sim-start` / `make sim-stop` | `docker compose exec -T terminal-oes python manage.py simulation_start` / `simulation_stop --wait 30` |
| Compare two resets | `make scenario-dump` | `... manage.py scenario_dump --checksum` in each service |

`make scenario-reset` first generates one reset epoch for the run
(`<UTC timestamp>-<8 random hex>`, or `RESET_EPOCH=...` if given) and prints it,
then runs, in this order:

0. `SIMULATOR_SEED=$(SEED) docker compose up --detach --no-deps --wait terminal-oes`:
   recreates `terminal-oes` only if its `SIMULATOR_SEED` differs from `SEED`
   (otherwise a no-op), so the next simulator session gets the same seed.
1. `terminal-oes: scenario_reset import_v1 --noinput --seed $(SEED) --reset-epoch <epoch>`: checks that
   OES would hand the simulator `SIMULATOR_SEED=$(SEED)` (it stops before wiping
   if not), then empties every `execution` table and stores the epoch. It refuses while a simulation
   session is active; stop the simulation on the OES Simulations page first (or
   pass `--force` by hand).
2. `minitos: clear_retained_mqtt`: publishes an empty retained payload to every
   retained topic under `scms/#` and `spBv1.0/#`. The OES Sparkplug host
   `spBv1.0/STATE/<host>` topic is never cleared. `--dry-run` only lists topics.
   It waits `--settle-seconds` (default 1) for retained messages; on a slow or
   remote broker run it by hand with `--settle-seconds 3`.
3. `minitos: scenario_reset import_v1 --noinput --seed $(SEED) --containers $(CONTAINERS) --reset-epoch <epoch>`:
   empties every `minitos_core` table, restarts id sequences, stores the epoch, restores the CHE component and signal
   catalogues, seeds the scenario and publishes the Site through the normal
   layout publish path (outbox `scms.site.created.v1` and
   `scms.site.configuration.published.v1`). It prints `canonical-sha256 ...`.
4. `terminal-oes: scenario_wait_ready`: waits up to 60 s for the OES Site
   projection to become READY (needs the broker, `minitos-outbox` and
   `oes-uns-consumer` to be running). If it times out, check that
   `minitos-outbox` and `oes-uns-consumer` run, then run `make scenario-reset`
   again. The timeout message also names the epoch OES holds
   (`OES reset epoch: <epoch|none>`) and, under a fence, the hint for a reset-epoch
   mismatch (see below). (Before QA M2 a stale higher Site revision from the previous run could
   make OES skip the new revision 1; with the reset epoch it is ignored.)

## Stale messages from the previous run (QA M2)

After a reset the ids restart at 1, the Site uuid5 is the same and both inboxes
are empty, so a message from the previous run would look like a valid new one:
OES's MQTT session is persistent (`clean_session=False`, QoS 1) and keeps queued
messages, the Makefile wipes OES while MiniTOS still has its old outbox rows, and
`minitos-outbox` / `oes-outbox` may still publish rows they read before the wipe.
In the PR #24 review a previous run's `leg_dispatched` was applied by MiniTOS
(P5) and a previous run's `order.released` was taken by OES (O2).

Both services therefore store the **reset epoch** of the run (table
`ScenarioResetEpoch`, one row, rewritten inside the reset transaction) and
fence their cross-service messages with it:

- Producers add a top-level `reset_epoch` key to every envelope they create
  while an epoch is stored: MiniTOS `scms.site.created.v1`,
  `scms.site.configuration.published.v1`, `scms.order.released.v1`; OES
  `scms.execution.event.v1`.
- Consumers (`minitos_core.services.apply_execution_message`, OES
  `execution.services.messages.process_message`) compare it with their own
  epoch. A different or missing `reset_epoch` is **ignored** (strict policy):
  no inbox row is written, nothing changes, and the message is acked.
- Every ignored message is logged at **WARNING** (loggers
  `minitos_core.services.reset_epoch` and `execution.services.reset_epoch`, both
  sent to the console so drops show in container and CI logs):
  `Ignored stale message type=<schema> event_id=<id> topic=<topic>: reset_epoch seen=<epoch|none> stored=<epoch> (<hint>; ignored_total=<n>).`
  A few drops right after a reset are the previous run's leftovers. Drops that
  keep coming mean the two services hold different epochs: `seen=none` means the
  sender was reset without `--reset-epoch` (or holds none); re-run
  `make scenario-reset`. (WARNING since the QA M2 S-1 follow-up; it was INFO.)
- Each service keeps an in-process counter of ignored messages per message type:
  `services.reset_epoch.ignored_count()` (total) or `ignored_count(<schema>)`;
  `reset_ignored_count()` clears it. It restarts at 0 with the process, and the
  running total is in every log line.
- With no epoch stored (normal operation, tests, or a reset run by hand without
  `--reset-epoch`) a service stamps nothing and accepts every message.
  `scenario_reset` prints `reset epoch none (no stale-message fence)` then. That
  is "exactly as before" only if **neither** service holds an epoch: resetting
  one service alone (by hand without `--reset-epoch`, a rebuilt DB volume, or
  `scenario_export_events` against a live DB) clears its own epoch but keeps the
  other service fenced, so the other side drops every message it sends (each
  one logged at WARNING with `seen=none`) until a full `make scenario-reset`.
- Sparkplug traffic between OES and Godot is not fenced: command and simulation
  session ids are uuid4, so results for the previous run's commands are already
  rejected.
- The epoch is masked in the canonical dump (two resets still give the same
  checksum).

The field is an optional, additive v1 envelope field (see
`contracts/schemas/scms.execution.event.v1.schema.json`); the version is unchanged.

Without Make, generate one epoch and pass the same value to both services,
**OES first, then MiniTOS; the order matters**. A message with a *newer* epoch
is dropped just like an older one, and because it is acked it is lost: if
MiniTOS is reset first, its new `site.created` and `configuration.published`
reach an OES that still holds the old epoch, are dropped for good, and
`scenario_wait_ready` times out.

```bash
EPOCH=$(date -u +%Y%m%dT%H%M%SZ)-manual
docker compose exec -T terminal-oes python manage.py scenario_reset import_v1 --noinput --seed 1 --reset-epoch "$EPOCH"
docker compose exec -T minitos python manage.py clear_retained_mqtt
docker compose exec -T minitos python manage.py scenario_reset import_v1 --noinput --seed 1 --reset-epoch "$EPOCH"
docker compose exec -T terminal-oes python manage.py scenario_wait_ready
```

If either service's reset fails, `make scenario-reset` stops there with a
non-zero exit and prints
`scenario-reset: <terminal-oes|minitos> reset failed; the services are not on the same run. Fix the error above and re-run scenario-reset.`
(`scenario_wait_ready` is not run). If the MiniTOS reset fails after the OES
reset (for example the TT route error below), OES already holds the new epoch
and ignores MiniTOS's old-epoch messages until the reset is run again; rerun
`make scenario-reset`.
An epoch is 1-64 characters: letters, digits, `.`, `_`, `:` or `-`; anything else
is refused before any table is wiped.

Tests: `minitos_core/test_scenario_reset_isolation.py` (P5) and
`execution/test_scenario_reset_isolation.py` (O2) replay the previous run's
message after a reset and check the WARNING log and the ignored counter;
`minitos_core/test_scenario_import_v1.py` (`ScenarioResetMakeTargetTests`) runs
the real target against a stub `COMPOSE` and checks the failure exit and message;
the contract tests check the stamped envelope against the
schema and feed goldens with and without `reset_epoch` to the MiniTOS consumer.

If the TT cannot be routed from the QC01 lane (`QC01-L1`) to `BLOCK01-TL`, the
MiniTOS reset fails with "Reset rolled back: import_v1: no road route ..." and
the previous MiniTOS state is kept.

Each service resets only its own database through its own management command;
nothing writes across databases. Django users (admin accounts) are kept.

## Playing `import_v1` with the simulator runner (Runner, S2)

With the `simulator-runner` service running (`make up-runner`, see
`apps/simulator-runner/README.md`), `make scenario-reset SIM=1` adds two steps:
before step 1 it stops any active simulation session and waits up to 30 s for
the runner to report it stopped (so the reset is not refused), and after step 4
it starts a new session for Site `test-terminal` (`SITE=`, `TIME_SCALE=`). The
runner then launches Godot headless, which loads the freshly projected Site
from OES and connects to the broker.

If `simulation_stop` times out, check `make logs-runner`; as a last resort run
`scenario_reset ... --force` by hand.

## What `import_v1` seeds

- Location "Test Terminal" (time zone `UTC`, D-089), Enterprise `terminal-velocity`,
  Site `test-terminal`. D-096: its location and map origin are the public point
  `[-102.1677284, 17.9680731]` (longitude, latitude), Lázaro Cárdenas, México
  (`MAP_ORIGIN_LONGITUDE` / `MAP_ORIGIN_LATITUDE` in `scenarios/import_v1.py`). The
  origin is the local (0, 0): the 400 x 300 m terminal runs 400 m east and 300 m
  north from it, and every layout and CHE coordinate is derived from it. No operator
  or company is named. After changing it, regenerate the OES event fixture (below).
- Layout v1 (published): TERMINAL, LAND, WATER; road `ROAD-01`; quay `QUAY-01`
  with `BERTH-01` and 13 bollards; yard block `BLOCK01` (D-115: ten 20' cells x 4 rows x
  3 tiers = 120 slots, 40 on the ground, labelled 1, 3 ... 19; the D-017 exception
  block, see "Yard block BLOCK01 (D-115)" below); truck hand-off lanes `QC01-L1` (under the crane)
  and `BLOCK01-TL`, both joined to the road (TCL-010c; positions `QC01-L1.01`
  and `BLOCK01-TL.01`, `BLOCK01-TL.02`).
- CHEs `QC01` (STS), `TT01`, `TT02` (TT), `RTG01` (RTG), all powered on,
  available and not dispatched (spec K3); work queue `QC01-WQ` (D-098: it belongs
  to crane `QC01` and vessel visit `V001`). OES marks them
  available after each CHE's DBIRTH.
- Vessel visit `V001` (Arrived), and 1 (up to 10, POL-14) pre-advised import container(s)
  owned by `QZXU` with a valid ISO 6346 check digit, all 20' (`22G1`, 8'6"), all in
  vessel bay `033` (BBBRRTT, odd bay because 20' boxes stow in odd bays). The slots
  fill bottom-up in two port-side stacks of five deck tiers: `0330682`, `0330684`,
  `0330686`, `0330688`, `0330690` in row 06 (boxes 1-5, as before), then `0330482` ...
  `0330490` in row 04 (boxes 6-10). The first container is always `QZXU1234568`
  in `0330682`; any extra containers get seeded serials. Within each stack the
  heaviest box is stowed lowest (a stow convention only: no stack-weight limit is
  read or checked). `make scenario-reset CONTAINERS=n` accepts n = 1..10; 0 and 11
  are refused. A box's weight changes with `CONTAINERS`, so quote the fixture's
  weight only together with the container count.
- **No discharge orders and no yard reservations** (TCL-010b, D-048). Orders
  are created by TCL-010 discharge planning when V001 goes InOperation
  (`make scenario-step STEP=visit-in-operation`, or the vessel visit panel / API
  / admin): one PLANNED order per container with an active route plan:
  QC handle (seeded vessel slot -> QC01-L1, hand-off), TT move (QC01-L1 ->
  BLOCK01-TL, hand-off, `movement_mode` road), RTG handle (BLOCK01-TL -> yard
  slot chosen by planning). The step prints "N created, 0 adopted"; a rerun
  adopts. `release-discharge` before InOperation fails with "run the
  visit-in-operation step first".
- **Discharge sequence (BL-34a, D-079).** Planning orders the boxes by vessel
  slot and gives rising priorities in that order: deck before hold, top tier
  first, and within a tier the row nearest the quay first, then the next row
  out, until the tier is cleared; then the tier below. `release-discharge` and
  OES dispatch take the lowest priority first, so with `CONTAINERS=3` the box
  in `0330686` goes first and `QZXU1234568` (`0330682`, bottom) last. Planning
  and the priority recalculation use the visit's berthing side
  (`CarrierVisit.side_alongside`). With the port side alongside, or when the
  side is unknown, the highest even (port) row is nearest the quay, then the
  even rows inwards, row 00, then the odd (starboard) rows outwards; with the
  starboard side alongside the row order is the mirror (SME PR #232 point 13)
  (`discharge_planning.row_distance_from_quay`). A re-plan (for example after
  a cancel) recomputes the priorities of still-PLANNED orders from that same
  stowage key (BL-66b), so a cancelled top box that is planned again stays
  first rather than being appended after the boxes under it.

Berthing side in the scenario definition. The seeded scenarios are Python
modules (import_v1, import_100_v1 in minitos_core/scenarios/). Each may
declare an optional berthing side per carrier visit:

    # minitos_core/scenarios/import_v1.py
    BERTHING_SIDES = {'V001': 'starboard'}   # 'port' or 'starboard'

A visit that is not listed is seeded port, so existing scenarios are
unchanged. For a one-off starboard run without editing the scenario,
scenario_reset takes --side-alongside starboard (or port), which overrides
the scenario definition for the seeded visit V001. Any other value, or a
visit name the scenario does not seed, is refused before anything is wiped.

Scenario reset writes the side before it publishes the first snapshot, so a
starboard demo needs no manual step:

    make scenario-reset SIDE_ALONGSIDE=starboard
    make scenario-step STEP=visit-in-operation

then release-discharge and dispatch-next as usual. Start a fresh simulator
session after the reset (SIM=1), so the crane geometry uses the new side.
The reset prints the side it seeded ("berthing side V001 starboard").

Once a visit has discharge orders, or a published snapshot records it, a
change of berthing side is refused through the API, the serializer, the
admin and CarrierVisit.save(). Saving the same value again is allowed. The
carrier-visit API shows side_alongside read-only. To run a seeded visit on
the other side, set the berthing side in the scenario definition (or pass
--side-alongside) and reset the scenario, then start a fresh session. After
deploying the berthing-side lock, reset any scenario with a starboard visit
and start a fresh session, so that orders planned before the deploy do not
keep the old port order.

Demo order: `make scenario-reset` -> `make scenario-step STEP=visit-in-operation`
-> `make scenario-step STEP=release-discharge` -> `dispatch-next`.

Determinism: auto ids restart at 1, Enterprise/Site ids are uuid5 under the
fixed namespace `7c0e5b1a-6d1e-4c55-9a2b-0000000000c6`, and extra container
serials and weights come from `random.Random(SEED)` (default `1`). Weights
follow D-077: the seeded full (FCL) imports draw 10–25 t in 100 kg steps; an
empty box would get its tare (about 2 t for a 20', 4 t for a 40' and 4 t for a
45': D-077 names no 45' tare, so it uses the 40' value) without an RNG draw
(`import_v1.default_weight_kg`, `import_v1.EMPTY_WEIGHT_KG`). Yard slots
are drawn at InOperation by discharge planning with its own seeded RNG, so the
same visit gets the same slots on a rerun (D-016).

Seed and clock (spec K7): `SEED` defaults to 1, the same as `SIMULATOR_SEED`, and
`make scenario-reset SEED=n` sets both the MiniTOS scenario RNG and the simulator
seed (OES forwards `SIMULATOR_SEED` to the runner). Seeded business times (visit
ETA/ATA/ETD, and the D-031 "discharge list received" time, 48 h before ETA per D-077 (counted from ETA, not ATA):
`import_v1.DISCHARGE_LIST_LEAD_TIME`) are on the simulator clock: `SIMULATOR_START_EPOCH_MS`
1792886400000, 2026-10-25 00:00 UTC, so the vessel's ATA is sim time 0. A plain
`make up` recreates `terminal-oes` with `.env`'s `SIMULATOR_SEED` (default 1);
run `make scenario-reset SEED=n` again afterwards to keep both seeds equal.

Yard planning seed (TCL-012, #10): the reset also stores `SEED` in MiniTOS
(`ScenarioSeed`, a single row enforced by a unique key, overwritten by the next
reset). When the visit later goes
InOperation (TCL-010: admin panel, API, Django admin or
`make scenario-step STEP=visit-in-operation`), each new discharge order gets a
random free BLOCK01 slot drawn from
`random.Random("TCL-012:<SEED>:<visit id>")`, so the same `SEED` gives the same
slots after a reset. (D-115: the demo seed switches BLOCK01 to the compact fill
below, which ignores `SEED`; without that switch this draw applies.) "Free"
means no container (`container_visit` empty,
`is_occupied` false), not `is_reserved`, and not the destination of an open
order (not complete, failed or cancelled) or of one of its legs, at any tier up
to `StorageGrid.max_tier` (import_v1 BLOCK01 is 3). Planning fills ground
(tier 1) first, then stacks on tier 2 and up; a higher tier is only chosen when
every lower tier of the same pile is already held (a container, occupied,
reserved or an open-order target), so no floating containers are planned (Yael,
5 Nov 2026). A missing lower position, or an empty one with no operational
position, does not count as held. A fully stacked BLOCK01 refuses InOperation with
`discharge_no_free_slot`; nothing spills into another block. The QA M2 reset
epoch is not part of the seed (it is new on every reset). Since TCL-010b the
seed creates no orders, so every discharge order and its slot come from this
planning step; a rerun of InOperation adopts the existing orders.
Event ids, wall-clock timestamps and the snapshot checksum (it embeds
`generated_at`) still differ per run; the canonical dump masks exactly those.
Outbox delivery bookkeeping (`attempts`, `last_error`, `published_at`) is also
masked, so the checksum is the same whether or not the outbox publisher has
already drained the queue.

What the canonical dump masks (QA M1): an explicit allow-list, `VOLATILE_FIELDS`
and `VOLATILE_JSON_KEYS` in `minitos_core/scenarios/base.py` and
`execution/scenarios.py`. Every other value is compared literally, including the
seeded business times `CarrierVisit.eta`/`ata`/`etd`/`discharge_list_received_at` (before M1
every datetime and every ISO-looking string was blanked, so moving them by three
days went unnoticed). A masked value still shows whether it is set: `null` stays
`null`, anything else becomes `"<volatile>"`. Only the outbox delivery
bookkeeping is masked unconditionally (`ALWAYS_MASKED_FIELDS`).

| Service | Masked model fields (wall clock or per-run ids) |
| --- | --- |
| MiniTOS | carriervisit `created_at`, `last_updated`; che `state_updated_at`; containervisit `last_updated`; currentsignalvalue `recorded_at`, `source_timestamp`; enterprise, site `created_at`, `updated_at` (site also `published_at`); layoutversion `created_at`, `updated_at`, `published_at`; operationalstateinterval `started_at`; orderrouteplan `calculated_at`; order `released_at`; integrationoutbox `event_id`, `created_at`; siteconfigurationsnapshot `checksum`, `created_at`; scenarioresetepoch `epoch`, `created_at` |
| terminal-oes | inboxevent `event_id`, `received_at`, `processed_at`; enterprise/site projection `created_at`, `updated_at` (site also `snapshot_checksum`, `last_reconciled_at`); simulationsession `configuration_checksum`, `created_at`, `updated_at`; executionorder `released_at`, `started_at`, `created_at`, `updated_at`; equipmentstate `last_seen_at`; dispatchassignment `assigned_at`; equipmentcommand, outboxevent `created_at`; commandresultreceipt `received_at`; handoff `created_at`, `updated_at`; scenarioresetepoch `epoch`, `created_at` |

Masked JSON keys (any depth, both services): `event_id`, `occurred_at`,
`generated_at`, `published_at`, `snapshot_checksum`, `reset_epoch`, and the
wall-clock copies `state_updated_at`, `created_at`, `updated_at`, `released_at`
(OES also `checksum`). Tests run a reset with the wall clock moved three days
ahead and expect the same dump, so a new wall-clock field fails the test until it
is added to the list with a reason; shifting `eta`, `ata` or `etd` by three
days must change the checksum.

## Yard block BLOCK01 (D-115)

Release note: **the testing server must run `make scenario-reset` after this is
deployed.** The seed changes (BLOCK01 is now labelled `ODD_NUMBERS`, so its piles
are retagged as 20'-only), and the slot codes of every yard order change with it.
There is no data migration: a database that is not reset keeps its old layout and
its old slot codes. The OES event fixture is regenerated in the same change.

* **Cells.** Ten physical 20' cells (`Pile.bay` 1..10) x 4 rows x 3 tiers: 120
  slots, 40 on the ground, for 20' boxes. They run end to end at the existing
  pitch (6.058 m + 0.4 m clearance), 64.18 m in all. The cells are labelled by
  `StorageGrid.ODD_NUMBERS`: **1, 3, 5 ... 19**, unpadded strings
  (`get_bay_name` = `str(initial_bay + (logical - 1) * 2)`). `Pile.bay` stays the
  physical index; the label is display only. Slot codes, the inventory slot name
  and `Pile`/`Position` names use the label (`BLOCK01.7.3.01`, `BLOCK01-7-3-1`).
* **Even labels.** 2, 4 ... 18 are 40' addresses laid over two neighbouring
  cells. They are not `Pile` rows and have no occupancy: they are derived by
  `services/yard_geometry.yard_grid_geometry(grid)` as `even_bays` entries (9 per
  row, 36 for BLOCK01), centred on the join of their two cells and 12.516 m long
  (2 x pile length + clearance; a 12.192 m box sits inside). The 40' capacity
  is 60 slots / 20 on the ground (the pairs 2, 6, 10, 14, 18 do not overlap).
  Reserving a 40' address, and the blocking between a 40' and its two 20'
  cells, is POL-16; until then a 40' box has no slot on BLOCK01.
* **Payload.** The same function feeds two consumers, so no client derives a
  pile centre or an even-bay extent: the layout-assets GET
  (`/minitos_core/locations/<id>/layout-assets/`, the yard-block asset's
  `storage_grid.piles` and `storage_grid.even_bays`, read by the Godot terminal)
  and the Site snapshot (`layout.piles` with the added keys `bay_name`,
  `row_name`, `length_m`, `width_m`, and `layout.even_bays`; OES passes both to
  the equipment console). `even_bays` fields: `storage_grid_id`, `bay_name` and
  `label` (the same string), `row`, `row_name`, `latitude`, `longitude` (the
  centre), `length_m` (along the bay axis), `width_m`, `spans` (the two cell
  labels), `allows_20` (false), `allows_40`, `allows_45` (true). Additive only.
* **Size rule.** On an `ODD_NUMBERS` grid `Pile.save` makes every pile 20'-only.
  Grids with `NUMBERS` naming keep the parity rule (odd = 20', even = 40'/45').
* **Compact fill** (D-115, opt-in, data not code). A block asset's
  `LayoutAsset.metadata` can switch discharge planning from the seeded random draw
  to a fill in a configured order:

  ```json
  {"slot_fill": "compact",
   "slot_fill_order": [{"bay_label": "5", "rows": [1, 2, 3, 4]},
                       {"bay_label": "7", "rows": [1, 2, 3, 4]},
                       {"bay_label": "9", "rows": [1, 2, 3, 4]}]}
  ```

  `yard_planning.slot_fill_key` ranks a slot by its place in `slot_fill_order`
  (entry, then that entry's `rows`; no `rows` means every row, row 1 first). Slots
  the order does not name follow, lowest label first (by value), then row; the
  last tie-break is the slot's pk, so the result never depends on the seed (D-016).
  Ground (tier 1) is still filled before tier 2, with no floating stacks, held and
  reserved slots are skipped, and slots are handed to the containers in discharge
  order. Without `"slot_fill": "compact"` the draw is the seeded random one
  described above, unchanged. Malformed entries are ignored. Labels are the
  block's own labels (unpadded strings, see Cells).
  The fallback for slots the order does not name is the one place the label
  direction is code: lowest label first, rows ascending. If the label direction
  changes (`bay_order` / `initial_bay`), or a different direction is wanted, the
  order must list every slot it needs, because the fallback will not follow it.
  The block asset's `metadata` is writable through the layout-asset API, and a PUT
  or PATCH replaces it as a whole: any `metadata` value that does not contain the
  `slot_fill` key (`{}`, or a partial value such as `{"editor_generator": ...}`)
  drops the switch and the block goes back to the seeded random draw. A PUT or
  PATCH that omits `metadata` leaves it as it was, and the editor keeps the switch
  because it sends the existing metadata back. The dropped switch stays off
  until the next scenario reset (`make scenario-reset`), which writes the seed's
  metadata again (a database that is not reset keeps whatever metadata it has).
* **The demo seed's value is set by D-121.** `import_v1.SLOT_FILL_METADATA` sets
  bay 5 (rows 1-4), then bay 7 (rows 1-4), then bay 9 (rows 1-4). It is only
  seed data: it is not derived from, and the planner does not assume, any
  position of the truck lane (`BLOCK01-TL.01`) along the block. To change the
  order, change the metadata (here, or on the block asset), not the planner.
  The seed writes this metadata at scenario reset, so a database that is not
  reset keeps the metadata it already has (see the reset note above).

## Migrating a database in place (no reset)

A database that is migrated instead of reset gets the TCL-010c lane codes
(`QC01-L1`, `BLOCK01-TL`) from data migration 0049 on the live layout rows and,
since BL-53a, from 0051 in every published site snapshot, with the checksum
recomputed. A not-yet-delivered `configuration.published` event gets the new
checksum too. An OES projection that already synced that revision keeps the old
codes until the next publish; `make scenario-reset` republishes. A delivered
event keeps the old checksum, so replaying it against the rewritten snapshot
(for example onto a fresh OES with an empty inbox) fails OES checksum
validation ("checksum does not match the event"); recover with a new publish.

## Event fixture for terminal-oes

`apps/terminal-oes/execution/fixtures/scenario_import_v1_events.json` holds the
events a fresh seed publishes, so OES tests replay the real payloads. A MiniTOS
test fails when the seed changes; regenerate with

```bash
cd apps/minitos
python manage.py scenario_export_events --settings=minitos_site.settings_test \
  > ../terminal-oes/execution/fixtures/scenario_import_v1_events.json
```
