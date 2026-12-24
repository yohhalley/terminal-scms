"""D-138 Track 2 follow-ups (MiniTOS): rolling release after commit + QA gaps.

Backlog: Dev Team Notes/04 Backlog.md, "D-138 Track 2 post-PR #184 follow-ups".
QA: Dev Team Notes/reviews/QA-PR184-46ce669-2026-12-23.md (m1, m3 survivors
R04, R05, R07, R12).

* (a) on_order_ended must top up the QC work queue only after the
  execution-event transaction commits (never inside it, never on rollback),
  which removes the PostgreSQL ABBA deadlock between two concurrent endings
  in one QC queue.
* R04 a refused planned order is skipped and the next one fills the slot.
* R05 a closed visit is stopped by the top-up's own closed-visit check.
* R07 a replayed ending event on an already ended order does not top up.
* R12 only discharge (MOVE_IN) orders trigger a rolling top-up.
* SME post-merge item 6: the normal completion path tops up.
* SME post-merge item 8: the released event carries the work queue / crane.
"""

from unittest import mock

from django.db import transaction
from django.test import TestCase, override_settings

from minitos_core.models import CarrierVisit, IntegrationOutbox, Order, OrderRoutePlan
from minitos_core.scenarios import reset_scenario
from minitos_core.scenarios.import_v1 import visit_in_operation
from minitos_core.services import rolling_release
from minitos_core.services.order_execution import apply_execution_event

ROLLING = dict(DISCHARGE_RELEASE_MODE='rolling', DISCHARGE_RELEASE_BATCH_SIZE=10)
OPEN = (Order.RELEASED, Order.IN_PROGRESS)


class FollowUpTestBase(TestCase):
    scenario = 'import_100_v1'

    def setUp(self):
        reset_scenario(self.scenario)
        self.visit = CarrierVisit.objects.get(visit_type=CarrierVisit.VESSEL)

    def orders(self):
        return Order.objects.filter(
            order_type=Order.MOVE_IN, container_number__ib_carrier=self.visit,
        ).order_by('priority', 'pk')

    def count(self, *statuses):
        return self.orders().filter(status__in=statuses).count()

    def open_released(self):
        return self.count(*OPEN)

    def go_in_operation(self):
        # TestCase wraps the test in a transaction, so on_commit callbacks
        # never run by themselves; run them as a real commit would.
        with self.captureOnCommitCallbacks(execute=True):
            visit_in_operation()
        self.visit.refresh_from_db()

    def first_open(self):
        return self.orders().filter(status__in=OPEN).first()

    def end(self, order, event='order_cancelled'):
        """Apply an ending event and run its on_commit callbacks."""
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(order.pk, event)

    def close_visit(self, status):
        CarrierVisit.objects.filter(pk=self.visit.pk).update(status=status)
        self.visit.refresh_from_db()

    def free_one_slot(self):
        """Drop one released order back to planned without an ending event."""
        other = self.orders().filter(status=Order.RELEASED).first()
        Order.objects.filter(pk=other.pk).update(status=Order.PLANNED)
        self.assertEqual(self.open_released(), 9)
        return other


@override_settings(**ROLLING)
class OnOrderEndedAfterCommitTests(FollowUpTestBase):
    def test_top_up_does_not_run_before_commit_and_runs_after_commit(self):
        self.go_in_operation()
        self.assertEqual(self.open_released(), 10)
        order = self.first_open()
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            apply_execution_event(order.pk, 'order_cancelled')
            # Still inside the transaction: the slot is free but the queue has
            # not been topped up yet.
            self.assertEqual(self.count(Order.CANCELLED), 1)
            self.assertEqual(self.open_released(), 9)
            self.assertEqual(self.count(Order.PLANNED), 90)
        self.assertEqual(len(callbacks), 1)
        for callback in callbacks:
            callback()
        self.assertEqual(self.open_released(), 10)
        self.assertEqual(self.count(Order.PLANNED), 89)

    def test_top_up_does_not_run_when_the_ending_rolls_back(self):
        self.go_in_operation()
        order = self.first_open()

        class Boom(Exception):
            pass

        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaises(Boom):
                with transaction.atomic():
                    apply_execution_event(order.pk, 'order_cancelled')
                    raise Boom()
        self.assertEqual(callbacks, [])
        order.refresh_from_db()
        self.assertEqual(order.status, Order.RELEASED)
        self.assertEqual(self.open_released(), 10)
        self.assertEqual(self.count(Order.PLANNED), 90)

    def test_top_up_is_deferred_not_synchronous(self):
        self.go_in_operation()
        order = self.first_open()
        Order.objects.filter(pk=order.pk).update(status=Order.CANCELLED)
        order.refresh_from_db()
        self.assertEqual(self.open_released(), 9)
        with mock.patch.object(
            rolling_release, 'top_up_visit', wraps=rolling_release.top_up_visit,
        ) as spy:
            with self.captureOnCommitCallbacks(execute=True):
                rolling_release.on_order_ended(order, Order.RELEASED)
                self.assertEqual(spy.call_count, 0)
            self.assertEqual(spy.call_count, 1)
        self.assertEqual(self.open_released(), 10)

    def test_manual_mode_registers_no_top_up(self):
        self.go_in_operation()
        order = self.first_open()
        with override_settings(DISCHARGE_RELEASE_MODE='manual'):
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                apply_execution_event(order.pk, 'order_cancelled')
        self.assertEqual(callbacks, [])
        self.assertEqual(self.open_released(), 9)


