"""D-132: 100-box two-block scenario (import_100_v1) and POL-16 Y3 dynamic spreading."""

from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from minitos_core.models import (
    CarrierVisit,
    Che,
    ContainerOwner,
    ContainerUnit,
    ContainerVisit,
    ISOType,
    LayoutAsset,
    OperationalPosition,
    Order,
    OrderLeg,
    Position,
    StorageGrid,
    TransferInterface,
)
from minitos_core.scenarios import SCENARIOS, reset_scenario
from minitos_core.scenarios.base import canonical_checksum, canonical_dump
from minitos_core.scenarios.import_v1 import visit_in_operation
from minitos_core.services.discharge_planning import (
    CODE_NO_FREE_SLOT,
    DischargePlanningError,
    check_discharge_plannable,
    plan_visit_discharge,
)
from minitos_core.services.site_sync import build_execution_snapshot


class Import100ScenarioSeedTests(TestCase):
    def test_import_100_v1_is_registered_and_defaults_to_100_containers(self):
        self.assertIn('import_100_v1', SCENARIOS)
        result = reset_scenario('import_100_v1')

        self.assertEqual(len(result['container_visits']), 100)
        visit = result['visit']
        self.assertEqual(visit.moves_in, 100)
        self.assertEqual(visit.total_moves, 100)

        # 100 unique container numbers, never MSCU.
        numbers = [cv.container_number_id for cv in result['container_visits']]
        self.assertEqual(len(set(numbers)), 100)
        self.assertFalse(any(num.startswith('MSCU') for num in numbers))

        # 100 distinct BBBRRTT vessel slots.
        vessel_slots = list(
            OperationalPosition.objects.filter(position_kind=OperationalPosition.VESSEL_SLOT)
        )
        self.assertEqual(len(vessel_slots), 100)
        stows = [s.logical_address.get('stow') for s in vessel_slots]
        self.assertEqual(len(set(stows)), 100)
        self.assertTrue(all(isinstance(st, str) and len(st) == 7 and st.isdigit() for st in stows))

        # Two yard blocks: BLOCK01 and BLOCK02, both 10x4x3 ODD_NUMBERS (120 slots / 40 ground).
        grids = {g.name: g for g in StorageGrid.objects.select_related('layout_asset')}
        self.assertEqual(set(grids), {'BLOCK01', 'BLOCK02'})
        for name in ('BLOCK01', 'BLOCK02'):
            grid = grids[name]
            self.assertEqual((grid.max_bays, grid.max_rows, grid.max_tier), (10, 4, 3))
            self.assertEqual(grid.bay_naming, StorageGrid.ODD_NUMBERS)
            self.assertEqual(grid.piles.count(), 40)
            self.assertEqual(Position.objects.filter(pile__storage_grid=grid).count(), 120)

        # Non-overlapping block polygons.
        b1_xs = [pt[0] for pt in grids['BLOCK01'].layout_asset.geometry['coordinates'][0]]
        b2_xs = [pt[0] for pt in grids['BLOCK02'].layout_asset.geometry['coordinates'][0]]
        self.assertLess(max(b1_xs), min(b2_xs))

        # Transfer lanes: QC01-L1 = 2, BLOCK01-TL = 2, BLOCK02-TL = 2.
        lanes = {t.code: t for t in TransferInterface.objects.all()}
        self.assertEqual(set(lanes), {'QC01-L1', 'BLOCK01-TL', 'BLOCK02-TL'})
        self.assertEqual(lanes['QC01-L1'].capacity, 2)
        self.assertEqual(lanes['QC01-L1'].positions.count(), 2)
        self.assertEqual(lanes['BLOCK01-TL'].capacity, 2)
        self.assertEqual(lanes['BLOCK01-TL'].positions.count(), 2)
        self.assertEqual(lanes['BLOCK02-TL'].capacity, 2)
        self.assertEqual(lanes['BLOCK02-TL'].positions.count(), 2)

        # Equipment: 1 QC, 4 TTs, 2 RTGs (RTG01 -> BLOCK01, RTG02 -> BLOCK02).
        ches = {c.name: c for c in Che.objects.select_related('current_asset', 'equipment_type')}
        self.assertEqual(set(ches), {'QC01', 'TT01', 'TT02', 'TT03', 'TT04', 'RTG01', 'RTG02'})
        self.assertEqual(ches['RTG01'].current_asset.code, 'BLOCK01')
        self.assertEqual(ches['RTG02'].current_asset.code, 'BLOCK02')

    def test_management_command_defaults_to_100_and_validates_range(self):
        out = StringIO()
        call_command('scenario_reset', 'import_100_v1', '--noinput', stdout=out)
        self.assertEqual(ContainerVisit.objects.count(), 100)

        call_command('scenario_reset', 'import_100_v1', '--noinput', '--containers', '12', stdout=StringIO())
        self.assertEqual(ContainerVisit.objects.count(), 12)

        for bad in ('0', '101'):
            with self.assertRaises(CommandError):
                call_command('scenario_reset', 'import_100_v1', '--noinput', '--containers', bad, stdout=StringIO())

    def test_import_v1_default_and_range_unchanged(self):
        call_command('scenario_reset', 'import_v1', '--noinput', stdout=StringIO())
        self.assertEqual(ContainerVisit.objects.count(), 1)
        self.assertEqual(set(StorageGrid.objects.values_list('name', flat=True)), {'BLOCK01'})
        self.assertEqual(set(Che.objects.values_list('name', flat=True)), {'QC01', 'TT01', 'TT02', 'RTG01'})
        self.assertEqual(TransferInterface.objects.get(code='QC01-L1').capacity, 1)
        with self.assertRaises(CommandError):
            call_command('scenario_reset', 'import_v1', '--noinput', '--containers', '11', stdout=StringIO())

    def test_import_100_v1_reset_is_deterministic(self):
        reset_scenario('import_100_v1', seed=7)
        first = canonical_checksum(canonical_dump())
        reset_scenario('import_100_v1', seed=7)
        second = canonical_checksum(canonical_dump())
        self.assertEqual(first, second)

    def test_import_100_v1_site_snapshot_contract(self):
        result = reset_scenario('import_100_v1')
        snapshot = build_execution_snapshot(result['site'], result['layout'], result['site'].configuration_revision)
        assets_by_id = {a['id']: a for a in snapshot['layout']['assets']}
        ches_by_name = {c['name']: c for c in snapshot['equipment']['ches']}
        self.assertEqual(assets_by_id[ches_by_name['RTG01']['current_asset_id']]['code'], 'BLOCK01')
        self.assertEqual(assets_by_id[ches_by_name['RTG02']['current_asset_id']]['code'], 'BLOCK02')
        lane_codes = {t['code'] for t in snapshot['layout']['transfer_interfaces']}
        self.assertEqual(lane_codes, {'QC01-L1', 'BLOCK01-TL', 'BLOCK02-TL'})


