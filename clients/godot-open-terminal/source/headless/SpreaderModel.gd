extends RefCounted

## D-135 / D-140 crane spreader parabolic path, twistlock dwells, and
## fuel/energy/speed telemetry model.
##
## Pure, static, and serialisable: all runtime spreader state lives in a plain
## Dictionary so it survives JSON checkpoint round trips unchanged (D-016).
## No RNG draws and no wall-clock reads enter positions or durations.
##
## Coordinate conventions (GD-spreader-twistlock-telemetry.md §2.1):
## - Position/HoistHeightM: 0 = datum, increasing UPWARD.
##   - RTG datum = yard ground (values always >= 0).
##   - QC datum = quay apron (negative values below deck in cell guides).
##   - Parked/travel height h_top is the largest value.
## - Position/TrolleyOffsetM: 0 = trolley home (quay/truck lane); positive
##   toward vessel slot (QC) or stack row (RTG).
## - Motion/HoistSpeedMps & Motion/TrolleySpeedMps: UNSIGNED magnitudes (>= 0).
##
## D-140 locked constants (2026-12-23, telemetry takeaways — general high-level
## constants only):
## - realistic speeds from SME-D-139-oee-ideal-cycle-formula.md §4.4 (incl.
##   RTG hoist 1.1 m/s empty/laden, replacing 0.43 m/s laden).
## - TT diesel fuel rates: 3.5 L/h driving, 1.8 L/h stationary (idle/waiting).
## - fast profile is explicitly NON-REPRESENTATIVE for KPIs/fuel/energy.

const STEP_MS := 100
const FAST_MIN_PHASE_MS := 200

const PROFILE_FAST := "fast"
const PROFILE_REALISTIC := "realistic"

# --- Spreader/Phase values (informational) ---
const PHASE_IDLE := "idle"
const PHASE_TROLLEY_TO_SOURCE := "trolley_to_source"
const PHASE_HOIST_DOWN_SOURCE := "hoist_down_source"
const PHASE_LOCKING := "locking"
const PHASE_CLEAR_UP := "clear_up"
const PHASE_TRAVERSE := "traverse"
const PHASE_HOIST_UP_LOADED := "hoist_up_loaded"
const PHASE_LOWER := "lower"
const PHASE_UNLOCKING := "unlocking"
const PHASE_HOIST_UP_CLEAR := "hoist_up_clear"

# --- Placeholder geometry constants (SME-D-139 §4.3b) ---
const CONTAINER_HEIGHT_M := 2.59
const TT_CHASSIS_TOP_M := 4.1

const QC_CLEARANCE_MARGIN_M := 1.5
const QC_ARC_RISE_M := 2.0
const QC_DECK_TIER1_TOP_M := 18.1
const QC_COAMING_TOP_M := 16.0
const QC_CLEAR_HEIGHT_M := QC_DECK_TIER1_TOP_M + QC_CLEARANCE_MARGIN_M  # 19.6 m
const QC_TOP_HEIGHT_M := QC_CLEAR_HEIGHT_M + QC_ARC_RISE_M              # 21.6 m
const QC_DEFAULT_TROLLEY_M := 45.0

const RTG_CLEARANCE_MARGIN_M := 1.0
const RTG_ARC_RISE_M := 1.5
const RTG_ROW_PITCH_M := 2.8
const RTG_LANE_TO_ROW1_M := 4.0
const RTG_MAX_BLOCK_TIERS := 3
const RTG_CLEAR_HEIGHT_M := RTG_MAX_BLOCK_TIERS * CONTAINER_HEIGHT_M + RTG_CLEARANCE_MARGIN_M  # 8.77 m
const RTG_TOP_HEIGHT_M := RTG_CLEAR_HEIGHT_M + RTG_ARC_RISE_M                                   # 10.27 m
const RTG_GANTRY_START_STOP_S := 5.0
const RTG_BAY_PITCH_M := 6.4
const RTG_GANTRY_MPS := 130.0 / 60.0

# --- D-140 locked speed & twistlock dwell tables ---
const SPEEDS := {
	PROFILE_REALISTIC: {
		"qc_hoist_empty_up_mps": 2.27,
		"qc_hoist_empty_down_mps": 1.44,
		"qc_hoist_laden_up_mps": 2.06,
		"qc_hoist_laden_down_mps": 1.63,
		"qc_trolley_mps": 2.05,          # 123 m/min (telemetry cruise)
		"rtg_hoist_empty_up_mps": 1.1,   # ~66 m/min (D-140 locked)
		"rtg_hoist_empty_down_mps": 1.1,
		"rtg_hoist_laden_up_mps": 1.1,   # ~66 m/min (replaces 0.43 m/s draft)
		"rtg_hoist_laden_down_mps": 1.1,
		"rtg_trolley_mps": 76.0 / 60.0, # 76 m/min (D-152 / T-RTG, matches ideal)
		"rtg_gantry_mps": 2.17,         # 130 m/min (telemetry display)
		"landing_dwell_s": 2.0,
		"lock_dwell_s": 3.0,
		"unlock_dwell_s": 2.0,
	},
	PROFILE_FAST: {
		"qc_hoist_empty_up_mps": 75.0,
		"qc_hoist_empty_down_mps": 75.0,
		"qc_hoist_laden_up_mps": 75.0,
		"qc_hoist_laden_down_mps": 75.0,
		"qc_trolley_mps": 100.0,
		"rtg_hoist_empty_up_mps": 30.0,
		"rtg_hoist_empty_down_mps": 30.0,
		"rtg_hoist_laden_up_mps": 30.0,
		"rtg_hoist_laden_down_mps": 30.0,
		"rtg_trolley_mps": 50.0,
		"rtg_gantry_mps": 30.0,
		"landing_dwell_s": 0.2,
		"lock_dwell_s": 0.2,
		"unlock_dwell_s": 0.2,
	},
}

# --- D-140 locked TT diesel fuel rates (choice 4A) ---
const TT_FUEL_DRIVING_LPH := 3.5
const TT_FUEL_STATIONARY_LPH := 1.8

# --- Deterministic crane placeholder rates (D-134; tunable without contract change) ---
const RTG_FUEL_IDLE_LPH := 6.0
const RTG_FUEL_GANTRY_LPH := 14.0
const RTG_FUEL_MOTION_EMPTY_LPH := 16.0
const RTG_FUEL_MOTION_LADEN_LPH := 22.0

# Diesel QC placeholder rates (follow-up to PR #182 SME item 16 / QA m3).
const QC_FUEL_IDLE_LPH := 12.0
const QC_FUEL_MOTION_EMPTY_LPH := 35.0
const QC_FUEL_MOTION_LADEN_LPH := 55.0

