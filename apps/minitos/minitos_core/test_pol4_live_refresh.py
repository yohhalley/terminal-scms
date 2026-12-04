"""POL-4: live refresh of the vessel visit panel and the discharge list.

Each page polls a read-only live view that renders the same row partial as the
page (``_vessel_visit_rows.html``, ``_discharge_list_rows.html``):

- ``/terminals/<id>/vessel-visits/live/`` (``vessel_visit_panel_live``)
- ``/terminals/<id>/vessel-visits/<visit_id>/discharge-list/live/``
  (``vessel_visit_discharge_list_live``)

The live views use exactly the parent page's checks (login -> 302 to the admin
login; panel: ``can_manage_berth_plan``, discharge list: ``can_view_terminal``
-> 403; unknown terminal / visit -> 404), are GET/HEAD only and send
``Cache-Control: no-store``. The client side (``static/live_refresh.js``) is
covered by ``static/live_refresh.test.js``.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from minitos_core.models import (
    CarrierVisit, Che, ContainerOwner, ContainerUnit, ContainerVisit, EquipmentType, ISOType,
    LayoutVersion, Location, OperationalPosition, Order,
)
from minitos_core.templatetags.live_refresh_tags import live_stamp

FIELD_RE = r'data-field="{field}"[^>]*>(?P<value>[^<]*)<'
NO_CAPABILITIES = {'can_view_terminal': False, 'can_edit_terminal': False, 'can_manage_berth_plan': False}
VIEW_ONLY = {'can_view_terminal': True, 'can_edit_terminal': False, 'can_manage_berth_plan': False}
STATIC_DIR = Path(__file__).resolve().parent / 'static'


def field_values(html, field):
    # A zone label inside the field starts with demo_zone's leading space; strip it
    # so the captured time still compares equal to the bare formatted value.
    return [match['value'].rstrip() for match in re.finditer(FIELD_RE.format(field=field), html)]


def make_location(name, timezone='UTC'):
    return Location.objects.create(
        name=name, location_type='TL', latitude=41.35, longitude=2.17,
        map_origin_latitude=41.35, map_origin_longitude=2.17, timezone=timezone,
    )


class LiveRefreshTestCase(TestCase):
    def setUp(self):
        self.location = make_location('POL-4 Terminal')
        self.layout = LayoutVersion.objects.create(location=self.location, version=1)
        self.owner = ContainerOwner.objects.create(name='Demo Line', code='QZXU', is_shippingline=True)
        self.iso_type = ISOType.objects.create(iso_type='22G1', length=ISOType.L20, height=ISOType.HNC)
        self.visit = CarrierVisit.objects.create(
            name='POL4-V1', location=self.location, status=CarrierVisit.ARRIVED,
            vessel_name='TV LIVE', voyage_number='004I',
            eta=datetime(2026, 12, 1, 6, 0, tzinfo=UTC),
            ata=datetime(2026, 12, 1, 7, 0, tzinfo=UTC),
        )
        self.user = User.objects.create_user(username='pol4', password='test-password')
        self.client.force_login(self.user)
        self.container = self.make_container('QZXU1234568')
        self.yard = OperationalPosition.objects.create(
            layout_version=self.layout, code='BLOCK01.01.01.1', name='yard',
            position_kind=OperationalPosition.YARD_SLOT,
        )
        self.order = Order.objects.create(
            order_type=Order.MOVE_IN, status=Order.PLANNED, container_number=self.container,
            to_position=self.yard,
        )
        qc_type = EquipmentType.objects.create(name='POL4 QC', equipment_type=EquipmentType.STS, is_quay_equipment=True)
        self.qc = Che.objects.create(name='QC01', equipment_type=qc_type, location=self.location)

    def make_container(self, number, visit=None):
        unit = ContainerUnit.objects.create(container_number=number, owner=self.owner, iso_type=self.iso_type)
        return ContainerVisit.objects.create(
            container_number=unit, ib_carrier=visit or self.visit, location=self.location,
            category=ContainerVisit.IMPORT,
        )

    def panel_url(self, location=None):
        return reverse('vessel_visit_panel', args=[(location or self.location).pk])

    def panel_live_url(self, location=None):
        return reverse('vessel_visit_panel_live', args=[(location or self.location).pk])

    def list_url(self, visit=None, location=None):
        return reverse('vessel_visit_discharge_list', args=[(location or self.location).pk, (visit or self.visit).pk])

    def list_live_url(self, visit=None, location=None):
        return reverse(
            'vessel_visit_discharge_list_live', args=[(location or self.location).pk, (visit or self.visit).pk],
        )

    def live_urls(self):
        return [self.panel_live_url(), self.list_live_url()]


class LiveAccessTests(LiveRefreshTestCase):
    def test_urls(self):
        self.assertEqual(self.panel_live_url(), f'/terminals/{self.location.pk}/vessel-visits/live/')
        self.assertEqual(
            self.list_live_url(),
            f'/terminals/{self.location.pk}/vessel-visits/{self.visit.pk}/discharge-list/live/',
        )

    def test_anonymous_is_sent_to_the_login_page(self):
        self.client.logout()
        for url in self.live_urls():
            with self.subTest(url=url):
                response = self.client.get(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse('admin:login'), response['Location'])
                self.assertIn('no-store', response['Cache-Control'])

    def test_403_without_the_parent_pages_capability(self):
        with mock.patch('minitos_core.views.terminal_capabilities', return_value=NO_CAPABILITIES):
            for url in self.live_urls():
                with self.subTest(url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)

    def test_same_capability_as_the_parent_page(self):
        # Panel (status buttons): can_manage_berth_plan; discharge list (read-only): can_view_terminal.
        with mock.patch('minitos_core.views.terminal_capabilities', return_value=VIEW_ONLY):
            self.assertEqual(self.client.get(self.panel_url()).status_code, 403)
            self.assertEqual(self.client.get(self.panel_live_url()).status_code, 403)
            self.assertEqual(self.client.get(self.list_url()).status_code, 200)
            self.assertEqual(self.client.get(self.list_live_url()).status_code, 200)

    def test_404_for_unknown_terminal_or_visit_like_the_parent_page(self):
        other = make_location('POL-4 Other Terminal')
        foreign = CarrierVisit.objects.create(name='POL4-FOREIGN', location=other)
        truck = CarrierVisit.objects.create(name='POL4-TRUCK', location=self.location, visit_type=CarrierVisit.TRUCK)
        self.assertEqual(self.client.get(reverse('vessel_visit_panel_live', args=[999999])).status_code, 404)
        self.assertEqual(self.client.get(reverse('vessel_visit_discharge_list_live', args=[999999, self.visit.pk])).status_code, 404)
        self.assertEqual(self.client.get(self.list_live_url(visit=foreign)).status_code, 404)
        self.assertEqual(self.client.get(self.list_live_url(visit=truck)).status_code, 404)
        self.assertEqual(
            self.client.get(reverse('vessel_visit_discharge_list_live', args=[self.location.pk, 999999])).status_code, 404,
        )
        with mock.patch('minitos_core.views.terminal_capabilities', return_value=NO_CAPABILITIES):
            # Unknown terminal is 404 before the capability check, as on the pages.
            self.assertEqual(self.client.get(reverse('vessel_visit_panel_live', args=[999999])).status_code, 404)

    def test_read_only(self):
        for url in self.live_urls():
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url).status_code, 405)
                self.assertEqual(self.client.head(url).status_code, 200)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.ARRIVED)

    def test_no_store_and_html(self):
        for url in self.live_urls():
            with self.subTest(url=url):
                response = self.client.get(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
                self.assertEqual(response.status_code, 200)
                self.assertIn('no-store', response['Cache-Control'])
                self.assertTrue(response['Content-Type'].startswith('text/html'))


class PanelLiveTests(LiveRefreshTestCase):
    def test_live_rows_are_the_panel_rows(self):
        live = self.client.get(self.panel_live_url()).content.decode()
        page = self.client.get(self.panel_url()).content.decode()
        self.assertIn('data-live-region="visit-rows"', live)
        self.assertIn(f'data-live-key="visit-{self.visit.pk}"', live)
        self.assertIn('data-visit="POL4-V1"', live)
        self.assertIn('data-status="Arrived"', live)
        self.assertEqual(field_values(live, 'ata'), ['2026-12-01 07:00'])
        self.assertIn('1 discharge order', live)
        self.assertNotIn('<html', live)
        self.assertNotIn('<header', live)
        # The page renders the same partial.
        strip = lambda html: re.sub(r'(value|data-live-updated)="[^"]*"', '', html)
        region = re.search(r'<div class="visit-rows".*?\n</div>', live, re.DOTALL)[0]
        self.assertIn(strip(region), strip(page))

    def test_status_buttons_keep_a_valid_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.get(self.panel_url())
        live = client.get(self.panel_live_url()).content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', live)[1]
        self.assertIn('name="status" value="InOperation"', live)
        response = client.post(
            reverse('vessel_visit_transition', args=[self.location.pk, self.visit.pk]),
            {'status': 'InOperation', 'csrfmiddlewaretoken': token},
        )
        self.assertEqual(response.status_code, 302)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.status, CarrierVisit.IN_OPERATION)

    def test_a_status_change_shows_on_the_next_poll(self):
        self.assertIn('data-status="Arrived"', self.client.get(self.panel_live_url()).content.decode())
        CarrierVisit.objects.filter(pk=self.visit.pk).update(
            status=CarrierVisit.IN_OPERATION, atd=datetime(2026, 12, 2, 18, 30, tzinfo=UTC),
        )
        live = self.client.get(self.panel_live_url()).content.decode()
        self.assertIn('data-status="InOperation"', live)
        self.assertNotIn('data-status="Arrived"', live)
        self.assertEqual(field_values(live, 'atd'), ['2026-12-02 18:30'])
        self.assertNotIn('name="status" value="InOperation"', live)

    def test_new_and_empty_rows(self):
        CarrierVisit.objects.create(name='POL4-V2', location=self.location, eta=datetime(2026, 12, 5, tzinfo=UTC))
        live = self.client.get(self.panel_live_url()).content.decode()
        self.assertLess(live.index('data-visit="POL4-V1"'), live.index('data-visit="POL4-V2"'))
        empty = make_location('POL-4 Empty Terminal')
        live = self.client.get(self.panel_live_url(empty)).content.decode()
        self.assertIn('data-live-key="empty"', live)
        self.assertIn('No vessel visits at this terminal.', live)


class DischargeListLiveTests(LiveRefreshTestCase):
    def test_live_rows_show_container_order_and_che(self):
        live = self.client.get(self.list_live_url()).content.decode()
        self.assertIn('<tbody data-live-region="rows"', live)
        # Wrapped in a <table>: a bare <tbody> after the fields <div> would be dropped by the browser parser.
        self.assertRegex(live, r'<table>\s*<tbody data-live-region="rows"')
        self.assertIn(f'data-live-key="cv-{self.container.pk}"', live)
        self.assertEqual(field_values(live, 'container-number'), ['QZXU1234568'])
        self.assertEqual(field_values(live, 'status'), ['advised, on inbound vessel'])  # D-032 label
        self.assertEqual(field_values(live, 'order-status'), ['Planned'])
        self.assertEqual(field_values(live, 'planned-yard-slot'), ['BLOCK01.01.01.1'])
        self.assertEqual(field_values(live, 'current-che'), ['-'])
        self.assertEqual(field_values(live, 'visit-status'), ['Arrived'])
        self.assertEqual(field_values(live, 'container-count'), ['1'])
        self.assertIn('data-live-fields hidden', live)
        self.assertNotIn('<html', live)

    def test_status_order_and_che_changes_show_on_the_next_poll(self):
        self.client.get(self.list_live_url())
        ContainerVisit.objects.filter(pk=self.container.pk).update(
            status=ContainerVisit.ON_EQUIPMENT, current_che=self.qc,
        )
        Order.objects.filter(pk=self.order.pk).update(status=Order.IN_PROGRESS)
        CarrierVisit.objects.filter(pk=self.visit.pk).update(status=CarrierVisit.IN_OPERATION)
        live = self.client.get(self.list_live_url()).content.decode()
        self.assertEqual(field_values(live, 'status'), ['On Equipment'])
        self.assertEqual(field_values(live, 'current-che'), ['QC01'])
        self.assertEqual(field_values(live, 'order-status'), ['In progress'])
        self.assertEqual(field_values(live, 'visit-status'), ['In Operation'])

    def test_a_new_container_shows_and_the_count_follows(self):
        self.make_container('QZXU1234573')
        live = self.client.get(self.list_live_url()).content.decode()
        self.assertEqual(field_values(live, 'container-number'), ['QZXU1234568', 'QZXU1234573'])
        self.assertEqual(field_values(live, 'container-count'), ['2'])

    def test_empty_visit(self):
        empty = CarrierVisit.objects.create(name='POL4-EMPTY', location=self.location)
        live = self.client.get(self.list_live_url(visit=empty)).content.decode()
        self.assertIn('<tr data-live-key="empty">', live)
        self.assertEqual(field_values(live, 'container-count'), ['0'])

    def test_live_fields_exist_in_the_page_facts(self):
        live = self.client.get(self.list_live_url()).content.decode()
        page = self.client.get(self.list_url()).content.decode()
        facts = re.search(r'<section class="facts"[^>]*data-live-facts>(.*?)</section>', page, re.DOTALL)[1]
        fields = re.search(r'<div data-live-fields hidden>(.*?)</div>', live, re.DOTALL)[1]
        for name in re.findall(r'data-field="([^"]+)"', fields):
            with self.subTest(field=name):
                self.assertEqual(field_values(fields, name), field_values(facts, name))

    def test_live_time_fields_include_the_zone_label(self):
        """#82 QA should-fix 2: the zone lives inside the live field so a poll keeps it."""
        self.location.timezone = 'Europe/Madrid'
        self.location.save()
        # 2026-12-01 is winter in Madrid (UTC+01:00).
        self.visit.discharge_list_received_at = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
        self.visit.ata = None
        self.visit.save()
        live = self.client.get(self.list_live_url()).content.decode()
        page = self.client.get(self.list_url()).content.decode()
        received = (
            '<span data-field="discharge-list-received">2026-12-01 07:00 '
            '<span class="zone" data-field="timezone">Europe/Madrid (UTC+01:00)</span></span>'
        )
        self.assertIn(received, live)
        self.assertIn(received, page)
        self.assertIn('<span data-field="ata">-</span>', live)
        self.assertIn('<span data-field="ata">-</span>', page)
        self.assertIsNone(
            re.search(r'data-field="ata">-</span>\s*<span class="zone"', live + page),
            'a missing ATA must stay a bare dash with no zone',
        )
        self.assertNotIn('- Europe/Madrid', live)
        self.assertNotIn('- Europe/Madrid', page)

        self.visit.ata = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)
        self.visit.save()
        live = self.client.get(self.list_live_url()).content.decode()
        page = self.client.get(self.list_url()).content.decode()
        berthed = (
            '<span data-field="ata">2026-12-01 08:00 '
            '<span class="zone" data-field="timezone">Europe/Madrid (UTC+01:00)</span></span>'
        )
        self.assertIn(berthed, live)
        self.assertIn(berthed, page)

    def test_query_count_does_not_grow_with_containers(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as one:
            self.client.get(self.list_live_url())
        self.make_container('QZXU1234573')
        with self.assertNumQueries(len(one.captured_queries)):
            self.client.get(self.list_live_url())


class PagesWireUpTests(LiveRefreshTestCase):
    def test_pages_render_the_live_url_status_and_script(self):
        for page_url, live_url in ((self.panel_url(), self.panel_live_url()), (self.list_url(), self.list_live_url())):
            with self.subTest(page=page_url):
                html = self.client.get(page_url).content.decode()
                self.assertIn(f'data-live-url="{live_url}"', html)
                self.assertRegex(html, r'data-live-status[^>]*>Updated \d\d:\d\d:\d\d UTC\+00:00</p>')
                self.assertIn('role="status" aria-live="polite"', html)
                self.assertRegex(html, r'<script src="/static/live_refresh\.js\?v=[^"]+" defer></script>')
                self.assertRegex(html, r'data-live-updated="\d\d:\d\d:\d\d" data-live-zone="UTC\+00:00"')
        self.assertIn('data-live-facts', self.client.get(self.list_url()).content.decode())

    def test_live_script_is_self_contained(self):
        script = (STATIC_DIR / 'live_refresh.js').read_text()
        self.assertNotIn('http://', script)
        self.assertNotIn('https://', script)
        for needle in ("credentials: \"same-origin\"", '"X-Requested-With": "XMLHttpRequest"', 'visibilitychange',
                       'Connection lost', 'scrollTo'):
            self.assertIn(needle, script)


class LiveStampTests(TestCase):
    def test_stamp_is_terminal_time_with_zone_and_offset(self):
        now = datetime(2026, 12, 1, 8, 41, 7, tzinfo=UTC)
        madrid = make_location('POL-4 Madrid', timezone='Europe/Madrid')
        self.assertEqual(live_stamp(madrid, now), ('09:41:07', 'Europe/Madrid (UTC+01:00)'))
        summer = datetime(2026, 7, 1, 8, 41, 7, tzinfo=UTC)
        self.assertEqual(live_stamp(madrid, summer), ('10:41:07', 'Europe/Madrid (UTC+02:00)'))
        self.assertEqual(live_stamp(make_location('POL-4 UTC'), now), ('08:41:07', 'UTC+00:00'))
        self.assertEqual(live_stamp(make_location('POL-4 Kolkata', timezone='Asia/Kolkata'), now), ('14:11:07', 'Asia/Kolkata (UTC+05:30)'))

    def test_unknown_zone_falls_back_to_labelled_utc(self):
        now = datetime(2026, 12, 1, 8, 41, 7, tzinfo=UTC)
        location = make_location('POL-4 Bad Zone')
        Location.objects.filter(pk=location.pk).update(timezone='Not/AZone')
        location.refresh_from_db()
        self.assertEqual(live_stamp(location, now), ('08:41:07', 'UTC+00:00'))

    def test_live_response_stamp_uses_the_terminal_zone(self):
        location = make_location('POL-4 Madrid Live', timezone='Europe/Madrid')
        user = User.objects.create_user(username='pol4-zone', password='test-password')
        self.client.force_login(user)
        live = self.client.get(reverse('vessel_visit_panel_live', args=[location.pk])).content.decode()
        self.assertRegex(live, r'data-live-updated="\d\d:\d\d:\d\d" data-live-zone="Europe/Madrid \(UTC\+0[12]:00\)"')
