"""S1b: vessel profile, quay profile, visit berthing and the vessel_profiles snapshot section.

Contract: vault Design/BE-vessel-profile-s1b-s2-contract-2026-12-27.md (accepted at cfc60cb), sections 3, 5, 5.4, 6 and 9 (S1b).
"""
import copy
import json

from django.core.exceptions import ValidationError
from django.test import TestCase

from minitos_core.models import (
    BerthSegment,
    CarrierService,
    CarrierVisit,
    IntegrationOutbox,
    Location,
    Order,
    QuayProfile,
    Site,
    SiteConfigurationSnapshot,
    VesselProfile,
)
from minitos_core.scenarios import reset_scenario
from minitos_core.scenarios.export import scenario_events
from minitos_core.services.discharge_planning import DECK_FIRST_TIER, DEFAULT_SIDE_ALONGSIDE
from minitos_core.services.layout import publish_layout
from minitos_core.services.site_sync import snapshot_checksum
from minitos_core.services.vessel_profiles import bow_direction, vessel_profiles_section

TV_PIONEER = {
    'vessel_name': 'TV PIONEER',
    'loa_m': 366.0, 'beam_m': 51.2, 'draft_m': 15.0,
    'main_deck_above_keel_m': 30.5, 'hatch_coaming_height_m': 2.0, 'tank_top_above_keel_m': 2.0,
    'tier_pitch_m': 2.59, 'row_pitch_m': 2.50, 'bay_pitch_20ft_m': 6.45,
    'deck_rows': 20, 'hold_rows': 18,
    'deck_tier_min': 82, 'deck_tier_max': 94, 'hold_tier_min': 2, 'hold_tier_max': 22,
    'bay_min': 2, 'bay_max': 86,
}

QUAY = {
    'quay_height_above_water_m': 3.5,
    'lane_centre_to_quay_face_m': 20.0,
    'qc_outreach_m': 65.0,
    'qc_lift_above_rail_m': 50.0,
    'qc_lift_below_rail_m': 20.0,
    'waterside_rail_setback_m': 3.0,
    'rail_top_above_quay_m': 0.0,
    'reach_source': 'typical',
}

EXISTING_SNAPSHOT_KEYS = {'schema', 'generated_at', 'enterprise', 'site', 'location', 'layout', 'equipment'}
SCENARIOS = ('import_v1', 'import_100_v1')


def latest_snapshot():
    return SiteConfigurationSnapshot.objects.order_by('-revision').first()


def republish():
    layout = latest_snapshot().layout_version
    publish_layout(layout)
    return latest_snapshot()


