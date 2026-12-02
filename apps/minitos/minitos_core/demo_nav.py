"""POL-8: one navigation header for every MiniTOS demo page.

Items, in order: Terminal browser · Vessel visits · Berth plan · Inventory ·
Equipment (OES). ``demo_nav(request, location, active)`` builds the context the
``_demo_nav.html`` partial renders; each view passes it as ``demo_nav``.

- Vessel visits and Berth plan need a terminal and ``can_manage_berth_plan``;
  without them the item is shown muted, never as a link that 403s/404s.
- Inventory is POL-7 and has no page yet, so it is always a muted item
  ("Coming soon") with no link.
- Equipment (OES) points at the OES equipment console, a separate service and
  login: ``settings.OES_CONSOLE_URL`` if set, else this request's host name on
  ``settings.OES_CONSOLE_PORT`` (``/equipment/``).
"""

from django.conf import settings
from django.urls import reverse

from .services import terminal_capabilities

TERMINAL_BROWSER = 'terminal-browser'
VESSEL_VISITS = 'vessel-visits'
BERTH_PLAN = 'berth-plan'
INVENTORY = 'inventory'
EQUIPMENT_OES = 'equipment-oes'

INVENTORY_PENDING_TITLE = 'Coming soon: the inventory page is POL-7.'
NO_TERMINAL_TITLE = 'Choose a terminal in the terminal browser first.'
NO_PERMISSION_TITLE = 'Your account cannot manage this terminal.'


def _request_host_name(request):
    host = request.get_host()
    if host.startswith('['):  # [::1]:8000
        return host[:host.index(']') + 1]
    return host.rsplit(':', 1)[0] if ':' in host else host


def oes_console_url(request):
    if settings.OES_CONSOLE_URL:
        return settings.OES_CONSOLE_URL
    port = str(getattr(settings, 'OES_CONSOLE_PORT', '') or '8010')
    return f'{request.scheme}://{_request_host_name(request)}:{port}/equipment/'


def _item(key, label, url=None, *, active_key=None, title='', external=False):
    return {
        'key': key,
        'label': label,
        'url': url,
        'active': key == active_key,
        'disabled': url is None,
        'title': title,
        'external': external,
    }


def demo_nav(request, location=None, active=None, *, actions=()):
    """Context for ``_demo_nav.html``; ``actions`` are page buttons ``(label, url, primary)``."""
    can_manage = False
    if location is not None and request.user.is_authenticated:
        can_manage = terminal_capabilities(request.user, location)['can_manage_berth_plan']

    def terminal_item(key, label, url_name):
        if location is None:
            return _item(key, label, active_key=active, title=NO_TERMINAL_TITLE)
        if not can_manage:
            return _item(key, label, active_key=active, title=NO_PERMISSION_TITLE)
        return _item(key, label, reverse(url_name, args=[location.pk]), active_key=active)

    items = [
        _item(TERMINAL_BROWSER, 'Terminal browser', reverse('terminal_browser'), active_key=active),
        terminal_item(VESSEL_VISITS, 'Vessel visits', 'vessel_visit_panel'),
        terminal_item(BERTH_PLAN, 'Berth plan', 'berth_plan'),
        _item(INVENTORY, 'Inventory', active_key=active, title=INVENTORY_PENDING_TITLE),
        _item(
            EQUIPMENT_OES, 'Equipment (OES)', oes_console_url(request), active_key=active,
            title='Terminal OES equipment console (separate login)', external=True,
        ),
    ]
    return {
        'location': location,
        'items': items,
        'actions': [
            {'label': label, 'url': url, 'primary': primary} for label, url, primary in actions
        ],
    }
