"""Plan 1: pagination, container ID search and multi-select Order status filter of the
discharge list (Yael, 22 Dec 2026).

``/terminals/<id>/vessel-visits/<visit_id>/discharge-list/?q=&status=&page=`` and its
POL-4 live URL ``.../discharge-list/live/`` with the same query string.
"""

import re
from urllib.parse import parse_qs, urlparse

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from minitos_core import discharge_list_page
from minitos_core.models import ContainerUnit, ContainerVisit, Order
from minitos_core.scenarios.base import iso6346_check_digit
from minitos_core.test_vessel_visit_discharge_list import DemoScreenTestCase, field_values

ROW_RE = re.compile(r'<tr data-container-visit="[^"]+"')


def numbers_on(html):
    return field_values(html, 'container-number')


def row_count(html):
    return len(ROW_RE.findall(html))


def attr(html, name):
    match = re.search(rf'\s{name}="([^"]*)"', html)
    return match.group(1) if match else None


def summary(html):
    match = re.search(r'data-dl-summary[^>]*>([^<]*)<', html)
    return match.group(1) if match else None


def checked_statuses(html):
    return re.findall(r'<input type="checkbox" value="([a-z_]+)" data-dl-status checked>', html)


def container_number(serial):
    base = f'QZXU{serial:06d}'
    return base + str(iso6346_check_digit(base))


