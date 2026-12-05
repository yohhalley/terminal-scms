"""POL-7 backend (D-099, D-100): departed time, the per-terminal departed window,
and the Inventory service and endpoint (services/inventory.py,
``/terminals/<id>/inventory.json``)."""

from datetime import UTC, datetime, timedelta

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from minitos_core.models import (
    CarrierVisit, Che, ContainerOwner, ContainerUnit, ContainerVisit, EquipmentType, ISOType,
    LayoutAsset, LayoutVersion, Location, Pile, Position, StorageGrid,
)
from minitos_core.services import inventory
from minitos_core.services.inventory import (
    InvalidInventoryTab, TAB_DEPARTED, TAB_INBOUND, TAB_IN_TERMINAL, get_terminal_inventory,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)  # in the past of any real clock


def make_location(name='Inventory Terminal', timezone_name='UTC', **extra):
    return Location.objects.create(
        name=name, location_type='TL', latitude=41.35, longitude=2.17,
        map_origin_latitude=41.35, map_origin_longitude=2.17, timezone=timezone_name, **extra,
    )


class InventoryTestCase(TestCase):
    def setUp(self):
        self.location = make_location()
        self.owner = ContainerOwner.objects.create(name='Inventory Line', code='QZXU', is_shippingline=True)
        self.iso = ISOType.objects.create(iso_type='22G1', length=ISOType.L20, height=ISOType.HNC)
        self.counter = 0

    def make_visit(self, status=ContainerVisit.ARRIVED, location=None, number=None, **extra):
        self.counter += 1
        number = number or f'QZXU{1000000 + self.counter:07d}'
        unit = ContainerUnit.objects.create(container_number=number, owner=self.owner, iso_type=self.iso)
        return ContainerVisit.objects.create(
            container_number=unit, location=location or self.location, status=status, **extra,
        )

    def make_slot(self, visit, block='BLOCK01', bay=3, row=2, tier=1):
        layout, _ = LayoutVersion.objects.get_or_create(location=visit.location, version=1)
        asset, _ = LayoutAsset.objects.get_or_create(
            layout_version=layout, code=block,
            defaults={'name': block, 'asset_kind': LayoutAsset.YARD_BLOCK, 'geometry': {}},
        )
        grid, _ = StorageGrid.objects.get_or_create(
            layout_asset=asset, defaults={'name': block, 'max_bays': 9, 'max_rows': 9, 'max_tier': 5},
        )
        pile, _ = Pile.objects.get_or_create(storage_grid=grid, bay=bay, row=row)
        return Position.objects.create(pile=pile, tier=tier, container_visit=visit, is_occupied=True)

    def make_che(self, name='TT01'):
        equipment_type = EquipmentType.objects.get_or_create(name='Terminal Tractor', equipment_type='TT')[0]
        return Che.objects.create(name=name, equipment_type=equipment_type, location=self.location)


