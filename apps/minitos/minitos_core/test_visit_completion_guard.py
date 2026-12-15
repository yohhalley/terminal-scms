"""Record work complete guard: ``services.visit_completion`` and the transition API.

Yael's Q1 A (Cancelled is closed; Failed and skipped-by-simulator block, with a
reason count), Q2 A (every order tied to the vessel visit blocks, yard-only
moves do not), Q4 A (the status label reads "Work complete", the stored value
stays "Complete") and the TL's Q3 (one shared service check, used by the panel
and by ``transition_visit_status``, JSON 409 ``open_work_instructions``).
The QA known gap on #132 (the ViewSet PUT/PATCH, the Django admin and a direct
``save()`` could still set Complete with open work) is closed by
``enforce_work_complete_guard`` in ``CarrierVisit.save()`` and ``clean()``.
"""

import uuid
from datetime import UTC, datetime
from unittest import mock

from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError as DjangoValidationError
from django.test import RequestFactory, TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from minitos_core.models import (
    CarrierVisit, ContainerVisit, ExecutionSkip, LayoutVersion, Location, OperationalPosition, Order,
    VisitStatusTransitionError, WorkQueue,
)
from minitos_core.serializers import CarrierVisitSerializer
from minitos_core.services import visit_completion
from minitos_core.services.visit_completion import OPEN_WORK_INSTRUCTIONS, OpenWork


class OrderFixtureMixin:
    """A terminal with one in-operation vessel visit and helpers that tie orders to it."""

    def make_fixture(self):
        self.location = Location.objects.create(
            name="Guard Terminal", location_type="TL", latitude=41.35, longitude=2.17,
            map_origin_latitude=41.35, map_origin_longitude=2.17, timezone="UTC",
        )
        self.layout = LayoutVersion.objects.create(location=self.location, version=1)
        self.visit = CarrierVisit.objects.create(
            name="V001", status=CarrierVisit.IN_OPERATION, location=self.location,
        )
        self.other_visit = CarrierVisit.objects.create(
            name="V002", status=CarrierVisit.IN_OPERATION, location=self.location,
        )

    def container(self, ib=None, ob=None):
        return ContainerVisit.objects.create(ib_carrier=ib, ob_carrier=ob, location=self.location)

    def discharge(self, status=Order.PLANNED, visit=None, **extra):
        return Order.objects.create(
            order_type=Order.MOVE_IN, status=status,
            container_number=self.container(ib=visit or self.visit), **extra,
        )

    def load(self, status=Order.PLANNED, visit=None, **extra):
        return Order.objects.create(
            order_type=Order.MOVE_OUT, status=status,
            container_number=self.container(ib=None, ob=visit or self.visit), **extra,
        )

    def vessel_slot(self, code, visit_name="V001"):
        return OperationalPosition.objects.create(
            layout_version=self.layout, code=code, name="slot",
            position_kind=OperationalPosition.VESSEL_SLOT,
            logical_address={"carrier_visit": visit_name, "stow": "0330682"},
        )

    def yard_slot(self, code):
        return OperationalPosition.objects.create(
            layout_version=self.layout, code=code, name="yard",
            position_kind=OperationalPosition.YARD_SLOT,
        )

    def skip_row(self, order):
        return ExecutionSkip.objects.create(
            skip_id=uuid.uuid4(), order=order, reason="SIMULATOR_FAILURE", wait="W1",
            skipped_step="qc_cycle", stuck_since_ms=1000, occurred_at=datetime(2026, 12, 1, tzinfo=UTC),
        )


class OpenWorkRaceMixin:
    """Simulate an order that changes after a pre-check (QA S-1 on #147).

    ``open_work`` returns an empty ``OpenWork`` for its first ``misses`` calls
    and the real count afterwards, so the later guard (the serializer or the
    model's check in ``save()``) is the first to see the open order.
    """

    def open_work_missing_on(self, *missed_calls):
        """``open_work`` returns an empty ``OpenWork`` on the given 1-based call
        numbers and the real count on every other call."""
        real = visit_completion.open_work
        calls = []

        def fake(visit):
            calls.append(visit)
            return OpenWork() if len(calls) in missed_calls else real(visit)

        return mock.patch.object(visit_completion, "open_work", fake), calls


