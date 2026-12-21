"""#168 m-1 (Moon Unit QA on PR #168): MiniTOS discharge planning lock order.

order_execution.release_order locks Order first and then the tied
CarrierVisit rows (D-127, #168). discharge_planning.plan_visit_discharge
locked the CarrierVisit first and later updated existing PLANNED discharge
Order rows in _recompute_live_priorities, i.e. the reverse order. A re-plan
that shifts an existing PLANNED order's priority, concurrent with
release_order on that order, could deadlock on PostgreSQL (ABBA).

The lock order everywhere is now Order (by pk) -> CarrierVisit (by pk).
"""

import threading
import time
from unittest import mock

from django.db import connection, connections
from django.test import TransactionTestCase, skipUnlessDBFeature

from minitos_core.models import CarrierVisit, ContainerVisit, Location, Order
from minitos_core.scenarios import import_v1, reset_scenario, run_step
from minitos_core.services import discharge_planning
from minitos_core.services.order_execution import release_order


@skipUnlessDBFeature('has_select_for_update')
class DischargePlanVersusReleaseLockOrderTests(TransactionTestCase):
    """Real PostgreSQL concurrency: re-plan after cancellations vs release."""

    containers = 3

    def setUp(self):
        reset_scenario('import_v1', containers=self.containers)
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        top, middle, bottom = list(
            Order.objects.filter(
                order_type=Order.MOVE_IN, status=Order.PLANNED,
                container_number__ib_carrier=self.visit,
            ).order_by('priority', 'pk')
        )
        # The bottom box's order is cancelled, so the re-plan has something to
        # plan. The top box's order is cancelled and its container has left the
        # vessel, so the top order is not planned again and drops out of the
        # live sequence: the re-plan moves the middle order's priority up
        # (11 -> 10) and so updates that existing PLANNED row.
        Order.objects.filter(pk__in=[top.pk, bottom.pk]).update(status=Order.CANCELLED)
        ContainerVisit.objects.filter(pk=top.container_number_id).update(status=ContainerVisit.AT_YARD)
        self.middle = middle
        self.assertEqual(self.middle.priority, 11)

    def wait_until_blocked_on_a_lock(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_stat_clear_snapshot()')
                cursor.execute(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database()"
                    " AND wait_event_type = 'Lock'"
                    " AND pid <> pg_backend_pid()"
                )
                if cursor.fetchone()[0] > 0:
                    return True
            time.sleep(0.02)
        return False

    def test_replan_shifting_a_planned_priority_does_not_deadlock_with_release(self):
        if connection.vendor != 'postgresql':
            self.skipTest('needs PostgreSQL row locks to interleave two transactions')

        plan_at_recompute = threading.Event()
        continue_plan = threading.Event()
        errors = {}
        outcomes = {}
        real_recompute = discharge_planning._recompute_live_priorities

        def paused_recompute(visit):
            # Planning holds every lock it takes before renumbering here.
            plan_at_recompute.set()
            continue_plan.wait(30)
            return real_recompute(visit)

        def planner():
            connections.close_all()
            try:
                visit = CarrierVisit.objects.get(pk=self.visit.pk)
                planned = discharge_planning.plan_visit_discharge(visit)
                outcomes['planned_created'] = [item.created for item in planned]
            except Exception as exc:  # noqa: BLE001 - reported below
                errors['planner'] = exc
                plan_at_recompute.set()
            finally:
                connections.close_all()

        def releaser():
            connections.close_all()
            try:
                release_order(self.middle.pk)
                outcomes['released'] = True
            except Exception as exc:  # noqa: BLE001 - reported below
                errors['releaser'] = exc
            finally:
                connections.close_all()

        planner_thread = threading.Thread(target=planner, name='m168-planner')
        releaser_thread = None
        blocked = False
        with mock.patch.object(discharge_planning, '_recompute_live_priorities', paused_recompute):
            planner_thread.start()
            try:
                self.assertTrue(plan_at_recompute.wait(10), 'planning never reached the renumbering')
                self.assertEqual(errors, {}, errors)
                releaser_thread = threading.Thread(target=releaser, name='m168-releaser')
                releaser_thread.start()
                blocked = self.wait_until_blocked_on_a_lock()
            finally:
                continue_plan.set()
                planner_thread.join(30)
                if releaser_thread is not None:
                    releaser_thread.join(30)

        self.assertFalse(planner_thread.is_alive(), 'planner thread hung')
        self.assertIsNotNone(releaser_thread)
        self.assertFalse(releaser_thread.is_alive(), 'releaser thread hung')
        self.assertTrue(blocked, f'release never waited on a row lock: {outcomes}')
        self.assertEqual(
            errors, {},
            'concurrent re-plan and release_order failed (lock-order inversion / deadlock?): '
            + '; '.join(f'{k}: {type(v).__name__}: {v}' for k, v in errors.items()),
        )
        self.assertEqual(outcomes.get('released'), True)
        self.middle.refresh_from_db()
        self.assertEqual(self.middle.status, Order.RELEASED)
        self.assertEqual(self.middle.priority, 10)
        live = list(
            Order.objects.filter(
                order_type=Order.MOVE_IN, container_number__ib_carrier=self.visit,
            ).exclude(status=Order.CANCELLED).order_by('priority', 'pk')
        )
        # middle order (released) + the re-planned bottom order; top stays cancelled.
        self.assertEqual(len(live), 2)