const QC_ENERGY_IDLE_KW := 18.0
const QC_ENERGY_MOTION_EMPTY_KW := 90.0
const QC_ENERGY_MOTION_LADEN_KW := 180.0


static func is_representative(profile: String) -> bool:
	return profile == PROFILE_REALISTIC


static func is_crane_type(equipment_type_code: String) -> bool:
	var code = equipment_type_code.strip_edges().to_upper()
	return code == "STS" or code == "QC" or code == "RTG"


static func is_rtg_type(equipment_type_code: String) -> bool:
	return equipment_type_code.strip_edges().to_upper() == "RTG"


static func is_qc_type(equipment_type_code: String) -> bool:
	var code = equipment_type_code.strip_edges().to_upper()
	return code == "STS" or code == "QC"


static func parked_height_m(equipment_type_code: String) -> float:
	return RTG_TOP_HEIGHT_M if is_rtg_type(equipment_type_code) else QC_TOP_HEIGHT_M


static func clear_height_m(equipment_type_code: String) -> float:
	return RTG_CLEAR_HEIGHT_M if is_rtg_type(equipment_type_code) else QC_CLEAR_HEIGHT_M


static func speeds_for(profile: String) -> Dictionary:
	return SPEEDS.get(profile, SPEEDS[PROFILE_REALISTIC])


static func g_mps(profile: String) -> float:
	return float(speeds_for(profile).get("rtg_gantry_mps", 2.17))


static func _profile_speed(profile: String, key: String, equipment_override_m_per_min: float = 0.0) -> float:
	if profile == PROFILE_REALISTIC and equipment_override_m_per_min > 0.0:
		return equipment_override_m_per_min / 60.0
	return float(speeds_for(profile).get(key, 1.0))


## Converts raw duration in seconds to whole 100 ms steps.
## In `fast`, enforces the 0.2 s (2-step) per-phase floor so every phase and
## twistlock edge spans at least two step boundaries.
static func segment_ms(raw_s: float, profile: String, allow_zero: bool = false) -> int:
	if allow_zero and raw_s <= 0.0:
		return 0
	var steps = int(ceil(maxf(raw_s, 0.0) * 1000.0 / float(STEP_MS)))
	var ms = steps * STEP_MS
	if profile == PROFILE_FAST:
		return maxi(ms, FAST_MIN_PHASE_MS)
	return maxi(ms, STEP_MS)


## Parses row and tier indices from a yard slot code such as
## "BLOCK01.7.3.01" (dot) or "BLOCK01-03-02-1" (dash). Returns {"row", "tier"}.
static func parse_slot_row_tier(slot_code: String) -> Dictionary:
	var cleaned = slot_code.strip_edges()
	var parts: PackedStringArray
	if cleaned.contains("."):
		parts = cleaned.split(".")
	elif cleaned.contains("-"):
		parts = cleaned.split("-")
	else:
		return {"row": 1, "tier": 1}
	# Format: <BLOCK>.<BAY>.<ROW>.<TIER>
	if parts.size() >= 4:
		var row = maxi(1, int(parts[2])) if parts[2].is_valid_int() else 1
		var tier = maxi(1, int(parts[3])) if parts[3].is_valid_int() else 1
		return {"row": row, "tier": tier}
	return {"row": 1, "tier": 1}


static func rtg_row_offset_m(row: int) -> float:
	return RTG_LANE_TO_ROW1_M + float(maxi(1, row) - 1) * RTG_ROW_PITCH_M


static func rtg_tier_top_m(tier: int) -> float:
	return float(maxi(1, tier)) * CONTAINER_HEIGHT_M


## Pure D-152 RTG gantry duration (ms) for bay_steps (> 0).
## Fast profile keeps 0 s gantry; realistic uses 130/60 m/s rounded up to 0.1 s.
static func rtg_gantry_ms(bay_steps: float, profile: String) -> int:
	if profile == PROFILE_FAST or bay_steps <= 0.0:
		return 0
	var raw_s = RTG_GANTRY_START_STOP_S + (bay_steps * RTG_BAY_PITCH_M) / RTG_GANTRY_MPS
	return segment_ms(raw_s, profile, true)


## Pure D-152 RTG empty trolley return duration (ms) from prev_offset_m to
## pick_offset_m. Uses allow_zero so a zero-distance return is 0 ms.
static func rtg_empty_trolley_ms(prev_offset_m: float, pick_offset_m: float, profile: String) -> int:
	var dist = absf(prev_offset_m - pick_offset_m)
	if dist <= 0.0001:
		return 0
	var v_trolley = _profile_speed(profile, "rtg_trolley_mps")
	return segment_ms(dist / maxf(v_trolley, 0.01), profile, true)


## Builds the serialisable spreader state for the timed RTG empty trolley
## return (Spreader/Phase = trolley_to_source, horizontal at h_top).
static func new_rtg_empty_return_state(
	profile: String,
	now_ms: int,
	from_offset_m: float,
	to_offset_m: float,
	h_top: float,
	duration_ms: int
) -> Dictionary:
	var state := {
		"kind": "rtg",
		"profile": profile,
		"phase": PHASE_TROLLEY_TO_SOURCE,
		"phase_start_ms": now_ms,
		"phase_end_ms": now_ms + maxi(duration_ms, 0),
		"empty_return_only": true,
		"twistlock_closed": false,
		"laden": false,
		"hoist_height_m": h_top,
		"trolley_offset_m": from_offset_m,
		"hoist_speed_mps": 0.0,
		"trolley_speed_mps": 0.0,
		"h_clear": maxf(h_top - RTG_ARC_RISE_M, 0.0),
		"h_top": h_top,
		"pick_height_m": TT_CHASSIS_TOP_M,
		"drop_height_m": TT_CHASSIS_TOP_M,
		"return_from_offset_m": from_offset_m,
		"source_offset_m": to_offset_m,
		"target_offset_m": to_offset_m,
		"idle_offset_m": to_offset_m,
		"durations_ms": {
			PHASE_TROLLEY_TO_SOURCE: maxi(duration_ms, 0),
		},
	}
	_sample_position(state, now_ms)
	return state


## D-152 / T-QC: QC-only rounding, identical to the OES ideal cycle.
## RTG durations keep segment_ms unchanged.
static func qc_segment_ms(raw_s: float, profile: String) -> int:
	var steps = int(ceil(maxf(raw_s, 0.0) / 0.1 - 1e-9))
	var ms = steps * STEP_MS
	if profile == PROFILE_FAST:
		return maxi(ms, FAST_MIN_PHASE_MS)
	return maxi(ms, STEP_MS)


