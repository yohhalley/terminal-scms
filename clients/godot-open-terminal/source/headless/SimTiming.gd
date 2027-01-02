extends RefCounted

## TCL-034: simulation timing profiles and the time-out margin rule.
##
## D-152: QC and RTG cycles are position-based in both profiles. There are no
## fixed crane holds; the old crane wait environment keys are ignored with a
## warning. The no-show and stall time-outs have one default for both profiles
## (TCL-011 hand-off design §6.1).
##
## Default profile: `realistic` (D-039: the testing server is the demo). CI,
## the unit tests and the broker job set SIMULATOR_TIMING_PROFILE=fast explicitly.
## - `realistic`: QC and RTG lifts use the lift speeds from the bootstrap
##   snapshot, or the defaults when none are configured. QC cycle bounds come
##   from the representative moves; RTG bounds come from the yard layout.
##   The RTG no-show clock (W4) starts only when positioning ends (D-052).
## - `fast`: the same paths at fast speeds; lift-speed overrides are ignored
##   (test profile used by CI).

const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")

## D-152 / T-QC: fixed representative QC moves [pick, trolley, below deck,
## obstacle top], in metres. TV PIONEER extremes and the placeholder; these are
## machine-only reference bounds, not typical productivity.
const QC_REPRESENTATIVE_MOVES := [
	[16.59, 23.35, false, 16.59],
	[18.1, 45.0, false, 18.1],
	[16.59, 70.85, false, 32.13],
	[11.99, 25.85, true, 14.0],
	[-13.91, 68.35, true, 14.0],
]
## D-054: realistic RTG cycle, inclusive whole seconds [min, max]; RTG fallback only.
const REALISTIC_RTG_CYCLE_S := [60, 60]
## D-058: RTG positioning before the truck arrives (whole seconds, realistic).
const REALISTIC_RTG_POSITIONING_S := 30
## Legacy values used by the RTG fallback range and its helper functions.
const QC_SIMULATED_MOTION_S := 0
const RTG_SIMULATED_MOTION_S := REALISTIC_RTG_POSITIONING_S

const PROFILE_FAST := "fast"
const PROFILE_REALISTIC := "realistic"
const DEFAULT_PROFILE := PROFILE_REALISTIC
## RTG fallback range; QC bounds are computed by qc_cycle_bounds.
const PROFILES := {
	PROFILE_FAST: {"rtg_hold": [2, 5], "rtg_positioning_s": 0},
	PROFILE_REALISTIC: {
		"rtg_cycle": REALISTIC_RTG_CYCLE_S,
		"rtg_positioning_s": REALISTIC_RTG_POSITIONING_S,
	},
}
const SIMULATED_MOTION_S := {"qc": QC_SIMULATED_MOTION_S, "rtg": RTG_SIMULATED_MOTION_S}
## D-037: a fast-profile step never takes longer than this.
const FAST_STEP_CAP_S := 5

## D-152 / T-RTG missing-layout fallback bounds (whole seconds, realistic at
## default 1.1 m/s hoist): 120 s gantry + 20 s return = 140 s positioning,
## and 70 s longest path (22 s non-hoist + 48 s hoist scaled if lift < 1.1 m/s).
const MISSING_LAYOUT_RTG_GANTRY_S := 120
const MISSING_LAYOUT_RTG_RETURN_S := 20
const MISSING_LAYOUT_RTG_POSITIONING_S := MISSING_LAYOUT_RTG_GANTRY_S + MISSING_LAYOUT_RTG_RETURN_S
const MISSING_LAYOUT_RTG_PATH_MIN_S := 24
const MISSING_LAYOUT_RTG_PATH_MAX_S := 70
const MISSING_LAYOUT_RTG_PATH_NON_HOIST_S := 22.0
const MISSING_LAYOUT_RTG_PATH_HOIST_S := 48.0
const DEFAULT_RTG_HOIST_MPS := 1.1
const MISSING_LAYOUT_FAST_RTG_POSITIONING_S := 1
const MISSING_LAYOUT_FAST_RTG_PATH_RANGE := [2, 3]

const DEFAULT_TT_NO_SHOW_TIMEOUT_S := 300
const DEFAULT_QC_NO_SHOW_TIMEOUT_S := 300
const DEFAULT_RTG_NO_SHOW_TIMEOUT_S := 300
const DEFAULT_LEG_STALL_TIMEOUT_S := 600

