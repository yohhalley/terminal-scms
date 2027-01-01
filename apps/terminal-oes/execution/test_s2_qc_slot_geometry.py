"""S2: vessel slot-to-metres conversion and vessel cross-section (OES).

Contract: vault Design/BE-vessel-profile-s1b-s2-contract-2026-12-27.md (accepted at
cfc60cb, re-review f637602), sections 4, 5.3, 7, 8 and 9 (S2).

Fixtures match the shapes as implemented:
- vessel_slot: S1 (PR #214), {"bay", "row", "tier", "stow", "deck_or_hold"}.
- vessel_profiles: S1b (PR #216), copied from its OES replay fixture
  apps/terminal-oes/execution/fixtures/scenario_import_v1_events.json.
"""
import copy
import json
from pathlib import Path

from django.test import SimpleTestCase

from execution.services.qc_slot_geometry import (
    coaming_top_m,
    convert_vessel_slot,
    slot_top,
    vessel_cross_section,
)

OES_FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'scenario_import_v1_events.json'

# vessel_profiles as published by S1b for import_v1 (PR #216 fixture).
VESSEL_PROFILES = {
    "quay": {
        "lane_centre_to_quay_face_m": 20.0,
        "qc_reach": {
            "lift_above_rail_m": 50.0,
            "lift_below_rail_m": 20.0,
            "outreach_m": 65.0,
            "rail_top_above_quay_m": 0.0,
            "source": "typical",
            "waterside_rail_setback_m": 3.0,
        },
        "quay_height_above_water_m": 3.5,
    },
    "vessels": [
        {
            "bay_max": 86, "bay_min": 2, "bay_pitch_20ft_m": 6.45, "beam_m": 51.2,
            "deck_rows": 20, "deck_tier_max": 94, "deck_tier_min": 82, "draft_m": 15.0,
            "hatch_coaming_height_m": 2.0, "hold_rows": 18, "hold_tier_max": 22,
            "hold_tier_min": 2, "loa_m": 366.0, "main_deck_above_keel_m": 30.5,
            "row_pitch_m": 2.5, "tank_top_above_keel_m": 2.0, "tier_pitch_m": 2.59,
            "vessel_name": "TV PIONEER",
        }
    ],
    "visits": [
        {
            "berth": {
                "axis_heading_deg": 90.0,
                "code": "BERTH-01",
                "end_bollard": {"chainage_m": 175.0, "code": "QUAY-01.FACE.M008"},
                "start_bollard": {"chainage_m": 50.0, "code": "QUAY-01.FACE.M003"},
                "water_side": "left",
            },
            "bow_direction": {"along_axis": "decreasing_chainage", "compass": "west", "heading_deg": 270.0},
            "carrier_visit_id": 1,
            "profile_status": "present",
            "quay_face_to_side_gap_m": 1.5,
            "side_alongside": "port",
            "status": "Arrived",
            "vessel_name": "TV PIONEER",
            "visit_name": "V001",
        }
    ],
}

SLOT = {"bay": 33, "row": 6, "tier": 82, "stow": "0330682", "deck_or_hold": "deck"}


def profiles():
    return copy.deepcopy(VESSEL_PROFILES)


def slot(**changes):
    data = dict(SLOT)
    data.update(changes)
    if 'stow' not in changes and all(isinstance(data[k], int) and not isinstance(data[k], bool) for k in ('bay', 'row', 'tier')):
        data['stow'] = f"{data['bay']:03d}{data['row']:02d}{data['tier']:02d}"
    return data


def convert(vessel_slot=SLOT, ids=(1,), section=None):
    return convert_vessel_slot(vessel_slot, list(ids) if isinstance(ids, tuple) else ids, profiles() if section is None else section)


