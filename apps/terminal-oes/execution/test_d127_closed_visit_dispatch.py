"""D-127 (Yael, 4 A): OES does not dispatch a released work instruction of a
vessel visit that is no longer In Operation (forced to Work complete, or Departed).

OES has no visits of its own. Two additive, backward-compatible inputs give it
what it needs:

* MiniTOS adds 'carrier_visit_ids' (the vessel visits the order is tied to,
  D-113 rules) to 'data.order' of scms.order.released.v1;
* OES now consumes the existing scms.visit.status_changed.v1 carrier-visit
  events into a small projection (latest status per visit, by aggregate
  revision).

dispatch_next_operation refuses a released order (nothing dispatched yet) whose
tied visit is Complete or Departed with code 'visit_not_in_operation' (409 on
the APIs, skipped by the auto-dispatch sweep). An order already in progress
keeps going (conservative: a box already lifted is not stranded). An order
released before this change (no 'carrier_visit_ids') dispatches as before.
"""

import json
import uuid
from pathlib import Path
from unittest import SkipTest

from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import CarrierVisitProjection, EquipmentCommand, ExecutionOrder, InboxEvent
from .services import auto_dispatch
from .services.dispatch import dispatch_next_operation
from .services.messages import process_message
from .test_auto_dispatch import AutoDispatchTestBase
from .test_dispatch_api import DispatchNextApiTestBase
from .uns import subscriptions

VISIT_ID = 7
CODE = "visit_not_in_operation"


class VisitEventsMixin:
    def visit_event(self, to_status, revision, *, visit_id=VISIT_ID, entity_type="carrier_visit",
                    from_status=None, event_id=None):
        payload = self.visit_payload(
            to_status, revision, visit_id=visit_id, entity_type=entity_type,
            from_status=from_status, event_id=event_id,
        )
        segment = "carrier-visits" if entity_type == "carrier_visit" else "container-visits"
        topic = f"scms/v2/enterprise-a/site-a/tos/{segment}/{visit_id}/status-changed"
        return process_message(topic, json.dumps(payload).encode("utf-8"))

    def visit_payload(self, to_status, revision, *, visit_id=VISIT_ID, entity_type="carrier_visit",
                      from_status=None, event_id=None):
        return {
            "schema": "scms.visit.status_changed.v1",
            "event_id": str(event_id or uuid.uuid4()),
            "occurred_at": timezone.now().isoformat(),
            "enterprise": {"id": str(self.enterprise.source_id), "code": "enterprise-a",
                           "name": "Enterprise A"},
            "site": {"id": str(self.site.source_id), "code": "site-a", "name": "Site A",
                     "source_location_id": 1},
            "terminal": {"id": 1, "code": "terminal-1"},
            "aggregate": {"type": entity_type, "id": visit_id, "revision": revision},
            "correlation_id": str(uuid.uuid4()),
            "causation_id": None,
            "data": {
                "entity_type": entity_type,
                "entity_id": visit_id,
                "entity_code": "V001",
                "from_status": from_status,
                "to_status": to_status,
                "sim_time_ms": None,
                "source": "minitos.admin",
                entity_type: {"visit_type": "Vessel", "vessel_name": None},
            },
        }

    def tie(self, order, *visit_ids):
        payload = dict(order.source_payload)
        payload["carrier_visit_ids"] = list(visit_ids)
        ExecutionOrder.objects.filter(pk=order.pk).update(source_payload=payload)
        order.refresh_from_db()

    def close_visit(self, status="Complete", revision=5, visit_id=VISIT_ID):
        self.visit_event("InOperation", revision - 1, visit_id=visit_id)
        self.visit_event(status, revision, visit_id=visit_id, from_status="InOperation")


