"""TCL-006 acceptance tests: import_v1 seed, reset determinism and release step.

QA had no acceptance tests for TCL-006 when this was written (QA-first check
on 2026-10-27), so these tests are the acceptance contract for the ticket.
They run on SQLite (settings_test); MQTT is replaced by a fake client.
"""

import io
import json
import os
import random
import unittest
import uuid
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from minitos_core.models import (
    CarrierVisit, Che, ContainerUnit, ContainerVisit, Enterprise, EquipmentType, IntegrationOutbox,
    LayoutAsset, LayoutVersion, OperationalPosition, Order, OrderLeg, OrderRoutePlan, Position,
    Pile, Site, SiteConfigurationSnapshot, StorageGrid,
)
from minitos_core.scenarios import import_v1, reset_scenario, run_step
from minitos_core.services import yard_planning
from minitos_core.scenarios.base import (
    ALWAYS_MASKED_FIELDS, SCENARIO_NAMESPACE, VOLATILE, VOLATILE_FIELDS, _canonical_value,
    canonical_checksum, canonical_dump, container_number,
    iso6346_check_digit, scenario_uuid,
)
from minitos_core.scenarios.export import scenario_events
from minitos_core.services.yard_geometry import yard_grid_geometry
from minitos_core.scenarios.mqtt_reset import clear_retained

REPO_ROOT = Path(__file__).resolve().parents[3]
OES_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / 'terminal-oes' / 'execution' / 'fixtures' / 'scenario_import_v1_events.json'
)

RELEASED_SCHEMA = 'scms.order.released.v1'
PUBLISHED_SCHEMA = 'scms.site.configuration.published.v1'


class ImportV1ResetDeterminismTests(TestCase):
    def test_two_resets_produce_identical_canonical_state(self):
        reset_scenario('import_v1')
        first = canonical_dump()
        reset_scenario('import_v1')
        second = canonical_dump()

        self.assertEqual(sorted(first), sorted(second))
        for table in first:
            self.assertEqual(first[table], second[table], table)
        self.assertEqual(canonical_checksum(first), canonical_checksum(second))

    def test_reset_is_deterministic_with_five_containers_and_custom_seed(self):
        reset_scenario('import_v1', seed=7, containers=5)
        first = canonical_checksum(canonical_dump())
        reset_scenario('import_v1', seed=7, containers=5)
        self.assertEqual(first, canonical_checksum(canonical_dump()))

    def test_reset_after_release_returns_to_the_seeded_state(self):
        reset_scenario('import_v1')
        seeded = canonical_checksum(canonical_dump())
        run_step('import_v1', 'visit-in-operation')
        run_step('import_v1', 'release-discharge')
        self.assertNotEqual(seeded, canonical_checksum(canonical_dump()))

        reset_scenario('import_v1')
        self.assertEqual(seeded, canonical_checksum(canonical_dump()))

    def test_outbox_delivery_bookkeeping_does_not_change_the_checksum(self):
        from django.utils import timezone
        from minitos_core.models import IntegrationOutbox

        reset_scenario('import_v1')
        unpublished = canonical_checksum(canonical_dump())
        self.assertTrue(IntegrationOutbox.objects.exists())
        IntegrationOutbox.objects.update(attempts=1, published_at=timezone.now())
        self.assertEqual(unpublished, canonical_checksum(canonical_dump()))

    def test_canonical_dump_detects_real_changes(self):
        reset_scenario('import_v1')
        before = canonical_checksum(canonical_dump())
        Che.objects.filter(name='TT02').update(name='TT99')
        self.assertNotEqual(before, canonical_checksum(canonical_dump()))

    def test_ids_are_stable_across_resets(self):
        def ids(result):
            return (
                result['site'].pk, result['site'].enterprise_id, result['layout'].pk,
                [cv.pk for cv in result['container_visits']],
                {name: che.pk for name, che in result['ches'].items()},
                result['container_visits'][0].container_number_id,
            )

        first = reset_scenario('import_v1')
        first_ids = ids(first)
        run_step('import_v1', 'visit-in-operation')
        first_order = Order.objects.get().pk
        second = reset_scenario('import_v1')
        self.assertEqual(first_ids, ids(second))
        run_step('import_v1', 'visit-in-operation')
        # TCL-010b: the order planned at InOperation is order 1 in every run,
        # so a stale run-1 event for order 1 still needs the M2 epoch fence.
        self.assertEqual(Order.objects.get().pk, first_order)
        self.assertEqual(first_order, 1)
        self.assertEqual(first['layout'].pk, 1)

    def test_site_and_enterprise_use_uuid5_from_the_fixed_namespace(self):
        result = reset_scenario('import_v1')
        site = result['site']
        self.assertEqual(SCENARIO_NAMESPACE, uuid.UUID('7c0e5b1a-6d1e-4c55-9a2b-0000000000c6'))
        self.assertEqual(site.pk, uuid.uuid5(SCENARIO_NAMESPACE, 'site:terminal-velocity:test-terminal'))
        self.assertEqual(site.enterprise_id, scenario_uuid('enterprise', 'terminal-velocity'))
        self.assertEqual(site.pk.version, 5)

    def test_seed_changes_rng_choices_but_not_identities(self):
        default = reset_scenario('import_v1')
        default_visit = default['container_visits'][0]
        default_number = default_visit.container_number_id
        default_site = default['site'].pk
        other = reset_scenario('import_v1', seed=12345)
        other_visit = other['container_visits'][0]
        self.assertEqual(other['site'].pk, default_site)
        # The demo fixture number is fixed; the weight comes from the seed RNG.
        # TCL-010b: the yard slot is no longer a seed choice (planning draws it).
        self.assertEqual(other_visit.container_number_id, default_number)
        self.assertNotEqual(other_visit.weight, default_visit.weight)

    def test_reset_keeps_auth_users(self):
        get_user_model().objects.create_user('planner', password='not-a-real-password')
        reset_scenario('import_v1')
        reset_scenario('import_v1')
        self.assertTrue(get_user_model().objects.filter(username='planner').exists())

    def test_failed_reset_rolls_back_and_keeps_previous_state(self):
        reset_scenario('import_v1')
        before = canonical_checksum(canonical_dump())
        with self.assertRaises(ValueError):
            reset_scenario('import_v1', containers=import_v1.MAX_CONTAINERS + 1)
        self.assertEqual(before, canonical_checksum(canonical_dump()))


def wall_clock_shifted(days):
    """Every timezone.now() (auto_now/auto_now_add included) runs ``days`` later."""
    from datetime import timedelta
    from django.utils import timezone

    real_now = timezone.now
    return mock.patch('django.utils.timezone.now', side_effect=lambda: real_now() + timedelta(days=days))


def first_differences(first, second, limit=10):
    found = []
    for table in sorted(set(first) | set(second)):
        rows_a, rows_b = first.get(table, []), second.get(table, [])
        if len(rows_a) != len(rows_b):
            found.append(f'{table}: {len(rows_a)} != {len(rows_b)} rows')
            continue
        for row_a, row_b in zip(rows_a, rows_b):
            for key in sorted(set(row_a) | set(row_b)):
                if row_a.get(key) != row_b.get(key):
                    found.append(f'{table}.{key}: {row_a.get(key)!r} != {row_b.get(key)!r}')
    return found[:limit]


