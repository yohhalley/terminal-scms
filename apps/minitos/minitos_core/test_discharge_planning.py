"""TCL-010: discharge orders are created when a vessel visit goes InOperation.

Since TCL-010b the import_v1 seed creates no orders: container visits only,
no yard reservations. "Adopts" tests plan once first to get an existing order
(a rerun, or an order created before TCL-010b).
"""

import io
import random

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import RequestFactory, TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from minitos_core.models import (
    CarrierVisit,
    ContainerVisit,
    LayoutAsset,
    Order,
    OrderLeg,
    OrderRoutePlan,
    Position,
)
from minitos_core.scenarios import reset_scenario, run_step
from minitos_core.services import discharge_planning, yard_planning
from minitos_core.services.discharge_planning import (
    CODE_NO_FREE_SLOT,
    DischargePlanningError,
    plan_visit_discharge,
)

User = get_user_model()


def block_slots():
    """Ground (tier 1) slots of BLOCK01."""
    return Position.objects.filter(pile__storage_grid__name='BLOCK01', tier=1)


def all_block_slots():
    """Every BLOCK01 slot up to the grid max_tier (for full-block tests)."""
    return Position.objects.filter(pile__storage_grid__name='BLOCK01')


class DischargePlanningTestBase(TestCase):
    containers = 3

    def setUp(self):
        reset_scenario('import_v1', containers=self.containers)
        self.visit = CarrierVisit.objects.get()
        self.containers_on_visit = list(
            ContainerVisit.objects.filter(ib_carrier=self.visit).order_by('pk')
        )

    def move_to_in_operation(self):
        self.visit.status = CarrierVisit.IN_OPERATION
        self.visit.save()
        self.visit.refresh_from_db()

    def discharge_orders(self):
        return Order.objects.filter(
            container_number__ib_carrier=self.visit, order_type=Order.MOVE_IN,
        ).order_by('pk')


