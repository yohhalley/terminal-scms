"""S2: vessel slot-to-metres conversion and vessel cross-section.

Contract: vault Design/BE-vessel-profile-s1b-s2-contract-2026-12-27.md sections
4, 5.3, 7, 8.8 and 8.9. Pure functions over the released QC leg's vessel_slot,
the order's carrier_visit_ids and the snapshot's vessel_profiles section.
No database access and no placeholder values.
"""
import math

FLAGS = (
    'vessel_slot_missing', 'vessel_slot_malformed', 'vessel_visit_unknown',
    'vessel_visit_ambiguous', 'vessel_profile_missing', 'quay_profile_missing',
    'side_alongside_unknown', 'fender_gap_unknown', 'slot_outside_profile',
    'beyond_outreach', 'above_lift_limit', 'below_lift_limit', 'reach_unknown',
)

# Profile and quay fields S2 reads (contract sections 5.1 and 5.2). A profile or
# quay whose contents are missing or not usable numbers is treated as missing,
# so malformed stored snapshots return a flag instead of raising.
_PROFILE_MEASURES = (
    'draft_m', 'main_deck_above_keel_m', 'hatch_coaming_height_m', 'tank_top_above_keel_m',
    'tier_pitch_m', 'row_pitch_m', 'bay_pitch_20ft_m', 'beam_m', 'loa_m',
)
_PROFILE_COUNTS = (
    'deck_rows', 'hold_rows', 'deck_tier_min', 'deck_tier_max',
    'hold_tier_min', 'hold_tier_max', 'bay_min', 'bay_max',
)
_QUAY_MEASURES = ('quay_height_above_water_m', 'lane_centre_to_quay_face_m')
_REACH_MEASURES = (
    'outreach_m', 'lift_above_rail_m', 'lift_below_rail_m',
    'waterside_rail_setback_m', 'rail_top_above_quay_m',
)

FRAME = {
    'height_zero': 'quay_apron',
    'height_positive': 'up',
    'trolley_zero': 'quay_truck_lane_centre',
    'trolley_positive': 'toward_vessel',
}


def _round(value):
    if value is None:
        return None
    return round(float(value), 3)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        f = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    if not math.isfinite(f):
        return None
    return f


