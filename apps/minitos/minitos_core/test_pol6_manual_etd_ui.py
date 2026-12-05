"""POL-6 UI (D-097): ETD labels, calculated hint and the inline editor on the vessel visits panel.

Backend half: PR #84 (``CarrierVisit.etd_is_manual``, ``calculated_etd`` and the
PATCH contract on ``/minitos_core/locations/<id>/carrier-visits/<id>/``). This
UI reads both fields defensively, so the panel renders on ``main`` before #84
merges. Tests that need the real fields are skipped until they exist
(``HAS_MANUAL_ETD_FIELDS``) and then check the real PATCH set / clear / 400 flow.
The browser side is covered by ``static/manual_etd.test.js``.
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock, skipUnless

from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from minitos_core import demo_display, manual_etd_ui
from minitos_core.models import CarrierVisit, Location

HAS_MANUAL_ETD_FIELDS = hasattr(CarrierVisit, 'etd_is_manual') and hasattr(CarrierVisit, 'calculated_etd')
STATIC_DIR = Path(__file__).resolve().parent / 'static'
FIELD_RE = r'data-field="{field}"[^>]*>(?P<value>[^<]*)<'
PLANNED_NAME = 'POL6-PLANNED'
CALCULATED_NAME = 'POL6-CALCULATED'
ETD = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)
CALCULATED_ETD = datetime(2026, 10, 25, 0, 3, tzinfo=UTC)


class _Attr:
    """A data descriptor that stands in for a CarrierVisit field that #84 adds."""

    def __init__(self, getter):
        self.getter = getter

    def __get__(self, instance, owner=None):
        return self if instance is None else self.getter(instance)

    def __set__(self, instance, value):
        pass


def pretend_84_fields():
    """Make visits look like #84's: PLANNED_NAME is manual; every visit has a calculated ETD."""
    return mock.patch.multiple(
        CarrierVisit,
        create=True,
        etd_is_manual=_Attr(lambda visit: visit.name == PLANNED_NAME),
        calculated_etd=_Attr(lambda visit: CALCULATED_ETD),
    )


def field_values(html, field):
    return [match['value'] for match in re.finditer(FIELD_RE.format(field=field), html)]


def make_location(name, timezone='UTC'):
    return Location.objects.create(
        name=name, location_type='TL', latitude=41.35, longitude=2.17,
        map_origin_latitude=41.35, map_origin_longitude=2.17, timezone=timezone,
    )


def row_html(html, visit_name):
    start = html.index(f'data-visit="{visit_name}"')
    following = html.find('class="visit-row"', start)
    return html[start:following if following != -1 else html.index('</section>', start)]


def etd_cell(html, visit_name):
    row = row_html(html, visit_name)
    start = row.index('data-etd-cell')
    return row[start:row.index('class="times"', start) if 'class="times"' in row[start:] else len(row)]


