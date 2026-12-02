"""POL-8: OES console times in the terminal's time zone (no contract change).

The OES has no terminal zone of its own. MiniTOS publishes the Site snapshot
(``minitos_core/services/site_sync.py::build_execution_snapshot``) with the
terminal's ``Location`` row under ``location``, and the OES keeps it in
``SiteProjection.snapshot_payload``. ``site_zone`` reads ``location.timezone``
from there; a missing projection, a snapshot without the field or an unknown
zone name falls back to UTC, and the label says so.

Labels match MiniTOS (``minitos_core/demo_display.py``): the zone name plus the
UTC offset at that instant, ``Europe/Madrid (UTC+02:00)``, plain ``UTC+00:00``
for UTC. A missing time is ``—`` with no zone label.
"""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MISSING_VALUE = "—"
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
UTC_NAME = "UTC"


def snapshot_timezone_name(site):
    """The terminal zone name in ``site.snapshot_payload["location"]``, or ``None``."""
    payload = getattr(site, "snapshot_payload", None)
    if not isinstance(payload, dict):
        return None
    location = payload.get("location")
    if not isinstance(location, dict):
        return None
    name = location.get("timezone")
    return name.strip() if isinstance(name, str) and name.strip() else None


def site_zone(site):
    """``(zone name, ZoneInfo, from_snapshot)``; UTC when the snapshot has no valid zone."""
    name = snapshot_timezone_name(site)
    if name:
        try:
            return name, ZoneInfo(name), True
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return UTC_NAME, ZoneInfo(UTC_NAME), False


def utc_offset_text(value):
    offset = value.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "-" if minutes < 0 else "+"
    hours, minutes = divmod(abs(minutes), 60)
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def zone_label(value, site):
    """Zone name and UTC offset for ``value`` at ``site``; ``""`` when ``value`` is empty."""
    if value is None:
        return ""
    name, zone, _ = site_zone(site)
    offset = utc_offset_text(value.astimezone(zone))
    return offset if name == UTC_NAME else f"{name} ({offset})"


def format_terminal_time(value, site):
    """``YYYY-MM-DD HH:MM:SS <zone label>`` in the terminal zone, or ``—`` (no zone)."""
    if value is None:
        return MISSING_VALUE
    _, zone, _ = site_zone(site)
    return f"{value.astimezone(zone).strftime(TIME_FORMAT)} {zone_label(value, site)}"


def zone_note(site):
    """One line for the console heading: which zone the times are in, and why."""
    name, _, from_snapshot = site_zone(site)
    if from_snapshot:
        return f"Times in {name}, the terminal time zone from the published Site snapshot."
    return "Times in UTC: the Site snapshot has no terminal time zone."
