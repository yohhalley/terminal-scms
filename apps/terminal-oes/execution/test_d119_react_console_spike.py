"""D-119: backend of the React live equipment console spike (flag off by default).

``GET /equipment/<id>/live.json`` is the per-machine payload for the React detail
panel. It is 404 unless ``OES_REACT_CONSOLE_SPIKE_ENABLED`` is on. With the flag
off the console page is the one it was before the spike.
"""

import re
import uuid

from django.contrib.auth import get_user_model
from django.db import connection
from django.template import Context, Template
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .models import (
    DispatchAssignment,
    EnterpriseProjection,
    EquipmentCommand,
    EquipmentState,
    ExecutionOperation,
    ExecutionOrder,
    Handoff,
    SiteProjection,
)
from .services.dispatch import dispatch_next_operation
from .services.live_equipment import action_details_for, action_summary_for
from .templatetags import equipment_live_tags
from .test_handoffs import CONTAINER, TT_TYPE, HandoffTestBase

LIVE_URL = "/equipment/live.json"
FLAG_ON = override_settings(OES_REACT_CONSOLE_SPIKE_ENABLED=True)
FLAG_OFF = override_settings(OES_REACT_CONSOLE_SPIKE_ENABLED=False)
# What the spike may add to the page; none of it may show with the flag off.
REACT_MARKERS = ("oes-react", "react_console_spike", "equipment-live-detail")


def detail_url(equipment_id):
    return f"/equipment/{equipment_id}/live.json"