class DepartedAtStampTests(InventoryTestCase):
    def test_new_visits_not_departed_have_no_departed_at(self):
        for status in (
            ContainerVisit.PREADVISED, ContainerVisit.ARRIVED, ContainerVisit.AT_QC,
            ContainerVisit.ON_EQUIPMENT, ContainerVisit.AT_YARD, ContainerVisit.ON_VESSEL,
        ):
            with self.subTest(status=status):
                self.assertIsNone(self.make_visit(status).departed_at)

    def test_transition_into_departed_and_completed_stamps_now(self):
        for status in ContainerVisit.DEPARTED_STATUSES:
            with self.subTest(status=status):
                visit = self.make_visit(ContainerVisit.AT_YARD)
                before = timezone.now()
                visit.status = status
                visit.save()
                visit.refresh_from_db()
                self.assertGreaterEqual(visit.departed_at, before)
                self.assertLessEqual(visit.departed_at, timezone.now())

    def test_created_directly_as_departed_is_stamped(self):
        visit = self.make_visit(ContainerVisit.DEPARTED)
        self.assertIsNotNone(visit.departed_at)

    def test_unrelated_saves_keep_departed_at_while_last_updated_moves(self):
        visit = self.make_visit(ContainerVisit.AT_YARD)
        visit.status = ContainerVisit.DEPARTED
        visit.save()
        stamped = ContainerVisit.objects.get(pk=visit.pk)
        ContainerVisit.objects.filter(pk=visit.pk).update(
            departed_at=NOW, last_updated=NOW,
        )
        for _ in range(2):
            fresh = ContainerVisit.objects.get(pk=visit.pk)
            fresh.weight = fresh.weight + 1
            fresh.save()
        again = ContainerVisit.objects.get(pk=visit.pk)
        self.assertEqual(again.departed_at, NOW)
        self.assertGreater(again.last_updated, stamped.last_updated - timedelta(days=1))
        self.assertNotEqual(again.last_updated, NOW)

    def test_a_stale_instance_without_the_time_does_not_overwrite_the_stored_one(self):
        visit = self.make_visit(ContainerVisit.AT_YARD)
        stale = ContainerVisit.objects.get(pk=visit.pk)
        visit.status = ContainerVisit.DEPARTED
        visit.save()
        ContainerVisit.objects.filter(pk=visit.pk).update(departed_at=NOW)
        stale.status = ContainerVisit.DEPARTED  # loaded before the stamp; departed_at is None here
        stale.save()
        self.assertEqual(ContainerVisit.objects.get(pk=visit.pk).departed_at, NOW)

    def test_departed_to_completed_keeps_the_departed_time(self):
        visit = self.make_visit(ContainerVisit.DEPARTED)
        ContainerVisit.objects.filter(pk=visit.pk).update(departed_at=NOW)
        visit = ContainerVisit.objects.get(pk=visit.pk)
        visit.status = ContainerVisit.COMPLETED
        visit.save()
        self.assertEqual(ContainerVisit.objects.get(pk=visit.pk).departed_at, NOW)

    def test_moving_back_to_an_in_terminal_status_clears_it_and_a_return_stamps_afresh(self):
        visit = self.make_visit(ContainerVisit.DEPARTED)
        ContainerVisit.objects.filter(pk=visit.pk).update(departed_at=NOW)
        visit = ContainerVisit.objects.get(pk=visit.pk)
        visit.status = ContainerVisit.AT_YARD
        visit.save()
        self.assertIsNone(ContainerVisit.objects.get(pk=visit.pk).departed_at)
        visit.status = ContainerVisit.DEPARTED
        visit.save()
        self.assertGreater(ContainerVisit.objects.get(pk=visit.pk).departed_at, NOW)

    def test_an_explicit_departed_time_is_kept(self):
        visit = self.make_visit(ContainerVisit.AT_YARD)
        visit.status = ContainerVisit.DEPARTED
        visit.departed_at = NOW
        visit.save()
        self.assertEqual(ContainerVisit.objects.get(pk=visit.pk).departed_at, NOW)

    def test_save_with_update_fields_status_also_writes_departed_at(self):
        visit = self.make_visit(ContainerVisit.AT_YARD)
        visit.status = ContainerVisit.DEPARTED
        visit.save(update_fields=['status'])
        self.assertIsNotNone(ContainerVisit.objects.get(pk=visit.pk).departed_at)

    def test_save_with_update_fields_without_status_leaves_it_alone(self):
        visit = self.make_visit(ContainerVisit.DEPARTED)
        ContainerVisit.objects.filter(pk=visit.pk).update(departed_at=NOW)
        visit = ContainerVisit.objects.get(pk=visit.pk)
        visit.weight = 5
        visit.save(update_fields=['weight'])
        self.assertEqual(ContainerVisit.objects.get(pk=visit.pk).departed_at, NOW)

    def test_the_status_api_stamps_it_and_shows_it_read_only(self):
        user = User.objects.create_user('inv-api', password='pw')
        self.client.force_login(user)
        visit = self.make_visit(ContainerVisit.AT_YARD)
        url = reverse('minitos_core:transition_container_status', args=[visit.pk])
        response = self.client.post(url, {'status': 'Departed'}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNotNone(response.json()['container_visit']['departed_at'])
        # A client cannot set it: the serializer field is read-only.
        patch = self.client.patch(
            reverse('minitos_core:container_visit-detail', args=[self.location.pk, visit.pk]),
            {'departed_at': '2020-01-01T00:00:00Z'}, content_type='application/json',
        )
        self.assertEqual(patch.status_code, 200, patch.content)
        self.assertNotEqual(ContainerVisit.objects.get(pk=visit.pk).departed_at.year, 2020)

    def test_migration_backfill_uses_last_updated(self):
        import importlib
        from django.apps import apps
        migration = importlib.import_module('minitos_core.migrations.0054_inventory_departed_at')
        gone = self.make_visit(ContainerVisit.DEPARTED)
        yard = self.make_visit(ContainerVisit.AT_YARD)
        ContainerVisit.objects.filter(pk=gone.pk).update(departed_at=None, last_updated=NOW)
        migration.backfill_departed_at(apps, None)
        self.assertEqual(ContainerVisit.objects.get(pk=gone.pk).departed_at, NOW)
        self.assertIsNone(ContainerVisit.objects.get(pk=yard.pk).departed_at)


class DepartedWindowSettingTests(InventoryTestCase):
    def test_default_is_ten_days(self):
        self.assertEqual(self.location.departed_window_days, 10)
        self.assertEqual(Location._meta.get_field('departed_window_days').default, 10)

    def test_validation_rejects_zero_negative_and_absurd_values(self):
        for value in (0, -1, 4000):
            with self.subTest(value=value):
                location = make_location(f'Bad {value}')
                location.departed_window_days = value
                with self.assertRaises(ValidationError):
                    location.full_clean()
        location = make_location('Good')
        for value in (1, 3, 30, 3650):
            location.departed_window_days = value
            location.full_clean()

    def test_editable_in_the_django_admin(self):
        admin_user = User.objects.create_superuser('inv-admin', 'a@example.invalid', 'pw')
        self.client.force_login(admin_user)
        url = reverse('admin:minitos_core_location_change', args=[self.location.pk])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="departed_window_days"')
        form = page.context['adminform'].form
        data = {name: ('' if value is None else value) for name, value in form.initial.items()}
        data['departed_window_days'] = '30'
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, getattr(response, 'context', None) and response.context['adminform'].form.errors)
        self.location.refresh_from_db()
        self.assertEqual(self.location.departed_window_days, 30)
        data['departed_window_days'] = '0'
        self.assertEqual(self.client.post(url, data).status_code, 200)  # form error, no save
        self.location.refresh_from_db()
        self.assertEqual(self.location.departed_window_days, 30)


