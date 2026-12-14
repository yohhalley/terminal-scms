"""CarrierVisit admin save race (QA #147 m-2): the change form locks the visit row on POST.

Django's ``ModelAdmin.changeform_view`` runs inside ``transaction.atomic()`` but
loads the object with an unlocked ``get_object()``. Two concurrent admin saves
of the same visit could both read In Operation, both pass the D-025 and D-113
checks, and both write Complete and a Complete status event.
``CarrierVisitAdmin.get_object()`` now locks the row on POST only.
"""

import threading
import time
from unittest import mock

from django.contrib import admin
from django.contrib.auth.models import User
from django.db import connection, connections, transaction
from django.db.models.query import QuerySet
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from minitos_core.models import CarrierVisit, IntegrationOutbox, Location, Order
from minitos_core.scenarios import import_v1, reset_scenario, run_step
from minitos_core.services import visit_completion
from minitos_core.services.status_events import SCHEMA
from minitos_core.test_visit_completion_guard import OrderFixtureMixin


class AdminFormDataMixin:
    def setUp(self):
        self.make_fixture()
        self.admin_user = User.objects.create_superuser(username='race-admin', password='test-password')
        self.client.force_login(self.admin_user)
        self.model_admin = admin.site._registry[CarrierVisit]

    def change_url(self, pk=None):
        return reverse('admin:minitos_core_carriervisit_change', args=[pk or self.visit.pk])

    def form_data(self, **overrides):
        request = RequestFactory().get(self.change_url())
        request.user = self.admin_user
        form = self.model_admin.get_form(request, self.visit)(instance=self.visit)
        data = {}
        for name, field in form.fields.items():
            value = form[name].value()
            if value is None or hasattr(field, 'fields'):
                continue
            data[name] = value
        data.update(overrides)
        return data

    def complete_events(self):
        return sum(
            1 for row in IntegrationOutbox.objects.filter(
                schema=SCHEMA, topic__contains=f'/carrier-visits/{self.visit.pk}/',
            )
            if row.payload['data']['to_status'] == 'Complete'
        )


class AdminGetObjectLockTests(AdminFormDataMixin, OrderFixtureMixin, TestCase):
    """``get_object()`` locks on POST inside a transaction, never on GET."""

    def request(self, method):
        request = getattr(RequestFactory(), method)(self.change_url())
        request.user = self.admin_user
        return request

    def locked_calls(self, method, atomic=True):
        with mock.patch.object(
            QuerySet, 'select_for_update', autospec=True, side_effect=lambda self, *a, **k: self,
        ) as lock:
            if atomic:
                with transaction.atomic():
                    obj = self.model_admin.get_object(self.request(method), str(self.visit.pk))
            else:
                obj = self.model_admin.get_object(self.request(method), str(self.visit.pk))
        self.assertEqual(obj.pk, self.visit.pk)
        return lock.call_count

    def test_get_does_not_lock(self):
        self.assertEqual(self.locked_calls('get', atomic=True), 0)
        self.assertEqual(self.locked_calls('get', atomic=False), 0)

    def test_post_locks_inside_a_transaction(self):
        self.assertEqual(self.locked_calls('post', atomic=True), 1)

    def test_missing_and_invalid_ids_return_none_like_django(self):
        for method in ('get', 'post'):
            with transaction.atomic():
                self.assertIsNone(self.model_admin.get_object(self.request(method), '999999'))
                self.assertIsNone(self.model_admin.get_object(self.request(method), 'not-a-pk'))

    def test_change_page_get_issues_no_for_update(self):
        if connection.vendor != 'postgresql':
            self.skipTest('FOR UPDATE is only emitted on PostgreSQL')
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.change_url())
        self.assertEqual(response.status_code, 200)
        self.assertFalse([q['sql'] for q in queries if 'FOR UPDATE' in q['sql']])

    def test_change_page_post_issues_for_update(self):
        if connection.vendor != 'postgresql':
            self.skipTest('FOR UPDATE is only emitted on PostgreSQL')
        self.discharge(Order.COMPLETE)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.post(self.change_url(), self.form_data(status='Complete'))
        self.assertEqual(response.status_code, 302, response.content[:2000])
        locked = [q['sql'] for q in queries if 'FOR UPDATE' in q['sql']]
        self.assertTrue(locked, 'the admin POST did not lock the visit row')
        self.assertIn('minitos_core_carriervisit', locked[0])

    def test_admin_pages_still_work(self):
        self.assertEqual(self.client.get(self.change_url()).status_code, 200)
        delete_url = reverse('admin:minitos_core_carriervisit_delete', args=[self.visit.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 200)
        history_url = reverse('admin:minitos_core_carriervisit_history', args=[self.visit.pk])
        self.assertEqual(self.client.get(history_url).status_code, 200)
        self.assertEqual(self.client.get(self.change_url(pk=999999)).status_code, 302)
        self.discharge(Order.COMPLETE)
        response = self.client.post(self.change_url(), self.form_data(status='Complete'))
        self.assertEqual(response.status_code, 302, response.content[:2000])
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.COMPLETE)


