"""The berthing side is locked once a visit is planned or a snapshot records it.

Tech Lead decision on SME pre-merge PR #242 point 9 (vault 24e22ea): changing
CarrierVisit.side_alongside mid-visit would make the stored priorities and the
crane geometry disagree. Replanning after a side change is not supported.
"""

import copy
import json
from unittest import mock

from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import reverse

from minitos_core.models import CarrierVisit, Order, SiteConfigurationSnapshot
from minitos_core.scenarios import run_step
from minitos_core.serializers import CarrierVisitSerializer
from minitos_core.services.discharge_planning import plan_visit_discharge
from minitos_core.services.layout import publish_layout
from minitos_core.test_discharge_sequence import DischargeSequenceTestBase


class BerthingSideLockTests(DischargeSequenceTestBase):
    containers = 3

    def setUp(self):
        super().setUp()
        # The seed publishes a snapshot. Start before publication and planning.
        snapshot = SiteConfigurationSnapshot.objects.get()
        self.layout = snapshot.layout_version
        SiteConfigurationSnapshot.objects.all().delete()
        self.user = User.objects.create_superuser(username='berth-admin', password='test-password')
        self.client.force_login(self.user)

    def fresh(self):
        return CarrierVisit.objects.get(pk=self.visit.pk)

    def stored(self):
        return self.fresh().side_alongside

    def publish(self):
        publish_layout(self.layout)
        return SiteConfigurationSnapshot.objects.order_by('-revision').first()

    def plan(self):
        plan_visit_discharge(self.fresh())

    def api_url(self):
        return reverse('minitos_core:carrier-visit-detail', kwargs={
            'location_pk': self.visit.location_id, 'pk': self.visit.pk,
        })

    def api(self, side, **extra):
        return self.client.patch(
            self.api_url(), data=json.dumps({'side_alongside': side, **extra}), content_type='application/json',
        )

    def admin(self, side, **extra):
        visit = self.fresh()
        url = reverse('admin:minitos_core_carriervisit_change', args=[visit.pk])
        request = RequestFactory().get(url)
        request.user = self.user
        form = admin.site._registry[CarrierVisit].get_form(request, visit)(instance=visit)
        data = {}
        for name, field in form.fields.items():
            value = form[name].value()
            if value is None or hasattr(field, 'fields'):
                continue
            data[name] = value
        data['side_alongside'] = '' if side is None else side
        data.update(extra)
        return self.client.post(url, data)

    def assert_reason(self, text, reason):
        self.assertIn(self.visit.name, text)
        self.assertIn(reason, text.lower())

    def assert_all_paths_reject(self, reason):
        before = self.stored()
        priorities = list(Order.objects.order_by('pk').values_list('pk', 'priority', 'status'))
        for new in ('starboard', None, ''):
            with self.subTest(path='model', new=new):
                visit = self.fresh()
                visit.side_alongside = new
                try:
                    visit.save()
                except ValidationError as error:
                    self.assert_reason(' '.join(error.message_dict['side_alongside']), reason)
                else:
                    self.fail('model save changed a locked berthing side')
                self.assertEqual(self.stored(), before)

            with self.subTest(path='partial', new=new):
                visit = self.fresh()
                visit.side_alongside = new
                with self.assertRaises(ValidationError):
                    visit.save(update_fields=['side_alongside'])
                self.assertEqual(self.stored(), before)

            with self.subTest(path='serializer', new=new):
                serializer = CarrierVisitSerializer(
                    self.fresh(), data={'side_alongside': new, 'voyage_number': 'CHANGED'}, partial=True,
                )
                self.assertFalse(serializer.is_valid(), 'serializer accepted a locked berthing side change')
                self.assert_reason(' '.join(str(e) for e in serializer.errors['side_alongside']), reason)

            with self.subTest(path='api', new=new):
                response = self.api(new, voyage_number='CHANGED')
                self.assertEqual(response.status_code, 400)
                self.assert_reason(' '.join(response.json()['side_alongside']), reason)

        with self.subTest(path='admin'):
            response = self.admin('starboard', voyage_number='CHANGED')
            self.assertEqual(response.status_code, 200)
            errors = response.context['adminform'].form.errors
            self.assertIn('side_alongside', errors)
            self.assert_reason(' '.join(errors['side_alongside']), reason)

        self.assertEqual(self.stored(), before)
        self.assertNotEqual(self.fresh().voyage_number, 'CHANGED')
        self.assertEqual(
            list(Order.objects.order_by('pk').values_list('pk', 'priority', 'status')), priorities,
        )

    def test_change_before_planning_or_snapshot_is_allowed(self):
        for side in ('starboard', None, '', 'port'):
            with self.subTest(side=side):
                visit = self.fresh()
                visit.side_alongside = side
                visit.full_clean()
                visit.save()
                self.assertEqual(self.stored(), side)
        response = self.admin('starboard')
        self.assertEqual(response.status_code, 302, response.content[:1000])
        self.assertEqual(self.stored(), 'starboard')
        visit = self.fresh()
        visit.side_alongside = 'port'
        visit.save(update_fields=['side_alongside'])
        self.assertEqual(self.stored(), 'port')

    def test_changing_side_in_the_save_that_starts_planning_is_allowed(self):
        visit = self.fresh()
        visit.side_alongside = 'starboard'
        visit.status = CarrierVisit.IN_OPERATION
        visit.save()
        self.assertEqual(self.stored(), 'starboard')
        visit.side_alongside = 'port'
        with self.assertRaises(ValidationError):
            visit.save()

    def test_change_after_planning_is_rejected(self):
        self.plan()
        self.assertFalse(SiteConfigurationSnapshot.objects.exists())
        self.assert_all_paths_reject('planned')

    def test_change_after_release_and_completion_is_rejected(self):
        run_step('import_v1', 'visit-in-operation')
        released = run_step('import_v1', 'release-discharge')
        self.assertEqual(Order.objects.get(pk=released.pk).status, Order.RELEASED)
        visit = self.fresh()
        visit.side_alongside = 'starboard'
        with self.assertRaises(ValidationError):
            visit.save()
        Order.objects.filter(container_number__ib_carrier=self.visit).update(status=Order.CANCELLED)
        visit = self.fresh()
        visit.side_alongside = 'starboard'
        with self.assertRaises(ValidationError):
            visit.save()
        self.assertEqual(self.stored(), 'port')

    def test_change_after_snapshot_is_rejected(self):
        snapshot = self.publish()
        self.assertFalse(Order.objects.exists())
        self.assertEqual(snapshot.payload['vessel_profiles']['visits'][0]['carrier_visit_id'], self.visit.pk)
        self.assert_all_paths_reject('snapshot')

    def test_older_snapshot_still_locks_the_visit(self):
        first = self.publish()
        latest = self.publish()
        payload = copy.deepcopy(latest.payload)
        payload['vessel_profiles']['visits'] = []
        SiteConfigurationSnapshot.objects.filter(pk=latest.pk).update(payload=payload)
        self.assertTrue(SiteConfigurationSnapshot.objects.filter(pk=first.pk).exists())
        visit = self.fresh()
        visit.side_alongside = 'starboard'
        with self.assertRaises(ValidationError):
            visit.save()

    def test_other_visits_plans_and_snapshots_do_not_lock_this_visit(self):
        other = CarrierVisit.objects.create(
            name='OTHER', location=self.visit.location, side_alongside='port',
        )
        # The published snapshot records both; remove this visit's entry.
        snapshot = self.publish()
        payload = copy.deepcopy(snapshot.payload)
        payload['vessel_profiles']['visits'] = [
            entry for entry in payload['vessel_profiles']['visits']
            if entry['carrier_visit_id'] == self.visit.pk
        ]
        legacy = copy.deepcopy(payload)
        legacy.pop('vessel_profiles')
        SiteConfigurationSnapshot.objects.filter(pk=snapshot.pk).update(payload=payload)
        second = self.publish()
        SiteConfigurationSnapshot.objects.filter(pk=second.pk).update(payload=legacy)
        self.plan()
        other.side_alongside = 'starboard'
        other.full_clean()
        other.save()
        other.refresh_from_db()
        self.assertEqual(other.side_alongside, 'starboard')

    def test_resaving_the_same_value_works(self):
        self.plan()
        self.publish()
        visit = self.fresh()
        visit.full_clean()
        visit.save()
        visit.side_alongside = 'port'
        visit.save(update_fields=['side_alongside'])

        serializer = CarrierVisitSerializer(self.fresh(), data={'side_alongside': 'port'}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()

        response = self.api('port', voyage_number='SAME')
        self.assertEqual(response.status_code, 200, response.content[:1000])
        # side_alongside is exposed read-only (TL carried follow-up on PR #242).
        self.assertEqual(response.json()['side_alongside'], 'port')

        response = self.admin('port')
        self.assertEqual(response.status_code, 302, response.content[:1000])
        self.assertEqual(self.stored(), 'port')
        self.assertEqual(self.fresh().voyage_number, 'SAME')

    def test_unknown_side_can_be_resaved_through_admin(self):
        CarrierVisit.objects.filter(pk=self.visit.pk).update(side_alongside=None)
        self.plan()
        response = self.admin(None)
        self.assertEqual(response.status_code, 302, response.content[:1000])
        self.assertIsNone(self.stored())

    def test_partial_save_not_writing_the_side_is_allowed(self):
        stale = self.fresh()
        visit = self.fresh()
        visit.side_alongside = 'starboard'
        visit.save()
        self.plan()
        stale.voyage_number = 'PARTIAL'
        stale.save(update_fields=['voyage_number'])
        self.assertEqual(self.stored(), 'starboard')
        stale = CarrierVisit.objects.get(pk=self.visit.pk)
        stale.side_alongside = 'port'
        # A stale full save would overwrite the locked side, so it is refused.
        with self.assertRaises(ValidationError):
            stale.save()
        self.assertEqual(self.stored(), 'starboard')

    def test_api_and_serializer_report_a_refusal_raised_during_save(self):
        self.plan()
        # Simulate a lock that becomes visible only to CarrierVisit.save().
        original = CarrierVisit.save

        def change_then_save(instance, *args, **kwargs):
            instance.side_alongside = 'starboard'
            return original(instance, *args, **kwargs)

        with mock.patch.object(CarrierVisit, 'save', change_then_save):
            response = self.api('port')
            self.assertEqual(response.status_code, 400)
            self.assert_reason(' '.join(response.json()['side_alongside']), 'planned')

            serializer = CarrierVisitSerializer(self.fresh(), data={'voyage_number': 'X'}, partial=True)
            self.assertTrue(serializer.is_valid(), serializer.errors)
            from rest_framework.exceptions import ValidationError as DRFValidationError
            try:
                serializer.save()
            except DRFValidationError as error:
                self.assert_reason(' '.join(str(e) for e in error.detail['side_alongside']), 'planned')
            except ValidationError:
                self.fail('serializer did not convert the model refusal to a DRF error')
            else:
                self.fail('serializer saved a locked berthing side change')
        self.assertEqual(self.stored(), 'port')
