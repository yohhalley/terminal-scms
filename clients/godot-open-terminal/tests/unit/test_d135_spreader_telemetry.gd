extends "res://tests/unit/test_headless_sim.gd"

## D-135 / D-140 headless test suite:
## - Contract pin tcl-002.7 & Sim/Timing/Representative
## - D-140 locked realistic speed & TT fuel constants
## - Parabolic spreader path (D-039), upward HoistHeightM (QC negative below
##   deck, RTG always >= 0), unsigned speeds (>= 0)
## - Twistlock lock/unlock dwells (fast >= 0.2 s floor) & container_picked_up
##   firing strictly on twistlock lock (not command receipt)
## - Fuel / energy / speed / spreader telemetry & immediate edge publishes
## - Cancel/skip resets, same-seed determinism, and mid-move checkpoint restore

const CONTRACT_D135_JSON := "../../contracts/sparkplug/tcl-002.7-spreader-telemetry.json"
const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")
const MQTTNodeClientScript = preload("res://source/terminal-sandbox/MQTTNodeClient.gd")


func _initialize():
	_saved_profile = OS.get_environment("SIMULATOR_TIMING_PROFILE")
	_test_contract_pin_and_representative()
	_test_d140_locked_constants()
	_test_parabolic_path_and_below_deck_geometry()
	_test_qc_pickup_on_twistlock_lock_fast()
	_test_qc_cancel_resets_spreader()
	_test_rtg_spreader_and_gantry_realistic()
	_test_tt_fuel_rates_and_crane_energy_metrics()
	_test_determinism_and_mid_lock_checkpoint()
	_test_m1_qc_back_to_back_during_clear()
	_test_m1_rtg_back_to_back_during_clear()
	_test_m1_rtg_resume_below_clear_through_pick()
	_test_m1_checkpoint_restore_resume_then_back_to_back()
	_test_m1_cancel_during_post_release_clear()
	_test_m1_single_move_chain_unchanged()
	_test_fu_model_unlock_opens_twistlock_and_hoists_clear()
	_test_fu_qc_hoist_up_clear_after_release("fast")
	_test_fu_qc_hoist_up_clear_after_release("realistic")
	_test_fu_rtg_hoist_up_clear_after_release("fast")
	_test_fu_rtg_hoist_up_clear_after_release("realistic")
	_test_fu_checkpoint_restore_during_hoist_up_clear()
	_test_fu_diesel_qc_fuel_rate()
	_test_fu_qc_below_deck_clearance()
	_test_qa192_diesel_qc_empty_motion_rate()
	_test_qa192_below_deck_boundary_strict()
	_test_qa192_late_tt_clear_starts_from_current_height()
	_test_qa192_skip_does_not_start_post_release_clear()
	_test_f1_rtg_gantry_hold_telemetry()
	_test_n1_rtg_back_to_back_fast_forced_low()
	_test_n2_rtg_pick_while_clearing_returning_tt()
	_cleanup_state_file()
	if not _failed:
		print("D-135 / D-140 spreader telemetry checks passed")
	quit(1 if _failed else 0)


func _metric_map(metrics: Array) -> Dictionary:
	var out := {}
	for m in metrics:
		if m is Dictionary and m.has("name"):
			out[str(m.name)] = m.get("value")
	return out


func _d135_sim(run_seed: int, profile: String) -> HeadlessSimulator:
	var simulator = _new_chain_simulator(run_seed, BLOCK_LAT)
	simulator.configure_timing_profile(profile)
	var qc: Dictionary = simulator._ches[QC_ID]
	qc["equipment_type_code"] = "STS"
	qc["energy_power_kw"] = 0.0
	qc["energy_consumed_kwh"] = 0.0
	for k in SpreaderModel.parked_che_fields("STS").keys():
		qc[k] = SpreaderModel.parked_che_fields("STS")[k]
	simulator._ches[QC_ID] = qc
	var rtg: Dictionary = simulator._ches[RTG_ID]
	rtg["equipment_type_code"] = "RTG"
	rtg["energy_power_kw"] = 0.0
	rtg["energy_consumed_kwh"] = 0.0
	for k in SpreaderModel.parked_che_fields("RTG").keys():
		rtg[k] = SpreaderModel.parked_che_fields("RTG")[k]
	simulator._ches[RTG_ID] = rtg
	var tt: Dictionary = simulator._ches[TT_ID]
	tt["equipment_type_code"] = "TT"
	simulator._ches[TT_ID] = tt
	return simulator


func _d135_qc_cmd(che_id: int, handoff_id: String, tt_id: int) -> Dictionary:
	var extra = _qc_metrics()
	extra["Command/HandoffId"] = handoff_id
	extra["Command/CounterpartCheId"] = tt_id
	return _command(che_id, extra)


func _test_contract_pin_and_representative():
	var pin = JSON.parse_string(FileAccess.get_file_as_string(CONTRACT_D135_JSON))
	_assert(pin is Dictionary, "tcl-002.7 pin JSON loads")
	if pin is Dictionary:
		_assert(str(pin.get("contract_version", "")) == HeadlessSimulator.CONTRACT_VERSION,
			"CONTRACT_VERSION matches tcl-002.7 pin (%s)" % HeadlessSimulator.CONTRACT_VERSION)
		_assert(str(pin.get("previous_version", "")) == "tcl-002.6",
			"tcl-002.7 chains from tcl-002.6")
		_assert(bool(pin.get("fast_profile", {}).get("representative", true)) == false,
			"fast profile explicitly non-representative in contract pin")

	var sim_fast = _d135_sim(11, "fast")
	var nb_fast = _metric_map(sim_fast.node_birth_metrics())
	_assert(str(nb_fast.get("Contract/Version", "")) == "tcl-002.7", "NBIRTH Contract/Version = tcl-002.7")
	_assert(nb_fast.get("Sim/Timing/Representative") == false, "NBIRTH Representative = false on fast")
	_free_simulator(sim_fast)

	var sim_real = _d135_sim(11, "realistic")
	var nb_real = _metric_map(sim_real.node_birth_metrics())
	_assert(nb_real.get("Sim/Timing/Representative") == true, "NBIRTH Representative = true on realistic")
	_free_simulator(sim_real)


func _test_d140_locked_constants():
	var rs = SpreaderModel.speeds_for("realistic")
	_assert(is_equal_approx(float(rs.rtg_hoist_empty_up_mps), 1.1), "D-140: RTG hoist empty up = 1.1 m/s")
	_assert(is_equal_approx(float(rs.rtg_hoist_laden_up_mps), 1.1), "D-140: RTG hoist laden up = 1.1 m/s")
	_assert(is_equal_approx(float(rs.rtg_hoist_laden_down_mps), 1.1), "D-140: RTG hoist laden down = 1.1 m/s")
	_assert(is_equal_approx(float(rs.qc_hoist_empty_up_mps), 2.27), "D-140: QC hoist empty up = 2.27 m/s")
	_assert(is_equal_approx(float(rs.qc_hoist_empty_down_mps), 1.44), "D-140: QC hoist empty down = 1.44 m/s")
	_assert(is_equal_approx(float(rs.qc_hoist_laden_up_mps), 2.06), "D-140: QC hoist laden up = 2.06 m/s")
	_assert(is_equal_approx(float(rs.qc_hoist_laden_down_mps), 1.63), "D-140: QC hoist laden down = 1.63 m/s")
	_assert(is_equal_approx(float(rs.qc_trolley_mps), 2.05), "D-140: QC trolley = 2.05 m/s")
	_assert(is_equal_approx(float(rs.rtg_trolley_mps), 76.0 / 60.0), "D-152: RTG trolley = 76/60 m/s")
	_assert(is_equal_approx(float(rs.rtg_gantry_mps), 2.17), "D-140: RTG gantry = 2.17 m/s")
	_assert(is_equal_approx(float(rs.lock_dwell_s), 3.0), "D-140: lock dwell = 3.0 s realistic")
	_assert(is_equal_approx(float(rs.unlock_dwell_s), 2.0), "D-140: unlock dwell = 2.0 s realistic")
	_assert(is_equal_approx(SpreaderModel.TT_FUEL_DRIVING_LPH, 3.5), "D-140: TT fuel driving = 3.5 L/h")
	_assert(is_equal_approx(SpreaderModel.TT_FUEL_STATIONARY_LPH, 1.8), "D-140: TT fuel stationary = 1.8 L/h")


func _test_parabolic_path_and_below_deck_geometry():
	var sp = SpreaderModel.new_qc_state("realistic", 0)
	var h_clear = float(sp.h_clear)
	var h_top = float(sp.h_top)
	_assert(h_top > h_clear, "QC h_top > h_clear (upward convention)")
	var d: Dictionary = sp.durations_ms
	var t_trav_start = int(d.trolley_to_source) + int(d.hoist_down_source) + int(d.locking) + int(d.clear_up)
	var t_trav_dur = int(d.traverse)
	var sp_q1 = sp.duplicate(true)
	SpreaderModel.step(sp_q1, t_trav_start + int(round(t_trav_dur * 0.25)), false)
	_assert(str(sp_q1.phase) == SpreaderModel.PHASE_TRAVERSE, "QC at u=0.25 is in traverse")
	_assert(float(sp_q1.hoist_speed_mps) > 0.0 and float(sp_q1.trolley_speed_mps) > 0.0,
		"Parabolic traverse overlaps hoist and trolley speeds at u=0.25")
	_assert(float(sp_q1.hoist_height_m) > h_clear and float(sp_q1.hoist_height_m) < h_top,
		"Hoist height inside arc lies between h_clear and h_top")

	var sp_mid = sp.duplicate(true)
	SpreaderModel.step(sp_mid, t_trav_start + int(round(t_trav_dur * 0.5)), false)
	_assert(is_equal_approx(float(sp_mid.hoist_height_m), h_top),
		"Parabolic traverse peaks at h_top at u=0.5 (got %s vs %s)" % [sp_mid.hoist_height_m, h_top])

	# Below-deck QC pick height is negative below quay apron
	var sp_bd = SpreaderModel.new_qc_state("realistic", 0, -4.0, 45.0)
	var bd_lock_t = int(sp_bd.durations_ms.trolley_to_source) + int(sp_bd.durations_ms.hoist_down_source)
	SpreaderModel.step(sp_bd, bd_lock_t, false)
	_assert(float(sp_bd.hoist_height_m) < 0.0,
		"Below-deck QC hoist height is negative (%s)" % sp_bd.hoist_height_m)
	_assert(float(sp_bd.hoist_speed_mps) >= 0.0 and float(sp_bd.trolley_speed_mps) >= 0.0,
		"Below-deck speeds remain unsigned (>= 0)")

	# Fast profile enforces >= 200 ms floor on every phase
	var sp_fast = SpreaderModel.new_qc_state("fast", 0)
	for k in sp_fast.durations_ms.keys():
		_assert(int(sp_fast.durations_ms[k]) >= 200, "Fast floor >= 200 ms for QC phase %s (%s)" % [k, sp_fast.durations_ms[k]])


