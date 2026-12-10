"""Open work of a vessel visit: the guard behind "Record work complete".

One check for every way a visit can reach Complete (D-113, QA known gap on
#132): the vessel-visit panel (``vessel_visit_transition_view`` and the rows'
disabled button), the transition API (``transition_visit_status``), and
``enforce_work_complete_guard``, which ``CarrierVisit.save()`` and
``CarrierVisit.clean()`` call. Through ``save()`` that covers a direct
``instance.save()``, the DRF ``CarrierVisit`` ViewSet PUT/PATCH and the Django
admin save; through ``clean()`` the admin change form refuses before saving,
as a form error on ``status``. ``QuerySet.update(status=...)`` and
``bulk_update()`` bypass ``save()``, as they do for D-025: don't use them to
change a visit's status.

Which orders are tied to the visit (D-113 follow-up, Yael's Q2 A: every order
tied to the vessel visit, yard-only moves do not block):

* discharge: a Move In whose container is inbound on the visit;
* load: a Move Out whose container is outbound on the visit;
* any order on a work queue of the visit (a crane's queue, restows included);
* any order that starts or ends in a vessel slot of the visit (restows).

A yard-only move (housekeeping or shift between yard slots, a gate move of a
box that was discharged earlier) matches none of these and never blocks.

When an order is closed (Yael's Q1 A):

* ``complete`` is closed, unless the simulator skipped a step of it
  (``Order.skipped_by_simulator``, or an ``ExecutionSkip`` row): that blocks,
  counted as ``skipped``;
* ``cancelled`` is closed;
* ``failed`` blocks, counted as ``failed``;
* anything else (draft, planned, released, in progress) blocks, counted as
  ``open``.

Each order is counted once, so ``open + failed + skipped`` is the number the
operator sees.
"""

from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import models

from minitos_core.models import CarrierVisit, ExecutionSkip, Order, OperationalPosition

OPEN_WORK_INSTRUCTIONS = 'open_work_instructions'


@dataclass(frozen=True)
class OpenWork:
    open: int = 0
    failed: int = 0
    skipped: int = 0

    @property
    def total(self):
        return self.open + self.failed + self.skipped

    def as_dict(self):
        return {'open': self.open, 'failed': self.failed, 'skipped': self.skipped, 'total': self.total}

    def reasons_text(self):
        """'2 open, 1 failed, 1 skipped by simulator' (zero reasons left out)."""
        parts = [
            f'{count} {label}' for count, label in (
                (self.open, 'open'), (self.failed, 'failed'), (self.skipped, 'skipped by simulator'),
            ) if count
        ]
        return ', '.join(parts)


def _orders_text(count):
    return f'{count} order{"" if count == 1 else "s"}'


def blocked_reason(work):
    """The tooltip text of a disabled Record work complete button."""
    return (
        f'Cannot record work complete while {_orders_text(work.total)} '
        f'{"is" if work.total == 1 else "are"} not Done ({work.reasons_text()}).'
    )


def refusal_message(visit_name, work, to_label='Work complete'):
    """The message of the 409 (panel notice and API JSON)."""
    return (
        f'Visit {visit_name} cannot move to {to_label} while {_orders_text(work.total)} '
        f'{"is" if work.total == 1 else "are"} not Done ({work.reasons_text()}).'
    )


def passes_through_work_complete(old_status, new_status):
    """True when the move leaves a status before Complete for Complete or later.

    The normal step is In Operation -> Complete. With the skip rule off
    (``REFUSE_SKIPPED_STEPS``) a jump to Departed would otherwise go round it.
    """
    order = CarrierVisit.STATUS_ORDER
    if old_status not in order or new_status not in order:
        return False
    complete = order.index(CarrierVisit.COMPLETE)
    return order.index(old_status) < complete <= order.index(new_status)


def _classify(status, skipped):
    """'open', 'failed', 'skipped' or None (closed) for one order."""
    if status == Order.CANCELLED:
        return None
    if status == Order.FAILED:
        return 'failed'
    if status == Order.COMPLETE:
        return 'skipped' if skipped else None
    return 'open'


