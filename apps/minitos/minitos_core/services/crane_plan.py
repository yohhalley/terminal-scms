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

from django.db import models

from minitos_core import demo_display
from minitos_core.models import Order, WorkQueue
from minitos_core.services.vessel_slots import vessel_slots_for

# Order.status -> job_counts key. Statuses not named here keep their own name.
STATUS_BUCKET = {Order.COMPLETE: 'done'}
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


def get_vessel_visit_crane_plan(visit):
    """The crane plan of ``visit`` (a ``CarrierVisit``); see the module docstring."""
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

    cranes = []
    total = empty_job_counts()
    for crane_id, crane_queues in by_crane.items():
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
