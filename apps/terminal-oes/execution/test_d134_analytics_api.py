"""Tests for D-134 Slice 2 Analytics / KPIs API endpoints and Historian SQL."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse

import psycopg

from execution.services.analytics_kpis import (
    HistorianUnavailableError,
    open_historian_connection,
    compute_visit_kpis,
    query_visit_timeline_payload,
    query_visits_list,
)
from execution.services.oee_ideal_cycle import (
    ACTUAL_BASIS,
    FALLBACK_IDEAL_S,
    FALLBACK_POLICY,
    K8_DEFINITION_TEXT,
    SPEED_BASIS,
    format_fallback_warning_text,
)

EPOCH = "20261223T090000Z-aaaa1111"
EPOCH_OLD = "20261222T090000Z-00001111"
SITE_INFO = {"id": "0b0b0b0b-0000-4000-8000-000000000002", "code": "site-a", "source_location_id": 1}
ENT_INFO = {"id": "0a0a0a0a-0000-4000-8000-000000000001", "code": "enterprise-a"}
TERM_INFO = {"id": 1, "code": "site-a"}

HISTORIAN_TEST_DDL = """
CREATE TABLE uns_raw (
  received_at       timestamptz NOT NULL,
  reset_epoch       text        NOT NULL,
  topic             text        NOT NULL,
  schema            text,
  dedup_key         text        NOT NULL,
  session_id        text,
  payload_bytes     bytea       NOT NULL,
  payload           jsonb,
  retained          boolean     NOT NULL,
  validation_status text        NOT NULL
);
CREATE TABLE uns_event (
  occurred_at        timestamptz NOT NULL,
  reset_epoch        text        NOT NULL,
  event_id           uuid        NOT NULL,
  schema             text        NOT NULL,
  topic              text        NOT NULL,
  enterprise_code    text,
  site_code          text,
  order_id           bigint,
  leg_id             bigint,
  che_id             bigint,
  container_visit_id bigint,
  carrier_visit_ids  bigint[],
  entity_type        text,
  entity_id          bigint,
  revision           integer,
  event_name         text,
  sim_time_ms        bigint,
  correlation_id     text,
  causation_id       text,
  payload            jsonb       NOT NULL
);
CREATE TABLE che_state_transition (
  occurred_at        timestamptz NOT NULL,
  reset_epoch        text        NOT NULL,
  event_id           uuid        NOT NULL,
  che_id             bigint      NOT NULL,
  che_name           text,
  work_state         text        NOT NULL,
  prev_work_state    text,
  sim_time_ms        bigint,
  sim_event_seq      bigint,
  result_id          uuid,
  command_id         uuid,
  session_id         text,
  order_id           bigint,
  leg_id             bigint,
  container_visit_id bigint,
  payload            jsonb       NOT NULL
);
"""


def _uid(n: int) -> str:
    return str(uuid.UUID(int=n))


def _ts(sec: int) -> datetime:
    return datetime(2026, 12, 23, 9, 0, sec % 60, tzinfo=timezone.utc)


def _insert_raw(cur, *, epoch=EPOCH, topic="scms/v2/enterprise-a/site-a/tos/carrier-visits/1/status-changed",
                schema="scms.visit.status_changed.v1", dedup_key=None, session_id=None,
                payload=None, sec=0):
    cur.execute(
        """
        INSERT INTO uns_raw
          (received_at, reset_epoch, topic, schema, dedup_key, session_id, payload_bytes, payload, retained, validation_status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, false, 'ok')
        """,
        (
            _ts(sec),
            epoch,
            topic,
            schema,
            dedup_key or str(uuid.uuid4()),
            session_id,
            b"{}",
            json.dumps(payload or {}),
        ),
    )


def _insert_event(cur, *, epoch=EPOCH, event_id=None, schema, topic="scms/v2/t",
                  site_code="site-a", order_id=None, leg_id=None, che_id=None,
                  container_visit_id=None, carrier_visit_ids=None,
                  entity_type=None, entity_id=None, revision=None,
                  event_name=None, sim_time_ms=None, payload=None, sec=0):
    cur.execute(
        """
        INSERT INTO uns_event
          (occurred_at, reset_epoch, event_id, schema, topic, enterprise_code, site_code,
           order_id, leg_id, che_id, container_visit_id, carrier_visit_ids,
           entity_type, entity_id, revision, event_name, sim_time_ms, payload)
        VALUES (%s, %s, %s, %s, %s, 'enterprise-a', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        """,
        (
            _ts(sec), epoch, event_id or str(uuid.uuid4()), schema, topic, site_code,
            order_id, leg_id, che_id, container_visit_id, carrier_visit_ids,
            entity_type, entity_id, revision, event_name, sim_time_ms,
            json.dumps(payload or {}),
        ),
    )


def _insert_che_state(cur, *, epoch=EPOCH, che_id, che_name, work_state, prev_work_state="idle",
                      sim_time_ms, seq=1, session_id="sess-1", order_id=None, leg_id=None,
                      container_visit_id=None, payload=None, sec=0):
    cur.execute(
        """
        INSERT INTO che_state_transition
          (occurred_at, reset_epoch, event_id, che_id, che_name, work_state, prev_work_state,
           sim_time_ms, sim_event_seq, result_id, command_id, session_id,
           order_id, leg_id, container_visit_id, payload)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        """,
        (
            _ts(sec), epoch, str(uuid.uuid4()), che_id, che_name, work_state, prev_work_state,
            sim_time_ms, seq, str(uuid.uuid4()), str(uuid.uuid4()), session_id,
            order_id, leg_id, container_visit_id, json.dumps(payload or {}),
        ),
    )


class _DummyConn:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class AnalyticsApiAuthAndValidationTests(TestCase):
    """Auth, HTTP method, 400, 404, 503, and ETag/304 behavior on all 3 endpoints."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="ops", password="pw")

    def test_unauthenticated_redirects_to_login(self):
        for url in (
            "/analytics/api/visits.json",
            "/analytics/api/kpis.json?carrier_visit=1",
            "/analytics/api/visits/1/timeline.json",
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302, url)
            self.assertIn("/login/", resp["Location"])

    def test_post_not_allowed(self):
        self.client.force_login(self.user)
        for url in (
            "/analytics/api/visits.json",
            "/analytics/api/kpis.json?carrier_visit=1",
            "/analytics/api/visits/1/timeline.json",
        ):
            resp = self.client.post(url)
            self.assertEqual(resp.status_code, 405, url)

    def test_historian_unavailable_returns_503_when_url_unset(self):
        self.client.force_login(self.user)
        with override_settings(HISTORIAN_DATABASE_URL=""):
            for url in (
                "/analytics/api/visits.json",
                "/analytics/api/kpis.json?carrier_visit=1",
                "/analytics/api/visits/1/timeline.json",
            ):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 503, url)
                self.assertEqual(resp.json()["reason"], "historian_unavailable")

    def test_historian_connection_error_returns_503(self):
        self.client.force_login(self.user)
        with patch(
            "execution.analytics_views.open_historian_connection",
            side_effect=HistorianUnavailableError("db down"),
        ):
            resp = self.client.get("/analytics/api/visits.json")
            self.assertEqual(resp.status_code, 503)
            self.assertEqual(resp.json()["reason"], "historian_unavailable")

    def test_kpis_bad_query_params_return_400(self):
        self.client.force_login(self.user)
        for qs in ("", "?carrier_visit=abc", "?carrier_visit=0", "?carrier_visit=-3",
                   "?carrier_visit=1&reset_epoch=bad%20epoch!"):
            resp = self.client.get(f"/analytics/api/kpis.json{qs}")
            self.assertEqual(resp.status_code, 400, qs)

    def test_visits_bad_reset_epoch_returns_400(self):
        self.client.force_login(self.user)
        resp = self.client.get("/analytics/api/visits.json?reset_epoch=../evil")
        self.assertEqual(resp.status_code, 400)

    def test_timeline_zero_visit_returns_400(self):
        self.client.force_login(self.user)
        resp = self.client.get("/analytics/api/visits/0/timeline.json")
        self.assertEqual(resp.status_code, 400)

    def test_unknown_visit_returns_404(self):
        self.client.force_login(self.user)
        with patch("execution.analytics_views.open_historian_connection", return_value=_DummyConn()):
            with patch("execution.analytics_views.compute_visit_kpis", return_value=None):
                resp = self.client.get("/analytics/api/kpis.json?carrier_visit=999")
                self.assertEqual(resp.status_code, 404)
            with patch("execution.analytics_views.query_visit_timeline_payload", return_value=None):
                resp2 = self.client.get("/analytics/api/visits/999/timeline.json")
                self.assertEqual(resp2.status_code, 404)

    def test_etag_and_304_not_modified(self):
        self.client.force_login(self.user)
        sample = {"reset_epoch": EPOCH, "epochs": [EPOCH], "visits": []}
        with patch("execution.analytics_views.open_historian_connection", return_value=_DummyConn()):
            with patch("execution.analytics_views.query_visits_list", return_value=(sample, '"abc123"')):
                r1 = self.client.get("/analytics/api/visits.json")
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1["ETag"], '"abc123"')
                self.assertEqual(r1["Cache-Control"], "private, no-cache")
                r2 = self.client.get("/analytics/api/visits.json", HTTP_IF_NONE_MATCH='"abc123"')
                self.assertEqual(r2.status_code, 304)
                self.assertEqual(r2["ETag"], '"abc123"')

    def test_open_historian_connection_sets_readonly_and_statement_timeout(self):
        with override_settings(
            HISTORIAN_DATABASE_URL="postgresql://reader:pw@127.0.0.1:5432/hist",
            HISTORIAN_CONNECT_TIMEOUT_SECONDS=4,
            HISTORIAN_STATEMENT_TIMEOUT_MS=7500,
        ):
            with patch("execution.services.analytics_kpis.psycopg.connect") as mock_connect:
                open_historian_connection()
                mock_connect.assert_called_once()
                kwargs = mock_connect.call_args.kwargs
                self.assertTrue(kwargs["autocommit"])
                self.assertEqual(kwargs["connect_timeout"], 4)
                self.assertIn("default_transaction_read_only=on", kwargs["options"])
                self.assertIn("statement_timeout=7500", kwargs["options"])

    def test_url_names_resolve_to_exact_spec_paths(self):
        self.assertEqual(reverse("analytics-visits"), "/analytics/api/visits.json")
        self.assertEqual(reverse("analytics-kpis"), "/analytics/api/kpis.json")
        self.assertEqual(
            reverse("analytics-visit-timeline", args=[42]),
            "/analytics/api/visits/42/timeline.json",
        )


