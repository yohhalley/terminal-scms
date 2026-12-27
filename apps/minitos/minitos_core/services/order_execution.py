import logging
import uuid

from django.core.exceptions import ValidationError
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from minitos_core.models import (
    Che,
    ContainerVisit,
    EquipmentType,
    ExceptionReason,
    IntegrationOutbox,
    Order,
    OrderLeg,
    OrderRoutePlan,
    Position,
)
from minitos_core.services import skip_events, visit_completion
from minitos_core.services.status_events import current_context, queue_discharged_milestone
from minitos_core.services.layout import resolved_interface_point
from minitos_core.services.reset_epoch import stamp as stamp_reset_epoch
from minitos_core.services.site_sync import ensure_site_for_location
from minitos_core.services.yard_planning import (
    CLOSED_ORDER_STATUSES,
    release_reserved_slot,
    reserved_slot_for_order,
)


EXECUTION_EVENTS = {
    'order_started',
    'leg_dispatched',
    'leg_started',
    'container_picked_up',
    'container_dropped',
    'leg_completed',
    'leg_failed',
    'leg_blocked',
    'order_failed',
    'order_cancelled',
    'container_transferred',
    'handoff_exception',
    'leg_exception',
    # D-056 BE-2: OES derives one per SkipId (design note v0.3, section 3.3).
    'step_skipped',
}

logger = logging.getLogger(__name__)

QUAY_CRANE_TYPES = {'STS', 'QC'}
VESSEL_SOURCE = 'VESSEL'
EXCEPTION_BLOCK_NAME = 'BLOCK01'


# D-017 (Yael, 2026-10-27; closes A-1): a TT no-show completes the order *by
# exception*; the visit carries the exception reason (ExceptionReason) and detail.
NO_SHOW_ORDER_STATUS = Order.COMPLETE

# D-049 (Yael, 2026-11-15): once the box is on a truck, a cancel is refused and
# the order completes as planned. D-047's release on cancel applies only
# before the TT pickup.
CANCEL_REFUSED_IN_TRANSIT = 'cancel_refused_in_transit'

# D-047 / D-056 v0.3 (BE-3): events that end the order before the drop and so
# may free the reserved slot (if the box has not left the quay crane).
SLOT_RELEASING_EVENTS = frozenset(
    {'order_cancelled', 'handoff_exception', 'order_failed', 'leg_failed'}
)


def _check_container_identity(order, details):
    """QA/TL: an event naming a different container than the order is rejected."""
    visit_id = details.get('container_visit_id')
    number = details.get('container_number')
    if visit_id is None and not number:
        return
    expected_visit = order.container_number_id
    expected_number = (
        order.container_number.container_number_id if order.container_number_id else None
    )
    if visit_id is not None and (expected_visit is None or int(visit_id) != expected_visit):
        raise ValidationError(
            f'container_number_mismatch: event container_visit_id {visit_id} '
            f'does not match order container visit {expected_visit}.',
            code='container_number_mismatch',
        )
    if number and str(number).strip().upper() != str(expected_number or '').upper():
        raise ValidationError(
            f'container_number_mismatch: event container_number {number} '
            f'does not match order container {expected_number}.',
            code='container_number_mismatch',
        )


def _box_position_past_quay_crane(order):
    """Where the order's box is once it has left the quay crane, else None.

    D-049 / D-056 v0.3 (BE-3): the one test behind both the cancel refusal and
    the slot release. Returns ``('carried', che)`` while the container is
    carried by a CHE other than a quay crane (on the TT, or later on the RTG),
    and ``('in_slot', slot)`` once it already sits in the order's planned yard
    slot. Returns None on the vessel, on the quay crane, or with no container.
    """
    if not order.container_number_id:
        return None
    visit = (
        ContainerVisit.objects.select_related('current_che__equipment_type')
        .filter(pk=order.container_number_id)
        .first()
    )
    if visit is None:
        return None
    che = visit.current_che
    if visit.status == ContainerVisit.ON_EQUIPMENT and che is not None and not _is_quay_crane(che):
        return ('carried', che)
    slot = reserved_slot_for_order(order)
    if slot is not None and slot.container_visit_id == visit.pk:
        return ('in_slot', slot)
    return None


