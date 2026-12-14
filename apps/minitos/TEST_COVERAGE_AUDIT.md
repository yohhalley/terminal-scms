# Django test coverage audit

Audit date: 2026-10-19

The discovered Django suite contains 128 tests, plus 51 focused terminal-editor
interaction tests executed with Node's built-in test runner:

- `minitos_core/tests.py`: 35
- `minitos_core/test_yard_grid.py`: 13
- `minitos_core/test_berth_planning.py`: 7
- `minitos_core/test_model_api_regressions.py`: 10
- `minitos_core/test_che_components.py`: 9
- `minitos_core/test_che_component_migration.py`: 1
- `minitos_core/test_layout_migration.py`: 1
- `minitos_core/test_godot_che_integration.py`: 1
- `minitos_core/test_terminal_browser.py`: 4
- `minitos_core/test_model_diagram.py`: 2
- `minitos_core/test_transfer_lanes.py`: 16
- `minitos_core/test_che_rails.py`: 15
- `minitos_core/test_order_routing.py`: 1
- `minitos_core/test_order_execution.py`: 8
- `minitos_core/test_sites.py`: 5

The JavaScript interaction suite is
`minitos_core/static/terminal_editor_map_tools.test.js`. It covers unrestricted
vertex movement, first-click drawing feedback, clean double-click completion,
quay bollard/water-side guides, gate lane and rail track generation, yard-grid
labels, transfer-interface geometry/ranges, map cursor modes, and basemap layer
restoration. It also checks individual ground-cell geometry/centers, slot skew,
bay-axis orientation, resizing, and selection-independent saved context.
CHE geometry tests check centered, meter-sized footprints, true-north heading
arrows, nested/type dimension fallback, and invalid geographic coordinates.
Rail geometry tests cover inherited assignments, true-north tangent alignment,
scope clipping, fixed-crane projection, STS water-side orientation (including a
reversed rail), and freely positioned transport equipment.
Road-network tests cover magnetic snapping to enabled road vertices, snap
tolerance/exclusion, aggregate routing-endpoint filtering, and hiding generated
per-position nodes from the manual connection workflow. They now also cover
transfer-interface endpoint/position snapping, segment-projected road-node
insertion, Shift-constrained perpendicular branches, and generated quay service,
under-crane, and backreach lane centerlines. Backend graph tests also cover
automatic, stable intersections where road centerlines cross between vertices.

`minitos_core/static/terminal_editor_render.test.js` executes the real editor
script with DOM/MapLibre adapters. It checks saved footprint/grid/transfer source
population, layer order, explicit provider-supported label fonts, selecting an
asset, starting/clearing drafts, and all three basemap switches.
It now checks parallel transfer lanes on yard/quay/rail drafts and pointer/keyboard
panel resizing. Geometry tests cover outward lane spacing, quay water-side frames,
and logical crane rails extending over multi-lane transfers.
Equipment workflow tests cover rectangle/arrow selection, live rotation/type/
power/GPS previews, new equipment placement, dragging equipment without changing
saved records, preserving equipment geometry across all three basemap styles, and
limiting assigned-area choices to quay, yard-block, parking, and rail assets.
The rail workflow checks locked fixed-crane headings, projected dragging, and
unlocking the heading after switching to a freely driving equipment type.
The CHE API regression suite rejects placement on ineligible layout assets while
retaining the existing same-terminal ownership validation.
The map-first workflow tests named asset tools, press-drag-release configured
placement, automatic object codes, contextual bottom-panel selection, internal
copy/paste duplication, segment-level road snapping, and right-click road save.
They also verify 0.4 m bay/row defaults for automated and RTG yard blocks.
Saved transfer-point labels remain hidden until their owning asset is selected,
while the transfer points themselves remain visible and selectable.
It also reproduces the configured-asset drag followed by immediate road creation,
covers graceful operation with a stale map-tools helper, and validates magnetic
multi-node road drawing, repeated Backspace removal, right-click persistence, and
selecting/deleting an existing road through its owning infrastructure asset.
Validation coverage now identifies disconnected graph groups by asset and node,
while road graph coverage verifies that moving a shared vertex carries every
snapped road endpoint and preserves the compiled junction.