class SnapshotUnchangedTests(InventoryTestCase):
    def test_the_departed_window_is_not_in_the_published_site_snapshot(self):
        from minitos_core.services.site_sync import build_execution_snapshot
        from minitos_core.models import Enterprise, Site
        enterprise = Enterprise.objects.create(code='inv-ent', name='Inv Enterprise')
        site = Site.objects.create(enterprise=enterprise, code='inv-site', location=self.location)
        layout = LayoutVersion.objects.create(location=self.location, version=1)
        snapshot = build_execution_snapshot(site, layout, 1)
        self.assertNotIn('departed_window_days', snapshot['location'])
        self.assertEqual(snapshot['location']['timezone'], 'UTC')


class TabMembershipTests(InventoryTestCase):
    def test_d100_every_status_lands_in_exactly_the_right_tab(self):
        expected = {
            ContainerVisit.PREADVISED: TAB_INBOUND,
            ContainerVisit.ARRIVED: TAB_IN_TERMINAL,
            ContainerVisit.AT_QC: TAB_IN_TERMINAL,
            ContainerVisit.ON_EQUIPMENT: TAB_IN_TERMINAL,
            ContainerVisit.AT_YARD: TAB_IN_TERMINAL,
            ContainerVisit.DEPARTED: TAB_DEPARTED,
            ContainerVisit.COMPLETED: TAB_DEPARTED,
            ContainerVisit.ON_VESSEL: None,  # D-100 lists no tab for it
        }
        self.assertEqual({status for status, _ in ContainerVisit.STATUS_CHOICES}, set(expected))
        che = self.make_che()
        for status in expected:
            kwargs = {'current_che': che} if status == ContainerVisit.ON_EQUIPMENT else {}
            self.make_visit(status, **kwargs)
        for status, tab in expected.items():
            with self.subTest(status=status):
                for name in inventory.TABS:
                    rows = get_terminal_inventory(self.location, tab=name, now=timezone.now())['rows']
                    self.assertEqual(
                        status in {row['status'] for row in rows}, name == tab,
                        f'{status} in tab {name}',
                    )
        result = get_terminal_inventory(self.location)
        self.assertEqual(result['counts'], {'in_terminal': 4, 'inbound': 1, 'departed': 2})

    def test_default_tab_is_in_terminal(self):
        self.make_visit(ContainerVisit.PREADVISED)
        self.make_visit(ContainerVisit.AT_YARD)
        result = get_terminal_inventory(self.location)
        self.assertEqual(result['tab'], TAB_IN_TERMINAL)
        self.assertEqual([row['status'] for row in result['rows']], ['AtYard'])

    def test_unknown_tab_raises(self):
        with self.assertRaises(InvalidInventoryTab):
            get_terminal_inventory(self.location, tab='on_vessel')

    def test_other_terminals_are_not_shown(self):
        other = make_location('Other Terminal')
        mine = self.make_visit(ContainerVisit.AT_YARD)
        self.make_visit(ContainerVisit.AT_YARD, location=other)
        result = get_terminal_inventory(self.location)
        self.assertEqual([row['container_visit_id'] for row in result['rows']], [mine.pk])
        self.assertEqual(result['counts']['in_terminal'], 1)