class Pol16Y3DynamicSpreadingTests(TestCase):
    def test_100_box_discharge_splits_50_50_alternating_and_exercises_tier2(self):
        reset_scenario('import_100_v1')
        step_result = visit_in_operation()
        planned = step_result.planned
        self.assertEqual(len(planned), 100)

        blocks = []
        tier_counts = {'BLOCK01': {1: 0, 2: 0, 3: 0}, 'BLOCK02': {1: 0, 2: 0, 3: 0}}
        for item in planned:
            order = item.order
            self.assertEqual(order.status, Order.PLANNED)
            slot = order.to_position.stack_position
            block_name = slot.pile.storage_grid.name
            blocks.append(block_name)
            tier_counts[block_name][slot.tier] += 1

            legs = list(order.order_legs.select_related('start_position', 'end_position').order_by('sequence'))
            self.assertEqual(len(legs), 3)
            expected_lane = f'{block_name}-TL'
            self.assertEqual(legs[1].end_position.logical_address.get('interface'), expected_lane)
            self.assertEqual(legs[2].start_position.logical_address.get('interface'), expected_lane)
            self.assertEqual(legs[1].end_position_id, legs[2].start_position_id)
            self.assertGreater(legs[1].route_edges.count(), 0)
            self.assertTrue(order.to_position.code.startswith(f'{block_name}.'))

        # Alternating BLOCK01, BLOCK02, BLOCK01, BLOCK02, ...
        self.assertEqual(blocks, ['BLOCK01', 'BLOCK02'] * 50)
        # 50 boxes per block = 40 ground (tier 1) + 10 tier 2.
        self.assertEqual(tier_counts['BLOCK01'], {1: 40, 2: 10, 3: 0})
        self.assertEqual(tier_counts['BLOCK02'], {1: 40, 2: 10, 3: 0})

    def test_tie_break_fewest_open_discharge_orders_first(self):
        reset_scenario('import_100_v1', containers=3)
        visit = CarrierVisit.objects.get()
        block1_slots = list(
            Position.objects.filter(pile__storage_grid__name='BLOCK01', tier=1)
            .select_related('operational_position')
            .order_by('pk')[:2]
        )
        # Seed 2 already-open discharge orders destined to BLOCK01.
        owner = ContainerOwner.objects.first()
        iso = ISOType.objects.first()
        for idx, pos in enumerate(block1_slots):
            unit = ContainerUnit.objects.create(
                container_number=f'OPEN00000{idx}1', iso_type=iso, owner=owner,
            )
            cv = ContainerVisit.objects.create(
                category=ContainerVisit.IMPORT, container_number=unit,
                location=visit.location, status=ContainerVisit.ON_VESSEL,
            )
            Order.objects.create(
                order_type=Order.MOVE_IN, status=Order.RELEASED, priority=5,
                container_number=cv, to_position=pos.operational_position,
            )
            pos.is_reserved = True
            pos.save(update_fields=['is_reserved'])

        planned = plan_visit_discharge(visit)
        chosen_blocks = [item.order.to_position.stack_position.pile.storage_grid.name for item in planned]
        # Box 1 -> BLOCK02 (0 vs 2 open); Box 2 -> BLOCK02 (1 vs 2 open);
        # Box 3 -> open orders tie (2 vs 2), ground slots tie (2 vs 2), lower block code -> BLOCK01.
        self.assertEqual(chosen_blocks, ['BLOCK02', 'BLOCK02', 'BLOCK01'])

    def test_tie_break_fewest_occupied_ground_slots_when_open_orders_equal(self):
        reset_scenario('import_100_v1', containers=3)
        visit = CarrierVisit.objects.get()
        # Physically occupy 2 ground slots in BLOCK01 (no open orders on either block).
        b1_ground = list(Position.objects.filter(pile__storage_grid__name='BLOCK01', tier=1).order_by('pk')[:2])
        Position.objects.filter(pk__in=[p.pk for p in b1_ground]).update(is_occupied=True)

        planned = plan_visit_discharge(visit)
        chosen_blocks = [item.order.to_position.stack_position.pile.storage_grid.name for item in planned]
        # Box 1: open (0 vs 0), ground (2 vs 0) -> BLOCK02.
        # Box 2: open (0 vs 1) -> BLOCK01.
        # Box 3: open (1 vs 1), ground (3 vs 1) -> BLOCK02.
        self.assertEqual(chosen_blocks, ['BLOCK02', 'BLOCK01', 'BLOCK02'])

    def test_overflow_to_second_block_when_first_block_full(self):
        reset_scenario('import_100_v1', containers=2)
        visit = CarrierVisit.objects.get()
        Position.objects.filter(pile__storage_grid__name='BLOCK01').update(is_occupied=True)

        planned = plan_visit_discharge(visit)
        chosen_blocks = [item.order.to_position.stack_position.pile.storage_grid.name for item in planned]
        self.assertEqual(chosen_blocks, ['BLOCK02', 'BLOCK02'])
        for item in planned:
            tt_leg = item.order.order_legs.get(sequence=2)
            self.assertEqual(tt_leg.end_position.logical_address.get('interface'), 'BLOCK02-TL')

    def test_check_discharge_plannable_accepts_100_boxes_and_refuses_when_full(self):
        reset_scenario('import_100_v1', containers=100)
        visit = CarrierVisit.objects.get()
        # Must not raise for 100 boxes across 240 slots.
        check_discharge_plannable(visit)

        # Occupy 141 of 240 slots -> only 99 free -> must raise CODE_NO_FREE_SLOT.
        slot_pks = list(Position.objects.order_by('pk').values_list('pk', flat=True)[:141])
        Position.objects.filter(pk__in=slot_pks).update(is_occupied=True)
        with self.assertRaises(DischargePlanningError) as caught:
            check_discharge_plannable(visit)
        self.assertEqual(caught.exception.planning_code, CODE_NO_FREE_SLOT)


