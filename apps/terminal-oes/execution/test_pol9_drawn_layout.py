"""POL-9: the OES equipment console draws the published terminal layout.

The drawing itself (extraction, projection, CHE icons, colours, hit-testing,
click-to-select and live redraws) is covered by the Node tests in
``static/execution/equipment_console_layout.test.js``. These tests check what
the server embeds: the layout trimmed out of ``SiteProjection.snapshot_payload``
(quay, berth, bollards, yard block and piles, road, transfer lanes and
positions), the ``?site_id=`` filter, the inlined script and that a missing or
malformed snapshot still renders the console.
"""

import json
import re
import uuid
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import EnterpriseProjection, EquipmentState, SiteProjection
from .templatetags import equipment_live_tags

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "scenario_import_v1_events.json"


def published_snapshot():
    """The import_v1 (#77 seed) snapshot OES already uses, with the zone set to UTC."""
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))["snapshot_document"]["payload"]
    payload["location"]["timezone"] = "UTC"
    return payload


def json_script(html, element_id):
    match = re.search(rf'<script id="{element_id}" type="application/json">(.*?)</script>', html, re.S)
    assert match, f"{element_id} not rendered"
    return json.loads(match.group(1))


class DrawnLayoutConsoleTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="pol9-oes", password="pol9-local-only")
        self.client.force_login(self.user)
        self.enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="pol9-enterprise", name="POL-9 Enterprise",
        )
        payload = published_snapshot()
        # QC01's published position: it moves with the seed's map origin (D-096).
        qc01 = next(che for che in payload["equipment"]["ches"] if che["name"] == "QC01")
        self.che_position = (qc01["latitude"], qc01["longitude"])
        self.site = self.make_site("pol9-terminal", 1, payload)
        self.qc = self.make_che(self.site, "QC01", 1, "STS")

    def make_site(self, code, location_id, payload):
        return SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=self.enterprise, source_location_id=location_id,
            code=code, name=code.title(), snapshot_payload=payload,
        )

    def make_che(self, site, name, tos_id, type_code):
        now = timezone.now()
        return EquipmentState.objects.create(
            site=site, tos_che_id=tos_id, name=name, equipment_type_code=type_code,
            powered_on=True, is_available=True, latitude=self.che_position[0], longitude=self.che_position[1],
            rotation=0.0, device_connected=True, data_valid=True, source_timestamp=now, last_seen_at=now,
        )

    def console(self, **params):
        response = self.client.get(reverse("equipment-console-list"), params)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_console_embeds_the_published_layout(self):
        layouts = json_script(self.console(), "equipment-layout-data")
        self.assertEqual(len(layouts), 1)
        layout = layouts[0]
        self.assertEqual(layout["site_id"], self.site.pk)
        self.assertEqual(layout["site_code"], "pol9-terminal")
        kinds = {asset["code"]: asset["asset_kind"] for asset in layout["assets"]}
        self.assertEqual(kinds["QUAY-01"], "quay")
        self.assertEqual(kinds["BLOCK01"], "yard_block")
        self.assertEqual(kinds["ROAD-01"], "road")
        quay = next(asset for asset in layout["assets"] if asset["code"] == "QUAY-01")
        self.assertEqual(quay["geometry"]["type"], "Polygon")
        # Berth and its bollards along the quay face.
        self.assertEqual([segment["code"] for segment in layout["berth_segments"]], ["BERTH-01"])
        bollards = [marker for marker in layout["linear_markers"] if marker["marker_kind"] == "bollard"]
        self.assertEqual(len(bollards), 13)
        self.assertEqual({marker["axis_id"] for marker in bollards}, {layout["berth_segments"][0]["quay_face_axis_id"]})
        # Yard block and its pile grid.
        self.assertEqual([grid["name"] for grid in layout["storage_grids"]], ["BLOCK01"])
        self.assertEqual(len(layout["piles"]), 40)
        self.assertEqual(set(layout["piles"][0]), {
            "id", "storage_grid_id", "bay", "bay_name", "row", "row_name", "latitude", "longitude",
            "length_m", "width_m", "allows_20", "allows_40", "allows_45",
        })
        # D-115: ten 20' cells labelled 1, 3 ... 19, and the 40' addresses 2 ... 18 as payload entries.
        self.assertEqual(
            [pile["bay_name"] for pile in layout["piles"] if pile["row"] == 1],
            [str(number) for number in range(1, 20, 2)],
        )
        self.assertEqual(len(layout["even_bays"]), 36)
        self.assertEqual(
            sorted({entry["bay_name"] for entry in layout["even_bays"]}, key=int),
            [str(number) for number in range(2, 19, 2)],
        )
        self.assertEqual({entry["length_m"] for entry in layout["even_bays"]}, {12.516})
        self.assertTrue(all("bay" not in entry and "id" not in entry for entry in layout["even_bays"]))
        # Road centreline with its width, transfer lanes and positions.
        road = next(axis for axis in layout["linear_axes"] if axis["axis_kind"] == "road_centerline")
        self.assertEqual(road["width_m"], 14.0)
        self.assertEqual(sorted(item["code"] for item in layout["transfer_interfaces"]), ["BLOCK01-TL", "QC01-L1"])
        self.assertEqual(
            sorted(item["code"] for item in layout["interface_positions"]),
            ["BLOCK01-TL.01", "BLOCK01-TL.02", "QC01-L1.01"],
        )
        self.assertTrue(layout["route_nodes"] and layout["route_edges"])

    def test_only_drawable_fields_reach_the_page(self):
        html = self.console()
        layout = json_script(html, "equipment-layout-data")[0]
        self.assertEqual(set(layout) - {"site_id", "site_code"}, set(equipment_live_tags.LAYOUT_FIELDS))
        for key, fields in equipment_live_tags.LAYOUT_FIELDS.items():
            for row in layout[key]:
                self.assertLessEqual(set(row), set(fields), key)
        # Zone, location, equipment rows, policies and positions stay on the server.
        for absent in ("access_policies", "operational_positions", "positions", "timezone", "map_origin_latitude"):
            self.assertNotIn(f'"{absent}"', html.split('id="equipment-layout-data"', 1)[1].split("</script>", 1)[0])

    @override_settings(OES_REACT_CONSOLE_SPIKE_ENABLED=False)
    def test_layout_script_is_inlined_and_wired_before_the_poller(self):
        html = self.console(equipment=self.qc.pk)
        self.assertNotRegex(html, r"<script[^>]+src=")
        source = equipment_live_tags.LAYOUT_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn(source, html)
        self.assertIn("EquipmentConsoleLayout.createMap(window, document)", html)
        # The map listens before the poller's first payload arrives.
        self.assertLess(html.index("EquipmentConsoleLayout.createMap("), html.index("EquipmentConsoleLive.init("))
        self.assertLess(html.index('id="equipment-layout-data"'), html.index("EquipmentConsoleLayout.createMap("))

    def test_legend_names_the_action_colours(self):
        html = self.console()
        legend = re.search(r'<div class="map-legend" data-role="map-legend">(.*?)</div>', html, re.S).group(1)
        for name in ("Working", "Waiting", "Idle", "Failed", "Off", "Stale"):
            self.assertIn(name, legend)

    def test_site_filter_picks_that_sites_layout(self):
        other_payload = published_snapshot()
        other_payload["layout"]["storage_grids"][0]["name"] = "BLOCK02"
        other = self.make_site("pol9-other", 2, other_payload)
        self.make_che(other, "QC09", 9, "STS")
        both = json_script(self.console(), "equipment-layout-data")
        self.assertEqual(sorted(item["site_id"] for item in both), sorted([self.site.pk, other.pk]))
        only = json_script(self.console(site_id=str(other.pk)), "equipment-layout-data")
        self.assertEqual([item["site_id"] for item in only], [other.pk])
        self.assertEqual(only[0]["storage_grids"][0]["name"], "BLOCK02")
        unknown = json_script(self.console(site_id="999999"), "equipment-layout-data")
        self.assertEqual(unknown, [])

    def test_missing_empty_or_malformed_snapshot_still_renders(self):
        for payload in ({}, {"layout": None}, {"layout": []}, {"layout": {}}, {"layout": {"assets": "x", "piles": [1, None]}},
                        [], "not-a-dict", {"layout": {"assets": [], "piles": []}}):
            with self.subTest(payload=payload):
                SiteProjection.objects.filter(pk=self.site.pk).update(snapshot_payload=payload)
                html = self.console(equipment=self.qc.pk)
                self.assertEqual(json_script(html, "equipment-layout-data"), [])
                self.assertIn('id="equipment-map"', html)
                self.assertEqual(json_script(html, "equipment-map-data")[0]["name"], "QC01")

    def test_no_site_and_no_equipment_still_renders(self):
        EquipmentState.objects.all().delete()
        SiteProjection.objects.all().delete()
        html = self.console()
        self.assertEqual(json_script(html, "equipment-layout-data"), [])
        self.assertEqual(json_script(html, "equipment-map-data"), [])

    def test_page_has_no_mexico_or_container_prefix_text(self):
        html = self.console(equipment=self.qc.pk)
        # Spelled in pieces so this file itself stays free of the banned strings.
        for forbidden in ("MS" + "CU", "Mexico" + "_City", "Mexico" + " City"):
            self.assertNotIn(forbidden, html)