class SeededSnapshotTests(TestCase):
    def test_seeded_scenarios_publish_the_tv_pioneer_profile_quay_and_v001_berthing(self):
        for name in SCENARIOS:
            with self.subTest(scenario=name):
                reset_scenario(name)
                snapshot = latest_snapshot()
                payload = snapshot.payload
                self.assertEqual(set(payload) - {'vessel_profiles'}, EXISTING_SNAPSHOT_KEYS)
                self.assertEqual(snapshot.checksum, snapshot_checksum(payload))
                section = payload['vessel_profiles']
                self.assertEqual(section['quay'], {
                    'quay_height_above_water_m': 3.5,
                    'lane_centre_to_quay_face_m': 20.0,
                    'qc_reach': {
                        'outreach_m': 65.0, 'lift_above_rail_m': 50.0, 'lift_below_rail_m': 20.0,
                        'waterside_rail_setback_m': 3.0, 'rail_top_above_quay_m': 0.0, 'source': 'typical',
                    },
                })
                self.assertEqual(section['vessels'], [TV_PIONEER])
                visit = CarrierVisit.objects.get(name='V001')
                self.assertEqual(visit.side_alongside, 'port')
                self.assertEqual(visit.quay_face_to_side_gap_m, 1.5)
                self.assertEqual(len(section['visits']), 1)
                entry = section['visits'][0]
                self.assertEqual(entry['carrier_visit_id'], visit.pk)
                self.assertEqual(entry['visit_name'], 'V001')
                self.assertEqual(entry['vessel_name'], 'TV PIONEER')
                self.assertEqual(entry['side_alongside'], 'port')
                self.assertEqual(entry['quay_face_to_side_gap_m'], 1.5)
                self.assertEqual(entry['status'], 'Arrived')
                self.assertEqual(entry['profile_status'], 'present')
                self.assertEqual(entry['berth'], {
                    'code': 'BERTH-01', 'water_side': 'left', 'axis_heading_deg': 90.0,
                    'start_bollard': {'code': 'QUAY-01.FACE.M003', 'chainage_m': 50.0},
                    'end_bollard': {'code': 'QUAY-01.FACE.M008', 'chainage_m': 175.0},
                })
                self.assertEqual(entry['bow_direction'], {
                    'along_axis': 'decreasing_chainage', 'heading_deg': 270.0, 'compass': 'west',
                })

    def test_published_event_still_carries_only_revision_checksum_and_path(self):
        reset_scenario('import_v1')
        event = IntegrationOutbox.objects.filter(schema='scms.site.configuration.published.v1').latest('created_at')
        self.assertEqual(
            set(event.payload['data']),
            {'configuration_revision', 'layout_version_id', 'lifecycle_status', 'simulation_enabled',
             'snapshot_schema', 'snapshot_checksum', 'snapshot_path'},
        )
        self.assertEqual(event.payload['data']['snapshot_checksum'], latest_snapshot().checksum)

    def test_visit_without_a_profile_is_published_as_missing(self):
        reset_scenario('import_v1')
        visit = CarrierVisit.objects.get(name='V001')
        visit.vessel_name = 'UNKNOWN SHIP'
        visit.save(update_fields=['vessel_name'])
        entry = republish().payload['vessel_profiles']['visits'][0]
        self.assertEqual(entry['profile_status'], 'missing')
        self.assertEqual(entry['vessel_name'], 'UNKNOWN SHIP')
        self.assertEqual(republish().payload['vessel_profiles']['vessels'], [TV_PIONEER])

    def test_empty_vessel_name_is_missing(self):
        reset_scenario('import_v1')
        CarrierVisit.objects.filter(name='V001').update(vessel_name='')
        self.assertEqual(republish().payload['vessel_profiles']['visits'][0]['profile_status'], 'missing')

    def test_vessel_name_is_matched_after_trimming_and_case_sensitively(self):
        reset_scenario('import_v1')
        CarrierVisit.objects.filter(name='V001').update(vessel_name='  TV PIONEER ')
        self.assertEqual(republish().payload['vessel_profiles']['visits'][0]['profile_status'], 'present')
        CarrierVisit.objects.filter(name='V001').update(vessel_name='tv pioneer')
        self.assertEqual(republish().payload['vessel_profiles']['visits'][0]['profile_status'], 'missing')

    def test_recorded_reach_source_is_published_as_recorded(self):
        reset_scenario('import_v1')
        QuayProfile.objects.update(reach_source='recorded')
        reach = republish().payload['vessel_profiles']['quay']['qc_reach']
        self.assertEqual(reach['source'], 'recorded')

    def test_site_without_quay_profile_publishes_quay_null(self):
        reset_scenario('import_v1')
        QuayProfile.objects.all().delete()
        self.assertIsNone(republish().payload['vessel_profiles']['quay'])

    def test_null_side_and_gap_are_published_as_null_and_bow_is_null(self):
        reset_scenario('import_v1')
        CarrierVisit.objects.filter(name='V001').update(side_alongside=None, quay_face_to_side_gap_m=None)
        entry = republish().payload['vessel_profiles']['visits'][0]
        self.assertIsNone(entry['side_alongside'])
        self.assertIsNone(entry['quay_face_to_side_gap_m'])
        self.assertIsNone(entry['bow_direction'])

    def test_visit_without_berth_publishes_null_berth_and_bow(self):
        reset_scenario('import_v1')
        CarrierVisit.objects.filter(name='V001').update(
            planned_berth=None, berth_start_bollard=None, berth_end_bollard=None,
        )
        entry = republish().payload['vessel_profiles']['visits'][0]
        self.assertIsNone(entry['berth'])
        self.assertIsNone(entry['bow_direction'])

    def test_reversed_bollard_direction_does_not_change_the_bow(self):
        reset_scenario('import_v1')
        BerthSegment.objects.filter(code='BERTH-01').update(bollard_direction=BerthSegment.BOLLARDS_REVERSE)
        entry = republish().payload['vessel_profiles']['visits'][0]
        self.assertEqual(entry['bow_direction']['along_axis'], 'decreasing_chainage')

    def test_starboard_alongside_on_the_seeded_berth_points_the_bow_east(self):
        reset_scenario('import_v1')
        CarrierVisit.objects.filter(name='V001').update(side_alongside='starboard')
        entry = republish().payload['vessel_profiles']['visits'][0]
        self.assertEqual(entry['bow_direction'], {
            'along_axis': 'increasing_chainage', 'heading_deg': 90.0, 'compass': 'east',
        })


