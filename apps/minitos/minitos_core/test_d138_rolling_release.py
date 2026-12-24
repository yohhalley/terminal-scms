"""D-138 Track 2: MiniTOS configurable rolling release batch per QC work queue.

Spec: Dev Team Notes/Design/SME-D-138-look-ahead-spec.md (Rabbid, ad808f9).
Default ``manual`` keeps today's behaviour; ``rolling`` keeps at most
``DISCHARGE_RELEASE_BATCH_SIZE`` open released (released + in_progress)
discharge orders per work queue and tops the queue up when an order of that
queue ends (complete / failed / cancelled) and when the visit goes In Operation.
"""

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from minitos_core.models import CarrierVisit, IntegrationOutbox, Order
from minitos_core.scenarios import reset_scenario
from minitos_core.scenarios.import_v1 import visit_in_operation
from minitos_core.services.discharge_release import release_next_planned_discharge
from minitos_core.services.discharge_release_all import release_all_planned_discharge
from minitos_core.services.order_execution import apply_execution_event

ROLLING = dict(DISCHARGE_RELEASE_MODE='rolling', DISCHARGE_RELEASE_BATCH_SIZE=10)
OPEN = (Order.RELEASED, Order.IN_PROGRESS)


class RollingReleaseTestBase(TestCase):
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

    def released_events(self):
        return IntegrationOutbox.objects.filter(schema='scms.order.released.v1').count()

    def go_in_operation(self):
        self.visit.status = CarrierVisit.IN_OPERATION
        self.visit.save()
        self.visit.refresh_from_db()

    def first_open(self):
        return self.orders().filter(status__in=OPEN).first()


class ManualDefaultTests(RollingReleaseTestBase):
    def test_default_mode_is_manual_and_in_operation_releases_nothing(self):
        visit_in_operation()
        self.assertEqual(self.orders().count(), 100)
        self.assertEqual(self.count(Order.PLANNED), 100)
        self.assertEqual(self.open_released(), 0)

    def test_manual_mode_completion_does_not_release_more(self):
        visit_in_operation()
        release_next_planned_discharge(visit=self.visit)
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(self.first_open().pk, 'order_cancelled')
        self.assertEqual(self.open_released(), 0)
        self.assertEqual(self.count(Order.PLANNED), 99)

    def test_manual_release_all_still_releases_everything(self):
        visit_in_operation()
        result = release_all_planned_discharge(self.visit)
        self.assertEqual(result.released_count, 100)


class ImportV1UnchangedTests(RollingReleaseTestBase):
    scenario = 'import_v1'

    def test_import_v1_default_manual_unchanged(self):
        visit_in_operation()
        self.assertEqual(self.count(Order.PLANNED), self.orders().count())
        result = release_all_planned_discharge(self.visit)
        self.assertEqual(result.released_count, self.orders().count())


