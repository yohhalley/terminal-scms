"""Plan 1: pagination and filters of the discharge list (Crane plan & work queues page).

Yael asked on 22 Dec 2026 (backlog "MiniTOS Crane Plan & WorkQueues pagination &
filtering") for the discharge list at
``/terminals/<id>/vessel-visits/<visit_id>/discharge-list/`` to show **20 moves
per page** with Previous / Next and direct page selection, plus a **container ID
search** and a **multi-select Order status filter**, and to keep the active
filters across live refreshes.

The state lives in the query string, on the page and on its POL-4 live URL:

- ``q``: case-insensitive part of the container number (spaces ignored, so
  ``QZXU 123456`` finds ``QZXU1234568``).
- ``status``: the discharge-order statuses to show, comma-separated and/or
  repeated (``status=released,in_progress``). Absent means every status. The
  value ``none`` (``-``) selects moves without a discharge order; ``status=``
  (present but empty) selects no status, so no move.
- ``page``: 1-based. Not a plain ASCII positive integer reads as 1; a page past
  the end is the last page (e.g. when a filter narrows the list).

The rows are built and sorted in stowage order by the view (D-077) before they
are filtered, so filtering and paging never change the order. This module adds
no queries.
"""

from math import ceil
from urllib.parse import urlencode

from . import crane_plan_ui

PAGE_SIZE = 20
NO_ORDER = 'none'
SEARCH_MAX_LENGTH = 32
# Same 18-digit limit as ``crane_plan.MAX_INT_DIGITS``: a longer digit string is
# never handed to ``int()`` (Python rejects more than 4,300 digits with ValueError).
MAX_PAGE_DIGITS = 18

# Discharge-order statuses in workflow order, with the words the page shows
# (``complete`` reads "Done", as in the crane plan).
STATUS_ORDER = ('draft', 'planned', 'released', 'in_progress', 'complete', 'failed', 'cancelled')
STATUS_LABELS = {status: crane_plan_ui.status_label(status) for status in STATUS_ORDER}
NO_ORDER_LABEL = 'No discharge order'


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


def parse_search(value):
    return (value or '').strip()[:SEARCH_MAX_LENGTH]


def _search_key(text):
    return ''.join(str(text or '').split()).upper()


def parse_statuses(values):
    """The set of known statuses from the ``status`` values (unknown values ignored).

    ``none`` and ``-`` both mean "no discharge order".
    """
    chosen = set()
    for value in values:
        for part in str(value).split(','):
            part = part.strip().lower()
            if part == '-':
                part = NO_ORDER
            if part in STATUS_ORDER or part == NO_ORDER:
                chosen.add(part)
    return chosen


def statuses_from_query(query):
    """The ``status`` selection of a ``QueryDict``, or ``None`` when absent (every status)."""
    if 'status' not in query:
        return None
    return parse_statuses(query.getlist('status'))


def status_param(statuses):
    """The canonical ``status`` value for a selection, or ``None`` for "every status"."""
    if statuses is None:
        return None
    ordered = [status for status in STATUS_ORDER if status in statuses]
    if NO_ORDER in statuses:
        ordered.append(NO_ORDER)
    return ','.join(ordered)


def row_status(row):
    return row.get('order_status_key') or NO_ORDER


def row_matches(row, search_key, statuses):
    if search_key and search_key not in _search_key(row.get('container_number_raw')):
        return False
    if statuses is not None and row_status(row) not in statuses:
        return False
    return True


def query_string(search='', statuses=None, page=1):
    """``?q=..&status=..&page=..``; each part only when it differs from the default."""
    params = []
    if search:
        params.append(('q', search))
    status_value = status_param(statuses)
    if status_value is not None:
        params.append(('status', status_value))
    if page and page > 1:
        params.append(('page', str(page)))
    return ('?' + urlencode(params)) if params else ''


def paginate(rows, *, search='', statuses=None, page=1, page_size=PAGE_SIZE):
    """Filter ``rows`` (already in display order) and cut out one page.

    Returns a dict with the page rows and everything the filter bar and the
    pager print.
    """
    search = parse_search(search)
    search_key = _search_key(search)
    total_moves = len(rows)
    matching = [row for row in rows if row_matches(row, search_key, statuses)]
    total = len(matching)
    total_pages = max(1, ceil(total / page_size))
    page = min(max(1, page), total_pages)
    start = (page - 1) * page_size
    page_rows = matching[start:start + page_size]
    first = start + 1 if page_rows else 0
    last = start + len(page_rows)
    filtered = bool(search) or statuses is not None

    if total:
        summary = f'Showing {first}\u2013{last} of {total} moves'
        if filtered and total != total_moves:
            summary += f' (filtered from {total_moves})'
        summary += f' \u00b7 Page {page} of {total_pages}'
    elif filtered:
        summary = f'0 of {total_moves} moves match the filters'
    else:
        summary = '0 moves'

    if total_moves == 0:
        empty_text = "No inbound containers on this visit's discharge list."
    elif search and statuses is not None:
        empty_text = f'No moves matching \u201c{search}\u201d with the selected order statuses.'
    elif search:
        empty_text = f'No moves matching \u201c{search}\u201d.'
    else:
        empty_text = 'No moves with the selected order statuses.'

    present = {row_status(row) for row in rows}
    options = []
    for status in STATUS_ORDER:
        options.append({
            'value': status,
            'label': STATUS_LABELS[status],
            'checked': statuses is None or status in statuses,
        })
    options.append({
        'value': NO_ORDER,
        'label': NO_ORDER_LABEL,
        'checked': statuses is None or NO_ORDER in statuses,
        'extra': True,
        'show': NO_ORDER in present or (statuses is not None and NO_ORDER not in statuses),
    })

    return {
        'rows': page_rows,
        'search': search,
        'statuses': statuses,
        'status_param': status_param(statuses),
        'filtered': filtered,
        'page': page,
        'page_size': page_size,
        'total': total,
        'total_moves': total_moves,
        'total_pages': total_pages,
        'first': first,
        'last': last,
        'summary': summary,
        'empty_text': empty_text,
        'status_options': options,
        'page_options': list(range(1, total_pages + 1)),
        'prev_query': query_string(search, statuses, page - 1) if page > 1 else None,
        'next_query': query_string(search, statuses, page + 1) if page < total_pages else None,
        'query': query_string(search, statuses, page),
    }


def from_request(request, rows):
    """``paginate`` with the state read from ``request.GET``."""
    return paginate(
        rows,
        search=request.GET.get('q', ''),
        statuses=statuses_from_query(request.GET),
        page=parse_page(request.GET.get('page')),
    )