class DepartedVisitTests(TestCase):
    def _depart(self):
        CarrierVisit.objects.filter(name='V001').update(status=CarrierVisit.DEPARTED)

    def test_departed_visit_with_a_tied_order_stays(self):
        reset_scenario('import_v1')
        from minitos_core.scenarios import run_step
        run_step('import_v1', 'visit-in-operation')
        self.assertTrue(Order.objects.exists())
        self._depart()
        visits = republish().payload['vessel_profiles']['visits']
        self.assertEqual([v['visit_name'] for v in visits], ['V001'])
        self.assertEqual(visits[0]['status'], 'Departed')

    def test_departed_visit_without_tied_orders_is_left_out(self):
        reset_scenario('import_v1')
        self.assertFalse(Order.objects.exists())
        self._depart()
        self.assertEqual(republish().payload['vessel_profiles']['visits'], [])

    def test_non_departed_visit_without_orders_stays(self):
        reset_scenario('import_v1')
        CarrierVisit.objects.filter(name='V001').update(status=CarrierVisit.COMPLETE)
        visits = republish().payload['vessel_profiles']['visits']
        self.assertEqual([v['status'] for v in visits], ['Complete'])


class BowDirectionTests(TestCase):
    def test_four_combinations(self):
        cases = {
            ('left', 'port'): 'decreasing_chainage',
            ('left', 'starboard'): 'increasing_chainage',
            ('right', 'port'): 'increasing_chainage',
            ('right', 'starboard'): 'decreasing_chainage',
        }
        for (water, side), expected in cases.items():
            with self.subTest(water_side=water, side=side):
                self.assertEqual(bow_direction(water, side, 90.0)['along_axis'], expected)

    def test_compass(self):
        self.assertEqual(bow_direction('left', 'port', 90.0), {
            'along_axis': 'decreasing_chainage', 'heading_deg': 270.0, 'compass': 'west',
        })
        self.assertEqual(bow_direction('right', 'port', 350.0)['heading_deg'], 350.0)
        self.assertEqual(bow_direction('left', 'starboard', 350.0)['heading_deg'], 350.0)
        self.assertEqual(bow_direction('left', 'port', 10.0)['heading_deg'], 190.0)

    def test_null_inputs(self):
        self.assertIsNone(bow_direction(None, 'port', 90.0))
        self.assertIsNone(bow_direction('left', None, 90.0))
        self.assertIsNone(bow_direction('', 'port', 90.0))

    def test_unknown_heading_keeps_the_axis_direction(self):
        self.assertEqual(bow_direction('left', 'port', None), {
            'along_axis': 'decreasing_chainage', 'heading_deg': None, 'compass': None,
        })


