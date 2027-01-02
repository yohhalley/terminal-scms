# Knowledge Graph Service (D-134 Slice 3 / D-133)

Standalone Neo4j Community projection and read-only query service for D-133:
current state + custody chain over the D-075 7-node set (`Vessel`, `Visit`, `Container`, `CHE`, `Move`, `Delay`, `Process`) plus SME's `ProcessStep` node (`Move -[:PART_OF]-> ProcessStep -[:OF]-> Process`, issue #63).

TimescaleDB Historian (`apps/historian`) remains the source of truth for temporal history; Neo4j stores the derived current state, custody chain, and cross-machine delay attribution (D-140 1B).

## Compose usage

Both `neo4j` and `knowledge-graph` sit behind the `knowledge-graph` profile with **no host ports published** (internal network `scms` only):

```bash
docker compose --profile historian --profile knowledge-graph up -d --build
```

## Read-only internal HTTP API

- `GET /healthz`
- `GET /api/graph/summary.json?reset_epoch=...`
- `GET /api/graph/subgraph.json?reset_epoch=...&carrier_visit=&container=&include_excluded=&max_nodes=&max_edges=`
- `GET /api/graph/search.json?container_number=...&reset_epoch=...` (exact match by container number)
- `GET /api/graph/containers/<id>/delays.json?reset_epoch=...&include_excluded=` (**Q1: Why was container X delayed?**)
- `GET /api/graph/containers/<id>/custody.json?reset_epoch=...` (**Q2: Where is container X and how did it get there?**)

OES proxies these read-only endpoints behind `@login_required` at `/analytics/api/graph/*`.

## Container-number search

`GET /analytics/api/graph/search.json?container_number=QZXU1234568[&reset_epoch=…]` on OES
requires login and forwards `container_number` and `reset_epoch` to the internal
`GET /api/graph/search.json`. These are the only accepted parameters; unknown or repeated
parameters return 400 `bad_request`.

The input (at most 128 raw characters) is uppercased and all whitespace is removed.
The result must match `^[A-Z]{4}[0-9]{7}$`; only the format is checked, not the ISO check digit.
Prefixes and internal ids are not searched. `reset_epoch` defaults to the KG's active synced epoch.

Response:

```json
{"reset_epoch":"E1","query":"QZXU1234568","truncated":false,"matches":[{"key":"E1:container:123","container_number":"QZXU1234568","container_visit_ids":[123],"carrier_visit_ids":[7],"status":"InYard"}]}
```

There is one match per Container node (one per container visit), sorted by `key`.
At most 20 matches are returned, and `truncated` is true when more exist.
`carrier_visit_ids` is `[]` when unknown. A valid number with no match returns 200 with `matches: []`.

Errors use `{"error": "…", "reason": "<code>"}`:

- 400 `invalid_container_number`: missing, empty, too long, or invalid container number.
- 400 `bad_request`: invalid epoch, unknown or repeated parameters, or no active epoch.
- 503 `kg_unavailable`: the knowledge graph is unavailable.

The projection stores container numbers normalised the same way, and the non-unique
`container_epoch_number_idx` index covers `(reset_epoch, container_number)`.
Every Container node returned by `subgraph.json` carries `container_number`, or `""` when unknown.

## Scenario-reset isolation

Every node carries `reset_epoch` and a composite unique key `{reset_epoch}:{kind}:{id}` so multiple epochs never collide in Neo4j Community. `replace_epoch` prunes stale nodes and rebuilds edges for that epoch only.

## Delay attribution & excluded records

- `real_delay` (`excluded: false`): `B5` (`at_source_waiting` -> QC), `B7` (`at_destination_waiting` -> RTG), `QC_WAIT_TT` / `RTG_WAIT_TT` (`waiting_for_tt` -> TT). Zero-duration waits are omitted.
- `synthetic_skip` / `simulator_failure` (`excluded: true`, `is_simulator_failure: true`): `step_skipped`, `leg_failed`, `order_failed`, `handoff_exception`, `leg_exception`. Excluded from Q1 by default; pass `include_excluded=true` to inspect them.
