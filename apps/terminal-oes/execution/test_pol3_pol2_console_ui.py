"""POL-3 / POL-2 UI: the equipment console page wires up live updates.

The live behaviour itself (polling, ETag, Connection lost, current action text)
is covered by the Node tests in ``static/execution/equipment_console_live.test.js``.
These tests check what the server renders: the hooks that script needs, the
config it reads, that the script is inlined (the OES container serves no static
files), and that the page works before the live endpoint (POL-1) is deployed.
"""

import json
import re
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone

from .models import EnterpriseProjection, EquipmentState, SiteProjection
from .services.live_equipment import (
    NO_CURRENT_ACTION,
    TAG_CATEGORY,
    action_details_for,
    action_summary_for,
    no_result_view_for,
)
from .templatetags import equipment_live_tags

CONSOLE_URL = "/equipment/"
LIVE_URL = "/equipment/live.json"


def snapshot(zone):
    return {"site": {"configuration_revision": 1}, "location": {"id": 1, "name": "T", "timezone": zone}}


def json_script(html, element_id):
    match = re.search(rf'<script id="{element_id}" type="application/json">(.*?)</script>', html, re.S)
    assert match, f"{element_id} not rendered"
    return json.loads(match.group(1))


class ConsoleLiveUiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="pol3-oes", password="pol3-local-only")
        self.client.force_login(self.user)
        self.enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="pol3-enterprise", name="POL-3 Enterprise",
        )
        self.site = self.make_site("pol3-terminal", 1, snapshot("Europe/Madrid"))
        self.equipment = self.make_che(self.site, "QC01", 11)

    def make_site(self, code, location_id, payload):
        return SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=self.enterprise, source_location_id=location_id,
            code=code, name=code.title(), snapshot_payload=payload,
        )

    def make_che(self, site, name, tos_id, **extra):
        values = {
            "powered_on": True, "is_available": True, "latitude": 17.94, "longitude": -102.15,
            "rotation": 90.0, "energy_level": 75.0, "device_connected": True, "data_valid": True,
            "source_timestamp": timezone.now(), "last_seen_at": timezone.now(),
        }
        values.update(extra)
        return EquipmentState.objects.create(site=site, tos_che_id=tos_id, name=name, equipment_type_code="STS", **values)

    def console(self, **params):
        response = self.client.get(reverse("equipment-console-list"), params)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    # ---- hooks the live script needs ----

    def test_console_still_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("equipment-console-list"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(reverse("login")))

    def test_status_stamp_connection_lost_and_refresh_fallback(self):
        html = self.console(equipment=self.equipment.pk)
        self.assertIn('data-role="live-stamp"', html)
        self.assertRegex(html, r'<span class="connection-lost" data-role="connection-lost"[^>]*\bhidden>Connection lost</span>')
        self.assertRegex(html, rf'<a class="button" href="{CONSOLE_URL}\?equipment={self.equipment.pk}">Refresh</a>')

    def test_list_rows_carry_ids_dot_energy_and_the_current_action_tag(self):
        other = self.make_che(self.site, "QC02", 12)
        html = self.console(equipment=other.pk)
        self.assertIn('data-role="equipment-rows"', html)
        for item in (self.equipment, other):
            self.assertIn(f'data-equipment-id="{item.pk}"', html)
        self.assertEqual(html.count('data-role="status-dot"'), 2)
        self.assertEqual(html.count('data-role="equipment-energy"'), 2)
        self.assertEqual(len(re.findall(r'data-role="action-tag"', html)), 2)
        self.assertRegex(html, r'<span class="action-tag action-idle" data-role="action-tag" title="Idle">Idle</span>')
        self.assertEqual(len(re.findall(r'data-role="action-tag" title="Idle">Idle</span>', html)), 2)
        self.assertRegex(html, rf'<tr class="selected" data-equipment-id="{other.pk}">')
        self.assertRegex(html, rf'<tr class="" data-equipment-id="{self.equipment.pk}">')
        self.assertIn('data-role="equipment-count">2<', html)

    def test_inspector_server_renders_the_current_action(self):
        html = self.console(equipment=self.equipment.pk)
        self.assertIn(f'data-role="inspector-live" data-equipment-id="{self.equipment.pk}"', html)
        self.assertRegex(html, r'<section class="current-action" data-role="current-action"[^>]*>\s*<h3>Current action</h3>')
        self.assertRegex(
            html,
            r'<span class="action-tag action-idle" data-role="action-tag-detail" title="Idle">Idle</span>',
        )
        self.assertIn('<p class="action-summary" data-role="action-summary">Idle</p>', html)
        self.assertNotIn("Loading current action…", html)
        self.assertRegex(html, r'<dl class="action-details" data-role="action-details" hidden>')
        self.assertIn('data-role="live-facts"', html)
        # The block sits above the facts (near the top of the inspector).
        self.assertLess(html.index('data-role="current-action"'), html.index('data-role="live-facts"'))

    def test_powered_off_che_server_renders_the_powered_off_tag(self):
        EquipmentState.objects.filter(pk=self.equipment.pk).update(powered_on=False)
        html = self.console(equipment=self.equipment.pk)
        pill = '<span class="action-tag action-off" data-role="action-tag" title="Powered off">Powered off</span>'
        detail = '<span class="action-tag action-off" data-role="action-tag-detail" title="Powered off">Powered off</span>'
        self.assertIn(pill, html)
        self.assertIn(detail, html)
        self.assertIn('<p class="action-summary" data-role="action-summary">Powered off</p>', html)

    def test_waiting_is_not_shown_as_running_and_done_is_used_not_complete(self):
        html = self.console(equipment=self.equipment.pk)
        section = html[html.index('data-role="current-action"'):html.index('data-role="live-facts"')]
        self.assertNotIn("Running", section)
        self.assertNotIn("Complete", section)
        self.assertNotIn(">IN<", section)
        self.assertNotIn(">OT<", section)

    def test_the_hint_has_hidden_slots_in_the_list_and_the_inspector_when_nothing_is_overdue(self):
        html = self.console(equipment=self.equipment.pk)
        self.assertEqual(html.count('data-role="no-result-tag" hidden'), 1)
        self.assertRegex(html, r'<div class="no-result" data-role="no-result" hidden>')
        self.assertIn('data-role="no-result-tag-detail" hidden', html)
        self.assertNotIn("No result", re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S))

    def test_inspector_shows_the_empty_action_state_when_none_is_reported(self):
        response = self.client.get(reverse("equipment-console-list"), {"equipment": self.equipment.pk})
        self.assertEqual(response.status_code, 200)
        context = response.context[0].flatten()
        context["selected_action_summary"] = {"tag": "", "summary": "", "category": "idle"}
        context["selected_action_details"] = []
        for item in context["equipment"]:
            item.action_summary = {"tag": "", "summary": "", "category": "idle"}
        html = render_to_string(
            "execution/equipment_console.html",
            context,
            request=response.wsgi_request,
        )
        self.assertIn(f'<p class="action-summary" data-role="action-summary">{NO_CURRENT_ACTION}</p>', html)
        self.assertIn('data-role="action-tag-detail" hidden', html)
        self.assertRegex(html, r'<dl class="action-details" data-role="action-details" hidden>')
        self.assertIn('<span data-role="action-tag" hidden></span>', html)
        self.assertNotIn("Loading current action…", html)

    def test_raw_telemetry_is_collapsed_and_the_override_form_is_still_there(self):
        html = self.console(equipment=self.equipment.pk)
        self.assertRegex(html, r"<details><summary>Raw telemetry</summary>")
        self.assertNotRegex(html, r"<details[^>]*\bopen")
        self.assertIn('<form class="override-form" method="post">', html)
        self.assertIn("Apply override", html)

    def test_stale_flag_matches_the_stale_rule(self):
        fresh = self.console(equipment=self.equipment.pk)
        self.assertRegex(fresh, r'data-role="stale-flag" hidden>Stale<')
        EquipmentState.objects.filter(pk=self.equipment.pk).update(last_seen_at=timezone.now() - timedelta(hours=1))
        stale = self.console(equipment=self.equipment.pk)
        self.assertRegex(stale, r'data-role="stale-flag">Stale<')
        EquipmentState.objects.filter(pk=self.equipment.pk).update(last_seen_at=timezone.now(), device_connected=False)
        self.assertRegex(self.console(equipment=self.equipment.pk), r'data-role="stale-flag">Stale<')

    def test_empty_fleet_renders_without_an_inspector(self):
        EquipmentState.objects.all().delete()
        html = self.console()
        self.assertRegex(html, r'<div class="empty-state" data-role="equipment-empty">No equipment state received.</div>')
        self.assertIn('data-role="equipment-rows"', html)
        self.assertNotIn('data-role="inspector-live"', html)
        self.assertIn("EquipmentConsoleLive.init(window, document)", html)

    def test_empty_state_is_hidden_when_there_is_equipment(self):
        self.assertRegex(self.console(), r'data-role="equipment-empty" hidden>')

    # ---- config, script and map hook ----

    def test_live_config_points_at_the_endpoint_and_carries_the_terminal_zone(self):
        config = json_script(self.console(), "equipment-live-config")
        self.assertEqual(config["live_url"], LIVE_URL)
        self.assertEqual(config["site_id"], "")
        self.assertEqual(config["zones"], {str(self.site.pk): "Europe/Madrid"})
        self.assertEqual(config["stamp_zone"], "Europe/Madrid")
        self.assertEqual(config["interval_ms"], 2000)

    def test_site_filter_is_passed_on_to_the_poll(self):
        config = json_script(self.console(site_id=str(self.site.pk)), "equipment-live-config")
        self.assertEqual(config["site_id"], str(self.site.pk))

    def test_utc_fallback_when_the_snapshot_has_no_valid_zone(self):
        second = self.make_site("pol3-second", 2, {"location": {"timezone": "Mars/Olympus"}})
        self.make_che(second, "QC09", 19)
        config = json_script(self.console(), "equipment-live-config")
        self.assertEqual(config["zones"][str(second.pk)], "UTC")
        self.assertEqual(config["zones"][str(self.site.pk)], "Europe/Madrid")
        self.assertEqual(config["stamp_zone"], "UTC", "sites in different zones: the stamp says UTC")

    def test_script_is_inlined_without_external_requests(self):
        html = self.console(equipment=self.equipment.pk)
        self.assertNotRegex(html, r"<script[^>]+src=")
        self.assertIn("global.EquipmentConsoleLive = live", html)
        self.assertIn("EquipmentConsoleLive.init(window, document)", html)
        self.assertLess(html.index("global.EquipmentConsoleLive = live"), html.index("EquipmentConsoleLive.init("))
        source = equipment_live_tags.SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn(source, html)

    @override_settings(OES_REACT_CONSOLE_SPIKE_ENABLED=False)
    def test_map_listens_for_live_positions(self):
        html = self.console(equipment=self.equipment.pk)
        # POL-9: the map script (equipment_console_layout.js) is inlined and listens for each poll.
        self.assertIn('doc.addEventListener("oes:equipment-live"', html)
        self.assertIn('id="equipment-map-data"', html)
        self.assertIn("EquipmentConsoleLayout.createMap(window, document)", html)

    def test_page_has_no_mexico_or_container_prefix_text(self):
        html = self.console(equipment=self.equipment.pk)
        # Spelled in pieces so this file itself stays free of the banned strings.
        for forbidden in ("MS" + "CU", "Mexico" + "_City", "Mexico" + " City"):
            self.assertNotIn(forbidden, html)

    def test_live_url_matches_the_route_once_the_endpoint_exists(self):
        try:
            match = resolve(LIVE_URL)
        except Resolver404:
            self.skipTest("GET /equipment/live.json (POL-1) is not deployed yet; the console polls it once it is")
        self.assertEqual(match.url_name, "equipment-live")
        response = self.client.get(LIVE_URL)
        self.assertEqual(response.status_code, 200)
        self.assertIn("equipment", response.json())

    def test_console_does_not_break_without_the_live_endpoint(self):
        # The URL is built from the console path, never reversed by name.
        self.assertEqual(reverse("equipment-console-list") + "live.json", LIVE_URL)


