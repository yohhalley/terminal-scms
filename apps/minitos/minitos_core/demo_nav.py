"""POL-8: one navigation header for every MiniTOS demo page.

Items, in order: Terminal browser · Vessel visits · Berth plan · Inventory ·
Equipment (OES) · UNS Explorer. ``demo_nav(request, location, active)`` builds
the context the ``_demo_nav.html`` partial renders; each view passes it as
``demo_nav``.

- Vessel visits and Berth plan need a terminal and ``can_manage_berth_plan``;
  without them the item is shown muted, never as a link that 403s/404s.
- Inventory (POL-7) needs a terminal and ``can_view_terminal``; without them
  the item is shown muted, never as a link that 403s/404s. There is one
  Inventory entry, pointing at ``terminal_inventory``.
- Equipment (OES) points at the OES equipment console, a separate service and
  login: ``settings.OES_CONSOLE_URL`` if set, else this request's host name on
  ``settings.OES_CONSOLE_PORT`` (``/equipment/``).
- UNS Explorer points at the OES read-only UNS Explorer (``/uns/``):
  ``settings.UNS_EXPLORER_URL`` if set, else derived from
  ``settings.OES_CONSOLE_URL`` if set, else this request's host name on
  ``settings.OES_CONSOLE_PORT`` (``/uns/``).
"""

from urllib.parse import urljoin

from django.conf import settings
from django.urls import reverse

from .services import terminal_capabilities

TERMINAL_BROWSER = 'terminal-browser'
VESSEL_VISITS = 'vessel-visits'
BERTH_PLAN = 'berth-plan'
INVENTORY = 'inventory'
EQUIPMENT_OES = 'equipment-oes'
UNS_OES = 'uns-oes'
ANALYTICS_OES = 'analytics-oes'

NO_TERMINAL_TITLE = 'Choose a terminal in the terminal browser first.'
NO_PERMISSION_TITLE = 'Your account cannot manage this terminal.'
NO_VIEW_TITLE = 'Your account cannot view this terminal.'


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


def uns_explorer_url(request):
    configured = str(getattr(settings, 'UNS_EXPLORER_URL', '') or '').strip()
    if configured:
        return configured
    if settings.OES_CONSOLE_URL:
        return urljoin(settings.OES_CONSOLE_URL, '/uns/')
    port = str(getattr(settings, 'OES_CONSOLE_PORT', '') or '8010')
    return f'{request.scheme}://{_request_host_name(request)}:{port}/uns/'


def analytics_url(request):
    configured = str(getattr(settings, 'ANALYTICS_URL', '') or '').strip()
    if configured:
        return configured
    if settings.OES_CONSOLE_URL:
        return urljoin(settings.OES_CONSOLE_URL, '/analytics/')
    port = str(getattr(settings, 'OES_CONSOLE_PORT', '') or '8010')
    return f'{request.scheme}://{_request_host_name(request)}:{port}/analytics/'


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
    can_view = False
    if location is not None and request.user.is_authenticated:
        capabilities = terminal_capabilities(request.user, location)
        can_manage = capabilities['can_manage_berth_plan']
        can_view = capabilities['can_view_terminal']

    def terminal_item(key, label, url_name, *, allowed, denied_title=NO_PERMISSION_TITLE):
        if location is None:
            return _item(key, label, active_key=active, title=NO_TERMINAL_TITLE)
        if not allowed:
            return _item(key, label, active_key=active, title=denied_title)
        return _item(key, label, reverse(url_name, args=[location.pk]), active_key=active)

    items = [
        _item(TERMINAL_BROWSER, 'Terminal browser', reverse('terminal_browser'), active_key=active),
        terminal_item(VESSEL_VISITS, 'Vessel visits', 'vessel_visit_panel', allowed=can_manage),
        terminal_item(BERTH_PLAN, 'Berth plan', 'berth_plan', allowed=can_manage),
        terminal_item(INVENTORY, 'Inventory', 'terminal_inventory', allowed=can_view, denied_title=NO_VIEW_TITLE),
        _item(
            EQUIPMENT_OES, 'Equipment (OES)', oes_console_url(request), active_key=active,
            title='Terminal OES equipment console (separate login)', external=True,
        ),
        _item(
            UNS_OES, 'UNS Explorer', uns_explorer_url(request), active_key=active,
            title='Terminal OES UNS Explorer (separate login)', external=True,
        ),
        _item(
            ANALYTICS_OES, 'Analytics', analytics_url(request), active_key=active,
            title='Terminal OES Analytics & Knowledge Graph (separate login)', external=True,
        ),
    ]
    return {
        'location': location,
        'items': items,
        'actions': [
            {'label': label, 'url': url, 'primary': primary} for label, url, primary in actions
        ],
    }
