"""POL-1: ``GET /equipment/live.json`` session-auth snapshot and ETag polls."""

import uuid
from datetime import timedelta
from datetime import timezone as datetime_timezone

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (
    DispatchAssignment,
    EnterpriseProjection,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    SimulationSession,
    SiteProjection,
)
from .services.dispatch import dispatch_next_operation
from .test_handoffs import CONTAINER, HandoffTestBase


LIVE_URL = "/equipment/live.json"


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
        self.assertEqual(qc["tag"], "Hoisting")
        self.assertEqual(qc["summary"], f"Hoisting {CONTAINER} off the vessel")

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

        rtg = rows["RTG01"]["current_action"]
        self.assertEqual(rtg["status"], "idle")
        self.assertIsNone(rtg["idle_since"])
        self.assertIsNone(rtg["order_id"])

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