def _check_cancel_allowed(order):
    """D-049: refuse ``order_cancelled`` once the box has left the quay crane.

    Refused while the container is carried by a CHE other than a quay crane
    (on the TT, or later on the RTG), and once it already sits in the order's
    planned yard slot. Still allowed before the TT pickup (on the vessel or on
    the QC); D-047 then frees the reserved slot. A repeated cancel of an
    already cancelled order stays an idempotent no-op.
    """
    if order.status == Order.CANCELLED:
        return
    past = _box_position_past_quay_crane(order)
    if past is None:
        return
    kind, where = past
    if kind == 'carried':
        raise ValidationError(
            f'{CANCEL_REFUSED_IN_TRANSIT}: the container is on {where.name}; '
            'after the TT pickup the order completes as planned (D-049).',
            code=CANCEL_REFUSED_IN_TRANSIT,
        )
    raise ValidationError(
        f'{CANCEL_REFUSED_IN_TRANSIT}: the container is already in its planned '
        'yard slot; the order completes as planned (D-049).',
        code=CANCEL_REFUSED_IN_TRANSIT,
    )


def _event_time(value=None):
    return value or timezone.now()


def _active_legs(order):
    return order.order_legs.filter(route_plan__status=OrderRoutePlan.ACTIVE)


def _terminal_code(location_id):
    return f'terminal-{location_id}'


def _leg_movement_mode(leg):
    # order_by() drops OrderLegRouteEdge.Meta.ordering: otherwise "sequence"
    # joins the SELECT DISTINCT and a two-edge road leg reports 'multi'.
    modes = list(
        leg.route_edges.order_by().values_list('route_edge__movement_mode', flat=True).distinct()
    )
    if len(modes) == 1:
        return modes[0]
    return 'multi' if modes else ''


def _position_coordinates(position):
    if position is None:
        return None, None
    if position.interface_position_id:
        point = resolved_interface_point(position.interface_position)
        if point:
            return point[1], point[0]
    return position.latitude, position.longitude


# S1 (spreader side-view plan §3.1, additive and optional): ISO 9711 tiers 80
# and above are on deck; lower tiers are in the hold.
DECK_TIER_MIN = 80


def _ascii_digits(value):
    """True only for a non-empty string of ASCII digits 0-9.

    ``str.isdigit()`` also accepts superscripts such as "²" (which ``int()``
    rejects) and other Unicode digits (which ``int()`` converts).
    """
    return (
        isinstance(value, str)
        and value != ''
        and all(ch in '0123456789' for ch in value)
    )


def _slot_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if _ascii_digits(value):
        try:
            return int(value)
        except ValueError:
            # Longer than Python's integer string conversion limit.
            return None
    return None


def _vessel_slot_doc(position):
    """The §3.1 vessel_slot of a real vessel slot position, or None.

    Planning's placeholder vessel slot (``stow: None``, no bay/row/tier) is not
    a real slot, so it yields None and the leg carries no vessel_slot.
    """
    if position is None or position.position_kind != position.VESSEL_SLOT:
        return None
    address = position.logical_address
    if address is None:
        address = {}
    if not isinstance(address, dict):
        return None
    bay = _slot_int(address.get('bay'))
    row = _slot_int(address.get('row'))
    tier = _slot_int(address.get('tier'))
    stow = address.get('stow')
    if bay is None or row is None or tier is None:
        return None
    if not _ascii_digits(stow) or len(stow) != 7:
        return None
    return {
        'bay': bay,
        'row': row,
        'tier': tier,
        'stow': stow,
        'deck_or_hold': 'deck' if tier >= DECK_TIER_MIN else 'hold',
    }


def _qc_vessel_slot(leg):
    """vessel_slot for the QC (STS) leg: the vessel end of the move.

    Discharge: the leg starts at the vessel slot. Load (later): it ends there.
    Any other leg, or a QC leg without a real vessel slot, yields None.
    """
    equipment_type = leg.equipment_type
    if equipment_type is None or equipment_type.equipment_type != EquipmentType.STS:
        return None
    for position in (leg.start_position, leg.end_position):
        if position is not None and position.position_kind == position.VESSEL_SLOT:
            return _vessel_slot_doc(position)
    return None