func _test_qc_pickup_on_twistlock_lock_fast():
	var simulator = _d135_sim(21, "fast")
	_send(simulator, QC_ID, _d135_qc_cmd(QC_ID, "h-d135-1", TT_ID))
	var start_events = _events_of(_results(simulator), "QC01")
	_assert(start_events == ["acknowledged", "started"],
		"D-135: QC start emits acknowledged+started only, NOT container_picked_up (%s)" % [start_events])
	var qc_che: Dictionary = simulator._ches[QC_ID]
	_assert(bool(qc_che.get("twistlock_closed", false)) == false, "Twistlock open at start")
	_assert(str(qc_che.get("spreader_phase", "")) == SpreaderModel.PHASE_TROLLEY_TO_SOURCE,
		"QC enters trolley_to_source at start")

	var saw_lock_edge := false
	var saw_traverse := false
	var pickup_at_ms := -1
	var min_hoist_speed := 0.0
	var min_trolley_speed := 0.0
	for _i in range(80):
		simulator._clock.step()
		simulator._simulation_step(0.1)
		qc_che = simulator._ches[QC_ID]
		min_hoist_speed = minf(min_hoist_speed, float(qc_che.get("hoist_speed_mps", 0.0)))
		min_trolley_speed = minf(min_trolley_speed, float(qc_che.get("trolley_speed_mps", 0.0)))
		if str(qc_che.get("spreader_phase", "")) == SpreaderModel.PHASE_TRAVERSE:
			saw_traverse = true
		var p = _find(_results(simulator), "QC01", "container_picked_up")
		if not p.is_empty() and not saw_lock_edge:
			saw_lock_edge = true
			pickup_at_ms = int(p["Sim/TimeMs"])
			_assert(bool(qc_che.get("twistlock_closed", false)) == true,
				"Twistlock is closed in the exact step container_picked_up fires")
			_assert(pickup_at_ms >= 600 and pickup_at_ms <= 1200,
				"Fast QC pickup fires after approach + lock dwell (got %s ms)" % pickup_at_ms)
		if saw_lock_edge and saw_traverse:
			break
	_assert(saw_lock_edge, "container_picked_up emitted on twistlock lock")
	_assert(saw_traverse, "QC traversed along parabolic path after lock")
	_assert(min_hoist_speed >= 0.0 and min_trolley_speed >= 0.0, "All QC speeds unsigned (>= 0)")
	_assert(float(qc_che.get("energy_power_kw", 0.0)) > 0.0, "Electric QC draws kW > 0")
	_assert(float(qc_che.get("energy_consumed_kwh", 0.0)) > 0.0, "Electric QC accumulates kWh > 0")
	_assert(is_equal_approx(float(qc_che.get("fuel_consumption_rate_lph", 0.0)), 0.0), "Electric QC diesel rate = 0")
	_free_simulator(simulator)


func _test_qc_cancel_resets_spreader():
	var simulator = _d135_sim(22, "fast")
	var qc_cmd = _d135_qc_cmd(QC_ID, "h-cancel-sp", TT_ID)
	var cmd_id = str(qc_cmd["Command/Id"])
	_send(simulator, QC_ID, qc_cmd)
	for _i in range(12):
		simulator._clock.step()
		simulator._simulation_step(0.1)
	_assert(bool(simulator._ches[QC_ID].get("twistlock_closed", false)) == true, "Twistlock closed before cancel")
	_send(simulator, QC_ID, _command(QC_ID, {
		"Command/Type": "cancel",
		"Command/CancelCommandId": cmd_id,
	}))
	var qc_che: Dictionary = simulator._ches[QC_ID]
	_assert(bool(qc_che.get("twistlock_closed", true)) == false, "Cancel opens twistlock")
	_assert(str(qc_che.get("spreader_phase", "")) == SpreaderModel.PHASE_IDLE, "Cancel resets spreader phase to idle")
	_assert(is_equal_approx(float(qc_che.get("hoist_height_m", 0.0)), SpreaderModel.QC_TOP_HEIGHT_M),
		"Cancel parks spreader at h_top")
	_free_simulator(simulator)


func _test_rtg_spreader_and_gantry_realistic():
	var simulator = _d135_sim(23, "realistic")
	simulator._active_commands[TT_ID] = {
		"command_id": "tt-leg-rtg",
		"handoff_id": "h-rtg-real",
		"handoff_side": "giver",
		"tt_phase": HeadlessSimulator.TT_AT_DESTINATION_WAITING,
		"container_visit_id": 99,
		"counterpart_che_id": RTG_ID,
	}
	simulator._ches[RTG_ID]["prev_bay"] = {"block": "BLOCK01", "bay_label": "1"}
	var rtg_cmd = _rtg_metrics("h-rtg-real")
	rtg_cmd["Command/DestinationPositionCode"] = "BLOCK01.5.3.02"
	_send(simulator, RTG_ID, _command(RTG_ID, rtg_cmd))
	simulator._clock.step()
	simulator._simulation_step(0.1)
	var rtg_che: Dictionary = simulator._ches[RTG_ID]
	_assert(is_equal_approx(float(rtg_che.get("speed_mps", 0.0)), 2.17),
		"RTG reports gantry speed 2.17 m/s during positioning (got %s)" % rtg_che.get("speed_mps", 0.0))
	_assert(float(rtg_che.get("fuel_consumption_rate_lph", 0.0)) > 0.0,
		"Diesel RTG burns fuel during gantry")
	_assert(float(rtg_che.get("hoist_height_m", -1.0)) >= 0.0, "RTG HoistHeightM >= 0")

	var rtg_sp = SpreaderModel.new_rtg_state("realistic", 0, "BLOCK01.5.3.02")
	_assert(is_equal_approx(float(rtg_sp.target_offset_m), SpreaderModel.rtg_row_offset_m(3)),
		"RTG parses row 3 offset from slot code")
	_assert(is_equal_approx(float(rtg_sp.drop_height_m), SpreaderModel.rtg_tier_top_m(2)),
		"RTG parses tier 2 height from slot code")
	var expected_down_s = absf(float(rtg_sp.h_top) - SpreaderModel.TT_CHASSIS_TOP_M) / 1.1 + float(SpreaderModel.speeds_for("realistic").landing_dwell_s)
	var actual_down_ms = int(rtg_sp.durations_ms.hoist_down_source)
	_assert(abs(actual_down_ms - int(ceil(expected_down_s * 10.0) * 100)) <= 100,
		"RTG hoist_down_source uses D-140 1.1 m/s + 2.0 s landing dwell (got %s ms)" % actual_down_ms)
	_free_simulator(simulator)


func _test_tt_fuel_rates_and_crane_energy_metrics():
	var simulator = _d135_sim(24, "realistic")
	simulator._default_speed_mps = 4.0
	var client = MQTTNodeClientScript.new()

	simulator._consume_idle_energy(simulator._ches[TT_ID], 10.0)
	var tt_idle = simulator._ches[TT_ID]
	_assert(is_equal_approx(float(tt_idle.get("fuel_consumption_rate_lph", 0.0)), 1.8),
		"TT stationary fuel rate = 1.8 L/h (got %s)" % tt_idle.get("fuel_consumption_rate_lph", 0.0))
	var tt_metrics = _metric_map(client._equipment_metrics(tt_idle))
	_assert(not tt_metrics.has("Position/HoistHeightM"), "TT does NOT publish Position/HoistHeightM")
	_assert(not tt_metrics.has("Spreader/Phase"), "TT does NOT publish Spreader/Phase")
	_assert(is_equal_approx(float(tt_metrics.get("Fuel/ConsumptionRateLitersPerHour", 0.0)), 1.8),
		"TT MQTT metric reports 1.8 L/h stationary")

	simulator._drive_towards(TT_ID, tt_idle, QC_LAT, QC_LON, 1.0)
	_assert(is_equal_approx(float(simulator._ches[TT_ID].get("fuel_consumption_rate_lph", 0.0)), 3.5),
		"TT driving fuel rate = 3.5 L/h (got %s)" % simulator._ches[TT_ID].get("fuel_consumption_rate_lph", 0.0))

	var qc_metrics = _metric_map(client._equipment_metrics(simulator._ches[QC_ID]))
	for req in [
		"Position/HoistHeightM", "Position/TrolleyOffsetM",
		"Motion/HoistSpeedMps", "Motion/TrolleySpeedMps",
		"Spreader/Phase", "Energy/PowerKw", "Energy/ConsumedKwhSinceStart",
		"State/TwistlockClosed",
	]:
		_assert(qc_metrics.has(req), "QC publishes %s" % req)
	_assert(is_equal_approx(float(qc_metrics.get("Position/HoistHeightM", 0.0)), SpreaderModel.QC_TOP_HEIGHT_M),
		"QC DBIRTH parks at h_top (upward datum)")
	client.free()
	_free_simulator(simulator)


func _test_determinism_and_mid_lock_checkpoint():
	var a = _d135_sim(77, "fast")
	var b = _d135_sim(77, "fast")
	_send(a, QC_ID, _d135_qc_cmd(QC_ID, "h-det-1", TT_ID))
	_send(b, QC_ID, _d135_qc_cmd(QC_ID, "h-det-1", TT_ID))
	for _i in range(18):
		a._clock.step()
		a._simulation_step(0.1)
		b._clock.step()
		b._simulation_step(0.1)
	_assert(is_equal_approx(float(a._ches[QC_ID].hoist_height_m), float(b._ches[QC_ID].hoist_height_m)),
		"Deterministic hoist_height_m across same seed")
	_assert(is_equal_approx(float(a._ches[QC_ID].trolley_offset_m), float(b._ches[QC_ID].trolley_offset_m)),
		"Deterministic trolley_offset_m across same seed")
	_assert(is_equal_approx(float(a._ches[QC_ID].energy_consumed_kwh), float(b._ches[QC_ID].energy_consumed_kwh)),
		"Deterministic energy_consumed_kwh across same seed")

	var json_str = a._runtime_state_json()
	var parsed = JSON.parse_string(json_str)
	_assert(parsed is Dictionary, "Checkpoint JSON valid")
	var restored_qc_cmd: Dictionary = parsed.active_commands.get(str(QC_ID), {})
	_assert(bool(restored_qc_cmd.get("spreader", {}).get("twistlock_closed", false)) == true,
		"Checkpoint preserves twistlock_closed=true inside active QC spreader")
	_assert(float(parsed.ches.get(str(QC_ID), {}).get("energy_consumed_kwh", 0.0)) > 0.0,
		"Checkpoint preserves energy_consumed_kwh > 0")
	_assert(str(parsed.ches.get(str(QC_ID), {}).get("spreader_phase", "")) != "",
		"Checkpoint preserves spreader_phase")
	_free_simulator(a)
	_free_simulator(b)


# ---------------------------------------------------------------------------
# #192 m-1, Yael Board 7 Option A (25 Dec 2026): a back-to-back QC/RTG command
# accepted while the post-release hoist_up_clear is still running continues
# from the spreader's current height and trolley offset (no teleport to h_top,
# no trolley motion below h_clear). Inserted here, away from the end of the
# file, to stay clear of the PR #196 test additions.
# ---------------------------------------------------------------------------

const M1_PHASES := [
	"idle", "trolley_to_source", "hoist_down_source", "locking", "clear_up",
	"traverse", "hoist_up_loaded", "lower", "unlocking", "hoist_up_clear",
]


func _m1_snapshot(s, che_id: int) -> Dictionary:
	var c: Dictionary = s._ches[che_id]
	var sp := {}
	if s._active_commands.has(che_id):
		sp = s._active_commands[che_id].get("spreader", {})
	return {
		"t": int(s._clock.now_ms),
		"phase": str(c.get("spreader_phase", "")),
		"lock": bool(c.get("twistlock_closed", false)),
		"h": float(c.get("hoist_height_m", 0.0)),
		"x": float(c.get("trolley_offset_m", 0.0)),
		"h_clear": float(sp.get("h_clear", -1.0)),
		"ret": c.has("spreader_return"),
		"active": s._active_commands.has(che_id),
	}


# D-152: the QC final clear is part of the active leg, after the deposit.
func _qc_final_clear(s) -> bool:
	if not s._active_commands.has(QC_ID):
		return false
	var c: Dictionary = s._active_commands[QC_ID]
	var sp: Dictionary = c.get("spreader", {})
	return bool(c.get("deposited", false)) and str(sp.get("phase", "")) == SpreaderModel.PHASE_HOIST_UP_CLEAR


func _m1_step(s):
	s._clock.step()
	s._simulation_step(s._clock.step_seconds())


func _m1_speed(profile: String, key: String) -> float:
	return float(SpreaderModel.speeds_for(profile).get(key, 1.0))


