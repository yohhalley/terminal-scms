"""D-131 (Yael, 21 Dec 2026): D-127 Q2 C and Q4 B, MiniTOS side.

Q2 C: early release (pre-planning) is allowed. A work instruction tied to a
vessel visit that is not yet In Operation (Created, Announced, Arrived) can be
released on every path: the Order API 'release' action, release_order, the
release-next / release-all services, the import_v1 'release-discharge' step and
the panel endpoints release-next.json / release-all.json. Closed visits (Work
complete, Departed) are still refused (D-127). OES holds the dispatch until the
visit is In Operation (execution/test_d131_visit_dispatch.py).

Q4 B: releasing a work instruction that is already released is refused with the
same closed-visit refusal when its visit is closed, instead of a silent
idempotent no-op. While the visit is not closed the repeat stays idempotent.
"""

import json

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from minitos_core.models import (
    CarrierVisit, IntegrationOutbox, Location, Order,
)
from minitos_core.scenarios import import_v1, reset_scenario, run_step
from minitos_core.services.discharge_release import release_next_planned_discharge
from minitos_core.services.discharge_release_all import (
    ReleaseAllRefused, release_all_planned_discharge,
)
from minitos_core.services.order_execution import release_order

RELEASED_SCHEMA = 'scms.order.released.v1'
CODE = 'visit_not_in_operation'
PRE_IN_OPERATION = (CarrierVisit.PLANNED, CarrierVisit.ANNOUNCED, CarrierVisit.ARRIVED)
CLOSED = (CarrierVisit.COMPLETE, CarrierVisit.DEPARTED)


class D131FixtureMixin:
    containers = 3

    def setUp(self):
        reset_scenario('import_v1', containers=self.containers)
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        self.user, _ = User.objects.get_or_create(username='d131-user')
        self.api = APIClient()
        self.api.force_authenticate(self.user)
        self.client.force_login(self.user)

    def reset(self):
        reset_scenario('import_v1', containers=self.containers)
        run_step('import_v1', 'visit-in-operation')
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)

    def set_visit(self, status):
        # QuerySet.update bypasses the forward-only / D-113 guards: a test shortcut.
        CarrierVisit.objects.filter(pk=self.visit.pk).update(status=status)
        self.visit.refresh_from_db()

    def planned(self):
        return list(
            Order.objects.filter(order_type=Order.MOVE_IN, status=Order.PLANNED)
            .order_by('priority', 'pk')
        )

    def released_events(self):
        return IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA)

    def release_url(self, order):
        return reverse(
            'minitos_core:order-release', args=[self.location.pk, order.work_queue_id, order.pk],
        )

    def panel_next(self, data=None):
        return self.client.post(
            reverse('vessel_visit_release_next', args=[self.location.pk, self.visit.pk]),
            json.dumps(data or {}), content_type='application/json',
        )

    def panel_all(self):
        return self.client.post(
            reverse('vessel_visit_release_all', args=[self.location.pk, self.visit.pk]),
            json.dumps({}), content_type='application/json',
        )