def _queue_released_order(order):
    location = order.work_queue.location
    site, _ = ensure_site_for_location(location)
    site = type(site).objects.select_related('enterprise', 'location').get(pk=site.pk)
    terminal_code = _terminal_code(location.pk)
    logical_event_id = uuid.uuid4()
    legs = []
    for leg in _active_legs(order).select_related(
        'start_position__stack_position',
        'end_position__stack_position',
        'equipment_type',
    ).prefetch_related('route_edges__route_edge'):
        source_latitude, source_longitude = _position_coordinates(leg.start_position)
        destination_latitude, destination_longitude = _position_coordinates(leg.end_position)
        legs.append({
            'id': leg.pk,
            'sequence': leg.sequence,
            'leg_kind': leg.leg_kind,
            'status': leg.status,
            'equipment_type': leg.equipment_type_id,
            'movement_mode': _leg_movement_mode(leg),
            'start_position': leg.start_position_id,
            'end_position': leg.end_position_id,
            'source_inventory_position_id': (
                leg.start_position.stack_position_id if leg.start_position_id else None
            ),
            'destination_inventory_position_id': (
                leg.end_position.stack_position_id if leg.end_position_id else None
            ),
            # Contract rev 9.3 / O6: readable destination code for Godot's
            # Command/DestinationPositionCode.
            'destination_position_code': (
                leg.end_position.code if leg.end_position_id else None
            ),
            'source_latitude': source_latitude,
            'source_longitude': source_longitude,
            'destination_latitude': destination_latitude,
            'destination_longitude': destination_longitude,
            'planned_start': leg.planned_start.isoformat() if leg.planned_start else None,
            'planned_end': leg.planned_end.isoformat() if leg.planned_end else None,
        })
        vessel_slot = _qc_vessel_slot(leg)
        if vessel_slot is not None:
            legs[-1]['vessel_slot'] = vessel_slot
    payload = {
        'schema': 'scms.order.released.v1',
        'event_id': str(logical_event_id),
        'occurred_at': order.released_at.isoformat(),
        'enterprise': {
            'id': str(site.enterprise_id),
            'code': site.enterprise.code,
            'name': site.enterprise.name,
        },
        'site': {
            'id': str(site.pk),
            'code': site.code,
            'name': site.location.name,
            'source_location_id': location.pk,
            'location_type': location.location_type,
            'configuration_revision': site.configuration_revision,
        },
        'terminal': {'id': location.pk, 'code': terminal_code},
        'data': {
            'order': {
                'id': order.pk,
                'status': order.status,
                'priority': order.priority,
                'container_number': order.container_number_id,
                # D-010: the ISO 6346 number itself ('container_number' is the visit pk).
                'container_unit_number': (
                    order.container_number.container_number_id
                    if order.container_number_id else None
                ),
                'from_position': order.from_position_id,
                'to_position': order.to_position_id,
                'released_at': order.released_at.isoformat(),
                # D-127 (additive, still v1): the vessel visits the order is tied
                # to, so OES can stop dispatching it once one leaves In Operation.
                'carrier_visit_ids': visit_completion.vessel_visit_ids_for_order(order),
                # D-138 Track 2 follow-up (additive, still v1): the QC work
                # queue and its crane, so OES can group the dispatch-window
                # EDT per QC work queue (D-098: one queue per QC per visit).
                'work_queue_id': order.work_queue_id,
                'crane_id': (
                    order.work_queue.crane_id if order.work_queue_id else None
                ),
            },
            'legs': legs,
        },
    }
    # QA M2: fence the envelope to the current scenario run (no-op outside one).
    stamp_reset_epoch(payload)
    event = IntegrationOutbox.objects.create(
        event_id=logical_event_id,
        topic=(
            f'{settings.SITE_UNS_ROOT}/{site.enterprise.code}/{site.code}'
            f'/tos/orders/{order.pk}/released'
        ),
        schema='scms.order.released.v1',
        payload=payload,
        qos=1,
    )
    if settings.UNS_DUAL_PUBLISH_LEGACY:
        IntegrationOutbox.objects.create(
            topic=f'{settings.UNS_ROOT}/{terminal_code}/tos/orders/{order.pk}/released',
            schema=event.schema,
            payload=payload,
            qos=1,
        )
    return event


@transaction.atomic
def release_order(order_id, released_at=None):
    order = Order.objects.select_for_update().get(pk=order_id)
    if order.status == Order.RELEASED:
        # D-131 (D-127 Q4 B): a repeated release of an already-released work
        # instruction whose vessel visit is closed (Work complete, Departed)
        # gets the same closed-visit refusal instead of a silent no-op. While
        # the visit is not closed the repeat stays idempotent. Same lock order
        # as below: Order (above) -> CarrierVisit (by pk).
        refusal = visit_completion.release_refusal(order, lock=True)
        if refusal is not None:
            raise refusal
        return order
    if order.status != Order.PLANNED:
        raise ValidationError('Only a planned order can be released.')
    if not order.route_plans.filter(status=OrderRoutePlan.ACTIVE).exists():
        raise ValidationError('The order requires an active route plan before release.')
    if not _active_legs(order).exists():
        raise ValidationError('The active route plan contains no executable legs.')
    # D-127: no release for a vessel visit that is no longer In Operation.
    # Lock order: Order (above, and in discharge_release / discharge_release_all)
    # -> CarrierVisit (by pk, via tied_vessel_visits). Visit status transitions in
    # views.py and admin.py lock only CarrierVisit (never Order), so this
    # serializes release against an uncommitted override/departure without ABBA.
    refusal = visit_completion.release_refusal(order, lock=True)
    if refusal is not None:
        raise refusal
    order.status = Order.RELEASED
    order.released_at = _event_time(released_at)
    order.save(update_fields=['status', 'released_at'])
    _queue_released_order(order)
    return order