def _slot_int(value):
    """A non-negative int. bool and numeric strings are rejected."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


_PROFILE_MEASURE_BOUNDS = {
    'draft_m': (0.0, 40.0, True),
    'main_deck_above_keel_m': (0.0, 80.0, True),
    'hatch_coaming_height_m': (0.0, 20.0, True),
    'tank_top_above_keel_m': (0.0, 40.0, True),
    'tier_pitch_m': (0.0, 10.0, False),
    'row_pitch_m': (0.0, 10.0, False),
    'bay_pitch_20ft_m': (0.0, 20.0, False),
    'beam_m': (0.0, 150.0, False),
    'loa_m': (0.0, 600.0, False),
}
_QUAY_MEASURE_BOUNDS = {
    'quay_height_above_water_m': (0.0, 50.0),
    'lane_centre_to_quay_face_m': (0.0, 100.0),
}
_MAX_PROFILE_ROWS = 50
_MAX_DECK_TIER = 198
_MAX_HOLD_TIER = 98
_MAX_BAY = 999


def _profile_usable(profile):
    if not isinstance(profile.get('vessel_name'), str) or not profile['vessel_name'].strip():
        return False
    for key in _PROFILE_MEASURES:
        val = _number(profile.get(key))
        if val is None:
            return False
        lo, hi, allow_zero = _PROFILE_MEASURE_BOUNDS[key]
        if (val < lo if allow_zero else val <= lo) or val > hi:
            return False
    if any(_slot_int(profile.get(key)) is None for key in _PROFILE_COUNTS):
        return False
    # The cross-section takes the outermost even and odd hold rows, so the hold
    # needs at least one row on each side.
    if not (1 <= profile['deck_rows'] <= _MAX_PROFILE_ROWS):
        return False
    if not (2 <= profile['hold_rows'] <= _MAX_PROFILE_ROWS):
        return False
    if not (0 <= profile['deck_tier_min'] <= profile['deck_tier_max'] <= _MAX_DECK_TIER):
        return False
    if not (0 <= profile['hold_tier_min'] <= profile['hold_tier_max'] <= _MAX_HOLD_TIER):
        return False
    if not (0 <= profile['bay_min'] <= profile['bay_max'] <= _MAX_BAY):
        return False
    return True


def _quay_usable(quay):
    for key in _QUAY_MEASURES:
        val = _number(quay.get(key))
        if val is None:
            return False
        lo, hi = _QUAY_MEASURE_BOUNDS[key]
        if not (lo <= val <= hi):
            return False
    return True


def _gap_known(gap):
    """A gap is known when it is a finite number >= 0 (0 allowed, negative unknown)."""
    number = _number(gap)
    return number is not None and number >= 0


def _entries(value):
    return value if isinstance(value, list) else []


def _resolve(carrier_visit_ids, vessel_profiles):
    """Return (visit, profile, quay, flags). flags is non-empty when metres cannot be computed."""
    if not isinstance(vessel_profiles, dict):
        return None, None, None, ['vessel_visit_unknown']
    if not isinstance(carrier_visit_ids, list) or len(carrier_visit_ids) == 0:
        return None, None, None, ['vessel_visit_unknown']
    if len(carrier_visit_ids) > 1:
        return None, None, None, ['vessel_visit_ambiguous']
    visit_id = carrier_visit_ids[0]
    # Only integer ids match; True == 1 and 1.0 == 1 must not find visit 1.
    if isinstance(visit_id, bool) or not isinstance(visit_id, int):
        return None, None, None, ['vessel_visit_unknown']
    visit = None
    for entry in _entries(vessel_profiles.get('visits')):
        if isinstance(entry, dict) and entry.get('carrier_visit_id') == visit_id:
            visit = entry
            break
    if visit is None:
        return None, None, None, ['vessel_visit_unknown']

    flags = []
    profile = None
    raw_name = visit.get('vessel_name')
    name = raw_name.strip() if isinstance(raw_name, str) else ''
    if visit.get('profile_status') == 'present' and name:
        for candidate in _entries(vessel_profiles.get('vessels')):
            if isinstance(candidate, dict) and candidate.get('vessel_name') == name:
                profile = candidate
                break
    if profile is not None and not _profile_usable(profile):
        profile = None
    if profile is None:
        flags.append('vessel_profile_missing')
    quay = vessel_profiles.get('quay')
    if not isinstance(quay, dict) or not _quay_usable(quay):
        quay = None
        flags.append('quay_profile_missing')
    return visit, profile, quay, flags


def _heights(profile, quay):
    draft = profile['draft_m']
    quay_height = quay['quay_height_above_water_m']

    def above_quay(z):
        return z - draft - quay_height

    coaming_top = above_quay(profile['main_deck_above_keel_m'] + profile['hatch_coaming_height_m'])
    return {
        'water_line_m': -quay_height,
        'main_deck_m': above_quay(profile['main_deck_above_keel_m']),
        'coaming_top_m': coaming_top,
        'tank_top_m': above_quay(profile['tank_top_above_keel_m']),
        'keel_m': above_quay(0.0),
    }


def _classify(tier, profile):
    """'deck', 'hold' or None when the tier is in neither range."""
    if tier >= profile['deck_tier_min']:
        return 'deck'
    if tier <= profile['hold_tier_max']:
        return 'hold'
    return None


def _tier_top(tier, kind, profile, heights):
    pitch = profile['tier_pitch_m']
    if kind == 'deck':
        index = (tier - profile['deck_tier_min']) // 2 + 1
        return heights['coaming_top_m'] + index * pitch, index
    index = (tier - profile['hold_tier_min']) // 2 + 1
    return heights['tank_top_m'] + index * pitch, index


def _row_from_port_side(row, profile):
    n = profile['deck_rows']
    if row % 2 == 0:
        k = (n - row) / 2
    else:
        k = n / 2 + (row - 1) / 2
    outer = (profile['beam_m'] - (n - 1) * profile['row_pitch_m']) / 2
    return outer + k * profile['row_pitch_m']


def _trolley(row, profile, quay, visit):
    d = _row_from_port_side(row, profile)
    gap = visit.get('quay_face_to_side_gap_m')
    if visit.get('side_alongside') == 'port':
        from_quay_face = gap + d
    else:
        from_quay_face = gap + (profile['beam_m'] - d)
    return quay['lane_centre_to_quay_face_m'] + from_quay_face


def _reach(quay):
    reach = quay.get('qc_reach')
    if not isinstance(reach, dict):
        return None
    if any(_number(reach.get(key)) is None for key in _REACH_MEASURES):
        return None
    lane = quay['lane_centre_to_quay_face_m']
    return {
        'outreach_limit_m': _round(lane - reach['waterside_rail_setback_m'] + reach['outreach_m']),
        'max_spreader_height_m': _round(reach['rail_top_above_quay_m'] + reach['lift_above_rail_m']),
        'min_spreader_height_m': _round(reach['rail_top_above_quay_m'] - reach['lift_below_rail_m']),
        'source': reach.get('source'),
    }


def _reach_flags(pick_height, trolley, reach):
    if reach is None:
        return ['reach_unknown']
    flags = []
    if trolley is not None and trolley > reach['outreach_limit_m']:
        flags.append('beyond_outreach')
    if pick_height > reach['max_spreader_height_m']:
        flags.append('above_lift_limit')
    if pick_height < reach['min_spreader_height_m']:
        flags.append('below_lift_limit')
    return flags


def _empty_slot_result(flags, visit=None):
    return {
        'pick_height_m': None,
        'trolley_offset_m': None,
        'below_deck': None,
        'bay_size': None,
        'bay_offset_m': None,
        'vessel_name': visit.get('vessel_name') if isinstance(visit, dict) else None,
        'side_alongside': visit.get('side_alongside') if isinstance(visit, dict) else None,
        'bow_direction': visit.get('bow_direction') if isinstance(visit, dict) else None,
        'reach': None,
        'flags': flags,
    }


def _parse_slot(vessel_slot):
    if vessel_slot is None:
        return None, 'vessel_slot_missing'
    if not isinstance(vessel_slot, dict):
        return None, 'vessel_slot_malformed'
    bay = _slot_int(vessel_slot.get('bay'))
    row = _slot_int(vessel_slot.get('row'))
    tier = _slot_int(vessel_slot.get('tier'))
    stow = vessel_slot.get('stow')
    if bay is None or row is None or tier is None:
        return None, 'vessel_slot_malformed'
    if not isinstance(stow, str) or len(stow) != 7 or not stow.isdigit():
        return None, 'vessel_slot_malformed'
    if stow != f'{bay:03d}{row:02d}{tier:02d}':
        return None, 'vessel_slot_malformed'
    if vessel_slot.get('deck_or_hold') not in ('deck', 'hold'):
        return None, 'vessel_slot_malformed'
    return (bay, row, tier, vessel_slot.get('deck_or_hold')), None


def _outside(bay, row, tier, kind, profile):
    if tier % 2:
        return True
    if not profile['bay_min'] <= bay <= profile['bay_max']:
        return True
    if row == 0:
        return True
    if kind == 'deck':
        if not profile['deck_tier_min'] <= tier <= profile['deck_tier_max']:
            return True
        if row > profile['deck_rows']:
            return True
    else:
        if not profile['hold_tier_min'] <= tier <= profile['hold_tier_max']:
            return True
        if row > profile['hold_rows']:
            return True
    return False


def convert_vessel_slot(vessel_slot, carrier_visit_ids, vessel_profiles):
    """Convert a released QC vessel_slot to metres. See contract section 8.6."""
    parsed, error = _parse_slot(vessel_slot)
    if error:
        return _empty_slot_result([error])
    bay, row, tier, deck_or_hold = parsed

    visit, profile, quay, flags = _resolve(carrier_visit_ids, vessel_profiles)
    if flags:
        return _empty_slot_result(flags, visit)

    kind = _classify(tier, profile)
    if kind is None or _outside(bay, row, tier, kind, profile):
        return _empty_slot_result(['slot_outside_profile'], visit)
    if deck_or_hold != kind:
        return _empty_slot_result(['vessel_slot_malformed'], visit)

    heights = _heights(profile, quay)
    pick_height, _index = _tier_top(tier, kind, profile, heights)

    side = visit.get('side_alongside')
    gap = visit.get('quay_face_to_side_gap_m')
    result_flags = []
    trolley = None
    if side not in ('port', 'starboard'):
        result_flags.append('side_alongside_unknown')
    if not _gap_known(gap):
        result_flags.append('fender_gap_unknown')
    if not result_flags:
        trolley = _trolley(row, profile, quay, visit)

    reach = _reach(quay)
    result_flags.extend(_reach_flags(pick_height, trolley, reach))
    return {
        'pick_height_m': _round(pick_height),
        'trolley_offset_m': _round(trolley),
        'below_deck': kind == 'hold',
        'bay_size': '20ft' if bay % 2 else '40ft',
        'bay_offset_m': _round(((bay - profile['bay_min']) / 2) * profile['bay_pitch_20ft_m']),
        'vessel_name': profile['vessel_name'],
        'side_alongside': side,
        'bow_direction': visit.get('bow_direction'),
        'reach': reach,
        'flags': result_flags,
    }


def _tier_rows(profile, heights, kind):
    rows = []
    if kind == 'deck':
        tiers = range(profile['deck_tier_min'], profile['deck_tier_max'] + 1, 2)
    else:
        tiers = range(profile['hold_tier_min'], profile['hold_tier_max'] + 1, 2)
    pitch = profile['tier_pitch_m']
    for tier in tiers:
        top, index = _tier_top(tier, kind, profile, heights)
        rows.append({
            'tier': tier,
            'index': index,
            'bottom_m': _round(top - pitch),
            'top_m': _round(top),
        })
    return rows


def _row_list(count, profile, quay, visit):
    rows = []
    for row in range(1, count + 1):
        rows.append({
            'row': row,
            'side': 'port' if row % 2 == 0 else 'starboard',
            'trolley_offset_m': _round(_trolley(row, profile, quay, visit)),
        })
    return rows


def vessel_cross_section(carrier_visit_ids, vessel_profiles):
    """Whole cross-section for one visit, contract section 8.8.

    Always returns {'cross_section': <section 8.8 dict>, 'flags': [...]}, or
    {'cross_section': None, 'flags': [...]} when the profile or quay is missing
    or malformed, or the visit is unknown or ambiguous.
    """
    visit, profile, quay, flags = _resolve(carrier_visit_ids, vessel_profiles)
    if flags:
        return {'cross_section': None, 'flags': flags}

    heights = _heights(profile, quay)
    side = visit.get('side_alongside')
    gap = visit.get('quay_face_to_side_gap_m')
    result_flags = []
    side_known = side in ('port', 'starboard')
    gap_known = _gap_known(gap)
    if not side_known:
        result_flags.append('side_alongside_unknown')
    if not gap_known:
        result_flags.append('fender_gap_unknown')

    lane = quay['lane_centre_to_quay_face_m']
    quay_side = offshore = hold_quay = hold_offshore = None
    deck_rows = hold_rows = None
    if gap_known and side_known:
        quay_side = lane + gap
        offshore = quay_side + profile['beam_m']
    if side_known and gap_known:
        deck_rows = _row_list(profile['deck_rows'], profile, quay, visit)
        hold_rows = _row_list(profile['hold_rows'], profile, quay, visit)
        half = profile['row_pitch_m'] / 2
        # Outermost hold rows: the highest even row is on the port side, the
        # highest odd row on the starboard side.
        even_outer = max(r for r in range(1, profile['hold_rows'] + 1) if r % 2 == 0)
        odd_outer = max(r for r in range(1, profile['hold_rows'] + 1) if r % 2 == 1)
        port_extent = _trolley(even_outer, profile, quay, visit)
        starboard_extent = _trolley(odd_outer, profile, quay, visit)
        # Move half a pitch outward from each outermost hold row centre.
        if side == 'port':
            hold_quay = port_extent - half
            hold_offshore = starboard_extent + half
        else:
            hold_quay = starboard_extent - half
            hold_offshore = port_extent + half

    reach = _reach(quay)
    if reach is None:
        result_flags.append('reach_unknown')
    return {'cross_section': {
        'vessel_name': profile['vessel_name'],
        'frame': dict(FRAME),
        'quay_truck_lane_offset_m': 0.0,
        'quay_face_offset_m': _round(lane),
        'quay_side_shell_offset_m': _round(quay_side),
        'offshore_side_shell_offset_m': _round(offshore),
        'hold_quay_side_extent_m': _round(hold_quay),
        'hold_offshore_side_extent_m': _round(hold_offshore),
        'water_line_m': _round(heights['water_line_m']),
        'main_deck_m': _round(heights['main_deck_m']),
        'coaming_top_m': _round(heights['coaming_top_m']),
        'tank_top_m': _round(heights['tank_top_m']),
        'keel_m': _round(heights['keel_m']),
        'quay_height_above_water_m': _round(quay['quay_height_above_water_m']),
        'lane_centre_to_quay_face_m': _round(lane),
        'beam_m': profile['beam_m'],
        'loa_m': profile['loa_m'],
        'fender_gap_m': gap if gap_known else None,
        'side_alongside': side,
        'bow_direction': visit.get('bow_direction'),
        'tier_pitch_m': profile['tier_pitch_m'],
        'deck_rows': deck_rows,
        'hold_rows': hold_rows,
        'deck_tiers': _tier_rows(profile, heights, 'deck'),
        'hold_tiers': _tier_rows(profile, heights, 'hold'),
        'reach': reach,
        'flags': result_flags,
    }, 'flags': result_flags}


def coaming_top_m(carrier_visit_ids, vessel_profiles):
    """Hatch coaming top above the quay, for S6/S7 clearance (section 8.9)."""
    _visit, profile, quay, flags = _resolve(carrier_visit_ids, vessel_profiles)
    if flags:
        return {'coaming_top_m': None, 'flags': flags}
    return {'coaming_top_m': _round(_heights(profile, quay)['coaming_top_m']), 'flags': []}


def slot_top(bay, row, tier, carrier_visit_ids, vessel_profiles):
    """Top of any vessel slot above the quay, for neighbouring stacks (section 8.9).

    Occupancy of neighbouring slots comes from S12, not from here.
    """
    bay_i, row_i, tier_i = _slot_int(bay), _slot_int(row), _slot_int(tier)
    if bay_i is None or row_i is None or tier_i is None:
        return {'slot_top_m': None, 'below_deck': None, 'flags': ['vessel_slot_malformed']}
    visit, profile, quay, flags = _resolve(carrier_visit_ids, vessel_profiles)
    if flags:
        return {'slot_top_m': None, 'below_deck': None, 'flags': flags}
    kind = _classify(tier_i, profile)
    if kind is None or _outside(bay_i, row_i, tier_i, kind, profile):
        return {'slot_top_m': None, 'below_deck': None, 'flags': ['slot_outside_profile']}
    top, _index = _tier_top(tier_i, kind, profile, _heights(profile, quay))
    return {'slot_top_m': _round(top), 'below_deck': kind == 'hold', 'flags': []}