## Continuity: per 100 ms step the hoist moves at most the fastest empty hoist
## speed and the trolley at most the trolley speed; below h_clear the trolley
## does not move; twistlock stays open until the source lock; phases valid;
## the stale spreader_return is gone while the new command runs (QA M16).
func _m1_check_trace(trace: Array, profile: String, kind: String, label: String) -> Dictionary:
	var v_h = maxf(_m1_speed(profile, kind + "_hoist_empty_up_mps"), _m1_speed(profile, kind + "_hoist_empty_down_mps"))
	var v_x = _m1_speed(profile, kind + "_trolley_mps")
	var dt = 0.1
	var out := {"locked_seen": false, "max_dh": 0.0, "below_clear_samples": 0, "phases": []}
	var locked := false
	for i in range(trace.size()):
		var row: Dictionary = trace[i]
		_assert(str(row.phase) in M1_PHASES, "%s: valid Spreader/Phase %s (t=%s)" % [label, row.phase, row.t])
		if not str(row.phase) in out.phases:
			out.phases.append(str(row.phase))
		if bool(row.active):
			_assert(not bool(row.ret), "%s: M16 no stale spreader_return while the new command runs (t=%s)" % [label, row.t])
		if bool(row.lock):
			locked = true
		if not locked:
			_assert(not bool(row.lock), "%s: twistlock open before source lock" % label)
		if i == 0:
			continue
		var prev: Dictionary = trace[i - 1]
		var dh = absf(float(row.h) - float(prev.h))
		var dx = absf(float(row.x) - float(prev.x))
		out.max_dh = maxf(float(out.max_dh), dh)
		_assert(dh <= v_h * dt + 0.01, "%s: hoist continuous t=%s dh=%.3f (limit %.3f)" % [label, row.t, dh, v_h * dt])
		_assert(dx <= v_x * dt + 0.01, "%s: trolley continuous t=%s dx=%.3f (limit %.3f)" % [label, row.t, dx, v_x * dt])
		var hc = float(row.h_clear)
		if hc > 0.0 and (float(row.h) < hc - 0.001 or float(prev.h) < hc - 0.001):
			out.below_clear_samples = int(out.below_clear_samples) + 1
			_assert(dx <= 0.001, "%s: no trolley motion below h_clear %.2f (t=%s h=%.2f dx=%.3f)" % [label, hc, row.t, row.h, dx])
	out.locked_seen = locked
	return out


## QC: a second command during the final clear is refused; one sent
## delay_steps after completion continues from the parked position.
func _m1_qc_back_to_back(profile: String, delay_steps: int, second_pick_h := -999.0) -> Dictionary:
	var s = _fu_chain(profile)
	var label = "QC %s delay %d" % [profile, delay_steps]
	var cleared := false
	for _i in range(3000):
		_m1_step(s)
		if _qc_final_clear(s):
			cleared = true
			break
	_assert(cleared and not s._ches[QC_ID].has("spreader_return"), "%s: QC released and clearing inside its active leg" % label)
	var during = _m1_snapshot(s, QC_ID)
	var early = _qc_metrics()
	early["Command/HandoffId"] = "H-M1-QC-EARLY"
	_send(s, QC_ID, _command(QC_ID, early))
	var refused: Dictionary = _results(s)[-1].m
	var reason = str(refused.get("Command/Result/Reason", ""))
	_assert(str(refused.get("Command/Result/Event", "")) == "failed" and reason in ["che_busy", "handoff_already_active"],
		"%s: second command during hoist_up_clear is refused (got %s)" % [label, str(refused)])
	var still = _m1_snapshot(s, QC_ID)
	_assert(_qc_final_clear(s) and absf(float(still.h) - float(during.h)) < 0.001, "%s: refused command leaves the final clear unchanged" % label)
	var done := false
	for _i in range(3000):
		_m1_step(s)
		if not _find(_results(s), "QC01", "completed").is_empty():
			done = true
			break
	_assert(done, "%s: first QC command completes after the final clear" % label)
	for _i in range(delay_steps):
		_m1_step(s)
	var before = _m1_snapshot(s, QC_ID)
	_assert(not bool(before.ret) and str(before.phase) == SpreaderModel.PHASE_IDLE and is_equal_approx(float(before.h), SpreaderModel.QC_TOP_HEIGHT_M),
		"%s: QC parked at h_top before the next command (phase %s)" % [label, before.phase])
	var m = _qc_metrics()
	m["Command/HandoffId"] = "H-M1-QC2"
	if second_pick_h > -900.0:
		m["Command/PickHeightM"] = second_pick_h
	_send(s, QC_ID, _command(QC_ID, m))
	var at_accept = _m1_snapshot(s, QC_ID)
	_assert(bool(at_accept.active), "%s: back-to-back QC command accepted after the clear" % label)
	# D-152 (TL review finding 17): each QC move starts at its own h_top.
	var start_h = float(before.h) if second_pick_h <= -900.0 else 19.5
	_assert(absf(float(at_accept.h) - start_h) < 0.001 and absf(float(at_accept.x) - float(before.x)) < 0.001,
		"%s: next move starts at its own h_top over the lane (h %.3f->%.3f, x %.3f->%.3f)" % [label, before.h, at_accept.h, before.x, at_accept.x])
	var trace: Array = [at_accept]
	for _i in range(3000):
		_m1_step(s)
		trace.append(_m1_snapshot(s, QC_ID))
		var picks := 0
		for r in _results(s):
			if r.device == "QC01" and str(r.m["Command/Result/Event"]) == "container_picked_up":
				picks += 1
		if picks >= 2:
			break
		if not s._active_commands.has(QC_ID):
			break
	var res = _m1_check_trace(trace, profile, "qc", label)
	_assert(bool(res.locked_seen), "%s: second move locks onto its container" % label)
	_assert("locking" in res.phases, "%s: second move reaches locking" % label)
	var n_pick := 0
	for r in _results(s):
		if r.device == "QC01" and str(r.m["Command/Result/Event"]) == "container_picked_up":
			n_pick += 1
	_assert(n_pick >= 2, "%s: second QC move completes its pick (container_picked_up x%d)" % [label, n_pick])
	return {"s": s, "before": before, "trace": trace, "res": res, "label": label}


func _test_m1_qc_back_to_back_during_clear():
	for profile in ["fast", "realistic"]:
		var delays: Array = [0, 1] if profile == "fast" else [5, 70]
		for d in delays:
			var out = _m1_qc_back_to_back(profile, int(d))
			var before: Dictionary = out.before
			_assert(float(before.h) >= 19.6, "%s: starts at/above h_clear (h=%.2f)" % [out.label, before.h])
			_free_simulator(out.s)
	# Below-deck next move (h_clear 17.5): continuation still respects clearance.
	var bd = _m1_qc_back_to_back("realistic", 5, 8.0)
	_assert(is_equal_approx(float(bd.before.h), SpreaderModel.QC_TOP_HEIGHT_M), "%s: below-deck next move starts at the parked height" % bd.label)
	_free_simulator(bd.s)




## RTG: first chain completes, then delay_steps later a second RTG leg for a
## tier-1 slot. The TT is not sent again, so the RTG waits for it.
func _m1_rtg_back_to_back(profile: String, delay_steps: int, slot: String) -> Dictionary:
	var s = _fu_chain(profile)
	var sent := {}
	for _i in range(6000):
		_m1_step(s)
		_fu_send_rtg_when_ready(s, sent)
		if not _find(_results(s), "RTG01", "completed").is_empty():
			break
	for _i in range(delay_steps):
		_m1_step(s)
	var before = _m1_snapshot(s, RTG_ID)
	var m = _rtg_metrics("H-M1-RTG2")
	m["Command/DestinationPositionCode"] = slot
	m["Command/DestinationPositionId"] = 5012
	_send(s, RTG_ID, _command(RTG_ID, m))
	var at_accept = _m1_snapshot(s, RTG_ID)
	var trace: Array = [at_accept]
	for _i in range(1500):
		_m1_step(s)
		trace.append(_m1_snapshot(s, RTG_ID))
	return {"s": s, "before": before, "accept": at_accept, "trace": trace}


func _test_m1_rtg_back_to_back_during_clear():
	for profile in ["fast", "realistic"]:
		var out = _m1_rtg_back_to_back(profile, 0, "BLOCK01.05.1.1")
		var before: Dictionary = out.before
		var label = "RTG %s" % profile
		if bool(before.ret):
			var at_accept: Dictionary = out.accept
			_assert(bool(at_accept.active), "%s: back-to-back RTG command accepted during the clear" % label)
			_assert(absf(float(at_accept.h) - float(before.h)) < 0.001 and absf(float(at_accept.x) - float(before.x)) < 0.001,
				"%s: RTG spreader stays at its current position on acceptance (h %.3f->%.3f, x %.3f->%.3f)" % [label, before.h, at_accept.h, before.x, at_accept.x])
			_m1_check_trace(out.trace, profile, "rtg", label)
			var end: Dictionary = out.trace[-1]
			_assert(str(end.phase) == SpreaderModel.PHASE_IDLE and is_equal_approx(float(end.h), SpreaderModel.RTG_TOP_HEIGHT_M) and absf(float(end.x)) < 0.001,
				"%s: resumed RTG spreader ends holding over the lane at h_top (phase %s h %.2f x %.2f)" % [label, end.phase, end.h, end.x])
			_assert(not bool(end.lock), "%s: twistlock open while waiting for the TT" % label)
		else:
			print("M1 note: %s: post-release clear already finished at completion; model-level RTG resume covers it" % label)
		_free_simulator(out.s)
	# Model level: RTG resumed below h_clear over the previous row climbs
	# straight up first, then returns to the lane, then holds until the pick.
	for profile in ["fast", "realistic"]:
		var fresh = SpreaderModel.new_rtg_state(profile, 0, "BLOCK01.05.3.1")
		var sp = SpreaderModel.resume_from_post_release(fresh, 4.0, 9.6, 0)
		_assert(is_equal_approx(float(sp.hoist_height_m), 4.0) and is_equal_approx(float(sp.trolley_offset_m), 9.6),
			"RTG %s model resume starts at the given position" % profile)
		var prev_h := 4.0
		var prev_x := 9.6
		var v_h = _m1_speed(profile, "rtg_hoist_empty_up_mps")
		var held := false
		for t in range(100, 60000, 100):
			SpreaderModel.step(sp, t, true)
			var h = float(sp.hoist_height_m)
			var x = float(sp.trolley_offset_m)
			_assert(absf(h - prev_h) <= v_h * 0.1 + 0.01, "RTG %s model resume hoist continuous at %s" % [profile, t])
			if prev_h < float(sp.h_clear) - 0.001:
				_assert(absf(x - prev_x) <= 0.001, "RTG %s model resume: no trolley below h_clear at %s" % [profile, t])
			_assert(not bool(sp.twistlock_closed), "RTG %s model resume twistlock open" % profile)
			prev_h = h
			prev_x = x
			if str(sp.get("resume_stage", "")) == SpreaderModel.RESUME_HOLD:
				held = true
				break
		_assert(held, "RTG %s model resume reaches the hold over the lane" % profile)
		_assert(is_equal_approx(float(sp.hoist_height_m), float(sp.h_top)) and absf(float(sp.trolley_offset_m)) < 0.001,
			"RTG %s model resume holds at h_top over the lane" % profile)
		var picked = SpreaderModel.rtg_pick_state(sp, SpreaderModel.new_rtg_state(profile, 60000, "BLOCK01.05.3.1"), 60000)
		_assert(str(picked.phase) == SpreaderModel.PHASE_HOIST_DOWN_SOURCE and is_equal_approx(float(picked.hoist_height_m), float(picked.h_top)),
			"RTG %s pick after resume starts the hoist down from h_top" % profile)