class VesselProfileValidationTests(TestCase):
    def _profile(self, **changes):
        data = dict(TV_PIONEER)
        data.update(changes)
        return VesselProfile(**data)

    def assertInvalid(self, **changes):
        with self.assertRaises(ValidationError):
            self._profile(**changes).full_clean()

    def test_tv_pioneer_is_valid(self):
        self._profile(source_note='S0').full_clean()

    def test_incomplete_profile_is_rejected(self):
        for field in ('loa_m', 'beam_m', 'draft_m', 'tier_pitch_m', 'deck_rows', 'bay_max'):
            with self.subTest(field=field):
                self.assertInvalid(**{field: None})
        self.assertInvalid(vessel_name='')

    def test_bool_is_rejected_in_numeric_fields(self):
        self.assertInvalid(deck_rows=True)
        self.assertInvalid(beam_m=True)
        self.assertInvalid(draft_m=False)

    def test_range_rules(self):
        self.assertInvalid(deck_tier_min=78)
        self.assertInvalid(hold_tier_max=80)
        self.assertInvalid(hold_tier_min=23)
        self.assertInvalid(deck_tier_min=83)
        self.assertInvalid(hold_rows=20 + 2)
        self.assertInvalid(deck_rows=21, hold_rows=18)
        self.assertInvalid(beam_m=40.0)
        self.assertInvalid(draft_m=31.0)
        self.assertInvalid(tank_top_above_keel_m=31.0)
        self.assertInvalid(tier_pitch_m=0.0)
        self.assertInvalid(bay_min=-1)

    def test_vessel_name_is_unique(self):
        VesselProfile.objects.create(**TV_PIONEER)
        with self.assertRaises(Exception):
            VesselProfile.objects.create(**TV_PIONEER)


class QuayProfileValidationTests(TestCase):
    def setUp(self):
        reset_scenario('import_v1')
        self.site = Site.objects.get()

    def _quay(self, **changes):
        data = dict(QUAY)
        data.update(changes)
        return QuayProfile(site=self.site, **data)

    def assertInvalid(self, **changes):
        with self.assertRaises(ValidationError):
            self._quay(**changes).full_clean(validate_unique=False)

    def test_seeded_quay_is_valid_with_rail_top_zero(self):
        quay = QuayProfile.objects.get(site=self.site)
        quay.full_clean()
        self.assertEqual(quay.rail_top_above_quay_m, 0.0)
        self.assertEqual(quay.reach_source, 'typical')

    def test_rules(self):
        self.assertInvalid(quay_height_above_water_m=0.0)
        self.assertInvalid(lane_centre_to_quay_face_m=-1.0)
        self.assertInvalid(qc_outreach_m=0.0)
        self.assertInvalid(qc_lift_above_rail_m=0.0)
        self.assertInvalid(qc_lift_below_rail_m=-1.0)
        self.assertInvalid(waterside_rail_setback_m=-1.0)
        self.assertInvalid(reach_source='guessed')
        self.assertInvalid(qc_outreach_m=None)
        self.assertInvalid(rail_top_above_quay_m=None)
        self.assertInvalid(qc_outreach_m=True)
        self.assertInvalid(rail_top_above_quay_m=float('nan'))
        # outreach limit = 20 - 3 + 2 = 19 <= lane 20
        self.assertInvalid(qc_outreach_m=2.0)

    def test_negative_rail_top_is_allowed(self):
        self._quay(rail_top_above_quay_m=-0.5).full_clean(validate_unique=False)

    def test_one_quay_profile_per_site(self):
        with self.assertRaises(Exception):
            QuayProfile.objects.create(site=self.site, **QUAY)


