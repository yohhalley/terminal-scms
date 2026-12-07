"""POL-7 (D-099, D-100): the terminal Inventory view, as a service.

One call returns one page of container visits for one terminal, filtered and
paged in the database (50 a page), together with the three tab counts. The
Inventory page (server-rendered) calls ``get_terminal_inventory`` directly;
``views.terminal_inventory_json`` serves the same dict as JSON.

Tabs (D-100):

* ``inbound``     Preadvised (D-032 label "advised, on inbound vessel")
* ``in_terminal`` Arrived, AtQC, OnEquipment, AtYard (the default tab)
* ``departed``    Departed and Completed, and only if ``departed_at`` is within
                  the terminal's ``Location.departed_window_days`` (D-099) of
                  ``now``; the cutoff is applied in SQL on the real departed
                  time, not ``last_updated``.

OnVessel is in no tab (D-100 lists none).

Query count is flat in the number of rows: two queries per call (one
conditional-count aggregate for the three tabs, one page of rows with every
relation joined by ``select_related``), whatever the page holds.
"""

from datetime import timedelta
from math import ceil

from django.db.models import Count, Q
from django.utils import timezone

from minitos_core import demo_display
from minitos_core.models import ContainerVisit

PAGE_SIZE = 50

TAB_INBOUND = 'inbound'
TAB_IN_TERMINAL = 'in_terminal'
TAB_DEPARTED = 'departed'
TABS = (TAB_IN_TERMINAL, TAB_INBOUND, TAB_DEPARTED)
DEFAULT_TAB = TAB_IN_TERMINAL

TAB_STATUSES = {
    TAB_INBOUND: (ContainerVisit.PREADVISED,),
    TAB_IN_TERMINAL: (
        ContainerVisit.ARRIVED, ContainerVisit.AT_QC, ContainerVisit.ON_EQUIPMENT, ContainerVisit.AT_YARD,
    ),
    TAB_DEPARTED: ContainerVisit.DEPARTED_STATUSES,
}
TAB_LABELS = {TAB_IN_TERMINAL: 'In terminal', TAB_INBOUND: 'Inbound', TAB_DEPARTED: 'Departed'}


class InvalidInventoryTab(ValueError):
    """The tab is not one of ``TABS``."""


def departed_cutoff(location, now=None):
    """Earliest ``departed_at`` the Departed tab shows for this terminal."""
    now = now or timezone.now()
    return now - timedelta(days=location.departed_window_days)


def _tab_q(tab, cutoff):
    if tab not in TAB_STATUSES:
        raise InvalidInventoryTab(f'{tab!r} is not an inventory tab; use one of {", ".join(TABS)}.')
    q = Q(status__in=TAB_STATUSES[tab])
    if tab == TAB_DEPARTED:
        q &= Q(departed_at__gte=cutoff)
    return q


def _iso_type_row(unit):
    iso = unit.iso_type if unit is not None else None
    if iso is None:
        return None
    description = f'{iso.get_length_display()} {iso.get_height_display()}'
    if iso.is_reefer:
        description += ', reefer'
    if iso.is_oog:
        description += ', out of gauge'
    return {'code': iso.iso_type, 'description': description, 'is_reefer': iso.is_reefer, 'is_oog': iso.is_oog}


def _yard_slot(visit):
    """``block-bay-row-tier`` of the yard slot the visit occupies, else None."""
    try:
        position = visit.position
    except ContainerVisit.position.RelatedObjectDoesNotExist:
        return None
    pile = position.pile
    return f'{pile.storage_grid.name}-{pile.get_bay_name()}-{pile.get_row_name()}-{position.tier}'


def _carrier_visit_row(carrier_visit):
    if carrier_visit is None:
        return None
    return {
        'id': carrier_visit.pk, 'name': carrier_visit.name,
        'voyage': carrier_visit.voyage_number, 'vessel': carrier_visit.vessel_name,
    }


def _row(visit, location):
    return {
        'container_visit_id': visit.pk,
        'container_number': visit.container_number_id,
        'iso_type': _iso_type_row(visit.container_number),
        'category': {'code': visit.category, 'label': visit.get_category_display()},
        'status': visit.status,
        'status_label': visit.get_status_display(),  # D-032
        'yard_slot': _yard_slot(visit),
        'carrying_che': (
            {'id': visit.current_che_id, 'name': visit.current_che.name} if visit.current_che_id else None
        ),
        'inbound_visit': _carrier_visit_row(visit.ib_carrier),
        'outbound_visit': _carrier_visit_row(visit.ob_carrier),
        'last_updated': visit.last_updated.isoformat(),
        'last_updated_local': demo_display.format_local_time(visit.last_updated, location),
        'departed_at': visit.departed_at.isoformat() if visit.departed_at else None,
        'departed_at_local': (
            demo_display.format_local_time(visit.departed_at, location) if visit.departed_at else None
        ),
    }


def get_terminal_inventory(location, *, tab=DEFAULT_TAB, search='', page=1, page_size=PAGE_SIZE, now=None):
    """One page of the terminal's inventory.

    ``search`` is a case-insensitive substring of the container number; it
    narrows the rows and the tab counts alike. ``page`` below 1 reads as 1 and
    above the last page as the last page (``page`` in the result is the page
    actually returned). Raises ``InvalidInventoryTab`` for an unknown ``tab``.

    Returns a dict::

        {
          'location': {'id', 'name', 'timezone'},
          'tab', 'search', 'page', 'page_size', 'total_pages',
          'total': rows in this tab (after search),
          'has_previous', 'has_next',
          'counts': {'in_terminal', 'inbound', 'departed'},   # after search
          'departed_window_days', 'departed_since' (ISO UTC),
          'rows': [ {container_visit_id, container_number, iso_type,
                     category, status, status_label, yard_slot, carrying_che,
                     inbound_visit, outbound_visit, last_updated,
                     last_updated_local, departed_at, departed_at_local} ],
        }
    """
    now = now or timezone.now()
    cutoff = departed_cutoff(location, now)
    tab_q = _tab_q(tab, cutoff)
    search = (search or '').strip()
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    page_size = max(1, int(page_size))

    base = ContainerVisit.objects.filter(location=location)
    if search:
        base = base.filter(container_number__container_number__icontains=search)

    counts = base.aggregate(**{
        name: Count('pk', filter=_tab_q(name, cutoff)) for name in TABS
    })
    total = counts[tab]
    total_pages = max(1, ceil(total / page_size))
    page = min(page, total_pages)

    ordering = ('-departed_at', '-pk') if tab == TAB_DEPARTED else ('-last_updated', '-pk')
    offset = (page - 1) * page_size
    visits = base.filter(tab_q).select_related(
        'container_number__iso_type', 'current_che', 'ib_carrier', 'ob_carrier',
        'position__pile__storage_grid',
    ).order_by(*ordering)[offset:offset + page_size]

    return {
        'location': {'id': location.pk, 'name': location.name, 'timezone': location.timezone},
        'tab': tab,
        'search': search,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'total': total,
        'has_previous': page > 1,
        'has_next': page < total_pages,
        'counts': counts,
        'departed_window_days': location.departed_window_days,
        'departed_since': cutoff.isoformat(),
        'rows': [_row(visit, location) for visit in visits],
    }