class ScenarioDumpBusinessTimesTests(TestCase):
    """QA M1 (PR #24 review): only the explicit volatile allow-list is masked."""

    def assertSameDump(self, first, second):
        self.assertEqual(first_differences(first, second), [])
        self.assertEqual(canonical_checksum(first), canonical_checksum(second))

    def test_three_day_shift_of_business_times_changes_the_checksum(self):
        # QA probe PB: eta, ata and Order.etc moved by +3 days used to go unnoticed.
        from datetime import timedelta
        from minitos_core.models import CarrierVisit, Order

        reset_scenario('import_v1')
        seeded = canonical_checksum(canonical_dump())
        shift = timedelta(days=3)
        for field in ('eta', 'ata'):
            reset_scenario('import_v1')
            visit = CarrierVisit.objects.get(name='V001')
            CarrierVisit.objects.filter(pk=visit.pk).update(**{field: getattr(visit, field) + shift})
            self.assertNotEqual(seeded, canonical_checksum(canonical_dump()), field)
        # TCL-010b: no seeded order, so no seeded Order.etc to shift.
        self.assertFalse(Order.objects.exists())
        reset_scenario('import_v1')
        visit = CarrierVisit.objects.get(name='V001')
        CarrierVisit.objects.filter(pk=visit.pk).update(etd=visit.etd + shift)
        self.assertNotEqual(seeded, canonical_checksum(canonical_dump()), 'etd')

    def test_business_times_are_dumped_literally(self):
        reset_scenario('import_v1')
        dump = canonical_dump()
        visit = next(row for row in dump['minitos_core_carriervisit'] if row['name'] == 'V001')
        self.assertEqual(visit['eta'], import_v1.SCENARIO_EPOCH.isoformat())
        self.assertEqual(visit['ata'], import_v1.SCENARIO_EPOCH.isoformat())
        self.assertNotIn(VOLATILE, (visit['eta'], visit['ata'], visit['etd']))
        self.assertTrue(all(row['etc'] not in (None, VOLATILE) for row in dump['minitos_core_order']))

    def test_volatile_allow_list_covers_every_wall_clock_field(self):
        """A reset three days later in wall-clock time gives the same dump.

        If this fails, a new field depends on the wall clock: add it to
        VOLATILE_FIELDS (or seed it from SCENARIO_EPOCH) and say why.
        """
        reset_scenario('import_v1')
        run_step('import_v1', 'visit-in-operation')
        run_step('import_v1', 'release-discharge')
        first = canonical_dump()
        with wall_clock_shifted(3):
            reset_scenario('import_v1')
            run_step('import_v1', 'visit-in-operation')
            run_step('import_v1', 'release-discharge')
        self.assertSameDump(first, canonical_dump())

    def test_allow_list_names_real_fields_only(self):
        from django.apps import apps

        models = {model._meta.model_name: model for model in apps.get_app_config('minitos_core').get_models()}
        for table, fields in list(VOLATILE_FIELDS.items()) + list(ALWAYS_MASKED_FIELDS.items()):
            self.assertIn(table, models)
            names = {field.attname for field in models[table]._meta.concrete_fields}
            self.assertLessEqual(fields, names, table)

    def test_released_at_set_or_unset_still_changes_the_checksum(self):
        from django.utils import timezone
        from minitos_core.models import Order

        reset_scenario('import_v1')
        run_step('import_v1', 'visit-in-operation')
        before = canonical_checksum(canonical_dump())
        Order.objects.update(released_at=timezone.now())
        self.assertNotEqual(before, canonical_checksum(canonical_dump()))