class SnapshotZoneTests(SimpleTestCase):
    class Site:
        def __init__(self, payload):
            self.snapshot_payload = payload

    def zone(self, payload):
        return equipment_live_tags._snapshot_zone(self.Site(payload))

    def test_valid_zone(self):
        self.assertEqual(self.zone(snapshot("Europe/Madrid")), "Europe/Madrid")
        self.assertEqual(self.zone(snapshot(" UTC ")), "UTC")

    def test_everything_else_is_utc(self):
        for payload in (None, [], {}, {"location": None}, {"location": {}}, {"location": {"timezone": ""}},
                        {"location": {"timezone": 5}}, snapshot("Mars/Olympus"), snapshot("../etc")):
            with self.subTest(payload=payload):
                self.assertEqual(self.zone(payload), "UTC")

    def test_script_source_is_safe_to_inline(self):
        html = str(equipment_live_tags.equipment_console_live_script())
        self.assertTrue(html.startswith("<script>"))
        self.assertTrue(html.endswith("</script>"))
        self.assertNotIn("</script", html[len("<script>"):-len("</script>")].lower())



class ActionPresentationTests(SimpleTestCase):
    """The SSR helper matches equipment_console_live.js actionSummary / actionDetails."""

    STATES = [
        ("Discharging", "Discharging QZXU1234568 from the vessel", "work"),
        ("Loading", "Loading QZXU1234568 onto the truck", "work"),
        ("Driving", "Driving to the quay with QZXU1234568", "work"),
        ("Moving", "Moving to bay 12", "work"),
        ("Stacking", "Stacking QZXU1234568 at 04-12-1", "work"),
        ("Assigned", "Assigned QZXU1234568", "work"),
        ("Waiting", "Waiting for TT01 at the quay", "wait"),
        ("Hand-off", "Handing over QZXU1234568 to TT01", "work"),
        ("Idle", "Idle since 19:12 UTC", "idle"),
        ("Failed", "Job failed: blocked slot", "alert"),
        ("Cancelled", "Job cancelled", "alert"),
        ("Maintenance", "Maintenance", "off"),
        ("Powered off", "Powered off", "off"),
        ("Unavailable", "Unavailable", "off"),
    ]

    class Site:
        def __init__(self, zone):
            self.snapshot_payload = {"location": {"timezone": zone}}

    def test_action_summary_matches_the_js_categories(self):
        self.assertEqual(set(TAG_CATEGORY), {
            "Assigned", "Discharging", "Loading", "Driving", "Moving", "Stacking",
            "Hand-off", "Working", "Waiting", "Idle", "Failed", "Cancelled",
            "Maintenance", "Powered off", "Unavailable",
        })
        for tag, summary, category in self.STATES:
            self.assertEqual(
                action_summary_for({"tag": tag, "summary": summary, "status": "executing"}),
                {"tag": tag, "summary": summary, "category": category},
                tag,
            )
        self.assertEqual(
            action_summary_for({"tag": "Idle"}),
            {"tag": "Idle", "summary": "Idle", "category": "idle"},
        )
        self.assertEqual(
            action_summary_for({"tag": "Brand new", "summary": "Doing it"}),
            {"tag": "Brand new", "summary": "Doing it", "category": "idle"},
        )
        for empty in (None, {}, "x", 1):
            self.assertEqual(action_summary_for(empty), {"tag": "", "summary": "", "category": "idle"})

    def test_no_result_view_matches_the_js_no_result_view(self):
        words = {
            "no_result": True,
            "no_result_badge": "No result",
            "no_result_summary": "No result since 08:12 UTC",
            "no_result_detail": "QC01: no result for 3 min on X (order #41), discharging. Last progress 08:12 UTC.",
        }
        self.assertEqual(no_result_view_for({"tag": "Discharging", **words}), {
            "badge": "No result",
            "summary": "No result since 08:12 UTC",
            "detail": words["no_result_detail"],
        })
        # Only an exact True counts; the JS agrees.
        for off in (False, None, "true", 1):
            self.assertIsNone(no_result_view_for({**words, "no_result": off}), off)
        for empty in (None, {}, "x", 1):
            self.assertIsNone(no_result_view_for(empty))
        self.assertIsNone(no_result_view_for({"tag": "Idle"}))  # a payload from before #118
        self.assertEqual(
            no_result_view_for({"no_result": True}),
            {"badge": "No result", "summary": "No result", "detail": ""},
        )
        # It is additive: the action summary is not touched by it.
        self.assertEqual(
            action_summary_for({"tag": "Discharging", "summary": "S", **words}),
            {"tag": "Discharging", "summary": "S", "category": "work"},
        )

    def test_action_details_match_the_js_facts(self):
        site = self.Site("Europe/Madrid")
        details = action_details_for({
            "order_id": 41,
            "container_number": "QZXU1234568",
            "step_number": 1,
            "total_steps": 3,
            "handoff_partner": "TT01",
            "started_at": "2026-12-01T08:14:50.000000Z",
        }, site)
        self.assertEqual(details, [
            {"label": "Order", "value": "#41"},
            {"label": "Container", "value": "QZXU1234568"},
            {"label": "Step", "value": "Step 1 of 3"},
            {"label": "Hand-off partner", "value": "TT01"},
            {"label": "Started", "value": "2026-12-01 09:14:50 Europe/Madrid (UTC+01:00)"},
        ])
        self.assertEqual(action_details_for({
            "order_id": None, "container_number": None, "step_number": None,
            "total_steps": None, "handoff_partner": None, "started_at": None,
        }, self.Site("UTC")), [])
        self.assertEqual(
            action_details_for({"step_number": 2, "total_steps": None}, self.Site("UTC")),
            [{"label": "Step", "value": "Step 2"}],
        )
        self.assertEqual(action_details_for(None, self.Site("UTC")), [])
        self.assertFalse(
            any("UTC" in entry["value"] for entry in action_details_for({"started_at": None}, self.Site("UTC"))),
        )
