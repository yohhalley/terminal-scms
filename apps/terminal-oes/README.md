# Terminal OES

Terminal OES is the order execution and dispatch service for the SCMS sandbox. It consumes released MiniTOS orders and live CHE state from the MQTT unified namespace, assigns executable order legs, sends equipment commands, and publishes execution events back to MiniTOS.

## Responsibilities

- Mirror only released orders and their executable legs.
- Maintain an operational projection of CHE state, position, energy and freshness.
- Maintain verified Enterprise/Site configuration projections from MiniTOS.
- Own one on-demand simulation session per ready Site and provide its frozen bootstrap.
- Act as the Sparkplug Host Application, normalize CHE lifecycle/telemetry, and publish DCMD.
- Dispatch the next eligible leg transactionally.
- Keep an immutable MQTT inbox and transactional outbox.
- Publish command and execution events with idempotency identifiers.

It does not own terminal planning, inventory, route generation, or authoritative CHE master data. Those remain in MiniTOS.

The OES database is not a copy of MiniTOS. Released orders are immutable
execution snapshots; assignments, commands, reservations and dispatch decisions
belong to OES. Settled inventory and equipment master data remain authoritative
in MiniTOS and arrive through versioned contracts.

## Local development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py test
.venv/bin/python manage.py runserver
```

Without `DATABASE_URL`, local commands use SQLite. Docker uses PostgreSQL.

## Processes

Run these as separate processes in addition to the web API:

```bash
.venv/bin/python manage.py run_mqtt_consumer
.venv/bin/python manage.py publish_outbox
```

Internal API requests use `X-OES-Token` when `OES_API_TOKEN` is configured.

Key endpoints:

- `GET /equipment/` authenticated operations console
- `GET /health/`
- `GET /api/orders/`
- `POST /api/orders/{id}/dispatch-next/`
- `GET /api/equipment/`
- `GET /api/enterprises/`
- `GET /api/sites/`
- `POST /api/sites/{id}/start-simulation/`
- `POST /api/simulation-sessions/claim/` restricted to the host runner
- `GET /api/simulation-sessions/{id}/bootstrap/` with a session token
- `POST /api/simulation-sessions/{id}/stop/`
- `POST /api/commands/{command_id}/event/`

### `POST /api/orders/{id}/dispatch-next/` (TCL-028)

Dispatches the order's next step as TCL-002 DCMDs (QC + TT paired on one
HandoffId, then TT→RTG once that hand-off has transferred). Optional body:
`{"equipment_id": <id>}` to name the CHE. Clients should branch on `code`,
not on `detail`, which is human text.

| Status | `code` | When |
|---|---|---|
| 201 | none | New DCMDs queued. |
| 200 | `nothing_to_dispatch`, `already_dispatched`, `waiting_for_handoff`, `earlier_operation_incomplete` | No-op re-call: a leg of the order is still dispatched/working **and** its simulation session is running and node-connected. Nothing new is sent. |
| 409 | `order_not_released` | The order is not released or in progress. |
| 409 | `nothing_to_dispatch`, `already_dispatched`, `waiting_for_handoff`, `earlier_operation_incomplete` | The same codes as the 200 row, but no leg of the order is in flight. |
| 409 | `simulation_not_running` | A leg is in flight, but its session is stopped or the Edge Node is offline (NDEATH), so the leg cannot progress. Restart or reset the simulation. |
| 409 | `operation_not_plannable` | The next operation (or the hand-off receiver leg) is not planned, e.g. blocked. |
| 409 | `no_simulation` | The Site has no running, connected simulation. |
| 409 | `no_equipment` | No fresh, available CHE fits the operation. |
| 409 | `dispatch_refused` | Any other service refusal without its own code. |
| 400 | `equipment_invalid` | The named `equipment_id` is not a fresh, available CHE of the right type in the active session. |
| 400 | `invalid_request` | Invalid body, e.g. `equipment_id: 0` or `"abc"`. Body: `{code, detail, errors}`, where `errors` is DRF's field errors. |
| 404 | none | Unknown order (checked before the body, so an unknown order with a bad body is still 404). |
| 401/403 | none | Missing or wrong `X-OES-Token`. |

Body shapes:

- 201: the order (as in `GET /api/orders/{id}/`) plus `"dispatched": true`.
- 200: the order plus `"dispatched": false`, `"code"` and `"detail"`. Here
  `detail` explains why nothing was sent; it is not an error. Check
  `dispatched`, not the presence of `detail`.
- 409 and 400 `equipment_invalid`: `{"code": "...", "detail": "..."}`.
- 400 `invalid_request`: `{"code": "invalid_request", "detail": "Invalid request body: <field>: <message>", "errors": {"<field>": ["<message>"]}}`.

### Godot result handling (contract rev 9.3 §3.2c)

| Result | OES behaviour |
|---|---|
| `failed`, any `Command/Result/Reason` | Generic leg failure. The code is stored as sent in `failure_reason` and sent as `leg_failed` `data.reason`; unknown codes are not rejected. |
| `failed`, Reason missing, null or blank | Same, with the default code **`UNSPECIFIED`**. |
| Any result with `Command/Result/Detail` | Stored as `failure_detail` (failed or cancelled legs only) and sent as `data.detail`. A null or whitespace-only Detail is empty and left out. |
| `failed` or `cancelled` with a mismatching `Command/Result/ContainerNumber` | Applied (the leg fails or is cancelled, so the command doesn't stay live). The reported number stays in the receipt's `raw_metrics`, `; container mismatch: reported X, expected Y` is appended to `failure_detail`, and a warning is logged. |
| Any other result with a mismatching number (`acknowledged`, `started`, `completed`, `handoff_completed`, …) | Rejected as `container_number_mismatch`; nothing changes. |

See [docs/UNS_CONTRACT.md](docs/UNS_CONTRACT.md) for MQTT topics and payloads.

Manual console changes are recorded as debug overrides. A subsequent simulator
observation supersedes the override; issuing acknowledged simulator state
commands is intentionally separate future work.

Godot never reads this database or MiniTOS directly. The restricted host runner
claims an OES-created session, launches the allowlisted image, and passes only
the Site/session identity, configuration revision, MQTT identity, and a
short-lived bootstrap token. The OES container does not receive the Docker
socket.


## Analytics visits API (read-only)

`GET /analytics/api/visits.json[?reset_epoch=…]` requires login and returns
`reset_epoch`, `epochs`, `visits`, and `reason: "no_data"` when there are no visits.
Without `reset_epoch`, the first epoch in `epochs` is selected. `epochs` lists
Historian `uns_raw` epochs from `scms/v2/` topics by most recently received message;
if there are none, it falls back to the epochs in `uns_event`. These fields are unchanged.

Two additive fields describe when Historian first received a message for each run:

- `reset_epoch_first_message_at`: the value for the returned `reset_epoch`, or `null`.
- `epoch_runs`: `[{"reset_epoch": "…", "first_message_at": "…" | null}, …]`, containing
  the same epochs as `epochs`, sorted by `first_message_at` descending with nulls last.
  Equal timestamps keep their order in `epochs`.

`first_message_at` is the earliest Historian `uns_raw.received_at` for that epoch,
counting only `scms/v2/` topics with `validation_status = 'ok'` and excluding
zero-byte clear markers. Epoch identifiers are opaque and are never parsed.
The value is `null` when there is no qualifying message, when the requested epoch
is unknown, or when the epoch is listed only through the legacy `uns_event` fallback.
Timestamps are UTC whole seconds with a `Z` suffix, for example `2027-01-02T07:10:04Z`;
fractional seconds are discarded. Both fields are included in the ETag.

## Plan 1 UNS Explorer backend (read-only)

Design v0.2 (vault `Dev Team Notes/Design/Plan 1 UNS Explorer - design 2026-12-22.md`).

- `python manage.py run_uns_explorer_subscriber` runs in the `oes-uns-explorer` compose service (same image, `scms` network, no published port). Live client `<MQTT_CLIENT_ID>-uns-explorer` (clean session, no will, never publishes) subscribes `scms/#` + `spBv1.0/#` at QoS 1. A cold scan client `<MQTT_CLIENT_ID>-uns-explorer-scan-<ms>` collects the retained set (settle 1.5 s, `spBv1.0/STATE/` included) every `UNS_EXPLORER_SCAN_INTERVAL_SECONDS` (7.5) and after each (re)connect; it owns `retained` / `retained_checked_at`.
- Tables live in the separate `uns_explorer` app, so `scenario_reset` keeps them (pre-reset rows are flagged, not deleted).
- `GET /uns/api/snapshot.json` (filters `prefix`, `retained_only`, `reset_epoch`, `anomalies_only`; ETag/304) and `GET /uns/api/topics/messages.json?topic=<exact>&limit=`; login required, GET/HEAD only.
- Caps (env): `UNS_EXPLORER_MESSAGES_PER_TOPIC` 20, `UNS_EXPLORER_MAX_TOPICS` 5000, `UNS_EXPLORER_MAX_PAYLOAD_BYTES` 65536; heartbeat stale after `UNS_EXPLORER_HEARTBEAT_STALE_SECONDS` 10.
- `uns_explorer/policy.py` is a verbatim copy of `RETAIN_POLICY_RULES` from `tests/e2e/uns_current_state.py`; `execution/test_uns_policy_drift.py` fails on drift.

