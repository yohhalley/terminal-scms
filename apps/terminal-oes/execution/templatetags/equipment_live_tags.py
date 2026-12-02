"""POL-3: template helpers for the live equipment console.

``equipment_live_config`` builds the small JSON config the poller reads, and
``equipment_console_live_script`` inlines ``static/execution/equipment_console_live.js``.
The OES container runs gunicorn without a static-file server, so the script
travels inside the page instead of being a separate request that would 404.
"""

from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django import template
from django.urls import reverse
from django.utils.safestring import mark_safe

register = template.Library()

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "static" / "execution" / "equipment_console_live.js"
UTC_NAME = "UTC"
POLL_INTERVAL_MS = 2000


def _snapshot_zone(site):
    """The terminal zone in the Site snapshot (``location.timezone``), else UTC."""
    payload = getattr(site, "snapshot_payload", None)
    location = payload.get("location") if isinstance(payload, dict) else None
    name = location.get("timezone") if isinstance(location, dict) else None
    if isinstance(name, str) and name.strip():
        try:
            ZoneInfo(name.strip())
            return name.strip()
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return UTC_NAME


@register.simple_tag
def equipment_live_config(sites, site_id=""):
    """Config for the poller: live URL, selected site filter and each site's zone.

    ``stamp_zone`` is the one zone every listed site shares, else UTC, so the
    "Updated" stamp is never ambiguous.
    """
    zones = {str(site.pk): _snapshot_zone(site) for site in sites}
    distinct = set(zones.values())
    return {
        # Relative to the console URL, so it is correct before and after POL-1 lands.
        "live_url": reverse("equipment-console-list") + "live.json",
        "site_id": str(site_id or ""),
        "zones": zones,
        "stamp_zone": distinct.pop() if len(distinct) == 1 else UTC_NAME,
        "interval_ms": POLL_INTERVAL_MS,
    }


@lru_cache(maxsize=1)
def _script_source():
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    if "</script" in source.lower() or "<!--" in source:
        raise ValueError("equipment_console_live.js cannot be inlined into a <script> element")
    return source


@register.simple_tag
def equipment_console_live_script():
    return mark_safe(f"<script>\n{_script_source()}\n</script>")
