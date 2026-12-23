"""Validate compose.yaml knowledge-graph profile and Dockerfile/requirements."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _extract_service_block(compose_text: str, service_name: str) -> str:
    lines = compose_text.splitlines()
    start = None
    for idx, line in enumerate(lines):
        if line == f"  {service_name}:":
            start = idx
            break
    if start is None:
        return ""
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if line and not line.startswith("    ") and not line.startswith("#"):
            break
        block.append(line)
    return "\n".join(block)


class ComposeKnowledgeGraphTests(unittest.TestCase):
    def setUp(self):
        self.compose_text = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")

    def test_neo4j_service_behind_profile_pinned_and_no_host_port(self):
        block = _extract_service_block(self.compose_text, "neo4j")
        self.assertTrue(block, "compose.yaml must define neo4j service")
        self.assertIn('profiles: ["knowledge-graph"]', block)
        self.assertRegex(
            block,
            r"image:\s+neo4j:\d+\.\d+\.\d+-community(?:@sha256:[0-9a-f]{64})?",
        )
        self.assertNotIn("latest", block)
        self.assertIn("healthcheck:", block)
        self.assertIn("cypher-shell", block)
        self.assertIn("neo4j-data:/data", block)
        self.assertIn("networks: [scms]", block)
        self.assertIsNone(re.search(r"^\s+ports:", block, re.MULTILINE))

    def test_knowledge_graph_service_behind_profile_and_no_host_port(self):
        block = _extract_service_block(self.compose_text, "knowledge-graph")
        self.assertTrue(block, "compose.yaml must define knowledge-graph service")
        self.assertIn('profiles: ["knowledge-graph"]', block)
        self.assertIn("context: ./apps/knowledge-graph", block)
        self.assertIn("NEO4J_URI: bolt://neo4j:7687", block)
        self.assertIn('KG_HTTP_PORT: "8000"', block)
        self.assertIn("healthcheck:", block)
        self.assertIn("/healthz", block)
        self.assertIn("networks: [scms]", block)
        self.assertIsNone(re.search(r"^\s+ports:", block, re.MULTILINE))

    def test_neo4j_volume_declared(self):
        self.assertIn("  neo4j-data:", self.compose_text)

    def test_dockerfile_and_pinned_requirements_exist(self):
        pkg_dir = REPO_ROOT / "apps" / "knowledge-graph"
        self.assertTrue((pkg_dir / "Dockerfile").is_file())
        reqs = (pkg_dir / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("neo4j==", reqs)
        self.assertIn("psycopg[binary]==", reqs)


if __name__ == "__main__":
    unittest.main()
