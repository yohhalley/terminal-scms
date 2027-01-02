# Message contracts (TCL-005)

Shared, service-neutral contract artefacts. Docker images copy only one app
directory, so tests that read this folder skip with a reason under `make test-*`;
CI and local runs from a full checkout use it.

## `schemas/scms.execution.event.v1.schema.json`
The OES -> MiniTOS execution event envelope as decided in the TCL-002 backend
review (section 2.7) and vault decision T-006. `terminal.id` is required because
MiniTOS `apply_execution_message` reads it.

D-056 CT-1 (still v1): `step_skipped` is added to the `event` enum, with required
`reason`, `detail`, `wait`, `skipped_step`, `skip_id`, `stuck_since_ms`,
`affected_che_ids`, `container_visit_id` and `container_number` (optional
`handoff_id` and from/to CHE). Optional `synthetic` and `skip_id` are allowed
on `container_transferred`, `container_dropped` and `leg_completed`.
`SkippedStep` is the closed list `tt_drive_to_source`, `qc_cycle`,
`rtg_positioning`, `tt_drive_to_destination`, `rtg_drop` (`qc_cycle` is the QC
discharge cycle; never `qc_hold`). `wait` is the closed list `W1`, `W2`, `W3`,
`W4`, `STALL` and is not part of `SkipId`.

QA M2 added the optional top-level `reset_epoch` string (additive, still v1).
OES sends it only after `make scenario-reset` stored a reset epoch; MiniTOS then
ignores an event whose `reset_epoch` is not its own stored epoch (see
`docs/SCENARIO_RESET.md`). The goldens are produced without an epoch, so they do
not carry the key. Producer check: `execution/test_scenario_reset_isolation.py`
(a stamped event validates against the schema); consumer checks:
`minitos_core/test_contract_execution_events.py` (goldens with the current epoch
apply, goldens without it are ignored under a fence).