class DepartedWindowFilterTests(InventoryTestCase):
    def depart(self, status, when):
        visit = self.make_visit(ContainerVisit.AT_YARD)
        visit.status = status
        visit.save()
        ContainerVisit.objects.filter(pk=visit.pk).update(departed_at=when, last_updated=timezone.now())
        return visit

    def numbers(self, location=None, **kwargs):
        result = get_terminal_inventory(location or self.location, tab=TAB_DEPARTED, now=NOW, **kwargs)
        return {row['container_visit_id'] for row in result['rows']}, result

    def test_default_window_boundary(self):
        inside = self.depart(ContainerVisit.DEPARTED, NOW - timedelta(days=10) + timedelta(seconds=1))
        exactly = self.depart(ContainerVisit.COMPLETED, NOW - timedelta(days=10))
        outside = self.depart(ContainerVisit.DEPARTED, NOW - timedelta(days=10, seconds=1))
        ids, result = self.numbers()
        self.assertEqual(ids, {inside.pk, exactly.pk})
        self.assertNotIn(outside.pk, ids)
        self.assertEqual(result['counts']['departed'], 2)
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['departed_window_days'], 10)
        self.assertEqual(result['departed_since'], (NOW - timedelta(days=10)).isoformat())

    def test_the_window_is_the_terminals_own_setting(self):
        short = make_location('Short', departed_window_days=3)
        long = make_location('Long', departed_window_days=30)
        for location in (short, long):
            for days in (2, 5, 20, 40):
                visit = self.make_visit(ContainerVisit.AT_YARD, location=location)
                visit.status = ContainerVisit.DEPARTED
                visit.save()
                ContainerVisit.objects.filter(pk=visit.pk).update(departed_at=NOW - timedelta(days=days))
        short_ids, short_result = self.numbers(short)
        long_ids, long_result = self.numbers(long)
        self.assertEqual((len(short_ids), len(long_ids)), (1, 3))
        self.assertEqual((short_result['departed_window_days'], long_result['departed_window_days']), (3, 30))

    def test_uses_departed_at_not_last_updated(self):
        old = self.depart(ContainerVisit.DEPARTED, NOW - timedelta(days=60))
        ContainerVisit.objects.filter(pk=old.pk).update(last_updated=NOW)  # recently touched, long gone
        recent = self.depart(ContainerVisit.DEPARTED, NOW - timedelta(days=1))
        ContainerVisit.objects.filter(pk=recent.pk).update(last_updated=NOW - timedelta(days=90))
        ids, _ = self.numbers()
        self.assertEqual(ids, {recent.pk})

    def test_departed_without_a_time_is_not_shown(self):
        visit = self.make_visit(ContainerVisit.DEPARTED)
        ContainerVisit.objects.filter(pk=visit.pk).update(departed_at=None)
        ids, _ = self.numbers()
        self.assertEqual(ids, set())

    def test_newest_departure_first(self):
        first = self.depart(ContainerVisit.DEPARTED, NOW - timedelta(days=5))
        second = self.depart(ContainerVisit.DEPARTED, NOW - timedelta(days=1))
        result = get_terminal_inventory(self.location, tab=TAB_DEPARTED, now=NOW)
        self.assertEqual([r['container_visit_id'] for r in result['rows']], [second.pk, first.pk])