class FixtureShapeTests(SimpleTestCase):
    def fixture_section(self):
        document = json.loads(OES_FIXTURE.read_text())
        payload = document['snapshot_document']['payload']
        self.assertIn('vessel_profiles', payload)
        section = payload['vessel_profiles']
        self.assertIsInstance(section, dict)
        return section

    def test_fixture_matches_the_s1b_fixture(self):
        section = self.fixture_section()
        self.assertEqual(section, VESSEL_PROFILES)
        # Compare through S2 as well, so the published shape keeps giving the same geometry.
        ids = [visit['carrier_visit_id'] for visit in section['visits']]
        self.assertEqual(len(ids), 1)
        slots = [
            SLOT,
            slot(tier=2, deck_or_hold='hold'),
            slot(bay=86),
        ]
        for vessel_slot in slots:
            with self.subTest(vessel_slot=vessel_slot):
                result = convert_vessel_slot(vessel_slot, ids, section)
                self.assertEqual(result['flags'], [])
                self.assertIsNotNone(result['pick_height_m'])
                self.assertIsNotNone(result['trolley_offset_m'])
                self.assertEqual(result, convert_vessel_slot(vessel_slot, [1], profiles()))
        deck = convert_vessel_slot(SLOT, ids, section)
        self.assertEqual((deck['pick_height_m'], deck['trolley_offset_m']), (16.59, 40.85))
        cross = vessel_cross_section(ids, section)
        self.assertEqual(cross['flags'], [])
        self.assertIsNotNone(cross['cross_section'])
        self.assertEqual(cross, vessel_cross_section([1], profiles()))
        self.assertEqual(coaming_top_m(ids, section), {'coaming_top_m': 14.0, 'flags': []})
        self.assertEqual(slot_top(33, 6, 82, ids, section), {
            'slot_top_m': 16.59, 'below_deck': False, 'flags': [],
        })


