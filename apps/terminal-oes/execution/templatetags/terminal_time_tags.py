"""``{{ value|terminal_time:site }}``: see ``execution/terminal_time.py`` (POL-8)."""

from django import template

from .. import terminal_time as display

register = template.Library()


@register.filter
def terminal_time(value, site):
    return display.format_terminal_time(value, site)


@register.filter
def terminal_zone_note(site):
    return display.zone_note(site)