class EtdStateTests(TestCase):
    """``etd_state`` reads #84's fields defensively."""

    def setUp(self):
        self.location = make_location('POL-6 State Terminal')
        self.visit = CarrierVisit.objects.create(name='POL6-S1', location=self.location, etd=ETD)

    def state(self, visit=None, location=None):
        return manual_etd_ui.etd_state(visit or self.visit, location or self.location)

    def test_main_without_the_fields_is_calculated_with_no_hint(self):
        visit = SimpleNamespace(pk=1, etd=ETD)  # no etd_is_manual, no calculated_etd
        state = manual_etd_ui.etd_state(visit, self.location)
        self.assertFalse(state['manual'])
        self.assertEqual(state['label'], 'ETD (calculated)')
        self.assertIsNone(state['calculated'])
        self.assertFalse(state['show_hint'])
        self.assertFalse(state['can_clear'])

    def test_planned_with_a_calculated_etd_shows_the_hint(self):
        visit = SimpleNamespace(pk=1, etd=ETD, etd_is_manual=True, calculated_etd=CALCULATED_ETD)
        state = manual_etd_ui.etd_state(visit, self.location)
        self.assertTrue(state['manual'])
        self.assertEqual(state['label'], 'ETD (planned)')
        self.assertTrue(state['show_hint'])
        self.assertTrue(state['can_clear'])

    def test_planned_without_a_calculated_etd_has_no_hint(self):
        visit = SimpleNamespace(pk=1, etd=ETD, etd_is_manual=True, calculated_etd=None)
        state = manual_etd_ui.etd_state(visit, self.location)
        self.assertEqual(state['label'], 'ETD (planned)')
        self.assertFalse(state['show_hint'])
        self.assertFalse(state['can_clear'])

    def test_calculated_never_shows_a_hint(self):
        visit = SimpleNamespace(pk=1, etd=ETD, etd_is_manual=False, calculated_etd=CALCULATED_ETD)
        state = manual_etd_ui.etd_state(visit, self.location)
        self.assertEqual(state['label'], 'ETD (calculated)')
        self.assertFalse(state['show_hint'])
        self.assertFalse(state['can_clear'])

    def test_input_and_iso_follow_the_terminal_zone(self):
        madrid = make_location('POL-6 Madrid', timezone='Europe/Madrid')
        state = self.state(location=madrid)
        self.assertEqual(state['zone_name'], 'Europe/Madrid')
        self.assertEqual(state['input_value'], '2026-10-25T13:00')  # CET after the fall-back
        self.assertEqual(state['iso'], '2026-10-25T12:00:00Z')
        summer = SimpleNamespace(pk=2, etd=datetime(2026, 7, 1, 7, 30, tzinfo=UTC))
        self.assertEqual(manual_etd_ui.etd_state(summer, madrid)['input_value'], '2026-07-01T09:30')

    def test_no_etd_gives_empty_input_and_iso(self):
        state = self.state(visit=SimpleNamespace(pk=3, etd=None))
        self.assertEqual((state['input_value'], state['iso'], state['zone_label']), ('', '', ''))

    def test_unknown_zone_falls_back_to_utc_for_the_editor(self):
        location = make_location('POL-6 Odd Zone', timezone='Not/AZone')
        state = self.state(location=location)
        self.assertEqual(state['zone_name'], 'UTC')
        self.assertEqual(state['input_value'], '2026-10-25T12:00')

    def test_api_url_is_the_carrier_visit_detail_route(self):
        self.assertEqual(
            self.state()['api_url'],
            f'/minitos_core/locations/{self.location.pk}/carrier-visits/{self.visit.pk}/',
        )

    def test_zone_label_follows_demo_display(self):
        # 'UTC' on main; 'UTC+00:00' once POL-8 (#80) adds demo_display.zone_label.
        expected = 'UTC+00:00' if hasattr(demo_display, 'zone_label') else 'UTC'
        self.assertEqual(self.state()['zone_label'], expected)
        self.assertEqual(self.state()['zone_offset'], hasattr(demo_display, 'zone_label'))


class PanelEtdTestCase(TestCase):
    timezone = 'UTC'

    def setUp(self):
        self.location = make_location('POL-6 Terminal', timezone=self.timezone)
        self.user = User.objects.create_user(username='pol6', password='test-password')
        self.client.force_login(self.user)

    def make_visit(self, name, **extra):
        extra.setdefault('eta', datetime(2026, 10, 24, 6, 0, tzinfo=UTC))
        extra.setdefault('etd', ETD)
        return CarrierVisit.objects.create(name=name, location=self.location, **extra)

    def panel(self):
        response = self.client.get(reverse('vessel_visit_panel', args=[self.location.pk]))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()


