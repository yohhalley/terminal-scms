"""POL-8: one demo header on every MiniTOS demo page, and time labels with the UTC offset.

- Header (``demo_nav.py``, ``templates/_demo_nav.html``): Terminal browser ·
  Vessel visits · Berth plan · Inventory · Equipment (OES), the current page
  highlighted. Inventory links to the POL-7 page when a terminal is in view;
  without a terminal it is muted, like Vessel visits and Berth plan.
- Time labels (#54 QA N3): zone name plus the UTC offset at that instant, so
  the repeated autumn fall-back hour is unambiguous; a missing time is ``-``
  with no zone label (the "- UTC" fix). Non-UTC panel and S2 cases use
  Europe/Madrid across the 25 Oct 2026 fall-back.
"""

import re
from datetime import UTC, datetime
from unittest import mock

from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from minitos_core import demo_display, demo_nav
from minitos_core.models import CarrierVisit, Location

FIELD_RE = r'data-field="{field}"[^>]*>(?P<value>[^<]*)<'
NAV_RE = re.compile(r'<header class="demo-nav" data-demo-nav>.*?</header>', re.DOTALL)
NAV_ITEM_RE = re.compile(r'<(?P<tag>a|span) class="demo-nav-link(?P<classes>[^"]*)" data-nav="(?P<key>[^"]+)"(?P<attrs>[^>]*)>(?P<label>[^<]+)<')

# Europe/Madrid falls back from CEST (UTC+02:00) to CET (UTC+01:00) at
# 03:00 local on Sun 25 Oct 2026, so 02:00-02:59 local happens twice.
FIRST_0230 = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)   # 02:30 CEST
SECOND_0230 = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET


def field_values(html, field):
    # A zone label inside the field starts with demo_zone's leading space; strip it
    # so the captured time still compares equal to the bare formatted value.
    return [match['value'].rstrip() for match in re.finditer(FIELD_RE.format(field=field), html)]


def nav_items(html):
    headers = NAV_RE.findall(html)
    assert len(headers) == 1, f'expected one demo header, found {len(headers)}'
    return {match['key']: match for match in NAV_ITEM_RE.finditer(headers[0])}


def make_location(name, timezone='UTC'):
    return Location.objects.create(
        name=name, location_type='TL', latitude=41.35, longitude=2.17,
        map_origin_latitude=41.35, map_origin_longitude=2.17, timezone=timezone,
    )


class TimeLabelFormatTests(TestCase):
    def test_label_shows_the_utc_offset_and_separates_the_repeated_fall_back_hour(self):
        madrid = Location(name='x', timezone='Europe/Madrid')
        first = demo_display.format_local_time(FIRST_0230, madrid, with_zone=True)
        second = demo_display.format_local_time(SECOND_0230, madrid, with_zone=True)
        self.assertEqual(first, '2026-10-25 02:30 Europe/Madrid (UTC+02:00)')
        self.assertEqual(second, '2026-10-25 02:30 Europe/Madrid (UTC+01:00)')
        self.assertNotEqual(first, second)

    def test_utc_terminal_label_is_the_offset(self):
        self.assertEqual(demo_display.zone_label(FIRST_0230, Location(name='x', timezone='UTC')), 'UTC+00:00')

    def test_negative_and_half_hour_offsets(self):
        self.assertEqual(
            demo_display.zone_label(FIRST_0230, Location(name='x', timezone='America/New_York')),
            'America/New_York (UTC-04:00)',
        )
        self.assertEqual(
            demo_display.zone_label(FIRST_0230, Location(name='x', timezone='Asia/Kolkata')),
            'Asia/Kolkata (UTC+05:30)',
        )

    def test_unknown_zone_falls_back_to_a_labelled_utc(self):
        bad = Location(name='x', timezone='Mars/Olympus')
        self.assertEqual(demo_display.format_local_time(FIRST_0230, bad, with_zone=True), '2026-10-25 00:30 UTC+00:00')

    def test_missing_time_is_a_dash_without_a_zone(self):
        madrid = Location(name='x', timezone='Europe/Madrid')
        self.assertEqual(demo_display.format_local_time(None, madrid, with_zone=True), demo_display.MISSING_VALUE)
        self.assertEqual(demo_display.format_local_time(None, madrid), demo_display.MISSING_VALUE)
        self.assertEqual(demo_display.zone_label(None, madrid), '')