## Valid lift-speed override in m/min; missing, null or invalid -> 0.0 (default).
static func lift_override(value) -> float:
	if typeof(value) != TYPE_INT and typeof(value) != TYPE_FLOAT:
		return 0.0
	var v = float(value)
	if not is_finite(v) or v <= 0.0:
		return 0.0
	return v


## Pure QC phase durations (ms), including the landing dwell at the end of
## hoist_down_source and the below-deck cell-guide allowances. Shared by the
## move itself and the published cycle bounds.
static func qc_durations_ms(
	profile: String,
	pick_height_m: float,
	slot_offset_m: float,
	h_clear: float,
	h_top: float,
	below_deck: bool,
	lift_empty_m_per_min: float = 0.0,
	lift_laden_m_per_min: float = 0.0
) -> Dictionary:
	var v_trolley = _profile_speed(profile, "qc_trolley_mps")
	var v_he_up = _profile_speed(profile, "qc_hoist_empty_up_mps", lift_empty_m_per_min)
	var v_he_dn = _profile_speed(profile, "qc_hoist_empty_down_mps", lift_empty_m_per_min)
	var v_hl_up = _profile_speed(profile, "qc_hoist_laden_up_mps", lift_laden_m_per_min)
	var v_hl_dn = _profile_speed(profile, "qc_hoist_laden_down_mps", lift_laden_m_per_min)
	var sp = speeds_for(profile)
	var guide_ms = 0
	if below_deck:
		guide_ms = qc_segment_ms(0.2 if profile == PROFILE_FAST else 5.0, profile)
	var t_approach_ms = qc_segment_ms(maxf(
		absf(slot_offset_m) / maxf(v_trolley, 0.01),
		absf(h_top - h_clear) / maxf(v_he_dn, 0.01)
	), profile)
	var t_down_src_ms = qc_segment_ms(absf(h_clear - pick_height_m) / maxf(v_he_dn, 0.01), profile)
	t_down_src_ms += guide_ms + qc_segment_ms(float(sp.landing_dwell_s), profile)
	var t_lock_ms = qc_segment_ms(float(sp.lock_dwell_s), profile)
	var t_clear_up_ms = qc_segment_ms(absf(h_clear - pick_height_m) / maxf(v_hl_up, 0.01), profile) + guide_ms
	var arc_hoist_s = absf(h_top - h_clear) / maxf(v_hl_up, 0.01) + absf(h_top - h_clear) / maxf(v_hl_dn, 0.01)
	var t_traverse_ms = qc_segment_ms(maxf(
		absf(slot_offset_m) / maxf(v_trolley, 0.01),
		arc_hoist_s
	), profile)
	var t_lower_ms = qc_segment_ms(absf(h_clear - TT_CHASSIS_TOP_M) / maxf(v_hl_dn, 0.01), profile)
	var t_unlock_ms = qc_segment_ms(float(sp.unlock_dwell_s), profile)
	var t_hoist_clear_ms = qc_segment_ms(absf(h_top - TT_CHASSIS_TOP_M) / maxf(v_he_up, 0.01), profile)
	return {
		PHASE_TROLLEY_TO_SOURCE: t_approach_ms,
		PHASE_HOIST_DOWN_SOURCE: t_down_src_ms,
		PHASE_LOCKING: t_lock_ms,
		PHASE_CLEAR_UP: t_clear_up_ms,
		PHASE_TRAVERSE: t_traverse_ms,
		PHASE_LOWER: t_lower_ms,
		PHASE_UNLOCKING: t_unlock_ms,
		PHASE_HOIST_UP_CLEAR: t_hoist_clear_ms,
	}


## Builds the initial serialisable spreader state for a QC discharge move.
## pick_height_m can be negative for below-deck vessel slots.
## An explicit geometry (source vessel_slot) gives below_deck and obstacle
## heights; without one, the legacy inference from the pick height applies.
static func new_qc_state(
	profile: String,
	now_ms: int,
	pick_height_m: float = QC_DECK_TIER1_TOP_M,
	slot_offset_m: float = QC_DEFAULT_TROLLEY_M,
	lift_empty_m_per_min: float = 0.0,
	lift_laden_m_per_min: float = 0.0,
	geometry: Dictionary = {}
) -> Dictionary:
	var below_deck = pick_height_m < QC_COAMING_TOP_M
	var h_obstacle = maxf(pick_height_m, TT_CHASSIS_TOP_M)
	if str(geometry.get("source", "")) == "vessel_slot":
		below_deck = bool(geometry.get("below_deck", false))
		h_obstacle = maxf(h_obstacle, float(geometry.get("coaming_top_m", QC_COAMING_TOP_M)))
		h_obstacle = maxf(h_obstacle, float(geometry.get("neighbour_top_m", QC_COAMING_TOP_M)))
	else:
		h_obstacle = maxf(h_obstacle, QC_COAMING_TOP_M if below_deck else QC_DECK_TIER1_TOP_M)
	var h_clear = h_obstacle + QC_CLEARANCE_MARGIN_M
	var h_top = h_clear + QC_ARC_RISE_M
	var d = qc_durations_ms(
		profile, pick_height_m, slot_offset_m, h_clear, h_top, below_deck,
		lift_empty_m_per_min, lift_laden_m_per_min
	)
	return {
		"kind": "qc",
		"profile": profile,
		"phase": PHASE_TROLLEY_TO_SOURCE,
		"phase_start_ms": now_ms,
		"phase_end_ms": now_ms + int(d[PHASE_TROLLEY_TO_SOURCE]),
		"landing_dwell_ms": qc_segment_ms(float(speeds_for(profile).landing_dwell_s), profile),
		"below_deck": below_deck,
		"twistlock_closed": false,
		"laden": false,
		"hoist_height_m": h_top,
		"trolley_offset_m": 0.0,
		"hoist_speed_mps": 0.0,
		"trolley_speed_mps": 0.0,
		"h_clear": h_clear,
		"h_top": h_top,
		"pick_height_m": pick_height_m,
		"drop_height_m": TT_CHASSIS_TOP_M,
		"source_offset_m": slot_offset_m,
		"target_offset_m": 0.0,
		"durations_ms": d,
	}