@override_settings(**ROLLING)
class RollingMutationGapTests(FollowUpTestBase):
    def test_r04_refused_planned_order_is_skipped_and_next_fills_the_slot(self):
        self.go_in_operation()
        refused, following = list(self.orders().filter(status=Order.PLANNED)[:2])
        # Route refusal (no active route plan) on the head planned order.
        OrderRoutePlan.objects.filter(order=refused).update(status=OrderRoutePlan.SUPERSEDED)
        self.end(self.first_open())
        refused.refresh_from_db()
        following.refresh_from_db()
        self.assertEqual(refused.status, Order.PLANNED)
        self.assertEqual(following.status, Order.RELEASED)
        self.assertEqual(self.open_released(), 10)

    def test_r05_closed_visit_stops_top_up_before_any_release_attempt(self):
        self.go_in_operation()
        for status in (CarrierVisit.COMPLETE, CarrierVisit.DEPARTED):
            self.close_visit(status)
            # A free slot and planned orders: without the closed-visit check
            # the top-up would try to release (release_order would refuse).
            Order.objects.filter(
                pk=self.orders().filter(status=Order.RELEASED).first().pk,
            ).update(status=Order.PLANNED)
            with mock.patch.object(
                rolling_release, 'release_order', wraps=rolling_release.release_order,
            ) as release:
                self.assertEqual(rolling_release.top_up_visit(self.visit.pk), [])
            release.assert_not_called()

    def test_r07_replayed_ending_event_does_not_top_up_again(self):
        self.go_in_operation()
        ended = self.first_open()
        self.end(ended)
        self.assertEqual(self.open_released(), 10)
        self.free_one_slot()
        ended.refresh_from_db()
        with self.captureOnCommitCallbacks(execute=True):
            rolling_release.on_order_ended(ended, Order.CANCELLED)
        self.assertEqual(self.open_released(), 9)
        # Through the event path a repeated cancel stays an idempotent no-op.
        self.end(ended)
        self.assertEqual(self.open_released(), 9)

    def test_r12_non_discharge_order_end_does_not_top_up(self):
        self.go_in_operation()
        freed = self.free_one_slot()
        load_order = self.orders().filter(status=Order.PLANNED).exclude(pk=freed.pk).last()
        Order.objects.filter(pk=load_order.pk).update(
            order_type=Order.MOVE_OUT, status=Order.RELEASED,
        )
        load_order.refresh_from_db()
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(load_order.pk, 'order_cancelled')
        load_order.refresh_from_db()
        self.assertEqual(load_order.status, Order.CANCELLED)
        self.assertEqual(self.open_released(), 9)

    def test_sme_normal_completion_tops_up_one_slot(self):
        self.go_in_operation()
        order = self.first_open()
        # The order finished normally: status complete, as after its last leg.
        Order.objects.filter(pk=order.pk).update(status=Order.IN_PROGRESS)
        order.refresh_from_db()
        with mock.patch.object(
            rolling_release, 'top_up_visit', wraps=rolling_release.top_up_visit,
        ) as spy:
            with self.captureOnCommitCallbacks(execute=True):
                Order.objects.filter(pk=order.pk).update(status=Order.COMPLETE)
                order.refresh_from_db()
                rolling_release.on_order_ended(order, Order.IN_PROGRESS)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(self.count(Order.COMPLETE), 1)
        self.assertEqual(self.open_released(), 10)


@override_settings(**ROLLING)
class ReleasedEventWorkQueueTests(FollowUpTestBase):
    def test_released_event_carries_work_queue_and_crane(self):
        self.go_in_operation()
        events = IntegrationOutbox.objects.filter(schema='scms.order.released.v1')
        self.assertEqual(events.count(), 10)
        for event in events:
            doc = event.payload['data']['order']
            order = Order.objects.select_related('work_queue').get(pk=doc['id'])
            self.assertIsNotNone(order.work_queue_id)
            self.assertEqual(doc.get('work_queue_id'), order.work_queue_id)
            self.assertEqual(doc.get('crane_id'), order.work_queue.crane_id)
