"""POL-6 / D-097: a manually set ETD wins until it is cleared."""

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from minitos_core.models import CarrierVisit, Location
from minitos_core.scenarios import import_v1, reset_scenario


def _utc(*parts):
    return datetime(*parts, tzinfo=dt_timezone.utc)


def _parse_dt(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


class ManualEtdModelTests(TestCase):
    def setUp(self):
        self.location = Location.objects.create(
            name='POL-6 Terminal', location_type=Location.TL,
            latitude=41.35, longitude=2.17,
            map_origin_latitude=41.35, map_origin_longitude=2.17,
            timezone='UTC',
        )
        self.eta = _utc(2026, 10, 25, 0, 0)

    def _visit(self, **kwargs):
        defaults = dict(
            name='V-POL6', location=self.location, visit_type=CarrierVisit.VESSEL,
            status=CarrierVisit.ARRIVED, eta=self.eta,
            total_moves=1, crane_split=Decimal('1.00'),
            expected_productivity_per_crane=Decimal('25.00'),
        )
        defaults.update(kwargs)
        return CarrierVisit.objects.create(**defaults)

    def test_default_save_fills_calculated_etd(self):
        # 1 move at 25 moves/h is 3 minutes (ceil).
        visit = self._visit()
        self.assertFalse(visit.etd_is_manual)
        self.assertEqual(visit.calculated_duration_minutes, 3)
        self.assertEqual(visit.etd, self.eta + timedelta(minutes=3))
        self.assertEqual(visit.calculated_etd, visit.etd)

    def test_calculated_etd_recomputes_when_eta_moves_or_productivity_change(self):
        visit = self._visit()
        visit.eta = self.eta + timedelta(hours=2)
        visit.save()
        visit.refresh_from_db()
        self.assertEqual(visit.etd, visit.eta + timedelta(minutes=3))

        visit.total_moves = 25
        visit.save()
        visit.refresh_from_db()
        self.assertEqual(visit.calculated_duration_minutes, 60)
        self.assertEqual(visit.etd, visit.eta + timedelta(hours=1))

        visit.crane_split = Decimal('2.00')
        visit.save()
        visit.refresh_from_db()
        self.assertEqual(visit.calculated_duration_minutes, 30)
        self.assertEqual(visit.etd, visit.eta + timedelta(minutes=30))
        self.assertFalse(visit.etd_is_manual)

    def test_manual_etd_is_preserved_when_inputs_change(self):
        manual = self.eta + timedelta(hours=12)
        visit = self._visit(etd=manual, etd_is_manual=True)
        self.assertEqual(visit.etd, manual)

        visit.eta = self.eta + timedelta(hours=1)
        visit.total_moves = 100
        visit.crane_split = Decimal('4.00')
        visit.expected_productivity_per_crane = Decimal('20.00')
        visit.save()
        visit.refresh_from_db()

        self.assertTrue(visit.etd_is_manual)
        self.assertEqual(visit.etd, manual)
        self.assertNotEqual(visit.calculated_etd, manual)
        self.assertEqual(
            visit.calculated_etd,
            visit.eta + timedelta(minutes=visit.calculated_duration_minutes),
        )

    def test_calculated_etd_hint_is_available_while_manual(self):
        visit = self._visit(etd=self.eta + timedelta(hours=12), etd_is_manual=True)
        self.assertEqual(visit.calculated_etd, self.eta + timedelta(minutes=3))
        self.assertEqual(visit.etd, self.eta + timedelta(hours=12))

    def test_clearing_etd_is_manual_reverts_to_calculated(self):
        visit = self._visit(etd=self.eta + timedelta(hours=12), etd_is_manual=True)
        visit.etd_is_manual = False
        visit.save()
        visit.refresh_from_db()
        self.assertFalse(visit.etd_is_manual)
        self.assertEqual(visit.etd, self.eta + timedelta(minutes=3))
        self.assertEqual(visit.etd, visit.calculated_etd)

    def test_clearing_etd_to_none_reverts_to_calculated(self):
        visit = self._visit(etd=self.eta + timedelta(hours=12), etd_is_manual=True)
        visit.etd = None
        visit.save()
        visit.refresh_from_db()
        self.assertFalse(visit.etd_is_manual)
        self.assertEqual(visit.etd, self.eta + timedelta(minutes=3))

    def test_cleared_manual_etd_stays_none_when_it_cannot_be_calculated(self):
        visit = self._visit(
            eta=None, total_moves=0, etd=self.eta + timedelta(hours=12),
            etd_is_manual=True,
        )
        self.assertIsNone(visit.calculated_etd)
        visit.etd = None
        visit.save()
        visit.refresh_from_db()
        self.assertFalse(visit.etd_is_manual)
        self.assertIsNone(visit.etd)

    def test_update_fields_preserves_manual_etd(self):
        manual = self.eta + timedelta(hours=12)
        visit = self._visit(etd=manual, etd_is_manual=True)
        visit.vessel_name = 'TV PIONEER'
        visit.save(update_fields=['vessel_name'])
        visit.refresh_from_db()
        self.assertTrue(visit.etd_is_manual)
        self.assertEqual(visit.etd, manual)
        self.assertEqual(visit.vessel_name, 'TV PIONEER')

    def test_update_fields_persists_recalculated_etd(self):
        visit = self._visit()
        CarrierVisit.objects.filter(pk=visit.pk).update(etd=self.eta + timedelta(hours=5))
        visit.refresh_from_db()
        visit.vessel_name = 'RECALC'
        visit.save(update_fields=['vessel_name'])
        visit.refresh_from_db()
        self.assertFalse(visit.etd_is_manual)
        self.assertEqual(visit.etd, self.eta + timedelta(minutes=3))

    def test_non_computable_etd_is_kept_on_create_and_resave(self):
        # QA #84 must-fix: on main, save() left etd alone when it could not be
        # calculated. Existing rows migrate with etd_is_manual=False, so a
        # visit with an ETD and no ETA or no moves must not lose it.
        kept = self.eta + timedelta(hours=12)
        no_eta = CarrierVisit.objects.create(
            name='V-KEEP-NO-ETA', location=self.location,
            visit_type=CarrierVisit.VESSEL, status=CarrierVisit.ARRIVED,
            etd=kept, total_moves=0,
        )
        self.assertFalse(no_eta.etd_is_manual)
        self.assertEqual(no_eta.etd, kept)
        no_eta.vessel_name = 'KEPT'
        no_eta.save()
        no_eta.save(update_fields=['vessel_name'])
        no_eta.refresh_from_db()
        self.assertFalse(no_eta.etd_is_manual)
        self.assertEqual(no_eta.etd, kept)
        self.assertIsNone(no_eta.calculated_etd)

        no_moves = CarrierVisit.objects.create(
            name='V-KEEP-NO-MOVES', location=self.location,
            visit_type=CarrierVisit.VESSEL, status=CarrierVisit.ARRIVED,
            eta=self.eta, etd=kept, total_moves=0,
        )
        self.assertFalse(no_moves.etd_is_manual)
        self.assertEqual(no_moves.etd, kept)
        no_moves.save()
        no_moves.save(update_fields=['vessel_name'])
        no_moves.refresh_from_db()
        self.assertFalse(no_moves.etd_is_manual)
        self.assertEqual(no_moves.etd, kept)
        self.assertIsNone(no_moves.calculated_etd)

    def test_clean_rejects_etd_earlier_than_eta(self):
        visit = self._visit()
        visit.etd = self.eta - timedelta(days=1)
        visit.etd_is_manual = True
        with self.assertRaises(ValidationError) as caught:
            visit.clean()
        self.assertIn('etd', caught.exception.message_dict)
        self.assertIn('earlier than ETA', caught.exception.message_dict['etd'][0])

    def test_clean_accepts_etd_equal_to_eta(self):
        visit = self._visit()
        visit.etd = self.eta
        visit.etd_is_manual = True
        visit.clean()

    def test_clean_allows_moving_eta_past_calculated_etd(self):
        visit = self._visit()
        self.assertFalse(visit.etd_is_manual)
        later = self.eta + timedelta(days=5)
        visit.eta = later
        visit.clean()
        visit.save()
        visit.refresh_from_db()
        self.assertFalse(visit.etd_is_manual)
        self.assertEqual(visit.eta, later)
        self.assertEqual(visit.etd, later + timedelta(minutes=3))

    def test_clean_rejects_moving_eta_past_manual_etd(self):
        visit = self._visit(etd=self.eta + timedelta(hours=12), etd_is_manual=True)
        visit.eta = self.eta + timedelta(days=5)
        with self.assertRaises(ValidationError) as caught:
            visit.clean()
        self.assertIn('etd', caught.exception.message_dict)
        self.assertIn('earlier than ETA', caught.exception.message_dict['etd'][0])
        visit.refresh_from_db()
        self.assertEqual(visit.eta, self.eta)
        self.assertEqual(visit.etd, self.eta + timedelta(hours=12))


class ManualEtdAdminTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            username='pol6-admin', email='admin@terminal-scms.invalid',
            password='test-password',
        )
        self.location = Location.objects.create(
            name='POL-6 Admin Terminal', location_type=Location.TL,
            latitude=41.35, longitude=2.17,
            map_origin_latitude=41.35, map_origin_longitude=2.17,
            timezone='UTC',
        )
        self.eta = _utc(2026, 10, 25, 0, 0)
        self.visit = CarrierVisit.objects.create(
            name='V-ADMIN-ETD', location=self.location, status=CarrierVisit.ARRIVED,
            eta=self.eta, total_moves=1,
            crane_split=Decimal('1.00'),
            expected_productivity_per_crane=Decimal('25.00'),
        )
        self.model_admin = admin.site._registry[CarrierVisit]
        self.factory = RequestFactory()

    def change_url(self):
        return reverse('admin:minitos_core_carriervisit_change', args=[self.visit.pk])

    def form_data(self, **overrides):
        request = self.factory.get(self.change_url())
        request.user = self.admin_user
        form = self.model_admin.get_form(request, self.visit)(instance=self.visit)
        data = {}
        for name, field in form.fields.items():
            value = form[name].value()
            if value is None:
                continue
            if hasattr(field, 'fields'):
                # AdminSplitDateTime: post the date and time parts.
                data[f'{name}_0'] = value.date().isoformat()
                data[f'{name}_1'] = value.time().strftime('%H:%M:%S')
                continue
            data[name] = value
        data.update(overrides)
        return data

    def bind_form(self, **overrides):
        request = self.factory.post(self.change_url())
        request.user = self.admin_user
        form_class = self.model_admin.get_form(request, self.visit)
        return form_class(
            data=self.form_data(**overrides),
            instance=CarrierVisit.objects.get(pk=self.visit.pk),
        )

    def test_change_form_shows_calculated_etd_hint(self):
        self.client.force_login(self.admin_user)
        response = self.client.get(self.change_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Calculated ETD')
        self.assertContains(response, '2026-10-25')

    def test_admin_form_setting_etd_marks_it_manual(self):
        manual = self.eta + timedelta(hours=12)
        form = self.bind_form(
            etd_0=manual.date().isoformat(),
            etd_1=manual.time().strftime('%H:%M:%S'),
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        self.assertTrue(visit.etd_is_manual)
        self.assertEqual(visit.etd, manual)
        self.assertEqual(visit.calculated_etd, self.eta + timedelta(minutes=3))

    def test_admin_form_unchecking_flag_reverts_to_calculated(self):
        CarrierVisit.objects.filter(pk=self.visit.pk).update(
            etd=self.eta + timedelta(hours=12), etd_is_manual=True,
        )
        self.visit.refresh_from_db()
        form = self.bind_form(etd_is_manual=False)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        self.assertFalse(visit.etd_is_manual)
        self.assertEqual(visit.etd, self.eta + timedelta(minutes=3))

    def test_admin_form_clearing_etd_reverts_to_calculated(self):
        CarrierVisit.objects.filter(pk=self.visit.pk).update(
            etd=self.eta + timedelta(hours=12), etd_is_manual=True,
        )
        self.visit.refresh_from_db()
        data = self.form_data()
        data.pop('etd_0', None)
        data.pop('etd_1', None)
        request = self.factory.post(self.change_url())
        request.user = self.admin_user
        form = self.model_admin.get_form(request, self.visit)(
            data=data, instance=CarrierVisit.objects.get(pk=self.visit.pk),
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        self.assertFalse(visit.etd_is_manual)
        self.assertEqual(visit.etd, self.eta + timedelta(minutes=3))

    def test_admin_form_rejects_etd_earlier_than_eta(self):
        earlier = self.eta - timedelta(days=1)
        form = self.bind_form(
            etd_0=earlier.date().isoformat(),
            etd_1=earlier.time().strftime('%H:%M:%S'),
        )
        self.assertFalse(form.is_valid())
        self.assertIn('etd', form.errors)
        self.assertIn('earlier than ETA', form.errors['etd'][0])
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        self.assertEqual(visit.etd, self.eta + timedelta(minutes=3))

    def test_admin_form_moving_eta_past_calculated_etd_recalculates(self):
        later = self.eta + timedelta(days=5)
        form = self.bind_form(
            eta_0=later.date().isoformat(),
            eta_1=later.time().strftime('%H:%M:%S'),
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        self.assertFalse(visit.etd_is_manual)
        self.assertEqual(visit.eta, later)
        self.assertEqual(visit.etd, later + timedelta(minutes=3))

    def test_admin_form_rejects_moving_eta_past_manual_etd(self):
        CarrierVisit.objects.filter(pk=self.visit.pk).update(
            etd=self.eta + timedelta(hours=12), etd_is_manual=True,
        )
        self.visit.refresh_from_db()
        later = self.eta + timedelta(days=5)
        form = self.bind_form(
            eta_0=later.date().isoformat(),
            eta_1=later.time().strftime('%H:%M:%S'),
        )
        self.assertFalse(form.is_valid())
        self.assertIn('etd', form.errors)
        self.assertIn('earlier than ETA', form.errors['etd'][0])
        visit = CarrierVisit.objects.get(pk=self.visit.pk)
        self.assertTrue(visit.etd_is_manual)
        self.assertEqual(visit.eta, self.eta)
        self.assertEqual(visit.etd, self.eta + timedelta(hours=12))


class ManualEtdApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pol6-api', password='test-password')
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.location = Location.objects.create(
            name='POL-6 API Terminal', location_type=Location.TL,
            latitude=41.35, longitude=2.17,
            map_origin_latitude=41.35, map_origin_longitude=2.17,
            timezone='UTC',
        )
        self.eta = _utc(2026, 10, 25, 0, 0)

    def _create(self, **extra):
        payload = {
            'name': 'V-API-ETD',
            'visit_type': CarrierVisit.VESSEL,
            'location': self.location.id,
            'eta': self.eta.isoformat(),
            'total_moves': 1,
            'crane_split': '1.00',
            'expected_productivity_per_crane': '25.00',
        }
        payload.update(extra)
        return self.client.post(
            reverse('minitos_core:carrier-visit-list', args=[self.location.id]),
            payload, format='json',
        )

    def _detail(self, visit_id):
        return reverse(
            'minitos_core:carrier-visit-detail', args=[self.location.id, visit_id],
        )

    def test_create_exposes_etd_flag_and_calculated_hint(self):
        response = self._create()
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        calculated = self.eta + timedelta(minutes=3)
        self.assertFalse(response.data['etd_is_manual'])
        self.assertEqual(_parse_dt(response.data['etd']), calculated)
        self.assertEqual(_parse_dt(response.data['calculated_etd']), calculated)

    def test_patch_sets_manual_etd(self):
        created = self._create()
        visit_id = created.data['id']
        manual = self.eta + timedelta(hours=12)
        response = self.client.patch(
            self._detail(visit_id),
            {'etd': manual.isoformat(), 'etd_is_manual': True},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data['etd_is_manual'])
        self.assertEqual(_parse_dt(response.data['etd']), manual)
        self.assertEqual(_parse_dt(response.data['calculated_etd']), self.eta + timedelta(minutes=3))

        # Writing etd alone also marks it manual.
        later = self.eta + timedelta(hours=8)
        response = self.client.patch(
            self._detail(visit_id), {'etd': later.isoformat()}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data['etd_is_manual'])
        self.assertEqual(_parse_dt(response.data['etd']), later)

    def test_patch_clears_manual_etd_via_flag(self):
        created = self._create(etd=(self.eta + timedelta(hours=12)).isoformat(), etd_is_manual=True)
        visit_id = created.data['id']
        response = self.client.patch(
            self._detail(visit_id), {'etd_is_manual': False}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data['etd_is_manual'])
        self.assertEqual(_parse_dt(response.data['etd']), self.eta + timedelta(minutes=3))
        self.assertEqual(_parse_dt(response.data['calculated_etd']), _parse_dt(response.data['etd']))

    def test_patch_clears_manual_etd_via_etd_null(self):
        created = self._create(etd=(self.eta + timedelta(hours=12)).isoformat(), etd_is_manual=True)
        visit_id = created.data['id']
        response = self.client.patch(
            self._detail(visit_id), {'etd': None}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data['etd_is_manual'])
        self.assertEqual(_parse_dt(response.data['etd']), self.eta + timedelta(minutes=3))

    def test_patch_of_other_fields_does_not_overwrite_manual_etd(self):
        manual = self.eta + timedelta(hours=12)
        created = self._create(etd=manual.isoformat(), etd_is_manual=True)
        visit_id = created.data['id']
        response = self.client.patch(
            self._detail(visit_id),
            {'crane_split': '4.00', 'total_moves': 100},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertTrue(response.data['etd_is_manual'])
        self.assertEqual(_parse_dt(response.data['etd']), manual)
        self.assertNotEqual(_parse_dt(response.data['calculated_etd']), manual)
        self.assertEqual(response.data['calculated_duration_minutes'], 60)

    def test_patch_of_other_fields_keeps_non_computable_etd(self):
        # QA #84 must-fix: PATCH of an unrelated field must not wipe a
        # non-manual ETD when nothing can be calculated. Use ORM create so
        # the row matches a pre-POL-6 visit (migration default False).
        kept = self.eta + timedelta(hours=12)
        no_eta = CarrierVisit.objects.create(
            name='V-API-KEEP-NO-ETA', location=self.location,
            visit_type=CarrierVisit.VESSEL, status=CarrierVisit.ARRIVED,
            etd=kept, total_moves=0,
        )
        self.assertFalse(no_eta.etd_is_manual)
        response = self.client.patch(
            self._detail(no_eta.pk), {'vessel_name': 'X'}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data['vessel_name'], 'X')
        self.assertFalse(response.data['etd_is_manual'])
        self.assertEqual(_parse_dt(response.data['etd']), kept)
        self.assertIsNone(response.data['calculated_etd'])

        no_moves = CarrierVisit.objects.create(
            name='V-API-KEEP-NO-MOVES', location=self.location,
            visit_type=CarrierVisit.VESSEL, status=CarrierVisit.ARRIVED,
            eta=self.eta, etd=kept, total_moves=0,
        )
        self.assertFalse(no_moves.etd_is_manual)
        response = self.client.patch(
            self._detail(no_moves.pk), {'vessel_name': 'X'}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data['etd_is_manual'])
        self.assertEqual(_parse_dt(response.data['etd']), kept)

    def test_explicit_etd_null_still_clears_when_nothing_can_be_calculated(self):
        kept = self.eta + timedelta(hours=12)
        created = self._create(
            etd=kept.isoformat(), etd_is_manual=True, total_moves=0, eta=None,
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED, created.data)
        response = self.client.patch(
            self._detail(created.data['id']), {'etd': None}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data['etd_is_manual'])
        self.assertIsNone(response.data['etd'])

    def _put_payload(self, data, **overrides):
        payload = dict(data)
        for key in (
            'calculated_etd', 'calculated_duration_minutes', 'calculated_duration_display',
            'expected_productivity_per_hour', 'container_count', 'location_name',
            'status_display', 'visit_type_display', 'equipment_requirements',
            'created_at', 'last_updated', 'carrier_service_name', 'planned_berth_name',
        ):
            payload.pop(key, None)
        payload.update(overrides)
        return payload

    def test_echoed_calculated_etd_stays_calculated(self):
        # QA #84 should-fix 1: PUT/PATCH that echoes the stored calculated
        # etd must not pin it as manual.
        created = self._create()
        self.assertEqual(created.status_code, status.HTTP_201_CREATED, created.data)
        visit_id = created.data['id']
        echoed = created.data['etd']
        self.assertFalse(created.data['etd_is_manual'])

        patch = self.client.patch(
            self._detail(visit_id),
            {'etd': echoed, 'crane_split': '2.00'},
            format='json',
        )
        self.assertEqual(patch.status_code, status.HTTP_200_OK, patch.data)
        self.assertFalse(patch.data['etd_is_manual'])
        self.assertEqual(_parse_dt(patch.data['etd']), _parse_dt(patch.data['calculated_etd']))
        self.assertEqual(patch.data['calculated_duration_minutes'], 2)

        created = self._create(name='V-API-PUT-ECHO')
        visit_id = created.data['id']
        payload = self._put_payload(created.data)
        payload.pop('etd_is_manual', None)
        put = self.client.put(self._detail(visit_id), payload, format='json')
        self.assertEqual(put.status_code, status.HTTP_200_OK, put.data)
        self.assertFalse(put.data['etd_is_manual'])
        self.assertEqual(_parse_dt(put.data['etd']), _parse_dt(created.data['etd']))

    def test_changing_or_explicitly_pinning_etd_marks_it_manual(self):
        created = self._create()
        visit_id = created.data['id']
        later = self.eta + timedelta(hours=8)
        changed = self.client.patch(
            self._detail(visit_id), {'etd': later.isoformat()}, format='json',
        )
        self.assertEqual(changed.status_code, status.HTTP_200_OK, changed.data)
        self.assertTrue(changed.data['etd_is_manual'])
        self.assertEqual(_parse_dt(changed.data['etd']), later)

        created = self._create(name='V-API-PIN')
        visit_id = created.data['id']
        pinned = self.client.patch(
            self._detail(visit_id),
            {'etd': created.data['etd'], 'etd_is_manual': True},
            format='json',
        )
        self.assertEqual(pinned.status_code, status.HTTP_200_OK, pinned.data)
        self.assertTrue(pinned.data['etd_is_manual'])
        self.assertEqual(_parse_dt(pinned.data['etd']), _parse_dt(created.data['etd']))

    def test_api_rejects_etd_earlier_than_eta(self):
        earlier = (self.eta - timedelta(days=1)).isoformat()
        created = self._create(etd=earlier, etd_is_manual=True)
        self.assertEqual(created.status_code, status.HTTP_400_BAD_REQUEST, created.data)
        self.assertIn('etd', created.data)
        self.assertIn('earlier than ETA', str(created.data['etd']))

        created = self._create()
        response = self.client.patch(
            self._detail(created.data['id']),
            {'etd': earlier, 'etd_is_manual': True},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.data)
        self.assertIn('etd', response.data)
        self.assertFalse(CarrierVisit.objects.get(pk=created.data['id']).etd_is_manual)

    def test_patch_eta_forward_recalculates_calculated_etd(self):
        created = self._create()
        later = self.eta + timedelta(days=5)
        response = self.client.patch(
            self._detail(created.data['id']),
            {'eta': later.isoformat()},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertFalse(response.data['etd_is_manual'])
        self.assertEqual(_parse_dt(response.data['eta']), later)
        self.assertEqual(_parse_dt(response.data['etd']), later + timedelta(minutes=3))
        self.assertEqual(_parse_dt(response.data['calculated_etd']), later + timedelta(minutes=3))

    def test_patch_eta_forward_past_manual_etd_is_rejected(self):
        manual = self.eta + timedelta(hours=12)
        created = self._create(etd=manual.isoformat(), etd_is_manual=True)
        later = self.eta + timedelta(days=5)
        response = self.client.patch(
            self._detail(created.data['id']),
            {'eta': later.isoformat()},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.data)
        self.assertIn('etd', response.data)
        self.assertIn('earlier than ETA', str(response.data['etd']))
        visit = CarrierVisit.objects.get(pk=created.data['id'])
        self.assertTrue(visit.etd_is_manual)
        self.assertEqual(visit.etd, manual)
        self.assertEqual(visit.eta, self.eta)


class SeededV001ManualEtdTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        reset_scenario('import_v1')

    def test_seeded_v001_keeps_eta_plus_twelve_hours_after_resave(self):
        visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME)
        expected = visit.eta + timedelta(hours=12)
        self.assertEqual(visit.eta, import_v1.VESSEL_ETA)
        self.assertTrue(visit.etd_is_manual)
        self.assertEqual(visit.etd, expected)
        self.assertEqual(visit.calculated_etd, visit.eta + timedelta(minutes=3))

        visit.save()
        visit.refresh_from_db()
        self.assertTrue(visit.etd_is_manual)
        self.assertEqual(visit.etd, expected)
        self.assertEqual(visit.etd, visit.eta + timedelta(hours=12))