class NonUtcPanelTests(TestCase):
    """#54 QA N3 (21 Nov): the panel and S2 in a non-UTC terminal, across the fall-back."""

    def setUp(self):
        self.location = make_location('POL-8 Madrid Terminal', timezone='Europe/Madrid')
        self.visit = CarrierVisit.objects.create(
            name='POL8-V1', location=self.location, status=CarrierVisit.ARRIVED,
            eta=SECOND_0230, ata=FIRST_0230, discharge_list_received_at=SECOND_0230,
        )
        self.user = User.objects.create_user(username='pol8', password='test-password')
        self.client.force_login(self.user)

    def assert_no_zone_after_a_dash(self, html):
        self.assertIsNone(
            re.search(r'>\s*-\s*(</span>)?\s*<span class="zone"', html),
            'a missing time must not carry a zone label',
        )
        self.assertNotIn('- UTC', html)
        self.assertNotIn('- Europe/Madrid', html)

    def test_panel_shows_local_times_with_offsets_and_bare_dashes(self):
        html = self.client.get(reverse('vessel_visit_panel', args=[self.location.pk])).content.decode()
        self.assertIn(
            '<b>ETA</b> 2026-10-25 02:30 <span class="zone" data-field="timezone">Europe/Madrid (UTC+01:00)</span>',
            html,
        )
        self.assertIn(
            '<span data-field="ata">2026-10-25 02:30</span> '
            '<span class="zone" data-field="timezone">Europe/Madrid (UTC+02:00)</span>',
            html,
        )
        # ETA, Berthed and the received time are labelled; empty ETD and ATD are not.
        self.assertEqual(
            field_values(html, 'timezone'),
            ['Europe/Madrid (UTC+01:00)', 'Europe/Madrid (UTC+02:00)', 'Europe/Madrid (UTC+01:00)'],
        )
        self.assertIn('<b>ETD</b> -</div>', html)
        self.assertIn('<span data-field="atd">-</span></div>', html)
        self.assert_no_zone_after_a_dash(html)
        self.assertIn('times in Europe/Madrid (terminal local time)', html)

    def test_discharge_list_shows_local_times_with_offsets_and_bare_dashes(self):
        self.visit.ata = None
        self.visit.save()
        url = reverse('vessel_visit_discharge_list', args=[self.location.pk, self.visit.pk])
        html = self.client.get(url).content.decode()
        self.assertEqual(field_values(html, 'discharge-list-received'), ['2026-10-25 02:30'])
        self.assertEqual(field_values(html, 'ata'), ['-'])
        self.assertEqual(field_values(html, 'timezone'), ['Europe/Madrid (UTC+01:00)'])
        self.assert_no_zone_after_a_dash(html)

    def test_admin_changelist_uses_the_same_labels(self):
        admin = User.objects.create_superuser(username='pol8-admin', password='test-password')
        self.client.force_login(admin)
        self.visit.discharge_list_received_at = None
        self.visit.save()
        html = self.client.get(reverse('admin:minitos_core_carriervisit_changelist')).content.decode()
        self.assertIn('<td class="field-ata_display">2026-10-25 02:30 Europe/Madrid (UTC+02:00)</td>', html)
        self.assertIn('<td class="field-discharge_list_received">-</td>', html)


