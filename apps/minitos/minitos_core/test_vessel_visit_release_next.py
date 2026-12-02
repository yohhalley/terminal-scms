"""POL-12 / D-101: session POST to release the next planned discharge order."""

import json
from unittest import mock

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from minitos_core.models import (
    CarrierVisit, IntegrationOutbox, Location, Order, WorkQueue,
)
from minitos_core.scenarios import import_v1, reset_scenario, run_step

RELEASED_SCHEMA = 'scms.order.released.v1'


def release_url(location, visit):
    return reverse('vessel_visit_release_next', args=[location.pk, visit.pk])


class VesselVisitReleaseNextTests(TestCase):
    def setUp(self):
        reset_scenario('import_v1')
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        self.user = User.objects.create_user(username='pol12-release', password='test-password')
        self.client.force_login(self.user)
        self.url = release_url(self.location, self.visit)

    def post(self, url=None, data=None, *, client=None, content_type='application/json', **extra):
        body = json.dumps(data or {}) if content_type == 'application/json' else (data or {})
        return (client or self.client).post(
            url or self.url, body, content_type=content_type, **extra,
        )

    def test_anonymous_is_redirected(self):
        client = Client()
        response = self.post(client=client)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response['Location'])
        self.assertFalse(Order.objects.filter(status=Order.RELEASED).exists())

    def test_forbidden_without_manage_capability(self):
        capabilities = {
            'can_view_terminal': True,
            'can_edit_terminal': False,
            'can_manage_berth_plan': False,
        }
        with mock.patch('minitos_core.views.terminal_capabilities', return_value=capabilities):
            response = self.post()
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Order.objects.filter(status=Order.RELEASED).exists())

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_unknown_or_wrong_terminal_or_non_vessel_visit_is_404(self):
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
        self.assertEqual(self.post(release_url(self.location, foreign)).status_code, 404)
        self.assertEqual(self.post(release_url(self.location, truck)).status_code, 404)
        missing = release_url(self.location, self.visit).replace(
            f'/{self.visit.pk}/', '/999999/',
        )
        self.assertEqual(self.post(missing).status_code, 404)
        self.assertFalse(Order.objects.filter(status=Order.RELEASED).exists())

    def test_unknown_location_is_404(self):
        url = reverse('vessel_visit_release_next', args=[999999, self.visit.pk])
        self.assertEqual(self.post(url).status_code, 404)

    def test_releases_next_planned_order_and_decrements_remaining(self):
        reset_scenario('import_v1', containers=3)
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        self.url = release_url(self.location, self.visit)
        planned = list(
            Order.objects.filter(status=Order.PLANNED, order_type=Order.MOVE_IN)
            .order_by('priority', 'pk')
        )
        self.assertEqual(len(planned), 3)
        first = planned[0]

        response = self.post()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        first.refresh_from_db()
        self.assertEqual(body, {
            'released': True,
            'order_id': first.pk,
            'container_number': first.container_number.container_number.container_number,
            'work_queue': import_v1.WORK_QUEUE_NAME,
            'work_queue_id': first.work_queue_id,
            'status': Order.RELEASED,
            'remaining_planned': 2,
        })
        self.assertEqual(first.status, Order.RELEASED)
        self.assertEqual(
            IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).count(), 1,
        )

        second = self.post()
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(second.json()['remaining_planned'], 1)
        self.assertEqual(
            Order.objects.filter(status=Order.PLANNED).count(), 1,
        )
        self.assertEqual(
            IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).count(), 2,
        )

    def test_empty_queue_is_200_with_no_planned_orders(self):
        run_step('import_v1', 'release-discharge')
        response = self.post()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {
            'released': False,
            'reason': 'no_planned_orders',
            'remaining_planned': 0,
            'detail': 'No planned discharge order is left to release on this visit.',
        })
        self.assertEqual(
            IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).count(), 1,
        )

    def test_visit_without_planning_is_refused_as_not_in_operation(self):
        reset_scenario('import_v1')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        self.url = release_url(self.location, self.visit)
        self.assertEqual(self.visit.status, CarrierVisit.ARRIVED)
        response = self.post()
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()['reason'], 'visit_not_in_operation')
        self.assertEqual(response.json()['visit_status'], CarrierVisit.ARRIVED)
        self.assertEqual(response.json()['remaining_planned'], 0)
        self.assertFalse(response.json()['released'])
        self.assertFalse(IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).exists())

    def test_visit_that_is_not_in_operation_is_409(self):
        # Same statuses, reason, visit_status and detail wording as release-all.json.
        # There is no "Scheduled" status; Created (PLANNED) is the pre-operation one.
        planned = Order.objects.filter(order_type=Order.MOVE_IN, status=Order.PLANNED).count()
        self.assertGreater(planned, 0)
        for status in (
            CarrierVisit.PLANNED, CarrierVisit.ANNOUNCED, CarrierVisit.ARRIVED,
            CarrierVisit.COMPLETE, CarrierVisit.DEPARTED,
        ):
            CarrierVisit.objects.filter(pk=self.visit.pk).update(status=status)
            self.visit.refresh_from_db()
            response = self.post()
            self.assertEqual(response.status_code, 409, (status, response.content))
            body = response.json()
            self.assertEqual(body['reason'], 'visit_not_in_operation')
            self.assertEqual(body['visit_status'], status)
            self.assertFalse(body['released'])
            self.assertEqual(body['remaining_planned'], planned)
            self.assertEqual(
                body['detail'],
                f'Visit {self.visit.name} is {self.visit.get_status_display()}; '
                'discharge orders can only be released while the visit is In Operation.',
            )
            self.assertEqual(
                Order.objects.filter(order_type=Order.MOVE_IN, status=Order.PLANNED).count(),
                planned,
            )
        self.assertFalse(Order.objects.filter(status=Order.RELEASED).exists())
        self.assertFalse(IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).exists())

    def test_does_not_release_another_visit_order(self):
        other = Location.objects.create(
            name='Other Release Terminal', location_type='TL', latitude=0, longitude=0,
            map_origin_latitude=0, map_origin_longitude=0,
        )
        foreign = CarrierVisit.objects.create(
            name='OTHER-V', location=other, status=CarrierVisit.IN_OPERATION,
        )
        response = self.post(release_url(other, foreign))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['reason'], 'no_planned_orders')
        self.assertEqual(Order.objects.filter(status=Order.RELEASED).count(), 0)
        self.assertEqual(Order.objects.filter(status=Order.PLANNED).count(), 1)

    def test_explicit_order_id_and_unknown_order_id(self):
        order = Order.objects.get()
        response = self.post(data={'order_id': order.pk})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['order_id'], order.pk)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.RELEASED)

        replay = self.post(data={'order_id': order.pk})
        self.assertEqual(replay.status_code, 200, replay.content)
        self.assertTrue(replay.json()['released'])
        self.assertEqual(
            IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).count(), 1,
        )

        missing = self.post(data={'order_id': 999999})
        self.assertEqual(missing.status_code, 404, missing.content)
        self.assertEqual(missing.json()['reason'], 'order_not_found')

    def test_work_queue_on_another_terminal_is_404(self):
        other = Location.objects.create(
            name='Queue Terminal', location_type='TL', latitude=0, longitude=0,
            map_origin_latitude=0, map_origin_longitude=0,
        )
        foreign_queue = WorkQueue.objects.create(name='OTHER-WQ', location=other, is_active=True)
        response = self.post(data={'work_queue_id': foreign_queue.pk})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Order.objects.filter(status=Order.RELEASED).exists())

    def test_invalid_json_and_non_integer_ids_are_400(self):
        response = self.client.post(self.url, '{', content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_json')
        response = self.post(data={'order_id': 'abc'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_request')
        self.assertFalse(Order.objects.filter(status=Order.RELEASED).exists())

    def test_non_finite_json_ids_are_400(self):
        # QA S-1: json.loads accepts Infinity / 1e400 as inf; int(inf) is OverflowError.
        for body in (
            '{"order_id": Infinity}',
            '{"order_id": -Infinity}',
            '{"order_id": 1e400}',
            '{"work_queue_id": Infinity}',
        ):
            response = self.client.post(self.url, body, content_type='application/json')
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(response.json()['error'], 'invalid_request', body)
        self.assertFalse(Order.objects.filter(status=Order.RELEASED).exists())

    def test_post_without_csrf_token_is_refused(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(self.url, {}, content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Order.objects.filter(status=Order.RELEASED).exists())

    def test_post_with_csrf_token_is_accepted(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.get(reverse('vessel_visit_panel', args=[self.location.pk]))
        token = client.cookies['csrftoken'].value
        response = client.post(
            self.url, '{}', content_type='application/json',
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['released'])
        self.assertEqual(Order.objects.get().status, Order.RELEASED)