class SiteLayoutHelperTests(SimpleTestCase):
    class Site:
        def __init__(self, payload, pk=1, code="site-a"):
            self.snapshot_payload = payload
            self.pk = pk
            self.code = code

    def test_trims_rows_and_skips_junk_rows(self):
        layout = equipment_live_tags.site_layout(self.Site({"layout": {
            "piles": [{"id": 1, "storage_grid_id": 2, "bay": 1, "row": 1, "latitude": 1.0, "longitude": 2.0,
                       "tiers": 3, "allows_20": True}, None, "x", 4],
            "assets": "not a list",
        }}))
        self.assertEqual(
            layout["piles"],
            [{"id": 1, "storage_grid_id": 2, "bay": 1, "row": 1, "latitude": 1.0, "longitude": 2.0, "allows_20": True}],
        )
        self.assertEqual(layout["assets"], [])
        self.assertEqual(layout["site_id"], 1)

    def test_even_bays_pass_through_with_their_own_extent(self):
        entry = {"storage_grid_id": 2, "bay_name": "6", "label": "6", "row": 1, "row_name": "1",
                 "latitude": 1.0, "longitude": 2.0, "length_m": 12.516, "width_m": 2.438,
                 "spans": ["5", "7"], "allows_20": False, "allows_40": True, "allows_45": True,
                 "private": "dropped"}
        layout = equipment_live_tags.site_layout(self.Site({"layout": {
            "piles": [{"id": 1, "bay": 1, "row": 1, "latitude": 1.0, "longitude": 2.0}],
            "even_bays": [entry, None, "x"],
        }}))
        self.assertEqual(layout["even_bays"], [{key: value for key, value in entry.items() if key != "private"}])

    def test_nothing_drawable_is_none(self):
        for payload in (None, 5, "x", [], {}, {"layout": None}, {"layout": {}}, {"layout": {"assets": []}},
                        {"layout": {"piles": [None, 3]}}):
            with self.subTest(payload=payload):
                self.assertIsNone(equipment_live_tags.site_layout(self.Site(payload)))

    def test_row_cap(self):
        piles = [{"id": index} for index in range(equipment_live_tags.MAX_ROWS_PER_LIST + 10)]
        layout = equipment_live_tags.site_layout(self.Site({"layout": {"piles": piles}}))
        self.assertEqual(len(layout["piles"]), equipment_live_tags.MAX_ROWS_PER_LIST)

    def test_layout_data_filters_by_site(self):
        sites = [self.Site({"layout": {"piles": [{"id": 1}]}}, pk=1), self.Site({"layout": {"piles": [{"id": 2}]}}, pk=2),
                 self.Site({}, pk=3)]
        self.assertEqual([item["site_id"] for item in equipment_live_tags.equipment_layout_data(sites)], [1, 2])
        self.assertEqual([item["site_id"] for item in equipment_live_tags.equipment_layout_data(sites, "2")], [2])
        self.assertEqual(equipment_live_tags.equipment_layout_data(sites, "3"), [])

    def test_layout_script_is_safe_to_inline(self):
        html = str(equipment_live_tags.equipment_console_layout_script())
        self.assertTrue(html.startswith("<script>"))
        self.assertTrue(html.endswith("</script>"))
        body = html[len("<script>"):-len("</script>")]
        self.assertNotIn("</script", body.lower())
        self.assertIn("global.EquipmentConsoleLayout = layout", body)
