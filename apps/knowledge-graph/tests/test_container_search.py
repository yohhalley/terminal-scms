"""Exact container-number search for the knowledge-graph service."""
from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
from urllib.parse import urlencode

from knowledge_graph.projection import GraphSnapshot, project_epoch_snapshot
from knowledge_graph.server import create_server
from knowledge_graph.store import GraphUnavailableError, InMemoryGraphStore, Neo4jGraphStore
from tests.test_neo4j_store_and_sync import _FakeResult, _install_fake_neo4j

NUM = "QZXU1234568"
INDEX = "CREATE INDEX container_epoch_number_idx IF NOT EXISTS FOR (n:Container) ON (n.reset_epoch, n.container_number)"


def node(epoch="E1", cid=123, number=NUM, carrier=7, status="InYard", label="Container"):
    return {
        "key": f"{epoch}:{label.lower()}:{cid}",
        "label": label,
        "reset_epoch": epoch,
        "container_visit_id": cid,
        "container_number": number,
        "carrier_visit_id": carrier,
        "status": status,
    }


def match(epoch="E1", cid=123, carrier=7, status="InYard", number=NUM):
    return {
        "key": f"{epoch}:container:{cid}",
        "container_number": number,
        "container_visit_ids": [cid],
        "carrier_visit_ids": [] if carrier is None else [carrier],
        "status": status,
    }


def put(store, epoch, nodes):
    store.replace_epoch(GraphSnapshot(reset_epoch=epoch, nodes=tuple(nodes), edges=(), digest="d"))


def visit(cid, data, epoch="E1"):
    return {
        "reset_epoch": epoch,
        "schema": "scms.visit.status_changed.v1",
        "entity_type": "container_visit",
        "entity_id": cid,
        "revision": 1,
        "payload": {"data": {"to_status": "InYard", **data}},
    }


def order(cid, order_obj):
    return {
        "reset_epoch": "E1",
        "schema": "scms.order.released.v1",
        "container_visit_id": cid,
        "order_id": cid,
        "carrier_visit_ids": [7],
        "payload": {"data": {"order": {"id": cid, "container_number": cid, **order_obj}}},
    }


def execution(cid, number):
    return {
        "reset_epoch": "E1",
        "schema": "scms.execution.event.v1",
        "container_visit_id": cid,
        "payload": {"data": {"event": "leg_started", "container_number": number}},
    }


class SearchApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = InMemoryGraphStore()
        cls.active = "E1"
        cls.server = create_server(
            ("127.0.0.1", 0), store=cls.store, default_epoch_fn=lambda: SearchApiTests.active
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        self.store._nodes_by_epoch.clear()
        self.store._edges_by_epoch.clear()
        type(self).active = "E1"
        put(self.store, "E1", [
            node(cid=2, carrier=None, status="Discharged"),
            node(cid=123),
            node(cid=3, number=NUM + "9"),
            node(cid=4, number="QZXU1234569"),
            node(cid=5, number=""),
            node(cid=9, label="Move"),
        ])
        put(self.store, "E2", [node(epoch="E2", cid=123, carrier=8)])

    def request(self, query="", path="/api/graph/search.json", headers=None):
        url = f"http://127.0.0.1:{self.port}{path}" + (f"?{query}" if query else "")
        req = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = resp.read()
                return resp.status, json.loads(body) if body else None, dict(resp.headers.items())
        except urllib.error.HTTPError as exc:
            with exc:
                body = exc.read()
            return exc.code, json.loads(body) if body else None, {}

    def search(self, number=NUM, **params):
        return self.request(urlencode({"container_number": number, **params}))

    def assert_error(self, query, reason, status=400):
        st, data, _ = self.request(query)
        self.assertEqual(st, status, (query, data))
        self.assertEqual(data.get("reason"), reason, (query, data))
        self.assertEqual(set(data), {"error", "reason"})
        self.assertTrue(data["error"])

    def test_exact_search_returns_one_match_per_container_visit_sorted(self):
        st, data, headers = self.search()
        self.assertEqual(st, 200)
        self.assertEqual(data, {
            "reset_epoch": "E1",
            "query": NUM,
            "truncated": False,
            "matches": [
                match(cid=123),
                match(cid=2, carrier=None, status="Discharged"),
            ],
        })
        self.assertTrue(headers.get("ETag"))
        st304, _, _ = self.request(
            urlencode({"container_number": NUM}), headers={"If-None-Match": headers["ETag"]}
        )
        self.assertEqual(st304, 304)

    def test_normalises_case_and_all_whitespace_without_check_digit(self):
        st, data, _ = self.search(" \tqzxu 1234\n568\u00a0")
        self.assertEqual(st, 200)
        self.assertEqual(data["query"], NUM)
        self.assertEqual(len(data["matches"]), 2)
        # Every check digit is accepted: only the format is validated.
        for digit in range(10):
            st, data, _ = self.search(f"QZXU123456{digit}")
            self.assertEqual(st, 200)
            self.assertEqual(data["query"], f"QZXU123456{digit}")

    def test_raw_input_length_limit(self):
        st, data, _ = self.search(NUM + " " * (128 - len(NUM)))
        self.assertEqual(st, 200)
        self.assertEqual(data["query"], NUM)
        self.assert_error(
            urlencode({"container_number": NUM + " " * (129 - len(NUM))}),
            "invalid_container_number",
        )

    def test_invalid_numbers_and_internal_ids_are_rejected(self):
        self.assert_error("", "invalid_container_number")
        self.assert_error("reset_epoch=E1", "invalid_container_number")
        self.assert_error("container_number", "invalid_container_number")
        for bad in (
            "", "   ", "123", "E1:container:123", "QZXU123456", "QZXU12345678",
            "QZX12345678", "QZXUU123456", "QZXU-1234568", "QZXU123456A",
            "QZXU１２３４５６８", "QZXU*", "' OR 1=1 //",
        ):
            with self.subTest(bad=bad):
                self.assert_error(urlencode({"container_number": bad}), "invalid_container_number")

    def test_unknown_and_repeated_parameters_are_rejected(self):
        base = f"container_number={NUM}"
        for extra in (
            "container=123", "id=123", "key=E1:container:123", "max_nodes=100",
            "container=", f"container_number={NUM}", "container_number=",
            "reset_epoch=E1&reset_epoch=E1", "reset_epoch=&reset_epoch=E2",
        ):
            with self.subTest(extra=extra):
                self.assert_error(f"{base}&{extra}", "bad_request")
        self.assert_error("container=123", "bad_request")

    def test_explicit_epoch_is_isolated_and_unknown_epoch_is_empty(self):
        st, data, _ = self.search(reset_epoch="E2")
        self.assertEqual(st, 200)
        self.assertEqual(data, {
            "reset_epoch": "E2", "query": NUM, "truncated": False,
            "matches": [match(epoch="E2", cid=123, carrier=8)],
        })
        st, data, _ = self.search(reset_epoch="missing")
        self.assertEqual(st, 200)
        self.assertEqual(data, {
            "reset_epoch": "missing", "query": NUM, "truncated": False, "matches": [],
        })

    def test_bad_epoch_and_no_active_epoch(self):
        for bad in ("", "../evil", " E1", "a" * 65, "E1\n"):
            with self.subTest(epoch=bad):
                self.assert_error(
                    urlencode({"container_number": NUM, "reset_epoch": bad}), "bad_request"
                )
        type(self).active = None
        self.assert_error(urlencode({"container_number": NUM}), "bad_request")
        st, data, _ = self.search(reset_epoch="E2")
        self.assertEqual(st, 200)
        self.assertEqual(data["reset_epoch"], "E2")

    def test_not_found_is_empty_success(self):
        st, data, _ = self.search("ABCD7654321")
        self.assertEqual(st, 200)
        self.assertEqual(data, {
            "reset_epoch": "E1", "query": "ABCD7654321", "truncated": False, "matches": [],
        })

    def test_caps_at_twenty_matches(self):
        nodes = [node(cid=i) for i in range(1, 21)]
        put(self.store, "E1", list(reversed(nodes)))
        st, data, _ = self.search()
        self.assertEqual(st, 200)
        self.assertEqual(len(data["matches"]), 20)
        self.assertFalse(data["truncated"])

        nodes += [node(cid=i) for i in range(21, 26)]
        put(self.store, "E1", list(reversed(nodes)))
        st, data, _ = self.search()
        self.assertEqual(st, 200)
        expected = sorted(n["key"] for n in nodes)[:20]
        self.assertEqual([m["key"] for m in data["matches"]], expected)
        self.assertTrue(data["truncated"])

    def test_unavailable_graph_returns_503(self):
        with patch.object(
            self.store, "query_container_search", side_effect=GraphUnavailableError("down"),
            create=True,
        ):
            self.assert_error(f"container_number={NUM}", "kg_unavailable", 503)
        type(self).active = None
        with patch.object(self.store, "ping", return_value=False):
            self.assert_error(f"container_number={NUM}", "kg_unavailable", 503)

    def test_subgraph_containers_always_carry_container_number(self):
        missing = node(cid=10)
        del missing["container_number"]
        other = {"key": "E1:che:1", "label": "CHE", "reset_epoch": "E1"}
        put(self.store, "E1", [
            node(), missing, node(cid=11, number=None), node(cid=12, number=""), other,
        ])
        st, data, _ = self.request("reset_epoch=E1", path="/api/graph/subgraph.json")
        self.assertEqual(st, 200)
        self.assertEqual(
            set(data), {"reset_epoch", "nodes", "edges", "truncated", "max_nodes", "max_edges"}
        )
        by_key = {n["key"]: n for n in data["nodes"]}
        self.assertEqual(by_key["E1:container:123"], node())
        for cid in (10, 11, 12):
            self.assertEqual(by_key[f"E1:container:{cid}"]["container_number"], "")
        self.assertEqual(by_key["E1:che:1"], other)
        self.assertNotIn("container_number", self.store._nodes_by_epoch["E1"]["E1:container:10"])


class ProjectionContainerNumberTests(unittest.TestCase):
    def containers(self, events):
        snap = project_epoch_snapshot("E1", events, [])
        return {n["container_visit_id"]: n["container_number"] for n in snap.nodes_by_label("Container")}

    def test_normalises_every_source(self):
        padded = " " * 70 + "qzxu\t1234 568\n"
        got = self.containers([
            order(1, {"container_unit_number": padded}),
            visit(2, {"container_visit": {"container_number": padded}}),
            visit(3, {"entity_code": padded}),
            execution(4, padded),
            order(5, {}),
            visit(5, {"entity_code": " abcd 7654321 "}),
        ])
        self.assertEqual(got, {1: NUM, 2: NUM, 3: NUM, 4: NUM, 5: "ABCD7654321"})

    def test_order_container_number_is_not_used_as_container_number(self):
        release = order(123, {})
        release.pop("container_visit_id")
        got = self.containers([
            release,
            order(124, {"container_number": NUM}),
        ])
        self.assertEqual(got, {123: "", 124: ""})
        got = self.containers([release, visit(123, {"entity_code": NUM.lower()})])
        self.assertEqual(got, {123: NUM})

    def test_projected_normalised_number_is_searchable(self):
        store = InMemoryGraphStore()
        store.replace_epoch(project_epoch_snapshot("E1", [
            visit(123, {"container_visit": {"container_number": "qzxu 1234568", "ib_carrier": {"id": 7}}}),
        ], []))
        self.assertEqual(store.query_container_search("E1", NUM), {
            "reset_epoch": "E1", "query": NUM, "truncated": False, "matches": [match()],
        })


class Neo4jContainerSearchTests(unittest.TestCase):
    def with_store(self, handler, fn):
        fake, sessions, _ = _install_fake_neo4j(handler)
        with patch.dict(sys.modules, {"neo4j": fake}):
            store = Neo4jGraphStore("bolt://neo4j:7687", "neo4j", "pw")
            result = fn(store)
        return result, sessions

    def test_search_is_parameterised_scoped_bounded_and_timed(self):
        rows = [
            {"key": n["key"], "container_number": n["container_number"],
             "container_visit_id": n["container_visit_id"],
             "carrier_visit_id": n.get("carrier_visit_id"), "status": n["status"]}
            for n in [node(cid=i, carrier=None if i == 1 else 7) for i in range(1, 23)]
        ]
        rows.sort(key=lambda r: r["key"])

        def handler(query, params):
            return _FakeResult(rows[:params.get("limit_plus_one", len(rows))])

        result, sessions = self.with_store(handler, lambda s: s.query_container_search("E1", NUM))
        self.assertEqual(len(sessions), 1)
        sess = sessions[0]
        self.assertEqual(sess.default_access_mode, "READ")
        self.assertEqual(sess.tx_timeout, 5.0)
        self.assertEqual(len(sess.calls), 1)
        query, params = sess.calls[0]
        text = " ".join(query.split())
        self.assertIn(":Container", text)
        self.assertIn("$reset_epoch", text)
        self.assertIn("$container_number", text)
        self.assertRegex(text, r"(reset_epoch:\s*\$reset_epoch|reset_epoch\s*=\s*\$reset_epoch)")
        self.assertRegex(
            text, r"(container_number:\s*\$container_number|container_number\s*=\s*\$container_number)"
        )
        self.assertNotIn("STARTS WITH", text.upper())
        self.assertNotIn("CONTAINS", text.upper())
        self.assertNotIn(NUM, text)
        self.assertIn("ORDER BY c.key", text)
        self.assertIn("LIMIT $limit_plus_one", text)
        self.assertEqual(params, {"reset_epoch": "E1", "container_number": NUM, "limit_plus_one": 21})

        self.assertTrue(result["truncated"])
        self.assertEqual(result["reset_epoch"], "E1")
        self.assertEqual(result["query"], NUM)
        self.assertEqual([m["key"] for m in result["matches"]], [r["key"] for r in rows[:20]])
        first = next(m for m in result["matches"] if m["key"] == "E1:container:1")
        self.assertEqual(first, match(cid=1, carrier=None))
        second = next(m for m in result["matches"] if m["key"] == "E1:container:10")
        self.assertEqual(second, match(cid=10))

    def test_search_boundary_and_sort(self):
        def rows_for(n):
            return [
                {"key": f"E1:container:{i:03d}", "container_number": NUM,
                 "container_visit_id": i, "status": None}
                for i in reversed(range(1, n + 1))
            ]

        for n in (0, 20, 21):
            with self.subTest(n=n):
                result, _ = self.with_store(
                    lambda q, p, n=n: _FakeResult(rows_for(n)),
                    lambda s: s.query_container_search("E1", NUM),
                )
                self.assertEqual(len(result["matches"]), min(n, 20))
                self.assertEqual(result["truncated"], n > 20)
                keys = [m["key"] for m in result["matches"]]
                self.assertEqual(keys, sorted(keys))
                if n:
                    self.assertEqual(result["matches"][0], {**match(cid=1, carrier=None, status=""), "key": "E1:container:001"})

    def test_search_failure_is_graph_unavailable(self):
        def handler(query, params):
            raise RuntimeError("down")

        with self.assertRaises(GraphUnavailableError):
            self.with_store(handler, lambda s: s.query_container_search("E1", NUM))

    def test_ensure_schema_creates_non_unique_index(self):
        _, sessions = self.with_store(lambda q, p: _FakeResult([]), lambda s: s.ensure_schema())
        writes = [q for s in sessions for q, _ in s.calls]
        self.assertIn(INDEX, writes)
        related = [q for q in writes if "container_epoch_number_idx" in q]
        self.assertEqual(related, [INDEX])

    def test_subgraph_containers_always_carry_container_number(self):
        missing = {k: v for k, v in node(cid=10).items() if k != "container_number"}
        missing.pop("label")
        known = {k: v for k, v in node().items() if k != "label"}
        null = {**known, "key": "E1:container:11", "container_number": None}
        other = {"key": "E1:che:1", "reset_epoch": "E1"}

        def handler(query, params):
            if "RETURN properties(n) AS props" in query:
                return _FakeResult([
                    {"props": missing, "label": "Container"},
                    {"props": known, "label": "Container"},
                    {"props": null, "label": "Container"},
                    {"props": other, "label": "CHE"},
                ])
            return _FakeResult([])

        result, _ = self.with_store(handler, lambda s: s.query_subgraph("E1"))
        by_key = {n["key"]: n for n in result["nodes"]}
        self.assertEqual(by_key["E1:container:10"]["container_number"], "")
        self.assertEqual(by_key["E1:container:11"]["container_number"], "")
        self.assertEqual(by_key["E1:container:123"], node())
        self.assertEqual(by_key["E1:che:1"], {**other, "label": "CHE"})


if __name__ == "__main__":
    unittest.main()