@skipUnlessDBFeature("has_select_for_update")
class AnalyticsHistorianPostgresIntegrationTests(TestCase):
    """End-to-end SQL tests against real PostgreSQL 17 Historian schema."""

    def setUp(self):
        self.schema_name = f"hist_kpi_test_{uuid.uuid4().hex[:12]}"
        with connection.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{self.schema_name}"')
            cur.execute(f'SET LOCAL search_path TO "{self.schema_name}", public')
            cur.execute(HISTORIAN_TEST_DDL)
        self.user = get_user_model().objects.create_user(username="ops_pg", password="pw")

    def _seed_full_visit(self, cur, *, timing_profile="realistic"):
        # Older epoch row to confirm epoch isolation
        _insert_raw(cur, epoch=EPOCH_OLD, sec=1)
        _insert_event(
            cur,
            epoch=EPOCH_OLD,
            schema="scms.visit.status_changed.v1",
            entity_type="carrier_visit",
            entity_id=77,
            revision=1,
            event_name="Arrived",
            payload={"data": {"entity_code": "VOLD"}},
            sec=1,
        )

        # Active epoch NBIRTH with Sim/Timing/Profile
        _insert_raw(
            cur,
            epoch=EPOCH,
            topic="spBv1.0/enterprise-a/NBIRTH/site-a/sim-1",
            schema="sparkplug.NBIRTH",
            session_id="sess-1",
            payload={
                "metrics_by_name": {
                    "Sim/Timing/Profile": timing_profile,
                    "Sim/Timing/Representative": timing_profile == "realistic",
                }
            },
            sec=2,
        )
        _insert_raw(cur, epoch=EPOCH, sec=3)

        # Carrier visit 1 arrived -> In Operation
        _insert_event(
            cur, schema="scms.visit.status_changed.v1",
            entity_type="carrier_visit", entity_id=1, revision=1,
            event_name="Arrived", sim_time_ms=0,
            payload={"data": {"entity_code": "V001", "to_status": "Arrived"}},
            sec=3,
        )
        _insert_event(
            cur, schema="scms.visit.status_changed.v1",
            entity_type="carrier_visit", entity_id=1, revision=2,
            event_name="In Operation", sim_time_ms=5000,
            payload={"data": {"entity_code": "V001", "to_status": "In Operation"}},
            sec=4,
        )
        # Container visit 101, 102, 103
        for cv_id in (101, 102, 103):
            _insert_event(
                cur, schema="scms.visit.status_changed.v1",
                entity_type="container_visit", entity_id=cv_id,
                container_visit_id=cv_id, revision=1,
                event_name="OnEquipment", sim_time_ms=10000,
                payload={"data": {"container_visit": {"ib_carrier": {"id": 1, "name": "V001"}}}},
                sec=5,
            )

        # Order 1: QC move with FULL geometry (Q1) + 20 s truck wait attributed to TT03
        _insert_event(
            cur, schema="scms.order.released.v1",
            order_id=1, container_visit_id=101, carrier_visit_ids=[1],
            event_name="released", sim_time_ms=10000,
            payload={
                "data": {
                    "order": {
                        "id": 1,
                        "carrier_visit_ids": [1],
                        "move_context": {
                            "crane_type": "QC",
                            "move_type": "discharge",
                            "pick_height_m": 18.1,
                            "set_down_height_m": 4.1,
                            "trolley_distance_m": 45.0,
                            "obstacle_height_m": 18.1,
                            "approach_distance_m": 45.0,
                            "below_deck": False,
                        },
                    },
                    "legs": [{"id": 1010, "sequence": 1, "leg_kind": "QC_DISCHARGE"}],
                }
            },
            sec=6,
        )
        _insert_event(
            cur, schema="scms.execution.event.v1",
            order_id=1, leg_id=1010, che_id=17, container_visit_id=101,
            event_name="leg_started", sim_time_ms=10000,
            payload={"data": {"che_name": "QC01", "event": "leg_started"}},
            sec=7,
        )
        _insert_event(
            cur, schema="scms.execution.event.v1",
            order_id=1, leg_id=1010, che_id=17, container_visit_id=101,
            event_name="container_picked_up", sim_time_ms=40000,
            payload={"data": {"che_name": "QC01", "event": "container_picked_up"}},
            sec=8,
        )
        _insert_event(
            cur, schema="scms.execution.event.v1",
            order_id=1, leg_id=1010, che_id=17, container_visit_id=101,
            event_name="leg_completed", sim_time_ms=110000,  # T_actual = 100 s (incl 20 s wait!)
            payload={"data": {"che_name": "QC01", "event": "leg_completed"}},
            sec=9,
        )
        # QC01 state transitions incl. 20 s waiting_for_tt after pick (before_set_down)
        _insert_che_state(cur, che_id=17, che_name="QC01", work_state="commanded",
                          prev_work_state="idle", sim_time_ms=10000, seq=1, order_id=1, leg_id=1010, container_visit_id=101)
        _insert_che_state(cur, che_id=17, che_name="QC01", work_state="waiting_for_tt",
                          prev_work_state="holding", sim_time_ms=50000, seq=2, order_id=1, leg_id=1010, container_visit_id=101)
        _insert_che_state(cur, che_id=17, che_name="QC01", work_state="holding",
                          prev_work_state="waiting_for_tt", sim_time_ms=70000, seq=3, order_id=1, leg_id=1010, container_visit_id=101)
        _insert_che_state(cur, che_id=17, che_name="QC01", work_state="idle",
                          prev_work_state="holding", sim_time_ms=110000, seq=4, order_id=1, leg_id=1010, container_visit_id=101)

        # TT03 assigned to Order 1 (driving_to_source during QC01 wait -> tt_not_arrived)
        _insert_event(
            cur, schema="scms.execution.event.v1",
            order_id=1, leg_id=1020, che_id=31, container_visit_id=101,
            event_name="leg_started", sim_time_ms=20000,
            payload={"data": {"che_name": "TT03", "event": "leg_started"}},
            sec=10,
        )
        _insert_event(
            cur, schema="scms.execution.event.v1",
            order_id=1, leg_id=1020, che_id=31, container_visit_id=101,
            event_name="container_transferred", sim_time_ms=160000,  # H2 - started = 140 s
            payload={"data": {"che_name": "TT03", "event": "container_transferred", "to_che_name": "RTG01"}},
            sec=11,
        )
        _insert_che_state(cur, che_id=31, che_name="TT03", work_state="idle",
                          prev_work_state="idle", sim_time_ms=0, seq=1, order_id=None)
        _insert_che_state(cur, che_id=31, che_name="TT03", work_state="driving_to_source",
                          prev_work_state="idle", sim_time_ms=20000, seq=2, order_id=1, leg_id=1020, container_visit_id=101)
        _insert_che_state(cur, che_id=31, che_name="TT03", work_state="at_source_waiting",
                          prev_work_state="driving_to_source", sim_time_ms=70000, seq=3, order_id=1, leg_id=1020, container_visit_id=101)
        _insert_che_state(cur, che_id=31, che_name="TT03", work_state="driving_to_destination",
                          prev_work_state="at_source_waiting", sim_time_ms=90000, seq=4, order_id=1, leg_id=1020, container_visit_id=101)
        _insert_che_state(cur, che_id=31, che_name="TT03", work_state="at_destination_waiting",
                          prev_work_state="driving_to_destination", sim_time_ms=140000, seq=5, order_id=1, leg_id=1020, container_visit_id=101)
        _insert_che_state(cur, che_id=31, che_name="TT03", work_state="idle",
                          prev_work_state="at_destination_waiting", sim_time_ms=160000, seq=6, order_id=None)
        # Tail idle span (160s -> 200s = 40 s)
        _insert_che_state(cur, che_id=31, che_name="TT03", work_state="driving_to_source",
                          prev_work_state="idle", sim_time_ms=200000, seq=7, order_id=None)

        # Order 2: QC move with MISSING geometry -> 60 s fallback + warning, fast actual (50 s -> P=1.20 > 1.10!)
        _insert_event(
            cur, schema="scms.order.released.v1",
            order_id=2, container_visit_id=102, carrier_visit_ids=[1],
            event_name="released", sim_time_ms=120000,
            payload={"data": {"order": {"id": 2, "carrier_visit_ids": [1]},
                              "legs": [{"id": 2010, "sequence": 1, "leg_kind": "QC_DISCHARGE"}]}},
            sec=12,
        )
        _insert_event(
            cur, schema="scms.execution.event.v1",
            order_id=2, leg_id=2010, che_id=17, container_visit_id=102,
            event_name="leg_started", sim_time_ms=120000,
            payload={"data": {"che_name": "QC01", "event": "leg_started"}},
            sec=13,
        )
        _insert_event(
            cur, schema="scms.execution.event.v1",
            order_id=2, leg_id=2010, che_id=17, container_visit_id=102,
            event_name="leg_completed", sim_time_ms=170000,  # 50 s -> 60/50 = 1.20
            payload={"data": {"che_name": "QC01", "event": "leg_completed"}},
            sec=14,
        )

        # Order 3: Skipped step (D-056) -> excluded from P, counted in excluded_count
        _insert_event(
            cur, schema="scms.order.released.v1",
            order_id=3, container_visit_id=103, carrier_visit_ids=[1],
            event_name="released", sim_time_ms=180000,
            payload={"data": {"order": {"id": 3, "carrier_visit_ids": [1]},
                              "legs": [{"id": 3010, "sequence": 1, "leg_kind": "QC_DISCHARGE"}]}},
            sec=15,
        )
        _insert_event(
            cur, schema="scms.execution.event.v1",
            order_id=3, leg_id=3010, che_id=17, container_visit_id=103,
            event_name="leg_started", sim_time_ms=180000,
            payload={"data": {"che_name": "QC01", "event": "leg_started"}},
            sec=16,
        )
        _insert_event(
            cur, schema="scms.execution.event.v1",
            order_id=3, leg_id=3010, che_id=17, container_visit_id=103,
            event_name="step_skipped", sim_time_ms=190000,
            payload={"data": {"che_name": "QC01", "event": "step_skipped", "skipped_step": "qc_cycle"}},
            sec=17,
        )

        # Box 101 in yard at sim_time_ms=160000 (dwell so far at max=200000 is 40 s)
        _insert_event(
            cur, schema="scms.visit.status_changed.v1",
            entity_type="container_visit", entity_id=101,
            container_visit_id=101, revision=2,
            event_name="InYard", sim_time_ms=160000,
            payload={"data": {"container_visit": {"ib_carrier": {"id": 1, "name": "V001"}}}},
            sec=18,
        )

    def test_visits_list_isolates_epochs_and_returns_labels(self):
        with connection.cursor() as cur:
            self._seed_full_visit(cur)
        payload, etag = query_visits_list(connection)
        self.assertEqual(payload["reset_epoch"], EPOCH)
        self.assertEqual(payload["epochs"], [EPOCH, EPOCH_OLD])
        self.assertEqual(len(payload["visits"]), 1)
        v = payload["visits"][0]
        self.assertEqual(v["carrier_visit_id"], 1)
        self.assertEqual(v["label"], "V001")
        self.assertEqual(v["site_code"], "site-a")
        self.assertEqual(v["last_status"], "In Operation")
        self.assertTrue(etag.startswith('"'))

    def test_kpis_contract_fields_d140_1b_2a_3a_4a(self):
        with connection.cursor() as cur:
            self._seed_full_visit(cur)
        payload, etag = compute_visit_kpis(connection, 1)
        self.assertIsNotNone(payload)
        self.assertTrue(etag.startswith('"'))

        # Meta
        self.assertEqual(payload["meta"]["reset_epoch"], EPOCH)
        self.assertEqual(payload["meta"]["carrier_visit_id"], 1)
        self.assertEqual(payload["meta"]["timing_profile"], "realistic")
        self.assertTrue(payload["meta"]["representative"])

        # QC OEE locked contract fields
        qc = payload["qc_oee"]
        self.assertEqual(qc["actual_basis"], ACTUAL_BASIS)
        self.assertEqual(qc["speed_basis"], SPEED_BASIS)
        self.assertEqual(qc["fallback_ideal_s"], FALLBACK_IDEAL_S)
        self.assertEqual(qc["fallback_policy"], FALLBACK_POLICY)
        self.assertEqual(qc["availability"], "not_yet_measured")
        self.assertEqual(qc["quality"], "not_yet_measured")
        self.assertEqual(qc["definition"], K8_DEFINITION_TEXT)
        self.assertEqual(qc["ideal_label"], "Ideal (per move)")

        # 2 scored QC moves (Order 1 computed Q1, Order 2 fallback 60s), 1 excluded (Order 3 skipped)
        self.assertEqual(qc["moves"], 2)
        self.assertEqual(qc["excluded_count"], 1)
        self.assertEqual(qc["fallback_count"], 1)
        self.assertTrue(qc["fallback_warning"])
        self.assertEqual(qc["fallback_warning_text"], format_fallback_warning_text(1))
        self.assertEqual(qc["above_standard_count"], 1)
        self.assertIsNotNone(qc["above_standard_warning"])

        # Roll-up P = sum(T_ideal) / sum(T_actual) (NOT average of per-move P!)
        self.assertAlmostEqual(qc["sum_actual_s"], 150.0, places=1)
        expected_p = round(qc["sum_ideal_s"] / qc["sum_actual_s"], 4)
        self.assertEqual(qc["performance"], expected_p)
        self.assertEqual(qc["value"], expected_p)
        self.assertAlmostEqual(qc["cycle_s"], 75.0, places=1)
        self.assertAlmostEqual(qc["implied_moves_per_h"], 48.0, places=1)

        # D-140 1B: waits stay in T_actual, summed in wait_s, attributed to TT03
        self.assertAlmostEqual(qc["wait_s"], 20.0, places=1)
        self.assertEqual(qc["wait_attribution_source"], "events")
        self.assertEqual(len(qc["wait_by_cause"]), 1)
        cause = qc["wait_by_cause"][0]
        self.assertEqual(cause["wait_cause_che"], "TT03")
        self.assertEqual(cause["wait_cause_kind"], "tt_not_arrived")
        self.assertAlmostEqual(cause["wait_s"], 20.0, places=1)
        self.assertEqual(cause["moves"], 1)
        # Sum of wait_by_cause equals qc.wait_s
        self.assertAlmostEqual(sum(c["wait_s"] for c in qc["wait_by_cause"]), qc["wait_s"], places=2)

        # Per-move rows
        by_order = {m["order_id"]: m for m in payload["qc_moves"]}
        m1 = by_order[1]
        self.assertEqual(m1["ideal_source"], "computed")
        self.assertFalse(m1["fallback_warning"])
        self.assertAlmostEqual(m1["t_actual_s"], 100.0, places=1)
        self.assertAlmostEqual(m1["wait_s"], 20.0, places=1)
        self.assertEqual(m1["wait_cause_che"], "TT03")
        self.assertEqual(m1["wait_cause_kind"], "tt_not_arrived")
        self.assertEqual(m1["wait_phase"], "before_set_down")
        self.assertAlmostEqual(m1["crane_controlled_s"], 80.0, places=1)
        self.assertGreater(len(m1["segments"]), 0)

        m2 = by_order[2]
        self.assertEqual(m2["ideal_source"], "fallback")
        self.assertEqual(m2["t_ideal_s"], 60.0)
        self.assertTrue(m2["fallback_warning"])
        self.assertAlmostEqual(m2["p"], 1.20, places=4)
        self.assertTrue(m2["above_standard"])

        m3 = by_order[3]
        self.assertTrue(m3["excluded"])
        self.assertEqual(m3["excluded_reason"], "step_skipped")

        # TT buckets B0..B7 + tail_idle_s
        bucket_map = {b["code"]: b for b in payload["tt_buckets"]}
        self.assertEqual(set(bucket_map.keys()), {"B0", "B1", "B2", "B3", "B4", "B5", "B6", "B7"})
        self.assertFalse(bucket_map["B1"]["measured"])
        self.assertEqual(bucket_map["B1"]["seconds"], 0)
        self.assertFalse(bucket_map["B2"]["measured"])
        self.assertEqual(bucket_map["B2"]["seconds"], 0)
        self.assertAlmostEqual(bucket_map["B3"]["seconds"], 20.0, places=1)  # idle before order 1
        self.assertAlmostEqual(bucket_map["B4"]["seconds"], 50.0, places=1)
        self.assertAlmostEqual(bucket_map["B5"]["seconds"], 20.0, places=1)
        self.assertAlmostEqual(bucket_map["B6"]["seconds"], 50.0, places=1)
        self.assertAlmostEqual(bucket_map["B7"]["seconds"], 20.0, places=1)
        self.assertAlmostEqual(payload["tail_idle_s"], 40.0, places=1)

        # TT Net Cycle Time = H2 - started = 140 s; gross = 20 + 140 = 160 s
        self.assertEqual(len(payload["tt_jobs"]), 1)
        tj = payload["tt_jobs"][0]
        self.assertEqual(tj["tt"], "TT03")
        self.assertAlmostEqual(tj["idle_before_s"], 20.0, places=1)
        self.assertAlmostEqual(tj["net_cycle_s"], 140.0, places=1)
        self.assertAlmostEqual(tj["gross_cycle_s"], 160.0, places=1)
        self.assertEqual(payload["tt_oee"]["net_cycle_label"], "TT Net Cycle Time")
        # U = 140 / (140 + 20) = 0.875
        self.assertAlmostEqual(payload["tt_oee"]["u"], 140.0 / 160.0, places=4)
        self.assertIsNone(payload["tt_oee"]["pc"])
        self.assertEqual(payload["tt_oee"]["availability"], "not_yet_measured")
        self.assertEqual(payload["tt_oee"]["quality"], "not_yet_measured")

        # Companions (D-140 4A rates + reserved telemetry slot null)
        comp = payload["companions"]
        self.assertIsNone(comp["telemetry"])
        self.assertEqual(comp["tt_fuel_rates_realistic"]["driving_lph"], 3.5)
        self.assertEqual(comp["tt_fuel_rates_realistic"]["stationary_lph"], 1.8)
        self.assertEqual(comp["scripted_truck_turn_time_label"], "scripted truck")
        # Scoped to Visit 1 max sim_time_ms (190000 ms), not the order_id=None sentinel at 200000 ms.
        self.assertEqual(payload["meta"]["period"]["end_sim_ms"], 190000)
        self.assertAlmostEqual(comp["dwell_so_far_s"], 30.0, places=1)

    def test_fast_profile_is_labelled_and_not_scored(self):
        with connection.cursor() as cur:
            self._seed_full_visit(cur, timing_profile="fast")
        payload, _ = compute_visit_kpis(connection, 1)
        self.assertEqual(payload["meta"]["timing_profile"], "fast")
        self.assertFalse(payload["meta"]["representative"])
        self.assertEqual(payload["meta"]["profile_label"], "fast profile, not representative")
        self.assertIsNone(payload["qc_oee"]["performance"])
        self.assertIsNone(payload["qc_oee"]["value"])
        self.assertEqual(payload["qc_oee"]["reason"], "fast_profile_not_representative")
        # Raw cycle stats remain visible
        self.assertEqual(payload["qc_oee"]["moves"], 2)
        self.assertAlmostEqual(payload["qc_oee"]["cycle_s"], 75.0, places=1)

    def test_unknown_visit_returns_none(self):
        with connection.cursor() as cur:
            self._seed_full_visit(cur)
        self.assertIsNone(compute_visit_kpis(connection, 999))
        self.assertIsNone(query_visit_timeline_payload(connection, 999))

    def test_visit_with_no_moves_returns_200_no_data_reason(self):
        with connection.cursor() as cur:
            _insert_raw(cur, epoch=EPOCH, sec=1)
            _insert_event(
                cur, schema="scms.visit.status_changed.v1",
                entity_type="carrier_visit", entity_id=5, revision=1,
                event_name="Arrived", sim_time_ms=0,
                payload={"data": {"entity_code": "V005"}},
                sec=2,
            )
        payload, _ = compute_visit_kpis(connection, 5)
        self.assertEqual(payload["reason"], "no_data")
        self.assertEqual(payload["qc_oee"]["moves"], 0)
        self.assertIsNone(payload["qc_oee"]["performance"])
        self.assertEqual(payload["qc_moves"], [])
        self.assertEqual(payload["tt_jobs"], [])

    def test_timeline_endpoint_returns_slice1_entries(self):
        with connection.cursor() as cur:
            self._seed_full_visit(cur)
        payload, etag = query_visit_timeline_payload(connection, 1)
        self.assertIsNotNone(payload)
        self.assertEqual(payload["reset_epoch"], EPOCH)
        self.assertEqual(payload["carrier_visit_id"], 1)
        kinds = {e["kind"] for e in payload["entries"]}
        self.assertEqual(kinds, {"visit_status", "order_released", "execution", "che_state"})
        self.assertTrue(etag.startswith('"'))
        # Verify HTTP view wiring end-to-end
        self.client.force_login(self.user)
        with patch("execution.analytics_views.open_historian_connection", return_value=_DummyConn()):
            with patch("execution.analytics_views.query_visit_timeline_payload", return_value=(payload, etag)):
                resp = self.client.get("/analytics/api/visits/1/timeline.json")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["carrier_visit_id"], 1)
                self.assertEqual(resp["ETag"], etag)

    def test_m1_multi_visit_shared_tt_and_cancelled_tt_no_leak_or_double_count(self):
        """M-1: Visit 10 must not include Visit 20 spans/tail idle or double-count cancelled Order 101."""
        with connection.cursor() as cur:
            _insert_raw(cur, epoch=EPOCH, sec=1)
            # Visit 10 & Visit 20
            for vid, code in ((10, "V010"), (20, "V020")):
                _insert_event(
                    cur, schema="scms.visit.status_changed.v1",
                    entity_type="carrier_visit", entity_id=vid, revision=1,
                    event_name="In Operation", sim_time_ms=0,
                    payload={"data": {"entity_code": code}}, sec=2,
                )
            # Box 1001 in Visit 10 enters yard at 120s
            _insert_event(
                cur, schema="scms.visit.status_changed.v1",
                entity_type="container_visit", entity_id=1001, container_visit_id=1001,
                revision=1, event_name="InYard", sim_time_ms=120000,
                payload={"data": {"container_visit": {"ib_carrier": {"id": 10, "name": "V010"}}}},
                sec=3,
            )
            # Visit 10 Order 100 (active): B4=10s, B5=10s, B6=20s (t=100..140s), no idle before
            _insert_event(
                cur, schema="scms.order.released.v1",
                order_id=100, container_visit_id=1001, carrier_visit_ids=[10],
                event_name="released", sim_time_ms=100000,
                payload={"data": {"order": {"id": 100, "carrier_visit_ids": [10]}, "legs": []}},
                sec=4,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=100, leg_id=1001, che_id=50, container_visit_id=1001,
                event_name="leg_started", sim_time_ms=100000,
                payload={"data": {"che_name": "TT-1", "event": "leg_started"}}, sec=5,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=100, leg_id=1001, che_id=50, container_visit_id=1001,
                event_name="container_transferred", sim_time_ms=140000,
                payload={"data": {"che_name": "TT-1", "event": "container_transferred"}}, sec=6,
            )
            # Visit 10 Order 101 (cancelled): 30s driving_to_source (t=140..170s) -> B0 ONLY
            _insert_event(
                cur, schema="scms.order.released.v1",
                order_id=101, container_visit_id=1002, carrier_visit_ids=[10],
                event_name="released", sim_time_ms=140000,
                payload={"data": {"order": {"id": 101, "carrier_visit_ids": [10]}, "legs": []}},
                sec=7,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=101, leg_id=1011, che_id=50, container_visit_id=1002,
                event_name="leg_started", sim_time_ms=140000,
                payload={"data": {"che_name": "TT-1", "event": "leg_started"}}, sec=8,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=101, leg_id=None, che_id=None, container_visit_id=1002,
                event_name="order_cancelled", sim_time_ms=170000,
                payload={"data": {"event": "order_cancelled"}}, sec=9,
            )
            # Visit 20 Order 200 sharing TT-1: driving_to_source 100s (t=500..600s) + tail idle 50s (t=600..650s)
            _insert_event(
                cur, schema="scms.order.released.v1",
                order_id=200, container_visit_id=2001, carrier_visit_ids=[20],
                event_name="released", sim_time_ms=500000,
                payload={"data": {"order": {"id": 200, "carrier_visit_ids": [20]}, "legs": []}},
                sec=10,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=200, leg_id=2001, che_id=50, container_visit_id=2001,
                event_name="leg_started", sim_time_ms=500000,
                payload={"data": {"che_name": "TT-1", "event": "leg_started"}}, sec=11,
            )
            # TT-1 spans across both visits
            _insert_che_state(cur, che_id=50, che_name="TT-1", work_state="driving_to_source",
                              sim_time_ms=100000, seq=1, order_id=100, leg_id=1001)
            _insert_che_state(cur, che_id=50, che_name="TT-1", work_state="at_source_waiting",
                              sim_time_ms=110000, seq=2, order_id=100, leg_id=1001)
            _insert_che_state(cur, che_id=50, che_name="TT-1", work_state="driving_to_destination",
                              sim_time_ms=120000, seq=3, order_id=100, leg_id=1001)
            _insert_che_state(cur, che_id=50, che_name="TT-1", work_state="driving_to_source",
                              sim_time_ms=140000, seq=4, order_id=101, leg_id=1011)
            _insert_che_state(cur, che_id=50, che_name="TT-1", work_state="idle",
                              sim_time_ms=170000, seq=5, order_id=None)
            _insert_che_state(cur, che_id=50, che_name="TT-1", work_state="driving_to_source",
                              sim_time_ms=500000, seq=6, order_id=200, leg_id=2001)
            _insert_che_state(cur, che_id=50, che_name="TT-1", work_state="idle",
                              sim_time_ms=600000, seq=7, order_id=None)
            _insert_che_state(cur, che_id=50, che_name="TT-1", work_state="driving_to_source",
                              sim_time_ms=650000, seq=8, order_id=None)

        payload, _ = compute_visit_kpis(connection, 10)
        bmap = {b["code"]: b["seconds"] for b in payload["tt_buckets"]}
        self.assertAlmostEqual(bmap["B0"], 30.0, places=1)
        self.assertAlmostEqual(bmap["B3"], 0.0, places=1)
        self.assertAlmostEqual(bmap["B4"], 10.0, places=1)
        self.assertAlmostEqual(bmap["B5"], 10.0, places=1)
        self.assertAlmostEqual(bmap["B6"], 20.0, places=1)
        self.assertAlmostEqual(bmap["B7"], 0.0, places=1)
        self.assertAlmostEqual(payload["tail_idle_s"], 0.0, places=1)
        self.assertAlmostEqual(payload["tt_oee"]["u"], 1.0, places=4)
        self.assertEqual(payload["tt_oee"]["excluded_count"], 1)
        # Period and dwell must stay bounded to Visit 10 (170000 ms), NOT Visit 20 (650000 ms).
        self.assertEqual(payload["meta"]["period"]["end_sim_ms"], 170000)
        self.assertAlmostEqual(payload["companions"]["dwell_so_far_s"], 50.0, places=1)

    def test_m1_order_level_cancelled_and_failed_plus_hatch_cover_exclusions(self):
        """QA m-1, M08, M09: order-level order_cancelled/order_failed (leg_id=None) and hatch_cover exclude legs."""
        with connection.cursor() as cur:
            _insert_raw(cur, epoch=EPOCH, sec=1)
            _insert_event(
                cur, schema="scms.visit.status_changed.v1",
                entity_type="carrier_visit", entity_id=30, revision=1,
                event_name="In Operation", sim_time_ms=0,
                payload={"data": {"entity_code": "V030"}}, sec=2,
            )
            # Order 301: order_cancelled at order level (leg_id=None)
            _insert_event(
                cur, schema="scms.order.released.v1",
                order_id=301, container_visit_id=3001, carrier_visit_ids=[30],
                event_name="released", sim_time_ms=10000,
                payload={"data": {"order": {"id": 301, "carrier_visit_ids": [30]},
                                  "legs": [{"id": 3011, "leg_kind": "QC_DISCHARGE"}]}},
                sec=3,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=301, leg_id=3011, che_id=17, container_visit_id=3001,
                event_name="leg_started", sim_time_ms=10000,
                payload={"data": {"che_name": "QC01", "event": "leg_started"}}, sec=4,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=301, leg_id=3011, che_id=17, container_visit_id=3001,
                event_name="leg_completed", sim_time_ms=80000,
                payload={"data": {"che_name": "QC01", "event": "leg_completed"}}, sec=5,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=301, leg_id=None, che_id=None, container_visit_id=3001,
                event_name="order_cancelled", sim_time_ms=85000,
                payload={"data": {"event": "order_cancelled"}}, sec=6,
            )
            # Order 302: order_failed at order level (leg_id=None) with BOTH QC and TT legs
            _insert_event(
                cur, schema="scms.order.released.v1",
                order_id=302, container_visit_id=3002, carrier_visit_ids=[30],
                event_name="released", sim_time_ms=90000,
                payload={"data": {"order": {"id": 302, "carrier_visit_ids": [30]},
                                  "legs": [{"id": 3021, "leg_kind": "QC_DISCHARGE"}]}},
                sec=7,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=302, leg_id=3021, che_id=17, container_visit_id=3002,
                event_name="leg_started", sim_time_ms=90000,
                payload={"data": {"che_name": "QC01", "event": "leg_started"}}, sec=8,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=302, leg_id=3021, che_id=17, container_visit_id=3002,
                event_name="leg_completed", sim_time_ms=150000,
                payload={"data": {"che_name": "QC01", "event": "leg_completed"}}, sec=9,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=302, leg_id=3022, che_id=31, container_visit_id=3002,
                event_name="leg_started", sim_time_ms=95000,
                payload={"data": {"che_name": "TT03", "event": "leg_started"}}, sec=10,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=302, leg_id=3022, che_id=31, container_visit_id=3002,
                event_name="container_transferred", sim_time_ms=160000,
                payload={"data": {"che_name": "TT03", "event": "container_transferred"}}, sec=11,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=302, leg_id=None, che_id=None, container_visit_id=3002,
                event_name="order_failed", sim_time_ms=165000,
                payload={"data": {"event": "order_failed"}}, sec=12,
            )
            # Order 303: hatch_cover QC move
            _insert_event(
                cur, schema="scms.order.released.v1",
                order_id=303, container_visit_id=3003, carrier_visit_ids=[30],
                event_name="released", sim_time_ms=170000,
                payload={"data": {"order": {"id": 303, "carrier_visit_ids": [30]},
                                  "legs": [{"id": 3031, "leg_kind": "QC_DISCHARGE"}]}},
                sec=13,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=303, leg_id=3031, che_id=17, container_visit_id=3003,
                event_name="leg_started", sim_time_ms=170000,
                payload={"data": {"che_name": "QC01", "event": "leg_started", "move_type": "hatch_cover"}},
                sec=14,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=303, leg_id=3031, che_id=17, container_visit_id=3003,
                event_name="leg_completed", sim_time_ms=220000,
                payload={"data": {"che_name": "QC01", "event": "leg_completed", "move_type": "hatch_cover"}},
                sec=15,
            )

        payload, _ = compute_visit_kpis(connection, 30)
        qc_by_order = {m["order_id"]: m for m in payload["qc_moves"]}
        self.assertTrue(qc_by_order[301]["excluded"])
        self.assertEqual(qc_by_order[301]["excluded_reason"], "order_cancelled")
        self.assertTrue(qc_by_order[302]["excluded"])
        self.assertEqual(qc_by_order[302]["excluded_reason"], "simulator_failure")
        self.assertTrue(qc_by_order[303]["excluded"])
        self.assertEqual(qc_by_order[303]["excluded_reason"], "hatch_cover")
        self.assertEqual(payload["qc_oee"]["moves"], 0)
        self.assertEqual(payload["qc_oee"]["excluded_count"], 3)
        self.assertEqual(payload["tt_jobs"][0]["excluded"], True)
        self.assertEqual(payload["tt_jobs"][0]["excluded_reason"], "simulator_failure")
        self.assertEqual(payload["tt_oee"]["excluded_count"], 1)

    def test_cross_epoch_isolation_returns_none_and_404(self):
        """QA M13: visit 77 exists only in EPOCH_OLD and must not resolve under EPOCH."""
        with connection.cursor() as cur:
            self._seed_full_visit(cur)
        self.assertIsNone(compute_visit_kpis(connection, 77, reset_epoch=EPOCH))
        self.assertIsNone(query_visit_timeline_payload(connection, 77, reset_epoch=EPOCH))
        # Confirm it IS visible under EPOCH_OLD
        p_old, _ = compute_visit_kpis(connection, 77, reset_epoch=EPOCH_OLD)
        self.assertEqual(p_old["meta"]["carrier_visit_id"], 77)

    def test_wait_cause_che_is_none_when_kind_is_unknown(self):
        """SME minor 1: do not name a TT without overlapping wait evidence."""
        with connection.cursor() as cur:
            _insert_raw(cur, epoch=EPOCH, sec=1)
            _insert_event(
                cur, schema="scms.visit.status_changed.v1",
                entity_type="carrier_visit", entity_id=40, revision=1,
                event_name="In Operation", sim_time_ms=0,
                payload={"data": {"entity_code": "V040"}}, sec=2,
            )
            _insert_event(
                cur, schema="scms.order.released.v1",
                order_id=401, container_visit_id=4001, carrier_visit_ids=[40],
                event_name="released", sim_time_ms=0,
                payload={"data": {"order": {"id": 401, "carrier_visit_ids": [40]},
                                  "legs": [{"id": 4011, "leg_kind": "QC_DISCHARGE"}]}},
                sec=3,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=401, leg_id=4011, che_id=17, container_visit_id=4001,
                event_name="leg_started", sim_time_ms=10000,
                payload={"data": {"che_name": "QC01", "event": "leg_started"}}, sec=4,
            )
            _insert_event(
                cur, schema="scms.execution.event.v1",
                order_id=401, leg_id=4011, che_id=17, container_visit_id=4001,
                event_name="leg_completed", sim_time_ms=90000,
                payload={"data": {"che_name": "QC01", "event": "leg_completed"}}, sec=5,
            )
            # QC waits from 20..35s; TT09's only span is far later (500..520s), no overlap!
            _insert_che_state(cur, che_id=17, che_name="QC01", work_state="waiting_for_tt",
                              prev_work_state="commanded", sim_time_ms=20000, seq=1, order_id=401, leg_id=4011)
            _insert_che_state(cur, che_id=17, che_name="QC01", work_state="idle",
                              prev_work_state="waiting_for_tt", sim_time_ms=35000, seq=2, order_id=401, leg_id=4011)
            _insert_che_state(cur, che_id=99, che_name="TT09", work_state="driving_to_source",
                              sim_time_ms=500000, seq=1, order_id=401, leg_id=4012)
            _insert_che_state(cur, che_id=99, che_name="TT09", work_state="idle",
                              sim_time_ms=520000, seq=2, order_id=401, leg_id=4012)

        payload, _ = compute_visit_kpis(connection, 40)
        move = payload["qc_moves"][0]
        self.assertAlmostEqual(move["wait_s"], 15.0, places=1)
        self.assertEqual(move["wait_cause_kind"], "unknown")
        self.assertIsNone(move["wait_cause_che"])
        self.assertIsNone(payload["qc_oee"]["wait_by_cause"][0]["wait_cause_che"])
