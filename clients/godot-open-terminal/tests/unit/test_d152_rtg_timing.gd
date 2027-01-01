extends SceneTree

const HeadlessSimulator = preload("res://source/headless/HeadlessSimulator.gd")
const RtgLayout = preload("res://source/headless/RtgLayout.gd")
const RtgStack = preload("res://source/headless/RtgStack.gd")
const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")
const SimTiming = preload("res://source/headless/SimTiming.gd")
const SimRandom = preload("res://source/headless/SimRandom.gd")
class FakeMqttManager extends Node:
	var calls: Array = []
	var connected := true
	var last_packet_id := 0
	var _next_packet_id := 0
	func is_broker_connected(): return connected
	func publish_node_birth(metrics: Array):
		calls.append(["NBIRTH", "", metrics])
		return true
	func publish_device_birth(device: String, metrics: Array = []):
		calls.append(["DBIRTH", device, metrics])
		return true
	func publish_device_data(device: String, metrics: Array):
		calls.append(["DDATA", device, metrics])
		return true
	func publish_device_result(device: String, metrics: Array):
		_next_packet_id = _next_packet_id % 65535 + 1
		last_packet_id = _next_packet_id
		calls.append(["RESULT", device, metrics, last_packet_id])
		return true
	func publish_device_death(device: String):
		calls.append(["DDEATH", device, []])
		return true
	func set_node_birth_metrics(_metrics: Array):
		pass
	func configure(_host, _port, _user, _password, _protocol, _group, _node, _client_id = ""):
		pass

const TT_ID := 2
const RTG_ID := 3
const BLOCK_LAT := 36.1355
const BLOCK_LON := -5.4300
const LATERAL_OFFSET := 0.00012

var _failures := 0
var _cmd_seq := 1


func _initialize():
	_test_bay_steps_and_gantry_formula()
	_test_realistic_cycle_times_and_sequencing()
	_test_landing_dwell_and_hoist_clear_in_leg()
	_test_d052_clock_after_gantry_and_return()
	_test_cancel_skip_failure_and_dummy_slot()
	_test_block_max_tier_s4()
	_test_rtg_position_interpolation_along_block()
	_test_layout_bounds_margins_and_lift_speed()
	_test_rtg_lift_speeds_from_snapshot()
	_test_rtg_invalid_lift_speeds()
	_test_rtg_hold_env_overrides_ignored()
	_test_determinism_and_checkpoint_restores()
	_test_skip_and_stall_failure_restore_prev_bay()
	_test_margin_check_waits_for_layout()
	_test_215_deferred_nits()
	if _failures > 0:
		push_error("D-152 T-RTG timing checks failed: %d failure(s)" % _failures)
		quit(1)
		return
	print("D-152 T-RTG timing checks passed")
	quit(0)


func _assert(cond: bool, msg: String):
	if not cond:
		_failures += 1
		push_error("FAIL: %s" % msg)


func _grid_projection(bays: int, rows: int, tiers: int, naming := "1,3,5...", initial_bay := "1") -> Dictionary:
	var piles: Array = []
	for i in range(bays):
		var bay := ""
		if naming == "1,3,5...":
			bay = str(int(initial_bay) + i * 2)
		elif naming == "1,2,3...":
			bay = str(int(initial_bay) + i)
		else:
			bay = char(65 + i)
		for r in range(1, rows + 1):
			piles.append({
				"storage_grid_id": 1,
				"bay": i + 1,
				"bay_name": bay,
				"row": r,
				"latitude": BLOCK_LAT,
				"longitude": BLOCK_LON + float(i) * 0.000072,
			})
	return {
		"layout": {
			"storage_grids": [{
				"id": 1,
				"name": "BLOCK01",
				"max_bays": bays,
				"max_rows": rows,
				"max_tier": tiers,
				"bay_naming": naming,
				"initial_bay": initial_bay,
			}],
			"piles": piles,
		}
	}


func _new_sim(run_seed: int, profile: String, projection: Dictionary = {}, lift_empty := 0.0, lift_laden := 0.0) -> HeadlessSimulator:
	var s = HeadlessSimulator.new()
	s._session_id = "11111111-2222-4333-8444-555555555555"
	s._random = SimRandom.new(run_seed, "test-run")
	s._mqtt._manager = FakeMqttManager.new()
	s._mqtt._connected = true
	s._mqtt_connected = true
	s._ches = {
		TT_ID: {
			"id": TT_ID, "pk": TT_ID, "name": "TT01", "equipment_type_code": "TT",
			"powered_on": true, "operational_status": "AVAILABLE", "is_available": true,
			"working": false, "work_state": "idle", "latitude": BLOCK_LAT, "longitude": BLOCK_LON,
			"bootstrap_latitude": BLOCK_LAT, "bootstrap_longitude": BLOCK_LON,
			"speed_mps": 0.0, "heading_deg": 0.0, "carrying_container_visit_id": 0, "carrying_container_number": "",
			"equipment_type_details": {},
		},
		RTG_ID: {
			"id": RTG_ID, "pk": RTG_ID, "name": "RTG01", "equipment_type_code": "RTG", "block_code": "BLOCK01",
			"powered_on": true, "operational_status": "AVAILABLE", "is_available": true,
			"working": false, "work_state": "idle",
			"latitude": BLOCK_LAT + LATERAL_OFFSET, "longitude": BLOCK_LON,
			"bootstrap_latitude": BLOCK_LAT + LATERAL_OFFSET, "bootstrap_longitude": BLOCK_LON,
			"speed_mps": 0.0, "heading_deg": 0.0, "carrying_container_visit_id": 0, "carrying_container_number": "",
			"spreader_offset_m": 0.0, "spreader_offset_known": false,
			"equipment_type_details": {
				"lifting_speed_empty_m_per_min": lift_empty,
				"lifting_speed_full_load_m_per_min": lift_laden,
			},
		},
	}
	if not projection.is_empty():
		s._rtg_layout = RtgLayout.from_projection(projection)
	s.configure_timing_profile(profile)
	s._recompute_rtg_timing_bounds()
	return s


func _free_sim(s: HeadlessSimulator):
	if s._mqtt._manager != null:
		s._mqtt._manager.free()
	s._mqtt.free()
	s._bootstrap.free()
	s.free()


func _send_rtg(s: HeadlessSimulator, slot_code: String, handoff_id: String, extra: Dictionary = {}) -> String:
	_cmd_seq += 1
	var cmd_id = "dddddddd-0000-4000-8000-%012d" % _cmd_seq
	var m: Dictionary = {
		"Command/Id": cmd_id,
		"Command/CheId": RTG_ID,
		"Command/SessionId": s._session_id,
		"Command/SiteId": s._site_id,
		"Command/ExpiresAtMs": 86400000,
		"Command/Type": "execute_order_leg",
		"Command/AssignmentId": "aaaaaaaa-0000-4000-8000-%012d" % _cmd_seq,
		"Command/ConfigurationRevision": 0,
		"Command/OrderId": 100 + _cmd_seq,
		"Command/LegId": 1000 + _cmd_seq,
		"Command/ContainerVisitId": 500 + _cmd_seq,
		"Command/ContainerNumber": "MSCU%07d" % (1000000 + _cmd_seq),
		"Command/HandoffId": handoff_id,
		"Command/HandoffRole": "receiver",
		"Command/CounterpartCheId": TT_ID,
		"Command/TransferPositionCode": "BLOCK01-TL",
		"Command/SourcePositionId": 900,
		"Command/DestinationPositionId": 900 + _cmd_seq,
		"Command/DestinationPositionCode": slot_code,
		"Command/DestinationLatitude": BLOCK_LAT,
		"Command/DestinationLongitude": BLOCK_LON,
		"Command/MoveKind": "discharge",
	}
	for k in extra.keys():
		m[k] = extra[k]
	s._on_sparkplug_command("spBv1.0/G/DCMD/N/RTG01", "DCMD", "RTG01", m)
	_ack_all(s)
	return cmd_id