class ClosedStatesTests(OrderFixtureMixin, TestCase):
    """Q1 A."""

    def setUp(self):
        self.make_fixture()

    def work(self):
        return visit_completion.open_work(self.visit)

    def test_no_orders_is_nothing_open(self):
        self.assertEqual(self.work(), OpenWork())

    def test_complete_and_cancelled_are_closed(self):
        self.discharge(Order.COMPLETE)
        self.discharge(Order.CANCELLED)
        self.assertEqual(self.work(), OpenWork(open=0, failed=0, skipped=0))

    def test_draft_planned_released_and_in_progress_are_open(self):
        for order_status in (Order.DRAFT, Order.PLANNED, Order.RELEASED, Order.IN_PROGRESS):
            self.discharge(order_status)
        self.assertEqual(self.work(), OpenWork(open=4))

    def test_failed_blocks_and_is_counted_as_failed(self):
        self.discharge(Order.FAILED)
        self.assertEqual(self.work(), OpenWork(failed=1))

    def test_complete_with_the_simulator_skip_flag_blocks_as_skipped(self):
        self.discharge(Order.COMPLETE, skipped_by_simulator=True)
        self.assertEqual(self.work(), OpenWork(skipped=1))

    def test_complete_with_an_execution_skip_row_blocks_as_skipped(self):
        order = self.discharge(Order.COMPLETE)
        self.skip_row(order)
        self.skip_row(order)  # two skips on one order still count it once
        self.assertEqual(self.work(), OpenWork(skipped=1))

    def test_a_cancelled_order_stays_closed_even_with_a_skip_row(self):
        order = self.discharge(Order.CANCELLED)
        self.skip_row(order)
        self.assertEqual(self.work(), OpenWork())

    def test_an_order_still_running_after_a_skip_counts_as_open(self):
        self.discharge(Order.IN_PROGRESS, skipped_by_simulator=True)
        self.assertEqual(self.work(), OpenWork(open=1))

    def test_reason_counts_add_up_to_the_total_and_read_without_zero_parts(self):
        self.discharge(Order.PLANNED)
        self.discharge(Order.RELEASED)
        self.discharge(Order.FAILED)
        self.discharge(Order.COMPLETE, skipped_by_simulator=True)
        self.discharge(Order.COMPLETE)
        work = self.work()
        self.assertEqual(work.as_dict(), {"open": 2, "failed": 1, "skipped": 1, "total": 4})
        self.assertEqual(work.reasons_text(), "2 open, 1 failed, 1 skipped by simulator")
        self.assertEqual(
            visit_completion.blocked_reason(work),
            "Cannot record work complete while 4 work instructions are not Done (2 open, 1 failed, 1 skipped by simulator).",
        )
        self.assertEqual(
            visit_completion.blocked_reason(OpenWork(failed=1)),
            "Cannot record work complete while 1 work instruction is not Done (1 failed).",
        )