class ImportV1SeedContentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.result = reset_scenario('import_v1')

    def test_seeds_one_quay_block_road_and_the_che_fleet(self):
        layout = self.result['layout']
        self.assertEqual(LayoutVersion.objects.count(), 1)
        self.assertEqual(layout.status, LayoutVersion.PUBLISHED)
        self.assertTrue(layout.is_current)
        kinds = list(layout.assets.values_list('asset_kind', flat=True))
        self.assertEqual(kinds.count(LayoutAsset.QUAY), 1)
        self.assertEqual(kinds.count(LayoutAsset.YARD_BLOCK), 1)
        self.assertEqual(kinds.count(LayoutAsset.ROAD), 1)
        self.assertEqual(layout.assets.get(asset_kind=LayoutAsset.YARD_BLOCK).storage_grid.name, 'BLOCK01')

        fleet = {
            name: code for name, code in
            Che.objects.values_list('name', 'equipment_type__equipment_type')
        }
        self.assertEqual(fleet, {
            'QC01': EquipmentType.STS, 'TT01': EquipmentType.TT,
            'TT02': EquipmentType.TT, 'RTG01': EquipmentType.RTG,
        })

    def test_location_and_map_origin_are_the_d096_point(self):
        # D-096: Yael's point, Lazaro Cardenas, [longitude, latitude]. Public coordinates only.
        location = self.result['layout'].location
        self.assertEqual((location.longitude, location.latitude), (-102.1677284, 17.9680731))
        self.assertEqual((location.map_origin_longitude, location.map_origin_latitude), (-102.1677284, 17.9680731))
        self.assertEqual((import_v1.MAP_ORIGIN_LONGITUDE, import_v1.MAP_ORIGIN_LATITUDE), (-102.1677284, 17.9680731))
        self.assertEqual(location.timezone, 'UTC', 'D-089: the neutral zone stays')
        self.assertEqual(location.name, 'Test Terminal')
        # The origin is the local (0, 0): the terminal's south-west corner sits exactly on it.
        terminal = self.result['layout'].assets.get(asset_kind=LayoutAsset.TERMINAL)
        corners = terminal.geometry['coordinates'][0]
        self.assertEqual(min(point[0] for point in corners), -102.1677284)
        self.assertEqual(min(point[1] for point in corners), 17.9680731)
        # The published snapshot carries the same origin to OES.
        document = scenario_events('import_v1')['snapshot_document']['payload']['location']
        self.assertEqual((document['map_origin_longitude'], document['map_origin_latitude']), (-102.1677284, 17.9680731))

    def test_ches_start_powered_on_available_and_not_dispatched(self):
        # Spec K3 (QA Y2): QC01, TT01, TT02, RTG01 all available and not dispatched.
        states = {
            che.name: (che.powered_on, che.is_available, che.is_dispatched, che.working)
            for che in Che.objects.all()
        }
        self.assertEqual(states, {
            name: (True, True, False, False) for name in ('QC01', 'TT01', 'TT02', 'RTG01')
        })

    def test_seeds_one_vessel_visit_with_one_preadvised_import(self):
        visit = CarrierVisit.objects.get()
        self.assertEqual((visit.name, visit.visit_type), ('V001', CarrierVisit.VESSEL))
        self.assertEqual(visit.eta, import_v1.SCENARIO_EPOCH)
        # K7 (QA Y3): business times are on the simulator clock, ATA = sim time 0.
        self.assertEqual(visit.ata, import_v1.SCENARIO_EPOCH)
        container = ContainerVisit.objects.get()
        self.assertEqual(container.category, ContainerVisit.IMPORT)
        self.assertEqual(container.status, ContainerVisit.PREADVISED)
        self.assertEqual(container.ib_carrier, visit)
        number = container.container_number_id
        self.assertEqual(number, 'QZXU1234568')
        self.assertEqual(int(number[-1]), iso6346_check_digit(number[:10]))
        self.assertEqual(visit.status, CarrierVisit.ARRIVED)
        self.assertEqual(visit.planned_berth.code, 'BERTH-01')
        self.assertIsNotNone(visit.berth_start_bollard)
        self.assertIsNotNone(visit.berth_end_bollard)
        # The K6 / step 3 planned-order precondition is asserted after InOperation
        # (test_k6_planned_discharge_order_exists_after_inoperation; D-048, TCL-010).

    def test_seed_creates_no_discharge_orders(self):
        # TCL-010b / D-048: planning at InOperation is the only creation path.
        self.assertFalse(Order.objects.exists())
        self.assertFalse(OrderLeg.objects.exists())
        self.assertFalse(OrderRoutePlan.objects.exists())
        # Nothing in the yard is reserved by the seed, so the seed cannot put a
        # 20' box in an even (40'/45') yard bay; planning picks the slot.
        self.assertFalse(Position.objects.filter(is_reserved=True).exists())
        self.assertFalse(Position.objects.filter(container_visit__isnull=False).exists())

    def test_vessel_slot_is_an_odd_bay_for_the_20ft_box(self):
        # BL-26b (SME review of #26): BBBRRTT, 20' boxes stow in odd bays.
        container = ContainerVisit.objects.get()
        self.assertEqual(container.container_number.iso_type.length, '20')
        slot = OperationalPosition.objects.get(position_kind=OperationalPosition.VESSEL_SLOT)
        self.assertEqual(slot.logical_address['stow'], '0330682')
        self.assertEqual(slot.logical_address['bay'] % 2, 1)
        self.assertEqual(slot.logical_address['container_visit_id'], container.pk)

    def test_k6_planned_discharge_order_exists_after_inoperation(self):
        # #25's K6 precondition, aligned with D-048 / TCL-010 / TCL-010b: the
        # 3-leg planned discharge order is created at InOperation, not at seed.
        result = run_step('import_v1', 'visit-in-operation')
        self.assertEqual(result.visit.status, CarrierVisit.IN_OPERATION)
        order = Order.objects.get()
        self.assertEqual((order.order_type, order.status), (Order.MOVE_IN, Order.PLANNED))
        self.assertEqual(order.from_position.logical_address['stow'], '0330682')
        self.assertEqual(order.to_position.stack_position.pile.storage_grid.name, 'BLOCK01')
        self.assertEqual([item.created for item in result.planned], [True])
        self.assertIn('(1 created, 0 adopted)', result.summary())

    def test_block_has_room_for_five_imports(self):
        free = Position.objects.filter(
            pile__storage_grid__name='BLOCK01', tier=1, is_reserved=False, container_visit__isnull=True,
        ).count()
        self.assertGreaterEqual(free, 5)

    def test_order_legs_follow_the_handoff_chain(self):
        run_step('import_v1', 'visit-in-operation')
        legs = list(OrderLeg.objects.order_by('sequence').select_related('equipment_type'))
        self.assertEqual(
            [(leg.leg_kind, leg.equipment_type.equipment_type) for leg in legs],
            [(OrderLeg.HANDLE, 'STS'), (OrderLeg.MOVE, 'TT'), (OrderLeg.HANDLE, 'RTG')],
        )
        self.assertEqual(legs[0].end_position, legs[1].start_position)
        self.assertEqual(legs[1].end_position, legs[2].start_position)
        self.assertTrue(legs[1].route_edges.exists())

    def test_site_is_published_through_the_outbox(self):
        site = Site.objects.get()
        self.assertEqual(site.lifecycle_status, Site.PUBLISHED)
        self.assertEqual(site.configuration_revision, 1)
        self.assertEqual(SiteConfigurationSnapshot.objects.count(), 1)
        schemas = list(IntegrationOutbox.objects.order_by('created_at').values_list('schema', 'topic'))
        visit = CarrierVisit.objects.get()
        container_visit = ContainerVisit.objects.get()
        # TCL-003b: the seeded visits publish their first status (from_status null).
        self.assertEqual(schemas, [
            ('scms.site.created.v1', 'scms/v2/terminal-velocity/test-terminal/tos/site/created'),
            (
                'scms.visit.status_changed.v1',
                f'scms/v2/terminal-velocity/test-terminal/tos/carrier-visits/{visit.pk}/status-changed',
            ),
            (
                'scms.visit.status_changed.v1',
                f'scms/v2/terminal-velocity/test-terminal/tos/container-visits/{container_visit.pk}/status-changed',
            ),
            (PUBLISHED_SCHEMA, 'scms/v2/terminal-velocity/test-terminal/tos/configuration/published'),
            ('scms.site.execution-context.v1', 'scms/v2/terminal-velocity/test-terminal/tos/execution-context'),
        ])
        self.assertEqual(
            list(IntegrationOutbox.objects.filter(retain=True).values_list('schema', flat=True)),
            ['scms.site.execution-context.v1'],
        )


class ImportV1PlanningAtInOperationTests(TestCase):
    """TCL-010b: reset -> visit-in-operation creates the orders (1 created, 0 adopted)."""

    def test_visit_in_operation_creates_one_order_and_three_legs_per_container(self):
        reset_scenario('import_v1', containers=3)
        result = run_step('import_v1', 'visit-in-operation')
        self.assertEqual([item.created for item in result.planned], [True, True, True])
        self.assertIn('(3 created, 0 adopted)', result.summary())
        for container_visit in ContainerVisit.objects.order_by('pk'):
            order = Order.objects.get(container_number=container_visit)
            self.assertEqual((order.order_type, order.status), (Order.MOVE_IN, Order.PLANNED))
            # The seeded BBBRRTT vessel slot is the origin, not a CV<id> placeholder.
            self.assertEqual(
                order.from_position.logical_address['container_visit_id'], container_visit.pk,
            )
            self.assertRegex(order.from_position.logical_address['stow'], r'^03306\d\d$')
            legs = list(order.order_legs.order_by('sequence'))
            self.assertEqual(len(legs), 3)
            self.assertEqual(legs[2].end_position, order.to_position)
            slot = order.to_position.stack_position
            self.assertEqual(slot.pile.storage_grid.name, 'BLOCK01')
            self.assertTrue(slot.is_reserved)

    def test_rerun_adopts_and_creates_nothing(self):
        reset_scenario('import_v1')
        run_step('import_v1', 'visit-in-operation')
        result = run_step('import_v1', 'visit-in-operation')
        self.assertIn('(0 created, 1 adopted)', result.summary())
        self.assertEqual(Order.objects.count(), 1)

    def test_release_before_visit_in_operation_says_which_step_to_run(self):
        reset_scenario('import_v1')
        with self.assertRaisesMessage(CommandError, 'run the visit-in-operation step first'):
            call_command('scenario_step', 'import_v1', 'release-discharge', stdout=io.StringIO())
        self.assertFalse(IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).exists())

    def test_reset_command_reports_containers_not_orders(self):
        out = io.StringIO()
        call_command('scenario_reset', 'import_v1', '--noinput', stdout=out)
        self.assertIn('visit V001 (Arrived) with 1 pre-advised import container(s): QZXU1234568', out.getvalue())
        self.assertIn('visit-in-operation', out.getvalue())


TEN_BOX_STOW = [
    '0330682', '0330684', '0330686', '0330688', '0330690',
    '0330482', '0330484', '0330486', '0330488', '0330490',
]
# POL-14 M2 (SME review d): the planning sequence for ten boxes, top tier first,
# then the row nearest the quay (row 06 before row 04 with the vessel port side to).
TEN_BOX_DISCHARGE_ORDER = [
    '0330690', '0330490', '0330688', '0330488', '0330686',
    '0330486', '0330684', '0330484', '0330682', '0330482',
]