func _stage_tt_waiting(s: HeadlessSimulator, handoff_id: String, visit_id: int = 502):
	s._active_commands[TT_ID] = {
		"command_id": "tttttttt-0000-4000-8000-%012d" % _cmd_seq,
		"handoff_id": handoff_id,
		"handoff_side": "giver",
		"tt_phase": HeadlessSimulator.TT_AT_DESTINATION_WAITING,
		"container_visit_id": visit_id,
		"container_number": "MSCU1000002",
		"counterpart_che_id": RTG_ID,
		"transfer_position_id": 900,
		"transfer_position_code": "BLOCK01-TL",
		"destination_position_id": 900,
		"destination_inventory_position_id": 900,
		"order_id": 101,
		"leg_id": 1001,
		"assignment_id": "aaaaaaaa-0000-4000-8000-000000000001",
		"assign_handoff_command_id": "bbbbbbbb-0000-4000-8000-%012d" % _cmd_seq,
	}
	s._ches[TT_ID]["working"] = true
	s._ches[TT_ID]["is_available"] = false
	s._ches[TT_ID]["carrying_container_visit_id"] = visit_id


func _ack_all(s: HeadlessSimulator):
	for item in s._result_outbox.duplicate():
		if not bool(item.get("acked", false)) and int(item.get("packet_id", 0)) > 0:
			s._on_result_acknowledged(int(item.packet_id))


func _step(s: HeadlessSimulator, n: int = 1):
	for _i in range(n):
		s._clock.step()
		s._simulation_step(s._clock.step_seconds())
		_ack_all(s)


func _results(s: HeadlessSimulator, device: String = "RTG01") -> Array:
	var out: Array = []
	for call in s._mqtt._manager.calls:
		if str(call[0]) == "RESULT" and str(call[1]) == device:
			var m := {}
			for metric in call[2]:
				m[str(metric.name)] = metric.value
			out.append(m)
	return out


func _find_ev(results: Array, event_name: String, cmd_id: String = "") -> Dictionary:
	for m in results:
		if str(m.get("Command/Result/Event", "")) == event_name:
			if cmd_id.is_empty() or str(m.get("Command/Result/CommandId", "")) == cmd_id:
				return m
	return {}


func _birth_metric(s: HeadlessSimulator, metric_name: String):
	var metrics: Array = s.node_birth_metrics()
	for m in metrics:
		if str(m.name) == metric_name:
			return m.value
	return null


func _test_bay_steps_and_gantry_formula():
	var odd_grid := {"bay_naming": "1,3,5...", "initial_bay": "1"}
	_assert(is_equal_approx(RtgLayout.bay_steps("1", "1", odd_grid), 0.0), "odd same bay = 0 steps")
	_assert(is_equal_approx(RtgLayout.bay_steps("1", "19", odd_grid), 9.0), "odd 1->19 = 9 steps")
	_assert(is_equal_approx(RtgLayout.bay_steps("1", "2", odd_grid), 0.5), "odd 1->even 2 = 0.5 steps")
	_assert(is_equal_approx(RtgLayout.bay_steps("2", "3", odd_grid), 0.5), "even 2->odd 3 = 0.5 steps")
	_assert(is_equal_approx(RtgLayout.bay_steps("2", "4", odd_grid), 1.0), "even 2->even 4 = 1.0 step")

	var odd101 := {"bay_naming": "1,3,5...", "initial_bay": "101"}
	_assert(is_equal_approx(RtgLayout.bay_steps("101", "105", odd101), 2.0), "odd initial_bay 101->105 = 2 steps")
	_assert(is_equal_approx(RtgLayout.bay_steps("101", "102", odd101), 0.5), "odd initial_bay 101->102 = 0.5 steps")

	var num_grid := {"bay_naming": "1,2,3...", "initial_bay": "1"}
	_assert(is_equal_approx(RtgLayout.bay_steps("1", "2", num_grid), 1.0), "1,2,3... 1->2 = 1 step")
	_assert(is_equal_approx(RtgLayout.bay_steps("1", "10", num_grid), 9.0), "1,2,3... 1->10 = 9 steps")

	var let_grid := {"bay_naming": "A,B,C...", "initial_bay": "A"}
	_assert(is_equal_approx(RtgLayout.bay_steps("A", "C", let_grid), 2.0), "A,B,C... A->C = 2 steps")
	_assert(is_equal_approx(RtgLayout.bay_steps("A", "AA", let_grid), 26.0), "A,B,C... A->AA = 26 steps")

	# Missing bay_naming fallback (PR #208 label inference)
	_assert(is_equal_approx(RtgLayout.bay_steps("1", "19", {}), 9.0), "fallback odd 1->19 = 9 steps")
	_assert(is_equal_approx(RtgLayout.bay_steps("1", "2", {}), 1.0), "fallback mixed 1->2 = 1 step")
	_assert(is_equal_approx(RtgLayout.bay_steps("A", "C", {}), 2.0), "fallback letters A->C = 2 steps")

	# Gantry formula: ceil_0.1(5.0 + steps * 6.4 / (130/60))
	_assert(SpreaderModel.rtg_gantry_ms(0.0, "realistic") == 0, "0 steps -> 0 ms")
	_assert(SpreaderModel.rtg_gantry_ms(0.5, "realistic") == 6500, "0.5 step -> 6500 ms (got %d)" % SpreaderModel.rtg_gantry_ms(0.5, "realistic"))
	_assert(SpreaderModel.rtg_gantry_ms(1.0, "realistic") == 8000, "1 step -> 8000 ms (got %d)" % SpreaderModel.rtg_gantry_ms(1.0, "realistic"))
	_assert(SpreaderModel.rtg_gantry_ms(9.0, "realistic") == 31600, "9 steps -> 31600 ms (got %d)" % SpreaderModel.rtg_gantry_ms(9.0, "realistic"))
	_assert(SpreaderModel.rtg_gantry_ms(35.0, "realistic") == 108400, "35 steps -> 108400 ms (got %d)" % SpreaderModel.rtg_gantry_ms(35.0, "realistic"))
	_assert(SpreaderModel.rtg_gantry_ms(9.0, "fast") == 0, "fast -> 0 ms gantry")

	# Empty trolley return: 76/60 m/s, allow_zero=true
	_assert(SpreaderModel.rtg_empty_trolley_ms(0.0, 0.0, "realistic") == 0, "0 m return -> 0 ms")
	_assert(SpreaderModel.rtg_empty_trolley_ms(4.0, 0.0, "realistic") == 3200, "row 1 (4.0 m) return -> 3200 ms (got %d)" % SpreaderModel.rtg_empty_trolley_ms(4.0, 0.0, "realistic"))
	_assert(SpreaderModel.rtg_empty_trolley_ms(12.4, 0.0, "realistic") == 9800, "row 4 (12.4 m) return -> 9800 ms (got %d)" % SpreaderModel.rtg_empty_trolley_ms(12.4, 0.0, "realistic"))
	_assert(SpreaderModel.rtg_empty_trolley_ms(18.0, 0.0, "realistic") == 14300, "row 6 (18.0 m) return -> 14300 ms (got %d)" % SpreaderModel.rtg_empty_trolley_ms(18.0, 0.0, "realistic"))
	_assert(SpreaderModel.rtg_empty_trolley_ms(1.0, 0.0, "fast") == 200, "fast short >0 m return -> 200 ms floor")
	_assert(SpreaderModel.rtg_empty_trolley_ms(12.4, 0.0, "fast") == 300, "fast 12.4 m return -> 300 ms (got %d)" % SpreaderModel.rtg_empty_trolley_ms(12.4, 0.0, "fast"))
	_assert(SpreaderModel.rtg_empty_trolley_ms(0.0, 0.0, "fast") == 0, "fast 0 m return -> 0 ms")