class PanelOnMainTests(PanelEtdTestCase):
    """The fields from #84 are not on the model (or are not read): everything is calculated."""

    def setUp(self):
        super().setUp()
        self.visit = self.make_visit(CALCULATED_NAME)

    def test_renders_etd_calculated_with_no_hint_and_no_error(self):
        html = self.panel()
        cell = etd_cell(html, CALCULATED_NAME)
        self.assertIn('ETD (calculated)', cell)
        self.assertNotIn('ETD (planned)', cell)
        self.assertNotIn('Calculated:', cell)
        self.assertIn('data-etd-manual="false"', cell)
        self.assertIn('<b>ETD</b> 2026-10-25 12:00 <span class="zone" data-field="timezone">UTC', cell)

    def test_the_label_is_per_row(self):
        self.make_visit('POL6-OTHER', eta=datetime(2026, 10, 25, 6, 0, tzinfo=UTC))
        html = self.panel()
        self.assertEqual(html.count('data-etd-label'), 2)
        self.assertEqual(html.count('>ETD (calculated)<'), 2)

    def test_empty_etd_is_a_dash_with_no_zone_and_still_editable(self):
        self.visit.etd = None
        self.visit.save()
        cell = etd_cell(self.panel(), CALCULATED_NAME)
        self.assertIn('<b>ETD</b> -</div>', cell)
        self.assertNotIn('data-field="timezone"', cell)
        self.assertIn('data-etd-input=""', cell)
        self.assertIn('data-etd-action="save"', cell)

    def test_missing_value_follows_demo_display(self):
        self.visit.etd = None
        self.visit.save()
        with mock.patch.object(demo_display, 'MISSING_VALUE', 'n/a'):
            cell = etd_cell(self.panel(), CALCULATED_NAME)
        self.assertIn('<b>ETD</b> n/a</div>', cell)
        self.assertIn('data-etd-missing="n/a"', cell)

    def test_editor_controls_and_the_patch_url_and_csrf_hook(self):
        html = self.panel()
        cell = etd_cell(html, CALCULATED_NAME)
        url = f'/minitos_core/locations/{self.location.pk}/carrier-visits/{self.visit.pk}/'
        self.assertEqual(url, reverse('minitos_core:carrier-visit-detail', args=[self.location.pk, self.visit.pk]))
        self.assertIn(f'data-etd-url="{url}"', cell)
        self.assertIn('data-etd-action="edit"', cell)
        self.assertIn('data-etd-action="save"', cell)
        self.assertIn('data-etd-action="cancel"', cell)
        self.assertIn('type="datetime-local"', cell)
        self.assertIn('value="2026-10-25T12:00"', cell)
        self.assertIn('data-etd-iso="2026-10-25T12:00:00Z"', cell)
        self.assertRegex(cell, r'<input type="hidden" name="csrfmiddlewaretoken" value="[^"]+">')
        self.assertRegex(cell, r'data-etd-editor hidden>')
        self.assertRegex(cell, r'data-etd-error hidden>')

    def test_use_calculated_is_hidden_unless_the_etd_is_planned(self):
        cell = etd_cell(self.panel(), CALCULATED_NAME)
        self.assertRegex(cell, r'data-etd-action="clear" hidden>Use calculated</button>')

    def test_the_editor_is_not_a_form(self):
        # A submit event would stop POL-4's live refresh, and the transition-form
        # tests look for <form> + name="status".
        cell = etd_cell(self.panel(), CALCULATED_NAME)
        self.assertNotIn('<form', cell)
        self.assertNotIn('name="status"', cell)

    def test_the_page_loads_the_static_files_and_they_exist(self):
        html = self.panel()
        self.assertRegex(html, r'<link rel="stylesheet" href="/static/manual_etd\.css">')
        self.assertRegex(html, r'<script src="/static/manual_etd\.js" defer></script>')
        self.assertTrue((STATIC_DIR / 'manual_etd.js').is_file())
        self.assertTrue((STATIC_DIR / 'manual_etd.css').is_file())

    def test_the_api_url_serves_the_visit_to_a_logged_in_user(self):
        response = self.client.get(manual_etd_ui.etd_state(self.visit, self.location)['api_url'])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['id'], self.visit.pk)

    def test_existing_status_buttons_are_unchanged(self):
        html = self.panel()
        self.assertIn(reverse('vessel_visit_transition', args=[self.location.pk, self.visit.pk]), html)

    def test_zone_labels_on_other_cells_are_unchanged(self):
        html = self.panel()
        # ETA and ETD are present; empty Berthed, ATD and received times have no
        # zone (POL-8). UTC terminals show the offset label (UTC+00:00).
        self.assertEqual(field_values(html, 'timezone'), ['UTC+00:00', 'UTC+00:00'])

    def test_the_live_view_renders_the_same_etd_cell_without_a_hold(self):
        # Server HTML never holds the row; manual_etd.js sets data-live-hold only
        # while the editor is open, so a poll does not replace a dirty editor.
        page = self.panel()
        live = self.client.get(reverse('vessel_visit_panel_live', args=[self.location.pk])).content.decode()
        self.assertIn('data-etd-cell', live)
        self.assertIn('data-etd-action="edit"', live)
        self.assertIn('Use calculated', live)
        self.assertNotIn('data-live-hold', live)
        self.assertNotIn('data-live-hold', page)
        strip = lambda html: re.sub(r'(value|data-live-updated)="[^"]*"', '', html)
        region = re.search(r'<div class="visit-rows".*?\n</div>', live, re.DOTALL)[0]
        self.assertIn(strip(region), strip(page))
        cell_prefix = etd_cell(page, CALCULATED_NAME).split('<input type="hidden" name="csrfmiddlewaretoken"')[0]
        self.assertIn(cell_prefix, live)