class TiedOrdersTests(OrderFixtureMixin, TestCase):
    """Q2 A: every order tied to the vessel visit blocks, yard-only moves do not."""

    def setUp(self):
        self.make_fixture()

    def work(self, visit=None):
        return visit_completion.open_work(visit or self.visit)

    def test_discharge_and_load_orders_of_the_visit_block(self):
        self.discharge(Order.PLANNED)
        self.load(Order.RELEASED)
        self.assertEqual(self.work(), OpenWork(open=2))

    def test_orders_of_another_visit_do_not_block(self):
        self.discharge(Order.PLANNED, visit=self.other_visit)
        self.load(Order.PLANNED, visit=self.other_visit)
        self.assertEqual(self.work(), OpenWork())
        self.assertEqual(self.work(self.other_visit), OpenWork(open=2))

    def test_an_order_on_a_work_queue_of_the_visit_blocks_whatever_its_type(self):
        queue = WorkQueue.objects.create(name="QC01-V001", carrier_visit=self.visit, location=self.location)
        Order.objects.create(order_type=Order.SHIFT, status=Order.PLANNED, work_queue=queue)
        self.assertEqual(self.work(), OpenWork(open=1))

    def test_a_restow_between_vessel_slots_of_the_visit_blocks(self):
        Order.objects.create(
            order_type=Order.SHIFT, status=Order.PLANNED,
            from_position=self.vessel_slot("V001.A"), to_position=self.vessel_slot("V001.B"),
        )
        self.assertEqual(self.work(), OpenWork(open=1))
        self.assertEqual(self.work(self.other_visit), OpenWork())

    def test_a_vessel_slot_of_another_visit_does_not_block(self):
        Order.objects.create(
            order_type=Order.SHIFT, status=Order.PLANNED,
            from_position=self.vessel_slot("V002.A", visit_name="V002"),
        )
        self.assertEqual(self.work(), OpenWork())
        self.assertEqual(self.work(self.other_visit), OpenWork(open=1))

    def test_yard_only_moves_never_block(self):
        yard_a, yard_b = self.yard_slot("BLOCK01.1"), self.yard_slot("BLOCK01.2")
        Order.objects.create(order_type=Order.HOUSEKEEPING, status=Order.PLANNED, from_position=yard_a, to_position=yard_b)
        Order.objects.create(order_type=Order.SHIFT, status=Order.PLANNED, from_position=yard_a, to_position=yard_b)
        # A yard move of a box that was discharged from this visit earlier is still yard-only.
        Order.objects.create(
            order_type=Order.HOUSEKEEPING, status=Order.PLANNED,
            container_number=self.container(ib=self.visit), from_position=yard_a, to_position=yard_b,
        )
        # So is a gate move out of a discharged box (a Move Out whose outbound carrier is not the vessel).
        Order.objects.create(
            order_type=Order.MOVE_OUT, status=Order.PLANNED,
            container_number=self.container(ib=self.visit, ob=None),
        )
        self.assertEqual(self.work(), OpenWork())

    def test_an_order_tied_two_ways_is_counted_once(self):
        queue = WorkQueue.objects.create(name="QC01-V001", carrier_visit=self.visit, location=self.location)
        self.discharge(Order.PLANNED, work_queue=queue, from_position=self.vessel_slot("V001.A"))
        self.assertEqual(self.work(), OpenWork(open=1))

    def test_an_order_that_only_ends_in_a_vessel_slot_of_the_visit_blocks(self):
        # QA S-1 (L5): the to_position side of the vessel-slot link, on its own.
        Order.objects.create(
            order_type=Order.SHIFT, status=Order.PLANNED, to_position=self.vessel_slot("V001.B"),
        )
        self.assertEqual(self.work(), OpenWork(open=1))

    def test_an_order_from_a_yard_slot_to_a_vessel_slot_of_the_visit_blocks(self):
        # QA S-1 (L5): a load from the yard onto the vessel, tied only by its to_position.
        Order.objects.create(
            order_type=Order.SHIFT, status=Order.PLANNED,
            from_position=self.yard_slot("BLOCK01.3"), to_position=self.vessel_slot("V001.C"),
        )
        self.assertEqual(self.work(), OpenWork(open=1))
        self.assertEqual(self.work(self.other_visit), OpenWork())

    def test_two_visits_in_one_call_each_get_only_their_own_orders(self):
        # QA S-1 (L9, V8): per-visit attribution when several visits are counted together.
        third = CarrierVisit.objects.create(
            name="V003", status=CarrierVisit.IN_OPERATION, location=self.location,
        )
        self.discharge(Order.PLANNED)                                   # V001
        self.load(Order.FAILED, visit=self.other_visit)                 # V002
        self.discharge(Order.COMPLETE, visit=self.other_visit, skipped_by_simulator=True)  # V002
        Order.objects.create(                                           # V003, to side only
            order_type=Order.SHIFT, status=Order.RELEASED,
            to_position=self.vessel_slot("V003.A", visit_name="V003"),
        )
        Order.objects.create(                                           # V001 by slot, V002 never
            order_type=Order.SHIFT, status=Order.PLANNED,
            from_position=self.vessel_slot("V001.A"),
        )
        result = visit_completion.open_work_for_visits([self.visit, self.other_visit, third])
        self.assertEqual(result[self.visit.pk], OpenWork(open=2))
        self.assertEqual(result[self.other_visit.pk], OpenWork(failed=1, skipped=1))
        self.assertEqual(result[third.pk], OpenWork(open=1))

    def test_yard_orders_on_an_export_box_booked_on_the_visit_do_not_block(self):
        # QA S-1 (C2): a yard Shift or Housekeeping of a box whose ob_carrier is the visit is
        # still yard-only. Only the box's Move Out ties it to the visit.
        yard_a, yard_b = self.yard_slot("BLOCK01.4"), self.yard_slot("BLOCK01.5")
        export_box = self.container(ob=self.visit)
        Order.objects.create(
            order_type=Order.SHIFT, status=Order.PLANNED, container_number=export_box,
            from_position=yard_a, to_position=yard_b,
        )
        Order.objects.create(
            order_type=Order.HOUSEKEEPING, status=Order.FAILED, container_number=export_box,
            from_position=yard_b, to_position=yard_a,
        )
        self.assertEqual(self.work(), OpenWork())
        Order.objects.create(order_type=Order.MOVE_OUT, status=Order.PLANNED, container_number=export_box)
        self.assertEqual(self.work(), OpenWork(open=1))

    def test_one_order_query_for_any_number_of_visits(self):
        for index in range(3):
            self.discharge(Order.PLANNED)
            self.load(Order.FAILED)
        with self.assertNumQueries(1):
            result = visit_completion.open_work_for_visits([self.visit, self.other_visit])
        self.assertEqual(result[self.visit.pk], OpenWork(open=3, failed=3))
        self.assertEqual(result[self.other_visit.pk], OpenWork())
        self.assertEqual(visit_completion.open_work_for_visits([]), {})