Rail backend tests cover create/update alignment, min/max chainage, physical
endpoint availability, individual/type scopes, RTG reposition permission, quay
face fallback, axis priority, inherited assets, curved rails, foreign terminals,
disabled axes, and read-only serialization without rewriting stored poses.
They also cover creating and updating rail-bound CHE by meter chainage, persisting
the gantry travel envelope, exposing the assignment through the CHE API, allowing
an STS assigned to a quay to use a child crane rail, and rejecting a pose outside
the envelope or beyond the physical rail length.
`godot-open-terminal/tests/unit/test_che_rails.gd` additionally checks rail-only
travel, reverse gantry motion, polyline corners, RTG rail/free/rail transitions,
speed limits, cancellation, arrival, and rotated/scaled geographic map frames.

Transfer backend tests cover lane/position addressing, capacity and geometry,
identifier preservation during resizing, protected routing connections, moving
asset hierarchies, attached equipment, preset crane-rail resizing, CHE-relative
coordinate resolution, validation, and migration of existing position addresses.
They now also cover aggregate asset/interface hubs, a constant-size interface to
road attachment for many detailed positions, access-policy propagation, API
serialization, road-axis validation, bidirectional road junction compilation,
graph reachability, generated-junction identifier preservation on resync, and an
end-to-end two-block route through aggregate interfaces and a road with no manual
per-position edges. Crossing-road coverage also verifies that generated
intersection nodes and access edges are removed when one of their roads is
deleted.
The data migration test confirms existing transfer positions gain aggregate hubs
and generated membership links without replacing their route-node identifiers.

For a read-only browser smoke test with the real MapLibre renderer, generate a
fixture with `tools/render_terminal_editor_fixture.py`. Its API responses are
synthetic and writes are rejected, so it does not touch the terminal database.
For example, run `.venv/bin/python tools/render_terminal_editor_fixture.py
/tmp/editor-visibility-fixture.html` with the local server already running, then
open that HTML file. `--base-url` selects a different running server for scripts.
Browser verification on this update confirmed all 160 ground cells, 58 transfer
points, civil footprints and the perimeter remain visible on Streets, Satellite,
and Dark while starting another asset. The existing Test Terminal's saved civil
footprints and perimeter were also verified without modifying its data.
The new fixture includes four yard transfer lanes and two quay/rail transfer
lanes. Panel controls were also checked at desktop and narrow viewport widths.
The fixture now includes TT, SC, RTG, and QC equipment with distinct dimensions
and headings. Browser verification confirmed four equipment footprints alongside
the saved layout on Streets, Dark, and Satellite, direct footprint selection,
and live heading rotation. A 390px viewport preserved all equipment source
records without horizontal page overflow. No application data was changed.
This rail update also visually checked RTG and QC assignment alignment and locked
headings with real MapLibre rendering. Input/assignment event automation was
blocked by browser instrumentation errors; those workflows pass the DOM-adapter
tests but still need a native-browser smoke check.

TCL-006 (2026-10-27) adds `minitos_core/test_scenario_import_v1.py` (28 tests):
two `import_v1` resets give an identical canonical dump of every `minitos_core`
table (also with 5 containers and a custom seed, and after a release); stable
auto ids and uuid5 Site/Enterprise ids; seed changes RNG choices only; auth users
survive; a failed seed rolls back; seed content (1 quay, 1 block, 1 road, QC01,
TT01, TT02, RTG01, V001 with a pre-advised import, room for 5); the QC -> TT -> RTG
hand-off leg chain; Site publish through the outbox; the `release-discharge`
step's `scms.order.released.v1` payload (equipment types, hand-off boundaries,
road movement mode); command errors; ISO 6346 check digits; retained-MQTT clearing
with a fake client (Sparkplug host STATE preserved); and drift of the OES event
fixture. Not covered without Docker: PostgreSQL sequence reset, a real broker.
The PR #24 review round (2026-10-31) brings it to 35 tests: CHEs seeded powered on
and available (spec K3); K7 seed 1 and simulator-clock epoch, pinned against
`compose.yaml` and the Makefile; an unroutable or empty TT route fails the reset
and rolls it back (BE S-2). `test_order_execution.LegMovementModeTests` (3 tests)
pins `_leg_movement_mode` directly: out-of-order sequences, mixed modes, no edges
(BE S-1).
QA M2 (2026-11-02) adds `minitos_core/test_scenario_reset_isolation.py` (11 tests):
a previous run's `leg_dispatched` (PR #24 P5) delivered after a fenced reset is
ignored (no inbox row, order and canonical checksum unchanged), also before the
order is released and when the envelope has no `reset_epoch`; the current run's
events still apply; an unfenced reset keeps the old behaviour; the reset stamps
`reset_epoch` on site and order envelopes only when an epoch is set, two resets
with different epochs give the same checksum, and an invalid epoch is refused
before wiping. `test_contract_execution_events` gains two consumer checks (goldens
with the current epoch apply; without it they are ignored under a fence). Not
covered without Docker: a real broker redelivering a queued QoS 1 message.
QA M1 (2026-11-02) adds `test_scenario_import_v1.ScenarioDumpBusinessTimesTests`
(5 tests): the canonical dump masks only the explicit volatile allow-list, so
shifting `eta`, `ata`, `etd` or `Order.etc` by +3 days changes the checksum (QA
probe PB), business times appear literally in the dump, a reset + release run
with the wall clock three days ahead gives the same dump (pins the allow-list),
the allow-list names real fields only, and setting `released_at` still changes the
checksum.

