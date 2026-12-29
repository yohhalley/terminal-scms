"""POL-7 UI (D-099, D-100): presentation of the terminal Inventory page.

The page (``views.terminal_inventory_view``, ``templates/terminal_inventory.html``)
is server-rendered from ``services.inventory.get_terminal_inventory`` so it works
on first paint and with JavaScript off; ``static/inventory_page.js`` then keeps it
live from ``/terminals/<id>/inventory.json`` (the same dict) and renders rows with
the same markup and the same time format as here.

Display rules (shared with the JS, kept in step by tests on both sides):

- Times are in the terminal zone (``Location.timezone``; an unknown or empty zone
  is UTC) as ``YYYY-MM-DD HH:MM`` plus a zone label with the UTC offset *at that
  instant*: ``Europe/Madrid (UTC+02:00)``, or plain ``UTC+00:00`` for UTC (the
  POL-8 / #54 QA N3 label, so the autumn fall-back hour is unambiguous). A
  missing time is ``-`` with no zone label.
- Missing values are ``-`` (``demo_display.MISSING_VALUE``, D-077).
- Hand-edited query strings never 500: an unknown ``tab`` falls back to
  ``in_terminal`` and a ``page`` that is not a plain ASCII positive integer
  (``abc``, ``0``, ``²``) reads as 1; a page past the end is the last page
  (the service clamps it).

This module adds no queries: everything comes from the service's dict.
"""

from datetime import datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone as django_timezone

from . import demo_display
from .services import inventory

MISSING = demo_display.MISSING_VALUE
TIME_FORMAT = demo_display.TIME_FORMAT
POLL_INTERVAL_MS = 5000
# Digit strings longer than this are never handed to ``int()`` (Python rejects
# more than 4,300 digits with ValueError); same limit as ``crane_plan.MAX_INT_DIGITS``.
MAX_PAGE_DIGITS = 18


def display_zone(zone_name):
    """``(name, ZoneInfo)`` for a terminal zone name; empty or unknown is UTC."""
    if zone_name:
        try:
            return zone_name, ZoneInfo(zone_name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return 'UTC', ZoneInfo('UTC')


def utc_offset_text(local_value):
    offset = local_value.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = '-' if minutes < 0 else '+'
    hours, minutes = divmod(abs(minutes), 60)
    return f'UTC{sign}{hours:02d}:{minutes:02d}'


def zone_label(local_value, zone_name):
    offset = utc_offset_text(local_value)
    return offset if zone_name == 'UTC' else f'{zone_name} ({offset})'


def format_time(value, zone_name):
    """``{'text', 'zone'}`` for an aware datetime or ISO string; missing is ``-`` with no zone."""
    if not value:
        return {'text': MISSING, 'zone': ''}
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    name, zone = display_zone(zone_name)
    local_value = value.astimezone(zone)
    return {'text': local_value.strftime(TIME_FORMAT), 'zone': zone_label(local_value, name)}


def updated_stamp(zone_name, now=None):
    """``Updated HH:MM:SS <zone label>`` in the terminal zone."""
    name, zone = display_zone(zone_name)
    local_value = (now or django_timezone.now()).astimezone(zone)
    return f'Updated {local_value:%H:%M:%S} {zone_label(local_value, name)}'


def parse_tab(value):
    return value if value in inventory.TAB_STATUSES else inventory.DEFAULT_TAB


def parse_page(value):
    """A plain ASCII positive integer, else 1 (``str.isdigit`` accepts ``²``; ``int`` does not).

    More than ``MAX_PAGE_DIGITS`` significant digits (leading zeros ignored) is a
    page past the end, so it reads as a number no list can reach and the pager
    shows the last page, like any other page past the end.
    """
    text = (value or '').strip()
    if not text or not text.isascii() or not text.isdigit():
        return 1
    digits = text.lstrip('0')
    if len(digits) > MAX_PAGE_DIGITS:
        return 10 ** MAX_PAGE_DIGITS
    return max(1, int(digits or '0'))


def departed_window_text(days):
    return f'last {days} day' if days == 1 else f'last {days} days'


def page_query(tab, search='', page=1):
    """``?tab=..&q=..&page=..``: ``q`` only when set, ``page`` only past 1 (the JS builds the same)."""
    params = [('tab', tab)]
    if search:
        params.append(('q', search))
    if page and page > 1:
        params.append(('page', str(page)))
    return '?' + urlencode(params)


def summary_text(data):
    total, page, size = data['total'], data['page'], data['page_size']
    first = (page - 1) * size + 1 if total else 0
    last = min(page * size, total)
    return f'Showing {first}\u2013{last} of {total} \u00b7 Page {page} of {data["total_pages"]}'


def empty_text(data):
    if data['search']:
        return f'No containers matching \u201c{data["search"]}\u201d on this tab.'
    if data['tab'] == inventory.TAB_DEPARTED:
        return f'No containers departed in the {departed_window_text(data["departed_window_days"])}.'
    return 'No containers in this tab.'


def status_class(status):
    return 'status-' + ''.join(ch for ch in str(status).lower() if ch.isalnum())


def present_row(row, zone_name):
    return {
        **row,
        'status_class': status_class(row['status']),
        'last_updated_display': format_time(row['last_updated'], zone_name),
        'departed_display': format_time(row['departed_at'], zone_name),
    }


def page_context(data, location, *, now=None):
    zone_name = location.timezone or 'UTC'
    tab, search, page = data['tab'], data['search'], data['page']
    tabs = [
        {
            'key': key,
            'label': inventory.TAB_LABELS[key],
            'count': data['counts'][key],
            'href': page_query(key, search),
            'active': key == tab,
        }
        for key in inventory.TABS
    ]
    return {
        'location': location,
        'data': data,
        'tab': tab,
        'is_departed_tab': tab == inventory.TAB_DEPARTED,
        'search': search,
        'page': page,
        'tabs': tabs,
        'rows': [present_row(row, zone_name) for row in data['rows']],
        'zone_name': display_zone(zone_name)[0],
        'zone_now_label': format_time(now or django_timezone.now(), zone_name)['zone'],
        'departed_window_text': departed_window_text(data['departed_window_days']),
        'summary': summary_text(data),
        'empty_text': empty_text(data),
        'prev_href': page_query(tab, search, page - 1) if data['has_previous'] else '',
        'next_href': page_query(tab, search, page + 1) if data['has_next'] else '',
        'clear_href': page_query(tab),
        'updated_stamp': updated_stamp(zone_name, now),
        'poll_interval_ms': POLL_INTERVAL_MS,
        'poll_interval_s': POLL_INTERVAL_MS // 1000,
        'missing': MISSING,
    }