class SpikeBase(HandoffTestBase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(
            username="dispatcher", password="secret",
        )
        self.client.force_login(self.user)

    def detail(self, equipment_id, **kwargs):
        return self.client.get(detail_url(equipment_id), **kwargs)

    def add_assigned_truck(self, che_id, name, order_id):
        che = self.che(che_id, name, TT_TYPE, "TT")
        order = ExecutionOrder.objects.create(
            tos_order_id=order_id, site=self.site, released_at=timezone.now(),
            container_number=CONTAINER,
        )
        giver_op = ExecutionOperation.objects.create(
            order=order, tos_leg_id=order_id * 100 + 1, sequence=1,
            kind=ExecutionOperation.MOVE,
        )
        recv_op = ExecutionOperation.objects.create(
            order=order, tos_leg_id=order_id * 100 + 2, sequence=2,
            kind=ExecutionOperation.MOVE,
        )
        assignment = DispatchAssignment.objects.create(
            operation=recv_op, equipment=che, status=DispatchAssignment.ASSIGNED,
        )
        EquipmentCommand.objects.create(
            assignment=assignment, command_type="execute_order_leg",
            topic="spBv1.0/test/DCMD/x",
        )
        Handoff.objects.create(
            handoff_id=uuid.uuid4(), simulation_session=self.session, order=order,
            giver_operation=giver_op, receiver_operation=recv_op,
            giver_equipment=self.qc, receiver_equipment=che,
        )
        return che

    def query_count(self, url):
        self.client.get(url)  # warm the session and auth queries
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return len(ctx.captured_queries)


class SpikeFlagOffTests(SpikeBase):
    @FLAG_OFF
    def test_flag_defaults_to_off(self):
        from django.conf import settings
        self.assertIs(settings.OES_REACT_CONSOLE_SPIKE_ENABLED, False)

    def test_default_settings_have_the_flag_on(self):
        # D-125: React is the default for the demo. No override: the value the
        # test settings give is the shipped default (unless the environment sets it).
        import os
        from django.conf import settings
        if "OES_REACT_CONSOLE_SPIKE_ENABLED" in os.environ:
            self.skipTest("OES_REACT_CONSOLE_SPIKE_ENABLED is set in the environment")
        self.assertTrue(settings.OES_REACT_CONSOLE_SPIKE_ENABLED)

    @FLAG_OFF
    def test_detail_endpoint_is_404_for_a_known_id(self):
        response = self.detail(self.qc.pk)
        self.assertEqual(response.status_code, 404)

    @FLAG_OFF
    def test_detail_endpoint_is_404_for_an_anonymous_request_too(self):
        self.client.logout()
        self.assertEqual(self.detail(self.qc.pk).status_code, 404)

    @FLAG_OFF
    def test_console_page_has_no_react_markers_and_context_is_false(self):
        dispatch_next_operation(self.order.pk)
        for params in ({}, {"equipment": self.qc.pk}):
            response = self.client.get(reverse("equipment-console-list"), params)
            self.assertEqual(response.status_code, 200)
            self.assertIs(response.context["oes_react_console_spike_enabled"], False)
            html = response.content.decode()
            for marker in REACT_MARKERS:
                self.assertNotIn(marker, html, marker)

    @FLAG_OFF
    def test_script_tag_renders_nothing(self):
        html = Template(
            "{% load equipment_live_tags %}{% equipment_console_react_spike_script %}"
        ).render(Context())
        self.assertEqual(html, "")

    @FLAG_OFF
    def test_live_json_is_unchanged_by_the_flag(self):
        body = self.client.get(LIVE_URL).json()
        self.assertEqual(set(body), {"generated_at", "equipment"})


@FLAG_ON
class SpikeDetailEndpointTests(SpikeBase):
    def test_url_name_and_path(self):
        self.assertEqual(
            reverse("equipment-live-detail", args=[self.qc.pk]), detail_url(self.qc.pk),
        )

    def test_login_required(self):
        self.client.logout()
        response = self.detail(self.qc.pk)
        self.assertRedirects(
            response,
            f"{reverse('login')}?next={detail_url(self.qc.pk)}",
            fetch_redirect_response=False,
        )

    def test_unknown_id_is_404(self):
        self.assertEqual(self.detail(999999).status_code, 404)

    def test_only_get_and_head_are_allowed(self):
        for method in ("post", "put", "patch", "delete"):
            response = getattr(self.client, method)(detail_url(self.qc.pk))
            self.assertEqual(response.status_code, 405, method)
        self.assertEqual(self.client.head(detail_url(self.qc.pk)).status_code, 200)

    def test_response_shape_and_headers(self):
        response = self.detail(self.qc.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"].split(";")[0], "application/json")
        self.assertEqual(response["Cache-Control"], "private, no-cache")
        etag = response["ETag"]
        self.assertTrue(etag.startswith('"') and etag.endswith('"'))
        body = response.json()
        self.assertEqual(
            set(body),
            {"generated_at", "equipment", "action_summary", "no_result",
             "action_details", "site_zone"},
        )
        self.assertTrue(body["generated_at"].endswith("Z"))
        self.assertEqual(body["equipment"]["id"], self.qc.pk)
        self.assertIsNone(body["no_result"])
        self.assertEqual(body["action_details"], [])
        # The test Site has no snapshot zone: UTC, as the console shows it.
        self.assertEqual(body["site_zone"], "UTC")

    def test_equipment_equals_its_entry_in_live_json_idle_and_dispatched(self):
        for stage in ("idle", "dispatched"):
            if stage == "dispatched":
                dispatch_next_operation(self.order.pk)
            live = {row["id"]: row for row in self.client.get(LIVE_URL).json()["equipment"]}
            self.assertEqual(len(live), 4)
            for pk, row in live.items():
                body = self.detail(pk).json()
                self.assertEqual(body["equipment"], row, (stage, row["name"]))
                self.assertEqual(
                    body["action_summary"], action_summary_for(row["current_action"]),
                )

    def test_action_details_and_summary_use_the_console_helpers(self):
        dispatch_next_operation(self.order.pk)
        live = {row["id"]: row for row in self.client.get(LIVE_URL).json()["equipment"]}
        busy = [row for row in live.values() if row["current_action"]["status"] != "idle"]
        self.assertGreaterEqual(len(busy), 2)
        for row in busy:
            body = self.detail(row["id"]).json()
            action = row["current_action"]
            self.assertTrue(body["action_summary"]["tag"])
            self.assertEqual(body["action_summary"]["tag"], action["tag"])
            self.assertEqual(body["action_summary"]["summary"], action["summary"])
            self.assertTrue(body["action_details"])
            self.assertEqual(
                body["action_details"], action_details_for(action, self.site),
            )
            labels = [detail["label"] for detail in body["action_details"]]
            self.assertIn("Order", labels)
            self.assertIn("Container", labels)

    def test_site_zone_is_the_snapshot_zone(self):
        self.site.snapshot_payload = {"location": {"timezone": "Europe/Madrid"}}
        self.site.save(update_fields=["snapshot_payload"])
        self.assertEqual(self.detail(self.qc.pk).json()["site_zone"], "Europe/Madrid")

    def test_unknown_zone_falls_back_to_utc(self):
        self.site.snapshot_payload = {"location": {"timezone": "Not/AZone"}}
        self.site.save(update_fields=["snapshot_payload"])
        self.assertEqual(self.detail(self.qc.pk).json()["site_zone"], "UTC")

    def test_etag_gives_304_until_the_machine_changes(self):
        first = self.detail(self.qc.pk)
        etag = first["ETag"]
        unchanged = self.detail(self.qc.pk, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(unchanged.status_code, 304)
        self.assertEqual(unchanged.content, b"")
        self.assertEqual(unchanged["ETag"], etag)
        self.assertEqual(unchanged["Cache-Control"], "private, no-cache")
        # generated_at moves on every request but is not part of the ETag.
        again = self.detail(self.qc.pk)
        self.assertEqual(again["ETag"], etag)
        # A weak validator and a list of validators match too, like live.json.
        self.assertEqual(
            self.detail(self.qc.pk, HTTP_IF_NONE_MATCH=f'W/{etag}, "other"').status_code, 304,
        )

        self.qc.is_available = False
        self.qc.save(update_fields=["is_available"])
        changed = self.detail(self.qc.pk, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed["ETag"], etag)

    def test_etag_ignores_other_machines_and_follows_the_action(self):
        rtg_etag = self.detail(self.rtg.pk)["ETag"]
        qc_etag = self.detail(self.qc.pk)["ETag"]
        dispatch_next_operation(self.order.pk)  # QC01 gets an assignment
        self.add_assigned_truck(300, "TT30", 301)  # so does another truck
        self.assertEqual(
            self.detail(self.rtg.pk, HTTP_IF_NONE_MATCH=rtg_etag).status_code, 304,
        )
        changed = self.detail(self.qc.pk, HTTP_IF_NONE_MATCH=qc_etag)
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json()["action_summary"]["tag"], "Assigned")

    def test_etag_changes_with_the_site_zone(self):
        etag = self.detail(self.qc.pk)["ETag"]
        self.site.snapshot_payload = {"location": {"timezone": "Europe/Madrid"}}
        self.site.save(update_fields=["snapshot_payload"])
        self.assertEqual(self.detail(self.qc.pk, HTTP_IF_NONE_MATCH=etag).status_code, 200)

    def test_head_returns_etag_and_304(self):
        etag = self.detail(self.qc.pk)["ETag"]
        head = self.client.head(detail_url(self.qc.pk))
        self.assertEqual((head.status_code, head["ETag"]), (200, etag))
        head = self.client.head(detail_url(self.qc.pk), HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(head.status_code, 304)


@FLAG_ON
class SpikeDetailQueryCountTests(SpikeBase):
    def test_query_count_does_not_grow_with_the_fleet(self):
        dispatch_next_operation(self.order.pk)
        # A machine's own state sets its cost (an idle one reads less than a
        # dispatched one); the rest of the fleet must not.
        machines = {
            "busy QC": self.qc, "busy TT": self.chosen_tt(), "idle RTG": self.rtg,
        }
        before = {
            name: self.query_count(detail_url(che.pk)) for name, che in machines.items()
        }
        self.assertTrue(all(count > 0 for count in before.values()))

        for index in range(8):
            self.add_assigned_truck(100 + index, f"TT{20 + index}", 200 + index)
        live = self.client.get(LIVE_URL).json()["equipment"]
        self.assertGreaterEqual(len(live), 12)

        after = {
            name: self.query_count(detail_url(che.pk)) for name, che in machines.items()
        }
        self.assertEqual(after, before)

    def test_detail_is_no_more_queries_than_live_json(self):
        dispatch_next_operation(self.order.pk)
        self.assertLessEqual(
            self.query_count(detail_url(self.qc.pk)), self.query_count(LIVE_URL),
        )

    def chosen_tt(self):
        return next(
            che for che in self.tts
            if che.assignments.filter(status=DispatchAssignment.ASSIGNED).exists()
        )


@FLAG_ON
class SpikeSingleMachineQueryCountTests(TestCase):
    """One machine on the Site, then several: the same number of queries."""

    def test_one_machine_and_a_larger_fleet_cost_the_same(self):
        user = get_user_model().objects.create_user(username="dispatcher", password="secret")
        self.client.force_login(user)
        enterprise = EnterpriseProjection.objects.create(
            source_id=uuid.uuid4(), code="terminal-velocity", name="Terminal Velocity",
        )
        site = SiteProjection.objects.create(
            source_id=uuid.uuid4(), enterprise=enterprise,
            source_location_id=1, code="test-terminal", name="Test Terminal",
        )

        def make(index):
            return EquipmentState.objects.create(
                site=site, tos_che_id=index, name=f"TT{index:02d}", equipment_type_code="TT",
                powered_on=True, is_available=True, device_connected=True, data_valid=True,
                last_seen_at=timezone.now(),
            )

        first = make(1)
        url = detail_url(first.pk)
        self.client.get(url)
        with CaptureQueriesContext(connection) as one:
            self.assertEqual(self.client.get(url).status_code, 200)
        for index in range(2, 10):
            make(index)
        with CaptureQueriesContext(connection) as several:
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(len(one.captured_queries), len(several.captured_queries))


@FLAG_ON
class SpikeFlagOnPageTests(SpikeBase):
    def test_console_context_is_true_and_page_renders(self):
        response = self.client.get(reverse("equipment-console-list"))
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.context["oes_react_console_spike_enabled"], True)

    def test_script_tag_inlines_the_bundle(self):
        html = Template(
            "{% load equipment_live_tags %}{% equipment_console_react_spike_script %}"
        ).render(Context())
        source = equipment_live_tags.REACT_SPIKE_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertTrue(html.startswith("<script>\n"))
        self.assertTrue(html.endswith("\n</script>"))
        self.assertIn(source, html)

    def test_bundle_file_can_be_inlined(self):
        # Same guard as the other console scripts: no "</script" and no "<!--".
        source = equipment_live_tags._script_source(equipment_live_tags.REACT_SPIKE_SCRIPT_PATH)
        self.assertNotIn("</script", source.lower())
        self.assertNotIn("<!--", source)


@FLAG_ON
class SpikePerCheNarrowingTests(SpikeBase):
    """TL review n-3: the per-CHE narrowing of the ranking windows is pinned.

    Mutant M3 (the two ROW_NUMBER windows no longer narrowed to the CHE) kept
    the same results and the same query count, so no test noticed. The detail
    endpoint's SQL must rank only this CHE's assignments, and live.json's must
    still rank the whole fleet.
    """

    WINDOW = re.compile(r'ROW_NUMBER\(\) OVER \(.*?\) AS "[^"]+" FROM "[^"]+" U0(.*?)\) "qualify"', re.S)

    def window_sources(self, url):
        self.client.get(url)
        with CaptureQueriesContext(connection) as ctx:
            self.assertEqual(self.client.get(url).status_code, 200)
        sources = []
        for query in ctx.captured_queries:
            sources.extend(match.strip() for match in self.WINDOW.findall(query["sql"]))
        return sources

    def test_detail_ranking_windows_are_narrowed_to_the_che(self):
        dispatch_next_operation(self.order.pk)
        for index in range(3):
            self.add_assigned_truck(100 + index, f"TT{20 + index}", 200 + index)
        sources = self.window_sources(detail_url(self.qc.pk))
        self.assertEqual(len(sources), 2, sources)
        for source in sources:
            match = re.search(r'WHERE \(?U0\."equipment_id" = (\d+)', source)
            self.assertIsNotNone(match, source)
            self.assertEqual(int(match.group(1)), self.qc.pk, source)

    def test_live_json_ranking_windows_still_cover_the_fleet(self):
        dispatch_next_operation(self.order.pk)
        sources = self.window_sources(LIVE_URL)
        self.assertEqual(len(sources), 2, sources)
        for source in sources:
            self.assertNotIn("equipment_id\" =", source)