func _test_realistic_cycle_times_and_sequencing():
	var s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	var cases = [
		{"slot": "BLOCK01.1.1.01", "h": "h-c1", "exp_pos": 100, "exp_drop": 25900, "exp_done": 32900, "label": "4x3 row1 tier1 first"},
		{"slot": "BLOCK01.1.1.03", "h": "h-c2", "exp_pos": 3200, "exp_drop": 21200, "exp_done": 23500, "label": "4x3 row1 tier3 same-bay"},
		{"slot": "BLOCK01.1.4.01", "h": "h-c3", "exp_pos": 3200, "exp_drop": 32500, "exp_done": 39500, "label": "4x3 row4 tier1 same-bay"},
		{"slot": "BLOCK01.19.4.01", "h": "h-c4", "exp_pos": 41400, "exp_drop": 32500, "exp_done": 39500, "label": "4x3 row4 tier1 9-step"},
	]
	for item in cases:
		var start_ms = int(s._clock.now_ms)
		_stage_tt_waiting(s, item.h)
		var cid = _send_rtg(s, item.slot, item.h)
		var saw_gantry_speed := false
		var saw_return_phase := false
		var saw_return_zero_drive := false
		for _i in range(1500):
			_step(s, 1)
			var che: Dictionary = s._ches[RTG_ID]
			if is_equal_approx(float(che.get("speed_mps", 0.0)), 2.17):
				saw_gantry_speed = true
			if str(che.get("spreader_phase", "")) == SpreaderModel.PHASE_TROLLEY_TO_SOURCE:
				saw_return_phase = true
				if is_equal_approx(float(che.get("speed_mps", -1.0)), 0.0):
					saw_return_zero_drive = true
			if not s._active_commands.has(RTG_ID):
				break
		var res = _results(s)
		var pick = _find_ev(res, "handoff_completed", cid)
		var drop = _find_ev(res, "container_dropped", cid)
		var done = _find_ev(res, "completed", cid)
		var pos_ms = int(pick["Sim/TimeMs"]) - start_ms
		var drop_ms = int(drop["Sim/TimeMs"]) - int(pick["Sim/TimeMs"])
		var done_ms = int(done["Sim/TimeMs"]) - int(pick["Sim/TimeMs"])
		print("MEASURED AFTER [%s]: positioning=%dms drop_from_pick=%dms completed_from_pick=%dms total=%dms" % [
			item.label, pos_ms, drop_ms, done_ms, int(done["Sim/TimeMs"]) - start_ms
		])
		_assert(pos_ms == int(item.exp_pos), "%s: positioning %d ms (expected %d)" % [item.label, pos_ms, item.exp_pos])
		_assert(drop_ms == int(item.exp_drop), "%s: drop %d ms from pick (expected %d)" % [item.label, drop_ms, item.exp_drop])
		_assert(done_ms == int(item.exp_done), "%s: completed %d ms from pick (expected %d)" % [item.label, done_ms, item.exp_done])
		if item.label.contains("9-step"):
			_assert(saw_gantry_speed, "9-step: saw gantry driving speed 2.17")
			_assert(saw_return_phase and saw_return_zero_drive, "9-step: empty trolley return runs sequentially after gantry with driving speed 0")
	_free_sim(s)


func _test_landing_dwell_and_hoist_clear_in_leg():
	var s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	_stage_tt_waiting(s, "h-dwell")
	var cid = _send_rtg(s, "BLOCK01.1.4.01", "h-dwell")
	var dwell_ticks := 0
	var busy_rejected := false
	var drop_ws := ""
	var done_ws := ""
	var clear_ticks := 0
	var clear_flags_ok := true
	for _i in range(1000):
		_step(s, 1)
		var che: Dictionary = s._ches[RTG_ID]
		if str(che.get("spreader_phase", "")) == SpreaderModel.PHASE_HOIST_DOWN_SOURCE 				and absf(float(che.get("hoist_height_m", -1.0)) - SpreaderModel.TT_CHASSIS_TOP_M) < 0.001 				and is_equal_approx(float(che.get("hoist_speed_mps", -1.0)), 0.0) 				and not bool(che.get("twistlock_closed", true)):
			dwell_ticks += 1
		var res = _results(s)
		var drop = _find_ev(res, "container_dropped", cid)
		if not drop.is_empty() and drop_ws.is_empty():
			drop_ws = str(drop.get("Work/State", ""))
			# Send a competing command while hoist_up_clear is still running inside the leg.
			var competing = _send_rtg(s, "BLOCK01.3.1.01", "h-busy")
			var failed = _find_ev(_results(s), "failed", competing)
			if failed.is_empty():
				failed = _find_ev(_results(s), "rejected", competing)
			if str(failed.get("Command/Result/Reason", "")) in ["che_busy", "handoff_already_active"]:
				busy_rejected = true
		if not drop_ws.is_empty() and s._active_commands.has(RTG_ID):
			clear_ticks += 1
			if not bool(che.get("working", false)) or not bool(che.get("is_dispatched", false)):
				clear_flags_ok = false
		if not s._active_commands.has(RTG_ID):
			done_ws = str(_find_ev(_results(s), "completed", cid).get("Work/State", ""))
			break
	_assert(dwell_ticks >= 19 and dwell_ticks <= 21, "2.0 s landing dwell (~20 ticks at 100 ms, got %d)" % dwell_ticks)
	_assert(drop_ws == RtgStack.DEPOSITING_TO_STACK, "container_dropped emitted with Work/State=depositing_to_stack (got %s)" % drop_ws)
	_assert(busy_rejected, "new command during hoist_up_clear is refused with che_busy")
	_assert(clear_ticks >= 60 and clear_flags_ok, "State/Working and State/IsDispatched stay true throughout hoist_up_clear (%d ticks, ok=%s)" % [clear_ticks, clear_flags_ok])
	_assert(not bool(s._ches[RTG_ID].get("working", true)) and not bool(s._ches[RTG_ID].get("is_dispatched", true)), "State/Working and State/IsDispatched clear at completed")
	# Also verify published DDATA telemetry carries State/Working & State/IsDispatched true during clear and false after completed.
	var ddata_clear_busy := false
	var last_ddata_working := true
	var last_ddata_dispatched := true
	for call in s._mqtt._manager.calls:
		if str(call[0]) == "DDATA" and str(call[1]) == "RTG01":
			var dm := {}
			for metric in call[2]:
				dm[str(metric.name)] = metric.value
			if str(dm.get("Spreader/Phase", "")) == SpreaderModel.PHASE_HOIST_UP_CLEAR and bool(dm.get("State/Working", false)) and bool(dm.get("State/IsDispatched", false)):
				ddata_clear_busy = true
			last_ddata_working = bool(dm.get("State/Working", false))
			last_ddata_dispatched = bool(dm.get("State/IsDispatched", false))
	_assert(ddata_clear_busy, "DDATA during hoist_up_clear publishes State/Working=true and State/IsDispatched=true")
	_assert(not last_ddata_working and not last_ddata_dispatched, "DDATA at completed publishes State/Working=false and State/IsDispatched=false")
	_assert(done_ws == RtgStack.IDLE, "completed emitted with Work/State=idle after hoist_up_clear (got %s)" % done_ws)
	# Idle RTG keeps its set-down trolley offset (row 4 = 12.4 m), not 0.
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("trolley_offset_m", -1.0)), 12.4), "idle RTG keeps row 4 offset 12.4 m (got %s)" % s._ches[RTG_ID].get("trolley_offset_m"))
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("spreader_offset_m", -1.0)), 12.4), "idle RTG stores spreader_offset_m=12.4 m")
	_assert(not s._ches[RTG_ID].has("spreader_return"), "RTG never leaves a post-release spreader_return")
	_free_sim(s)


