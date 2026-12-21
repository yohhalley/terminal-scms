# Godot Open Terminal

A Godot-based terminal sandbox for connecting to a Minitos server and an MQTT broker.

## Entry points

The desktop editor starts at:

`res://source/terminal-sandbox/TerminalSandbox.tscn`

The Docker/Linux simulator starts at:

`res://source/headless/HeadlessSimulator.tscn`

The headless scene has no HUD, viewport, camera, or rendered terminal assets. It
retrieves a frozen Site projection from OES, subscribes to Sparkplug NCMD/DCMD,
simulates geographic movement, and publishes Sparkplug telemetry and command
results. It has no MiniTOS credentials or direct MiniTOS API path.

The sandbox flow is intentionally smaller than the previous RTS-style game:

1. Choose the Minitos server URL and port. The client normalizes it to `/minitos_core`.
2. Check that the server is reachable.
3. Enter Minitos credentials and verify them against `/minitos_core/locations/`.
4. Enter an MQTT broker host and port and confirm the connection through the Sparkplug B manager.
5. Load terminals from `/minitos_core/locations/` after both connections succeed.
6. Choose the terminal to work with.
7. The workspace loads the selected terminal map dimensions and areas from `/minitos_core/locations/{location_id}/areas/`.
8. Use the workspace in Design or Operations mode.

## Minitos API Assumptions

The current client targets the Django REST endpoints in `yohhalley/minitos` branch `test`:

- `GET /minitos_core/locations/`
- `GET /minitos_core/locations/{location_id}/layout-assets/`
- `GET /minitos_core/locations/{location_id}/linear-axes/`
- `GET /minitos_core/locations/{location_id}/ches/`

Authentication uses HTTP Basic Auth, which is supported by Django REST Framework defaults.

## Rail-constrained CHE

The versioned-layout CHE API supplies a read-only `rail_motion` descriptor from
the CHE's assigned asset and operating scopes. Fixed cranes follow the logical
rail centerline and retain its alignment in either travel direction. RTGs leave
and enter through physical rail endpoints before moving freely between blocks.
Use Refresh Terminal Layout after editing assignments or rails. The free stage
is currently direct driving, not road-graph or traffic-aware routing.

See `tests/integration/README.md` for the headless rail movement checks.

## MQTT Assumptions

The broker check uses `res://source/terminal-sandbox/MQTTNodeClient.gd` and `res://source/sparkplugB/SparkPlugMQTTManager.gd`, backed directly by `res://addons/mqtt/mqtt.gd`.

- `mqtt.gd` owns only MQTT 3.1.1 transport, sockets, subscriptions, and acknowledgements.
- `SparkPlugMQTTManager.gd` owns the edge-node session, topics, protobuf payloads, sequence numbers, NBIRTH, and NDEATH.
- `MQTTNodeClient.gd` owns CHE registration and the DBIRTH/DDATA/DDEATH lifecycle.
- OES commands and command results use Sparkplug DCMD and DDATA metrics.

On connect, the manager publishes `NBIRTH`. It also sets an `NDEATH` last will
before connecting and publishes `NDEATH` during explicit disconnects. Every Site
CHE receives DBIRTH, including powered-off equipment. Power-off is DDATA with
`State/PoweredOn=false`; DDEATH means that a device is no longer accessible.
Topics use the Sparkplug B form
`spBv1.0/{group_id}/{message_type}/{edge_node_id}` and
`spBv1.0/{group_id}/{message_type}/{edge_node_id}/{device_id}`.

Default broker fields:

- Host: `127.0.0.1`
- Port: `1883`

## Headless environment

The Linux runtime reads `OES_URL`, `SIMULATOR_SITE_ID`,
`SIMULATOR_SESSION_ID`, `SIMULATOR_TOKEN`, `SIMULATOR_CONFIG_REVISION`,
`SIMULATOR_CONFIG_CHECKSUM`, `MQTT_HOST`, `MQTT_PORT`, `MQTT_USERNAME`, and
`MQTT_PASSWORD`. The restricted runner supplies these values from an OES claim;
operators do not configure a global Site in the Compose service.

Run it locally without Docker:

```bash
godot --headless --path . res://source/headless/HeadlessSimulator.tscn
```

The headless simulator publishes working CHE every two seconds and idle CHE
every twenty seconds. Commands complete within a 0.5-meter target radius.
Its session-specific `user://simulation_runtime_state.json` records command IDs,
in-flight actions, and recent CHE positions so a restart resumes the same
configuration revision without duplicating an action. The file is written
(temp file + rename) before a result is published, after every command and
simulation step that changed state, and at least once per simulated second;
PUBACKs and device-data publishes do not trigger a write. A D-056 skip is
one batch on the same mechanism: one write when it closes, before its results
go out. On Linux, Godot 4.2
stores `user://` under `$XDG_DATA_HOME/godot/app_userdata/Open terminal/`
(default `XDG_DATA_HOME` is `~/.local/share`). This project does not set
`use_custom_user_dir`. `.github/scripts/run-godot-test.sh` always gives each
test run its own throwaway `XDG_DATA_HOME` (it does not keep a caller-set
value, which may be the shared `~/.local/share` from a desktop session), so
overlapping local runs do not share that state or `user://sparkplug_session.cfg`.
A leftover `/tmp/godot-userdata.*` directory after a SIGKILL can be removed
safely. A direct `godot` run does not get this isolation and must set a
fresh `XDG_DATA_HOME=$(mktemp -d)` itself.

RTG block check (D-011, D-128; `Contract/Version` `tcl-002.6`): an RTG
receiver leg is checked against the RTG's bootstrap `block_code`. The move's
block is the destination slot's block (`Command/DestinationPositionCode`), else,
only when no destination code is sent, the `-TL` lane's block. Refusals are
`failed` results: `rtg_block_mismatch` for a real mismatch ("RTG does not serve
block X"), `rtg_block_unknown` when a block cannot be read ("RTG block is
unknown", "Block of the move is unknown", and since D-129 "Lane of the move is
unknown" when a lane code is sent but yields no block, even with a readable
destination slot; a session bootstrapped without `block_code` refuses until it
is reset). A passed check is recorded on the RTG
`started` result as `Command/Result/BlockCheck` (`BLOCK01=BLOCK01`). Pin:
`contracts/sparkplug/tcl-002.6-block-check.json`.

The headless simulator intentionally uses a simple straight-line motion model.
Road-graph path execution, crane-specific actions, collision handling and
acknowledged manual state commands remain later execution features.
