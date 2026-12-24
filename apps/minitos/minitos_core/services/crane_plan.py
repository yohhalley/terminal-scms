"""POL-11 (D-098): the "Crane plan" of one vessel visit.

One work queue per crane (a quay crane, STS) per vessel visit. This module
reads the visit's queues and their jobs (``Order`` rows) and returns plain
dicts/lists/strings/ints, so the page can render it and
``vessel_visit_crane_plan_json`` can return it unchanged.

Shape of ``get_vessel_visit_crane_plan(visit)``::

    {
      'visit': {'id', 'name', 'vessel_name', 'voyage_number', 'status', 'status_display'},
      'cranes': [                      # sorted by crane name; queues without a crane last
        {
          'crane': {'id', 'name'} | None,      # None: queue linked to the visit, no crane yet
          'queues': [
            {'id', 'name', 'description', 'is_active', 'job_counts': {...}, 'jobs': [{...}]},
          ],
          'job_counts': {...},         # sum over the crane's queues
        },
      ],
      'job_counts': {...},             # sum over every queue of the visit
    }

When ``page_size`` is provided (e.g. ``page_size=20``, used by the discharge list
page and paginated ``crane-plan.json`` polls), each queue slices its ``jobs`` to
one page (clamped to ``1..total_pages``) and includes a ``pagination`` dict::

    {'page': 1, 'page_size': 20, 'total_jobs': 45, 'total_pages': 3, 'start': 1, 'end': 20}

Active move (SME post-merge note on PR #189): a queue's *active page* is the
page holding its first not-completed move, i.e. the first job still to do:
``planned``, ``released`` or ``in_progress`` (the same statuses that make up
"Remaining" in the UI). ``complete``, ``cancelled``, ``failed`` and ``draft``
jobs are not the active move. When ``page_size`` is given, each queue's
``pagination`` also carries ``active_page`` (1-based, or ``null`` when the queue
has no such move). A queue without an explicit ``qp`` entry opens on its
``active_page`` (page 1 when it is ``null``); an explicit ``qp`` entry always
wins, so live polls can pin the page the user is browsing.

``job_counts`` always has every key of ``JOB_COUNT_KEYS``: ``planned``,
``released``, ``in_progress``, ``done`` (Order ``complete``), plus ``draft``,
``failed``, ``cancelled`` so no job is dropped, and ``total`` (the sum of all
the others). Jobs are in sequence: ``priority`` ascending (lowest is released
and dispatched first), then order id; ``sequence`` is the 1-based place in the
queue and also counts failed and cancelled jobs.

Query count is flat: visit queues, then their jobs (with the container, ISO
type, CHE and the positions joined in), then the vessel slots (two queries,
``services.vessel_slots``), whatever the number of cranes, queues and jobs.
"""

from collections import defaultdict
from math import ceil

from django.db import models

from minitos_core import demo_display
from minitos_core.models import Order, WorkQueue
from minitos_core.services.vessel_slots import vessel_slots_for

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 200

# Order.status -> job_counts key. Statuses not named here keep their own name.
STATUS_BUCKET = {Order.COMPLETE: 'done'}
# Statuses of a move that is still to do; the first such job is the queue's active move.
ACTIVE_MOVE_STATUSES = frozenset({Order.PLANNED, Order.RELEASED, Order.IN_PROGRESS})
# Python refuses int() on ASCII digit strings longer than 4,300 digits; no page or id is longer than this.
MAX_INT_DIGITS = 18
JOB_COUNT_KEYS = (
    Order.PLANNED, Order.RELEASED, Order.IN_PROGRESS, 'done',
    Order.DRAFT, Order.FAILED, Order.CANCELLED, 'total',
)


def empty_job_counts():
    return {key: 0 for key in JOB_COUNT_KEYS}


def _count(counts, status):
    counts[STATUS_BUCKET.get(status, status)] += 1
    counts['total'] += 1


def _add_counts(target, source):
    for key in JOB_COUNT_KEYS:
        target[key] += source[key]