class ImportV1TenBoxSeedTests(TestCase):
    """POL-14 (a): ``CONTAINERS=1..10`` stows in bay 033, two rows, five deck tiers."""

    @staticmethod
    def stows():
        return [
            slot.logical_address['stow']
            for slot in OperationalPosition.objects.filter(
                position_kind=OperationalPosition.VESSEL_SLOT,
            ).order_by('logical_address__container_visit_id')
        ]

    def test_the_limit_is_ten_and_the_stow_table_is_data(self):
        self.assertEqual(import_v1.MAX_CONTAINERS, 10)
        self.assertEqual(len(import_v1.VESSEL_STOW_SLOTS), 10)
        self.assertEqual(
            import_v1.VESSEL_STOW_STACKS,
            ((6, (82, 84, 86, 88, 90)), (4, (82, 84, 86, 88, 90))),
        )

    def test_zero_and_eleven_boxes_are_refused_and_nothing_is_seeded(self):
        for containers in (0, 11):
            with self.subTest(containers=containers):
                with self.assertRaisesMessage(ValueError, 'supports 1..10 containers'):
                    reset_scenario('import_v1', containers=containers)
                self.assertFalse(CarrierVisit.objects.exists())
        with self.assertRaises(CommandError):
            call_command('scenario_reset', 'import_v1', '--noinput', '--containers', '11', stdout=io.StringIO())

    def test_one_and_five_boxes_keep_the_slots_they_always_had(self):
        reset_scenario('import_v1', containers=1)
        self.assertEqual(self.stows(), ['0330682'])
        self.assertEqual(ContainerVisit.objects.get().container_number_id, 'QZXU1234568')
        reset_scenario('import_v1', containers=5)
        self.assertEqual(self.stows(), TEN_BOX_STOW[:5])
        self.assertEqual(ContainerVisit.objects.order_by('pk').first().container_number_id, 'QZXU1234568')

    def test_ten_boxes_fill_bay_033_row_06_then_row_04_bottom_up(self):
        result = reset_scenario('import_v1', containers=10)
        self.assertEqual(len(result['container_visits']), 10)
        self.assertEqual(self.stows(), TEN_BOX_STOW)
        slots = list(OperationalPosition.objects.filter(position_kind=OperationalPosition.VESSEL_SLOT))
        self.assertEqual(len({slot.code for slot in slots}), 10)
        for slot in slots:
            address = slot.logical_address
            self.assertEqual(address['bay'], 33)
            self.assertEqual(address['bay'] % 2, 1)  # 20' boxes stow in odd bays
            self.assertIn(address['row'], (4, 6))
            self.assertIn(address['tier'], (82, 84, 86, 88, 90))
            self.assertLessEqual(address['tier'], 90)
            self.assertEqual(address['stow'], f"{address['bay']:03d}{address['row']:02d}{address['tier']:02d}")
        first = ContainerVisit.objects.order_by('pk').first()
        self.assertEqual(first.container_number_id, 'QZXU1234568')
        self.assertEqual(
            OperationalPosition.objects.get(
                logical_address__container_visit_id=first.pk,
            ).logical_address['stow'],
            '0330682',
        )
        visit = CarrierVisit.objects.get()
        self.assertEqual((visit.moves_in, visit.moves_import, visit.total_moves), (10, 10, 10))
        self.assertEqual(ContainerUnit.objects.count(), 10)

    def test_ten_boxes_have_distinct_valid_numbers_and_keep_the_fixture_first(self):
        result = reset_scenario('import_v1', containers=10)
        numbers = [cv.container_number_id for cv in result['container_visits']]
        self.assertEqual(len(set(numbers)), 10)
        self.assertEqual(numbers[0], 'QZXU1234568')
        for number in numbers:
            self.assertEqual(int(number[-1]), iso6346_check_digit(number[:-1]), number)

    def test_the_heaviest_box_is_at_the_bottom_of_each_stack(self):
        for containers in (2, 5, 10):
            with self.subTest(containers=containers):
                reset_scenario('import_v1', containers=containers)
                weights = {
                    slot.logical_address['stow']: ContainerVisit.objects.get(
                        pk=slot.logical_address['container_visit_id'],
                    ).weight
                    for slot in OperationalPosition.objects.filter(
                        position_kind=OperationalPosition.VESSEL_SLOT,
                    )
                }
                for row in ('06', '04'):
                    stack = [weights[stow] for stow in sorted(weights) if stow[3:5] == row]
                    self.assertEqual(stack, sorted(stack, reverse=True), (containers, row))

    def test_sorting_the_stacks_only_moves_the_drawn_weights_between_boxes(self):
        # The RNG draws are unchanged: the same ten values, in the same draw order.
        rng = random.Random(import_v1.DEFAULT_SEED)
        rng.sample(range(100000, 999999), 9)
        drawn = [import_v1.default_weight_kg('20', full=True, rng=rng) for _ in range(10)]
        reset_scenario('import_v1', containers=10)
        seeded = list(ContainerVisit.objects.order_by('pk').values_list('weight', flat=True))
        self.assertEqual(sorted(seeded), sorted(drawn))
        self.assertEqual(import_v1._heaviest_at_the_bottom([5000]), [5000])
        self.assertEqual(
            import_v1._heaviest_at_the_bottom([1, 9, 5, 3, 7, 2, 8, 4, 6, 10]),
            [9, 7, 5, 3, 1, 10, 8, 6, 4, 2],
        )

    def test_reset_with_ten_boxes_is_deterministic(self):
        reset_scenario('import_v1', containers=10)
        first = canonical_checksum(canonical_dump())
        reset_scenario('import_v1', containers=10)
        self.assertEqual(first, canonical_checksum(canonical_dump()))
        reset_scenario('import_v1', containers=1)
        reset_scenario('import_v1', containers=10)
        self.assertEqual(first, canonical_checksum(canonical_dump()))

    def test_block01_is_ten_20ft_cells_labelled_1_to_19(self):
        # D-115: ten physical 20' cells (4 rows, three tiers high), labelled by
        # ODD_NUMBERS 1, 3 ... 19: 120 slots, 40 on the ground, all for 20' boxes.
        # The 40' capacity is 60 slots / 20 on the ground: the even addresses
        # 2, 6, 10, 14, 18 do not overlap (each takes two cells); 4, 8, 12, 16 are
        # their overlapping alternatives. Paired 40' occupancy is POL-16: the 40'
        # numbers are layout-only here, nothing reserves them yet.
        reset_scenario('import_v1', containers=10)
        grid = StorageGrid.objects.get(name='BLOCK01')
        self.assertEqual(grid.bay_naming, StorageGrid.ODD_NUMBERS)
        self.assertEqual(grid.max_bays, 10)
        cells = Position.objects.filter(pile__storage_grid=grid)
        self.assertEqual(cells.count(), 120)
        self.assertEqual(cells.filter(tier=1).count(), 40)
        self.assertEqual(
            [pile.get_bay_name() for pile in grid.piles.filter(row=1).order_by('bay')],
            ['1', '3', '5', '7', '9', '11', '13', '15', '17', '19'],
        )
        self.assertFalse(Pile.objects.filter(storage_grid=grid, allows_40=True).exists())
        self.assertEqual(Pile.objects.filter(storage_grid=grid, allows_20=True).count(), 40)
        self.assertFalse(Position.objects.filter(is_reserved=True).exists())
        # 40' capacity from the published even bays: take them left to right and
        # keep each one whose two cells are still free (no cell used twice in a row).
        even_bays = yard_grid_geometry(grid)['even_bays']
        bookable = {row: [] for row in (1, 2, 3, 4)}
        for row in bookable:
            used = set()
            for entry in sorted((e for e in even_bays if e['row'] == row), key=lambda e: int(e['bay_name'])):
                if not used.intersection(entry['spans']):
                    used.update(entry['spans'])
                    bookable[row].append(entry['bay_name'])
            self.assertEqual(bookable[row], ['2', '6', '10', '14', '18'])
        ground_40 = sum(len(labels) for labels in bookable.values())
        self.assertEqual((ground_40, ground_40 * grid.max_tier), (20, 60))

    def test_ten_planned_orders_take_ten_distinct_ground_slots_in_odd_labelled_cells(self):
        reset_scenario('import_v1', containers=10)
        result = run_step('import_v1', 'visit-in-operation')
        self.assertEqual(len(result.planned), 10)
        self.assertIn('(10 created, 0 adopted)', result.summary())
        orders = list(Order.objects.order_by('pk'))
        self.assertEqual(len(orders), 10)
        slots = []
        for order in orders:
            self.assertEqual((order.order_type, order.status), (Order.MOVE_IN, Order.PLANNED))
            slot = order.to_position.stack_position
            self.assertEqual(slot.pile.storage_grid.name, 'BLOCK01')
            self.assertTrue(slot.is_reserved)
            slots.append(slot)
        self.assertEqual(len({slot.pk for slot in slots}), 10)
        # M1: ground first. Ten boxes fit on tier 1, so none is stacked; every
        # cell is a 20' cell labelled with an odd number.
        self.assertEqual({slot.tier for slot in slots}, {1})
        for slot in slots:
            self.assertEqual(int(slot.pile.get_bay_name()) % 2, 1, (slot.pile.bay, slot.pile.row))
            self.assertTrue(slot.pile.allows_20)
        self.assertEqual(Position.objects.filter(is_reserved=True).count(), 10)

    def test_seed_turns_on_the_compact_fill_with_the_d121_order(self):
        # D-115 PR2: the demo seed's value of the compact-fill data on the block
        # asset. The order is set by D-121 (bay 5, then 7, then 9): this is the
        # only test that pins the seeded order; the planner tests use their own.
        reset_scenario('import_v1', containers=10)
        metadata = LayoutAsset.objects.get(code='BLOCK01').metadata
        self.assertEqual(metadata, import_v1.SLOT_FILL_METADATA)
        self.assertEqual(metadata['slot_fill'], 'compact')
        run_step('import_v1', 'visit-in-operation')
        codes = [
            order.to_position.code
            for order in Order.objects.filter(order_type=Order.MOVE_IN).order_by('priority', 'pk')
        ]
        self.assertEqual(codes, [
            'BLOCK01.5.1.01', 'BLOCK01.5.2.01', 'BLOCK01.5.3.01', 'BLOCK01.5.4.01',
            'BLOCK01.7.1.01', 'BLOCK01.7.2.01', 'BLOCK01.7.3.01', 'BLOCK01.7.4.01',
            'BLOCK01.9.1.01', 'BLOCK01.9.2.01',
        ])

    def test_one_box_seed_plans_the_first_d121_slot(self):
        # D-121 also applies to the 1-box world (the OES event fixture): the single
        # box goes to bay 5 row 1, not bay 7 row 1.
        reset_scenario('import_v1', containers=1)
        run_step('import_v1', 'visit-in-operation')
        codes = [
            order.to_position.code
            for order in Order.objects.filter(order_type=Order.MOVE_IN).order_by('priority', 'pk')
        ]
        self.assertEqual(codes, ['BLOCK01.5.1.01'])

    def test_five_boxes_put_the_fifth_box_in_bay_7_row_1(self):
        # TL review of #150, n-1: an independent literal for the D-121 order. Bay 5
        # fills rows 1-4, so the 5th box is the first box of bay 7 (before D-121 it
        # was bay 5 row 1). The expected codes are written here, not read from
        # import_v1.SLOT_FILL_METADATA.
        reset_scenario('import_v1', containers=5)
        run_step('import_v1', 'visit-in-operation')
        codes = [
            order.to_position.code
            for order in Order.objects.filter(order_type=Order.MOVE_IN).order_by('priority', 'pk')
        ]
        self.assertEqual(codes, [
            'BLOCK01.5.1.01', 'BLOCK01.5.2.01', 'BLOCK01.5.3.01', 'BLOCK01.5.4.01',
            'BLOCK01.7.1.01',
        ])

    def test_seeded_order_names_bay_9_rows_3_and_4_for_slots_11_and_12(self):
        # TL review of #150, n-1: the seed only allows 1-10 boxes, so slots 11-12 are
        # checked on the seeded BLOCK01 grid with choose_slots and the block's own
        # metadata. Bay 9 lists all four rows (D-121), so slots 11-12 go to 9.3 and
        # 9.4, not to the lowest-label fallback bay 1. Literals, not the seed constant.
        reset_scenario('import_v1', containers=10)
        metadata = LayoutAsset.objects.get(code='BLOCK01').metadata
        self.assertEqual(metadata['slot_fill'], 'compact')
        self.assertEqual(metadata['slot_fill_order'], [
            {'bay_label': '5', 'rows': [1, 2, 3, 4]},
            {'bay_label': '7', 'rows': [1, 2, 3, 4]},
            {'bay_label': '9', 'rows': [1, 2, 3, 4]},
        ])
        slots = list(
            Position.objects.filter(pile__storage_grid__name='BLOCK01')
            .select_related('pile', 'pile__storage_grid', 'operational_position')
        )
        chosen = yard_planning.choose_slots(
            slots, 12, random.Random(1), fill_key=yard_planning.slot_fill_key(metadata),
        )
        codes = [(slot.operational_position.code, slot.tier) for slot in chosen]
        self.assertEqual(codes, [
            ('BLOCK01.5.1.01', 1), ('BLOCK01.5.2.01', 1), ('BLOCK01.5.3.01', 1), ('BLOCK01.5.4.01', 1),
            ('BLOCK01.7.1.01', 1), ('BLOCK01.7.2.01', 1), ('BLOCK01.7.3.01', 1), ('BLOCK01.7.4.01', 1),
            ('BLOCK01.9.1.01', 1), ('BLOCK01.9.2.01', 1), ('BLOCK01.9.3.01', 1), ('BLOCK01.9.4.01', 1),
        ])

    def test_ten_boxes_are_planned_in_the_discharge_order(self):
        # M2: top tier first, then the row nearer the quay, and a box is never
        # planned before the box above it. The planning sequence is the planned
        # list and the order priority (release and dispatch follow it).
        reset_scenario('import_v1', containers=10)
        result = run_step('import_v1', 'visit-in-operation')
        self.assertEqual(
            [item.order.from_position.logical_address['stow'] for item in result.planned],
            TEN_BOX_DISCHARGE_ORDER,
        )
        by_priority = list(Order.objects.order_by('priority', 'pk'))
        self.assertEqual(
            [order.from_position.logical_address['stow'] for order in by_priority],
            TEN_BOX_DISCHARGE_ORDER,
        )
        self.assertEqual(len({order.priority for order in by_priority}), 10)
        position = {stow: index for index, stow in enumerate(TEN_BOX_DISCHARGE_ORDER)}
        for stow in TEN_BOX_DISCHARGE_ORDER:
            above = stow[:5] + f'{int(stow[5:]) + 2:02d}'
            if above in position:
                self.assertLess(position[above], position[stow], (above, stow))
        # The fixture box is the ninth of ten, not the first.
        fixture = by_priority[8].container_number
        self.assertEqual(fixture.container_number_id, 'QZXU1234568')

    def test_a_rerun_with_the_same_seed_plans_the_same_vessel_and_yard_slots(self):
        def plan():
            reset_scenario('import_v1', containers=10)
            run_step('import_v1', 'visit-in-operation')
            return [
                (
                    order.from_position.logical_address['stow'],
                    (slot.pile.bay, slot.pile.row, slot.tier),
                )
                for order in Order.objects.order_by('priority', 'pk')
                for slot in [order.to_position.stack_position]
            ]

        self.assertEqual(plan(), plan())

    def test_release_follows_the_discharge_order(self):
        # POL-14 n-1: release all ten, in the M2 order; the 11th is refused.
        reset_scenario('import_v1', containers=10)
        run_step('import_v1', 'visit-in-operation')
        released = [run_step('import_v1', 'release-discharge') for _ in range(10)]
        self.assertEqual(
            [order.from_position.logical_address['stow'] for order in released],
            TEN_BOX_DISCHARGE_ORDER,
        )
        self.assertEqual({order.status for order in released}, {Order.RELEASED})
        with self.assertRaisesMessage(
            ValidationError, 'No PLANNED import_v1 discharge order left; run scenario-reset.',
        ):
            run_step('import_v1', 'release-discharge')