def _locked_che(che_id, location_id):
    try:
        return Che.objects.select_for_update().get(pk=che_id, location_id=location_id)
    except Che.DoesNotExist as exc:
        raise ValidationError('The CHE does not belong to the order terminal.') from exc


@transaction.atomic
def pickup_container(container_visit_id, che_id):
    visit = ContainerVisit.objects.select_for_update().get(pk=container_visit_id)
    che = _locked_che(che_id, visit.location_id)
    if visit.status == ContainerVisit.ON_EQUIPMENT and visit.current_che_id == che.pk:
        return visit
    if visit.current_che_id:
        raise ValidationError('The container is already carried by another CHE.')

    position = Position.objects.select_for_update().filter(container_visit=visit).first()
    if not position:
        raise ValidationError('The container is not assigned to a yard position.')

    position.container_visit = None
    position.save(update_fields=['container_visit', 'is_occupied'])
    visit.current_che = che
    visit.status = ContainerVisit.ON_EQUIPMENT
    visit.latitude = che.latitude
    visit.longitude = che.longitude
    visit.save(update_fields=[
        'current_che', 'status', 'latitude', 'longitude', 'last_updated',
    ])
    return visit


def _is_quay_crane(che):
    equipment_type = che.equipment_type
    return (
        equipment_type.equipment_type == EquipmentType.STS
        or equipment_type.name.upper() in QUAY_CRANE_TYPES
    )


@transaction.atomic
def place_container_on_quay_crane(container_visit_id, che_id):
    """D-012/T-007 (B2): the container appears on the QC; custody On Equipment / QC (D-015).

    There is no lift from the vessel to model. Idempotent for the same QC.
    """
    visit = ContainerVisit.objects.select_for_update().get(pk=container_visit_id)
    che = _locked_che(che_id, visit.location_id)
    if visit.status == ContainerVisit.ON_EQUIPMENT and visit.current_che_id == che.pk:
        return visit
    if not _is_quay_crane(che):
        raise ValidationError('Only a quay crane can take a container from the vessel.')
    if (
        visit.discharged_at is not None
        and visit.exception_source == ContainerVisit.EXCEPTION_SOURCE_SKIP
    ):
        # D-056 BE-2: a synthetic QC-to-TT transfer already auto-placed and
        # landed the box; a late vessel pickup from the QC is history.
        logger.warning(
            'Late container_picked_up for %s on %s ignored: already discharged by a '
            'simulator skip.', visit.container_number_id, che.name,
        )
        return visit
    if visit.current_che_id:
        raise ValidationError('The container is already carried by another CHE.')
    if Position.objects.filter(container_visit=visit).exists():
        raise ValidationError('The container is in the yard, not on the vessel.')
    if visit.status in {ContainerVisit.DEPARTED, ContainerVisit.COMPLETED}:
        raise ValidationError('The container visit is closed.')
    visit.current_che = che
    visit.status = ContainerVisit.ON_EQUIPMENT
    visit.latitude = che.latitude
    visit.longitude = che.longitude
    visit.save(update_fields=[
        'current_che', 'status', 'latitude', 'longitude', 'last_updated',
    ])
    return visit


