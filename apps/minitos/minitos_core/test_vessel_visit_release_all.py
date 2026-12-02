"""POL-13 / D-101: session POST that releases a visit's whole discharge ("Run scenario")."""

import json
from unittest import mock

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from minitos_core.models import (
    CarrierVisit, IntegrationOutbox, Location, Order, OrderRoutePlan,
)
from minitos_core.scenarios import import_v1, reset_scenario, run_step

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


class VesselVisitReleaseAllBeforeInOperationTests(TestCase):
    def test_no_orders_yet_answers_zero(self):
        reset_scenario('import_v1')
        location = Location.objects.get(name=import_v1.LOCATION_NAME)
        visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=location)
        user = User.objects.create_user(username='pol13-early', password='test-password')
        self.client.force_login(user)
        response = self.client.post(
            release_all_url(location, visit), json.dumps({}), content_type='application/json',
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {'released_count': 0, 'order_ids': [], 'remaining_planned': 0})
