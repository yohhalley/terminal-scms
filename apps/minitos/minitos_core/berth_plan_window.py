"""POL-5: which week the berth plan opens on, and the "Go to visit" list.

The berth plan used to open on today, so a visit planned weeks away (the
import_v1 seed's V001 on 25 Oct 2026) was off-screen until the planner
clicked through the weeks. The plan now opens on the week (Monday, terminal
time) of the earliest visit that has not departed yet:

* only ``Departed`` is "gone": Created, Announced, Arrived, InOperation and
  Complete (cargo done, still alongside) are all still on the berth plan;
* the visit's plan time is its ETA (what the plan draws from), or its ATA
  when no ETA is set;
* visits with a planned berth win over visits without one, because only they
  can be drawn;
* no such visit: today, as before.

Explicit query parameters override the default: ``?start=YYYY-MM-DD`` opens
the plan on that day and ``?visit=<id>`` on that visit's week, with the visit
highlighted. ``static/berth_plan_helpers.js`` applies the same rule in the
browser (``openingPlanStart``) for the "Go to visit" control.
"""
from datetime import date, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone as django_timezone

from .models import CarrierVisit

# Statuses that keep a visit on the berth plan's opening-week search.
ACTIVE_EXCLUDED_STATUSES = (CarrierVisit.DEPARTED,)

SOURCE_START_PARAM = 'start'
SOURCE_VISIT_PARAM = 'visit'
SOURCE_EARLIEST_ACTIVE = 'earliest-active-visit'
SOURCE_TODAY = 'today'

# English abbreviations, same as berth_plan_helpers.js (locale-independent).
WEEKDAYS = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')
MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')


def terminal_zone(location):
    try:
        return ZoneInfo(location.timezone or 'UTC')
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo('UTC')


def visit_plan_time(visit):
    """The instant the berth plan places a visit at: ETA, else ATA."""
    return visit.eta or visit.ata


def week_start(day):
    """Monday of the ISO week containing ``day``."""
    return day - timedelta(days=day.weekday())


def earliest_active_visit(visits):
    candidates = [
        visit for visit in visits
        if visit.status not in ACTIVE_EXCLUDED_STATUSES and visit_plan_time(visit) is not None
    ]
    berthed = [visit for visit in candidates if visit.planned_berth_id]
    pool = berthed or candidates
    if not pool:
        return None
    return min(pool, key=lambda visit: (visit_plan_time(visit), visit.name))


def _parse_start(value):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _parse_visit_id(value):
    """Return an int visit id, or None when the query value is not a base-10 integer.

    ``str.isdigit()`` is true for some non-ASCII digits (for example the
    superscript ``²``) that ``int()`` then rejects with ``ValueError``.
    """
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def initial_plan_window(location, visits, params, *, now=None):
    """Return ``{'start': date, 'source': str, 'focus_visit_id': int|None}``."""
    zone = terminal_zone(location)
    now = now or django_timezone.now()
    explicit = _parse_start(params.get(SOURCE_START_PARAM))
    if explicit:
        return {'start': explicit, 'source': SOURCE_START_PARAM, 'focus_visit_id': None}
    visit_id = _parse_visit_id(params.get(SOURCE_VISIT_PARAM))
    if visit_id is not None:
        chosen = next((visit for visit in visits if visit.pk == visit_id), None)
        if chosen is not None and visit_plan_time(chosen) is not None:
            day = visit_plan_time(chosen).astimezone(zone).date()
            return {'start': week_start(day), 'source': SOURCE_VISIT_PARAM, 'focus_visit_id': chosen.pk}
    earliest = earliest_active_visit(visits)
    if earliest is not None:
        day = visit_plan_time(earliest).astimezone(zone).date()
        return {'start': week_start(day), 'source': SOURCE_EARLIEST_ACTIVE, 'focus_visit_id': earliest.pk}
    return {'start': now.astimezone(zone).date(), 'source': SOURCE_TODAY, 'focus_visit_id': None}


def goto_visit_options(location, visits):
    """Rows for the "Go to visit" select: every visit with a plan time, by time.

    The label matches ``visitOptionLabel`` in ``berth_plan_helpers.js``
    (``V001 · BERTH-01 · Sun 25 Oct 00:00``, terminal time; Departed visits
    are marked so the planner sees why they are not the default week).
    """
    zone = terminal_zone(location)
    rows = []
    for visit in sorted(
        (visit for visit in visits if visit_plan_time(visit) is not None),
        key=lambda visit: (visit_plan_time(visit), visit.name),
    ):
        local = visit_plan_time(visit).astimezone(zone)
        parts = [visit.name]
        if visit.planned_berth_id:
            parts.append(visit.planned_berth.name)
        parts.append(
            f'{WEEKDAYS[local.weekday()]} {local.strftime("%d")} {MONTHS[local.month - 1]} {local.strftime("%H:%M")}'
        )
        label = ' · '.join(parts)
        if visit.status == CarrierVisit.DEPARTED:
            label += ' (Departed)'
        rows.append({
            'id': visit.pk,
            'label': label,
            'week_start': week_start(local.date()).isoformat(),
            'departed': visit.status == CarrierVisit.DEPARTED,
        })
    return rows