def open_work_for_visits(visits):
    """``{visit.pk: OpenWork}`` for ``visits`` (vessel visits), in one order query."""
    visits = list(visits)
    result = {visit.pk: OpenWork() for visit in visits}
    if not visits:
        return result
    ids = set(result)
    id_by_name = {visit.name: visit.pk for visit in visits}
    names = list(id_by_name)
    vessel_slot = OperationalPosition.VESSEL_SLOT
    tied = (
        models.Q(order_type=Order.MOVE_IN, container_number__ib_carrier__in=ids)
        | models.Q(order_type=Order.MOVE_OUT, container_number__ob_carrier__in=ids)
        | models.Q(work_queue__carrier_visit__in=ids)
        | models.Q(
            from_position__position_kind=vessel_slot,
            from_position__logical_address__carrier_visit__in=names,
        )
        | models.Q(
            to_position__position_kind=vessel_slot,
            to_position__logical_address__carrier_visit__in=names,
        )
    )
    rows = Order.objects.filter(tied).annotate(
        has_skip=models.Exists(ExecutionSkip.objects.filter(order=models.OuterRef('pk'))),
    ).values_list(
        'pk', 'order_type', 'status', 'skipped_by_simulator', 'has_skip',
        'container_number__ib_carrier_id', 'container_number__ob_carrier_id',
        'work_queue__carrier_visit_id',
        'from_position__position_kind', 'from_position__logical_address',
        'to_position__position_kind', 'to_position__logical_address',
    )
    counts = {pk: {'open': 0, 'failed': 0, 'skipped': 0} for pk in ids}
    seen = set()
    for (order_id, order_type, status, flagged, has_skip, ib_id, ob_id, queue_visit_id,
         from_kind, from_address, to_kind, to_address) in rows:
        linked = set()
        if order_type == Order.MOVE_IN and ib_id in ids:
            linked.add(ib_id)
        if order_type == Order.MOVE_OUT and ob_id in ids:
            linked.add(ob_id)
        if queue_visit_id in ids:
            linked.add(queue_visit_id)
        for kind, address in ((from_kind, from_address), (to_kind, to_address)):
            if kind == vessel_slot and isinstance(address, dict):
                visit_id = id_by_name.get(address.get('carrier_visit'))
                if visit_id is not None:
                    linked.add(visit_id)
        reason = _classify(status, flagged or has_skip)
        if reason is None:
            continue
        for visit_id in linked:
            if (order_id, visit_id) not in seen:
                seen.add((order_id, visit_id))
                counts[visit_id][reason] += 1
    for visit_id, count in counts.items():
        result[visit_id] = OpenWork(**count)
    return result


def open_work(visit):
    """The ``OpenWork`` of one visit."""
    return open_work_for_visits([visit])[visit.pk]


class OpenWorkInstructionsError(ValidationError):
    """D-113: a refused move into Complete (or past it) while orders tied to
    the visit are not Done. A ``ValidationError`` keyed on ``status``, so the
    Django admin form shows it next to the status field; ``guard_code`` is
    ``open_work_instructions``.
    """

    def __init__(self, message, work, from_status, to_status):
        self.guard_code = OPEN_WORK_INSTRUCTIONS
        self.guard_message = message
        self.work = work
        self.from_status = from_status
        self.to_status = to_status
        super().__init__({'status': ValidationError(message, code=OPEN_WORK_INSTRUCTIONS)})


def enforce_work_complete_guard(visit, stored_status):
    """Raise ``OpenWorkInstructionsError`` if saving ``visit`` would move it from
    ``stored_status`` into Complete (or past it) while orders tied to it are
    not Done. A new visit (``stored_status`` None) is not a transition.
    ``QuerySet.update(status=...)`` and ``bulk_update()`` bypass ``save()``, so
    they stay unguarded, the same as D-025.
    """
    if stored_status is None:
        return
    if not passes_through_work_complete(stored_status, visit.status):
        return
    work = open_work(visit)
    if work.total:
        raise OpenWorkInstructionsError(
            refusal_message(visit.name, work, to_label=CarrierVisit.status_label(visit.status)),
            work, stored_status, visit.status,
        )
