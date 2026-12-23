"""HTTP API tests for the internal read-only knowledge-graph server."""
from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request

from knowledge_graph.projection import project_epoch_snapshot
from knowledge_graph.server import create_server
from knowledge_graph.store import GraphUnavailableError, InMemoryGraphStore
from tests.test_projection import EPOCH_A, _sample_epoch_inputs


class _FailingStore(InMemoryGraphStore):
    def ping(self) -> bool:
        return False

    def query_summary(self, reset_epoch: str):
        raise GraphUnavailableError("neo4j unreachable")

    def query_subgraph(self, reset_epoch: str, **kwargs):
        raise GraphUnavailableError("neo4j unreachable")

    def query_container_delays(self, reset_epoch: str, container_visit_id: int, **kwargs):
        raise GraphUnavailableError("neo4j unreachable")

    def query_container_custody(self, reset_epoch: str, container_visit_id: int):
        raise GraphUnavailableError("neo4j unreachable")


class KnowledgeGraphServerTests(unittest.TestCase):
    def setUp(self):
        events, transitions = _sample_epoch_inputs(EPOCH_A)
        self.store = InMemoryGraphStore()
        self.store.replace_epoch(project_epoch_snapshot(EPOCH_A, events, transitions))
        self.server = create_server(
            ("127.0.0.1", 0),
            store=self.store,
            default_epoch_fn=lambda: EPOCH_A,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _request(self, path: str, *, method: str = "GET", headers: dict | None = None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            method=method,
            headers=headers or {},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers.items()), resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers.items()), exc.read().decode("utf-8")

    def test_healthz_ok(self):
        status, _hdrs, body = self._request("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_summary_and_etag_304(self):
        status, hdrs, body = self._request(f"/api/graph/summary.json?reset_epoch={EPOCH_A}")
        self.assertEqual(status, 200)
        etag = hdrs.get("ETag")
        self.assertTrue(etag)
        data = json.loads(body)
        self.assertEqual(data["reset_epoch"], EPOCH_A)
        self.assertEqual(data["real_delay_count"], 3)

        status2, _h2, body2 = self._request(
            f"/api/graph/summary.json?reset_epoch={EPOCH_A}",
            headers={"If-None-Match": etag},
        )
        self.assertEqual(status2, 304)
        self.assertEqual(body2, "")

    def test_subgraph_and_caps(self):
        status, _h, body = self._request(
            f"/api/graph/subgraph.json?reset_epoch={EPOCH_A}&max_nodes=5&max_edges=3"
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertLessEqual(len(data["nodes"]), 5)
        self.assertLessEqual(len(data["edges"]), 3)
        self.assertTrue(data["truncated"])

    def test_delays_and_custody_endpoints(self):
        st, _h, body = self._request(
            f"/api/graph/containers/101/delays.json?reset_epoch={EPOCH_A}"
        )
        self.assertEqual(st, 200)
        delays = json.loads(body)
        self.assertEqual(len(delays["delays"]), 3)
        self.assertEqual(delays["excluded_count"], 2)

        st2, _h2, body2 = self._request(
            f"/api/graph/containers/101/delays.json?reset_epoch={EPOCH_A}&include_excluded=true"
        )
        self.assertEqual(st2, 200)
        self.assertEqual(len(json.loads(body2)["delays"]), 5)

        st3, _h3, body3 = self._request(
            f"/api/graph/containers/101/custody.json?reset_epoch={EPOCH_A}"
        )
        self.assertEqual(st3, 200)
        self.assertEqual(json.loads(body3)["container"]["current_che_name"], "RTG01")

        st4, _h4, _b4 = self._request(
            f"/api/graph/containers/999999/custody.json?reset_epoch={EPOCH_A}"
        )
        self.assertEqual(st4, 404)

    def test_rejects_mutating_methods_and_bad_params(self):
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            st, _h, _b = self._request("/api/graph/summary.json", method=method)
            self.assertEqual(st, 405, method)

        for bad_path in (
            "/api/graph/summary.json?reset_epoch=bad'OR+1=1",
            "/api/graph/subgraph.json?max_nodes=9999",
            "/api/graph/subgraph.json?max_edges=0",
            "/api/graph/subgraph.json?carrier_visit=abc",
            "/api/graph/containers/0/delays.json",
            "/api/graph/containers/101/delays.json?include_excluded=maybe",
        ):
            st, _h, _b = self._request(bad_path)
            self.assertEqual(st, 400, bad_path)

    def test_returns_503_when_neo4j_unavailable(self):
        failing_server = create_server(
            ("127.0.0.1", 0),
            store=_FailingStore(),
            default_epoch_fn=lambda: EPOCH_A,
        )
        port = failing_server.server_address[1]
        t = threading.Thread(target=failing_server.serve_forever, daemon=True)
        t.start()
        try:
            for path in ("/healthz", "/api/graph/summary.json", "/api/graph/subgraph.json", "/api/graph/containers/101/delays.json"):
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 503, path)
        finally:
            failing_server.shutdown()
            failing_server.server_close()
            t.join(timeout=2)


    def test_returns_503_when_no_epoch_synced_and_neo4j_down(self):
        failing_server = create_server(
            ("127.0.0.1", 0),
            store=_FailingStore(),
            default_epoch_fn=lambda: None,
        )
        port = failing_server.server_address[1]
        t = threading.Thread(target=failing_server.serve_forever, daemon=True)
        t.start()
        try:
            for path in ("/api/graph/summary.json", "/api/graph/subgraph.json", "/api/graph/containers/101/delays.json"):
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 503, path)
        finally:
            failing_server.shutdown()
            failing_server.server_close()
            t.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