class SlotConversionTests(SimpleTestCase):
    def test_seeded_slot(self):
        result = convert()
        self.assertEqual(result['pick_height_m'], 16.59)
        self.assertEqual(result['trolley_offset_m'], 40.85)
        self.assertIs(result['below_deck'], False)
        self.assertEqual(result['bay_size'], '20ft')
        self.assertEqual(result['bay_offset_m'], 99.975)
        self.assertEqual(result['vessel_name'], 'TV PIONEER')
        self.assertEqual(result['side_alongside'], 'port')
        self.assertEqual(result['bow_direction'], {
            'along_axis': 'decreasing_chainage', 'heading_deg': 270.0, 'compass': 'west',
        })
        self.assertEqual(result['reach'], {
            'outreach_limit_m': 82.0, 'max_spreader_height_m': 50.0,
            'min_spreader_height_m': -20.0, 'source': 'typical',
        })
        self.assertEqual(result['flags'], [])

    def test_deck_tier_tops(self):
        expected = {82: 16.59, 84: 19.18, 86: 21.77, 88: 24.36, 90: 26.95, 92: 29.54, 94: 32.13}
        for tier, top in expected.items():
            with self.subTest(tier=tier):
                result = convert(slot(tier=tier))
                self.assertEqual(result['pick_height_m'], top)
                self.assertIs(result['below_deck'], False)

    def test_hold_tier_tops(self):
        expected = {2: -13.91, 6: -8.73, 12: -0.96, 14: 1.63, 22: 11.99}
        for tier, top in expected.items():
            with self.subTest(tier=tier):
                result = convert(slot(tier=tier, deck_or_hold='hold'))
                self.assertEqual(result['pick_height_m'], top)
                self.assertIs(result['below_deck'], True)
                self.assertEqual(result['flags'], [])

    def test_port_alongside_row_offsets(self):
        expected = {20: 23.35, 8: 38.35, 6: 40.85, 4: 43.35, 2: 45.85, 1: 48.35, 19: 70.85}
        for row, offset in expected.items():
            with self.subTest(row=row):
                self.assertEqual(convert(slot(row=row))['trolley_offset_m'], offset)

    def test_starboard_alongside_mirrors_rows(self):
        section = profiles()
        section['visits'][0]['side_alongside'] = 'starboard'
        self.assertEqual(convert(slot(row=19), section=section)['trolley_offset_m'], 23.35)
        self.assertEqual(convert(slot(row=20), section=section)['trolley_offset_m'], 70.85)
        self.assertEqual(convert(slot(row=6), section=section)['trolley_offset_m'], round(20.0 + 1.5 + (51.2 - 19.35), 3))

    def test_even_bay_is_40ft_at_the_centre_of_its_halves(self):
        result = convert(slot(bay=34))
        self.assertEqual(result['bay_size'], '40ft')
        self.assertEqual(result['bay_offset_m'], round((convert(slot(bay=33))['bay_offset_m'] + convert(slot(bay=35))['bay_offset_m']) / 2, 3))
        self.assertEqual(convert(slot(bay=2))['bay_offset_m'], 0.0)
        self.assertEqual(convert(slot(bay=3))['bay_offset_m'], 3.225)

    def test_last_bay_86_is_inside_the_profile(self):
        # GD review PR #217 n-1: bay_max is inclusive.
        result = convert(slot(bay=86))
        self.assertEqual(result['flags'], [])
        self.assertEqual(result['bay_size'], '40ft')
        self.assertEqual(result['bay_offset_m'], 270.9)
        self.assertEqual(result['pick_height_m'], 16.59)
        self.assertEqual(result['trolley_offset_m'], 40.85)
        self.assertEqual(slot_top(86, 6, 82, [1], profiles()), {
            'slot_top_m': 16.59, 'below_deck': False, 'flags': [],
        })

    def test_draft_change_raises_every_height(self):
        section = profiles()
        section['vessels'][0]['draft_m'] = 14.0
        self.assertEqual(convert(section=section)['pick_height_m'], 17.59)
        self.assertEqual(convert(slot(tier=2, deck_or_hold='hold'), section=section)['pick_height_m'], -12.91)

    def test_inputs_are_not_modified(self):
        section = profiles()
        before = copy.deepcopy(section)
        convert_vessel_slot(dict(SLOT), [1], section)
        self.assertEqual(section, before)