class SearchAndPagingTests(InventoryTestCase):
    def test_search_is_a_case_insensitive_substring_of_the_container_number(self):
        a = self.make_visit(number='QZXU1234568')
        b = self.make_visit(number='QZXU7654320')
        self.make_visit(number='ABCD1112223', status=ContainerVisit.PREADVISED)
        for term in ('1234568', 'qzxu12', ' 34568 '):
            with self.subTest(term=term):
                result = get_terminal_inventory(self.location, search=term)
                self.assertEqual([r['container_visit_id'] for r in result['rows']], [a.pk])
        both = get_terminal_inventory(self.location, search='qzxu')
        self.assertEqual({r['container_visit_id'] for r in both['rows']}, {a.pk, b.pk})
        # The tab counts follow the search.
        self.assertEqual(both['counts'], {'in_terminal': 2, 'inbound': 0, 'departed': 0})
        self.assertEqual(get_terminal_inventory(self.location, search='nothing')['rows'], [])

    def test_fifty_rows_a_page_with_totals(self):
        for _ in range(120):
            self.make_visit(ContainerVisit.AT_YARD)
        self.make_visit(ContainerVisit.PREADVISED)
        first = get_terminal_inventory(self.location)
        self.assertEqual(
            (first['page'], first['page_size'], first['total_pages'], first['total']), (1, 50, 3, 120),
        )
        self.assertEqual((len(first['rows']), first['has_previous'], first['has_next']), (50, False, True))
        second = get_terminal_inventory(self.location, page=2)
        self.assertEqual((len(second['rows']), second['has_previous'], second['has_next']), (50, True, True))
        third = get_terminal_inventory(self.location, page=3)
        self.assertEqual((len(third['rows']), third['has_next']), (20, False))
        ids = [r['container_visit_id'] for p in (first, second, third) for r in p['rows']]
        self.assertEqual(len(set(ids)), 120)
        self.assertEqual(third['counts']['inbound'], 1)

    def test_out_of_range_and_bad_pages_are_clamped(self):
        for _ in range(60):
            self.make_visit(ContainerVisit.AT_YARD)
        self.assertEqual(get_terminal_inventory(self.location, page=99)['page'], 2)
        self.assertEqual(len(get_terminal_inventory(self.location, page=99)['rows']), 10)
        self.assertEqual(get_terminal_inventory(self.location, page=0)['page'], 1)
        self.assertEqual(get_terminal_inventory(self.location, page='x')['page'], 1)

    def test_an_empty_tab_is_one_empty_page(self):
        result = get_terminal_inventory(self.location, tab=TAB_INBOUND)
        self.assertEqual((result['rows'], result['total'], result['total_pages'], result['page']), ([], 0, 1, 1))


