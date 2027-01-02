# SCMS UNS contract

The broker transports state and events. PostgreSQL remains the durable source of truth for MiniTOS and Terminal OES.

## Topic roots

All current business topics use the multi-Site namespace
`scms/v2/{enterprise_code}/{site_code}`. The version changes because the topic
scope and identity contract are different, not because the product is declaring
an MVP release. MiniTOS retains an opt-in dual-publish flag for short migrations,
but OES consumes only v2.

| Producer | Topic | Schema |
| --- | --- | --- |
| MiniTOS | `.../tos/orders/{order_id}/released` | `scms.order.released.v1` |
| OES | `.../oes/orders/{order_id}/execution` | `scms.execution.event.v1` |
| MiniTOS | `scms/v2/.../tos/site/created` | `scms.site.created.v1` |
| MiniTOS | `scms/v2/.../tos/configuration/published` | `scms.site.configuration.published.v1` |
| MiniTOS | `.../tos/carrier-visits/{visit_id}/status-changed` | `scms.visit.status_changed.v1` (OES consumes carrier visits only, D-127) |

Messages use QoS 1 and an `event_id` UUID. Consumers must be idempotent because
QoS 1 permits duplicate delivery. Business events are not retained.

The Site-created event creates a draft OES projection. A configuration-published
event carries the MiniTOS snapshot path, Site revision, schema, and SHA-256
checksum. OES retrieves that immutable document using `X-OES-Token`, verifies
its identity and checksum, and only then sets the projection to `ready`.

## Released order

```json
{
  "schema": "scms.order.released.v1",
  "event_id": "5cf69c7c-4ee0-4a03-a21e-803dfb2d693b",
  "occurred_at": "2026-10-12T10:00:00Z",
  "enterprise": {"id": "...", "code": "terminal-velocity"},
  "site": {"id": "...", "code": "test-terminal", "source_location_id": 1},
  "terminal": {"id": 1, "code": "TEST"},
  "data": {
    "order": {
      "id": 41,
      "status": "released",
      "priority": 20,
      "container_number": 101,
      "from_position": 11,
      "to_position": 12,
      "released_at": "2026-10-12T10:00:00Z",
      "carrier_visit_ids": [7]
    },
    "legs": [{
      "id": 4101,
      "sequence": 1,
      "leg_kind": "move",
      "status": "planned",
      "equipment_type": 4,
      "movement_mode": "road",
      "start_position": 11,
      "end_position": 12,
      "source_inventory_position_id": 111,
      "destination_inventory_position_id": 112,
      "source_latitude": 17.9401,
      "source_longitude": -102.1501,
      "destination_latitude": 17.9408,
      "destination_longitude": -102.1494
    }]
  }
}
```