class SlotCheckTests(SimpleTestCase):
    def assertNoMetres(self, result, flag):
        self.assertIsNone(result['pick_height_m'])
        self.assertIsNone(result['trolley_offset_m'])
        self.assertIsNone(result['bay_offset_m'])
        self.assertIn(flag, result['flags'])

    def test_missing_slot(self):
        self.assertNoMetres(convert(None), 'vessel_slot_missing')

    def test_malformed_slot(self):
        cases = [
            slot(bay=True), slot(row=False), slot(tier=True),
            # bool must be rejected even when stow matches the value True would coerce to (row 1).
            {**SLOT, 'row': True, 'stow': '0330182'},
            {**SLOT, 'bay': True, 'stow': '0010682'},
            slot(bay='33'),
            {**SLOT, 'stow': '033068'}, {**SLOT, 'stow': '0330683'}, {**SLOT, 'stow': None},
            {**SLOT, 'deck_or_hold': 'hold'},
            {**SLOT, 'tier': None},
            {'bay': 33, 'row': 6},
        ]
        for case in cases:
            with self.subTest(case=case):
                self.assertNoMetres(convert(case), 'vessel_slot_malformed')

    def test_visit_ids(self):
        self.assertNoMetres(convert(ids=[]), 'vessel_visit_unknown')
        self.assertNoMetres(convert(ids=None), 'vessel_visit_unknown')
        self.assertNoMetres(convert(ids='1'), 'vessel_visit_unknown')
        result = convert(ids=[1, 2])
        self.assertNoMetres(result, 'vessel_visit_ambiguous')
        self.assertNotIn('vessel_visit_unknown', result['flags'])
        self.assertNoMetres(convert(ids=[7]), 'vessel_visit_unknown')

    def test_missing_section(self):
        self.assertNoMetres(convert_vessel_slot(SLOT, [1], None), 'vessel_visit_unknown')

    def test_missing_profile(self):
        section = profiles()
        section['visits'][0]['profile_status'] = 'missing'
        self.assertNoMetres(convert(section=section), 'vessel_profile_missing')
        section = profiles()
        section['vessels'] = []
        self.assertNoMetres(convert(section=section), 'vessel_profile_missing')

    def test_missing_quay(self):
        section = profiles()
        section['quay'] = None
        self.assertNoMetres(convert(section=section), 'quay_profile_missing')

    def test_unknown_side_or_gap_nulls_only_the_trolley_offset(self):
        section = profiles()
        section['visits'][0]['side_alongside'] = None
        result = convert(section=section)
        self.assertEqual(result['pick_height_m'], 16.59)
        self.assertIsNone(result['trolley_offset_m'])
        self.assertEqual(result['flags'], ['side_alongside_unknown'])
        section = profiles()
        section['visits'][0]['quay_face_to_side_gap_m'] = None
        result = convert(section=section)
        self.assertEqual(result['pick_height_m'], 16.59)
        self.assertIsNone(result['trolley_offset_m'])
        self.assertEqual(result['flags'], ['fender_gap_unknown'])

    def test_gap_zero_is_a_known_gap(self):
        section = profiles()
        section['visits'][0]['quay_face_to_side_gap_m'] = 0.0
        result = convert(section=section)
        self.assertEqual(result['trolley_offset_m'], 39.35)
        self.assertEqual(result['flags'], [])

    def test_slot_outside_profile(self):
        cases = [
            slot(bay=1), slot(bay=87), slot(bay=88),
            slot(tier=96), slot(tier=24, deck_or_hold='hold'),
            slot(tier=80), slot(tier=50),
            slot(tier=83),
            slot(row=21), slot(row=0),
            slot(row=20, tier=2, deck_or_hold='hold'),
        ]
        for case in cases:
            with self.subTest(case=case):
                self.assertNoMetres(convert(case), 'slot_outside_profile')

    def test_profile_ranges_decide_deck_or_hold(self):
        # A profile whose deck starts at 80: tier 80 is deck by its range.
        section = profiles()
        section['vessels'][0]['deck_tier_min'] = 80
        result = convert(slot(tier=80), section=section)
        self.assertEqual(result['flags'], [])
        self.assertIs(result['below_deck'], False)


class ReachFlagTests(SimpleTestCase):
    def test_outer_rows_are_within_outreach(self):
        self.assertEqual(convert(slot(row=19))['flags'], [])
        self.assertEqual(convert(slot(row=17, tier=2, deck_or_hold='hold'))['flags'], [])

    def test_beyond_outreach_keeps_the_metres(self):
        section = profiles()
        section['quay']['qc_reach']['outreach_m'] = 40.0  # limit 20 - 3 + 40 = 57
        result = convert(slot(row=19), section=section)
        self.assertEqual(result['trolley_offset_m'], 70.85)
        self.assertEqual(result['pick_height_m'], 16.59)
        self.assertEqual(result['flags'], ['beyond_outreach'])

    def test_lift_limits(self):
        section = profiles()
        section['quay']['qc_reach']['lift_above_rail_m'] = 30.0
        result = convert(slot(tier=94), section=section)
        self.assertEqual(result['pick_height_m'], 32.13)
        self.assertEqual(result['flags'], ['above_lift_limit'])
        section = profiles()
        section['quay']['qc_reach']['lift_below_rail_m'] = 10.0
        result = convert(slot(tier=2, deck_or_hold='hold'), section=section)
        self.assertEqual(result['pick_height_m'], -13.91)
        self.assertEqual(result['flags'], ['below_lift_limit'])

    def test_reach_absent_is_reach_unknown(self):
        section = profiles()
        del section['quay']['qc_reach']
        result = convert(section=section)
        self.assertEqual(result['pick_height_m'], 16.59)
        self.assertIsNone(result['reach'])
        self.assertEqual(result['flags'], ['reach_unknown'])