class CarrierVisitBerthingValidationTests(TestCase):
    def setUp(self):
        reset_scenario('import_v1')
        self.visit = CarrierVisit.objects.get(name='V001')

    def test_gap_zero_is_accepted(self):
        self.visit.quay_face_to_side_gap_m = 0.0
        self.visit.full_clean()

    def test_negative_gap_is_rejected(self):
        self.visit.quay_face_to_side_gap_m = -0.1
        with self.assertRaises(ValidationError):
            self.visit.full_clean()

    def test_bool_gap_is_rejected(self):
        self.visit.quay_face_to_side_gap_m = True
        with self.assertRaises(ValidationError):
            self.visit.full_clean()

    def test_null_side_and_gap_are_accepted(self):
        # Before the first snapshot, while the berthing side can still change.
        SiteConfigurationSnapshot.objects.all().delete()
        self.visit.side_alongside = None
        self.visit.quay_face_to_side_gap_m = None
        self.visit.full_clean()

    def test_unknown_side_is_rejected(self):
        self.visit.side_alongside = 'middle'
        with self.assertRaises(ValidationError):
            self.visit.full_clean()


class BerthValidationUnchangedTests(TestCase):
    def setUp(self):
        reset_scenario('import_v1')

    def _service(self, length):
        from minitos_core.serializers import CarrierServiceSerializer
        visit = CarrierVisit.objects.get(name='V001')
        data = {
            'name': f'SVC-{length}',
            'carrier_service_type': CarrierService.VESSEL,
            'location': visit.location_id,
            'default_berth': visit.planned_berth_id,
            'default_start_bollard': visit.berth_start_bollard_id,
            'vessel_length_m': length,
            'start_date': '2026-12-01',
        }
        serializer = CarrierServiceSerializer(data=data)
        return serializer

    def test_seeds_create_no_carrier_service_and_write_no_vessel_length(self):
        for name in SCENARIOS:
            with self.subTest(scenario=name):
                reset_scenario(name)
                self.assertFalse(CarrierService.objects.exists())
                self.assertTrue(VesselProfile.objects.filter(vessel_name='TV PIONEER', loa_m=366.0).exists())

    def test_length_that_fits_the_300_m_berth_succeeds(self):
        serializer = self._service(100.0)
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_length_that_does_not_fit_fails_with_the_same_message(self):
        serializer = self._service(400.0)
        self.assertFalse(serializer.is_valid())
        self.assertIn(
            'The vessel does not fit between the initial bollard and the end of the berth segment.',
            json.dumps(serializer.errors),
        )
        # 366 m from bollard 3 (chainage 50) ends past the 300 m quay.
        serializer = self._service(366.0)
        self.assertFalse(serializer.is_valid())


class UnchangedBehaviourTests(TestCase):
    def test_planner_constants_unchanged(self):
        self.assertEqual(DEFAULT_SIDE_ALONGSIDE, 'port')
        self.assertEqual(DECK_FIRST_TIER, 50)

    def _release_flow(self, name):
        document = scenario_events(name)
        orders = list(Order.objects.order_by('pk').values())
        return document, orders

    def test_seeded_release_flow_is_unchanged_apart_from_the_snapshot_key(self):
        from unittest import mock
        from minitos_core.scenarios.base import _canonical_value

        def comparable(document, orders):
            events = copy.deepcopy(document['events'])
            snapshot = copy.deepcopy(document['snapshot_document'])
            snapshot.pop('checksum', None)
            snapshot['payload'].pop('vessel_profiles', None)
            return _canonical_value({'events': events, 'snapshot': snapshot, 'orders': orders})

        for name in SCENARIOS:
            with self.subTest(scenario=name):
                # Same seed with the S1b seeding disabled: the state before S1b.
                with mock.patch(
                    'minitos_core.services.vessel_profiles.seed_vessel_profiles', lambda site, visit: None,
                ):
                    before_doc, before_orders = self._release_flow(name)
                before_section = before_doc['snapshot_document']['payload']['vessel_profiles']
                self.assertEqual(before_section['vessels'], [])
                self.assertIsNone(before_section['quay'])

                after_doc, after_orders = self._release_flow(name)
                after_snapshot = after_doc['snapshot_document']['payload']
                self.assertIn('vessel_profiles', after_snapshot)
                self.assertEqual(after_snapshot['vessel_profiles']['visits'][0]['profile_status'], 'present')

                self.assertTrue(before_orders)
                self.assertEqual(comparable(after_doc, after_orders), comparable(before_doc, before_orders))
                released = after_doc['events']['scms.order.released.v1']['payload']
                self.assertNotIn('vessel_profiles', json.dumps(released))
                self.assertEqual(set(after_snapshot) - {'vessel_profiles'}, EXISTING_SNAPSHOT_KEYS)


