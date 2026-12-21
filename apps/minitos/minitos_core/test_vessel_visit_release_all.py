"""POL-13 / D-101: session POST that releases a visit's whole discharge ("Run scenario")."""

import json
import threading
import time
from unittest import mock

from django.contrib.auth.models import User
from django.db import connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse

from minitos_core.models import (
    CarrierVisit, IntegrationOutbox, Location, Order, OrderRoutePlan,
)
from minitos_core.scenarios import import_v1, reset_scenario, run_step
from minitos_core.services.discharge_release_all import release_all_planned_discharge

RELEASED_SCHEMA = 'scms.order.released.v1'


def release_all_url(location, visit):
    return reverse('vessel_visit_release_all', args=[location.pk, visit.pk])


class VesselVisitReleaseAllTests(TestCase):
    containers = 3

    def setUp(self):
        reset_scenario('import_v1', containers=self.containers)
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        self.user = User.objects.create_user(username='pol13-release-all', password='test-password')
        self.client.force_login(self.user)
        self.url = release_all_url(self.location, self.visit)

    def post(self, url=None, *, client=None, body='{}', content_type='application/json', **extra):
        return (client or self.client).post(url or self.url, body, content_type=content_type, **extra)

    def planned(self):
        return list(
            Order.objects.filter(order_type=Order.MOVE_IN, status=Order.PLANNED)
            .order_by('priority', 'pk')
        )

    def released_events(self):
        return IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).order_by('created_at')

    def test_releases_every_planned_discharge_order_in_priority_order(self):
        planned = self.planned()
        self.assertEqual(len(planned), self.containers)
        response = self.post()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertEqual(response.json(), {
            'released_count': self.containers,
            'order_ids': [order.pk for order in planned],
            'remaining_planned': 0,
        })
        self.assertFalse(Order.objects.filter(order_type=Order.MOVE_IN, status=Order.PLANNED).exists())
        self.assertEqual(
            Order.objects.filter(order_type=Order.MOVE_IN, status=Order.RELEASED).count(),
            self.containers,
        )
        events = list(self.released_events())
        self.assertEqual(len(events), self.containers)
        self.assertEqual(
            [event.payload['data']['order']['id'] for event in events],
            [order.pk for order in planned],
        )

    def test_work_queue_is_kept_on_released_orders(self):
        queues = {order.pk: order.work_queue_id for order in self.planned()}
        self.post()
        for order in Order.objects.filter(pk__in=queues):
            self.assertEqual(order.work_queue_id, queues[order.pk])
            self.assertEqual(order.work_queue.name, import_v1.WORK_QUEUE_NAME)

    def test_repeat_is_idempotent(self):
        self.assertEqual(self.post().status_code, 200)
        again = self.post()
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(again.json(), {'released_count': 0, 'order_ids': [], 'remaining_planned': 0})
        self.assertEqual(self.released_events().count(), self.containers)

    def test_releases_only_what_is_left_after_a_step_release(self):
        first = self.planned()[0]
        run_step('import_v1', 'release-discharge')
        first.refresh_from_db()
        self.assertEqual(first.status, Order.RELEASED)
        response = self.post()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body['released_count'], self.containers - 1)
        self.assertNotIn(first.pk, body['order_ids'])
        self.assertEqual(body['remaining_planned'], 0)

    def test_empty_or_form_body_is_accepted(self):
        response = self.post(body='', content_type='application/x-www-form-urlencoded')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['released_count'], self.containers)

    def test_refusal_rolls_everything_back_with_409(self):
        planned = self.planned()
        blocked = planned[-1]
        OrderRoutePlan.objects.filter(order=blocked).delete()
        response = self.post()
        self.assertEqual(response.status_code, 409, response.content)
        body = response.json()
        self.assertEqual(body['reason'], 'release_refused')
        self.assertEqual(body['order_id'], blocked.pk)
        self.assertEqual(body['released_count'], 0)
        self.assertEqual(body['order_ids'], [])
        self.assertEqual(body['remaining_planned'], self.containers)
        self.assertIn('active route plan', body['detail'])
        number = blocked.container_number.container_number_id
        self.assertEqual(body['container_number'], number)
        self.assertTrue(
            body['detail'].startswith(f'Container {number} (order {blocked.pk}): '),
            body['detail'],
        )
        self.assertEqual(len(self.planned()), self.containers)
        self.assertEqual(self.released_events().count(), 0)

    def test_anonymous_is_redirected_to_login(self):
        response = self.post(client=Client())
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response['Location'])
        self.assertEqual(len(self.planned()), self.containers)

    def test_csrf_is_enforced(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(self.post(client=client).status_code, 403)
        self.assertEqual(len(self.planned()), self.containers)

    def test_forbidden_without_manage_capability(self):
        capabilities = {
            'can_view_terminal': True,
            'can_edit_terminal': False,
            'can_manage_berth_plan': False,
        }
        with mock.patch('minitos_core.views.terminal_capabilities', return_value=capabilities):
            response = self.post()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(self.planned()), self.containers)

    def test_other_methods_are_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(self.client.put(self.url, '{}', content_type='application/json').status_code, 405)
        self.assertEqual(self.client.delete(self.url).status_code, 405)
        self.assertEqual(len(self.planned()), self.containers)

    def test_unknown_wrong_terminal_or_non_vessel_visit_is_404(self):
        other = Location.objects.create(
            name='Other Terminal', location_type='TL', latitude=0, longitude=0,
            map_origin_latitude=0, map_origin_longitude=0,
        )
        foreign = CarrierVisit.objects.create(
            name='FOREIGN-V', location=other, status=CarrierVisit.IN_OPERATION,
        )
        truck = CarrierVisit.objects.create(
            name='TRUCK-V', location=self.location, visit_type=CarrierVisit.TRUCK,
            status=CarrierVisit.ARRIVED,
        )
        self.assertEqual(self.post(release_all_url(self.location, foreign)).status_code, 404)
        self.assertEqual(self.post(release_all_url(self.location, truck)).status_code, 404)
        self.assertEqual(
            self.post(reverse('vessel_visit_release_all', args=[self.location.pk, 999999])).status_code,
            404,
        )
        self.assertEqual(
            self.post(reverse('vessel_visit_release_all', args=[999999, self.visit.pk])).status_code,
            404,
        )
        self.assertEqual(len(self.planned()), self.containers)

    def test_url_shape(self):
        self.assertEqual(
            self.url,
            f'/terminals/{self.location.pk}/vessel-visits/{self.visit.pk}/release-all.json',
        )