## Longest normal TT drive used for the W4 margin: the demo layout's longest
## QC lane -> block lane road (TCL-011 §8(g): "TT drive 25-50 s"). D-052: W4
## starts when the RTG is at the bay and ready to pick; the RTG can be ready
## before the loaded TT arrives (TCL-011 N4), so the drive stays the worst W4.
const DEMO_MAX_TT_DRIVE_M := 200.0
## TCL-011 §8(g): every time-out >= 2 x the worst normal wait it can cut short.
const MARGIN_FACTOR := 2


static func is_profile(name: String) -> bool:
	return PROFILES.has(name)


static func profile_names() -> Array:
	return PROFILES.keys()


## Default crane range [min, max] (whole seconds) of che_kind (qc | rtg)
## in profile: QC cycle bounds, or the RTG fallback range.
static func hold_range(profile: String, che_kind: String) -> Array:
	if che_kind == "qc":
		return qc_cycle_bounds(profile)
	var values: Dictionary = PROFILES.get(profile, PROFILES[DEFAULT_PROFILE])
	if values.has(che_kind + "_hold"):
		return (values[che_kind + "_hold"] as Array).duplicate()
	return hold_from_cycle(values[che_kind + "_cycle"], int(SIMULATED_MOTION_S.get(che_kind, 0)))


## Shortest and longest full QC cycle (started -> completed, no truck wait),
## rounded up to whole seconds, for each QC's [empty, laden] lift speeds.
static func qc_cycle_bounds(profile: String, lifts: Array = []) -> Array:
	var pairs: Array = lifts if not lifts.is_empty() else [[0.0, 0.0]]
	var low := 2147483647
	var high := 0
	for pair in pairs:
		for mv in QC_REPRESENTATIVE_MOVES:
			var h_clear = maxf(maxf(float(mv[0]), SpreaderModel.TT_CHASSIS_TOP_M), float(mv[3])) + SpreaderModel.QC_CLEARANCE_MARGIN_M
			var d = SpreaderModel.qc_durations_ms(
				profile, float(mv[0]), float(mv[1]), h_clear, h_clear + SpreaderModel.QC_ARC_RISE_M,
				bool(mv[2]), float(pair[0]), float(pair[1])
			)
			var total := 0
			for k in d:
				total += int(d[k])
			low = mini(low, total)
			high = maxi(high, total)
	return [(low + 999) / 1000, (high + 999) / 1000]


## D-152 / T-RTG: fallback RTG positioning and spreader-path bounds when no
## bootstrap layout is available. Scales the hoist portion of the 70 s path
## bound when min_lift_mps < 1.1 m/s (realistic).
static func missing_layout_rtg_bounds(profile: String, min_lift_mps: float = DEFAULT_RTG_HOIST_MPS) -> Dictionary:
	if profile == PROFILE_FAST:
		return {
			"positioning_s": MISSING_LAYOUT_FAST_RTG_POSITIONING_S,
			"path_range": MISSING_LAYOUT_FAST_RTG_PATH_RANGE.duplicate(),
		}
	var path_max = MISSING_LAYOUT_RTG_PATH_MAX_S
	if min_lift_mps > 0.0 and min_lift_mps < DEFAULT_RTG_HOIST_MPS:
		var scaled = int(ceil(MISSING_LAYOUT_RTG_PATH_NON_HOIST_S + MISSING_LAYOUT_RTG_PATH_HOIST_S * (DEFAULT_RTG_HOIST_MPS / min_lift_mps)))
		path_max = maxi(path_max, scaled)
	return {
		"positioning_s": MISSING_LAYOUT_RTG_POSITIONING_S,
		"path_range": [MISSING_LAYOUT_RTG_PATH_MIN_S, path_max],
	}


## D-152: default (no-layout) RTG positioning bound for `profile`.
static func rtg_positioning_s(profile: String) -> int:
	return int(missing_layout_rtg_bounds(profile).positioning_s)


## D-051: hold = max(0, cycle - simulated motion), applied to both ends.
static func hold_from_cycle(cycle_s: Array, motion_s: int) -> Array:
	return [maxi(0, int(cycle_s[0]) - motion_s), maxi(0, int(cycle_s[1]) - motion_s)]