class PreInOperationReleaseAllowedTests(D131FixtureMixin, TestCase):
    """Q2 C: MiniTOS releases before In Operation (pre-planning)."""

    def test_release_order_service_releases_before_in_operation(self):
        for status in PRE_IN_OPERATION:
            with self.subTest(status=status):
                self.set_visit(status)
                order = self.planned()[0]
                released = release_order(order.pk)
                self.assertEqual(released.status, Order.RELEASED)
        self.assertEqual(self.released_events().count(), len(PRE_IN_OPERATION))

    def test_api_release_releases_before_in_operation(self):
        for status in PRE_IN_OPERATION:
            with self.subTest(status=status):
                self.set_visit(status)
                order = self.planned()[0]
                response = self.api.post(self.release_url(order), {}, format='json')
                self.assertEqual(response.status_code, 200, (status, response.content))
                order.refresh_from_db()
                self.assertEqual(order.status, Order.RELEASED)

    def test_release_next_service_releases_before_in_operation(self):
        for status in PRE_IN_OPERATION:
            with self.subTest(status=status):
                self.set_visit(status)
                result = release_next_planned_discharge(visit=self.visit)
                self.assertTrue(result.released)
                self.assertEqual(result.order.status, Order.RELEASED)

    def test_release_all_service_releases_before_in_operation(self):
        self.set_visit(CarrierVisit.ARRIVED)
        result = release_all_planned_discharge(self.visit)
        self.assertEqual(result.released_count, self.containers)
        self.assertEqual(self.planned(), [])

    def test_import_step_release_discharge_releases_before_in_operation(self):
        self.set_visit(CarrierVisit.ARRIVED)
        order = run_step('import_v1', 'release-discharge')
        self.assertEqual(self.released_events().count(), 1)
        self.assertEqual(Order.objects.filter(status=Order.RELEASED).count(), 1)
        del order

    def test_panel_release_next_releases_before_in_operation(self):
        for status in PRE_IN_OPERATION:
            with self.subTest(status=status):
                self.set_visit(status)
                response = self.panel_next()
                self.assertEqual(response.status_code, 200, (status, response.content))
                self.assertTrue(response.json()['released'], response.content)

    def test_panel_release_next_explicit_order_releases_before_in_operation(self):
        self.set_visit(CarrierVisit.ANNOUNCED)
        order = self.planned()[0]
        response = self.panel_next({'order_id': order.pk})
        self.assertEqual(response.status_code, 200, response.content)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.RELEASED)

    def test_panel_release_all_releases_before_in_operation(self):
        for status in PRE_IN_OPERATION:
            with self.subTest(status=status):
                self.reset()
                self.set_visit(status)
                response = self.panel_all()
                self.assertEqual(response.status_code, 200, (status, response.content))
                self.assertEqual(response.json()['released_count'], self.containers)

    def test_closed_visit_is_still_refused_on_every_path(self):
        for status in CLOSED:
            with self.subTest(status=status):
                self.set_visit(status)
                order = self.planned()[0]
                with self.assertRaises(ValidationError) as caught:
                    release_order(order.pk)
                self.assertEqual(caught.exception.code, CODE)
                self.assertEqual(
                    self.api.post(self.release_url(order), {}, format='json').status_code, 400,
                )
                for response in (self.panel_next(), self.panel_all()):
                    self.assertEqual(response.status_code, 409, response.content)
                    self.assertEqual(response.json()['reason'], CODE)
                with self.assertRaises(ValidationError):
                    release_next_planned_discharge(visit=self.visit)
                with self.assertRaises(ReleaseAllRefused):
                    release_all_planned_discharge(self.visit)
                with self.assertRaises(ValidationError):
                    run_step('import_v1', 'release-discharge')
                self.assertEqual(len(self.planned()), self.containers)
                self.assertEqual(self.released_events().count(), 0)