## Builds the initial serialisable spreader state for an RTG move (starts when
## the RTG picks from the TT after gantry_to_bay positioning completes).
static func new_rtg_state(
	profile: String,
	now_ms: int,
	slot_code: String = "",
	lift_empty_m_per_min: float = 0.0,
	lift_laden_m_per_min: float = 0.0,
	block_max_tier: int = RTG_MAX_BLOCK_TIERS
) -> Dictionary:
	var rt = parse_slot_row_tier(slot_code)
	var target_offset_m = rtg_row_offset_m(int(rt.row))
	var drop_height_m = rtg_tier_top_m(int(rt.tier))
	var eff_max_tier = block_max_tier if block_max_tier >= 1 else RTG_MAX_BLOCK_TIERS
	var block_clear_h = float(eff_max_tier) * CONTAINER_HEIGHT_M + RTG_CLEARANCE_MARGIN_M
	var h_clear = maxf(block_clear_h, drop_height_m + RTG_CLEARANCE_MARGIN_M)
	var h_top = h_clear + RTG_ARC_RISE_M
	var v_trolley = _profile_speed(profile, "rtg_trolley_mps")
	var v_he_up = _profile_speed(profile, "rtg_hoist_empty_up_mps", lift_empty_m_per_min)
	var v_he_dn = _profile_speed(profile, "rtg_hoist_empty_down_mps", lift_empty_m_per_min)
	var v_hl_up = _profile_speed(profile, "rtg_hoist_laden_up_mps", lift_laden_m_per_min)
	var v_hl_dn = _profile_speed(profile, "rtg_hoist_laden_down_mps", lift_laden_m_per_min)
	var sp = speeds_for(profile)

	var t_down_only_ms = segment_ms(absf(h_top - TT_CHASSIS_TOP_M) / maxf(v_he_dn, 0.01), profile)
	var t_land_ms = segment_ms(float(sp.landing_dwell_s), profile)
	var t_down_src_ms = t_down_only_ms + t_land_ms
	var t_lock_ms = segment_ms(float(sp.lock_dwell_s), profile)
	var t_clear_up_ms = segment_ms(absf(h_clear - TT_CHASSIS_TOP_M) / maxf(v_hl_up, 0.01), profile)
	var arc_hoist_s = absf(h_top - h_clear) / maxf(v_hl_up, 0.01) + absf(h_top - h_clear) / maxf(v_hl_dn, 0.01)
	var t_traverse_ms = segment_ms(maxf(
		absf(target_offset_m) / maxf(v_trolley, 0.01),
		arc_hoist_s
	), profile)
	var t_lower_ms = segment_ms(absf(h_clear - drop_height_m) / maxf(v_hl_dn, 0.01), profile)
	var t_unlock_ms = segment_ms(float(sp.unlock_dwell_s), profile)
	var t_hoist_clear_ms = segment_ms(absf(h_top - drop_height_m) / maxf(v_he_up, 0.01), profile)

	return {
		"kind": "rtg",
		"profile": profile,
		"phase": PHASE_HOIST_DOWN_SOURCE,
		"phase_start_ms": now_ms,
		"phase_end_ms": now_ms + t_down_src_ms,
		"landing_dwell_ms": t_land_ms,
		"twistlock_closed": false,
		"laden": false,
		"hoist_height_m": h_top,
		"trolley_offset_m": 0.0,
		"hoist_speed_mps": 0.0,
		"trolley_speed_mps": 0.0,
		"h_clear": h_clear,
		"h_top": h_top,
		"pick_height_m": TT_CHASSIS_TOP_M,
		"drop_height_m": drop_height_m,
		"source_offset_m": 0.0,
		"target_offset_m": target_offset_m,
		"idle_offset_m": 0.0,
		"durations_ms": {
			PHASE_HOIST_DOWN_SOURCE: t_down_src_ms,
			PHASE_LOCKING: t_lock_ms,
			PHASE_CLEAR_UP: t_clear_up_ms,
			PHASE_TRAVERSE: t_traverse_ms,
			PHASE_LOWER: t_lower_ms,
			PHASE_UNLOCKING: t_unlock_ms,
			PHASE_HOIST_UP_CLEAR: t_hoist_clear_ms,
		},
	}


## Total RTG spreader path duration (ms) from pick to the end of hoist_up_clear
## (including landing dwell) for (row, tier, block_max_tier) and effective lift
## speeds. Used by margin checks and Sim/Timing/RtgHold{Min,Max}S bounds.
static func rtg_spreader_path_ms(
	profile: String,
	row: int,
	tier: int,
	block_max_tier: int = RTG_MAX_BLOCK_TIERS,
	lift_empty_m_per_min: float = 0.0,
	lift_laden_m_per_min: float = 0.0
) -> int:
	var st = new_rtg_state(
		profile, 0, "BLOCK.1.%d.%d" % [maxi(1, row), maxi(1, tier)],
		lift_empty_m_per_min, lift_laden_m_per_min, block_max_tier
	)
	var d: Dictionary = st.get("durations_ms", {})
	var total = 0
	for k in d.keys():
		total += int(d[k])
	return total


## Post-release empty hoist clear (D-139 §5). Given the spreader state of a
## command that just deposited its container, returns the serialisable
## hoist_up_clear state the (now idle) crane runs until it is parked at h_top,
## or {} when there is nothing to hoist (skip/cancel park immediately, or the
## spreader is already parked). Deposit events are not affected.
static func begin_post_release_clear(state: Dictionary, now_ms: int) -> Dictionary:
	if state.is_empty():
		return {}
	var ret: Dictionary = state.duplicate(true)
	var phase = str(ret.get("phase", PHASE_IDLE))
	if phase == PHASE_IDLE:
		return {}
	ret["twistlock_closed"] = false
	ret["laden"] = false
	if phase != PHASE_HOIST_UP_CLEAR:
		# Released without stepping through unlock (late-TT deposit while the
		# QC held the container): hoist clear from wherever the spreader is.
		_sample_position(ret, now_ms)
		var from_h = float(ret.get("hoist_height_m", 0.0))
		var h_top = float(ret.get("h_top", QC_TOP_HEIGHT_M))
		var drop_h = float(ret.get("drop_height_m", TT_CHASSIS_TOP_M))
		if absf(h_top - from_h) < 0.001:
			return {}
		var d: Dictionary = ret.get("durations_ms", {})
		var full_ms = int(d.get(PHASE_HOIST_UP_CLEAR, 0))
		var full_dist = absf(h_top - drop_h)
		var dur_ms = full_ms
		if full_dist > 0.001:
			dur_ms = int(round(float(full_ms) * absf(h_top - from_h) / full_dist / float(STEP_MS))) * STEP_MS
		var profile = str(ret.get("profile", PROFILE_REALISTIC))
		dur_ms = maxi(dur_ms, FAST_MIN_PHASE_MS if profile == PROFILE_FAST else STEP_MS)
		ret["clear_from_height_m"] = from_h
		_enter_phase(ret, PHASE_HOIST_UP_CLEAR, now_ms, dur_ms)
	step(ret, now_ms, true)
	if str(ret.get("phase", PHASE_IDLE)) == PHASE_IDLE:
		return {}
	# Park at this move's own travel height once the clear ends (below-deck QC
	# moves can have h_top 19.5 m instead of the 21.6 m default).
	ret["park_height_m"] = float(ret.get("h_top", QC_TOP_HEIGHT_M))
	return ret


