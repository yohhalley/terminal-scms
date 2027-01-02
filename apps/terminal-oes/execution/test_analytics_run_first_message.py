"""First Historian message per analytics run in /analytics/api/visits.json."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from psycopg.types.datetime import TimestamptzBinaryLoader, TimestamptzLoader

from execution.services import analytics_kpis
from execution.services.analytics_kpis import query_visits_list
from execution.test_d134_analytics_api import HISTORIAN_TEST_DDL

URL = "/analytics/api/visits.json"
TOPIC = "scms/v2/enterprise-a/site-a/tos/site/created"


def at(sec: int, micro: int = 0) -> datetime:
    return datetime(2027, 1, 2, 7, 10, 0, tzinfo=timezone.utc) + timedelta(
        seconds=sec, microseconds=micro
    )


def z(sec: int) -> str:
    return at(sec).strftime("%Y-%m-%dT%H:%M:%SZ")


def stored(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f+00:00")


class _SqliteCursor:
    """Run the Historian visit-list SQL on an in-memory SQLite Historian."""

    def __init__(self, db):
        self.cur = db.cursor()
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.cur.close()
        return False

    def execute(self, sql, params=None):
        sql = sql.replace(
            "payload #>> '{data,entity_code}'", "json_extract(payload, '$.data.entity_code')"
        )
        if "unnest(carrier_visit_ids)" in sql:
            sql = sql.replace("unnest(carrier_visit_ids)", "j.value")
            sql = sql.replace(
                "FROM uns_event", "FROM uns_event, json_each(uns_event.carrier_visit_ids) j"
            )
        sql = re.sub(r"%\((\w+)\)s", r":\1", sql)
        self.cur.execute(sql, params or {})
        self.rows = []
        for row in self.cur.fetchall():
            out = []
            for i, value in enumerate(row):
                name = self.cur.description[i][0]
                if value is not None and (
                    name in ("received_at", "first_message_at", "occurred_at")
                ):
                    # PostgreSQL returns timestamptz in the session time zone.
                    value = datetime.fromisoformat(value).astimezone(
                        timezone(timedelta(hours=5))
                    )
                elif value is not None and name == "payload":
                    value = json.loads(value)
                out.append(value)
            self.rows.append(tuple(out))

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


class _SqliteHistorian:
    def __init__(self, db):
        self.db = db

    def cursor(self):
        return _SqliteCursor(self.db)


class _RecordingCursor:
    def __init__(self, cursor, log):
        self.cursor = cursor
        self.log = log

    def __enter__(self):
        self.inner = self.cursor.__enter__()
        return self

    def __exit__(self, *args):
        return self.cursor.__exit__(*args)

    def execute(self, sql, params=None):
        self.log.append(" ".join(sql.lower().split()))
        if params is None:
            return self.inner.execute(sql)
        return self.inner.execute(sql, params)

    def fetchall(self):
        return self.inner.fetchall()

    def fetchone(self):
        return self.inner.fetchone()


class _RecordingConn:
    def __init__(self, conn):
        self.conn = conn
        self.log = []

    def cursor(self):
        return _RecordingCursor(self.conn.cursor(), self.log)


class _PsycopgHistorian:
    """Read with standard psycopg loaders, as the production Historian connection does."""

    def __init__(self, raw):
        self.raw = raw

    def cursor(self):
        cur = self.raw.cursor()
        cur.adapters.register_loader("timestamptz", TimestamptzLoader)
        cur.adapters.register_loader("timestamptz", TimestamptzBinaryLoader)
        return cur


class AnalyticsRunFirstMessageTests(TestCase):
    def setUp(self):
        self.pg = connection.vendor == "postgresql"
        if self.pg:
            self.conn = _PsycopgHistorian(connection.connection)
            schema = f"hist_runs_test_{uuid.uuid4().hex[:12]}"
            with connection.cursor() as cur:
                cur.execute(f'CREATE SCHEMA "{schema}"')
                cur.execute(f'SET LOCAL search_path TO "{schema}", public')
                cur.execute(HISTORIAN_TEST_DDL)
                cur.execute("SET LOCAL TIME ZONE 'Asia/Karachi'")
        else:
            self.db = sqlite3.connect(":memory:")
            self.addCleanup(self.db.close)
            self.db.create_function(
                "octet_length", 1, lambda value: None if value is None else len(value)
            )
            self.db.executescript(
                """
                CREATE TABLE uns_raw (
                  received_at text NOT NULL,
                  reset_epoch text NOT NULL,
                  topic text NOT NULL,
                  dedup_key text NOT NULL,
                  payload_bytes blob NOT NULL,
                  retained boolean NOT NULL,
                  validation_status text NOT NULL
                );
                CREATE TABLE uns_event (
                  occurred_at text NOT NULL,
                  event_id text,
                  topic text,
                  reset_epoch text NOT NULL,
                  schema text NOT NULL,
                  site_code text,
                  carrier_visit_ids text,
                  entity_type text,
                  entity_id integer,
                  revision integer,
                  event_name text,
                  payload text NOT NULL
                );
                """
            )
            self.conn = _SqliteHistorian(self.db)
        self.user = get_user_model().objects.create_user(username="ops_runs", password="pw")
        self.client.force_login(self.user)

    def execute(self, sql, params):
        if self.pg:
            with connection.cursor() as cur:
                cur.execute(sql.replace("?", "%s"), params)
        else:
            self.db.execute(sql, [stored(p) if isinstance(p, datetime) else p for p in params])
            self.db.commit()

    def raw(self, epoch, sec=0, *, micro=0, topic=TOPIC, status="ok", body=b"{}", retained=False):
        self.execute(
            "INSERT INTO uns_raw (received_at, reset_epoch, topic, dedup_key, payload_bytes, retained, validation_status)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [at(sec, micro), epoch, topic, str(uuid.uuid4()), body, retained, status],
        )

    def clear(self, epoch, sec=0, *, status="reset_clear"):
        self.raw(epoch, sec, status=status, body=b"", retained=True)

    def event(self, epoch, sec=0, *, visit=None):
        payload = json.dumps({} if visit is None else {"data": {"entity_code": f"V{visit}"}})
        placeholder = "?::jsonb" if self.pg else "?"
        self.execute(
            "INSERT INTO uns_event (occurred_at, reset_epoch, event_id, topic, schema, entity_type,"
            f" entity_id, site_code, event_name, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, {placeholder})",
            [at(sec), epoch, str(uuid.uuid4()), TOPIC,
             "scms.execution.event.v1" if visit is None else "scms.visit.status_changed.v1",
             None if visit is None else "carrier_visit", visit,
             "site-a", "arrived", payload],
        )

    def get(self, **params):
        extra = {}
        if "etag" in params:
            extra["HTTP_IF_NONE_MATCH"] = params.pop("etag")
        with patch(
            "execution.analytics_views.open_historian_connection",
            side_effect=lambda: nullcontext(self.conn),
        ):
            return self.client.get(URL, params, **extra)

    def data(self, **params):
        response = self.get(**params)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_current_and_old_runs_use_earliest_received_message(self):
        # Insert later messages first: insertion order is not receipt order.
        self.raw("custom-current", 50)
        self.raw("custom-old", 3)
        self.raw("custom-current", 20, micro=900000)
        self.raw("custom-old", 30)
        self.raw("custom-current", 25, retained=True)
        self.event("custom-current", 21, visit=1)

        expected_runs = [
            {"reset_epoch": "custom-current", "first_message_at": "2027-01-02T07:10:20Z"},
            {"reset_epoch": "custom-old", "first_message_at": "2027-01-02T07:10:03Z"},
        ]
        current = self.data()
        self.assertEqual(current, {
            "reset_epoch": "custom-current",
            "epochs": ["custom-current", "custom-old"],
            "visits": [{
                "carrier_visit_id": 1,
                "label": "V1",
                "site_code": "site-a",
                "last_status": "arrived",
            }],
            "reset_epoch_first_message_at": "2027-01-02T07:10:20Z",
            "epoch_runs": expected_runs,
        })
        old = self.data(reset_epoch="custom-old")
        self.assertEqual(old, {
            "reset_epoch": "custom-old",
            "epochs": ["custom-current", "custom-old"],
            "visits": [],
            "reason": "no_data",
            "reset_epoch_first_message_at": "2027-01-02T07:10:03Z",
            "epoch_runs": expected_runs,
        })

    def test_simulator_clock_and_epoch_text_are_ignored(self):
        # The epoch text looks like a timestamp, but it is only an identifier.
        epoch = "20300101T000000Z-deadbeef"
        self.event(epoch, 1, visit=1)
        self.raw(epoch, 40, micro=1)
        self.event(epoch, 300, visit=2)
        self.raw("custom-reset", 10)
        data = self.data(reset_epoch=epoch)
        self.assertEqual(data["reset_epoch_first_message_at"], z(40))
        self.assertEqual(data["epoch_runs"], [
            {"reset_epoch": epoch, "first_message_at": z(40)},
            {"reset_epoch": "custom-reset", "first_message_at": z(10)},
        ])
        self.execute("UPDATE uns_event SET occurred_at = ?", [at(-3600)])
        self.assertEqual(self.data(reset_epoch=epoch)["reset_epoch_first_message_at"], z(40))

    def test_excludes_clear_markers_invalid_messages_and_other_topics(self):
        self.clear("run-a", 1)
        self.clear("run-a", 2, status="ok")  # zero-byte marker stored with another status
        self.raw("run-a", 3, status="unknown_schema")
        self.raw("run-a", 4, status="undecodable")
        self.raw("run-a", 5, status="reset_clear")
        self.raw("run-a", 6, topic="spBv1.0/enterprise-a/NBIRTH/site-a/sim-1")
        self.raw("run-a", 7, topic="scms/v1/enterprise-a/site-a/tos/site/created")
        self.raw("run-a", 8, topic="prefix/scms/v2/enterprise-a")
        self.raw("run-a", 9, micro=500000, retained=True)
        self.raw("run-a", 10)
        self.clear("only-cleared", 20)
        self.raw("only-invalid", 21, status="undecodable")
        self.raw("only-invalid", 0, topic="spBv1.0/x")
        self.raw("", 0)
        self.raw("spark-only", 0, topic="spBv1.0/x")

        data = self.data(reset_epoch="run-a")
        self.assertEqual(data["reset_epoch_first_message_at"], z(9))
        self.assertEqual(data["epoch_runs"], [
            {"reset_epoch": "run-a", "first_message_at": z(9)},
            {"reset_epoch": "only-invalid", "first_message_at": None},
            {"reset_epoch": "only-cleared", "first_message_at": None},
        ])
        for epoch in ("only-cleared", "only-invalid"):
            self.assertIsNone(self.data(reset_epoch=epoch)["reset_epoch_first_message_at"])
        self.assertIsNone(self.data(reset_epoch="spark-only")["reset_epoch_first_message_at"])

    def test_no_data_returns_null(self):
        data = self.data()
        self.assertEqual(data, {
            "reset_epoch": "",
            "epochs": [],
            "visits": [],
            "reason": "no_data",
            "reset_epoch_first_message_at": None,
            "epoch_runs": [],
        })

    def test_unknown_epoch_returns_null_and_keeps_run_list(self):
        self.raw("run-a", 5)
        self.event("events-only", 2, visit=3)
        self.raw("spark-only", 1, topic="spBv1.0/x")
        self.raw("", 0)
        for unknown in ("missing-run", "events-only", "spark-only"):
            with self.subTest(unknown=unknown):
                data = self.data(reset_epoch=unknown)
                self.assertEqual(data["reset_epoch"], unknown)
                self.assertEqual(data["epochs"], ["run-a"])
                self.assertIn("reset_epoch_first_message_at", data)
                self.assertIsNone(data["reset_epoch_first_message_at"])
                self.assertEqual(data["epoch_runs"], [
                    {"reset_epoch": "run-a", "first_message_at": z(5)},
                ])

    def test_legacy_event_fallback_returns_null(self):
        self.event("20300101T000000Z-legacy", 5, visit=1)
        self.event("custom-legacy", 2)
        self.raw("custom-legacy", 1, topic="spBv1.0/x")
        for params, selected in (({}, "20300101T000000Z-legacy"),
                                 ({"reset_epoch": "custom-legacy"}, "custom-legacy"),
                                 ({"reset_epoch": "missing-run"}, "missing-run")):
            with self.subTest(params=params):
                data = self.data(**params)
                self.assertEqual(data["reset_epoch"], selected)
                self.assertEqual(data["epochs"], ["20300101T000000Z-legacy", "custom-legacy"])
                self.assertIn("reset_epoch_first_message_at", data)
                self.assertIsNone(data["reset_epoch_first_message_at"])
                self.assertEqual(data["epoch_runs"], [
                    {"reset_epoch": "20300101T000000Z-legacy", "first_message_at": None},
                    {"reset_epoch": "custom-legacy", "first_message_at": None},
                ])

    def test_orders_by_first_message_descending_nulls_last_ties_by_epochs(self):
        # epochs is ordered by the latest message, which differs from first-message order.
        self.raw("a-first", 5)
        self.raw("a-first", 90)
        self.clear("null-b", 80)
        self.raw("tie-z", 30, micro=100000)
        self.raw("tie-z", 70)
        self.raw("newest", 40)
        self.raw("newest", 60)
        self.clear("null-a", 55)
        self.raw("tie-a", 30, micro=800000)
        self.raw("tie-a", 50)
        self.raw("tie-exact", 30, micro=100000)

        data = self.data()
        original = ["a-first", "null-b", "tie-z", "newest", "null-a", "tie-a", "tie-exact"]
        self.assertEqual(data["epochs"], original)
        self.assertEqual(data["reset_epoch"], "a-first")
        self.assertEqual(data["reset_epoch_first_message_at"], z(5))
        expected = [
            {"reset_epoch": "newest", "first_message_at": z(40)},
            {"reset_epoch": "tie-z", "first_message_at": z(30)},
            {"reset_epoch": "tie-a", "first_message_at": z(30)},
            {"reset_epoch": "tie-exact", "first_message_at": z(30)},
            {"reset_epoch": "a-first", "first_message_at": z(5)},
            {"reset_epoch": "null-b", "first_message_at": None},
            {"reset_epoch": "null-a", "first_message_at": None},
        ]
        self.assertEqual(data["epoch_runs"], expected)
        selected = self.data(reset_epoch="null-a")
        self.assertEqual(selected["epochs"], original)
        self.assertEqual(selected["epoch_runs"], expected)
        self.assertIsNone(selected["reset_epoch_first_message_at"])

        # Reverse one tie: tie order must follow epochs, not epoch names.
        with patch.object(analytics_kpis, "_resolve_epoch",
                          return_value=("a-first", list(reversed(original)))):
            payload, _ = query_visits_list(self.conn)
        self.assertEqual(
            [r["reset_epoch"] for r in payload["epoch_runs"]],
            ["newest", "tie-exact", "tie-a", "tie-z", "a-first", "null-a", "null-b"],
        )

    def test_etag_changes_when_first_message_fields_change(self):
        self.raw("old", 10)
        self.raw("old", 20)
        self.raw("current", 30)
        self.raw("current", 40)
        first = self.get()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(self.get(etag=first["ETag"]).status_code, 304)

        # Change only another run's first message; the selected value stays the same.
        self.execute(
            "UPDATE uns_raw SET received_at = ? WHERE reset_epoch = ? AND received_at = ?",
            [at(11), "old", at(10)],
        )
        second = self.get(etag=first["ETag"])
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(second["ETag"], first["ETag"])
        self.assertEqual(second.json()["reset_epoch_first_message_at"], z(30))
        self.assertEqual(second.json()["epochs"], first.json()["epochs"])

        self.execute(
            "UPDATE uns_raw SET received_at = ? WHERE reset_epoch = ? AND received_at = ?",
            [at(31), "current", at(30)],
        )
        third = self.get(etag=second["ETag"])
        self.assertEqual(third.status_code, 200)
        self.assertNotEqual(third["ETag"], second["ETag"])
        self.assertEqual(third.json()["reset_epoch_first_message_at"], z(31))
        self.assertEqual(third["ETag"], analytics_kpis._compute_etag(third.json()))
        self.assertEqual(self.get(etag=third["ETag"]).status_code, 304)

    def test_uses_one_grouped_query_for_all_epochs(self):
        counts = []
        for n in (1, 5):
            self.execute("DELETE FROM uns_raw", [])
            for i in range(n):
                self.raw(f"run-{i}", i + 1)
                self.raw(f"run-{i}", i + 20)
            conn = _RecordingConn(self.conn)
            payload, _ = query_visits_list(conn)
            self.assertEqual(len(payload["epoch_runs"]), n)
            added = [
                sql for sql in conn.log
                if "from uns_raw" in sql and "max(received_at)" not in sql
            ]
            self.assertEqual(len(added), 1)
            self.assertIn("min(received_at)", added[0])
            self.assertIn("group by reset_epoch", added[0])
            counts.append(len(conn.log))
        self.assertEqual(counts[0], counts[1])