`test_pow_models.py` and `test_visit_cargo_routes.py` are demonstration scripts,
not Django `TestCase` classes, so `manage.py test` does not discover them.

## Model coverage

Substantive automated coverage exists for:

- ISO/container inventory: `ISOType`, `ContainerOwner`, `ContainerUnit`,
  `ContainerVisit`, `Pile`, and `Position`.
- Versioned layout: `LayoutVersion`, `LayoutAsset`, `StorageGrid`,
  `LinearAxis`, `LinearMarker`, `BerthSegment`, `AccessPolicy`,
  `TransferInterface`, `InterfacePosition`, and `OperationalPosition`, including
  terminal-boundary synchronization of the location map origin.
- Routing topology: `RouteNode` and `RouteEdge`, including axis graph
  compilation, directionality, movement mode, manual handoff edges, graph
  boundary validation, and interface-node materialization.
- Yard generation: pile/slot creation, geographic placement, naming,
  rotation/resizing, identifier preservation, protected-position shrink
  rejection, and yard-slot operational-position synchronization.
- Berth planning: water side, forward/reverse bollard numbering, custom
  spacing, vessel-length fitting, productivity duration/ETD, weekly visit
  generation, and supporting-equipment requirements.
- Equipment: `Che`, `EquipmentType`, component profiles, installed components,
  signals, state intervals, handling cycles, TIC4.0 state validation,
  terminal-scoped layout-asset assignment, and `CheOperatingScope` rail
  constraints. Service-lane scope validation covers same-asset road axes and
  rejects a lane from another asset.
- Work execution: nested `Order` creation, directed shortest-path planning,
  gate-to-transfer-to-yard leg decomposition, `OrderRoutePlan`, `OrderLeg`, and
  `OrderLegRouteEdge` persistence and reads. Execution coverage includes planned
  order release, MES-token authorization, dispatch/start/complete callbacks,
  CHE state projection, idempotent pickup, atomic occupied-slot rejection,
  equipment custody, yard drop, and direct status-update protection.
- Business processes: hierarchy, versioning, Node-RED flow validation, and
  execution records.
- Released-order outbox payloads include operational and inventory positions,
  and duplicate OES execution events are ignored by the MQTT integration inbox.
- Migrations: CHE component data migration and the legacy-layout retirement to
  versioned assets/routing, including preservation of terminals and CHE.
- Enterprise/Site identity: terminal-editor creation, default Enterprise,
  terminal-only validation, immutable Site codes, transactional Site-created
  outbox events, checksummed configuration snapshots, revision history, and
  authenticated OES snapshot retrieval.
- TCL-012 yard planning (`test_yard_planning.py`): the discharge order's BLOCK01
  slot is drawn from `random.Random("TCL-012:<scenario seed>:<visit id>")`; the
  same `SEED` gives the same slots after a reset, a different seed different
  slots, and the global `random` state is not used. `ScenarioSeed` stores the
  reset's seed. "Free" excludes occupied, reserved and open-order (order or leg)
  destinations up to `StorageGrid.max_tier`; planning fills tier 1 first then
  stacks without floating containers; a fully stacked BLOCK01 refuses
  InOperation with `discharge_no_free_slot`; two resets (also followed by
  planning) give an identical canonical dump.
