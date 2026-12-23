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
	_assert(is_equal_approx(float(rs.rtg_trolley_mps), 1.27), "D-140: RTG trolley = 1.27 m/s")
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
	var expected_down_s = absf(float(rtg_sp.h_top) - SpreaderModel.TT_CHASSIS_TOP_M) / 1.1
	var actual_down_ms = int(rtg_sp.durations_ms.hoist_down_source)
	_assert(abs(actual_down_ms - int(ceil(expected_down_s * 10.0) * 100)) <= 100,
		"RTG hoist_down_source uses D-140 1.1 m/s (got %s ms)" % actual_down_ms)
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