class RowShapeTests(InventoryTestCase):
    def test_yard_row(self):
        visit = self.make_visit(
            ContainerVisit.AT_YARD, category=ContainerVisit.IMPORT, number='QZXU1234568',
        )
        self.make_slot(visit, block='BLOCK01', bay=3, row=2, tier=1)
        row = get_terminal_inventory(self.location)['rows'][0]
        self.assertEqual(row['container_visit_id'], visit.pk)
        self.assertEqual(row['container_number'], 'QZXU1234568')
        self.assertEqual(row['iso_type']['code'], '22G1')
        self.assertEqual(row['iso_type']['description'], "20' regular height (9')")
        self.assertEqual(row['category'], {'code': 'I', 'label': 'Import'})
        self.assertEqual((row['status'], row['status_label']), ('AtYard', 'At Yard'))
        self.assertEqual(row['yard_slot'], 'BLOCK01-3-2-1')
        self.assertIsNone(row['carrying_che'])
        self.assertIsNone(row['inbound_visit'])
        self.assertIsNone(row['outbound_visit'])
        self.assertIsNone(row['departed_at'])
        self.assertIsNone(row['departed_at_local'])
        self.assertEqual(row['last_updated'], visit.last_updated.isoformat())

    def test_carried_row_and_visits(self):
        che = self.make_che('RTG01')
        ib = CarrierVisit.objects.create(
            name='V001', location=self.location, vessel_name='TV DEMO', voyage_number='007I',
        )
        ob = CarrierVisit.objects.create(
            name='V002', location=self.location, vessel_name='TV OUT', voyage_number='008O',
        )
        visit = self.make_visit(
            ContainerVisit.ON_EQUIPMENT, current_che=che, ib_carrier=ib, ob_carrier=ob,
            category=ContainerVisit.TRANSSHIPMENT,
        )
        row = get_terminal_inventory(self.location)['rows'][0]
        self.assertEqual(row['carrying_che'], {'id': che.pk, 'name': 'RTG01'})
        self.assertIsNone(row['yard_slot'])
        self.assertEqual(row['status_label'], 'On Equipment')
        self.assertEqual(row['category'], {'code': 'T', 'label': 'Transshipment'})
        self.assertEqual(row['inbound_visit'], {'id': ib.pk, 'name': 'V001', 'voyage': '007I', 'vessel': 'TV DEMO'})
        self.assertEqual(row['outbound_visit']['name'], 'V002')
        self.assertEqual(row['container_visit_id'], visit.pk)

    def test_inbound_row_uses_the_d032_label(self):
        self.make_visit(ContainerVisit.PREADVISED)
        row = get_terminal_inventory(self.location, tab=TAB_INBOUND)['rows'][0]
        self.assertEqual((row['status'], row['status_label']), ('Preadvised', 'advised, on inbound vessel'))

    def test_times_in_utc_and_in_the_terminal_zone(self):
        location = make_location('Madrid Terminal', 'Europe/Madrid')
        visit = self.make_visit(ContainerVisit.DEPARTED, location=location)
        ContainerVisit.objects.filter(pk=visit.pk).update(departed_at=NOW, last_updated=NOW)
        result = get_terminal_inventory(location, tab=TAB_DEPARTED, now=NOW)
        row = result['rows'][0]
        self.assertEqual(row['departed_at'], '2026-12-01T12:00:00+00:00')
        self.assertEqual(row['departed_at_local'], '2026-12-01 13:00')
        self.assertEqual(row['last_updated_local'], '2026-12-01 13:00')
        self.assertEqual(result['location'], {'id': location.pk, 'name': 'Madrid Terminal', 'timezone': 'Europe/Madrid'})

    def test_a_visit_without_iso_type_still_renders(self):
        unit = ContainerUnit.objects.create(container_number='QZXU1234573', owner=self.owner, iso_type=None)
        ContainerVisit.objects.create(container_number=unit, location=self.location, status='AtYard')
        self.assertIsNone(get_terminal_inventory(self.location)['rows'][0]['iso_type'])


