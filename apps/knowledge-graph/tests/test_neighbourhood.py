"""Bounded neighbourhood reads for the knowledge-graph service."""
from __future__ import annotations

import base64
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from collections import defaultdict, deque
from unittest.mock import patch
from urllib.parse import urlencode

from knowledge_graph.projection import GraphSnapshot
from knowledge_graph.server import create_server
from knowledge_graph.store import GraphUnavailableError, InMemoryGraphStore, Neo4jGraphStore
from tests.test_neo4j_store_and_sync import _FakeResult, _install_fake_neo4j

PATH = "/api/graph/neighbourhood.json"


def n(key, label="Container", epoch="E1", **props):
    return {"key": key, "label": label, "reset_epoch": epoch, **props}


def e(source, target, typ="REL"):
    return {"source": source, "target": target, "type": typ}


def put(store, epoch, nodes, edges):
    store.replace_epoch(GraphSnapshot(reset_epoch=epoch, nodes=tuple(nodes), edges=tuple(edges), digest="d"))


def hidden(node):
    return node.get("label") == "Delay" and bool(node.get("excluded"))


def reference(nodes, edges, epoch, root, depth, include_excluded, max_nodes, last):
    """Independent breadth-first reference used to check ordering and paging."""
    by_key = {x["key"]: x for x in nodes if x.get("reset_epoch") == epoch}
    adj = defaultdict(set)
    for edge in edges:
        if edge["source"] in by_key and edge["target"] in by_key:
            adj[edge["source"]].add(edge["target"])
            adj[edge["target"]].add(edge["source"])
    dist = {root: 0}
    queue = deque([root])
    while queue:
        cur = queue.popleft()
        if dist[cur] >= depth:
            continue
        for nb in adj[cur]:
            if nb in dist:
                continue
            if not include_excluded and hidden(by_key[nb]):
                continue
            dist[nb] = dist[cur] + 1
            queue.append(nb)
    order = sorted(dist, key=lambda k: (dist[k], k))
    rank = {k: i for i, k in enumerate(order)}
    start = 0
    if last is not None:
        start = next((i for i, k in enumerate(order) if (dist[k], k) > tuple(last)), len(order))
    page = order[start:start + max_nodes]
    more = len(order) > start + max_nodes
    page_set = set(page)
    chosen = []
    seen = set()
    for edge in edges:
        s, t, typ = edge["source"], edge["target"], edge["type"]
        if s not in rank or t not in rank or (s, typ, t) in seen:
            continue
        seen.add((s, typ, t))
        later = s if rank[s] >= rank[t] else t
        if later in page_set:
            chosen.append({"source": s, "target": t, "type": typ})
    chosen.sort(key=lambda x: (x["source"], x["type"], x["target"]))
    cut = len(chosen) > 300
    return page, chosen[:300], more, cut, order, dist


def decode_cursor(cursor):
    pad = "=" * (-len(cursor) % 4)
    return json.loads(base64.urlsafe_b64decode(cursor + pad))


def encode_cursor(obj):
    raw = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


ROOT = "E1:container:1"


def base_graph():
    nodes = [
        n(ROOT, container_number="QZXU1234568", container_visit_id=1),
        n("E1:visit:1", "Visit"),
        n("E1:vessel:1", "Vessel"),
        n("E1:move:1", "Move"),
        n("E1:move:2", "Move"),
        n("E1:che:1", "CHE"),
        n("E1:delay:1", "Delay", excluded=False),
        n("E1:delay:2", "Delay", excluded=True),
        n("E1:che:9", "CHE"),  # only reachable through the excluded delay
        n("E1:container:77", container_visit_id=77),  # isolated
    ]
    edges = [
        e(ROOT, "E1:visit:1", "ARRIVES_ON"),
        e("E1:visit:1", "E1:vessel:1", "OF_VESSEL"),
        e("E1:move:1", ROOT, "FOR_CONTAINER"),
        e("E1:move:1", "E1:move:2", "NEXT_MOVE"),
        e("E1:move:2", "E1:che:1", "PERFORMED_BY"),
        e(ROOT, "E1:delay:1", "HAS_DELAY"),
        e(ROOT, "E1:delay:2", "HAS_DELAY"),
        e("E1:delay:2", "E1:che:9", "OWNED_BY"),
    ]
    return nodes, edges


class NeighbourhoodApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = InMemoryGraphStore()
        cls.active = "E1"
        cls.server = create_server(
            ("127.0.0.1", 0), store=cls.store, default_epoch_fn=lambda: NeighbourhoodApiTests.active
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
        nodes, edges = base_graph()
        put(self.store, "E1", nodes, edges)
        put(self.store, "E2", [
            n("E2:container:1", epoch="E2", container_number="QZXU1234568"),
            n("E2:che:5", "CHE", epoch="E2"),
        ], [e("E2:container:1", "E2:che:5", "AT_CHE")])
        put(self.store, "R:1", [
            n("R:1:container:1", epoch="R:1"),
            n("R:1:visit:1", "Visit", epoch="R:1"),
        ], [e("R:1:container:1", "R:1:visit:1", "ARRIVES_ON")])

    def request(self, params=None, query=None, path=PATH, method="GET"):
        q = query if query is not None else urlencode(params or {})
        url = f"http://127.0.0.1:{self.port}{path}" + (f"?{q}" if q else "")
        req = urllib.request.Request(url, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = resp.read()
                return resp.status, json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            with exc:
                body = exc.read()
                return exc.code, json.loads(body) if body else None

    def ok(self, **params):
        status, body = self.request(params)
        self.assertEqual(status, 200, body)
        return body

    def err(self, status, reason, params=None, query=None):
        code, body = self.request(params, query=query)
        self.assertEqual(code, status, body)
        self.assertEqual(body["reason"], reason)
        self.assertIn("error", body)
        self.assertEqual(set(body), {"error", "reason"})

    def keys(self, body):
        return [x["key"] for x in body["nodes"]]

    def test_depth_one_both_directions_and_shape(self):
        body = self.ok(node=ROOT)
        self.assertEqual(set(body), {
            "reset_epoch", "root", "depth", "nodes", "edges", "truncated",
            "edges_truncated", "next_cursor", "limits",
        })
        self.assertEqual(body["reset_epoch"], "E1")
        self.assertEqual(body["root"], ROOT)
        self.assertEqual(body["depth"], 1)
        self.assertEqual(self.keys(body), [
            ROOT, "E1:delay:1", "E1:move:1", "E1:visit:1",
        ])
        root = body["nodes"][0]
        self.assertEqual(root["label"], "Container")
        self.assertEqual(root["container_number"], "QZXU1234568")
        self.assertEqual(body["edges"], [
            {"source": ROOT, "target": "E1:visit:1", "type": "ARRIVES_ON"},
            {"source": ROOT, "target": "E1:delay:1", "type": "HAS_DELAY"},
            {"source": "E1:move:1", "target": ROOT, "type": "FOR_CONTAINER"},
        ])
        self.assertFalse(body["truncated"])
        self.assertFalse(body["edges_truncated"])
        self.assertIsNone(body["next_cursor"])
        self.assertEqual(body["limits"], {
            "max_nodes": 50, "max_depth": 2, "max_edges": 300, "hard_max_nodes": 150,
        })

    def test_depth_two_and_clamp_above_two(self):
        body = self.ok(node=ROOT, depth="2")
        self.assertEqual(body["depth"], 2)
        self.assertEqual(self.keys(body), [
            ROOT, "E1:delay:1", "E1:move:1", "E1:visit:1",
            "E1:move:2", "E1:vessel:1",
        ])
        clamped = self.ok(node=ROOT, depth="7")
        self.assertEqual(clamped["depth"], 2)
        self.assertEqual(clamped["nodes"], body["nodes"])
        self.assertNotIn("E1:che:1", self.keys(body))

    def test_container_without_number_gets_empty_string(self):
        put(self.store, "E1", [n("E1:container:5")], [])
        body = self.ok(node="E1:container:5")
        self.assertEqual(body["nodes"][0]["container_number"], "")

    def test_excluded_delays_hidden_unless_requested(self):
        body = self.ok(node=ROOT, depth="2")
        self.assertNotIn("E1:delay:2", self.keys(body))
        self.assertNotIn("E1:che:9", self.keys(body))
        shown = self.ok(node=ROOT, depth="2", include_excluded="true")
        self.assertIn("E1:delay:2", self.keys(shown))
        self.assertIn("E1:che:9", self.keys(shown))
        self.err(404, "node_not_found", {"node": "E1:delay:2"})
        root = self.ok(node="E1:delay:2", include_excluded="true")
        self.assertEqual(root["nodes"][0]["key"], "E1:delay:2")

    def test_epoch_isolation_and_colon_epochs(self):
        body = self.ok(node="E2:container:1", reset_epoch="E2")
        self.assertEqual(self.keys(body), ["E2:container:1", "E2:che:5"])
        self.err(400, "invalid_node", {"node": "E2:container:1"})
        self.err(400, "invalid_node", {"node": ROOT, "reset_epoch": "E2"})
        colon = self.ok(node="R:1:container:1", reset_epoch="R:1")
        self.assertEqual(self.keys(colon), ["R:1:container:1", "R:1:visit:1"])
        self.err(400, "invalid_node", {"node": "R:1:container:1"})

    def test_invalid_node(self):
        for params in (
            {},
            {"node": ""},
            {"node": "1"},
            {"node": "123"},
            {"node": "container:1"},
            {"node": "E1:"},
            {"node": "E1:container"},
            {"node": "E1:container:"},
            {"node": "E1" + ROOT},
            {"node": "E1:" + "x" * 3 + ":" + "y" * 520},
        ):
            with self.subTest(params=params):
                self.err(400, "invalid_node", params)

    def test_node_not_found(self):
        self.err(404, "node_not_found", {"node": "E1:container:999"})
        self.err(404, "node_not_found", {"node": "E1:unknown:1"})

    def test_invalid_depth_and_max_nodes(self):
        for bad in ("0", "-1", "1.5", "abc", "", "+1", " 1", "1e1"):
            with self.subTest(depth=bad):
                self.err(400, "invalid_depth", {"node": ROOT, "depth": bad})
            with self.subTest(max_nodes=bad):
                self.err(400, "invalid_max_nodes", {"node": ROOT, "max_nodes": bad})

    def test_max_nodes_default_and_clamp(self):
        nodes = [n(ROOT)] + [n(f"E1:move:{i:03d}", "Move") for i in range(200)]
        put(self.store, "E1", nodes, [e(ROOT, f"E1:move:{i:03d}", "FOR_CONTAINER") for i in range(200)])
        body = self.ok(node=ROOT)
        self.assertEqual(len(body["nodes"]), 50)
        self.assertEqual(body["limits"]["max_nodes"], 50)
        big = self.ok(node=ROOT, max_nodes="1000")
        self.assertEqual(len(big["nodes"]), 150)
        self.assertEqual(big["limits"]["max_nodes"], 150)
        self.assertTrue(big["truncated"])

    def test_bad_request_parameters(self):
        for query in (
            f"node={ROOT}&foo=1",
            f"node={ROOT}&node={ROOT}",
            f"node={ROOT}&depth=1&depth=2",
            f"node={ROOT}&reset_epoch=E1&reset_epoch=E1",
            f"node={ROOT}&reset_epoch=",
            f"node={ROOT}&reset_epoch=../x",
            f"node={ROOT}&include_excluded=maybe",
            f"node={ROOT}&include_excluded=",
            f"node={ROOT}&cursor=a&cursor=b",
        ):
            with self.subTest(query=query):
                self.err(400, "bad_request", query=query)
        type(self).active = None
        self.err(400, "bad_request", {"node": ROOT})

    def test_paging_has_no_duplicates_or_dangling_edges(self):
        nodes = [n(ROOT)]
        edges = []
        for i in range(6):
            a = f"E1:move:{i}"
            nodes.append(n(a, "Move"))
            edges.append(e(a, ROOT, "FOR_CONTAINER"))
            for j in range(2):
                b = f"E1:che:{i}{j}"
                nodes.append(n(b, "CHE"))
                edges.append(e(a, b, "PERFORMED_BY"))
                edges.append(e(b, a, "NEXT_MOVE"))
        edges.append(e("E1:che:00", "E1:che:51", "REL"))
        put(self.store, "E1", nodes, edges)
        seen_nodes = []
        seen_edges = []
        cursor = None
        pages = 0
        while True:
            params = {"node": ROOT, "depth": "2", "max_nodes": "4"}
            if cursor:
                params["cursor"] = cursor
            body = self.ok(**params)
            pages += 1
            page_keys = self.keys(body)
            if pages == 1:
                self.assertEqual(page_keys[0], ROOT)
            else:
                self.assertNotIn(ROOT, page_keys)
            delivered = set(seen_nodes) | set(page_keys)
            for edge in body["edges"]:
                self.assertIn(edge["source"], delivered)
                self.assertIn(edge["target"], delivered)
            seen_nodes += page_keys
            seen_edges += [tuple(sorted(x.items())) for x in body["edges"]]
            self.assertEqual(body["edges"], sorted(body["edges"], key=lambda x: (x["source"], x["type"], x["target"])))
            cursor = body["next_cursor"]
            if cursor is None:
                self.assertEqual(body["truncated"], body["edges_truncated"])
                break
            self.assertTrue(body["truncated"])
            self.assertLess(pages, 20)
        self.assertGreater(pages, 2)
        self.assertEqual(len(seen_nodes), len(set(seen_nodes)))
        self.assertEqual(len(seen_edges), len(set(seen_edges)))
        page, chosen, more, cut, order, dist = reference(nodes, edges, "E1", ROOT, 2, False, 10_000, None)
        self.assertEqual(seen_nodes, order)
        all_edges = []
        for edge in edges:
            item = tuple(sorted({"source": edge["source"], "target": edge["target"], "type": edge["type"]}.items()))
            if item not in all_edges:
                all_edges.append(item)
        self.assertEqual(sorted(seen_edges), sorted(all_edges))

    def test_cursor_contents_and_binding(self):
        first = self.ok(node=ROOT, depth="2", max_nodes="3")
        cursor = first["next_cursor"]
        self.assertIsNotNone(cursor)
        self.assertNotIn("=", cursor)
        payload = decode_cursor(cursor)
        self.assertEqual(set(payload), {"v", "reset_epoch", "root", "depth", "include_excluded", "max_nodes", "last"})
        self.assertEqual(payload["reset_epoch"], "E1")
        self.assertEqual(payload["root"], ROOT)
        self.assertEqual(payload["depth"], 2)
        self.assertEqual(payload["include_excluded"], False)
        self.assertEqual(payload["max_nodes"], 3)
        last_key = first["nodes"][-1]["key"]
        self.assertEqual(payload["last"][1], last_key)
        second = self.ok(node=ROOT, depth="2", max_nodes="3", cursor=cursor)
        self.assertNotEqual(second["nodes"][0]["key"], last_key)
        # Clamped values are bound: depth 9 and max_nodes 900 equal depth 2 and 150.
        big = self.ok(node=ROOT, depth="9", max_nodes="900")
        clamped_cursor = encode_cursor({
            "v": payload["v"], "reset_epoch": "E1", "root": ROOT, "depth": 2,
            "include_excluded": False, "max_nodes": 150, "last": [0, ROOT],
        })
        status, body = self.request({"node": ROOT, "depth": "9", "max_nodes": "900", "cursor": clamped_cursor})
        self.assertEqual(status, 200, body)
        del big

    def test_cursor_epoch_continues_when_epoch_omitted(self):
        type(self).active = "E2"
        first = self.ok(node=ROOT, depth="2", max_nodes="2", reset_epoch="E1")
        cursor = first["next_cursor"]
        self.assertIsNotNone(cursor)
        cont = self.ok(node=ROOT, depth="2", max_nodes="2", cursor=cursor)
        self.assertEqual(cont["reset_epoch"], "E1")
        explicit = self.ok(node=ROOT, depth="2", max_nodes="2", cursor=cursor, reset_epoch="E1")
        self.assertEqual(cont, explicit)
        # The node belongs to E2, but the cursor was issued for E1.
        self.err(400, "invalid_cursor", {"node": "E2:container:1", "depth": "2", "max_nodes": "2", "cursor": cursor, "reset_epoch": "E2"})

    def test_keyset_paging_survives_inserts(self):
        first = self.ok(node=ROOT, depth="1", max_nodes="2")
        cursor = first["next_cursor"]
        nodes, edges = base_graph()
        nodes.append(n("E1:che:0", "CHE"))
        edges.append(e("E1:che:0", ROOT, "AT_CHE"))
        put(self.store, "E1", nodes, edges)
        second = self.ok(node=ROOT, depth="1", max_nodes="2", cursor=cursor)
        last = decode_cursor(cursor)["last"]
        for key in self.keys(second):
            self.assertGreater((1, key), tuple(last))
        self.assertNotIn("E1:che:0", self.keys(second))

    def test_invalid_cursor(self):
        first = self.ok(node=ROOT, depth="2", max_nodes="3")
        good = decode_cursor(first["next_cursor"])
        cases = [
            "!!!",
            "abc",
            first["next_cursor"] + "=",
            "a" * 2049,
            encode_cursor({**good, "root": "E1:container:2"}),
            encode_cursor({**good, "depth": 1}),
            encode_cursor({**good, "max_nodes": 4}),
            encode_cursor({**good, "include_excluded": True}),
            encode_cursor({**good, "last": [1, "E2:container:1"], "reset_epoch": "E2"}),
            encode_cursor({**good, "v": 99}),
            encode_cursor({**good, "last": ["x", ROOT]}),
            encode_cursor({**good, "extra": 1}),
            encode_cursor([1, 2]),
        ]
        for cursor in cases:
            with self.subTest(cursor=cursor[:40]):
                self.err(400, "invalid_cursor", {
                    "node": ROOT, "depth": "2", "max_nodes": "3", "cursor": cursor,
                })

    def test_hub_edge_cap(self):
        nodes = [n(ROOT)]
        edges = []
        leaves = [f"E1:move:{i:03d}" for i in range(40)]
        for leaf in leaves:
            nodes.append(n(leaf, "Move"))
            edges.append(e(leaf, ROOT, "FOR_CONTAINER"))
        for i, a in enumerate(leaves):
            for b in leaves[i + 1:]:
                edges.append(e(a, b, "NEXT_MOVE"))
        put(self.store, "E1", nodes, edges)
        body = self.ok(node=ROOT, depth="2", max_nodes="150")
        self.assertEqual(len(body["nodes"]), 41)
        self.assertEqual(len(body["edges"]), 300)
        self.assertTrue(body["edges_truncated"])
        self.assertTrue(body["truncated"])
        self.assertIsNone(body["next_cursor"])
        self.assertEqual(body["limits"]["max_edges"], 300)

    def test_edges_truncated_does_not_create_cursor_but_nodes_do(self):
        nodes = [n(ROOT)] + [n(f"E1:move:{i:03d}", "Move") for i in range(160)]
        edges = [e(f"E1:move:{i:03d}", ROOT, "FOR_CONTAINER") for i in range(160)]
        put(self.store, "E1", nodes, edges)
        body = self.ok(node=ROOT, max_nodes="150")
        self.assertEqual(len(body["nodes"]), 150)
        self.assertTrue(body["truncated"])
        self.assertIsNotNone(body["next_cursor"])
        rest = self.ok(node=ROOT, max_nodes="150", cursor=body["next_cursor"])
        self.assertEqual(len(rest["nodes"]), 11)
        self.assertIsNone(rest["next_cursor"])
        self.assertFalse(rest["truncated"])

    def test_unavailable_graph_returns_503(self):
        with patch.object(self.store, "query_neighbourhood", side_effect=GraphUnavailableError("down")):
            self.err(503, "kg_unavailable", {"node": ROOT})

    def test_exact_page_boundaries(self):
        # Depth 1 has exactly four visible nodes.
        body = self.ok(node=ROOT, max_nodes="4")
        self.assertEqual(len(body["nodes"]), 4)
        self.assertIsNone(body["next_cursor"])
        self.assertFalse(body["truncated"])

        nodes = [n(ROOT)]
        edges = []
        leaves = [f"E1:move:{i:03d}" for i in range(24)]
        for leaf in leaves:
            nodes.append(n(leaf, "Move"))
            edges.append(e(leaf, ROOT, "FOR_CONTAINER"))
        for i, a in enumerate(leaves):
            for b in leaves[i + 1:]:
                edges.append(e(a, b, "NEXT_MOVE"))
        put(self.store, "E1", nodes, edges)
        body = self.ok(node=ROOT, depth="2", max_nodes="150")
        self.assertEqual(len(body["edges"]), 300)
        self.assertFalse(body["edges_truncated"])
        self.assertFalse(body["truncated"])

    def test_duplicate_relationships_are_returned_once(self):
        nodes, edges = base_graph()
        edges.append(e(ROOT, "E1:visit:1", "ARRIVES_ON"))
        put(self.store, "E1", nodes, edges)
        body = self.ok(node=ROOT)
        arrives = [x for x in body["edges"] if x["type"] == "ARRIVES_ON"]
        self.assertEqual(len(arrives), 1)

    def test_memory_node_epoch_property_is_checked(self):
        nodes, edges = base_graph()
        stray = n("E1:che:3", "CHE", epoch="E2")
        nodes.append(stray)
        edges.append(e(ROOT, "E1:che:3", "AT_CHE"))
        put(self.store, "E1", nodes, edges)
        body = self.ok(node=ROOT)
        self.assertNotIn("E1:che:3", self.keys(body))

    def test_cursor_epoch_mismatch_with_same_root_text(self):
        # Epoch "E" and epoch "E:1" can share a root key text.
        put(self.store, "E", [n("E:1:container:1", epoch="E"), n("E:visit:9", "Visit", epoch="E")],
            [e("E:1:container:1", "E:visit:9", "ARRIVES_ON")])
        cursor = encode_cursor({
            "v": 1, "reset_epoch": "E", "root": "E:1:container:1", "depth": 1,
            "include_excluded": False, "max_nodes": 50, "last": [0, "E:1:container:1"],
        })
        self.err(400, "invalid_cursor", {"node": "E:1:container:1", "reset_epoch": "E:1", "cursor": cursor})

    def test_oversized_but_valid_cursor_is_rejected(self):
        obj = {
            "v": 1, "reset_epoch": "E1", "root": ROOT, "depth": 1,
            "include_excluded": False, "max_nodes": 50, "last": [0, ROOT],
        }
        raw = json.dumps(obj, separators=(",", ":"), sort_keys=True)
        padded = raw[:-1] + " " * 2100 + "}"
        cursor = base64.urlsafe_b64encode(padded.encode()).decode().rstrip("=")
        self.assertGreater(len(cursor), 2048)
        self.err(400, "invalid_cursor", {"node": ROOT, "cursor": cursor})

    def test_subgraph_shape_unchanged(self):
        status, body = self.request({"reset_epoch": "E1"}, path="/api/graph/subgraph.json")
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"reset_epoch", "nodes", "edges", "truncated", "max_nodes", "max_edges"})