class DischargeListPaginationTests(DemoScreenTestCase):
    def make_moves(self, count, statuses=None, start=100000):
        """``count`` inbound containers; ``statuses[i]`` is the discharge order status (None = no order)."""
        units = []
        visits = []
        for i in range(count):
            number = container_number(start + i)
            units.append(ContainerUnit(container_number=number, owner=self.owner, iso_type=self.iso_type))
        ContainerUnit.objects.bulk_create(units)
        for unit in units:
            visits.append(ContainerVisit(
                container_number=unit, ib_carrier=self.visit, location=self.location, category=ContainerVisit.IMPORT,
            ))
        ContainerVisit.objects.bulk_create(visits)
        visits = list(ContainerVisit.objects.filter(ib_carrier=self.visit).order_by('container_number_id'))
        if statuses:
            orders = []
            for cv, status in zip(visits, statuses):
                if status is not None:
                    orders.append(Order(order_type=Order.MOVE_IN, status=status, container_number=cv))
            Order.objects.bulk_create(orders)
        return visits

    def get(self, query=''):
        response = self.client.get(list_url_q(self.location, self.visit, query))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def live(self, query=''):
        url = reverse('vessel_visit_discharge_list_live', args=[self.location.pk, self.visit.pk]) + query
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    # --- pagination -------------------------------------------------------

    def test_default_is_20_moves_on_page_1_with_every_status_ticked(self):
        self.make_moves(45)
        html = self.get()
        self.assertEqual(row_count(html), 20)
        self.assertEqual(summary(html), 'Showing 1\u201320 of 45 moves \u00b7 Page 1 of 3')
        self.assertEqual(field_values(html, 'container-count'), ['45'])
        self.assertEqual(
            checked_statuses(html),
            ['draft', 'planned', 'released', 'in_progress', 'complete', 'failed', 'cancelled', 'none'],
        )
        self.assertIn('> Done</label>', html)
        self.assertNotIn('<form', html)
        self.assertIn('data-dl-page-select', html)

    def test_pages_follow_the_stowage_order_and_do_not_overlap(self):
        self.make_moves(45)
        pages = [numbers_on(self.get(f'?page={n}')) for n in (1, 2, 3)]
        self.assertEqual([len(page) for page in pages], [20, 20, 5])
        joined = pages[0] + pages[1] + pages[2]
        self.assertEqual(len(joined), 45)
        self.assertEqual(len(set(joined)), 45)
        self.assertEqual(joined, sorted(joined))  # container numbers ascend when no slot is known
        self.assertEqual(summary(self.get('?page=3')), 'Showing 41\u201345 of 45 moves \u00b7 Page 3 of 3')

    def test_previous_next_links_and_page_selector(self):
        self.make_moves(45)
        first = self.get()
        self.assertIn('aria-disabled="true">&larr; Previous', first)
        self.assertRegex(first, r'data-dl-page-link="next" href="[^"]*\?page=2"')
        second = self.get('?page=2')
        self.assertRegex(second, r'data-dl-page-link="prev" href="[^"]*discharge-list/"')
        self.assertRegex(second, r'data-dl-page-link="next" href="[^"]*\?page=3"')
        self.assertIn('<option value="2" selected>2</option>', second)
        self.assertEqual(second.count('<option value='), 3)
        last = self.get('?page=3')
        self.assertIn('aria-disabled="true">Next &rarr;', last)

    def test_out_of_range_and_bad_pages_are_clamped(self):
        self.make_moves(45)
        self.assertEqual(attr(self.get('?page=99'), 'data-dl-page'), '3')
        self.assertEqual(numbers_on(self.get('?page=99')), numbers_on(self.get('?page=3')))
        for bad in ('0', '-2', 'abc', '\u00b2', '1.5', ''):
            with self.subTest(page=bad):
                self.assertEqual(attr(self.get(f'?page={bad}'), 'data-dl-page'), '1')

    def test_filter_that_narrows_the_list_clamps_the_page(self):
        statuses = [Order.COMPLETE] * 40 + [Order.IN_PROGRESS] * 5
        self.make_moves(45, statuses)
        html = self.get('?page=3&status=in_progress')
        self.assertEqual(attr(html, 'data-dl-page'), '1')
        self.assertEqual(row_count(html), 5)
        self.assertEqual(attr(html, 'data-dl-query'), '?status=in_progress')

    def test_scales_to_3000_moves(self):
        self.make_moves(3000)
        with CaptureQueriesContext(connection) as queries:
            html = self.get('?page=75')
        self.assertEqual(row_count(html), 20)
        self.assertEqual(summary(html), 'Showing 1481\u20131500 of 3000 moves \u00b7 Page 75 of 150')
        self.assertEqual(html.count('<option value='), 150)
        self.assertEqual(attr(self.get('?page=151'), 'data-dl-page'), '150')
        self.assertLess(len(queries.captured_queries), 30)
        small = self.client.get(list_url_q(self.location, self.visit, ''))
        with CaptureQueriesContext(connection) as again:
            self.client.get(list_url_q(self.location, self.visit, '?page=2'))
        self.assertEqual(len(again.captured_queries), len(queries.captured_queries))
        self.assertEqual(small.status_code, 200)

    def test_empty_visit_keeps_its_message(self):
        html = self.get()
        self.assertIn("No inbound containers on this visit's discharge list.", html)
        self.assertEqual(summary(html), '0 moves')

    # --- container ID search ----------------------------------------------

    def test_container_search_is_a_case_insensitive_substring(self):
        self.make_moves(45)
        target = container_number(100017)
        html = self.get(f'?q={target.lower()}')
        self.assertEqual(numbers_on(html), [target])
        part = self.get('?q=10001')
        self.assertEqual(sorted(numbers_on(part)), sorted(container_number(s) for s in range(100010, 100020)))
        spaced = self.get('?q=qzxu+100017')
        self.assertEqual(numbers_on(spaced), [target])
        self.assertIn(f'value="qzxu 100017"', spaced)

    def test_container_search_with_no_match(self):
        self.make_moves(5)
        html = self.get('?q=ZZZZ')
        self.assertEqual(row_count(html), 0)
        self.assertIn('No moves matching \u201cZZZZ\u201d.', html)
        self.assertEqual(summary(html), '0 of 5 moves match the filters')
        self.assertEqual(field_values(html, 'container-count'), ['5'])

    def test_search_text_is_escaped(self):
        self.make_moves(2)
        html = self.get('?q=%3Cscript%3E')
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;', html)

    # --- multi-select Order status ----------------------------------------

    def status_fixture(self):
        statuses = [
            Order.PLANNED, Order.RELEASED, Order.IN_PROGRESS, Order.COMPLETE, Order.COMPLETE,
            Order.FAILED, None,
        ]
        return self.make_moves(len(statuses), statuses)

    def statuses_on(self, html):
        return field_values(html, 'order-status')

    def test_hide_done(self):
        self.status_fixture()
        html = self.get('?status=draft,planned,released,in_progress,failed,cancelled,none')
        self.assertEqual(sorted(self.statuses_on(html)), sorted(['Planned', 'Released', 'In progress', 'Failed', '-']))
        self.assertNotIn('complete', checked_statuses(html))

    def test_in_progress_and_released(self):
        self.status_fixture()
        for query in ('?status=in_progress,released', '?status=released&status=in_progress', '?status=In_Progress,RELEASED'):
            with self.subTest(query=query):
                self.assertEqual(sorted(self.statuses_on(self.get(query))), ['In progress', 'Released'])
        self.assertEqual(checked_statuses(self.get('?status=in_progress,released')), ['released', 'in_progress'])

    def test_only_in_progress(self):
        self.status_fixture()
        self.assertEqual(self.statuses_on(self.get('?status=in_progress')), ['In progress'])

    def test_done_is_the_complete_status(self):
        self.status_fixture()
        self.assertEqual(self.statuses_on(self.get('?status=complete')), ['Done', 'Done'])

    def test_moves_without_a_discharge_order(self):
        self.status_fixture()
        html = self.get('?status=none')
        self.assertEqual(self.statuses_on(html), ['-'])
        self.assertIn('value="none" data-dl-status checked', html)
        self.assertEqual(self.statuses_on(self.get('?status=-')), ['-'])
        # Without a selection that leaves them out, the "No discharge order" box shows when such moves exist.
        self.assertIn('No discharge order', self.get())

    def test_no_status_selected_shows_no_moves(self):
        self.status_fixture()
        html = self.get('?status=')
        self.assertEqual(row_count(html), 0)
        self.assertIn('No moves with the selected order statuses.', html)
        self.assertEqual(checked_statuses(html), [])

    def test_unknown_statuses_are_ignored(self):
        self.status_fixture()
        self.assertEqual(self.statuses_on(self.get('?status=in_progress,bogus')), ['In progress'])

    def test_search_and_status_combine(self):
        statuses = [Order.COMPLETE, Order.IN_PROGRESS] * 10
        self.make_moves(20, statuses)
        html = self.get('?q=1000&status=in_progress')
        self.assertEqual(set(self.statuses_on(html)), {'In progress'})
        self.assertEqual(row_count(html), 10)
        self.assertEqual(summary(html), 'Showing 1\u201310 of 10 moves (filtered from 20) \u00b7 Page 1 of 1')

    # --- live refresh -----------------------------------------------------

    def test_live_url_carries_the_filters_and_page(self):
        self.make_moves(45)
        html = self.get('?q=1000&status=none&page=2')
        live_url = attr(html, 'data-live-url').replace('&amp;', '&')
        query = parse_qs(urlparse(live_url).query)
        self.assertEqual(query, {'q': ['1000'], 'status': ['none'], 'page': ['2']})
        self.assertIn('/discharge-list/live/?', live_url)
        self.assertEqual(attr(self.get(), 'data-live-url').count('?'), 0)

    def test_live_response_keeps_the_same_page_and_filters(self):
        statuses = [Order.COMPLETE if i % 2 else Order.RELEASED for i in range(60)]
        self.make_moves(60, statuses)
        query = '?status=released&page=2'
        page = self.get(query)
        live = self.live(query)
        self.assertEqual(numbers_on(live), numbers_on(page))
        self.assertEqual(row_count(live), 10)
        self.assertEqual(set(field_values(live, 'order-status')), {'Released'})
        self.assertEqual(summary(live), summary(page))
        self.assertEqual(summary(live), 'Showing 21\u201330 of 30 moves (filtered from 60) \u00b7 Page 2 of 2')
        self.assertEqual(field_values(live, 'container-count'), ['60'])
        self.assertIn('data-live-region="pager"', live)
        self.assertIn('data-live-region="rows"', live)

    def test_live_response_clamps_when_moves_leave_the_filter(self):
        visits = self.make_moves(41, [Order.RELEASED] * 41)
        self.assertEqual(row_count(self.live('?status=released&page=3')), 1)
        Order.objects.filter(container_number__in=visits[:30]).update(status=Order.COMPLETE)
        live = self.live('?status=released&page=3')
        self.assertEqual(row_count(live), 11)
        self.assertEqual(attr(live, 'data-dl-page'), '1')

    def test_live_endpoint_keeps_its_guards_with_query_params(self):
        self.client.logout()
        url = reverse('vessel_visit_discharge_list_live', args=[self.location.pk, self.visit.pk]) + '?page=2'
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_page_loads_the_filters_script(self):
        self.assertRegex(self.get(), r'<script src="/static/discharge_list_filters\.js\?v=[^"]+" defer></script>')

    def test_query_count_does_not_grow_with_filters(self):
        self.make_moves(50)
        with CaptureQueriesContext(connection) as plain:
            self.get()
        with self.assertNumQueries(len(plain.captured_queries)):
            self.get('?q=1000&status=planned&page=2')


def list_url_q(location, visit, query):
    return reverse('vessel_visit_discharge_list', args=[location.pk, visit.pk]) + query


class DischargeListPageHelperTests(DemoScreenTestCase):
    def test_parse_page(self):
        self.assertEqual(discharge_list_page.parse_page('7'), 7)
        for bad in (None, '', '0', '-1', 'x', '\u00b2', '٣ '):
            self.assertEqual(discharge_list_page.parse_page(bad), 1)

    def test_status_param_is_canonical(self):
        self.assertIsNone(discharge_list_page.status_param(None))
        self.assertEqual(discharge_list_page.status_param({'complete', 'released'}), 'released,complete')
        self.assertEqual(discharge_list_page.status_param(set()), '')
        self.assertEqual(discharge_list_page.status_param({'none', 'draft'}), 'draft,none')
