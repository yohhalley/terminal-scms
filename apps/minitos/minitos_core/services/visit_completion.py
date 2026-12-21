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

import contextvars
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import models

from minitos_core.models import CarrierVisit, ExecutionSkip, Order, OperationalPosition

OPEN_WORK_INSTRUCTIONS = 'open_work_instructions'

# D-113 addendum (Yael, option B, 13 Dec): an admin may override the guard on
# the move to Complete, with a mandatory reason. The reason must be non-blank
# after trimming; this is the minimum length after trimming. 0 until Yael
# decides a minimum (any non-blank reason passes).
WORK_COMPLETE_OVERRIDE_REASON_MIN_LENGTH = 0
# The dedicated permission (CarrierVisit.Meta.permissions). Active superusers
# have it through Django's has_perm; nobody else is granted it in code or data.
OVERRIDE_PERMISSION_CODENAME = 'override_work_complete_guard'
OVERRIDE_PERMISSION = f'minitos_core.{OVERRIDE_PERMISSION_CODENAME}'
OVERRIDE_SOURCE_ADMIN = 'admin'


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


def _work_instructions_text(count):
    # D-126 (Yael, 14 Dec 2026): "N work instructions are not Done" instead of
    # "N orders are not Done"; singular "1 work instruction is not Done".
    return f'{count} work instruction{"" if count == 1 else "s"}'


def blocked_reason(work):
    """The tooltip text of a disabled Record work complete button."""
    return (
        f'Cannot record work complete while {_work_instructions_text(work.total)} '
        f'{"is" if work.total == 1 else "are"} not Done ({work.reasons_text()}).'
    )