@transaction.atomic
def transfer_container(
    container_visit_id, from_che_id, to_che_id, *, occurred_at=None, synthetic=False,
    skip_id=None,
):
    """T-006: one CHE-to-CHE hand-off recorded as one custody event. Idempotent.

    BL-37b / D-057: the first QC-to-TT landing (the giver is a quay crane) is
    the Discharged milestone. The visit stays ``OnEquipment`` (now on the TT);
    ``discharged_at`` is stamped once, in simulation time (the OES event time,
    D-050), D-033 custody starts (``is_in_terminal``), and one Discharged
    event is queued on ``scms.visit.status_changed.v1`` with
    ``discharged_at_ms``. A replay, or the later TT-to-RTG transfer, changes
    none of that.

    D-056 BE-2: a synthetic transfer (``synthetic`` with ``skip_id``) passes
    both flags on to Discharged. If the box is not on the giver yet (the skip
    overtook the vessel pickup), it is auto-placed on the giver **only when the
    giver is a quay crane** and the box is on no CHE and not in the yard
    (design 2.4, as ``place_container_on_quay_crane``). For any other giver
    the event fails loudly.
    """
    visit = ContainerVisit.objects.select_for_update().get(pk=container_visit_id)
    from_che = _locked_che(from_che_id, visit.location_id)
    to_che = _locked_che(to_che_id, visit.location_id)
    if visit.status == ContainerVisit.ON_EQUIPMENT and visit.current_che_id == to_che.pk:
        return visit
    giver_is_quay_crane = _is_quay_crane(from_che)
    if synthetic and giver_is_quay_crane and visit.current_che_id is None:
        _auto_place_on_quay_crane(visit, from_che)
    if visit.status != ContainerVisit.ON_EQUIPMENT or visit.current_che_id != from_che.pk:
        if synthetic and visit.current_che_id != from_che.pk:
            logger.error(
                'Synthetic container_transferred for %s (skip %s) refused: the box is not '
                'on the giver %s and auto-place is only allowed for a quay crane giver.',
                visit.container_number_id, skip_id, from_che.name,
            )
        raise ValidationError('The container is not carried by the giving CHE.')
    visit.current_che = to_che
    visit.latitude = to_che.latitude
    visit.longitude = to_che.longitude
    update_fields = ['current_che', 'latitude', 'longitude', 'last_updated']
    discharged = giver_is_quay_crane and visit.discharged_at is None
    if discharged:
        visit.discharged_at = _event_time(occurred_at)
        update_fields.append('discharged_at')
    visit.save(update_fields=update_fields)
    if discharged:
        if visit.container_number_id and not visit.container_number.is_in_terminal:
            visit.container_number.is_in_terminal = True
            visit.container_number.save(update_fields=['is_in_terminal'])
        queue_discharged_milestone(
            visit,
            discharged_at_ms=_epoch_ms(visit.discharged_at),
            synthetic=synthetic,
            skip_id=skip_id,
        )
    return visit


def _epoch_ms(value):
    """Simulation ms of an event time: OES sets occurred_at from Event/TimeMs."""
    return int(round(value.timestamp() * 1000))


def _auto_place_on_quay_crane(visit, che):
    """D-056 BE-2 (design 2.4): put a box that is still on the vessel onto the QC giver.

    The caller holds the visit and CHE locks and has checked the giver is a
    quay crane. A box in the yard or on a closed visit is refused, as in
    ``place_container_on_quay_crane``.
    """
    if Position.objects.filter(container_visit=visit).exists():
        raise ValidationError('The container is in the yard, not on the vessel.')
    if visit.status in {ContainerVisit.DEPARTED, ContainerVisit.COMPLETED}:
        raise ValidationError('The container visit is closed.')
    logger.info(
        'Synthetic QC-to-TT transfer for %s overtook the vessel pickup; auto-placed on %s.',
        visit.container_number_id, che.name,
    )
    visit.current_che = che
    visit.status = ContainerVisit.ON_EQUIPMENT
    visit.latitude = che.latitude
    visit.longitude = che.longitude
    visit.save(update_fields=[
        'current_che', 'status', 'latitude', 'longitude', 'last_updated',
    ])


def _exception_slot(visit, preferred_position_id=None):
    """A free ground slot in BLOCK01 (D-009 dummy slots); the planned slot first if free.

    N-5: only BLOCK01 slots qualify, also for the planned (preferred) slot.
    """
    base = Position.objects.select_for_update().filter(
        pile__storage_grid__layout_asset__layout_version__location_id=visit.location_id,
        pile__storage_grid__name=EXCEPTION_BLOCK_NAME,
        container_visit__isnull=True,
    )
    if preferred_position_id:
        preferred = base.filter(pk=preferred_position_id).first()
        if preferred is not None and (
            preferred.tier == 1
            or not preferred.pile.positions.filter(
                tier__lt=preferred.tier, container_visit__isnull=True,
            ).exists()
        ):
            return preferred
    slot = base.filter(
        pile__storage_grid__name=EXCEPTION_BLOCK_NAME, tier=1,
    ).order_by('pile_id', 'pk').first()
    if slot is None:
        raise ValidationError(f'No free slot in {EXCEPTION_BLOCK_NAME} for the exception move.')
    return slot