class ImportV1BerthPlanSeedTests(TestCase):
    """POL-5: V001 is seeded with berth bollards so the berth plan can draw it."""

    def _visit_bollard_snapshot(self):
        visit = CarrierVisit.objects.select_related(
            'planned_berth', 'berth_start_bollard', 'berth_end_bollard',
        ).get(name='V001')
        return (
            visit.pk,
            visit.planned_berth_id,
            visit.planned_berth.code,
            visit.berth_start_bollard_id,
            visit.berth_end_bollard_id,
            visit.berth_start_bollard.sequence,
            visit.berth_end_bollard.sequence,
            visit.berth_start_bollard.chainage_m,
            visit.berth_end_bollard.chainage_m,
        )

    def test_v001_has_bollards_on_its_planned_berth(self):
        reset_scenario('import_v1')
        visit = CarrierVisit.objects.select_related(
            'planned_berth', 'berth_start_bollard', 'berth_end_bollard',
        ).get(name='V001')
        self.assertIsNotNone(visit.planned_berth)
        self.assertEqual(visit.planned_berth.code, 'BERTH-01')
        start, end = visit.berth_start_bollard, visit.berth_end_bollard
        self.assertIsNotNone(start)
        self.assertIsNotNone(end)
        bollard_ids = set(visit.planned_berth.bollards.values_list('pk', flat=True))
        self.assertIn(start.pk, bollard_ids)
        self.assertIn(end.pk, bollard_ids)
        self.assertLess(start.chainage_m, end.chainage_m)
        self.assertEqual(start.sequence, import_v1.VESSEL_BERTH_START_BOLLARD_SEQUENCE)
        self.assertEqual(end.sequence, import_v1.VESSEL_BERTH_END_BOLLARD_SEQUENCE)

    def test_berth_plan_payload_includes_renderable_v001(self):
        result = reset_scenario('import_v1')
        visit = result['visit']
        user = get_user_model().objects.create_user(username='pol5', password='test-password')
        self.client.force_login(user)
        response = self.client.get(reverse('berth_plan', args=[visit.location_id]))
        self.assertEqual(response.status_code, 200)

        payload = next(row for row in response.context['visits_data'] if row['name'] == 'V001')
        self.assertTrue(payload['eta'])
        self.assertTrue(payload['etd'])
        self.assertEqual(payload['planned_berth'], visit.planned_berth_id)
        self.assertEqual(payload['berth_start_bollard'], visit.berth_start_bollard_id)
        self.assertEqual(payload['berth_end_bollard'], visit.berth_end_bollard_id)

        berth = next(
            row for row in response.context['berths_data']
            if row['id'] == payload['planned_berth']
        )
        bollards = {row['id']: row for row in berth['bollards']}
        self.assertIn(payload['berth_start_bollard'], bollards)
        self.assertIn(payload['berth_end_bollard'], bollards)
        start = bollards[payload['berth_start_bollard']]
        end = bollards[payload['berth_end_bollard']]
        # Same test berthPosition() uses: both markers resolve and span a width.
        self.assertLess(start['distance_along_berth_m'], end['distance_along_berth_m'])
        self.assertGreater(abs(end['distance_along_berth_m'] - start['distance_along_berth_m']), 0)

        html = response.content.decode()
        embedded = json.loads(
            re.search(r'<script[^>]*id="visits-data"[^>]*>(.*?)</script>', html, re.S).group(1)
        )
        embedded_visit = next(row for row in embedded if row['name'] == 'V001')
        self.assertEqual(embedded_visit['berth_start_bollard'], visit.berth_start_bollard_id)
        self.assertEqual(embedded_visit['berth_end_bollard'], visit.berth_end_bollard_id)

    def test_reset_is_idempotent_for_v001_bollards(self):
        reset_scenario('import_v1')
        first = self._visit_bollard_snapshot()
        reset_scenario('import_v1')
        self.assertEqual(first, self._visit_bollard_snapshot())