class PassesThroughWorkCompleteTests(TestCase):
    def test_the_step_into_complete_and_any_jump_past_it(self):
        check = visit_completion.passes_through_work_complete
        self.assertTrue(check("InOperation", "Complete"))
        self.assertTrue(check("InOperation", "Departed"))  # only reachable while skips are allowed
        self.assertTrue(check("Arrived", "Complete"))
        self.assertFalse(check("Complete", "Departed"))
        self.assertFalse(check("Arrived", "InOperation"))
        self.assertFalse(check("Departed", "Complete"))
        self.assertFalse(check("InOperation", "Sunk"))


class TransitionApiGuardTests(OrderFixtureMixin, APITestCase):
    """Q3: the API refuses with JSON 409 open_work_instructions."""

    def setUp(self):
        self.make_fixture()
        self.client = APIClient()
        self.client.force_authenticate(user=User.objects.create_user(username="guard", password="test-password"))

    def post(self, new_status="Complete", visit=None):
        return self.client.post(
            reverse("minitos_core:transition_visit_status", args=[(visit or self.visit).pk]),
            {"status": new_status}, format="json",
        )

    def test_open_work_is_a_409_with_the_code_and_the_counts_and_the_visit_is_unchanged(self):
        self.discharge(Order.PLANNED)
        self.load(Order.FAILED)
        self.discharge(Order.COMPLETE, skipped_by_simulator=True)
        self.discharge(Order.COMPLETE)
        response = self.post()
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT, response.content)
        self.assertFalse(response.data["success"])
        self.assertEqual(response.data["code"], OPEN_WORK_INSTRUCTIONS)
        self.assertEqual(response.data["open_work"], {"open": 1, "failed": 1, "skipped": 1, "total": 3})
        self.assertEqual(response.data["from_status"], "InOperation")
        self.assertEqual(response.data["to_status"], "Complete")
        self.assertEqual(
            response.data["message"],
            "Visit V001 cannot move to Work complete while 3 work instructions are not Done "
            "(1 open, 1 failed, 1 skipped by simulator).",
        )
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)

    def test_cancelled_and_complete_orders_do_not_block(self):
        self.discharge(Order.COMPLETE)
        self.load(Order.CANCELLED)
        response = self.post()
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.COMPLETE)

    def test_a_visit_with_no_orders_can_complete(self):
        self.assertEqual(self.post().status_code, status.HTTP_200_OK)

    def test_yard_only_orders_do_not_block_the_api_either(self):
        Order.objects.create(order_type=Order.HOUSEKEEPING, status=Order.PLANNED)
        self.assertEqual(self.post().status_code, status.HTTP_200_OK)

    def test_departed_from_complete_is_not_guarded(self):
        self.visit.status = CarrierVisit.COMPLETE
        self.visit.save()
        self.discharge(Order.PLANNED)
        self.assertEqual(self.post("Departed").status_code, status.HTTP_200_OK)

    def test_a_jump_to_departed_cannot_go_round_the_guard_while_skips_are_allowed(self):
        self.discharge(Order.PLANNED)
        with mock.patch.object(CarrierVisit, "REFUSE_SKIPPED_STEPS", False):
            response = self.post("Departed")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.data["code"], OPEN_WORK_INSTRUCTIONS)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)

    def test_a_refused_jump_to_departed_names_departed_not_work_complete(self):
        # QA m-2 / TL n-2: the refusal text names the status the caller asked for.
        self.discharge(Order.PLANNED)
        with mock.patch.object(CarrierVisit, "REFUSE_SKIPPED_STEPS", False):
            response = self.post("Departed")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.data["code"], OPEN_WORK_INSTRUCTIONS)
        self.assertEqual(response.data["to_status"], "Departed")
        self.assertEqual(
            response.data["message"],
            "Visit V001 cannot move to Departed while 1 work instruction is not Done (1 open).",
        )

    def test_a_refused_complete_still_reads_work_complete(self):
        self.discharge(Order.PLANNED)
        response = self.post("Complete")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(
            response.data["message"],
            "Visit V001 cannot move to Work complete while 1 work instruction is not Done (1 open).",
        )

    def test_d025_refusals_keep_their_own_codes(self):
        self.discharge(Order.PLANNED)
        response = self.post("Created")
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.data["code"], "visit_status_backward")

    def test_a_direct_save_to_complete_is_refused_while_orders_are_not_done(self):
        # QA known gap on #132, closed: save() enforces the same guard.
        self.discharge(Order.PLANNED)
        self.visit.status = CarrierVisit.COMPLETE
        with self.assertRaises(visit_completion.OpenWorkInstructionsError) as ctx:
            self.visit.save()
        self.assertEqual(ctx.exception.guard_code, OPEN_WORK_INSTRUCTIONS)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)

    def test_the_status_display_reads_work_complete_and_the_stored_value_does_not_change(self):
        response = self.post()
        self.assertEqual(response.data["visit"]["status"], "Complete")
        self.assertEqual(response.data["visit"]["status_display"], "Work complete")