func _test_m1_checkpoint_restore_resume_then_back_to_back():
	# Save mid post-release clear, restore, then send the back-to-back command
	# to both; also save mid-resume after the hand-off. Both must replay identically.
	var a = _fu_chain("realistic", 42)
	_command_counter = 200
	var b = _fu_chain("realistic", 42)
	var restored := false
	var sent := false
	var saved_resume := false
	var diverged := false
	var steps_after := 0
	var second_steps := 0
	for _i in range(2000):
		_m1_step(a)
		if not restored and _qc_final_clear(a):
			var saved = JSON.parse_string(a._runtime_state_json())
			b._active_commands.clear()
			b._persisted_runtime_state = saved
			b._restore_runtime_state()
			restored = true
			_assert(_fu_state(a) == _fu_state(b), "m-1 checkpoint: restored mid-clear state equals saved state")
			continue
		_m1_step(b)
		if restored:
			steps_after += 1
			if not sent and not a._active_commands.has(QC_ID):
				for sim in [a, b]:
					var m = _qc_metrics()
					m["Command/HandoffId"] = "H-M1-CKPT"
					var cmd = _command(QC_ID, m)
					cmd["Command/Id"] = "33333333-3333-4333-8333-000000000999"
					_send(sim, QC_ID, cmd)
				sent = true
				_assert(a._active_commands.has(QC_ID), "m-1 checkpoint: back-to-back command accepted")
			if sent:
				second_steps += 1
			if sent and not saved_resume and second_steps == 20:
				var sp: Dictionary = a._active_commands.get(QC_ID, {}).get("spreader", {})
				_assert(not sp.is_empty(), "m-1 checkpoint: spreader state on the new command")
				var saved2 = JSON.parse_string(a._runtime_state_json())
				b._active_commands.clear()
				b._persisted_runtime_state = saved2
				b._restore_runtime_state()
				saved_resume = true
			if _fu_state(a) != _fu_state(b):
				diverged = true
				_assert(false, "m-1 checkpoint: restored run diverged at t=%s" % a._clock.now_ms)
				break
		if saved_resume and steps_after > 600:
			break
	_assert(restored and sent and saved_resume, "m-1 checkpoint: scenario reached restore, back-to-back and mid-resume save")
	_assert(not diverged, "m-1 checkpoint: save/restore across the final clear and the next command replays identically")
	_free_simulator(a)
	_free_simulator(b)


func _test_m1_cancel_during_post_release_clear():
	for profile in ["fast", "realistic"]:
		# Late cancel after completion: refused, spreader stays parked.
		var s = _fu_chain(profile)
		for _i in range(3000):
			_m1_step(s)
			if not s._active_commands.has(QC_ID):
				break
		var first_id := "33333333-3333-4333-8333-%012d" % 201
		var before = _m1_snapshot(s, QC_ID)
		_send(s, QC_ID, _cancel(QC_ID, first_id))
		var after = _m1_snapshot(s, QC_ID)
		var last: Dictionary = _results(s)[-1].m
		_assert(str(last.get("Command/Result/Event", "")) == "failed" and str(last.get("Command/Result/Reason", "")) == "no_active_command",
			"%s: cancel after completion is refused with no_active_command (got %s/%s)" % [profile, last.get("Command/Result/Event"), last.get("Command/Result/Reason")])
		_assert(not bool(after.ret) and str(after.phase) == SpreaderModel.PHASE_IDLE and absf(float(after.h) - float(before.h)) < 0.001,
			"%s: refused cancel leaves the spreader parked" % profile)
		_free_simulator(s)

		# D-152: cancel during the final clear parks the QC; the released TT keeps the box.
		var c = _fu_chain(profile)
		for _i in range(3000):
			_m1_step(c)
			if _qc_final_clear(c):
				break
		_assert(_qc_final_clear(c), "%s: QC clearing before cancel" % profile)
		var carried = int(c._active_commands.get(TT_ID, {}).get("load_container_visit_id", 0))
		_send(c, QC_ID, _cancel(QC_ID, first_id))
		_assert(not c._active_commands.has(QC_ID), "%s: cancel ends the QC final clear" % profile)
		_assert(not c._ches[QC_ID].has("spreader_return") and str(c._ches[QC_ID].get("spreader_phase", "")) == SpreaderModel.PHASE_IDLE,
			"%s: cancel during final clear parks the spreader" % profile)
		var tt_cmd: Dictionary = c._active_commands.get(TT_ID, {})
		_assert(carried > 0 and int(tt_cmd.get("load_container_visit_id", 0)) == carried and str(tt_cmd.get("tt_phase", "")) == "driving_to_destination",
			"%s: the released TT keeps the container after cancel (%s -> %s)" % [profile, carried, tt_cmd.get("load_container_visit_id", 0)])
		var tt_handoffs := 0
		for e in _events_of(_results(c), "TT01"):
			if e == "handoff_completed":
				tt_handoffs += 1
		_assert(tt_handoffs == 1, "%s: cancel does not repeat the TT hand-off" % profile)
		_free_simulator(c)




func _test_m1_single_move_chain_unchanged():
	var expected := {
		"realistic": ["QC01 acknowledged @0","QC01 started @0","TT01 acknowledged @0","TT01 started @0","TT01 arrived_at_source @27900","TT01 waiting_for_handoff @27900","QC01 container_picked_up @28100","QC01 handoff_completed @62500","TT01 handoff_completed @62500","QC01 completed @70300","TT01 arrived_at_destination @90400","TT01 waiting_for_handoff @90400","RTG01 acknowledged @90400","RTG01 started @90400","TT01 handoff_completed @90500","TT01 completed @90500","RTG01 handoff_completed @90500","RTG01 container_dropped @116400","RTG01 completed @123400"],
		"fast": ["QC01 acknowledged @0","QC01 started @0","TT01 acknowledged @0","TT01 started @0","QC01 container_picked_up @1100","QC01 waiting_for_handoff @1800","TT01 arrived_at_source @27900","TT01 waiting_for_handoff @27900","QC01 handoff_resumed @27900","QC01 handoff_completed @28400","TT01 handoff_completed @28400","QC01 completed @28700","TT01 arrived_at_destination @56300","TT01 waiting_for_handoff @56300","RTG01 acknowledged @56300","RTG01 started @56300","TT01 handoff_completed @56400","TT01 completed @56400","RTG01 handoff_completed @56400","RTG01 container_dropped @58000","RTG01 completed @58300"],
	}
	for profile in ["realistic", "fast"]:
		var rec = _fu_record_chain(profile)
		_assert(rec.events == expected[profile], "%s: single-move QC -> TT -> RTG chain events/timestamps match the D-152 golden (got %s)" % [profile, JSON.stringify(rec.events)])


## Forces the RTG's pending post-release clear back to a low height (2.59 m)
## over its previous row, so the back-to-back case below h_clear is exercised
## even though the default realistic hold lets the clear pass h_clear first.
func _m1_force_rtg_clear_low(s) -> bool:
	if not s._ches[RTG_ID].has("spreader_return"):
		return false
	var ret: Dictionary = s._ches[RTG_ID]["spreader_return"]
	var d: Dictionary = ret.get("durations_ms", {})
	ret["clear_from_height_m"] = 2.59
	ret["phase"] = SpreaderModel.PHASE_HOIST_UP_CLEAR
	ret["phase_start_ms"] = int(s._clock.now_ms)
	ret["phase_end_ms"] = int(s._clock.now_ms) + int(d.get(SpreaderModel.PHASE_HOIST_UP_CLEAR, 1000))
	s._ches[RTG_ID]["spreader_return"] = ret
	return true


func _test_m1_rtg_resume_below_clear_through_pick():
	var profile := "realistic"
	var s = _fu_chain(profile)
	var sent := {}
	for _i in range(6000):
		_m1_step(s)
		_fu_send_rtg_when_ready(s, sent)
		if not _find(_results(s), "RTG01", "completed").is_empty():
			break
	_assert(_f1_pending_clear_low(s, profile), "RTG realistic: pending post-release clear available")
	var m = _rtg_metrics("H-M1-RTG2")
	m["Command/DestinationPositionCode"] = "BLOCK01.09.3.1"
	_send(s, RTG_ID, _command(RTG_ID, m))
	_assert(s._active_commands.has(RTG_ID), "RTG realistic: back-to-back RTG leg accepted during the clear")
	var cmd: Dictionary = s._active_commands.get(RTG_ID, {})
	var sp: Dictionary = cmd.get("spreader", {})
	_assert(bool(sp.get("resume_clear", false)), "RTG realistic: new leg carries the resumed spreader")
	_assert(absf(float(s._ches[RTG_ID].hoist_height_m) - 2.59) < 0.001, "RTG realistic: resumed from 2.59 m (got %s)" % s._ches[RTG_ID].hoist_height_m)
	var pos_accept = int(cmd.get("positioned_at_ms", 0))
	var trace: Array = [_m1_snapshot(s, RTG_ID)]
	var held_steps := 0
	var prev_pos = pos_accept
	var pick_started := false
	var pick_phase := ""
	var dropped := false
	var low_before_pick := false
	for _i in range(2000):
		_m1_step(s)
		var snap = _m1_snapshot(s, RTG_ID)
		trace.append(snap)
		cmd = s._active_commands.get(RTG_ID, {})
		if cmd.is_empty():
			break
		var ws = str(cmd.get("work_state", ""))
		if ws == RtgStack.GANTRY_TO_BAY and float(snap.h) < 8.77 - 0.001:
			if int(cmd.get("positioned_at_ms", 0)) > prev_pos:
				held_steps += 1
		prev_pos = int(cmd.get("positioned_at_ms", prev_pos))
		if ws == RtgStack.HOLDING and not pick_started:
			pick_started = true
			pick_phase = str(snap.phase)
		if not _find(_results(s), "RTG01", "container_dropped").is_empty():
			var drops := 0
			for r in _results(s):
				if r.device == "RTG01" and str(r.m["Command/Result/Event"]) == "container_dropped":
					drops += 1
			if drops >= 2:
				dropped = true
				break
	_m1_check_trace(trace, profile, "rtg", "RTG realistic low resume")
	_assert(held_steps > 40, "RTG realistic: gantry positioning held while the resumed spreader is below h_clear (held steps %d)" % held_steps)
	# No TT returns, so the RTG ends waiting with the spreader holding over the lane.
	var end: Dictionary = trace[-1]
	_assert(str(end.phase) == SpreaderModel.PHASE_IDLE and absf(float(end.x)) < 0.001 and is_equal_approx(float(end.h), SpreaderModel.RTG_TOP_HEIGHT_M),
		"RTG realistic: low resume ends holding over the lane at h_top (phase %s h %.2f x %.2f)" % [end.phase, end.h, end.x])
	_assert(not dropped, "RTG realistic: no drop before the TT hand-off")
	_free_simulator(s)

	# Pick path (RtgStack): a resumed spreader still clearing is kept, and the
	# pick does not restart from h_top; while it clears, the hold is not 'released'.
	var fresh = SpreaderModel.new_rtg_state(profile, 0, "BLOCK01.05.3.1")
	var resumed = SpreaderModel.resume_from_post_release(fresh, 3.0, 4.0, 0)
	var command := {"spreader": resumed, "slot_position_code": "BLOCK01.05.3.1", "spreader_profile": profile}
	var picked = SpreaderModel.rtg_pick_state(command.spreader, SpreaderModel.new_rtg_state(profile, 1000, "BLOCK01.05.3.1"), 1000)
	_assert(bool(picked.get("resume_clear", false)) and absf(float(picked.hoist_height_m) - 3.0) < 0.2,
		"RTG pick keeps a resumed spreader at its current height (got %s)" % picked.hoist_height_m)
	# Through RtgStack's own pick so the hand-off path itself is covered.
	var pick_cmd := {
		"spreader": resumed.duplicate(true), "slot_position_code": "BLOCK01.05.3.1",
		"spreader_profile": profile, "hold_wait_ms": 0,
	}
	RtgStack._pick(pick_cmd, 1000, 2)
	var via_pick: Dictionary = pick_cmd.get("spreader", {})
	_assert(bool(via_pick.get("resume_clear", false)) and absf(float(via_pick.hoist_height_m) - 3.0) < 0.2,
		"RtgStack pick keeps a resumed spreader at its current height (got %s)" % via_pick.hoist_height_m)
	command["work_state"] = RtgStack.HOLDING
	command["spreader"] = via_pick
	command["wait_until_ms"] = 0
	command["hold_wait_ms"] = 0
	var released_early := false
	var saw_down := false
	for t in range(1100, 60000, 100):
		var ev = RtgStack.step(command, t, 0, false)
		var cur: Dictionary = command.get("spreader", {})
		if SpreaderModel.resume_in_progress(cur) and not ev.is_empty():
			released_early = true
		if str(cur.get("phase", "")) == SpreaderModel.PHASE_HOIST_DOWN_SOURCE:
			saw_down = true
		if bool(command.get("rtg_finished", false)):
			break
	_assert(not released_early, "RTG resumed spreader still clearing after the pick is not treated as released")
	_assert(saw_down, "RTG resumed spreader lowers to the TT once it holds over the lane")
	_assert(bool(command.get("rtg_finished", false)), "RTG resumed move completes its drop")


