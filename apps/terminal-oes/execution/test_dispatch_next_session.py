"""POL-12 / D-101: session POST /equipment/dispatch-next.json."""

import json
import uuid

from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from .models import EquipmentCommand, EquipmentState, ExecutionOrder, Handoff, SiteProjection
from .test_handoffs import HandoffTestBase


class DispatchNextSessionTests(HandoffTestBase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="pol12-dispatch", password="test-password")
        self.client.force_login(self.user)
        self.url = reverse("equipment-dispatch-next")

    def post(self, data=None, *, client=None, content_type="application/json", **extra):
        body = json.dumps({} if data is None else data) if content_type == "application/json" else (data or {})
        return (client or self.client).post(self.url, body, content_type=content_type, **extra)

    def test_anonymous_is_redirected(self):
        client = Client()
        response = self.post(client=client)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_unknown_site_or_order_is_404(self):
        self.assertEqual(self.post({"site_id": 999999}).status_code, 404)
        self.assertEqual(self.post({"order_id": 999999}).status_code, 404)
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_order_on_another_site_is_404(self):
        other = SiteProjection.objects.create(
            source_id=uuid.UUID("0b0b0b0b-0000-4000-8000-000000000099"),
            enterprise=self.enterprise, source_location_id=99, code="site-b", name="Site B",
            lifecycle_status="published", projection_status=SiteProjection.READY,
            source_revision=1, snapshot_checksum="b" * 64,
        )
        response = self.post({"site_id": other.pk, "order_id": self.order.pk})
        self.assertEqual(response.status_code, 404, response.content)
        self.assertEqual(response.json()["reason"], "unknown_order")
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_no_dispatchable_order_is_200(self):
        ExecutionOrder.objects.filter(pk=self.order.pk).update(status=ExecutionOrder.PLANNED)
        response = self.post({"site_id": self.site.pk})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {
            "dispatched": False,
            "reason": "no_dispatchable_order",
            "detail": "No released or in-progress order is ready to dispatch.",
        })
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_dispatches_h1_then_h2_after_transfer(self):
        response = self.post({"site_id": self.site.pk})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["dispatched"])
        self.assertEqual(body["order_id"], self.order.pk)
        self.assertEqual(body["tos_order_id"], self.order.tos_order_id)
        self.assertEqual(body["container_number"], self.order.container_number)
        self.assertEqual(body["status"], ExecutionOrder.IN_PROGRESS)
        self.assertEqual(body["operation_sequence"], 1)
        self.assertIsNotNone(body["handoff_id"])
        self.assertEqual(len(body["command_ids"]), 2)
        tt_name = self.chosen_tt().name
        self.assertEqual({che["name"] for che in body["ches"]}, {"QC01", tt_name})
        h1_command_ids = set(body["command_ids"])
        h1_handoff = body["handoff_id"]
        self.assertEqual(Handoff.objects.filter(handoff_id=h1_handoff).count(), 1)

        replay = self.post({"order_id": self.order.pk})
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertFalse(replay.json()["dispatched"])
        self.assertEqual(replay.json()["reason"], "waiting_for_handoff")
        self.assertEqual(EquipmentCommand.objects.exclude(command_type="cancel").count(), 2)

        qc_cmd = self.command_for(self.qc)
        tt_cmd = self.command_for(self.chosen_tt())
        self.transfer_h1(qc_cmd, tt_cmd)

        h2 = self.post({"order_id": self.order.pk})
        self.assertEqual(h2.status_code, 200, h2.content)
        h2_body = h2.json()
        self.assertTrue(h2_body["dispatched"])
        self.assertEqual(h2_body["operation_sequence"], 3)
        self.assertIsNotNone(h2_body["handoff_id"])
        self.assertNotEqual(h2_body["handoff_id"], h1_handoff)
        self.assertTrue(set(h2_body["command_ids"]).isdisjoint(h1_command_ids))
        self.assertEqual(len(h2_body["command_ids"]), 2)
        self.assertEqual({che["name"] for che in h2_body["ches"]}, {tt_name, "RTG01"})
        self.assertEqual(Handoff.objects.count(), 2)

    def test_no_equipment_is_409_without_partial_state(self):
        EquipmentState.objects.update(is_available=False)
        response = self.post({"order_id": self.order.pk})
        self.assertEqual(response.status_code, 409, response.content)
        body = response.json()
        self.assertEqual(body["reason"], "no_equipment")
        self.assertFalse(body["dispatched"])
        self.assertTrue(body["detail"])
        self.assertFalse(EquipmentCommand.objects.exists())
        self.assertFalse(Handoff.objects.exists())
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ExecutionOrder.RELEASED)

    def test_invalid_json_and_non_integer_ids_are_400(self):
        response = self.client.post(self.url, "{", content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_json")
        response = self.post({"site_id": "abc"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_request")
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_non_finite_json_ids_are_400(self):
        # QA S-1: json.loads accepts Infinity / 1e400 as inf; int(inf) is OverflowError.
        for body in (
            '{"site_id": Infinity}',
            '{"order_id": Infinity}',
            '{"equipment_id": Infinity}',
            '{"site_id": -Infinity}',
            '{"site_id": 1e400}',
        ):
            response = self.client.post(self.url, body, content_type="application/json")
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(response.json()["error"], "invalid_request", body)
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_post_without_csrf_token_is_refused(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(self.url, "{}", content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_post_with_csrf_token_is_accepted(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.get(reverse("equipment-console"))
        token = client.cookies["csrftoken"].value
        response = client.post(
            self.url, json.dumps({"site_id": self.site.pk}),
            content_type="application/json", HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["dispatched"])
