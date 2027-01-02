"""TCL-010: simple discharge planning when a vessel visit goes InOperation.

When a vessel visit moves to ``InOperation`` (``CarrierVisit.save()``, so the
transition API, the REST API, the Django admin and the shell all trigger it),
MiniTOS creates one PLANNED discharge order per container still on the vessel:

    1 HANDLE  STS  vessel slot      -> QC lane position     (hand-off H1)
    2 MOVE    TT   QC lane position -> block lane position  (hand-off H2, road edges)
    3 HANDLE  RTG  block lane       -> random free yard slot

This is the shape the TCL-011 hand-off design (sec. 2) and OES dispatch expect:
legs 1-2 end on lane positions with no inventory (stack) position, so OES treats
them as hand-off boundaries (``dispatch.is_handoff_boundary``); only leg 3 ends
on a yard slot (``destination_inventory_position_id`` set in the release
payload).

BL-34a (D-079): containers are planned, and get rising priorities, in
discharge sequence by vessel slot (``vessel_slot_discharge_key``): deck before
hold, top tier first, within a tier the row nearest the quay first. Release
and OES dispatch take the lowest priority first, so they follow it too.

Idempotent: a container that already has a live discharge (MOVE_IN) order is
adopted, not planned again. Since TCL-010b the import_v1 seed creates no
orders, so on the demo path every order is created here ("1 created, 0
adopted"); adoption covers reruns.

The yard slot is a random free slot of BLOCK01 (the block served by the
block lane), drawn from a seeded ``random.Random`` (D-016: the same scenario
seed and visit give the same slots on a rerun). TCL-012 fills ground (tier 1)
first, then stacks on higher tiers up to ``StorageGrid.max_tier`` without
floating containers. TCL-012 owns the block choice, what "free" means, the
stacking order and the seed: see ``services.yard_planning``. Tests can pass
their own ``rng``.
"""

import itertools
import logging
import random

from django.core.exceptions import ValidationError
from django.db import models, transaction

from minitos_core.models import (
    CarrierVisit,
    ContainerVisit,
    EquipmentType,
    OperationalPosition,
    Order,
    OrderLeg,
    OrderLegRouteEdge,
    OrderRoutePlan,
    TransferInterface,
    WorkQueue,
)
from minitos_core.services import yard_planning
from minitos_core.services.routing import _endpoint_node, _shortest_path

logger = logging.getLogger(__name__)

# Container visits that are still on the vessel and so need a discharge move.
DISCHARGE_CATEGORIES = (ContainerVisit.IMPORT, ContainerVisit.TRANSSHIPMENT)
ON_VESSEL_STATUSES = (ContainerVisit.PREADVISED, ContainerVisit.ARRIVED, ContainerVisit.ON_VESSEL)
# An existing order in one of these states is not adopted (it is over or dead).
NOT_ADOPTABLE_ORDER_STATUSES = (Order.CANCELLED, Order.FAILED)
PLAN_REASON = 'TCL-010 discharge planning at InOperation (QC -> TT -> RTG hand-off chain)'
FIRST_PRIORITY = 10

CODE_NO_LAYOUT = 'discharge_no_layout'
CODE_NO_QC_LANE = 'discharge_no_qc_lane'
CODE_NO_BLOCK_LANE = 'discharge_no_block_lane'
CODE_NO_EQUIPMENT_TYPE = 'discharge_no_equipment_type'
CODE_NO_WORK_QUEUE = 'discharge_no_work_queue'
CODE_NO_FREE_SLOT = 'discharge_no_free_slot'
CODE_NO_ROUTE = 'discharge_no_route'


class DischargePlanningError(ValidationError):
    """Discharge planning cannot run. Keyed on ``status`` so the admin form
    shows it next to the status field; ``planning_code`` is one of CODE_*."""

    def __init__(self, message, code):
        self.planning_code = code
        self.planning_message = message
        super().__init__({'status': ValidationError(message, code=code)})


def default_rng(visit):
    """Seeded RNG for the yard slot draw (D-016): TCL-012 seeds it from the
    scenario seed plus the visit id (TL decision on PR #34)."""
    return yard_planning.slot_rng(visit)