`data.order.carrier_visit_ids` (D-127, additive, still v1) lists the MiniTOS
vessel visits the order is tied to (the D-113 rules: discharge, load, the
visit's work queues, its vessel slots); it is `[]` for a yard-only move and
absent from orders released before D-127.

## Carrier visit status (D-127)

OES subscribes to `scms/v2/+/+/tos/carrier-visits/+/status-changed`
(`scms.visit.status_changed.v1`, schema in `contracts/schemas/`) and keeps the
latest status per visit in `CarrierVisitProjection` (highest
`aggregate.revision` wins; idempotent on `event_id`; container-visit events
are ignored). `dispatch_next_operation` refuses a **released** order (nothing
dispatched yet) when one of its `carrier_visit_ids` is `Complete` or
`Departed`: code `visit_not_in_operation`, HTTP 409 on the dispatch APIs, and
the auto-dispatch sweep skips the order. An order already in progress keeps
going. An order without `carrier_visit_ids`, or a visit OES has no status
for, dispatches as before. MiniTOS refuses the release itself (same code).

## Sparkplug runtime boundary

OES is the Sparkplug Host Application. It publishes retained `ONLINE`/`OFFLINE`
state at `spBv1.0/STATE/{host_id}`, consumes the Godot Edge Node lifecycle, and
publishes device commands:

| Direction | Topic form | Purpose |
| --- | --- | --- |
| Godot to OES | `spBv1.0/{group}/NBIRTH/{node}` | Session, Site, revision, checksum, and `bdSeq` identity |
| Godot to OES | `spBv1.0/{group}/DBIRTH/{node}/{device}` | Register every participating CHE, including powered-off CHE |
| Godot to OES | `spBv1.0/{group}/DDATA/{node}/{device}` | Independent state facts, GPS, heading, energy, motion, and command results |
| Godot to OES | `spBv1.0/{group}/DDEATH/{node}/{device}` | Device is inaccessible to the Edge Node |
| Godot to OES | `spBv1.0/{group}/NDEATH/{node}` | Edge Node death certificate or graceful shutdown |
| OES to Godot | `spBv1.0/{group}/DCMD/{node}/{device}` | Idempotent, expiring equipment command |
| OES to Godot | `spBv1.0/{group}/NCMD/{node}` | Node controls such as rebirth |

NBIRTH must identify the active OES session, stable Site UUID, frozen
configuration revision/checksum, and matching `bdSeq`. OES rejects device data
before a valid NBIRTH. DBIRTH binds `CHE_{MiniTOS CHE ID}` only inside that
Site/session, so overlapping local IDs at another Site cannot collide.

Sparkplug 3.0 section 6.4.26 permits DDEATH after a device turns off and becomes
inaccessible. In this simulator, however, power is an observable equipment fact:
the CHE remains born and publishes `State/PoweredOn=false` in DDATA. DDEATH is
reserved for lost device accessibility. OES stores physical power separately
from `device_connected` and `data_valid` because DDEATH does not encode why the
device disappeared.

DCMD carries command, assignment, CHE, session, Site, configuration revision,
expiry, inventory-position, and geographic destination metrics. Godot records
the command ID before starting motion. Duplicate delivery replays the original
result ID and never creates a second physical action. A session-specific runtime
file preserves active commands and recent CHE state across process restart.

### Hand-offs, cancel and sim-time expiry (TCL-003a / TCL-028)

- **Expiry is sim time.** `Command/ExpiresAtMs` (Int64) is a `Sim/TimeMs`
  value: the anchor `Sim/TimeMs` + TTL. The anchor is the `Sim/TimeMs` of the
  result that caused the command (H1 transfer for H2, the time-out for cancels),
  else the highest `Sim/TimeMs` OES has seen on any NDATA/DDATA/DBIRTH of the
  session. The TTL is NBIRTH `Sim/Timing/CommandTtlS`, else
  `EQUIPMENT_COMMAND_TTL_SIM_SECONDS` (default 600). OES also sends it to the
  simulator as `SIMULATOR_COMMAND_TTL_S` in the claim environment. OES stores
  the NBIRTH timing params Godot ran with: `Sim/Timing/{Tt,Qc,Rtg}NoShowTimeoutS`,
  `Sim/Timing/LegStallTimeoutS` and `Sim/Timing/Profile` (TCL-034), and the
  no-show switch `Sim/Timing/NoShowTimeoutEnabled` (Boolean, TCL-034e / D-053;
  env `SIMULATOR_NO_SHOW_TIMEOUT_ENABLED`, default `true`). A missing or
  non-Boolean switch is stored as NULL and read as on. The timeout values are
  stored as reported whether the switch is on or off. NBIRTH also carries
  `Sim/FaultInject` (String, D-056 GD-3, test-only): the canonical fault
  spec, sorted by CHE name with `@seconds` always written (for example
  `freeze:QC01@0,freeze:TT01@120`), or `""` when unset. It is refused
  unless `SIMULATOR_TIMING_PROFILE=fast`. `Contract/Version` is not changed
  by this key alone.
- **Paired dispatch (T-006).** A hand-off pair shares `Command/HandoffId` and
  carries `Command/HandoffRole` (`giver`/`receiver`), `Command/CounterpartCheId`
  and `Command/TransferPositionId`. A QC giver gets `Command/Type=qc_discharge`.
  The TT->RTG hand-off (H2) is dispatched only after H1 has transferred (Q18):
  the TT gets `assign_handoff` (giver) and the RTG `execute_order_leg` (receiver).
  Both sides of each hand-off also carry `Command/TransferPositionCode`
  (String, BL-53c). **Despite its name, this metric carries the transfer LANE
  code, NOT the position code:**
  - The value is the code of the transfer lane (MiniTOS `TransferInterface`)
    that the hand-off position belongs to. It ends in `-L1` for a QC lane or
    `-TL` for a block truck lane: `QC01-L1` for H1, `BLOCK01-TL` for H2.
    It is never a position code such as `QC01-L1.01` or `BLOCK01-TL.01`.
  - `Command/TransferPositionId` (Int64) names the exact position: the MiniTOS
    operational position id, i.e. the giver leg's destination, else the
    receiver leg's source. That position's own code (e.g. `BLOCK01-TL.01`) is
    not sent in this metric.
  - OES takes the lane from the Site snapshot: the operational position's
    `logical_address.interface`, else its interface position's transfer
    interface. `Command/TransferPositionCode` is **omitted** when the lane is
    unknown (the snapshot does not have the position or its lane);
    `Command/TransferPositionId` is still sent then. Both are omitted when the
    hand-off has no transfer position.
  - Why a lane code: Godot's RTG block check (D-011, `rtg_block_mismatch`)
    takes the lane's block from a code that ends in `-TL` (`BLOCK01-TL` ->
    `BLOCK01`). Since D-128 the move's block comes from
    `Command/DestinationPositionCode` first; the lane decides only when no
    destination code is sent, and then a position code is refused.
  - **Only the RTG receiver leg uses it.** Godot runs the block check only on
    the RTG's `execute_order_leg` (receiver). It ignores the code on the QC
    `qc_discharge`, the TT `execute_order_leg` and the TT `assign_handoff`;
    there it is only echoed back as `Work/TransferPositionCode` on results,
    which OES ignores. A QC lane code (`QC01-L1`) never yields a block.
  - **`-TL` is a contract rule, not a naming habit.** The block a lane serves
    is the code minus a trailing `-TL`; nothing else links the lane to the
    block. Since D-128 C a lane named any other way no longer switches the
    check off: with no destination code the RTG leg is refused
    (`rtg_block_unknown`, "Block of the move is unknown"). Since D-129 (Yael,
    21 Dec 2026) a lane code that is sent but yields no block is refused
    (`rtg_block_unknown`, "Lane of the move is unknown") even when the
    destination code is readable. If no lane code is sent at all, a readable
    destination still decides.
  - **Before 0051 (BL-53a).** An OES whose Site projection synced before
    migration 0051 still holds the old lane codes (`BLOCK01.TL`, `QC01.LANE`)
    until the next publish. OES then sends `BLOCK01.TL`, which does not end in
    `-TL`. Since D-128 C that is refused when no destination code is sent
    (the RTG leg always carries one from OES). A new publish or
    `make scenario-reset` restores the lane code.
