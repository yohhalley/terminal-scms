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
- `GET /api/graph/neighbourhood.json?node=<key>&depth=1|2&max_nodes=&cursor=&reset_epoch=&include_excluded=` (bounded neighbourhood)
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

## Neighbourhood

`GET /analytics/api/graph/neighbourhood.json?node=<key>[&depth=1|2][&max_nodes=N][&cursor=…][&reset_epoch=…][&include_excluded=true]`
on OES requires login and forwards only those parameters to the internal
`GET /api/graph/neighbourhood.json`. Unknown or repeated parameters return 400 `bad_request`.

Response:

```json
{"reset_epoch":"E1","root":"E1:container:1","depth":1,"nodes":[],"edges":[{"source":"E1:container:1","target":"E1:visit:1","type":"ARRIVES_ON"}],"truncated":false,"edges_truncated":false,"next_cursor":null,"limits":{"max_nodes":50,"max_depth":2,"max_edges":300,"hard_max_nodes":150}}
```

`nodes` uses the same full property objects plus `label` as `subgraph.json`, and every Container node carries `container_number` (`""` when unknown). `edges` keeps each relationship's stored direction and is sorted by `(source, type, target)`.

- `depth` defaults to 1. Positive values above 2 are clamped to 2. `max_nodes` defaults to 50 and is clamped to the hard maximum of 150. Zero, negative or non-integer values return 400 `invalid_depth` or 400 `invalid_max_nodes`.
- Traversal follows relationships in both directions, up to `depth` hops. Nodes are ordered by shortest distance from the root, then by key, with the root first on page 1.
- `max_nodes` is the page size and counts the root on page 1. Later pages do not repeat the root.
- Each edge is returned on the page of whichever of its endpoints comes later in that order, so an edge is never duplicated and never refers to a node the client has not received. At most 300 edges are returned per page.
- `next_cursor` is non-null only when more nodes remain. `edges_truncated` is true when edges were cut; edges are not paged. `truncated` is true when more nodes remain or edges were cut. `limits.max_nodes` is the effective page size.
- Excluded Delay nodes stay hidden, and are not traversed through, unless `include_excluded=true`, as in `subgraph.json`.
- The cursor is unpadded base64url of JSON `{"v":1,"reset_epoch","root","depth","include_excluded","max_nodes","last":[distance,key]}`. It binds the effective (clamped) values. Paging is keyset: the next page starts strictly after `last`, so a resync between pages does not shift offsets. When `reset_epoch` is omitted and a cursor is given, the cursor's epoch is used. Cursors are at most 2048 characters and node keys at most 512.
- Every node and relationship is scoped to the resolved `reset_epoch`, which defaults to the active synced epoch. The 5-second read timeout is unchanged.
- `subgraph.json` is unchanged.

Errors use `{"error": "…", "reason": "<code>"}`:

- 400 `invalid_node`: `node` is missing, malformed, a bare internal id, or a key that does not start with `<resolved reset_epoch>:`.
- 404 `node_not_found`: a well-formed key that does not exist in that epoch, or an excluded Delay root without `include_excluded=true`.
- 400 `invalid_cursor`: the cursor is malformed, longer than 2048 characters, or does not match the request.
- 400 `bad_request`: unknown or repeated parameters, an invalid `reset_epoch` or `include_excluded`, or no active epoch.
- 503 `kg_unavailable`: the knowledge graph is unavailable.

## Scenario-reset isolation

Every node carries `reset_epoch` and a composite unique key `{reset_epoch}:{kind}:{id}` so multiple epochs never collide in Neo4j Community. `replace_epoch` prunes stale nodes and rebuilds edges for that epoch only.

## Delay attribution & excluded records

- `real_delay` (`excluded: false`): `B5` (`at_source_waiting` -> QC), `B7` (`at_destination_waiting` -> RTG), `QC_WAIT_TT` / `RTG_WAIT_TT` (`waiting_for_tt` -> TT). Zero-duration waits are omitted.
- `synthetic_skip` / `simulator_failure` (`excluded: true`, `is_simulator_failure: true`): `step_skipped`, `leg_failed`, `order_failed`, `handoff_exception`, `leg_exception`. Excluded from Q1 by default; pass `include_excluded=true` to inspect them.