class QueryCountTests(InventoryTestCase):
    def build(self, location, count):
        """``count`` visits with ISO types, slots, CHEs and carrier visits, as bulk inserts."""
        che = self.make_che(f'TT-{location.pk}')
        ib = CarrierVisit.objects.create(name=f'IB-{location.pk}', location=location, vessel_name='V', voyage_number='1')
        ob = CarrierVisit.objects.create(name=f'OB-{location.pk}', location=location, vessel_name='W', voyage_number='2')
        layout = LayoutVersion.objects.create(location=location, version=1)
        asset = LayoutAsset.objects.create(
            layout_version=layout, code='BLOCK01', name='BLOCK01', asset_kind=LayoutAsset.YARD_BLOCK, geometry={},
        )
        grid = StorageGrid.objects.create(layout_asset=asset, name='BLOCK01', max_bays=99, max_rows=99, max_tier=5)
        iso_types = [self.iso] + [
            ISOType.objects.get_or_create(iso_type=code, defaults={'length': ISOType.L40, 'height': ISOType.HHC})[0]
            for code in ('45G1', '42R1')
        ]
        statuses = ['AtYard', 'AtYard', 'Arrived', 'OnEquipment', 'AtQC', 'Preadvised', 'Departed']
        units = [
            ContainerUnit(container_number=f'Q{location.pk % 10}ZU{n:07d}', owner=self.owner,
                          iso_type=iso_types[n % 3])
            for n in range(count)
        ]
        ContainerUnit.objects.bulk_create(units)
        visits = []
        for n, unit in enumerate(units):
            status = statuses[n % len(statuses)]
            visits.append(ContainerVisit(
                container_number=unit, location=location, status=status,
                category='IETSOM'[n % 6],
                ib_carrier=ib if n % 2 else None, ob_carrier=ob if n % 3 == 0 else None,
                current_che=che if status == 'OnEquipment' else None,
                departed_at=timezone.now() if status == 'Departed' else None,
            ))
        ContainerVisit.objects.bulk_create(visits)
        stored = list(ContainerVisit.objects.filter(location=location, status='AtYard'))
        piles = Pile.objects.bulk_create([Pile(storage_grid=grid, bay=n, row=1) for n in range(len(stored))])
        piles = list(Pile.objects.filter(storage_grid=grid))
        Position.objects.bulk_create([
            Position(pile=pile, tier=1, container_visit=visit, is_occupied=True)
            for pile, visit in zip(piles, stored)
        ])

    def queries(self, location, **kwargs):
        with CaptureQueriesContext(connection) as ctx:
            result = get_terminal_inventory(location, **kwargs)
        return len(ctx), result

    def test_query_count_is_flat_from_10_to_1000_rows(self):
        small = make_location('Small')
        big = make_location('Big')
        self.build(small, 10)
        self.build(big, 1000)
        small_queries, small_result = self.queries(small, page_size=1000)
        big_queries, big_result = self.queries(big, page_size=1000, tab=TAB_IN_TERMINAL)
        self.assertGreater(len(small_result['rows']), 3)
        self.assertGreater(len(big_result['rows']), 500)  # 1000 rows in the page: 4 of 7 statuses are in terminal
        self.assertTrue(any(r['yard_slot'] for r in big_result['rows']))
        self.assertTrue(any(r['carrying_che'] for r in big_result['rows']))
        self.assertTrue(any(r['inbound_visit'] and r['outbound_visit'] for r in big_result['rows']))
        self.assertEqual(small_queries, big_queries)
        self.assertEqual(big_queries, 2)  # one aggregate for the tab counts, one for the rows
        # A normal 50-row page over the 1000 rows, every tab, search and a later page.
        for kwargs in (
            {}, {'tab': TAB_INBOUND}, {'tab': TAB_DEPARTED}, {'page': 3}, {'search': 'ZU00001'},
        ):
            with self.subTest(**kwargs):
                count, result = self.queries(big, **kwargs)
                self.assertEqual(count, 2)
                self.assertLessEqual(len(result['rows']), 50)

    def test_the_whole_thousand_rows_come_from_one_query(self):
        big = make_location('Big2')
        self.build(big, 1000)
        total = ContainerVisit.objects.filter(location=big, status__in=['AtYard', 'Arrived', 'OnEquipment', 'AtQC']).count()
        with self.assertNumQueries(2):
            result = get_terminal_inventory(big, page_size=2000)
        self.assertEqual(len(result['rows']), total)
        self.assertEqual(result['counts']['in_terminal'], total)


