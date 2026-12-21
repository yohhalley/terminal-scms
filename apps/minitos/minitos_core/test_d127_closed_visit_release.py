"""D-127 (Yael, 14 Dec: 1A 2B 3A 4A 5A 6A): follow-up to the D-113 admin override.

4 A: the open work instructions of a vessel visit stay open after the override,
and the team adds the release/dispatch filter. A work instruction tied to a
vessel visit that is no longer In Operation (forced to Work complete, or
Departed) can't be released, on any path: the Order API 'release' action, the
release_order service, the release-next / release-all services and the
import_v1 'release-discharge' step. Each refusal is a clear validation error
(code 'visit_not_in_operation'; 400 on the API), never a 500. The released
event carries the tied vessel visit ids so OES can refuse to dispatch released
ones (OES side: execution/test_d127_closed_visit_dispatch.py).

Nits from the #156 reviews: the help text (no "D-113", "work instructions"), a
reason made only of invisible or format characters counts as blank (n-1), no
minimum and no product maximum reason length (3 A), and
'migrate minitos_core' alone works on a fresh database (n-3).
"""

import threading
import time

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from rest_framework.test import APIClient

from minitos_core import admin as minitos_admin
from minitos_core.models import (
    CarrierVisit, IntegrationOutbox, Location, Order, WorkCompleteOverride, WorkQueue,
)
from minitos_core.scenarios import import_v1, reset_scenario, run_step
from minitos_core.services import visit_completion
from minitos_core.services.discharge_release import release_next_planned_discharge
from minitos_core.services.discharge_release_all import (
    ReleaseAllRefused, release_all_planned_discharge,
)
from minitos_core.services.order_execution import release_order
from minitos_core.test_visit_completion_guard import OrderFixtureMixin

RELEASED_SCHEMA = 'scms.order.released.v1'
CODE = 'visit_not_in_operation'


