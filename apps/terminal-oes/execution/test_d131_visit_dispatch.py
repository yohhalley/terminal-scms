"""D-131 (Yael, 21 Dec 2026): D-127 Q2 C, OES side.

MiniTOS may release a work instruction before its vessel visit is In Operation
(pre-planning). OES holds the dispatch until the visit is In Operation: manual
dispatch refuses a released order whose tied visit is projected as Created,
Announced or Arrived (code 'visit_not_in_operation', with a reason saying the
visit is not yet In Operation), and the auto-dispatch sweep skips it. Once the
visit is projected In Operation, dispatch succeeds. Closed visits (Complete,
Departed) keep the D-127 refusal. An order whose visit OES has no status for
still dispatches as before.
"""

from django.core.exceptions import ValidationError
from unittest import mock

from django.test import TestCase

from execution.models import CarrierVisitProjection, EquipmentCommand, ExecutionOrder
from execution.services import auto_dispatch
from execution.services.dispatch import dispatch_next_operation
from execution.test_d127_closed_visit_dispatch import CODE, VISIT_ID, VisitEventsMixin
from execution.test_auto_dispatch import AutoDispatchTestBase
from execution.test_dispatch_api import DispatchNextApiTestBase

PRE_IN_OPERATION = ("Created", "Announced", "Arrived")


class PreInOperationDispatchTests(VisitEventsMixin, DispatchNextApiTestBase):
    def setUp(self):
        super().setUp()
        self.tie(self.order, VISIT_ID)

    def assert_not_dispatched(self):
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ExecutionOrder.RELEASED)
        self.assertFalse(EquipmentCommand.objects.exists())

    def test_api_refuses_dispatch_before_in_operation(self):
        for revision, status in enumerate(PRE_IN_OPERATION, start=1):
            with self.subTest(status=status):
                self.visit_event(status, revision)
                response = self.post(self.order.pk)
                self.assertEqual(response.status_code, 409, (status, response.content))
                self.assertEqual(response.data["code"], CODE)
                detail = response.data["detail"]
                self.assertIn(f"{VISIT_ID} is {status}", detail)
                self.assertIn("not yet In Operation", detail)
                self.assert_not_dispatched()

    def test_service_refuses_dispatch_before_in_operation(self):
        self.visit_event("Arrived", 1)
        with self.assertRaises(ValidationError) as caught:
            dispatch_next_operation(self.order.pk)
        self.assertEqual(caught.exception.code, CODE)
        self.assertIn("not yet In Operation", " ".join(caught.exception.messages))
        self.assert_not_dispatched()

    def test_dispatch_succeeds_once_the_visit_is_in_operation(self):
        self.visit_event("Arrived", 1)
        self.assertEqual(self.post(self.order.pk).status_code, 409)
        self.assert_not_dispatched()
        self.visit_event("InOperation", 2, from_status="Arrived")
        response = self.post(self.order.pk)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.data["status"], ExecutionOrder.IN_PROGRESS)

    def test_closed_visit_keeps_the_d127_wording(self):
        self.close_visit("Complete")
        response = self.post(self.order.pk)
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.data["code"], CODE)
        self.assertIn(f"{VISIT_ID} is Complete", response.data["detail"])
        self.assertNotIn("not yet In Operation", response.data["detail"])

    def test_no_projection_still_dispatches(self):
        response = self.post(self.order.pk)
        self.assertEqual(response.status_code, 201, response.content)

    def test_order_already_in_progress_keeps_going_before_in_operation(self):
        # Q1 A stays as built: a started move finishes.
        self.assertEqual(self.post(self.order.pk).status_code, 201)
        self.visit_event("Arrived", 1)
        response = self.post(self.order.pk)
        self.assertIn(response.status_code, {200, 201}, response.content)
        self.assertNotEqual(response.data.get("code"), CODE)


class PreInOperationAutoDispatchTests(VisitEventsMixin, AutoDispatchTestBase):
    def test_sweep_skips_the_pre_in_operation_order_until_in_operation(self):
        self.tie(self.box1, VISIT_ID)
        self.tie(self.box2, VISIT_ID + 1)
        self.visit_event("Arrived", 1)
        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["auto_dispatch_enabled"])
        result = auto_dispatch.auto_dispatch_sweep(self.site.pk)
        self.assertEqual(result.skipped.get(self.box1.pk), CODE)
        self.assertIn(self.box2.pk, result.dispatched_order_ids)
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.RELEASED)



class VisitInOperationSweepTriggerTests(VisitEventsMixin, AutoDispatchTestBase):
    """#171 QA n-1 / n-2: the sweep scheduled by \`ingest_visit_status_changed\`.

    n-1: a visit that becomes In Operation schedules one auto-dispatch sweep
    (after commit), and other visit statuses do not.
    n-2: the decision uses the stored projection, so a stale In Operation event
    that the revision guard rejects (stored status Complete or Departed) does
    not schedule a sweep.
    """

    def setUp(self):
        super().setUp()
        self.site.auto_dispatch_enabled = True
        self.site.save(update_fields=["auto_dispatch_enabled"])
        self.tie(self.box1, VISIT_ID)

    def sweeps_for(self, *events):
        """Number of on-commit sweeps registered while ingesting \`events\`."""
        with mock.patch.object(
            auto_dispatch, "run_scheduled_sweep", wraps=auto_dispatch.run_scheduled_sweep,
        ) as sweep:
            with self.captureOnCommitCallbacks(execute=True):
                for args in events:
                    self.visit_event(*args[0], **args[1])
        return sweep.call_count

    def stored(self):
        projection = CarrierVisitProjection.objects.get(source_visit_id=VISIT_ID)
        return projection.status, projection.revision

    def test_in_operation_event_schedules_the_sweep_and_dispatches_the_held_order(self):
        self.visit_event("Arrived", 1)
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.RELEASED)
        count = self.sweeps_for((("InOperation", 2), {"from_status": "Arrived"}))
        self.assertEqual(count, 1)
        self.assertEqual(self.stored(), ("InOperation", 2))
        self.box1.refresh_from_db()
        self.assertEqual(self.box1.status, ExecutionOrder.IN_PROGRESS)

    def test_other_visit_statuses_do_not_schedule_the_sweep(self):
        for revision, status in enumerate(("Created", "Announced", "Arrived"), start=1):
            with self.subTest(status=status):
                self.assertEqual(self.sweeps_for(((status, revision), {})), 0)

    def test_first_event_in_operation_creates_the_projection_and_schedules_the_sweep(self):
        self.assertEqual(self.sweeps_for((("InOperation", 1), {})), 1)
        self.assertEqual(self.stored(), ("InOperation", 1))

    def test_stale_in_operation_event_after_close_does_not_schedule_the_sweep(self):
        for closed in ("Complete", "Departed"):
            with self.subTest(closed=closed):
                CarrierVisitProjection.objects.all().delete()
                self.visit_event("Arrived", 1)
                self.visit_event("InOperation", 2, from_status="Arrived")
                self.visit_event(closed, 6, from_status="InOperation")
                self.assertEqual(self.stored(), (closed, 6))
                count = self.sweeps_for((("InOperation", 3), {"from_status": "Arrived"}))
                self.assertEqual(self.stored(), (closed, 6))
                self.assertEqual(count, 0)