class FollowUpBowAndSiteTests(TestCase):
    """QA PR #216 n-4 and n-5."""

    def test_compass_sector_boundaries(self):
        # Starboard alongside on a left-water berth: the bow points along the axis heading.
        cases = [
            (112.4, 'east'),
            (112.5, 'south-east'),
            (157.5, 'south'),
            (22.4, 'north'),
            (22.5, 'north-east'),
            (337.5, 'north'),
        ]
        for heading, compass in cases:
            with self.subTest(heading=heading):
                self.assertEqual(bow_direction('left', 'starboard', heading), {
                    'along_axis': 'increasing_chainage', 'heading_deg': heading, 'compass': compass,
                })

    def test_heading_outside_0_to_360_is_normalised(self):
        cases = [
            ('starboard', 450.0, 'increasing_chainage', 90.0, 'east'),
            ('starboard', -90.0, 'increasing_chainage', 270.0, 'west'),
            ('starboard', 360.0, 'increasing_chainage', 0.0, 'north'),
            ('port', 450.0, 'decreasing_chainage', 270.0, 'west'),
            ('port', -90.0, 'decreasing_chainage', 90.0, 'east'),
        ]
        for side, heading, along, expected, compass in cases:
            with self.subTest(side=side, heading=heading):
                self.assertEqual(bow_direction('left', side, heading), {
                    'along_axis': along, 'heading_deg': expected, 'compass': compass,
                })

class SiteIsolationTests(TestCase):
    def _site(self, original, code):
        location = Location.objects.create(name=code, location_type=Location.TL)
        return Site.objects.create(enterprise=original.enterprise, location=location, code=code)

    def test_each_site_lists_only_its_own_visits_and_quay(self):
        reset_scenario('import_v1')
        first = Site.objects.get()
        second = self._site(first, 'second-site')
        empty = self._site(first, 'site-without-quay')
        other_visit = CarrierVisit.objects.create(
            name='V002', location=second.location, visit_type=CarrierVisit.VESSEL,
            status=CarrierVisit.ARRIVED, vessel_name='TV PIONEER',
        )
        other_quay = {**QUAY, 'quay_height_above_water_m': 4.25, 'lane_centre_to_quay_face_m': 21.0}
        QuayProfile.objects.create(site=second, **other_quay)

        first_section = vessel_profiles_section(first)
        second_section = vessel_profiles_section(second)
        empty_section = vessel_profiles_section(empty)

        self.assertEqual([v['visit_name'] for v in first_section['visits']], ['V001'])
        self.assertEqual([v['carrier_visit_id'] for v in second_section['visits']], [other_visit.pk])
        self.assertEqual([v['visit_name'] for v in second_section['visits']], ['V002'])
        self.assertEqual(empty_section['visits'], [])

        self.assertIsNotNone(first_section['quay'])
        self.assertIsNotNone(second_section['quay'])
        self.assertEqual(first_section['quay']['quay_height_above_water_m'], 3.5)
        self.assertEqual(first_section['quay']['lane_centre_to_quay_face_m'], 20.0)
        self.assertEqual(second_section['quay']['quay_height_above_water_m'], 4.25)
        self.assertEqual(second_section['quay']['lane_centre_to_quay_face_m'], 21.0)
        self.assertIsNone(empty_section['quay'])

        # Republishing the first site keeps the other site's data out of its snapshot.
        published = republish()
        self.assertEqual(published.payload['vessel_profiles'], first_section)