class CrossSectionTests(SimpleTestCase):
    def test_tv_pioneer_cross_section(self):
        result = vessel_cross_section([1], profiles())
        self.assertEqual(sorted(result), ['cross_section', 'flags'])
        self.assertEqual(result['flags'], [])
        section = result['cross_section']
        self.assertEqual(section['frame'], {
            'height_zero': 'quay_apron', 'height_positive': 'up',
            'trolley_zero': 'quay_truck_lane_centre', 'trolley_positive': 'toward_vessel',
        })
        self.assertEqual(section['quay_truck_lane_offset_m'], 0.0)
        self.assertEqual(section['quay_face_offset_m'], 20.0)
        self.assertEqual(section['quay_side_shell_offset_m'], 21.5)
        self.assertEqual(section['offshore_side_shell_offset_m'], 72.7)
        self.assertEqual(section['hold_quay_side_extent_m'], 24.6)
        self.assertEqual(section['hold_offshore_side_extent_m'], 69.6)
        self.assertEqual(section['water_line_m'], -3.5)
        self.assertEqual(section['main_deck_m'], 12.0)
        self.assertEqual(section['coaming_top_m'], 14.0)
        self.assertEqual(section['tank_top_m'], -16.5)
        self.assertEqual(section['keel_m'], -18.5)
        self.assertEqual(section['side_alongside'], 'port')
        self.assertEqual(section['bow_direction']['compass'], 'west')
        self.assertEqual(section['reach'], {
            'outreach_limit_m': 82.0, 'max_spreader_height_m': 50.0,
            'min_spreader_height_m': -20.0, 'source': 'typical',
        })
        self.assertEqual(section['flags'], [])

        deck_rows = {row['row']: row for row in section['deck_rows']}
        self.assertEqual(sorted(deck_rows), list(range(1, 21)))
        expected = {20: 23.35, 8: 38.35, 6: 40.85, 4: 43.35, 2: 45.85, 1: 48.35, 19: 70.85}
        for row, offset in expected.items():
            self.assertEqual(deck_rows[row]['trolley_offset_m'], offset)
        self.assertEqual(deck_rows[2]['side'], 'port')
        self.assertEqual(deck_rows[1]['side'], 'starboard')
        hold_rows = {row['row']: row for row in section['hold_rows']}
        self.assertEqual(sorted(hold_rows), list(range(1, 19)))
        self.assertEqual(hold_rows[17]['trolley_offset_m'], 68.35)

        deck_tiers = {tier['tier']: tier for tier in section['deck_tiers']}
        self.assertEqual(sorted(deck_tiers), [82, 84, 86, 88, 90, 92, 94])
        self.assertEqual(deck_tiers[82], {'tier': 82, 'index': 1, 'bottom_m': 14.0, 'top_m': 16.59})
        self.assertEqual(deck_tiers[94]['top_m'], 32.13)
        hold_tiers = {tier['tier']: tier for tier in section['hold_tiers']}
        self.assertEqual(sorted(hold_tiers), list(range(2, 23, 2)))
        self.assertEqual(hold_tiers[2], {'tier': 2, 'index': 1, 'bottom_m': -16.5, 'top_m': -13.91})
        for tier in list(deck_tiers.values()) + list(hold_tiers.values()):
            self.assertEqual(round(tier['top_m'] - tier['bottom_m'], 3), 2.59)

    def test_missing_profile_gives_null_cross_section(self):
        section = profiles()
        section['visits'][0]['profile_status'] = 'missing'
        result = vessel_cross_section([1], section)
        self.assertIsNone(result['cross_section'])
        self.assertEqual(result['flags'], ['vessel_profile_missing'])

    def test_unknown_side_keeps_heights_and_nulls_rows(self):
        section = profiles()
        section['visits'][0]['side_alongside'] = None
        result = vessel_cross_section([1], section)
        self.assertEqual(sorted(result), ['cross_section', 'flags'])
        cross = result['cross_section']
        self.assertEqual(cross['coaming_top_m'], 14.0)
        self.assertIsNone(cross['deck_rows'])
        self.assertIsNone(cross['hold_rows'])
        self.assertIsNone(cross['quay_side_shell_offset_m'])
        self.assertIn('side_alongside_unknown', result['flags'])
        self.assertEqual(cross['flags'], result['flags'])
        self.assertEqual(len(cross['deck_tiers']), 7)


