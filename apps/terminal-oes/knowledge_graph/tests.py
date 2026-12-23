"""Tests for the read-only OES /analytics/api/graph/* proxy endpoints."""
from __future__ import annotations

import json
import urllib.error
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self._buf = BytesIO(body)
        self.status = status
        self.headers = headers or {"Content-Type": "application/json", "ETag": '"abc123"'}

    def read(self):
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class KnowledgeGraphProxyTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="ops", password="pw")

    def test_requires_login(self):
        for path in (
            "/analytics/api/graph/summary.json",
            "/analytics/api/graph/subgraph.json",
            "/analytics/api/graph/containers/101/delays.json",
            "/analytics/api/graph/containers/101/custody.json",
        ):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 302, path)
            self.assertIn("/login/", resp["Location"])

    def test_rejects_mutating_methods(self):
        self.client.force_login(self.user)
        for method in ("post", "put", "delete", "patch"):
            resp = getattr(self.client, method)("/analytics/api/graph/summary.json")
            self.assertEqual(resp.status_code, 405, method)

    def test_rejects_invalid_query_params(self):
        self.client.force_login(self.user)
        for path in (
            "/analytics/api/graph/summary.json?reset_epoch=bad'OR+1=1",
            "/analytics/api/graph/subgraph.json?max_nodes=9999",
            "/analytics/api/graph/subgraph.json?carrier_visit=0",
            "/analytics/api/graph/containers/101/delays.json?include_excluded=invalid",
        ):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 400, path)

    @patch("knowledge_graph.views.urllib.request.urlopen")
    def test_proxies_summary_and_etag(self, mock_open):
        mock_open.return_value = _FakeResponse(
            json.dumps({"reset_epoch": "ep1", "real_delay_count": 2}).encode("utf-8"),
            status=200,
            headers={"Content-Type": "application/json", "ETag": '"kg-1"'},
        )
        self.client.force_login(self.user)
        resp = self.client.get("/analytics/api/graph/summary.json?reset_epoch=ep1")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["ETag"], '"kg-1"')
        self.assertEqual(resp.json()["real_delay_count"], 2)

    @patch("knowledge_graph.views.urllib.request.urlopen")
    def test_forwards_304_not_modified(self, mock_open):
        mock_open.side_effect = urllib.error.HTTPError(
            url="http://knowledge-graph:8000/api/graph/summary.json",
            code=304,
            msg="Not Modified",
            hdrs={"ETag": '"kg-1"'},
            fp=BytesIO(b""),
        )
        self.client.force_login(self.user)
        resp = self.client.get(
            "/analytics/api/graph/summary.json?reset_epoch=ep1",
            HTTP_IF_NONE_MATCH='"kg-1"',
        )
        self.assertEqual(resp.status_code, 304)
        self.assertEqual(resp["ETag"], '"kg-1"')
        sent_req = mock_open.call_args.args[0]
        self.assertEqual(sent_req.get_header("If-none-match"), '"kg-1"')

    @patch("knowledge_graph.views.urllib.request.urlopen")
    def test_returns_503_when_kg_service_unreachable(self, mock_open):
        mock_open.side_effect = urllib.error.URLError("connection refused")
        self.client.force_login(self.user)
        resp = self.client.get("/analytics/api/graph/containers/101/delays.json?reset_epoch=ep1")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["reason"], "kg_unavailable")

    @patch("knowledge_graph.views.urllib.request.urlopen")
    def test_returns_404_when_container_missing(self, mock_open):
        mock_open.side_effect = urllib.error.HTTPError(
            url="http://knowledge-graph:8000/api/graph/containers/999/custody.json",
            code=404,
            msg="Not Found",
            hdrs={},
            fp=BytesIO(b'{"error":"Container not found.","reason":"container_not_found"}'),
        )
        self.client.force_login(self.user)
        resp = self.client.get("/analytics/api/graph/containers/999/custody.json?reset_epoch=ep1")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.json()["reason"], "container_not_found")

    def test_rejects_zero_container_id_and_unicode_digits(self):
        self.client.force_login(self.user)
        for path in (
            "/analytics/api/graph/containers/0/delays.json",
            "/analytics/api/graph/containers/0/custody.json",
            "/analytics/api/graph/subgraph.json?max_nodes=%C2%B2",
            "/analytics/api/graph/subgraph.json?max_edges=%D9%A2",
            "/analytics/api/graph/subgraph.json?carrier_visit=%C2%B2",
        ):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 400, path)

    def test_returns_503_when_kg_service_url_empty_or_invalid(self):
        self.client.force_login(self.user)
        for bad_url in ("", "   ", "ftp://knowledge-graph:8000", "/relative/path"):
            with self.settings(KG_SERVICE_URL=bad_url):
                resp = self.client.get("/analytics/api/graph/summary.json?reset_epoch=ep1")
                self.assertEqual(resp.status_code, 503, bad_url)
                self.assertEqual(resp.json()["reason"], "kg_unavailable")

    @patch("knowledge_graph.views.urllib.request.urlopen")
    def test_handles_non_dict_upstream_json_error_body(self, mock_open):
        self.client.force_login(self.user)
        for raw_body in (b'["bad"]', b'"oops"', b"123", b"null"):
            mock_open.side_effect = urllib.error.HTTPError(
                url="http://knowledge-graph:8000/api/graph/summary.json",
                code=400,
                msg="Bad Request",
                hdrs={},
                fp=BytesIO(raw_body),
            )
            resp = self.client.get("/analytics/api/graph/summary.json?reset_epoch=ep1")
            self.assertEqual(resp.status_code, 400, raw_body)
            self.assertIsInstance(resp.json(), dict)
            self.assertEqual(resp.json()["reason"], "upstream_error")
