"""POL-3 / POL-9: template helpers for the live equipment console.

``equipment_live_config`` builds the small JSON config the poller reads, and
``equipment_console_live_script`` inlines ``static/execution/equipment_console_live.js``.
The OES container runs gunicorn without a static-file server, so the script
travels inside the page instead of being a separate request that would 404.

POL-10: ``equipment_map_origin`` gives the Site's map origin (D-096) and
``equipment_console_basemap_script`` inlines ``equipment_console_basemap.js``, the optional
Street / Satellite base map under the layout. It loads nothing until a user picks a map.

POL-9: ``equipment_layout_data`` trims each Site's published layout out of
``SiteProjection.snapshot_payload`` (only the geometry the drawn map needs) and
``equipment_console_layout_script`` inlines ``equipment_console_layout.js``,
which draws it. Nothing is fetched, so the drawn layer works offline.

D-119: ``equipment_console_react_spike_script`` inlines ``react_console_spike.js`` (the
committed React bundle) when ``OES_REACT_CONSOLE_SPIKE_ENABLED`` is on, and nothing when off.
"""

from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django import template
from django.conf import settings
from django.urls import reverse
from django.utils.safestring import mark_safe

register = template.Library()

STATIC_DIR = Path(__file__).resolve().parent.parent / "static" / "execution"
SCRIPT_PATH = STATIC_DIR / "equipment_console_live.js"
LAYOUT_SCRIPT_PATH = STATIC_DIR / "equipment_console_layout.js"
BASEMAP_SCRIPT_PATH = STATIC_DIR / "equipment_console_basemap.js"
REACT_SPIKE_SCRIPT_PATH = STATIC_DIR / "react_console_spike.js"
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
        # D-124: glide CHE markers between polls (OES_MAP_SMOOTH_MOVEMENT_ENABLED, default on).
        "smooth_movement": bool(getattr(settings, "OES_MAP_SMOOTH_MOVEMENT_ENABLED", True)),
    }


@lru_cache(maxsize=4)
def _script_source(path=SCRIPT_PATH):
    source = Path(path).read_text(encoding="utf-8")
    if "</script" in source.lower() or "<!--" in source:
        raise ValueError(f"{Path(path).name} cannot be inlined into a <script> element")
    return source


@register.simple_tag
def equipment_console_live_script():
    return mark_safe(f"<script>\n{_script_source()}\n</script>")


@register.simple_tag
def equipment_console_layout_script():
    return mark_safe(f"<script>\n{_script_source(LAYOUT_SCRIPT_PATH)}\n</script>")


@register.simple_tag
def equipment_console_basemap_script():
    return mark_safe(f"<script>\n{_script_source(BASEMAP_SCRIPT_PATH)}\n</script>")


@register.simple_tag
def equipment_console_react_spike_script():
    """D-119 spike: inline the committed React bundle, only while the flag is on."""
    if not settings.OES_REACT_CONSOLE_SPIKE_ENABLED:
        return ""
    return mark_safe(f"<script>\n{_script_source(REACT_SPIKE_SCRIPT_PATH)}\n</script>")


# ---------- POL-9: the published layout for the drawn map ----------