class FollowUpValidationBoundaryTests(TestCase):
    """QA PR #216 n-6."""

    FLOAT_FIELDS = (
        'loa_m', 'beam_m', 'draft_m', 'main_deck_above_keel_m', 'hatch_coaming_height_m',
        'tank_top_above_keel_m', 'tier_pitch_m', 'row_pitch_m', 'bay_pitch_20ft_m',
    )

    def setUp(self):
        reset_scenario('import_v1')
        self.site = Site.objects.get()

    def assertProfileInvalid(self, field, **changes):
        with self.assertRaises(ValidationError) as caught:
            VesselProfile(**{**TV_PIONEER, **changes}).full_clean(validate_unique=False)
        self.assertIn(field, caught.exception.error_dict)

    def assertValid(self, obj):
        try:
            obj.full_clean(validate_unique=False)
        except ValidationError as exc:
            self.fail(f'Expected a valid profile, got {exc.message_dict}')

    def assertProfileValid(self, **changes):
        self.assertValid(VesselProfile(**{**TV_PIONEER, **changes}))

    def assertQuayInvalid(self, field, **changes):
        with self.assertRaises(ValidationError) as caught:
            QuayProfile(site=self.site, **{**QUAY, **changes}).full_clean(validate_unique=False)
        self.assertIn(field, caught.exception.error_dict)

    def test_non_finite_vessel_profile_floats_are_rejected(self):
        for field in self.FLOAT_FIELDS:
            for value in (float('inf'), float('-inf'), float('nan')):
                with self.subTest(field=field, value=value):
                    self.assertProfileInvalid(field, **{field: value})

    def test_tank_top_equal_to_main_deck_is_rejected(self):
        self.assertProfileInvalid('tank_top_above_keel_m', tank_top_above_keel_m=30.5, draft_m=1.0)
        self.assertProfileValid(tank_top_above_keel_m=30.49, draft_m=1.0)

    def test_draft_equal_to_main_deck_is_rejected(self):
        self.assertProfileInvalid('draft_m', draft_m=30.5)
        self.assertProfileValid(draft_m=30.49)

    def test_hold_rows_may_equal_deck_rows(self):
        self.assertProfileValid(deck_rows=20, hold_rows=20)
        self.assertProfileInvalid('hold_rows', deck_rows=20, hold_rows=22)

    def test_bay_min_may_equal_bay_max(self):
        self.assertProfileValid(bay_min=33, bay_max=33)
        self.assertProfileInvalid('bay_min', bay_min=34, bay_max=33)

    def test_outer_rows_must_be_inside_the_beam(self):
        # (20 - 1) * 2.5 = 47.5: the outer row centres lie on the hull sides.
        self.assertProfileInvalid('beam_m', beam_m=47.5)
        self.assertProfileValid(beam_m=47.52)

    def test_lift_below_rail_may_be_zero(self):
        self.assertValid(QuayProfile(site=self.site, **{**QUAY, 'qc_lift_below_rail_m': 0.0}))
        self.assertQuayInvalid('qc_lift_below_rail_m', qc_lift_below_rail_m=-0.01)

    def test_outreach_must_extend_beyond_the_quay_face(self):
        # 20 - 3 + 3 = 20, exactly the lane offset.
        self.assertQuayInvalid('qc_outreach_m', qc_outreach_m=3.0)
        self.assertValid(QuayProfile(site=self.site, **{**QUAY, 'qc_outreach_m': 3.01}))