@skipUnlessDBFeature('has_select_for_update')
class AdminSaveRaceTests(AdminFormDataMixin, OrderFixtureMixin, TransactionTestCase):
    """Real concurrency on PostgreSQL: two admin POSTs to Complete save it once.

    ``open_work`` sleeps briefly so the first save stays inside its check
    window while the second POST arrives. Without the row lock both POSTs read
    In Operation and both write a Complete event.
    """

    def setUp(self):
        # The seeded import_v1 terminal is a published Site, so status changes
        # write scms.visit.status_changed.v1 rows (the guard fixture has no Site).
        reset_scenario('import_v1', containers=1)
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        Order.objects.filter(container_number__ib_carrier=self.visit).update(status=Order.COMPLETE)
        Order.objects.filter(container_number__ob_carrier=self.visit).update(status=Order.COMPLETE)
        self.admin_user = User.objects.create_superuser(username='race-admin', password='test-password')
        self.model_admin = admin.site._registry[CarrierVisit]

    def run_concurrently(self, posts):
        real_open_work = visit_completion.open_work

        def slow_open_work(visit):
            work = real_open_work(visit)
            time.sleep(0.3)
            return work

        results, errors = {}, {}
        barrier = threading.Barrier(len(posts))

        def worker(name, post):
            connections.close_all()
            try:
                barrier.wait(10)
                results[name] = post()
            except Exception as exc:  # noqa: BLE001 - reported by the assertion below
                errors[name] = exc
            finally:
                connections.close_all()

        threads = [threading.Thread(target=worker, args=item) for item in posts]
        with mock.patch.object(visit_completion, 'open_work', slow_open_work):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.assertFalse(any(thread.is_alive() for thread in threads), 'a thread hung')
        self.assertEqual(errors, {}, errors)
        return results

    def admin_post(self, data):
        def post():
            client = Client()
            client.force_login(self.admin_user)
            return self.followed(client, client.post(self.change_url(), data))
        return post

    def followed(self, client, response):
        """(status, redirect target, whether that page says the visit doesn't exist).

        QA #155 m-1: with ``select_for_update(skip_locked=True)`` the second
        POST finds no row and Django redirects (302) to the admin index with
        "... doesn't exist. Perhaps it was deleted?", which a status-code check
        alone cannot tell from a successful save.
        """
        if response.status_code != 302:
            return (response.status_code, None, None)
        text = client.get(response.url).content.decode()
        missing = any(phrase in text for phrase in ('doesn’t exist', "doesn't exist", 'does not exist'))
        return (302, response.url, missing)

    def saved(self):
        """What a successful admin save returns from ``followed()``."""
        return (302, reverse('admin:minitos_core_carriervisit_changelist'), False)

    def lock_waiters(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
            )
            return cursor.fetchone()[0]

    def wait_until_blocked_on_a_lock(self, thread, timeout=20):
        """True once another backend waits on a lock; False if ``thread`` ends first."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.lock_waiters():
                return True
            if not thread.is_alive():
                return False
            time.sleep(0.02)
        return False

    def test_two_concurrent_admin_saves_write_one_complete_event(self):
        if connection.vendor != 'postgresql':
            self.skipTest('needs PostgreSQL row locks to interleave two transactions')
        data = self.form_data(status='Complete')
        revision_before, events_before = self.visit.status_revision, self.complete_events()

        results = self.run_concurrently([
            ('first', self.admin_post(data)),
            ('second', self.admin_post(data)),
        ])

        # m-1: both POSTs saved; neither landed on "doesn't exist" (skip_locked).
        self.assertEqual(list(results.values()), [self.saved(), self.saved()], results)
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        self.assertEqual(visit.status, CarrierVisit.COMPLETE)
        self.assertEqual(visit.status_revision, revision_before + 1)
        self.assertEqual(self.complete_events(), events_before + 1)

    def test_concurrent_admin_save_and_panel_transition_write_one_complete_event(self):
        if connection.vendor != 'postgresql':
            self.skipTest('needs PostgreSQL row locks to interleave two transactions')
        data = self.form_data(status='Complete')
        revision_before, events_before = self.visit.status_revision, self.complete_events()

        def panel():
            client = Client()
            client.force_login(self.admin_user)
            url = reverse('vessel_visit_transition', args=[self.location.pk, self.visit.pk])
            return client.post(url, {'status': 'Complete'}).status_code

        results = self.run_concurrently([('admin', self.admin_post(data)), ('panel', panel)])

        self.assertEqual(results['admin'], self.saved(), results)
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        self.assertEqual(visit.status, CarrierVisit.COMPLETE)
        self.assertEqual(visit.status_revision, revision_before + 1, results)
        self.assertEqual(self.complete_events(), events_before + 1, results)


    def test_admin_post_waits_while_another_connection_holds_the_row_lock(self):
        """QA #155 m-1, timing-independent: the POST blocks on the lock, then saves.

        Another connection holds the visit row lock. The admin POST must show up
        as a backend waiting on a lock and must not have returned; with
        ``skip_locked=True`` (or no lock) it would return at once.
        """
        if connection.vendor != 'postgresql':
            self.skipTest('needs PostgreSQL row locks')
        data = self.form_data(status='Complete')
        locked, release = threading.Event(), threading.Event()
        result, errors = {}, {}

        def holder():
            connections.close_all()
            try:
                with transaction.atomic():
                    CarrierVisit.objects.select_for_update().get(pk=self.visit.pk)
                    locked.set()
                    release.wait(60)
            except Exception as exc:  # noqa: BLE001 - reported below
                errors['holder'] = exc
            finally:
                connections.close_all()

        def poster():
            connections.close_all()
            try:
                result['post'] = self.admin_post(data)()
            except Exception as exc:  # noqa: BLE001 - reported below
                errors['post'] = exc
            finally:
                connections.close_all()

        holder_thread = threading.Thread(target=holder)
        holder_thread.start()
        try:
            self.assertTrue(locked.wait(10), 'the holder did not get the row lock')
            post_thread = threading.Thread(target=poster)
            post_thread.start()
            blocked = self.wait_until_blocked_on_a_lock(post_thread)
            self.assertTrue(blocked, f'the admin POST did not wait for the row lock: {result} {errors}')
            self.assertTrue(post_thread.is_alive(), result)
            self.assertNotIn('post', result)
            self.assertEqual(
                CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.IN_OPERATION,
            )
        finally:
            release.set()
            holder_thread.join(30)
        post_thread.join(60)
        self.assertFalse(post_thread.is_alive(), 'the admin POST hung after the lock was released')
        self.assertEqual(errors, {}, errors)
        self.assertEqual(result['post'], self.saved())
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.COMPLETE)

    def test_two_concurrent_admin_overrides_write_one_complete_event_and_one_audit_row(self):
        if connection.vendor != 'postgresql':
            self.skipTest('needs PostgreSQL row locks to interleave two transactions')
        from minitos_core.models import WorkCompleteOverride
        Order.objects.filter(container_number__ib_carrier=self.visit).update(status=Order.PLANNED)
        self.assertGreater(visit_completion.open_work(self.visit).total, 0)
        data = self.form_data(
            status='Complete', override_open_work_guard='on', override_reason='Demo fallback',
        )
        events_before = self.complete_events()

        results = self.run_concurrently([
            ('first', self.admin_post(data)),
            ('second', self.admin_post(data)),
        ])

        self.assertEqual(list(results.values()), [self.saved(), self.saved()], results)
        self.assertEqual(CarrierVisit.objects.get(pk=self.visit.pk).status, CarrierVisit.COMPLETE)
        self.assertEqual(self.complete_events(), events_before + 1)
        self.assertEqual(WorkCompleteOverride.objects.filter(carrier_visit=self.visit).count(), 1)


class AdminGetObjectOutsideTransactionTests(AdminFormDataMixin, OrderFixtureMixin, TransactionTestCase):
    """Outside ``atomic()`` (autocommit) a POST loads the visit without a lock."""

    def test_post_outside_a_transaction_does_not_lock(self):
        # select_for_update() outside atomic() raises on PostgreSQL.
        self.assertFalse(connection.in_atomic_block)
        request = RequestFactory().post(self.change_url())
        request.user = self.admin_user
        with mock.patch.object(
            QuerySet, 'select_for_update', autospec=True, side_effect=lambda self, *a, **k: self,
        ) as lock:
            obj = self.model_admin.get_object(request, str(self.visit.pk))
        self.assertEqual(obj.pk, self.visit.pk)
        self.assertEqual(lock.call_count, 0)