@transaction.atomic
def relocate_container_after_exception(
    container_visit_id, reason, preferred_position_id=None, detail='', occurred_at=None,
):
    """D-013/T-007: put the container straight into BLOCK01, flagged as an exception move.

    Idempotent: a visit already relocated for an exception is returned as is.
    D-056 BE N13: a visit flagged by a simulator skip is not "already
    relocated"; a relocation for it once it is in the yard fails loudly.
    """
    visit = ContainerVisit.objects.select_for_update().get(pk=container_visit_id)
    current = Position.objects.filter(container_visit=visit).first()
    if (
        current is not None
        and visit.exception_reason
        and visit.exception_source != ContainerVisit.EXCEPTION_SOURCE_SKIP
    ):
        return visit
    if current is not None:
        raise ValidationError('The container is already in the yard.')
    target = _exception_slot(visit, preferred_position_id)
    target.container_visit = visit
    target.save(update_fields=['container_visit', 'is_occupied'])
    visit.current_che = None
    visit.status = ContainerVisit.AT_YARD
    visit.exception_reason = str(reason)[:40]
    if visit.exception_source == ContainerVisit.EXCEPTION_SOURCE_SKIP:
        visit.exception_detail = skip_events.append_detail(visit.exception_detail, detail)
    else:
        visit.exception_detail = str(detail or '')[:200]
    visit.exception_source = ContainerVisit.EXCEPTION_SOURCE_RELOCATION
    if visit.dwell_started_at is None:
        # AC3.8c: time-in at the relocation (the box never reached a TT).
        visit.dwell_started_at = _event_time(occurred_at)
    if hasattr(target, 'operational_position'):
        visit.latitude = target.operational_position.latitude
        visit.longitude = target.operational_position.longitude
    visit.save(update_fields=[
        'current_che', 'status', 'exception_reason', 'exception_detail',
        'exception_source', 'dwell_started_at', 'latitude', 'longitude', 'last_updated',
    ])
    if visit.container_number_id and not visit.container_number.is_in_terminal:
        visit.container_number.is_in_terminal = True
        visit.container_number.save(update_fields=['is_in_terminal'])
    return visit


@transaction.atomic
def drop_container(container_visit_id, che_id, position_id, occurred_at=None):
    """A CHE sets the box down in a yard slot: ``AtYard``, in terminal, dwell starts.

    D-074 E24: ``dwell_started_at`` is the first drop's event time (simulation
    time), set once. D-063: the planned slot stays ``is_reserved`` and becomes
    occupied (OT-5: clearing the flag is a separate card). Idempotent.
    """
    visit = ContainerVisit.objects.select_for_update().get(pk=container_visit_id)
    che = _locked_che(che_id, visit.location_id)
    target = Position.objects.select_for_update().get(pk=position_id)

    target_location_id = target.pile.storage_grid.layout_asset.layout_version.location_id
    if target_location_id != visit.location_id:
        raise ValidationError('The target position belongs to another terminal.')
    if target.container_visit_id == visit.pk and visit.current_che_id is None:
        return visit
    if visit.status != ContainerVisit.ON_EQUIPMENT or visit.current_che_id != che.pk:
        raise ValidationError('The container is not currently carried by this CHE.')
    if target.container_visit_id and target.container_visit_id != visit.pk:
        raise ValidationError('The target position is already occupied.')

    target.container_visit = visit
    target.save(update_fields=['container_visit', 'is_occupied'])
    visit.current_che = None
    visit.status = ContainerVisit.AT_YARD
    update_fields = ['current_che', 'status', 'latitude', 'longitude', 'last_updated']
    if visit.dwell_started_at is None:
        visit.dwell_started_at = _event_time(occurred_at)
        update_fields.append('dwell_started_at')
    if hasattr(target, 'operational_position'):
        visit.latitude = target.operational_position.latitude
        visit.longitude = target.operational_position.longitude
    visit.save(update_fields=update_fields)
    if visit.container_number_id and not visit.container_number.is_in_terminal:
        visit.container_number.is_in_terminal = True
        visit.container_number.save(update_fields=['is_in_terminal'])
    return visit


def _set_che_execution_state(che, *, dispatched=None, working=None, available=None):
    update_fields = []
    for field, value in (
        ('is_dispatched', dispatched),
        ('working', working),
        ('is_available', available),
    ):
        if value is not None and getattr(che, field) != value:
            setattr(che, field, value)
            update_fields.append(field)
    if update_fields:
        update_fields.append('state_updated_at')
        che.save(update_fields=update_fields)