class ImportV1ReleaseStepTests(TestCase):
    def setUp(self):
        # D-048 / TCL-010: release is the step after the visit is InOperation.
        reset_scenario('import_v1')
        run_step('import_v1', 'visit-in-operation')

    def test_release_discharge_emits_order_released_with_handoff_legs(self):
        out = io.StringIO()
        call_command('scenario_step', 'import_v1', 'release-discharge', stdout=out)

        order = Order.objects.get()
        self.assertEqual(order.status, Order.RELEASED)
        event = IntegrationOutbox.objects.get(schema=RELEASED_SCHEMA)
        self.assertEqual(
            event.topic, f'scms/v2/terminal-velocity/test-terminal/tos/orders/{order.pk}/released',
        )
        legs = event.payload['data']['legs']
        types = dict(EquipmentType.objects.values_list('pk', 'equipment_type'))
        self.assertEqual([types[leg['equipment_type']] for leg in legs], ['STS', 'TT', 'RTG'])
        self.assertEqual(
            [leg['destination_inventory_position_id'] is None for leg in legs], [True, True, False],
        )
        # QC and RTG legs have no route edges (S2 will give them crane modes).
        self.assertEqual([leg['movement_mode'] for leg in legs], ['', 'road', ''])
        self.assertEqual(legs[1]['destination_position_code'], 'BLOCK01-TL.01')
        self.assertIn('order 1 is released', out.getvalue())

    def test_release_without_planned_orders_fails_clearly(self):
        run_step('import_v1', 'release-discharge')
        with self.assertRaises(CommandError):
            call_command('scenario_step', 'import_v1', 'release-discharge', stdout=io.StringIO())
        self.assertEqual(IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).count(), 1)

    def test_release_of_an_explicit_order_is_idempotent(self):
        run_step('import_v1', 'release-discharge', order_id=1)
        run_step('import_v1', 'release-discharge', order_id=1)
        self.assertEqual(IntegrationOutbox.objects.filter(schema=RELEASED_SCHEMA).count(), 1)
        with self.assertRaises(ValidationError):
            run_step('import_v1', 'release-discharge', order_id=999)

    def test_unknown_step_is_rejected(self):
        with self.assertRaises(CommandError):
            call_command('scenario_step', 'import_v1', 'teleport', stdout=io.StringIO())


