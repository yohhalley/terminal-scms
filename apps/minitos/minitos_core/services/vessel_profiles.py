"""S1b: the vessel_profiles section of the site execution snapshot.

Contract: vault Design/BE-vessel-profile-s1b-s2-contract-2026-12-27.md sections
3.2 and 5.2. Read-only; builds plain JSON data.
"""
from minitos_core import models as domain
from minitos_core.services import visit_completion

VESSEL_FIELDS = (
    'vessel_name', 'loa_m', 'beam_m', 'draft_m',
    'main_deck_above_keel_m', 'hatch_coaming_height_m', 'tank_top_above_keel_m',
    'tier_pitch_m', 'row_pitch_m', 'bay_pitch_20ft_m',
    'deck_rows', 'hold_rows',
    'deck_tier_min', 'deck_tier_max', 'hold_tier_min', 'hold_tier_max',
    'bay_min', 'bay_max',
)

INCREASING = 'increasing_chainage'
DECREASING = 'decreasing_chainage'
COMPASS = ('north', 'north-east', 'east', 'south-east', 'south', 'south-west', 'west', 'north-west')


def bow_direction(water_side, side_alongside, axis_heading_deg):
    """Rabbid's rule. water_side is left/right looking toward increasing chainage.

    Port alongside puts the quay on the ship's port side, which is left of the
    bow. bollard_direction is not used. Null if either input is missing.
    """
    if water_side not in ('left', 'right') or side_alongside not in ('port', 'starboard'):
        return None
    quay_on_left_of_bow = side_alongside == 'port'
    water_on_left = water_side == 'left'
    along = DECREASING if quay_on_left_of_bow == water_on_left else INCREASING
    if axis_heading_deg is None:
        return {'along_axis': along, 'heading_deg': None, 'compass': None}
    heading = float(axis_heading_deg) % 360.0
    if along == DECREASING:
        heading = (heading + 180.0) % 360.0
    compass = COMPASS[int((heading + 22.5) // 45.0) % 8]
    return {'along_axis': along, 'heading_deg': heading, 'compass': compass}


def _bollard(marker):
    if marker is None:
        return None
    return {'code': marker.code, 'chainage_m': marker.chainage_m}


def _berth(visit):
    berth = visit.planned_berth
    if berth is None:
        return None
    quay = berth.quay_asset
    return {
        'code': berth.code,
        'water_side': berth.water_side,
        'axis_heading_deg': quay.heading_deg if quay is not None else None,
        'start_bollard': _bollard(visit.berth_start_bollard),
        'end_bollard': _bollard(visit.berth_end_bollard),
    }


def _has_tied_order(visit):
    """True when at least one order is tied to visit (D-127 tie rules)."""
    orders = domain.Order.objects.select_related(
        'container_number', 'work_queue', 'from_position', 'to_position',
    )
    for order in orders.iterator():
        if visit_completion.tied_vessel_visits(order).filter(pk=visit.pk).exists():
            return True
    return False


def _profile_status(vessel_name, profile_names):
    name = (vessel_name or '').strip()
    if name and name in profile_names:
        return 'present'
    return 'missing'


def vessel_profiles_section(site):
    profiles = list(domain.VesselProfile.objects.order_by('vessel_name'))
    profile_names = {profile.vessel_name for profile in profiles}
    quay = domain.QuayProfile.objects.filter(site=site).first()
    quay_doc = None
    if quay is not None:
        quay_doc = {
            'quay_height_above_water_m': quay.quay_height_above_water_m,
            'lane_centre_to_quay_face_m': quay.lane_centre_to_quay_face_m,
            'qc_reach': {
                'outreach_m': quay.qc_outreach_m,
                'lift_above_rail_m': quay.qc_lift_above_rail_m,
                'lift_below_rail_m': quay.qc_lift_below_rail_m,
                'waterside_rail_setback_m': quay.waterside_rail_setback_m,
                'rail_top_above_quay_m': quay.rail_top_above_quay_m,
                'source': quay.reach_source,
            },
        }
    visits = []
    queryset = (
        domain.CarrierVisit.objects.filter(
            location_id=site.location_id, visit_type=domain.CarrierVisit.VESSEL,
        )
        .select_related(
            'planned_berth', 'planned_berth__quay_asset',
            'berth_start_bollard', 'berth_end_bollard',
        )
        .order_by('pk')
    )
    for visit in queryset:
        if visit.status == domain.CarrierVisit.DEPARTED and not _has_tied_order(visit):
            continue
        berth = _berth(visit)
        water_side = berth['water_side'] if berth else None
        heading = berth['axis_heading_deg'] if berth else None
        visits.append({
            'carrier_visit_id': visit.pk,
            'visit_name': visit.name,
            'vessel_name': visit.vessel_name,
            'side_alongside': visit.side_alongside,
            'quay_face_to_side_gap_m': visit.quay_face_to_side_gap_m,
            'berth': berth,
            'bow_direction': bow_direction(water_side, visit.side_alongside, heading),
            'status': visit.status,
            'profile_status': _profile_status(visit.vessel_name, profile_names),
        })
    return {
        'quay': quay_doc,
        'vessels': [{field: getattr(profile, field) for field in VESSEL_FIELDS} for profile in profiles],
        'visits': visits,
    }


TV_PIONEER_PROFILE = {
    'loa_m': 366.0, 'beam_m': 51.2, 'draft_m': 15.0,
    'main_deck_above_keel_m': 30.5, 'hatch_coaming_height_m': 2.0, 'tank_top_above_keel_m': 2.0,
    'tier_pitch_m': 2.59, 'row_pitch_m': 2.50, 'bay_pitch_20ft_m': 6.45,
    'deck_rows': 20, 'hold_rows': 18,
    'deck_tier_min': 82, 'deck_tier_max': 94, 'hold_tier_min': 2, 'hold_tier_max': 22,
    'bay_min': 2, 'bay_max': 86,
    'source_note': 'S0 6e224ba: typical for size class',
}

SEEDED_QUAY_PROFILE = {
    'quay_height_above_water_m': 3.5,
    'lane_centre_to_quay_face_m': 20.0,
    'qc_outreach_m': 65.0,
    'qc_lift_above_rail_m': 50.0,
    'qc_lift_below_rail_m': 20.0,
    'waterside_rail_setback_m': 3.0,
    'rail_top_above_quay_m': 0.0,
    'reach_source': 'typical',
}


def seed_vessel_profiles(site, visit):
    """Seed the TV PIONEER profile, the site quay profile and V001 berthing.

    Called by the import_v1 and import_100_v1 seeds before they publish.
    Does not write CarrierService.vessel_length_m (D-155).
    """
    profile = domain.VesselProfile(vessel_name='TV PIONEER', **TV_PIONEER_PROFILE)
    profile.full_clean()
    profile.save()
    quay = domain.QuayProfile(site=site, **SEEDED_QUAY_PROFILE)
    quay.full_clean()
    quay.save()
    # Scenario-defined berthing side: the scenario's side for this visit
    # (port unless the scenario or the reset says otherwise), written before
    # the seed publishes the first snapshot.
    from minitos_core.scenarios.berthing_sides import seeded_side
    visit.side_alongside = seeded_side(visit.name)
    visit.quay_face_to_side_gap_m = 1.5
    visit.save(update_fields=['side_alongside', 'quay_face_to_side_gap_m'])
