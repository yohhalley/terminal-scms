"""D-132 ``import_100_v1``: 100-container discharge across 2 yard blocks.

Seeds a two-block terminal for 100-box stress and multi-RTG execution tests:

* Location "Test Terminal", Enterprise ``terminal-velocity``, Site ``test-terminal``;
* one quay (QUAY-01 / BERTH-01 with bollards), two yard blocks (BLOCK01 and
  BLOCK02, both 10 x 4 x 3 ODD_NUMBERS = 120 slots / 40 ground slots each,
  240 total), one road (ROAD-01), and three truck hand-off lanes:
  QC01-L1 (capacity 2), BLOCK01-TL (capacity 2), and BLOCK02-TL (capacity 2);
* CHEs QC01 (STS), TT01-TT04 (TT), RTG01 (RTG on BLOCK01), and RTG02 (RTG on
  BLOCK02);
* vessel visit V001 (Arrived) with ``containers`` (default 100, range 1..100)
  pre-advised 20' import containers across 5 odd 20' vessel bays (29, 31, 33,
  35, 37) x 4 port-side deck rows (06, 04, 02, 08) x 5 deck tiers (82..90).

Keeping ``import_v1`` untouched as the 10-box / 1-block default (D-110).
"""

import random
from datetime import timedelta

from django.db import transaction

from ..models import (
    AccessPolicy,
    BerthSegment,
    CarrierVisit,
    Che,
    CheOperatingScope,
    ContainerOwner,
    ContainerUnit,
    ContainerVisit,
    ISOType,
    LayoutAsset,
    LinearAxis,
    Location,
    OperationalPosition,
    StorageGrid,
    TransferInterface,
    WorkQueue,
)
from ..services import (
    current_layout,
    geographic_distance_m,
    publish_layout,
    sync_axis_graph,
    sync_berth_bollards,
    sync_interface_positions,
    sync_yard_grid,
)
from ..services.order_execution import EXCEPTION_BLOCK_NAME
from .base import container_number
from .import_v1 import (
    DEFAULT_SEED,
    DISCHARGE_LIST_LEAD_TIME,
    FIRST_SERIAL,
    LOCATION_NAME,
    MAP_ORIGIN_LATITUDE,
    MAP_ORIGIN_LONGITUDE,
    OWNER_CODE,
    SCENARIO_EPOCH,
    SLOT_FILL_METADATA,
    VESSEL_ETA,
    VISIT_NAME,
    WORK_QUEUE_NAME,
    _coordinate,
    _handoff_edges,
    _line,
    _rectangle,
    _route_edges,
    _seed_equipment_types,
    _seed_site,
    _visit_bollards,
    default_weight_kg,
    release_discharge,
    visit_in_operation,
)

NAME = 'import_100_v1'
DEFAULT_CONTAINERS = 100
SECOND_BLOCK_NAME = 'BLOCK02'

# 5 odd 20' bays x 4 port-side deck rows x 5 deck tiers = 100 distinct ISO 9711
# BBBRRTT vessel slots (no tier 100, all odd 20' bays).
VESSEL_BAYS = (29, 31, 33, 35, 37)
VESSEL_ROWS = (6, 4, 2, 8)
VESSEL_TIERS = (82, 84, 86, 88, 90)
VESSEL_STOW_SLOTS = tuple(
    (bay, row, tier)
    for bay in VESSEL_BAYS
    for row in VESSEL_ROWS
    for tier in VESSEL_TIERS
)
MAX_CONTAINERS = len(VESSEL_STOW_SLOTS)


def _heaviest_at_the_bottom(weights):
    """Order drawn weights so each (bay, row) vessel stack has its heaviest box lowest."""
    ordered = list(weights)
    for bay in VESSEL_BAYS:
        for row in VESSEL_ROWS:
            indexes = [
                index
                for index, slot in enumerate(VESSEL_STOW_SLOTS[:len(ordered)])
                if slot[0] == bay and slot[1] == row
            ]
            if not indexes:
                continue
            indexes.sort(key=lambda index: VESSEL_STOW_SLOTS[index][2])
            for index, weight in zip(indexes, sorted((ordered[i] for i in indexes), reverse=True)):
                ordered[index] = weight
    return ordered


