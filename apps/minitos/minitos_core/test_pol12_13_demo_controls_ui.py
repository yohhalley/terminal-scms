"""POL-12 / POL-13 UI (D-101): "Scenario & release controls" on the discharge list.

The bar is one ``{% include "_demo_controls.html" %}`` line; its behaviour
lives in ``static/discharge_demo_controls.js`` (Node tests next to it). These
tests pin the server-rendered part: permission gate, endpoints, CSRF, the
status hint, the planned count, and that the page stays form-free and makes no
external requests.
"""

import re
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from minitos_core.models import CarrierVisit, Location, Order
from minitos_core.scenarios import import_v1, reset_scenario, run_step

BAR_RE = re.compile(r'<section class="dc-bar".*?</section>', re.S)
TAG = 'minitos_core.templatetags.minitos_demo_controls_tags.terminal_capabilities'


class DischargeDemoControlsTests(TestCase):
    def setUp(self):
        reset_scenario('import_v1')
        self.location = Location.objects.get(name=import_v1.LOCATION_NAME)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME, location=self.location)
        self.user = User.objects.create_user(username='pol13-ui', password='test-password')
        self.client.force_login(self.user)
        self.url = reverse('vessel_visit_discharge_list', args=[self.location.pk, self.visit.pk])

    def page(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def bar(self, html):
        match = BAR_RE.search(html)
        self.assertIsNotNone(match, 'controls bar missing')
        return match.group(0)

    def planned(self):
        return Order.objects.filter(
            order_type=Order.MOVE_IN, container_number__ib_carrier=self.visit, status=Order.PLANNED,
        ).count()

    def test_manager_sees_both_buttons_with_endpoints_and_csrf(self):
        run_step('import_v1', 'visit-in-operation')
        bar = self.bar(self.page())
        release_all = reverse('vessel_visit_release_all', args=[self.location.pk, self.visit.pk])
        release_next = reverse('vessel_visit_release_next', args=[self.location.pk, self.visit.pk])
        self.assertIn(f'data-dc-release-all-url="{release_all}"', bar)
        self.assertIn(f'data-dc-release-next-url="{release_next}"', bar)
        self.assertIn('name="csrfmiddlewaretoken"', bar)
        self.assertIn('Run scenario (Release all)', bar)
        self.assertIn('Release next', bar)
        self.assertIn('Scenario &amp; release controls', bar)
        self.assertIn('aria-live="polite"', bar)

    def test_buttons_start_disabled_and_noscript_explains_why(self):
        bar = self.bar(self.page())
        self.assertRegex(bar, r'data-dc-action="release-all"[^>]*disabled')
        self.assertRegex(bar, r'data-dc-action="release-next"[^>]*disabled')
        self.assertIn('<noscript>', bar)
        self.assertIn('need JavaScript', bar)

    def set_status(self, status):
        # Status set directly: these tests pin what the bar renders for each status, not the transitions.
        CarrierVisit.objects.filter(pk=self.visit.pk).update(status=status)
        self.visit.refresh_from_db()

    def buttons(self, bar):
        return re.findall(r'<button[^>]*data-dc-action="release-(?:all|next)"[^>]*>', bar)

    def hint(self, bar):
        match = re.search(r'<p class="dc-hint" data-dc-role="status-hint"([^>]*)>(.*?)</p>', bar, re.S)
        self.assertIsNotNone(match, 'status hint missing')
        return match.group(1), match.group(2)

    def test_d131_before_in_operation_the_tooltips_are_the_normal_ones_and_the_hint_explains_early_release(self):
        # D-131 Q2 C: Created, Announced and Arrived can release; OES holds dispatch until In Operation.
        # The server-rendered buttons are disabled until the script enables them (see noscript test).
        for status in (CarrierVisit.PLANNED, CarrierVisit.ANNOUNCED, CarrierVisit.ARRIVED):
            with self.subTest(status=status):
                self.set_status(status)
                bar = self.bar(self.page())
                label = self.visit.get_status_display()
                buttons = self.buttons(bar)
                self.assertEqual(len(buttons), 2)
                self.assertIn('title="Release every planned work instruction of this visit (all or nothing)"', buttons[0])
                self.assertIn('title="Internal testing: release only the next planned work instruction"', buttons[1])
                self.assertNotIn('Closed visits', bar)
                attrs, text = self.hint(bar)
                self.assertNotIn('hidden', attrs)
                self.assertEqual(
                    text,
                    f'Visit is {label}. Work instructions can be released before the visit is In Operation; '
                    'OES holds dispatch until the visit is In Operation.',
                )
                self.assertIn(f'data-dc-visit-status="{status}"', bar)
                self.assertIn(f'data-dc-visit-status-label="{label}"', bar)

    def test_d131_closed_visits_explain_in_tooltips_and_hint_that_they_cannot_release(self):
        for status in (CarrierVisit.COMPLETE, CarrierVisit.DEPARTED):
            with self.subTest(status=status):
                self.set_status(status)
                bar = self.bar(self.page())
                label = self.visit.get_status_display()
                reason = f'Visit is {label}. Closed visits cannot release work instructions.'
                buttons = self.buttons(bar)
                self.assertEqual(len(buttons), 2)
                for button in buttons:
                    self.assertIn(f'title="{reason}"', button)
                    self.assertIn('disabled', button)
                attrs, text = self.hint(bar)
                self.assertNotIn('hidden', attrs)
                self.assertEqual(text, reason)
                self.assertIn(f'data-dc-visit-status="{status}"', bar)

    def test_d131_complete_is_shown_with_the_discharge_list_label(self):
        # The discharge list facts line shows Complete as "Work complete" (Yael's Q4 A); the bar matches it.
        self.set_status(CarrierVisit.COMPLETE)
        bar = self.bar(self.page())
        self.assertIn('data-dc-visit-status-label="Work complete"', bar)
        self.assertIn('Visit is Work complete. Closed visits cannot release work instructions.', bar)

    def test_g18_in_operation_keeps_the_normal_tooltips(self):
        run_step('import_v1', 'visit-in-operation')
        bar = self.bar(self.page())
        self.assertNotIn('Closed visits', bar)
        self.assertIn('title="Release every planned work instruction of this visit (all or nothing)"', bar)
        self.assertIn('title="Internal testing: release only the next planned work instruction"', bar)
        self.assertIn('data-dc-title="Release every planned work instruction of this visit (all or nothing)"', bar)
        self.assertIn('data-dc-visit-status="InOperation"', bar)

    def test_d131_controls_copy_says_work_instructions_not_discharge_orders(self):
        for status in (CarrierVisit.ARRIVED, CarrierVisit.IN_OPERATION, CarrierVisit.COMPLETE, CarrierVisit.DEPARTED):
            with self.subTest(status=status):
                self.set_status(status)
                self.assertNotIn('discharge order', self.bar(self.page()).lower())

    def test_planned_count_is_shown(self):
        run_step('import_v1', 'visit-in-operation')
        count = self.planned()
        self.assertGreater(count, 0)
        bar = self.bar(self.page())
        self.assertIn(f'<b data-dc-role="remaining">{count}</b>', bar)

    def test_status_hint_hidden_only_in_operation(self):
        # D-131: before In Operation the hint explains early release; for a closed visit it says why the buttons are off.
        self.assertNotEqual(self.visit.status, CarrierVisit.IN_OPERATION)
        attrs, _ = self.hint(self.bar(self.page()))
        self.assertNotIn('hidden', attrs)
        run_step('import_v1', 'visit-in-operation')
        # The hint stays in the DOM so the script can show it again after a live status flip, but it is hidden.
        attrs, _ = self.hint(self.bar(self.page()))
        self.assertIn('hidden', attrs)

    def test_hidden_without_manage_capability(self):
        capabilities = {'can_view_terminal': True, 'can_edit_terminal': False, 'can_manage_berth_plan': False}
        with mock.patch(TAG, return_value=capabilities), \
                mock.patch('minitos_core.views.terminal_capabilities', return_value=capabilities):
            html = self.page()
        self.assertNotIn('dc-bar', html)
        self.assertNotIn('discharge_demo_controls.js', html)
        self.assertNotIn('release-all.json', html)

    def test_read_only_wording_only_without_manage_capability(self):
        # QA M-1: the page has release buttons for managers, so it must not call itself read-only.
        html = self.page()
        self.assertIn('dc-bar', html)
        self.assertNotIn('· read-only', html)
        self.assertNotIn('stays read-only', html)
        capabilities = {'can_view_terminal': True, 'can_edit_terminal': False, 'can_manage_berth_plan': False}
        with mock.patch(TAG, return_value=capabilities), \
                mock.patch('minitos_core.views.terminal_capabilities', return_value=capabilities):
            viewer_html = self.page()
        self.assertIn('· read-only', viewer_html)

    def test_script_is_same_origin_static(self):
        html = self.page()
        self.assertRegex(html, r'<script src="/static/discharge_demo_controls\.js\?v=[\w-]+" defer></script>')
        self.assertNotRegex(self.bar(html), r'(src|href)="(https?:)?//')

    def test_script_cache_bust_is_pinned(self):
        # m-2: this exact query string is what makes a browser that cached the previous JS pick up the change.
        self.assertIn('discharge_demo_controls.js?v=20261221-1', self.page())

    def test_page_stays_form_free(self):
        self.assertNotIn('<form', self.page())

    def test_include_is_one_line(self):
        template = (Path(__file__).resolve().parent / 'templates' / 'vessel_visit_discharge_list.html').read_text(encoding='utf-8')
        self.assertEqual(template.count('{% include "_demo_controls.html" %}'), 1)

    def test_script_has_no_external_urls(self):
        source = (Path(__file__).resolve().parent / 'static' / 'discharge_demo_controls.js').read_text(encoding='utf-8')
        self.assertNotIn('http://', source)
        self.assertNotIn('https://', source)