class RepeatedReleaseOnClosedVisitTests(D131FixtureMixin, TestCase):
    """Q4 B: a repeated release of an already-released work instruction on a
    closed visit gets the closed-visit refusal, not a silent no-op."""

    def released_then_closed(self, status):
        order = self.planned()[0]
        release_order(order.pk)
        self.set_visit(status)
        return order

    def test_release_order_repeat_is_refused_on_closed_visit(self):
        for status in CLOSED:
            with self.subTest(status=status):
                self.reset()
                order = self.released_then_closed(status)
                with self.assertRaises(ValidationError) as caught:
                    release_order(order.pk)
                self.assertEqual(caught.exception.code, CODE)
                message = ' '.join(caught.exception.messages)
                self.assertIn(import_v1.VISIT_NAME, message)
                self.assertIn(CarrierVisit.status_label(status), message)
                order.refresh_from_db()
                self.assertEqual(order.status, Order.RELEASED)
                self.assertEqual(self.released_events().count(), 1)

    def test_api_repeat_is_a_400_on_closed_visit(self):
        for status in CLOSED:
            with self.subTest(status=status):
                self.reset()
                order = self.released_then_closed(status)
                response = self.api.post(self.release_url(order), {}, format='json')
                self.assertEqual(response.status_code, 400, (status, response.content))
                self.assertIn(
                    'cannot be released once the visit is Work complete or Departed',
                    ' '.join(response.json()['status']),
                )
                self.assertEqual(self.released_events().count(), 1)

    def test_panel_release_next_explicit_repeat_is_refused_on_closed_visit(self):
        for status in CLOSED:
            with self.subTest(status=status):
                self.reset()
                order = self.released_then_closed(status)
                response = self.panel_next({'order_id': order.pk})
                self.assertEqual(response.status_code, 409, (status, response.content))
                self.assertFalse(response.json()['released'])
                # The panel's own closed-visit guard answers first, with the same
                # closed-visit refusal reason.
                self.assertEqual(response.json()['reason'], CODE)
                self.assertIn(CarrierVisit.status_label(status), response.json()['detail'])
                self.assertEqual(self.released_events().count(), 1)

    def test_repeat_stays_idempotent_while_the_visit_is_not_closed(self):
        for status in PRE_IN_OPERATION + (CarrierVisit.IN_OPERATION,):
            with self.subTest(status=status):
                self.reset()
                order = self.planned()[0]
                release_order(order.pk)
                self.set_visit(status)
                again = release_order(order.pk)
                self.assertEqual(again.status, Order.RELEASED)
                response = self.api.post(self.release_url(order), {}, format='json')
                self.assertEqual(response.status_code, 200, (status, response.content))
                panel = self.panel_next({'order_id': order.pk})
                self.assertEqual(panel.status_code, 200, (status, panel.content))
                self.assertTrue(panel.json()['released'])
                self.assertEqual(self.released_events().count(), 1)


CLOSED_RELEASE_SENTENCE = (
    'Work instructions cannot be released once the visit is Work complete or Departed.'
)


class ClosedVisitRefusalWordingTests(D131FixtureMixin, TestCase):
    """#171 / #173 SME and QA follow-up: after D-131 Q2 C a work instruction can
    be released before In Operation, so the closed-visit refusal must name the
    closed rule, not say release is only possible while In Operation."""

    def test_service_refusal_names_the_closed_rule(self):
        for status in CLOSED:
            with self.subTest(status=status):
                self.reset()
                self.set_visit(status)
                order = self.planned()[0]
                with self.assertRaises(ValidationError) as caught:
                    release_order(order.pk)
                self.assertEqual(
                    ' '.join(caught.exception.messages),
                    f'Order {order.pk} cannot be released: vessel visit '
                    f'{self.visit.name} is {CarrierVisit.status_label(status)}. '
                    + CLOSED_RELEASE_SENTENCE,
                )

    def test_repeated_release_refusal_names_the_closed_rule(self):
        for status in CLOSED:
            with self.subTest(status=status):
                self.reset()
                order = self.planned()[0]
                release_order(order.pk)
                self.set_visit(status)
                with self.assertRaises(ValidationError) as caught:
                    release_order(order.pk)
                message = ' '.join(caught.exception.messages)
                self.assertTrue(message.endswith(CLOSED_RELEASE_SENTENCE), message)
                self.assertNotIn('can only be released', message)

    def test_panel_refusals_name_the_closed_rule_in_work_instructions(self):
        for status in CLOSED:
            with self.subTest(status=status):
                self.reset()
                self.set_visit(status)
                expected = (
                    f'Visit {self.visit.name} is {CarrierVisit.status_label(status)}; '
                    'work instructions cannot be released once the visit is '
                    'Work complete or Departed.'
                )
                for response in (self.panel_next(), self.panel_all()):
                    self.assertEqual(response.status_code, 409, response.content)
                    detail = response.json()['detail']
                    self.assertEqual(detail, expected)
                    self.assertNotIn('discharge orders', detail)
