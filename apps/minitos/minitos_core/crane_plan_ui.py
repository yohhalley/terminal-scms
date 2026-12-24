"""POL-11 FE (D-098): the words and the view model of the "Crane plan & work queues" section.

``services/crane_plan.py`` returns the plan as plain data (also served by
``crane-plan.json``). This module turns it into what the page prints, and it is
the one place for the UI copy. ``static/crane_plan_live.js`` gets the same
words through ``ui_config()`` (a ``json_script`` in the page) and applies the same
rules to the polled JSON, so the server-rendered page and the live page read
the same.

UI copy (SME review of PR #95, Rabbid):

- Move types: ``IN`` is "Discharge", ``OT`` is "Load" (never "Move In" /
  "Move Out"). Other codes get their plain name or a clean fallback.
- One word for a finished job everywhere: "Done" (the JSON key is ``done``, the
  Order status is ``complete``; both read "Done" in counts and in status pills).
- "Remaining" = planned + released + in progress: the moves still to do. Draft,
  failed and cancelled jobs are not remaining; their chips show only when non-zero.
- The crane column is "Quay crane (QC)".
"""

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone as django_timezone

from . import demo_display

CRANE_COLUMN_LABEL = 'Quay crane (QC)'
UNASSIGNED_CRANE_LABEL = 'Unassigned crane'
MISSING = demo_display.MISSING_VALUE
TIME_FORMAT = demo_display.TIME_FORMAT
STAMP_FORMAT = '%H:%M:%S'

ORDER_TYPE_LABELS = {
    'IN': 'Discharge',
    'OT': 'Load',
    'HK': 'Housekeeping',
    'SF': 'Shift',
}
ORDER_TYPE_FALLBACK = 'Other move'

# Order status -> the word on the pill. ``complete`` and ``done`` both read "Done".
STATUS_LABELS = {
    'planned': 'Planned',
    'released': 'Released',
    'in_progress': 'In progress',
    'complete': 'Done',
    'done': 'Done',
    'draft': 'Draft',
    'failed': 'Failed',
    'cancelled': 'Cancelled',
}

# Chips that always show, in order, then the ones that show only when non-zero.
ALWAYS_COUNTS = ('planned', 'released', 'in_progress', 'done', 'remaining', 'total')
WHEN_NONZERO_COUNTS = ('draft', 'failed', 'cancelled')
COUNT_LABELS = {
    'planned': 'Planned', 'released': 'Released', 'in_progress': 'In progress', 'done': 'Done',
    'remaining': 'Remaining', 'total': 'Total',
    'draft': 'Draft', 'failed': 'Failed', 'cancelled': 'Cancelled',
}
REMAINING_FROM = ('planned', 'released', 'in_progress')


def ui_config(location):
    """The words and the display zone the live script needs (rendered as JSON in the page)."""
    return {
        'crane_column_label': CRANE_COLUMN_LABEL,
        'unassigned_crane_label': UNASSIGNED_CRANE_LABEL,
        'order_type_labels': ORDER_TYPE_LABELS,
        'order_type_fallback': ORDER_TYPE_FALLBACK,
        'status_labels': STATUS_LABELS,
        'count_labels': COUNT_LABELS,
        'always_counts': list(ALWAYS_COUNTS),
        'when_nonzero_counts': list(WHEN_NONZERO_COUNTS),
        'remaining_from': list(REMAINING_FROM),
        'missing': MISSING,
        'timezone': _zone_name(location),
    }


def _zone_name(location):
    name = demo_display.display_timezone_name(location)
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return 'UTC'
    return name


def utc_offset_text(local_value):
    offset = local_value.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = '-' if minutes < 0 else '+'
    hours, minutes = divmod(abs(minutes), 60)
    return f'UTC{sign}{hours:02d}:{minutes:02d}'


def local_time(iso_value, location):
    """``(YYYY-MM-DD HH:MM, UTC+01:00)`` of an ISO time at ``location``; ``('-', '')`` when empty."""
    if not iso_value:
        return MISSING, ''
    try:
        value = datetime.fromisoformat(iso_value)
    except (TypeError, ValueError):
        return str(iso_value), ''
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo('UTC'))
    local_value = value.astimezone(ZoneInfo(_zone_name(location)))
    return local_value.strftime(TIME_FORMAT), utc_offset_text(local_value)


