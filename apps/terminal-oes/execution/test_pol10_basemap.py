"""POL-10 (D-096): the OES console's optional Street / Satellite base map.

The map toggle, the Mercator view, the offline fallback and the state machine are
covered by the Node tests (``equipment_console_geo.test.js`` and
``equipment_console_basemap.test.js``). These tests check what the server renders:
the Site's map origin, the toolbar, the inlined script and, above all, that the
console still asks for nothing outside this server when it opens.
"""

import json
import re
import uuid

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from .models import EnterpriseProjection, EquipmentState, SiteProjection
from .templatetags import equipment_live_tags
from .test_pol9_drawn_layout import json_script, published_snapshot

# D-096: Yael's point, Lazaro Cardenas, [longitude, latitude].
D096_ORIGIN = [-102.1677284, 17.9680731]


class BasemapConsoleTests(TestCase):
    """One Site with the published import_v1 layout and a QC, as in the POL-9 tests."""

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user(username="pol10-oes", password="pol10-local-only"))
        enterprise = EnterpriseProjection.objects.create(source_id=uuid.uuid4(), code="pol10-enterprise", name="POL-10 Enterprise")
        self.site = self.make_site(enterprise, "pol10-terminal", 1, published_snapshot())
        self.enterprise = enterprise
        self.qc = self.make_che(self.site, "QC01", 1)

    def make_che(self, site, name, tos_id):
        now = timezone.now()
        return EquipmentState.objects.create(
            site=site, tos_che_id=tos_id, name=name, equipment_type_code="STS", powered_on=True, is_available=True,
            latitude=17.9703189, longitude=-102.1663118, rotation=0.0, device_connected=True, data_valid=True,
            source_timestamp=now, last_seen_at=now,
        )

    def make_site(self, enterprise, code, location_id, payload):
        return SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=enterprise, source_location_id=location_id,
            code=code, name=code.title(), snapshot_payload=payload,
        )

    def console(self, **params):
        response = self.client.get(reverse("equipment-console-list"), params)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_console_embeds_the_d096_map_origin(self):
        origin = json_script(self.console(), "equipment-map-origin")
        self.assertEqual(origin, D096_ORIGIN)

    def test_only_the_two_origin_numbers_reach_the_page(self):
        html = self.console()
        block = html.split('id="equipment-map-origin"', 1)[1].split("</script>", 1)[0]
        self.assertEqual(json.loads(block.split(">", 1)[1]), D096_ORIGIN)
        for absent in ("timezone", "map_width_m", "location_type", "name"):
            self.assertNotIn(absent, block)

    def test_origin_follows_the_site_filter(self):
        other_payload = published_snapshot()
        other_payload["location"]["map_origin_longitude"] = 2.17
        other_payload["location"]["map_origin_latitude"] = 41.35
        other = self.make_site(self.enterprise, "pol10-other", 2, other_payload)
        self.make_che(other, "QC09", 9)
        self.assertEqual(json_script(self.console(site_id=str(other.pk)), "equipment-map-origin"), [2.17, 41.35])
        self.assertEqual(json_script(self.console(site_id=str(self.site.pk)), "equipment-map-origin"), D096_ORIGIN)
        self.assertIsNone(json_script(self.console(site_id="999999"), "equipment-map-origin"))

    def test_no_origin_renders_null_and_the_console_still_works(self):
        for payload in ({}, {"location": None}, {"location": {}}, {"location": {"map_origin_latitude": 1.0}}):
            with self.subTest(payload=payload):
                self.site.snapshot_payload = payload
                self.site.save(update_fields=["snapshot_payload"])
                html = self.console(equipment=self.qc.pk)
                self.assertIsNone(json_script(html, "equipment-map-origin"))
                self.assertIn('data-map-mode="street"', html)

    def test_toolbar_has_off_street_satellite_with_off_selected(self):
        html = self.console()
        buttons = re.findall(r'<button type="button" data-map-mode="(\w+)" aria-pressed="(\w+)">(\w+)</button>', html)
        self.assertEqual(buttons, [("off", "true", "Off"), ("street", "false", "Street"), ("satellite", "false", "Satellite")])
        self.assertIn('id="equipment-basemap"', html)
        self.assertIn('data-role="map-note"', html)
        self.assertIn('data-role="map-attribution"', html)
        # The toolbar sits under the map frame, the base map element behind the canvas.
        self.assertLess(html.index('id="equipment-map"'), html.index('data-role="map-toolbar"'))
        self.assertLess(html.index('id="equipment-basemap"'), html.index('id="equipment-map"'))

    def test_opening_the_console_requests_nothing_outside_this_server(self):
        html = self.console(equipment=self.qc.pk)
        # No external <script src>, <link href>, <img src>, <iframe>, CSS url() or @import in the markup.
        self.assertNotRegex(html, r"<(?:script|img|iframe|source|video|audio)\b[^>]*\bsrc=\s*[\"']?(?:https?:)?//")
        self.assertNotRegex(html, r"<link\b[^>]*\bhref=\s*[\"']?(?:https?:)?//")
        self.assertNotRegex(html, r"url\(\s*[\"']?(?:https?:)?//")
        self.assertNotRegex(html, r"@import")
        # MapLibre is only ever added by the script when a map is chosen.
        self.assertNotIn("maplibre-gl.js\"", html.split("<script>")[0])

    def test_basemap_script_is_inlined_before_the_layout_script(self):
        html = self.console()
        source = equipment_live_tags.BASEMAP_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn(source, html)
        self.assertLess(html.index("global.EquipmentConsoleBasemap = basemap"), html.index("global.EquipmentConsoleLayout = layout"))
        self.assertLess(html.index('id="equipment-map-origin"'), html.index("EquipmentConsoleLayout.createMap("))

    def test_d107_default_view_is_in_the_inlined_script_and_the_origin_stays_d096(self):
        html = self.console()
        # D-107 (Yael, 2 Dec): [lon, lat] [-102.16437, 17.96939], zoom 16.37, bearing -92.8 (her note labelled
        # the two coordinates the other way round). It is a constant of the inlined layout script ...
        self.assertRegex(
            html,
            r"DEFAULT_VIEW = Object\.freeze\(\{ center: Object\.freeze\(\[-102\.16437, 17\.96939\]\), zoom: 16\.37, bearing: -92\.8 \}\)",
        )
        # ... and not a server setting: the seed map origin is still the D-096 point, the page carries nothing else.
        self.assertEqual(json_script(html, "equipment-map-origin"), D096_ORIGIN)
        self.assertNotIn("default_zoom", html)

    def test_page_has_no_banned_strings(self):
        html = self.console(equipment=self.qc.pk)
        for forbidden in ("MS" + "CU", "Mexico" + "_City", "Mexico" + " City"):
            self.assertNotIn(forbidden, html)