class ScenarioCommandTests(TestCase):
    def test_scenario_reset_command_prints_the_canonical_checksum(self):
        out = io.StringIO()
        call_command('scenario_reset', 'import_v1', '--noinput', stdout=out)
        checksum = canonical_checksum(canonical_dump())
        self.assertIn(f'canonical-sha256 {checksum}', out.getvalue())
        self.assertIn(str(scenario_uuid('site', 'terminal-velocity', 'test-terminal')), out.getvalue())

        dump_out = io.StringIO()
        call_command('scenario_dump', '--checksum', stdout=dump_out)
        self.assertEqual(dump_out.getvalue().strip(), checksum)

    def test_scenario_reset_rejects_bad_container_count(self):
        with self.assertRaises(CommandError):
            call_command('scenario_reset', 'import_v1', '--noinput', '--containers', '0', stdout=io.StringIO())

    def test_scenario_reset_requires_confirmation_when_interactive(self):
        with mock.patch('builtins.input', return_value='no'):
            with self.assertRaises(CommandError):
                call_command('scenario_reset', 'import_v1', stdout=io.StringIO())
        self.assertFalse(Site.objects.exists())
        self.assertFalse(Enterprise.objects.filter(pk=scenario_uuid('enterprise', 'terminal-velocity')).exists())


class ImportV1UnroutableSeedTests(TestCase):
    """BE review S-2: an unroutable TT leg fails the reset and rolls it back."""

    def setUp(self):
        reset_scenario('import_v1')
        self.before = canonical_checksum(canonical_dump())

    def test_unroutable_tt_leg_raises_and_keeps_the_previous_state(self):
        with mock.patch.object(
            import_v1, '_shortest_path', side_effect=ValidationError('No route found.'),
        ):
            with self.assertRaisesMessage(ValidationError, 'no road route from QC01-L1.01 to BLOCK01-TL.01'):
                reset_scenario('import_v1')
        self.assertEqual(canonical_checksum(canonical_dump()), self.before)

    def test_empty_tt_route_raises(self):
        with mock.patch.object(import_v1, '_shortest_path', return_value=[]):
            with self.assertRaises(ValidationError):
                reset_scenario('import_v1')
        self.assertEqual(canonical_checksum(canonical_dump()), self.before)

    def test_command_reports_the_rollback(self):
        with mock.patch.object(
            import_v1, '_shortest_path', side_effect=ValidationError('No route found.'),
        ):
            with self.assertRaisesMessage(CommandError, 'Reset rolled back'):
                call_command('scenario_reset', 'import_v1', '--noinput', stdout=io.StringIO())
        self.assertEqual(canonical_checksum(canonical_dump()), self.before)


class ImportV1SimulatorClockAndSeedTests(TestCase):
    """Spec K7 (QA Y3): one seed and one clock for the scenario and the simulator."""

    def test_defaults_match_k7(self):
        self.assertEqual(import_v1.DEFAULT_SEED, 1)
        self.assertEqual(import_v1.SIMULATOR_START_EPOCH_MS, 1792886400000)
        self.assertEqual(
            int(import_v1.SCENARIO_EPOCH.timestamp() * 1000), import_v1.SIMULATOR_START_EPOCH_MS,
        )
        self.assertEqual(import_v1.SCENARIO_EPOCH.isoformat(), '2026-10-25T00:00:00+00:00')

    def test_reset_reports_the_default_seed(self):
        self.assertEqual(reset_scenario('import_v1')['seed'], 1)

    @unittest.skipUnless((REPO_ROOT / 'compose.yaml').exists(), 'monorepo checkout required')
    def test_compose_and_makefile_use_the_same_seed_and_epoch(self):
        compose = (REPO_ROOT / 'compose.yaml').read_text()
        self.assertIn(f'SIMULATOR_SEED: ${{SIMULATOR_SEED:-{import_v1.DEFAULT_SEED}}}', compose)
        self.assertIn(
            f'SIMULATOR_START_EPOCH_MS: ${{SIMULATOR_START_EPOCH_MS:-{import_v1.SIMULATOR_START_EPOCH_MS}}}',
            compose,
        )
        makefile = (REPO_ROOT / 'Makefile').read_text()
        self.assertRegex(makefile, rf'(?m)^SEED \?= {import_v1.DEFAULT_SEED}$')
        target = re.search(r'(?ms)^scenario-reset:.*?(?=^\S)', makefile).group(0)
        self.assertIn('SIMULATOR_SEED=$(SEED)', target)
        self.assertIn('terminal-oes python manage.py scenario_reset $(SCENARIO) --noinput --seed $(SEED)', target)
        # D-132 TL M-1 (#176): --containers is passed only when CONTAINERS is
        # given, so each scenario keeps its own default.
        self.assertIn(
            '--seed $(SEED) $(if $(strip $(CONTAINERS)),--containers $(CONTAINERS) )--reset-epoch',
            target,
        )
        # QA M2: both services get the same reset epoch in one make run.
        self.assertRegex(makefile, r'(?m)^SCENARIO_RESET_EPOCH := ')
        self.assertEqual(target.count('--reset-epoch $(SCENARIO_RESET_EPOCH)'), 2)
        # TL 2026-11-02: each service's reset stops the target with a re-run hint.
        self.assertIn('|| $(call SCENARIO_RESET_FAILED,terminal-oes)', target)
        self.assertIn('|| $(call SCENARIO_RESET_FAILED,minitos)', target)
        # POL-14 m-2: the range check is the first recipe line, before OES is touched.
        self.assertIn("CONTAINERS must be an integer from 1 to 10", makefile)
        self.assertRegex(target, r'(?s)^scenario-reset: init\n\t\$\(CHECK_CONTAINERS\)')
        self.assertLess(target.index('$(CHECK_CONTAINERS)'), target.index('terminal-oes'))


STUB_COMPOSE = '''#!/bin/sh
echo "compose $*"
case "$*" in *"$FAIL_SERVICE python manage.py scenario_reset"*) echo "reset blew up" >&2; exit 3;; esac
exit 0
'''