## Worst normal waits (whole seconds) per wait of TCL-011 §4 / §8(g):
## W1 QC waits for TT ~ one TT cycle, bounded by one RTG cycle (H2 frees the
## TT); W2 TT waits for QC = a QC cycle; W3 TT waits for RTG = one
## RTG cycle (positioning + post-pick phase); W4 RTG waits for TT = the TT drive
## (D-052: the clock starts at ready-to-pick, which can be before the TT arrives).
static func worst_normal_waits_s(qc_hold: Array, rtg_hold: Array, speed_mps: float, rtg_positioning_s := 0, road_loop_m := 0.0, road_queue_s := -1) -> Dictionary:
	var drive_s = int(ceil(DEMO_MAX_TT_DRIVE_M / max(speed_mps, 0.1)))
	var rtg_cycle_s = rtg_positioning_s + int(rtg_hold[1])
	var w1_s = rtg_cycle_s
	if road_loop_m > 0.0:
		if road_queue_s >= 0:
			w1_s = int(ceil(road_loop_m / max(speed_mps, 0.1))) + road_queue_s
		else:
			w1_s = maxi(w1_s, int(ceil(road_loop_m / max(speed_mps, 0.1))))
	return {
		"W1": w1_s,
		"W2": int(qc_hold[1]),
		"W3": rtg_cycle_s,
		"W4": drive_s,
	}


## Longest single motion/work phase without a progress result (whole seconds):
## a crane hold, the RTG positioning (D-058) or the TT drive.
static func longest_motion_or_work_s(qc_hold: Array, rtg_hold: Array, speed_mps: float, rtg_positioning_s := 0, road_drive_m := 0.0) -> int:
	var drive_s = int(ceil(maxf(DEMO_MAX_TT_DRIVE_M, road_drive_m) / max(speed_mps, 0.1)))
	return maxi(maxi(maxi(int(qc_hold[1]), int(rtg_hold[1])), drive_s), rtg_positioning_s)


## Margin violations as text ([] = ok). `timeouts` holds tt / qc / rtg no-show
## and leg_stall seconds. TCL-011 rev 2 (B1, N2): the stall clock only runs in
## motion/work states and is paused in every wait, so it must clear the longest
## single motion/work phase (a crane hold or the TT drive), not a no-show wait.
## D-060: with the no-show switch off the stall clock also runs in hand-off
## waits (it is the backstop), so it must clear the worst normal wait too.
## include_rtg = false leaves out every check that depends on the RTG bounds
## (W1, W3, and the RTG hold / positioning terms of the stall phase, including
## the D-060 backstop over W1/W3). Used before bootstrap, when the layout that
## sets those bounds is not known yet (D-152 n-3).
static func margin_violations(qc_hold: Array, rtg_hold: Array, speed_mps: float, timeouts: Dictionary, no_show_enabled := true, rtg_positioning_s := 0, include_rtg := true, road_loop_m := 0.0, road_queue_s := -1, road_drive_m := 0.0) -> Array:
	var waits = worst_normal_waits_s(qc_hold, rtg_hold, speed_mps, rtg_positioning_s, road_loop_m, road_queue_s)
	if road_drive_m > 0.0:
		waits["W4"] = maxi(int(waits.W4), int(ceil(road_drive_m / max(speed_mps, 0.1))))
	var checks = []
	if no_show_enabled:
		if include_rtg:
			checks = [
				["TtNoShowTimeoutS", int(timeouts.tt), "W1", waits.W1],
				["QcNoShowTimeoutS", int(timeouts.qc), "W2", waits.W2],
				["RtgNoShowTimeoutS", int(timeouts.rtg), "W3", waits.W3],
				["TtNoShowTimeoutS", int(timeouts.tt), "W4", waits.W4],
			]
		else:
			checks = [
				["QcNoShowTimeoutS", int(timeouts.qc), "W2", waits.W2],
				["TtNoShowTimeoutS", int(timeouts.tt), "W4", waits.W4],
			]
	var stall_phase_s = longest_motion_or_work_s(qc_hold, rtg_hold, speed_mps, rtg_positioning_s, road_drive_m)
	if not include_rtg:
		var drive_s = int(ceil(maxf(DEMO_MAX_TT_DRIVE_M, road_drive_m) / max(speed_mps, 0.1)))
		stall_phase_s = maxi(int(qc_hold[1]), drive_s)
	var stall_what = "longest motion/work phase"
	if not no_show_enabled:
		for key in (["W1", "W2", "W3", "W4"] if include_rtg else ["W2", "W4"]):
			if int(waits[key]) > stall_phase_s:
				stall_phase_s = int(waits[key])
				stall_what = "worst wait %s (D-060 backstop)" % key
	checks.append(["LegStallTimeoutS", int(timeouts.leg_stall), stall_what, stall_phase_s])
	var out: Array = []
	for check in checks:
		if int(check[1]) < MARGIN_FACTOR * int(check[3]):
			out.append("%s=%s s < %s x %s (%s s)" % [check[0], check[1], MARGIN_FACTOR, check[2], check[3]])
	return out