class DemoNavTests(TestCase):
    def setUp(self):
        self.location = make_location('POL-8 Nav Terminal', timezone='Europe/Madrid')
        self.visit = CarrierVisit.objects.create(name='POL8-NAV', location=self.location)
        self.user = User.objects.create_user(username='pol8-nav', password='test-password')
        self.client.force_login(self.user)

    def get(self, name, *args):
        response = self.client.get(reverse(name, args=args))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def assert_order_and_active(self, items, active):
        self.assertEqual(
            list(items),
            [demo_nav.TERMINAL_BROWSER, demo_nav.VESSEL_VISITS, demo_nav.BERTH_PLAN,
             demo_nav.INVENTORY, demo_nav.EQUIPMENT_OES, demo_nav.UNS_OES, demo_nav.ANALYTICS_OES],
        )
        active_keys = [key for key, item in items.items() if 'active' in item['classes']]
        self.assertEqual(active_keys, [active])
        self.assertIn('aria-current="page"', items[active]['attrs'])

    def assert_location_links(self, items):
        self.assertIn(f'href="{reverse("vessel_visit_panel", args=[self.location.pk])}"', items[demo_nav.VESSEL_VISITS]['attrs'])
        self.assertIn(f'href="{reverse("berth_plan", args=[self.location.pk])}"', items[demo_nav.BERTH_PLAN]['attrs'])
        self.assertIn(f'href="{reverse("terminal_inventory", args=[self.location.pk])}"', items[demo_nav.INVENTORY]['attrs'])

    def assert_inventory_links_to_the_page(self, items):
        inventory = items[demo_nav.INVENTORY]
        self.assertEqual(inventory['tag'], 'a')
        self.assertEqual(inventory['label'], 'Inventory')
        self.assertNotIn('disabled', inventory['classes'])
        self.assertIn(f'href="{reverse("terminal_inventory", args=[self.location.pk])}"', inventory['attrs'])
        self.assertNotIn('Coming soon', inventory['attrs'])

    def test_every_demo_page_has_the_one_header_with_its_page_active(self):
        pages = [
            (self.get('terminal_browser'), demo_nav.TERMINAL_BROWSER, False),
            (self.get('vessel_visit_panel', self.location.pk), demo_nav.VESSEL_VISITS, True),
            (self.get('vessel_visit_discharge_list', self.location.pk, self.visit.pk), demo_nav.VESSEL_VISITS, True),
            (self.get('berth_plan', self.location.pk), demo_nav.BERTH_PLAN, True),
            (self.get('terminal_inventory', self.location.pk), demo_nav.INVENTORY, True),
        ]
        for html, active, inventory_is_a_link in pages:
            with self.subTest(active=active):
                items = nav_items(html)
                self.assert_order_and_active(items, active)
                if inventory_is_a_link:
                    self.assert_inventory_links_to_the_page(items)
                else:
                    inventory = items[demo_nav.INVENTORY]
                    self.assertEqual(inventory['tag'], 'span')
                    self.assertIn('disabled', inventory['classes'])
                    self.assertNotIn('href', inventory['attrs'])
                    self.assertIn('Choose a terminal', inventory['attrs'])
                self.assertEqual(items[demo_nav.EQUIPMENT_OES]['label'], 'Equipment (OES)')
                self.assertNotIn('class="topbar"', html)

    def test_terminal_pages_link_vessel_visits_and_berth_plan(self):
        for html in (
            self.get('vessel_visit_panel', self.location.pk),
            self.get('vessel_visit_discharge_list', self.location.pk, self.visit.pk),
            self.get('berth_plan', self.location.pk),
            self.get('terminal_inventory', self.location.pk),
        ):
            items = nav_items(html)
            self.assert_location_links(items)
            self.assertIn('POL-8 Nav Terminal', NAV_RE.search(html).group(0))

    def test_terminal_browser_mutes_the_terminal_items_and_keeps_its_actions(self):
        html = self.get('terminal_browser')
        items = nav_items(html)
        for key in (demo_nav.VESSEL_VISITS, demo_nav.BERTH_PLAN, demo_nav.INVENTORY):
            self.assertEqual(items[key]['tag'], 'span')
            self.assertIn('Choose a terminal', items[key]['attrs'])
        header = NAV_RE.search(html).group(0)
        self.assertIn(f'href="{reverse("terminal_editor_new")}">New Terminal</a>', header)
        # The per-terminal buttons stay in the list rows.
        self.assertIn(f'href="{reverse("vessel_visit_panel", args=[self.location.pk])}"', html)

    def test_berth_plan_keeps_edit_layout_and_labels_the_zone_with_its_offset(self):
        html = self.get('berth_plan', self.location.pk)
        header = NAV_RE.search(html).group(0)
        self.assertIn(f'href="{reverse("terminal_editor", args=[self.location.pk])}">Edit Layout</a>', header)
        self.assertRegex(field_values(html, 'timezone')[0], r'^Europe/Madrid \(UTC\+0[12]:00\)$')

    def test_read_only_user_sees_muted_items_not_403_links(self):
        capabilities = {'can_view_terminal': True, 'can_edit_terminal': False, 'can_manage_berth_plan': False}
        with mock.patch('minitos_core.views.terminal_capabilities', return_value=capabilities), \
                mock.patch('minitos_core.demo_nav.terminal_capabilities', return_value=capabilities):
            html = self.get('vessel_visit_discharge_list', self.location.pk, self.visit.pk)
        items = nav_items(html)
        for key in (demo_nav.VESSEL_VISITS, demo_nav.BERTH_PLAN):
            self.assertEqual(items[key]['tag'], 'span')
            self.assertNotIn('href', items[key]['attrs'])
        self.assert_inventory_links_to_the_page(items)

    def test_inventory_nav_is_muted_without_can_view_terminal(self):
        # Moon Unit M1 should-fix: dropping allowed=can_view on the Inventory
        # item left every official test green. Terminal pages 403 when the
        # same caps are applied to the view, so this renders _demo_nav.html
        # from demo_nav() (muted items are a <span class="demo-nav-link
        # disabled" aria-disabled="true">, not an <a>).
        request = RequestFactory().get('/')
        request.user = self.user
        inventory_url = reverse('terminal_inventory', args=[self.location.pk])

        denied = {
            'can_view_terminal': False,
            'can_edit_terminal': False,
            'can_manage_berth_plan': True,
        }
        with mock.patch('minitos_core.demo_nav.terminal_capabilities', return_value=denied):
            html = render_to_string('_demo_nav.html', {
                'demo_nav': demo_nav.demo_nav(request, self.location),
            })
        items = nav_items(html)
        inventory = items[demo_nav.INVENTORY]
        self.assertEqual(inventory['tag'], 'span')
        self.assertIn('disabled', inventory['classes'])
        self.assertIn('aria-disabled="true"', inventory['attrs'])
        self.assertNotIn('href', inventory['attrs'])
        self.assertIn(demo_nav.NO_VIEW_TITLE, inventory['attrs'])
        self.assertEqual(inventory['label'], 'Inventory')
        self.assertNotIn(inventory_url, html)
        # Manage is still allowed, so muting is specific to can_view_terminal.
        self.assertEqual(items[demo_nav.VESSEL_VISITS]['tag'], 'a')

        allowed = {
            'can_view_terminal': True,
            'can_edit_terminal': False,
            'can_manage_berth_plan': True,
        }
        with mock.patch('minitos_core.demo_nav.terminal_capabilities', return_value=allowed):
            html = render_to_string('_demo_nav.html', {
                'demo_nav': demo_nav.demo_nav(request, self.location),
            })
        self.assert_inventory_links_to_the_page(nav_items(html))

    def test_equipment_link_defaults_to_this_host_on_the_oes_port(self):
        with override_settings(OES_CONSOLE_URL='', OES_CONSOLE_PORT='8010'):
            items = nav_items(self.get('vessel_visit_panel', self.location.pk))
        self.assertIn('href="http://testserver:8010/equipment/"', items[demo_nav.EQUIPMENT_OES]['attrs'])

    def test_equipment_link_follows_the_configured_port_or_url(self):
        with override_settings(OES_CONSOLE_URL='', OES_CONSOLE_PORT='8080', ALLOWED_HOSTS=['demo.invalid']):
            items = nav_items(self.client.get(
                reverse('vessel_visit_panel', args=[self.location.pk]), HTTP_HOST='demo.invalid:8000',
            ).content.decode())
        self.assertIn('href="http://demo.invalid:8080/equipment/"', items[demo_nav.EQUIPMENT_OES]['attrs'])
        with override_settings(OES_CONSOLE_URL='https://oes.example.invalid/equipment/'):
            items = nav_items(self.get('berth_plan', self.location.pk))
        self.assertIn('href="https://oes.example.invalid/equipment/"', items[demo_nav.EQUIPMENT_OES]['attrs'])


    def test_uns_explorer_link_defaults_to_oes_port_or_oes_console_url_or_explicit_url(self):
        with override_settings(UNS_EXPLORER_URL='', OES_CONSOLE_URL='', OES_CONSOLE_PORT='8010'):
            items = nav_items(self.get('vessel_visit_panel', self.location.pk))
        self.assertEqual(items[demo_nav.UNS_OES]['label'], 'UNS Explorer')
        self.assertIn('href="http://testserver:8010/uns/"', items[demo_nav.UNS_OES]['attrs'])
        with override_settings(UNS_EXPLORER_URL='', OES_CONSOLE_URL='https://oes.example.invalid/equipment/'):
            items = nav_items(self.get('berth_plan', self.location.pk))
        self.assertIn('href="https://oes.example.invalid/uns/"', items[demo_nav.UNS_OES]['attrs'])
        with override_settings(UNS_EXPLORER_URL='https://uns.example.invalid/uns/'):
            items = nav_items(self.get('berth_plan', self.location.pk))
        self.assertIn('href="https://uns.example.invalid/uns/"', items[demo_nav.UNS_OES]['attrs'])

    def test_analytics_link_defaults_to_oes_port_or_oes_console_url_or_explicit_url(self):
        with override_settings(ANALYTICS_URL='', OES_CONSOLE_URL='', OES_CONSOLE_PORT='8010'):
            items = nav_items(self.get('vessel_visit_panel', self.location.pk))
        self.assertEqual(items[demo_nav.ANALYTICS_OES]['label'], 'Analytics')
        self.assertIn('href="http://testserver:8010/analytics/"', items[demo_nav.ANALYTICS_OES]['attrs'])
        with override_settings(ANALYTICS_URL='', OES_CONSOLE_URL='https://oes.example.invalid/equipment/'):
            items = nav_items(self.get('berth_plan', self.location.pk))
        self.assertIn('href="https://oes.example.invalid/analytics/"', items[demo_nav.ANALYTICS_OES]['attrs'])
        with override_settings(ANALYTICS_URL='https://analytics.example.invalid/analytics/'):
            items = nav_items(self.get('berth_plan', self.location.pk))
        self.assertIn('href="https://analytics.example.invalid/analytics/"', items[demo_nav.ANALYTICS_OES]['attrs'])

    def test_no_nav_link_is_broken(self):
        for html in (
            self.get('terminal_browser'),
            self.get('vessel_visit_panel', self.location.pk),
            self.get('berth_plan', self.location.pk),
            self.get('terminal_inventory', self.location.pk),
        ):
            for match in re.finditer(r'href="(/[^"]*)"', NAV_RE.search(html).group(0)):
                with self.subTest(href=match[1]):
                    self.assertEqual(self.client.get(match[1]).status_code, 200)
