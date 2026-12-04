# Terminal OES test coverage audit

Audit date: 2026-10-19

The Django suite currently discovers 31 tests in `execution/tests.py`.

Covered contracts:

- MQTT retry behavior plus retained Sparkplug Host Application ONLINE/OFFLINE state and will.
- Dependency-free Sparkplug protobuf metric encode/decode compatibility.
- Idempotent released-order ingestion and Site-scoped identity.
- Transactional assignment, binary DCMD outbox publication, expiry, and command transitions.
- Authenticated APIs and the operator equipment console.
- Idempotent Site creation, checksummed snapshot retrieval, stale-revision rejection,
  and v2-only OES subscriptions.
- Ready-only simulation start, one active session per Site, restricted runner claim,
  short-lived bootstrap token, frozen bootstrap, stop flow, and console access.
- NBIRTH/DBIRTH binding, powered-off DDATA semantics, command-result idempotency,
  NDEATH invalidation, dispatch blocking, and isolation between Sites that reuse
  local Location and CHE IDs.

POL-8 (2026-12-01) adds `execution/test_pol8_terminal_time.py`: the equipment
console's "Last seen" and override times in the terminal zone read from
`SiteProjection.snapshot_payload["location"]["timezone"]` (Europe/Madrid across
the autumn fall-back, with the UTC offset in the label), the labelled UTC
fallback when the snapshot has no valid zone, and `—` with no zone for a
missing time. No contract or model change.

TCL-006 (2026-10-27) adds `execution/test_scenario_reset.py` (12 tests), which
replays the real MiniTOS `import_v1` events from
`execution/fixtures/scenario_import_v1_events.json` with the snapshot HTTP fetch
mocked: two resets give an identical canonical dump; without a reset a reseeded
MiniTOS revision is skipped as stale; the reset keeps users and refuses while a
simulation is active (unless `--force`); wait-ready success and timeout; and the
`dispatch-next` step pairs QC01 with a TT on the released order. Since the
PR #24 review (14 tests), `scenario_reset --seed n` refuses before wiping when
OES's `SIMULATOR_SEED` (the seed it forwards to the simulator) is not n (K7).

QA M2 (2026-11-02) adds `execution/test_scenario_reset_isolation.py` (12 tests),
driven through `process_message` with raw JSON bytes: after a fenced reset the
previous run's `order.released` (PR #24 O2) is ignored (no order, no inbox row,
checksum unchanged), also while OES is wiped but MiniTOS has not published yet;
a previous run's higher-revision `configuration.published` is ignored without a
snapshot fetch, so the new revision 1 still projects READY; unstamped envelopes
are ignored under a fence; the current run's order is accepted; an unfenced
reset keeps the old behaviour; execution events carry `reset_epoch` only when an
epoch is set and the stamped envelope validates against the contract schema; the
epoch is masked in the canonical dump; invalid epochs are refused before wiping;
and `scenario_reset --reset-epoch` stores the epoch.
QA M1 (2026-11-02) adds `test_scenario_reset.CanonicalDumpBusinessTimesTests`
(5 tests): only the explicit volatile allow-list is masked; a project + release
three days later in wall-clock time gives the same dump; shifting a business time
(`ExecutionOperation.planned_start`) by +3 days changes the checksum and the value
appears literally; masked values still compare set versus unset; the allow-list
names real fields only.

POL-3 / POL-2 UI (2026-12-02) adds `execution/test_pol3_pol2_console_ui.py` and
`execution/static/execution/equipment_console_live.test.js` (run in CI with
`node --test`). The Django tests cover the rendered console: the live-stamp,
Connection lost, Refresh fallback, row, current-action and map hooks, collapsed
Raw telemetry, the poll config (live URL, site filter, terminal zone from the
Site snapshot with a UTC fallback), the inlined script, and that the page works
before `GET /equipment/live.json` is deployed. The Node tests cover the poller
(2 s interval, `If-None-Match`, 304, Connection lost on network errors, 500 and
a redirect to login, 10 s timeout, no overlapping polls, pause while the tab is
hidden), the in-place updates (list, map items, inspector), the preserved
selection, override form and Raw telemetry, the current-action pill and details
for every tag, and that raw status and command fields are never shown.

