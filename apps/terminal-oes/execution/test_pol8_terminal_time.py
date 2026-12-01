"""POL-8: the equipment console shows times in the terminal time zone.

The zone comes from the published Site snapshot that MiniTOS sends
(``SiteProjection.snapshot_payload["location"]["timezone"]``), with no contract
change; without it the console falls back to UTC and says so. Labels carry the
UTC offset like MiniTOS, and a missing time is ``—`` with no zone label.
"""

import re
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from . import terminal_time
from .models import EnterpriseProjection, EquipmentState, SiteProjection

FIELD_RE = r'data-field="{field}"[^>]*>(?P<value>[^<]*)<'
# Europe/Madrid falls back at 03:00 CEST on 25 Oct 2026: 02:30 local happens twice.
FIRST_0230 = datetime(2026, 10, 25, 0, 30, 5, tzinfo=UTC)
SECOND_0230 = datetime(2026, 10, 25, 1, 30, 5, tzinfo=UTC)


def field_value(html, field):
    match = re.search(FIELD_RE.format(field=field), html)
    return match["value"] if match else None


def snapshot(timezone_name):
    return {"site": {"configuration_revision": 1}, "location": {"id": 1, "name": "T", "timezone": timezone_name}}


class TerminalTimeFormatTests(TestCase):
    def test_zone_is_read_from_the_snapshot_location_row(self):
        site = SimpleNamespace(snapshot_payload=snapshot("Europe/Madrid"))
        self.assertEqual(terminal_time.snapshot_timezone_name(site), "Europe/Madrid")
        self.assertEqual(
            terminal_time.format_terminal_time(FIRST_0230, site), "2026-10-25 02:30:05 Europe/Madrid (UTC+02:00)",
        )
        self.assertEqual(
            terminal_time.format_terminal_time(SECOND_0230, site), "2026-10-25 02:30:05 Europe/Madrid (UTC+01:00)",
        )

    def test_fallback_to_a_labelled_utc(self):
        for payload in ({}, {"location": {}}, {"location": {"timezone": ""}}, snapshot("Mars/Olympus"), None, []):
            with self.subTest(payload=payload):
                site = SimpleNamespace(snapshot_payload=payload)
                self.assertEqual(terminal_time.format_terminal_time(FIRST_0230, site), "2026-10-25 00:30:05 UTC+00:00")
                self.assertIn("UTC", terminal_time.zone_note(site))
        self.assertEqual(terminal_time.format_terminal_time(FIRST_0230, None), "2026-10-25 00:30:05 UTC+00:00")

    def test_missing_time_is_a_dash_without_a_zone(self):
        site = SimpleNamespace(snapshot_payload=snapshot("Europe/Madrid"))
        self.assertEqual(terminal_time.format_terminal_time(None, site), "—")
        self.assertEqual(terminal_time.zone_label(None, site), "")


class EquipmentConsoleTerminalTimeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="pol8-oes", password="secret")
        self.client.force_login(self.user)
        enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="pol8-enterprise", name="POL-8 Enterprise",
        )
        self.site = SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=enterprise, source_location_id=1,
            code="pol8-terminal", name="POL-8 Terminal", snapshot_payload=snapshot("Europe/Madrid"),
        )
        self.equipment = EquipmentState.objects.create(
            site=self.site, tos_che_id=21, name="QC01", equipment_type_code="QC",
            powered_on=True, is_available=True, source_timestamp=FIRST_0230, last_seen_at=FIRST_0230,
        )

    def console(self):
        response = self.client.get(reverse("equipment-console-list"), {"equipment": self.equipment.pk})
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_last_seen_in_the_terminal_zone_from_the_snapshot(self):
        html = self.console()
        self.assertEqual(field_value(html, "last-seen"), "2026-10-25 02:30:05 Europe/Madrid (UTC+02:00)")
        self.assertIn("Times in Europe/Madrid, the terminal time zone from the published Site snapshot.", html)
        self.assertNotIn(" UTC<", html)

    def test_manual_override_time_in_the_terminal_zone(self):
        self.equipment.manual_override_at = SECOND_0230
        self.equipment.manual_override_by = "pol8-oes"
        self.equipment.save()
        self.assertEqual(
            field_value(self.console(), "manual-override-at"), "2026-10-25 02:30:05 Europe/Madrid (UTC+01:00)",
        )

    def test_without_a_snapshot_zone_the_console_shows_labelled_utc(self):
        self.site.snapshot_payload = {}
        self.site.save(update_fields=["snapshot_payload"])
        html = self.console()
        self.assertEqual(field_value(html, "last-seen"), "2026-10-25 00:30:05 UTC+00:00")
        self.assertIn("Times in UTC: the Site snapshot has no terminal time zone.", html)

    def test_no_override_time_means_no_override_line(self):
        self.assertIsNone(field_value(self.console(), "manual-override-at"))
