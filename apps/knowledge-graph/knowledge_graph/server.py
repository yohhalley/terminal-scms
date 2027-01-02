"""Internal read-only HTTP server for the Neo4j Knowledge Graph service.

Serves /healthz and /api/graph/* JSON endpoints with no host port published in
compose.yaml (D-125 / Historian internal-service convention).
"""
from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from . import cypher
from .store import GraphUnavailableError, NodeNotFoundError, compute_etag

_DELAYS_RE = re.compile(r"^/api/graph/containers/([0-9]+)/delays\.json$")
_CUSTODY_RE = re.compile(r"^/api/graph/containers/([0-9]+)/custody\.json$")


def _normalize_etag(value: str) -> str:
    text = value.strip()
    if text.startswith("W/"):
        text = text[2:].strip()
    return text.strip('"')


def _etag_matches(header: str, etag: str) -> bool:
    raw = (header or "").strip()
    if not raw:
        return False
    if raw == "*":
        return True
    wanted = _normalize_etag(etag)
    return any(_normalize_etag(part) == wanted for part in raw.split(","))


def _single_param(qs: dict[str, list[str]], key: str) -> str | None:
    values = qs.get(key)
    return values[0] if values else None


def create_server(
    address: tuple[str, int],
    *,
    store: Any,
    default_epoch_fn: Callable[[], str | None] = lambda: None,
    default_max_nodes: int = cypher.DEFAULT_MAX_NODES,
    default_max_edges: int = cypher.DEFAULT_MAX_EDGES,
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return None

        def _send_json(self, status: int, payload: dict[str, Any], *, etag: str | None = None) -> None:
            body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "private, no-cache")
            self.send_header("Content-Length", str(len(body)))
            if etag:
                self.send_header("ETag", etag)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_json_with_etag(self, payload: dict[str, Any]) -> None:
            etag = compute_etag(payload)
            if _etag_matches(self.headers.get("If-None-Match", ""), etag):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, no-cache")
                self.end_headers()
                return
            self._send_json(200, payload, etag=etag)

        def _send_error(self, status: int, error: str, reason: str) -> None:
            self._send_json(status, {"error": error, "reason": reason})

        def _resolve_epoch(self, qs: dict[str, list[str]]) -> str:
            raw = _single_param(qs, "reset_epoch")
            if raw is not None and raw.strip() != "":
                return cypher.validate_reset_epoch(raw)
            fallback = default_epoch_fn()
            if fallback:
                return cypher.validate_reset_epoch(fallback)
            if not store.ping():
                raise GraphUnavailableError("Neo4j is not available.")
            raise ValueError("reset_epoch is required when no active epoch is synced")

        def _neighbourhood(self, qs):
            cypher.check_neighbourhood_params(qs)
            one = lambda key: qs[key][0] if key in qs else None
            depth = cypher.parse_neighbourhood_depth(one("depth"))
            max_nodes = cypher.parse_neighbourhood_max_nodes(one("max_nodes"))
            include_excluded = cypher.parse_neighbourhood_include_excluded(one("include_excluded"))
            cursor = None
            if "cursor" in qs:
                cursor = cypher.decode_neighbourhood_cursor(qs["cursor"][0])

            raw_epoch = one("reset_epoch")
            if raw_epoch is not None:
                if not cypher.RESET_EPOCH_RE.fullmatch(raw_epoch):
                    raise ValueError("reset_epoch must match ^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
                epoch = raw_epoch
            elif cursor is not None:
                epoch = cursor["reset_epoch"]
            else:
                epoch = self._resolve_epoch(qs)

            root = cypher.validate_neighbourhood_node(one("node"), epoch)
            after = None
            if cursor is not None:
                after = cypher.check_neighbourhood_cursor_binding(
                    cursor,
                    reset_epoch=epoch,
                    root=root,
                    depth=depth,
                    include_excluded=include_excluded,
                    max_nodes=max_nodes,
                )
            return store.query_neighbourhood(
                epoch,
                root,
                depth=depth,
                max_nodes=max_nodes,
                include_excluded=include_excluded,
                after=after,
            )

        def _handle_read(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query, keep_blank_values=True)

            if path == "/healthz":
                if store.ping():
                    self._send_json(200, {"status": "ok", "neo4j": "ok"})
                else:
                    self._send_error(503, "Neo4j is not available.", "kg_unavailable")
                return

            try:
                if path == "/api/graph/neighbourhood.json":
                    payload = self._neighbourhood(qs)
                    self._send_json_with_etag(payload)
                    return

                if path == "/api/graph/search.json":
                    number = cypher.validate_container_search_params(qs)
                    epoch = self._resolve_epoch(qs)
                    payload = store.query_container_search(epoch, number)
                    self._send_json_with_etag(payload)
                    return

                if path == "/api/graph/summary.json":
                    epoch = self._resolve_epoch(qs)
                    payload = store.query_summary(epoch)
                    self._send_json_with_etag(payload)
                    return

                if path == "/api/graph/subgraph.json":
                    epoch = self._resolve_epoch(qs)
                    raw_cv = _single_param(qs, "carrier_visit")
                    carrier_visit_id = (
                        cypher.validate_positive_int(raw_cv, name="carrier_visit")
                        if raw_cv is not None and raw_cv.strip() != ""
                        else None
                    )
                    raw_c = _single_param(qs, "container")
                    container_visit_id = (
                        cypher.validate_positive_int(raw_c, name="container")
                        if raw_c is not None and raw_c.strip() != ""
                        else None
                    )
                    include_excluded = cypher.validate_bool(_single_param(qs, "include_excluded"), default=False)
                    max_nodes = cypher.validate_limit(
                        _single_param(qs, "max_nodes"),
                        default=default_max_nodes,
                        maximum=cypher.HARD_MAX_NODES,
                    )
                    max_edges = cypher.validate_limit(
                        _single_param(qs, "max_edges"),
                        default=default_max_edges,
                        maximum=cypher.HARD_MAX_EDGES,
                    )
                    payload = store.query_subgraph(
                        epoch,
                        carrier_visit_id=carrier_visit_id,
                        container_visit_id=container_visit_id,
                        include_excluded=include_excluded,
                        max_nodes=max_nodes,
                        max_edges=max_edges,
                    )
                    self._send_json_with_etag(payload)
                    return

                m_delays = _DELAYS_RE.match(path)
                if m_delays:
                    cid = cypher.validate_positive_int(m_delays.group(1), name="container_visit_id")
                    epoch = self._resolve_epoch(qs)
                    include_excluded = cypher.validate_bool(_single_param(qs, "include_excluded"), default=False)
                    payload = store.query_container_delays(epoch, cid, include_excluded=include_excluded)
                    if payload is None:
                        self._send_error(404, "Container not found.", "container_not_found")
                        return
                    self._send_json_with_etag(payload)
                    return

                m_custody = _CUSTODY_RE.match(path)
                if m_custody:
                    cid = cypher.validate_positive_int(m_custody.group(1), name="container_visit_id")
                    epoch = self._resolve_epoch(qs)
                    payload = store.query_container_custody(epoch, cid)
                    if payload is None:
                        self._send_error(404, "Container not found.", "container_not_found")
                        return
                    self._send_json_with_etag(payload)
                    return

                self._send_error(404, "Endpoint not found.", "not_found")
            except cypher.NeighbourhoodError as exc:
                self._send_error(exc.status, str(exc), exc.reason)
            except NodeNotFoundError:
                self._send_error(404, "Node not found.", "node_not_found")
            except cypher.InvalidContainerNumberError as exc:
                self._send_error(400, str(exc), "invalid_container_number")
            except ValueError as exc:
                self._send_error(400, str(exc), "bad_request")
            except GraphUnavailableError:
                self._send_error(503, "Knowledge graph is not available.", "kg_unavailable")

        def do_GET(self) -> None:
            self._handle_read()

        def do_HEAD(self) -> None:
            self._handle_read()

        def do_POST(self) -> None:
            self._send_error(405, "Method not allowed.", "method_not_allowed")

        def do_PUT(self) -> None:
            self._send_error(405, "Method not allowed.", "method_not_allowed")

        def do_DELETE(self) -> None:
            self._send_error(405, "Method not allowed.", "method_not_allowed")

        def do_PATCH(self) -> None:
            self._send_error(405, "Method not allowed.", "method_not_allowed")

    return ThreadingHTTPServer(address, Handler)
