"""D-115: the shared yard geometry (piles and derived even bays).

One function, ``services/yard_geometry.yard_grid_geometry``, feeds the
layout-assets API (Godot) and the Site snapshot (OES). BLOCK01 is ten 20' cells
labelled 1, 3 ... 19; the even labels are 40' addresses over two cells.
"""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from minitos_core.models import (
    OperationalPosition, Pile, Position, Site, StorageGrid,
)
from minitos_core.scenarios import reset_scenario
from minitos_core.services.layout import geographic_distance_m
from minitos_core.services.site_sync import build_execution_snapshot
from minitos_core.services.yard_geometry import yard_grid_geometry

ODD_LABELS = [str(n) for n in range(1, 20, 2)]
EVEN_LABELS = [str(n) for n in range(2, 19, 2)]


def east_m(grid, entry):
    """Metres east of the block anchor (heading 0: the bay axis is east)."""
    return geographic_distance_m(
        (grid.longitude, entry['latitude']), (entry['longitude'], entry['latitude']),
    ) * (1 if entry['longitude'] >= grid.longitude else -1)


class YardGeometryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        reset_scenario('import_v1', containers=1)
        cls.grid = StorageGrid.objects.get(name='BLOCK01')
        cls.geometry = yard_grid_geometry(cls.grid)

    def test_ten_cells_by_four_rows_with_unpadded_odd_labels(self):
        piles = self.geometry['piles']
        self.assertEqual(len(piles), 40)
        row_one = [p for p in piles if p['row'] == 1]
        self.assertEqual([p['bay'] for p in row_one], list(range(1, 11)))
        self.assertEqual([p['bay_name'] for p in row_one], ODD_LABELS)
        self.assertTrue(all(isinstance(p['bay_name'], str) for p in piles))
        self.assertEqual({p['row_name'] for p in piles}, {'1', '2', '3', '4'})
        for pile in piles:
            self.assertEqual((pile['length_m'], pile['width_m']), (6.058, 2.438))
            self.assertEqual((pile['allows_20'], pile['allows_40'], pile['allows_45']), (True, False, False))

    def test_block_runs_64_18_m(self):
        row_one = [p for p in self.geometry['piles'] if p['row'] == 1]
        first, last = east_m(self.grid, row_one[0]), east_m(self.grid, row_one[-1])
        span = (last - first) + 6.058
        self.assertAlmostEqual(span, 64.18, delta=0.01)

    def test_36_even_bays_over_the_joins(self):
        evens = self.geometry['even_bays']
        self.assertEqual(len(evens), 36)
        self.assertEqual(sorted({e['bay_name'] for e in evens}, key=int), EVEN_LABELS)
        for row in (1, 2, 3, 4):
            self.assertEqual([e['bay_name'] for e in evens if e['row'] == row], EVEN_LABELS)
        for entry in evens:
            self.assertEqual(entry['label'], entry['bay_name'])
            self.assertIsInstance(entry['bay_name'], str)
            self.assertNotIn('bay', entry)
            self.assertNotIn('id', entry)
            self.assertAlmostEqual(entry['length_m'], 12.516)
            self.assertEqual(entry['width_m'], 2.438)
            self.assertEqual((entry['allows_20'], entry['allows_40'], entry['allows_45']), (False, True, True))
            self.assertEqual(int(entry['spans'][0]) + 1, int(entry['bay_name']))
            self.assertEqual(int(entry['spans'][1]) - 1, int(entry['bay_name']))

    def test_worked_example_bays_05_06_07(self):
        piles = {(p['bay_name'], p['row']): p for p in self.geometry['piles']}
        evens = {(e['bay_name'], e['row']): e for e in self.geometry['even_bays']}
        five, seven, six = piles[('5', 1)], piles[('7', 1)], evens[('6', 1)]
        self.assertAlmostEqual(east_m(self.grid, five), 15.945, delta=0.01)
        self.assertAlmostEqual(east_m(self.grid, seven), 22.403, delta=0.01)
        self.assertAlmostEqual(east_m(self.grid, six), 19.174, delta=0.01)
        # The even bay is the midpoint of its two cells and covers both plus the 0.4 m gap.
        self.assertAlmostEqual(six['latitude'], (five['latitude'] + seven['latitude']) / 2)
        self.assertAlmostEqual(six['longitude'], (five['longitude'] + seven['longitude']) / 2)
        self.assertEqual(six['spans'], ['5', '7'])
        near = east_m(self.grid, six) - six['length_m'] / 2
        far = east_m(self.grid, six) + six['length_m'] / 2
        self.assertAlmostEqual(near, 12.916, delta=0.01)
        self.assertAlmostEqual(far, 25.432, delta=0.01)
        self.assertAlmostEqual(east_m(self.grid, five) - 6.058 / 2, near, delta=0.01)
        self.assertAlmostEqual(east_m(self.grid, seven) + 6.058 / 2, far, delta=0.01)
        # A 12.192 m ISO 40' box sits inside the outline.
        self.assertGreater(six['length_m'], 12.192)

    def test_numbers_grid_has_no_even_bays_and_keeps_physical_labels(self):
        StorageGrid.objects.filter(pk=self.grid.pk).update(bay_naming=StorageGrid.NUMBERS)
        grid = StorageGrid.objects.get(pk=self.grid.pk)
        geometry = yard_grid_geometry(grid)
        self.assertEqual(geometry['even_bays'], [])
        self.assertEqual(
            [p['bay_name'] for p in geometry['piles'] if p['row'] == 1],
            [str(n) for n in range(1, 11)],
        )

    def test_pile_and_position_names_use_the_labels(self):
        pile = Pile.objects.get(storage_grid=self.grid, bay=4, row=2)
        self.assertEqual(pile.get_bay_name(), '7')
        self.assertTrue(str(pile).endswith('-BLOCK01-7-2'))
        position = Position.objects.get(pile=pile, tier=1)
        self.assertTrue(str(position).endswith('-7-2-1'))

    def test_operational_slot_codes_use_the_labels(self):
        physical = set(Position.objects.filter(pile__storage_grid=self.grid).values_list('pile__bay', flat=True))
        self.assertEqual(physical, set(range(1, 11)))
        self.assertTrue(OperationalPosition.objects.filter(code='BLOCK01.19.4.03').exists())
        self.assertTrue(OperationalPosition.objects.filter(code='BLOCK01.7.3.01').exists())
        self.assertFalse(OperationalPosition.objects.filter(code__startswith='BLOCK01.2.').exists())
        self.assertFalse(OperationalPosition.objects.filter(code__startswith='BLOCK01.20.').exists())