def refusal_message(visit_name, work, to_label='Work complete'):
    """The message of the 409 (panel notice and API JSON)."""
    return (
        f'Visit {visit_name} cannot move to {to_label} while {_work_instructions_text(work.total)} '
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


# D-127 (n-1): characters that show nothing. Every Unicode format character
# (category Cf: zero-width space/joiners, word joiner, BOM, soft hyphen, the
# bidi marks...) plus the other default-ignorable or blank-looking code points
# that are not Cf: combining grapheme joiner, Hangul fillers, Khmer inherent
# vowels, variation selectors and the blank Braille pattern.
INVISIBLE_CHARACTERS = frozenset(
    [chr(0x034F), chr(0x115F), chr(0x1160), chr(0x17B4), chr(0x17B5), chr(0x2800),
     chr(0x3164), chr(0xFFA0)]
    + [chr(code) for code in range(0xFE00, 0xFE10)]
)


def visible_text(text):
    """``text`` without whitespace and invisible/format characters (n-1)."""
    return ''.join(
        ch for ch in (text or '')
        if not ch.isspace()
        and ch not in INVISIBLE_CHARACTERS
        and unicodedata.category(ch) != 'Cf'
        and not 0xE0100 <= ord(ch) <= 0xE01EF  # variation selectors supplement
    )


def override_reason_error(reason):
    """The error message for an override reason, or None if it is acceptable.

    The reason is trimmed first; it must be non-blank and at least
    ``WORK_COMPLETE_OVERRIDE_REASON_MIN_LENGTH`` characters long. D-127 (n-1):
    a reason made only of whitespace and invisible or format characters
    (``visible_text`` is empty) counts as blank. There is no maximum length
    (Yael, D-127 3 A); the audit column is a ``TextField``.
    """
    reason = (reason or '').strip()
    if not visible_text(reason):
        return 'Give a reason to override the open-work guard.'
    if len(reason) < WORK_COMPLETE_OVERRIDE_REASON_MIN_LENGTH:
        return (
            f'The override reason must be at least '
            f'{WORK_COMPLETE_OVERRIDE_REASON_MIN_LENGTH} characters long.'
        )
    return None


def can_override(user):
    """True if ``user`` may override the open-work guard (dedicated permission;
    active superusers have every permission)."""
    return bool(user is not None and user.is_active and user.has_perm(OVERRIDE_PERMISSION))


# Request-scoped override (like status_events.status_event_source): set by the
# Django admin around one change-form request, armed by the form once the flag
# and reason are valid, and reset in ``finally``. Nothing is stored on the
# visit, so other saves, other visits and later requests never inherit it.
_override = contextvars.ContextVar('work_complete_override', default=None)


class WorkCompleteOverrideScope:
    """The override of one request. Only armed for one visit, by a permitted user."""

    def __init__(self, user, source):
        self.user = user
        self.source = source
        self.visit_pk = None
        self.reason = None
        self.recorded = False

    def arm(self, visit_pk, reason):
        if not can_override(self.user):
            raise PermissionError('This user may not override the open-work guard.')
        error = override_reason_error(reason)
        if error:
            raise ValueError(error)
        self.visit_pk = visit_pk
        self.reason = reason.strip()

    @property
    def armed(self):
        return self.visit_pk is not None and not self.recorded

    def applies_to(self, visit, stored_status):
        """Only the exact move into Complete of the armed visit, never past it."""
        return (
            self.armed
            and visit.pk == self.visit_pk
            and visit.status == CarrierVisit.COMPLETE
            and passes_through_work_complete(stored_status, visit.status)
            and can_override(self.user)
        )


@contextmanager
def work_complete_override_scope(user, source=OVERRIDE_SOURCE_ADMIN):
    """Open an (unarmed) override scope for the saves inside the block."""
    scope = WorkCompleteOverrideScope(user, source)
    token = _override.set(scope)
    try:
        yield scope
    finally:
        _override.reset(token)


def current_override_scope():
    """The override scope of the current request, or None."""
    return _override.get()


def enforce_work_complete_guard(visit, stored_status):
    """Raise ``OpenWorkInstructionsError`` if saving ``visit`` would move it from
    ``stored_status`` into Complete (or past it) while orders tied to it are
    not Done. A new visit (``stored_status`` None) is not a transition.
    ``QuerySet.update(status=...)`` and ``bulk_update()`` bypass ``save()``, so
    they stay unguarded, the same as D-025.

    D-113 addendum: when an armed admin override scope applies to this exact
    move into Complete, the refusal is lifted and the ``OpenWork`` at that
    moment is returned (the caller records the override). Otherwise returns
    None. D-025 is checked by the caller before this and is never lifted.
    """
    if stored_status is None:
        return None
    if not passes_through_work_complete(stored_status, visit.status):
        return None
    work = open_work(visit)
    if not work.total:
        return None
    scope = current_override_scope()
    if scope is not None and scope.applies_to(visit, stored_status):
        return work
    raise OpenWorkInstructionsError(
        refusal_message(visit.name, work, to_label=CarrierVisit.status_label(visit.status)),
        work, stored_status, visit.status,
    )


def record_work_complete_override(visit, stored_status, work):
    """Write the audit row of an override (call inside the status change's
    transaction, after the save). The open work instructions are left as they
    are: not cancelled, not rolled over (pending Yael)."""
    from minitos_core.models import WorkCompleteOverride

    scope = current_override_scope()
    user = scope.user
    record = WorkCompleteOverride.objects.create(
        carrier_visit=visit,
        from_status=stored_status,
        to_status=visit.status,
        reason=scope.reason,
        overridden_by=user if getattr(user, 'pk', None) else None,
        overridden_by_username=getattr(user, 'get_username', lambda: '')() or '',
        open_count=work.open,
        failed_count=work.failed,
        skipped_count=work.skipped,
        source=scope.source,
    )
    scope.recorded = True
    return record


# D-127 (Yael, 4 A): the open work instructions of a visit that left In
# Operation (forced to Work complete by the override, or Departed) stay open
# and untouched, but they can no longer be released (MiniTOS) or dispatched
# (OES). The tie rules are the ones above (open_work_for_visits): discharge,
# load, the visit's work queues and its vessel slots. Visits before In
# Operation are not covered by this rule.
VISIT_NOT_IN_OPERATION = 'visit_not_in_operation'
CLOSED_VISIT_STATUSES = (CarrierVisit.COMPLETE, CarrierVisit.DEPARTED)
TIED_VISIT_TYPES = (CarrierVisit.VESSEL,)


def _tied_visits_query(order):
    """The ``Q`` over CarrierVisit for the vessel visits ``order`` is tied to, or None."""
    ids = set()
    container = order.container_number if order.container_number_id else None
    if container is not None:
        if order.order_type == Order.MOVE_IN and container.ib_carrier_id:
            ids.add(container.ib_carrier_id)
        if order.order_type == Order.MOVE_OUT and container.ob_carrier_id:
            ids.add(container.ob_carrier_id)
    if order.work_queue_id and order.work_queue.carrier_visit_id:
        ids.add(order.work_queue.carrier_visit_id)
    query = models.Q(pk__in=ids) if ids else None
    for position in (order.from_position, order.to_position):
        if position is None or position.position_kind != OperationalPosition.VESSEL_SLOT:
            continue
        address = position.logical_address if isinstance(position.logical_address, dict) else {}
        name = address.get('carrier_visit')
        if not name:
            continue
        slot = models.Q(name=name)  # CarrierVisit.name is unique
        query = slot if query is None else query | slot
    return query


def tied_vessel_visits(order):
    """The vessel visits ``order`` is tied to (a queryset, by pk)."""
    query = _tied_visits_query(order)
    if query is None:
        return CarrierVisit.objects.none()
    return CarrierVisit.objects.filter(query, visit_type__in=TIED_VISIT_TYPES).order_by('pk')


def vessel_visit_ids_for_order(order):
    """Sorted pks of the vessel visits ``order`` is tied to (the released event's
    ``data.order.carrier_visit_ids``)."""
    return list(tied_vessel_visits(order).values_list('pk', flat=True))


def closed_visits_for_order(order, *, lock=False):
    """The tied vessel visits that are no longer In Operation (Work complete or Departed).

    When ``lock=True`` (inside ``release_order``), every tied vessel visit row
    is locked in ``pk`` order before checking ``CLOSED_VISIT_STATUSES`` in
    Python. Filtering by closed status in SQL would let PostgreSQL READ
    COMMITTED skip a row still committed as ``InOperation`` while a concurrent
    status change or D-113 override is committing ``Complete`` or ``Departed``
    (QA #161 n-1).
    """
    queryset = tied_vessel_visits(order)
    if lock:
        queryset = queryset.select_for_update()
    return [visit for visit in queryset if visit.status in CLOSED_VISIT_STATUSES]


def release_refusal(order, *, lock=False):
    """A ``ValidationError`` (code ``visit_not_in_operation``) if ``order`` is
    tied to a vessel visit that is no longer In Operation, else None."""
    closed = closed_visits_for_order(order, lock=lock)
    if not closed:
        return None
    visits = ', '.join(
        f'{visit.name} is {CarrierVisit.status_label(visit.status)}' for visit in closed
    )
    return ValidationError(
        f'Order {order.pk} cannot be released: vessel visit {visits}. Work instructions '
        'cannot be released once the visit is Work complete or Departed.',
        code=VISIT_NOT_IN_OPERATION,
    )
