"""Mocked unit tests for Neo4jGraphStore, GraphSyncWorker, and historian_reader."""
from __future__ import annotations

import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from knowledge_graph import cypher
from knowledge_graph.config import KnowledgeGraphConfig
from knowledge_graph.historian_reader import fetch_epoch_inputs
from knowledge_graph.projection import project_epoch_snapshot
from knowledge_graph.store import GraphUnavailableError, Neo4jGraphStore
from knowledge_graph.sync import GraphSyncWorker
from tests.test_projection import EPOCH_A, _sample_epoch_inputs


class _FakeRecord:
    def __init__(self, data: dict):
        self._data = data

    def data(self) -> dict:
        return dict(self._data)


class _FakeResult:
    def __init__(self, rows: list[dict] | None = None):
        self._rows = [_FakeRecord(r) for r in (rows or [])]
        self.consumed = False

    def __iter__(self):
        return iter(self._rows)

    def consume(self):
        self.consumed = True
        return self


class _FakeQuery:
    def __init__(self, text: str, timeout: float | None = None):
        self.text = text
        self.timeout = timeout


class _FakeSession:
    def __init__(self, handler, *, default_access_mode=None, database=None):
        self._handler = handler
        self.default_access_mode = default_access_mode
        self.database = database
        self.used_execute_read = False
        self.used_execute_write = False
        self.tx_timeout = None
        self.calls: list[tuple[object, dict]] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def run(self, query, params=None):
        self.calls.append((query, params or {}))
        return self._handler(query, params or {})

    def execute_read(self, fn):
        self.used_execute_read = True
        self.tx_timeout = getattr(fn, "timeout", None)
        return fn(self)

    def execute_write(self, fn):
        self.used_execute_write = True
        self.tx_timeout = getattr(fn, "timeout", None)
        return fn(self)


def _install_fake_neo4j(handler):
    sessions: list[_FakeSession] = []
    driver_calls: list[dict] = []

    class _FakeDriver:
        def session(self, *, database=None, default_access_mode=None):
            sess = _FakeSession(handler, database=database, default_access_mode=default_access_mode)
            sessions.append(sess)
            return sess

        def close(self):
            return None

    fake_graph_db = types.SimpleNamespace(
        driver=lambda uri, auth=None, **kwargs: (driver_calls.append({"uri": uri, "auth": auth, **kwargs}), _FakeDriver())[1]
    )
    fake_mod = types.ModuleType("neo4j")
    fake_mod.GraphDatabase = fake_graph_db
    fake_mod.READ_ACCESS = "READ"
    fake_mod.WRITE_ACCESS = "WRITE"
    fake_mod.Query = _FakeQuery

    def _unit_of_work(metadata=None, timeout=None):
        def wrapper(f):
            def wrapped(*args, **kwargs):
                return f(*args, **kwargs)

            wrapped.metadata = metadata
            wrapped.timeout = timeout
            return wrapped

        return wrapper

    fake_mod.unit_of_work = _unit_of_work
    return fake_mod, sessions, driver_calls


class Neo4jGraphStoreTests(unittest.TestCase):
    def test_query_summary_returns_real_edge_count_and_filters_top_causes(self):
        def handler(query, _params):
            text = query.text if isinstance(query, _FakeQuery) else query
            if "UNWIND labels(n)" in text:
                return _FakeResult([{"label": "Container", "cnt": 2}, {"label": "Delay", "cnt": 3}])
            if "RETURN count(r) AS cnt" in text:
                return _FakeResult([{"cnt": 17}])
            if "MATCH (d:Delay" in text:
                return _FakeResult([
                    {
                        "category": "real_delay",
                        "cause": "wait_at_qc",
                        "wait_cause_che_id": 1,
                        "wait_cause_che_name": "QC01",
                        "cnt": 1,
                        "total_duration_ms": 15000,
                    },
                    {
                        "category": "synthetic_skip",
                        "cause": "SIMULATOR_FAILURE",
                        "wait_cause_che_id": 12,
                        "wait_cause_che_name": "TT02",
                        "cnt": 2,
                        "total_duration_ms": 0,
                    },
                ])
            return _FakeResult([])

        fake_mod, sessions, driver_calls = _install_fake_neo4j(handler)
        with patch.dict(sys.modules, {"neo4j": fake_mod}):
            store = Neo4jGraphStore(
                "bolt://neo4j:7687",
                "neo4j",
                "pw",
                connection_timeout=3.5,
                read_timeout=4.5,
                write_timeout=8.5,
            )
            summary = store.query_summary(EPOCH_A)

        self.assertEqual(summary["node_count"], 5)
        self.assertEqual(summary["edge_count"], 17)
        self.assertEqual(summary["real_delay_count"], 1)
        self.assertEqual(summary["excluded_delay_count"], 2)
        self.assertEqual(len(summary["top_causes"]), 1)
        self.assertEqual(summary["top_causes"][0]["cause"], "wait_at_qc")

        self.assertEqual(driver_calls[0]["connection_timeout"], 3.5)
        self.assertEqual(driver_calls[0]["max_transaction_retry_time"], 4.5)
        self.assertEqual(len(sessions), 3)
        for sess in sessions:
            self.assertEqual(sess.default_access_mode, "READ")
            self.assertTrue(sess.used_execute_read)
            q_obj = sess.calls[0][0]
            # neo4j 5.x tx.run only accepts a plain Cypher str; the timeout
            # travels on the unit_of_work transaction function instead.
            self.assertIsInstance(q_obj, str)
            self.assertEqual(sess.tx_timeout, 4.5)

    def test_replace_epoch_uses_write_access_and_prunes(self):
        ran_queries: list[str] = []

        def handler(query, _params):
            text = query.text if isinstance(query, _FakeQuery) else query
            ran_queries.append(text)
            return _FakeResult([])

        fake_mod, sessions, _ = _install_fake_neo4j(handler)
        events, transitions = _sample_epoch_inputs(EPOCH_A)
        snap = project_epoch_snapshot(EPOCH_A, events, transitions)
        with patch.dict(sys.modules, {"neo4j": fake_mod}):
            store = Neo4jGraphStore("bolt://neo4j:7687", "neo4j", "pw")
            store.replace_epoch(snap)

        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].default_access_mode, "WRITE")
        self.assertTrue(sessions[0].used_execute_write)
        self.assertIn(cypher.PRUNE_STALE_NODES_CYPHER, ran_queries)
        self.assertIn(cypher.PRUNE_ALL_EDGES_CYPHER, ran_queries)

    def test_read_errors_map_to_graph_unavailable(self):
        def handler(_query, _params):
            raise RuntimeError("boom")

        fake_mod, _, _ = _install_fake_neo4j(handler)
        with patch.dict(sys.modules, {"neo4j": fake_mod}):
            store = Neo4jGraphStore("bolt://neo4j:7687", "neo4j", "pw")
            with self.assertRaises(GraphUnavailableError):
                store.query_summary(EPOCH_A)


