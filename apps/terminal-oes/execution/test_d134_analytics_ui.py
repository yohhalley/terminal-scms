"""D-134 Slice 4 Django page view tests: read-only Analytics & Knowledge Graph UI."""
import json
import re
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from execution.templatetags import analytics_tags


class AnalyticsAndKgPageViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="ops_viewer", password="test-password")

    def test_pages_require_login(self):
        for name in ("analytics-console", "kg-browser"):
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/login/", resp["Location"])

    def test_pages_reject_mutating_methods(self):
        self.client.force_login(self.user)
        for name in ("analytics-console", "kg-browser"):
            url = reverse(name)
            for method in ("post", "put", "delete", "patch"):
                resp = getattr(self.client, method)(url)
                self.assertEqual(resp.status_code, 405, f"{name} allowed {method}")

    def test_analytics_page_renders_config_and_inline_bundle_without_secrets(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("analytics-console"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Cache-Control"], "private, no-cache")
        html = resp.content.decode("utf-8")

        self.assertIn('id="analytics-console-root"', html)
        self.assertIn("60 s ideal fallback active", html)
        # Search-first Knowledge Graph: the bundle carries the container-number search, not the old summary card.
        self.assertIn("Container number", html)
        self.assertNotIn("Knowledge Graph Summary", html)
        self.assertIn('href="/analytics/" aria-current="page"', html)
        self.assertIn('href="/kg/"', html)

        m = re.search(
            r'<script id="analytics-console-config" type="application/json">(.*?)</script>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(m)
        cfg = json.loads(m.group(1))
        self.assertEqual(cfg["initialTab"], "kpis")
        self.assertEqual(cfg["urls"]["visits"], "/analytics/api/visits.json")
        self.assertEqual(cfg["urls"]["kpis"], "/analytics/api/kpis.json")
        self.assertEqual(cfg["urls"]["kgSummary"], "/analytics/api/graph/summary.json")
        self.assertEqual(cfg["urls"]["kgSubgraph"], "/analytics/api/graph/subgraph.json")

        # Never leak internal DSNs, credentials, or Neo4j bolt URIs into HTML
        for forbidden in ("bolt://", "neo4j://", "postgresql://", "NEO4J_PASSWORD", "HISTORIAN_DATABASE_URL"):
            self.assertNotIn(forbidden, html)

    def test_kg_page_deep_links_to_kg_tab(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("kg-browser"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Cache-Control"], "private, no-cache")
        head_resp = self.client.head(reverse("kg-browser"))
        self.assertEqual(head_resp.status_code, 200)
        self.assertEqual(head_resp["Cache-Control"], "private, no-cache")
        html = resp.content.decode("utf-8")
        self.assertIn('href="/kg/" aria-current="page"', html)

        m = re.search(
            r'<script id="analytics-console-config" type="application/json">(.*?)</script>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(m)
        cfg = json.loads(m.group(1))
        self.assertEqual(cfg["initialTab"], "kg")

    def test_bundle_tag_rejects_unsafe_inline_sequences(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_script = Path(tmp) / "bad1.js"
            bad_script.write_text("console.log('</script>');", encoding="utf-8")
            with self.assertRaises(ValueError):
                analytics_tags._bundle_source(bad_script)

            bad_comment = Path(tmp) / "bad2.js"
            bad_comment.write_text("/* <!-- */", encoding="utf-8")
            with self.assertRaises(ValueError):
                analytics_tags._bundle_source(bad_comment)
