"""Scenario-defined berthing side and the #242 review follow-ups.

* The scenario definition may give each seeded carrier visit a berthing side
  ("port" or "starboard"); scenario reset writes it before the first snapshot,
  so a starboard demo needs no manual step. Omitted visits stay port.
* TL PR #242 n-1 (vault 07d19fd): warn when planning defaults to port because
  the side is missing or invalid; expose side_alongside read-only on the
  carrier-visit API.
* QA PR #242 m-1 (vault 9b18814): the same-side fast path of
  CarrierVisit.save() locks the visit row.
* QA PR #242 m-3 (vault 9b18814): the lock message and SCENARIO_RESET.md point
  at the scenario's berthing side instead of "reset the scenario".
* QA PR #242 m-4 (vault 9b18814): a concurrent test for the site_sync
  visit-row lock.
"""

import io
import threading
import time
from pathlib import Path
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections, transaction
from django.db.models import QuerySet
from django.test import TransactionTestCase
from django.urls import reverse

from minitos_core import scenarios
from minitos_core.models import CarrierVisit, Order, Site, SiteConfigurationSnapshot
from minitos_core.scenarios import import_100_v1, import_v1, reset_scenario, run_step
from minitos_core.scenarios.base import canonical_checksum, canonical_dump
from minitos_core.services import site_sync
from minitos_core.services.discharge_planning import plan_visit_discharge
from minitos_core.test_berthing_side_lock import BerthingSideLockTests
from minitos_core.test_discharge_sequence import DischargeSequenceTestBase

DOC = Path(__file__).resolve().parents[3] / 'docs' / 'SCENARIO_RESET.md'


def snapshot_sides():
    sides = []
    for snapshot in SiteConfigurationSnapshot.objects.order_by('revision'):
        section = snapshot.payload.get('vessel_profiles') or {}
        sides.append([entry.get('side_alongside') for entry in section.get('visits') or []])
    return sides


