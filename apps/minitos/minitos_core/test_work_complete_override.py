"""D-113 addendum (Yael, option B, 13 Dec): admin override of the Record work
complete guard, with a mandatory reason, in the MiniTOS Django admin only.

TL scope (14 Dec): a dedicated permission ``override_work_complete_guard`` (active
superusers have it through has_perm); a flag from a user without it is a 403;
a flag without a reason or a reason without the flag is a form error (the
admin's 400); the override lifts only the open-work guard on the exact move
to Complete, never D-025 and never a jump past Complete; it is request-scoped;
an audit row (model only, no contract change) is written in the same
transaction; the open orders are left untouched. The panel and the transition
API keep their 409.
"""

from unittest import mock

from django.apps import apps
from django.contrib import admin
from django.contrib.auth.models import Permission, User
from django.test import RequestFactory, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from minitos_core import admin as minitos_admin
from minitos_core.models import (
    CarrierVisit, IntegrationOutbox, Location, Order, WorkCompleteOverride,
)
from minitos_core.scenarios import import_v1, reset_scenario, run_step
from minitos_core.services import visit_completion
from minitos_core.services.status_events import SCHEMA
from minitos_core.services.visit_completion import OpenWorkInstructionsError
from minitos_core.test_visit_completion_guard import OrderFixtureMixin

REASON = 'Crane 2 failed orders are a simulator bug; vessel must sail.'


class OverrideAdminMixin(OrderFixtureMixin):
    def setUp(self):
        self.make_fixture()
        self.superuser = User.objects.create_superuser(username='ovr-admin', password='test-password')
        self.client.force_login(self.superuser)
        self.model_admin = admin.site._registry[CarrierVisit]

    def change_url(self, visit=None):
        return reverse('admin:minitos_core_carriervisit_change', args=[(visit or self.visit).pk])

    def form_data(self, user=None, visit=None, **overrides):
        visit = visit or self.visit
        request = RequestFactory().get(self.change_url(visit))
        request.user = user or self.superuser
        form = self.model_admin.get_form(request, visit)(instance=visit)
        data = {}
        for name, field in form.fields.items():
            value = form[name].value()
            if value is None or value is False or hasattr(field, 'fields'):
                continue
            data[name] = value
        data.update(overrides)
        return data

    def override_data(self, reason=REASON, **overrides):
        return self.form_data(
            status='Complete', override_open_work_guard='on', override_reason=reason, **overrides,
        )

    def staff_user(self, username='ovr-staff', grant_override=False):
        user = User.objects.create_user(username=username, password='test-password', is_staff=True)
        codenames = ['view_carriervisit', 'change_carriervisit']
        if grant_override:
            codenames.append(visit_completion.OVERRIDE_PERMISSION_CODENAME)
        user.user_permissions.set(Permission.objects.filter(
            content_type__app_label='minitos_core', codename__in=codenames,
        ))
        return User.objects.get(pk=user.pk)  # fresh permission cache

    def status(self):
        return CarrierVisit.objects.get(pk=self.visit.pk).status


class PermissionTests(TestCase):
    def test_permission_is_declared_on_carrier_visit_and_created_by_the_migration(self):
        self.assertIn(
            ('override_work_complete_guard', 'Can override the open-work guard on Record work complete'),
            CarrierVisit._meta.permissions,
        )
        self.assertTrue(Permission.objects.filter(
            content_type__app_label='minitos_core', content_type__model='carriervisit',
            codename='override_work_complete_guard',
        ).exists())
        self.assertEqual(visit_completion.OVERRIDE_PERMISSION, 'minitos_core.override_work_complete_guard')

    def test_only_active_superusers_have_it_by_default(self):
        superuser = User.objects.create_superuser(username='su', password='x')
        staff = User.objects.create_user(username='staff', password='x', is_staff=True)
        inactive = User.objects.create_superuser(username='su-off', password='x', is_active=False)
        self.assertTrue(visit_completion.can_override(superuser))
        self.assertFalse(visit_completion.can_override(staff))
        self.assertFalse(visit_completion.can_override(inactive))
        self.assertFalse(visit_completion.can_override(None))
        self.assertFalse(
            Permission.objects.get(codename='override_work_complete_guard').user_set.exists()
        )
        self.assertFalse(
            Permission.objects.get(codename='override_work_complete_guard').group_set.exists()
        )

    def test_migration_0058_adds_the_permission_and_the_audit_model(self):
        module = __import__(
            'minitos_core.migrations.0058_d113_work_complete_override', fromlist=['Migration'],
        )
        operations = [type(op).__name__ for op in module.Migration.operations]
        self.assertEqual(operations, ['AlterModelOptions', 'CreateModel'])
        self.assertTrue(apps.get_model('minitos_core', 'WorkCompleteOverride'))