func _test_d052_clock_after_gantry_and_return():
	var s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	s._ches[RTG_ID]["prev_bay"] = {"block": "BLOCK01", "bay_label": "1"}
	s._ches[RTG_ID]["spreader_offset_m"] = 12.4
	s._ches[RTG_ID]["spreader_offset_known"] = true
	var t0 = int(s._clock.now_ms)
	# No TT waiting: D-052 clock must start only after gantry (31.6 s) + empty return (9.8 s) = 41.4 s.
	var cid = _send_rtg(s, "BLOCK01.19.4.01", "h-d052")
	_step(s, 413)
	_assert(_find_ev(_results(s), "waiting_for_handoff", cid).is_empty(), "D-052: no waiting_for_handoff before gantry + return end")
	_assert(int(s._active_commands[RTG_ID].get("waiting_since_ms", -1)) == 0, "D-052: waiting_since_ms still 0 at 41.3 s")
	_step(s, 1)
	var wait_ev = _find_ev(_results(s), "waiting_for_handoff", cid)
	_assert(not wait_ev.is_empty() and int(wait_ev["Sim/TimeMs"]) == t0 + 41400, "D-052: waiting_for_handoff starts at t0 + 41400 ms (got %s)" % wait_ev.get("Sim/TimeMs"))
	_assert(int(s._active_commands[RTG_ID].get("waiting_since_ms", 0)) == t0 + 41400, "D-052: waiting_since_ms == positioned_at_ms")
	_free_sim(s)


func _test_cancel_skip_failure_and_dummy_slot():
	# 1. Cancel restores prev_bay and parks spreader at lane 0.
	var s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	s._ches[RTG_ID]["prev_bay"] = {"block": "BLOCK01", "bay_label": "1"}
	s._ches[RTG_ID]["spreader_offset_m"] = 12.4
	s._ches[RTG_ID]["spreader_offset_known"] = true
	var cid = _send_rtg(s, "BLOCK01.19.4.01", "h-cancel")
	_step(s, 50)
	s._on_sparkplug_command("spBv1.0/G/DCMD/N/RTG01", "DCMD", "RTG01", {
		"Command/Id": "cccccccc-0000-4000-8000-000000000001",
		"Command/AssignmentId": "aaaaaaaa-0000-4000-8000-000000000099",
		"Command/CheId": RTG_ID,
		"Command/SessionId": s._session_id,
		"Command/SiteId": s._site_id,
		"Command/ConfigurationRevision": 0,
		"Command/ExpiresAtMs": 86400000,
		"Command/Type": "cancel",
		"Command/CancelCommandId": cid,
	})
	_ack_all(s)
	_assert(str(s._ches[RTG_ID].get("prev_bay", {}).get("bay_label", "")) == "1", "cancel restores prev_bay=1")
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("spreader_offset_m", -1.0)), 0.0), "cancel parks spreader_offset_m=0")
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("trolley_offset_m", -1.0)), 0.0), "cancel parks trolley_offset_m=0")

	# 2. Dummy/unreadable slot stores actual row 1 (4.0 m) and leaves prev_bay unchanged.
	_stage_tt_waiting(s, "h-dummy")
	_send_rtg(s, "", "h-dummy", {"Command/DestinationPositionId": 0, "Command/DestinationPositionCode": ""})
	_step(s, 500)
	_assert(not s._active_commands.has(RTG_ID), "dummy slot move finishes")
	_assert(str(s._ches[RTG_ID].get("prev_bay", {}).get("bay_label", "")) == "1", "dummy slot leaves prev_bay unchanged")
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("spreader_offset_m", -1.0)), 4.0), "dummy slot stores actual row 1 offset 4.0 m (got %s)" % s._ches[RTG_ID].get("spreader_offset_m"))
	_free_sim(s)


func _test_block_max_tier_s4():
	# Validation helper
	_assert(int(RtgLayout.parse_block_max_tier(false, null).value) == 3 and bool(RtgLayout.parse_block_max_tier(false, null).ok), "absent BlockMaxTier -> 3 ok")
	_assert(int(RtgLayout.parse_block_max_tier(true, 5).value) == 5 and bool(RtgLayout.parse_block_max_tier(true, 5).ok), "int 5 -> 5 ok")
	_assert(int(RtgLayout.parse_block_max_tier(true, 5.0).value) == 5 and bool(RtgLayout.parse_block_max_tier(true, 5.0).ok), "integral float 5.0 -> 5 ok")
	_assert(int(RtgLayout.parse_block_max_tier(true, null).value) == 3 and bool(RtgLayout.parse_block_max_tier(true, null).ok), "null BlockMaxTier -> 3 ok")
	for bad in [0, -2, 3.5, "abc", true]:
		var res = RtgLayout.parse_block_max_tier(true, bad)
		_assert(not bool(res.ok) and int(res.value) == 3, "invalid BlockMaxTier %s falls back to 3" % str(bad))

	# 6x5 row 6 tier 1 path with BlockMaxTier=5 = 62.8 s
	var path_6x5 = SpreaderModel.rtg_spreader_path_ms("realistic", 6, 1, 5)
	_assert(path_6x5 == 62800, "6x5 row 6 tier 1 path = 62800 ms (got %d)" % path_6x5)

	# End-to-end command carrying Command/BlockMaxTier = 5
	var s = _new_sim(42, "realistic", _grid_projection(36, 6, 5))
	_stage_tt_waiting(s, "h-tier5")
	var cid = _send_rtg(s, "BLOCK01.1.6.01", "h-tier5", {"Command/BlockMaxTier": 5})
	_step(s, 700)
	var res = _results(s)
	var pick = _find_ev(res, "handoff_completed", cid)
	var done = _find_ev(res, "completed", cid)
	_assert(int(done["Sim/TimeMs"]) - int(pick["Sim/TimeMs"]) == 62800, "S4 BlockMaxTier=5 end-to-end path = 62800 ms (got %d)" % (int(done["Sim/TimeMs"]) - int(pick["Sim/TimeMs"])))
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("hoist_height_m", 0.0)), 15.45), "5-tier idle hoist height = 15.45 m")
	_free_sim(s)


func _test_rtg_position_interpolation_along_block():
	var proj = _grid_projection(10, 4, 3)
	var s = _new_sim(42, "realistic", proj)
	var bay1_lon = BLOCK_LON
	var bay19_lon = BLOCK_LON + 9.0 * 0.000072
	var bay2_lon = BLOCK_LON + 0.5 * 0.000072

	# First move snaps immediately to bay 1 while preserving lateral offset.
	_stage_tt_waiting(s, "h-pos1")
	_send_rtg(s, "BLOCK01.1.1.01", "h-pos1")
	_step(s, 400)
	_assert(absf(float(s._ches[RTG_ID].latitude) - (BLOCK_LAT + LATERAL_OFFSET)) < 1e-6, "lateral offset preserved on bay 1")
	_assert(absf(float(s._ches[RTG_ID].longitude) - bay1_lon) < 1e-6, "snapped to bay 1 lon")

	# Second move to bay 19: interpolates during gantry (31.6 s) and arrives at bay 19.
	_stage_tt_waiting(s, "h-pos2")
	_send_rtg(s, "BLOCK01.19.1.01", "h-pos2")
	_step(s, 158) # ~halfway through 31.6 s gantry
	var mid_lon = float(s._ches[RTG_ID].longitude)
	_assert(mid_lon > bay1_lon + 0.0001 and mid_lon < bay19_lon - 0.0001, "mid-gantry lon interpolates between bay 1 and bay 19 (got %.6f)" % mid_lon)
	_assert(absf(float(s._ches[RTG_ID].latitude) - (BLOCK_LAT + LATERAL_OFFSET)) < 1e-6, "lateral offset preserved mid-gantry")
	_step(s, 600)
	_assert(absf(float(s._ches[RTG_ID].longitude) - bay19_lon) < 1e-6, "arrived at bay 19 lon")

	# Even 40 ft bay 2: midpoint between bay 1 and bay 3.
	var even_pos = RtgLayout.bay_target_lat_lon(s._rtg_layout, "BLOCK01", "2", BLOCK_LAT + LATERAL_OFFSET, BLOCK_LON)
	_assert(not even_pos.is_empty() and absf(float(even_pos.longitude) - bay2_lon) < 1e-6, "even 40 ft bay 2 uses midpoint lon (got %s)" % even_pos)
	_free_sim(s)


