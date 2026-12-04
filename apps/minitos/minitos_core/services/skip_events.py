"""D-056 BE-2: how MiniTOS applies a simulator skip (design note v0.3, section 2.4).

OES (BE-1) checks the tcl-002.5 skip results, records them and publishes:

* one ``step_skipped`` per ``SkipId`` (wait W1-W4 or STALL; F2 fields
  ``stuck_since_ms`` and ``affected_che_ids``);
* the skip's ordinary execution events with ``synthetic: true`` and the same
  ``skip_id`` (``container_transferred``, ``container_dropped``,
  ``leg_completed``).

MiniTOS then:

* stores one :class:`~minitos_core.models.ExecutionSkip` row per ``SkipId``
  (FE-1 badge "Skipped by simulator (simulator failure)", KPI-1 exclusion);
* flags the container visit ``SIMULATOR_FAILURE`` with source ``skip`` and no
  relocation; a second skip on the same box appends ``"; <detail>"`` (200
  characters at most, BE N12);
* flags the order ``skipped_by_simulator`` (SME N4: the job still counts as
  done, with a flag), from whichever skip event arrives first;
* never touches the yard slot here (D-063: it stays reserved until the drop).

The synthetic transfer and drop themselves go through ``transfer_container``
and ``drop_container`` in ``order_execution`` (QC-giver-only auto-place,
Discharged milestone, dwell start).

Replays are no-ops: the inbox dedupes the event id, ``ExecutionSkip.skip_id``
is unique, and every flag is only ever set, never cleared.
"""

import uuid

from django.core.exceptions import ValidationError

from minitos_core.models import Che, ContainerVisit, ExceptionReason, ExecutionSkip

SKIP_WAITS = frozenset(value for value, _ in ExecutionSkip.WAIT_CHOICES)
SKIPPED_STEPS = frozenset(value for value, _ in ExecutionSkip.SKIPPED_STEP_CHOICES)
DETAIL_MAX_LENGTH = 200


def _uuid(value, field, *, required=True):
    if value in (None, ''):
        if required:
            raise ValidationError(f'step_skipped requires {field}.', code=f'{field}_required')
        return None
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise ValidationError(f'{field} {value!r} is not a UUID.', code=f'{field}_invalid') from exc


def synthetic_skip_id(details):
    """The ``skip_id`` of a synthetic event, or None for a normal one.

    ``synthetic: true`` without a valid ``skip_id`` is rejected: every result
    of a skip carries both (design C3), so a half-flagged event is a bug.
    """
    if details.get('synthetic') is not True:
        return None
    return _uuid(details.get('skip_id'), 'skip_id')


def _terminal_che(che_id, terminal_id, field):
    if che_id in (None, ''):
        return None
    try:
        return Che.objects.get(pk=int(che_id), location_id=terminal_id)
    except (Che.DoesNotExist, TypeError, ValueError) as exc:
        raise ValidationError(
            f'step_skipped {field} {che_id!r} is not a CHE of the order terminal.',
            code='che_unknown',
        ) from exc


def append_detail(existing, detail):
    """BE N12: the first detail, then ``"; <detail>"`` per further skip, 200 chars max."""
    detail = str(detail or '').strip()
    existing = existing or ''
    if not detail:
        return existing[:DETAIL_MAX_LENGTH]
    combined = f'{existing}; {detail}' if existing else detail
    return combined[:DETAIL_MAX_LENGTH]


def flag_visit_for_skip(visit_id, detail=''):
    """Flag the visit SIMULATOR_FAILURE (source ``skip``); no relocation, no move.

    Locks the visit row. Called with the skip's detail once per new ``SkipId``
    (so a replay appends nothing), and with no detail for a synthetic event.
    """
    if not visit_id:
        return None
    visit = ContainerVisit.objects.select_for_update().get(pk=visit_id)
    update_fields = []
    if visit.exception_reason != ExceptionReason.SIMULATOR_FAILURE:
        visit.exception_reason = ExceptionReason.SIMULATOR_FAILURE
        update_fields.append('exception_reason')
    if not visit.exception_source:
        visit.exception_source = ContainerVisit.EXCEPTION_SOURCE_SKIP
        update_fields.append('exception_source')
    new_detail = append_detail(visit.exception_detail, detail)
    if new_detail != visit.exception_detail:
        visit.exception_detail = new_detail
        update_fields.append('exception_detail')
    if update_fields:
        update_fields.append('last_updated')
        visit.save(update_fields=update_fields)
    return visit


