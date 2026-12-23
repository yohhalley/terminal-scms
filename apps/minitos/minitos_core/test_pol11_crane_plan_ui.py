"""POL-11 FE (D-098): the "Crane plan & work queues" section of the discharge list.

SME copy (Rabbid, review of PR #95): Discharge / Load, one word "Done", a
Remaining count, "Quay crane (QC)". The page is complete without JavaScript;
``static/crane_plan_live.js`` redraws the same markup (``static/crane_plan.test.js``
checks it against the same golden file as ``test_server_markup_is_the_golden_html``).
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from django.db import connection
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from minitos_core import crane_plan_ui, demo_display
from minitos_core.models import Location, Order
from minitos_core.test_crane_plan import CranePlanTestCase

FIXTURES = Path(__file__).resolve().parent / 'test_fixtures' / 'crane_plan'
STATIC = Path(__file__).resolve().parent / 'static'


def fixture_plan():
    return json.loads((FIXTURES / 'plan.json').read_text())


def madrid():
    return Location(name='Fixture', timezone='Europe/Madrid')


def section_of(html):
    match = re.search(r'<section class="crane-plan".*?</section>', html, re.S)
    assert match, 'no crane plan section in the page'
    return match.group(0)


class WordsTests(CranePlanTestCase):
    def test_move_types(self):
        self.assertEqual(crane_plan_ui.order_type_label(Order.MOVE_IN), 'Discharge')
        self.assertEqual(crane_plan_ui.order_type_label(Order.MOVE_OUT), 'Load')
        self.assertEqual(crane_plan_ui.order_type_label(Order.HOUSEKEEPING), 'Housekeeping')
        self.assertEqual(crane_plan_ui.order_type_label(Order.SHIFT), 'Shift')
        self.assertEqual(crane_plan_ui.order_type_label('XX'), 'Other move (XX)')
        self.assertEqual(crane_plan_ui.order_type_label(None), '-')
        self.assertEqual(crane_plan_ui.order_type_label(''), '-')

    def test_no_move_in_or_move_out_copy_anywhere_in_the_ui_words(self):
        words = json.dumps(crane_plan_ui.ui_config(madrid()))
        self.assertNotIn('Move In', words)
        self.assertNotIn('Move Out', words)

    def test_every_order_type_and_status_has_ui_copy(self):
        for code, _label in Order.ORDER_TYPES:
            self.assertIn(code, crane_plan_ui.ORDER_TYPE_LABELS)
        for status, _label in Order.STATUS_CHOICES:
            self.assertIn(status, crane_plan_ui.STATUS_LABELS)

    def test_one_word_for_finished(self):
        self.assertEqual(crane_plan_ui.status_label(Order.COMPLETE, 'Complete'), 'Done')
        self.assertEqual(crane_plan_ui.status_label('done'), 'Done')
        self.assertEqual(crane_plan_ui.COUNT_LABELS['done'], 'Done')
        self.assertNotIn('Complete', set(crane_plan_ui.STATUS_LABELS.values()) | set(crane_plan_ui.COUNT_LABELS.values()))

    def test_unknown_status_uses_the_display_text(self):
        self.assertEqual(crane_plan_ui.status_label('parked', 'Parked'), 'Parked')
        self.assertEqual(crane_plan_ui.status_label('parked'), 'parked')
        self.assertEqual(crane_plan_ui.status_label(None), '-')

    def test_remaining_is_planned_released_and_in_progress(self):
        items = crane_plan_ui.count_items({
            'planned': 2, 'released': 1, 'in_progress': 3, 'done': 4,
            'draft': 0, 'failed': 0, 'cancelled': 0, 'total': 10,
        })
        self.assertEqual(
            [(item['key'], item['value']) for item in items],
            [('planned', 2), ('released', 1), ('in_progress', 3), ('done', 4), ('remaining', 6), ('total', 10)],
        )

    def test_draft_failed_and_cancelled_show_only_when_non_zero(self):
        base = {'planned': 0, 'released': 0, 'in_progress': 0, 'done': 0, 'draft': 0, 'failed': 0, 'cancelled': 0, 'total': 0}
        self.assertEqual(len(crane_plan_ui.count_items(base)), 6)
        items = crane_plan_ui.count_items(dict(base, draft=1, cancelled=2, total=3))
        self.assertEqual([item['key'] for item in items][6:], ['draft', 'cancelled'])
        self.assertEqual(next(item for item in items if item['key'] == 'remaining')['value'], 0)

    def test_crane_column_label(self):
        self.assertEqual(crane_plan_ui.CRANE_COLUMN_LABEL, 'Quay crane (QC)')


class TimeTests(CranePlanTestCase):
    def test_local_time_with_offset_winter_and_summer(self):
        self.assertEqual(crane_plan_ui.local_time('2026-12-02T09:15:00+00:00', madrid()), ('2026-12-02 10:15', 'UTC+01:00'))
        self.assertEqual(crane_plan_ui.local_time('2026-07-02T09:15:00+00:00', madrid()), ('2026-07-02 11:15', 'UTC+02:00'))

    def test_utc_terminal_and_unknown_zone(self):
        utc = Location(name='U', timezone='UTC')
        self.assertEqual(crane_plan_ui.local_time('2026-12-02T09:15:00+00:00', utc), ('2026-12-02 09:15', 'UTC+00:00'))
        odd = Location(name='U', timezone='Not/AZone')
        self.assertEqual(crane_plan_ui.local_time('2026-12-02T09:15:00+00:00', odd), ('2026-12-02 09:15', 'UTC+00:00'))

    def test_half_hour_and_negative_offsets(self):
        self.assertEqual(
            crane_plan_ui.local_time('2026-12-02T09:15:00+00:00', Location(name='I', timezone='Asia/Kolkata')),
            ('2026-12-02 14:45', 'UTC+05:30'),
        )
        self.assertEqual(
            crane_plan_ui.local_time('2026-12-02T09:15:00+00:00', Location(name='B', timezone='America/Sao_Paulo')),
            ('2026-12-02 06:15', 'UTC-03:00'),
        )

    def test_empty_is_a_dash_with_no_zone(self):
        self.assertEqual(crane_plan_ui.local_time(None, madrid()), ('-', ''))
        self.assertEqual(crane_plan_ui.local_time('', madrid()), ('-', ''))
        self.assertEqual(crane_plan_ui.local_time('not a time', madrid()), ('not a time', ''))

    def test_server_stamp(self):
        now = datetime(2026, 12, 2, 8, 41, 7, tzinfo=UTC)
        self.assertEqual(crane_plan_ui.server_stamp(madrid(), now), ('09:41:07', 'Europe/Madrid (UTC+01:00)'))
        self.assertEqual(crane_plan_ui.server_stamp(Location(name='U', timezone='UTC'), now), ('08:41:07', 'UTC+00:00'))


class GoldenTests(CranePlanTestCase):
    def test_server_markup_is_the_golden_html(self):
        html = render_to_string('_crane_plan_body.html', {
            'view': crane_plan_ui.build_view(fixture_plan(), madrid()),
            'crane_column_label': crane_plan_ui.CRANE_COLUMN_LABEL,
            'unassigned_crane_label': crane_plan_ui.UNASSIGNED_CRANE_LABEL,
        })
        self.assertEqual(html.strip(), (FIXTURES / 'body.golden.html').read_text().strip())

    def test_ui_config_is_the_fixture_config_the_js_tests_use(self):
        expected = json.loads((FIXTURES / 'config.json').read_text())
        self.assertEqual(json.loads(json.dumps(crane_plan_ui.ui_config(madrid()))), expected)

    def test_the_golden_html_has_the_sme_copy(self):
        golden = (FIXTURES / 'body.golden.html').read_text()
        self.assertIn('Quay crane (QC)', golden)
        self.assertIn('>Discharge<', golden)
        self.assertIn('>Load<', golden)
        self.assertIn('cp-pill-complete">Done<', golden)
        self.assertIn('data-count="remaining"', golden)
        self.assertNotIn('Move In', golden)
        self.assertNotIn('Move Out', golden)
        self.assertNotIn('Complete<', golden)


class DischargeListPageTests(CranePlanTestCase):
    def setUp(self):
        super().setUp()
        self.location.timezone = 'Europe/Madrid'
        self.location.save()

    def page(self, visit=None):
        url = reverse('vessel_visit_discharge_list', args=[self.location.pk, (visit or self.visit).pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_table_has_queue_and_quay_crane_columns(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        box = self.make_container()
        self.make_job(queue, container_visit=box)
        html = self.page()
        self.assertIn('data-field="queue-header">Queue</th>', html)
        self.assertIn('data-field="crane-header">Quay crane (QC)</th>', html)
        row = re.search(r'<tr data-container-visit="%d"[^>]*>.*?</tr>' % box.pk, html, re.S).group(0)
        self.assertIn('data-field="queue">A-QC01<', row)
        self.assertIn('data-field="crane">QC01<', row)

    def test_a_row_without_a_queue_shows_dashes(self):
        box = self.make_container()
        html = self.page()
        row = re.search(r'<tr data-container-visit="%d"[^>]*>.*?</tr>' % box.pk, html, re.S).group(0)
        self.assertIn('data-field="queue">-<', row)
        self.assertIn('data-field="crane">-<', row)

    def test_empty_discharge_list_colspan_covers_the_new_columns(self):
        html = self.page()
        self.assertIn('<td colspan="10" class="empty">', html)

    def test_discharge_order_column_says_done_not_complete(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        box = self.make_container()
        self.make_job(queue, container_visit=box, status=Order.COMPLETE)
        html = self.page()
        row = re.search(r'<tr data-container-visit="%d"[^>]*>.*?</tr>' % box.pk, html, re.S).group(0)
        self.assertIn('data-field="order-status">Done<', row)
        self.assertNotIn('data-field="order-status">Complete<', html)

    def test_section_loads_assets_and_embeds_config_and_data_for_the_script(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_job(queue)
        html = self.page()
        self.assertIn('crane_plan.css', html)
        self.assertIn('crane_plan_live.js', html)
        section = section_of(html)
        self.assertIn('data-cp-url="%s"' % reverse('vessel_visit_crane_plan_json', args=[self.location.pk, self.visit.pk]), section)
        self.assertIn('id="crane-plan-config"', section)
        data = json.loads(re.search(r'<script id="crane-plan-data" type="application/json">(.*?)</script>', section, re.S).group(1))
        self.assertEqual(data['job_counts']['total'], 1)
        config = json.loads(re.search(r'<script id="crane-plan-config" type="application/json">(.*?)</script>', section, re.S).group(1))
        self.assertEqual(config['timezone'], 'Europe/Madrid')
        self.assertEqual(config['status_labels']['complete'], 'Done')

    def test_section_is_server_rendered_without_javascript(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit, description='QC01 discharge V-A')
        box = self.make_container()
        self.make_slot(box, '0330682')
        self.make_job(queue, container_visit=box, status=Order.PLANNED)
        html = self.page()
        section = section_of(html)
        self.assertIn('Crane plan &amp; work queues', section)
        self.assertIn('<span class="cp-crane-label">Quay crane (QC)</span><span class="cp-crane-name mono">QC01</span>', section)
        self.assertIn('A-QC01', section)
        self.assertIn('QC01 discharge V-A', section)
        self.assertIn('cp-badge-active', section)
        self.assertIn('data-cp-field="container">%s<' % box.container_number.container_number, section)
        self.assertIn('data-cp-field="move">Discharge<', section)
        self.assertIn('data-cp-field="slot">330682<', section)
        self.assertIn('Live refresh needs JavaScript', section)
        self.assertRegex(section, r'Updated \d\d:\d\d:\d\d Europe/Madrid \(UTC\+0[12]:00\)')

    def test_load_and_discharge_done_pills_remaining_and_zone_on_times(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        done = self.make_job(
            queue, status=Order.COMPLETE, priority=10,
            released_at=datetime(2026, 12, 2, 9, 15, tzinfo=UTC), completed_at=datetime(2026, 12, 2, 9, 55, tzinfo=UTC),
        )
        Order.objects.filter(pk=done.pk).update(order_type=Order.MOVE_OUT)
        self.make_job(queue, status=Order.RELEASED, priority=20, released_at=datetime(2026, 7, 2, 9, 15, tzinfo=UTC))
        self.make_job(queue, status=Order.PLANNED, priority=30)
        section = section_of(self.page())
        self.assertIn('data-cp-field="move">Load<', section)
        self.assertIn('data-cp-field="move">Discharge<', section)
        self.assertNotIn('Move In', section)
        self.assertNotIn('Move Out', section)
        self.assertIn('cp-pill-complete">Done<', section)
        self.assertNotIn('>Complete<', section)
        self.assertRegex(section, r'cp-chip-remaining" data-count="remaining"><span class="cp-chip-label">Remaining</span><span class="cp-chip-value">2<')
        self.assertIn('data-cp-field="released">2026-12-02 10:15<span class="zone">UTC+01:00</span>', section)
        self.assertIn('data-cp-field="completed">2026-12-02 10:55<span class="zone">UTC+01:00</span>', section)
        self.assertIn('data-cp-field="released">2026-07-02 11:15<span class="zone">UTC+02:00</span>', section)
        # No time: a dash and no zone.
        self.assertRegex(section, r'data-cp-field="released">-</td>')
        self.assertRegex(section, r'data-cp-field="completed">-</td>')

    def test_draft_failed_cancelled_chips_only_when_non_zero(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_job(queue, status=Order.PLANNED)
        section = section_of(self.page())
        for key in ('draft', 'failed', 'cancelled'):
            self.assertNotIn('data-count="%s"' % key, section)
        self.make_job(queue, status=Order.FAILED)
        self.make_job(queue, status=Order.DRAFT)
        section = section_of(self.page())
        self.assertIn('data-count="failed"', section)
        self.assertIn('data-count="draft"', section)
        self.assertNotIn('data-count="cancelled"', section)
        self.assertIn('cp-pill-failed">Failed<', section)

    def test_empty_states(self):
        section = section_of(self.page())
        self.assertIn('data-cp="no-queues">No work queues are linked to this vessel visit yet.', section)
        self.assertIn('data-count="remaining"', section)
        self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        section = section_of(self.page())
        self.assertIn('data-cp="no-jobs">No jobs in this queue yet.', section)
        self.assertNotIn('data-cp="no-queues"', section)

    def test_inactive_queue_and_unassigned_crane(self):
        self.make_queue('A-LOOSE', visit=self.visit, is_active=False)
        section = section_of(self.page())
        self.assertIn('<span class="cp-crane-name">Unassigned crane</span>', section)
        self.assertIn('cp-badge-inactive" data-cp="queue-active">Inactive<', section)
        self.assertNotIn('Quay crane (QC)</span><span class="cp-crane-name mono">None', section)

    def test_two_cranes_in_crane_order_each_with_its_counts(self):
        self.make_job(self.make_queue('B-QC02', crane=self.qc2, visit=self.visit))
        self.make_job(self.make_queue('A-QC01', crane=self.qc1, visit=self.visit), status=Order.COMPLETE)
        section = section_of(self.page())
        self.assertLess(section.index('>QC01<'), section.index('>QC02<'))
        self.assertEqual(section.count('data-cp="crane" '), 2)
        self.assertEqual(section.count('data-cp="queue" '), 2)

    def test_other_visits_queues_are_not_shown(self):
        self.make_job(self.make_queue('B-OTHER', crane=self.qc2, visit=self.other_visit))
        self.assertNotIn('B-OTHER', section_of(self.page()))

    def test_names_are_escaped(self):
        self.make_queue('<i>q</i>', crane=self.qc1, visit=self.visit, description='<script>x</script>')
        section = section_of(self.page())
        self.assertNotIn('<i>q</i>', section)
        self.assertNotIn('<script>x', section)
        self.assertIn('&lt;i&gt;q&lt;/i&gt;', section)

    def test_missing_values_use_the_demo_dash(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_job(queue)
        section = section_of(self.page())
        self.assertIn('data-cp-field="from">%s<' % demo_display.MISSING_VALUE, section)
        self.assertIn('data-cp-field="che">%s<' % demo_display.MISSING_VALUE, section)

    def test_page_markup_matches_what_the_script_draws_for_the_same_plan(self):
        # The live script redraws data-cp-body from the JSON: both start from the same dict.
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_job(queue)
        html = self.page()
        data = json.loads(re.search(r'<script id="crane-plan-data" type="application/json">(.*?)</script>', html, re.S).group(1))
        self.assertEqual(data, self.client.get(
            reverse('vessel_visit_crane_plan_json', args=[self.location.pk, self.visit.pk]) + '?page_size=20').json())

    def test_query_count_stays_flat_with_more_jobs(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_job(queue)
        self.page()
        with CaptureQueriesContext(connection) as one:
            self.page()
        for _ in range(6):
            self.make_job(queue)
        with self.assertNumQueries(len(one.captured_queries)):
            self.page()

    def test_login_and_permissions_are_unchanged(self):
        self.client.logout()
        url = reverse('vessel_visit_discharge_list', args=[self.location.pk, self.visit.pk])
        self.assertEqual(self.client.get(url).status_code, 302)


class StaticAssetTests(CranePlanTestCase):
    def test_script_has_no_dependencies_or_external_urls(self):
        source = (STATIC / 'crane_plan_live.js').read_text()
        self.assertNotRegex(source, r'https?://')
        self.assertNotIn('import ', source)
        self.assertNotIn('require(', source)

    def test_stamp_is_not_a_noisy_live_region(self):
        section = section_of(self.client.get(
            reverse('vessel_visit_discharge_list', args=[self.location.pk, self.visit.pk])).content.decode())
        self.assertIn('data-cp-status aria-live="off"', section)
        self.assertIn('data-cp-lost role="alert"></div>', section)

    def test_css_and_script_are_served_by_staticfiles(self):
        from django.contrib.staticfiles import finders
        self.assertTrue(finders.find('crane_plan.css'))
        self.assertTrue(finders.find('crane_plan_live.js'))