@transaction.atomic
def apply_execution_event(
    order_id,
    event,
    *,
    leg_id=None,
    che_id=None,
    position_id=None,
    occurred_at=None,
    details=None,
):
    details = details or {}
    if event not in EXECUTION_EVENTS:
        raise ValidationError(f'Unsupported execution event: {event}.')

    occurred_at = _event_time(occurred_at)
    order = Order.objects.select_for_update().get(pk=order_id)
    previous_status = order.status
    _check_container_identity(order, details)
    # S-1: a replay or late ending event on an already-closed order must not
    # release. The first event already did the right thing, and the slot may
    # since have been reserved for another order.
    release_slot = (
        event in SLOT_RELEASING_EVENTS
        and order.status not in CLOSED_ORDER_STATUSES
        and _box_position_past_quay_crane(order) is None
    )
    terminal_id = order.work_queue.location_id
    leg = None
    if leg_id is not None:
        try:
            leg = _active_legs(order).select_for_update().get(pk=leg_id)
        except OrderLeg.DoesNotExist as exc:
            raise ValidationError('The leg does not belong to the active order route.') from exc

    che = None
    resolved_che_id = che_id or (leg.che_id if leg else None)
    if resolved_che_id:
        che = _locked_che(resolved_che_id, terminal_id)

    if event == 'order_started':
        if order.status not in {Order.RELEASED, Order.IN_PROGRESS}:
            raise ValidationError('Only a released order can start execution.')
        order.status = Order.IN_PROGRESS
        order.save(update_fields=['status'])
    elif event == 'leg_dispatched':
        if not leg or not che:
            raise ValidationError('leg_dispatched requires leg_id and che_id.')
        leg.che = che
        leg.status = OrderLeg.DISPATCHED
        leg.save(update_fields=['che', 'status'])
        _set_che_execution_state(che, dispatched=True, working=False, available=False)
    elif event == 'leg_started':
        if not leg or not che:
            raise ValidationError('leg_started requires a dispatched leg and CHE.')
        leg.che = che
        leg.status = OrderLeg.WORKING
        leg.actual_start = leg.actual_start or occurred_at
        leg.save(update_fields=['che', 'status', 'actual_start'])
        order.status = Order.IN_PROGRESS
        order.save(update_fields=['status'])
        _set_che_execution_state(che, dispatched=True, working=True, available=False)
    elif event == 'container_picked_up':
        if not order.container_number_id or not che:
            raise ValidationError('container_picked_up requires an order container and CHE.')
        if str(details.get('source') or '').upper() == VESSEL_SOURCE:
            place_container_on_quay_crane(order.container_number_id, che.pk)
        else:
            pickup_container(order.container_number_id, che.pk)
    elif event == 'container_dropped':
        if not order.container_number_id or not che or position_id is None:
            raise ValidationError('container_dropped requires a container, CHE, and position_id.')
        skip_events.mark_synthetic_event(order, details)
        drop_container(order.container_number_id, che.pk, position_id, occurred_at=occurred_at)
    elif event == 'container_transferred':
        from_che_id = details.get('from_che_id')
        to_che_id = details.get('to_che_id')
        if not order.container_number_id or not from_che_id or not to_che_id:
            raise ValidationError(
                'container_transferred requires a container, from_che_id and to_che_id.'
            )
        skip_id = skip_events.mark_synthetic_event(order, details)
        transfer_container(
            order.container_number_id, int(from_che_id), int(to_che_id),
            occurred_at=occurred_at, synthetic=skip_id is not None, skip_id=skip_id,
        )
    elif event == 'step_skipped':
        # D-056 BE-2: record the skip and flag order and visit; nothing moves.
        skip_events.apply_step_skipped(
            order, terminal_id=terminal_id, leg=leg, che=che, occurred_at=occurred_at,
            event_id=current_context()['causation_id'], details=details,
        )
    elif event == 'handoff_exception':
        if not order.container_number_id:
            raise ValidationError('handoff_exception requires an order container.')
        reason = details.get('reason')
        if not reason:
            # The schema requires reason on handoff_exception; no silent default.
            raise ValidationError('handoff_exception requires reason.', code='reason_required')
        if reason not in ExceptionReason.values:
            # D-017: the reason is a closed, extensible list; unknown codes are rejected.
            raise ValidationError(
                f'Unknown handoff_exception reason {reason!r}.', code='reason_unknown',
            )
        relocate_container_after_exception(
            order.container_number_id, reason, details.get('destination_position_id'),
            detail=details.get('detail') or '', occurred_at=occurred_at,
        )
        if order.status not in {Order.COMPLETE, Order.CANCELLED}:
            # D-017: completed by exception; N-6: event time.
            order.status = NO_SHOW_ORDER_STATUS
            order.completed_at = _event_time(occurred_at)
            update_fields = ['status', 'completed_at']
            if order.status == Order.COMPLETE:
                order.atc = order.completed_at
                update_fields.append('atc')
            order.save(update_fields=update_fields)
        _active_legs(order).exclude(
            status__in=[OrderLeg.COMPLETE, OrderLeg.CANCELLED],
        ).update(status=OrderLeg.CANCELLED, actual_end=occurred_at)
        for released_che_id in (details.get('from_che_id'), details.get('to_che_id')):
            if released_che_id:
                released = _locked_che(int(released_che_id), terminal_id)
                _set_che_execution_state(
                    released, dispatched=False, working=False, available=True,
                )
    elif event == 'leg_exception':
        # TCL-011 §8 d / S2: same relocation as handoff_exception, but the
        # trigger is a stall with no pending hand-off.
        if not order.container_number_id:
            raise ValidationError('leg_exception requires an order container.')
        reason = details.get('reason')
        if not reason:
            raise ValidationError('leg_exception requires reason.', code='reason_required')
        if reason not in ExceptionReason.values:
            raise ValidationError(
                f'Unknown leg_exception reason {reason!r}.', code='reason_unknown',
            )
        relocate_container_after_exception(
            order.container_number_id, reason, details.get('destination_position_id'),
            detail=details.get('detail') or '', occurred_at=occurred_at,
        )
        if order.status not in {Order.COMPLETE, Order.CANCELLED}:
            order.status = NO_SHOW_ORDER_STATUS
            order.completed_at = _event_time(occurred_at)
            update_fields = ['status', 'completed_at']
            if order.status == Order.COMPLETE:
                order.atc = order.completed_at
                update_fields.append('atc')
            order.save(update_fields=update_fields)
        if leg and leg.status not in {OrderLeg.COMPLETE, OrderLeg.CANCELLED}:
            leg.status = OrderLeg.FAILED
            leg.actual_end = occurred_at
            leg.save(update_fields=['status', 'actual_end'])
        _active_legs(order).exclude(
            status__in=[OrderLeg.COMPLETE, OrderLeg.CANCELLED, OrderLeg.FAILED],
        ).update(status=OrderLeg.CANCELLED, actual_end=occurred_at)
        if che:
            _set_che_execution_state(che, dispatched=False, working=False, available=True)
    elif event == 'leg_completed':
        if not leg:
            raise ValidationError('leg_completed requires leg_id.')
        skip_events.mark_synthetic_event(order, details)
        leg.status = OrderLeg.COMPLETE
        leg.actual_end = occurred_at
        leg.save(update_fields=['status', 'actual_end'])
        if che:
            _set_che_execution_state(che, dispatched=False, working=False, available=True)
        if not _active_legs(order).exclude(status=OrderLeg.COMPLETE).exists():
            order.status = Order.COMPLETE
            order.completed_at = occurred_at
            order.atc = occurred_at
            order.save(update_fields=['status', 'completed_at', 'atc'])
    elif event == 'leg_failed':
        if not leg:
            raise ValidationError('leg_failed requires leg_id.')
        leg.status = OrderLeg.FAILED
        leg.actual_end = occurred_at
        leg.save(update_fields=['status', 'actual_end'])
        order.status = Order.FAILED
        order.completed_at = occurred_at
        order.save(update_fields=['status', 'completed_at'])
        if che:
            _set_che_execution_state(che, dispatched=False, working=False, available=False)
    elif event == 'leg_blocked':
        if not leg:
            raise ValidationError('leg_blocked requires leg_id.')
        leg.status = OrderLeg.BLOCKED
        leg.save(update_fields=['status'])
        if che:
            _set_che_execution_state(che, dispatched=False, working=False, available=True)
    elif event == 'order_failed':
        order.status = Order.FAILED
        order.completed_at = occurred_at
        order.save(update_fields=['status', 'completed_at'])
    elif event == 'order_cancelled':
        _check_cancel_allowed(order)
        order.status = Order.CANCELLED
        order.completed_at = occurred_at
        order.save(update_fields=['status', 'completed_at'])
        _active_legs(order).exclude(status=OrderLeg.COMPLETE).update(status=OrderLeg.CANCELLED)
        if che:
            _set_che_execution_state(che, dispatched=False, working=False, available=True)

    # D-047 / D-063, reshaped by D-056 v0.3 (BE-3): free the planned yard slot
    # in this transaction only if the box had not left the quay crane when the
    # event arrived (``release_slot``, read before the event moved anything).
    # After the TT pickup the slot stays reserved: the box is on its way to it
    # (D-049), or sits on a machine an operator decides about. A cancel only
    # gets here before the pickup (see _check_cancel_allowed). No event gets a
    # special case: handoff_exception, leg_failed and order_failed all use the
    # same test. A relocation that lands on the planned slot leaves it occupied
    # (release is then a no-op). Already-closed orders are excluded above so a
    # replay cannot clear a slot that planning has since given to someone else.
    if release_slot:
        release_reserved_slot(order)

    order.refresh_from_db()
    # D-138 Track 2: in rolling mode, an ended discharge order frees a batch
    # slot; top up its QC work queue after this transaction commits.
    from minitos_core.services import rolling_release
    rolling_release.on_order_ended(order, previous_status)
    return order