class PanelMadridTests(PanelEtdTestCase):
    timezone = 'Europe/Madrid'

    def test_etd_and_the_editor_prefill_use_the_terminal_zone(self):
        self.make_visit(CALCULATED_NAME)
        cell = etd_cell(self.panel(), CALCULATED_NAME)
        self.assertIn('<b>ETD</b> 2026-10-25 13:00 <span class="zone" data-field="timezone">Europe/Madrid', cell)
        self.assertIn('data-etd-zone="Europe/Madrid"', cell)
        self.assertIn('value="2026-10-25T13:00"', cell)
        self.assertIn('New ETD, Europe/Madrid time', cell)

    def test_summer_time_prefill(self):
        self.make_visit(CALCULATED_NAME, eta=datetime(2026, 6, 30, 6, 0, tzinfo=UTC), etd=datetime(2026, 7, 1, 7, 30, tzinfo=UTC))
        cell = etd_cell(self.panel(), CALCULATED_NAME)
        self.assertIn('2026-07-01 09:30', cell)
        self.assertIn('value="2026-07-01T09:30"', cell)


class PanelWithPlannedEtdTests(PanelEtdTestCase):
    """Visits that look like #84's: one planned (manual), one calculated."""

    def setUp(self):
        super().setUp()
        self.planned = self.make_visit(PLANNED_NAME)
        self.calculated = self.make_visit(CALCULATED_NAME, eta=datetime(2026, 10, 25, 6, 0, tzinfo=UTC))

    def panel_with_fields(self):
        with pretend_84_fields():
            return self.panel()

    def test_planned_row_shows_planned_label_hint_and_use_calculated(self):
        cell = etd_cell(self.panel_with_fields(), PLANNED_NAME)
        self.assertIn('ETD (planned)', cell)
        self.assertNotIn('ETD (calculated)', cell)
        self.assertIn('class="etd-label is-planned"', cell)
        self.assertIn('data-etd-manual="true"', cell)
        self.assertIn('Calculated: <span data-field="etd-calculated">2026-10-25 00:03</span>', cell)
        self.assertRegex(cell, r'data-etd-action="clear">Use calculated</button>')
        self.assertNotRegex(cell, r'data-etd-hint hidden')
        self.assertIn('<b>ETD</b> 2026-10-25 12:00', cell)

    def test_calculated_row_next_to_it_has_no_hint(self):
        cell = etd_cell(self.panel_with_fields(), CALCULATED_NAME)
        self.assertIn('ETD (calculated)', cell)
        self.assertNotIn('ETD (planned)', cell)
        self.assertNotIn('Calculated:', cell)
        self.assertRegex(cell, r'data-etd-hint hidden></div>')
        self.assertRegex(cell, r'data-etd-action="clear" hidden>Use calculated</button>')

    def test_each_row_has_its_own_label_and_patch_url(self):
        html = self.panel_with_fields()
        self.assertEqual(html.count('>ETD (planned)<'), 1)
        self.assertEqual(html.count('>ETD (calculated)<'), 1)
        self.assertIn(f'carrier-visits/{self.planned.pk}/"', etd_cell(html, PLANNED_NAME))
        self.assertIn(f'carrier-visits/{self.calculated.pk}/"', etd_cell(html, CALCULATED_NAME))

    def test_the_hint_is_in_the_terminal_zone(self):
        self.location.timezone = 'Europe/Madrid'
        self.location.save()
        cell = etd_cell(self.panel_with_fields(), PLANNED_NAME)
        self.assertIn('Calculated: <span data-field="etd-calculated">2026-10-25 02:03</span>', cell)
        self.assertIn('data-field="etd-calculated-zone">Europe/Madrid', cell)


class PartialRenderTests(TestCase):
    def test_partial_renders_for_a_visit_like_object(self):
        location = make_location('POL-6 Partial')
        visit = SimpleNamespace(pk=5, etd=ETD, etd_is_manual=True, calculated_etd=CALCULATED_ETD)
        html = render_to_string('_vessel_visit_etd.html', {
            'row': {'visit': visit, 'etd': manual_etd_ui.etd_state(visit, location)},
            'location': location, 'missing': '-', 'timezone_name': 'UTC',
        })
        self.assertIn('ETD (planned)', html)
        self.assertIn('Calculated: <span data-field="etd-calculated">2026-10-25 00:03</span>', html)
        self.assertIn('data-etd-action="clear">Use calculated</button>', html)
        self.assertTrue(manual_etd_ui.etd_state(visit, location)['can_clear'])

    def test_use_calculated_is_hidden_when_nothing_can_be_calculated(self):
        location = make_location('POL-6 No Calculated')
        visit = SimpleNamespace(pk=6, etd=ETD, etd_is_manual=True, calculated_etd=None)
        html = render_to_string('_vessel_visit_etd.html', {
            'row': {'visit': visit, 'etd': manual_etd_ui.etd_state(visit, location)},
            'location': location, 'missing': '-', 'timezone_name': 'UTC',
        })
        self.assertIn('ETD (planned)', html)
        self.assertNotIn('Calculated:', html)
        self.assertFalse(manual_etd_ui.etd_state(visit, location)['can_clear'])
        self.assertRegex(html, r'data-etd-action="clear" hidden>Use calculated</button>')


