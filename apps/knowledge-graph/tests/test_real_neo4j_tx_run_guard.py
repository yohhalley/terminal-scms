"""Regression: Neo4jGraphStore must not pass neo4j.Query objects to tx.run.

Live D-143 deploy: every KG sync failed with
"Neo4j write failed: Query object is only supported for session.run"
(neo4j driver 5.28.8). The previous fake driver accepted any object in
tx.run. These tests route every tx.run through the REAL installed driver's
ManagedTransaction.run guard and check that the read/write timeouts still
reach the transaction via unit_of_work.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import neo4j
from neo4j import Query
from neo4j._sync.work.transaction import ManagedTransaction

KG_ROOT = Path(__file__).resolve().parents[1]
if str(KG_ROOT) not in sys.path:
    sys.path.insert(0, str(KG_ROOT))

from knowledge_graph.projection import project_epoch_snapshot  # noqa: E402
from knowledge_graph.store import GraphUnavailableError, Neo4jGraphStore  # noqa: E402
from tests.test_projection import EPOCH_A, _sample_epoch_inputs  # noqa: E402


class _Record:
    def __init__(self, data):
        self._data = data

    def data(self):
        return dict(self._data)


class _Result:
    def __init__(self, rows=None):
        self._rows = [_Record(r) for r in (rows or [])]

    def __iter__(self):
        return iter(self._rows)

    def consume(self):
        return self


def _real_guard(query):
    """Run the real driver's ManagedTransaction.run validation on query.

    A Query object raises ValueError before any connection state is touched.
    A str passes the guard and then fails on the dummy self with
    AttributeError, which means "accepted".
    """
    try:
        ManagedTransaction.run(object(), query, {})
    except ValueError as exc:
        if "Query object is only supported" in str(exc):
            raise
    except AttributeError:
        pass


class _GuardedTx:
    def __init__(self, owner):
        self._owner = owner

    def run(self, query, parameters=None, **kwparameters):
        _real_guard(query)  # raises exactly like neo4j 5.x tx.run on a Query
        self._owner.tx_queries.append(query)
        return _Result(self._owner.handler(query, parameters or {}))


class _Driver:
    def __init__(self, handler):
        self.handler = handler
        self.tx_queries: list[object] = []
        self.tx_timeouts: list[object] = []

    def session(self, *, database=None, default_access_mode=None):
        return _Session(self)

    def close(self):
        return None


class _Session:
    def __init__(self, driver):
        self._driver = driver

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def run(self, query, parameters=None, **kwparameters):
        text = query.text if isinstance(query, Query) else query
        return _Result(self._driver.handler(text, parameters or {}))

    def _exec(self, fn):
        # Mirrors neo4j Session._run_transaction: the timeout comes from the
        # unit_of_work attributes on the transaction function.
        self._driver.tx_timeouts.append(getattr(fn, "timeout", None))
        return fn(_GuardedTx(self._driver))

    execute_read = _exec
    execute_write = _exec


def _handler(query, params):
    text = query.text if isinstance(query, Query) else query
    if "UNWIND labels(n)" in text:
        return [{"label": "Container", "cnt": 2}]
    if "RETURN count(r) AS cnt" in text:
        return [{"cnt": 0}]
    if "RETURN 1 AS ok" in text:
        return [{"ok": 1}]
    return []


class RealNeo4jDriverGuardTests(unittest.TestCase):
    def test_real_managed_transaction_rejects_query_objects(self):
        with self.assertRaises(ValueError) as ctx:
            ManagedTransaction.run(object(), Query("RETURN 1", timeout=5), {})
        self.assertIn("Query object is only supported for session.run", str(ctx.exception))
        _real_guard("RETURN 1")  # str passes the guard

    def _store(self, driver):
        store = Neo4jGraphStore(
            "bolt://neo4j:7687", "neo4j", "pw", read_timeout=4.5, write_timeout=8.5
        )
        store._driver = driver
        return store

    def _assert_all_str(self, driver):
        self.assertTrue(driver.tx_queries)
        for q in driver.tx_queries:
            self.assertIsInstance(q, str)

    def test_read_paths_pass_str_to_tx_run_and_keep_read_timeout(self):
        driver = _Driver(_handler)
        store = self._store(driver)
        self.assertTrue(store.ping())
        summary = store.query_summary(EPOCH_A)
        self.assertEqual(summary["node_count"], 2)
        self._assert_all_str(driver)
        self.assertTrue(driver.tx_timeouts)
        self.assertEqual(set(driver.tx_timeouts), {4.5})

    def test_write_paths_pass_str_to_tx_run_and_keep_write_timeout(self):
        driver = _Driver(_handler)
        store = self._store(driver)
        store.ensure_schema()
        store.clear_epoch(EPOCH_A)
        self._assert_all_str(driver)
        self.assertTrue(driver.tx_timeouts)
        self.assertEqual(set(driver.tx_timeouts), {8.5})

    def test_replace_epoch_passes_str_to_tx_run(self):
        driver = _Driver(_handler)
        store = self._store(driver)
        events, transitions = _sample_epoch_inputs(EPOCH_A)
        snap = project_epoch_snapshot(EPOCH_A, events, transitions)
        store.replace_epoch(snap)
        self._assert_all_str(driver)

    def test_ensure_schema_does_not_fail_on_real_guard(self):
        driver = _Driver(_handler)
        store = self._store(driver)
        try:
            store.ensure_schema()
        except GraphUnavailableError as exc:
            self.fail(f"ensure_schema failed against real tx.run guard: {exc}")


_ = neo4j