class VesselVisitReleaseAllVisitStatusTests(TestCase):
    def setUp(self):
        reset_scenario('import_v1', containers=2)
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        user = User.objects.create_user(username='pol13-status', password='test-password')
        self.client.force_login(user)
        self.url = release_all_url(self.location, self.visit)

    def post(self):
        return self.client.post(self.url, json.dumps({}), content_type='application/json')

    def planned(self):
        return Order.objects.filter(order_type=Order.MOVE_IN, status=Order.PLANNED).count()

    def test_closed_visit_is_409(self):
        # D-131 (D-127 Q2 C): before In Operation the panel now releases (see
        # test_d131_visit_release); only a closed visit is refused.
        for status in (CarrierVisit.COMPLETE, CarrierVisit.DEPARTED):
            CarrierVisit.objects.filter(pk=self.visit.pk).update(status=status)
            response = self.post()
            self.assertEqual(response.status_code, 409, (status, response.content))
            body = response.json()
            self.assertEqual(body['reason'], 'visit_not_in_operation')
            self.assertEqual(body['visit_status'], status)
            self.assertEqual(body['released_count'], 0)
            self.assertEqual(body['order_ids'], [])
            self.assertEqual(body['remaining_planned'], 2)
            self.assertEqual(
                body['detail'],
                f'Visit {self.visit.name} is {CarrierVisit.status_label(status)}; '
                'work instructions cannot be released once the visit is '
                'Work complete or Departed.',
            )
            self.assertEqual(self.planned(), 2)
        self.assertFalse(IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).exists())

    def test_in_operation_visit_releases(self):
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)
        self.assertEqual(self.post().status_code, 200)

    def test_before_in_operation_there_are_no_orders_and_nothing_is_released(self):
        # D-131 (D-127 Q2 C): no longer refused before In Operation; with no
        # planned orders the call is a 200 that releases nothing.
        reset_scenario('import_v1')
        location = Location.objects.get(name=import_v1.LOCATION_NAME)
        visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=location)
        response = self.client.post(
            release_all_url(location, visit), json.dumps({}), content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['released_count'], 0)
        self.assertEqual(response.json()['remaining_planned'], 0)


@skipUnlessDBFeature('has_select_for_update')
class VesselVisitReleaseAllRaceTests(TransactionTestCase):
    """Real concurrency on PostgreSQL: two release-all calls never both report the orders.

    The first call keeps its transaction open after releasing; the second one
    must wait on the order row locks and then find nothing left to release.
    Without the row lock both would answer the whole list.
    """

    containers = 3

    def setUp(self):
        reset_scenario('import_v1', containers=self.containers)
        run_step('import_v1', 'visit-in-operation')
        location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit_pk = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=location).pk

    def waiting_on_a_lock(self):
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_stat_clear_snapshot()')
            cursor.execute(
                'SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()'
                " AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
            )
            return cursor.fetchone()[0]

    def test_second_release_all_waits_and_releases_nothing(self):
        if connection.vendor != 'postgresql':
            self.skipTest('needs PostgreSQL row locks to interleave two transactions')
        results, errors = {}, {}
        first_released = threading.Event()

        def first():
            try:
                with transaction.atomic():
                    visit = CarrierVisit.objects.get(pk=self.visit_pk)
                    results['first'] = release_all_planned_discharge(visit).order_ids
                    first_released.set()
                    # Hold the locks until the second call is blocked behind them.
                    deadline = time.monotonic() + 10
                    while not self.waiting_on_a_lock():
                        if time.monotonic() > deadline:
                            raise AssertionError('the second release never waited on a lock')
                        time.sleep(0.05)
            except Exception as exc:  # noqa: BLE001 - reported by the assertion below
                errors['first'] = exc
                first_released.set()
            finally:
                connections.close_all()

        def second():
            try:
                first_released.wait(10)
                visit = CarrierVisit.objects.get(pk=self.visit_pk)
                results['second'] = release_all_planned_discharge(visit).order_ids
            except Exception as exc:  # noqa: BLE001
                errors['second'] = exc
            finally:
                connections.close_all()

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertFalse(any(thread.is_alive() for thread in threads), 'a thread hung')
        self.assertEqual(errors, {}, errors)
        self.assertEqual(len(results['first']), self.containers)
        self.assertEqual(results['second'], [])
        self.assertEqual(
            IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).count(), self.containers,
        )
        self.assertFalse(Order.objects.filter(order_type=Order.MOVE_IN, status=Order.PLANNED).exists())