@override_settings(**ROLLING)
class RollingReleaseTests(RollingReleaseTestBase):
    def test_in_operation_releases_first_batch_only(self):
        visit_in_operation()
        self.assertEqual(self.orders().count(), 100)
        self.assertEqual(self.open_released(), 10)
        self.assertEqual(self.count(Order.PLANNED), 90)
        # First batch is the head of the queue in priority, pk order.
        head = list(self.orders().values_list('status', flat=True)[:11])
        self.assertEqual(head[:10], [Order.RELEASED] * 10)
        self.assertEqual(head[10], Order.PLANNED)
        self.assertEqual(self.released_events(), 10)

    def test_completion_tops_up_one_slot(self):
        visit_in_operation()
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(self.first_open().pk, 'order_cancelled')
        self.assertEqual(self.open_released(), 10)
        self.assertEqual(self.count(Order.CANCELLED), 1)
        self.assertEqual(self.count(Order.PLANNED), 89)

    def test_failed_order_frees_a_slot(self):
        visit_in_operation()
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(self.first_open().pk, 'order_failed')
        self.assertEqual(self.open_released(), 10)
        self.assertEqual(self.count(Order.FAILED), 1)

    def test_in_progress_orders_count_as_open(self):
        visit_in_operation()
        order = self.first_open()
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(order.pk, 'order_started')
        order.refresh_from_db()
        self.assertEqual(order.status, Order.IN_PROGRESS)
        self.assertEqual(self.open_released(), 10)
        self.assertEqual(self.count(Order.PLANNED), 90)

    def test_in_progress_orders_occupy_batch_slots_on_top_up(self):
        visit_in_operation()
        started, ended = list(self.orders().filter(status__in=OPEN)[:2])
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(started.pk, 'order_started')
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(ended.pk, 'order_cancelled')
        # 8 released + 1 in_progress = 9 open, so exactly one slot is topped up.
        self.assertEqual(self.count(Order.IN_PROGRESS), 1)
        self.assertEqual(self.open_released(), 10)
        self.assertEqual(self.count(Order.PLANNED), 89)

    def test_rolling_drains_the_whole_visit_in_batches(self):
        visit_in_operation()
        finished = 0
        while self.open_released():
            self.assertLessEqual(self.open_released(), 10)
            with self.captureOnCommitCallbacks(execute=True):
                apply_execution_event(self.first_open().pk, 'order_cancelled')
            finished += 1
            self.assertLess(finished, 200)
        self.assertEqual(finished, 100)
        self.assertEqual(self.count(Order.PLANNED), 0)

    def test_release_next_override_may_exceed_batch_and_top_up_waits(self):
        visit_in_operation()
        release_next_planned_discharge(visit=self.visit)
        self.assertEqual(self.open_released(), 11)
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(self.first_open().pk, 'order_cancelled')
        self.assertEqual(self.open_released(), 10)

    def test_release_all_override_releases_everything(self):
        visit_in_operation()
        result = release_all_planned_discharge(self.visit)
        self.assertEqual(result.released_count, 90)
        self.assertEqual(self.open_released(), 100)
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(self.first_open().pk, 'order_cancelled')
        self.assertEqual(self.open_released(), 99)

    @override_settings(DISCHARGE_RELEASE_BATCH_SIZE=5)
    def test_batch_size_is_configurable(self):
        visit_in_operation()
        self.assertEqual(self.open_released(), 5)

    @override_settings(DISCHARGE_RELEASE_BATCH_SIZE=0)
    def test_invalid_batch_size_falls_back_to_default_10(self):
        visit_in_operation()
        self.assertEqual(self.open_released(), 10)


@override_settings(**ROLLING)
class RollingReleaseVisitStatusTests(RollingReleaseTestBase):
    def close_visit(self, status):
        # Simulate a visit closed while planned work is left (D-113 override /
        # departure) without the forward-only save guard.
        CarrierVisit.objects.filter(pk=self.visit.pk).update(status=status)
        self.visit.refresh_from_db()

    def test_closed_visit_completion_does_not_top_up(self):
        visit_in_operation()
        self.assertEqual(self.open_released(), 10)
        order = self.first_open()
        self.close_visit(CarrierVisit.COMPLETE)
        with self.captureOnCommitCallbacks(execute=True):
            apply_execution_event(order.pk, 'order_cancelled')
        self.assertEqual(self.open_released(), 9)
        self.assertEqual(self.count(Order.PLANNED), 90)

    def test_departed_visit_top_up_is_a_quiet_stop(self):
        from minitos_core.services import rolling_release

        visit_in_operation()
        self.close_visit(CarrierVisit.DEPARTED)
        planned_before = self.count(Order.PLANNED)
        self.assertEqual(rolling_release.top_up_visit(self.visit), [])
        self.assertEqual(rolling_release.top_up_visit(self.visit.pk), [])
        self.assertEqual(self.count(Order.PLANNED), planned_before)

    def test_complete_visit_refusal_is_not_raised_by_top_up(self):
        from minitos_core.services import rolling_release

        visit_in_operation()
        self.close_visit(CarrierVisit.COMPLETE)
        try:
            released = rolling_release.top_up_visit(self.visit.pk)
        except ValidationError as error:  # pragma: no cover - failure path
            self.fail(f'top-up raised on a closed visit: {error}')
        self.assertEqual(released, [])

    def test_arrived_visit_has_no_planned_orders_to_pre_release(self):
        # TCL-010 plans discharge at InOperation, so before that rolling mode
        # has nothing to pre-release.
        self.assertEqual(self.visit.status, CarrierVisit.ARRIVED)
        self.assertEqual(self.orders().count(), 0)