class CreatesOrdersTests(DischargePlanningTestBase):
    def test_seed_leaves_no_orders_and_no_reserved_slots(self):
        # TCL-010b: planning at InOperation is the single creation path.
        self.assertFalse(self.discharge_orders().exists())
        self.assertFalse(Position.objects.filter(is_reserved=True).exists())

    def test_in_operation_creates_one_planned_order_per_container_with_three_legs(self):
        self.move_to_in_operation()

        orders = list(self.discharge_orders())
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)
        # BL-34a (D-079): the seed stows box n at tier 82 + 2n, so the last
        # box is on top and is planned (and prioritised) first.
        self.assertEqual(
            [order.container_number_id for order in orders],
            [cv.pk for cv in reversed(self.containers_on_visit)],
        )
        self.assertEqual(
            [order.priority for order in orders], sorted(order.priority for order in orders),
        )
        for order in orders:
            self.assertEqual(order.status, Order.PLANNED)
            self.assertEqual(order.work_queue.name, 'QC01-WQ')
            plan = OrderRoutePlan.objects.get(order=order)
            self.assertEqual(plan.status, OrderRoutePlan.ACTIVE)
            legs = list(order.order_legs.order_by('sequence'))
            self.assertEqual(
                [(leg.leg_kind, leg.equipment_type.equipment_type) for leg in legs],
                [(OrderLeg.HANDLE, 'STS'), (OrderLeg.MOVE, 'TT'), (OrderLeg.HANDLE, 'RTG')],
            )
            self.assertTrue(all(leg.route_plan_id == plan.pk for leg in legs))
            # Hand-off chain: each leg starts where the previous one ended.
            self.assertEqual(legs[0].start_position_id, order.from_position_id)
            self.assertEqual(legs[0].end_position_id, legs[1].start_position_id)
            self.assertEqual(legs[1].end_position_id, legs[2].start_position_id)
            # Legs 1-2 end with no yard destination (OES hands off to the next
            # CHE); only leg 3 ends on a yard slot.
            self.assertIsNone(legs[0].end_position.stack_position_id)
            self.assertIsNone(legs[1].end_position.stack_position_id)
            slot = legs[2].end_position.stack_position
            self.assertIsNotNone(slot)
            self.assertEqual(legs[2].end_position_id, order.to_position_id)
            self.assertEqual(slot.pile.storage_grid.name, 'BLOCK01')
            self.assertEqual(slot.tier, 1)
            self.assertTrue(slot.is_reserved)
            self.assertIsNone(slot.container_visit_id)
            # The truck leg has a road route; the crane legs have none.
            self.assertGreater(legs[1].route_edges.count(), 0)
            self.assertGreater(legs[1].distance, 0)
            self.assertEqual(legs[0].route_edges.count(), 0)
            self.assertEqual(legs[2].route_edges.count(), 0)
        destinations = [order.to_position_id for order in orders]
        self.assertEqual(len(set(destinations)), len(destinations))

    def test_running_twice_does_not_duplicate(self):
        self.move_to_in_operation()
        first = list(self.discharge_orders().values_list('pk', 'to_position_id'))
        legs = OrderLeg.objects.count()

        again = plan_visit_discharge(self.visit)
        self.visit.save()  # same status: not a transition, plans nothing
        run_step('import_v1', 'visit-in-operation')

        self.assertEqual(list(self.discharge_orders().values_list('pk', 'to_position_id')), first)
        self.assertEqual(OrderLeg.objects.count(), legs)
        self.assertEqual([item.created for item in again], [False] * len(first))

    def test_yard_slots_are_deterministic_across_reruns(self):
        self.move_to_in_operation()
        first = [order.to_position.code for order in self.discharge_orders()]

        reset_scenario('import_v1', containers=self.containers)
        self.visit = CarrierVisit.objects.get()
        self.move_to_in_operation()

        self.assertEqual([order.to_position.code for order in self.discharge_orders()], first)

    def test_rng_is_injectable_and_draws_from_the_free_slots(self):
        # The demo seed turns the compact fill on (D-115 PR2); this is the random draw.
        LayoutAsset.objects.filter(code='BLOCK01').update(metadata={})
        free = list(discharge_planning.free_yard_slots(block_slots().first().pile.storage_grid))
        expected = yard_planning.choose_slots(
            free, self.containers, random.Random(42),
            containers=list(discharge_planning.discharge_container_visits(self.visit)),
        )

        planned = plan_visit_discharge(self.visit, rng=random.Random(42))

        self.assertEqual(
            [item.order.to_position_id for item in planned],
            [slot.operational_position.pk for slot in expected],
        )
        self.assertTrue(all(item.created for item in planned))

    def test_reserved_or_occupied_slots_are_not_used(self):
        grid = block_slots().first().pile.storage_grid
        free = list(discharge_planning.free_yard_slots(grid))
        # Keep the first free ground slots so the plan stays on tier 1.
        keep = [slot for slot in free if slot.tier == 1][:self.containers]
        all_block_slots().exclude(pk__in=[slot.pk for slot in keep]).update(is_reserved=True)

        self.move_to_in_operation()

        self.assertEqual(
            sorted(order.to_position_id for order in self.discharge_orders()),
            sorted(slot.operational_position.pk for slot in keep),
        )

    def test_containers_already_off_the_vessel_get_no_order(self):
        landed = self.containers_on_visit[0]
        landed.status = ContainerVisit.AT_YARD
        landed.save()

        self.move_to_in_operation()

        self.assertEqual(
            [order.container_number_id for order in self.discharge_orders()],
            [cv.pk for cv in reversed(self.containers_on_visit[1:])],  # top tier first (BL-34a)
        )

    def test_no_free_slot_refuses_in_operation_with_a_clear_error(self):
        all_block_slots().update(is_reserved=True)
        self.visit.status = CarrierVisit.IN_OPERATION

        with self.assertRaises(DischargePlanningError) as caught:
            self.visit.save()

        self.assertEqual(caught.exception.planning_code, CODE_NO_FREE_SLOT)
        self.assertIn('0 free slot', caught.exception.planning_message)
        self.assertIn('BLOCK01', caught.exception.planning_message)
        self.assertIn('V001', caught.exception.planning_message)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.ARRIVED)  # rolled back
        self.assertFalse(self.discharge_orders().exists())

    def test_fewer_free_slots_than_containers_plans_nothing(self):
        grid = block_slots().first().pile.storage_grid
        free = [slot for slot in discharge_planning.free_yard_slots(grid) if slot.tier == 1]
        keep = free[:self.containers - 1]
        all_block_slots().exclude(pk__in=[slot.pk for slot in keep]).update(is_reserved=True)

        with self.assertRaises(DischargePlanningError):
            plan_visit_discharge(self.visit)

        self.assertFalse(self.discharge_orders().exists())
        self.assertEqual(
            Position.objects.filter(is_reserved=False, pile__storage_grid=grid).count(),
            self.containers - 1,
        )