static func parked_che_fields(
	equipment_type_code: String,
	trolley_offset_m: float = 0.0,
	park_height: float = -1.0
) -> Dictionary:
	var h = park_height if park_height >= 0.0 else parked_height_m(equipment_type_code)
	return {
		"twistlock_closed": false,
		"hoist_height_m": h,
		"trolley_offset_m": trolley_offset_m,
		"hoist_speed_mps": 0.0,
		"trolley_speed_mps": 0.0,
		"spreader_phase": PHASE_IDLE,
	}


static func apply_state_to_che(che: Dictionary, state: Dictionary) -> bool:
	var changed = false
	var new_phase = str(state.get("phase", PHASE_IDLE))
	var new_lock = bool(state.get("twistlock_closed", false))
	if str(che.get("spreader_phase", PHASE_IDLE)) != new_phase:
		changed = true
	if bool(che.get("twistlock_closed", false)) != new_lock:
		changed = true
	che["spreader_phase"] = new_phase
	che["twistlock_closed"] = new_lock
	che["hoist_height_m"] = float(state.get("hoist_height_m", parked_height_m(str(che.get("equipment_type_code", "")))))
	che["trolley_offset_m"] = float(state.get("trolley_offset_m", 0.0))
	# Unsigned speeds (>= 0) enforced at the boundary.
	che["hoist_speed_mps"] = absf(float(state.get("hoist_speed_mps", 0.0)))
	che["trolley_speed_mps"] = absf(float(state.get("trolley_speed_mps", 0.0)))
	return changed


static func reset_che_to_parked(
	che: Dictionary,
	trolley_offset_m: float = 0.0,
	park_height: float = -1.0
) -> bool:
	var fields = parked_che_fields(str(che.get("equipment_type_code", "")), trolley_offset_m, park_height)
	return apply_state_to_che(che, fields)


static func lower_and_unlock_ms(state: Dictionary) -> int:
	var d: Dictionary = state.get("durations_ms", {})
	return int(d.get(PHASE_LOWER, 0)) + int(d.get(PHASE_UNLOCKING, 0))


## Advances spreader state to `now_ms`. Returns a dictionary describing
## edge transitions crossed during this call:
## {"locked": bool, "unlocked": bool, "holding_at_clear": bool, "phase_changed": bool}
static func step(state: Dictionary, now_ms: int, allow_lower: bool = false) -> Dictionary:
	var result := {"locked": false, "unlocked": false, "holding_at_clear": false, "phase_changed": false}
	if state.is_empty():
		return result
	var start_phase = str(state.get("phase", PHASE_IDLE))
	var d: Dictionary = state.get("durations_ms", {})
	var kind = str(state.get("kind", "qc"))

	for _guard in range(12):
		var phase = str(state.get("phase", PHASE_IDLE))
		if phase == PHASE_IDLE:
			break
		if phase == PHASE_HOIST_UP_LOADED:
			if allow_lower:
				_enter_phase(state, PHASE_LOWER, now_ms, int(d.get(PHASE_LOWER, 0)))
				continue
			result["holding_at_clear"] = true
			break
		var end_ms = int(state.get("phase_end_ms", now_ms))
		if now_ms < end_ms:
			break
		# #192 m-1 Option A: resume stages chain into the normal approach.
		if _resume_transition(state, end_ms):
			continue
		# Phase reached its end boundary — transition cleanly.
		if phase == PHASE_TROLLEY_TO_SOURCE:
			if bool(state.get("empty_return_only", false)):
				state["idle_offset_m"] = float(state.get("source_offset_m", 0.0))
				_enter_phase(state, PHASE_IDLE, end_ms, 0)
				break
			_enter_phase(state, PHASE_HOIST_DOWN_SOURCE, end_ms, int(d.get(PHASE_HOIST_DOWN_SOURCE, 0)))
		elif phase == PHASE_HOIST_DOWN_SOURCE:
			_enter_phase(state, PHASE_LOCKING, end_ms, int(d.get(PHASE_LOCKING, 0)))
		elif phase == PHASE_LOCKING:
			state["twistlock_closed"] = true
			state["laden"] = true
			result["locked"] = true
			_enter_phase(state, PHASE_CLEAR_UP, end_ms, int(d.get(PHASE_CLEAR_UP, 0)))
		elif phase == PHASE_CLEAR_UP:
			_enter_phase(state, PHASE_TRAVERSE, end_ms, int(d.get(PHASE_TRAVERSE, 0)))
		elif phase == PHASE_TRAVERSE:
			if kind == "qc" and not allow_lower:
				state["phase"] = PHASE_HOIST_UP_LOADED
				state["phase_start_ms"] = end_ms
				state["phase_end_ms"] = end_ms
				result["holding_at_clear"] = true
				break
			_enter_phase(state, PHASE_LOWER, end_ms, int(d.get(PHASE_LOWER, 0)))
		elif phase == PHASE_LOWER:
			_enter_phase(state, PHASE_UNLOCKING, end_ms, int(d.get(PHASE_UNLOCKING, 0)))
		elif phase == PHASE_UNLOCKING:
			state["twistlock_closed"] = false
			state["laden"] = false
			result["unlocked"] = true
			# D-139 §5: the cycle ends at the end of the empty hoist clear after
			# release, so unlock enters hoist_up_clear (back to h_top) instead of idle.
			_enter_phase(state, PHASE_HOIST_UP_CLEAR, end_ms, int(d.get(PHASE_HOIST_UP_CLEAR, 0)))
		elif phase == PHASE_HOIST_UP_CLEAR:
			if kind == "rtg":
				state["idle_offset_m"] = float(state.get("target_offset_m", 0.0))
			_enter_phase(state, PHASE_IDLE, end_ms, 0)
			if state.has("park_height_m"):
				state["h_top"] = float(state["park_height_m"])
			break
		else:
			break

	_sample_position(state, now_ms)
	result["phase_changed"] = (str(state.get("phase", PHASE_IDLE)) != start_phase)
	if str(state.get("phase", PHASE_IDLE)) == PHASE_HOIST_UP_LOADED:
		result["holding_at_clear"] = true
	return result


