"""Unit tests for parameterized Cypher safety, validation & schema idempotency."""
from __future__ import annotations

import re
import unittest

from knowledge_graph import cypher
from knowledge_graph.schema import D133_NODE_LABELS, SCHEMA_STATEMENTS


class CypherSafetyTests(unittest.TestCase):
    def test_schema_statements_cover_all_labels_and_are_idempotent(self):
        joined = "\n".join(SCHEMA_STATEMENTS)
        for label in D133_NODE_LABELS:
            self.assertIn(f":{label})", joined)
        for stmt in SCHEMA_STATEMENTS:
            self.assertIn("IF NOT EXISTS", stmt)
            self.assertNotIn("DROP ", stmt.upper())

    def test_all_query_constants_are_parameterized_no_format_placeholders(self):
        for name in dir(cypher):
            if not name.endswith("_CYPHER"):
                continue
            stmt = getattr(cypher, name)
            self.assertIsInstance(stmt, str)
            self.assertIsNone(re.search(r"%\(|%[sd]|\{\}", stmt), f"{name} looks unparameterized")
            self.assertIn("$reset_epoch", stmt, f"{name} must scope by $reset_epoch")

    def test_validate_reset_epoch_rejects_injection(self):
        self.assertEqual(cypher.validate_reset_epoch("20261223T120000Z-aaaa1111"), "20261223T120000Z-aaaa1111")
        for bad in (
            "",
            "abc' OR 1=1 //",
            "epoch; MATCH (n) DETACH DELETE n",
            "../etc/passwd",
            "a" * 65,
            " leading-space",
            "has space",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                cypher.validate_reset_epoch(bad)

    def test_validate_limit_bounds(self):
        self.assertEqual(cypher.validate_limit(None, default=500, maximum=2000), 500)
        self.assertEqual(cypher.validate_limit("250", default=500, maximum=2000), 250)
        for bad in ("0", "-5", "2001", "abc", "1; DROP"):
            with self.assertRaises(ValueError, msg=f"Should reject limit {bad!r}"):
                cypher.validate_limit(bad, default=500, maximum=2000)

    def test_validate_positive_int(self):
        self.assertEqual(cypher.validate_positive_int("42"), 42)
        for bad in ("", "0", "-1", "42; MATCH (n)", "not-an-int", "\u00b2", "\u0662"):
            with self.assertRaises(ValueError, msg=f"Should reject id {bad!r}"):
                cypher.validate_positive_int(bad)


if __name__ == "__main__":
    unittest.main()