The three MiniTOS -> OES envelopes (`scms.site.created.v1`,
`scms.site.configuration.published.v1`, `scms.order.released.v1`) have no
schema in this folder yet, but carry the same optional top-level `reset_epoch`
(same pattern `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$`) under the same rule. Any new
MiniTOS <-> OES envelope that reaches the other service's consumer must be
stamped (`services.reset_epoch.stamp()`), or it is dropped after every fenced
`make scenario-reset` (BE review N-4/N-6 on #28).

D-127 (additive, still v1): `scms.order.released.v1` `data.order` carries
`carrier_visit_ids`, the MiniTOS vessel visits the order is tied to, so OES can
stop dispatching it once one of them is no longer In Operation (see
`apps/terminal-oes/docs/UNS_CONTRACT.md`). Producer check:
`minitos_core/test_d127_closed_visit_release.py`; consumer check:
`execution/test_d127_closed_visit_dispatch.py`.

D-138 Track 2 (additive, still v1, PR #193): `scms.order.released.v1` `data.order`
also carries `work_queue_id`, the MiniTOS QC work queue of the order, and
`crane_id`, the quay crane of that queue (D-098: one queue per QC per vessel
visit). Both are integers or null: `work_queue_id` is null when the order has no
work queue, and `crane_id` is null when the order has no work queue or its queue
has no crane. Orders released before these fields existed carry neither key. OES
groups the dispatch-window EDT, busy anchor and starvation guard per QC work
queue (keyed together with the vessel visit) from `work_queue_id`, falls back to
`crane_id`, and keeps the earlier per-visit grouping when neither is present.
Producer check: `minitos_core/test_d138_track2_followups.py`; consumer check:
`execution/test_d138_track2_followups.py`.

S1 of the spreader side-view plan (additive and optional, still v1): the QC leg
(the STS handle leg) in `scms.order.released.v1` `data.legs` carries
`vessel_slot`, the vessel end of the QC move (its start on discharge, its end on
load):

    "vessel_slot": {"bay": 33, "row": 6, "tier": 82, "stow": "0330682", "deck_or_hold": "deck"}

`bay`, `row` and `tier` are the ISO 9711 numbers from the MiniTOS vessel slot's
`logical_address` (integers), `stow` is its 7-digit BBBRRTT code, and
`deck_or_hold` is derived in MiniTOS from the tier (`deck` for tier 80 and
above, `hold` below). The key is absent on every other leg, and on a QC leg
whose vessel slot is not a real BBBRRTT slot (planning's placeholder with
`stow: null`). Orders released before this field existed carry no `vessel_slot`;
consumers that do not know the key ignore it. No JSON schema exists for
`scms.order.released.v1`, so there is no schema or golden file to change.
Producer check: `minitos_core/test_s1_vessel_slot_release.py`; consumer checks:
`execution/test_s1_vessel_slot_release.py` (OES stores the leg whole) and
`apps/historian/tests/test_s1_vessel_slot_release.py`.

## `schemas/scms.visit.status_changed.v1.schema.json`
TCL-003b (S2 slice of D-026, timestamps per D-024): the MiniTOS -> UNS visit
milestone event. One event per saved status change of a carrier visit (vessel,
barge, truck, train) or a container visit, including the first status at
creation (`from_status` null). Topics, QoS 1, not retained:

    scms/v2/{enterprise}/{site}/tos/carrier-visits/{id}/status-changed
    scms/v2/{enterprise}/{site}/tos/container-visits/{id}/status-changed

The hyphenated lowercase-kebab topic segments (`carrier-visits`,
`container-visits`, `status-changed`) are intentional and match the
lowercase-kebab enterprise/site codes.

Envelope (docs/ARCHITECTURE.md synchronization rule 7):
- `schema`: name and version (`scms.visit.status_changed.v1`), as every SCMS event;
- `event_id`, `occurred_at` (MiniTOS wall clock at the save), `enterprise`, `site`, `terminal`;
- `aggregate` `{type, id, revision}`: `type`/`id` equal `data.entity_type`/`entity_id`;
  `revision` is the visit's `status_revision` column, +1 per event of that visit
  (1 = creation), so it strictly increases per aggregate;
- `causation_id`: the triggering message id (the OES execution `event_id`), else null;
- `correlation_id`: inherited conversation id: the OES message's `correlation_id`
  (else its `event_id`) or the HTTP `X-Correlation-ID` header; without one it
  equals this event's `event_id`.
  `correlation_id`/`causation_id` sit at the top level as in
  `scms.execution.event.v1` (`scms.order.released.v1` doesn't carry them yet).

`occurred_at` stays wall-clock time, as in every MiniTOS envelope: it is when
MiniTOS committed the fact (the historian and the outbox order rely on it),
MiniTOS has no simulation clock, and most changes (API, admin, scenario seed)
have no sim time. `data.sim_time_ms` carries the simulation time alongside it
when the change was caused by an OES execution event that sends
`source_sim_time_ms`; it is null otherwise (no OES cause, or OES didn't send
it, which is the case today). QA M2: the optional top-level `reset_epoch` is
stamped with the same helper as the other MiniTOS envelopes while a
scenario-reset epoch is stored. `data.source` is one of `minitos.api`,
`minitos.admin`, `minitos.scenario`, `minitos.system`, `oes.execution`.

Same-transaction outbox, as `order.released`: the outbox row is written in the
transaction that saves the status, so a rolled-back change is never published
and a committed one keeps its event; a same-status save publishes nothing.
Producer `minitos_core/services/status_events.py`; contract test
`minitos_core/test_contract_status_events.py` validates every produced payload
and topic and the per-aggregate revisions (skips without this folder, fails
under `SCMS_CONTRACT_STRICT=1`) and checks the status/source enums against the
models.
Consumer (D-127): OES `execution/services/ingestion.py`
`ingest_visit_status_changed` keeps carrier-visit statuses only (container-visit
events are ignored); `execution/test_d127_closed_visit_dispatch.py` validates
its test payload against this schema.

D-056 CT-1 / BL-37b (still v1): optional `data.milestone`, `data.synthetic`,
`data.skip_id` and `data.discharged_at_ms` carry the Discharged milestone at a
QC→TT landing **without a new visit status** (the visit stays `OnEquipment`).
A Discharged event requires `milestone` `Discharged`, `from_status` and
`to_status` `OnEquipment`, `discharged_at_ms` (sim ms) and `container_visit`.
`synthetic` and `skip_id` are set when the landing was a simulator skip. The
existing OnEquipment→AtYard status event covers "In yard" at the drop.

## `golden/scms.execution.event.v1/*.json`
One full leg (`leg_dispatched` ... `leg_completed`) exactly as the real OES outbox
publisher (`publish_outbox._publish_batch`) puts it on the wire: topic, QoS,
retain flag and JSON payload. Only `event_id` and `data.occurred_at` vary per run;
the producer test ignores those two fields when comparing.

- Producer test: `apps/terminal-oes/execution/test_contract_execution_events.py`
  fails if OES output drifts from the files.
- Consumer test: `apps/minitos/minitos_core/test_contract_execution_events.py`
  feeds the files to the real MiniTOS consumer. It rebinds only id **values**
  (order, leg, CHE, position, site, terminal) to its own database and never adds
  or removes keys, so a missing field stays missing.

## `golden/scms.execution.event.v1/handoff/*.json`
TCL-003a hand-off events, written from the real OES producer driven through
TCL-003a's own scenario (`execution/test_handoffs.py`): `container_transferred`
QC->TT and TT->RTG (T-006) and `handoff_exception` with reason
`SIMULATOR_FAILURE` and `detail` "no TT within 300 s" (T-007/D-013, D-017; D-017
supersedes `NO_TT_TIMEOUT`). That golden is a W1 (QC waits for the TT). Any waiter
may report `handoff_timed_out` (QC or TT at H1, TT or RTG at H2); the `detail`
names the absent type (`no <QC|TT|RTG> within <N> s`) and N is that type's
session timeout. An RTG report (W4) cannot be due until after the leg's positioning
(gantry + empty trolley return, bounded by `Sim/Timing/RtgPositioningS`) has
ended (D-052, D-152). A CHE that
keeps waiting re-reports `handoff_timed_out` every timeout period until the
wait ends (D-059). `data.handoff_id` is also ignored when comparing (derived from the
session pk). Producer test `execution/test_contract_handoff_events.py`, consumer
test `minitos_core/test_contract_handoff_events.py`; both skip until TCL-003a is
merged. The schema requires `handoff_id`, `from_che_id`, `to_che_id` (and the
D-015 names) on `container_transferred`, and `handoff_id`, `reason`, `detail` (and
the names) on `handoff_exception`, where `reason` is the D-017 enum
(`SIMULATOR_FAILURE` today). MiniTOS rejects a missing reason (`reason_required`)
or an unknown one (`reason_unknown`) and accepts a missing `detail`
(`allOf`/`if`/`then`, supported by the stdlib validator in the OES test).

The goldens were regenerated from TCL-003a (baf3adf4aff5): every envelope carries
`terminal {id, code}`, `container_picked_up` carries `data.container_visit_id`, and
events carry `che_name` (D-015); hand-off events also carry `from_che_name` and
`to_che_name` (required there). The MiniTOS consumer rejects a `container_visit_id`
that is not the order's own visit, so the consumer tests rebind it too.

## `golden/scms.execution.event.v1/failure/*.json`
`leg_failed` written by the real OES producer after a Godot `failed` result on the
Sparkplug result path: `01_leg_failed_with_detail` (Godot sent
`Command/Result/Detail`, so OES puts it in `data.detail`) and
`02_leg_failed_without_detail` (empty detail, so the key is left out).
`data.reason` is Godot's raw `Command/Result/Reason` code. `data.detail` is an
optional free string in the schema. The detail behaviour arrives with TCL-028
(PR #20); `01` was generated on TCL-028 5e36047. Producer test
`execution/test_contract_failure_events.py`: the with-detail check is skipped while
TCL-028 is not merged and fails under `SCMS_CONTRACT_STRICT=1`. Consumer test
`minitos_core/test_contract_failure_events.py` replays `leg_dispatched`,
`leg_started` and each failure golden through MiniTOS. Added for TCL-028 8d4ecee
(Tech Lead decisions): `03_leg_failed_unspecified_reason` (a failed result without
a reason gives `reason` "UNSPECIFIED"; `data.reason` stays a free string, only
`handoff_exception` restricts it) and `04_order_cancelled_container_mismatch` (a
cancelled result naming another container is applied, with the mismatch note in
`data.detail`). Their producer checks also skip until TCL-028 is merged and fail
under strict mode. Regenerate (on a branch with
TCL-028) with
`SCMS_UPDATE_GOLDEN=1 python manage.py test execution.test_contract_failure_events`.

TCL-034b adds `05_leg_exception_simulator_failure`: a Godot `failed` /
`SIMULATOR_FAILURE` stall on a live leg with no pending hand-off. OES emits
`leg_exception` (`reason` `SIMULATOR_FAILURE`, `detail` "no progress on <CHE>
within N s", N from the session's `leg_stall_timeout_s`) instead of
`leg_failed`. The schema requires `reason`, `detail` and `leg_id`; `reason` is
the same D-017 enum as `handoff_exception`. Producer check
`execution/test_contract_handoff_events.py` (`test_leg_exception_matches_golden_and_schema`);
consumer check `minitos_core/test_contract_handoff_events.py`. Regenerate with
`SCMS_UPDATE_GOLDEN=1 python manage.py test execution.test_contract_handoff_events`.

Regenerate after an intended producer change, then review the diff:

    cd apps/terminal-oes
    SCMS_UPDATE_GOLDEN=1 python manage.py test execution.test_contract_execution_events execution.test_contract_handoff_events

Known-bug tests are marked `expectedFailure`; set `SCMS_CONTRACT_STRICT=1` to see
the real failures. When a bug is fixed the test reports "unexpected success":
remove its marker in the same change.


## Sparkplug timing: `Sim/Timing/RtgPositioningS` and `RtgHold{Min,Max}S` (TCL-034e, D-058, D-152)

Godot publishes `Sim/Timing/RtgPositioningS` and `Sim/Timing/RtgHold{Min,Max}S`
as `Int64` (whole seconds of sim time, rounded up) in NBIRTH. Under D-152
(T-RTG), RTG moves are no longer padded to a fixed 30 s + 30 s cycle: each move
runs position-based gantry (`ceil_0.1(5.0 + steps * 6.4 / (130/60))`, 0 s on
same bay / first move / `fast`), followed by timed empty trolley return from
the previous set-down row, then the spreader path (including 2.0 s landing
dwell and `hoist_up_clear` inside the leg, with `State/Working` and
`State/IsDispatched` kept true until `completed`). NBIRTH reports the
layout-derived worst-case positioning bound (`RtgPositioningS` = worst
full-block gantry + worst empty return; e.g. 42 s on a 4×3 block, 123 s on a
6×5 block, 140 s missing-layout fallback, 1 s on `fast`) and shortest/longest
spreader path (`RtgHold{Min,Max}S`; e.g. 24..40 s on 4×3, 33..63 s on 6×5,
24..70 s missing-layout fallback, 2..3 s on `fast`), scaled when a slower RTG
lift speed is configured. The RTG no-show clock (W4) starts when the leg's
actual positioning (gantry + empty return) ends and the RTG is ready to pick
(D-052). `SIMULATOR_RTG_HOLD_WAIT_*` / `SIMULATOR_RTG_WAIT_*` env overrides
are ignored with a warning. The
execution-event goldens above do not carry this metric (it is Sparkplug,
not an OES→MiniTOS envelope). OES does not persist it on the session;
MiniTOS does not consume it. See `apps/terminal-oes/docs/UNS_CONTRACT.md`.

With the no-show switch on, hand-off waits (W1 to W4) pause the stall
clock; each waiting period starts its own no-show clock. With the switch
off, the stall clock keeps running in open hand-off waits (D-060); after
`LegStallTimeoutS` only the waiting leg fails with `SIMULATOR_FAILURE`,
and the counterpart keeps its leg until OES cancels it. A CHE that keeps
waiting re-reports `handoff_timed_out` every timeout period until the
wait ends (OES cancel of the waiting leg, or, once built, a D-056 skip)
(D-059). One CHE reports per `HandoffId` (the giver on a same-tick tie);
its repeats use the same command id as its first report (for the TT at
H2, the `assign_handoff` id).

## Sparkplug: QC real-slot discharge and position-based timing (D-152 T-QC / S6)

Pin: `contracts/sparkplug/tcl-002.7-qc-discharge.json`. `Contract/Version` stays `tcl-002.7`; the metrics are additive. **S6 delivered by #232; S7 computes the QC ideal from the stored geometry:** #232 sends the `qc_discharge` geometry metrics and stores `qc_geometry`, which is copied to `leg_started`. Godot implements this section. OES resolves the geometry once at dispatch from the session-frozen snapshot and sends one complete set on every `qc_discharge` DCMD (QoS 1, not retained), rounding metres to 3 decimals. Godot ignores these metrics on every other command type.

| Metric | Sparkplug type | Unit | Real geometry | Fallback |
|---|---|---|---|---|
| `Command/PickHeightM` | Double | m above quay apron, up positive; may be negative | S2 pick_height_m | 18.1 |
| `Command/TrolleyOffsetM` | Double | m from quay truck lane centre, positive toward the vessel | S2 trolley_offset_m | 45.0 |
| `Command/BelowDeck` | Boolean | none | S2 below_deck; always sent, including false | omitted |
| `Command/CoamingTopM` | Double | m above quay apron | cross_section coaming_top_m | omitted |
| `Command/NeighbourTopM` | Double | m above quay apron | deck: highest deck tier if a deck row lies between the pick and the quay, else coaming; hold: coaming | omitted |
| `Command/QcGeometryFallback` | String | none | omitted | non-empty comma-separated S2 flags that caused the fallback, without reach flags, in S2 order, no spaces |

| Result | Sparkplug type | Rule |
|---|---|---|
| `Command/Result/QcGeometryFallback` | String | On the QC started result only, when Godot used fallback geometry: the value OES sent, invalid_command_metrics, or vessel_slot_missing for a legacy command missing either existing geometry metric. Informational; OES keeps it in CommandResultReceipt.raw_metrics. |
| `Command/Result/Event = handoff_resumed` | String | Once, with Work/State = holding, when the QC leaves waiting_for_tt because the TT normally arrived. Informational; OES adds handoff_resumed to INFORMATIONAL_EVENTS. While the command is open, its Work/State is recorded and it ends the waiting_for_tt span; once the command is closed (complete, failed or cancelled), its Work/State is ignored and the receipt is still informational, not rejected. It creates no new execution event type. |

- **Legacy:** a command with none of the four new metrics keeps the previous geometry inference from the two existing metrics (absent ones default to 18.1 m and 45.0 m), with the new timing.
- **Invalid:** null, a wrong type (numeric strings and booleans are not numbers), a non-finite value, a negative trolley offset, a partial set, or a fallback flag together with real-geometry metrics makes Godot warn and use the whole placeholder move: 18.1 m pick, 45.0 m trolley, above deck, `h_clear` 19.6 m, `h_top` 21.6 m, reported as `invalid_command_metrics`. The command is not rejected.
- **Clearance:** `h_obstacle = max(pick, 4.1, coaming, neighbour_top)`, `h_clear = h_obstacle + 1.5`, `h_top = h_clear + 2.0`.
- **Stored geometry (S6, #232):** OES stores `command.payload.data.qc_geometry` and copies it to `leg_started.data.qc_geometry` (optional, `scms.execution.event.v1`). S7 identifies a QC discharge leg by that stored geometry. If Godot reports `invalid_command_metrics`, the event copy records the placeholder fallback; the command keeps its original record.
- **Cycle:** no fixed QC hold in realistic or fast. Order: `acknowledged`, `started`, `container_picked_up`, optional `waiting_for_handoff` and `handoff_resumed`, `handoff_completed`, `completed`. The QC waits for a late TT above the lane; the TT is released at unlock, and the QC stays busy until `hoist_up_clear` ends. `Work/WaitUntilSimMs` is 0 for the QC. No `handoff_resumed` is sent on a W1 skip or a TT stall skip, which force the deposit and complete in the same tick. Start a fresh session after deploying.
- **Lift speeds:** the bootstrap snapshot's `projection.equipment.types[]` carries `lifting_speed_empty_m_per_min` and `lifting_speed_full_load_m_per_min` (numbers, m/min) for every equipment type. `0.0` means not configured; missing keys on older snapshots and invalid values also use the defaults, independently for each speed. Overrides apply in realistic only. Lift speeds are not command metrics.
- **Bounds:** NBIRTH `Sim/Timing/QcCycleMinS` and `Sim/Timing/QcCycleMaxS` (`Int64`, whole seconds, rounded up) are the shortest and longest full QC cycle, `started` to `completed` without a truck wait, over five fixed representative moves and every loaded QC's lift speeds. Defaults: realistic 48 and 132 s, fast 3 and 4 s. They are reference bounds for warnings and tests, not typical productivity; no move is cut short by them. Recomputed at bootstrap, on profile change and after checkpoint restore.
- **Migration:** during the transition, `Sim/Timing/QcHoldMinS` and `Sim/Timing/QcHoldMaxS` are deprecated aliases with the same type and values. Before D-152 they were the fixed hold range. The s1-slice reader prefers the new pair, reads the old pair only when neither new key is present, and fails if only one new key is present. `SIMULATOR_QC_[HOLD_]WAIT_*` and their aliases are ignored with a warning.

## `golden/scms.execution.event.v1/skip/*.json` and `golden/scms.visit.status_changed.v1/`

D-056 CT-1 goldens, **added** next to the existing ones (the 002.4
`handoff/03_handoff_exception_simulator_failure` and
`failure/05_leg_exception_simulator_failure` goldens stay until BE-4):

- `skip/01_step_skipped_wait_w1` — a W1 wait skip (`skipped_step` `tt_drive_to_source`,
  `detail` "no TT within 300 s", F2 `stuck_since_ms` / `affected_che_ids` for QC and TT)
- `skip/02_step_skipped_stall_qc_cycle` — a stall skip (`skipped_step` `qc_cycle`,
  `wait` `STALL`, `detail` "no progress on QC01 within 600 s")
- `skip/03_container_transferred_synthetic` — QC→TT transfer with `synthetic` and `skip_id`
- `skip/04_container_dropped_synthetic` — yard drop with `synthetic` and `skip_id`
- `scms.visit.status_changed.v1/01_discharged_synthetic` — Discharged milestone,
  status stays OnEquipment, `synthetic` and `skip_id` set

These fixtures are hand-written against the schemas (OES and MiniTOS do not yet
produce them; that is BE-1 / BE-2 / BL-37b). Schema-only tests
`execution/test_contract_skip_events.py` and
`minitos_core/test_contract_skip_events.py` validate every new golden and reject
`qc_hold`, a missing F2 field, and a Discharged event that changes status.
They must not be fed to today's MiniTOS consumer: an unknown event fails the
inbox row with no retry.

`SkipId` values in the skip goldens are `uuid5(Session/Id, HandoffId + ":" +
SkippedStep)` for the documented session id in
`contracts/sparkplug/tcl-002.5-skip.json`.

## `scms.site.execution-context.v1` (D-152 / S1b)

Compact, epoch-tied MiniTOS event carrying the layout and crane geometry needed
by read-only Historian consumers (T-RTG KPI alignment and S7 QC OEE) without
reading OES's live snapshot table. Additive; does not change
`scms.site.configuration.published.v1` or `scms.site.execution-snapshot.v1`.

- **Producer:** MiniTOS `publish_site_configuration` (`site_sync.py`), in the
  same transaction as `scms.site.configuration.published.v1`, using the same
  envelope builder (`reset_epoch` stamped when a fence is active).
- **Topic and retention:** `scms/v2/{enterprise}/{site}/tos/execution-context`,
  published with **`retain=True`** so a Historian that subscribes late still
  receives the epoch's context immediately on subscribe (with its original
  producer `occurred_at` and `reset_epoch`). `clear_retained_mqtt` clears all
  retained `scms/#` topics before each scenario reset, and the new epoch's
  configuration is published after that clear, so the retained copy present
  after a reset belongs to the new epoch. The UNS retain policy classifies this
  topic as retained, and the post-reset check requires the retained payload to
  carry the current `reset_epoch`.
- **Historian:** in `KNOWN_UNS_EVENT_SCHEMAS` (`apps/historian/historian/ingest.py`),
  stored in both `uns_raw` and `uns_event`.
- **Data fields:**
  - `configuration_revision` (int), `snapshot_checksum` (string)
  - `storage_grids`: `[{"code", "max_block_tier", "bay_naming", "initial_bay"}]`
  - `rtg_lift_speeds`: `[{"che_id", "che_name", "lift_empty_m_per_min", "lift_laden_m_per_min"}]` (0.0 = default)
  - `vessel_profiles`: carried through verbatim from the execution snapshot when present (`null` when absent)
- **Consumer selection rule:** query by `reset_epoch`. Compare the context
  event and the move on one clock: the Historian `received_at` of both, when
  `uns_raw` has it for the move and for every context event in the epoch.
  The move's `occurred_at` is stamped by OES from the sim clock and runs ahead
  of wall time when the time scale is above 1, while the context `occurred_at`
  is MiniTOS wall time. If `received_at` is missing, fall back to producer
  `occurred_at`. Pick the latest event at or before the move; if none in the
  epoch is earlier than the move, use the earliest event in that epoch. A run
  with no `reset_epoch` (`""`) returns no KPI payload.

## Versioning rule (D-056 CT-1)

Enum widening and optional fields are allowed in v1 because the producer and
the consumer ship together. Both `scms.execution.event.v1` and
`scms.visit.status_changed.v1` stay v1 for this change.

**Deploy order:** MiniTOS, then OES, then Godot. An unknown execution event
makes MiniTOS fail the inbox row with no retry, so MiniTOS must understand
`step_skipped` before OES emits it, and OES must be ready before Godot
publishes tcl-002.5 skip results.

## Sparkplug: `tcl-002.5` skip metrics and `Sim/FaultInject`

Machine-readable pin: `contracts/sparkplug/tcl-002.5-skip.json`. Types and the
closed `SkippedStep` / `SkipWait` lists are copied there so GD-1 can build
against them. `SkipWait` is not part of `SkipId`.

NBIRTH `Sim/FaultInject` (String, test-only, GD-3) is the canonical sorted
fault spec (`freeze:<CHE>[@<sim seconds>]`, entries sorted by CHE name,
`@seconds` always written) or `""` when unset. It is refused unless
`SIMULATOR_TIMING_PROFILE=fast`. It does not by itself bump `Contract/Version`.

## Sparkplug: `tcl-002.6` RTG block-check pass (D-128 B)

Machine-readable pin: `contracts/sparkplug/tcl-002.6-block-check.json`. A minor
bump on top of `tcl-002.5` (everything there is unchanged): an accepted RTG
receiver leg's `started` result carries the optional
`Command/Result/BlockCheck` (String, `<RTG block>=<move block>`, e.g.
`BLOCK01=BLOCK01`), so QA and e2e can tell "check passed" from "check never
ran". It is not an operator or demo event. It is absent on every other result,
on QC and TT results, and on a refused leg.

- **Producer:** Godot `HeadlessSimulator.gd` (`_rtg_block_check`). The RTG block
  is the bootstrap `equipment_state[].block_code`; the move block is the block of
  `Command/DestinationPositionCode` (`BLOCK01.7.3.01` or `BLOCK01-03-02-1`), else,
  only when no destination code is sent, of the `-TL` lane in
  `Command/TransferPositionCode`.
- **Refusals (event `failed`):** a real mismatch (D-128 A) keeps
  `rtg_block_mismatch`, detail `RTG does not serve block <block>`. An unreadable
  block (D-128 C) uses the new reason `rtg_block_unknown`, detail
  `RTG block is unknown` (no `block_code`) or `Block of the move is unknown`
  (a destination code that names no block, or neither a destination nor a
  `-TL` lane code), or `Lane of the move is unknown` (D-129: a
  `Command/TransferPositionCode` that is sent but yields no block, e.g.
  `BLOCK01-TL.01`, `BLOCK01.TL`, `QC01-L1` or empty, even when the destination
  slot is readable; no lane code sent at all with a readable destination still
  lets the destination decide). A session bootstrapped without `block_code` refuses every
  RTG leg with `rtg_block_unknown` until it is reset. OES passes both reasons
  through unchanged (order `failure_reason`, `leg_failed` `reason`).
- **Consumers:** OES applies the result as before, keeps the value in
  `CommandResultReceipt.raw_metrics` and reads it with
  `execution.services.contract_version.block_check_of`; there is no version gate
  (it is informational). MiniTOS does not consume it. The s1-slice e2e run checks
  that the RTG `started` receipt recorded `BLOCK01=BLOCK01`.
- **Checks:** Godot `test_headless_sim.gd` (`_test_d128_*`), OES
  `execution/test_block_check_d128.py`, `tests/e2e/test_s1_slice.py`
  (`BlockCheckProbeTests`).
- **Deploy order:** OES before Godot is safe either way (OES accepts any
  `tcl-002.x` and ignores the metric beyond storing it).

## Site execution snapshot: `vessel_profiles` (S1b, additive, still `scms.site.execution-snapshot.v1`)

The stored execution snapshot gains one additive top-level key, `vessel_profiles`. `scms.site.configuration.published.v1` is unchanged and still carries only the revision, checksum and snapshot path. Existing snapshot consumers read named keys (`layout`, `equipment`, `location`) and ignore the new key.

- `quay`: `quay_height_above_water_m`, `lane_centre_to_quay_face_m`, and `qc_reach` (`outreach_m`, `lift_above_rail_m`, `lift_below_rail_m`, `waterside_rail_setback_m`, `rail_top_above_quay_m`, `source` = `typical` or `recorded`). `null` when the site has no quay profile.
- `vessels`: one entry per `VesselProfile`, keyed by `vessel_name`: `loa_m`, `beam_m`, `draft_m`, `main_deck_above_keel_m`, `hatch_coaming_height_m`, `tank_top_above_keel_m`, `tier_pitch_m`, `row_pitch_m`, `bay_pitch_20ft_m`, `deck_rows`, `hold_rows`, deck and hold tier ranges, `bay_min`, `bay_max`. Hull heights are above the keel. `loa_m` is not read by berth validation.
- `visits`: vessel visits of the site that are not `Departed`, plus a `Departed` visit while at least one order tied to it exists. Each entry has `carrier_visit_id`, `visit_name`, `vessel_name`, `side_alongside` (`port`, `starboard` or `null`), `quay_face_to_side_gap_m`, `berth` (`code`, `water_side`, `axis_heading_deg`, `start_bollard` and `end_bollard` with `code` and `chainage_m`, or `null`), `bow_direction` (`along_axis` = `increasing_chainage` or `decreasing_chainage`, `heading_deg`, `compass`, or `null`), `status`, and `profile_status` (`present` or `missing`).
- `bow_direction`: `water_side` is left or right looking toward increasing chainage. With water on the left, port alongside points the bow opposite to increasing chainage and starboard the same way; water on the right reverses that. `bollard_direction` is not used. Null if `water_side`, `side_alongside` or the berth is missing.

Producer: MiniTOS `services/site_sync.build_execution_snapshot` via `services/vessel_profiles.py`. The OES replay fixture `apps/terminal-oes/execution/fixtures/scenario_import_v1_events.json` includes the seeded section.

## Site execution snapshot: lift speeds on `equipment.types` (D-152 T-QC, additive, still `scms.site.execution-snapshot.v1`)

Every entry of `equipment.types` in the stored execution snapshot (and so in the simulator bootstrap `projection`) gains two additive keys:

- `lifting_speed_empty_m_per_min`: number, metres per minute. `0.0` = not configured; the consumer keeps its default speed.
- `lifting_speed_full_load_m_per_min`: number, metres per minute. `0.0` = not configured.

Both are the `EquipmentType` properties of the same name, read from the hoist component profile, and are published for every equipment type, not only QC (STS) and RTG. A non-finite, negative, boolean or unreadable value, and a stored list or dict, is published as `0.0`. Snapshots published before this change do not have the keys; consumers treat a missing key as `0.0`. Existing consumers read named keys and ignore the new ones. `scms.site.execution-context.v1` keeps its fields; its `rtg_lift_speeds` uses the same sanitiser, so `lift_empty_m_per_min` and `lift_laden_m_per_min` agree with the snapshot. The snapshot content changes, so `snapshot_checksum` changes on the next publish.

Producer: MiniTOS `services/site_sync.build_execution_snapshot`. Consumer: Godot `HeadlessSimulator.gd`, which maps each CHE to its `equipment.types` entry by `equipment_type_id`.

## Sparkplug: QC discharge geometry on `qc_discharge` (D-152 T-QC / S6, additive, still `tcl-002.7`)

OES sends the real vessel-slot geometry on every `qc_discharge` DCMD. Pin: `contracts/sparkplug/tcl-002.7-qc-geometry.json`.

| Metric | Type | Real geometry | Fallback |
|---|---|---|---|
| `Command/PickHeightM` | Double | S2 `pick_height_m` (m above the quay apron, may be negative) | 18.1 |
| `Command/TrolleyOffsetM` | Double | S2 `trolley_offset_m` | 45.0 |
| `Command/BelowDeck` | Boolean | S2 `below_deck`, always sent, including `false` | omitted |
| `Command/CoamingTopM` | Double | `cross_section.coaming_top_m` | omitted |
| `Command/NeighbourTopM` | Double | deck: highest deck tier if a deck row lies between the pick and the quay, else the coaming; hold: the coaming | omitted |
| `Command/QcGeometryFallback` | String | omitted | comma-separated S2 flags that caused the fallback, without reach flags, S2 order, no spaces |

Metres are rounded to 3 decimals. The metrics are not sent on `qc_load`, RTG or TT commands, `assign_handoff` or `cancel`. Godot reports `Command/Result/QcGeometryFallback` on the QC `started` result when it used fallback geometry; OES keeps it in `CommandResultReceipt.raw_metrics`.

Dispatch stores the same geometry, with the QC lift speeds from the session-frozen snapshot, as `command.payload.data.qc_geometry`, and `leg_started` carries a deep copy as `data.qc_geometry` (see the execution event schema). If `started` reports `invalid_command_metrics`, the event copy becomes a fallback record with that flag added; the command keeps its record.

### QC ideal cycle from stored geometry (D-152 T-QC / S7)

OES analytics (`execution/services/analytics_kpis.py`, `execution/services/oee_ideal_cycle.py`) computes per-move QC ideal times using `formula_version = "d139-v0.4-d152-tqc"`:

- **Precedence:** an explicit `move_context` still wins; otherwise OES reads `leg_started.data.qc_geometry` (whose presence identifies a QC discharge leg even when `leg_kind` is `"handle"`).
- **Real geometry (`source = "vessel_slot"`):** builds `MoveGeometryContext` with explicit `below_deck`, profile-resolved `obstacle_height_m` (no 16.0 m placeholder coaming floor), and stored `lift_empty_m_per_min` / `lift_laden_m_per_min` overrides (realistic only; `> 0` replaces both up and down speeds of that kind; fast profile is not recalculated). Informational flags (such as reach flags) are copied into `assumption_flags`.
- **Fallback or legacy runs (`source = "fallback"`, missing, or malformed `qc_geometry`):** keeps the existing 60 s fallback with the D-140 warning and copies any stored `flags` into `assumption_flags`.
- **Aligned QC segments:** two-phase `approach` (`max(trolley, (h_top - h_clear) / v_empty_down)` then `(h_clear - pick) / v_empty_down`, rounded separately), `clear_up` to `h_clear`, `traverse = max(trolley, arc rise + arc descent)`, and `lower` from `h_clear` (matching Godot `SpreaderModel.qc_durations_ms`). Reference Q1 uses the same formula (70.3 s).

## OES Analytics visits API (additive)

`GET /analytics/api/visits.json[?reset_epoch=…]` adds `reset_epoch_first_message_at`
(string or `null`) and `epoch_runs` (`[{"reset_epoch": string, "first_message_at": string | null}]`)
to the unchanged `reset_epoch`, `epochs`, `visits` and optional `reason` fields.
Each time is the earliest Historian `uns_raw.received_at` of a valid `scms/v2/`
message for that epoch, excluding clear markers, formatted as UTC whole seconds
with `Z`. See [the OES README](../apps/terminal-oes/README.md#analytics-visits-api-read-only) for the full contract.