class AdminFormFieldsTests(OverrideAdminMixin, TestCase):
    def test_superuser_sees_the_override_fields_on_the_change_form(self):
        response = self.client.get(self.change_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="override_open_work_guard"')
        self.assertContains(response, 'name="override_reason"')

    def test_staff_without_the_permission_does_not_see_them(self):
        self.client.force_login(self.staff_user())
        response = self.client.get(self.change_url())
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'override_open_work_guard')
        self.assertNotContains(response, 'override_reason')

    def test_the_add_form_has_no_override_fields(self):
        response = self.client.get(reverse('admin:minitos_core_carriervisit_add'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'override_open_work_guard')


class AdminOverrideTests(OverrideAdminMixin, TestCase):
    def test_superuser_override_to_complete_with_open_work(self):
        open_order = self.discharge(Order.PLANNED)
        failed_order = self.load(Order.FAILED)
        skipped_order = self.discharge(Order.COMPLETE, skipped_by_simulator=True)
        response = self.client.post(self.change_url(), self.override_data(reason='  ' + REASON + '  '))
        self.assertEqual(response.status_code, 302, response.content[:3000])
        self.assertEqual(self.status(), CarrierVisit.COMPLETE)
        record = WorkCompleteOverride.objects.get()
        self.assertEqual(record.carrier_visit_id, self.visit.pk)
        self.assertEqual((record.from_status, record.to_status), ('InOperation', 'Complete'))
        self.assertEqual(record.reason, REASON)  # trimmed
        self.assertEqual(record.overridden_by, self.superuser)
        self.assertEqual(record.overridden_by_username, 'ovr-admin')
        self.assertIsNotNone(record.overridden_at)
        self.assertEqual((record.open_count, record.failed_count, record.skipped_count), (1, 1, 1))
        self.assertEqual(record.source, 'admin')
        # The open work instructions are left untouched (not cancelled, not rolled over).
        for order, expected in ((open_order, Order.PLANNED), (failed_order, Order.FAILED),
                                (skipped_order, Order.COMPLETE)):
            order.refresh_from_db()
            self.assertEqual(order.status, expected)
            self.assertEqual(order.container_number.ib_carrier_id or order.container_number.ob_carrier_id,
                             self.visit.pk)

    def test_override_flag_with_all_work_done_is_a_normal_transition_without_audit(self):
        self.discharge(Order.COMPLETE)
        response = self.client.post(self.change_url(), self.override_data())
        self.assertEqual(response.status_code, 302, response.content[:3000])
        self.assertEqual(self.status(), CarrierVisit.COMPLETE)
        self.assertFalse(WorkCompleteOverride.objects.exists())

    def test_staff_without_the_permission_gets_403_and_the_visit_is_unchanged(self):
        self.discharge(Order.PLANNED)
        self.client.force_login(self.staff_user())
        for data in (
            self.override_data(),
            self.form_data(status='Complete', override_open_work_guard='on'),
            self.form_data(status='Complete', override_reason=REASON),
        ):
            response = self.client.post(self.change_url(), data)
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.status(), CarrierVisit.IN_OPERATION)
        self.assertFalse(WorkCompleteOverride.objects.exists())

    def test_staff_without_the_permission_still_saves_normally(self):
        self.discharge(Order.PLANNED)
        self.client.force_login(self.staff_user())
        response = self.client.post(self.change_url(), self.form_data(vessel_name='Edited'))
        self.assertEqual(response.status_code, 302, response.content[:3000])
        response = self.client.post(self.change_url(), self.form_data(status='Complete'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'cannot move to Work complete')
        self.assertEqual(self.status(), CarrierVisit.IN_OPERATION)

    def test_staff_granted_the_permission_can_override(self):
        self.discharge(Order.PLANNED)
        staff = self.staff_user(grant_override=True)
        self.assertFalse(staff.is_superuser)
        self.client.force_login(staff)
        self.assertContains(self.client.get(self.change_url()), 'name="override_reason"')
        response = self.client.post(self.change_url(), self.override_data())
        self.assertEqual(response.status_code, 302, response.content[:3000])
        self.assertEqual(self.status(), CarrierVisit.COMPLETE)
        self.assertEqual(WorkCompleteOverride.objects.get().overridden_by, staff)

    def test_flag_without_a_reason_is_a_form_error(self):
        self.discharge(Order.PLANNED)
        for reason in ('', '   ', '\n\t '):
            response = self.client.post(self.change_url(), self.override_data(reason=reason))
            self.assertEqual(response.status_code, 200)  # re-rendered with errors
            self.assertEqual(
                response.context['adminform'].form.errors['override_reason'],
                ['Give a reason to override the open-work guard.'],
            )
        self.assertEqual(self.status(), CarrierVisit.IN_OPERATION)
        self.assertFalse(WorkCompleteOverride.objects.exists())

    def test_reason_without_the_flag_is_a_form_error(self):
        self.discharge(Order.PLANNED)
        data = self.form_data(status='Complete', override_reason=REASON)
        response = self.client.post(self.change_url(), data)
        self.assertEqual(response.status_code, 200)
        self.assertIn('override_open_work_guard', response.context['adminform'].form.errors)
        self.assertEqual(self.status(), CarrierVisit.IN_OPERATION)
        self.assertFalse(WorkCompleteOverride.objects.exists())

    def test_reason_without_the_flag_is_refused_even_without_a_status_change(self):
        response = self.client.post(self.change_url(), self.form_data(override_reason=REASON))
        self.assertEqual(response.status_code, 200)
        self.assertIn('override_open_work_guard', response.context['adminform'].form.errors)

    def test_minimum_reason_length_constant_is_respected(self):
        self.assertEqual(visit_completion.WORK_COMPLETE_OVERRIDE_REASON_MIN_LENGTH, 0)
        self.discharge(Order.PLANNED)
        with mock.patch.object(visit_completion, 'WORK_COMPLETE_OVERRIDE_REASON_MIN_LENGTH', 10):
            response = self.client.post(self.change_url(), self.override_data(reason='  too short '))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.context['adminform'].form.errors['override_reason'],
                ['The override reason must be at least 10 characters long.'],
            )
            self.assertEqual(self.status(), CarrierVisit.IN_OPERATION)
            response = self.client.post(self.change_url(), self.override_data(reason=' ten chars! '))
            self.assertEqual(response.status_code, 302, response.content[:3000])
        self.assertEqual(self.status(), CarrierVisit.COMPLETE)
        self.assertEqual(WorkCompleteOverride.objects.get().reason, 'ten chars!')

    def test_override_does_not_lift_d025(self):
        CarrierVisit.objects.filter(pk=self.visit.pk).update(status=CarrierVisit.ARRIVED)
        self.visit.refresh_from_db()
        self.discharge(Order.PLANNED)
        response = self.client.post(self.change_url(), self.override_data())  # Arrived -> Complete skips
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'cannot skip from Arrived to Complete')
        self.assertEqual(self.status(), CarrierVisit.ARRIVED)
        self.assertFalse(WorkCompleteOverride.objects.exists())

    def test_override_does_not_lift_d025_backward(self):
        CarrierVisit.objects.filter(pk=self.visit.pk).update(status=CarrierVisit.DEPARTED)
        self.visit.refresh_from_db()
        self.discharge(Order.PLANNED)
        response = self.client.post(self.change_url(), self.override_data())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'cannot go back from Departed to Complete')
        self.assertEqual(self.status(), CarrierVisit.DEPARTED)
        self.assertFalse(WorkCompleteOverride.objects.exists())

    def test_no_override_on_a_jump_past_complete(self):
        self.discharge(Order.PLANNED)
        with mock.patch.object(CarrierVisit, 'REFUSE_SKIPPED_STEPS', False):
            response = self.client.post(
                self.change_url(),
                self.form_data(status='Departed', override_open_work_guard='on', override_reason=REASON),
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'cannot move to Departed while 1 work instruction is not Done')
        self.assertEqual(self.status(), CarrierVisit.IN_OPERATION)
        self.assertFalse(WorkCompleteOverride.objects.exists())

    def test_departed_after_an_override_works_as_today(self):
        self.discharge(Order.PLANNED)
        self.assertEqual(self.client.post(self.change_url(), self.override_data()).status_code, 302)
        self.visit.refresh_from_db()
        response = self.client.post(self.change_url(), self.form_data(status='Departed'))
        self.assertEqual(response.status_code, 302, response.content[:3000])
        self.assertEqual(self.status(), CarrierVisit.DEPARTED)
        self.assertEqual(WorkCompleteOverride.objects.count(), 1)

    def test_a_failed_save_writes_no_audit_row(self):
        self.discharge(Order.PLANNED)
        real = visit_completion.record_work_complete_override

        def record_then_fail(*args, **kwargs):
            real(*args, **kwargs)
            raise RuntimeError('boom after the audit row')

        with mock.patch.object(visit_completion, 'record_work_complete_override', record_then_fail):
            with self.assertLogs('django.request', 'ERROR'), self.assertRaises(RuntimeError):
                self.client.post(self.change_url(), self.override_data())
        self.assertEqual(self.status(), CarrierVisit.IN_OPERATION)
        self.assertFalse(WorkCompleteOverride.objects.exists())
        self.assertIsNone(visit_completion.current_override_scope())

    def test_the_scope_does_not_leak_after_the_request(self):
        self.discharge(Order.PLANNED)
        self.assertEqual(self.client.post(self.change_url(), self.override_data()).status_code, 302)
        self.assertIsNone(visit_completion.current_override_scope())
        # A later save of another busy visit in the same thread is guarded as before.
        Order.objects.create(
            order_type=Order.MOVE_IN, status=Order.PLANNED,
            container_number=self.container(ib=self.other_visit),
        )
        self.other_visit.status = CarrierVisit.COMPLETE
        with self.assertRaises(OpenWorkInstructionsError):
            self.other_visit.save()
        # And a later admin POST without the flag gets the normal form error.
        response = self.client.post(
            self.change_url(self.other_visit), self.form_data(visit=self.other_visit, status='Complete'),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'cannot move to Work complete')
        self.assertEqual(WorkCompleteOverride.objects.count(), 1)

    def test_the_admin_form_is_validated_under_the_row_lock(self):
        # #155: the override save still runs under get_object()'s POST row lock.
        self.discharge(Order.PLANNED)
        calls = []
        real = minitos_admin.CarrierVisitAdmin.get_object

        def spy(model_admin, request, object_id, from_field=None):
            from django.db import transaction
            calls.append((request.method, transaction.get_connection().in_atomic_block))
            return real(model_admin, request, object_id, from_field)

        with mock.patch.object(minitos_admin.CarrierVisitAdmin, 'get_object', spy):
            self.assertEqual(self.client.post(self.change_url(), self.override_data()).status_code, 302)
        self.assertIn(('POST', True), calls)


