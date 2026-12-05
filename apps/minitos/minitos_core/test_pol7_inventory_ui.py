"""POL-7 UI (D-099, D-100): the terminal Inventory page ``/terminals/<id>/inventory/``.

Server-rendered from ``services.inventory.get_terminal_inventory`` (the same dict as
``inventory.json``), with ``static/inventory_page.js`` (node tests in
``inventory_page.test.js``) keeping it live.
"""

from datetime import UTC, datetime, timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from minitos_core import demo_nav, inventory_page
from minitos_core.test_pol8_nav_time_labels import NAV_RE, nav_items
from minitos_core.models import CarrierVisit, ContainerUnit, ContainerVisit, ISOType, Location
from minitos_core.test_inventory import InventoryTestCase, make_location


class InventoryPageTestCase(InventoryTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user('inv-page', password='pw')
        self.url = reverse('terminal_inventory', args=[self.location.pk])

    def get(self, params=None, url=None):
        self.client.force_login(self.user)
        return self.client.get(url or self.url, params or {})


class AccessTests(InventoryPageTestCase):
    def test_url(self):
        self.assertEqual(self.url, f'/terminals/{self.location.pk}/inventory/')

    def test_anonymous_is_redirected_to_the_admin_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response['Location'])

    def test_unknown_or_non_terminal_location_is_404(self):
        self.assertEqual(self.get(url=reverse('terminal_inventory', args=[99999])).status_code, 404)
        vessel = Location.objects.create(name='A vessel', location_type='VL')
        self.assertEqual(self.get(url=reverse('terminal_inventory', args=[vessel.pk])).status_code, 404)

    def test_same_gate_as_the_json_endpoint(self):
        json_url = reverse('terminal_inventory_json', args=[self.location.pk])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, self.client.get(json_url).status_code)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, self.client.get(json_url).status_code)

    def test_only_safe_methods(self):
        self.client.force_login(self.user)
        for method in ('post', 'put', 'patch', 'delete'):
            with self.subTest(method=method):
                self.assertEqual(getattr(self.client, method)(self.url).status_code, 405)


class NavTests(InventoryPageTestCase):
    def test_shared_demo_nav_has_one_inventory_link_and_marks_it_current(self):
        html = self.get().content.decode()
        items = nav_items(html)
        inventory = items[demo_nav.INVENTORY]
        self.assertEqual(inventory['tag'], 'a')
        self.assertIn('active', inventory['classes'])
        self.assertIn('aria-current="page"', inventory['attrs'])
        self.assertIn(f'href="{self.url}"', inventory['attrs'])
        self.assertEqual(html.count('data-nav="inventory"'), 1)
        self.assertNotIn('class="topbar"', html)
        self.assertNotIn('Coming soon', html)


class TabTests(InventoryPageTestCase):
    def setUp(self):
        super().setUp()
        self.make_visit(ContainerVisit.AT_YARD, number='QZXU1111112')
        self.make_visit(ContainerVisit.ARRIVED, number='QZXU2222223')
        self.make_visit(ContainerVisit.PREADVISED, number='QZXU3333334')
        self.make_visit(ContainerVisit.DEPARTED, number='QZXU4444445')

    def test_default_tab_is_in_terminal_with_counts(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['tab'], 'in_terminal')
        html = response.content.decode()
        self.assertIn('QZXU1111112', html)
        self.assertIn('QZXU2222223', html)
        self.assertNotIn('QZXU3333334', html)
        self.assertInHTML(
            '<a class="tab active" data-inventory-tab="in_terminal" href="?tab=in_terminal" aria-current="page">'
            'In terminal <span class="count" data-count>2</span></a>', html,
        )
        self.assertInHTML(
            '<a class="tab" data-inventory-tab="inbound" href="?tab=inbound">Inbound <span class="count" data-count>1</span></a>',
            html,
        )
        self.assertIn('<span class="window" data-departed-window>last 10 days</span>', html)

    def test_inbound_tab_shows_the_d032_label(self):
        html = self.get({'tab': 'inbound'}).content.decode()
        self.assertIn('QZXU3333334', html)
        self.assertNotIn('QZXU1111112', html)
        self.assertIn('data-status="Preadvised">advised, on inbound vessel</span>', html)

    def test_departed_tab_has_a_departed_column_and_the_window(self):
        response = self.get({'tab': 'departed'})
        html = response.content.decode()
        self.assertIn('QZXU4444445', html)
        self.assertIn('<th scope="col">Departed</th>', html)
        self.assertIn('data-field="departed"', html)
        self.assertIn('last 10 days', html)
        self.assertNotIn('<th scope="col">Departed</th>', self.get().content.decode())

    def test_departed_window_is_the_terminals_setting(self):
        self.location.departed_window_days = 3
        self.location.save()
        self.assertIn('data-departed-window>last 3 days<', self.get({'tab': 'departed'}).content.decode())
        self.location.departed_window_days = 1
        self.location.save()
        self.assertIn('data-departed-window>last 1 day<', self.get().content.decode())

    def test_departed_outside_the_window_is_not_shown(self):
        old = self.make_visit(ContainerVisit.DEPARTED, number='QZXU5555556')
        ContainerVisit.objects.filter(pk=old.pk).update(departed_at=datetime.now(UTC) - timedelta(days=11))
        html = self.get({'tab': 'departed'}).content.decode()
        self.assertIn('QZXU4444445', html)
        self.assertNotIn('QZXU5555556', html)

    def test_invalid_tab_falls_back_to_in_terminal(self):
        for tab in ('gone', '', 'DEPARTED', '<script>'):
            with self.subTest(tab=tab):
                response = self.get({'tab': tab})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['tab'], 'in_terminal')
                self.assertNotIn('<script>"', response.content.decode())