# Only these fields of each snapshot list reach the page. Everything else in the
# snapshot (location, zone, equipment rows, policies...) stays on the server.
LAYOUT_FIELDS = {
    "assets": ("id", "code", "name", "asset_kind", "geometry", "heading_deg", "is_visible", "is_active"),
    "linear_axes": ("id", "asset_id", "code", "axis_kind", "points", "width_m", "lane_count", "is_enabled"),
    "linear_markers": ("axis_id", "marker_kind", "sequence", "code", "name", "latitude", "longitude"),
    "berth_segments": (
        "code", "name", "quay_face_axis_id", "start_chainage_m", "end_chainage_m", "water_side", "is_active",
    ),
    "storage_grids": (
        "id", "layout_asset_id", "name", "latitude", "longitude", "heading_deg", "slot_heading_deg",
        "pile_length_m", "pile_width_m", "bay_use_heading_axis", "max_bays", "max_rows",
    ),
    # D-115: the display label and the entry's own size ride along with each pile
    # (bay stays the physical index); even_bays are the 40' addresses over two
    # cells, built by MiniTOS and drawn as they come (never derived here).
    "piles": (
        "id", "storage_grid_id", "bay", "bay_name", "row", "row_name", "latitude", "longitude",
        "length_m", "width_m", "allows_20", "allows_40", "allows_45",
    ),
    "even_bays": (
        "storage_grid_id", "bay_name", "label", "row", "row_name", "latitude", "longitude",
        "length_m", "width_m", "spans", "allows_20", "allows_40", "allows_45",
    ),
    "transfer_interfaces": (
        "id", "code", "name", "interface_kind", "geometry", "lane_count", "lane_spacing_m", "is_enabled",
    ),
    "interface_positions": ("transfer_interface_id", "code", "latitude", "longitude", "heading_deg", "is_enabled"),
    "route_nodes": ("id", "point", "is_enabled"),
    "route_edges": ("from_node_id", "to_node_id", "movement_mode", "is_enabled"),
}
# A guard against a runaway snapshot bloating the page.
MAX_ROWS_PER_LIST = 5000


def _layout_rows(rows, fields):
    if not isinstance(rows, list):
        return []
    trimmed = []
    for row in rows[:MAX_ROWS_PER_LIST]:
        if isinstance(row, dict):
            trimmed.append({field: row[field] for field in fields if field in row})
    return trimmed


def site_layout(site):
    """The drawable part of one Site's published layout, or None.

    A missing, empty or malformed ``snapshot_payload`` gives None; the map then
    fits the CHEs as before. Coordinates stay WGS-84 [longitude, latitude].
    """
    payload = getattr(site, "snapshot_payload", None)
    layout = payload.get("layout") if isinstance(payload, dict) else None
    if not isinstance(layout, dict):
        return None
    result = {key: _layout_rows(layout.get(key), fields) for key, fields in LAYOUT_FIELDS.items()}
    if not any(result.values()):
        return None
    result["site_id"] = site.pk
    result["site_code"] = getattr(site, "code", "")
    return result


@register.simple_tag
def equipment_layout_data(sites, site_id=""):
    """Layouts to draw: the filtered Site's, else every listed Site's."""
    wanted = str(site_id or "").strip()
    layouts = []
    for site in sites:
        if wanted and str(site.pk) != wanted:
            continue
        layout = site_layout(site)
        if layout is not None:
            layouts.append(layout)
    return layouts


# ---------- POL-10: the map origin for the base map ----------


def _coordinate(value, limit):
    """A finite number within ``limit`` (a real number, not a bool or text), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or abs(value) > limit:
        return None
    return float(value)


def site_map_origin(site):
    """The Site's map origin as ``[longitude, latitude]`` (D-096), or None.

    It is the snapshot ``location.map_origin_*``, else ``location.longitude/latitude``
    (the MiniTOS terminal editor uses the same fallback). Only these two numbers reach the page.
    """
    payload = getattr(site, "snapshot_payload", None)
    location = payload.get("location") if isinstance(payload, dict) else None
    if not isinstance(location, dict):
        return None
    for lon_key, lat_key in (("map_origin_longitude", "map_origin_latitude"), ("longitude", "latitude")):
        lon = _coordinate(location.get(lon_key), 180)
        lat = _coordinate(location.get(lat_key), 90)
        # 0, 0 is "never set", not a terminal in the Gulf of Guinea.
        if lon is not None and lat is not None and (lon, lat) != (0.0, 0.0):
            return [lon, lat]
    return None


@register.simple_tag
def equipment_map_origin(sites, site_id=""):
    """The map origin the base map is centred on when there is nothing to draw: the filtered
    Site's, else the first listed Site that has one. None when no Site has an origin."""
    wanted = str(site_id or "").strip()
    for site in sites:
        if wanted and str(site.pk) != wanted:
            continue
        origin = site_map_origin(site)
        if origin is not None:
            return origin
    return None