class ClearanceInputTests(SimpleTestCase):
    def test_coaming_top(self):
        self.assertEqual(coaming_top_m([1], profiles()), {'coaming_top_m': 14.0, 'flags': []})
        section = profiles()
        section['quay'] = None
        self.assertEqual(coaming_top_m([1], section), {'coaming_top_m': None, 'flags': ['quay_profile_missing']})

    def test_slot_top_of_neighbours(self):
        self.assertEqual(slot_top(33, 4, 94, [1], profiles()), {'slot_top_m': 32.13, 'below_deck': False, 'flags': []})
        self.assertEqual(slot_top(33, 4, 82, [1], profiles()), {'slot_top_m': 16.59, 'below_deck': False, 'flags': []})
        self.assertEqual(slot_top(33, 4, 2, [1], profiles()), {'slot_top_m': -13.91, 'below_deck': True, 'flags': []})
        result = slot_top(33, 4, 80, [1], profiles())
        self.assertIsNone(result['slot_top_m'])
        self.assertEqual(result['flags'], ['slot_outside_profile'])


class ReviewNitTests(SimpleTestCase):
    """TL pre-merge review of PR #217 (adfab94), nits n-1 to n-5."""

    def assertNoMetres(self, result, flag):
        self.assertIsNone(result['pick_height_m'])
        self.assertIsNone(result['trolley_offset_m'])
        self.assertIn(flag, result['flags'])

    def assertFlaggedEverywhere(self, section, flag):
        """Every entry point returns the flag and does not raise."""
        self.assertNoMetres(convert(section=section), flag)
        cross = vessel_cross_section([1], section)
        self.assertEqual(sorted(cross), ['cross_section', 'flags'])
        self.assertIsNone(cross['cross_section'])
        self.assertIn(flag, cross['flags'])
        coaming = coaming_top_m([1], section)
        self.assertIsNone(coaming['coaming_top_m'])
        self.assertIn(flag, coaming['flags'])
        top = slot_top(33, 6, 82, [1], section)
        self.assertIsNone(top['slot_top_m'])
        self.assertIn(flag, top['flags'])

    # n-2: the 7 surviving mutants.
    def test_slot_exactly_at_a_reach_limit_is_not_flagged(self):
        # Row 06 trolley 40.85; outreach limit = 20.0 - 3.0 + outreach_m.
        section = profiles()
        section['quay']['qc_reach']['outreach_m'] = 23.85
        result = convert(section=section)
        self.assertEqual(result['trolley_offset_m'], 40.85)
        self.assertEqual(result['reach']['outreach_limit_m'], 40.85)
        self.assertEqual(result['flags'], [])
        # Tier 82 top 16.59.
        section = profiles()
        section['quay']['qc_reach']['lift_above_rail_m'] = 16.59
        result = convert(section=section)
        self.assertEqual(result['reach']['max_spreader_height_m'], 16.59)
        self.assertEqual(result['flags'], [])
        # Hold tier 02 top -13.91.
        section = profiles()
        section['quay']['qc_reach']['lift_below_rail_m'] = 13.91
        result = convert(slot(tier=2, deck_or_hold='hold'), section=section)
        self.assertEqual(result['reach']['min_spreader_height_m'], -13.91)
        self.assertEqual(result['flags'], [])

    def test_hold_tier_below_hold_tier_min(self):
        self.assertNoMetres(convert(slot(tier=0, deck_or_hold='hold')), 'slot_outside_profile')
        result = slot_top(33, 6, 0, [1], profiles())
        self.assertIsNone(result['slot_top_m'])
        self.assertEqual(result['flags'], ['slot_outside_profile'])

    def test_starboard_hold_extents(self):
        section = profiles()
        section['visits'][0]['side_alongside'] = 'starboard'
        cross = vessel_cross_section([1], section)['cross_section']
        self.assertEqual(cross['hold_quay_side_extent_m'], 24.6)
        self.assertEqual(cross['hold_offshore_side_extent_m'], 69.6)
        self.assertEqual(cross['quay_side_shell_offset_m'], 21.5)
        self.assertEqual(cross['offshore_side_shell_offset_m'], 72.7)

    def test_slot_top_rejects_out_of_range_bay_or_row(self):
        cases = [(88, 4, 82), (1, 4, 82), (33, 21, 82), (33, 0, 82), (33, 20, 2), (33, 19, 2)]
        for bay, row, tier in cases:
            with self.subTest(bay=bay, row=row, tier=tier):
                result = slot_top(bay, row, tier, [1], profiles())
                self.assertIsNone(result['slot_top_m'])
                self.assertIsNone(result['below_deck'])
                self.assertEqual(result['flags'], ['slot_outside_profile'])

    def test_stow_with_6_or_8_digits_is_malformed(self):
        cases = [
            {**SLOT, 'stow': '330682'},
            {**SLOT, 'stow': '03306820'},
            # bay 1000 formats to 8 characters, so only the length check rejects it.
            {'bay': 1000, 'row': 6, 'tier': 82, 'stow': '10000682', 'deck_or_hold': 'deck'},
        ]
        for case in cases:
            with self.subTest(case=case):
                result = convert(case)
                self.assertNoMetres(result, 'vessel_slot_malformed')
                self.assertEqual(result['flags'], ['vessel_slot_malformed'])

    # n-1: malformed profile or quay contents return a flag instead of raising.
    def test_malformed_profile_contents(self):
        cases = []
        for key in ['draft_m', 'main_deck_above_keel_m', 'hatch_coaming_height_m', 'tank_top_above_keel_m',
                    'tier_pitch_m', 'row_pitch_m', 'bay_pitch_20ft_m', 'beam_m', 'loa_m',
                    'deck_rows', 'hold_rows', 'deck_tier_min', 'deck_tier_max',
                    'hold_tier_min', 'hold_tier_max', 'bay_min', 'bay_max']:
            s = profiles(); del s['vessels'][0][key]; cases.append((f'missing {key}', s))
        for key, value in [
            ('draft_m', '15'), ('draft_m', None), ('draft_m', True), ('draft_m', float('nan')),
            ('tier_pitch_m', True), ('deck_rows', None), ('deck_rows', 20.0), ('deck_rows', 0),
            ('hold_rows', 0), ('hold_rows', 1), ('deck_tier_min', 82.0), ('bay_min', '2'),
            ('bay_max', False), ('vessel_name', 5),
        ]:
            s = profiles(); s['vessels'][0][key] = value; cases.append((f'{key}={value!r}', s))
        s = profiles(); s['vessels'] = 5; cases.append(('vessels=5', s))
        s = profiles(); s['visits'][0]['vessel_name'] = 5; cases.append(('visit vessel_name=5', s))
        for label, section in cases:
            with self.subTest(case=label):
                self.assertFlaggedEverywhere(section, 'vessel_profile_missing')

    def test_malformed_quay_contents(self):
        cases = []
        for key in ['quay_height_above_water_m', 'lane_centre_to_quay_face_m']:
            s = profiles(); del s['quay'][key]; cases.append((f'missing {key}', s))
        for key, value in [
            ('quay_height_above_water_m', '3.5'), ('quay_height_above_water_m', None),
            ('quay_height_above_water_m', True), ('lane_centre_to_quay_face_m', None),
            ('lane_centre_to_quay_face_m', '20'),
        ]:
            s = profiles(); s['quay'][key] = value; cases.append((f'{key}={value!r}', s))
        s = profiles(); s['visits'] = 5; cases.append(('visits=5', s))
        for label, section in cases:
            with self.subTest(case=label):
                flag = 'vessel_visit_unknown' if label == 'visits=5' else 'quay_profile_missing'
                self.assertFlaggedEverywhere(section, flag)

    def test_partial_qc_reach_is_reach_unknown(self):
        for reach in [{'outreach_m': 65.0}, {**profiles()['quay']['qc_reach'], 'lift_above_rail_m': '50'},
                      {**profiles()['quay']['qc_reach'], 'outreach_m': True}]:
            with self.subTest(reach=reach):
                section = profiles()
                section['quay']['qc_reach'] = reach
                result = convert(section=section)
                self.assertEqual(result['pick_height_m'], 16.59)
                self.assertIsNone(result['reach'])
                self.assertEqual(result['flags'], ['reach_unknown'])
                cross = vessel_cross_section([1], section)
                self.assertIsNone(cross['cross_section']['reach'])
                self.assertEqual(cross['flags'], ['reach_unknown'])

    # n-3: bool and float visit ids.
    def test_bool_or_float_visit_id_is_unknown(self):
        for ids in ([True], [1.0], [False], ['1']):
            with self.subTest(ids=ids):
                self.assertNoMetres(convert(ids=ids), 'vessel_visit_unknown')
                cross = vessel_cross_section(ids, profiles())
                self.assertIsNone(cross['cross_section'])
                self.assertEqual(cross['flags'], ['vessel_visit_unknown'])
                self.assertEqual(coaming_top_m(ids, profiles())['flags'], ['vessel_visit_unknown'])
                self.assertEqual(slot_top(33, 6, 82, ids, profiles())['flags'], ['vessel_visit_unknown'])

    # n-4: one cross-section return shape.
    def test_cross_section_has_one_return_shape(self):
        ok = vessel_cross_section([1], profiles())
        self.assertEqual(sorted(ok), ['cross_section', 'flags'])
        self.assertEqual(ok['cross_section']['vessel_name'], 'TV PIONEER')
        self.assertEqual(ok['flags'], [])
        missing = profiles()
        missing['quay'] = None
        failed = vessel_cross_section([1], missing)
        self.assertEqual(sorted(failed), ['cross_section', 'flags'])
        self.assertIsNone(failed['cross_section'])
        self.assertEqual(failed['flags'], ['quay_profile_missing'])

    # n-5: a negative gap is unknown.
    def test_negative_gap_is_unknown(self):
        for gap in (-1.0, -0.001):
            with self.subTest(gap=gap):
                section = profiles()
                section['visits'][0]['quay_face_to_side_gap_m'] = gap
                result = convert(section=section)
                self.assertEqual(result['pick_height_m'], 16.59)
                self.assertIsNone(result['trolley_offset_m'])
                self.assertEqual(result['flags'], ['fender_gap_unknown'])
                cross = vessel_cross_section([1], section)
                body = cross['cross_section']
                self.assertIsNotNone(body)
                self.assertIsNone(body['fender_gap_m'])
                self.assertIsNone(body['quay_side_shell_offset_m'])
                self.assertIsNone(body['hold_quay_side_extent_m'])
                self.assertEqual(body['coaming_top_m'], 14.0)
                self.assertEqual(cross['flags'], ['fender_gap_unknown'])