class GraphSyncWorkerTests(unittest.TestCase):
    def _cfg(self) -> KnowledgeGraphConfig:
        return KnowledgeGraphConfig(
            neo4j_uri="bolt://neo4j:7687",
            neo4j_user="neo4j",
            neo4j_password="pw",
            neo4j_database="neo4j",
            historian_database_url="postgresql://h:h@db:5432/h",
            sync_interval_seconds=1.0,
            http_host="127.0.0.1",
            http_port=8000,
            max_nodes=500,
            max_edges=1000,
        )

    @patch("knowledge_graph.sync.fetch_epoch_inputs")
    def test_skips_unchanged_digest_and_recovers_after_errors(self, mock_fetch):
        events, transitions = _sample_epoch_inputs(EPOCH_A)
        mock_fetch.return_value = (EPOCH_A, events, transitions)
        store = MagicMock()
        worker = GraphSyncWorker(self._cfg(), store)

        # First sync ensures schema and replaces epoch.
        self.assertTrue(worker.sync_once())
        store.ensure_schema.assert_called_once()
        store.replace_epoch.assert_called_once()
        self.assertEqual(worker.active_epoch(), EPOCH_A)

        # Identical snapshot digest must skip replace_epoch (kills M14).
        self.assertFalse(worker.sync_once())
        store.replace_epoch.assert_called_once()

        # Simulate transient Neo4j outage, then recovery with updated events.
        mock_fetch.return_value = (EPOCH_A, events, [])
        store.replace_epoch.side_effect = GraphUnavailableError("down")
        self.assertFalse(worker.sync_once())

        store.replace_epoch.side_effect = None
        self.assertTrue(worker.sync_once())
        self.assertEqual(store.replace_epoch.call_count, 3)

        # Generic exception from Historian reader is caught and does not crash worker.
        mock_fetch.side_effect = RuntimeError("pg hiccup")
        self.assertFalse(worker.sync_once())


class HistorianReaderTests(unittest.TestCase):
    @patch("knowledge_graph.historian_reader.psycopg.connect")
    def test_connects_read_only_with_statement_timeout(self, mock_connect):
        fake_conn = MagicMock()
        fake_cur = MagicMock()
        fake_cur.fetchone.return_value = None
        fake_conn.__enter__.return_value = fake_conn
        fake_conn.cursor.return_value.__enter__.return_value = fake_cur
        mock_connect.return_value = fake_conn

        epoch, evs, trs = fetch_epoch_inputs("postgresql://h:h@db:5432/h")
        self.assertEqual((epoch, evs, trs), (None, [], []))
        kwargs = mock_connect.call_args.kwargs
        self.assertIn("default_transaction_read_only=on", kwargs["options"])
        self.assertIn("statement_timeout=5000", kwargs["options"])

    @patch("knowledge_graph.historian_reader.psycopg.connect")
    def test_explicit_epoch_and_custom_timeout(self, mock_connect):
        fake_conn = MagicMock()
        fake_cur = MagicMock()
        ev_desc = [types.SimpleNamespace(name="reset_epoch"), types.SimpleNamespace(name="event_id")]
        tr_desc = [types.SimpleNamespace(name="reset_epoch"), types.SimpleNamespace(name="che_id")]
        fake_cur.fetchall.side_effect = [[(EPOCH_A, "e1")], [(EPOCH_A, 12)]]
        type(fake_cur).description = property(lambda _self: ev_desc if fake_cur.execute.call_count == 1 else tr_desc)
        fake_conn.__enter__.return_value = fake_conn
        fake_conn.cursor.return_value.__enter__.return_value = fake_cur
        mock_connect.return_value = fake_conn

        epoch, evs, trs = fetch_epoch_inputs(
            "postgresql://h:h@db:5432/h",
            reset_epoch=EPOCH_A,
            statement_timeout_ms=2500,
        )
        self.assertEqual(epoch, EPOCH_A)
        self.assertEqual(evs, [{"reset_epoch": EPOCH_A, "event_id": "e1"}])
        self.assertEqual(trs, [{"reset_epoch": EPOCH_A, "che_id": 12}])
        self.assertIn("statement_timeout=2500", mock_connect.call_args.kwargs["options"])


if __name__ == "__main__":
    unittest.main()
