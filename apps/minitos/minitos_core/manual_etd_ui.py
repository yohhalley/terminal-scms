"""POL-6 UI (D-097): what the vessel visit panel shows for a visit's ETD.

Archer's PR #84 adds ``CarrierVisit.etd_is_manual`` and ``calculated_etd``.
This module reads both defensively (``getattr`` with a default), so the panel
renders on ``main`` before #84 merges: every visit is then "ETD (calculated)"
with no hint, exactly as before.

``etd_state(visit, location)`` returns what ``_vessel_visit_etd.html`` and
``static/manual_etd.js`` need for one row:

- label: ``ETD (planned)`` for a planner-set ETD, ``ETD (calculated)`` otherwise.
- calculated hint: shown only next to a planned ETD, in the terminal zone.
- the PATCH url, the terminal zone, and the ETD as a ``datetime-local`` value
  in that zone (what the editor is prefilled with) and as UTC ISO-8601.
- how the zone label reads: the zone name alone on ``main``; with the UTC
  offset once POL-8 (#80, ``demo_display.zone_label``) is merged.
"""

from datetime import UTC
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.urls import reverse

from . import demo_display

LABEL_PLANNED = 'ETD (planned)'
LABEL_CALCULATED = 'ETD (calculated)'
WALL_FORMAT = '%Y-%m-%dT%H:%M'
ISO_UTC_FORMAT = '%Y-%m-%dT%H:%M:%SZ'


def etd_label(manual):
    return LABEL_PLANNED if manual else LABEL_CALCULATED


def _zone(location):
    """``(zone name, ZoneInfo)``; an unknown terminal zone falls back to UTC."""
    name = demo_display.display_timezone_name(location)
    try:
        return name, ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return 'UTC', ZoneInfo('UTC')


def _zone_label(value, location):
    """The label shown after a time. POL-8 (#80) adds the UTC offset; on main it is the zone name."""
    if value is None:
        return ''
    with_offset = getattr(demo_display, 'zone_label', None)
    if with_offset is not None:
        return with_offset(value, location)
    return demo_display.display_timezone_name(location)


def etd_state(visit, location):
    manual = bool(getattr(visit, 'etd_is_manual', False))
    calculated = getattr(visit, 'calculated_etd', None)
    etd = visit.etd
    zone_name, zone = _zone(location)
    return {
        'manual': manual,
        'label': etd_label(manual),
        'calculated': calculated,
        'show_hint': manual and calculated is not None,
        # Hide "Use calculated" when nothing can be calculated (QA #88 S-2).
        'can_clear': manual and calculated is not None,
        'zone_name': zone_name,
        'zone_offset': hasattr(demo_display, 'zone_label'),
        'zone_label': _zone_label(etd, location),
        'calculated_zone_label': _zone_label(calculated, location),
        'input_value': etd.astimezone(zone).strftime(WALL_FORMAT) if etd is not None else '',
        'iso': etd.astimezone(UTC).strftime(ISO_UTC_FORMAT) if etd is not None else '',
        'api_url': reverse('minitos_core:carrier-visit-detail', kwargs={'location_pk': location.pk, 'pk': visit.pk}),
    }
