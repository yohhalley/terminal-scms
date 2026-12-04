"""POL-11 (D-098): one work queue per crane per vessel visit, and the Crane plan.

Covers the model link and its constraint, the reversible migration, the
``import_v1`` seed link, discharge planning that uses the visit's own queue,
``services.crane_plan.get_vessel_visit_crane_plan``, the
``crane-plan.json`` endpoint, and the Queue / Crane fields of the discharge list.
"""

import importlib
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from minitos_core import demo_display
from minitos_core.models import (
    CarrierVisit, Che, ContainerOwner, ContainerUnit, ContainerVisit, EquipmentType, ISOType,
    LayoutVersion, Location, OperationalPosition, Order, WorkQueue,
)
from minitos_core.scenarios import reset_scenario
from minitos_core.scenarios.base import iso6346_check_digit
from minitos_core.services import crane_plan
from minitos_core.services.discharge_planning import (
    CODE_NO_WORK_QUEUE, DischargePlanningError, plan_visit_discharge,
)

# S-2: pick up the migration by its stable suffix so a later git mv of
# 0055_workqueue_crane_carrier_visit does not have to edit this file.
_WORKQUEUE_MIGRATION = next(
    Path(__file__).resolve().parent.joinpath('migrations').glob('*_workqueue_crane_carrier_visit.py')
)
WorkQueueCraneVisitMigration = importlib.import_module(
    f'minitos_core.migrations.{_WORKQUEUE_MIGRATION.stem}'
).Migration

ZERO = {key: 0 for key in crane_plan.JOB_COUNT_KEYS}


def make_location(name):
    return Location.objects.create(
        name=name, location_type='TL', latitude=41.35, longitude=2.17,
        map_origin_latitude=41.35, map_origin_longitude=2.17, timezone='UTC',
    )


def plan_url(location, visit):
    return reverse('vessel_visit_crane_plan_json', args=[location.pk, visit.pk])


class CranePlanTestCase(TestCase):
    """A bare terminal with two quay cranes, a truck and two vessel visits."""

    def setUp(self):
        self.location = make_location('Crane Plan Terminal')
        self.layout = LayoutVersion.objects.create(location=self.location, version=1)
        self.sts = EquipmentType.objects.create(name='STS crane', equipment_type=EquipmentType.STS)
        self.tt = EquipmentType.objects.create(name='Truck', equipment_type=EquipmentType.TT)
        self.qc1 = Che.objects.create(name='QC01', equipment_type=self.sts, location=self.location)
        self.qc2 = Che.objects.create(name='QC02', equipment_type=self.sts, location=self.location)
        self.tt1 = Che.objects.create(name='TT01', equipment_type=self.tt, location=self.location)
        self.visit = self.make_visit('V-A')
        self.other_visit = self.make_visit('V-B')
        self.owner = ContainerOwner.objects.create(name='Plan Line', code='QZXU', is_shippingline=True)
        self.iso_type = ISOType.objects.create(iso_type='22G1', length=ISOType.L20, height=ISOType.HNC)
        self.serial = 0
        self.user = User.objects.create_user(username='crane-plan', password='test-password')
        self.client.force_login(self.user)

    def make_visit(self, name, **extra):
        return CarrierVisit.objects.create(
            name=name, location=self.location, status=CarrierVisit.ARRIVED,
            vessel_name=f'TV {name}', voyage_number='001I', **extra,
        )

    def make_queue(self, name, crane=None, visit=None, **extra):
        extra.setdefault('is_active', True)
        return WorkQueue.objects.create(
            name=name, location=self.location, crane=crane, carrier_visit=visit, **extra,
        )

    def make_container(self, visit=None):
        self.serial += 1
        body = f'QZXU{self.serial:06d}'
        unit = ContainerUnit.objects.create(
            container_number=body + str(iso6346_check_digit(body)), owner=self.owner, iso_type=self.iso_type,
        )
        return ContainerVisit.objects.create(
            container_number=unit, ib_carrier=visit or self.visit, location=self.location,
            category=ContainerVisit.IMPORT,
        )

    def make_job(self, queue, status=Order.PLANNED, priority=100, container_visit=None, **extra):
        return Order.objects.create(
            order_type=Order.MOVE_IN, status=status, priority=priority, work_queue=queue,
            container_number=container_visit or self.make_container(queue.carrier_visit), **extra,
        )

    def make_slot(self, container_visit, stow):
        return OperationalPosition.objects.create(
            layout_version=self.layout, code=f'SLOT.{stow}', name='slot',
            position_kind=OperationalPosition.VESSEL_SLOT,
            logical_address={'container_visit_id': container_visit.pk, 'stow': stow},
        )


