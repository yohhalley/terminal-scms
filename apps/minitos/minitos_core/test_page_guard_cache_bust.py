"""Follow-ups to Plan 1 post-merge polish (#191): the discharge list and Inventory
row pagers survive an oversized ``?page=``, and the crane plan assets carry a
bumped ``?v=`` cache-bust.

- QA #191 m-1: ``discharge-list/?page=`` with more than 4,300 digits returned
  HTTP 500 (``discharge_list_page.parse_page``); ``inventory_page.parse_page``
  had the same unguarded ``int()``.
- TL #191 n-1: ``crane_plan_live.js`` and ``crane_plan.css`` changed in #191 but
  kept ``?v=20261223-1``.
"""

import re
from pathlib import Path

from django.urls import reverse

from minitos_core import discharge_list_page, inventory_page
from minitos_core.models import ContainerVisit
from minitos_core import test_plan1_discharge_list_pagination as dl_tests  # module import: no inherited discovery
from minitos_core.test_vessel_visit_discharge_list import DemoScreenTestCase
from minitos_core.test_pol7_inventory_ui import InventoryPageTestCase

TEMPLATES = Path(__file__).resolve().parent / 'templates'

# (label, raw ?page=, kind) where kind is 'invalid' (reads as page 1) or
# 'past_end' (a page number beyond the last page, clamped to the last page).
PAGE_CASES = (
    ('missing', None, 'invalid'),
    ('empty', '', 'invalid'),
    ('blank', '   ', 'invalid'),
    ('zero', '0', 'invalid'),
    ('negative', '-2', 'invalid'),
    ('plus sign', '+2', 'invalid'),
    ('non-numeric', 'abc', 'invalid'),
    ('decimal', '1.5', 'invalid'),
    ('superscript', '\u00b2', 'invalid'),
    ('arabic-indic digit', '\u0663', 'invalid'),
    ('fullwidth digit', '\uff12', 'invalid'),
    ('18 digits', '9' * 18, 'past_end'),
    ('19 digits', '9' * 19, 'past_end'),
    ('huge but parseable', '9' * 4300, 'past_end'),
    ('just over the int() limit', '9' * 4301, 'past_end'),
    ('5,000 digits', '9' * 5000, 'past_end'),
    ('zero-padded 2', '0' * 30 + '2', 'two'),
    ('zero-padded 5,000 digits', '0' * 5000 + '2', 'two'),
    ('all zeros, long', '0' * 5000, 'invalid'),
)


class DischargeListPageGuardTests(DemoScreenTestCase):
    # Reuse the fixtures and helpers, not the inherited tests.
    make_moves = dl_tests.DischargeListPaginationTests.make_moves
    get = dl_tests.DischargeListPaginationTests.get
    live = dl_tests.DischargeListPaginationTests.live
    def setUp(self):
        super().setUp()
        self.make_moves(45)  # 3 pages of 20

    def page_of(self, html):
        match = re.search(r'Page (\d+) of (\d+)', dl_tests.summary(html))
        self.assertIsNotNone(match, dl_tests.summary(html))
        return int(match.group(1)), int(match.group(2))

    def expected(self, kind):
        return {'invalid': 1, 'past_end': 3, 'two': 2}[kind]

    def test_parse_page_never_raises_and_keeps_existing_behaviour(self):
        for label, raw, kind in PAGE_CASES:
            with self.subTest(case=label):
                parsed = discharge_list_page.parse_page(raw)
                if kind == 'past_end':
                    self.assertGreater(parsed, 3)
                else:
                    self.assertEqual(parsed, self.expected(kind))
        self.assertEqual(discharge_list_page.parse_page('7'), 7)
        self.assertEqual(discharge_list_page.parse_page(' 2 '), 2)
        self.assertEqual(discharge_list_page.parse_page('0' * 17 + '9' * 18), 10 ** 18 - 1)

    def test_discharge_list_page_param(self):
        for label, raw, kind in PAGE_CASES:
            if raw is None:
                continue
            with self.subTest(case=label):
                response = self.client.get(dl_tests.list_url_q(self.location, self.visit, ''), {'page': raw})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.page_of(response.content.decode()), (self.expected(kind), 3))

    def test_discharge_list_live_page_param(self):
        url = reverse('vessel_visit_discharge_list_live', args=[self.location.pk, self.visit.pk])
        for raw in ('9' * 5000, '9' * 4301, '9' * 40, 'abc', '-1'):
            with self.subTest(page=raw[:8]):
                response = self.client.get(url, {'page': raw})
                self.assertEqual(response.status_code, 200)

    def test_oversized_page_shows_last_page(self):
        html = self.get('?page=' + '9' * 5000)
        self.assertEqual(self.page_of(html), (3, 3))


class InventoryPageGuardTests(InventoryPageTestCase):
    def setUp(self):
        super().setUp()
        for _ in range(123):  # 3 pages of 50
            self.make_visit(ContainerVisit.AT_YARD)

    def expected(self, kind):
        return {'invalid': 1, 'past_end': 3, 'two': 2}[kind]

    def test_parse_page_never_raises_and_keeps_existing_behaviour(self):
        for label, raw, kind in PAGE_CASES:
            with self.subTest(case=label):
                parsed = inventory_page.parse_page(raw)
                if kind == 'past_end':
                    self.assertGreater(parsed, 3)
                else:
                    self.assertEqual(parsed, self.expected(kind))
        self.assertEqual(inventory_page.parse_page('7'), 7)
        self.assertEqual(inventory_page.parse_page(' 2 '), 2)

    def test_inventory_page_param(self):
        for label, raw, kind in PAGE_CASES:
            if raw is None:
                continue
            with self.subTest(case=label):
                response = self.get({'page': raw})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['page'], self.expected(kind))
                self.assertIn(f'Page {self.expected(kind)} of 3', response.content.decode())


class CranePlanCacheBustTests(DemoScreenTestCase):
    get = dl_tests.DischargeListPaginationTests.get
    def test_crane_plan_assets_cache_bust_is_bumped(self):
        # TL #191 n-1: both files changed in #191, so the query must differ from 20261223-1.
        html = self.get()
        self.assertIn('crane_plan.css?v=20261227-1', html)
        self.assertIn('crane_plan_live.js?v=20261227-1', html)
        self.assertNotIn('crane_plan.css?v=20261223-1', html)
        self.assertNotIn('crane_plan_live.js?v=20261223-1', html)

    def test_template_uses_one_version_for_both_assets(self):
        template = (TEMPLATES / 'vessel_visit_discharge_list.html').read_text(encoding='utf-8')
        versions = re.findall(r"crane_plan(?:\.css|_live\.js)' %\}\?v=([\w-]+)", template)
        self.assertEqual(versions, ['20261227-1', '20261227-1'])