class AdoptsExistingOrderTests(DischargePlanningTestBase):
    def setUp(self):
        super().setUp()
        # An existing live order per container, planned while still Arrived.
        plan_visit_discharge(self.visit)

    def test_existing_orders_are_adopted_not_duplicated(self):
        existing = list(self.discharge_orders().values_list('pk', 'to_position_id', 'status'))
        self.assertEqual(len(existing), self.containers)
        legs = OrderLeg.objects.count()

        self.move_to_in_operation()

        self.assertEqual(list(self.discharge_orders().values_list('pk', 'to_position_id', 'status')), existing)
        self.assertEqual(OrderLeg.objects.count(), legs)

    def test_only_containers_without_an_order_get_one(self):
        kept = self.discharge_orders().first()
        self.discharge_orders().exclude(pk=kept.pk).delete()

        planned = plan_visit_discharge(self.visit)

        self.assertEqual([item.created for item in planned], [False] + [True] * (self.containers - 1))
        self.assertEqual(planned[0].order.pk, kept.pk)
        self.assertEqual(self.discharge_orders().count(), self.containers)
        destinations = list(self.discharge_orders().values_list('to_position_id', flat=True))
        self.assertEqual(len(set(destinations)), len(destinations))

    def test_cancelled_order_is_not_adopted(self):
        cancelled = self.discharge_orders().first()
        cancelled.status = Order.CANCELLED
        cancelled.save()

        planned = plan_visit_discharge(self.visit)

        self.assertTrue(planned[0].created)
        self.assertNotEqual(planned[0].order.pk, cancelled.pk)

    LOGGER = 'minitos_core.services.discharge_planning'

    def test_adopted_order_matching_the_plan_logs_no_warning(self):
        with self.assertNoLogs(self.LOGGER, level='WARNING'):
            planned = plan_visit_discharge(self.visit)
        self.assertEqual([item.created for item in planned], [False] * self.containers)

    def test_adopted_order_with_mismatched_legs_is_kept_and_logs_a_warning(self):
        order = self.discharge_orders().first()
        rtg_leg = order.order_legs.get(sequence=3)
        tt_type = order.order_legs.get(sequence=2).equipment_type
        rtg_leg.equipment_type = tt_type
        rtg_leg.save()
        legs_before = list(OrderLeg.objects.order_by('pk').values_list('pk', 'equipment_type_id'))

        with self.assertLogs(self.LOGGER, level='WARNING') as logs:
            planned = plan_visit_discharge(self.visit)

        self.assertEqual(planned[0].order.pk, order.pk)
        self.assertFalse(planned[0].created)
        self.assertEqual(len(logs.records), 1)
        message = logs.records[0].getMessage()
        self.assertIn(str(order.pk), message)
        self.assertIn(str(order.container_number_id), message)
        self.assertIn('RTG', message)
        self.assertEqual(list(OrderLeg.objects.order_by('pk').values_list('pk', 'equipment_type_id')), legs_before)

    def test_adopting_existing_orders_logs_no_warning(self):
        with self.assertNoLogs(self.LOGGER, level='WARNING'):
            self.move_to_in_operation()
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)

    def test_adopted_orders_with_no_free_slot_still_move(self):
        all_block_slots().update(is_reserved=True)
        self.move_to_in_operation()
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)