def _seed_yard_block(location, layout, land, road_axis, policy, *, code, x_m):
    block = LayoutAsset.objects.create(
        layout_version=layout,
        code=code,
        name=f'Yard block {code}',
        asset_kind=LayoutAsset.YARD_BLOCK,
        geometry=_rectangle(location, x_m, 172, 90, 30),
        parent=land,
        is_visible=True,
        is_active=True,
    )
    block.metadata = SLOT_FILL_METADATA
    block.save(update_fields=['metadata'])

    anchor = _coordinate(location, x_m, 175)
    grid = StorageGrid.objects.create(
        layout_asset=block,
        name=code,
        grid_kind=StorageGrid.MANUAL,
        max_bays=10,
        max_rows=4,
        max_tier=3,
        longitude=anchor[0],
        latitude=anchor[1],
        heading_deg=0,
        bay_use_heading_axis=False,
        bay_naming=StorageGrid.ODD_NUMBERS,
        row_naming=StorageGrid.NUMBERS,
        bay_spacing_m=0.4,
        row_spacing_m=0.3,
    )
    sync_yard_grid(grid)

    lane = TransferInterface.objects.create(
        asset=block,
        code=f'{code}-TL',
        name=f'{code} truck lane',
        storage_grid=grid,
        axis=road_axis,
        road_axis=road_axis,
        access_policy=policy,
        interface_kind=TransferInterface.VEHICLE_LANE,
        side=TransferInterface.LEFT,
        geometry=_line(location, (x_m, 166), (x_m + 90, 166)),
        capacity=2,
        requires_vehicle_present=True,
    )
    sync_interface_positions(lane, 2)
    _handoff_edges(layout, road_axis, lane, policy)
    return block, grid, lane


def _seed_layout(location, types):
    layout = current_layout(location)
    policy = AccessPolicy.objects.create(
        layout_version=layout, code='TT-ROAD', name='Terminal trucks on roads',
        allow_loaded=True, allow_empty=True,
    )
    policy.allowed_che_types.set([types['TT']])

    def asset(code, name, kind, geometry, parent=None, access_policy=None, heading_deg=0.0):
        return LayoutAsset.objects.create(
            layout_version=layout, code=code, name=name, asset_kind=kind,
            geometry=geometry, parent=parent, access_policy=access_policy,
            heading_deg=heading_deg, is_visible=True, is_active=True,
        )

    terminal = asset('TERMINAL', 'Terminal boundary', LayoutAsset.TERMINAL, _rectangle(location, 0, 0, 400, 300))
    land = asset('LAND', 'Operational land', LayoutAsset.LAND, _rectangle(location, 0, 0, 400, 260), terminal)
    asset('WATER', 'Harbour water', LayoutAsset.WATER, _rectangle(location, 0, 260, 400, 40), terminal)

    road = asset('ROAD-01', 'Main road', LayoutAsset.ROAD, _rectangle(location, 20, 135, 360, 30), land, policy)
    road_axis = LinearAxis.objects.create(
        asset=road, code='ROAD-01.CENTER', name='Main road centerline',
        axis_kind=LinearAxis.ROAD_CENTERLINE,
        points=[_coordinate(location, x, 150) for x in (30, 140, 260, 370)],
        direction=LinearAxis.BOTH, lane_count=2, capacity=4, width_m=14,
        speed_limit_kph=30, access_policy=policy,
    )
    sync_axis_graph(road_axis)

    quay_corners = [_coordinate(location, x, y) for x, y in ((50, 260), (350, 260), (350, 225), (50, 225))]
    quay = asset(
        'QUAY-01', 'Main quay', LayoutAsset.QUAY,
        {'type': 'Polygon', 'coordinates': [[*quay_corners, quay_corners[0]]]}, land, heading_deg=90.0,
    )
    quay_points = quay_corners[:2]
    quay_axis = LinearAxis.objects.create(
        asset=quay, code='QUAY-01.FACE', name='Main quay face',
        axis_kind=LinearAxis.QUAY_FACE, points=quay_points,
        direction=LinearAxis.BOTH, lane_count=1, capacity=1,
    )
    sync_axis_graph(quay_axis)
    berth_length = geographic_distance_m(quay_points[0], quay_points[1])
    berth = BerthSegment.objects.create(
        quay_asset=quay, quay_face_axis=quay_axis, code='BERTH-01', name='Berth 01',
        start_chainage_m=0, end_chainage_m=berth_length,
        water_side=BerthSegment.WATER_LEFT, bollard_direction=BerthSegment.BOLLARDS_FORWARD,
    )
    sync_berth_bollards(berth, bollard_count=13, default_bollard_spacing_m=25)

    block1, grid1, block1_lane = _seed_yard_block(
        location, layout, land, road_axis, policy, code=EXCEPTION_BLOCK_NAME, x_m=100,
    )
    block2, grid2, block2_lane = _seed_yard_block(
        location, layout, land, road_axis, policy, code=SECOND_BLOCK_NAME, x_m=220,
    )

    qc_lane = TransferInterface.objects.create(
        asset=quay, code='QC01-L1', name='QC01 truck lane under the crane',
        axis=quay_axis, road_axis=road_axis, access_policy=policy,
        interface_kind=TransferInterface.VEHICLE_LANE, side=TransferInterface.LEFT,
        geometry=_line(location, (140, 240), (160, 240)),
        capacity=2, requires_vehicle_present=True,
    )
    sync_interface_positions(qc_lane, 2)
    _handoff_edges(layout, road_axis, qc_lane, policy)

    return {
        'layout': layout, 'policy': policy, 'road': road, 'road_axis': road_axis,
        'quay': quay, 'quay_axis': quay_axis, 'berth': berth, 'berth_length': berth_length,
        'block': block1, 'grid': grid1, 'block_lane': block1_lane,
        'block2': block2, 'grid2': grid2, 'block2_lane': block2_lane,
        'qc_lane': qc_lane,
    }


