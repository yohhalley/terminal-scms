"""Neo4j Community graph store adapter and deterministic in-memory test store."""
from __future__ import annotations

import hashlib
import json
import threading
from collections import Counter, defaultdict
from typing import Any

from . import cypher
from .projection import GraphSnapshot
from .schema import SCHEMA_STATEMENTS


class GraphUnavailableError(RuntimeError):
    """Raised when Neo4j cannot be reached or the neo4j driver is unavailable."""


def _compute_etag(payload: dict[str, Any]) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f'"{hashlib.sha256(body).hexdigest()[:24]}"'


def _strip_internal_props(props: dict[str, Any]) -> dict[str, Any]:
    return dict(props)


def _container_search_result(epoch: str, number: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(rows, key=lambda r: r["key"])
    limit = cypher.SEARCH_MAX_MATCHES
    matches = []
    for row in ordered[:limit]:
        carrier = row.get("carrier_visit_id")
        matches.append({
            "key": row["key"],
            "container_number": row.get("container_number") or "",
            "container_visit_ids": [row["container_visit_id"]],
            "carrier_visit_ids": [] if carrier is None else [carrier],
            "status": row.get("status") or "",
        })
    return {
        "reset_epoch": epoch,
        "query": number,
        "truncated": len(ordered) > limit,
        "matches": matches,
    }


def _subgraph_container_node(node: dict[str, Any]) -> dict[str, Any]:
    if node.get("label") == "Container" and node.get("container_number") is None:
        return {**node, "container_number": ""}
    return node


def _search_epoch(reset_epoch: str, container_number: str) -> tuple[str, str]:
    epoch = cypher.validate_reset_epoch(reset_epoch)
    return epoch, cypher.validate_container_search_number(container_number)


class NodeNotFoundError(LookupError):
    """Raised when a neighbourhood root does not exist or is a hidden excluded Delay."""


def _is_hidden_delay(node: dict[str, Any]) -> bool:
    return node.get("label") == "Delay" and bool(node.get("excluded"))


def _neighbourhood_distances(
    root: str,
    depth: int,
    include_excluded: bool,
    nodes: dict[str, dict[str, Any]],
    neighbours_fn,
) -> dict[str, int]:
    """Breadth-first shortest distances from root, traversing both directions."""
    dist = {root: 0}
    frontier = [root]
    for hop in range(1, depth + 1):
        if not frontier:
            break
        found = neighbours_fn(frontier)
        nxt = []
        for key, node in found.items():
            if key in dist or key not in nodes:
                continue
            if not include_excluded and _is_hidden_delay(node):
                continue
            dist[key] = hop
            nxt.append(key)
        frontier = nxt
    return dist


def _neighbourhood_page(
    *,
    epoch: str,
    root: str,
    depth: int,
    max_nodes: int,
    include_excluded: bool,
    after: tuple[int, str] | None,
    dist: dict[str, int],
    nodes: dict[str, dict[str, Any]],
    edges: list[dict[str, str]],
) -> dict[str, Any]:
    order = sorted(dist, key=lambda k: (dist[k], k))
    rank = {key: i for i, key in enumerate(order)}
    start = 0
    if after is not None:
        start = len(order)
        for i, key in enumerate(order):
            if (dist[key], key) > (after[0], after[1]):
                start = i
                break
    page = order[start:start + max_nodes]
    more_nodes = len(order) > start + max_nodes
    page_set = set(page)

    chosen: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for edge in edges:
        source, target, typ = edge["source"], edge["target"], edge["type"]
        if source not in rank or target not in rank:
            continue
        ident = (source, typ, target)
        if ident in seen:
            continue
        seen.add(ident)
        later = source if rank[source] >= rank[target] else target
        if later in page_set:
            chosen.append({"source": source, "target": target, "type": typ})
    chosen.sort(key=lambda x: (x["source"], x["type"], x["target"]))
    edges_truncated = len(chosen) > cypher.NEIGHBOURHOOD_MAX_EDGES
    chosen = chosen[:cypher.NEIGHBOURHOOD_MAX_EDGES]

    next_cursor = None
    if more_nodes and page:
        last_key = page[-1]
        next_cursor = cypher.encode_neighbourhood_cursor(
            reset_epoch=epoch,
            root=root,
            depth=depth,
            include_excluded=include_excluded,
            max_nodes=max_nodes,
            last=(dist[last_key], last_key),
        )
    return {
        "reset_epoch": epoch,
        "root": root,
        "depth": depth,
        "nodes": [_subgraph_container_node(dict(nodes[k])) for k in page],
        "edges": chosen,
        "truncated": more_nodes or edges_truncated,
        "edges_truncated": edges_truncated,
        "next_cursor": next_cursor,
        "limits": {
            "max_nodes": max_nodes,
            "max_depth": cypher.NEIGHBOURHOOD_MAX_DEPTH,
            "max_edges": cypher.NEIGHBOURHOOD_MAX_EDGES,
            "hard_max_nodes": cypher.NEIGHBOURHOOD_HARD_MAX_NODES,
        },
    }


def _check_neighbourhood_root(node: dict[str, Any] | None, include_excluded: bool) -> dict[str, Any]:
    if node is None or (not include_excluded and _is_hidden_delay(node)):
        raise NodeNotFoundError("Node not found.")
    return node


class InMemoryGraphStore:
    """Thread-safe in-memory mirror of Neo4jGraphStore for unit tests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._nodes_by_epoch: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        self._edges_by_epoch: dict[str, list[dict[str, str]]] = defaultdict(list)

    def ensure_schema(self) -> None:
        return None

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        return None

    def clear_epoch(self, reset_epoch: str) -> None:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        with self._lock:
            self._nodes_by_epoch.pop(epoch, None)
            self._edges_by_epoch.pop(epoch, None)

    def replace_epoch(self, snapshot: GraphSnapshot) -> None:
        epoch = cypher.validate_reset_epoch(snapshot.reset_epoch)
        with self._lock:
            self._nodes_by_epoch[epoch] = {n["key"]: dict(n) for n in snapshot.nodes}
            self._edges_by_epoch[epoch] = [dict(e) for e in snapshot.edges]

    def query_summary(self, reset_epoch: str) -> dict[str, Any]:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        with self._lock:
            nodes = list(self._nodes_by_epoch.get(epoch, {}).values())
            edges = list(self._edges_by_epoch.get(epoch, []))

        counts = Counter(n["label"] for n in nodes)
        real_delays = [n for n in nodes if n["label"] == "Delay" and not n.get("excluded")]
        excluded_delays = [n for n in nodes if n["label"] == "Delay" and n.get("excluded")]

        by_cause: dict[tuple[str, str, int | None, str], list[int]] = defaultdict(list)
        for d in real_delays:
            k = (
                d.get("category", ""),
                d.get("cause", ""),
                d.get("wait_cause_che_id"),
                d.get("wait_cause_che_name", ""),
            )
            by_cause[k].append(int(d.get("duration_ms") or 0))

        top_causes = [
            {
                "category": cat,
                "cause": cause,
                "wait_cause_che_id": che_id,
                "wait_cause_che_name": che_name,
                "count": len(durs),
                "total_duration_ms": sum(durs),
            }
            for (cat, cause, che_id, che_name), durs in by_cause.items()
        ]
        top_causes.sort(key=lambda r: (-r["total_duration_ms"], -r["count"], r["cause"]))

        return {
            "reset_epoch": epoch,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "counts": dict(sorted(counts.items())),
            "real_delay_count": len(real_delays),
            "excluded_delay_count": len(excluded_delays),
            "total_real_delay_ms": sum(int(d.get("duration_ms") or 0) for d in real_delays),
            "top_causes": top_causes[:20],
        }

    def query_subgraph(
        self,
        reset_epoch: str,
        *,
        carrier_visit_id: int | None = None,
        container_visit_id: int | None = None,
        include_excluded: bool = False,
        max_nodes: int = cypher.DEFAULT_MAX_NODES,
        max_edges: int = cypher.DEFAULT_MAX_EDGES,
    ) -> dict[str, Any]:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        with self._lock:
            all_nodes = sorted(self._nodes_by_epoch.get(epoch, {}).values(), key=lambda n: n["key"])
            all_edges = list(self._edges_by_epoch.get(epoch, []))

        filtered_nodes = []
        for n in all_nodes:
            if not include_excluded and n["label"] == "Delay" and n.get("excluded"):
                continue
            if carrier_visit_id is not None and n["label"] != "CHE" and n.get("carrier_visit_id") != carrier_visit_id:
                continue
            if (
                container_visit_id is not None
                and n["label"] not in {"Vessel", "Visit", "Process", "ProcessStep", "CHE"}
                and n.get("container_visit_id") != container_visit_id
            ):
                continue
            filtered_nodes.append(n)

        nodes_truncated = len(filtered_nodes) > max_nodes
        capped_nodes = filtered_nodes[:max_nodes]
        kept_keys = {n["key"] for n in capped_nodes}

        filtered_edges = [
            e for e in all_edges if e["source"] in kept_keys and e["target"] in kept_keys
        ]
        filtered_edges.sort(key=lambda e: (e["source"], e["type"], e["target"]))
        edges_truncated = len(filtered_edges) > max_edges
        capped_edges = filtered_edges[:max_edges]

        return {
            "reset_epoch": epoch,
            "nodes": [_subgraph_container_node(n) for n in capped_nodes],
            "edges": capped_edges,
            "truncated": nodes_truncated or edges_truncated,
            "max_nodes": max_nodes,
            "max_edges": max_edges,
        }

    def query_container_search(self, reset_epoch: str, container_number: str) -> dict[str, Any]:
        epoch, number = _search_epoch(reset_epoch, container_number)
        with self._lock:
            rows = [
                dict(n)
                for n in self._nodes_by_epoch.get(epoch, {}).values()
                if n.get("label") == "Container"
                and n.get("reset_epoch") == epoch
                and n.get("container_number") == number
            ]
        return _container_search_result(epoch, number, rows)


    def query_neighbourhood(
        self,
        reset_epoch: str,
        root: str,
        *,
        depth: int,
        max_nodes: int,
        include_excluded: bool = False,
        after: tuple[int, str] | None = None,
    ) -> dict[str, Any]:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        with self._lock:
            nodes = {
                k: dict(v) for k, v in self._nodes_by_epoch.get(epoch, {}).items()
                if v.get("reset_epoch") == epoch
            }
            edges = [dict(x) for x in self._edges_by_epoch.get(epoch, [])]
        _check_neighbourhood_root(nodes.get(root), include_excluded)

        adj: dict[str, set[str]] = defaultdict(set)
        for edge in edges:
            if edge["source"] in nodes and edge["target"] in nodes:
                adj[edge["source"]].add(edge["target"])
                adj[edge["target"]].add(edge["source"])

        def neighbours(frontier):
            out = {}
            for key in frontier:
                for nb in adj.get(key, ()):
                    out[nb] = nodes[nb]
            return out

        dist = _neighbourhood_distances(root, depth, include_excluded, nodes, neighbours)
        return _neighbourhood_page(
            epoch=epoch, root=root, depth=depth, max_nodes=max_nodes,
            include_excluded=include_excluded, after=after, dist=dist, nodes=nodes, edges=edges,
        )


    def query_container_delays(
        self,
        reset_epoch: str,
        container_visit_id: int,
        *,
        include_excluded: bool = False,
    ) -> dict[str, Any] | None:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        cid = cypher.validate_positive_int(container_visit_id, name="container_visit_id")
        with self._lock:
            nodes = self._nodes_by_epoch.get(epoch, {})
            edges = self._edges_by_epoch.get(epoch, [])
            c_node = next(
                (n for n in nodes.values() if n["label"] == "Container" and n.get("container_visit_id") == cid),
                None,
            )
            if c_node is None:
                return None

            delay_keys = {e["target"] for e in edges if e["source"] == c_node["key"] and e["type"] == "HAS_DELAY"}
            on_step = {e["source"]: e["target"] for e in edges if e["type"] == "ON_STEP"}
            all_delays = [nodes[k] for k in delay_keys if k in nodes and nodes[k]["label"] == "Delay"]

            excluded_count = sum(1 for d in all_delays if d.get("excluded"))
            selected = all_delays if include_excluded else [d for d in all_delays if not d.get("excluded")]
            selected.sort(key=lambda d: (-int(d.get("duration_ms") or 0), int(d.get("start_sim_time_ms") or 0), d["key"]))

            out = []
            for d in selected:
                item = dict(d)
                step_node = nodes.get(on_step.get(d["key"], ""))
                item["process_step"] = step_node["step_kind"] if step_node else ""
                out.append(item)

        return {
            "reset_epoch": epoch,
            "container": dict(c_node),
            "delays": out,
            "real_delay_count": len(all_delays) - excluded_count,
            "excluded_count": excluded_count,
            "total_delay_ms": sum(int(d.get("duration_ms") or 0) for d in out if not d.get("excluded")),
        }

    def query_container_custody(
        self,
        reset_epoch: str,
        container_visit_id: int,
    ) -> dict[str, Any] | None:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        cid = cypher.validate_positive_int(container_visit_id, name="container_visit_id")
        with self._lock:
            nodes = self._nodes_by_epoch.get(epoch, {})
            edges = self._edges_by_epoch.get(epoch, [])
            c_node = next(
                (n for n in nodes.values() if n["label"] == "Container" and n.get("container_visit_id") == cid),
                None,
            )
            if c_node is None:
                return None

            out_by_src: dict[tuple[str, str], list[str]] = defaultdict(list)
            for e in edges:
                out_by_src[(e["source"], e["type"])].append(e["target"])

            visit_node = None
            vessel_node = None
            v_keys = out_by_src.get((c_node["key"], "ARRIVES_ON"), [])
            if v_keys and v_keys[0] in nodes:
                visit_node = dict(nodes[v_keys[0]])
                vs_keys = out_by_src.get((visit_node["key"], "OF_VESSEL"), [])
                if vs_keys and vs_keys[0] in nodes:
                    vessel_node = dict(nodes[vs_keys[0]])

            at_che_keys = out_by_src.get((c_node["key"], "AT_CHE"), [])
            current_che = dict(nodes[at_che_keys[0]]) if at_che_keys and at_che_keys[0] in nodes else None

            raw_moves = [
                n for n in nodes.values()
                if n["label"] == "Move" and n.get("container_visit_id") == cid
            ]
            raw_moves.sort(
                key=lambda m: (
                    int(m.get("sim_time_ms") or 0),
                    m.get("occurred_at", ""),
                    int(m.get("leg_id") or 0),
                    m["key"],
                )
            )
            moves_out = []
            for m in raw_moves:
                item = dict(m)
                ps_keys = out_by_src.get((m["key"], "PART_OF"), [])
                ps_node = nodes.get(ps_keys[0]) if ps_keys else None
                item["process_step"] = ps_node["step_kind"] if ps_node else m.get("step_kind", "")
                p_type = ""
                if ps_node:
                    p_keys = out_by_src.get((ps_node["key"], "OF"), [])
                    p_node = nodes.get(p_keys[0]) if p_keys else None
                    if p_node:
                        p_type = p_node.get("process_type", "")
                item["process_type"] = p_type
                fc_keys = out_by_src.get((m["key"], "FROM_CHE"), [])
                tc_keys = out_by_src.get((m["key"], "TO_CHE"), [])
                item["from_che_name"] = nodes[fc_keys[0]]["che_name"] if fc_keys and fc_keys[0] in nodes else m.get("from_che_name", "")
                item["to_che_name"] = nodes[tc_keys[0]]["che_name"] if tc_keys and tc_keys[0] in nodes else m.get("to_che_name", "")
                moves_out.append(item)

        return {
            "reset_epoch": epoch,
            "container": dict(c_node),
            "visit": visit_node,
            "vessel": vessel_node,
            "current_che": current_che,
            "moves": moves_out,
        }


class Neo4jGraphStore:
    """Production Neo4j Community store backed by the official neo4j Bolt driver."""

    def __init__(
        self,
        uri: str,
        user: str,
        password: str,
        *,
        database: str = "neo4j",
        connection_timeout: float = 5.0,
        read_timeout: float = 5.0,
        write_timeout: float = 10.0,
    ) -> None:
        self._uri = uri
        self._user = user
        self._password = password
        self._database = database
        self._connection_timeout = connection_timeout
        self._read_timeout = read_timeout
        self._write_timeout = write_timeout
        self._driver = None
        self._lock = threading.Lock()

    def _neo4j_module(self):
        try:
            import neo4j
        except ImportError as exc:
            raise GraphUnavailableError("neo4j python driver is not installed") from exc
        return neo4j

    def _get_driver(self):
        with self._lock:
            if self._driver is not None:
                return self._driver
            neo4j = self._neo4j_module()
            try:
                self._driver = neo4j.GraphDatabase.driver(
                    self._uri,
                    auth=(self._user, self._password),
                    connection_timeout=self._connection_timeout,
                    max_transaction_retry_time=self._read_timeout,
                )
            except Exception as exc:
                raise GraphUnavailableError(f"failed to initialize Neo4j driver: {exc}") from exc
            return self._driver

    def _run_read(self, query: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        neo4j = self._neo4j_module()
        driver = self._get_driver()
        # neo4j 5.x: tx.run only accepts a str; a Query object raises
        # ValueError("Query object is only supported for session.run").
        # Carry the timeout on the transaction function instead.
        @neo4j.unit_of_work(timeout=self._read_timeout)
        def _tx(tx):
            return [record.data() for record in tx.run(query, params)]

        try:
            with driver.session(
                database=self._database,
                default_access_mode=neo4j.READ_ACCESS,
            ) as session:
                return session.execute_read(_tx)
        except GraphUnavailableError:
            raise
        except Exception as exc:
            raise GraphUnavailableError(f"Neo4j read failed: {exc}") from exc

    def _run_write(self, query: str, params: dict[str, Any]) -> None:
        neo4j = self._neo4j_module()
        driver = self._get_driver()
        @neo4j.unit_of_work(timeout=self._write_timeout)
        def _tx(tx):
            tx.run(query, params).consume()

        try:
            with driver.session(
                database=self._database,
                default_access_mode=neo4j.WRITE_ACCESS,
            ) as session:
                session.execute_write(_tx)
        except GraphUnavailableError:
            raise
        except Exception as exc:
            raise GraphUnavailableError(f"Neo4j write failed: {exc}") from exc

    def ensure_schema(self) -> None:
        for stmt in SCHEMA_STATEMENTS:
            self._run_write(stmt, {})

    def ping(self) -> bool:
        try:
            rows = self._run_read("RETURN 1 AS ok", {})
            return bool(rows and rows[0].get("ok") == 1)
        except GraphUnavailableError:
            return False

    def close(self) -> None:
        with self._lock:
            if self._driver is not None:
                self._driver.close()
                self._driver = None

    def clear_epoch(self, reset_epoch: str) -> None:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        self._run_write(cypher.CLEAR_EPOCH_CYPHER, {"reset_epoch": epoch})

    def replace_epoch(self, snapshot: GraphSnapshot) -> None:
        epoch = cypher.validate_reset_epoch(snapshot.reset_epoch)
        driver = self._get_driver()
        node_queries = [
            ("Vessel", cypher.UPSERT_VESSELS_CYPHER),
            ("Visit", cypher.UPSERT_VISITS_CYPHER),
            ("Container", cypher.UPSERT_CONTAINERS_CYPHER),
            ("CHE", cypher.UPSERT_CHES_CYPHER),
            ("Process", cypher.UPSERT_PROCESSES_CYPHER),
            ("ProcessStep", cypher.UPSERT_PROCESS_STEPS_CYPHER),
            ("Move", cypher.UPSERT_MOVES_CYPHER),
            ("Delay", cypher.UPSERT_DELAYS_CYPHER),
        ]
        edges_by_type: dict[str, list[dict[str, str]]] = defaultdict(list)
        for e in snapshot.edges:
            edges_by_type[e["type"]].append(e)
        keep_keys = [n["key"] for n in snapshot.nodes]

        def _tx(tx):
            for label, stmt in node_queries:
                rows = snapshot.nodes_by_label(label)
                if rows:
                    tx.run(stmt, {"reset_epoch": epoch, "rows": rows}).consume()
            tx.run(cypher.PRUNE_STALE_NODES_CYPHER, {"reset_epoch": epoch, "keep_keys": keep_keys}).consume()
            tx.run(cypher.PRUNE_ALL_EDGES_CYPHER, {"reset_epoch": epoch}).consume()
            for rel_type, rows in sorted(edges_by_type.items()):
                stmt = cypher.UPSERT_EDGES_CYPHER_BY_TYPE.get(rel_type)
                if stmt and rows:
                    tx.run(stmt, {"reset_epoch": epoch, "rows": rows}).consume()

        neo4j = self._neo4j_module()
        try:
            with driver.session(
                database=self._database,
                default_access_mode=neo4j.WRITE_ACCESS,
            ) as session:
                session.execute_write(_tx)
        except GraphUnavailableError:
            raise
        except Exception as exc:
            raise GraphUnavailableError(f"Neo4j replace_epoch failed: {exc}") from exc

    def query_summary(self, reset_epoch: str) -> dict[str, Any]:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        node_rows = self._run_read(cypher.SUMMARY_NODES_CYPHER, {"reset_epoch": epoch})
        edge_rows = self._run_read(cypher.SUMMARY_EDGES_CYPHER, {"reset_epoch": epoch})
        delay_rows = self._run_read(cypher.SUMMARY_DELAYS_CYPHER, {"reset_epoch": epoch})
        counts = {r["label"]: int(r["cnt"]) for r in node_rows if r.get("label")}
        edge_count = int(edge_rows[0]["cnt"]) if edge_rows and edge_rows[0].get("cnt") is not None else 0
        real_rows = [r for r in delay_rows if r.get("category") == "real_delay"]
        real_count = sum(int(r["cnt"]) for r in real_rows)
        excl_count = sum(int(r["cnt"]) for r in delay_rows if r.get("category") != "real_delay")
        total_real_ms = sum(int(r["total_duration_ms"] or 0) for r in real_rows)
        top_causes = [
            {
                "category": r.get("category") or "",
                "cause": r.get("cause") or "",
                "wait_cause_che_id": r.get("wait_cause_che_id"),
                "wait_cause_che_name": r.get("wait_cause_che_name") or "",
                "count": int(r.get("cnt") or 0),
                "total_duration_ms": int(r.get("total_duration_ms") or 0),
            }
            for r in real_rows[:20]
        ]
        return {
            "reset_epoch": epoch,
            "node_count": sum(counts.values()),
            "edge_count": edge_count,
            "counts": counts,
            "real_delay_count": real_count,
            "excluded_delay_count": excl_count,
            "total_real_delay_ms": total_real_ms,
            "top_causes": top_causes,
        }

    def query_subgraph(
        self,
        reset_epoch: str,
        *,
        carrier_visit_id: int | None = None,
        container_visit_id: int | None = None,
        include_excluded: bool = False,
        max_nodes: int = cypher.DEFAULT_MAX_NODES,
        max_edges: int = cypher.DEFAULT_MAX_EDGES,
    ) -> dict[str, Any]:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        node_rows = self._run_read(
            cypher.SUBGRAPH_NODES_CYPHER,
            {
                "reset_epoch": epoch,
                "carrier_visit_id": carrier_visit_id,
                "container_visit_id": container_visit_id,
                "include_excluded": include_excluded,
                "limit_plus_one": max_nodes + 1,
            },
        )
        nodes_truncated = len(node_rows) > max_nodes
        capped_rows = node_rows[:max_nodes]
        nodes = [
            _subgraph_container_node({**_strip_internal_props(r["props"]), "label": r["label"]})
            for r in capped_rows
        ]
        node_keys = [n["key"] for n in nodes]
        edges_truncated = False
        edges: list[dict[str, str]] = []
        if node_keys:
            edge_rows = self._run_read(
                cypher.SUBGRAPH_EDGES_CYPHER,
                {
                    "reset_epoch": epoch,
                    "node_keys": node_keys,
                    "limit_plus_one": max_edges + 1,
                },
            )
            edges_truncated = len(edge_rows) > max_edges
            edges = [
                {"source": r["source"], "type": r["rel_type"], "target": r["target"]}
                for r in edge_rows[:max_edges]
            ]
        return {
            "reset_epoch": epoch,
            "nodes": nodes,
            "edges": edges,
            "truncated": nodes_truncated or edges_truncated,
            "max_nodes": max_nodes,
            "max_edges": max_edges,
        }

    def query_container_search(self, reset_epoch: str, container_number: str) -> dict[str, Any]:
        epoch, number = _search_epoch(reset_epoch, container_number)
        rows = self._run_read(
            cypher.CONTAINER_SEARCH_CYPHER,
            {
                "reset_epoch": epoch,
                "container_number": number,
                "limit_plus_one": cypher.SEARCH_MAX_MATCHES + 1,
            },
        )
        return _container_search_result(epoch, number, rows)

    def query_neighbourhood(
        self,
        reset_epoch: str,
        root: str,
        *,
        depth: int,
        max_nodes: int,
        include_excluded: bool = False,
        after: tuple[int, str] | None = None,
    ) -> dict[str, Any]:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        rows = self._run_read(cypher.NEIGHBOURHOOD_ROOT_CYPHER, {"reset_epoch": epoch, "root": root})
        root_node = None
        if rows:
            root_node = {**_strip_internal_props(rows[0]["props"]), "label": rows[0]["label"]}
        _check_neighbourhood_root(root_node, include_excluded)
        nodes: dict[str, dict[str, Any]] = {root: root_node}

        def neighbours(frontier):
            found = self._run_read(
                cypher.NEIGHBOURHOOD_ADJACENT_CYPHER,
                {"reset_epoch": epoch, "frontier": list(frontier)},
            )
            out = {}
            for r in found:
                node = {**_strip_internal_props(r["props"]), "label": r["label"]}
                if node.get("reset_epoch", epoch) != epoch:
                    continue
                out[r["key"]] = node
                nodes.setdefault(r["key"], node)
            return out

        dist = _neighbourhood_distances(root, depth, include_excluded, nodes, neighbours)
        edge_rows = self._run_read(
            cypher.NEIGHBOURHOOD_EDGES_CYPHER,
            {"reset_epoch": epoch, "node_keys": sorted(dist)},
        )
        edges = [
            {"source": r["source"], "target": r["target"], "type": r["rel_type"]}
            for r in edge_rows
        ]
        return _neighbourhood_page(
            epoch=epoch, root=root, depth=depth, max_nodes=max_nodes,
            include_excluded=include_excluded, after=after, dist=dist, nodes=nodes, edges=edges,
        )

    def query_container_delays(
        self,
        reset_epoch: str,
        container_visit_id: int,
        *,
        include_excluded: bool = False,
    ) -> dict[str, Any] | None:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        cid = cypher.validate_positive_int(container_visit_id, name="container_visit_id")
        rows = self._run_read(
            cypher.CONTAINER_DELAYS_CYPHER,
            {"reset_epoch": epoch, "container_visit_id": cid},
        )
        if not rows:
            return None
        container = dict(rows[0]["container"])
        all_delays: list[dict[str, Any]] = []
        for r in rows:
            if not r.get("delay"):
                continue
            item = dict(r["delay"])
            item["process_step"] = r.get("process_step") or ""
            if r.get("owner_che_name") and not item.get("owner_che_name"):
                item["owner_che_name"] = r["owner_che_name"]
            if r.get("cause_che_name") and not item.get("wait_cause_che_name"):
                item["wait_cause_che_name"] = r["cause_che_name"]
            all_delays.append(item)
        excluded_count = sum(1 for d in all_delays if d.get("excluded"))
        selected = all_delays if include_excluded else [d for d in all_delays if not d.get("excluded")]
        return {
            "reset_epoch": epoch,
            "container": container,
            "delays": selected,
            "real_delay_count": len(all_delays) - excluded_count,
            "excluded_count": excluded_count,
            "total_delay_ms": sum(int(d.get("duration_ms") or 0) for d in selected if not d.get("excluded")),
        }

    def query_container_custody(
        self,
        reset_epoch: str,
        container_visit_id: int,
    ) -> dict[str, Any] | None:
        epoch = cypher.validate_reset_epoch(reset_epoch)
        cid = cypher.validate_positive_int(container_visit_id, name="container_visit_id")
        rows = self._run_read(
            cypher.CONTAINER_CUSTODY_CYPHER,
            {"reset_epoch": epoch, "container_visit_id": cid},
        )
        if not rows:
            return None
        first = rows[0]
        seen_moves: set[str] = set()
        moves: list[dict[str, Any]] = []
        for r in rows:
            m = r.get("move")
            if not m or m["key"] in seen_moves:
                continue
            seen_moves.add(m["key"])
            item = dict(m)
            item["process_step"] = r.get("process_step") or m.get("step_kind", "")
            item["process_type"] = r.get("process_type") or ""
            item["from_che_name"] = r.get("from_che_name") or m.get("from_che_name", "")
            item["to_che_name"] = r.get("to_che_name") or m.get("to_che_name", "")
            moves.append(item)
        return {
            "reset_epoch": epoch,
            "container": dict(first["container"]),
            "visit": dict(first["visit"]) if first.get("visit") else None,
            "vessel": dict(first["vessel"]) if first.get("vessel") else None,
            "current_che": dict(first["current_che"]) if first.get("current_che") else None,
            "moves": moves,
        }


def compute_etag(payload: dict[str, Any]) -> str:
    return _compute_etag(payload)
