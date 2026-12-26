"""Regression: compose.yaml passes the D-141 opt-in env vars to MiniTOS and OES.

The D-143 staging deploy needed a server-only override because compose.yaml
did not pass DISCHARGE_RELEASE_MODE, DISCHARGE_RELEASE_BATCH_SIZE or
OES_DISPATCH_WINDOW_SECONDS. Passthrough must keep defaults when unset: the
VAR with default form yields the app default when the host value is unset or
empty, matching settings.py (manual / 10 / 0).
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

MINITOS_SERVICES = ("minitos", "minitos-uns-consumer", "minitos-outbox")
OES_SERVICES = ("terminal-oes", "oes-uns-consumer", "oes-uns-explorer", "oes-outbox")


def _anchor_block(text: str, anchor: str) -> str:
    lines = text.splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith(anchor + ": &"))
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if line and not line.startswith(" "):
            break
        block.append(line)
    return "\n".join(block)


def _service_block(text: str, name: str) -> str:
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l == "  " + name + ":"), None)
    if start is None:
        return ""
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if line and not line.startswith("    ") and not line.startswith("#"):
            break
        block.append(line)
    return "\n".join(block)


class ComposeD141PassthroughTests(unittest.TestCase):
    def setUp(self):
        self.text = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")

    def _assert_line(self, block: str, var: str, default: str):
        pattern = r"^\s+" + var + r": \$\{" + var + r":-" + re.escape(default) + r"\}\s*$"
        self.assertRegex(block, re.compile(pattern, re.MULTILINE), var + " must pass through with default " + default)
        empty = r"^\s+" + var + r": \$\{" + var + r":-\}\s*$"
        self.assertNotRegex(block, re.compile(empty, re.MULTILINE))

    def test_minitos_anchor_passes_release_mode_and_batch_with_defaults(self):
        block = _anchor_block(self.text, "x-minitos")
        self._assert_line(block, "DISCHARGE_RELEASE_MODE", "manual")
        self._assert_line(block, "DISCHARGE_RELEASE_BATCH_SIZE", "10")

    def test_oes_anchor_passes_dispatch_window_with_default_off(self):
        block = _anchor_block(self.text, "x-oes")
        self._assert_line(block, "OES_DISPATCH_WINDOW_SECONDS", "0")

    def test_every_minitos_and_oes_service_inherits_the_anchor_environment(self):
        for name in MINITOS_SERVICES:
            block = _service_block(self.text, name)
            self.assertTrue(block, name)
            self.assertIn("<<: *minitos", block, name)
            if re.search(r"^    environment:", block, re.MULTILINE):
                self.assertIn("<<: *minitos-environment", block, name)
        for name in OES_SERVICES:
            block = _service_block(self.text, name)
            self.assertTrue(block, name)
            self.assertIn("<<: *oes", block, name)
            if re.search(r"^    environment:", block, re.MULTILINE):
                self.assertIn("<<: *oes-environment", block, name)

    def test_settings_defaults_match_compose_defaults(self):
        mt = (REPO_ROOT / "apps/minitos/minitos_site/settings.py").read_text(encoding="utf-8")
        self.assertIn("os.environ.get('DISCHARGE_RELEASE_MODE', 'manual')", mt)
        self.assertIn("os.environ.get('DISCHARGE_RELEASE_BATCH_SIZE', '10')", mt)
        oes = (REPO_ROOT / "apps/terminal-oes/terminal_oes/settings.py").read_text(encoding="utf-8")
        self.assertIn('os.getenv("OES_DISPATCH_WINDOW_SECONDS", "0")', oes)