class WorkCompleteLabelTests(TestCase):
    """Q4 A: display label only, no migration."""

    def test_label_and_enum(self):
        self.assertEqual(CarrierVisit.status_label("Complete"), "Work complete")
        self.assertEqual(CarrierVisit(status="Complete").get_status_display(), "Work complete")
        self.assertEqual(CarrierVisit.status_label("InOperation"), "In Operation")
        self.assertEqual(CarrierVisit.status_label("Departed"), "Departed")
        self.assertEqual(CarrierVisit.status_label("Sunk"), "Sunk")
        # The enum and its field choices (what migrations see) are untouched.
        self.assertEqual(CarrierVisit.COMPLETE, "Complete")
        self.assertIn(("Complete", "Complete"), CarrierVisit.STATUS_CHOICES)


class SaveAndCleanGuardTests(OrderFixtureMixin, TestCase):
    """The central check in CarrierVisit.save() and clean() (direct save())."""

    def setUp(self):
        self.make_fixture()

    def test_direct_save_to_complete_works_when_the_orders_are_done(self):
        self.discharge(Order.COMPLETE)
        self.load(Order.CANCELLED)
        self.visit.status = CarrierVisit.COMPLETE
        self.visit.save()
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.COMPLETE)

    def test_direct_save_with_update_fields_status_is_refused(self):
        self.discharge(Order.FAILED)
        self.visit.status = CarrierVisit.COMPLETE
        with self.assertRaises(visit_completion.OpenWorkInstructionsError):
            self.visit.save(update_fields=["status"])
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)

    def test_save_with_update_fields_without_status_does_not_write_status(self):
        self.discharge(Order.PLANNED)
        self.visit.status = CarrierVisit.COMPLETE
        self.visit.vessel_name = "Renamed"
        self.visit.save(update_fields=["vessel_name"])
        stored = CarrierVisit.objects.get(pk=self.visit.pk)
        self.assertEqual(stored.status, CarrierVisit.IN_OPERATION)
        self.assertEqual(stored.vessel_name, "Renamed")

    def test_saving_a_visit_that_is_already_complete_is_not_guarded(self):
        self.visit.status = CarrierVisit.COMPLETE
        self.visit.save()
        self.discharge(Order.PLANNED)
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        visit.vessel_name = "Later edit"
        visit.save()
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).vessel_name, "Later edit")

    def test_complete_to_departed_is_not_guarded(self):
        self.visit.status = CarrierVisit.COMPLETE
        self.visit.save()
        self.discharge(Order.PLANNED)
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        visit.status = CarrierVisit.DEPARTED
        visit.save()
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.DEPARTED)

    def test_a_jump_to_departed_by_save_is_refused_while_skips_are_allowed(self):
        self.discharge(Order.PLANNED)
        self.visit.status = CarrierVisit.DEPARTED
        with mock.patch.object(CarrierVisit, "REFUSE_SKIPPED_STEPS", False):
            with self.assertRaises(visit_completion.OpenWorkInstructionsError) as ctx:
                self.visit.save()
        self.assertIn("cannot move to Departed", ctx.exception.guard_message)
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)

    def test_d025_refusal_comes_before_the_guard(self):
        self.discharge(Order.PLANNED)
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        visit.status = CarrierVisit.ARRIVED
        with self.assertRaises(VisitStatusTransitionError):
            visit.save()

    def test_a_new_visit_created_as_complete_is_not_a_transition(self):
        visit = CarrierVisit.objects.create(
            name="V-NEW", status=CarrierVisit.COMPLETE, location=self.location,
        )
        Order.objects.create(
            order_type=Order.MOVE_IN, status=Order.PLANNED, container_number=self.container(ib=visit),
        )
        self.assertEqual(CarrierVisit.objects.get(pk=visit.pk).status, CarrierVisit.COMPLETE)

    def test_full_clean_reports_the_guard_on_the_status_field(self):
        self.discharge(Order.PLANNED)
        self.visit.status = CarrierVisit.COMPLETE
        with self.assertRaises(DjangoValidationError) as ctx:
            self.visit.full_clean()
        self.assertIn("status", ctx.exception.message_dict)
        self.assertIn("cannot move to Work complete while 1 work instruction is not Done (1 open)", str(ctx.exception))