@unittest.skipUnless((REPO_ROOT / 'Makefile').exists(), 'monorepo checkout required')
@unittest.skipUnless(shutil.which('make'), 'make is not installed')
class ScenarioResetMakeTargetTests(SimpleTestCase):
    """TL 2026-11-02: make scenario-reset fails loudly when either service's reset fails.

    Runs the real target against a copy of the Makefile in a temp dir with a stub
    COMPOSE, so no containers are touched and no .env is created in the repo.
    """

    def make_scenario_reset(self, fail_service, *, containers=None, dry_run=False):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shutil.copy(REPO_ROOT / 'Makefile', tmp / 'Makefile')
            (tmp / '.env.example').write_text('')
            stub = tmp / 'compose-stub'
            stub.write_text(STUB_COMPOSE)
            stub.chmod(0o755)
            command = [
                'make', '--no-print-directory', '-C', str(tmp), 'scenario-reset',
                f'COMPOSE={stub}',
            ]
            if containers is not None:
                command.append(f'CONTAINERS={containers}')
            if dry_run:
                command.append('-n')
            return subprocess.run(
                command,
                env={'PATH': os.environ.get('PATH', ''), 'FAIL_SERVICE': fail_service},
                capture_output=True, text=True, timeout=60,
            )

    def test_containers_out_of_range_or_not_an_integer_fails_before_any_service_is_reset(self):
        # POL-14 m-2: 0, 11 and a non-integer must not wipe OES or clear MQTT.
        # The compose stub means this does not need a database.
        for containers in ('0', '11', 'abc'):
            with self.subTest(containers=containers):
                result = self.make_scenario_reset('none', containers=containers)
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    "scenario-reset: CONTAINERS must be an integer from 1 to 10 "
                    f"(got '{containers}').",
                    result.stderr,
                )
                self.assertNotIn('compose ', result.stdout)
                self.assertNotIn('scenario_reset', result.stdout)
                self.assertNotIn('clear_retained_mqtt', result.stdout)
                self.assertNotIn('reset epoch', result.stdout)

    def test_containers_1_5_and_10_pass_the_makefile_guard(self):
        # Dry-run for the values that would otherwise talk to compose / a DB.
        # Also run the stubbed target (no Docker) so the guard is actually
        # executed, not only printed by `make -n`.
        for containers in ('1', '5', '10'):
            with self.subTest(containers=containers, mode='dry-run'):
                result = self.make_scenario_reset('none', containers=containers, dry_run=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('must be an integer', result.stderr)
                self.assertIn('--containers', result.stdout)
            with self.subTest(containers=containers, mode='stub'):
                result = self.make_scenario_reset('none', containers=containers)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('must be an integer', result.stderr)
                self.assertIn('compose exec -T terminal-oes python manage.py scenario_wait_ready', result.stdout)
                self.assertIn(f'--containers {containers}', result.stdout)

    def test_failed_reset_exits_non_zero_and_asks_for_a_re_run(self):
        for service in ('terminal-oes', 'minitos'):
            with self.subTest(service=service):
                result = self.make_scenario_reset(service)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f'scenario-reset: {service} reset failed', result.stderr)
                self.assertIn('re-run scenario-reset', result.stderr)
                # Stops there: nothing waits for a half-reset system to be ready.
                self.assertNotIn('compose exec -T terminal-oes python manage.py scenario_wait_ready', result.stdout)

    def test_successful_reset_runs_through_to_wait_ready(self):
        result = self.make_scenario_reset('none')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('reset failed', result.stderr)  # make echoes the recipe on stdout
        self.assertIn('compose exec -T terminal-oes python manage.py scenario_wait_ready', result.stdout)


class ContainerNumberTests(TestCase):
    def test_iso6346_check_digit_matches_published_examples(self):
        # ISO 6346 / BIC worked example: CSQU 305438 3.
        self.assertEqual(iso6346_check_digit('CSQU305438'), 3)
        self.assertEqual(container_number('CSQU', 305438), 'CSQU3054383')
        self.assertEqual(iso6346_check_digit('TVLU218988'), 3)
        # Demo fixture (D-089, fictional owner code QZXU): check digit 8.
        self.assertEqual(iso6346_check_digit('QZXU123456'), 8)
        self.assertEqual(container_number('QZXU', 123456), 'QZXU1234568')

    def test_seeded_rng_is_reproducible(self):
        self.assertEqual(
            random.Random(import_v1.DEFAULT_SEED).sample(range(10), 3),
            random.Random(import_v1.DEFAULT_SEED).sample(range(10), 3),
        )


class FakeMessage(SimpleNamespace):
    pass


class FakePublishResult:
    def wait_for_publish(self, timeout=None):
        return True


class FakeMqttClient:
    """Stands in for paho: SUBSCRIBE delivers the broker's retained messages."""

    def __init__(self, retained, live=()):
        self.retained = dict(retained)
        self.live = list(live)
        self.on_message = None
        self.subscriptions = []
        self.published = []
        self.disconnected = False

    def subscribe(self, topic_filter, qos=0):
        self.subscriptions.append(topic_filter)
        prefix = topic_filter.rstrip('#')
        for topic, payload in sorted(self.retained.items()):
            if topic.startswith(prefix):
                self.on_message(self, None, FakeMessage(topic=topic, payload=payload, retain=True))
        for topic, payload in self.live:
            if topic.startswith(prefix):
                self.on_message(self, None, FakeMessage(topic=topic, payload=payload, retain=False))

    def unsubscribe(self, topic_filter):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))
        return FakePublishResult()

    def disconnect(self):
        self.disconnected = True


class ClearRetainedMqttTests(TestCase):
    RETAINED = {
        'scms/v2/terminal-velocity/test-terminal/godot/che/TT01/state': b'{"x":1}',
        'scms/v2/terminal-velocity/test-terminal/tos/configuration/published': b'{"rev":3}',
        'spBv1.0/STATE/terminal-oes': b'{"online":true}',
        'spBv1.0/TV/NDATA/edge': b'\x01',
        'other/app/topic': b'keep',
    }

    def test_clears_retained_scms_topics_and_preserves_sparkplug_host_state(self):
        client = FakeMqttClient(
            self.RETAINED, live=[('scms/v2/terminal-velocity/test-terminal/tos/orders/1/released', b'{}')],
        )
        cleared = clear_retained(client, settle_seconds=0, sleep=lambda _: None)

        self.assertEqual(cleared, [
            'scms/v2/terminal-velocity/test-terminal/godot/che/TT01/state',
            'scms/v2/terminal-velocity/test-terminal/tos/configuration/published',
            'spBv1.0/TV/NDATA/edge',
        ])
        self.assertEqual(client.published, [(topic, b'', 1, True) for topic in cleared])

    def test_dry_run_publishes_nothing(self):
        client = FakeMqttClient(self.RETAINED)
        cleared = clear_retained(client, dry_run=True, settle_seconds=0, sleep=lambda _: None)
        self.assertEqual(len(cleared), 3)
        self.assertEqual(client.published, [])

    def test_command_uses_the_injected_client(self):
        client = FakeMqttClient(self.RETAINED)
        out = io.StringIO()
        call_command(
            'clear_retained_mqtt', '--topic', 'scms/#', '--settle-seconds', '0',
            client=client, stdout=out,
        )
        self.assertEqual(client.subscriptions, ['scms/#'])
        self.assertEqual(len(client.published), 2)
        self.assertIn('Cleared 2 retained topic(s)', out.getvalue())
        self.assertFalse(client.disconnected)


class OesFixtureDriftTests(TestCase):
    """terminal-oes tests replay the exact import_v1 events; keep them in sync."""

    @staticmethod
    def canonical(document):
        document = json.loads(json.dumps(document, default=str))
        document.pop('_comment', None)
        document['snapshot_document'].pop('checksum', None)
        return _canonical_value(document)

    @unittest.skipUnless(OES_FIXTURE.exists(), 'monorepo checkout with terminal-oes required')
    def test_oes_fixture_matches_the_current_seed(self):
        expected = json.loads(OES_FIXTURE.read_text())
        self.assertEqual(
            self.canonical(scenario_events()), self.canonical(expected),
            'Seed changed: regenerate the fixture with `python manage.py scenario_export_events '
            '--settings=minitos_site.settings_test` (see the fixture _comment).',
        )
