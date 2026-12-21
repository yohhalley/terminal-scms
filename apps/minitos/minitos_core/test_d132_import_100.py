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
