"""Plan 1 follow-up: per-queue pagination of the MiniTOS Crane plan & work queues section.

Covers:
- default 20 moves/page per work queue on the discharge list page and paginated crane-plan.json;
- independent per-queue page navigation via ``qp=<queue_id>:<page>,...``;
- graceful clamping of out-of-range / invalid page numbers and shrinking queues;
- backwards compatibility of unparameterized ``get_vessel_visit_crane_plan(visit)`` and ``crane-plan.json``;
- 3,000+ move scale with flat query count and single-page JSON serialization;
- read-only guarantee (no ``<form>`` elements).
"""

import json
import re

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from minitos_core.models import Order
from minitos_core.services import crane_plan
from minitos_core.test_crane_plan import CranePlanTestCase, plan_url


class CranePlanPaginationTests(CranePlanTestCase):
    def setUp(self):
        super().setUp()
        self.location.timezone = 'Europe/Madrid'
        self.location.save()

    def list_url(self, query=""):
        return reverse('vessel_visit_discharge_list', args=[self.location.pk, self.visit.pk]) + query

    def make_bulk_jobs(self, queue, count, status=Order.PLANNED):
        Order.objects.bulk_create([
            Order(
                order_type=Order.MOVE_IN,
                status=status,
                work_queue=queue,
                priority=idx * 10,
            )
            for idx in range(1, count + 1)
        ])

    def test_discharge_list_paginates_each_queue_at_20_moves_by_default(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_bulk_jobs(queue, 45)
        response = self.client.get(self.list_url())
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertNotIn('<form', html)
        self.assertIn('data-cp-page-size="20"', html)
        self.assertIn('Showing 1\u201320 of 45 moves \u00b7 Page 1 of 3', html)
        self.assertEqual(html.count('data-cp="job"'), 20)
        self.assertIn(f'data-cp-pager data-queue-id="{queue.pk}" data-cp-page="1" data-cp-pages="3"', html)
        self.assertIn('data-cp-page-btn="prev"', html)
        self.assertIn('data-cp-page-btn="next"', html)
        self.assertIn('data-cp-page-select', html)

    def test_discharge_list_qp_query_param_pages_each_queue_independently(self):
        q1 = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        q2 = self.make_queue('A-QC02', crane=self.qc2, visit=self.visit)
        self.make_bulk_jobs(q1, 45)
        self.make_bulk_jobs(q2, 65)
        response = self.client.get(self.list_url(f"?qp={q1.pk}:2,{q2.pk}:4"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('Showing 21\u201340 of 45 moves \u00b7 Page 2 of 3', html)
        self.assertIn('Showing 61\u201365 of 65 moves \u00b7 Page 4 of 4', html)
        data = json.loads(re.search(r'<script id="crane-plan-data" type="application/json">(.*?)</script>', html, re.S).group(1))
        by_id = {q['id']: q for c in data['cranes'] for q in c['queues']}
        self.assertEqual([j['sequence'] for j in by_id[q1.pk]['jobs']], list(range(21, 41)))
        self.assertEqual([j['sequence'] for j in by_id[q2.pk]['jobs']], list(range(61, 66)))

    def test_crane_plan_json_backwards_compatible_unpaged_without_params(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_bulk_jobs(queue, 25)
        unpaged = self.client.get(plan_url(self.location, self.visit)).json()
        q_data = unpaged['cranes'][0]['queues'][0]
        self.assertEqual(len(q_data['jobs']), 25)
        self.assertNotIn('pagination', q_data)

    def test_crane_plan_json_paginated_page_size_and_qp(self):
        q1 = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        q2 = self.make_queue('A-QC02', crane=self.qc2, visit=self.visit)
        self.make_bulk_jobs(q1, 45)
        self.make_bulk_jobs(q2, 25)
        body = self.client.get(plan_url(self.location, self.visit) + f"?page_size=20&qp={q1.pk}:3,{q2.pk}:2").json()
        by_id = {q['id']: q for c in body['cranes'] for q in c['queues']}
        self.assertEqual(by_id[q1.pk]['pagination'], {
            'page': 3, 'page_size': 20, 'total_jobs': 45, 'total_pages': 3, 'start': 41, 'end': 45, 'active_page': 1,
        })
        self.assertEqual([j['sequence'] for j in by_id[q1.pk]['jobs']], [41, 42, 43, 44, 45])
        self.assertEqual(by_id[q2.pk]['pagination'], {
            'page': 2, 'page_size': 20, 'total_jobs': 25, 'total_pages': 2, 'start': 21, 'end': 25, 'active_page': 1,
        })
        self.assertEqual([j['sequence'] for j in by_id[q2.pk]['jobs']], [21, 22, 23, 24, 25])
        # Overall visit and queue counts remain full totals, not sliced page counts.
        self.assertEqual(body['job_counts']['total'], 70)
        self.assertEqual(by_id[q1.pk]['job_counts']['total'], 45)

    def test_crane_plan_json_clamps_out_of_range_and_invalid_pages(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_bulk_jobs(queue, 30)
        # Page past the end clamps to last page (2).
        high = self.client.get(plan_url(self.location, self.visit) + f"?page_size=20&qp={queue.pk}:999").json()
        self.assertEqual(high['cranes'][0]['queues'][0]['pagination']['page'], 2)
        self.assertEqual(len(high['cranes'][0]['queues'][0]['jobs']), 10)
        # Non-positive / malformed page falls back to page 1.
        for bad in (f"{queue.pk}:0", f"{queue.pk}:-3", f"{queue.pk}:abc", "bad", ""):
            resp = self.client.get(plan_url(self.location, self.visit) + f"?page_size=20&qp={bad}").json()
            self.assertEqual(resp['cranes'][0]['queues'][0]['pagination']['page'], 1, bad)
            self.assertEqual(len(resp['cranes'][0]['queues'][0]['jobs']), 20, bad)
        # Invalid page_size falls back to 20; oversized clamps to MAX_PAGE_SIZE.
        self.assertEqual(crane_plan.parse_page_size("abc"), crane_plan.DEFAULT_PAGE_SIZE)
        self.assertEqual(crane_plan.parse_page_size("0"), crane_plan.DEFAULT_PAGE_SIZE)
        self.assertEqual(crane_plan.parse_page_size("9999"), crane_plan.MAX_PAGE_SIZE)

    def test_crane_plan_json_clamps_when_queue_shrinks(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_bulk_jobs(queue, 45)
        p3 = self.client.get(plan_url(self.location, self.visit) + f"?page_size=20&qp={queue.pk}:3").json()
        self.assertEqual(p3['cranes'][0]['queues'][0]['pagination']['page'], 3)
        # Shrink queue to 15 moves -> page 3 clamps cleanly to page 1.
        drop_ids = list(Order.objects.filter(work_queue=queue).values_list("pk", flat=True)[15:])
        Order.objects.filter(pk__in=drop_ids).delete()
        shrunk = self.client.get(plan_url(self.location, self.visit) + f"?page_size=20&qp={queue.pk}:3").json()
        self.assertEqual(shrunk['cranes'][0]['queues'][0]['pagination'], {
            'page': 1, 'page_size': 20, 'total_jobs': 15, 'total_pages': 1, 'start': 1, 'end': 15, 'active_page': 1,
        })
        self.assertEqual(len(shrunk['cranes'][0]['queues'][0]['jobs']), 15)

    def test_crane_plan_pagination_scales_to_3000_plus_moves_with_flat_queries(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_bulk_jobs(queue, 1)
        with CaptureQueriesContext(connection) as one:
            crane_plan.get_vessel_visit_crane_plan(self.visit, page_size=20)
        self.make_bulk_jobs(queue, 3004)
        with self.assertNumQueries(len(one.captured_queries)):
            plan_p1 = crane_plan.get_vessel_visit_crane_plan(self.visit, page_size=20)
        q_p1 = plan_p1['cranes'][0]['queues'][0]
        self.assertEqual(q_p1['pagination'], {
            'page': 1, 'page_size': 20, 'total_jobs': 3005, 'total_pages': 151, 'start': 1, 'end': 20, 'active_page': 1,
        })
        self.assertEqual(len(q_p1['jobs']), 20)
        with self.assertNumQueries(len(one.captured_queries)):
            plan_last = crane_plan.get_vessel_visit_crane_plan(
                self.visit, page_size=20, queue_pages={queue.pk: 151},
            )
        q_last = plan_last['cranes'][0]['queues'][0]
        self.assertEqual(q_last['pagination'], {
            'page': 151, 'page_size': 20, 'total_jobs': 3005, 'total_pages': 151, 'start': 3001, 'end': 3005, 'active_page': 1,
        })
        self.assertEqual([j['sequence'] for j in q_last['jobs']], [3001, 3002, 3003, 3004, 3005])
        # JSON endpoint also returns only the sliced page.
        resp = self.client.get(plan_url(self.location, self.visit) + f"?page_size=20&qp={queue.pk}:151").json()
        self.assertEqual(len(resp['cranes'][0]['queues'][0]['jobs']), 5)

    def test_paginated_server_markup_matches_js_render_body(self):
        import shutil
        import subprocess
        from pathlib import Path
        from django.template.loader import render_to_string
        from minitos_core import crane_plan_ui
        from minitos_core.models import Location

        node = shutil.which('node')
        if not node:
            self.skipTest('node not available')
        fixtures = Path(__file__).resolve().parent / 'test_fixtures' / 'crane_plan'
        plan = json.loads((fixtures / 'plan.json').read_text())
        plan['cranes'][0]['queues'][0]['pagination'] = {
            'page': 2, 'page_size': 20, 'total_jobs': 45, 'total_pages': 3, 'start': 21, 'end': 40,
            'active_page': 3,
        }
        plan['cranes'][2]['queues'][0]['pagination'] = {
            'page': 1, 'page_size': 20, 'total_jobs': 1, 'total_pages': 1, 'start': 1, 'end': 1,
        }
        loc = Location(name='Fixture', timezone='Europe/Madrid')
        py_html = render_to_string('_crane_plan_body.html', {
            'view': crane_plan_ui.build_view(plan, loc),
            'crane_column_label': crane_plan_ui.CRANE_COLUMN_LABEL,
            'unassigned_crane_label': crane_plan_ui.UNASSIGNED_CRANE_LABEL,
        }).strip()
        js_path = Path(__file__).resolve().parent / 'static' / 'crane_plan_live.js'
        js_script = (
            'const fs = require("fs"); '
            'const live = require(process.argv[1]); '
            'const input = JSON.parse(fs.readFileSync(0, "utf8")); '
            'process.stdout.write(live.renderBody(input.plan, input.config));'
        )
        proc = subprocess.run(
            [node, '-e', js_script, str(js_path)],
            input=json.dumps({'plan': plan, 'config': crane_plan_ui.ui_config(loc)}),
            text=True, capture_output=True, check=True,
        )
        self.assertEqual(py_html, proc.stdout)


class CranePlanActivePageTests(CranePlanTestCase):
    """SME post-merge follow-up on PR #189: open each queue on its first not-completed move."""

    def setUp(self):
        super().setUp()
        self.location.timezone = 'Europe/Madrid'
        self.location.save()

    def list_url(self, query=""):
        return reverse('vessel_visit_discharge_list', args=[self.location.pk, self.visit.pk]) + query

    def make_bulk_jobs(self, queue, count, status=Order.PLANNED, start=1):
        Order.objects.bulk_create([
            Order(order_type=Order.MOVE_IN, status=status, work_queue=queue, priority=idx * 10)
            for idx in range(start, start + count)
        ])

    def queues(self, body):
        return {q['id']: q for c in body['cranes'] for q in c['queues']}

    def test_initial_load_opens_each_queue_on_its_first_not_completed_move(self):
        q1 = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        q2 = self.make_queue('A-QC02', crane=self.qc2, visit=self.visit)
        # q1: 30 done, then in progress / planned -> first not-completed move is #31 (page 2).
        self.make_bulk_jobs(q1, 30, Order.COMPLETE)
        self.make_bulk_jobs(q1, 1, Order.IN_PROGRESS, start=31)
        self.make_bulk_jobs(q1, 29, Order.PLANNED, start=32)
        # q2: cancelled / failed / draft first are not the active move; released #46 -> page 3.
        self.make_bulk_jobs(q2, 20, Order.COMPLETE)
        self.make_bulk_jobs(q2, 25, Order.CANCELLED, start=21)
        Order.objects.filter(work_queue=q2, priority=410).update(status=Order.FAILED)
        Order.objects.filter(work_queue=q2, priority=420).update(status=Order.DRAFT)
        self.make_bulk_jobs(q2, 15, Order.RELEASED, start=46)

        html = self.client.get(self.list_url()).content.decode()
        self.assertIn(f'data-cp-pager data-queue-id="{q1.pk}" data-cp-page="2" data-cp-pages="3"', html)
        self.assertIn('Showing 21–40 of 60 moves · Page 2 of 3', html)
        self.assertIn(f'data-cp-pager data-queue-id="{q2.pk}" data-cp-page="3" data-cp-pages="3"', html)
        # Already on the active page: no Jump to active button.
        self.assertNotIn('Jump to active', html)

        body = self.client.get(plan_url(self.location, self.visit) + "?page_size=20").json()
        by_id = self.queues(body)
        self.assertEqual(by_id[q1.pk]['pagination']['page'], 2)
        self.assertEqual(by_id[q1.pk]['pagination']['active_page'], 2)
        self.assertEqual(by_id[q2.pk]['pagination']['page'], 3)
        self.assertEqual(by_id[q2.pk]['pagination']['active_page'], 3)

        # Explicit qp wins, including an explicit page 1 (the live poll pins the browsed page).
        pinned = self.client.get(plan_url(self.location, self.visit) + f"?page_size=20&qp={q1.pk}:1,{q2.pk}:1").json()
        by_id = self.queues(pinned)
        self.assertEqual(by_id[q1.pk]['pagination']['page'], 1)
        self.assertEqual(by_id[q2.pk]['pagination']['page'], 1)
        html = self.client.get(self.list_url(f"?qp={q1.pk}:1")).content.decode()
        self.assertIn(f'data-cp-pager data-queue-id="{q1.pk}" data-cp-page="1" data-cp-pages="3"', html)
        self.assertIn(
            f'<button type="button" class="cp-page-btn cp-jump-active" data-cp-page-btn="jump" '
            f'data-queue-id="{q1.pk}" data-target-page="2" data-cp-active-page="2">Jump to active (p. 2)</button>',
            html,
        )
        self.assertNotIn('<form', html)
        # qp alone (no page_size) is paginated too, and q2 without qp opens on its active page.
        only_qp = self.client.get(plan_url(self.location, self.visit) + f"?qp={q1.pk}:1").json()
        by_id = self.queues(only_qp)
        self.assertEqual(by_id[q1.pk]['pagination']['page'], 1)
        self.assertEqual(by_id[q2.pk]['pagination']['page'], 3)

    def test_all_done_queue_has_no_active_page_and_opens_on_page_1(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_bulk_jobs(queue, 45, Order.COMPLETE)
        body = self.client.get(plan_url(self.location, self.visit) + "?page_size=20").json()
        pagination = body['cranes'][0]['queues'][0]['pagination']
        self.assertEqual(pagination['page'], 1)
        self.assertIsNone(pagination['active_page'])
        html = self.client.get(self.list_url("?qp=%d:3" % queue.pk)).content.decode()
        self.assertIn('Page 3 of 3', html)
        self.assertNotIn('Jump to active', html)

    def test_unpaged_crane_plan_json_stays_backwards_compatible(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        self.make_bulk_jobs(queue, 30, Order.COMPLETE)
        self.make_bulk_jobs(queue, 15, Order.PLANNED, start=31)
        body = self.client.get(plan_url(self.location, self.visit)).json()
        q_data = body['cranes'][0]['queues'][0]
        self.assertEqual(len(q_data['jobs']), 45)
        self.assertNotIn('pagination', q_data)
        self.assertEqual(body, crane_plan.get_vessel_visit_crane_plan(self.visit))


class CranePlanOversizedDigitsTests(CranePlanTestCase):
    """QA PR #189 m-1 / m-2."""

    def setUp(self):
        super().setUp()
        self.location.timezone = 'Europe/Madrid'
        self.location.save()

    def list_url(self, query=""):
        return reverse('vessel_visit_discharge_list', args=[self.location.pk, self.visit.pk]) + query

    def test_5000_digit_params_never_raise_http_500(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        Order.objects.bulk_create([
            Order(order_type=Order.MOVE_IN, status=Order.PLANNED, work_queue=queue, priority=idx * 10)
            for idx in range(1, 46)
        ])
        huge = '9' * 5000
        base = plan_url(self.location, self.visit)
        for query in (
            f"?page_size={huge}",
            f"?page_size=20&qp={queue.pk}:{huge}",
            f"?page_size=20&qp={huge}:2",
            f"?qp={queue.pk}:{huge}",
        ):
            response = self.client.get(base + query)
            self.assertEqual(response.status_code, 200, query[:40])
        response = self.client.get(self.list_url(f"?qp={queue.pk}:{huge}"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(crane_plan.parse_page_size(huge), crane_plan.MAX_PAGE_SIZE)
        self.assertEqual(crane_plan.parse_queue_pages(f"{queue.pk}:{huge}"), {})
        self.assertEqual(crane_plan.parse_queue_pages(f"{huge}:2"), {})
        # An oversized qp entry is ignored, so the queue falls back to its default page.
        body = self.client.get(base + f"?page_size=20&qp={queue.pk}:{huge}").json()
        self.assertEqual(body['cranes'][0]['queues'][0]['pagination']['page'], 1)

    def test_qp_without_page_size_paginates_crane_plan_json(self):
        queue = self.make_queue('A-QC01', crane=self.qc1, visit=self.visit)
        Order.objects.bulk_create([
            Order(order_type=Order.MOVE_IN, status=Order.PLANNED, work_queue=queue, priority=idx * 10)
            for idx in range(1, 46)
        ])
        body = self.client.get(plan_url(self.location, self.visit) + f"?qp={queue.pk}:2").json()
        q_data = body['cranes'][0]['queues'][0]
        self.assertEqual(q_data['pagination']['page'], 2)
        self.assertEqual(q_data['pagination']['page_size'], crane_plan.DEFAULT_PAGE_SIZE)
        self.assertEqual([j['sequence'] for j in q_data['jobs']], list(range(21, 41)))

    def test_parse_queue_pages_omits_page_zero_entries(self):
        self.assertEqual(crane_plan.parse_queue_pages("1:0,2:2"), {2: 2})