class TriggerPathTests(DischargePlanningTestBase):
    """The API transition and the admin change page both plan (model save)."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_superuser(
            username='tcl010-admin', email='admin@terminal-scms.invalid', password='test-password',
        )

    def transition(self, new_status):
        client = APIClient()
        client.force_authenticate(user=self.user)
        url = reverse('minitos_core:transition_visit_status', args=[self.visit.pk])
        return client.post(url, {'status': new_status}, format='json')

    def admin_post(self, new_status):
        self.client.force_login(self.user)
        model_admin = admin.site._registry[CarrierVisit]
        change_url = reverse('admin:minitos_core_carriervisit_change', args=[self.visit.pk])
        request = RequestFactory().get(change_url)
        request.user = self.user
        form = model_admin.get_form(request, self.visit)(instance=self.visit)
        data = {}
        for name, field in form.fields.items():
            value = form[name].value()
            if value is None or hasattr(field, 'fields'):
                continue
            data[name] = value
        data['status'] = new_status
        return self.client.post(change_url, data)

    def test_transition_api_creates_orders(self):
        response = self.transition('InOperation')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(self.discharge_orders().count(), self.containers)

    def test_transition_api_no_free_slot_is_409_with_code(self):
        all_block_slots().update(is_reserved=True)
        response = self.transition('InOperation')
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT, response.content)
        self.assertEqual(response.data['code'], CODE_NO_FREE_SLOT)
        self.assertIn('BLOCK01', response.data['message'])
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.ARRIVED)
        self.assertFalse(self.discharge_orders().exists())

    def test_rest_patch_creates_orders_and_no_free_slot_is_400(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        url = reverse(
            'minitos_core:carrier-visit-detail',
            kwargs={'location_pk': self.visit.location_id, 'pk': self.visit.pk},
        )
        all_block_slots().update(is_reserved=True)
        response = client.patch(url, {'status': 'InOperation'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
        self.assertEqual(response.data['status'][0].code, CODE_NO_FREE_SLOT)
        self.assertFalse(self.discharge_orders().exists())

        all_block_slots().update(is_reserved=False)
        response = client.patch(url, {'status': 'InOperation'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(self.discharge_orders().count(), self.containers)

    def test_admin_change_page_creates_orders(self):
        response = self.admin_post('InOperation')
        self.assertEqual(response.status_code, 302, response.content[:2000])
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)
        self.assertEqual(self.discharge_orders().count(), self.containers)

    def test_admin_change_page_no_free_slot_shows_the_error_on_status(self):
        all_block_slots().update(is_reserved=True)
        response = self.admin_post('InOperation')
        self.assertEqual(response.status_code, 200)
        errors = response.context['adminform'].form.errors
        self.assertIn('status', errors)
        self.assertIn('BLOCK01', errors['status'][0])
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.ARRIVED)
        self.assertFalse(self.discharge_orders().exists())


class VisitInOperationStepTests(DischargePlanningTestBase):
    containers = 1

    def test_step_moves_the_seeded_visit_and_creates_its_order(self):
        self.assertFalse(self.discharge_orders().exists())
        result = run_step('import_v1', 'visit-in-operation')
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)
        created = self.discharge_orders().get()
        self.assertEqual([(item.order.pk, item.created) for item in result.planned], [(created.pk, True)])

    def test_step_then_release_discharge(self):
        run_step('import_v1', 'visit-in-operation')
        order = run_step('import_v1', 'release-discharge')
        self.assertEqual(order.status, Order.RELEASED)
        self.assertEqual(order.order_legs.count(), 3)

    def test_management_command_prints_a_summary_and_is_rerunnable(self):
        out = io.StringIO()
        call_command('scenario_step', 'import_v1', 'visit-in-operation', stdout=out)
        self.assertIn('visit V001 Arrived -> InOperation', out.getvalue())
        self.assertIn('1 created, 0 adopted', out.getvalue())
        out = io.StringIO()
        call_command('scenario_step', 'import_v1', 'visit-in-operation', stdout=out)
        self.assertIn('InOperation -> InOperation', out.getvalue())
        self.assertIn('0 created, 1 adopted', out.getvalue())
        self.assertEqual(self.discharge_orders().count(), 1)