static func _enter_phase(state: Dictionary, next_phase: String, start_ms: int, duration_ms: int):
	state["phase"] = next_phase
	state["phase_start_ms"] = start_ms
	state["phase_end_ms"] = start_ms + maxi(duration_ms, 0)


## Pure position/speed evaluation for the current phase at `now_ms`.
## Speeds are strictly unsigned (>= 0).
static func _sample_position(state: Dictionary, now_ms: int):
	var phase = str(state.get("phase", PHASE_IDLE))
	var h_clear = float(state.get("h_clear", QC_CLEAR_HEIGHT_M))
	var h_top = float(state.get("h_top", QC_TOP_HEIGHT_M))
	var pick_h = float(state.get("pick_height_m", QC_DECK_TIER1_TOP_M))
	var drop_h = float(state.get("drop_height_m", TT_CHASSIS_TOP_M))
	var src_x = float(state.get("source_offset_m", 0.0))
	var tgt_x = float(state.get("target_offset_m", 0.0))
	var start_ms = int(state.get("phase_start_ms", now_ms))
	var end_ms = int(state.get("phase_end_ms", now_ms))
	var dur_ms = maxi(end_ms - start_ms, 0)
	var dur_s = float(dur_ms) / 1000.0
	var u = 1.0 if dur_ms <= 0 else clampf(float(now_ms - start_ms) / float(dur_ms), 0.0, 1.0)

	var resume_stage = str(state.get("resume_stage", ""))
	if resume_stage == RESUME_CLIMB or resume_stage == RESUME_SHIFT or resume_stage == RESUME_SETTLE:
		var rx0 = float(state.get("resume_x0", 0.0))
		var rh0 = float(state.get("resume_h0", h_top))
		var rx1 = float(state.get("resume_x1", 0.0))
		var rh1 = float(state.get("resume_h1", h_top))
		var rx = lerpf(rx0, rx1, u)
		var rh = lerpf(rh0, rh1, u)
		if str(state.get("kind", "qc")) == "rtg":
			rh = maxf(rh, 0.0)
		state["trolley_offset_m"] = rx
		state["hoist_height_m"] = rh
		state["trolley_speed_mps"] = absf(rx1 - rx0) / dur_s if dur_s > 0.0 else 0.0
		state["hoist_speed_mps"] = absf(rh1 - rh0) / dur_s if dur_s > 0.0 else 0.0
		return

	var x = tgt_x
	var h = h_top
	var vx = 0.0
	var vh = 0.0

	if phase == PHASE_IDLE:
		x = float(state.get("idle_offset_m", 0.0)) if str(state.get("kind", "qc")) == "rtg" else 0.0
		h = h_top
	elif phase == PHASE_TROLLEY_TO_SOURCE:
		if str(state.get("kind", "qc")) == "rtg":
			# D-152 RTG empty trolley return: horizontal at h_top from previous offset to pick.
			var from_x = float(state.get("return_from_offset_m", 0.0))
			x = lerpf(from_x, src_x, u)
			h = h_top
			if dur_s > 0.0:
				vx = absf(src_x - from_x) / dur_s
			vh = 0.0
		else:
			# QC reverse half-parabola from (0, h_top) -> (src_x, h_clear)
			x = lerpf(0.0, src_x, u)
			h = h_clear + (h_top - h_clear) * (1.0 - u * u)
			if dur_s > 0.0:
				vx = absf(src_x) / dur_s
				vh = absf((h_top - h_clear) * 2.0 * u) / dur_s
	elif phase == PHASE_HOIST_DOWN_SOURCE:
		var from_h = h_clear if str(state.get("kind", "qc")) == "qc" else h_top
		x = src_x
		var land_ms = int(state.get("landing_dwell_ms", 0))
		if land_ms > 0 and dur_ms > 0:
			var move_ms = maxi(dur_ms - land_ms, 0)
			var elapsed_ms = clampi(now_ms - start_ms, 0, dur_ms)
			if move_ms <= 0 or elapsed_ms >= move_ms:
				h = pick_h
				vh = 0.0
			else:
				var u_move = clampf(float(elapsed_ms) / float(move_ms), 0.0, 1.0)
				h = lerpf(from_h, pick_h, u_move)
				vh = absf(from_h - pick_h) / (float(move_ms) / 1000.0)
		else:
			h = lerpf(from_h, pick_h, u)
			if dur_s > 0.0:
				vh = absf(from_h - pick_h) / dur_s
	elif phase == PHASE_LOCKING:
		x = src_x
		h = pick_h
	elif phase == PHASE_CLEAR_UP:
		x = src_x
		h = lerpf(pick_h, h_clear, u)
		if dur_s > 0.0:
			vh = absf(h_clear - pick_h) / dur_s
	elif phase == PHASE_TRAVERSE:
		# Parabolic arc: h(u) = h_clear + (h_top - h_clear) * 4u(1 - u), upward
		x = lerpf(src_x, tgt_x, u)
		h = h_clear + (h_top - h_clear) * 4.0 * u * (1.0 - u)
		if dur_s > 0.0:
			vx = absf(tgt_x - src_x) / dur_s
			vh = absf((h_top - h_clear) * 4.0 * (1.0 - 2.0 * u)) / dur_s
	elif phase == PHASE_HOIST_UP_LOADED:
		x = tgt_x
		h = h_clear
	elif phase == PHASE_LOWER:
		x = tgt_x
		h = lerpf(h_clear, drop_h, u)
		if dur_s > 0.0:
			vh = absf(h_clear - drop_h) / dur_s
	elif phase == PHASE_UNLOCKING:
		x = tgt_x
		h = drop_h
	elif phase == PHASE_HOIST_UP_CLEAR:
		x = tgt_x
		var clear_from_h = float(state.get("clear_from_height_m", drop_h))
		h = lerpf(clear_from_h, h_top, u)
		if dur_s > 0.0:
			vh = absf(h_top - clear_from_h) / dur_s

	# Enforce RTG non-negative yard datum.
	if str(state.get("kind", "qc")) == "rtg":
		h = maxf(h, 0.0)

	state["trolley_offset_m"] = x
	state["hoist_height_m"] = h
	state["trolley_speed_mps"] = absf(vx)
	state["hoist_speed_mps"] = absf(vh)


static func is_moving_phase(phase: String) -> bool:
	return phase in [
		PHASE_TROLLEY_TO_SOURCE,
		PHASE_HOIST_DOWN_SOURCE,
		PHASE_CLEAR_UP,
		PHASE_TRAVERSE,
		PHASE_LOWER,
		PHASE_HOIST_UP_CLEAR,
	]