- TCL-010c lane codes (`test_tcl010c_lane_rename.py`, 4 tests): `import_v1`
  seeds the hand-off lanes as `QC01-L1` and `BLOCK01-TL` (positions
  `QC01-L1.01`, `BLOCK01-TL.01/.02`, `logical_address['interface']`) with no
  old `QC01.LANE` / `BLOCK01.TL` code or name left. Data migration 0049 is run
  with the historical models: backwards restores the old codes, forwards
  returns the exact seeded canonical dump; it skips an interface whose asset
  already has the target code, and is a no-op without the lanes.
- BL-53a published snapshot lane codes (`test_bl53a_snapshot_lane_codes.py`,
  6 tests): data migration 0051 applies the 0049 rename to published
  `SiteConfigurationSnapshot` payloads. A pre-rename snapshot ends with the new
  codes, a checksum from `site_sync.snapshot_checksum`, and the same `layout`
  the publisher builds from the renamed rows; its undelivered published event
  gets the new checksum, delivered events are left alone; backwards restores
  the original payload and checksum; an already-new snapshot, a clashing target
  code and no snapshots are no-ops.
- Multi-Site release contracts: v2 Enterprise/Site topic identity is the
  default; opt-in legacy dual publication reuses the same event ID. The removed
  MiniTOS simulator account tests reflect that headless Godot now bootstraps only
  from OES with a session-scoped token.

Models without substantive automated behavior coverage:

- `POD`
- `PileBooking`
- `RouteEdgeRequirement`
- `LayoutPreset` CRUD (preset seeding is covered)

## API and view coverage