class SearchAndPagingTests(InventoryPageTestCase):
    def test_search_q_and_alias(self):
        self.make_visit(ContainerVisit.AT_YARD, number='QZXU1111112')
        self.make_visit(ContainerVisit.AT_YARD, number='QZXU2222223')
        for key in ('q', 'search'):
            with self.subTest(key=key):
                html = self.get({key: ' zxu2222 '}).content.decode()
                self.assertIn('QZXU2222223', html)
                self.assertNotIn('QZXU1111112', html)
                self.assertIn('name="q" value="zxu2222"', html)
                self.assertIn('data-inventory-clear href="?tab=in_terminal"', html)
                self.assertIn('href="?tab=inbound&amp;q=zxu2222"', html)  # tabs keep q, reset page

    def test_empty_states(self):
        self.assertIn('No containers in this tab.', self.get().content.decode())
        self.assertIn('No containers departed in the last 10 days.', self.get({'tab': 'departed'}).content.decode())
        html = self.get({'q': 'NOPE'}).content.decode()
        self.assertIn('No containers matching \u201cNOPE\u201d on this tab.', html)
        self.assertIn('data-inventory-clear href="?tab=in_terminal">Clear</a>', html)
        self.assertIn('data-inventory-clear href="?tab=in_terminal" hidden>Clear</a>', self.get().content.decode())

    def test_fifty_a_page_with_summary_and_links(self):
        for _ in range(123):
            self.make_visit(ContainerVisit.AT_YARD)
        first = self.get()
        html = first.content.decode()
        self.assertEqual(html.count('data-row-key='), 50)
        self.assertIn('Showing 1\u201350 of 123 \u00b7 Page 1 of 3', html)
        self.assertIn('data-page-link="prev" aria-disabled="true"', html)
        self.assertIn('data-page-link="next" href="?tab=in_terminal&amp;page=2"', html)
        last = self.get({'page': '3'}).content.decode()
        self.assertEqual(last.count('data-row-key='), 23)
        self.assertIn('Showing 101\u2013123 of 123 \u00b7 Page 3 of 3', last)
        self.assertIn('data-page-link="prev" href="?tab=in_terminal&amp;page=2"', last)
        self.assertIn('data-page-link="next" aria-disabled="true"', last)
        beyond = self.get({'page': '99'})
        self.assertEqual(beyond.context['page'], 3)

    def test_bad_pages_read_as_page_one(self):
        self.make_visit(ContainerVisit.AT_YARD)
        for page in ('abc', '0', '-2', '\u00b2', '\u0663', '1.5', ' ', '9' * 40):
            with self.subTest(page=page):
                response = self.get({'page': page})
                self.assertEqual(response.status_code, 200)
                self.assertIn(response.context['page'], (1,))

    def test_parse_helpers(self):
        self.assertEqual(inventory_page.parse_page('\u00b2'), 1)
        self.assertEqual(inventory_page.parse_page('2'), 2)
        self.assertEqual(inventory_page.parse_page(None), 1)
        self.assertEqual(inventory_page.parse_tab('departed'), 'departed')
        self.assertEqual(inventory_page.parse_tab(None), 'in_terminal')