static func _energy_source(che: Dictionary) -> String:
	var eq: Dictionary = che.get("equipment_type_details", {})
	return str(eq.get("energy_source", "")).strip_edges().to_upper()


static func uses_electric_energy(che: Dictionary) -> bool:
	var code = str(che.get("equipment_type_code", "")).strip_edges().to_upper()
	var src = _energy_source(che)
	if src == "ELECTRIC" or src == "HYBRID":
		return true
	if src == "DIESEL" or src == "GAS":
		return false
	# Default when bootstrap omits energy_source: QCs are electric, RTGs/TTs diesel.
	return is_qc_type(code)


static func uses_fuel(che: Dictionary) -> bool:
	var src = _energy_source(che)
	if src == "ELECTRIC":
		return false
	if src == "DIESEL" or src == "GAS" or src == "HYBRID":
		return true
	var code = str(che.get("equipment_type_code", "")).strip_edges().to_upper()
	return not is_qc_type(code)


## Computes deterministic fuel rate (L/h) for a CHE's current state.
## TT uses locked D-140 rates (3.5 L/h driving / 1.8 L/h stationary).
static func fuel_rate_lph(che: Dictionary, is_driving: bool, phase: String = "", laden: bool = false) -> float:
	if not bool(che.get("powered_on", false)) or not uses_fuel(che):
		return 0.0
	var code = str(che.get("equipment_type_code", "")).strip_edges().to_upper()
	if is_rtg_type(code):
		if is_driving:
			return RTG_FUEL_GANTRY_LPH
		if is_moving_phase(phase):
			return RTG_FUEL_MOTION_LADEN_LPH if laden else RTG_FUEL_MOTION_EMPTY_LPH
		return RTG_FUEL_IDLE_LPH
	if is_qc_type(code):
		# Diesel/Gas QC: deterministic placeholder fuel rates (same status as the
		# RTG diesel placeholders; pending SME calibration). A Hybrid QC keeps
		# reporting its electric share only.
		var src = _energy_source(che)
		if src == "DIESEL" or src == "GAS":
			if is_moving_phase(phase):
				return QC_FUEL_MOTION_LADEN_LPH if laden else QC_FUEL_MOTION_EMPTY_LPH
			return QC_FUEL_IDLE_LPH
		return 0.0
	# TT (D-140 locked choice 4A)
	return TT_FUEL_DRIVING_LPH if is_driving else TT_FUEL_STATIONARY_LPH


## Computes deterministic electrical power draw (kW) for electric/hybrid cranes.
static func energy_power_kw(che: Dictionary, phase: String = "", laden: bool = false) -> float:
	if not bool(che.get("powered_on", false)) or not uses_electric_energy(che):
		return 0.0
	if is_moving_phase(phase):
		return QC_ENERGY_MOTION_LADEN_KW if laden else QC_ENERGY_MOTION_EMPTY_KW
	return QC_ENERGY_IDLE_KW



# --- #192 m-1, Yael Board 7 Option A (25 Dec 2026): back-to-back command during
# the post-release hoist_up_clear continues from the spreader's current height
# and trolley offset instead of teleporting to the next move's h_top. ---

const RESUME_CLIMB := "climb"
const RESUME_SHIFT := "shift"
const RESUME_SETTLE := "settle"
const RESUME_HOLD := "hold"


## Current hoist height / trolley offset of a post-release clear state.
static func post_release_position(ret: Dictionary, now_ms: int) -> Dictionary:
	if ret.is_empty():
		return {}
	var probe: Dictionary = ret.duplicate(true)
	_sample_position(probe, now_ms)
	return {
		"hoist_height_m": float(probe.get("hoist_height_m", 0.0)),
		"trolley_offset_m": float(probe.get("trolley_offset_m", 0.0)),
		"active": str(probe.get("phase", PHASE_IDLE)) == PHASE_HOIST_UP_CLEAR,
	}


static func _resume_speeds(state: Dictionary, lift_empty_m_per_min: float) -> Dictionary:
	var profile = str(state.get("profile", PROFILE_REALISTIC))
	var kind = str(state.get("kind", "qc"))
	return {
		"up": _profile_speed(profile, "%s_hoist_empty_up_mps" % kind, lift_empty_m_per_min),
		"down": _profile_speed(profile, "%s_hoist_empty_down_mps" % kind, lift_empty_m_per_min),
		"trolley": _profile_speed(profile, "%s_trolley_mps" % kind),
	}


## Starts the freshly built spreader state of a new QC/RTG command from the
## position the previous post-release clear had reached (from_h, from_x).
## Plan (empty spreader, twistlock open):
## 1. climb: if below this move's h_clear, hoist straight up to h_clear at the
##    current trolley offset (no trolley motion under the obstacle height);
## 2. shift: trolley to this move's source offset at or above h_clear, ending
##    at h_clear (QC, where hoist_down_source starts) or h_top (RTG, where
##    hoist_down_source starts);
## 3. settle (RTG only, already over the lane): hoist straight to h_top;
## 4. RTG: hold there until the TT hand-off starts the pick (resume_hold);
##    QC: continue straight into the normal approach.
## Returns the state unchanged when the spreader is already where the normal
## start would put it.
static func resume_from_post_release(
	state: Dictionary,
	from_h: float,
	from_x: float,
	now_ms: int,
	lift_empty_m_per_min: float = 0.0
) -> Dictionary:
	if state.is_empty():
		return state
	var kind = str(state.get("kind", "qc"))
	var h_clear = float(state.get("h_clear", QC_CLEAR_HEIGHT_M))
	var h_top = float(state.get("h_top", QC_TOP_HEIGHT_M))
	var src_x = float(state.get("source_offset_m", 0.0))
	var normal_h = float(state.get("hoist_height_m", h_top))
	var normal_x = float(state.get("trolley_offset_m", 0.0))
	if absf(from_h - normal_h) < 0.001 and absf(from_x - normal_x) < 0.001:
		return state
	var v = _resume_speeds(state, lift_empty_m_per_min)
	state["resume_clear"] = true
	state["resume_v_up"] = float(v.up)
	state["resume_v_down"] = float(v.down)
	state["resume_v_trolley"] = float(v.trolley)
	state["twistlock_closed"] = false
	state["laden"] = false
	state["hoist_height_m"] = from_h
	state["trolley_offset_m"] = from_x
	state["hoist_speed_mps"] = 0.0
	state["trolley_speed_mps"] = 0.0
	if from_h < h_clear - 0.001:
		_resume_begin(state, RESUME_CLIMB, now_ms, from_x, from_h, from_x, h_clear)
	else:
		_resume_after_climb(state, now_ms, from_x, from_h)
	_sample_position(state, now_ms)
	return state