- **Start-up (bootstrap) CHE field `block_code` (BL-53c).** The OES simulation
  bootstrap (`scms.oes.simulation-bootstrap.v1`, fetched by Godot at session
  start) sets `equipment_state[].block_code` (String) for a CHE whose MiniTOS
  `current_asset` is a yard block, e.g. RTG01 -> `BLOCK01` in import_v1. It is
  absent for every other CHE (QC, TT). Godot merges it into its CHE record and
  uses it as the block the RTG serves in the RTG block check (D-011, D-128).
  On the RTG's receiver leg the check compares `block_code` with the move's
  block: the block of `Command/DestinationPositionCode` (D-128 A; slot codes
  `BLOCK01.7.3.01` or `BLOCK01-03-02-1`), else, only when no destination code
  is sent, the block of the `-TL` lane in `Command/TransferPositionCode`. A
  lane that names another block is also refused. A real mismatch is `failed` /
  `rtg_block_mismatch`, detail `RTG does not serve block <block>`. Unknown is
  refused too (D-128 C), with the separate reason `rtg_block_unknown`: detail
  `RTG block is unknown` (no `block_code`), `Block of the move is unknown` (a
  destination code that names no block, or neither code) or, since D-129,
  `Lane of the move is unknown` (a lane code that is sent but yields no
  block, even with a readable destination slot). A session
  bootstrapped without `block_code` (an OES from before BL-53c) refuses every
  RTG leg with `rtg_block_unknown` until it is reset. OES does not map either
  reason: it stores it as the order's `failure_reason` and sends it in
  `leg_failed`. A passed
  check is recorded on the RTG `started` result (tcl-002.6, below).
