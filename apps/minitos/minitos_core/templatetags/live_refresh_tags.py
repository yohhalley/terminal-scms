"""POL-4: the "Updated HH:MM:SS" stamp of the live vessel visit panel and discharge list.

The stamp is the server time of the render, in the terminal's display zone
(``demo_display.display_timezone_name``) and labelled with the zone and its UTC
offset like the POL-8 time labels (``Europe/Madrid (UTC+01:00)``; plain
``UTC+00:00`` for UTC). An unknown zone name falls back to a labelled UTC.

- ``{% live_updated_attrs location %}`` renders `` data-live-updated="09:41:07"
  data-live-zone="UTC+00:00"`` on a live region, so every poll carries its stamp.
- ``{% live_updated_label location %}`` renders ``Updated 09:41:07 UTC+00:00``,
  the text the status element shows before the first poll (and without JS).
"""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django import template
from django.utils import timezone as django_timezone
from django.utils.html import format_html

from .. import demo_display

register = template.Library()

STAMP_FORMAT = '%H:%M:%S'


def _utc_offset_text(local_value):
    offset = local_value.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = '-' if minutes < 0 else '+'
    hours, minutes = divmod(abs(minutes), 60)
    return f'UTC{sign}{hours:02d}:{minutes:02d}'


def live_stamp(location, now=None):
    """``(HH:MM:SS, zone label)`` of ``now`` (default: the current time) at ``location``."""
    zone_name = demo_display.display_timezone_name(location)
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError):
        zone_name, zone = 'UTC', ZoneInfo('UTC')
    local_value = (now or django_timezone.now()).astimezone(zone)
    offset = _utc_offset_text(local_value)
    label = offset if zone_name == 'UTC' else f'{zone_name} ({offset})'
    return local_value.strftime(STAMP_FORMAT), label


@register.simple_tag
def live_updated_attrs(location):
    time_text, zone_label = live_stamp(location)
    return format_html(' data-live-updated="{}" data-live-zone="{}"', time_text, zone_label)


@register.simple_tag
def live_updated_label(location):
    time_text, zone_label = live_stamp(location)
    return f'Updated {time_text} {zone_label}'