class WorkQueueModelTests(CranePlanTestCase):
    def test_links_are_optional(self):
        first = self.make_queue('LEGACY-1')
        second = self.make_queue('LEGACY-2')
        self.assertIsNone(first.crane_id)
        self.assertIsNone(second.carrier_visit_id)
        # Only a crane, or only a visit: no uniqueness applies.
        self.make_queue('CRANE-ONLY-1', crane=self.qc1)
        self.make_queue('CRANE-ONLY-2', crane=self.qc1)
        self.make_queue('VISIT-ONLY-1', visit=self.visit)
        self.make_queue('VISIT-ONLY-2', visit=self.visit)

    def test_one_queue_per_crane_per_vessel_visit(self):
        self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_queue('A-QC01-AGAIN', crane=self.qc1, visit=self.visit)

    def test_the_constraint_also_fails_validation_in_the_admin_form_path(self):
        self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        duplicate = WorkQueue(name='A-QC01-2', location=self.location, crane=self.qc1, carrier_visit=self.visit)
        with self.assertRaises(ValidationError) as caught:
            duplicate.full_clean()
        self.assertIn('already has a work queue', ' '.join(caught.exception.messages))

    def test_same_crane_on_another_visit_and_another_crane_on_the_same_visit_are_fine(self):
        self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_queue('B-QC01', crane=self.qc1, visit=self.other_visit)
        self.make_queue('A-QC02', crane=self.qc2, visit=self.visit)
        self.assertEqual(self.visit.work_queues.count(), 2)
        self.assertEqual(self.qc1.work_queues.count(), 2)

    def test_clean_accepts_a_valid_link(self):
        self.make_queue('A-QC01', crane=self.qc1, visit=self.visit).full_clean()

    def test_clean_refuses_a_crane_that_is_not_a_quay_crane(self):
        queue = WorkQueue(name='BAD', location=self.location, crane=self.tt1, carrier_visit=self.visit)
        with self.assertRaises(ValidationError) as caught:
            queue.full_clean()
        self.assertIn('crane', caught.exception.message_dict)

    def test_clean_refuses_another_terminals_crane_and_visit(self):
        other = make_location('Other Crane Terminal')
        foreign_crane = Che.objects.create(name='QC99', equipment_type=self.sts, location=other)
        foreign_visit = CarrierVisit.objects.create(name='V-FOREIGN', location=other)
        queue = WorkQueue(name='BAD', location=self.location, crane=foreign_crane, carrier_visit=foreign_visit)
        with self.assertRaises(ValidationError) as caught:
            queue.full_clean()
        self.assertEqual(set(caught.exception.message_dict), {'crane', 'carrier_visit'})

    def test_clean_refuses_a_non_vessel_visit(self):
        truck = CarrierVisit.objects.create(name='TRUCK-1', location=self.location, visit_type=CarrierVisit.TRUCK)
        queue = WorkQueue(name='BAD', location=self.location, carrier_visit=truck)
        with self.assertRaises(ValidationError) as caught:
            queue.full_clean()
        self.assertIn('carrier_visit', caught.exception.message_dict)

    def test_crane_and_visit_cannot_be_deleted_while_a_queue_uses_them(self):
        self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        from django.db.models import RestrictedError
        with self.assertRaises(RestrictedError), transaction.atomic():
            self.qc1.delete()
        with self.assertRaises(RestrictedError), transaction.atomic():
            self.visit.delete()

    def test_work_queue_api_shows_the_links_read_only(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        url = reverse('minitos_core:work_queue-detail', args=[self.location.pk, queue.pk])
        body = self.client.get(url).json()
        self.assertEqual((body['crane'], body['carrier_visit']), (self.qc1.pk, self.visit.pk))
        self.client.patch(
            url, data=json.dumps({'crane': self.qc2.pk, 'carrier_visit': self.other_visit.pk}),
            content_type='application/json',
        )
        queue.refresh_from_db()
        self.assertEqual((queue.crane_id, queue.carrier_visit_id), (self.qc1.pk, self.visit.pk))

    def test_admin_changelist_and_add_form_open(self):
        admin_user = User.objects.create_superuser('wq-admin', 'wq@example.invalid', 'test-password')
        self.client.force_login(admin_user)
        self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        changelist = self.client.get(reverse('admin:minitos_core_workqueue_changelist'))
        self.assertContains(changelist, 'A-QC01')
        self.assertContains(changelist, 'QC01')
        form = self.client.get(reverse('admin:minitos_core_workqueue_add'))
        self.assertContains(form, 'name="crane"')
        self.assertContains(form, 'name="carrier_visit"')


class WorkQueueMigrationTests(TransactionTestCase):
    # S-2: read the names from the migration so a later renumber (git mv +
    # one-line dependency bump) does not have to edit this test as well.
    migrate_from = list(WorkQueueCraneVisitMigration.dependencies)
    migrate_to = [('minitos_core', WorkQueueCraneVisitMigration.__module__.rsplit('.', 1)[-1])]

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_migration_is_reversible_and_keeps_existing_queues(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        apps = executor.loader.project_state(self.migrate_to).apps
        queue = apps.get_model('minitos_core', 'WorkQueue').objects.create(name='MIGRATED', is_active=True)
        self.assertIsNone(queue.crane_id)
        self.assertIsNone(queue.carrier_visit_id)

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        apps = executor.loader.project_state(self.migrate_from).apps
        old_queue = apps.get_model('minitos_core', 'WorkQueue').objects.get(name='MIGRATED')
        self.assertFalse(hasattr(old_queue, 'crane_id'))
        with connection.cursor() as cursor:
            columns = [c.name for c in connection.introspection.get_table_description(cursor, 'minitos_core_workqueue')]
        self.assertNotIn('crane_id', columns)
        self.assertNotIn('carrier_visit_id', columns)

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        apps = executor.loader.project_state(self.migrate_to).apps
        self.assertEqual(apps.get_model('minitos_core', 'WorkQueue').objects.get(name='MIGRATED').crane_id, None)


class SeedLinkTests(TestCase):
    def assert_seeded_link(self):
        queue = WorkQueue.objects.get(name='QC01-WQ')
        self.assertEqual(queue.crane.name, 'QC01')
        self.assertEqual(queue.crane.equipment_type.equipment_type, EquipmentType.STS)
        self.assertEqual(queue.carrier_visit.name, 'V001')
        self.assertEqual(WorkQueue.objects.count(), 1)
        queue.full_clean()

    def test_import_v1_links_qc01_wq_to_qc01_and_v001(self):
        reset_scenario('import_v1')
        self.assert_seeded_link()

    def test_reset_twice_gives_the_same_single_link(self):
        reset_scenario('import_v1')
        first = WorkQueue.objects.values_list('pk', 'crane__name', 'carrier_visit__name').get()
        reset_scenario('import_v1', containers=3)
        self.assert_seeded_link()
        self.assertEqual(WorkQueue.objects.values_list('pk', 'crane__name', 'carrier_visit__name').get(), first)


class DischargePlanningQueueTests(CranePlanTestCase):
    """Discharge planning uses the visit's own queue (D-098), not the first by name."""

    def setUp(self):
        super().setUp()
        reset_scenario('import_v1', containers=2)
        self.visit = CarrierVisit.objects.get(name='V001')
        self.location = self.visit.location
        self.qc01 = Che.objects.get(name='QC01')
        self.own = WorkQueue.objects.get(name='QC01-WQ')

    def plan(self, visit=None):
        return plan_visit_discharge(visit or self.visit)

    def test_uses_the_visits_queue_even_when_another_queue_sorts_first(self):
        other_visit = CarrierVisit.objects.create(
            name='V002', location=self.location, visit_type=CarrierVisit.VESSEL, status=CarrierVisit.ARRIVED,
        )
        WorkQueue.objects.create(
            name='A-FIRST-BY-NAME', is_active=True, location=self.location, crane=self.qc01, carrier_visit=other_visit,
        )
        WorkQueue.objects.create(name='A-LEGACY', is_active=True, location=self.location)
        results = self.plan()
        self.assertEqual({result.order.work_queue_id for result in results}, {self.own.pk})

    def test_two_visits_each_plan_into_their_own_queue(self):
        second = CarrierVisit.objects.create(
            name='V002', location=self.location, visit_type=CarrierVisit.VESSEL, status=CarrierVisit.ARRIVED,
        )
        queue_two = WorkQueue.objects.create(
            name='AAA-V002-QC01', is_active=True, location=self.location, crane=self.qc01, carrier_visit=second,
        )
        template = ContainerVisit.objects.filter(ib_carrier=self.visit).first()
        owner = template.container_number.owner
        body = 'QZXU654321'
        extra_unit = ContainerUnit.objects.create(
            container_number=body + str(iso6346_check_digit(body)), owner=owner,
            iso_type=template.container_number.iso_type,
        )
        second_box = ContainerVisit.objects.create(
            container_number=extra_unit, ib_carrier=second, location=self.location,
            category=ContainerVisit.IMPORT,
        )
        first_results = self.plan(self.visit)
        second_results = self.plan(second)
        self.assertEqual({r.order.work_queue_id for r in first_results}, {self.own.pk})
        self.assertEqual({r.order.work_queue_id for r in second_results}, {queue_two.pk})
        self.assertEqual(second_results[0].container_visit.pk, second_box.pk)

    def test_several_queues_on_one_visit_use_the_first_active_by_crane_name(self):
        qc02 = Che.objects.create(name='QC02', equipment_type=self.qc01.equipment_type, location=self.location)
        WorkQueue.objects.create(
            name='AAA-QC02', is_active=True, location=self.location, crane=qc02, carrier_visit=self.visit,
        )
        self.assertEqual({r.order.work_queue_id for r in self.plan()}, {self.own.pk})

    def test_a_no_crane_queue_does_not_sort_ahead_of_a_crane_queue(self):
        # S-1: SQLite sorts NULL first, PostgreSQL last. nulls_last keeps the
        # crane's queue (QC01-WQ) ahead of an unlinked-crane queue even when
        # that queue's name would sort first.
        WorkQueue.objects.create(
            name='AA-NOCRANE', is_active=True, location=self.location, carrier_visit=self.visit,
        )
        self.assertEqual({r.order.work_queue_id for r in self.plan()}, {self.own.pk})

    def test_legacy_visit_without_its_own_queue_falls_back_to_an_unlinked_queue(self):
        WorkQueue.objects.filter(pk=self.own.pk).update(carrier_visit=None, crane=None)
        WorkQueue.objects.create(name='ZZ-LEGACY-LATER', is_active=True, location=self.location)
        results = self.plan()
        self.assertEqual({r.order.work_queue_id for r in results}, {self.own.pk})

    def test_fallback_never_takes_a_queue_linked_to_another_visit(self):
        other = CarrierVisit.objects.create(
            name='V002', location=self.location, visit_type=CarrierVisit.VESSEL, status=CarrierVisit.ARRIVED,
        )
        WorkQueue.objects.filter(pk=self.own.pk).update(carrier_visit=other)
        with self.assertRaises(DischargePlanningError) as caught:
            self.plan()
        self.assertEqual(caught.exception.planning_code, CODE_NO_WORK_QUEUE)

    def test_a_visit_whose_own_queue_is_inactive_does_not_borrow_another(self):
        WorkQueue.objects.create(name='A-LEGACY', is_active=True, location=self.location)
        WorkQueue.objects.filter(pk=self.own.pk).update(is_active=False)
        with self.assertRaises(DischargePlanningError) as caught:
            self.plan()
        self.assertEqual(caught.exception.planning_code, CODE_NO_WORK_QUEUE)

    def test_in_operation_plans_into_the_seeded_queue(self):
        self.visit.status = CarrierVisit.IN_OPERATION
        self.visit.save()
        queues = set(Order.objects.filter(container_number__ib_carrier=self.visit).values_list('work_queue__name', flat=True))
        self.assertEqual(queues, {'QC01-WQ'})


class CranePlanServiceTests(CranePlanTestCase):
    def test_empty_visit(self):
        plan = crane_plan.get_vessel_visit_crane_plan(self.visit)
        self.assertEqual(plan['cranes'], [])
        self.assertEqual(plan['job_counts'], ZERO)
        self.assertEqual(plan['visit'], {
            'id': self.visit.pk, 'name': 'V-A', 'vessel_name': 'TV V-A', 'voyage_number': '001I',
            'status': CarrierVisit.ARRIVED, 'status_display': 'Arrived',
        })

    def test_queue_without_jobs(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        plan = crane_plan.get_vessel_visit_crane_plan(self.visit)
        self.assertEqual(len(plan['cranes']), 1)
        entry = plan['cranes'][0]
        self.assertEqual(entry['crane'], {'id': self.qc1.pk, 'name': 'QC01'})
        self.assertEqual(entry['queues'], [{
            'id': queue.pk, 'name': 'A-QC01', 'description': None, 'is_active': True,
            'job_counts': ZERO, 'jobs': [],
        }])
        self.assertEqual(entry['job_counts'], ZERO)

    def test_job_counts_by_status_keep_every_status(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        for status, times in [
            (Order.DRAFT, 1), (Order.PLANNED, 2), (Order.RELEASED, 3), (Order.IN_PROGRESS, 1),
            (Order.COMPLETE, 4), (Order.FAILED, 1), (Order.CANCELLED, 2),
        ]:
            for _ in range(times):
                self.make_job(queue, status=status)
        counts = crane_plan.get_vessel_visit_crane_plan(self.visit)['cranes'][0]['queues'][0]['job_counts']
        self.assertEqual(counts, {
            'planned': 2, 'released': 3, 'in_progress': 1, 'done': 4,
            'draft': 1, 'failed': 1, 'cancelled': 2, 'total': 14,
        })
        self.assertEqual(
            counts['total'], sum(v for k, v in counts.items() if k != 'total'),
        )

    def test_jobs_are_in_sequence_by_priority_then_order_id(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        late = self.make_job(queue, priority=30)
        first = self.make_job(queue, priority=10)
        tie_a = self.make_job(queue, priority=20)
        tie_b = self.make_job(queue, priority=20, status=Order.CANCELLED)
        jobs = crane_plan.get_vessel_visit_crane_plan(self.visit)['cranes'][0]['queues'][0]['jobs']
        self.assertEqual([job['order_id'] for job in jobs], [first.pk, tie_a.pk, tie_b.pk, late.pk])
        self.assertEqual([job['sequence'] for job in jobs], [1, 2, 3, 4])
        self.assertEqual([job['priority'] for job in jobs], [10, 20, 20, 30])
        self.assertEqual(jobs[2]['status'], Order.CANCELLED)

    def test_job_fields(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        container = self.make_container()
        self.make_slot(container, '0330682')
        che = Che.objects.create(name='TT09', equipment_type=self.tt, location=self.location)
        ContainerVisit.objects.filter(pk=container.pk).update(current_che=che)
        yard = OperationalPosition.objects.create(
            layout_version=self.layout, code='BLOCK01.01.01.1', name='yard',
            position_kind=OperationalPosition.YARD_SLOT,
        )
        released = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
        order = self.make_job(
            queue, status=Order.RELEASED, priority=12, container_visit=container,
            to_position=yard, released_at=released,
        )
        job = crane_plan.get_vessel_visit_crane_plan(self.visit)['cranes'][0]['queues'][0]['jobs'][0]
        number = container.container_number_id
        self.assertEqual(job, {
            'sequence': 1, 'order_id': order.pk, 'priority': 12, 'order_type': 'IN',
            'status': 'released', 'status_display': 'Released',
            'container_visit_id': container.pk, 'container_number': number,
            'container_number_display': demo_display.format_container_number(number),
            'iso_type': '22G1', 'vessel_slot': '0330682',
            'vessel_slot_display': demo_display.format_vessel_slot('0330682'),
            'from_position': None, 'to_position': 'BLOCK01.01.01.1', 'current_che': 'TT09',
            'released_at': released.isoformat(), 'completed_at': None,
        })

    def test_job_without_a_container_or_slot(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        Order.objects.create(order_type=Order.HOUSEKEEPING, status=Order.PLANNED, work_queue=queue)
        job = crane_plan.get_vessel_visit_crane_plan(self.visit)['cranes'][0]['queues'][0]['jobs'][0]
        self.assertIsNone(job['container_number'])
        self.assertIsNone(job['container_visit_id'])
        self.assertIsNone(job['vessel_slot'])
        self.assertEqual(job['container_number_display'], demo_display.MISSING_VALUE)

    def test_several_cranes_sorted_by_name_with_totals_and_other_visit_excluded(self):
        q2 = self.make_queue('A-QC02', crane=self.qc2, visit=self.visit)
        q1 = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        q1b = self.make_queue('A-QC01-EXTRA', crane=self.qc1, visit=None)  # not on this visit
        self.make_queue('B-QC01', crane=self.qc1, visit=self.other_visit)
        self.make_job(q2, Order.RELEASED)
        self.make_job(q2, Order.PLANNED)
        self.make_job(q1, Order.COMPLETE)
        self.make_job(q1b, Order.PLANNED)
        self.make_job(WorkQueue.objects.get(name='B-QC01'), Order.PLANNED)
        plan = crane_plan.get_vessel_visit_crane_plan(self.visit)
        self.assertEqual([c['crane']['name'] for c in plan['cranes']], ['QC01', 'QC02'])
        self.assertEqual(plan['cranes'][0]['job_counts']['done'], 1)
        self.assertEqual(plan['cranes'][1]['job_counts'], {**ZERO, 'released': 1, 'planned': 1, 'total': 2})
        self.assertEqual(plan['job_counts'], {**ZERO, 'released': 1, 'planned': 1, 'done': 1, 'total': 3})

    def test_two_queues_of_one_crane_are_listed_under_it_and_summed(self):
        # D-098 allows one queue per crane per visit, but a queue with no crane
        # and a crane queue can coexist; two queues without a crane share a null entry.
        self.make_queue('X-1', visit=self.visit)
        self.make_queue('X-2', visit=self.visit)
        self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        plan = crane_plan.get_vessel_visit_crane_plan(self.visit)
        self.assertEqual([c['crane'] and c['crane']['name'] for c in plan['cranes']], ['QC01', None])
        self.assertEqual([q['name'] for q in plan['cranes'][1]['queues']], ['X-1', 'X-2'])

    def test_query_count_is_flat(self):
        def build(cranes, jobs_each, start=0):
            for number in range(start, start + cranes):
                crane = Che.objects.create(name=f'QX{number:02d}', equipment_type=self.sts, location=self.location)
                queue = self.make_queue(f'Q-{number}', crane=crane, visit=self.visit)
                for _ in range(jobs_each):
                    container = self.make_container()
                    self.make_slot(container, f'03{number}{self.serial:04d}'[:7])
                    self.make_job(queue, container_visit=container)

        build(1, 1)
        with CaptureQueriesContext(connection) as one:
            crane_plan.get_vessel_visit_crane_plan(self.visit)
        build(3, 6, start=1)
        with self.assertNumQueries(len(one.captured_queries)):
            plan = crane_plan.get_vessel_visit_crane_plan(self.visit)
        self.assertEqual(plan['job_counts']['total'], 1 + 18)
        # queues, jobs, then the two vessel-slot queries.
        self.assertEqual(len(one.captured_queries), 4)


class CranePlanEndpointTests(CranePlanTestCase):
    def test_json_matches_the_service(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_job(queue, Order.RELEASED)
        self.make_job(queue, Order.COMPLETE)
        response = self.client.get(plan_url(self.location, self.visit))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertEqual(response.json(), json.loads(json.dumps(crane_plan.get_vessel_visit_crane_plan(self.visit))))
        self.assertEqual(response.json()['job_counts']['total'], 2)

    def test_url(self):
        self.assertEqual(
            plan_url(self.location, self.visit),
            f'/terminals/{self.location.pk}/vessel-visits/{self.visit.pk}/crane-plan.json',
        )

    def test_empty_visit_is_200_with_no_cranes(self):
        body = self.client.get(plan_url(self.location, self.other_visit)).json()
        self.assertEqual((body['cranes'], body['job_counts']), ([], ZERO))

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(plan_url(self.location, self.visit))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('admin:login'), response['Location'])

    def test_403_without_view_capability(self):
        capabilities = {'can_view_terminal': False, 'can_edit_terminal': False, 'can_manage_berth_plan': False}
        with mock.patch('minitos_core.views.terminal_capabilities', return_value=capabilities):
            self.assertEqual(self.client.get(plan_url(self.location, self.visit)).status_code, 403)

    def test_view_capability_is_enough(self):
        capabilities = {'can_view_terminal': True, 'can_edit_terminal': False, 'can_manage_berth_plan': False}
        with mock.patch('minitos_core.views.terminal_capabilities', return_value=capabilities):
            self.assertEqual(self.client.get(plan_url(self.location, self.visit)).status_code, 200)

    def test_404s(self):
        other = make_location('Other Plan Terminal')
        foreign = CarrierVisit.objects.create(name='V-FOREIGN', location=other)
        truck = CarrierVisit.objects.create(name='TRUCK', location=self.location, visit_type=CarrierVisit.TRUCK)
        self.assertEqual(self.client.get(plan_url(self.location, foreign)).status_code, 404)
        self.assertEqual(self.client.get(plan_url(self.location, truck)).status_code, 404)
        self.assertEqual(
            self.client.get(reverse('vessel_visit_crane_plan_json', args=[self.location.pk, 999999])).status_code, 404,
        )
        self.assertEqual(
            self.client.get(reverse('vessel_visit_crane_plan_json', args=[999999, self.visit.pk])).status_code, 404,
        )
        vessel_location = Location.objects.create(
            name='Not A Terminal', location_type=Location.VL, latitude=41.35, longitude=2.17,
            map_origin_latitude=41.35, map_origin_longitude=2.17,
        )
        visit = CarrierVisit.objects.create(name='V-ON-VL', location=vessel_location)
        self.assertEqual(self.client.get(plan_url(vessel_location, visit)).status_code, 404)

    def test_only_get_and_head(self):
        url = plan_url(self.location, self.visit)
        self.assertEqual(self.client.head(url).status_code, 200)
        for method in ('post', 'put', 'patch', 'delete'):
            self.assertEqual(getattr(self.client, method)(url).status_code, 405, method)

    def test_query_count_does_not_grow_with_jobs(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_job(queue)
        url = plan_url(self.location, self.visit)
        self.client.get(url)  # warm caches (session, content types)
        with CaptureQueriesContext(connection) as one:
            self.client.get(url)
        for _ in range(8):
            self.make_job(queue)
        with self.assertNumQueries(len(one.captured_queries)):
            self.client.get(url)


class DischargeListQueueColumnTests(CranePlanTestCase):
    def list_url(self, visit=None):
        return reverse('vessel_visit_discharge_list', args=[self.location.pk, (visit or self.visit).pk])

    def test_rows_show_the_jobs_queue_and_crane(self):
        from minitos_core.views import _discharge_list_rows
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        loose = self.make_queue('LOOSE')
        with_crane = self.make_container()
        loose_box = self.make_container()
        planned_not_yet = self.make_container()
        self.make_job(queue, container_visit=with_crane)
        self.make_job(loose, container_visit=loose_box)
        rows = {row['container_visit'].pk: row for row in _discharge_list_rows(self.visit)}
        self.assertEqual((rows[with_crane.pk]['queue'], rows[with_crane.pk]['crane']), ('A-QC01', 'QC01'))
        self.assertEqual((rows[loose_box.pk]['queue'], rows[loose_box.pk]['crane']), ('LOOSE', demo_display.MISSING_VALUE))
        self.assertEqual(
            (rows[planned_not_yet.pk]['queue'], rows[planned_not_yet.pk]['crane']),
            (demo_display.MISSING_VALUE, demo_display.MISSING_VALUE),
        )

    def test_page_context_has_the_crane_plan_and_stays_flat(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_job(queue)
        self.client.get(self.list_url())
        with CaptureQueriesContext(connection) as one:
            response = self.client.get(self.list_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['crane_plan']['job_counts']['total'], 1)
        for _ in range(6):
            self.make_job(queue)
        with self.assertNumQueries(len(one.captured_queries)):
            self.client.get(self.list_url())