# BL-34a (D-079): default discharge sequence for the demo (configurable in a
# real TOS, post-MVP). ISO 9711 vessel slots are BBBRRTT: hold tiers are
# 02, 04, ... from the tank top; deck tiers start at 72 or 82. Rows are 00 on
# the centre line, even rows (02, 04, ...) outwards to port, odd rows
# (01, 03, ...) outwards to starboard.
DECK_FIRST_TIER = 50
SIDE_PORT = 'port'
SIDE_STARBOARD = 'starboard'
# BL-34a assumed port side alongside because the model had no berthing side.
# S1b added ``CarrierVisit.side_alongside``; planning and the priority
# recalculation now use the visit's side (SME PR #232 point 13). Port
# alongside, and an unknown side (null or empty), keep the port order.
DEFAULT_SIDE_ALONGSIDE = SIDE_PORT


def row_distance_from_quay(row, side_alongside=DEFAULT_SIDE_ALONGSIDE):
    """Rank of ISO 9711 vessel ``row`` by distance from the quay: 0 is the row
    nearest the quay, higher is farther out.

    With the vessel port side alongside, the outermost port row (the highest
    even row) is nearest the quay, then the even rows inwards to 02, then the
    centre row 00, then the odd rows outwards to starboard (01, 03, ...).
    Starboard side alongside is the mirror image. Ranks can be negative; only
    their order matters."""
    row = int(row)
    # Signed athwartship offset from the centre line, positive to port.
    if row == 0:
        offset = 0
    elif row % 2 == 0:
        offset = row // 2
    else:
        offset = -((row + 1) // 2)
    return -offset if side_alongside == SIDE_PORT else offset


def visit_side_alongside(visit):
    """Berthing side for discharge ordering of ``visit``.

    ``starboard`` only when the visit is recorded starboard alongside; port,
    unknown (null or empty) or any other value keeps the port order, which is
    the behaviour before the side was passed (SME PR #232 point 13)."""
    if getattr(visit, 'side_alongside', None) == SIDE_STARBOARD:
        return SIDE_STARBOARD
    return DEFAULT_SIDE_ALONGSIDE


def warn_if_side_defaults_to_port(visit):
    """TL PR #242 n-1: log once per planning call when the visit's berthing
    side is missing (null or empty) or invalid, so planning falls back to port.

    The fallback itself stays, for compatibility. A visit recorded in a
    published snapshot can no longer have its side filled in, so the warning
    is the only hint that the port order was assumed."""
    side = getattr(visit, 'side_alongside', None)
    if side in (SIDE_PORT, SIDE_STARBOARD):
        return
    name = getattr(visit, 'name', None) or getattr(visit, 'pk', '?')
    if side in (None, ''):
        logger.warning(
            'Visit %s has no berthing side; discharge planning defaults to port alongside.', name,
        )
    else:
        logger.warning(
            'Visit %s has an invalid berthing side %r; discharge planning defaults to port alongside.',
            name, side,
        )


def is_deck_tier(tier):
    """ISO 9711: deck tiers are numbered from 72/82 up, hold tiers from 02."""
    return int(tier) >= DECK_FIRST_TIER


def _slot_address(slot):
    """``logical_address`` as a dict, or ``{}`` if it is missing or not a dict
    (a list would otherwise raise on ``.get``)."""
    address = getattr(slot, 'logical_address', None)
    return address if isinstance(address, dict) else {}


def _slot_bay_row_tier(slot):
    """(bay, row, tier) of a vessel slot, from its logical address (the
    ``bay``/``row``/``tier`` keys, or the BBBRRTT ``stow`` string); None for a
    placeholder slot with no stowage."""
    if slot is None:
        return None
    address = _slot_address(slot)
    try:
        if all(address.get(key) is not None for key in ('bay', 'row', 'tier')):
            return int(address['bay']), int(address['row']), int(address['tier'])
        stow = str(address.get('stow') or '')
        if len(stow) in (6, 7) and stow.isdigit():
            return int(stow[:-4]), int(stow[-4:-2]), int(stow[-2:])
    except (TypeError, ValueError):
        _warn_unreadable_stowage(slot, address)
        return None
    if address.get('stow') or any(address.get(key) is not None for key in ('bay', 'row', 'tier')):
        _warn_unreadable_stowage(slot, address)
    return None


def _warn_unreadable_stowage(slot, address):
    logger.warning(
        'Vessel slot %s has unreadable stowage %r; sorting it last (BL-34a).',
        getattr(slot, 'code', None), address,
    )


def vessel_slot_discharge_key(slot, side_alongside=DEFAULT_SIDE_ALONGSIDE):
    """Sort key for the discharge sequence of a vessel slot (BL-34a, D-079):

    1. deck before hold;
    2. top tier first (tier descending), so a tier is cleared before the one
       below it;
    3. within a tier, the row nearest the quay first, then the next row out
       (``row_distance_from_quay``);
    4. bay ascending as a stable tie-break.

    A slot with no stowage (placeholder) sorts after every real slot."""
    bay_row_tier = _slot_bay_row_tier(slot)
    if bay_row_tier is None:
        return (1,)
    bay, row, tier = bay_row_tier
    return (0, 0 if is_deck_tier(tier) else 1, -tier, row_distance_from_quay(row, side_alongside), bay)


def _preferred_vessel_slot(slots):
    """One vessel slot from ``slots``, preferring a row with real stowage
    (``_slot_bay_row_tier``). Used by both the discharge sort and the order
    origin (BL-66b S2).

    Among equals the lowest slot ``code`` wins (BL-66c): a readable, stable
    rule that does not depend on insertion order. ``code`` is unique per
    layout version; pk only breaks a tie across layout versions.
    """
    slots = list(slots)
    if not slots:
        return None
    with_stowage = [slot for slot in slots if _slot_bay_row_tier(slot) is not None]
    return min(with_stowage or slots, key=lambda slot: (slot.code or '', slot.pk))


def _vessel_slots_for_ids(layout, container_visit_ids):
    """Preferred vessel slot per container-visit pk on ``layout``."""
    if layout is None or not container_visit_ids:
        return {}
    slots = OperationalPosition.objects.filter(
        layout_version=layout, position_kind=OperationalPosition.VESSEL_SLOT,
        logical_address__container_visit_id__in=list(container_visit_ids),
    ).order_by('code', 'pk')
    grouped = {}
    for slot in slots:
        grouped.setdefault(_slot_address(slot).get('container_visit_id'), []).append(slot)
    return {pk: _preferred_vessel_slot(group) for pk, group in grouped.items()}


def _vessel_slots_by_container(visit, container_visits):
    """Vessel slot (OperationalPosition) per container visit pk, from the
    terminal's current layout (the same slot ``_vessel_slot`` will use)."""
    layout = visit.location.layout_versions.filter(is_current=True).first() if visit.location_id else None
    return _vessel_slots_for_ids(layout, [cv.pk for cv in container_visits])


def discharge_container_visits(visit):
    """Container visits still on ``visit``, as a list in discharge sequence
    (``vessel_slot_discharge_key``, BL-34a / D-079); pk breaks ties. Planning
    gives priorities in this order, so release and OES dispatch (both by
    priority) follow it too."""
    container_visits = list(ContainerVisit.objects.filter(
        ib_carrier=visit, category__in=DISCHARGE_CATEGORIES, status__in=ON_VESSEL_STATUSES,
    ).select_related('container_number__iso_type').order_by('pk'))
    slots = _vessel_slots_by_container(visit, container_visits)
    side = visit_side_alongside(visit)
    return sorted(
        container_visits,
        key=lambda cv: (vessel_slot_discharge_key(slots.get(cv.pk), side), cv.pk),
    )


def existing_discharge_order(container_visit):
    return Order.objects.filter(
        container_number=container_visit, order_type=Order.MOVE_IN,
    ).exclude(status__in=NOT_ADOPTABLE_ORDER_STATUSES).order_by('pk').first()


def _fail(visit, code, text):
    raise DischargePlanningError(
        f'Visit {visit.name} cannot go to InOperation: {text} (TCL-010 discharge planning).', code,
    )


def _layout(visit):
    layout = visit.location.layout_versions.filter(is_current=True).first() if visit.location_id else None
    if layout is None:
        _fail(visit, CODE_NO_LAYOUT, 'the terminal has no current layout')
    return layout


def _first_lane_position(interface):
    slot = interface.positions.order_by('sequence').select_related('operational_position').first()
    return getattr(slot, 'operational_position', None) if slot else None


def _qc_lane(visit, layout):
    lanes = TransferInterface.objects.filter(
        asset__layout_version=layout, interface_kind=TransferInterface.VEHICLE_LANE,
        storage_grid__isnull=True,
    ).order_by('code')
    berth = visit.planned_berth
    preferred = lanes.filter(asset=berth.quay_asset) if berth is not None else lanes.none()
    for interface in list(preferred) + [lane for lane in lanes if lane.asset.asset_kind == 'quay']:
        position = _first_lane_position(interface)
        if position is not None:
            return interface, position
    _fail(visit, CODE_NO_QC_LANE, 'no truck lane under a quay crane in the current layout')


def _block_lanes(visit, layout):
    """Yard block truck lanes in ``layout`` with a usable lane position.

    Returns one ``(interface, position)`` per distinct ``StorageGrid``, ordered
    by ``storage_grid.name`` then ``interface.code``. Raises
    ``discharge_no_block_lane`` when none exist.

    Which path planning takes depends on how many lanes this returns (TL m-1
    on #176):

    * Exactly one usable block lane: the unchanged single-block path, which
      keeps TCL-012.
    * Two or more usable block lanes: POL-16 Y3 dynamic spreading across those
      blocks. This is keyed on the layout, not on the scenario name, so any
      current layout with two or more usable block lanes (including one edited
      in the layout editor) spreads. ``import_v1`` seeds one block, so it is
      unaffected.

    TCL-012 and BLOCK01: when the layout has a BLOCK01 lane, BLOCK01 must be
    usable. If BLOCK01 has a lane but no usable lane position, planning fails
    with ``discharge_no_block_lane`` instead of silently spilling into another
    block (as ``prefer_import_block`` did). When BLOCK01 is usable and another
    block also has a usable lane, Y3 spreading applies, so a full BLOCK01 then
    overflows to the other block (by design of Y3).
    """
    lanes = TransferInterface.objects.filter(
        asset__layout_version=layout, interface_kind=TransferInterface.VEHICLE_LANE,
        storage_grid__isnull=False,
    ).select_related('storage_grid', 'storage_grid__layout_asset').order_by(
        'storage_grid__name', 'code',
    )
    lanes = list(lanes)
    # TCL-012: when the layout has a BLOCK01 lane, BLOCK01 must be usable.
    import_lanes = [
        lane for lane in lanes if lane.storage_grid.name == yard_planning.IMPORT_BLOCK_NAME
    ]
    selected = []
    seen_grids = set()
    for interface in lanes:
        if interface.storage_grid_id in seen_grids:
            continue
        position = _first_lane_position(interface)
        if position is not None:
            seen_grids.add(interface.storage_grid_id)
            selected.append((interface, position))
    if import_lanes:
        import_usable = any(
            item[0].storage_grid.name == yard_planning.IMPORT_BLOCK_NAME for item in selected
        )
        if not import_usable:
            # BLOCK01 has a lane but no usable position: no silent spill.
            _fail(visit, CODE_NO_BLOCK_LANE, 'no yard block truck lane in the current layout')
    if not selected:
        _fail(visit, CODE_NO_BLOCK_LANE, 'no yard block truck lane in the current layout')
    return selected


def _routable_block_lanes(visit, layout, qc_position, block_lanes):
    """Keep the block lanes a truck can reach by road from the QC lane.

    Returns ``(routable_lanes, road_by_grid_id)``. Raises the first
    ``discharge_no_route`` error when no block lane is reachable. Shared by
    ``plan_visit_discharge`` and ``check_discharge_plannable`` so the pre-check
    and real planning see the same blocks (TL n-2 on #176).
    """
    routable_lanes = []
    road_by_grid = {}
    first_route_error = None
    for interface, tl_position in block_lanes:
        try:
            road_by_grid[interface.storage_grid_id] = _road_edges(
                visit, layout, qc_position, tl_position,
            )
            routable_lanes.append((interface, tl_position))
        except DischargePlanningError as exc:
            if first_route_error is None:
                first_route_error = exc
    if not routable_lanes:
        raise first_route_error
    return routable_lanes, road_by_grid


def _plan_multi_block_slots(visit, block_lanes, free_by_grid, pending, rng):
    """POL-16 Y3 dynamic spreading across 2+ yard blocks."""
    entries = []
    total_free = 0
    for interface, tl_position in block_lanes:
        grid = interface.storage_grid
        free = free_by_grid.get(grid.pk, [])
        total_free += len(free)
        pile_ids = list(grid.piles.values_list('pk', flat=True))
        held_keys = yard_planning.held_slot_keys(pile_ids) if pile_ids else set()
        fill_key = yard_planning.slot_fill_key(grid.layout_asset.metadata)
        entries.append((interface, tl_position, grid, free, held_keys, fill_key))
    if total_free < len(pending):
        block_names = ', '.join(interface.storage_grid.name for interface, _ in block_lanes)
        _fail(
            visit, CODE_NO_FREE_SLOT,
            f'{len(pending)} container(s) need a yard slot but blocks {block_names} have {total_free} free slot(s)',
        )
    try:
        return yard_planning.choose_slots_across_blocks(entries, pending, rng)
    except ValueError as exc:
        available = getattr(exc, 'available', 0)
        block_names = ', '.join(interface.storage_grid.name for interface, _ in block_lanes)
        if getattr(exc, 'size_mismatch', False):
            detail = f' that fit the container sizes ({exc})'
        elif available < total_free:
            detail = ' reachable without a floating stack'
        else:
            detail = ''
        _fail(
            visit, CODE_NO_FREE_SLOT,
            f'{len(pending)} container(s) need a yard slot but blocks {block_names} have {available} free slot(s){detail}',
        )


def _equipment_types(visit):
    types = {}
    for code in (EquipmentType.STS, EquipmentType.TT, EquipmentType.RTG):
        equipment_type = EquipmentType.objects.filter(equipment_type=code).order_by('pk').first()
        if equipment_type is None:
            _fail(visit, CODE_NO_EQUIPMENT_TYPE, f'no {code} equipment type')
        types[code] = equipment_type
    return types


def _work_queue(visit):
    """The work queue the visit's discharge orders go into.

    D-098 (POL-11): a queue belongs to one crane and one vessel visit, so the
    visit's own active queue is used (the first by crane name, then queue
    name; a stowage import that assigns bays to cranes, POL-16, will pick the
    queue of the crane that works each container's bay). A visit that has no
    queue of its own (a terminal set up before D-098) falls back to the first
    active queue at the terminal that is not linked to another visit. A visit
    whose queues are all inactive is refused; it does not borrow another
    visit's queue.
    """
    own = WorkQueue.objects.filter(carrier_visit=visit)
    if own.exists():
        queue = own.filter(is_active=True).order_by(
            models.F('crane__name').asc(nulls_last=True), 'name',
        ).first()
        if queue is None:
            _fail(visit, CODE_NO_WORK_QUEUE, f'no active work queue for {visit.name}')
        return queue
    queue = WorkQueue.objects.filter(
        location=visit.location, is_active=True, carrier_visit__isnull=True,
    ).order_by('name').first()
    if queue is None:
        _fail(visit, CODE_NO_WORK_QUEUE, f'no active work queue at {visit.location}')
    return queue


def free_yard_slots(grid):
    """Unheld yard slots of ``grid`` that a plan can still reserve (TCL-012
    definition in ``services.yard_planning``; stacking order is applied by
    ``choose_slots``)."""
    return yard_planning.free_yard_slots(grid)


def _vessel_slot(visit, layout, qc_interface, qc_position, container_visit):
    """The container's vessel slot.

    Looks up the real BBBRRTT vessel slot already in the layout for this
    container (``logical_address.container_visit_id``), as seeded by
    import_v1 or a future stowage import. Only if none exists does it
    fall back to a placeholder at the QC lane with ``stow: None``.
    """
    slot = _vessel_slots_for_ids(layout, [container_visit.pk]).get(container_visit.pk)
    if slot is not None:
        return slot
    code = f'{visit.name}.CV{container_visit.pk}'
    slot, _ = OperationalPosition.objects.get_or_create(
        layout_version=layout, code=code,
        defaults={
            'name': f'{visit.name} slot for {container_visit.container_number_id}',
            'position_kind': OperationalPosition.VESSEL_SLOT,
            'asset': qc_interface.asset, 'axis': qc_interface.axis,
            'latitude': qc_position.latitude, 'longitude': qc_position.longitude,
            'logical_address': {
                'carrier_visit': visit.name, 'container_visit_id': container_visit.pk,
                'stow': None,
            },
        },
    )
    return slot


def _road_edges(visit, layout, start, end):
    try:
        edges = _shortest_path(layout, _endpoint_node(start), _endpoint_node(end))
    except ValidationError as exc:
        _fail(visit, CODE_NO_ROUTE, f'no road route from {start.code} to {end.code}: {"; ".join(exc.messages)}')
    if not edges:
        _fail(visit, CODE_NO_ROUTE, f'no road route from {start.code} to {end.code}')
    return list(edges)


class PlannedDischarge:
    __slots__ = ('container_visit', 'created', 'order')

    def __init__(self, container_visit, order, created):
        self.container_visit = container_visit
        self.order = order
        self.created = created

    def __repr__(self):
        verb = 'created' if self.created else 'adopted'
        return f'<PlannedDischarge {self.container_visit.container_number_id} order {self.order.pk} {verb}>'


EXPECTED_LEG_SHAPE = (
    (1, OrderLeg.HANDLE, EquipmentType.STS),
    (2, OrderLeg.MOVE, EquipmentType.TT),
    (3, OrderLeg.HANDLE, EquipmentType.RTG),
)


def leg_plan_differences(order):
    """How ``order``'s legs differ from the 3-leg STS -> TT -> RTG plan, as a
    list of short strings (empty if it matches). Checks sequence, kind and
    equipment type, and the hand-off chain: each leg starts where the previous
    one ended, leg 1 starts at the order's origin, leg 3 ends at its target."""
    legs = list(order.order_legs.select_related('equipment_type').order_by('sequence'))
    diffs = []
    actual = [(leg.sequence, leg.leg_kind, getattr(leg.equipment_type, 'equipment_type', None)) for leg in legs]
    if actual != list(EXPECTED_LEG_SHAPE):
        diffs.append(f'legs {actual} != expected {list(EXPECTED_LEG_SHAPE)}')
    for previous, leg in itertools.pairwise(legs):
        if previous.end_position_id != leg.start_position_id:
            diffs.append(f'leg {leg.sequence} starts at {leg.start_position_id}, '
                         f'leg {previous.sequence} ends at {previous.end_position_id}')
    if legs and legs[0].start_position_id != order.from_position_id:
        diffs.append(f'leg 1 starts at {legs[0].start_position_id}, order from {order.from_position_id}')
    if legs and legs[-1].end_position_id != order.to_position_id:
        diffs.append(f'last leg ends at {legs[-1].end_position_id}, order to {order.to_position_id}')
    return diffs


def _warn_if_not_planned_shape(container_visit, order):
    diffs = leg_plan_differences(order)
    if diffs:
        logger.warning(
            'TCL-010 adopting order %s for container %s unchanged, but its legs do not match '
            'the 3-leg discharge plan: %s', order.pk, container_visit.container_number_id, '; '.join(diffs),
        )


def check_discharge_plannable(visit):
    """Raise DischargePlanningError if planning would fail; plan nothing.

    Called from CarrierVisit.clean() so the admin form refuses InOperation with
    a field error instead of failing inside save().
    """
    pending = [cv for cv in discharge_container_visits(visit) if existing_discharge_order(cv) is None]
    if not pending:
        return
    layout = _layout(visit)
    _, qc_position = _qc_lane(visit, layout)
    block_lanes = _block_lanes(visit, layout)
    _equipment_types(visit)
    _work_queue(visit)
    if len(block_lanes) == 1:
        block_interface, _ = block_lanes[0]
        grid = block_interface.storage_grid
        free = list(free_yard_slots(grid))
        if len(free) < len(pending):
            _no_free_slot(visit, grid, len(pending), len(free))
        # Same reachability rule as the real draw (TL N1 / BE S-1 on #38); the
        # RNG does not change how many slots are reachable, only which.
        _choose_slots(visit, grid, free, pending, random.Random(0))
        return
    # Same road-route filter as plan_visit_discharge (TL n-2 on #176).
    block_lanes, _ = _routable_block_lanes(visit, layout, qc_position, block_lanes)
    grids = [interface.storage_grid for interface, _ in block_lanes]
    free_by_grid = {}
    for slot in yard_planning.free_yard_slots_for_grids(grids):
        free_by_grid.setdefault(slot.pile.storage_grid_id, []).append(slot)
    _plan_multi_block_slots(visit, block_lanes, free_by_grid, pending, random.Random(0))


def _no_free_slot(visit, grid, needed, free, detail=''):
    _fail(
        visit, CODE_NO_FREE_SLOT,
        f'{needed} container(s) need a yard slot but block {grid.name} has {free} free slot(s){detail}',
    )


def _choose_slots(visit, grid, free, pending, rng):
    """``yard_planning.choose_slots`` for the ``pending`` container visits (each
    slot fits its container's length by the bay rule), with a shortage (e.g. a
    gappy grid where stacking leaves fewer slots reachable than are free, or no
    free slot of a compatible bay) mapped to ``discharge_no_free_slot`` instead
    of leaking a ValueError (500)."""
    needed = len(pending)
    try:
        # D-115 PR2: an opt-in compact fill, configured on the block asset's
        # metadata (off: the seeded random draw, as before).
        fill_key = yard_planning.slot_fill_key(grid.layout_asset.metadata)
        return yard_planning.choose_slots(free, needed, rng, containers=pending, fill_key=fill_key)
    except ValueError as exc:
        available = getattr(exc, 'available', 0)
        if getattr(exc, 'size_mismatch', False):
            detail = f' that fit the container sizes ({exc})'
        elif available < len(free):
            detail = ' reachable without a floating stack'
        else:
            detail = ''
        _no_free_slot(visit, grid, needed, available, detail=detail)


# Live orders whose priority can still change on a re-plan. RELEASED and
# IN_PROGRESS have already been sent to OES, so they keep the priority they
# were released with.
REPLANABLE_ORDER_STATUSES = (Order.DRAFT, Order.PLANNED)
# Adopted / still-active orders of the visit, including ones already released.
LIVE_ORDER_STATUSES = REPLANABLE_ORDER_STATUSES + (Order.RELEASED, Order.IN_PROGRESS)


def _recompute_live_priorities(visit):
    """Set PLANNED/DRAFT discharge-order priorities from the stowage sequence
    (``vessel_slot_discharge_key``). BL-66b S1: a re-plan used to append, so
    a cancelled top box went after the boxes under it.

    RELEASED and IN_PROGRESS keep their priority (OES already has it) but
    still take a place in the sequence, so a new order is numbered around
    them. CANCELLED, FAILED and COMPLETE are ignored.
    """
    orders = list(
        Order.objects.filter(
            container_number__ib_carrier=visit, order_type=Order.MOVE_IN,
            status__in=LIVE_ORDER_STATUSES,
        ).select_related('from_position', 'container_number')
    )
    side = visit_side_alongside(visit)
    orders.sort(key=lambda order: (
        vessel_slot_discharge_key(order.from_position, side),
        order.container_number_id or 0,
        order.pk,
    ))
    for index, order in enumerate(orders):
        if order.status not in REPLANABLE_ORDER_STATUSES:
            continue
        priority = min(FIRST_PRIORITY + index, 999)
        if order.priority != priority:
            order.priority = priority
            order.save(update_fields=['priority'])


def _lock_orders_then_visit(visit):
    """Lock the visit's existing discharge orders (by pk), then the visit row.

    #168 m-1: release_order locks Order before CarrierVisit (D-127, #168), so
    planning takes the same order: Order (by pk) -> CarrierVisit. Locking the
    visit first and only later updating existing PLANNED orders in
    _recompute_live_priorities inverted that order and could deadlock (ABBA)
    with a concurrent release on PostgreSQL.

    Orders committed by a concurrent planner while this one waits are not in
    the first snapshot. If, once the visit is locked, an order of the visit
    exists that was not locked, the locks taken here are released (savepoint
    rollback) and the snapshot is retried, so no Order row is ever locked
    after the CarrierVisit row. Rows this transaction itself inserted are not
    visible to others, and rows a concurrent planner inserted are only
    visible after it committed and released its locks.
    """
    while True:
        sid = transaction.savepoint()
        order_ids = set(
            Order.objects.filter(
                container_number__ib_carrier_id=visit.pk, order_type=Order.MOVE_IN,
            ).values_list('pk', flat=True)
        )
        # One row at a time in pk order, so the lock order is deterministic.
        for pk in sorted(order_ids):
            list(Order.objects.select_for_update().filter(pk=pk).values_list('pk', flat=True))
        locked_visit = CarrierVisit.objects.select_for_update().get(pk=visit.pk)
        current_ids = set(
            Order.objects.filter(
                container_number__ib_carrier_id=locked_visit.pk, order_type=Order.MOVE_IN,
            ).values_list('pk', flat=True)
        )
        if current_ids <= order_ids:
            transaction.savepoint_commit(sid)
            return locked_visit
        # A concurrent planner committed new orders while we waited. Drop the
        # locks taken since the savepoint and lock the larger set first.
        transaction.savepoint_rollback(sid)


@transaction.atomic
def plan_visit_discharge(visit, rng=None):
    """Create (or adopt) the discharge order of every container on ``visit``.

    Returns a list of PlannedDischarge, one per discharge container, in
    discharge sequence (BL-34a: ``vessel_slot_discharge_key``). New and still-
    PLANNED orders get priorities recomputed in that sequence (BL-66b S1), so
    a cancelled top box that is planned again stays first, rather than being
    appended after the boxes under it. Raises DischargePlanningError (nothing is written)
    if any container cannot be planned.
    """
    visit = _lock_orders_then_visit(visit)
    warn_if_side_defaults_to_port(visit)
    containers = list(discharge_container_visits(visit))
    results = []
    pending = []
    for container_visit in containers:
        order = existing_discharge_order(container_visit)
        if order is not None:
            # Adopt unchanged (no re-planning in S2, TL decision on PR #34).
            _warn_if_not_planned_shape(container_visit, order)
            results.append(PlannedDischarge(container_visit, order, created=False))
        else:
            pending.append(container_visit)
    if not pending:
        return results

    layout = _layout(visit)
    qc_interface, qc_position = _qc_lane(visit, layout)
    block_lanes = _block_lanes(visit, layout)
    types = _equipment_types(visit)
    work_queue = _work_queue(visit)
    rng = rng or default_rng(visit)

    if len(block_lanes) == 1:
        block_interface, tl_position = block_lanes[0]
        grid = block_interface.storage_grid
        free = list(free_yard_slots(grid).select_for_update(of=('self',)))
        if len(free) < len(pending):
            _no_free_slot(visit, grid, len(pending), len(free))
        slots = _choose_slots(visit, grid, free, pending, rng)
        road = _road_edges(visit, layout, qc_position, tl_position)
        assignments = [(block_interface, tl_position, slot, road) for slot in slots]
    else:
        grids = [interface.storage_grid for interface, _ in block_lanes]
        # Lock free slots across all eligible blocks in deterministic pk order
        # to avoid cross-block lock-order deadlocks on PostgreSQL.
        locked_free = list(
            yard_planning.free_yard_slots_for_grids(grids).select_for_update(of=('self',))
        )
        free_by_grid = {}
        for slot in locked_free:
            free_by_grid.setdefault(slot.pile.storage_grid_id, []).append(slot)
        routable_lanes, road_by_grid = _routable_block_lanes(
            visit, layout, qc_position, block_lanes,
        )
        chosen = _plan_multi_block_slots(visit, routable_lanes, free_by_grid, pending, rng)
        assignments = [
            (interface, tl_position, slot, road_by_grid[interface.storage_grid_id])
            for interface, tl_position, slot in chosen
        ]

    next_priority = FIRST_PRIORITY + Order.objects.filter(
        container_number__ib_carrier=visit, order_type=Order.MOVE_IN,
    ).count()
    created = {}
    for index, container_visit in enumerate(pending):
        _block_interface, tl_position, slot, road = assignments[index]
        yard_position = slot.operational_position
        vessel_slot = _vessel_slot(visit, layout, qc_interface, qc_position, container_visit)
        order = Order.objects.create(
            order_type=Order.MOVE_IN, status=Order.DRAFT, priority=min(next_priority + index, 999),
            container_number=container_visit, work_queue=work_queue,
            from_position=vessel_slot, to_position=yard_position,
        )
        plan = OrderRoutePlan.objects.create(
            order=order, layout_version=layout, version=1, status=OrderRoutePlan.ACTIVE,
            reason=PLAN_REASON, cost=sum(float(edge.base_cost or 0.0) for edge in road),
        )
        legs = [
            (OrderLeg.HANDLE, types[EquipmentType.STS], vessel_slot, qc_position, []),
            (OrderLeg.MOVE, types[EquipmentType.TT], qc_position, tl_position, road),
            (OrderLeg.HANDLE, types[EquipmentType.RTG], tl_position, yard_position, []),
        ]
        for sequence, (kind, equipment_type, start, end, edges) in enumerate(legs, start=1):
            leg = OrderLeg.objects.create(
                order=order, route_plan=plan, sequence=sequence, leg_kind=kind,
                equipment_type=equipment_type, start_position=start, end_position=end,
                distance=sum(float(edge.distance_m or 0.0) for edge in edges),
            )
            OrderLegRouteEdge.objects.bulk_create([
                OrderLegRouteEdge(order_leg=leg, route_edge=edge, sequence=edge_sequence)
                for edge_sequence, edge in enumerate(edges, start=1)
            ])
        slot.is_reserved = True
        slot.save(update_fields=['is_reserved'])
        order.status = Order.PLANNED
        order.save(update_fields=['status'])
        created[container_visit.pk] = order

    # BL-66b S1: number every live PLANNED/DRAFT order by stowage, including
    # the ones just created and any still-PLANNED neighbours. The first-pass
    # next_priority + index above would append after cancelled rows.
    _recompute_live_priorities(visit)
    for order in created.values():
        order.refresh_from_db(fields=['priority'])
    for result in results:
        result.order.refresh_from_db(fields=['priority'])

    by_container = {result.container_visit.pk: result for result in results}
    ordered = []
    for container_visit in containers:
        if container_visit.pk in created:
            ordered.append(PlannedDischarge(container_visit, created[container_visit.pk], created=True))
        else:
            ordered.append(by_container[container_visit.pk])
    return ordered