class ScenarioBerthingSideTests(TransactionTestCase):
    def visit(self):
        return CarrierVisit.objects.get(name=import_v1.VISIT_NAME)

    def test_existing_scenarios_seed_port_and_keep_their_checksum(self):
        for name in ('import_v1', 'import_100_v1'):
            with self.subTest(scenario=name):
                reset_scenario(name)
                self.assertEqual(self.visit().side_alongside, 'port')
                self.assertEqual(snapshot_sides(), [['port']])
        reset_scenario('import_v1')
        default_checksum = canonical_checksum(canonical_dump())
        reset_scenario('import_v1', berthing_sides={'V001': 'port'})
        self.assertEqual(canonical_checksum(canonical_dump()), default_checksum)

    def test_scenario_definition_seeds_starboard_before_the_first_snapshot(self):
        for module, name in ((import_v1, 'import_v1'), (import_100_v1, 'import_100_v1')):
            with self.subTest(scenario=name), mock.patch.object(
                module, 'BERTHING_SIDES', {'V001': 'starboard'}, create=True,
            ):
                reset_scenario(name)
                self.assertEqual(self.visit().side_alongside, 'starboard')
                # Every snapshot, including the first one written by reset, records starboard.
                self.assertEqual(snapshot_sides(), [['starboard']])

    def test_starboard_scenario_plans_from_the_starboard_side(self):
        reset_scenario('import_v1', containers=3, berthing_sides={'V001': 'starboard'})
        run_step('import_v1', 'visit-in-operation')
        orders = Order.objects.filter(order_type=Order.MOVE_IN).select_related('from_position').order_by('priority')
        rows = [int(order.from_position.logical_address['row']) for order in orders]
        self.assertEqual(len(rows), 3)
        # Starboard alongside: the quay-side row is the odd (starboard) row.
        self.assertEqual(rows, sorted(rows, key=lambda row: (row % 2 == 0, -row if row % 2 else row)))
        self.assertEqual(self.visit().side_alongside, 'starboard')

    def test_reset_override_wins_over_the_scenario_definition(self):
        with mock.patch.object(import_v1, 'BERTHING_SIDES', {'V001': 'starboard'}, create=True):
            reset_scenario('import_v1', berthing_sides={'V001': 'port'})
            self.assertEqual(self.visit().side_alongside, 'port')
        reset_scenario('import_v1', berthing_sides={'V001': 'starboard'})
        self.assertEqual(self.visit().side_alongside, 'starboard')
        self.assertEqual(snapshot_sides(), [['starboard']])

    def test_invalid_sides_are_refused_before_anything_is_wiped(self):
        reset_scenario('import_v1')
        before = canonical_checksum(canonical_dump())
        for bad in ({'V001': 'Starboard'}, {'V001': 'middle'}, {'V001': ''}, {'V001': None},
                    {'V999': 'starboard'}, ['starboard'], {'V001': 'STARBOARD'}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    reset_scenario('import_v1', berthing_sides=bad)
                self.assertEqual(canonical_checksum(canonical_dump()), before)
        with mock.patch.object(import_v1, 'BERTHING_SIDES', {'V001': 'left'}, create=True):
            with self.assertRaises(ValueError):
                reset_scenario('import_v1')
        self.assertEqual(canonical_checksum(canonical_dump()), before)

    def test_command_side_alongside_option(self):
        out = io.StringIO()
        call_command('scenario_reset', 'import_v1', '--noinput', '--side-alongside', 'starboard', stdout=out)
        self.assertEqual(self.visit().side_alongside, 'starboard')
        self.assertIn('starboard', out.getvalue())
        call_command('scenario_reset', 'import_v1', '--noinput', stdout=io.StringIO())
        self.assertEqual(self.visit().side_alongside, 'port')
        with self.assertRaises(CommandError):
            call_command('scenario_reset', 'import_v1', '--noinput', '--side-alongside', 'middle', stdout=io.StringIO())
        self.assertEqual(self.visit().side_alongside, 'port')

    def test_starboard_reset_then_side_is_locked_as_starboard(self):
        reset_scenario('import_v1', berthing_sides={'V001': 'starboard'})
        visit = self.visit()
        visit.side_alongside = 'port'
        with self.assertRaises(ValidationError):
            visit.save()
        self.assertEqual(self.visit().side_alongside, 'starboard')


class UnknownSideWarningTests(DischargeSequenceTestBase):
    """TL PR #242 n-1 (vault 07d19fd)."""

    def set_side(self, side):
        CarrierVisit.objects.filter(pk=self.visit.pk).update(side_alongside=side)
        self.visit.refresh_from_db()

    def test_planning_warns_when_the_side_is_missing(self):
        for missing in (None, ''):
            with self.subTest(side=missing):
                self.set_side(missing)
                Order.objects.filter(order_type=Order.MOVE_IN).delete()
                with self.assertLogs('minitos_core.services.discharge_planning', level='WARNING') as logs:
                    plan_visit_discharge(self.visit)
                text = '\n'.join(logs.output)
                self.assertIn(self.visit.name, text)
                self.assertIn('no berthing side', text)
                self.assertIn('port', text)

    def test_planning_warns_separately_for_an_invalid_side(self):
        self.set_side('middle')
        with self.assertLogs('minitos_core.services.discharge_planning', level='WARNING') as logs:
            plan_visit_discharge(self.visit)
        text = '\n'.join(logs.output)
        self.assertIn('middle', text)
        self.assertNotIn('no berthing side', text)

    def test_known_sides_do_not_warn(self):
        for side in ('port', 'starboard'):
            with self.subTest(side=side):
                self.set_side(side)
                Order.objects.filter(order_type=Order.MOVE_IN).delete()
                with mock.patch('minitos_core.services.discharge_planning.logger') as logger:
                    plan_visit_discharge(self.visit)
                logger.warning.assert_not_called()

    def test_replan_warns_once_per_planning_call(self):
        self.set_side(None)
        plan_visit_discharge(self.visit)
        victim = Order.objects.filter(order_type=Order.MOVE_IN).order_by('priority').last()
        victim.status = Order.CANCELLED
        victim.save(update_fields=['status'])
        with self.assertLogs('minitos_core.services.discharge_planning', level='WARNING') as logs:
            plan_visit_discharge(CarrierVisit.objects.get(pk=self.visit.pk))
        self.assertEqual(len([line for line in logs.output if 'no berthing side' in line]), 1)


class CarrierVisitApiSideTests(BerthingSideLockTests):
    """TL carried follow-up: expose side_alongside read-only on the API."""

    def test_api_exposes_side_alongside_read_only(self):
        response = self.client.get(self.api_url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['side_alongside'], 'port')
        CarrierVisit.objects.filter(pk=self.visit.pk).update(side_alongside='starboard')
        self.assertEqual(self.client.get(self.api_url()).json()['side_alongside'], 'starboard')
        listing = self.client.get(reverse('minitos_core:carrier-visit-list', kwargs={
            'location_pk': self.visit.location_id,
        }))
        rows = listing.json()['results'] if isinstance(listing.json(), dict) else listing.json()
        self.assertEqual([row['side_alongside'] for row in rows], ['starboard'])

    def test_api_write_of_side_alongside_is_still_ignored_before_the_lock(self):
        response = self.api('starboard')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertEqual(self.stored(), 'port')


class SameSideFastPathLockTests(BerthingSideLockTests):
    """QA PR #242 m-1 (vault 9b18814)."""

    def test_same_side_full_save_locks_the_visit_row(self):
        stale = self.fresh()
        # save() goes through .using(), which clones the manager, so watch QuerySet.
        with mock.patch.object(
            QuerySet, 'select_for_update', autospec=True, side_effect=QuerySet.select_for_update,
        ) as lock:
            stale.voyage_number = 'SAME-SIDE'
            stale.save()
        locked = [call.args[0].model for call in lock.call_args_list]
        self.assertIn(CarrierVisit, locked, 'a same-side full save did not lock the visit row')
        self.assertEqual(self.fresh().voyage_number, 'SAME-SIDE')

    def test_stale_same_side_save_does_not_restore_the_old_side(self):
        # The interleaving QA reproduced: the stale instance loaded the visit as
        # port; another writer then set starboard, published and planned.
        stale = self.fresh()
        other = self.fresh()
        other.side_alongside = 'starboard'
        other.save()
        self.publish()
        self.plan()
        stale.voyage_number = 'STALE-A'
        with self.assertRaises(ValidationError):
            stale.save()
        self.assertEqual(self.stored(), 'starboard')
        self.assertNotEqual(self.fresh().voyage_number, 'STALE-A')

class LockWordingTests(BerthingSideLockTests):
    """QA PR #242 m-3 (vault 9b18814)."""

    def message(self):
        self.publish()
        visit = self.fresh()
        visit.side_alongside = 'starboard'
        try:
            visit.save()
        except ValidationError as error:
            return ' '.join(error.message_dict['side_alongside'])
        self.fail('locked side change was accepted')

    def test_lock_message_points_at_the_scenario_berthing_side(self):
        text = self.message()
        self.assertNotIn('or reset the scenario', text)
        self.assertIn('berthing side in the scenario', text)
        self.assertIn('reset', text)

    def test_scenario_reset_doc_describes_the_scenario_berthing_side(self):
        text = DOC.read_text()
        self.assertNotIn('or reset the scenario', text)
        self.assertIn('BERTHING_SIDES', text)
        self.assertIn('--side-alongside', text)


def _pg_lock_waiters():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
        )
        return cursor.fetchone()[0]