def _seed_ches(location, types, site_layout):
    ches = {}
    for name, code, x_m, y_m, current_asset in [
        ('QC01', 'STS', 150, 250, site_layout['quay']),
        ('TT01', 'TT', 60, 150, site_layout['road']),
        ('TT02', 'TT', 80, 150, site_layout['road']),
        ('TT03', 'TT', 100, 150, site_layout['road']),
        ('TT04', 'TT', 120, 150, site_layout['road']),
        ('RTG01', 'RTG', 110, 185, site_layout['block']),
        ('RTG02', 'RTG', 230, 185, site_layout['block2']),
    ]:
        longitude, latitude = _coordinate(location, x_m, y_m)
        ches[name] = Che.objects.create(
            name=name, equipment_type=types[code], location=location,
            current_asset=current_asset, longitude=longitude, latitude=latitude,
            powered_on=True, working=False, is_available=True, is_dispatched=False,
        )
    CheOperatingScope.objects.create(
        che=ches['QC01'], asset=site_layout['quay'], axis=site_layout['quay_axis'],
        min_chainage_m=25, max_chainage_m=site_layout['berth_length'] - 25, can_reposition=False,
    )
    for name in ('TT01', 'TT02', 'TT03', 'TT04'):
        CheOperatingScope.objects.create(
            che=ches[name], asset=site_layout['road'], axis=site_layout['road_axis'], can_reposition=True,
        )
    CheOperatingScope.objects.create(
        che=ches['RTG01'], asset=site_layout['block'], axis=None,
        bay_start=1, bay_end=10, row_start=1, row_end=4,
    )
    CheOperatingScope.objects.create(
        che=ches['RTG02'], asset=site_layout['block2'], axis=None,
        bay_start=1, bay_end=10, row_start=1, row_end=4,
    )
    return ches