POL-9 (2026-12-02) adds `execution/test_pol9_drawn_layout.py` and
`execution/static/execution/equipment_console_layout.test.js` (run in CI with
`node --test`). The Django tests cover the layout the console embeds from
`SiteProjection.snapshot_payload` (quay, berth and bollards, yard block and
piles, road, transfer lanes `QC01-L1` / `BLOCK01-TL` and their positions), that
only drawable fields reach the page, the `?site_id=` filter, the inlined map
script, the action-colour legend, and a 200 with no layout when the snapshot is
missing, empty or malformed. The Node tests use the import_v1 snapshot fixture
and cover extraction (including junk input), pile cells sized and turned like
MiniTOS, bounds that fit the terminal (a nearby CHE is included, a far-away one
is not, CHE-only fallback), the cos(lat) projection keeping real proportions,
CHE icon classes (STS/QC, RTG, TT, fallback), action colours, hit-testing,
heading rotation, click-to-select, hover, live redraws that keep the layout and
the selection, and the HiDPI canvas size. `equipment_console_live.test.js` adds
the #87 QA bfcache case: after `pagehide` stops polling, a persisted `pageshow`
restarts it with an immediate poll.

POL-10 / D-096 (2026-12-02) adds the Map toggle (Off / Street / Satellite) under the
drawn layout. `execution/static/execution/equipment_console_basemap.test.js` covers the
loader (nothing is requested until a map is chosen; the CSS and script are added once
with integrity hashes; the promise is cached; a failed or timed-out load is forgotten so
a click can retry), the toggle state machine with a fake MapLibre (Off by default, Street
and Satellite switch on one map, going back is instant, quick toggles never create a
stale map, a saved choice per tab, blocked storage), the offline fallbacks (library
blocked, WebGL missing, every tile failing, the Street style failing, some tiles failing,
a timeout), and that the Street and Satellite styles and the MapLibre version equal the
MiniTOS terminal editor's. `equipment_console_geo.test.js` covers the D-096 origin in the
published snapshot (the terminal's south-west corner is Yael's point, 400 x 300 m), the
Web Mercator view against an independent reference of what MapLibre does with a camera
(including resizes, zoom cap, poles), see-through drawing over a map, the Map toggle wired
into `createMap` (view and size passed on every redraw, live polls, no-location sites),
and the two POL-9 QA fixes (a snapshot of only empty shells counts as no layout; the
no-layout view pads enough that the halo and name of the top CHE never clip, at any zoom).
`execution/test_pol10_basemap.py` covers the map origin the page embeds, the toolbar, the
inlined script, and that opening the console requests nothing outside this server. Real
browser checks (headless Chrome against a local OES server) cover the live MapLibre map:
alignment with `map.project`, resize, live polls, and offline / blocked CDN or tiles.

POL-10 / D-107 (2026-12-03) opens Street / Satellite on Yael's default view: centre
`[-102.16437, 17.96939]` (lon, lat; her note labelled them the other way round), zoom 16.37,
bearing -92.8. `equipment_console_geo.test.js` pins those constants, the rotated Mercator
projection against MapLibre's own transform (every point, four canvas sizes, under 0.01 px),
project / unproject round trips under rotation, CHE icon rotation (heading - bearing), the
north arrow, and the fallback to the fitted north-up view for a Site elsewhere or one the
default view would leave off the canvas. `equipment_console_basemap.test.js` covers the map
being created on, and following, the camera's bearing. `test_pol10_basemap.py` checks the
constants reach the page and the seed map origin is still the D-096 point. Map Off is never
rotated. The seed layout is not rotated (held until Yael confirms the quay orientation).

Additional cross-process checks:

- `apps/simulator-runner/test_runner.py` verifies no process starts without a
  claim and that the launcher accepts only the fixed image and environment allowlist.
- Godot `tests/unit/test_terminal_integration.gd` verifies Sparkplug lifecycle,
  DCMD idempotency, same-session restart recovery, telemetry cadence, and movement.
- Godot `tests/unit/test_che_rails.gd` verifies rail-constrained CHE behavior.
- Godot `tests/integration/test_local_mqtt_broker.gd` verifies broker delivery of
  NBIRTH, DBIRTH, powered-off DDATA, explicit DDEATH, and NDEATH.

Remaining integration gaps:

- The live broker test does not yet boot MiniTOS, OES, the host runner, and Godot
  as one black-box fixture. The component contract tests cover each boundary,
  while deployment smoke testing must still prove a complete real session.
- Broker ACL/TLS behavior and malicious Sparkplug publisher rejection are not covered.
- Runner crash recovery before it can report status needs a host-level watchdog test.
- Traffic-aware dispatch, reservations, and multi-CHE handoff execution remain future features.