class ViewSetGuardTests(OrderFixtureMixin, APITestCase):
    """DRF CarrierVisit ViewSet PUT/PATCH: 400 on status, code open_work_instructions."""

    def setUp(self):
        self.make_fixture()
        self.client.force_authenticate(user=User.objects.create_user(username="vs", password="test-password"))

    def url(self):
        return reverse(
            "minitos_core:carrier-visit-detail",
            kwargs={"location_pk": self.location.pk, "pk": self.visit.pk},
        )

    def test_patch_to_complete_with_open_work_is_400_and_the_visit_is_unchanged(self):
        self.discharge(Order.PLANNED)
        self.load(Order.FAILED)
        response = self.client.patch(self.url(), {"status": "Complete"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
        self.assertEqual(
            str(response.data["status"][0]),
            "Visit V001 cannot move to Work complete while 2 work instructions are not Done (1 open, 1 failed).",
        )
        self.assertEqual(response.data["status"][0].code, OPEN_WORK_INSTRUCTIONS)
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)

    def test_put_to_complete_with_open_work_is_400(self):
        self.discharge(Order.PLANNED)
        data = self.client.get(self.url(), format="json").data
        payload = {k: v for k, v in data.items() if v is not None and not isinstance(v, (list, dict))}
        payload["status"] = "Complete"
        response = self.client.put(self.url(), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
        self.assertEqual(response.data["status"][0].code, OPEN_WORK_INSTRUCTIONS)
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)

    def test_patch_to_complete_works_when_the_orders_are_done(self):
        self.discharge(Order.COMPLETE)
        response = self.client.patch(self.url(), {"status": "Complete"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.COMPLETE)

    def test_patch_of_other_fields_on_a_visit_with_open_work_is_200(self):
        self.discharge(Order.PLANNED)
        response = self.client.patch(self.url(), {"vessel_name": "Other"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)

    def test_patch_complete_to_departed_with_open_work_is_200(self):
        self.visit.status = CarrierVisit.COMPLETE
        self.visit.save()
        self.discharge(Order.PLANNED)
        response = self.client.patch(self.url(), {"status": "Departed"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)

    def test_refusal_from_save_is_400_not_500(self):
        """The serializer passes; an order is then added before save(), so the
        model's own check refuses. The client gets the same 400 on status."""
        real_validate = CarrierVisitSerializer.validate_status

        def validate_then_add_order(serializer, value):
            value = real_validate(serializer, value)
            self.discharge(Order.PLANNED)
            return value

        with mock.patch.object(CarrierVisitSerializer, "validate_status", validate_then_add_order):
            response = self.client.patch(self.url(), {"status": "Complete"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
        self.assertEqual(response.data["status"][0].code, OPEN_WORK_INSTRUCTIONS)
        # QA S-1 (D4): pin the text from the ViewSet's save-time except, not only the code.
        self.assertEqual(
            str(response.data["status"][0]),
            "Visit V001 cannot move to Work complete while 1 work instruction is not Done (1 open).",
        )

    def test_patch_jump_to_departed_with_the_skip_rule_off_names_departed(self):
        # QA S-1 (B4): with the skip rule off, a ViewSet jump to Departed is refused
        # with "Departed" in the text, not "Work complete".
        self.discharge(Order.PLANNED)
        with mock.patch.object(CarrierVisit, "REFUSE_SKIPPED_STEPS", False):
            response = self.client.patch(self.url(), {"status": "Departed"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
        self.assertEqual(response.data["status"][0].code, OPEN_WORK_INSTRUCTIONS)
        self.assertEqual(
            str(response.data["status"][0]),
            "Visit V001 cannot move to Departed while 1 work instruction is not Done (1 open).",
        )
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)


class AdminGuardTests(OrderFixtureMixin, TestCase):
    """Django admin change form: a form error on status, never a 500."""

    def setUp(self):
        self.make_fixture()
        self.admin_user = User.objects.create_superuser(username="guard-admin", password="test-password")
        self.client.force_login(self.admin_user)
        self.model_admin = admin.site._registry[CarrierVisit]

    def change_url(self):
        return reverse("admin:minitos_core_carriervisit_change", args=[self.visit.pk])

    def form_data(self, **overrides):
        request = RequestFactory().get(self.change_url())
        request.user = self.admin_user
        form = self.model_admin.get_form(request, self.visit)(instance=self.visit)
        data = {}
        for name, field in form.fields.items():
            value = form[name].value()
            if value is None or hasattr(field, "fields"):
                continue
            data[name] = value
        data.update(overrides)
        return data

    def test_admin_change_page_refuses_complete_while_orders_are_not_done(self):
        self.discharge(Order.PLANNED)
        self.discharge(Order.COMPLETE, skipped_by_simulator=True)
        response = self.client.post(self.change_url(), self.form_data(status="Complete"))
        self.assertEqual(response.status_code, 200, response.content[:2000])  # re-rendered with errors
        self.assertContains(
            response,
            "Visit V001 cannot move to Work complete while 2 work instructions are not Done "
            "(1 open, 1 skipped by simulator).",
        )
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)

    def test_admin_change_page_saves_complete_when_the_orders_are_done(self):
        self.discharge(Order.COMPLETE)
        response = self.client.post(self.change_url(), self.form_data(status="Complete"))
        self.assertEqual(response.status_code, 302, response.content[:2000])
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.COMPLETE)

    def test_admin_change_page_edits_other_fields_of_a_busy_visit(self):
        self.discharge(Order.PLANNED)
        response = self.client.post(self.change_url(), self.form_data(vessel_name="Edited"))
        self.assertEqual(response.status_code, 302, response.content[:2000])
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).vessel_name, "Edited")


class RaceFallbackTests(OpenWorkRaceMixin, OrderFixtureMixin, APITestCase):
    """QA S-1 / TL m-1 on #147: the race-only fallback branches.

    An order changes after the endpoint's own open-work pre-check, so a later
    guard refuses: the serializer's ``validate_status`` or the model's check in
    ``save()``. Each fallback must answer like the pre-check (transition API and
    panel: 409 ``open_work_instructions``; ViewSet: 400 on ``status``), with the
    same sentence and counts, and the visit must keep its status.
    """

    MESSAGE = "Visit V001 cannot move to Work complete while 1 work instruction is not Done (1 open)."
    COUNTS = {"open": 1, "failed": 0, "skipped": 0, "total": 1}

    def setUp(self):
        self.make_fixture()
        self.user = User.objects.create_user(username="race", password="test-password")
        self.client.force_authenticate(user=self.user)

    def api_post(self, new_status="Complete"):
        return self.client.post(
            reverse("minitos_core:transition_visit_status", args=[self.visit.pk]),
            {"status": new_status}, format="json",
        )

    def assert_api_refused(self, response, message=None, to_status="Complete"):
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT, response.content)
        self.assertFalse(response.data["success"])
        self.assertEqual(response.data["code"], OPEN_WORK_INSTRUCTIONS)
        self.assertEqual(response.data["message"], message or self.MESSAGE)
        self.assertEqual(response.data["from_status"], "InOperation")
        self.assertEqual(response.data["to_status"], to_status)
        self.assertEqual(response.data["open_work"], self.COUNTS)
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)

    def test_transition_api_serializer_refusal_after_the_pre_check_is_the_same_409(self):
        # D6 (serializer guard_errors branch), D8 (409, not 400), D9 (open_work counts),
        # D10 (the message the serializer passed on).
        self.discharge(Order.PLANNED)
        patcher, calls = self.open_work_missing_on(1)  # the API pre-check
        with patcher:
            response = self.api_post()
        self.assert_api_refused(response)
        self.assertEqual(len(calls), 3)  # pre-check, serializer, _open_work_refusal

    def test_transition_api_save_refusal_after_the_pre_check_is_the_same_409(self):
        # D7 (except OpenWorkInstructionsError around serializer.save()), D8, D9.
        self.discharge(Order.PLANNED)
        patcher, calls = self.open_work_missing_on(1, 2)  # the API pre-check and the serializer
        with patcher:
            response = self.api_post()
        self.assert_api_refused(response)
        self.assertEqual(len(calls), 4)  # pre-check, serializer, save(), _open_work_refusal

    def test_transition_api_serializer_message_is_kept_when_the_work_closes_before_the_recount(self):
        # D10: the serializer refuses and passes its sentence on; _open_work_refusal
        # then recounts. If the order closes in between, the passed sentence is the
        # one that must be shown (the `message or ...` keeps it).
        self.discharge(Order.PLANNED)
        patcher, calls = self.open_work_missing_on(1, 3)  # API pre-check, recount in _open_work_refusal
        with patcher:
            response = self.api_post()
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT, response.content)
        self.assertEqual(response.data["code"], OPEN_WORK_INSTRUCTIONS)
        self.assertEqual(response.data["message"], self.MESSAGE)
        self.assertEqual(len(calls), 3)
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)

    def test_viewset_patch_save_refusal_after_the_serializer_is_400_with_the_message(self):
        # D4: the ViewSet's except OpenWorkInstructionsError, reached with open_work
        # patched instead of an order inserted (same idea as test_refusal_from_save_is_400_not_500).
        self.discharge(Order.PLANNED)
        url = reverse(
            "minitos_core:carrier-visit-detail",
            kwargs={"location_pk": self.location.pk, "pk": self.visit.pk},
        )
        patcher, calls = self.open_work_missing_on(1)  # the serializer's validate_status
        with patcher:
            response = self.client.patch(url, {"status": "Complete"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
        self.assertEqual(str(response.data["status"][0]), self.MESSAGE)
        self.assertEqual(response.data["status"][0].code, OPEN_WORK_INSTRUCTIONS)
        self.assertEqual(len(calls), 2)  # serializer, save()
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)

    def test_panel_save_refusal_after_the_pre_check_shows_the_guard_sentence(self):
        # D5 / TL m-1 (c): the panel's except DjangoValidationError uses
        # _visit_error_message, which reads guard_message.
        self.discharge(Order.PLANNED)
        self.client.force_login(self.user)
        patcher, calls = self.open_work_missing_on(1)  # the panel pre-check
        with patcher:
            response = self.client.post(
                reverse("vessel_visit_transition", args=[self.location.pk, self.visit.pk]),
                {"status": "Complete"},
            )
        self.assertEqual(response.status_code, 409, response.content[:2000])
        self.assertContains(response, self.MESSAGE, status_code=409)
        self.assertEqual(len(calls), 2)  # pre-check, save()
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION)


class ErrorMessageHelperTests(TestCase):
    """QA S-1 (D5) / TL m-1 (c): _visit_error_message reads guard_message.

    For today's OpenWorkInstructionsError, ``error.messages`` holds the same
    sentence, so the panel response cannot tell the two apart. This unit test
    uses an error whose guard_message differs from its messages list.
    """

    def test_guard_message_is_preferred_over_the_messages_list(self):
        from types import SimpleNamespace

        from minitos_core.views import _visit_error_message

        error = SimpleNamespace(guard_message="guard sentence", messages=["plain sentence"])
        self.assertEqual(_visit_error_message(error), "guard sentence")
        no_guard = SimpleNamespace(messages=["plain sentence"])
        self.assertEqual(_visit_error_message(no_guard), "plain sentence")