Covered endpoint families include containers, locations, storage grids and
nested piles/positions, layout assets, access policies, linear axes, berth
segments, transfer interfaces, route nodes/edges, CHE and component telemetry,
carrier services/visits, business processes, terminal browser/layout/CHE editor
pages, Enterprise/Site identity and snapshot retrieval, and nested orders/order
legs. The vessel-visit admin panel (TCL-009, `test_vessel_visit_panel.py`)
covers list rendering (status, eta/etd, ata/atd in the terminal timezone),
buttons per status from the D-025 rules, CSRF-protected transition POSTs,
server-side refusal of backward/skipped/unknown statuses, and the
InOperation save path that TCL-010 discharge planning hooks into.
The demo screens (D-041, D-031; `test_vessel_visit_discharge_list.py`) cover
the read-only discharge list page (container number, vessel slot via
`logical_address.container_visit_id` in the current layout, as planning,
discharge order and planned yard slot, '-' for missing values, terminal-time
"Discharge list received" and "Berthed" with the zone named, login and
`can_view_terminal`/404 scoping, GET/HEAD-only, query count independent of the
number of containers), the panel's link and received time, the
`services/vessel_slots.py` helper (real slot, planning placeholder, malformed
stow, other position kinds, non-current layouts), the `demo_display.py`
placeholder switches rendered through S2, the panel and the admin, the
ContainerVisit/Order/CarrierVisit admin changelist columns (CarrierVisit `ata`
and received time in the same display zone), and the import_v1
seed before and after InOperation.
POL-4 (`test_pol4_live_refresh.py`) covers the live views the vessel visit
panel and the discharge list poll (`vessel_visit_panel_live`,
`vessel_visit_discharge_list_live`): the parent page's login redirect,
capability (403; `can_manage_berth_plan` for the panel, `can_view_terminal` for
the read-only list) and 404 scoping, GET/HEAD only, `Cache-Control: no-store`,
the same row partial as the page, status buttons with a CSRF token that a
CSRF-enforcing client can post, visit/container/order status and current CHE
changes on the next poll, the visit facts fields (the zone label lives inside
each live time field so a poll keeps it; a missing time stays a bare dash), a
flat query count, the pages' live URL, status element and script, and the
"Updated HH:MM:SS" stamp in the terminal zone with its UTC offset.
`static/live_refresh.test.js` (node) covers the client: row diffing that
ignores CSRF token values and copies the fresh token into unchanged rows, busy
rows (focus or pressed pointer) left alone, reorders deferred while a row is
busy, "Connection lost" on network errors, non-2xx, redirects and non-live
responses and its recovery, pausing while the tab is hidden, stopping on
submit, and `applyFields` leaving each time field's own nested timezone label
intact when DST offsets differ (copied as `innerHTML`, so a newly filled time
keeps its `span.zone`).
D-077 (`D077DecisionTests`, `D077SeedWeightTests`) covers terminal local time
with the zone on every displayed time, the single-string container number, the
6-character BBRRTT slot display (3-digit bay above 99; stored code unchanged),
"-" for missing info, the weight column, stowage row order (deck before hold,
top tier first, then the row nearest the quay per D-079 with the `QUAY_SIDE`
default), the 48 h lead counted from ETA, the ISO 6346 check-digit warning on S2 and in the
admin (entry saves with a warning, never rejects), and the seeded FCL weights.
POL-5 (`test_pol5_berth_plan.py`, `static/berth_plan_helpers.test.js`) covers the
berth plan opening on the week of the earliest visit not yet Departed (the
seeded-like V001 on 25 Oct 2026 00:00 UTC with a 3-minute ETD and bollards 3–8
on BERTH-01, Complete still counts, Departed and empty plans fall back to
today, `?start=` / `?visit=` override the default week, the terminal zone and
the UTC fallback), the "Go to visit" list (berth, time, Departed mark), and
the client helpers that pick that week and grow a 3-minute visit block to a
readable height while leaving multi-hour visits to scale and keeping the real
ETA/ETD in the tooltip.
POL-8 (`test_pol8_nav_time_labels.py`) covers the one demo header on the
terminal browser, vessel visit panel, discharge list and berth plan (item
order, the active page, the muted Inventory placeholder until POL-7, muted
terminal items without a terminal or `can_manage_berth_plan`, the Equipment
(OES) link from `OES_CONSOLE_URL`/`OES_CONSOLE_PORT`, no broken local nav
link), and the zone labels with the UTC offset (#54 QA N3: Europe/Madrid across
the autumn fall-back on the panel, S2 and the admin; negative and half-hour
offsets; unknown zone falls back to a labelled UTC) with no zone label after a
missing time (the "- UTC" fix).
POL-6 UI (`test_pol6_manual_etd_ui.py`, `static/manual_etd.test.js`, D-097)
covers the vessel visit panel's ETD cell: "ETD (planned)" / "ETD (calculated)"
per row, the muted "Calculated:" hint beside a planned ETD in the terminal zone,
"-" with no zone for an empty ETD, and the editor markup (PATCH url from the
`carrier-visit-detail` route, CSRF input, no `<form>` so POL-4's live refresh
keeps polling). The cell lives in `_vessel_visit_etd.html`, included from
POL-4's `_vessel_visit_rows.html` so the live poll renders the same editor.
The panel reads `etd_is_manual` / `calculated_etd` defensively. The Node suite
covers terminal wall time <-> ISO-8601 (Europe/Madrid, both DST changes, a
zone with no DST, half-hour offsets), the labels and hint, the set / clear
PATCH payloads, DRF error messages, and the editor flow on a fake cell (CSRF
header, in-place update from the 200, the 400 message with the input kept,
network and non-JSON errors, double-submit guard, delegated handlers).
"Use calculated" is hidden when `calculated_etd` is null (QA #88 S-2). An
open editor sets `data-live-hold` on the visit row so POL-4's live poll
does not replace it after focus leaves (QA #88 S-1).

Not yet directly covered:

- Layout-version clone/archive workflows and update/delete operations.
- Route-edge component requirements.
- Operational-position direct writes and delete protection.
- Non-weekly carrier recurrence patterns.
- Nested visit cargo routes and pile bookings.
- Bulk visit creation and visit status-transition endpoints.
- User/group endpoints and several legacy generic views.
- Full automated browser-driven MapLibre event integration. Editor workflow,
  geometry rules and backend contracts are covered; renderer smoke checks are
  currently manual, and native marker dragging still needs cross-browser checks.

## POL-7 inventory page (UI)

`test_pol7_inventory_ui.py` (Django) covers `/terminals/<id>/inventory/`: the
same gate as `inventory.json` (anonymous to the admin login, 404 for an unknown
or non-terminal location, GET/HEAD only); the three D-100 tabs with count
badges (In terminal default, Inbound with the D-032 label, Departed with its
own column and the terminal's `departed_window_days` as "last N days" / "last 1
day", rows outside the window hidden); search by `q` and the `search` alias
(tabs keep `q` and reset the page, Clear link), 50-row pages with the
"Showing a–b of n · Page p of P" summary and Previous/Next links; hand-edited
queries never 500 (unknown tab to In terminal; `abc`, `0`, `-2`, `²`, `٣`,
`1.5` pages to 1; past the end to the last page); row cells (ISO type with
description, Reefer/OOG pills, category, status pill, yard slot or `CHE:
<name>`, inbound/outbound visit with vessel and voyage, `-` for missing);
terminal-zone times with the UTC offset (Europe/Madrid fall-back night 02:30
at UTC+02:00 and UTC+01:00, plain `UTC+00:00`, unknown zone to UTC, missing
time `-` with no zone); the live hooks (JSON URL, 5 s interval, Updated stamp,
hidden Connection lost banner, no external URLs), escaping of `q`, and a flat
query count for 10 vs 120 rows.
`static/inventory_page.test.js` (Node, its own CI step) covers the page script:
URL building, address-bar parsing, debounced search (250 ms, page 1, the input
is never written), tab switching carrying a typed search, pagination and the
server's page clamp, dropping stale out-of-order responses (also when a poll
is superseded), 5 s non-overlapping polling, pause while hidden and an
immediate poll when shown, bfcache `pageshow` restart, Connection lost on a
network error, non-2xx, login redirect, 10 s timeout or non-inventory body and
its recovery, row/empty-state rendering and escaping, and the same time format
as the server (fall-back night, negative and half-hour offsets).

## D-115 yard geometry

`test_yard_geometry.py` covers `services/yard_geometry.yard_grid_geometry`: 40
piles labelled 1, 3 ... 19 (unpadded strings, physical `bay` 1..10), the 64.18 m
block, 36 derived even bays (12.516 m, centred on the join of their two cells,
the 05/06/07 worked example), no even bays on a `NUMBERS` grid, label-based
`Pile`/`Position` names and slot codes, and the same payload on the layout-assets
GET (with one piles prefetch) and in the Site snapshot. `test_yard_planning.py`
keeps the 40'/45' parity rule on a `NUMBERS` grid and asserts that an
`ODD_NUMBERS` block is 20'-only (a 40' box has no slot until POL-16).
`test_scenario_import_v1.py` asserts BLOCK01's capacity: 120 slots / 40 ground
for 20' boxes (the 40' capacity, 60 / 20, is stated in the comment: layout only).
Compact fill (PR2): `SlotFillKeyTests` (the key: switch off, configured order, rows,
unnamed slots by numeric label, malformed entries, pk tie-break) and
`CompactFillPlanningTests` (synthetic orders: follows the configured order, another
order, same result for every seed, held slots skipped, ground first then tier 2,
switch off = the seeded random draw). Only `test_scenario_import_v1` pins the demo
seed's order (set by D-121).
Not covered: occupancy of a 40' address and its blocking of two cells (POL-16).

## Residual risks

- `transition_visit_status` and `transition_container_status` still reference
  legacy state-manager symbols and require a separate repair.
- Container and storage-grid list querysets emit unordered-pagination warnings.
- Road intersection discovery compiles non-collinear geometric centerline
  crossings into generated route nodes and edges. It does not yet model
  collinear overlaps, grade separation, turn lanes, or right-of-way.
- RTG free-driving stages use a direct segment between physical rail endpoints.
  They do not yet use the road graph, avoid obstacles/intervening assets, or model
  traffic. Rail travel itself follows the full scoped logical centerline.
- Equipment-relative handoffs resolve from the latest persisted CHE GPS data at
  API read time. A future routing engine must consume resolved snapshots, not the
  stored fallback coordinates, and revalidate before execution. MQTT now carries
  order lifecycle events, but traffic-aware pathfinding and automatic joining
  remain future work.