# --- TL review of PR #176 (baf11f8): M-1, m-1, n-2, n-3, n-5 -------------------

import os
import shutil
import subprocess
import unittest
from pathlib import Path

from django.db.models import Q

from minitos_core.models import InterfacePosition, OrderRoutePlan, RouteEdge, RouteNode
from minitos_core.services import yard_planning

REPO_ROOT = Path(__file__).resolve().parents[3]


def _cut_road_to(lane_code):
    """Disable every road edge that touches a node of ``lane_code``."""
    nodes = RouteNode.objects.filter(code__startswith=lane_code + '.')
    # Any movement mode: the lane is also reachable through static edges via
    # its interface node.
    return RouteEdge.objects.filter(
        Q(from_node__in=nodes) | Q(to_node__in=nodes),
    ).update(is_enabled=False)


@unittest.skipUnless(shutil.which('make'), 'make is not installed')
class MakefileContainersDefaultTests(TestCase):
    """TL M-1: ``make scenario-reset`` must not force ``--containers 1``."""

    def run_make(self, *args, dry_run=True):
        env = {k: v for k, v in os.environ.items() if k != 'CONTAINERS'}
        cmd = ['make', '--no-print-directory'] + (['-n'] if dry_run else [])
        cmd += ['scenario-reset', 'RESET_EPOCH=test-epoch', 'COMPOSE=true', *args]
        return subprocess.run(
            cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60,
        )

    @staticmethod
    def minitos_reset_line(output):
        lines = output.replace('\n', ' ').splitlines()
        hits = [line for line in lines if 'minitos python manage.py scenario_reset' in line]
        assert len(hits) == 1, output
        return hits[0]

    def test_import_100_v1_without_containers_uses_scenario_default(self):
        result = self.run_make('SCENARIO=import_100_v1')
        self.assertEqual(result.returncode, 0, result.stderr)
        line = self.minitos_reset_line(result.stdout)
        self.assertNotIn('--containers', line)

    def test_default_scenario_without_containers_uses_scenario_default(self):
        for args in ((), ('SCENARIO=import_v1',)):
            result = self.run_make(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('--containers', self.minitos_reset_line(result.stdout))

    def test_explicit_containers_is_passed_through(self):
        result = self.run_make('SCENARIO=import_100_v1', 'CONTAINERS=25')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--containers 25', self.minitos_reset_line(result.stdout))
        result = self.run_make('SCENARIO=import_v1', 'CONTAINERS=5')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--containers 5', self.minitos_reset_line(result.stdout))

    def test_out_of_range_containers_still_refused_before_any_reset(self):
        for args, text in (
            (('SCENARIO=import_100_v1', 'CONTAINERS=101'), 'from 1 to 100'),
            (('SCENARIO=import_100_v1', 'CONTAINERS=0'), 'from 1 to 100'),
            (('SCENARIO=import_v1', 'CONTAINERS=11'), 'from 1 to 10'),
        ):
            result = self.run_make(*args, dry_run=False)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(text, result.stderr)
            self.assertNotIn('scenario_reset', result.stdout)


class SeedWeightAndOwnerTests(TestCase):
    """TL n-3: heaviest at the bottom of each vessel stack, QZXU prefix."""

    def check_seed(self, seed, containers):
        reset_scenario('import_100_v1', seed=seed, containers=containers)
        numbers = list(ContainerUnit.objects.values_list('container_number', flat=True))
        self.assertEqual(len(numbers), containers)
        self.assertTrue(all(n.startswith('QZXU') for n in numbers), numbers)

        stacks = {}
        slots = OperationalPosition.objects.filter(position_kind=OperationalPosition.VESSEL_SLOT)
        weights = dict(ContainerVisit.objects.values_list('pk', 'weight'))
        for slot in slots:
            addr = slot.logical_address
            stacks.setdefault((addr['bay'], addr['row']), []).append(
                (addr['tier'], weights[addr['container_visit_id']]),
            )
        self.assertEqual(sum(len(v) for v in stacks.values()), containers)
        for key, stack in stacks.items():
            stack.sort()
            tier_weights = [w for _, w in stack]
            self.assertEqual(tier_weights, sorted(tier_weights, reverse=True), (key, stack))
        return stacks

    def test_full_seed_is_heaviest_at_bottom_and_qzxu(self):
        stacks = self.check_seed(1, 100)
        self.assertEqual(len(stacks), 20)
        self.assertTrue(all(len(v) == 5 for v in stacks.values()))
        # The draw is not already sorted, so the ordering does real work.
        self.assertGreater(len({w for v in stacks.values() for _, w in v}), 1)

    def test_partial_seed_is_heaviest_at_bottom(self):
        for seed in (2, 3, 7):
            self.check_seed(seed, 37)


class RoadRoutePreCheckTests(TestCase):
    """TL n-2: check_discharge_plannable uses the same road filter as planning."""

    def setUp(self):
        reset_scenario('import_100_v1', containers=4)
        self.visit = CarrierVisit.objects.get()

    def planned_blocks(self):
        return [
            item.order.to_position.stack_position.pile.storage_grid.name
            for item in plan_visit_discharge(self.visit)
        ]

    def test_unroutable_block_is_dropped_by_both_check_and_planning(self):
        self.assertGreater(_cut_road_to('BLOCK02-TL'), 0)
        check_discharge_plannable(self.visit)
        self.assertEqual(self.planned_blocks(), ['BLOCK01'] * 4)

    def test_unroutable_block01_is_dropped_by_both_check_and_planning(self):
        self.assertGreater(_cut_road_to('BLOCK01-TL'), 0)
        check_discharge_plannable(self.visit)
        self.assertEqual(self.planned_blocks(), ['BLOCK02'] * 4)

    def test_check_refuses_when_only_the_unroutable_block_has_room(self):
        _cut_road_to('BLOCK02-TL')
        # Leave 2 free slots in BLOCK01; BLOCK02 is empty but unreachable.
        pks = list(
            Position.objects.filter(pile__storage_grid__name='BLOCK01')
            .order_by('pk').values_list('pk', flat=True)[2:]
        )
        Position.objects.filter(pk__in=pks).update(is_occupied=True)
        with self.assertRaises(DischargePlanningError) as checked:
            check_discharge_plannable(self.visit)
        self.assertEqual(checked.exception.planning_code, CODE_NO_FREE_SLOT)
        with self.assertRaises(DischargePlanningError) as planned:
            plan_visit_discharge(self.visit)
        self.assertEqual(planned.exception.planning_code, CODE_NO_FREE_SLOT)
        self.assertFalse(Order.objects.filter(order_type=Order.MOVE_IN).exists())

    def test_no_road_to_any_block_is_refused_by_check_and_planning(self):
        from minitos_core.services.discharge_planning import CODE_NO_ROUTE
        _cut_road_to('BLOCK01-TL')
        _cut_road_to('BLOCK02-TL')
        with self.assertRaises(DischargePlanningError) as checked:
            check_discharge_plannable(self.visit)
        self.assertEqual(checked.exception.planning_code, CODE_NO_ROUTE)
        with self.assertRaises(DischargePlanningError) as planned:
            plan_visit_discharge(self.visit)
        self.assertEqual(planned.exception.planning_code, CODE_NO_ROUTE)


class BlockLaneSelectionTests(TestCase):
    """TL m-1: layout-keyed Y3 spreading, with TCL-012's no-silent-spill rule."""

    def setUp(self):
        reset_scenario('import_100_v1', containers=4)
        self.visit = CarrierVisit.objects.get()

    def test_block01_lane_without_position_does_not_spill_into_block02(self):
        from minitos_core.services.discharge_planning import CODE_NO_BLOCK_LANE
        InterfacePosition.objects.filter(transfer_interface__code='BLOCK01-TL').delete()
        for call in (check_discharge_plannable, plan_visit_discharge):
            with self.assertRaises(DischargePlanningError) as caught:
                call(self.visit)
            self.assertEqual(caught.exception.planning_code, CODE_NO_BLOCK_LANE)

    def test_two_block_layout_without_block01_still_spreads(self):
        # Not tied to the BLOCK01 name: any two usable block lanes spread.
        StorageGrid.objects.filter(name='BLOCK01').update(name='BLOCK03')
        planned = plan_visit_discharge(self.visit)
        blocks = [i.order.to_position.stack_position.pile.storage_grid.name for i in planned]
        self.assertEqual(blocks, ['BLOCK02', 'BLOCK03'] * 2)


class OpenDischargeOrderCountTests(TestCase):
    """TL n-5: superseded-plan and cancelled/failed legs do not skew Y3 counts."""

    def setUp(self):
        reset_scenario('import_100_v1', containers=3)
        self.visit = CarrierVisit.objects.get()
        self.layout = self.visit.location.layout_versions.get(is_current=True)
        self.grids = {g.name: g for g in StorageGrid.objects.all()}
        self.owner = ContainerOwner.objects.first()
        self.iso = ISOType.objects.first()
        self.counter = 0

    def make_order(self, block, *, tier=1, to_position=False, leg_status=OrderLeg.PLANNED,
                   plan_status=OrderRoutePlan.ACTIVE, order_status=Order.RELEASED):
        self.counter += 1
        slot = Position.objects.filter(
            pile__storage_grid__name=block, tier=tier, is_reserved=False, is_occupied=False,
            container_visit__isnull=True,
        ).select_related('operational_position').order_by('-pk')[0]
        unit = ContainerUnit.objects.create(
            container_number=f'OPEN{self.counter:07d}',
            iso_type=self.iso, owner=self.owner,
        )
        cv = ContainerVisit.objects.create(
            category=ContainerVisit.IMPORT, container_number=unit,
            location=self.visit.location, status=ContainerVisit.ON_VESSEL,
        )
        order = Order.objects.create(
            order_type=Order.MOVE_IN, status=order_status, priority=5, container_number=cv,
            to_position=slot.operational_position if to_position else None,
        )
        if not to_position:
            plan = OrderRoutePlan.objects.create(
                order=order, layout_version=self.layout, version=1, status=plan_status,
            )
            OrderLeg.objects.create(
                order=order, route_plan=plan, sequence=3, leg_kind=OrderLeg.HANDLE,
                status=leg_status, end_position=slot.operational_position,
            )
        return order, slot

    def counts(self):
        counts = yard_planning.open_discharge_order_counts(list(self.grids.values()))
        return {name: counts[g.pk] for name, g in self.grids.items()}

    def test_active_leg_counts(self):
        self.make_order('BLOCK01')
        self.assertEqual(self.counts(), {'BLOCK01': 1, 'BLOCK02': 0})

    def test_superseded_plan_leg_and_cancelled_leg_do_not_count(self):
        self.make_order('BLOCK01', plan_status=OrderRoutePlan.SUPERSEDED)
        self.make_order('BLOCK01', leg_status=OrderLeg.CANCELLED)
        self.make_order('BLOCK02', leg_status=OrderLeg.FAILED)
        self.assertEqual(self.counts(), {'BLOCK01': 0, 'BLOCK02': 0})

    def test_closed_order_does_not_count(self):
        self.make_order('BLOCK01', order_status=Order.CANCELLED)
        self.assertEqual(self.counts(), {'BLOCK01': 0, 'BLOCK02': 0})

    def test_order_to_position_counts_once_with_its_leg(self):
        order, slot = self.make_order('BLOCK02', to_position=True)
        plan = OrderRoutePlan.objects.create(
            order=order, layout_version=self.layout, version=1, status=OrderRoutePlan.ACTIVE,
        )
        OrderLeg.objects.create(
            order=order, route_plan=plan, sequence=3, end_position=slot.operational_position,
        )
        self.assertEqual(self.counts(), {'BLOCK01': 0, 'BLOCK02': 1})

    def test_stale_legs_do_not_steer_spreading(self):
        # Two stale legs point at BLOCK01; real open orders: none. Y3 must tie
        # on open orders and start at BLOCK01.
        # Tier 2, so the slots these legs point at do not change the
        # occupied-ground tie-break; only the open-order count is under test.
        self.make_order('BLOCK01', tier=2, plan_status=OrderRoutePlan.SUPERSEDED)
        self.make_order('BLOCK01', tier=2, leg_status=OrderLeg.CANCELLED)
        planned = plan_visit_discharge(self.visit)
        blocks = [i.order.to_position.stack_position.pile.storage_grid.name for i in planned]
        self.assertEqual(blocks, ['BLOCK01', 'BLOCK02', 'BLOCK01'])


class QaPr176TestPins(TestCase):
    """QA pre-merge review of PR #176 (072bae4), n-1 and n-2."""

    def setUp(self):
        reset_scenario('import_100_v1', containers=3)
        self.visit = CarrierVisit.objects.get()

    def planned(self):
        return [
            (i.order.to_position.stack_position.pile.storage_grid.name, i.order.to_position.stack_position.tier)
            for i in plan_visit_discharge(self.visit)
        ]

    def test_qa_n1_ground_tie_break_counts_tier1_piles_not_all_held_slots(self):
        # BLOCK01: tier 1 and tier 2 of ONE pile occupied -> 1 held ground pile, 2 held slots.
        pile = Position.objects.filter(pile__storage_grid__name='BLOCK01', tier=1).order_by('pk')[0].pile
        Position.objects.filter(pile=pile, tier__in=(1, 2)).update(is_occupied=True)
        # BLOCK02: one tier-1 pile occupied -> 1 held ground pile.
        b2 = Position.objects.filter(pile__storage_grid__name='BLOCK02', tier=1).order_by('pk')[0]
        Position.objects.filter(pk=b2.pk).update(is_occupied=True)
        blocks = [block for block, _ in self.planned()]
        # Ground tie (1 vs 1) -> lower block code BLOCK01 first. Counting all held
        # slots would give BLOCK01 2 vs BLOCK02 1 and start at BLOCK02.
        self.assertEqual(blocks, ['BLOCK01', 'BLOCK02', 'BLOCK01'])

    def test_qa_n2_unsupported_tier2_slots_are_never_selected(self):
        # Remove every tier-1 slot row in both blocks: tier-2 slots float.
        Position.objects.filter(tier=1, pile__storage_grid__name__in=('BLOCK01', 'BLOCK02')).delete()
        self.assertTrue(Position.objects.filter(tier=2).exists())
        with self.assertRaises(DischargePlanningError) as checked:
            check_discharge_plannable(self.visit)
        self.assertEqual(checked.exception.planning_code, CODE_NO_FREE_SLOT)
        with self.assertRaises(DischargePlanningError) as planned:
            plan_visit_discharge(self.visit)
        self.assertEqual(planned.exception.planning_code, CODE_NO_FREE_SLOT)
        self.assertFalse(Order.objects.filter(order_type=Order.MOVE_IN).exists())

    def test_qa_n2_tier2_is_used_only_where_tier1_is_held(self):
        # Occupy all ground slots of both blocks: tier 2 is supported everywhere.
        Position.objects.filter(tier=1).update(is_occupied=True)
        result = self.planned()
        self.assertEqual([t for _, t in result], [2, 2, 2])