def server_stamp(location, now=None):
    """``(HH:MM:SS, zone label)`` of the render, e.g. ``('09:41:07', 'Europe/Madrid (UTC+01:00)')``."""
    zone_name = _zone_name(location)
    local_value = (now or django_timezone.now()).astimezone(ZoneInfo(zone_name))
    offset = utc_offset_text(local_value)
    return local_value.strftime(STAMP_FORMAT), offset if zone_name == 'UTC' else f'{zone_name} ({offset})'


def order_type_label(code):
    if not code:
        return MISSING
    return ORDER_TYPE_LABELS.get(code) or f'{ORDER_TYPE_FALLBACK} ({code})'


def status_label(status, status_display=None):
    return STATUS_LABELS.get(status) or status_display or status or MISSING


def count_items(counts):
    """The count chips of one level: ``[{'key', 'label', 'value'}]`` (see ``ALWAYS_COUNTS``)."""
    values = dict(counts)
    values['remaining'] = sum(values.get(key, 0) for key in REMAINING_FROM)
    items = [{'key': key, 'label': COUNT_LABELS[key], 'value': values.get(key, 0)} for key in ALWAYS_COUNTS]
    items += [
        {'key': key, 'label': COUNT_LABELS[key], 'value': values[key]}
        for key in WHEN_NONZERO_COUNTS if values.get(key, 0)
    ]
    return items


def _job_view(job, location):
    released, released_zone = local_time(job.get('released_at'), location)
    completed, completed_zone = local_time(job.get('completed_at'), location)
    return {
        'sequence': job['sequence'],
        'order_id': job['order_id'],
        'container': job.get('container_number_display') or MISSING,
        'iso_type': job.get('iso_type') or MISSING,
        'move': order_type_label(job.get('order_type')),
        'slot': job.get('vessel_slot_display') or MISSING,
        'from_position': job.get('from_position') or MISSING,
        'to_position': job.get('to_position') or MISSING,
        'current_che': job.get('current_che') or MISSING,
        'status': job.get('status') or '',
        'status_label': status_label(job.get('status'), job.get('status_display')),
        'released': released, 'released_zone': released_zone,
        'completed': completed, 'completed_zone': completed_zone,
    }



def _pagination_view(pagination):
    """Pager view model for one queue, or None when unpaged."""
    if not pagination:
        return None
    total_jobs = int(pagination.get('total_jobs', 0))
    total_pages = max(1, int(pagination.get('total_pages', 1)))
    page = max(1, min(int(pagination.get('page', 1)), total_pages))
    start = int(pagination.get('start', 0))
    end = int(pagination.get('end', 0))
    summary = f'Showing {start}\u2013{end} of {total_jobs} moves \u00b7 Page {page} of {total_pages}' if total_jobs else '0 moves'
    raw_active = pagination.get('active_page')
    try:
        active_page = int(raw_active) if raw_active is not None else None
    except (TypeError, ValueError):
        active_page = None
    if active_page is not None and not 1 <= active_page <= total_pages:
        active_page = None
    # "Jump to active" shows only on a multi-page queue that has an active move on another page.
    show_jump = active_page is not None and total_pages > 1 and active_page != page
    return {
        'page': page,
        'page_size': int(pagination.get('page_size', 20)),
        'total_jobs': total_jobs,
        'total_pages': total_pages,
        'start': start,
        'end': end,
        'has_prev': page > 1,
        'prev_page': max(1, page - 1),
        'has_next': page < total_pages,
        'next_page': min(total_pages, page + 1),
        'page_options': list(range(1, total_pages + 1)),
        'summary': summary,
        'active_page': active_page,
        'show_jump': show_jump,
    }

def build_view(plan, location):
    """What the section template prints: counts and the crane > queue > job tree with display text."""
    cranes = []
    for item in plan['cranes']:
        crane = item['crane']
        cranes.append({
            'key': f"crane-{crane['id']}" if crane else 'unassigned',
            'name': crane['name'] if crane else None,
            'counts': count_items(item['job_counts']),
            'queues': [{
                'id': queue['id'],
                'name': queue['name'],
                'description': queue.get('description') or '',
                'is_active': bool(queue.get('is_active')),
                'counts': count_items(queue['job_counts']),
                'jobs': [_job_view(job, location) for job in queue['jobs']],
                'pagination': _pagination_view(queue.get('pagination')),
            } for queue in item['queues']],
        })
    return {'counts': count_items(plan['job_counts']), 'cranes': cranes}
