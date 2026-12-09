"""POL-1: ``GET /equipment/live.json`` session-auth snapshot and ETag polls."""

import json
import uuid
from datetime import timedelta
from datetime import timezone as datetime_timezone
from pathlib import Path

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (
    CommandResultReceipt,
    DispatchAssignment,
    EnterpriseProjection,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    SiteProjection,
)
from .services.dispatch import dispatch_next_operation
from .services.live_equipment import (
    action_details_for, action_summary_for, prefetched_equipment_queryset,
)
from .test_handoffs import CONTAINER, HandoffTestBase, TT_TYPE


LIVE_URL = "/equipment/live.json"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "scenario_import_v1_events.json"


def seed_yard_slot():
    """The yard slot the import seed plans for its box, read from the shared event
    fixture (the last leg's destination). It is whatever the seed's fill gives, so
    a change of the fill order only regenerates the fixture, not this file."""
    released = json.loads(FIXTURE.read_text())["events"]["scms.order.released.v1"]
    legs = released["payload"]["data"]["legs"]
    return max(legs, key=lambda leg: leg["sequence"])["destination_position_code"]


SEED_YARD_SLOT = seed_yard_slot()
SEED_PLACES = {1: "QC01-L1.01", 2: "BLOCK01-TL.01", 3: SEED_YARD_SLOT}


def apply_seed_places(order):
    """Stamp the import-seed destination codes onto each leg of ``order``."""
    for operation in order.operations.all():
        payload = dict(operation.source_payload or {})
        payload["destination_position_code"] = SEED_PLACES[operation.sequence]
        operation.source_payload = payload
        operation.save(update_fields=["source_payload"])


class LiveEquipmentEndpointTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="dispatcher",
            password="secret",
        )
        enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="terminal-velocity", name="Terminal Velocity",
        )
        self.site = SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=enterprise,
            source_location_id=1, code="test-terminal", name="Test Terminal",
        )
        self.seen = timezone.now().replace(microsecond=123456)
        self.equipment = EquipmentState.objects.create(
            site=self.site,
            tos_che_id=17,
            name="SC01",
            equipment_type_code="SC",
            powered_on=True,
            is_available=True,
            latitude=17.94,
            longitude=-102.15,
            rotation=90.0,
            fuel_level=80.0,
            energy_level=75.0,
            speed_mps=1.25,
            device_connected=True,
            data_valid=True,
            source_timestamp=self.seen,
            last_seen_at=self.seen,
        )

    def login(self):
        self.client.force_login(self.user)

    def live(self, **kwargs):
        return self.client.get(reverse("equipment-live"), **kwargs)

    def test_url_is_equipment_live_json(self):
        self.assertEqual(reverse("equipment-live"), LIVE_URL)

    def test_anonymous_request_redirects_to_login(self):
        response = self.live()
        self.assertRedirects(response, f"{reverse('login')}?next={LIVE_URL}")

    @override_settings(OES_API_TOKEN="secret", DEBUG=False)
    def test_service_token_does_not_bypass_session_auth(self):
        response = self.client.get(LIVE_URL, HTTP_X_OES_TOKEN="secret")
        self.assertRedirects(response, f"{reverse('login')}?next={LIVE_URL}")

    def test_authenticated_response_shape(self):
        self.login()
        response = self.live()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"].split(";")[0], "application/json")
        self.assertTrue(response["ETag"])
        self.assertEqual(response["Cache-Control"], "private, no-cache")

        body = response.json()
        self.assertIn("generated_at", body)
        self.assertTrue(body["generated_at"].endswith("Z"))
        self.assertEqual(len(body["equipment"]), 1)

        row = body["equipment"][0]
        self.assertEqual(row["id"], self.equipment.pk)
        self.assertEqual(row["tos_che_id"], 17)
        self.assertEqual(row["code"], "SC01")
        self.assertEqual(row["name"], "SC01")
        self.assertEqual(row["type"], "SC")
        self.assertEqual(row["site_code"], "test-terminal")
        self.assertEqual(row["enterprise_code"], "terminal-velocity")
        self.assertTrue(row["powered_on"])
        self.assertFalse(row["working"])
        self.assertTrue(row["available"])
        self.assertFalse(row["dispatched"])
        self.assertFalse(row["in_maintenance"])
        self.assertFalse(row["override"])
        self.assertIsNone(row["manual_override_at"])
        self.assertEqual(row["state_source"], EquipmentState.SIMULATOR)
        self.assertTrue(row["device_connected"])
        self.assertTrue(row["data_valid"])
        self.assertTrue(row["connected"])
        self.assertFalse(row["stale"])
        self.assertEqual(row["last_seen"], self.seen.astimezone(
            datetime_timezone.utc,
        ).isoformat(timespec="microseconds").replace("+00:00", "Z"))
        self.assertEqual(row["latitude"], 17.94)
        self.assertEqual(row["longitude"], -102.15)
        self.assertEqual(row["heading"], 90.0)
        self.assertEqual(row["speed_mps"], 1.25)
        self.assertEqual(row["fuel_level"], 80.0)
        self.assertEqual(row["energy_level"], 75.0)
        self.assertIsNone(row["simulation_session_id"])
        self.assertEqual(row["current_action"]["status"], "idle")
        self.assertEqual(row["current_action"]["tag"], "Idle")
        self.assertEqual(row["current_action"]["summary"], "Idle")
        self.assertIsNone(row["current_action"]["idle_since"])
        self.assertIsNone(row["current_action"]["order_id"])
        self.assertIsNone(row["current_action"]["container_number"])
        self.assertIsNone(row["current_action"]["step_number"])
        self.assertIsNone(row["current_action"]["total_steps"])
        self.assertIsNone(row["current_action"]["handoff_partner"])
        self.assertIsNone(row["current_action"]["handoff_role"])
        self.assertIsNone(row["current_action"]["started_at"])
        self.assertIsNone(row["current_action"]["command_type"])
        self.assertIsNone(row["current_action"]["command_status"])

    def test_stale_when_last_seen_is_old(self):
        self.equipment.last_seen_at = timezone.now() - timedelta(seconds=61)
        self.equipment.save(update_fields=["last_seen_at"])
        self.login()
        row = self.live().json()["equipment"][0]
        self.assertTrue(row["stale"])
        # Stale telemetry must not rewrite an idle (or any) action line.
        self.assertEqual(row["current_action"]["tag"], "Idle")

    def test_stale_when_device_disconnected(self):
        self.equipment.device_connected = False
        self.equipment.save(update_fields=["device_connected"])
        self.login()
        row = self.live().json()["equipment"][0]
        self.assertTrue(row["stale"])
        self.assertFalse(row["connected"])

    def test_override_flags_follow_manual_source(self):
        now = timezone.now()
        self.equipment.state_source = EquipmentState.MANUAL
        self.equipment.manual_override_at = now
        self.equipment.manual_override_by = "dispatcher"
        self.equipment.save(update_fields=[
            "state_source", "manual_override_at", "manual_override_by",
        ])
        self.login()
        row = self.live().json()["equipment"][0]
        self.assertTrue(row["override"])
        self.assertEqual(row["manual_override_by"], "dispatcher")
        self.assertIsNotNone(row["manual_override_at"])
        self.assertTrue(row["manual_override_at"].endswith("Z"))

    def test_idle_action_uses_completed_assignment_timestamp(self):
        completed_at = timezone.now().replace(
            hour=19, minute=12, second=0, microsecond=0,
        )
        order = ExecutionOrder.objects.create(
            tos_order_id=41, site=self.site, released_at=timezone.now(),
            container_number=CONTAINER,
        )
        operation = ExecutionOperation.objects.create(
            order=order, tos_leg_id=4101, sequence=1, kind=ExecutionOperation.MOVE,
        )
        DispatchAssignment.objects.create(
            operation=operation,
            equipment=self.equipment,
            status=DispatchAssignment.COMPLETE,
            started_at=completed_at - timedelta(minutes=5),
            completed_at=completed_at,
        )
        self.login()
        action = self.live().json()["equipment"][0]["current_action"]
        self.assertEqual(action["status"], "idle")
        self.assertEqual(action["tag"], "Idle")
        self.assertEqual(action["summary"], "Idle since 19:12 UTC")
        self.assertEqual(
            action["idle_since"],
            completed_at.astimezone(datetime_timezone.utc)
            .isoformat(timespec="microseconds").replace("+00:00", "Z"),
        )
        self.assertIsNone(action["order_id"])
        self.assertIsNone(action["command_type"])

    def test_failed_assignment_is_not_idle(self):
        order = ExecutionOrder.objects.create(
            tos_order_id=41, site=self.site, released_at=timezone.now(),
            container_number=CONTAINER,
        )
        operation = ExecutionOperation.objects.create(
            order=order, tos_leg_id=4101, sequence=1, kind=ExecutionOperation.MOVE,
        )
        DispatchAssignment.objects.create(
            operation=operation,
            equipment=self.equipment,
            status=DispatchAssignment.FAILED,
            completed_at=timezone.now(),
            failure_reason="no truck at the quay",
        )
        self.login()
        action = self.live().json()["equipment"][0]["current_action"]
        self.assertEqual(action["status"], "failed")
        self.assertEqual(action["tag"], "Failed")
        self.assertEqual(action["summary"], "Job failed: no truck at the quay")
        self.assertEqual(action["order_id"], 41)
        self.assertEqual(action["container_number"], CONTAINER)
        self.assertIsNone(action["idle_since"])

    def test_cancelled_assignment_is_not_idle(self):
        order = ExecutionOrder.objects.create(
            tos_order_id=41, site=self.site, released_at=timezone.now(),
            container_number=CONTAINER,
        )
        operation = ExecutionOperation.objects.create(
            order=order, tos_leg_id=4101, sequence=1, kind=ExecutionOperation.MOVE,
        )
        DispatchAssignment.objects.create(
            operation=operation,
            equipment=self.equipment,
            status=DispatchAssignment.CANCELLED,
            completed_at=timezone.now(),
        )
        self.login()
        action = self.live().json()["equipment"][0]["current_action"]
        self.assertEqual(action["status"], "cancelled")
        self.assertEqual(action["tag"], "Cancelled")
        self.assertEqual(action["summary"], "Job cancelled")
        self.assertIsNone(action["idle_since"])

    def test_maintenance_and_powered_off_are_not_idle(self):
        self.login()
        self.equipment.is_in_maintenance = True
        self.equipment.save(update_fields=["is_in_maintenance"])
        action = self.live().json()["equipment"][0]["current_action"]
        self.assertEqual(action["tag"], "Maintenance")
        self.assertEqual(action["summary"], "Maintenance")
        self.assertEqual(action["status"], "maintenance")

        self.equipment.is_in_maintenance = False
        self.equipment.powered_on = False
        self.equipment.save(update_fields=["is_in_maintenance", "powered_on"])
        action = self.live().json()["equipment"][0]["current_action"]
        self.assertEqual(action["tag"], "Powered off")
        self.assertEqual(action["summary"], "Powered off")
        self.assertEqual(action["status"], "powered_off")

        self.equipment.powered_on = True
        self.equipment.is_available = False
        self.equipment.save(update_fields=["powered_on", "is_available"])
        action = self.live().json()["equipment"][0]["current_action"]
        self.assertEqual(action["tag"], "Unavailable")
        self.assertEqual(action["summary"], "Unavailable")
        self.assertEqual(action["status"], "unavailable")

    def test_etag_returns_304_until_state_changes(self):
        self.login()
        first = self.live()
        etag = first["ETag"]
        self.assertTrue(etag.startswith('"') and etag.endswith('"'))

        unchanged = self.client.get(LIVE_URL, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(unchanged.status_code, 304)
        self.assertEqual(unchanged.content, b"")
        self.assertEqual(unchanged["ETag"], etag)

        self.equipment.is_available = False
        self.equipment.save(update_fields=["is_available"])
        changed = self.client.get(LIVE_URL, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed["ETag"], etag)
        self.assertFalse(changed.json()["equipment"][0]["available"])

    def test_site_id_filter(self):
        other_site = SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=self.site.enterprise,
            source_location_id=2, code="other-terminal", name="Other Terminal",
        )
        EquipmentState.objects.create(
            site=other_site, tos_che_id=99, name="TT99",
            equipment_type_code="TT", last_seen_at=timezone.now(),
        )
        self.login()
        filtered = self.client.get(LIVE_URL, {"site_id": str(self.site.pk)}).json()
        self.assertEqual([row["code"] for row in filtered["equipment"]], ["SC01"])

    def test_non_numeric_site_id_returns_400(self):
        self.login()
        for value in ("abc", "1;select"):
            response = self.client.get(LIVE_URL, {"site_id": value})
            self.assertEqual(response.status_code, 400, value)
            self.assertEqual(response.json(), {"error": "site_id must be a number."})

    def test_unknown_numeric_site_id_returns_empty_list(self):
        self.login()
        for value in ("999999", "-1"):
            response = self.client.get(LIVE_URL, {"site_id": value})
            self.assertEqual(response.status_code, 200, value)
            self.assertEqual(response.json()["equipment"], [])

    def test_non_get_methods_return_405(self):
        self.login()
        for method in ("post", "put", "delete", "patch"):
            response = getattr(self.client, method)(LIVE_URL)
            self.assertEqual(response.status_code, 405, method)

    def test_head_returns_200_with_etag(self):
        self.login()
        get_response = self.live()
        head_response = self.client.head(LIVE_URL)
        self.assertEqual(head_response.status_code, 200)
        self.assertEqual(head_response["ETag"], get_response["ETag"])
        self.assertEqual(head_response["Cache-Control"], "private, no-cache")

    def test_head_returns_304_on_matching_etag(self):
        self.login()
        etag = self.live()["ETag"]
        response = self.client.head(LIVE_URL, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(response.status_code, 304)
        self.assertEqual(response.content, b"")
        self.assertEqual(response["ETag"], etag)
        self.assertEqual(response["Cache-Control"], "private, no-cache")

    @override_settings(OES_API_TOKEN="secret", DEBUG=False)
    def test_token_api_equipment_list_is_unchanged(self):
        client = APIClient()
        self.assertEqual(client.get(reverse("equipment-state-list")).status_code, 403)
        response = client.get(
            reverse("equipment-state-list"), HTTP_X_OES_TOKEN="secret",
        )
        self.assertEqual(response.status_code, 200)


class LiveEquipmentCurrentActionTests(HandoffTestBase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(
            username="dispatcher",
            password="secret",
        )
        self.client.force_login(self.user)

    def live_by_name(self):
        body = self.client.get(LIVE_URL).json()
        return {row["name"]: row for row in body["equipment"]}

    def test_dispatched_qc_and_tt_expose_handoff_action_fields(self):
        dispatch_next_operation(self.order.pk)
        tt_name = self.chosen_tt().name
        rows = self.live_by_name()

        qc = rows["QC01"]["current_action"]
        self.assertEqual(qc["status"], DispatchAssignment.ASSIGNED)
        self.assertEqual(qc["order_id"], 41)
        self.assertEqual(qc["container_number"], CONTAINER)
        self.assertEqual(qc["step_number"], 1)
        self.assertEqual(qc["total_steps"], 3)
        self.assertEqual(qc["handoff_role"], Handoff.GIVER)
        self.assertEqual(qc["handoff_partner"], tt_name)
        self.assertEqual(qc["command_type"], "qc_discharge")
        self.assertEqual(qc["command_status"], EquipmentCommand.PENDING)
        self.assertIsNone(qc["started_at"])
        self.assertIsNone(qc["idle_since"])
        self.assertEqual(qc["tag"], "Assigned")
        self.assertEqual(qc["summary"], f"Assigned to discharge {CONTAINER}")
        self.assertNotIn("Hoisting", qc["tag"])
        self.assertNotIn("Hoisting", qc["summary"])
        self.assertNotIn("qc_discharge", qc["tag"])
        self.assertNotIn("qc_discharge", qc["summary"])

        tt = rows[tt_name]["current_action"]
        self.assertEqual(tt["status"], DispatchAssignment.ASSIGNED)
        self.assertEqual(tt["order_id"], 41)
        self.assertEqual(tt["container_number"], CONTAINER)
        self.assertEqual(tt["step_number"], 2)
        self.assertEqual(tt["total_steps"], 3)
        self.assertEqual(tt["handoff_role"], Handoff.RECEIVER)
        self.assertEqual(tt["handoff_partner"], "QC01")
        self.assertEqual(tt["command_type"], "execute_order_leg")
        self.assertEqual(tt["command_status"], EquipmentCommand.PENDING)
        self.assertIsNone(tt["idle_since"])
        self.assertEqual(tt["tag"], "Driving")
        self.assertIn(f"receive {CONTAINER} from QC01", tt["summary"])
        self.assertNotIn("execute_order_leg", tt["tag"])
        self.assertNotIn("execute_order_leg", tt["summary"])

        rtg = rows["RTG01"]["current_action"]
        self.assertEqual(rtg["status"], "idle")
        self.assertIsNone(rtg["idle_since"])
        self.assertIsNone(rtg["order_id"])

    def test_poll_skips_large_json_and_finished_leg_history(self):
        """POL-14 (c): the Site snapshot and the session bootstrap are ~150 KB JSON.

        The poll reads the snapshot for the lane code of each hand-off from the
        CHE's own Site, so no hand-off query joins the Site and none selects the
        session bootstrap; finished legs do not load their commands or hand-offs.
        """
        dispatch_next_operation(self.order.pk)
        self.assertEqual(self.client.get(LIVE_URL).status_code, 200)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(LIVE_URL)
        self.assertEqual(response.status_code, 200)
        statements = [row["sql"] for row in queries.captured_queries]
        handoff_selects = [sql for sql in statements if 'FROM "execution_handoff"' in sql]
        self.assertTrue(handoff_selects)
        for sql in handoff_selects:
            self.assertNotIn("snapshot_payload", sql)
            self.assertNotIn("execution_siteprojection", sql)
        for sql in statements:
            self.assertNotIn("bootstrap_payload", sql)
        # The Site (and its snapshot) is fetched once for all CHEs.
        snapshot_loads = [sql for sql in statements if "snapshot_payload" in sql]
        self.assertEqual(len(snapshot_loads), 1)
        self.assertIn('FROM "execution_siteprojection"', snapshot_loads[0])
        # Finished legs only give their status and time: commands, receipts and
        # hand-offs load for the active assignments alone.
        for sql in handoff_selects:
            self.assertIn('FROM "execution_dispatchassignment" U0 WHERE U0."status" IN', sql)
        command_selects = [
            sql for sql in statements if 'FROM "execution_equipmentcommand"' in sql
        ]
        self.assertTrue(command_selects)
        for sql in command_selects:
            self.assertIn('"execution_dispatchassignment"."status" IN', sql)
        tt = next(
            row["current_action"] for row in response.json()["equipment"]
            if row["name"] == self.chosen_tt().name
        )
        self.assertEqual(tt["handoff_role"], Handoff.RECEIVER)

    def _history(self, che, statuses, base):
        for index, status in enumerate(statuses):
            number = 900 + che.pk * 10 + index
            order = ExecutionOrder.objects.create(
                tos_order_id=number, site=self.site, released_at=timezone.now(),
                container_number=CONTAINER,
            )
            operation = ExecutionOperation.objects.create(
                order=order, tos_leg_id=number * 10, sequence=1,
                kind=ExecutionOperation.MOVE,
            )
            assignment = DispatchAssignment.objects.create(
                operation=operation, equipment=che, status=status,
                completed_at=(
                    base + timedelta(minutes=index)
                    if status == DispatchAssignment.COMPLETE else None
                ),
                failure_reason="boom" if status == DispatchAssignment.FAILED else "",
            )
            DispatchAssignment.objects.filter(pk=assignment.pk).update(
                assigned_at=base + timedelta(minutes=index),
            )

    def test_poll_loads_only_the_assignments_it_reads(self):
        """POL-14 (c): the latest and the latest completed assignment, not the history."""
        complete, failed = DispatchAssignment.COMPLETE, DispatchAssignment.FAILED
        base = timezone.now().replace(microsecond=0) - timedelta(hours=2)
        dispatch_next_operation(self.order.pk)
        chosen = self.chosen_tt()
        other_tt = next(tt for tt in self.tts if tt.pk != chosen.pk)
        self._history(self.rtg, [complete, complete, complete, failed], base)
        self._history(other_tt, [complete, complete, complete], base)
        loaded = {
            item.name: [row.status for row in item.assignments.all()]
            for item in prefetched_equipment_queryset(self.site.pk)
        }
        # latest failed + latest completed; latest completed alone; the active leg.
        self.assertEqual(loaded["RTG01"], [failed, complete])
        self.assertEqual(loaded[other_tt.name], [complete])
        self.assertEqual(loaded[chosen.name], [DispatchAssignment.ASSIGNED])
        rows = self.live_by_name()
        self.assertEqual(rows["RTG01"]["current_action"]["status"], "failed")
        self.assertEqual(rows["RTG01"]["current_action"]["summary"], "Job failed: boom")
        expected = (base + timedelta(minutes=2)).astimezone(datetime_timezone.utc)
        self.assertEqual(
            rows[other_tt.name]["current_action"]["summary"],
            f"Idle since {expected:%H:%M} UTC",
        )

    def _leg(self, che, status, assigned_at, completed_at=None, reason=""):
        """One assignment for ``che`` with its own order; returns the assignment."""
        LiveEquipmentCurrentActionTests._seq = getattr(
            LiveEquipmentCurrentActionTests, "_seq", 9000,
        ) + 1
        number = LiveEquipmentCurrentActionTests._seq
        order = ExecutionOrder.objects.create(
            tos_order_id=number, site=self.site, released_at=timezone.now(),
            container_number=CONTAINER,
        )
        operation = ExecutionOperation.objects.create(
            order=order, tos_leg_id=number * 10, sequence=1,
            kind=ExecutionOperation.MOVE,
        )
        assignment = DispatchAssignment.objects.create(
            operation=operation, equipment=che, status=status,
            completed_at=completed_at, failure_reason=reason,
        )
        DispatchAssignment.objects.filter(pk=assignment.pk).update(
            assigned_at=assigned_at,
        )
        return assignment

    def _loaded(self):
        return {
            item.name: list(item.assignments.all())
            for item in prefetched_equipment_queryset(self.site.pk)
        }

    def _poll_query_count(self):
        self.client.get(LIVE_URL)  # warm the session and user
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.client.get(LIVE_URL).status_code, 200)
        return len(queries)

    def test_poll_query_count_does_not_grow_with_the_history(self):
        base = timezone.now().replace(microsecond=0) - timedelta(hours=6)
        dispatch_next_operation(self.order.pk)
        for index in range(2):
            self._leg(self.rtg, DispatchAssignment.COMPLETE, base + timedelta(minutes=index),
                      completed_at=base + timedelta(minutes=index))
        small = self._poll_query_count()
        for che in (self.rtg, self.qc, *self.tts):
            for index in range(40):
                status = (DispatchAssignment.COMPLETE, DispatchAssignment.FAILED,
                          DispatchAssignment.CANCELLED)[index % 3]
                at = base + timedelta(minutes=10 + index)
                self._leg(che, status, at,
                          completed_at=at if status == DispatchAssignment.COMPLETE else None)
        self.assertEqual(self._poll_query_count(), small)
        self.assertGreaterEqual(DispatchAssignment.objects.count(), 160)

    def test_active_leg_older_than_the_newest_finished_row_is_still_loaded(self):
        base = timezone.now().replace(microsecond=0) - timedelta(hours=2)
        dispatch_next_operation(self.order.pk)
        chosen = self.chosen_tt()
        self._leg(chosen, DispatchAssignment.FAILED, timezone.now() + timedelta(minutes=30), reason="later")
        loaded = {row.status for row in self._loaded()[chosen.name]}
        self.assertIn(DispatchAssignment.ASSIGNED, loaded)
        self.assertIn(DispatchAssignment.FAILED, loaded)
        self.assertEqual(
            self.live_by_name()[chosen.name]["current_action"]["status"],
            DispatchAssignment.ASSIGNED,
        )

    def test_complete_row_without_completed_at_falls_back_to_the_older_timed_one(self):
        base = timezone.now().replace(microsecond=0) - timedelta(hours=2)
        timed = self._leg(self.rtg, DispatchAssignment.COMPLETE, base,
                          completed_at=base + timedelta(minutes=1))
        untimed = self._leg(self.rtg, DispatchAssignment.COMPLETE, base + timedelta(minutes=5))
        loaded = {row.pk for row in self._loaded()["RTG01"]}
        self.assertEqual(loaded, {timed.pk, untimed.pk})
        expected = (base + timedelta(minutes=1)).astimezone(datetime_timezone.utc)
        self.assertEqual(
            self.live_by_name()["RTG01"]["current_action"]["summary"],
            f"Idle since {expected:%H:%M} UTC",
        )

    def test_assigned_at_tie_is_broken_by_the_highest_pk(self):
        base = timezone.now().replace(microsecond=0) - timedelta(hours=2)
        first = self._leg(self.rtg, DispatchAssignment.COMPLETE, base,
                          completed_at=base + timedelta(minutes=5))
        second = self._leg(self.rtg, DispatchAssignment.COMPLETE, base,
                           completed_at=base + timedelta(minutes=15))
        self.assertGreater(second.pk, first.pk)
        self.assertEqual({row.pk for row in self._loaded()["RTG01"]}, {second.pk})
        expected = (base + timedelta(minutes=15)).astimezone(datetime_timezone.utc)
        self.assertEqual(
            self.live_by_name()["RTG01"]["current_action"]["summary"],
            f"Idle since {expected:%H:%M} UTC",
        )

    def test_failed_row_with_completed_at_is_not_the_idle_since_row(self):
        base = timezone.now().replace(microsecond=0) - timedelta(hours=2)
        done = self._leg(self.rtg, DispatchAssignment.COMPLETE, base,
                         completed_at=base + timedelta(minutes=1))
        failed = self._leg(self.rtg, DispatchAssignment.FAILED, base + timedelta(minutes=9),
                           completed_at=base + timedelta(minutes=9), reason="boom")
        self.assertEqual({row.pk for row in self._loaded()["RTG01"]}, {done.pk, failed.pk})
        self.assertEqual(
            self.live_by_name()["RTG01"]["current_action"]["summary"], "Job failed: boom",
        )

    def test_assigned_at_tie_between_a_failed_and_a_complete_row_orders_by_pk(self):
        base = timezone.now().replace(microsecond=0) - timedelta(hours=2)
        done = self._leg(self.rtg, DispatchAssignment.COMPLETE, base,
                         completed_at=base + timedelta(minutes=5))
        failed = self._leg(self.rtg, DispatchAssignment.FAILED, base, reason="boom")
        self.assertGreater(failed.pk, done.pk)
        self.assertEqual([row.pk for row in self._loaded()["RTG01"]], [failed.pk, done.pk])
        action = self.live_by_name()["RTG01"]["current_action"]
        self.assertEqual(action["status"], "failed")
        self.assertEqual(action["summary"], "Job failed: boom")

    def test_started_assignment_and_etag_change_when_action_progresses(self):
        first = self.client.get(LIVE_URL)
        idle_etag = first["ETag"]
        dispatch_next_operation(self.order.pk)
        after_dispatch = self.client.get(LIVE_URL, HTTP_IF_NONE_MATCH=idle_etag)
        self.assertEqual(after_dispatch.status_code, 200)
        dispatched_etag = after_dispatch["ETag"]
        self.assertNotEqual(dispatched_etag, idle_etag)

        qc_cmd = self.command_for(self.qc)
        self.result(qc_cmd, "acknowledged", 0)
        self.result(qc_cmd, "started", 0)
        after_start = self.client.get(LIVE_URL, HTTP_IF_NONE_MATCH=dispatched_etag)
        self.assertEqual(after_start.status_code, 200)
        qc = next(
            row["current_action"]
            for row in after_start.json()["equipment"]
            if row["name"] == "QC01"
        )
        self.assertEqual(qc["status"], DispatchAssignment.EXECUTING)
        self.assertEqual(qc["command_status"], EquipmentCommand.ACKNOWLEDGED)
        self.assertIsNotNone(qc["started_at"])
        self.assertTrue(qc["started_at"].endswith("Z"))
        self.assertEqual(qc["tag"], "Discharging")
        self.assertEqual(qc["summary"], f"Discharging {CONTAINER} from the vessel")
        self.assertNotIn("Hoisting", qc["summary"])
        self.assertNotIn("Lowering", qc["summary"])


class LiveEquipmentWordingTests(HandoffTestBase):
    """POL-2 SME wording: places, QC/TT/RTG lines, waits, and fallbacks."""

    def setUp(self):
        super().setUp()
        apply_seed_places(self.order)
        self.user = get_user_model().objects.create_user(
            username="dispatcher",
            password="secret",
        )
        self.client.force_login(self.user)

    def live_by_name(self):
        body = self.client.get(LIVE_URL).json()
        return {row["name"]: row for row in body["equipment"]}

    def action(self, name):
        return self.live_by_name()[name]["current_action"]

    def test_truck_receive_line_uses_quay_transfer_point(self):
        dispatch_next_operation(self.order.pk)
        tt_name = self.chosen_tt().name
        tt = self.action(tt_name)
        self.assertEqual(tt["tag"], "Driving")
        self.assertEqual(
            tt["summary"],
            f"Driving to QC01-L1.01 to receive {CONTAINER} from QC01",
        )
        self.assertNotIn("BLOCK01-TL.01", tt["summary"])
        self.assertNotIn("execute_order_leg", tt["summary"])

        qc = self.action("QC01")
        self.assertEqual(qc["tag"], "Assigned")
        self.assertEqual(qc["summary"], f"Assigned to discharge {CONTAINER}")

    def test_truck_switches_to_loaded_line_when_incoming_handoff_transfers(self):
        """G2: the 'to receive' line must not survive the QC→TT transfer."""
        dispatch_next_operation(self.order.pk)
        tt = self.chosen_tt()
        before = self.action(tt.name)
        self.assertEqual(
            before["summary"],
            f"Driving to QC01-L1.01 to receive {CONTAINER} from QC01",
        )

        handoff = Handoff.objects.get(
            receiver_equipment=tt,
            status=Handoff.PENDING,
        )
        handoff.status = Handoff.TRANSFERRED
        handoff.save(update_fields=["status"])
        after = self.action(tt.name)
        self.assertEqual(after["tag"], "Driving")
        self.assertEqual(
            after["summary"],
            f"Driving to BLOCK01-TL.01 with {CONTAINER}",
        )
        self.assertNotIn("to receive", after["summary"])
        self.assertNotIn("QC01-L1.01", after["summary"])

    def test_truck_loaded_leg_after_incoming_transfer_before_yard_dispatch(self):
        """G2: after the box is picked up, and before H2, the truck is loaded."""
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        action = self.action(tt.name)
        self.assertEqual(action["tag"], "Driving")
        self.assertEqual(
            action["summary"],
            f"Driving to BLOCK01-TL.01 with {CONTAINER}",
        )
        self.assertNotIn("to receive", action["summary"])
        self.assertNotIn("QC01-L1.01", action["summary"])
        self.assertNotIn("to hand over", action["summary"])

    def test_loaded_travel_stops_once_the_outgoing_handoff_exists(self):
        """QA m-1: the G2 loaded line applies only before the yard hand-off exists."""
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        loaded = self.action(tt.name)
        self.assertEqual(loaded["tag"], "Driving")
        self.assertEqual(
            loaded["summary"],
            f"Driving to BLOCK01-TL.01 with {CONTAINER}",
        )

        dispatch_next_operation(self.order.pk)
        h2_cmd = self.command_for(tt, "assign_handoff")
        rtg_cmd = self.command_for(self.rtg)
        self.result(rtg_cmd, "acknowledged", 20_000)
        self.result(rtg_cmd, "started", 20_000)
        self.result(tt_cmd, "arrived_at_destination", 80_000)
        self.result(h2_cmd, "handoff_completed", 95_000)
        self.result(rtg_cmd, "handoff_completed", 95_000)
        after = self.action(tt.name)
        self.assertEqual(after["tag"], "Hand-off")
        self.assertEqual(
            after["summary"],
            f"Receiving {CONTAINER} from QC01 at QC01-L1.01",
        )
        self.assertNotIn("BLOCK01-TL.01", after["summary"])

    def test_loaded_travel_stops_for_an_outgoing_handoff_in_any_status(self):
        """QA M4: the G2 guard is "an outgoing exists", not "a transferred one".

        A non-transferred outgoing (cancelled or exception) leaves the chosen
        hand-off as the completed incoming receive, so only the existence
        check keeps the truck off the "Driving ... with {box}" line.
        """
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        loaded_line = f"Driving to BLOCK01-TL.01 with {CONTAINER}"
        self.assertEqual(self.action(tt.name)["summary"], loaded_line)

        giver_op = self.order.operations.get(sequence=2)
        receiver_op = self.order.operations.get(sequence=3)
        for status in (Handoff.CANCELLED, Handoff.EXCEPTION):
            with self.subTest(outgoing_status=status):
                outgoing = Handoff.objects.create(
                    handoff_id=uuid.uuid4(),
                    simulation_session=self.session,
                    order=self.order,
                    giver_operation=giver_op,
                    receiver_operation=receiver_op,
                    giver_equipment=tt,
                    receiver_equipment=self.rtg,
                    container_number=CONTAINER,
                    status=status,
                )
                try:
                    self.assertNotEqual(self.action(tt.name)["summary"], loaded_line)
                finally:
                    outgoing.delete()
        # Control: with the outgoing gone, the loaded line is back.
        self.assertEqual(self.action(tt.name)["summary"], loaded_line)

    def test_qc_waiting_for_truck_at_quay_transfer_point(self):
        dispatch_next_operation(self.order.pk)
        tt_name = self.chosen_tt().name
        qc_cmd = self.command_for(self.qc)
        self.result(qc_cmd, "acknowledged", 0)
        self.result(qc_cmd, "started", 0)
        self.result(qc_cmd, "waiting_for_handoff", 20_000)
        qc = self.action("QC01")
        self.assertEqual(qc["tag"], "Waiting")
        self.assertEqual(qc["summary"], f"Waiting for {tt_name} at QC01-L1.01")
        self.assertNotIn("hold", qc["summary"].lower())
        self.assertNotIn("Hoisting", qc["summary"])

    def test_tt_waiting_for_qc_at_quay_transfer_point(self):
        dispatch_next_operation(self.order.pk)
        tt = self.chosen_tt()
        tt_cmd = self.command_for(tt)
        self.result(tt_cmd, "acknowledged", 0)
        self.result(tt_cmd, "started", 0)
        self.result(tt_cmd, "arrived_at_destination", 12_000)
        action = self.action(tt.name)
        self.assertEqual(action["tag"], "Waiting")
        self.assertEqual(action["summary"], "Waiting for QC01 at QC01-L1.01")
        self.assertNotIn("hold", action["summary"].lower())
        self.assertNotIn("BLOCK01-TL.01", action["summary"])

    def test_qc_load_wording_before_and_after_start(self):
        operation = self.order.operations.get(sequence=1)
        assignment = DispatchAssignment.objects.create(
            operation=operation,
            equipment=self.qc,
            status=DispatchAssignment.ASSIGNED,
        )
        command = EquipmentCommand.objects.create(
            assignment=assignment,
            simulation_session=self.session,
            command_type="qc_load",
            status=EquipmentCommand.PENDING,
            topic="test/DCMD",
        )
        action = self.action("QC01")
        self.assertEqual(action["tag"], "Assigned")
        self.assertEqual(action["summary"], f"Assigned to load {CONTAINER}")
        self.assertNotIn("Lowering", action["summary"])

        assignment.status = DispatchAssignment.EXECUTING
        assignment.started_at = timezone.now()
        assignment.save(update_fields=["status", "started_at"])
        command.status = EquipmentCommand.ACKNOWLEDGED
        command.save(update_fields=["status"])
        action = self.action("QC01")
        self.assertEqual(action["tag"], "Loading")
        self.assertEqual(action["summary"], f"Loading {CONTAINER} onto the vessel")
        self.assertNotIn("Lowering", action["summary"])
        self.assertNotIn("qc_load", action["tag"])
        self.assertNotIn("qc_load", action["summary"])

    def test_rtg_moves_to_transfer_point_then_stacks_in_slot(self):
        tt = self.tts[0]
        tt_op = self.order.operations.get(sequence=2)
        rtg_op = self.order.operations.get(sequence=3)
        DispatchAssignment.objects.create(
            operation=tt_op,
            equipment=tt,
            status=DispatchAssignment.EXECUTING,
            started_at=timezone.now(),
        )
        rtg_assignment = DispatchAssignment.objects.create(
            operation=rtg_op,
            equipment=self.rtg,
            status=DispatchAssignment.EXECUTING,
            started_at=timezone.now(),
        )
        EquipmentCommand.objects.create(
            assignment=rtg_assignment,
            simulation_session=self.session,
            command_type="execute_order_leg",
            status=EquipmentCommand.ACKNOWLEDGED,
            topic="test/DCMD",
        )
        handoff = Handoff.objects.create(
            handoff_id=uuid.uuid4(),
            simulation_session=self.session,
            order=self.order,
            giver_operation=tt_op,
            receiver_operation=rtg_op,
            giver_equipment=tt,
            receiver_equipment=self.rtg,
            container_number=CONTAINER,
            status=Handoff.PENDING,
        )

        moving = self.action("RTG01")
        self.assertEqual(moving["tag"], "Moving")
        self.assertEqual(
            moving["summary"],
            f"Moving to BLOCK01-TL.01 to receive {CONTAINER} from {tt.name}",
        )
        self.assertNotIn("Driving", moving["tag"])
        self.assertNotIn("Driving", moving["summary"])
        self.assertNotIn(SEED_YARD_SLOT, moving["summary"])

        handoff.status = Handoff.TRANSFERRED
        handoff.save(update_fields=["status"])
        stacking = self.action("RTG01")
        self.assertEqual(stacking["tag"], "Stacking")
        self.assertEqual(
            stacking["summary"],
            f"Stacking {CONTAINER} in {SEED_YARD_SLOT}",
        )
        self.assertNotIn("Driving", stacking["tag"])
        self.assertNotIn("Driving", stacking["summary"])
        self.assertNotIn("BLOCK01-TL.01", stacking["summary"])

    def test_assign_handoff_giver_and_receiver_wording(self):
        tt = self.tts[0]
        tt_op = self.order.operations.get(sequence=2)
        rtg_op = self.order.operations.get(sequence=3)
        tt_assignment = DispatchAssignment.objects.create(
            operation=tt_op,
            equipment=tt,
            status=DispatchAssignment.EXECUTING,
            started_at=timezone.now(),
        )
        rtg_assignment = DispatchAssignment.objects.create(
            operation=rtg_op,
            equipment=self.rtg,
            status=DispatchAssignment.EXECUTING,
            started_at=timezone.now(),
        )
        EquipmentCommand.objects.create(
            assignment=tt_assignment,
            simulation_session=self.session,
            command_type="assign_handoff",
            status=EquipmentCommand.PUBLISHED,
            topic="test/DCMD",
        )
        EquipmentCommand.objects.create(
            assignment=rtg_assignment,
            simulation_session=self.session,
            command_type="assign_handoff",
            status=EquipmentCommand.PUBLISHED,
            topic="test/DCMD",
        )
        Handoff.objects.create(
            handoff_id=uuid.uuid4(),
            simulation_session=self.session,
            order=self.order,
            giver_operation=tt_op,
            receiver_operation=rtg_op,
            giver_equipment=tt,
            receiver_equipment=self.rtg,
            container_number=CONTAINER,
            status=Handoff.PENDING,
        )

        giver = self.action(tt.name)
        self.assertEqual(giver["tag"], "Hand-off")
        self.assertEqual(
            giver["summary"],
            f"Handing over {CONTAINER} to RTG01 at BLOCK01-TL.01",
        )
        self.assertNotIn("to hand ", giver["summary"])
        self.assertNotIn("assign_handoff", giver["tag"])
        self.assertNotIn("assign_handoff", giver["summary"])

        receiver = self.action("RTG01")
        self.assertEqual(receiver["tag"], "Hand-off")
        self.assertEqual(
            receiver["summary"],
            f"Receiving {CONTAINER} from {tt.name} at BLOCK01-TL.01",
        )
        self.assertNotIn("assign_handoff", receiver["summary"])

    def test_assign_handoff_fallback_and_unmapped_command_do_not_leak_names(self):
        tt = self.tts[0]
        tt_op = self.order.operations.get(sequence=2)
        assignment = DispatchAssignment.objects.create(
            operation=tt_op,
            equipment=tt,
            status=DispatchAssignment.EXECUTING,
            started_at=timezone.now(),
        )
        EquipmentCommand.objects.create(
            assignment=assignment,
            simulation_session=self.session,
            command_type="assign_handoff",
            status=EquipmentCommand.PUBLISHED,
            topic="test/DCMD",
        )
        fallback = self.action(tt.name)
        self.assertEqual(fallback["tag"], "Hand-off")
        self.assertEqual(fallback["summary"], f"Hand-off: {CONTAINER}")
        self.assertNotIn("Hand-off of", fallback["summary"])
        self.assertNotIn("assign_handoff", fallback["summary"])

        assignment.commands.all().delete()
        EquipmentCommand.objects.create(
            assignment=assignment,
            simulation_session=self.session,
            command_type="frobnicate_leg",
            status=EquipmentCommand.ACKNOWLEDGED,
            topic="test/DCMD",
        )
        # Clear destination so the last-resort Working line is used (loaded
        # travel with a place would correctly say "Driving to … with …").
        payload = dict(tt_op.source_payload or {})
        payload.pop("destination_position_code", None)
        tt_op.source_payload = payload
        tt_op.save(update_fields=["source_payload"])
        working = self.action(tt.name)
        self.assertEqual(working["tag"], "Working")
        self.assertEqual(working["summary"], f"Working on {CONTAINER}")
        self.assertNotIn("frobnicate_leg", working["tag"])
        self.assertNotIn("frobnicate_leg", working["summary"])
        for leaked in (
            "qc_discharge", "qc_load", "execute_order_leg", "assign_handoff",
        ):
            self.assertNotIn(leaked, working["tag"])
            self.assertNotIn(leaked, working["summary"])

    def test_tt_hand_over_line_uses_yard_transfer_point(self):
        qc_cmd, tt, tt_cmd = self.run_h1()
        self.transfer_h1(qc_cmd, tt_cmd)
        # Q18: H2 assign_handoff is issued only after H1 has transferred.
        dispatch_next_operation(self.order.pk)
        action = self.action(tt.name)
        if action["command_type"] == "assign_handoff":
            self.assertEqual(action["tag"], "Hand-off")
            self.assertEqual(
                action["summary"],
                f"Handing over {CONTAINER} to RTG01 at BLOCK01-TL.01",
            )
        else:
            self.assertEqual(action["tag"], "Driving")
            self.assertEqual(
                action["summary"],
                f"Driving to BLOCK01-TL.01 to hand over {CONTAINER} to RTG01",
            )
        self.assertNotIn("to hand ", action["summary"])
        self.assertNotIn("QC01-L1.01", action["summary"])


CONSOLE_CONTEXT_KEYS = (
    "equipment", "selected", "form", "map_data", "stale_before",
    "site_id", "site_options", "selected_current_action",
    "selected_action_summary", "selected_action_details",
)


class EquipmentConsoleCurrentActionTests(HandoffTestBase):
    """POL-2: first-paint current_action on GET /equipment/."""

    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(
            username="dispatcher",
            password="secret",
        )
        self.client.force_login(self.user)

    def console(self, **params):
        return self.client.get(reverse("equipment-console-list"), params)

    def live_actions_by_id(self):
        body = self.client.get(LIVE_URL).json()
        return {row["id"]: row["current_action"] for row in body["equipment"]}

    def assert_console_matches_live(self, response, live_actions):
        self.assertEqual(response.status_code, 200)
        for key in CONSOLE_CONTEXT_KEYS:
            self.assertIn(key, response.context, key)
        equipment = list(response.context["equipment"])
        self.assertEqual({item.pk for item in equipment}, set(live_actions))
        for item in equipment:
            self.assertEqual(item.current_action, live_actions[item.pk], item.name)
        selected = response.context["selected"]
        selected_action = response.context["selected_current_action"]
        if selected is None:
            self.assertIsNone(selected_action)
            self.assertEqual(response.context["selected_action_summary"], action_summary_for(None))
            self.assertEqual(response.context["selected_action_details"], [])
        else:
            self.assertEqual(selected_action, selected.current_action)
            self.assertEqual(selected_action, live_actions[selected.pk])
            self.assertEqual(
                response.context["selected_action_summary"],
                action_summary_for(selected.current_action),
            )
            self.assertEqual(
                response.context["selected_action_details"],
                action_details_for(selected.current_action, selected.site),
            )
        map_by_id = {entry["id"]: entry for entry in response.context["map_data"]}
        for item in equipment:
            summary = item.action_summary
            self.assertEqual(summary, action_summary_for(item.current_action), item.name)
            if item.latitude is None or item.longitude is None:
                self.assertNotIn(item.pk, map_by_id)
            else:
                entry = map_by_id[item.pk]
                self.assertEqual(entry["current_action"], live_actions[item.pk], item.name)
                self.assertEqual(entry["action_tag"], summary["tag"], item.name)
                self.assertEqual(
                    entry["action_category"],
                    summary["category"] if summary["tag"] else "",
                    item.name,
                )

    def test_console_context_matches_live_json_when_idle(self):
        response = self.console()
        self.assert_console_matches_live(response, self.live_actions_by_id())
        for item in response.context["equipment"]:
            self.assertEqual(item.current_action["status"], "idle")
            self.assertEqual(item.current_action["tag"], "Idle")
        self.assertIsNotNone(response.context["selected"])
        self.assertEqual(
            response.context["selected_current_action"],
            response.context["selected"].current_action,
        )

    def test_console_context_matches_live_json_after_dispatch(self):
        dispatch_next_operation(self.order.pk)
        tt = self.chosen_tt()
        response = self.console()
        self.assert_console_matches_live(response, self.live_actions_by_id())
        by_name = {item.name: item.current_action for item in response.context["equipment"]}
        self.assertEqual(by_name["QC01"]["status"], DispatchAssignment.ASSIGNED)
        self.assertEqual(by_name["QC01"]["tag"], "Assigned")
        self.assertEqual(by_name[tt.name]["status"], DispatchAssignment.ASSIGNED)
        self.assertEqual(by_name[tt.name]["handoff_role"], Handoff.RECEIVER)
        self.assertEqual(by_name["RTG01"]["status"], "idle")

        selected_response = self.console(equipment=tt.pk)
        self.assert_console_matches_live(selected_response, self.live_actions_by_id())
        self.assertEqual(selected_response.context["selected"].pk, tt.pk)
        self.assertEqual(
            selected_response.context["selected_current_action"],
            by_name[tt.name],
        )

    def test_console_selected_current_action_is_none_when_empty(self):
        empty_site = SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=self.enterprise,
            source_location_id=99, code="empty-terminal", name="Empty Terminal",
        )
        response = self.console(site_id=empty_site.pk)
        self.assertEqual(list(response.context["equipment"]), [])
        self.assertIsNone(response.context["selected"])
        self.assertIsNone(response.context["selected_current_action"])
        self.assertEqual(response.context["map_data"], [])
        self.assertEqual(response.context["site_id"], str(empty_site.pk))

    def test_console_current_action_has_no_n_plus_one_queries(self):
        dispatch_next_operation(self.order.pk)
        # Warm the auth/session queries so the measured counts are stable.
        self.assertEqual(self.console().status_code, 200)
        with CaptureQueriesContext(connection) as baseline_ctx:
            baseline_response = self.console()
        self.assertEqual(baseline_response.status_code, 200)
        baseline = len(baseline_ctx.captured_queries)
        self.assertGreater(baseline, 0)

        for index in range(8):
            self._add_assigned_truck(100 + index, f"TT{20 + index}", 200 + index)

        with CaptureQueriesContext(connection) as grown_ctx:
            grown_response = self.console()
        self.assertEqual(grown_response.status_code, 200)
        self.assertGreaterEqual(len(grown_response.context["equipment"]), 12)
        active = [
            item for item in grown_response.context["equipment"]
            if item.current_action["status"] in {
                DispatchAssignment.ASSIGNED,
                DispatchAssignment.ACCEPTED,
                DispatchAssignment.EXECUTING,
            }
        ]
        self.assertGreaterEqual(len(active), 10)
        self.assertEqual(len(grown_ctx.captured_queries), baseline)

    def test_console_html_shows_assigned_action_after_dispatch(self):
        dispatch_next_operation(self.order.pk)
        tt = self.chosen_tt()
        response = self.console(equipment=tt.pk)
        html = response.content.decode()
        action = response.context["selected_current_action"]
        summary = response.context["selected_action_summary"]
        self.assertTrue(summary["tag"])
        self.assertIn(
            f'<span class="action-tag action-{summary["category"]}" data-role="action-tag-detail" title="{summary["summary"]}">{summary["tag"]}</span>',
            html,
        )
        self.assertIn(
            f'<p class="action-summary" data-role="action-summary">{summary["summary"]}</p>',
            html,
        )
        self.assertNotIn("Loading current action…", html)
        self.assertNotIn("Running", html[html.index('data-role="current-action"'):html.index('data-role="live-facts"')])
        if action["tag"] == "Waiting":
            self.assertIn("action-wait", html)
        details = response.context["selected_action_details"]
        if details:
            self.assertIn('data-role="action-details">', html)
            for entry in details:
                self.assertIn(f"<dt>{entry['label']}</dt>", html)
                self.assertIn(f"<dd>{entry['value']}</dd>", html)
        else:
            self.assertRegex(html, r'<dl class="action-details" data-role="action-details" hidden>')

    def _add_assigned_truck(self, che_id, name, order_id):

        che = self.che(che_id, name, TT_TYPE, "TT")
        order = ExecutionOrder.objects.create(
            tos_order_id=order_id, site=self.site, released_at=timezone.now(),
            container_number=CONTAINER,
        )
        giver_op = ExecutionOperation.objects.create(
            order=order, tos_leg_id=order_id * 100 + 1, sequence=1,
            kind=ExecutionOperation.MOVE,
        )
        recv_op = ExecutionOperation.objects.create(
            order=order, tos_leg_id=order_id * 100 + 2, sequence=2,
            kind=ExecutionOperation.MOVE,
        )
        assignment = DispatchAssignment.objects.create(
            operation=recv_op, equipment=che, status=DispatchAssignment.ASSIGNED,
        )
        EquipmentCommand.objects.create(
            assignment=assignment,
            command_type="execute_order_leg",
            topic="spBv1.0/test/DCMD/x",
        )
        Handoff.objects.create(
            handoff_id=uuid.uuid4(),
            simulation_session=self.session,
            order=order,
            giver_operation=giver_op,
            receiver_operation=recv_op,
            giver_equipment=self.qc,
            receiver_equipment=che,
        )
        return che
