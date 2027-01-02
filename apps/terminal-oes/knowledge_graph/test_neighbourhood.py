"""OES proxy tests for the knowledge-graph neighbourhood endpoint."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

URL = "/analytics/api/graph/neighbourhood.json"
ROOT = "E1:container:1"


class _Response:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()
        self.status = 200
        self.headers = {"ETag": '"nb-1"'}

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def upstream_error(code, reason):
    return urllib.error.HTTPError(
        url="http://knowledge-graph:8000/api/graph/neighbourhood.json",
        code=code,
        msg="error",
        hdrs={},
        fp=BytesIO(json.dumps({"error": "Upstream message.", "reason": reason}).encode()),
    )


class KnowledgeGraphNeighbourhoodProxyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="kg_nb", password="pw")
        self.client.force_login(self.user)
        patcher = patch("knowledge_graph.views.urllib.request.urlopen")
        self.open = patcher.start()
        self.addCleanup(patcher.stop)
        self.payload = {
            "reset_epoch": "E1",
            "root": ROOT,
            "depth": 1,
            "nodes": [],
            "edges": [],
            "truncated": False,
            "edges_truncated": False,
            "next_cursor": None,
            "limits": {"max_nodes": 50, "max_depth": 2, "max_edges": 300, "hard_max_nodes": 150},
        }
        self.open.return_value = _Response(self.payload)

    def sent(self):
        url = urllib.parse.urlparse(self.open.call_args.args[0].full_url)
        return url.path, urllib.parse.parse_qs(url.query, keep_blank_values=True)

    def test_requires_login_and_safe_method(self):
        self.client.logout()
        resp = self.client.get(URL, {"node": ROOT})
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login/", resp["Location"])
        self.client.force_login(self.user)
        for method in ("post", "put", "delete", "patch"):
            self.assertEqual(getattr(self.client, method)(URL).status_code, 405)
        self.open.assert_not_called()

    def test_forwards_only_given_parameters_explicitly(self):
        resp = self.client.get(URL, {"node": ROOT})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), self.payload)
        path, qs = self.sent()
        self.assertEqual(path, "/api/graph/neighbourhood.json")
        self.assertEqual(qs, {"node": [ROOT]})

        params = {
            "node": ROOT,
            "depth": "2",
            "max_nodes": "20",
            "cursor": "abc_-",
            "reset_epoch": "E1",
            "include_excluded": "true",
        }
        resp = self.client.get(URL, params)
        self.assertEqual(resp.status_code, 200)
        path, qs = self.sent()
        self.assertEqual(path, "/api/graph/neighbourhood.json")
        self.assertEqual(qs, {k: [v] for k, v in params.items()})

    def test_forwards_invalid_values_for_upstream_validation(self):
        resp = self.client.get(URL, {"node": "123", "depth": "0"})
        self.assertEqual(resp.status_code, 200)
        _, qs = self.sent()
        self.assertEqual(qs, {"node": ["123"], "depth": ["0"]})

    def test_rejects_unknown_and_repeated_parameters(self):
        for query in (
            f"node={ROOT}&max_edges=5",
            f"node={ROOT}&container=1",
            f"node={ROOT}&node={ROOT}",
            f"node={ROOT}&depth=1&depth=1",
            f"node={ROOT}&cursor=a&cursor=b",
            f"node={ROOT}&reset_epoch=E1&reset_epoch=E1",
            f"node={ROOT}&include_excluded=true&include_excluded=false",
            f"node={ROOT}&max_nodes=5&max_nodes=6",
        ):
            with self.subTest(query=query):
                resp = self.client.get(f"{URL}?{query}")
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.json()["reason"], "bad_request")
        self.open.assert_not_called()

    def test_forwards_upstream_errors(self):
        for code, reason in (
            (400, "invalid_node"),
            (400, "invalid_depth"),
            (400, "invalid_max_nodes"),
            (400, "invalid_cursor"),
            (400, "bad_request"),
            (404, "node_not_found"),
            (503, "kg_unavailable"),
        ):
            with self.subTest(code=code, reason=reason):
                self.open.side_effect = upstream_error(code, reason)
                resp = self.client.get(URL, {"node": ROOT})
                self.assertEqual(resp.status_code, code)
                self.assertEqual(resp.json(), {"error": "Upstream message.", "reason": reason})

    def test_connection_failure_returns_503(self):
        for exc in (urllib.error.URLError("down"), TimeoutError("timeout")):
            with self.subTest(exc=type(exc).__name__):
                self.open.side_effect = exc
                resp = self.client.get(URL, {"node": ROOT})
                self.assertEqual(resp.status_code, 503)
                self.assertEqual(resp.json()["reason"], "kg_unavailable")