class StaticAssetTests(TestCase):
    def test_js_labels_match_the_server_labels(self):
        source = (STATIC_DIR / 'manual_etd.js').read_text()
        self.assertIn(f'const LABEL_PLANNED = "{manual_etd_ui.LABEL_PLANNED}";', source)
        self.assertIn(f'const LABEL_CALCULATED = "{manual_etd_ui.LABEL_CALCULATED}";', source)

    def test_no_external_dependencies(self):
        for name in ('manual_etd.js', 'manual_etd.css'):
            text = (STATIC_DIR / name).read_text()
            self.assertNotRegex(text, r'https?://', name)
            self.assertNotIn('@import', text, name)

    def test_the_editor_holds_the_visit_row_for_live_refresh(self):
        etd_js = (STATIC_DIR / 'manual_etd.js').read_text()
        live_js = (STATIC_DIR / 'live_refresh.js').read_text()
        self.assertIn('data-live-hold', etd_js)
        self.assertIn('setLiveHold', etd_js)
        self.assertIn('data-live-hold', live_js)


@skipUnless(HAS_MANUAL_ETD_FIELDS, 'needs PR #84 (etd_is_manual, calculated_etd)')
class RealEtdFlowTests(PanelEtdTestCase):
    """Set, clear and refuse a manual ETD through the real PATCH contract, then read it on the panel."""

    def setUp(self):
        super().setUp()
        self.visit = self.make_visit('POL6-REAL', eta=datetime(2026, 10, 24, 6, 0, tzinfo=UTC), etd=None, moves_in=50)
        self.visit.refresh_from_db()
        self.url = manual_etd_ui.etd_state(self.visit, self.location)['api_url']

    def patch(self, payload):
        return self.client.patch(self.url, data=json.dumps(payload), content_type='application/json')

    def test_calculated_visit_renders_as_calculated(self):
        self.assertFalse(self.visit.etd_is_manual)
        cell = etd_cell(self.panel(), 'POL6-REAL')
        self.assertIn('ETD (calculated)', cell)
        self.assertNotIn('Calculated:', cell)

    def test_set_manual_etd_then_clear_it(self):
        calculated = self.visit.calculated_etd
        self.assertIsNotNone(calculated)
        response = self.patch({'etd': '2026-10-25T12:00:00Z', 'etd_is_manual': True})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['etd_is_manual'])
        self.assertIsNotNone(response.json()['calculated_etd'])
        cell = etd_cell(self.panel(), 'POL6-REAL')
        self.assertIn('ETD (planned)', cell)
        self.assertIn('<b>ETD</b> 2026-10-25 12:00', cell)
        self.assertIn('Calculated: <span data-field="etd-calculated">', cell)
        self.assertRegex(cell, r'data-etd-action="clear">Use calculated</button>')
        response = self.patch({'etd_is_manual': False})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()['etd_is_manual'])
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.etd, calculated)
        cell = etd_cell(self.panel(), 'POL6-REAL')
        self.assertIn('ETD (calculated)', cell)
        self.assertNotIn('Calculated:', cell)

    def test_an_offset_etd_is_accepted(self):
        response = self.patch({'etd': '2026-10-25T14:00:00+02:00', 'etd_is_manual': True})
        self.assertEqual(response.status_code, 200, response.content)
        self.visit.refresh_from_db()
        self.assertEqual(self.visit.etd, datetime(2026, 10, 25, 12, 0, tzinfo=UTC))

    def test_etd_before_eta_is_a_400_with_the_message_the_editor_shows(self):
        response = self.patch({'etd': '2026-10-23T12:00:00Z', 'etd_is_manual': True})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {'etd': ['ETD cannot be earlier than ETA.']})
        self.visit.refresh_from_db()
        self.assertFalse(self.visit.etd_is_manual)
