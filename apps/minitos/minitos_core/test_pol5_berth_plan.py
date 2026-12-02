"""POL-5: the berth plan opens on the earliest visit not yet Departed,
lists visits in "Go to visit", and keeps a 3-minute visit in the page data.

The block sizing itself is covered by ``static/berth_plan_helpers.test.js``.
These tests cover the server-side opening week, the query-parameter override,
and the HTML/"Go to visit" payload the page ships to the browser.
"""
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from minitos_core.models import (
    BerthSegment, CarrierVisit, LayoutAsset, LayoutVersion, LinearAxis, Location,
)
from minitos_core.services import offset_geographic, sync_berth_bollards
from minitos_core import berth_plan_window


UTC = ZoneInfo('UTC')
MADRID = ZoneInfo('Europe/Madrid')
# "Today" for fallback tests: well after the 25 Oct 2026 seed visit.
FROZEN_NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
SEED_ETA = datetime(2026, 10, 25, 0, 0, tzinfo=UTC)
# Mon 19 Oct is the ISO week containing Sun 25 Oct 2026.
SEED_WEEK_START = date(2026, 10, 19)


def _json_script(response, element_id):
    match = re.search(
        rf'<script id="{element_id}" type="application/json">(.*?)</script>',
        response.content.decode(),
        re.S,
    )
    assert match is not None, f'missing json_script {element_id}'
    return json.loads(match.group(1))