class NeighbourhoodStoreParityTests(unittest.TestCase):
    def graph(self):
        nodes, edges = base_graph()
        nodes.append(n("E1:move:1", "Move"))
        return nodes, edges

    def neo4j_handler(self, nodes, edges):
        by_key = {x["key"]: x for x in nodes}

        def props(key):
            return {k: v for k, v in by_key[key].items() if k != "label"}

        def handler(query, params):
            text = query if isinstance(query, str) else query.text
            if "neighbourhood_root" in text:
                key = params["root"]
                if key in by_key and by_key[key]["reset_epoch"] == params["reset_epoch"]:
                    return _FakeResult([{"props": props(key), "label": by_key[key]["label"]}])
                return _FakeResult([])
            if "neighbourhood_adjacent" in text:
                epoch = params["reset_epoch"]
                frontier = set(params["frontier"])
                out = {}
                undirected = "]-(" in text
                for edge in edges:
                    pairs = [(edge["source"], edge["target"])]
                    if undirected:
                        pairs.append((edge["target"], edge["source"]))
                    for a, b in pairs:
                        if a in frontier and b in by_key and by_key[a]["reset_epoch"] == epoch and by_key[b]["reset_epoch"] == epoch:
                            out[b] = {"key": b, "props": props(b), "label": by_key[b]["label"]}
                return _FakeResult(list(out.values()))
            if "neighbourhood_edges" in text:
                keys = set(params["node_keys"])
                rows = [
                    {"source": x["source"], "rel_type": x["type"], "target": x["target"]}
                    for x in edges if x["source"] in keys and x["target"] in keys
                ]
                return _FakeResult(rows)
            return _FakeResult([])

        return handler

    def with_store(self, handler, fn):
        fake, sessions, _ = _install_fake_neo4j(handler)
        with patch.dict(sys.modules, {"neo4j": fake}):
            store = Neo4jGraphStore("bolt://neo4j:7687", "neo4j", "pw")
            result = fn(store)
        return result, sessions

    def test_neo4j_matches_in_memory_across_pages(self):
        nodes, edges = base_graph()
        memory = InMemoryGraphStore()
        put(memory, "E1", nodes, edges)
        for include in (False, True):
            for depth in (1, 2):
                cursor = None
                last = None
                for _ in range(10):
                    kwargs = dict(depth=depth, max_nodes=3, include_excluded=include, after=last)
                    mem = memory.query_neighbourhood("E1", ROOT, **kwargs)
                    neo, sessions = self.with_store(
                        self.neo4j_handler(nodes, edges),
                        lambda s: s.query_neighbourhood("E1", ROOT, **kwargs),
                    )
                    self.assertEqual(mem, neo)
                    for sess in sessions:
                        self.assertEqual(sess.tx_timeout, 5.0)
                        for query, params in sess.calls:
                            self.assertEqual(params.get("reset_epoch"), "E1")
                            text = query if isinstance(query, str) else query.text
                            self.assertNotIn(ROOT, text)
                    cursor = mem["next_cursor"]
                    if not cursor:
                        break
                    last = tuple(decode_cursor(cursor)["last"])

    def test_neo4j_queries_are_epoch_scoped(self):
        nodes, edges = base_graph()
        _, sessions = self.with_store(
            self.neo4j_handler(nodes, edges),
            lambda s: s.query_neighbourhood("E1", ROOT, depth=2, max_nodes=50, include_excluded=False, after=None),
        )
        texts = [q if isinstance(q, str) else q.text for s in sessions for q, _ in s.calls]
        self.assertTrue(any("neighbourhood_root" in t for t in texts))
        self.assertTrue(any("neighbourhood_adjacent" in t for t in texts))
        for text in texts:
            self.assertIn("$reset_epoch", text)
            if "neighbourhood_adjacent" in text or "neighbourhood_edges" in text:
                self.assertIn("r.reset_epoch = $reset_epoch", text)

    def test_neo4j_missing_root_and_failure(self):
        from knowledge_graph.store import NodeNotFoundError

        with self.assertRaises(NodeNotFoundError):
            self.with_store(lambda q, p: _FakeResult([]), lambda s: s.query_neighbourhood(
                "E1", ROOT, depth=1, max_nodes=50, include_excluded=False, after=None))

        def boom(query, params):
            raise RuntimeError("down")

        with self.assertRaises(GraphUnavailableError):
            self.with_store(boom, lambda s: s.query_neighbourhood(
                "E1", ROOT, depth=1, max_nodes=50, include_excluded=False, after=None))


if __name__ == "__main__":
    unittest.main()
