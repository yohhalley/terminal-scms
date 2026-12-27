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
session timeout. An RTG report (W4) cannot be due until after
`Sim/Timing/RtgPositioningS` of positioning has ended (D-058). A CHE that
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


## Sparkplug timing: `Sim/Timing/RtgPositioningS` (TCL-034e, D-058, `Contract/Version` `tcl-002.4`)

Godot publishes this NBIRTH metric as `Int64` (whole seconds of sim time).
The value comes from the timing profile only; there is no env key:
`realistic` 30 (`SimTiming.REALISTIC_RTG_POSITIONING_S`), `fast` 0. From
its command the RTG stays in `gantry_to_bay` for this long and cannot pick;
the RTG no-show clock (W4) starts when positioning ends and the RTG is
ready to pick (D-052). `Sim/Timing/RtgHold{Min,Max}S` is the hold after
the pick (on `realistic`, 60 s cycle − 30 s positioning = 30 s). The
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
  epoch is earlier than the move, use the earliest event in that epoch. Runs
  with no `reset_epoch` (`""`) do not load this event and keep the fallback behaviour.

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
