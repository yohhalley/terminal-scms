"""Regression: compose.yaml gives terminal-oes a Historian DB URL for analytics.

The 2026-12-26 staging redeploy (main 350b397) ran the historian profile, and
the Historian ingested normally, but OES /analytics/api/visits.json returned
503 historian_unavailable: HISTORIAN_DATABASE_URL was only set on historian
and knowledge-graph, never on the OES services. OES settings default it to ""
(unlike KG_SERVICE_URL, which defaults to http://knowledge-graph:8000, which is
why /analytics/api/graph/summary.json worked).

Expected wiring on the shared x-oes anchor (inherited by terminal-oes,
oes-uns-consumer, oes-uns-explorer and oes-outbox):

    HISTORIAN_DATABASE_URL: ${HISTORIAN_DATABASE_URL-postgresql://...same as historian...}

The "-" (not ":-") form keeps an explicit empty host value empty, so an
operator can still switch the analytics Historian reads off (503).
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

OES_SERVICES = ("terminal-oes", "oes-uns-consumer", "oes-uns-explorer", "oes-outbox")
INTERNAL_URL = (
    "postgresql://${HISTORIAN_DB_USER:-historian}:${HISTORIAN_DB_PASSWORD:-historian}"
    "@historian-db:5432/${HISTORIAN_DB_NAME:-historian}"
)
EXPECTED_OES_VALUE = "${HISTORIAN_DATABASE_URL-" + INTERNAL_URL + "}"


def _block(text: str, header: str, child_indent: str) -> str:
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l == header), None)
    if start is None:
        return ""
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if line.strip() and not line.startswith(child_indent) and not line.lstrip().startswith("#"):
            break
        block.append(line)
    return "\n".join(block)


def _env_value(block: str, var: str) -> str | None:
    m = re.search(r"^\s+" + re.escape(var) + r":\s*(.*?)\s*$", block, re.MULTILINE)
    if m is None:
        return None
    value = m.group(1)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


class ComposeOesHistorianEnvTests(unittest.TestCase):
    def setUp(self):
        self.text = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.oes_anchor = _block(self.text, "x-oes: &oes", "  ")

    def test_oes_anchor_passes_historian_database_url(self):
        self.assertTrue(self.oes_anchor, "compose.yaml must define x-oes anchor")
        self.assertEqual(
            _env_value(self.oes_anchor, "HISTORIAN_DATABASE_URL"),
            EXPECTED_OES_VALUE,
            "x-oes must pass HISTORIAN_DATABASE_URL, defaulting to the internal historian-db URL",
        )

    def test_default_matches_historian_service_url(self):
        historian = _block(self.text, "  historian:", "    ")
        self.assertEqual(_env_value(historian, "HISTORIAN_DATABASE_URL"), INTERNAL_URL)
        kg = _block(self.text, "  knowledge-graph:", "    ")
        self.assertEqual(_env_value(kg, "HISTORIAN_DATABASE_URL"), INTERNAL_URL)

    def test_every_oes_service_inherits_the_anchor_environment(self):
        for name in OES_SERVICES:
            block = _block(self.text, "  " + name + ":", "    ")
            self.assertTrue(block, name)
            self.assertIn("<<: *oes", block, name)
            if re.search(r"^    environment:", block, re.MULTILINE):
                self.assertIn("<<: *oes-environment", block, name)
            self.assertIsNone(
                _env_value(block, "HISTORIAN_DATABASE_URL"),
                name + " must not override HISTORIAN_DATABASE_URL from the anchor",
            )

    def test_oes_does_not_depend_on_profile_gated_historian_db(self):
        # historian-db only exists with the historian profile; a depends_on
        # from an always-on OES service would break runs without the profile.
        for name in OES_SERVICES:
            block = _block(self.text, "  " + name + ":", "    ")
            self.assertNotIn("historian-db", block, name)
        depends = self.oes_anchor[self.oes_anchor.find("  depends_on:") :]
        self.assertIn("oes-db", depends)
        self.assertNotIn("historian", depends)

    def test_settings_keep_empty_default_outside_compose(self):
        settings = (REPO_ROOT / "apps/terminal-oes/terminal_oes/settings.py").read_text(encoding="utf-8")
        self.assertIn('HISTORIAN_DATABASE_URL = os.getenv("HISTORIAN_DATABASE_URL", "").strip()', settings)
        # KG works without compose wiring because its default is the service name.
        self.assertIn('KG_SERVICE_URL = os.getenv("KG_SERVICE_URL", "http://knowledge-graph:8000")', settings)


def _interpolate(expr: str, env: dict[str, str]) -> str:
    """Minimal compose interpolation for ${VAR}, ${VAR:-d}, ${VAR-d} (nested defaults)."""
    out = []
    i = 0
    while i < len(expr):
        if expr.startswith("${", i):
            depth = 0
            j = i
            while j < len(expr):
                if expr.startswith("${", j):
                    depth += 1
                    j += 2
                    continue
                if expr[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            inner = expr[i + 2 : j]
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)(:?-)?(.*)$", inner, re.DOTALL)
            name, op, default = m.group(1), m.group(2), m.group(3)
            if name in env and (op != ":-" or env[name] != ""):
                out.append(env[name])
            elif op:
                out.append(_interpolate(default, env))
            else:
                out.append("")
            i = j + 1
        else:
            out.append(expr[i])
            i += 1
    return "".join(out)


class ComposeOesHistorianInterpolationTests(unittest.TestCase):
    """Resolve the OES value the way compose does, for unset / empty / set."""

    def setUp(self):
        text = (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.value = _env_value(_block(text, "x-oes: &oes", "  "), "HISTORIAN_DATABASE_URL")

    def _resolve(self, env):
        self.assertIsNotNone(self.value, "x-oes must define HISTORIAN_DATABASE_URL")
        return _interpolate(self.value, env)

    def test_unset_defaults_to_internal_historian_db(self):
        self.assertEqual(
            self._resolve({}),
            "postgresql://historian:historian@historian-db:5432/historian",
        )

    def test_unset_follows_historian_db_credentials(self):
        self.assertEqual(
            self._resolve({"HISTORIAN_DB_USER": "hu", "HISTORIAN_DB_PASSWORD": "hp", "HISTORIAN_DB_NAME": "hd"}),
            "postgresql://hu:hp@historian-db:5432/hd",
        )

    def test_explicit_empty_stays_empty_to_disable_analytics_reads(self):
        self.assertEqual(self._resolve({"HISTORIAN_DATABASE_URL": ""}), "")

    def test_explicit_value_wins(self):
        custom = "postgresql://reader:pw@historian-db:5432/historian"
        self.assertEqual(self._resolve({"HISTORIAN_DATABASE_URL": custom}), custom)


if __name__ == "__main__":
    unittest.main()