func _test_layout_bounds_margins_and_lift_speed():
	# 4x3 layout: RtgPositioningS=42 (31.6 + 9.8 = 41.4 -> 42), RtgHold=[24, 40] (23.5..39.5)
	var s43 = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	_assert(_birth_metric(s43, "Sim/Timing/RtgPositioningS") == 42, "4x3 RtgPositioningS=42 (got %s)" % _birth_metric(s43, "Sim/Timing/RtgPositioningS"))
	_assert(_birth_metric(s43, "Sim/Timing/RtgHoldMinS") == 24 and _birth_metric(s43, "Sim/Timing/RtgHoldMaxS") == 40, "4x3 RtgHold=[24, 40] (got [%s, %s])" % [_birth_metric(s43, "Sim/Timing/RtgHoldMinS"), _birth_metric(s43, "Sim/Timing/RtgHoldMaxS")])
	_assert(s43.timing_margin_violations().is_empty(), "4x3 realistic margins hold")
	_free_sim(s43)

	# 6x5 layout: RtgPositioningS=123 (108.4 + 14.3 = 122.7 -> 123), RtgHold=[33, 63]
	var s65 = _new_sim(42, "realistic", _grid_projection(36, 6, 5))
	_assert(_birth_metric(s65, "Sim/Timing/RtgPositioningS") == 123, "6x5 RtgPositioningS=123 (got %s)" % _birth_metric(s65, "Sim/Timing/RtgPositioningS"))
	_assert(_birth_metric(s65, "Sim/Timing/RtgHoldMinS") == 33 and _birth_metric(s65, "Sim/Timing/RtgHoldMaxS") == 63, "6x5 RtgHold=[33, 63] (got [%s, %s])" % [_birth_metric(s65, "Sim/Timing/RtgHoldMinS"), _birth_metric(s65, "Sim/Timing/RtgHoldMaxS")])
	_assert(s65.timing_margin_violations().size() == 2, "6x5 realistic flags W1 and W3 margin warnings against 300 s no-show (got %s)" % [s65.timing_margin_violations()])
	_free_sim(s65)

	# Missing layout fallback: 140 / [24, 70]
	var s_none = _new_sim(42, "realistic")
	_assert(_birth_metric(s_none, "Sim/Timing/RtgPositioningS") == 140, "missing-layout RtgPositioningS=140")
	_assert(_birth_metric(s_none, "Sim/Timing/RtgHoldMinS") == 24 and _birth_metric(s_none, "Sim/Timing/RtgHoldMaxS") == 70, "missing-layout RtgHold=[24, 70]")
	_free_sim(s_none)

	# Configured slower lift speed (33 m/min = 0.55 m/s, half default) raises RtgHoldMaxS
	var s_slow = _new_sim(42, "realistic", _grid_projection(10, 4, 3), 33.0, 33.0)
	_assert(int(_birth_metric(s_slow, "Sim/Timing/RtgHoldMaxS")) > 55, "half lift speed increases 4x3 RtgHoldMaxS (got %s)" % _birth_metric(s_slow, "Sim/Timing/RtgHoldMaxS"))
	_free_sim(s_slow)

	# Fast profile bounds: 1 / [2, 3]
	var s_fast = _new_sim(42, "fast", _grid_projection(10, 4, 3))
	_assert(_birth_metric(s_fast, "Sim/Timing/RtgPositioningS") == 1, "fast RtgPositioningS=1")
	_assert(_birth_metric(s_fast, "Sim/Timing/RtgHoldMinS") == 2 and _birth_metric(s_fast, "Sim/Timing/RtgHoldMaxS") == 2, "fast 4x3 RtgHold=[2, 2] (got [%s, %s])" % [_birth_metric(s_fast, "Sim/Timing/RtgHoldMinS"), _birth_metric(s_fast, "Sim/Timing/RtgHoldMaxS")])
	_free_sim(s_fast)


func _test_rtg_hold_env_overrides_ignored():
	for k in ["SIMULATOR_RTG_HOLD_WAIT_MIN_S", "SIMULATOR_RTG_HOLD_WAIT_MAX_S", "SIMULATOR_RTG_WAIT_MIN_S", "SIMULATOR_RTG_WAIT_MAX_S", "SIMULATOR_TIMING_PROFILE"]:
		OS.set_environment(k, "")
	var s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	OS.set_environment("SIMULATOR_TIMING_PROFILE", "realistic")
	OS.set_environment("SIMULATOR_RTG_HOLD_WAIT_MIN_S", "99")
	OS.set_environment("SIMULATOR_RTG_HOLD_WAIT_MAX_S", "120")
	s._configure_timing()
	_assert(s._rtg_wait_s.hold == [24, 40], "RTG hold env overrides ignored; bounds stay [24, 40] (got %s)" % [s._rtg_wait_s.hold])
	for k in ["SIMULATOR_RTG_HOLD_WAIT_MIN_S", "SIMULATOR_RTG_HOLD_WAIT_MAX_S", "SIMULATOR_TIMING_PROFILE"]:
		OS.set_environment(k, "")
	_free_sim(s)


func _canon(v) -> String:
	if v is Dictionary:
		var keys: Array = v.keys()
		keys.sort()
		var parts: PackedStringArray = []
		for k in keys:
			parts.append(JSON.stringify(str(k)) + ":" + _canon(v[k]))
		return "{" + ",".join(parts) + "}"
	if v is Array:
		var parts: PackedStringArray = []
		for item in v:
			parts.append(_canon(item))
		return "[" + ",".join(parts) + "]"
	if v is float:
		return String.num(snappedf(v, 0.000001), 6)
	return JSON.stringify(v)


func _state_sig(s: HeadlessSimulator) -> String:
	var p = JSON.parse_string(s._runtime_state_json())
	return _canon({"a": p.active_commands, "c": p.ches, "t": p.sim_time_ms, "o": p.command_outcomes})


func _test_determinism_and_checkpoint_restores():
	var proj = _grid_projection(10, 4, 3)
	# Checkpoints at: mid-gantry (100), mid-empty-return (350), mid-landing (480), mid-hoist_up_clear (780), idle-with-offset (820)
	for save_tick in [100, 350, 480, 780, 820]:
		var a = _new_sim(77, "realistic", proj)
		a._ches[RTG_ID]["prev_bay"] = {"block": "BLOCK01", "bay_label": "1"}
		a._ches[RTG_ID]["spreader_offset_m"] = 12.4
		a._ches[RTG_ID]["spreader_offset_known"] = true
		_stage_tt_waiting(a, "h-ckpt-%d" % save_tick)
		_send_rtg(a, "BLOCK01.19.4.01", "h-ckpt-%d" % save_tick)

		_step(a, save_tick)
		var saved = a._runtime_state_json()

		var b = _new_sim(77, "realistic", proj)
		b._active_commands.clear()
		b._persisted_runtime_state = JSON.parse_string(saved)
		b._restore_runtime_state()
		_assert(_state_sig(a) == _state_sig(b), "state identical right after restore at tick %d" % save_tick)

		var diverged := false
		for _i in range(900 - save_tick):
			_step(a, 1)
			_step(b, 1)
			if _state_sig(a) != _state_sig(b):
				diverged = true
				break
		_assert(not diverged, "checkpoint restore at tick %d replays identically to uninterrupted run" % save_tick)
		_free_sim(a)
		_free_sim(b)


func _prev_bay_label(s: HeadlessSimulator) -> String:
	return str(s._ches[RTG_ID].get("prev_bay", {}).get("bay_label", ""))