class Pol5BerthPlanTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pol5-planner', password='test-password')
        self.client.force_login(self.user)
        self.location = Location.objects.create(
            name='POL-5 Terminal', location_type=Location.TL,
            latitude=40.4, longitude=-3.7,
            map_origin_latitude=40.4, map_origin_longitude=-3.7,
            timezone='UTC',
        )
        self.layout = LayoutVersion.objects.create(
            location=self.location, version=1, name='Working layout', created_by=self.user,
        )
        self.berth, self.bollards = self._berth()

    def _berth(self, length_m=300, count=13, code='BERTH-01', name='BERTH-01'):
        end_latitude, end_longitude = offset_geographic(40.4, -3.7, 0, length_m)
        points = [[-3.7, 40.4], [end_longitude, end_latitude]]
        quay = LayoutAsset.objects.create(
            layout_version=self.layout, code=f'Q-{code}', name='Quay 01',
            asset_kind=LayoutAsset.QUAY,
            geometry={'type': 'LineString', 'coordinates': points},
            metadata={'width_m': 20},
        )
        axis = LinearAxis.objects.create(
            asset=quay, code=f'Q-{code}.FACE', name='Quay face',
            axis_kind=LinearAxis.QUAY_FACE, points=points,
        )
        berth = BerthSegment.objects.create(
            quay_asset=quay, quay_face_axis=axis, code=code, name=name,
            start_chainage_m=0, end_chainage_m=length_m,
        )
        sync_berth_bollards(
            berth, bollard_count=count,
            default_bollard_spacing_m=length_m / (count - 1),
        )
        bollards = list(berth.bollards)
        return berth, bollards

    def _visit(self, name='V001', status=CarrierVisit.ARRIVED, eta=SEED_ETA,
               planned_berth=True, bollards=(3, 8), total_moves=1,
               productivity='20.00', ata=None, **extra):
        # 1 move at 20 moves/hour → CarrierVisit.save() sets ETD = ETA + 3 min.
        kwargs = dict(
            name=name, visit_type=CarrierVisit.VESSEL, status=status,
            location=self.location, eta=eta, ata=ata,
            vessel_name=extra.pop('vessel_name', 'Demo Vessel'),
            berth='BERTH-01' if planned_berth else '',
            planned_berth=self.berth if planned_berth else None,
            total_moves=total_moves,
            crane_split=Decimal('1.00'),
            expected_productivity_per_crane=Decimal(productivity),
        )
        if planned_berth and bollards:
            by_number = {bollard.sequence: bollard for bollard in self.bollards}
            kwargs['berth_start_bollard'] = by_number[bollards[0]]
            kwargs['berth_end_bollard'] = by_number[bollards[1]]
        kwargs.update(extra)
        return CarrierVisit.objects.create(**kwargs)

    def _get(self, **params):
        return self.client.get(reverse('berth_plan', args=[self.location.id]), params)

    def _window(self, response):
        return _json_script(response, 'plan-window-data')

    def test_seeded_visit_opens_on_week_of_25_oct_and_is_listed(self):
        visit = self._visit()
        visit.refresh_from_db()
        self.assertEqual(visit.status, CarrierVisit.ARRIVED)
        self.assertEqual(visit.eta, SEED_ETA)
        self.assertEqual(visit.etd, SEED_ETA + timedelta(minutes=3))
        self.assertEqual(visit.berth_start_bollard.sequence, 3)
        self.assertEqual(visit.berth_end_bollard.sequence, 8)
        self.assertEqual(visit.planned_berth.name, 'BERTH-01')

        response = self._get()
        self.assertEqual(response.status_code, 200)
        window = self._window(response)
        self.assertEqual(window['start'], '2026-10-19')
        self.assertEqual(window['source'], berth_plan_window.SOURCE_EARLIEST_ACTIVE)
        self.assertEqual(window['focus_visit_id'], visit.pk)

        visits = _json_script(response, 'visits-data')
        payload = next(item for item in visits if item['name'] == 'V001')
        self.assertEqual(payload['status'], 'Arrived')
        self.assertEqual(payload['eta'], '2026-10-25T00:00:00Z')
        self.assertEqual(payload['etd'], '2026-10-25T00:03:00Z')
        self.assertEqual(payload['berth_start_bollard'], visit.berth_start_bollard_id)
        self.assertEqual(payload['berth_end_bollard'], visit.berth_end_bollard_id)
        self.assertEqual(payload['planned_berth'], self.berth.id)
        self.assertEqual(payload['calculated_duration_minutes'], 3)

        self.assertContains(response, 'Go to visit')
        self.assertContains(response, 'id="gotoVisit"')
        self.assertContains(response, 'berth_plan_helpers.js')
        options = list(response.context['goto_visits'])
        self.assertEqual(len(options), 1)
        self.assertEqual(options[0]['id'], visit.pk)
        self.assertEqual(options[0]['week_start'], '2026-10-19')
        self.assertEqual(options[0]['label'], 'V001 · BERTH-01 · Sun 25 Oct 00:00')
        self.assertFalse(options[0]['departed'])
        self.assertContains(response, f'value="{visit.pk}"')
        self.assertContains(response, 'Sun 25 Oct 00:00')
        # The selected option is the focused visit.
        self.assertRegex(
            response.content.decode(),
            rf'<option value="{visit.pk}"[^>]*selected',
        )

    def test_departed_visits_are_ignored_and_empty_plan_falls_back_to_today(self):
        with mock.patch('minitos_core.berth_plan_window.django_timezone.now', return_value=FROZEN_NOW):
            empty = self._window(self._get())
            self.assertEqual(empty['start'], '2026-12-01')
            self.assertEqual(empty['source'], berth_plan_window.SOURCE_TODAY)
            self.assertIsNone(empty['focus_visit_id'])

            departed = self._visit(name='V000', status=CarrierVisit.DEPARTED)
            only_departed = self._window(self._get())
            self.assertEqual(only_departed['start'], '2026-12-01')
            self.assertEqual(only_departed['source'], berth_plan_window.SOURCE_TODAY)
            self.assertIsNone(only_departed['focus_visit_id'])
            # Departed visits still appear in "Go to visit" so the planner can jump back.
            labels = [row['label'] for row in self._get().context['goto_visits']]
            self.assertEqual(labels, ['V000 · BERTH-01 · Sun 25 Oct 00:00 (Departed)'])

            later = self._visit(
                name='V002', status=CarrierVisit.ANNOUNCED,
                eta=datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
            )
            mixed = self._window(self._get())
            self.assertEqual(mixed['start'], '2026-11-16')
            self.assertEqual(mixed['focus_visit_id'], later.pk)
            self.assertNotEqual(mixed['focus_visit_id'], departed.pk)

    def test_complete_visit_still_sets_the_opening_week(self):
        # Complete is still alongside; only Departed is gone from the default week.
        visit = self._visit(name='V009', status=CarrierVisit.COMPLETE)
        window = self._window(self._get())
        self.assertEqual(window['start'], '2026-10-19')
        self.assertEqual(window['focus_visit_id'], visit.pk)

    def test_explicit_start_and_visit_parameters_override_the_default_week(self):
        early = self._visit()
        later = self._visit(
            name='V002', status=CarrierVisit.ANNOUNCED,
            eta=datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
        )
        # Default is the week of the earliest active visit (V001).
        self.assertEqual(self._window(self._get())['start'], '2026-10-19')

        started = self._window(self._get(start='2026-12-15'))
        self.assertEqual(started['start'], '2026-12-15')
        self.assertEqual(started['source'], berth_plan_window.SOURCE_START_PARAM)
        self.assertIsNone(started['focus_visit_id'])

        jumped = self._window(self._get(visit=str(later.pk)))
        self.assertEqual(jumped['start'], '2026-11-16')
        self.assertEqual(jumped['source'], berth_plan_window.SOURCE_VISIT_PARAM)
        self.assertEqual(jumped['focus_visit_id'], later.pk)

        # ?start= wins over ?visit=.
        both = self._window(self._get(start='2026-09-01', visit=str(early.pk)))
        self.assertEqual(both['start'], '2026-09-01')
        self.assertEqual(both['source'], berth_plan_window.SOURCE_START_PARAM)

        # A bad date is ignored and the default week is used.
        bad = self._window(self._get(start='not-a-date'))
        self.assertEqual(bad['start'], '2026-10-19')
        self.assertEqual(bad['source'], berth_plan_window.SOURCE_EARLIEST_ACTIVE)

    def test_non_numeric_visit_parameter_does_not_500(self):
        # ?visit=² used to 500: str.isdigit() is true for the superscript, then
        # int('²') raises ValueError. Non-numeric values must fall back to the
        # default week with HTTP 200 (Moon Unit QA on PR #83).
        visit = self._visit()
        for raw in ('²', 'abc', '-1'):
            with self.subTest(visit=raw):
                response = self._get(visit=raw)
                self.assertEqual(response.status_code, 200)
                window = self._window(response)
                self.assertEqual(window['start'], '2026-10-19')
                self.assertEqual(window['source'], berth_plan_window.SOURCE_EARLIEST_ACTIVE)
                self.assertEqual(window['focus_visit_id'], visit.pk)

    def test_opening_week_uses_the_terminal_zone(self):
        self.location.timezone = 'Europe/Madrid'
        self.location.save(update_fields=['timezone'])
        # Sun 25 Oct 23:30 UTC is Mon 26 Oct 00:30 in Europe/Madrid (after the autumn fall-back).
        visit = self._visit(eta=datetime(2026, 10, 25, 23, 30, tzinfo=UTC), total_moves=0)
        window = self._window(self._get())
        self.assertEqual(window['start'], '2026-10-26')
        self.assertEqual(window['focus_visit_id'], visit.pk)
        self.assertEqual(
            self._get().context['goto_visits'][0]['label'],
            'V001 · BERTH-01 · Mon 26 Oct 00:30',
        )

    def test_ata_used_without_eta_and_planned_berth_is_preferred(self):
        loose = self._visit(
            name='V005', planned_berth=False, bollards=None,
            eta=datetime(2026, 10, 1, 0, 0, tzinfo=UTC), total_moves=0,
        )
        berthed = self._visit(name='V001')
        window = berth_plan_window.initial_plan_window(self.location, [loose, berthed], {})
        self.assertEqual(window['focus_visit_id'], berthed.pk)
        self.assertEqual(window['start'], SEED_WEEK_START)

        ata_only = self._visit(
            name='V006', planned_berth=False, bollards=None,
            eta=None, ata=datetime(2026, 11, 4, 10, 0, tzinfo=UTC), total_moves=0,
        )
        # V001 (berthed) still wins over the earlier unberthed visit and the ATA-only one.
        self.assertEqual(
            berth_plan_window.earliest_active_visit([loose, berthed, ata_only]).pk,
            berthed.pk,
        )
        # With only the ATA-only visit, the week is Mon 2 Nov.
        only_ata = berth_plan_window.initial_plan_window(self.location, [ata_only], {})
        self.assertEqual(only_ata['start'], date(2026, 11, 2))

    def test_unknown_timezone_falls_back_to_utc(self):
        self.location.timezone = 'Mars/Olympus'
        self.location.save(update_fields=['timezone'])
        visit = self._visit()
        window = berth_plan_window.initial_plan_window(self.location, [visit], {})
        self.assertEqual(window['start'], SEED_WEEK_START)

    def test_unauthenticated_request_redirects_to_login(self):
        self.client.logout()
        response = self._get()
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response.url)
