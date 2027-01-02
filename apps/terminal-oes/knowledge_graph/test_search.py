"""OES proxy tests for knowledge-graph container-number search."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

URL = "/analytics/api/graph/search.json"
NUM = "QZXU1234568"


class _Response:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()
        self.status = 200
        self.headers = {"ETag": '"search-1"'}

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def upstream_error(code, reason):
    return urllib.error.HTTPError(
        url="http://knowledge-graph:8000/api/graph/search.json",
        code=code,
        msg="error",
        hdrs={},
        fp=BytesIO(json.dumps({"error": "Upstream message.", "reason": reason}).encode()),
    )


class KnowledgeGraphSearchProxyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="kg_search", password="pw")
        self.client.force_login(self.user)
        patcher = patch("knowledge_graph.views.urllib.request.urlopen")
        self.open = patcher.start()
        self.addCleanup(patcher.stop)
        self.payload = {
            "reset_epoch": "E1",
            "query": NUM,
            "truncated": False,
            "matches": [{
                "key": "E1:container:123",
                "container_number": NUM,
                "container_visit_ids": [123],
                "carrier_visit_ids": [7],
                "status": "InYard",
            }],
        }
        self.open.return_value = _Response(self.payload)

    def sent(self):
        url = urllib.parse.urlparse(self.open.call_args.args[0].full_url)
        return url.path, urllib.parse.parse_qs(url.query, keep_blank_values=True)

    def test_requires_login_and_safe_method(self):
        self.client.logout()
        resp = self.client.get(URL, {"container_number": NUM})
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login/", resp["Location"])
        self.client.force_login(self.user)
        for method in ("post", "put", "delete", "patch"):
            self.assertEqual(getattr(self.client, method)(URL).status_code, 405)
        self.open.assert_not_called()

    def test_forwards_normalised_number_and_explicit_epoch(self):
        number = "\tqzxu 1234\u00a0568 "
        resp = self.client.get(
            URL, {"container_number": number, "reset_epoch": "E1"},
            HTTP_IF_NONE_MATCH='"old"',
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), self.payload)
        self.assertEqual(resp["ETag"], '"search-1"')
        self.assertEqual(self.sent(), (
            "/api/graph/search.json",
            {"container_number": [NUM], "reset_epoch": ["E1"]},
        ))
        self.assertEqual(self.open.call_args.args[0].get_method(), "GET")
        self.assertEqual(self.open.call_args.args[0].get_header("If-none-match"), '"old"')
        self.assertEqual(self.open.call_args.kwargs["timeout"], 5.0)

    def test_omits_epoch_to_use_active_epoch(self):
        self.open.return_value = _Response({
            "reset_epoch": "E1", "query": NUM, "truncated": False, "matches": [],
        })
        resp = self.client.get(URL, {"container_number": NUM})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["matches"], [])
        self.assertEqual(self.sent(), ("/api/graph/search.json", {"container_number": [NUM]}))

    def test_rejects_invalid_container_numbers_before_proxying(self):
        queries = ["", "container_number", "container_number=", "container_number=+++"]
        queries += [
            urllib.parse.urlencode({"container_number": bad})
            for bad in (
                "123", "E1:container:123", "QZXU123456", "QZXU12345678",
                "QZX12345678", "QZXU-1234568", "QZXU１２３４５６８",
                NUM + " " * (129 - len(NUM)),
            )
        ]
        for query in queries:
            with self.subTest(query=query):
                resp = self.client.get(URL + "?" + query)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.json()["reason"], "invalid_container_number")
        self.open.assert_not_called()

        resp = self.client.get(URL, {"container_number": NUM + " " * (128 - len(NUM))})
        self.assertEqual(resp.status_code, 200)

    def test_rejects_unknown_repeated_and_bad_epoch_parameters(self):
        base = f"container_number={NUM}"
        for extra in (
            "container=123", "id=123", "max_nodes=5",
            f"container_number={NUM}", "container_number=",
            "reset_epoch=E1&reset_epoch=E1",
            "reset_epoch=", "reset_epoch=../evil", "reset_epoch=" + "a" * 65,
            "reset_epoch=+E1",
        ):
            with self.subTest(extra=extra):
                resp = self.client.get(f"{URL}?{base}&{extra}")
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.json()["reason"], "bad_request")
        resp = self.client.get(URL, {"container": "123"})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["reason"], "bad_request")
        self.open.assert_not_called()

    def test_forwards_upstream_errors(self):
        for code, reason in (
            (400, "bad_request"),
            (400, "invalid_container_number"),
            (503, "kg_unavailable"),
        ):
            with self.subTest(code=code, reason=reason):
                self.open.side_effect = upstream_error(code, reason)
                resp = self.client.get(URL, {"container_number": NUM})
                self.assertEqual(resp.status_code, code)
                self.assertEqual(resp.json(), {"error": "Upstream message.", "reason": reason})

    def test_connection_failure_returns_503(self):
        for exc in (urllib.error.URLError("down"), TimeoutError("timeout")):
            with self.subTest(exc=type(exc).__name__):
                self.open.side_effect = exc
                resp = self.client.get(URL, {"container_number": NUM})
                self.assertEqual(resp.status_code, 503)
                self.assertEqual(resp.json()["reason"], "kg_unavailable")