func _seed_prev(s: HeadlessSimulator):
	s._ches[RTG_ID]["prev_bay"] = {"block": "BLOCK01", "bay_label": "1"}
	s._ches[RTG_ID]["spreader_offset_m"] = 12.4
	s._ches[RTG_ID]["spreader_offset_known"] = true


## TL review n-1: drop skip, positioning skip and stall failure.
func _test_skip_and_stall_failure_restore_prev_bay():
	# 1. Drop skip (rtg_drop): prev_bay restored, spreader parked at the lane.
	var s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	_seed_prev(s)
	_stage_tt_waiting(s, "h-dropskip")
	var cid = _send_rtg(s, "BLOCK01.19.4.01", "h-dropskip")
	var picked := false
	for _i in range(1200):
		_step(s, 1)
		if not _find_ev(_results(s), "handoff_completed", cid).is_empty():
			picked = true
			break
	_assert(picked and s._active_commands.has(RTG_ID), "drop skip setup: RTG picked and is holding")
	_assert(_prev_bay_label(s) == "19", "drop skip setup: prev_bay is this move's bay 19 while the leg runs")
	if s._active_commands.has(RTG_ID):
		var cmd: Dictionary = s._active_commands[RTG_ID]
		cmd["skip_force_deposit"] = true
		cmd["wait_until_ms"] = s._clock.now_ms
		_step(s, 3)
	_assert(not s._active_commands.has(RTG_ID), "drop skip ends the RTG leg")
	_assert(not _find_ev(_results(s), "container_dropped", cid).is_empty(), "drop skip deposits the container")
	_assert(_prev_bay_label(s) == "1", "drop skip restores prev_bay=1 (got %s)" % _prev_bay_label(s))
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("spreader_offset_m", -1.0)), 0.0), "drop skip parks spreader_offset_m at the lane 0 (got %s)" % s._ches[RTG_ID].get("spreader_offset_m"))
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("trolley_offset_m", -1.0)), 0.0), "drop skip parks trolley_offset_m at the lane 0 (got %s)" % s._ches[RTG_ID].get("trolley_offset_m"))
	_free_sim(s)

	# 2. Positioning skip (W3 / stall rtg_positioning): positioning ends now and
	# the spreader is placed over the pick; the leg continues. When it ends,
	# prev_bay is restored; the trolley offset is the set-down row of this move.
	s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	_seed_prev(s)
	cid = _send_rtg(s, "BLOCK01.19.4.01", "h-posskip")
	_step(s, 50)
	_assert(s._active_commands.has(RTG_ID) and str(s._active_commands[RTG_ID].get("work_state", "")) == RtgStack.GANTRY_TO_BAY, "positioning skip setup: RTG positioning")
	_assert(_prev_bay_label(s) == "19", "positioning skip setup: prev_bay is bay 19")
	if s._active_commands.has(RTG_ID):
		s._end_rtg_positioning_for_skip(s._active_commands[RTG_ID])
		_step(s, 2)
	_assert(s._active_commands.has(RTG_ID) and str(s._active_commands[RTG_ID].get("work_state", "")) != RtgStack.GANTRY_TO_BAY, "positioning skip ends positioning (state %s)" % s._active_commands.get(RTG_ID, {}).get("work_state", ""))
	_stage_tt_waiting(s, "h-posskip")
	for _i in range(1200):
		_step(s, 1)
		if not s._active_commands.has(RTG_ID):
			break
	_assert(not s._active_commands.has(RTG_ID), "positioning skip: the leg completes after the TT arrives")
	_assert(not _find_ev(_results(s), "completed", cid).is_empty(), "positioning skip: completed published")
	_assert(_prev_bay_label(s) == "1", "positioning skip restores prev_bay=1 at the leg end (got %s)" % _prev_bay_label(s))
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("spreader_offset_m", -1.0)), 12.4), "positioning skip: leg ends normally, set-down row 4 offset 12.4 m kept (got %s)" % s._ches[RTG_ID].get("spreader_offset_m"))
	_free_sim(s)

	# 3. Stall failure (_fail_stalled_leg): prev_bay restored, parked at the lane.
	s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	_seed_prev(s)
	cid = _send_rtg(s, "BLOCK01.19.4.01", "h-stallfail")
	_step(s, 50)
	_assert(s._active_commands.has(RTG_ID) and _prev_bay_label(s) == "19", "stall failure setup: RTG leg active, prev_bay bay 19")
	if s._active_commands.has(RTG_ID):
		s._fail_stalled_leg(RTG_ID, s._active_commands[RTG_ID])
	_assert(not s._active_commands.has(RTG_ID), "stall failure ends the RTG leg")
	_assert(_prev_bay_label(s) == "1", "stall failure restores prev_bay=1 (got %s)" % _prev_bay_label(s))
	_assert(is_equal_approx(float(s._ches[RTG_ID].get("spreader_offset_m", -1.0)), 0.0), "stall failure parks spreader_offset_m at the lane 0 (got %s)" % s._ches[RTG_ID].get("spreader_offset_m"))
	_assert(bool(s._ches[RTG_ID].get("spreader_offset_known", false)), "stall failure: lane offset is known")
	_free_sim(s)


func _has_rtg_margin(violations: Array) -> bool:
	for v in violations:
		if str(v).contains("W1") or str(v).contains("W3"):
			return true
	return false


func _bootstrap_doc(s: HeadlessSimulator, projection: Dictionary) -> Dictionary:
	return {
		"session": {
			"id": s._session_id, "site_id": s._site_id,
			"configuration_revision": 0, "configuration_checksum": "",
			"sparkplug_group_id": "G", "sparkplug_node_id": "N",
		},
		"projection": projection,
	}


## TL review n-3: the pre-bootstrap margin check skips the RTG checks; after
## bootstrap (also on checkpoint restore) the RTG checks use the real layout,
## and the missing-layout bounds only when there is no layout.
func _test_margin_check_waits_for_layout():
	var saved_profile = OS.get_environment("SIMULATOR_TIMING_PROFILE")
	OS.set_environment("SIMULATOR_TIMING_PROFILE", "realistic")
	for with_layout in [true, false]:
		var label = "4x3 layout" if with_layout else "no layout"
		var s = HeadlessSimulator.new()
		s._session_id = "11111111-2222-4333-8444-555555555555"
		s._site_id = "site-test"
		s._mqtt._manager = FakeMqttManager.new()
		s._mqtt._connected = true
		s._mqtt_connected = true
		s._configure_simulation()
		_assert(s._timing_profile == "realistic", "%s: realistic profile configured" % label)
		var pre = s.timing_margin_violations()
		_assert(not _has_rtg_margin(pre), "%s: pre-bootstrap check logs no RTG W1/W3 margin warning (got %s)" % [label, pre])
		# Non-RTG checks still run before bootstrap.
		s.configure_qc_no_show_timeout("1")
		var pre_w2 = s.timing_margin_violations()
		_assert(pre_w2.size() == 1 and str(pre_w2[0]).contains("W2"), "%s: pre-bootstrap check still reports a W2 margin break (got %s)" % [label, pre_w2])
		s.configure_qc_no_show_timeout("300")
		var proj: Dictionary = _grid_projection(10, 4, 3) if with_layout else {}
		s._on_bootstrap_loaded(true, _bootstrap_doc(s, proj), "")
		_assert(s._configuration_loaded, "%s: bootstrap loaded" % label)
		var post = s.timing_margin_violations()
		if with_layout:
			_assert(post.is_empty(), "4x3 layout: realistic start logs no margin warning after bootstrap (got %s)" % [post])
			_assert(s._rtg_positioning_s == 42, "4x3 layout: bounds from the layout (got %s)" % s._rtg_positioning_s)
		else:
			_assert(_has_rtg_margin(post), "no layout: missing-layout RTG margin warning still logged after bootstrap (got %s)" % [post])
		_free_sim(s)

	# Checkpoint restore: a restart with a saved checkpoint of the same session
	# goes through the same post-restore check with the layout known.
	var a = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	_seed_prev(a)
	_send_rtg(a, "BLOCK01.19.4.01", "h-restore-margin")
	_step(a, 20)
	var saved = JSON.parse_string(a._runtime_state_json())
	_free_sim(a)
	var b = HeadlessSimulator.new()
	b._session_id = "11111111-2222-4333-8444-555555555555"
	b._site_id = "site-test"
	b._mqtt._manager = FakeMqttManager.new()
	b._mqtt._connected = true
	b._mqtt_connected = true
	b._configure_simulation()
	b._persisted_runtime_state = saved
	b._on_bootstrap_loaded(true, _bootstrap_doc(b, _grid_projection(10, 4, 3)), "")
	_assert(b._configuration_loaded and b._rtg_layout_known, "checkpoint restore: layout known after bootstrap")
	_assert(b.timing_margin_violations().is_empty(), "checkpoint restore: 4x3 layout logs no RTG margin warning (got %s)" % [b.timing_margin_violations()])
	_free_sim(b)
	OS.set_environment("SIMULATOR_TIMING_PROFILE", saved_profile)