class ClosedVisitReleaseTests(TestCase):
    """The import_v1 discharge (routed, releasable orders) on a closed visit."""

    containers = 3

    def setUp(self):
        reset_scenario('import_v1', containers=self.containers)
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        self.user = User.objects.create_user(username='d127-api', password='test-password')
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def planned(self):
        return list(
            Order.objects.filter(order_type=Order.MOVE_IN, status=Order.PLANNED)
            .order_by('priority', 'pk')
        )

    def released_events(self):
        return IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA)

    def force_work_complete(self):
        """The D-113 admin override path: Work complete with open work instructions."""
        admin_user = User.objects.create_superuser(username='d127-admin', password='test-password')
        with visit_completion.work_complete_override_scope(admin_user) as scope:
            scope.arm(self.visit.pk, 'Vessel must sail.')
            visit = CarrierVisit.objects.get(pk=self.visit.pk)
            visit.status = CarrierVisit.COMPLETE
            visit.save()
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.COMPLETE)
        self.assertEqual(WorkCompleteOverride.objects.filter(carrier_visit=self.visit).count(), 1)

    def depart(self):
        self.force_work_complete()
        self.visit.status = CarrierVisit.DEPARTED
        self.visit.save()
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.DEPARTED)

    def assert_nothing_released(self):
        self.assertEqual(len(self.planned()), self.containers)
        self.assertFalse(Order.objects.filter(status=Order.RELEASED).exists())
        self.assertEqual(self.released_events().count(), 0)

    def release_url(self, order):
        return reverse(
            'minitos_core:order-release', args=[self.location.pk, order.work_queue_id, order.pk],
        )

    # --- still releasable while In Operation (demo flow unchanged) ---

    def test_in_operation_release_works_and_event_carries_the_vessel_visit(self):
        order = self.planned()[0]
        released = release_order(order.pk)
        self.assertEqual(released.status, Order.RELEASED)
        event = self.released_events().get()
        self.assertEqual(event.payload['data']['order']['carrier_visit_ids'], [self.visit.pk])

    # --- release_order service ---

    def test_release_order_refused_after_forced_work_complete(self):
        self.force_work_complete()
        order = self.planned()[0]
        with self.assertRaises(ValidationError) as caught:
            release_order(order.pk)
        self.assertEqual(caught.exception.code, CODE)
        message = ' '.join(caught.exception.messages)
        self.assertIn(import_v1.VISIT_NAME, message)
        self.assertIn('Work complete', message)
        self.assertIn(
            'cannot be released once the visit is Work complete or Departed', message,
        )
        self.assert_nothing_released()

    def test_release_order_refused_after_departed(self):
        self.depart()
        with self.assertRaises(ValidationError) as caught:
            release_order(self.planned()[0].pk)
        self.assertEqual(caught.exception.code, CODE)
        self.assertIn('Departed', ' '.join(caught.exception.messages))
        self.assert_nothing_released()

    def test_already_released_order_is_not_released_again(self):
        order = self.planned()[0]
        release_order(order.pk)
        self.force_work_complete()
        # D-131 (D-127 Q4 B) changed this: a repeated release of an already-released
        # work instruction on a closed visit is refused with the closed-visit
        # refusal instead of the former silent idempotent no-op.
        with self.assertRaises(ValidationError) as caught:
            release_order(order.pk)
        self.assertEqual(caught.exception.code, CODE)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.RELEASED)
        self.assertEqual(self.released_events().count(), 1)

    # --- API ---

    def test_api_release_is_a_400_after_forced_work_complete(self):
        self.force_work_complete()
        order = self.planned()[0]
        response = self.api.post(self.release_url(order), {}, format='json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(
            'cannot be released once the visit is Work complete or Departed',
            ' '.join(response.json()['status']),
        )
        self.assert_nothing_released()

    def test_api_release_is_a_400_after_departed(self):
        self.depart()
        response = self.api.post(self.release_url(self.planned()[0]), {}, format='json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assert_nothing_released()

    # --- import_v1 step and the panel services ---

    def test_import_step_release_discharge_is_refused(self):
        self.force_work_complete()
        with self.assertRaises(ValidationError) as caught:
            run_step('import_v1', 'release-discharge')
        self.assertEqual(caught.exception.code, CODE)
        self.assert_nothing_released()

    def test_release_next_service_is_refused(self):
        self.force_work_complete()
        with self.assertRaises(ValidationError) as caught:
            release_next_planned_discharge(visit=self.visit)
        self.assertEqual(caught.exception.code, CODE)
        self.assert_nothing_released()

    def test_release_all_service_is_refused_and_rolls_back(self):
        self.force_work_complete()
        with self.assertRaises(ReleaseAllRefused) as caught:
            release_all_planned_discharge(self.visit)
        self.assertIn(
            'cannot be released once the visit is Work complete or Departed',
            ' '.join(caught.exception.messages),
        )
        self.assert_nothing_released()


class TiedVisitTests(OrderFixtureMixin, TestCase):
    """Which vessel visits a work instruction is tied to (the D-113 rules)."""

    def setUp(self):
        self.make_fixture()

    def closed_names(self, order):
        return sorted(v.name for v in visit_completion.closed_visits_for_order(order))

    def tied_ids(self, order):
        return visit_completion.vessel_visit_ids_for_order(order)

    def close(self, visit, status=CarrierVisit.COMPLETE):
        # QuerySet.update bypasses the D-113 guard: a test shortcut for the forced state.
        CarrierVisit.objects.filter(pk=visit.pk).update(status=status)

    def test_discharge_load_queue_and_vessel_slot_ties(self):
        discharge = self.discharge()
        load = self.load()
        queue = WorkQueue.objects.create(
            name='D127-WQ', location=self.location, carrier_visit=self.visit,
        )
        on_queue = Order.objects.create(order_type=Order.HOUSEKEEPING, work_queue=queue)
        restow = Order.objects.create(
            order_type=Order.SHIFT, from_position=self.vessel_slot('VS1'),
            to_position=self.yard_slot('Y1'),
        )
        for order in (discharge, load, on_queue, restow):
            with self.subTest(order=order.order_type):
                self.assertEqual(self.tied_ids(order), [self.visit.pk])
                self.assertEqual(self.closed_names(order), [])
        self.close(self.visit)
        for order in (discharge, load, on_queue, restow):
            with self.subTest(order=order.order_type, closed=True):
                self.assertEqual(self.closed_names(order), ['V001'])

    def test_departed_counts_as_closed(self):
        order = self.discharge()
        self.close(self.visit, CarrierVisit.DEPARTED)
        self.assertEqual(self.closed_names(order), ['V001'])

    def test_yard_only_move_is_never_blocked(self):
        order = Order.objects.create(
            order_type=Order.SHIFT, from_position=self.yard_slot('Y1'), to_position=self.yard_slot('Y2'),
        )
        self.close(self.visit)
        self.close(self.other_visit)
        self.assertEqual(self.tied_ids(order), [])
        self.assertEqual(self.closed_names(order), [])

    def test_another_closed_visit_does_not_block(self):
        order = self.discharge()
        self.close(self.other_visit)
        self.assertEqual(self.closed_names(order), [])

    def test_before_in_operation_is_not_blocked_by_this_rule(self):
        # D-127 is about visits no longer In Operation; earlier statuses are unchanged.
        order = self.discharge()
        for status in (CarrierVisit.PLANNED, CarrierVisit.ANNOUNCED, CarrierVisit.ARRIVED):
            CarrierVisit.objects.filter(pk=self.visit.pk).update(status=status)
            self.assertEqual(self.closed_names(order), [], status)


class OverrideReasonNitTests(OrderFixtureMixin, TestCase):
    INVISIBLE_ONLY = [
        '\u200b', '\u200c', '\u200d', '\u2060', '\ufeff', '\u00ad', '\u180e',
        ' \u200b\t\u200c \n\u2060 ', '\u200b' * 40, '\u3164', '\u115f\u1160', '\u034f', '\ufe0f',
        '\u2800', '\u00a0\u200b\u3000',
    ]

    def test_invisible_or_format_only_reason_is_blank(self):
        for reason in self.INVISIBLE_ONLY:
            with self.subTest(reason=[hex(ord(ch)) for ch in reason]):
                self.assertEqual(
                    visit_completion.override_reason_error(reason),
                    'Give a reason to override the open-work guard.',
                )

    def test_visible_text_with_format_characters_is_accepted(self):
        for reason in ('ok\u200b', '\u200bCrane down', 'x', '\U0001F44D\u200d', 'a\u00adb'):
            with self.subTest(reason=reason):
                self.assertIsNone(visit_completion.override_reason_error(reason))

    def test_scope_refuses_to_arm_with_an_invisible_reason(self):
        self.make_fixture()
        admin_user = User.objects.create_superuser(username='d127-n1', password='test-password')
        with visit_completion.work_complete_override_scope(admin_user) as scope:
            with self.assertRaises(ValueError):
                scope.arm(self.visit.pk, '\u200b\u2060\ufeff')
            self.assertFalse(scope.armed)

    def test_no_minimum_and_no_product_maximum_reason_length(self):
        self.assertEqual(visit_completion.WORK_COMPLETE_OVERRIDE_REASON_MIN_LENGTH, 0)
        self.assertIsNone(visit_completion.override_reason_error('x'))
        self.assertIsNone(visit_completion.override_reason_error('y' * 20000))
        field = WorkCompleteOverride._meta.get_field('reason')
        self.assertIsNone(getattr(field, 'max_length', None))
        form_field = minitos_admin.CarrierVisitAdminForm.base_fields['override_reason']
        self.assertIsNone(form_field.max_length)

    def test_long_reason_is_stored_in_full(self):
        self.make_fixture()
        self.discharge()
        reason = 'Long reason. ' * 1000
        admin_user = User.objects.create_superuser(username='d127-long', password='test-password')
        with visit_completion.work_complete_override_scope(admin_user) as scope:
            scope.arm(self.visit.pk, reason)
            self.visit.status = CarrierVisit.COMPLETE
            self.visit.save()
        self.assertEqual(WorkCompleteOverride.objects.get().reason, reason.strip())

    def test_help_text_says_work_instructions_without_the_decision_number(self):
        help_text = minitos_admin.CarrierVisitAdminForm.base_fields['override_open_work_guard'].help_text
        self.assertNotIn('D-113', help_text)
        self.assertNotIn('(D-', help_text)
        self.assertNotIn('orders', help_text.lower())
        self.assertIn('work instructions', help_text)


class MigrateAppAloneTests(TestCase):
    def test_minitos_core_leaf_depends_on_the_wide_permission_name(self):
        # n-3: 'migrate minitos_core' alone must apply auth 0002 (permission name
        # 50 -> 255 chars) before create_permissions adds the 56-char name.
        graph = MigrationLoader(connection, ignore_no_migrations=True).graph
        leaves = graph.leaf_nodes('minitos_core')
        self.assertEqual(len(leaves), 1, leaves)
        plan = graph.forwards_plan(leaves[0])
        self.assertIn(('auth', '0002_alter_permission_name_max_length'), plan)
        longest = max(len(name) for _, name in CarrierVisit._meta.permissions)
        self.assertGreater(longest, 50)


@skipUnlessDBFeature('has_select_for_update')
class ClosedVisitReleaseRaceTests(TransactionTestCase):
    """Real PostgreSQL concurrency tests (QA #161 n-1): release waits for an
    uncommitted visit close/override and then refuses with visit_not_in_operation."""

    def setUp(self):
        reset_scenario('import_v1', containers=1)
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        self.order = Order.objects.filter(
            order_type=Order.MOVE_IN, status=Order.PLANNED, container_number__ib_carrier=self.visit,
        ).order_by('priority', 'pk').first()
        self.assertIsNotNone(self.order)
        self.admin_user = User.objects.create_superuser(
            username='d127-race-admin', password='test-password',
        )

    def wait_until_blocked_on_a_lock(self, thread, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not thread.is_alive():
                return False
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

    def _run_close_versus_release(self, release_fn):
        if connection.vendor != 'postgresql':
            self.skipTest('needs PostgreSQL row locks to interleave two transactions')

        complete_held = threading.Event()
        release_closer = threading.Event()
        errors = {}
        release_outcome = {}

        def closer():
            connections.close_all()
            try:
                with transaction.atomic():
                    visit = CarrierVisit.objects.select_for_update().get(pk=self.visit.pk)
                    with visit_completion.work_complete_override_scope(self.admin_user) as scope:
                        scope.arm(visit.pk, 'Concurrent D-113 override')
                        visit.status = CarrierVisit.COMPLETE
                        visit.save()
                    complete_held.set()
                    release_closer.wait(30)
            except Exception as exc:  # noqa: BLE001 - reported below
                errors['closer'] = exc
                complete_held.set()
            finally:
                connections.close_all()

        def releaser():
            connections.close_all()
            try:
                release_fn()
                release_outcome['released'] = True
            except ValidationError as exc:
                release_outcome['validation_error'] = exc
            except Exception as exc:  # noqa: BLE001 - reported below
                errors['releaser'] = exc
            finally:
                connections.close_all()

        closer_thread = threading.Thread(target=closer, name='d127-minitos-closer')
        closer_thread.start()
        releaser_thread = None
        blocked = False
        try:
            self.assertTrue(complete_held.wait(10), 'closer never locked and updated the visit')
            self.assertEqual(errors, {}, errors)
            releaser_thread = threading.Thread(target=releaser, name='d127-minitos-releaser')
            releaser_thread.start()
            blocked = self.wait_until_blocked_on_a_lock(releaser_thread)
        finally:
            release_closer.set()
            closer_thread.join(30)
            if releaser_thread is not None:
                releaser_thread.join(30)

        self.assertFalse(closer_thread.is_alive(), 'closer thread hung')
        self.assertIsNotNone(releaser_thread)
        self.assertFalse(releaser_thread.is_alive(), 'releaser thread hung')
        self.assertEqual(errors, {}, errors)
        self.assertTrue(
            blocked,
            f'release did not wait on the CarrierVisit row lock: {release_outcome}',
        )
        self.assertIn('validation_error', release_outcome, release_outcome)
        self.assertEqual(release_outcome['validation_error'].code, CODE)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.PLANNED)
        self.assertEqual(IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).count(), 0)
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.COMPLETE)

    def test_release_order_waits_for_uncommitted_visit_close_and_refuses(self):
        self._run_close_versus_release(lambda: release_order(self.order.pk))

    def test_release_next_waits_for_uncommitted_visit_close_without_deadlock(self):
        self._run_close_versus_release(
            lambda: release_next_planned_discharge(visit=self.visit)
        )