# ---------------------------------------------------------------------------
# D-135 post-#182 follow-ups (Backlog "D-135 post-PR #182 follow-ups"):
# (a) hoist_up_clear after unlock (D-139 §5), (b) diesel QC fuel rate,
# (c) M08 unlock-twistlock coverage, plus the SME below-deck QC clearance ruling.
# ---------------------------------------------------------------------------

func _fu_chain(profile: String, run_seed: int = 42) -> HeadlessSimulator:
	var s = _d135_sim(run_seed, profile)
	_command_counter = 200
	_send(s, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(s, TT_ID, _command(TT_ID, _tt_metrics()))
	return s


func _fu_send_rtg_when_ready(s, sent: Dictionary):
	if not bool(sent.get("rtg", false)) and not _find(_results(s), "TT01", "arrived_at_destination").is_empty():
		sent["rtg"] = true
		_send(s, TT_ID, _command(TT_ID, _assign_metrics()))
		_send(s, RTG_ID, _command(RTG_ID, _rtg_metrics()))


func _fu_phase(s, che_id: int) -> String:
	return str(s._ches[che_id].get("spreader_phase", ""))


## Runs the full QC -> TT -> RTG chain and records the spreader trace per crane.
func _fu_record_chain(profile: String) -> Dictionary:
	var s = _fu_chain(profile)
	var sent := {}
	var out := {"qc": [], "rtg": [], "qc_done_ms": -1, "rtg_done_ms": -1, "events": []}
	for _i in range(6000):
		s._clock.step()
		s._simulation_step(s._clock.step_seconds())
		_fu_send_rtg_when_ready(s, sent)
		var t = int(s._clock.now_ms)
		var qc: Dictionary = s._ches[QC_ID]
		var rtg: Dictionary = s._ches[RTG_ID]
		out.qc.append([t, str(qc.get("spreader_phase", "")), bool(qc.get("twistlock_closed", false)), float(qc.get("hoist_height_m", 0.0))])
		out.rtg.append([t, str(rtg.get("spreader_phase", "")), bool(rtg.get("twistlock_closed", false)), float(rtg.get("hoist_height_m", 0.0))])
		if out.qc_done_ms < 0 and not _find(_results(s), "QC01", "completed").is_empty():
			out.qc_done_ms = int(_find(_results(s), "QC01", "completed").get("Sim/TimeMs", -1))
		if out.rtg_done_ms < 0 and not _find(_results(s), "RTG01", "completed").is_empty():
			out.rtg_done_ms = int(_find(_results(s), "RTG01", "completed").get("Sim/TimeMs", -1))
	for r in _results(s):
		out.events.append("%s %s @%s" % [r.device, r.m["Command/Result/Event"], r.m.get("Sim/TimeMs")])
	_free_simulator(s)
	return out


## First sample at or after time t in a trace.
func _fu_at(trace: Array, t: int) -> Array:
	for row in trace:
		if int(row[0]) >= t:
			return row
	return []


func _test_fu_model_unlock_opens_twistlock_and_hoists_clear():
	# M08 (#182 QA n1): unlock must open the twistlock. Model level, QC and RTG.
	for kind in ["qc", "rtg"]:
		for profile in ["fast", "realistic"]:
			var sp: Dictionary = SpreaderModel.new_qc_state(profile, 0) if kind == "qc" else SpreaderModel.new_rtg_state(profile, 0, "BLOCK01.5.3.02")
			var saw_locked := false
			var unlock_ms := -1
			var lock_during_unlock := true
			var prev_phase := str(sp.phase)
			for t in range(100, 200000, 100):
				SpreaderModel.step(sp, t, true)
				var phase = str(sp.phase)
				if bool(sp.twistlock_closed):
					saw_locked = true
				if phase == SpreaderModel.PHASE_UNLOCKING:
					lock_during_unlock = lock_during_unlock and bool(sp.twistlock_closed)
				if prev_phase == SpreaderModel.PHASE_UNLOCKING and phase != SpreaderModel.PHASE_UNLOCKING:
					unlock_ms = t
					_assert(bool(sp.twistlock_closed) == false,
						"M08: %s %s twistlock opens when unlocking ends (t=%s)" % [kind, profile, t])
					_assert(phase == SpreaderModel.PHASE_HOIST_UP_CLEAR,
						"D-139 §5: %s %s enters hoist_up_clear after unlock (got %s)" % [kind, profile, phase])
					_assert(bool(sp.laden) == false, "%s %s spreader empty after unlock" % [kind, profile])
				if unlock_ms >= 0 and phase == SpreaderModel.PHASE_HOIST_UP_CLEAR:
					_assert(bool(sp.twistlock_closed) == false,
						"M08: %s %s twistlock stays open during hoist_up_clear" % [kind, profile])
				prev_phase = phase
				if unlock_ms >= 0 and phase == SpreaderModel.PHASE_IDLE:
					break
			_assert(saw_locked and lock_during_unlock, "%s %s twistlock closed from lock to unlock" % [kind, profile])
			_assert(unlock_ms >= 0, "%s %s reached unlock" % [kind, profile])
			_assert(str(sp.phase) == SpreaderModel.PHASE_IDLE and is_equal_approx(float(sp.hoist_height_m), float(sp.h_top)),
				"%s %s hoist_up_clear ends parked at h_top (%s vs %s)" % [kind, profile, sp.hoist_height_m, sp.h_top])


func _test_fu_qc_hoist_up_clear_after_release(profile: String):
	var rec = _fu_record_chain(profile)
	var done := -1
	for e in rec.events:
		if str(e).begins_with("QC01 handoff_completed @"):
			done = int(str(e).split("@")[1])
	_assert(done > 0, "%s: QC handed off" % profile)
	var at_done = _fu_at(rec.qc, done)
	_assert(str(at_done[1]) == SpreaderModel.PHASE_HOIST_UP_CLEAR,
		"%s: QC enters hoist_up_clear at release (got %s)" % [profile, at_done[1]])
	_assert(bool(at_done[2]) == false, "M08: %s QC twistlock open at release (unlock opened it)" % profile)
	var saw_clear := false
	var rose := false
	var prev_h = float(at_done[3])
	var parked_ms := -1
	var closed_after := false
	for row in rec.qc:
		if int(row[0]) < done:
			continue
		if str(row[1]) == SpreaderModel.PHASE_HOIST_UP_CLEAR:
			saw_clear = true
			if bool(row[2]):
				closed_after = true
			if float(row[3]) > prev_h + 0.001:
				rose = true
			prev_h = float(row[3])
		elif saw_clear and str(row[1]) == SpreaderModel.PHASE_IDLE and parked_ms < 0:
			parked_ms = int(row[0])
			_assert(is_equal_approx(float(row[3]), SpreaderModel.QC_TOP_HEIGHT_M),
				"%s: QC parked at h_top after hoist_up_clear (got %s)" % [profile, row[3]])
	_assert(saw_clear, "%s: QC reports Spreader/Phase hoist_up_clear after release" % profile)
	_assert(rose, "%s: QC empty spreader rises during hoist_up_clear (no teleport)" % profile)
	_assert(not closed_after, "M08: %s QC twistlock never closed again after release" % profile)
	_assert(parked_ms > done, "%s: QC hoist_up_clear takes time after release (parked %s, released %s)" % [profile, parked_ms, done])
	_assert(parked_ms == int(rec.qc_done_ms), "%s: QC completed when the final clear ends" % profile)
	if profile == "realistic":
		_assert(is_equal_approx(float(at_done[3]), SpreaderModel.TT_CHASSIS_TOP_M),
			"realistic: QC released on the TT at 4.1 m (got %s)" % at_done[3])
		_assert(parked_ms - done >= 7000 and parked_ms - done <= 8200,
			"realistic: QC hoist_up_clear ~7.8 s (SME), got %s ms" % (parked_ms - done))


func _test_fu_rtg_hoist_up_clear_after_release(profile: String):
	var rec = _fu_record_chain(profile)
	var done = int(rec.rtg_done_ms)
	_assert(done > 0, "%s: RTG completed" % profile)
	var unlocked_ms := -1
	var prev := ""
	var opened_at_unlock := false
	for row in rec.rtg:
		if prev == SpreaderModel.PHASE_UNLOCKING and str(row[1]) != SpreaderModel.PHASE_UNLOCKING:
			unlocked_ms = int(row[0])
			opened_at_unlock = not bool(row[2])
			_assert(str(row[1]) == SpreaderModel.PHASE_HOIST_UP_CLEAR,
				"%s: RTG enters hoist_up_clear after unlock (got %s)" % [profile, row[1]])
		prev = str(row[1])
	_assert(unlocked_ms >= 0, "%s: RTG unlock observed" % profile)
	_assert(opened_at_unlock, "M08: %s RTG twistlock opens at unlock" % profile)
	if profile == "realistic":
		_assert(done >= unlocked_ms, "realistic: RTG drop not before unlock")
	var end = rec.rtg[-1]
	_assert(str(end[1]) == SpreaderModel.PHASE_IDLE and is_equal_approx(float(end[3]), SpreaderModel.RTG_TOP_HEIGHT_M),
		"%s: RTG ends parked at h_top" % profile)
	var closed_after := false
	for row in rec.rtg:
		if unlocked_ms >= 0 and int(row[0]) >= unlocked_ms and bool(row[2]):
			closed_after = true
	_assert(not closed_after, "M08: %s RTG twistlock stays open after unlock" % profile)


## Comparable simulation state: active commands, CHE state and sim clock.
## (The result outbox is excluded: a restore resets packet_id, and float
## re-serialisation noise is avoided by comparing parsed values.)
func _fu_state(s) -> String:
	var parsed = JSON.parse_string(s._runtime_state_json())
	return _fu_canon({"a": parsed.active_commands, "c": parsed.ches, "t": parsed.sim_time_ms, "o": parsed.command_outcomes})


## Canonical text with floats rounded to 1e-6, so a JSON round trip's last-bit
## float noise does not count as a divergence.
func _fu_canon(v) -> String:
	if v is Dictionary:
		var keys: Array = v.keys()
		keys.sort()
		var parts: PackedStringArray = []
		for k in keys:
			parts.append(JSON.stringify(str(k)) + ":" + _fu_canon(v[k]))
		return "{" + ",".join(parts) + "}"
	if v is Array:
		var parts: PackedStringArray = []
		for item in v:
			parts.append(_fu_canon(item))
		return "[" + ",".join(parts) + "]"
	if v is float:
		return String.num(snappedf(v, 0.000001), 6)
	return JSON.stringify(v)


func _test_fu_checkpoint_restore_during_hoist_up_clear():
	var a = _fu_chain("realistic", 42)
	_command_counter = 200
	var b = _fu_chain("realistic", 42)
	var restored := false
	var diverged := false
	for _i in range(1500):
		a._clock.step()
		a._simulation_step(a._clock.step_seconds())
		if not restored and _qc_final_clear(a):
			# Save mid-clear, restore into the twin through JSON, continue both.
			var saved = JSON.parse_string(a._runtime_state_json())
			var saved_qc: Dictionary = saved.get("active_commands", {}).get(str(QC_ID), {}) if saved is Dictionary else {}
			_assert(bool(saved_qc.get("deposited", false)) and str(saved_qc.get("spreader", {}).get("phase", "")) == SpreaderModel.PHASE_HOIST_UP_CLEAR,
				"Checkpoint holds the QC final clear on the active command")
			b._active_commands.clear()
			b._persisted_runtime_state = saved
			b._restore_runtime_state()
			restored = true
			_assert(_fu_phase(b, QC_ID) == SpreaderModel.PHASE_HOIST_UP_CLEAR, "Restored QC resumes in hoist_up_clear")
			_assert(_fu_state(a) == _fu_state(b), "Restored state equals the saved state")
			continue
		b._clock.step()
		b._simulation_step(b._clock.step_seconds())
		if restored and _fu_state(a) != _fu_state(b):
			diverged = true
			_assert(false, "Restored run stays identical to the uninterrupted run (t=%s)" % a._clock.now_ms)
			break
	_assert(restored, "QC post-release hoist_up_clear observed for checkpoint test")
	_assert(not diverged, "Checkpoint restore mid hoist_up_clear replays identically")
	_assert(_fu_phase(a, QC_ID) == SpreaderModel.PHASE_IDLE and not a._ches[QC_ID].has("spreader_return"),
		"QC parked after restored clear")
	_free_simulator(a)
	_free_simulator(b)


func _test_fu_diesel_qc_fuel_rate():
	var client = MQTTNodeClientScript.new()
	for src in ["Diesel", "Gas"]:
		var s = _d135_sim(24, "realistic")
		var qc: Dictionary = s._ches[QC_ID]
		qc["equipment_type_details"] = {"equipment_type": "STS", "energy_source": src}
		s._ches[QC_ID] = qc
		s._consume_idle_energy(qc, 3600.0)
		qc = s._ches[QC_ID]
		_assert(is_equal_approx(float(qc.get("fuel_consumption_rate_lph", 0.0)), SpreaderModel.QC_FUEL_IDLE_LPH),
			"%s QC idle fuel rate %s L/h (got %s)" % [src, SpreaderModel.QC_FUEL_IDLE_LPH, qc.get("fuel_consumption_rate_lph")])
		_assert(float(qc.get("fuel_consumed_liters", 0.0)) > 0.0, "%s QC consumes fuel while idle" % src)
		_assert(is_equal_approx(float(qc.get("energy_power_kw", 0.0)), 0.0), "%s QC reports 0 kW" % src)
		var m = _metric_map(client._equipment_metrics(qc))
		_assert(float(m.get("Fuel/ConsumptionRateLitersPerHour", 0.0)) > 0.0, "%s QC publishes non-zero Fuel/ConsumptionRateLitersPerHour" % src)
		# Working: laden motion draws the laden rate.
		_send(s, QC_ID, _d135_qc_cmd(QC_ID, "h-diesel", TT_ID))
		var saw_laden := false
		var consumed_before = float(s._ches[QC_ID].get("fuel_consumed_liters", 0.0))
		for _i in range(400):
			s._clock.step()
			s._simulation_step(s._clock.step_seconds())
			var c: Dictionary = s._ches[QC_ID]
			if bool(c.get("twistlock_closed", false)) and str(c.get("spreader_phase", "")) == SpreaderModel.PHASE_TRAVERSE:
				saw_laden = true
				_assert(is_equal_approx(float(c.get("fuel_consumption_rate_lph", 0.0)), SpreaderModel.QC_FUEL_MOTION_LADEN_LPH),
					"%s QC laden motion fuel %s L/h (got %s)" % [src, SpreaderModel.QC_FUEL_MOTION_LADEN_LPH, c.get("fuel_consumption_rate_lph")])
				break
			if str(c.get("spreader_phase", "")) == SpreaderModel.PHASE_CLEAR_UP:
				_assert(float(c.get("fuel_consumption_rate_lph", 0.0)) > 0.0, "%s QC motion fuel > 0" % src)
		_assert(saw_laden, "%s QC reached laden traverse" % src)
		_assert(float(s._ches[QC_ID].get("fuel_consumed_liters", 0.0)) > consumed_before, "%s QC consumes fuel while working" % src)
		_free_simulator(s)
	# Electric QC (explicit and default) keeps electric power and 0 fuel.
	for src in ["Electric", ""]:
		var s = _d135_sim(24, "realistic")
		var qc: Dictionary = s._ches[QC_ID]
		if not src.is_empty():
			qc["equipment_type_details"] = {"equipment_type": "STS", "energy_source": src}
		s._ches[QC_ID] = qc
		s._consume_idle_energy(qc, 10.0)
		qc = s._ches[QC_ID]
		_assert(is_equal_approx(float(qc.get("fuel_consumption_rate_lph", 0.0)), 0.0), "Electric QC (%s) fuel rate 0" % src)
		_assert(float(qc.get("energy_power_kw", 0.0)) > 0.0, "Electric QC (%s) reports kW > 0" % src)
		_free_simulator(s)
	client.free()


func _test_fu_qc_below_deck_clearance():
	# SME ruling: below-deck h_obstacle = max(coaming 16.0, pick, set-down).
	for pick in [8.0, -4.0]:
		var sp = SpreaderModel.new_qc_state("realistic", 0, pick, 45.0)
		_assert(is_equal_approx(float(sp.h_clear), 17.5), "Below-deck pick %s m: h_clear 17.5 m (got %s)" % [pick, sp.h_clear])
		_assert(is_equal_approx(float(sp.h_top), 19.5), "Below-deck pick %s m: h_top 19.5 m (got %s)" % [pick, sp.h_top])
		_assert(is_equal_approx(float(sp.hoist_height_m), 19.5), "Below-deck pick %s m: starts parked at 19.5 m" % pick)
	var deck = SpreaderModel.new_qc_state("realistic", 0)
	_assert(is_equal_approx(float(deck.h_clear), 19.6) and is_equal_approx(float(deck.h_top), 21.6),
		"Default deck tier 1 pick keeps h_clear 19.6 / h_top 21.6 (got %s / %s)" % [deck.h_clear, deck.h_top])
	var high = SpreaderModel.new_qc_state("realistic", 0, 23.3, 45.0)
	_assert(is_equal_approx(float(high.h_clear), 24.8), "Above-deck pick above tier 1 clears pick + 1.5 (got %s)" % high.h_clear)


# ---------------------------------------------------------------------------
# PR #192 QA follow-up test gaps (QA pre-merge review 3be56cd, n-1 / n-2).
# Tests only; no simulation behaviour changes. The open m-1 question (a new
# command arriving during the post-release hoist_up_clear) is deliberately not
# covered here: it waits on Yael's decision on Board 7.
# ---------------------------------------------------------------------------

## QA M09 (n-1): pin the Diesel/Gas QC empty-motion rate (35 L/h), distinct from
## the idle rate (12 L/h) and the laden-motion rate (55 L/h).
func _test_qa192_diesel_qc_empty_motion_rate():
	_assert(is_equal_approx(SpreaderModel.QC_FUEL_MOTION_EMPTY_LPH, 35.0),
		"Diesel QC empty-motion placeholder rate is 35 L/h (got %s)" % SpreaderModel.QC_FUEL_MOTION_EMPTY_LPH)
	for src in ["Diesel", "Gas"]:
		for profile in ["fast", "realistic"]:
			var s = _d135_sim(24, profile)
			var qc: Dictionary = s._ches[QC_ID]
			qc["equipment_type_details"] = {"equipment_type": "STS", "energy_source": src}
			s._ches[QC_ID] = qc
			_command_counter = 200
			_send(s, QC_ID, _command(QC_ID, _qc_metrics()))
			_send(s, TT_ID, _command(TT_ID, _tt_metrics()))
			var saw_empty_approach := false
			var saw_empty_clear := false
			var released := false
			for _i in range(3000):
				s._clock.step()
				s._simulation_step(s._clock.step_seconds())
				var c: Dictionary = s._ches[QC_ID]
				var phase = str(c.get("spreader_phase", ""))
				var rate = float(c.get("fuel_consumption_rate_lph", 0.0))
				if s._active_commands.has(QC_ID) and not bool(c.get("twistlock_closed", false)) \
						and phase in [SpreaderModel.PHASE_TROLLEY_TO_SOURCE, SpreaderModel.PHASE_HOIST_DOWN_SOURCE]:
					saw_empty_approach = true
					_assert(is_equal_approx(rate, SpreaderModel.QC_FUEL_MOTION_EMPTY_LPH),
						"M09: %s QC %s empty approach (%s) fuel %s L/h (got %s)" % [src, profile, phase, SpreaderModel.QC_FUEL_MOTION_EMPTY_LPH, rate])
				if _qc_final_clear(s):
					if released and phase == SpreaderModel.PHASE_HOIST_UP_CLEAR:
						# Skip the release step itself (one-step idle-rate lag, QA n-3 / TL n-2).
						saw_empty_clear = true
						_assert(is_equal_approx(rate, SpreaderModel.QC_FUEL_MOTION_EMPTY_LPH),
							"M09: %s QC %s post-release hoist_up_clear fuel %s L/h (got %s)" % [src, profile, SpreaderModel.QC_FUEL_MOTION_EMPTY_LPH, rate])
					released = true
				if released and not _qc_final_clear(s):
					break
			_assert(saw_empty_approach, "M09: %s QC %s empty approach observed" % [src, profile])
			_assert(saw_empty_clear, "M09: %s QC %s post-release hoist_up_clear observed" % [src, profile])
			_free_simulator(s)


## QA M11 (n-2): the below-deck test is strict, `pick < coaming 16.0 m`.
## A pick exactly at the coaming is treated as above deck (deck tier 1 baseline).
func _test_qa192_below_deck_boundary_strict():
	var below = SpreaderModel.new_qc_state("realistic", 0, 15.9, 45.0)
	_assert(is_equal_approx(float(below.h_clear), 17.5) and is_equal_approx(float(below.h_top), 19.5),
		"M11: pick 15.9 m is below deck: h_clear 17.5 / h_top 19.5 (got %s / %s)" % [below.h_clear, below.h_top])
	for pick in [16.0, 16.5]:
		var at = SpreaderModel.new_qc_state("realistic", 0, pick, 45.0)
		_assert(is_equal_approx(float(at.h_clear), 19.6) and is_equal_approx(float(at.h_top), 21.6),
			"M11: pick %s m is not below deck (strict <): h_clear 19.6 / h_top 21.6 (got %s / %s)" % [pick, at.h_clear, at.h_top])
		_assert(is_equal_approx(float(at.hoist_height_m), 21.6),
			"M11: pick %s m starts parked at 21.6 m (got %s)" % [pick, at.hoist_height_m])


## QA M12 (n-1), D-152: after a late TT arrives the QC lowers the container,
## deposits it, and starts the final clear from the 4.1 m drop height.
func _test_qa192_late_tt_clear_starts_from_current_height():
	for cfg in [["fast", 0.0009], ["realistic", 0.0036]]:
		var profile = str(cfg[0])
		var s = _d135_sim(42, profile)
		s._ches[TT_ID]["latitude"] = QC_LAT - float(cfg[1])
		_command_counter = 200
		_send(s, QC_ID, _command(QC_ID, _qc_metrics()))
		_send(s, TT_ID, _command(TT_ID, _tt_metrics()))
		var held_high := false
		var lowered := false
		var in_clear := false
		var first_clear_h := -1.0
		var clear_from := -1.0
		var prev_h := -1.0
		var max_dh := 0.0
		var monotonic := true
		for _i in range(3000):
			s._clock.step()
			s._simulation_step(s._clock.step_seconds())
			var c: Dictionary = s._ches[QC_ID]
			var h = float(c.get("hoist_height_m", 0.0))
			var phase = str(c.get("spreader_phase", ""))
			if held_high and prev_h >= 0.0:
				max_dh = maxf(max_dh, absf(h - prev_h))
			if s._active_commands.has(QC_ID) and phase == SpreaderModel.PHASE_HOIST_UP_LOADED:
				held_high = true
			if held_high and phase == SpreaderModel.PHASE_LOWER:
				lowered = true
			if _qc_final_clear(s):
				if not in_clear:
					in_clear = true
					first_clear_h = h
					var sp: Dictionary = s._active_commands[QC_ID].spreader
					clear_from = float(sp.get("clear_from_height_m", sp.get("drop_height_m", SpreaderModel.TT_CHASSIS_TOP_M)))
				elif h < prev_h - 0.001:
					monotonic = false
			elif in_clear:
				break
			prev_h = h
		_assert(held_high, "M12: %s late-TT QC held the container at hoist_up_loaded" % profile)
		_assert(_events_of(_results(s), "QC01").has("waiting_for_handoff"), "M12: %s late-TT QC reported waiting_for_handoff" % profile)
		_assert(lowered, "M12: %s late-TT QC lowered the container after the TT arrived" % profile)
		_assert(in_clear, "M12: %s late-TT QC ran the final hoist_up_clear" % profile)
		_assert(is_equal_approx(clear_from, SpreaderModel.TT_CHASSIS_TOP_M) and is_equal_approx(first_clear_h, SpreaderModel.TT_CHASSIS_TOP_M),
			"M12: %s late-TT final clear starts at the 4.1 m drop height (got %s / %s)" % [profile, clear_from, first_clear_h])
		var speeds = SpreaderModel.speeds_for(profile)
		var limit := 0.0
		for k in ["qc_hoist_empty_up_mps", "qc_hoist_empty_down_mps", "qc_hoist_laden_up_mps", "qc_hoist_laden_down_mps"]:
			limit = maxf(limit, float(speeds.get(k, 0.0)) * 0.1)
		_assert(max_dh <= limit + 0.01, "M12: %s late-TT hoist is continuous (max step %s, limit %s)" % [profile, max_dh, limit])
		_assert(monotonic, "M12: %s late-TT clear rises monotonically" % profile)
		_assert(str(s._ches[QC_ID].get("spreader_phase", "")) == SpreaderModel.PHASE_IDLE and is_equal_approx(float(s._ches[QC_ID].get("hoist_height_m", 0.0)), SpreaderModel.QC_TOP_HEIGHT_M),
			"M12: %s late-TT clear ends parked at h_top 21.6 m" % profile)
		_free_simulator(s)


## QA M15 (n-1): a D-056 skip parks the spreader immediately and does not start
## a post-release hoist_up_clear (QcDischarge._deposit / RtgStack._drop).
func _test_qa192_skip_does_not_start_post_release_clear():
	for skip in [false, true]:
		var sp = SpreaderModel.new_qc_state("realistic", 0)
		sp["phase"] = SpreaderModel.PHASE_TRAVERSE
		sp["twistlock_closed"] = true
		sp["laden"] = true
		sp["hoist_height_m"] = 19.6
		var cmd := {"spreader": sp, "skip_force_deposit": skip, "transfer_position_id": 1}
		QcDischarge._deposit(cmd, TT_ID)
		var active: Dictionary = cmd.get("spreader", {})
		if skip:
			var end_event = QcDischarge._complete(cmd, true)
			_assert(str(end_event.event) == "completed" and (cmd.get("post_release_spreader", {}) as Dictionary).is_empty() 				and (cmd.get("spreader", {}) as Dictionary).is_empty() and not cmd.has("final_park_height_m"),
				"M15: QC skip completes at once and parks without a final clear")
		else:
			var released = SpreaderModel.begin_post_release_clear(active, 1000)
			_assert(not QcDischarge.is_finished(cmd) and not active.is_empty() and not cmd.has("post_release_spreader") 				and str(released.get("phase", "")) == SpreaderModel.PHASE_HOIST_UP_CLEAR,
				"M15 control: normal QC release keeps the final clear in the active command")
		var rp = SpreaderModel.new_rtg_state("realistic", 0, "BLOCK01.5.3.02")
		rp["phase"] = SpreaderModel.PHASE_HOIST_UP_CLEAR
		rp["twistlock_closed"] = false
		rp["hoist_height_m"] = 3.0
		var rc := {"spreader": rp, "skip_force_deposit": skip, "slot_position_id": 1}
		if skip:
			RtgStack._drop_skip(rc)
		else:
			RtgStack._emit_drop(rc)
		var rpost: Dictionary = rc.get("post_release_spreader", {})
		_assert(rpost.is_empty(), "M15/D-152: RTG hoist_up_clear stays inside the leg, never in post_release_spreader (got %s)" % [rpost.get("phase", "")])
		if skip:
			_assert(bool(rc.get("skip_parked", false)), "M15/D-152: RTG skip marks skip_parked immediately")

	# Simulator level, realistic: QC skip during traverse with the TT at the lane.
	var s = _fu_chain("realistic")
	for _i in range(3000):
		s._clock.step()
		s._simulation_step(s._clock.step_seconds())
		if s._active_commands.has(QC_ID) and str(s._active_commands[QC_ID].get("spreader", {}).get("phase", "")) == SpreaderModel.PHASE_TRAVERSE \
				and _tt_phase(s) == "at_source_waiting":
			break
	_assert(s._active_commands.has(QC_ID), "M15: realistic QC still active in traverse before the skip")
	if s._active_commands.has(QC_ID):
		s._active_commands[QC_ID]["skip_force_deposit"] = true
		s._active_commands[QC_ID]["wait_until_ms"] = s._clock.now_ms
		var saw_return := false
		for _i in range(150):
			s._clock.step()
			s._simulation_step(s._clock.step_seconds())
			if s._ches[QC_ID].has("spreader_return") or str(s._ches[QC_ID].get("spreader_phase", "")) == SpreaderModel.PHASE_HOIST_UP_CLEAR:
				saw_return = true
		_assert(not s._active_commands.has(QC_ID), "M15: QC skip finishes the QC command")
		_assert(not saw_return, "M15: QC skip does not start a post-release hoist_up_clear")
		_assert(str(s._ches[QC_ID].get("spreader_phase", "")) == SpreaderModel.PHASE_IDLE \
				and is_equal_approx(float(s._ches[QC_ID].get("hoist_height_m", 0.0)), SpreaderModel.QC_TOP_HEIGHT_M),
			"M15: QC skip parks the spreader at h_top 21.6 m (got %s at %s)" % [s._ches[QC_ID].get("spreader_phase"), s._ches[QC_ID].get("hoist_height_m")])
	_free_simulator(s)

	# Simulator level, realistic: RTG skip while holding the container.
	s = _fu_chain("realistic")
	var sent := {}
	var ready := false
	for _i in range(6000):
		s._clock.step()
		s._simulation_step(s._clock.step_seconds())
		_fu_send_rtg_when_ready(s, sent)
		if s._active_commands.has(RTG_ID) and str(s._active_commands[RTG_ID].get("work_state", "")) == "holding" \
				and bool(s._active_commands[RTG_ID].get("spreader", {}).get("twistlock_closed", false)):
			ready = true
			break
	_assert(ready, "M15: realistic RTG holding the container before the skip")
	if ready:
		s._active_commands[RTG_ID]["skip_force_deposit"] = true
		s._active_commands[RTG_ID]["wait_until_ms"] = s._clock.now_ms
		var rtg_return := false
		for _i in range(150):
			s._clock.step()
			s._simulation_step(s._clock.step_seconds())
			if s._ches[RTG_ID].has("spreader_return") or str(s._ches[RTG_ID].get("spreader_phase", "")) == SpreaderModel.PHASE_HOIST_UP_CLEAR:
				rtg_return = true
		_assert(not rtg_return, "M15: RTG skip does not start a post-release hoist_up_clear")
		_assert(str(s._ches[RTG_ID].get("spreader_phase", "")) == SpreaderModel.PHASE_IDLE,
			"M15: RTG skip parks the spreader idle (got %s)" % s._ches[RTG_ID].get("spreader_phase"))
	_free_simulator(s)


# ---------------------------------------------------------------------------
# PR #198 follow-ups: SME F-1 (RTG gantry-hold telemetry), QA n-1 (simulator-level
# RTG back-to-back during the clear under fast) and QA n-2 / SME F-3
# (simulator-level RTG pick with a returning TT while the resumed spreader is
# still clearing).
# ---------------------------------------------------------------------------

## Runs the first QC -> TT -> RTG chain until the first RTG leg completes.
## When with_returning_tt is set, the next box is staged so a loaded TT is
## already waiting at the block lane (giver side) when the RTG completes: the
## second QC leg is sent once the QC is free, and the TT's second leg starts at
## the block lane as soon as the TT has given its first box to the RTG.
func _f1_first_rtg_done(profile: String, energy_source := "", with_returning_tt := false) -> HeadlessSimulator:
	var s = _fu_chain(profile)
	if not energy_source.is_empty():
		var rtg: Dictionary = s._ches[RTG_ID]
		rtg["equipment_type_details"] = {"equipment_type": "RTG", "energy_source": energy_source}
		s._ches[RTG_ID] = rtg
	var sent := {}
	var qc2 := false
	var tt2 := false
	for _i in range(6000):
		_m1_step(s)
		_fu_send_rtg_when_ready(s, sent)
		if with_returning_tt:
			if not qc2 and not _find(_results(s), "QC01", "completed").is_empty() and not s._active_commands.has(QC_ID):
				qc2 = true
				_send(s, QC_ID, _d135_qc_cmd(QC_ID, "H-N2-TT", TT_ID))
			if not tt2 and bool(sent.get("rtg", false)) and not s._active_commands.has(TT_ID):
				tt2 = true
				var tt: Dictionary = s._ches[TT_ID]
				var t = _tt_metrics()
				t["Command/HandoffId"] = "H-N2-TT"
				t["Command/SourceLatitude"] = tt.latitude
				t["Command/SourceLongitude"] = tt.longitude
				t["Command/DestinationLatitude"] = tt.latitude
				t["Command/DestinationLongitude"] = tt.longitude
				_send(s, TT_ID, _command(TT_ID, t))
		if not _find(_results(s), "RTG01", "completed").is_empty():
			break
	return s


## Leaves a pending post-release clear at 2.59 m over the previous row on the
## idle RTG. realistic: rewinds the real pending clear (as _m1_force_rtg_clear_low).
## fast: the fast hold lets the clear finish before the leg completes, so a
## fresh post-release clear from 2.59 m is put on the idle RTG instead.
func _f1_pending_clear_low(s, profile: String) -> bool:
	if s._active_commands.has(RTG_ID):
		return false
	var now = int(s._clock.now_ms)
	var st = SpreaderModel.new_rtg_state(profile, now, "BLOCK01.05.1.1")
	st["phase"] = SpreaderModel.PHASE_UNLOCKING
	st["hoist_height_m"] = 2.59
	st["trolley_offset_m"] = float(st.get("target_offset_m", 4.0))
	var ret: Dictionary = SpreaderModel.begin_post_release_clear(st, now)
	if ret.is_empty():
		return false
	s._ches[RTG_ID]["prev_bay"] = {"block": "BLOCK01", "bay_label": "5"}
	s._ches[RTG_ID]["spreader_return"] = ret
	SpreaderModel.apply_state_to_che(s._ches[RTG_ID], ret)
	return true


func _f1_send_rtg2(s, handoff_id: String):
	var m = _rtg_metrics(handoff_id)
	m["Command/DestinationPositionCode"] = "BLOCK01.09.3.1"
	_send(s, RTG_ID, _command(RTG_ID, m))


func _f1_count(s, device: String, event: String) -> int:
	var n := 0
	for r in _results(s):
		if r.device == device and str(r.m["Command/Result/Event"]) == event:
			n += 1
	return n


## SME F-1: while the RTG gantry positioning clock is held below h_clear the
## RTG stands and hoists, so it reports driving speed 0 and the empty
## hoist/motion fuel rate (diesel) instead of gantry 2.17 m/s / 14.0 L/h; once
## the spreader reaches h_clear, gantry speed and fuel resume. Electric RTG:
## speed 0 during the hold, kW stays the empty motion rate. Checkpoint
## save/restore during the hold replays identically.
func _test_f1_rtg_gantry_hold_telemetry():
	var client = MQTTNodeClientScript.new()
	for src in ["", "Electric"]:
		var label = "RTG realistic F-1" + (" (Electric)" if src == "Electric" else " (diesel)")
		var s = _f1_first_rtg_done("realistic", src)
		_assert(_f1_pending_clear_low(s, "realistic"), "%s: pending post-release clear available" % label)
		_f1_send_rtg2(s, "H-F1-RTG2")
		_assert(s._active_commands.has(RTG_ID), "%s: back-to-back RTG leg accepted" % label)
		var held_samples := 0
		var gantry_samples := 0
		# #200 n-1: held steps on which the spreader has reached h_clear (the
		# crossing step), and the step right after the last held step.
		var boundary_samples := 0
		var prev_held := false
		var after_hold_checked := false
		var saved_hold := false
		var b = null
		var diverged := false
		for _i in range(800):
			var pre: Dictionary = s._active_commands.get(RTG_ID, {})
			var pre_pos = int(pre.get("positioned_at_ms", 0))
			_m1_step(s)
			if b != null:
				_m1_step(b)
				if _fu_state(s) != _fu_state(b):
					diverged = true
					_assert(false, "%s: restored run diverged at t=%s" % [label, s._clock.now_ms])
					break
			var cmd: Dictionary = s._active_commands.get(RTG_ID, {})
			if cmd.is_empty():
				break
			var ws = str(cmd.get("work_state", ""))
			var sp: Dictionary = cmd.get("spreader", {})
			var c: Dictionary = s._ches[RTG_ID]
			var h = float(c.get("hoist_height_m", 0.0))
			var hc = float(sp.get("h_clear", SpreaderModel.RTG_CLEAR_HEIGHT_M))
			var pm = _metric_map(client._equipment_metrics(c))
			var speed = float(c.get("speed_mps", -1.0))
			var fuel = float(c.get("fuel_consumption_rate_lph", -1.0))
			var kw = float(c.get("energy_power_kw", -1.0))
			var held_now = ws == RtgStack.GANTRY_TO_BAY and int(cmd.get("positioned_at_ms", 0)) > pre_pos
			# #200 n-1: held steps are identified by the gantry clock itself
			# (positioned_at_ms advanced this step), not by the post-step height.
			if held_now:
				held_samples += 1
				if h >= hc - 0.001:
					boundary_samples += 1
				_assert(is_equal_approx(speed, 0.0), "%s: driving speed 0 while the gantry is held (t=%s h=%.2f got %s)" % [label, s._clock.now_ms, h, speed])
				_assert(is_equal_approx(float(pm.get("Motion/DrivingSpeedMps", -1.0)), 0.0),
					"%s: published Motion/DrivingSpeedMps 0 while held (t=%s got %s)" % [label, s._clock.now_ms, pm.get("Motion/DrivingSpeedMps")])
				if src == "Electric":
					_assert(is_equal_approx(fuel, 0.0), "%s: electric RTG fuel rate 0 (got %s)" % [label, fuel])
					_assert(is_equal_approx(kw, SpreaderModel.QC_ENERGY_MOTION_EMPTY_KW),
						"%s: electric RTG reports the empty motion kW %s while held (got %s)" % [label, SpreaderModel.QC_ENERGY_MOTION_EMPTY_KW, kw])
					_assert(is_equal_approx(float(pm.get("Energy/PowerKw", -1.0)), SpreaderModel.QC_ENERGY_MOTION_EMPTY_KW),
						"%s: published Energy/PowerKw is the empty motion kW while held (got %s)" % [label, pm.get("Energy/PowerKw")])
				else:
					_assert(is_equal_approx(fuel, SpreaderModel.RTG_FUEL_MOTION_EMPTY_LPH),
						"%s: empty hoist/motion fuel rate %s L/h while held, not gantry %s (t=%s got %s)" % [label, SpreaderModel.RTG_FUEL_MOTION_EMPTY_LPH, SpreaderModel.RTG_FUEL_GANTRY_LPH, s._clock.now_ms, fuel])
					_assert(is_equal_approx(float(pm.get("Fuel/ConsumptionRateLitersPerHour", -1.0)), SpreaderModel.RTG_FUEL_MOTION_EMPTY_LPH),
						"%s: published Fuel/ConsumptionRateLitersPerHour is the hoist/motion rate while held (got %s)" % [label, pm.get("Fuel/ConsumptionRateLitersPerHour")])
				if not saved_hold and held_samples >= 10:
					saved_hold = true
					b = _f1_first_rtg_done("realistic", src)
					# Restore merges saved CHE keys; drop b's own pending clear,
					# which the saved mid-hold state no longer has.
					b._ches[RTG_ID].erase("spreader_return")
					var saved = JSON.parse_string(s._runtime_state_json())
					b._active_commands.clear()
					b._persisted_runtime_state = saved
					b._restore_runtime_state()
					_assert(_fu_state(s) == _fu_state(b), "%s: checkpoint restored mid-hold equals saved state" % label)
					var bc: Dictionary = b._ches[RTG_ID]
					_assert(is_equal_approx(float(bc.get("speed_mps", -1.0)), speed) and is_equal_approx(float(bc.get("fuel_consumption_rate_lph", -1.0)), fuel),
						"%s: restored speed/fuel rate equal the saved hold telemetry" % label)
			elif ws == RtgStack.GANTRY_TO_BAY and h >= hc - 0.001 and int(s._clock.now_ms) < int(cmd.get("positioned_at_ms", 0)):
				gantry_samples += 1
				if prev_held:
					after_hold_checked = true
					_assert(is_equal_approx(speed, 2.17), "%s: step after the last held step restores gantry speed 2.17 (t=%s got %s)" % [label, s._clock.now_ms, speed])
					if src != "Electric":
						_assert(is_equal_approx(fuel, SpreaderModel.RTG_FUEL_GANTRY_LPH), "%s: step after the last held step restores gantry fuel (t=%s got %s)" % [label, s._clock.now_ms, fuel])
				_assert(is_equal_approx(speed, 2.17), "%s: gantry speed 2.17 once h >= h_clear in gantry_to_bay (t=%s h=%.2f got %s)" % [label, s._clock.now_ms, h, speed])
				_assert(is_equal_approx(float(pm.get("Motion/DrivingSpeedMps", -1.0)), 2.17),
					"%s: published Motion/DrivingSpeedMps 2.17 once h >= h_clear (got %s)" % [label, pm.get("Motion/DrivingSpeedMps")])
				if src != "Electric":
					_assert(is_equal_approx(fuel, SpreaderModel.RTG_FUEL_GANTRY_LPH),
						"%s: gantry fuel rate %s L/h resumes once h >= h_clear (t=%s got %s)" % [label, SpreaderModel.RTG_FUEL_GANTRY_LPH, s._clock.now_ms, fuel])
			prev_held = held_now
			if ws == RtgStack.WAITING_FOR_TT:
				break
		_assert(boundary_samples == 1, "%s: exactly one held step reaches h_clear, the crossing step (got %d)" % [label, boundary_samples])
		_assert(after_hold_checked, "%s: the step right after the last held step was checked" % label)
		_assert(held_samples > 40, "%s: gantry hold below h_clear observed (samples %d)" % [label, held_samples])
		_assert(gantry_samples > 0, "%s: gantry_to_bay continues at/above h_clear after the hold (samples %d)" % [label, gantry_samples])
		_assert(saved_hold and not diverged, "%s: checkpoint save/restore during the hold replays identically" % label)
		_free_simulator(s)
		if b != null:
			_free_simulator(b)
	client.free()


## QA n-1: simulator-level RTG back-to-back during the post-release clear under
## fast (forced low at 2.59 m), so fast asserts the resume instead of skipping.
func _test_n1_rtg_back_to_back_fast_forced_low():
	var profile := "fast"
	var label := "RTG fast forced-low"
	var s = _f1_first_rtg_done(profile)
	_assert(not s._ches[RTG_ID].has("spreader_return"), "%s: fast clear already finished at completion (precondition)" % label)
	_assert(_f1_pending_clear_low(s, profile), "%s: pending post-release clear staged" % label)
	_f1_send_rtg2(s, "H-N1-RTG2")
	_assert(s._active_commands.has(RTG_ID), "%s: back-to-back RTG leg accepted during the clear" % label)
	var cmd: Dictionary = s._active_commands.get(RTG_ID, {})
	var sp: Dictionary = cmd.get("spreader", {})
	_assert(bool(sp.get("resume_clear", false)), "%s: new leg carries the resumed spreader" % label)
	_assert(not s._ches[RTG_ID].has("spreader_return"), "%s: no stale spreader_return after acceptance" % label)
	_assert(absf(float(s._ches[RTG_ID].hoist_height_m) - 2.59) < 0.001, "%s: resumed from 2.59 m (got %s)" % [label, s._ches[RTG_ID].hoist_height_m])
	var trace: Array = [_m1_snapshot(s, RTG_ID)]
	var below_clear_climb := false
	for _i in range(400):
		_m1_step(s)
		var snap = _m1_snapshot(s, RTG_ID)
		trace.append(snap)
		cmd = s._active_commands.get(RTG_ID, {})
		sp = cmd.get("spreader", {})
		if SpreaderModel.resume_in_progress(sp) and float(snap.h) < 8.77 - 0.001 and float(snap.h) > 2.59 + 0.001:
			below_clear_climb = true
		if str(sp.get("resume_stage", "")) == SpreaderModel.RESUME_HOLD:
			break
	var res = _m1_check_trace(trace, profile, "rtg", label)
	_assert(below_clear_climb, "%s: resumed spreader climbs from below h_clear" % label)
	_assert(int(res.below_clear_samples) > 0, "%s: below-h_clear samples checked" % label)
	var end: Dictionary = trace[-1]
	_assert(str(end.phase) == SpreaderModel.PHASE_IDLE and absf(float(end.x)) < 0.001 and is_equal_approx(float(end.h), SpreaderModel.RTG_TOP_HEIGHT_M),
		"%s: resumed RTG spreader ends holding over the lane at h_top (phase %s h %.2f x %.2f)" % [label, end.phase, end.h, end.x])
	_assert(not bool(end.lock), "%s: twistlock open while waiting for the TT" % label)
	_free_simulator(s)


## QA n-2 / SME F-3: simulator-level RTG pick by a returning TT while the
## resumed spreader is still clearing. The pick keeps the resumed spreader at
## its current height, it finishes clearing, then lowers, locks and drops.
func _test_n2_rtg_pick_while_clearing_returning_tt():
	# fast only: in realistic the 30 s gantry positioning ends after the resumed
	# clear, so the returning TT is picked only once the spreader holds.
	for profile in ["fast"]:
		var label = "RTG %s n-2 returning TT" % profile
		var s = _f1_first_rtg_done(profile, "", true)
		var ttc: Dictionary = s._active_commands.get(TT_ID, {})
		_assert(str(ttc.get("tt_phase", "")) == "at_destination_waiting", "%s: returning TT waiting at the block lane (got %s)" % [label, ttc.get("tt_phase")])
		_assert(_f1_pending_clear_low(s, profile), "%s: pending post-release clear staged" % label)
		_f1_send_rtg2(s, "H-N2-RTG2")
		_assert(s._active_commands.has(RTG_ID), "%s: back-to-back RTG leg accepted during the clear" % label)
		_send(s, TT_ID, _command(TT_ID, _assign_metrics("H-N2-RTG2")))
		var handoffs_before = _f1_count(s, "RTG01", "handoff_completed")
		var drops_before = _f1_count(s, "RTG01", "container_dropped")
		var trace: Array = [_m1_snapshot(s, RTG_ID)]
		var pick_seen := false
		var pick_stage := ""
		var pick_h := -1.0
		var resumed_after_pick := false
		var saw_down := false
		var locked_after := false
		for _i in range(3000):
			_m1_step(s)
			var snap = _m1_snapshot(s, RTG_ID)
			trace.append(snap)
			var cmd: Dictionary = s._active_commands.get(RTG_ID, {})
			var sp: Dictionary = cmd.get("spreader", {})
			if not pick_seen and _f1_count(s, "RTG01", "handoff_completed") > handoffs_before:
				pick_seen = true
				pick_stage = str(sp.get("resume_stage", ""))
				pick_h = float(snap.h)
			elif pick_seen:
				if SpreaderModel.resume_in_progress(sp):
					resumed_after_pick = true
				if str(sp.get("phase", "")) == SpreaderModel.PHASE_HOIST_DOWN_SOURCE:
					saw_down = true
				if bool(snap.lock):
					locked_after = true
			if _f1_count(s, "RTG01", "container_dropped") > drops_before:
				break
			if cmd.is_empty():
				break
		_assert(pick_seen, "%s: RTG picks from the returning TT" % label)
		_assert(pick_stage == SpreaderModel.RESUME_CLIMB or pick_stage == SpreaderModel.RESUME_SHIFT or pick_stage == SpreaderModel.RESUME_SETTLE,
			"%s: pick happens while the resumed spreader is still clearing (stage %s)" % [label, pick_stage])
		_assert(pick_h > 2.0 and pick_h < SpreaderModel.RTG_TOP_HEIGHT_M - 0.01,
			"%s: pick keeps the resumed spreader at its current height, no restart at h_top (h %.2f)" % [label, pick_h])
		_assert(resumed_after_pick, "%s: resumed spreader keeps clearing after the pick" % label)
		_assert(saw_down, "%s: lowers to the TT once the resumed clear holds over the lane" % label)
		_assert(locked_after, "%s: locks onto the container after lowering" % label)
		_assert(_f1_count(s, "RTG01", "container_dropped") > drops_before, "%s: second RTG move drops its container" % label)
		_free_simulator(s)