# D-152: RTG lift speeds published in bootstrap equipment.types reach the RTG leg.
func _snapshot_rtg_run(profile: String, speeds: Dictionary) -> Dictionary:
	var projection = _grid_projection(10, 4, 3)
	var rtg_type := {"id": 30, "equipment_type": "RTG"}
	rtg_type.merge(speeds)
	projection["equipment"] = {
		"types": [rtg_type, {"id": 20, "equipment_type": "TT"}],
		"ches": [
			{"id": RTG_ID, "name": "RTG01", "equipment_type_id": 30, "block_code": "BLOCK01", "powered_on": true, "latitude": BLOCK_LAT, "longitude": BLOCK_LON},
			{"id": TT_ID, "name": "TT01", "equipment_type_id": 20, "powered_on": true, "latitude": BLOCK_LAT, "longitude": BLOCK_LON},
		],
	}
	var s = _new_sim(42, profile)
	s._load_equipment({"projection": JSON.parse_string(JSON.stringify(projection)), "equipment_state": [{"tos_che_id": RTG_ID, "block_code": "BLOCK01"}]})
	s._recompute_rtg_timing_bounds()
	var handoff := "55555555-5555-4555-8555-555555555555"
	_stage_tt_waiting(s, handoff, 502)
	_send_rtg(s, "BLOCK01.1.1.01", handoff, {"Command/ContainerVisitId": 502, "Command/ContainerNumber": "MSCU1000002"})
	var initial: Dictionary = (s._active_commands.get(RTG_ID, {}).get("spreader", {}) as Dictionary).duplicate(true)
	var completed := -1
	var elapsed := 0
	for i in range(3000):
		if not s._active_commands.has(RTG_ID):
			break
		_step(s)
		elapsed = (i + 1) * 100
	if not _find_ev(_results(s), "completed").is_empty():
		completed = elapsed
	var out := {
		"initial": initial, "completed": completed,
		"min": _birth_metric(s, "Sim/Timing/RtgHoldMinS"),
		"max": _birth_metric(s, "Sim/Timing/RtgHoldMaxS"),
	}
	_free_sim(s)
	return out


func _test_rtg_lift_speeds_from_snapshot():
	var e := "lifting_speed_empty_m_per_min"
	var l := "lifting_speed_full_load_m_per_min"
	for profile in ["realistic", "fast"]:
		var missing = _snapshot_rtg_run(profile, {})
		var zero = _snapshot_rtg_run(profile, {e: 0.0, l: 0.0})
		var configured = _snapshot_rtg_run(profile, {e: 33.0, l: 22.0})
		_assert(int(missing.completed) > 0, "%s RTG snapshot: defaults complete (%s)" % [profile, str(missing.completed)])
		_assert(zero == missing, "%s RTG snapshot: 0.0 equals missing keys (%s / %s)" % [profile, str(zero.completed), str(missing.completed)])
		if profile == "realistic":
			_assert(int(configured.completed) > int(missing.completed), "realistic RTG snapshot: configured slower lift lengthens the cycle (%s > %s)" % [str(configured.completed), str(missing.completed)])
			_assert(int(configured.max) > int(missing.max), "realistic RTG snapshot: configured lift raises the bound")
		else:
			_assert(configured == missing, "fast RTG snapshot ignores configured lift speeds")


func _rtg_lift_run(empty, laden) -> Dictionary:
	var s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	s._ches[RTG_ID]["equipment_type_details"] = {
		"lifting_speed_empty_m_per_min": empty,
		"lifting_speed_full_load_m_per_min": laden,
	}
	s._recompute_rtg_timing_bounds()
	var birth: Array = []
	for m in s.node_birth_metrics():
		if str(m.name).begins_with("Sim/Timing/"):
			birth.append([str(m.name), m.value])
	_send_rtg(s, "BLOCK01.19.4.01", "h-invalid-lift")
	var command: Dictionary = s._active_commands.get(RTG_ID, {})
	_assert(not command.is_empty(), "RTG accepts a command with lift speeds %s, %s" % [str(empty), str(laden)])
	var out := {
		"birth": birth,
		"spreader": JSON.stringify(command.get("spreader", {})),
		"laden": str(command.get("spreader_lift_laden_m_per_min", "")),
	}
	_free_sim(s)
	return out


func _test_rtg_invalid_lift_speeds():
	var defaults = _rtg_lift_run(0.0, 0.0)
	var slow = _rtg_lift_run(10.0, 8.0)
	_assert(defaults != slow, "configured RTG lift speeds differ from defaults")
	var slow_empty = _rtg_lift_run(10.0, 0.0)
	var slow_laden = _rtg_lift_run(0.0, 8.0)
	for bad in [-5.0, -1, INF, -INF, NAN]:
		_assert(_rtg_lift_run(bad, bad) == defaults, "RTG lift speeds %s use defaults" % str(bad))
		_assert(_rtg_lift_run(bad, 8.0) == slow_laden, "RTG empty lift speed %s uses default; laden override kept" % str(bad))
		_assert(_rtg_lift_run(10.0, bad) == slow_empty, "RTG laden lift speed %s uses default; empty override kept" % str(bad))