class OverrideScopeTests(OverrideAdminMixin, TestCase):
    """The request-scoped value: armed per visit, reset in finally."""

    def test_scope_is_reset_after_the_block_and_after_an_exception(self):
        self.assertIsNone(visit_completion.current_override_scope())
        with visit_completion.work_complete_override_scope(self.superuser) as scope:
            self.assertIs(visit_completion.current_override_scope(), scope)
        self.assertIsNone(visit_completion.current_override_scope())
        with self.assertRaises(ZeroDivisionError):
            with visit_completion.work_complete_override_scope(self.superuser):
                1 / 0
        self.assertIsNone(visit_completion.current_override_scope())

    def test_an_armed_scope_only_lifts_the_guard_for_its_visit(self):
        self.discharge(Order.PLANNED)
        self.discharge(Order.PLANNED, visit=self.other_visit)
        with visit_completion.work_complete_override_scope(self.superuser) as scope:
            scope.arm(self.visit.pk, REASON)
            self.other_visit.status = CarrierVisit.COMPLETE
            with self.assertRaises(OpenWorkInstructionsError):
                self.other_visit.save()
            self.visit.status = CarrierVisit.COMPLETE
            self.visit.save()
        self.assertEqual(self.status(), CarrierVisit.COMPLETE)
        self.assertEqual(WorkCompleteOverride.objects.get().carrier_visit_id, self.visit.pk)

    def test_an_unarmed_scope_and_no_scope_keep_the_guard(self):
        self.discharge(Order.PLANNED)
        self.visit.status = CarrierVisit.COMPLETE
        with visit_completion.work_complete_override_scope(self.superuser):
            with self.assertRaises(OpenWorkInstructionsError):
                self.visit.save()
        with self.assertRaises(OpenWorkInstructionsError):
            self.visit.save()

    def test_the_scope_is_used_once(self):
        self.discharge(Order.PLANNED)
        with visit_completion.work_complete_override_scope(self.superuser) as scope:
            scope.arm(self.visit.pk, REASON)
            self.visit.status = CarrierVisit.COMPLETE
            self.visit.save()
            self.assertFalse(scope.armed)
        self.assertEqual(WorkCompleteOverride.objects.count(), 1)

    def test_arming_needs_the_permission_and_a_reason(self):
        staff = self.staff_user()
        with visit_completion.work_complete_override_scope(staff) as scope:
            with self.assertRaises(PermissionError):
                scope.arm(self.visit.pk, REASON)
        with visit_completion.work_complete_override_scope(self.superuser) as scope:
            with self.assertRaises(ValueError):
                scope.arm(self.visit.pk, '   ')
            self.assertFalse(scope.armed)

    def test_queryset_update_stays_unguarded_and_writes_no_audit(self):
        self.discharge(Order.PLANNED)
        CarrierVisit.objects.filter(pk=self.visit.pk).update(status=CarrierVisit.COMPLETE)
        self.assertEqual(self.status(), CarrierVisit.COMPLETE)
        self.assertFalse(WorkCompleteOverride.objects.exists())