class RowRenderingTests(InventoryPageTestCase):
    def test_yard_row_with_iso_reefer_and_oog(self):
        reefer = ISOType.objects.create(
            iso_type='45R1', length=ISOType.L40, height=ISOType.HHC, is_reefer=True, is_oog=True,
        )
        unit = ContainerUnit.objects.create(container_number='QZXU1234568', owner=self.owner, iso_type=reefer)
        visit = ContainerVisit.objects.create(
            container_number=unit, location=self.location, status=ContainerVisit.AT_YARD, category=ContainerVisit.IMPORT,
        )
        self.make_slot(visit, block='BLOCK01', bay=3, row=2, tier=1)
        html = self.get().content.decode()
        self.assertIn('<td class="mono" data-field="container-number">QZXU1234568</td>', html)
        self.assertIn('>45R1</span>', html)
        self.assertIn('data-flag="reefer">Reefer</span>', html)
        self.assertIn('data-flag="oog">OOG</span>', html)
        self.assertIn('<td data-field="category">Import</td>', html)
        self.assertIn('<span class="status status-atyard" data-status="AtYard">At Yard</span>', html)
        self.assertIn('<span class="mono" data-kind="yard">BLOCK01-3-2-1</span>', html)

    def test_carried_row_visits_and_no_iso(self):
        che = self.make_che('RTG01')
        ib = CarrierVisit.objects.create(name='V001', location=self.location, vessel_name='TV DEMO', voyage_number='007I')
        ob = CarrierVisit.objects.create(name='V002', location=self.location, vessel_name='TV OUT', voyage_number='008O')
        unit = ContainerUnit.objects.create(container_number='QZXU1234573', owner=self.owner, iso_type=None)
        ContainerVisit.objects.create(
            container_number=unit, location=self.location, status=ContainerVisit.ON_EQUIPMENT,
            current_che=che, ib_carrier=ib, ob_carrier=ob,
        )
        html = self.get().content.decode()
        self.assertIn('<span data-kind="che">CHE: RTG01</span>', html)
        self.assertIn('<td data-field="iso-type">-</td>', html)
        self.assertIn('<span class="visit-name">V001</span><span class="sub">TV DEMO · 007I</span>', html)
        self.assertIn('<span class="visit-name">V002</span><span class="sub">TV OUT · 008O</span>', html)
        self.assertIn('data-status="OnEquipment">On Equipment</span>', html)

    def test_no_location_and_no_visits_are_dashes(self):
        self.make_visit(ContainerVisit.ARRIVED)
        html = self.get().content.decode()
        self.assertIn('<td data-field="location">-</td>', html)
        self.assertIn('<td data-field="inbound-visit">-</td>', html)
        self.assertIn('<td data-field="outbound-visit">-</td>', html)