- **Destination.** Every leg DCMD with a destination carries
  `Command/DestinationPositionId` (Int64, MiniTOS operational position),
  `Command/DestinationPositionCode` (String, its readable code, e.g. a block
  lane or slot) and, for a yard slot, `Command/DestinationInventoryPositionId`
  (Int64, the MiniTOS stack position chosen by MiniTOS), plus
  `Command/DestinationLatitude`/`Longitude`. These are the names Godot
  TCL-014b reads (contract rev 9.3); Godot prefers the inventory id, then the
  position id, and uses a seeded dummy slot only when none is sent (O6).
- **RTG block height.** An RTG `execute_order_leg` DCMD carries
  `Command/BlockMaxTier` (Int64, ≥ 1): the design `max_tier` of the leg's
  yard-slot block, else of the RTG's block, read from the session's frozen
  snapshot (or the site snapshot when the session has none). It is omitted
  when unknown or when the snapshot is malformed, and Godot then uses 3. QC,
  TT, `assign_handoff` and `cancel` commands do not carry it.
- **Cancel.** `Command/Type=cancel`, `Command/CancelCommandId` = the command to
  cancel, `Command/Reason`, plus the normal envelope (`Command/AssignmentId` of
  the target, `Command/ExpiresAtMs`). The cancel's own `Command/Id` is derived
  from the target, so a re-issued cancel is the same command.
- **Session scope (Q14).** Every NDATA, DDATA and DBIRTH must carry this
  session's `Session/Id`; a message without it or from another session is
  dropped and counted (`stale_message_count`) before sequence tracking or any
  CHE update. DDEATH carries only `seq` and is not checked. At NBIRTH every CHE
  of the site restarts idle at `Sim/StartEpochMs` (D-014/D-016).
- **Results.** Every result carries `Command/Result/Id` (applied once),
  `Session/Id`, `Sim/TimeMs`,
  `Event/TimeMs` and `Sim/EventSeq`. `arrived_at_source`,
  `arrived_at_destination` and `waiting_for_handoff` are informational.
  `handoff_resumed` (D-152 T-QC: the QC leaves `waiting_for_tt` because the
  truck arrived late, `Work/State = holding`) is informational too: it changes
  no command, leg or hand-off, but its `Work/State` is recorded, which ends the
  `waiting_for_tt` span. One
  `handoff_completed` per side; the first emits `container_transferred`.
  Once the command is closed (complete, failed or cancelled), a late `handoff_resumed` or other informational result does not change `Work/State`; its receipt is still informational and is not rejected.
  `handoff_timed_out` from either side (QC or TT at H1, TT or RTG at
  H2) raises `handoff_exception` with `reason` `SIMULATOR_FAILURE` and
  `detail` `"no <QC|TT|RTG> within <N> s"`. The absent type is the
  counterpart of the waiter; N is that type's session timeout
  (`Sim/Timing/{Qc,Tt,Rtg}NoShowTimeoutS`, else the matching
  `SIMULATOR_*_NO_SHOW_TIMEOUT_S`, else 300). `Sim/Timing/NoShowTimeoutEnabled`
  is one switch for every no-show clock (W1 to W4). While it is `false`,
  Godot sends no `handoff_timed_out` (the CHEs keep waiting and
  `waiting_for_handoff` is still reported); if one arrives anyway, OES
  applies it as below and logs a WARNING. The 10-minute leg stall
  (`Sim/Timing/LegStallTimeoutS`, `failed`/`SIMULATOR_FAILURE`) does not
  depend on the switch and still ends the job when it is off (D-060). With
  the switch off, the stall clock keeps running in open hand-off waits;
  after `LegStallTimeoutS` only the waiting leg fails with
  `SIMULATOR_FAILURE`, and the counterpart keeps its leg until OES cancels
  it. Remaining live legs are cancelled (`Command/Reason` = the same code)
  and the order ends complete by exception (D-017). With the switch on,
  hand-off waits (W1 to W4) pause the stall clock; the clock still runs in
  motion and work states (including RTG `gantry_to_bay` positioning). Each
  waiting period starts its own no-show clock. A CHE that keeps waiting
  re-reports `handoff_timed_out` every timeout period (D-059) until the
  wait ends (OES cancel of the waiting leg, or, once built, a D-056 skip),
  each with a new `Command/Result/Id`. One CHE reports per `HandoffId`
  (the giver on a same-tick tie); its repeats use the same command id as
  its first report (for the TT at H2, the `assign_handoff` id). OES raises
  the exception once, and a late or duplicate report on a hand-off already
  in `exception` or `cancelled` (same side, any time later, also after the
  order has completed by exception) is an INFORMATIONAL no-op: no second
  `handoff_exception`, no cancel, no conflict flag. A report after
  `transferred` is a contract breach (WARNING, `handoff_not_pending`,
  flagged on the hand-off) and does not undo the transfer. A Godot `failed`
  result with `Command/Result/Reason` `SIMULATOR_FAILURE` is a stall
  (TCL-011 §8 d): it arrives on the live leg command id, even while the TT
  holds an H2 `assign_handoff`. The stalled leg is marked failed. A pending
  hand-off is closed as `handoff_exception`; otherwise OES emits
  `leg_exception`. Both complete the order by exception and cancel remaining
  live legs. The stall `detail` is `"no progress on <CHE> within <N> s"`
  (N = this session's NBIRTH `Sim/Timing/LegStallTimeoutS`, else OES
  `SIMULATOR_LEG_STALL_TIMEOUT_S`, else 600). Godot does not follow a stall
  with `handoff_timed_out`; a late one is an idempotent no-op (or, after
  transfer, the S-1 conflict path above). `reason` is an extensible enum
  (OES `HandoffExceptionReason`, MiniTOS `ExceptionReason`); MiniTOS rejects
  a missing reason (`reason_required`) or an unknown one (`reason_unknown`).
  `detail` is optional free text for the consumer (the schema requires it on
  both exception events). A rejected result is stored with a reason and
  logged, never rolled back into the DDATA.
