"""Display rules for the demo screens (D-041, D-031, D-032; decided by D-077).

Used by the discharge list page (S2), the vessel visit panel and the Django
admin changelists (S3). Yael answered the board-7 demo-screens card on
22 Nov 2026 (D-077); each rule is still one constant or function here.

- CONTAINER_NUMBER_FORMAT: 'plain', one string (``QZXU1234568``). D-077 Q5.
- VESSEL_SLOT_FORMAT: 'compact' bay-row-tier, shown as 6 characters BBRRTT
  (``330682`` = Bay 33 · Row 06 · Tier 82) with a 2-digit bay; a bay above 99
  keeps 3 digits (D-077 Q5, TL 23 Nov). Display only: the stored slot code and
  ``logical_address.stow`` stay the 7-digit ISO 9711 BBBRRTT (``0330682``).
- TIME_DISPLAY_ZONE: 'terminal', the terminal's ``Location.timezone``, and
  every displayed time is labelled with the zone (D-077 Q4: "show terminal
  local time (ensure this is clear at all times)").
- MISSING_VALUE: ``-`` for missing info (D-077: 'default "-" for missing info').
- TIME_FORMAT: the ``strftime`` format of every time on S2, the panel and the
  admin. Templates use ``{{ value|demo_time:location }}`` and
  ``{{ value|demo_zone_label:location }}``.
- zone_label (POL-8, #54 QA N3): the label next to a time names the zone *and*
  that instant's UTC offset (``Europe/Madrid (UTC+02:00)``; plain ``UTC+00:00``
  for UTC), so the repeated autumn fall-back hour is unambiguous. A missing
  time has no label at all: it shows ``-``, never ``- UTC`` (POL-8).
- stowage_sort_key: discharge list rows in stowage order: per bay, deck before
  hold, top tier first (D-077), and within a tier the row nearest the quay
  first (D-079). "Nearest the quay" is ``row_quay_distance`` with the
  visit's recorded berthing side (QUAY_SIDE when no side is given).
- check_digit_warning: a wrong ISO 6346 check digit only warns, never
  rejects (D-077).
- format_weight: weight in tonnes; seeded defaults are in
  ``scenarios/import_v1.py`` (D-077 Q6).

One received time per vessel call (``CarrierVisit.discharge_list_received_at``,
D-077 Q3) and the seeded 48 h lead (``import_v1.DISCHARGE_LIST_LEAD_TIME``,
D-077 Q2) are not display choices.
"""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CONTAINER_NUMBER_FORMAT = 'plain'
VESSEL_SLOT_FORMAT = 'compact'
TIME_DISPLAY_ZONE = 'terminal'
MISSING_VALUE = '-'
TIME_FORMAT = '%Y-%m-%d %H:%M'


def format_container_number(number):
    if not number:
        return MISSING_VALUE
    number = str(number)
    if CONTAINER_NUMBER_FORMAT == 'spaced' and len(number) == 11:
        return f'{number[:4]} {number[4:10]} {number[10]}'
    return number


def format_vessel_slot(stow):
    """Display a stored 7-digit BBBRRTT stow code.

    'compact': BBRRTT, 6 characters with a 2-digit bay (``0330682`` ->
    ``330682``); a bay above 99 keeps 3 digits (``1010682``). 'spelled':
    ``Bay 33 · Row 06 · Tier 82``. Anything that isn't 7 digits is shown as is.
    """
    if not stow:
        return MISSING_VALUE
    if len(stow) != 7 or not stow.isdigit():
        return stow
    bay = int(stow[:3])
    bay_text = f'{bay:02d}' if bay <= 99 else f'{bay:03d}'
    if VESSEL_SLOT_FORMAT == 'spelled':
        return f'Bay {bay_text} · Row {stow[3:5]} · Tier {stow[5:]}'
    return f'{bay_text}{stow[3:]}'


def display_timezone_name(location):
    if TIME_DISPLAY_ZONE == 'terminal' and location is not None and location.timezone:
        return location.timezone
    return 'UTC'


def display_zone(location):
    """``(zone name, ZoneInfo)`` of the display zone; an unknown name falls back to UTC."""
    zone_name = display_timezone_name(location)
    try:
        return zone_name, ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError):
        return 'UTC', ZoneInfo('UTC')


def utc_offset_text(value):
    """``UTC+02:00`` / ``UTC-06:00`` / ``UTC+00:00`` for an aware datetime."""
    offset = value.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = '-' if minutes < 0 else '+'
    hours, minutes = divmod(abs(minutes), 60)
    return f'UTC{sign}{hours:02d}:{minutes:02d}'


