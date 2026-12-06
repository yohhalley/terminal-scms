"""POL-12 / POL-13 UI (D-101): the OES "Scenario & dispatch controls" bar.

``{% equipment_demo_controls site_id as dc %}`` picks the Site the bar acts on
(the console's ``site_id`` filter, else the first Site) and the two endpoint
URLs. ``{% equipment_demo_controls_script %}`` inlines
``static/execution/equipment_console_demo_controls.js``: the OES container runs
gunicorn without a static-file server, so the script travels inside the page.
Kept in its own module and partial so ``equipment_console.html`` only gains one
``{% include %}`` line.
"""

from functools import lru_cache
from pathlib import Path

from django import template
from django.urls import reverse
from django.utils.safestring import mark_safe

from ..models import SiteProjection

register = template.Library()

SCRIPT_PATH = (
    Path(__file__).resolve().parent.parent
    / "static" / "execution" / "equipment_console_demo_controls.js"
)
POLL_INTERVAL_MS = 3000


def _site_for(site_id):
    sites = SiteProjection.objects.select_related("enterprise").order_by("enterprise__code", "code", "pk")
    value = str(site_id or "").strip()
    if value.isdigit():
        site = sites.filter(pk=int(value)).first()
        if site is not None:
            return site, True
    return sites.first(), False


@register.simple_tag
def equipment_demo_controls(site_id=""):
    site, filtered = _site_for(site_id)
    config = {
        "site_id": site.pk if site is not None else None,
        "site_label": f"{site.enterprise.code}/{site.code}" if site is not None else "",
        "site_from_filter": filtered,
        "auto_dispatch_url": reverse("equipment-auto-dispatch"),
        "dispatch_next_url": reverse("equipment-dispatch-next"),
        "interval_ms": POLL_INTERVAL_MS,
    }
    return config


@lru_cache(maxsize=1)
def _script_source():
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    if "</script" in source.lower() or "<!--" in source:
        raise ValueError("equipment_console_demo_controls.js cannot be inlined into a <script> element")
    return source


@register.simple_tag
def equipment_demo_controls_script():
    return mark_safe(f"<script>\n{_script_source()}\n</script>")
