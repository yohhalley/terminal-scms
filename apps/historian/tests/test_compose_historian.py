"""Validate compose.yaml historian profile and Dockerfile/requirements."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _extract_service_block(compose_text: str, service_name: str) -> str:
    """Return the indented YAML block for a service under services:."""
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


class ComposeHistorianProfileTests(unittest.TestCase):
    def setUp(self):
        self.compose_text = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")

    def test_historian_db_service_behind_profile_and_pinned(self):
        block = _extract_service_block(self.compose_text, "historian-db")
        self.assertTrue(block, "compose.yaml must define historian-db service")
        self.assertIn('profiles: ["historian"]', block)
        self.assertRegex(
            block,
            r"image:\s+timescale/timescaledb:\d+\.\d+\.\d+-pg17(?:@sha256:[0-9a-f]{64})?",
        )
        self.assertNotIn("latest", block)
        self.assertIn("healthcheck:", block)
        self.assertIn("pg_isready", block)
        self.assertIn("historian-db-data:/var/lib/postgresql/data", block)
        self.assertIn("networks: [scms]", block)
        # No host port published by default.
        self.assertIsNone(re.search(r"^\s+ports:", block, re.MULTILINE))

    def test_historian_subscriber_service_behind_profile(self):
        block = _extract_service_block(self.compose_text, "historian")
        self.assertTrue(block, "compose.yaml must define historian service")
        self.assertIn('profiles: ["historian"]', block)
        self.assertIn("context: ./apps/historian", block)
        self.assertIn("contracts: ./contracts", block)
        self.assertIn("historian-db:", block)
        self.assertIn("hivemq:", block)
        self.assertIn("service_healthy", block)
        self.assertIn("scms/v2/#,spBv1.0/#", block)
        self.assertIn("/healthz", block)
        self.assertIn("networks: [scms]", block)
        self.assertIsNone(re.search(r"^\s+ports:", block, re.MULTILINE))

    def test_historian_volume_declared(self):
        volumes_idx = self.compose_text.rfind("\nvolumes:\n")
        self.assertNotEqual(volumes_idx, -1)
        volumes_block = self.compose_text[volumes_idx:]
        self.assertIn("  historian-db-data:", volumes_block)

    def test_dockerfile_and_pinned_requirements_exist(self):
        dockerfile = REPO_ROOT / "apps" / "historian" / "Dockerfile"
        reqs = REPO_ROOT / "apps" / "historian" / "requirements.txt"
        self.assertTrue(dockerfile.is_file(), "Missing apps/historian/Dockerfile")
        self.assertTrue(reqs.is_file(), "Missing apps/historian/requirements.txt")
        req_text = reqs.read_text(encoding="utf-8")
        self.assertIn("paho-mqtt==", req_text)
        self.assertIn("psycopg[binary]==", req_text)
        df_text = dockerfile.read_text(encoding="utf-8")
        self.assertIn("sparkplug", df_text)