def parse_page_size(value):
    """Parse an optional positive ASCII integer page_size (clamped to MAX_PAGE_SIZE), or None."""
    if value is None or value == '':
        return None
    text = str(value).strip()
    if not text or not text.isascii() or not text.isdigit():
        return DEFAULT_PAGE_SIZE
    if len(text) > MAX_INT_DIGITS:
        # e.g. a 5,000-digit value: never hand it to int() (ValueError -> HTTP 500).
        return MAX_PAGE_SIZE
    size = int(text)
    if size < 1:
        return DEFAULT_PAGE_SIZE
    return min(size, MAX_PAGE_SIZE)


def parse_queue_pages(value):
    """Parse ``qp`` query param like ``"21:2,22:3"`` into ``{21: 2, 22: 3}``.

    Invalid entries or non-positive page numbers are ignored (defaulting to page 1).
    """
    pages = {}
    if not value:
        return pages
    for item in str(value).split(','):
        if ':' not in item:
            continue
        qid_raw, page_raw = item.split(':', 1)
        qid_raw, page_raw = qid_raw.strip(), page_raw.strip()
        if len(qid_raw) > MAX_INT_DIGITS or len(page_raw) > MAX_INT_DIGITS:
            continue  # oversized digits are ignored (and never passed to int())
        if qid_raw.isascii() and qid_raw.isdigit() and page_raw.isascii() and page_raw.isdigit():
            qid = int(qid_raw)
            page = int(page_raw)
            if qid > 0 and page >= 1:
                pages[qid] = page
    return pages


def _job(order, sequence, slots):
    container_visit = order.container_number
    unit = container_visit.container_number if container_visit is not None else None
    number = container_visit.container_number_id if container_visit is not None else None
    stow = slots.get(container_visit.pk) if container_visit is not None else None
    return {
        'sequence': sequence,
        'order_id': order.pk,
        'priority': order.priority,
        'order_type': order.order_type,
        'status': order.status,
        'status_display': order.get_status_display(),
        'container_visit_id': container_visit.pk if container_visit is not None else None,
        'container_number': number,
        'container_number_display': demo_display.format_container_number(number),
        'iso_type': unit.iso_type.iso_type if unit is not None and unit.iso_type_id else None,
        'vessel_slot': stow,
        'vessel_slot_display': demo_display.format_vessel_slot(stow),
        'from_position': order.from_position.code if order.from_position_id else None,
        'to_position': order.to_position.code if order.to_position_id else None,
        'current_che': (
            container_visit.current_che.name
            if container_visit is not None and container_visit.current_che_id else None
        ),
        'released_at': order.released_at.isoformat() if order.released_at else None,
        'completed_at': order.completed_at.isoformat() if order.completed_at else None,
    }


def _assemble_plan(visit, by_crane):
    cranes = []
    total = empty_job_counts()
    for crane_queues in by_crane.values():
        crane = crane_queues[0]['_crane']
        crane_queues.sort(key=lambda queue: (queue['name'], queue['id']))
        crane_counts = empty_job_counts()
        for queue in crane_queues:
            del queue['_crane']
            _add_counts(crane_counts, queue['job_counts'])
        _add_counts(total, crane_counts)
        cranes.append({
            'crane': {'id': crane.pk, 'name': crane.name} if crane is not None else None,
            'queues': crane_queues,
            'job_counts': crane_counts,
        })
    cranes.sort(key=lambda item: (item['crane'] is None, item['crane']['name'] if item['crane'] else ''))
    return {
        'visit': {
            'id': visit.pk, 'name': visit.name, 'vessel_name': visit.vessel_name,
            'voyage_number': visit.voyage_number, 'status': visit.status,
            'status_display': visit.get_status_display(),
        },
        'cranes': cranes,
        'job_counts': total,
    }