class PanelAndApiUnchangedTests(OverrideAdminMixin, TestCase):
    """The panel and the transition API ignore the override fields: still 409."""

    def test_panel_still_refuses_with_409_even_for_a_superuser_sending_the_fields(self):
        self.discharge(Order.PLANNED)
        url = reverse('vessel_visit_transition', args=[self.location.pk, self.visit.pk])
        response = self.client.post(url, {
            'status': 'Complete', 'override_open_work_guard': 'on', 'override_reason': REASON,
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.status(), CarrierVisit.IN_OPERATION)
        self.assertFalse(WorkCompleteOverride.objects.exists())

    def test_transition_api_still_refuses_with_409_even_for_a_superuser_sending_the_fields(self):
        self.discharge(Order.PLANNED)
        client = APIClient()
        client.force_authenticate(user=self.superuser)
        response = client.post(
            reverse('minitos_core:transition_visit_status', args=[self.visit.pk]),
            {'status': 'Complete', 'override_open_work_guard': True, 'override_reason': REASON},
            format='json',
        )
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.data['code'], visit_completion.OPEN_WORK_INSTRUCTIONS)
        self.assertEqual(self.status(), CarrierVisit.IN_OPERATION)
        self.assertFalse(WorkCompleteOverride.objects.exists())


class OverrideStatusEventTests(TestCase):
    """On a published Site: one Complete status event, payload unchanged (no data.override)."""

    def setUp(self):
        reset_scenario('import_v1', containers=1)
        run_step('import_v1', 'visit-in-operation')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        self.superuser = User.objects.create_superuser(username='ovr-event-admin', password='test-password')
        self.client.force_login(self.superuser)
        self.model_admin = admin.site._registry[CarrierVisit]

    def complete_events(self):
        return [
            row for row in IntegrationOutbox.objects.filter(
                schema=SCHEMA, topic__contains=f'/carrier-visits/{self.visit.pk}/',
            )
            if row.payload['data']['to_status'] == 'Complete'
        ]

    def test_override_writes_one_complete_event_without_an_override_field(self):
        open_work = visit_completion.open_work(self.visit)
        self.assertGreater(open_work.total, 0)
        url = reverse('admin:minitos_core_carriervisit_change', args=[self.visit.pk])
        request = RequestFactory().get(url)
        request.user = self.superuser
        form = self.model_admin.get_form(request, self.visit)(instance=self.visit)
        data = {
            name: form[name].value() for name, field in form.fields.items()
            if form[name].value() is not None and form[name].value() is not False
            and not hasattr(field, 'fields')
        }
        data.update(status='Complete', override_open_work_guard='on', override_reason=REASON)
        response = self.client.post(url, data)
        self.assertEqual(
            response.status_code, 302,
            response.context and response.context['adminform'].form.errors,
        )
        events = self.complete_events()
        self.assertEqual(len(events), 1)
        payload_data = events[0].payload['data']
        self.assertNotIn('override', payload_data)
        self.assertEqual(payload_data['source'], 'minitos.admin')
        record = WorkCompleteOverride.objects.get()
        self.assertEqual(record.open_count + record.failed_count + record.skipped_count, open_work.total)
        self.assertEqual(visit_completion.open_work(self.visit), open_work)  # orders untouched