class TimeLabelTests(InventoryPageTestCase):
    def test_terminal_zone_with_the_utc_offset_and_dst_fall_back(self):
        madrid = make_location('Madrid Terminal', 'Europe/Madrid')
        first = self.make_visit(ContainerVisit.DEPARTED, location=madrid, number='QZXU1111112')
        second = self.make_visit(ContainerVisit.DEPARTED, location=madrid, number='QZXU2222223')
        # 25 Oct 2026, the fall-back night: 02:30 local happens twice.
        at_cest = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
        at_cet = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
        ContainerVisit.objects.filter(pk=first.pk).update(departed_at=at_cest, last_updated=at_cest)
        ContainerVisit.objects.filter(pk=second.pk).update(departed_at=at_cet, last_updated=at_cet)
        madrid.departed_window_days = 3650
        madrid.save()
        html = self.get({'tab': 'departed'}, url=reverse('terminal_inventory', args=[madrid.pk])).content.decode()
        self.assertIn('<span class="time-text">2026-10-25 02:30</span> <span class="zone">Europe/Madrid (UTC+02:00)</span>', html)
        self.assertIn('<span class="time-text">2026-10-25 02:30</span> <span class="zone">Europe/Madrid (UTC+01:00)</span>', html)
        self.assertIn('data-zone="Europe/Madrid"', html)

    def test_utc_terminal_and_missing_time(self):
        self.assertEqual(
            inventory_page.format_time('2026-10-25T00:00:00+00:00', 'UTC'),
            {'text': '2026-10-25 00:00', 'zone': 'UTC+00:00'},
        )
        self.assertEqual(inventory_page.format_time(None, 'Europe/Madrid'), {'text': '-', 'zone': ''})
        self.assertEqual(inventory_page.format_time('2026-10-25T00:00:00+00:00', 'Not/AZone')['zone'], 'UTC+00:00')
        self.make_visit(ContainerVisit.AT_YARD)
        html = self.get().content.decode()
        self.assertRegex(html, r'<td class="time" data-field="last-updated"><span class="time-text">\d{4}-\d\d-\d\d \d\d:\d\d</span> <span class="zone">UTC\+00:00</span>')

    def test_departed_without_time_is_dash_without_zone(self):
        self.assertEqual(inventory_page.present_row({
            'status': 'Departed', 'last_updated': None, 'departed_at': None,
        }, 'Europe/Madrid')['departed_display'], {'text': '-', 'zone': ''})

    def test_updated_stamp(self):
        now = datetime(2026, 12, 2, 9, 41, 7, tzinfo=UTC)
        self.assertEqual(inventory_page.updated_stamp('Europe/Madrid', now), 'Updated 10:41:07 Europe/Madrid (UTC+01:00)')
        self.assertEqual(inventory_page.updated_stamp('', now), 'Updated 09:41:07 UTC+00:00')


class LiveHooksTests(InventoryPageTestCase):
    def test_page_carries_the_live_hooks(self):
        html = self.get().content.decode()
        json_url = reverse('terminal_inventory_json', args=[self.location.pk])
        self.assertIn(f'data-url="{json_url}"', html)
        self.assertIn('data-interval-ms="5000"', html)
        self.assertIn('/static/inventory_page.js', html)
        self.assertRegex(html, r'data-inventory-updated aria-live="polite">Updated \d\d:\d\d:\d\d UTC\+00:00<')
        self.assertIn('data-inventory-connection role="alert" hidden>Connection lost', html)
        self.assertIn('Retrying every 5 s.', html)
        self.assertIn('<form class="search" data-inventory-search method="get"', html)

    def test_no_external_resources(self):
        html = self.get().content.decode()
        # The shared #80 header's Equipment (OES) item is an off-site console
        # link; the inventory page itself must not load anything off-origin.
        header = NAV_RE.search(html)
        self.assertIsNotNone(header)
        body = html[:header.start()] + html[header.end():]
        self.assertNotIn('http://', body)
        self.assertNotIn('https://', body)

    def test_user_text_is_escaped(self):
        html = self.get({'q': '<b>x</b>'}).content.decode()
        self.assertNotIn('<b>x</b>', html)
        self.assertIn('&lt;b&gt;x&lt;/b&gt;', html)


class QueryCountTests(InventoryPageTestCase):
    def test_query_count_is_flat_from_10_to_120_rows(self):
        che = self.make_che('RTG01')
        ib = CarrierVisit.objects.create(name='V001', location=self.location, vessel_name='TV', voyage_number='1')
        for n in range(10):
            visit = self.make_visit(ContainerVisit.AT_YARD if n % 2 else ContainerVisit.ON_EQUIPMENT,
                                    current_che=None if n % 2 else che, ib_carrier=ib)
            if n % 2:
                self.make_slot(visit, bay=n, row=1)
        self.get()  # warm up (session, content types)
        with CaptureQueriesContext(connection) as small:
            self.assertEqual(self.client.get(self.url).status_code, 200)
        for n in range(10, 120):
            visit = self.make_visit(ContainerVisit.AT_YARD if n % 2 else ContainerVisit.ON_EQUIPMENT,
                                    current_che=None if n % 2 else che, ib_carrier=ib)
            if n % 2:
                self.make_slot(visit, bay=n, row=1)
        with CaptureQueriesContext(connection) as big:
            response = self.client.get(self.url)
        self.assertEqual(response.content.decode().count('data-row-key='), 50)
        self.assertEqual(len(small), len(big))