- **RTG block-check pass (D-128 B, `Contract/Version` `tcl-002.6`).** A minor,
  additive bump on top of tcl-002.5 (unchanged). An accepted RTG receiver leg's
  `started` result carries the optional `Command/Result/BlockCheck` (String,
  `<RTG block>=<move block>`, e.g. `BLOCK01=BLOCK01`); no other result carries
  it. OES applies the result as before, keeps the value in
  `CommandResultReceipt.raw_metrics` and reads it with
  `contract_version.block_check_of` (no version gate; informational, for QA and
  e2e, not an operator event). MiniTOS does not consume it. tcl-002.6 also
  adds the failure reason `rtg_block_unknown` (above). Pin:
  `contracts/sparkplug/tcl-002.6-block-check.json`.
- **Skip-step results (D-056, `Contract/Version` `tcl-002.5`).** `tcl-002.5` means
  "Godot applies D-056 skips". Every new skip metric is optional on the
  wire. `tcl-002.4` stays valid until BE-4; a session below 002.5 must not
  carry any skip-only metric (the OES gate is BE-0, a separate PR). When a
  skip applies, Godot does not send `handoff_timed_out` or the stall
  `failed`; both stay for 002.4 and for the not-applicable fallback.
  Optional DDATA metrics, present on **every** result of a skip (including
  both `handoff_completed` sides), with types pinned (N10):

  | Metric | Type | Values / notes |
  | --- | --- | --- |
  | `Command/Result/Synthetic` | Boolean | `true` on a skip |
  | `Command/Result/SkipReason` | String | `SIMULATOR_FAILURE` |
  | `Command/Result/SkipDetail` | String | the E8 text below |
  | `Command/Result/SkipWait` | String | closed: `W1`, `W2`, `W3`, `W4`, `STALL`. Informational only; **not** part of `SkipId` (E6) |
  | `Command/Result/SkippedStep` | String | closed: `tt_drive_to_source`, `qc_cycle`, `rtg_positioning`, `tt_drive_to_destination`, `rtg_drop`. `qc_cycle` is the QC discharge cycle (never `qc_hold` / "QC hold"). `rtg_drop` covers the post-pick cycle and the set-down |
  | `Command/Result/SkipId` | String (uuid) | `uuid5(Session/Id, HandoffId + ":" + SkippedStep)` |
  | `Command/Result/SkippedCommandId` | String (uuid) | the stuck CHE's **live leg** command id, never the TT `assign_handoff` id |
  | `Command/Result/StuckSinceMs` | Int64 | sim ms; interval start from the D-056 §2.6 table |

  `SkipId` is the same on every result of one skip and must survive a Godot
  restart. A wait skip and a stall can share `HandoffId + SkippedStep`
  (for example W4 and a loaded-drive stall once the H2 assign is accepted
  mid-drive); mutual exclusion still yields one skip, and `SkipWait`
  (`W4` vs `STALL`) depends on which was due first, which is why it is
  not in the id.
  Command ids follow the D-056 §2.1 table: at H2 the TT giver
  `handoff_completed` goes on the `assign_handoff` id, the TT `completed`
  on the leg id, and any TT stall result on the live leg id. A synthetic
  `arrived_at_source` or `arrived_at_destination` **must not** be followed
  by `waiting_for_handoff` (E7); a normal arrival still emits it.
  **SkipDetail (E8):** switch on, wait skip: `"no <ABSENT_TYPE> within
  <N> s"` (N = that type's no-show timeout); switch off, wait skip: the
  same shape with N = `LegStallTimeoutS` (the clock that fired); motion
  or work stall, and the switch-off fallback: `"no progress on <CHE>
  within <LegStallTimeoutS> s"`.
  OES derives one `step_skipped` execution event from the first **applied**
  result of a new `SkipId` (informational receipts do not store `skip_id`
  and never emit it). The event id is `derived_id("step_skipped", skip_id)`.
  The payload includes `reason`, `detail`, `wait`, `skipped_step`,
  `skip_id`, optional `handoff_id`, optional from/to CHE, `container_visit_id`,
  `container_number`, `stuck_since_ms` (integer, sim ms) and
  `affected_che_ids` (array of integer TOS CHE ids, both parties of a
  hand-off wait per §2.6). Optional `synthetic` and `skip_id` are also
  allowed on `container_transferred`, `container_dropped` and
  `leg_completed`. MiniTOS may emit a Discharged milestone
  (`scms.visit.status_changed.v1`, still v1) at a QC→TT landing without
  changing the visit status (it stays `OnEquipment`), with optional
  `synthetic` and `skip_id` when the landing was a skip, plus
  `discharged_at_ms`. See `contracts/README.md` and
  `contracts/sparkplug/tcl-002.5-skip.json`.
- **RTG positioning & spreader bounds (TCL-034e, D-058, D-152).** Godot
  publishes NBIRTH `Sim/Timing/RtgPositioningS` and `Sim/Timing/RtgHold{Min,Max}S`
  (`Int64`, whole seconds of sim time, rounded up). Under D-152 (T-RTG), RTG
  positioning is per-move: position-based gantry from the RTG's previous bay
  (0 s on same bay / first move / `fast`) followed sequentially by timed empty
  trolley return from the previous set-down row, and the pick-to-complete leg
  runs the spreader path (including 2.0 s landing dwell and `hoist_up_clear`,
  keeping `State/Working` and `State/IsDispatched` true until `completed`;
  `container_dropped` stays at unlock). NBIRTH `RtgPositioningS` reports the
  worst-case positioning bound for the bootstrapped layout (42 s on 4×3, 123 s
  on 6×5, 140 s missing-layout fallback, 1 s on `fast`), and
  `RtgHold{Min,Max}S` reports the shortest/longest spreader path (24..40 s on
  4×3, 33..63 s on 6×5, 24..70 s fallback, 2..3 s on `fast`). The RTG no-show
  clock (W4) starts only when both gantry and empty trolley return finish and
  the RTG is ready to pick (D-052); if the TT is already ready at that moment,
  the pick happens at once and no W4 opens. `SIMULATOR_RTG_HOLD_WAIT_*` /
  `SIMULATOR_RTG_WAIT_*` env overrides are ignored with a warning. OES does not
  persist `RtgPositioningS` on the session (it stores the no-show and stall
  timeouts, the profile, and the switch). MiniTOS does not consume the metric.
- **QC real-slot discharge and cycle bounds (D-152 T-QC / S6).**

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
- **Aborted hand-offs.** A failed or cancelled leg cancels its pending
  hand-off and the counterpart leg (cancel DCMD). Stopping, a runner
  stop/failure, NDEATH after stop, or NBIRTH of a new session closes the
  session's pending hand-offs; a CHE is "busy" only for its own session.
- **Known gap: `Sim/EventSeq` ordering.** OES stores `Sim/EventSeq` on each
  result receipt but does not reorder or detect out-of-order results; it
  relies on QoS 1 per-topic ordering from one publisher. Follow-up story
  (TL review S-5). For a synthetic `container_transferred` whose box is
  not yet on the giver, MiniTOS auto-places **only when the giver is a
  quay crane** (BE-2); any other giver fails the inbox row loudly.
- **One consumer.** Exactly one OES process consumes the Sparkplug topics for
  a site (fixed client id, persistent session). Two consumers would apply
  results concurrently; receipts are idempotent but ordering is not.
- **CHE name (D-015).** Execution events carry `che_name` (e.g. `QC01`) next
  to the numeric `che_id` that MiniTOS resolves; hand-off events add
  `from_che_name`/`to_che_name`.
- **MQTT.** The OES consumer uses MQTT 3.1.1 with clean session false and a
  fixed client id, so QoS 1 results queue while it is down (MQTT 5 is backlog).

Order release and execution lifecycle events are business messages and intentionally do not pretend to be Sparkplug device telemetry.

The OES equipment projection includes the independent power, work,
availability, dispatch and maintenance facts, true-north heading, geographic
position, speed, fuel/energy percentage, source timestamp and raw payload. OES
stores the latest observation and its freshness; Timebase will store the
high-frequency series.

## Synchronization invariants

- MiniTOS is the only writer of released planning snapshots and settled inventory.
- OES is the only writer of assignments, commands, reservations and execution state.
- Godot is the only simulator observation writer.
- A released snapshot is immutable. Replanning creates a replacement version.
- Physical completion and inventory commitment are distinct acknowledgements.
- Snapshot/reconciliation APIs repair projections; direct database access does not.
- Site configuration revisions only move forward; stale events are acknowledged
  idempotently and cannot replace a newer projection.

### QC discharge geometry (D-152 T-QC / S6)

| Metric | Type | Real geometry | Fallback |
|---|---|---|---|
| `Command/PickHeightM` | Double | S2 `pick_height_m` (m above the quay apron, may be negative) | 18.1 |
| `Command/TrolleyOffsetM` | Double | S2 `trolley_offset_m` | 45.0 |
| `Command/BelowDeck` | Boolean | S2 `below_deck`, always sent, including `false` | omitted |
| `Command/CoamingTopM` | Double | `cross_section.coaming_top_m` | omitted |
| `Command/NeighbourTopM` | Double | deck: highest deck tier if a deck row lies between the pick and the quay, else the coaming; hold: the coaming | omitted |
| `Command/QcGeometryFallback` | String | omitted | comma-separated S2 flags that caused the fallback, without reach flags, S2 order, no spaces |

Every `qc_discharge` carries `Command/PickHeightM` and `Command/TrolleyOffsetM` (Double). Real geometry also carries `Command/BelowDeck` (Boolean, also `false`), `Command/CoamingTopM` and `Command/NeighbourTopM` (Double). Fallback geometry carries `Command/QcGeometryFallback` (String: the S2 flags that caused the fallback, without reach flags, comma-separated) with 18.1 m and 45.0 m instead. `Contract/Version` stays `tcl-002.7`. The geometry is stored as `command.payload.data.qc_geometry` and copied to `leg_started.data.qc_geometry`. `Command/Result/QcGeometryFallback` on the QC `started` result is informational and stays in `CommandResultReceipt.raw_metrics`; `invalid_command_metrics` makes the `leg_started` copy a fallback record.

**S7 analytics consumption:** OES analytics reads `leg_started.data.qc_geometry` when no explicit `move_context` is present (treating its presence as a QC discharge leg) and computes the aligned `d139-v0.4-d152-tqc` QC ideal with profile-resolved clearance and realistic lift-speed overrides; `source = "fallback"`, absent, or malformed geometry (missing, non-finite, or out-of-range fields, including negative `trolley_offset_m`) keeps the 60 s fallback with the D-140 warning and stored `flags` in `assumption_flags` (appending `qc_geometry_malformed` when a `vessel_slot` record is malformed). Invalid or implausible positive lift-speed overrides append `lift_speed_invalid` or `lift_speed_implausible` while keeping speeds aligned with Godot (`0.01 m/s` speed floor, `0.1 s` phase floor).