class SiteMapOriginHelperTests(SimpleTestCase):
    class Site:
        def __init__(self, payload, pk=1):
            self.snapshot_payload = payload
            self.pk = pk

    def test_map_origin_then_location_then_none(self):
        origin = equipment_live_tags.site_map_origin
        self.assertEqual(origin(self.Site({"location": {"map_origin_longitude": -102.1677284, "map_origin_latitude": 17.9680731,
                                                          "longitude": 1.0, "latitude": 2.0}})), D096_ORIGIN)
        self.assertEqual(origin(self.Site({"location": {"longitude": 3, "latitude": 4}})), [3.0, 4.0], "the editor's fallback")
        self.assertEqual(origin(self.Site({"location": {"map_origin_longitude": None, "map_origin_latitude": None,
                                                          "longitude": 3.5, "latitude": 4.5}})), [3.5, 4.5])
        # One half of a pair is not an origin.
        self.assertIsNone(origin(self.Site({"location": {"map_origin_longitude": 5.0}})))

    def test_junk_is_none(self):
        origin = equipment_live_tags.site_map_origin
        for payload in (None, 5, "x", [], {}, {"location": None}, {"location": []}, {"location": "x"},
                        {"location": {"map_origin_longitude": "x", "map_origin_latitude": "y"}},
                        {"location": {"map_origin_longitude": True, "map_origin_latitude": True}},
                        {"location": {"map_origin_longitude": 181, "map_origin_latitude": 0.5}},
                        {"location": {"map_origin_longitude": 10, "map_origin_latitude": -91}},
                        {"location": {"map_origin_longitude": float("nan"), "map_origin_latitude": 3.0}},
                        {"location": {"map_origin_longitude": 0, "map_origin_latitude": 0}}):
            with self.subTest(payload=payload):
                self.assertIsNone(origin(self.Site(payload)))

    def test_origin_tag_filters_by_site_and_takes_the_first_listed_one(self):
        sites = [self.Site({}, pk=1), self.Site({"location": {"longitude": 10, "latitude": 20}}, pk=2),
                 self.Site({"location": {"longitude": 30, "latitude": 40}}, pk=3)]
        self.assertEqual(equipment_live_tags.equipment_map_origin(sites), [10.0, 20.0])
        self.assertEqual(equipment_live_tags.equipment_map_origin(sites, "3"), [30.0, 40.0])
        self.assertIsNone(equipment_live_tags.equipment_map_origin(sites, "1"))
        self.assertIsNone(equipment_live_tags.equipment_map_origin([]))

    def test_basemap_script_is_safe_to_inline(self):
        html = str(equipment_live_tags.equipment_console_basemap_script())
        self.assertTrue(html.startswith("<script>") and html.endswith("</script>"))
        body = html[len("<script>"):-len("</script>")]
        self.assertNotIn("</script", body.lower())
        self.assertIn("global.EquipmentConsoleBasemap = basemap", body)