static func _resume_begin(state: Dictionary, stage: String, now_ms: int, x0: float, h0: float, x1: float, h1: float):
	var profile = str(state.get("profile", PROFILE_REALISTIC))
	var v_up = float(state.get("resume_v_up", 1.0))
	var v_down = float(state.get("resume_v_down", 1.0))
	var v_tr = float(state.get("resume_v_trolley", 1.0))
	var v_h = v_up if h1 >= h0 else v_down
	var raw_s = maxf(absf(x1 - x0) / maxf(v_tr, 0.01), absf(h1 - h0) / maxf(v_h, 0.01))
	state["resume_stage"] = stage
	state["resume_x0"] = x0
	state["resume_h0"] = h0
	state["resume_x1"] = x1
	state["resume_h1"] = h1
	var phase = PHASE_TROLLEY_TO_SOURCE if stage == RESUME_SHIFT else PHASE_HOIST_UP_CLEAR
	var resume_ms = qc_segment_ms(raw_s, profile) if str(state.get("kind", "qc")) == "qc" else segment_ms(raw_s, profile)
	_enter_phase(state, phase, now_ms, resume_ms)


static func _resume_after_climb(state: Dictionary, now_ms: int, x: float, h: float):
	var kind = str(state.get("kind", "qc"))
	var h_clear = float(state.get("h_clear", QC_CLEAR_HEIGHT_M))
	var h_top = float(state.get("h_top", QC_TOP_HEIGHT_M))
	var kind_start_x = 0.0
	var src_x = float(state.get("source_offset_m", 0.0))
	if kind == "qc":
		# QC: from the quay lane the empty spreader trolleys out to the vessel
		# slot at or above h_clear, arriving at h_clear where hoist_down_source
		# starts (no extra climb to h_top first). From elsewhere it first returns
		# to the quay lane at h_top and then runs the normal approach.
		if absf(x - kind_start_x) <= 0.001:
			if absf(src_x - kind_start_x) > 0.001:
				_resume_begin(state, RESUME_SHIFT, now_ms, x, h, src_x, h_clear)
			else:
				_resume_finish(state, now_ms, h)
		elif absf(x - src_x) <= 0.001 and absf(h - h_clear) <= 0.001:
			_resume_finish(state, now_ms, h)
		else:
			_resume_begin(state, RESUME_SHIFT, now_ms, x, h, kind_start_x, h_top)
			state["resume_via_lane"] = true
		return
	if absf(x - src_x) > 0.001:
		_resume_begin(state, RESUME_SHIFT, now_ms, x, h, src_x, h_top)
	elif absf(h - h_top) > 0.001:
		_resume_begin(state, RESUME_SETTLE, now_ms, x, h, x, h_top)
	else:
		_resume_finish(state, now_ms, h)


## Resume path done: QC continues with its normal approach (reverse
## half-parabola from h_top, or straight down when already at h_clear); RTG
## holds over the lane until the TT hand-off starts the pick.
static func _resume_finish(state: Dictionary, now_ms: int, h: float):
	var kind = str(state.get("kind", "qc"))
	var d: Dictionary = state.get("durations_ms", {})
	state.erase("resume_stage")
	if kind == "rtg":
		if bool(state.get("resume_picked", false)):
			_resume_start_rtg_down(state, now_ms)
			return
		state["resume_stage"] = RESUME_HOLD
		state["phase"] = PHASE_IDLE
		state["phase_start_ms"] = now_ms
		state["phase_end_ms"] = now_ms
		return
	var h_clear = float(state.get("h_clear", QC_CLEAR_HEIGHT_M))
	if absf(h - h_clear) < 0.001:
		# Arrived over the vessel slot at h_clear: lower to the pick.
		_enter_phase(state, PHASE_HOIST_DOWN_SOURCE, now_ms, int(d.get(PHASE_HOIST_DOWN_SOURCE, 0)))
	else:
		_enter_phase(state, PHASE_TROLLEY_TO_SOURCE, now_ms, int(d.get(PHASE_TROLLEY_TO_SOURCE, 0)))


## Advances a resume stage whose end boundary was reached. Returns true when
## the caller must not apply the normal phase transition.
static func _resume_transition(state: Dictionary, end_ms: int) -> bool:
	if not state.has("resume_stage"):
		return false
	var stage = str(state.get("resume_stage", ""))
	var x1 = float(state.get("resume_x1", 0.0))
	var h1 = float(state.get("resume_h1", 0.0))
	if stage == RESUME_CLIMB:
		_resume_after_climb(state, end_ms, x1, h1)
		return true
	if stage == RESUME_SHIFT:
		if bool(state.get("resume_via_lane", false)):
			state.erase("resume_via_lane")
			state.erase("resume_stage")
			var dq: Dictionary = state.get("durations_ms", {})
			_enter_phase(state, PHASE_TROLLEY_TO_SOURCE, end_ms, int(dq.get(PHASE_TROLLEY_TO_SOURCE, 0)))
			return true
		_resume_finish(state, end_ms, h1)
		return true
	if stage == RESUME_SETTLE:
		_resume_finish(state, end_ms, h1)
		return true
	if stage == RESUME_HOLD:
		return true
	return false


## True while a resumed spreader is still clearing / returning to its source.
static func resume_in_progress(state: Dictionary) -> bool:
	var stage = str(state.get("resume_stage", ""))
	return stage == RESUME_CLIMB or stage == RESUME_SHIFT or stage == RESUME_SETTLE


## RTG pick (TT hand-off): if the resumed spreader already holds over the lane,
## start the normal hoist down now; otherwise it keeps clearing and lowers as
## soon as it holds. Without a resume the normal fresh state is returned.
static func rtg_pick_state(command_spreader: Dictionary, fresh: Dictionary, now_ms: int) -> Dictionary:
	if command_spreader.is_empty() or not bool(command_spreader.get("resume_clear", false)):
		return fresh
	var sp: Dictionary = command_spreader.duplicate(true)
	sp["resume_picked"] = true
	if str(sp.get("resume_stage", "")) == RESUME_HOLD:
		_resume_start_rtg_down(sp, now_ms)
	return sp


static func _resume_start_rtg_down(state: Dictionary, now_ms: int):
	var d: Dictionary = state.get("durations_ms", {})
	state.erase("resume_stage")
	_enter_phase(state, PHASE_HOIST_DOWN_SOURCE, now_ms, int(d.get(PHASE_HOIST_DOWN_SOURCE, 0)))