func _test_215_deferred_nits():
	# n-1: Command/BlockMaxTier accepts only integral numbers >= 1.
	for bad in ["5", " 5 ", "1", "", "5.0", false, INF, -INF, NAN, [], {}]:
		var res = RtgLayout.parse_block_max_tier(true, bad)
		_assert(not bool(res.ok) and int(res.value) == 3 and not bool(res.absent), "#215 n-1: invalid BlockMaxTier %s falls back to 3" % str(bad))
	for good in [1, 3, 5]:
		var res = RtgLayout.parse_block_max_tier(true, good)
		_assert(bool(res.ok) and int(res.value) == good, "#215 n-1: BlockMaxTier %d accepted" % good)

	var s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
	_send_rtg(s, "BLOCK01.1.1.05", "h-215-drop", {"Command/BlockMaxTier": "5"})
	_assert(s._active_commands.has(RTG_ID), "#215 n-1: RTG accepts the command with a warning")
	_assert(int(s._active_commands.get(RTG_ID, {}).get("block_max_tier", 0)) == 3, "#215 n-1: numeric string BlockMaxTier uses default 3 on a command")
	_free_sim(s)

	# n-2 (M05, M06): a drop above the block maximum sets h_clear 1 m above it.
	for c in [
		["BLOCK01.1.1.05", 3, 13.95],
		["BLOCK01-01-01-5", 3, 13.95],
		["BLOCK01.1.1.02", 3, 8.77],
	]:
		s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
		_stage_tt_waiting(s, "h-215-high")
		_send_rtg(s, c[0], "h-215-high", {"Command/BlockMaxTier": c[1]})
		var cmd: Dictionary = s._active_commands.get(RTG_ID, {})
		_assert(not cmd.is_empty(), "#215 n-2: command for %s accepted" % c[0])
		var expected_clear = float(c[2])
		_assert(is_equal_approx(float(cmd.get("empty_return_h_top", 0.0)), expected_clear + 1.5), "#215 n-2: %s empty return height (got %s)" % [c[0], str(cmd.get("empty_return_h_top"))])
		var high: Dictionary = {}
		for _i in range(1000):
			var sp: Dictionary = s._active_commands.get(RTG_ID, {}).get("spreader", {})
			if not sp.is_empty() and not bool(sp.get("empty_return_only", false)):
				high = sp
				break
			_step(s)
		_assert(is_equal_approx(float(high.get("h_clear", 0.0)), expected_clear), "#215 n-2: %s over block max %d -> h_clear %.2f (got %s)" % [c[0], int(c[1]), expected_clear, str(high.get("h_clear"))])
		_assert(is_equal_approx(float(high.get("h_top", 0.0)), expected_clear + 1.5), "#215 n-2: %s -> h_top %.2f" % [c[0], expected_clear + 1.5])
		_free_sim(s)

	# n-2 (M17): slow lift speeds make the arc, not the trolley, set traverse time.
	for c in [[6.0, 30000], [12.0, 15000]]:
		s = _new_sim(42, "realistic", _grid_projection(10, 4, 3), float(c[0]), float(c[0]))
		_stage_tt_waiting(s, "h-215-arc")
		_send_rtg(s, "BLOCK01.1.1.01", "h-215-arc")
		var found := false
		for _i in range(1000):
			var sp: Dictionary = s._active_commands.get(RTG_ID, {}).get("spreader", {})
			if not sp.is_empty() and not bool(sp.get("empty_return_only", false)):
				found = true
				var durations: Dictionary = sp.get("durations_ms", {})
				_assert(int(durations.get(SpreaderModel.PHASE_TRAVERSE, -1)) == int(c[1]), "#215 n-2: RTG arc traverse at %s m/min expected %d ms (got %s)" % [str(c[0]), int(c[1]), str(durations)])
				break
			_step(s)
		_assert(found, "#215 n-2: slow RTG picks up the container")
		_free_sim(s)
	var default_sp = SpreaderModel.new_rtg_state("realistic", 0, "BLOCK01.1.1.01")
	_assert(int(default_sp.get("durations_ms", {}).get(SpreaderModel.PHASE_TRAVERSE, -1)) == 3200, "#215 n-2: default RTG traverse is trolley-dominated")

	# n-2 (M14): a previous bay in another block does not produce gantry motion.
	for previous in ["BLOCK02", "BLOCK01"]:
		s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
		s._ches[RTG_ID]["prev_bay"] = {"block": previous, "bay_label": "1"}
		_send_rtg(s, "BLOCK01.19.1.01", "h-215-prev")
		var cmd: Dictionary = s._active_commands.get(RTG_ID, {})
		_assert(not cmd.is_empty(), "#215 n-2: command after previous bay in %s accepted" % previous)
		var gantry = int(cmd.get("gantry_end_ms", -1)) - int(cmd.get("gantry_start_ms", 0))
		var expected = 0 if previous == "BLOCK02" else 31600
		_assert(gantry == expected, "#215 n-2: previous bay %s.1 -> BLOCK01.19 gantry %d ms, expected %d" % [previous, gantry, expected])
		_assert(s._ches[RTG_ID].get("prev_bay", {}) == {"block": "BLOCK01", "bay_label": "19"}, "#215 n-2: new bay recorded")
		_free_sim(s)

	# n-2 (M15): before bootstrap, a short stall timeout ignores RTG terms.
	var saved_profile = OS.get_environment("SIMULATOR_TIMING_PROFILE")
	OS.set_environment("SIMULATOR_TIMING_PROFILE", "realistic")
	s = HeadlessSimulator.new()
	s._session_id = "11111111-2222-4333-8444-555555555555"
	s._site_id = "site-test"
	s._mqtt._manager = FakeMqttManager.new()
	s._mqtt._connected = true
	s._mqtt_connected = true
	s._configure_simulation()
	OS.set_environment("SIMULATOR_TIMING_PROFILE", saved_profile)
	s._qc_wait_s.hold = [10, 60]
	s._rtg_wait_s.hold = [24, 70]
	s._rtg_positioning_s = 140
	s._default_speed_mps = 10.0
	s._leg_stall_timeout_s = 200
	_assert(not s._rtg_layout_known, "#215 n-2: layout unknown before bootstrap")
	var pre = _stall_violations(s.timing_margin_violations())
	_assert(pre.is_empty(), "#215 n-2: 200 s stall timeout covers the 60 s phase before bootstrap (got %s)" % str(pre))
	s._leg_stall_timeout_s = 60
	pre = _stall_violations(s.timing_margin_violations())
	_assert(pre == ["LegStallTimeoutS=60 s < 2 x longest motion/work phase (60 s)"], "#215 n-2: pre-bootstrap stall phase excludes RTG terms (got %s)" % str(pre))
	s._on_bootstrap_loaded(true, _bootstrap_doc(s, _grid_projection(10, 4, 3)), "")
	_assert(s._rtg_layout_known, "#215 n-2: layout known after bootstrap")
	s._qc_wait_s.hold = [10, 60]
	s._rtg_wait_s.hold = [24, 70]
	s._rtg_positioning_s = 140
	s._default_speed_mps = 10.0
	s._leg_stall_timeout_s = 200
	var post = _stall_violations(s.timing_margin_violations())
	_assert(post == ["LegStallTimeoutS=200 s < 2 x longest motion/work phase (140 s)"], "#215 n-2: post-bootstrap stall phase includes RTG terms (got %s)" % str(post))
	_free_sim(s)

	# n-2 (M18) and n-3: slot parser agrees with OES.
	for code in ["BLOCK01.1.1.1.1", "BLOCK01-01-01-1-1", "BLOCK01.1.1.1."]:
		_assert(RtgLayout.parse_yard_slot_code(code).is_empty(), "#215 n-2: more than four parts rejected: " + code)
	for code in ["1.5.1.01", "1BLOCK.5.1.01", "1-05-01-1", "1BLOCK-05-01-1", "_BLOCK.5.1.01", "BLOCK_01.5.1.01"]:
		_assert(RtgLayout.parse_yard_slot_code(code).is_empty(), "#215 n-3: invalid block rejected: " + code)
	for code in ["BLOCK01.5.1.01", "BLOCK01-05-01-1", "b2.5.1.01", "A.5.1.01"]:
		var parsed = RtgLayout.parse_yard_slot_code(code)
		_assert(not parsed.is_empty() and int(parsed.get("row", 0)) == 1 and int(parsed.get("tier", 0)) == 1, "#215 n-3: letter-leading block accepted: " + code)

	for code in ["1.5.1.01", "1-05-01-1"]:
		s = _new_sim(42, "realistic", _grid_projection(10, 4, 3))
		_seed_prev(s)
		var cid = _send_rtg(s, code, "h-215-digit")
		var failed = _find_ev(_results(s), "failed", cid)
		_assert(not s._active_commands.has(RTG_ID), "#215 n-3: RTG refuses %s" % code)
		_assert(str(failed).contains("rtg_block_unknown"), "#215 n-3: refusal of %s is rtg_block_unknown (got %s)" % [code, str(_results(s))])
		_assert(s._ches[RTG_ID].get("prev_bay", {}) == {"block": "BLOCK01", "bay_label": "1"}, "#215 n-3: refused command keeps the previous bay")
		_free_sim(s)


func _stall_violations(violations: Array) -> Array:
	var out: Array = []
	for v in violations:
		if str(v).begins_with("LegStallTimeoutS="):
			out.append(str(v))
	return out