class VisitStatusProjectionTests(VisitEventsMixin, DispatchNextApiTestBase):
    def test_oes_subscribes_to_carrier_visit_status_events(self):
        topics = [topic for topic, _ in subscriptions()]
        self.assertIn("scms/v2/+/+/tos/carrier-visits/+/status-changed", topics)

    def test_the_consumed_payload_matches_the_shared_schema(self):
        schema_path = (
            Path(__file__).resolve().parents[3] / "contracts" / "schemas"
            / "scms.visit.status_changed.v1.schema.json"
        )
        if not schema_path.exists():
            raise SkipTest("contracts/ is not in this checkout (Docker image)")
        try:
            import jsonschema
        except ImportError as exc:  # not in the OES requirements; MiniTOS validates the producer
            raise SkipTest("jsonschema is not installed in this environment") from exc

        schema = json.loads(schema_path.read_text())
        jsonschema.validate(self.visit_payload("Complete", 5, from_status="InOperation"), schema)

    def test_projection_keeps_the_latest_status_by_revision(self):
        self.visit_event("Arrived", 1)
        self.visit_event("InOperation", 2)
        self.visit_event("Complete", 3)
        self.visit_event("InOperation", 2)  # late duplicate of an older revision
        row = CarrierVisitProjection.objects.get(site=self.site, source_visit_id=VISIT_ID)
        self.assertEqual((row.status, row.revision), ("Complete", 3))
        self.assertTrue(row.is_closed)

    def test_same_event_twice_is_idempotent(self):
        event_id = uuid.uuid4()
        self.visit_event("Complete", 3, event_id=event_id)
        self.visit_event("Complete", 3, event_id=event_id)
        self.assertEqual(CarrierVisitProjection.objects.count(), 1)
        self.assertEqual(InboxEvent.objects.filter(event_id=event_id).count(), 1)

    def test_container_visit_events_are_ignored(self):
        self.assertIsNone(self.visit_event("OnEquipment", 2, entity_type="container_visit"))
        self.assertFalse(CarrierVisitProjection.objects.exists())

    def test_released_order_keeps_its_carrier_visit_ids(self):
        self.tie(self.order, VISIT_ID)
        self.assertEqual(self.order.source_payload["carrier_visit_ids"], [VISIT_ID])


class ClosedVisitDispatchTests(VisitEventsMixin, DispatchNextApiTestBase):
    def setUp(self):
        super().setUp()
        self.tie(self.order, VISIT_ID)

    def assert_not_dispatched(self):
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ExecutionOrder.RELEASED)
        self.assertFalse(EquipmentCommand.objects.exists())
        self.assertEqual(self.dcmd_count(), 0)

    def test_api_refuses_dispatch_after_forced_work_complete(self):
        self.close_visit("Complete")
        response = self.post(self.order.pk)
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.data["code"], CODE)
        self.assertIn("In Operation", response.data["detail"])
        self.assert_not_dispatched()

    def test_service_refuses_dispatch_after_departed(self):
        self.close_visit("Departed")
        with self.assertRaises(ValidationError) as caught:
            dispatch_next_operation(self.order.pk)
        self.assertEqual(caught.exception.code, CODE)
        self.assert_not_dispatched()

    def test_in_operation_visit_dispatches_as_before(self):
        self.visit_event("InOperation", 4)
        response = self.post(self.order.pk)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data["status"], ExecutionOrder.IN_PROGRESS)

    def test_unknown_visit_status_dispatches_as_before(self):
        response = self.post(self.order.pk)
        self.assertEqual(response.status_code, 201, response.content)

    def test_order_released_before_d127_dispatches_as_before(self):
        payload = dict(self.order.source_payload)
        payload.pop("carrier_visit_ids")
        ExecutionOrder.objects.filter(pk=self.order.pk).update(source_payload=payload)
        self.close_visit("Complete")
        response = self.post(self.order.pk)
        self.assertEqual(response.status_code, 201, response.content)

    def test_other_closed_visit_does_not_block(self):
        self.close_visit("Departed", visit_id=VISIT_ID + 1)
        response = self.post(self.order.pk)
        self.assertEqual(response.status_code, 201, response.content)

    def test_order_already_in_progress_keeps_going(self):
        # Conservative (pending Yael): a started move is not stranded.
        self.assertEqual(self.post(self.order.pk).status_code, 201)
        self.close_visit("Complete")
        response = self.post(self.order.pk)
        self.assertIn(response.status_code, {200, 201}, response.content)
        self.assertNotEqual(response.data.get("code"), CODE)


class ClosedVisitAutoDispatchTests(VisitEventsMixin, AutoDispatchTestBase):
    def test_sweep_skips_the_closed_visit_order_and_dispatches_the_other(self):
        self.tie(self.box1, VISIT_ID)
        self.tie(self.box2, VISIT_ID + 1)
        self.close_visit("Complete")
        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["auto_dispatch_enabled"])
        result = auto_dispatch.auto_dispatch_sweep(self.site.pk)
        self.assertEqual(result.skipped.get(self.box1.pk), CODE)
        self.assertIn(self.box2.pk, result.dispatched_order_ids)
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.RELEASED)