def flag_order_skipped(order):
    if not order.skipped_by_simulator:
        order.skipped_by_simulator = True
        order.save(update_fields=['skipped_by_simulator'])


def mark_synthetic_event(order, details):
    """Flag order and visit for a synthetic event; returns its ``skip_id`` (or None)."""
    skip_id = synthetic_skip_id(details)
    if skip_id is None:
        return None
    flag_order_skipped(order)
    flag_visit_for_skip(order.container_number_id)
    return skip_id


def apply_step_skipped(order, *, terminal_id, leg, che, occurred_at, event_id, details):
    """Store one ``step_skipped`` (one row per ``SkipId``) and flag order and visit.

    Returns ``(skip, created)``. A replay with the same ``skip_id`` (same or
    different event id) returns the stored row and writes nothing.
    """
    skip_id = _uuid(details.get('skip_id'), 'skip_id')
    existing = ExecutionSkip.objects.filter(skip_id=skip_id).first()
    if existing is not None:
        if existing.order_id != order.pk:
            raise ValidationError(
                f'step_skipped skip_id {skip_id} already belongs to order {existing.order_id}.',
                code='skip_id_conflict',
            )
        return existing, False

    reason = details.get('reason') or ExceptionReason.SIMULATOR_FAILURE
    if reason not in ExceptionReason.values:
        raise ValidationError(f'Unknown step_skipped reason {reason!r}.', code='reason_unknown')
    # The audit row stores the event's reason, but flag_visit_for_skip always
    # stamps SIMULATOR_FAILURE on the visit. That is correct today (the enum
    # has one member). When ExceptionReason grows, decide whether the visit
    # should follow the event reason or stay SIMULATOR_FAILURE.
    wait = details.get('wait')
    if wait not in SKIP_WAITS:
        raise ValidationError(f'Unknown step_skipped wait {wait!r}.', code='wait_unknown')
    skipped_step = details.get('skipped_step')
    if skipped_step not in SKIPPED_STEPS:
        raise ValidationError(
            f'Unknown step_skipped skipped_step {skipped_step!r}.', code='skipped_step_unknown',
        )
    stuck_since_ms = details.get('stuck_since_ms')
    if isinstance(stuck_since_ms, bool) or not isinstance(stuck_since_ms, int) or stuck_since_ms < 0:
        raise ValidationError(
            'step_skipped requires stuck_since_ms (integer sim ms, >= 0).',
            code='stuck_since_ms_invalid',
        )
    affected = details.get('affected_che_ids')
    if (
        not isinstance(affected, list)
        or not affected
        or any(isinstance(value, bool) or not isinstance(value, int) for value in affected)
    ):
        raise ValidationError(
            'step_skipped requires affected_che_ids (non-empty list of TOS CHE ids).',
            code='affected_che_ids_invalid',
        )
    detail = str(details.get('detail') or '')[:DETAIL_MAX_LENGTH]
    from_che = _terminal_che(details.get('from_che_id'), terminal_id, 'from_che_id')
    to_che = _terminal_che(details.get('to_che_id'), terminal_id, 'to_che_id')

    skip = ExecutionSkip.objects.create(
        skip_id=skip_id,
        event_id=event_id,
        order=order,
        container_visit_id=order.container_number_id,
        container_number=(
            order.container_number.container_number_id if order.container_number_id
            else str(details.get('container_number') or '')
        )[:11],
        order_leg=leg,
        che=che,
        from_che=from_che,
        to_che=to_che,
        handoff_id=_uuid(details.get('handoff_id'), 'handoff_id', required=False),
        reason=reason,
        detail=detail,
        wait=wait,
        skipped_step=skipped_step,
        stuck_since_ms=stuck_since_ms,
        affected_che_ids=list(dict.fromkeys(affected)),
        occurred_at=occurred_at,
    )
    flag_order_skipped(order)
    flag_visit_for_skip(order.container_number_id, detail)
    return skip, True