def _seed_discharge(location, types, site_layout, rng, containers, crane=None):
    layout = site_layout['layout']
    iso_type = ISOType.objects.create(iso_type='22G1', length=ISOType.L20, height=ISOType.HNC)
    owner = ContainerOwner.objects.create(name='Terminal Velocity Line', code=OWNER_CODE, is_shippingline=True)
    start_bollard, end_bollard = _visit_bollards(site_layout['berth'])
    visit = CarrierVisit.objects.create(
        name=VISIT_NAME, visit_type=CarrierVisit.VESSEL, status=CarrierVisit.ARRIVED,
        location=location, vessel_name='TV PIONEER', voyage_number='001I',
        carrier='Terminal Velocity Line', berth='BERTH-01', planned_berth=site_layout['berth'],
        berth_start_bollard=start_bollard, berth_end_bollard=end_bollard,
        eta=VESSEL_ETA, ata=SCENARIO_EPOCH, etd=SCENARIO_EPOCH + timedelta(hours=12),
        etd_is_manual=True,
        discharge_list_received_at=VESSEL_ETA - DISCHARGE_LIST_LEAD_TIME,
        moves_in=containers, moves_import=containers, total_moves=containers,
        primary_equipment_type=types['STS'],
    )
    WorkQueue.objects.create(
        name=WORK_QUEUE_NAME, description='QC01 discharge V001', is_active=True, location=location,
        crane=crane, carrier_visit=visit,
    )
    qc_position = site_layout['qc_lane'].positions.order_by('sequence').first().operational_position
    for lane_key in ('block_lane', 'block2_lane'):
        tl_position = site_layout[lane_key].positions.order_by('sequence').first().operational_position
        _route_edges(layout, qc_position, tl_position)

    serials = [FIRST_SERIAL] + [
        serial + 1 if serial >= FIRST_SERIAL else serial
        for serial in rng.sample(range(100000, 999999), containers - 1)
    ]
    weights = [default_weight_kg(iso_type.length, full=True, rng=rng) for _ in range(containers)]
    weights = _heaviest_at_the_bottom(weights)

    container_visits = []
    for index in range(containers):
        unit = ContainerUnit.objects.create(
            container_number=container_number(OWNER_CODE, serials[index]),
            iso_type=iso_type, owner=owner, is_in_terminal=False,
        )
        container_visit = ContainerVisit.objects.create(
            category=ContainerVisit.IMPORT, container_number=unit, ib_carrier=visit,
            location=location, eta=SCENARIO_EPOCH.date(), weight=weights[index],
            status=ContainerVisit.PREADVISED,
            bill_of_lading=f'TVL{VISIT_NAME}{index + 1:03d}',
        )
        bay, row, tier = VESSEL_STOW_SLOTS[index]
        stow = f'{bay:03d}{row:02d}{tier:02d}'
        OperationalPosition.objects.create(
            layout_version=layout, code=f'{VISIT_NAME}.{stow}', name=f'{VISIT_NAME} slot {stow}',
            position_kind=OperationalPosition.VESSEL_SLOT, asset=site_layout['quay'],
            axis=site_layout['quay_axis'],
            latitude=_coordinate(location, 150, 268)[1], longitude=_coordinate(location, 150, 268)[0],
            logical_address={
                'carrier_visit': VISIT_NAME, 'container_visit_id': container_visit.pk,
                'bay': bay, 'row': row, 'tier': tier, 'stow': stow,
            },
        )
        container_visits.append(container_visit)
    return visit, container_visits


@transaction.atomic
def seed(rng=None, containers=DEFAULT_CONTAINERS):
    """Create the import_100_v1 world on empty MiniTOS tables and publish the Site."""
    if not 1 <= int(containers) <= MAX_CONTAINERS:
        raise ValueError(f'import_100_v1 supports 1..{MAX_CONTAINERS} containers.')
    rng = rng or random.Random(DEFAULT_SEED)
    location = Location.objects.create(
        name=LOCATION_NAME, location_type=Location.TL,
        latitude=MAP_ORIGIN_LATITUDE, longitude=MAP_ORIGIN_LONGITUDE,
        map_origin_latitude=MAP_ORIGIN_LATITUDE, map_origin_longitude=MAP_ORIGIN_LONGITUDE,
        map_width_m=400, map_height_m=300, timezone='UTC',
    )
    types = _seed_equipment_types()
    site = _seed_site(location)
    site_layout = _seed_layout(location, types)
    ches = _seed_ches(location, types, site_layout)
    visit, container_visits = _seed_discharge(
        location, types, site_layout, rng, int(containers), crane=ches['QC01'],
    )
    from minitos_core.services.vessel_profiles import seed_vessel_profiles
    seed_vessel_profiles(site, visit)
    publish_layout(site_layout['layout'])
    site.refresh_from_db()
    return {
        'site': site, 'layout': site_layout['layout'], 'visit': visit,
        'container_visits': container_visits, 'ches': ches,
    }


STEPS = {
    'visit-in-operation': visit_in_operation,
    'release-discharge': release_discharge,
}