def zone_label_for(zone_name, local_value):
    """Label for a time already converted to ``zone_name``: zone name and UTC offset."""
    offset = utc_offset_text(local_value)
    if zone_name == 'UTC':
        return offset
    return f'{zone_name} ({offset})'


def zone_label(value, location):
    """The zone label shown next to ``value``, or ``''`` when the value is missing.

    POL-8 (#54 QA N3): the zone name plus the UTC offset at that instant, e.g.
    ``Europe/Madrid (UTC+02:00)`` and, one hour later in UTC on the autumn
    fall-back night, ``Europe/Madrid (UTC+01:00)``. POL-8 "- UTC" fix: an
    empty value gets no label.
    """
    if value is None:
        return ''
    zone_name, zone = display_zone(location)
    return zone_label_for(zone_name, value.astimezone(zone))


def current_zone_label(location, now=None):
    """The display zone with its UTC offset right now (page headings, berth plan)."""
    from django.utils import timezone as django_timezone

    return zone_label(now or django_timezone.now(), location)


def format_local_time(value, location, *, with_zone=False):
    """``YYYY-MM-DD HH:MM`` in the display zone (optionally followed by the zone label).

    A missing value is ``MISSING_VALUE`` with no zone label, even ``with_zone``.
    """
    if value is None:
        return MISSING_VALUE
    zone_name, zone = display_zone(location)
    local_value = value.astimezone(zone)
    text = local_value.strftime(TIME_FORMAT)
    return f'{text} {zone_label_for(zone_name, local_value)}' if with_zone else text


# A tier of 80 or more is on deck (ISO 9711: deck tiers from 82, hold from 02).
DECK_TIER_FROM = 80

# D-079: within a tier, discharge the row nearest the quay first. Which rows
# are nearest depends on the vessel side alongside the quay
# (CarrierVisit.side_alongside). The discharge list passes the visit's side;
# this default applies when no side is given (TL, 23 Nov 2026):

# 'port' = port side alongside; 'starboard' = starboard side alongside.
QUAY_SIDE = 'port'

def row_quay_distance(row, quay_side=None):
    """Rank of a row by distance from the quay (0 = nearest), D-079.

    ISO 9711 row numbering: 00 on the centre line, even rows to port (02, 04,
    ... outwards), odd rows to starboard (01, 03, ... outwards). With the port
    side alongside the outermost even row is nearest the quay and the outermost
    odd row is farthest; with the starboard side alongside it is the reverse.
    The value only orders rows; it is not a distance in metres.
    """
    side = quay_side or QUAY_SIDE
    # Position across the vessel, port negative, starboard positive.
    if row == 0:
        across = 0
    elif row % 2 == 0:
        across = -(row // 2)
    else:
        across = (row + 1) // 2
    return across if side == 'port' else -across


def stowage_sort_key(stow, quay_side=None):
    """Sort key for a BBBRRTT stow code: stowage / discharge order.

    Per bay (ascending), deck before hold, top tier first (D-077), then within
    the tier the row nearest the quay first (D-079, ``row_quay_distance``).
    Rows without a real slot come last.
    """
    if not stow or len(stow) != 7 or not stow.isdigit():
        return (1, 0, 0, 0, 0)
    bay, row, tier = int(stow[:3]), int(stow[3:5]), int(stow[5:])
    return (0, bay, 0 if tier >= DECK_TIER_FROM else 1, -tier, row_quay_distance(row, quay_side))


def check_digit_warning(number):
    """A warning text if ``number``'s ISO 6346 check digit looks wrong, else ``None``.

    D-077: "wrong ISO check digit should not be a problem for now. If anything
    I would add a warning that the digit might be wrong but not reject it."
    Nothing calls this to reject a save. A number that isn't 4 letters plus 7
    digits can't be checked and gets the same warning.
    """
    if not number:
        return None
    from .scenarios.base import iso6346_check_digit

    number = str(number).upper()
    if len(number) != 11 or not number[:4].isalpha() or not number[4:].isdigit():
        return 'ISO 6346 check digit may be wrong (not 4 letters and 7 digits).'
    if str(iso6346_check_digit(number[:10])) != number[10]:
        return f'ISO 6346 check digit may be wrong (expected {iso6346_check_digit(number[:10])}).'
    return None


# SME BL-54e: the S2 weight is a scenario default, labelled as an estimate.
WEIGHT_HEADER = 'Weight (t, est.)'
WEIGHT_NOTE = (
    'Scenario default, not a declared or verified weight: an empty box shows its tare, '
    'a full box a seeded default gross weight.'
)


def format_weight(weight_kg):
    """``18.4 t`` from kilograms; 0 or empty is missing (the field defaults to 0)."""
    if not weight_kg:
        return MISSING_VALUE
    return f'{weight_kg / 1000:.1f} t'
