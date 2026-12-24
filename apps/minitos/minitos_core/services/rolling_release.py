"""D-138 Track 2: MiniTOS rolling release batch per QC work queue.

Spec: ``Dev Team Notes/Design/SME-D-138-look-ahead-spec.md`` (Rabbid Racoon).

``DISCHARGE_RELEASE_MODE`` (env, default ``manual``) keeps today's behaviour:
nothing is released unless an operator or the scenario does it. In ``rolling``
mode each QC work queue keeps at most ``DISCHARGE_RELEASE_BATCH_SIZE`` *open
released* discharge orders (``released`` + ``in_progress``) and is topped up
from the next ``planned`` orders of that queue, in ``priority``, ``pk`` order,
through ``release_order`` (same guards, outbox events and idempotency as the
manual controls).

Top-up triggers:
* the vessel visit moves to ``InOperation`` (after TCL-010 discharge planning);
* a discharge order of the queue ends (``complete``, ``failed``, ``cancelled``).

Release next / Release all stay explicit operator overrides and may push the
open count above the batch; top-up then simply waits until it drops below.
A closed visit (Work complete / Departed) stops rolling quietly.
"""

import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from minitos_core.models import CarrierVisit, Order
from minitos_core.services import visit_completion
from minitos_core.services.order_execution import release_order

logger = logging.getLogger(__name__)

MANUAL = 'manual'
ROLLING = 'rolling'
DEFAULT_BATCH_SIZE = 10
MIN_BATCH_SIZE = 1
MAX_BATCH_SIZE = 100
OPEN_RELEASED_STATUSES = (Order.RELEASED, Order.IN_PROGRESS)
ENDED_STATUSES = (Order.COMPLETE, Order.FAILED, Order.CANCELLED)


def release_mode():
    mode = str(getattr(settings, 'DISCHARGE_RELEASE_MODE', MANUAL) or MANUAL).strip().lower()
    if mode not in {MANUAL, ROLLING}:
        logger.warning(
            'Unknown DISCHARGE_RELEASE_MODE %r; using %r (D-138 Track 2).', mode, MANUAL,
        )
        return MANUAL
    return mode


def rolling_enabled():
    return release_mode() == ROLLING


def batch_size():
    raw = getattr(settings, 'DISCHARGE_RELEASE_BATCH_SIZE', DEFAULT_BATCH_SIZE)
    try:
        size = int(raw)
    except (TypeError, ValueError):
        size = None
    if size is None or not MIN_BATCH_SIZE <= size <= MAX_BATCH_SIZE:
        logger.warning(
            'DISCHARGE_RELEASE_BATCH_SIZE %r is not in %s..%s; using %s (D-138 Track 2).',
            raw, MIN_BATCH_SIZE, MAX_BATCH_SIZE, DEFAULT_BATCH_SIZE,
        )
        return DEFAULT_BATCH_SIZE
    return size


def _visit_discharge_orders(visit):
    return Order.objects.filter(
        order_type=Order.MOVE_IN, container_number__ib_carrier=visit,
    )


def _top_up_queue(visit, queue_id, size):
    """Top up one work queue of ``visit``; returns the released order ids."""
    queue_orders = _visit_discharge_orders(visit)
    if queue_id is None:
        queue_orders = queue_orders.filter(work_queue__isnull=True)
    else:
        queue_orders = queue_orders.filter(work_queue_id=queue_id)
    released = []
    # Lock the queue's discharge orders so concurrent top-ups (two completion
    # callbacks) serialize and never overshoot the batch together. Lock order
    # stays Order -> CarrierVisit, as in release_order / discharge_release, so
    # there is no ABBA deadlock with manual releases or visit transitions.
    locked = list(
        queue_orders.select_for_update(of=('self',))
        .order_by('priority', 'pk')
        .values_list('pk', 'status')
    )
    open_count = sum(1 for _pk, status in locked if status in OPEN_RELEASED_STATUSES)
    planned = [pk for pk, status in locked if status == Order.PLANNED]
    slots = min(size - open_count, size, len(planned))
    for order_id in planned:
        if slots <= 0:
            break
        try:
            # Savepoint: one refused order (e.g. no active route) is skipped and
            # the next eligible planned order fills the slot instead.
            with transaction.atomic():
                release_order(order_id)
        except ValidationError as error:
            if getattr(error, 'code', None) == visit_completion.VISIT_NOT_IN_OPERATION:
                logger.info(
                    'D-138 rolling release stopped for visit %s: %s',
                    visit.name, '; '.join(error.messages),
                )
                break
            logger.warning(
                'D-138 rolling release skipped order %s: %s',
                order_id, '; '.join(error.messages),
            )
            continue
        released.append(order_id)
        slots -= 1
    return released


def top_up_visit(visit):
    """Top up every QC work queue of ``visit`` in rolling mode.

    ``visit`` may be a ``CarrierVisit`` or its pk. Returns the released order
    ids (empty in manual mode, for a closed visit, or when nothing is due).
    Never raises a release refusal: rolling release is a background top-up.
    """
    if not rolling_enabled():
        return []
    visit_id = visit.pk if isinstance(visit, CarrierVisit) else int(visit)
    released = []
    try:
        with transaction.atomic():
            visit = CarrierVisit.objects.get(pk=visit_id)
            if visit.status in visit_completion.CLOSED_VISIT_STATUSES:
                return []
            size = batch_size()
            queue_ids = list(
                _visit_discharge_orders(visit)
                .order_by('work_queue_id')
                .values_list('work_queue_id', flat=True)
                .distinct()
            )
            for queue_id in queue_ids:
                released.extend(_top_up_queue(visit, queue_id, size))
    except Exception:  # noqa: BLE001 - a top-up must never break its trigger.
        logger.exception('D-138 rolling release top-up for visit %s failed.', visit_id)
        return []
    if released:
        logger.info(
            'D-138 rolling release: visit %s released orders %s.', visit.name, released,
        )
    return released


def on_visit_in_operation(visit):
    """Trigger: the visit moved to InOperation (discharge orders now exist)."""
    if rolling_enabled():
        top_up_visit(visit.pk)


def on_order_ended(order, previous_status):
    """Trigger: a discharge order reached complete / failed / cancelled.

    The top-up is deferred with ``transaction.on_commit`` so it runs only
    after the execution-event transaction commits (and never if it rolls
    back). Running it inside that transaction kept the ending order's
    ``SELECT FOR UPDATE`` lock while ``_top_up_queue`` locks the whole QC
    queue in ``priority, pk`` order, so two concurrent endings in one queue
    could ABBA-deadlock on PostgreSQL (QA PR #184 m1). In autocommit mode
    (no open transaction) Django runs the callback immediately.
    """
    if not rolling_enabled():
        return
    if order.order_type != Order.MOVE_IN:
        return
    if order.status not in ENDED_STATUSES or previous_status in ENDED_STATUSES:
        return
    order_id = order.pk
    transaction.on_commit(lambda: _top_up_after_order_ended(order_id))


def _top_up_after_order_ended(order_id):
    """on_commit body: top up the visit of the ended discharge order."""
    try:
        visit_id = (
            Order.objects.filter(pk=order_id)
            .values_list('container_number__ib_carrier_id', flat=True)
            .first()
        )
        if visit_id is None:
            return
        top_up_visit(visit_id)
    except Exception:  # noqa: BLE001 - the ending already committed; never raise into it.
        logger.exception('D-138 rolling release after order %s ended failed.', order_id)