def _get_paginated_crane_plan(visit, page_size, queue_pages):
    page_size = max(1, min(int(page_size), MAX_PAGE_SIZE))
    requested_pages = queue_pages or {}
    queues = list(
        WorkQueue.objects.filter(carrier_visit=visit)
        .select_related('crane')
    )
    queue_ids = [queue.pk for queue in queues]
    counts_by_queue = {qid: empty_job_counts() for qid in queue_ids}
    ids_by_queue = {qid: [] for qid in queue_ids}
    first_active_index = {qid: None for qid in queue_ids}
    if queue_ids:
        for qid, order_id, status in (
            Order.objects.filter(work_queue_id__in=queue_ids)
            .order_by('priority', 'pk')
            .values_list('work_queue_id', 'pk', 'status')
        ):
            _count(counts_by_queue[qid], status)
            ids_by_queue[qid].append(order_id)
            if first_active_index[qid] is None and status in ACTIVE_MOVE_STATUSES:
                first_active_index[qid] = len(ids_by_queue[qid])

    slices = {}
    needed_order_ids = []
    for queue in queues:
        counts = counts_by_queue[queue.pk]
        total_jobs = counts['total']
        total_pages = max(1, ceil(total_jobs / page_size))
        active_index = first_active_index[queue.pk]
        active_page = None
        if active_index is not None:
            active_page = max(1, min(ceil(active_index / page_size), total_pages))
        default_page = active_page or 1
        raw_page = requested_pages.get(queue.pk, default_page)
        try:
            page = int(raw_page)
        except (TypeError, ValueError):
            page = default_page
        page = max(1, min(page, total_pages))
        offset = (page - 1) * page_size
        slice_ids = ids_by_queue[queue.pk][offset:offset + page_size]
        start = offset + 1 if slice_ids else 0
        end = offset + len(slice_ids)
        slices[queue.pk] = (
            offset,
            slice_ids,
            {
                'page': page,
                'page_size': page_size,
                'total_jobs': total_jobs,
                'total_pages': total_pages,
                'start': start,
                'end': end,
                'active_page': active_page,
            },
        )
        needed_order_ids.extend(slice_ids)

    orders_by_id = {}
    if needed_order_ids:
        orders_by_id = {
            order.pk: order
            for order in Order.objects.filter(pk__in=needed_order_ids).select_related(
                'container_number__container_number__iso_type',
                'container_number__current_che',
                'container_number__ib_carrier',
                'from_position', 'to_position',
            )
        }
    container_visits = [
        order.container_number for order in orders_by_id.values()
        if order.container_number_id is not None
    ]
    slots = vessel_slots_for(container_visits)

    by_crane = defaultdict(list)
    for queue in queues:
        offset, slice_ids, pagination = slices[queue.pk]
        jobs = [
            _job(orders_by_id[order_id], offset + idx, slots)
            for idx, order_id in enumerate(slice_ids, start=1)
            if order_id in orders_by_id
        ]
        by_crane[queue.crane_id].append({
            'id': queue.pk, 'name': queue.name, 'description': queue.description,
            'is_active': queue.is_active, 'job_counts': counts_by_queue[queue.pk],
            'jobs': jobs, 'pagination': pagination, '_crane': queue.crane,
        })
    return _assemble_plan(visit, by_crane)


def get_vessel_visit_crane_plan(visit, *, page_size=None, queue_pages=None):
    """The crane plan of ``visit`` (a ``CarrierVisit``); see the module docstring."""
    if page_size is not None:
        return _get_paginated_crane_plan(visit, page_size, queue_pages)

    queues = list(
        WorkQueue.objects.filter(carrier_visit=visit)
        .select_related('crane')
        .prefetch_related(models.Prefetch(
            'orders',
            queryset=Order.objects.select_related(
                'container_number__container_number__iso_type',
                'container_number__current_che',
                'container_number__ib_carrier',
                'from_position', 'to_position',
            ).order_by('priority', 'pk'),
            to_attr='plan_jobs',
        ))
    )
    container_visits = [
        order.container_number for queue in queues for order in queue.plan_jobs
        if order.container_number_id is not None
    ]
    slots = vessel_slots_for(container_visits)

    by_crane = defaultdict(list)
    for queue in queues:
        counts = empty_job_counts()
        jobs = []
        for sequence, order in enumerate(queue.plan_jobs, start=1):
            _count(counts, order.status)
            jobs.append(_job(order, sequence, slots))
        by_crane[queue.crane_id].append({
            'id': queue.pk, 'name': queue.name, 'description': queue.description,
            'is_active': queue.is_active, 'job_counts': counts, 'jobs': jobs,
            '_crane': queue.crane,
        })
    return _assemble_plan(visit, by_crane)