class SiteSyncVisitLockConcurrencyTests(TransactionTestCase):
    """QA PR #242 m-4 (vault 9b18814): publication waits for the visit-row lock.

    PostgreSQL only: the interleaving needs row locks. On other databases the
    test still checks that publication locks the vessel visits, so it never
    skips (D-147).
    """

    def setUp(self):
        reset_scenario('import_v1', containers=1)
        self.visit = CarrierVisit.objects.get(name=import_v1.VISIT_NAME)
        self.layout = SiteConfigurationSnapshot.objects.get().layout_version

    def test_publication_locks_the_vessel_visits(self):
        manager = CarrierVisit.objects
        with mock.patch.object(manager, 'select_for_update', wraps=manager.select_for_update) as lock:
            site_sync.publish_site_configuration(self.layout)
        self.assertGreaterEqual(lock.call_count, 1, 'publication did not lock the vessel visits')

    def test_publication_waits_while_another_connection_holds_the_visit_lock(self):
        if connection.vendor != 'postgresql':
            # SQLite has no row locks: check the lock call instead of skipping.
            manager = CarrierVisit.objects
            with mock.patch.object(manager, 'select_for_update', wraps=manager.select_for_update) as lock:
                site_sync.publish_site_configuration(self.layout)
            self.assertGreaterEqual(lock.call_count, 1)
            return
        locked, release = threading.Event(), threading.Event()
        errors, done = {}, threading.Event()
        revisions = SiteConfigurationSnapshot.objects.count()

        def holder():
            connections.close_all()
            try:
                with transaction.atomic():
                    CarrierVisit.objects.select_for_update().get(pk=self.visit.pk)
                    locked.set()
                    release.wait(60)
            except Exception as exc:  # noqa: BLE001 - reported below
                errors['holder'] = exc
                locked.set()
            finally:
                connections.close_all()

        def publisher():
            connections.close_all()
            try:
                site_sync.publish_site_configuration(self.layout)
            except Exception as exc:  # noqa: BLE001 - reported below
                errors['publisher'] = exc
            finally:
                done.set()
                connections.close_all()

        holder_thread = threading.Thread(target=holder)
        holder_thread.start()
        publisher_thread = None
        try:
            self.assertTrue(locked.wait(10), 'the holder did not get the row lock')
            self.assertEqual(errors, {}, errors)
            publisher_thread = threading.Thread(target=publisher)
            publisher_thread.start()
            deadline = time.monotonic() + 20
            blocked = False
            while time.monotonic() < deadline:
                if _pg_lock_waiters():
                    blocked = True
                    break
                if done.is_set():
                    break
                time.sleep(0.02)
            self.assertTrue(blocked, f'publication did not wait for the visit-row lock: {errors}')
            self.assertFalse(done.is_set())
            self.assertEqual(SiteConfigurationSnapshot.objects.count(), revisions)
        finally:
            release.set()
            holder_thread.join(30)
            if publisher_thread is not None:
                publisher_thread.join(60)
        self.assertFalse(publisher_thread.is_alive(), 'publication hung after the lock was released')
        self.assertEqual(errors, {}, errors)
        self.assertEqual(SiteConfigurationSnapshot.objects.count(), revisions + 1)