class InventoryEndpointTests(InventoryTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user('inv-user', password='pw')
        self.url = reverse('terminal_inventory_json', args=[self.location.pk])

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/admin/login/', response['Location'])

    def test_url_is_under_the_terminal(self):
        self.assertEqual(self.url, f'/terminals/{self.location.pk}/inventory.json')

    def test_authenticated_gets_json_with_the_service_shape(self):
        visit = self.make_visit(ContainerVisit.AT_YARD, number='QZXU1234568')
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        data = response.json()
        self.assertEqual(data['tab'], 'in_terminal')
        self.assertEqual(data['rows'][0]['container_visit_id'], visit.pk)
        self.assertEqual(data['counts'], {'in_terminal': 1, 'inbound': 0, 'departed': 0})
        self.assertEqual(data['page_size'], 50)

    def test_query_parameters(self):
        self.make_visit(ContainerVisit.PREADVISED, number='QZXU1111112')
        self.make_visit(ContainerVisit.AT_YARD, number='QZXU2222223')
        self.client.force_login(self.user)
        inbound = self.client.get(self.url, {'tab': 'inbound'}).json()
        self.assertEqual([r['container_number'] for r in inbound['rows']], ['QZXU1111112'])
        found = self.client.get(self.url, {'q': 'zxu2222'}).json()
        self.assertEqual([r['container_number'] for r in found['rows']], ['QZXU2222223'])
        alias = self.client.get(self.url, {'search': 'zxu2222'}).json()
        self.assertEqual(alias['rows'], found['rows'])
        self.assertEqual(self.client.get(self.url, {'page': '9'}).json()['page'], 1)

    def test_invalid_tab_and_page_are_400(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url, {'tab': 'gone'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['valid_tabs'], ['in_terminal', 'inbound', 'departed'])
        for page in ('x', '0', '-2'):
            with self.subTest(page=page):
                self.assertEqual(self.client.get(self.url, {'page': page}).status_code, 400)

    def test_only_get_is_allowed(self):
        self.client.force_login(self.user)
        for method in ('post', 'put', 'patch', 'delete'):
            with self.subTest(method=method):
                self.assertEqual(getattr(self.client, method)(self.url).status_code, 405)

    def test_unknown_or_non_terminal_location_is_404(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('terminal_inventory_json', args=[99999])).status_code, 404)
        vessel = Location.objects.create(name='A vessel', location_type='VL')
        self.assertEqual(self.client.get(reverse('terminal_inventory_json', args=[vessel.pk])).status_code, 404)

    def test_the_endpoint_query_count_is_flat_too(self):
        self.client.force_login(self.user)
        self.make_visit(ContainerVisit.AT_YARD)
        self.client.get(self.url)  # warm up (session, content types)
        with CaptureQueriesContext(connection) as small:
            self.client.get(self.url)
        for _ in range(120):
            self.make_visit(ContainerVisit.AT_YARD)
        with CaptureQueriesContext(connection) as big:
            self.client.get(self.url)
        self.assertEqual(len(small), len(big))