class YardGeometryPayloadTests(TestCase):
    """The same function feeds the layout-assets GET and the Site snapshot."""

    @classmethod
    def setUpTestData(cls):
        reset_scenario('import_v1', containers=1)
        cls.grid = StorageGrid.objects.get(name='BLOCK01')
        cls.location = cls.grid.layout_asset.layout_version.location

    def test_layout_assets_get_carries_piles_and_even_bays(self):
        api = APIClient()
        api.force_authenticate(User.objects.create_user(username='geometry-user', password='x'))
        response = api.get(reverse('minitos_core:layout-asset-list', args=[self.location.pk]))
        self.assertEqual(response.status_code, 200, response.content)
        items = response.data['results'] if isinstance(response.data, dict) else response.data
        block = next(item for item in items if item['code'] == self.grid.layout_asset.code)
        storage_grid = block['storage_grid']
        expected = yard_grid_geometry(self.grid)
        self.assertEqual(len(storage_grid['piles']), 40)
        self.assertEqual(len(storage_grid['even_bays']), 36)
        self.assertEqual(storage_grid['piles'], expected['piles'])
        self.assertEqual(storage_grid['even_bays'], expected['even_bays'])
        self.assertEqual(storage_grid['pile_count'], 40)

    def test_layout_assets_list_prefetches_piles(self):
        api = APIClient()
        api.force_authenticate(User.objects.create_user(username='geometry-user', password='x'))
        url = reverse('minitos_core:layout-asset-list', args=[self.location.pk])
        api.get(url)  # warm caches
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as queries:
            api.get(url)
        pile_queries = [q for q in queries.captured_queries if 'minitos_core_pile' in q['sql']]
        # one prefetch for the piles (plus the count), never one per grid or pile
        self.assertLessEqual(len(pile_queries), 3, [q['sql'][:120] for q in pile_queries])

    def test_site_snapshot_carries_the_same_geometry(self):
        site = Site.objects.get(location=self.location)
        layout = self.grid.layout_asset.layout_version
        layout_payload = build_execution_snapshot(site, layout, 1)['layout']
        expected = yard_grid_geometry(self.grid)
        self.assertEqual(layout_payload['even_bays'], expected['even_bays'])
        self.assertEqual(len(layout_payload['piles']), 40)
        raw_keys = {'id', 'storage_grid_id', 'bay', 'row', 'latitude', 'longitude'}
        for row in layout_payload['piles']:
            self.assertTrue(raw_keys <= set(row))
            self.assertTrue({'bay_name', 'row_name', 'length_m', 'width_m'} <= set(row))
        by_id = {p['id']: p for p in expected['piles']}
        for row in layout_payload['piles']:
            mirror = by_id[row['id']]
            for key in ('bay', 'bay_name', 'row', 'row_name', 'latitude', 'longitude', 'length_m', 'width_m'):
                self.assertEqual(row[key], mirror[key], key)
