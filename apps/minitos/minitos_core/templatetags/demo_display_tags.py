"""Template side of ``minitos_core/demo_display.py`` (QA review of #54, S1; POL-8).

``{{ value|demo_time:location }}`` renders a datetime with
``demo_display.TIME_FORMAT`` in the display zone
(``demo_display.TIME_DISPLAY_ZONE``), or ``demo_display.MISSING_VALUE`` when it
is empty, so S2, the vessel visit panel and the admin share one formatting path.

``{{ value|demo_zone:location }}`` renders the zone label that goes next to
that time (``<span class="zone" data-field="timezone">Europe/Madrid
(UTC+01:00)</span>``, with a leading space), or nothing at all when the value
is empty: POL-8 fixes "- UTC" on a missing ATD.
"""

from django import template
from django.utils.html import format_html

from .. import demo_display

register = template.Library()


@register.filter
def demo_time(value, location):
    return demo_display.format_local_time(value, location)


@register.filter
def demo_time_with_zone(value, location):
    return demo_display.format_local_time(value, location, with_zone=True)


@register.filter
def demo_zone_label(value, location):
    return demo_display.zone_label(value, location)


@register.filter
def demo_zone(value, location):
    label = demo_display.zone_label(value, location)
    if not label:
        return ''
    return format_html(' <span class="zone" data-field="timezone">{}</span>', label)
