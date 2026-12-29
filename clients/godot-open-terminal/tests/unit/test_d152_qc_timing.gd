extends SceneTree

## D-152 T-QC / S6: position-based QC discharge to the dispatched vessel slot.

const HeadlessSimulator = preload("res://source/headless/HeadlessSimulator.gd")
const RtgLayout = preload("res://source/headless/RtgLayout.gd")
const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")
const QC_ID := 1
const TT_ID := 2
const HANDOFF := "55555555-5555-4555-8555-555555555555"
const LAT := 41.35
const LON := 2.17

# pick, trolley, below deck, obstacle, realistic completed, realistic deposit, fast completed
const MOVES := [
	[16.59, 23.35, false, 16.59, 47.4, 40.3, 2.1],
	[18.1, 45.0, false, 18.1, 70.3, 62.5, 2.6],
	[16.59, 70.85, false, 32.13, 128.5, 114.6, 3.7],
	[11.99, 25.85, true, 14.0, 59.7, 53.7, 2.4],
	[-13.91, 68.35, true, 14.0, 131.6, 125.6, 3.6],
]


class FakeMqttManager extends Node:
	var calls: Array = []
	var _next_packet_id := 0
	func is_broker_connected(): return true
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
		calls.append(["RESULT", device, metrics, _next_packet_id])
		return true
	func publish_device_death(device: String):
		return true
	func set_node_birth_metrics(_metrics: Array):
		pass
	func configure(_host, _port, _user, _password, _protocol, _group, _node, _client_id = ""):
		pass


var _failures := 0
var _cmd_seq := 1


func _initialize():
	_test_representative_moves()
	_test_geometry_and_fallback()
	_test_late_tt_and_lost_tt()
	_test_skips_and_cancel()
	_test_checkpoints()
	_test_lift_speeds_and_bounds()
	_test_unconfigured_snapshot_lift_speeds()
	_test_null_max_tier()
	_test_contract_pin()
	_test_bootstrap_recomputes_qc_bounds()
	_test_invalid_lift_speeds()
	_test_legacy_d142_resume()
	_test_arc_dominated_traverse()
	_test_legacy_deck_boundary()
	_test_unlock_counterpart_identity_and_latch()
	if _failures > 0:
		push_error("D-152 T-QC/S6 checks failed: %d failure(s)" % _failures)
		quit(1)
		return
	print("D-152 T-QC/S6 checks passed")
	quit(0)


func _assert(cond: bool, msg: String):
	if not cond:
		_failures += 1
		print("FAIL: %s" % msg)


func _near(a, b: float) -> bool:
	return a != null and absf(float(a) - b) < 0.001


func _sim(profile := "realistic") -> HeadlessSimulator:
	var s = HeadlessSimulator.new()
	s._session_id = "11111111-2222-4333-8444-555555555555"
	s._mqtt._manager = FakeMqttManager.new()
	s._mqtt._connected = true
	s._mqtt_connected = true
	s._ches = {}
	for id in [QC_ID, TT_ID]:
		s._ches[id] = {
			"id": id, "pk": id, "name": "QC01" if id == QC_ID else "TT01",
			"equipment_type_code": "QC" if id == QC_ID else "TT",
			"powered_on": true, "operational_status": "AVAILABLE", "is_available": true,
			"is_in_maintenance": false, "working": false, "is_dispatched": false,
			"latitude": LAT, "longitude": LON, "speed_mps": 0.0, "heading_deg": 0.0,
			"equipment_type_details": {},
		}
	s.configure_timing_profile(profile)
	return s


func _free(s: HeadlessSimulator):
	if s._mqtt._manager != null:
		s._mqtt._manager.free()
	s._mqtt.free()
	s._bootstrap.free()
	s.free()


func _send(s: HeadlessSimulator, che_id: int, extra: Dictionary) -> String:
	_cmd_seq += 1
	var cmd_id = "dddddddd-0000-4000-8000-%012d" % _cmd_seq
	var m := {
		"Command/Id": cmd_id, "Command/CheId": che_id, "Command/SessionId": s._session_id,
		"Command/SiteId": s._site_id, "Command/ExpiresAtMs": 86400000,
		"Command/AssignmentId": "aaaaaaaa-0000-4000-8000-%012d" % _cmd_seq,
		"Command/ConfigurationRevision": 0,
	}
	for k in extra:
		m[k] = extra[k]
	var device = "QC01" if che_id == QC_ID else "TT01"
	s._on_sparkplug_command("spBv1.0/G/DCMD/N/%s" % device, "DCMD", device, m)
	_ack(s)
	return cmd_id


func _qc(s: HeadlessSimulator, geometry: Dictionary = {}) -> String:
	var m := {
		"Command/Type": "qc_discharge", "Command/OrderId": 41, "Command/LegId": 4101,
		"Command/ContainerVisitId": 101, "Command/HandoffId": HANDOFF,
		"Command/CounterpartCheId": TT_ID, "Command/DestinationInventoryPositionId": 112,
		"Command/MoveKind": "discharge",
	}
	for k in geometry:
		m[k] = geometry[k]
	return _send(s, QC_ID, m)


func _tt(s: HeadlessSimulator, ready := true, extra: Dictionary = {}) -> String:
	var m := {
		"Command/Type": "execute_order_leg", "Command/OrderId": 41, "Command/LegId": 4102,
		"Command/ContainerVisitId": 101, "Command/HandoffId": HANDOFF, "Command/CounterpartCheId": QC_ID,
		"Command/SourcePositionId": 112, "Command/SourceLatitude": LAT, "Command/SourceLongitude": LON,
		"Command/DestinationLatitude": LAT + 0.01, "Command/DestinationLongitude": LON,
		"Command/DestinationInventoryPositionId": 900,
	}
	for k in extra:
		m[k] = extra[k]
	var id = _send(s, TT_ID, m)
	if not ready and s._active_commands.has(TT_ID):
		s._ches[TT_ID]["latitude"] = LAT - 0.0036
	return id


func _ack(s: HeadlessSimulator):
	for item in s._result_outbox.duplicate():
		if not bool(item.get("acked", false)) and int(item.get("packet_id", 0)) > 0:
			s._on_result_acknowledged(int(item.packet_id))


func _step(s: HeadlessSimulator, n := 1):
	for _i in range(n):
		s._clock.step()
		s._simulation_step(s._clock.step_seconds())
		_ack(s)


func _res(s: HeadlessSimulator, device := "QC01") -> Array:
	var out: Array = []
	for call in s._mqtt._manager.calls:
		if str(call[0]) == "RESULT" and str(call[1]) == device:
			var m := {}
			for metric in call[2]:
				m[str(metric.name)] = metric.value
			out.append(m)
	return out


func _names(s: HeadlessSimulator, device := "QC01") -> Array:
	var out: Array = []
	for m in _res(s, device):
		out.append(str(m.get("Command/Result/Event", "")))
	return out


func _find(s: HeadlessSimulator, event: String, device := "QC01") -> Dictionary:
	for m in _res(s, device):
		if str(m.get("Command/Result/Event", "")) == event:
			return m
	return {}


func _time(s: HeadlessSimulator, event: String) -> float:
	var m = _find(s, event)
	if m.is_empty():
		return -1.0
	return float(int(m["Sim/TimeMs"]) - int(_find(s, "started").get("Sim/TimeMs", 0))) / 1000.0


func _sp(s: HeadlessSimulator) -> Dictionary:
	return s._active_commands.get(QC_ID, {}).get("spreader", {})


func _phase(s: HeadlessSimulator) -> String:
	return str(_sp(s).get("phase", ""))


func _until_phase(s: HeadlessSimulator, phase: String):
	for _i in range(5000):
		if _phase(s) == phase:
			return
		_step(s)


func _finish(s: HeadlessSimulator, limit := 5000):
	for _i in range(limit):
		if not s._active_commands.has(QC_ID):
			return
		_step(s)


func _geo(pick: float, trolley: float, below: bool, obstacle: float) -> Dictionary:
	return {
		"Command/PickHeightM": pick, "Command/TrolleyOffsetM": trolley,
		"Command/BelowDeck": below, "Command/CoamingTopM": 14.0,
		"Command/NeighbourTopM": obstacle,
	}


func _metric(s: HeadlessSimulator, name: String):
	for m in s.node_birth_metrics():
		if str(m.name) == name:
			return m.value
	return null


func _test_representative_moves():
	for profile in ["realistic", "fast"]:
		for mv in MOVES:
			var s = _sim(profile)
			_tt(s, true)
			var id = _qc(s, _geo(mv[0], mv[1], mv[2], mv[3]))
			var reached_pick := false
			var landed := 0
			var checked_release := false
			for _i in range(5000):
				if not s._active_commands.has(QC_ID):
					break
				_step(s)
				if _phase(s) == "locking":
					reached_pick = _near(s._ches[QC_ID].get("hoist_height_m"), mv[0]) and _near(s._ches[QC_ID].get("trolley_offset_m"), mv[1])
				if _phase(s) == "hoist_down_source" and _near(_sp(s).get("hoist_height_m"), mv[0]):
					landed += 1
				if _phase(s) == "hoist_up_clear" and not checked_release:
					checked_release = true
					_assert(bool(s._ches[QC_ID].working) and bool(s._ches[QC_ID].is_dispatched) and not bool(s._ches[QC_ID].is_available), "QC stays busy during final clear")
					_assert(str(s._active_commands[TT_ID].get("tt_phase", "")) == "driving_to_destination", "TT released at unlock")
					_assert(not s._ches[QC_ID].has("spreader_return"), "final clear stays on the active command")
					if profile == "fast":
						_qc(s, _geo(mv[0], mv[1], mv[2], mv[3]))
						_assert(str(s._active_commands.get(QC_ID, {}).get("command_id", "")) == id, "next QC command refused during final clear")
			var done = _time(s, "completed")
			var dep = _time(s, "handoff_completed")
			print("QC measured %s pick %.2f trolley %.2f below %s: deposit %.1f s, completed %.1f s" % [profile, mv[0], mv[1], mv[2], dep, done])
			var label = "%s %s" % [profile, str(mv)]
			_assert(reached_pick, "QC reaches pick height and trolley offset: " + label)
			_assert(landed >= (19 if profile == "realistic" else 1), "QC stationary at pick during landing (%d): %s" % [landed, label])
			_assert(checked_release, "final clear seen: " + label)
			_assert(_near(done, mv[4] if profile == "realistic" else mv[6]), "completion time %.1f: %s" % [done, label])
			if profile == "realistic":
				_assert(_near(dep, mv[5]), "deposit time %.1f: %s" % [dep, label])
			_assert(_near(s._ches[QC_ID].get("hoist_height_m"), float(mv[3]) + 3.5), "parks at move h_top: " + label)
			_assert(not bool(s._ches[QC_ID].working), "QC idle after completion")
			_assert(_near(s._ches[QC_ID].latitude, LAT) and _near(s._ches[QC_ID].longitude, LON), "QC coordinates unchanged")
			_assert(_find(s, "started").get("Command/Result/QcGeometryFallback") == null, "real geometry reports no fallback")
			_assert(_names(s, "TT01").count("handoff_completed") == 1, "TT receives once")
			_free(s)


func _expect_geometry(s: HeadlessSimulator, pick: float, trolley: float, below: bool, clear: float, fallback, label: String):
	var sp = _sp(s)
	_assert(not sp.is_empty(), label + ": QC command accepted")
	_assert(_near(sp.get("pick_height_m"), pick) and _near(sp.get("source_offset_m"), trolley), "%s: pick/trolley %s/%s" % [label, str(sp.get("pick_height_m")), str(sp.get("source_offset_m"))])
	_assert(sp.get("below_deck") == below, label + ": below_deck " + str(sp.get("below_deck")))
	_assert(_near(sp.get("h_clear"), clear) and _near(sp.get("h_top"), clear + 2.0), "%s: h_clear %s expected %.2f" % [label, str(sp.get("h_clear")), clear])
	var got = _find(s, "started").get("Command/Result/QcGeometryFallback")
	_assert(got == fallback, "%s: fallback %s expected %s" % [label, str(got), str(fallback)])
	for m in _res(s):
		if str(m.get("Command/Result/Event")) != "started":
			_assert(not m.has("Command/Result/QcGeometryFallback"), label + ": fallback only on started")


func _case(geometry: Dictionary, pick: float, trolley: float, below: bool, clear: float, fallback, label: String):
	var s = _sim("fast")
	_qc(s, geometry)
	_expect_geometry(s, pick, trolley, below, clear, fallback, label)
	_free(s)


func _test_geometry_and_fallback():
	# Explicit BelowDeck overrides the legacy height inference in both directions.
	_case(_geo(15.0, 30.0, false, 15.0), 15.0, 30.0, false, 16.5, null, "deck below 16 m")
	_case(_geo(17.0, 30.0, true, 14.0), 17.0, 30.0, true, 18.5, null, "hold above 16 m")
	var g = _geo(16.59, 40.85, false, 32.13)
	_case(g, 16.59, 40.85, false, 33.63, null, "neighbour clearance")
	g = _geo(1.0, 0, true, 2.0)
	g["Command/CoamingTopM"] = 2.0
	_case(g, 1.0, 0.0, true, 5.6, null, "chassis is the highest obstacle; integer and zero offset")
	g = _geo(10.0, 30.0, true, 3.0)
	g["Command/CoamingTopM"] = 20.0
	_case(g, 10.0, 30.0, true, 21.5, null, "coaming clearance")
	_case({"Command/PickHeightM": 18.1, "Command/TrolleyOffsetM": 45.0, "Command/QcGeometryFallback": "side_alongside_unknown,fender_gap_unknown"}, 18.1, 45.0, false, 19.6, "side_alongside_unknown,fender_gap_unknown", "OES fallback")
	_case({}, 18.1, 45.0, false, 19.6, "vessel_slot_missing", "legacy empty")
	_case({"Command/PickHeightM": 26.0}, 26.0, 45.0, false, 27.5, "vessel_slot_missing", "legacy pick only")
	_case({"Command/TrolleyOffsetM": 30.0}, 18.1, 30.0, false, 19.6, "vessel_slot_missing", "legacy trolley only")
	_case({"Command/PickHeightM": 10.0, "Command/TrolleyOffsetM": 30.0}, 10.0, 30.0, true, 17.5, null, "legacy below deck")
	_case({"Command/PickHeightM": 17.0, "Command/TrolleyOffsetM": 30.0}, 17.0, 30.0, false, 19.6, null, "legacy deck")

	var invalid: Array = []
	for key in ["Command/PickHeightM", "Command/TrolleyOffsetM", "Command/CoamingTopM", "Command/NeighbourTopM"]:
		for bad in [null, true, "12.5", NAN, INF, -INF]:
			var b = _geo(16.59, 40.85, false, 32.13)
			b[key] = bad
			invalid.append(b)
	for key in ["Command/PickHeightM", "Command/TrolleyOffsetM", "Command/BelowDeck", "Command/CoamingTopM", "Command/NeighbourTopM"]:
		var b = _geo(16.59, 40.85, false, 32.13)
		b.erase(key)
		invalid.append(b)
	for bad in [null, 0, 1, "false"]:
		var b = _geo(16.59, 40.85, false, 32.13)
		b["Command/BelowDeck"] = bad
		invalid.append(b)
	invalid.append(_geo(16.59, -1.0, false, 32.13))
	var mixed = _geo(16.59, 40.85, false, 32.13)
	mixed["Command/QcGeometryFallback"] = "vessel_profile_missing"
	invalid.append(mixed)
	for bad in [null, "", 3, false]:
		invalid.append({"Command/PickHeightM": 18.1, "Command/TrolleyOffsetM": 45.0, "Command/QcGeometryFallback": bad})
	invalid.append({"Command/QcGeometryFallback": "vessel_profile_missing"})
	invalid.append({"Command/PickHeightM": null})
	invalid.append({"Command/TrolleyOffsetM": -2.0})
	for b in invalid:
		_case(b, 18.1, 45.0, false, 19.6, "invalid_command_metrics", "invalid " + str(b))

	# Geometry metrics are ignored on every other command type.
	var s = _sim("fast")
	_tt(s, true, {"Command/PickHeightM": "bad", "Command/BelowDeck": 3})
	_assert(s._active_commands.has(TT_ID) and not s._active_commands[TT_ID].has("qc_geometry"), "TT ignores QC geometry metrics")
	var id = _qc(s, {})
	var before = _res(s).size()
	s._on_sparkplug_command("spBv1.0/G/DCMD/N/QC01", "DCMD", "QC01", {"Command/Id": id, "Command/CheId": QC_ID})
	_ack(s)
	var after = _res(s)
	_assert(after.size() > before and str(after[-1].get("Command/Result/QcGeometryFallback", "")) == "vessel_slot_missing", "replayed started result repeats the fallback code")
	_free(s)


func _late(profile := "realistic", geometry: Dictionary = {}) -> HeadlessSimulator:
	var s = _sim(profile)
	_tt(s, false)
	_qc(s, geometry)
	for _i in range(5000):
		if str(s._active_commands.get(QC_ID, {}).get("work_state", "")) == "waiting_for_tt":
			break
		_step(s)
	return s


func _arrive(s: HeadlessSimulator):
	s._ches[TT_ID]["latitude"] = LAT
	s._ches[TT_ID]["longitude"] = LON


func _test_late_tt_and_lost_tt():
	for profile in ["realistic", "fast"]:
		var s = _late(profile, _geo(16.59, 23.35, false, 16.59))
		_assert(_phase(s) == "hoist_up_loaded", "late TT: loaded spreader waits at the lane")
		_assert(_near(s._ches[QC_ID].get("hoist_height_m"), 18.09), "late TT: waits at h_clear")
		var d: Dictionary = _sp(s).get("durations_ms", {})
		var lower_unlock = int(d.get("lower", 0)) + int(d.get("unlocking", 0))
		# Put the TT far away so it cannot arrive during the wait.
		s._ches[TT_ID]["latitude"] = LAT - 1.0
		_step(s, 650)
		_assert(not _names(s).has("handoff_completed"), "no timed deposit while waiting")
		_arrive(s)
		_step(s)
		var resumed = _find(s, "handoff_resumed")
		_assert(str(resumed.get("Work/State", "")) == "holding", "late TT emits handoff_resumed in holding")
		_assert(int(resumed.get("Command/Result/ContainerVisitId", 0)) == 101 and str(resumed.get("Command/Result/HandoffId", "")) == HANDOFF and int(resumed.get("Carrying/ContainerVisitId", 0)) == 101, "handoff_resumed carries container context")
		_assert(int(resumed.get("Work/WaitUntilSimMs", -1)) == 0, "no hold deadline on the wire")
		_assert(_phase(s) == "lower", "late TT starts lowering")
		_assert(int(s._active_commands.get(QC_ID, {}).get("lowering_counterpart_id", 0)) == TT_ID, "lowering stores the TT id")
		var at_resume = s._clock.now_ms
		_step(s, int(lower_unlock / 100) - 1)
		_assert(not _names(s).has("handoff_completed"), "no deposit before unlock")
		_step(s)
		_assert(int(_find(s, "handoff_completed").get("Sim/TimeMs", -1)) == at_resume + lower_unlock, "deposit after lower and unlock")
		_finish(s)
		_assert(_names(s) == ["acknowledged", "started", "container_picked_up", "waiting_for_handoff", "handoff_resumed", "handoff_completed", "completed"], "late TT event order: %s" % str(_names(s)))
		_free(s)

	# The TT disappears during lowering: nothing is deposited, then cancel.
	for recover in ["cancel", "stall"]:
		var s = _sim("fast")
		_tt(s, true)
		var id = _qc(s)
		_until_phase(s, "lower")
		s._active_commands[TT_ID]["tt_phase"] = "driving_to_source"
		s._ches[TT_ID]["latitude"] = LAT - 0.0036
		_step(s, 10)
		_assert(s._active_commands.has(QC_ID), "lost TT keeps QC active")
		_assert(not _names(s).has("handoff_completed"), "lost TT: no deposit")
		if recover == "cancel":
			_cancel(s, id)
			_assert(_names(s).has("cancelled"), "lost TT: cancel ends the leg")
		else:
			s._active_commands[TT_ID].clear()
			s._active_commands.erase(TT_ID)
			s._mark_handoff_closed(HANDOFF)
			var c: Dictionary = s._active_commands[QC_ID]
			c["stall_running_ms"] = s._leg_stall_timeout_s * 1000
			c["stall_progress_at_ms"] = -1
			s._check_leg_stalls(100)
			_assert(_names(s).has("failed"), "lost TT: stall with closed hand-off fails the leg")
		_assert(not _names(s).has("handoff_completed"), "lost TT: still no deposit")
		_free(s)


func _cancel(s: HeadlessSimulator, id: String):
	_send(s, QC_ID, {"Command/Type": "cancel", "Command/CancelCommandId": id})


func _stall(s: HeadlessSimulator, che_id: int):
	if not s._active_commands.has(che_id):
		_assert(false, "stall: command is active")
		return
	var c: Dictionary = s._active_commands[che_id]
	c["stall_running_ms"] = s._leg_stall_timeout_s * 1000
	c["stall_progress_at_ms"] = -1
	s._check_leg_stalls(100)
	_ack(s)


func _assert_skipped(s: HeadlessSimulator, label: String):
	var n = _names(s)
	_assert(not s._active_commands.has(QC_ID), label + ": QC finishes in the same tick")
	_assert(n.count("container_picked_up") == 1 and n.count("handoff_completed") == 1 and n.count("completed") == 1, label + ": one pickup, deposit and completion: " + str(n))
	_assert(not n.has("handoff_resumed"), label + ": no handoff_resumed")
	_assert(_find(s, "handoff_completed").has("Command/Result/SkipId"), label + ": deposit marked as skip")
	_assert(_names(s, "TT01").count("handoff_completed") == 1, label + ": TT receives once")
	_assert(_near(s._ches[QC_ID].get("hoist_height_m"), SpreaderModel.QC_TOP_HEIGHT_M), label + ": default parking")
	_assert(not bool(s._ches[QC_ID].get("twistlock_closed", true)), label + ": twistlock open")
	_assert(not bool(s._ches[QC_ID].working), label + ": QC idle")


func _test_skips_and_cancel():
	var high = _geo(16.59, 40.85, false, 32.13)
	var s = _late("fast", high)
	var ok = s._try_apply_wait_skip(HANDOFF, QC_ID, false)
	_assert(ok, "W1 skip applies")
	_assert_skipped(s, "W1")
	_free(s)

	s = _late("realistic", high)
	_stall(s, TT_ID)
	_assert_skipped(s, "TT stall skip while QC waits")
	_free(s)

	# TT stall skip before the QC reaches the lane only brings the TT.
	s = _sim("fast")
	_tt(s, false)
	_qc(s, high)
	_stall(s, TT_ID)
	_assert(s._active_commands.has(QC_ID) and not _names(s).has("handoff_completed"), "TT stall skip before QC is waiting does not force deposit")
	_finish(s)
	_assert(_names(s).count("handoff_completed") == 1 and _names(s).has("completed"), "then the QC completes normally")
	_free(s)

	for phase in ["trolley_to_source", "lower", "unlocking"]:
		for kind in ["w2", "stall"]:
			s = _sim("realistic")
			_tt(s, true)
			_qc(s, high)
			_step(s)
			_until_phase(s, phase)
			if kind == "w2":
				_assert(s._try_apply_wait_skip(HANDOFF, TT_ID, false), "W2 applies in " + phase)
			else:
				_stall(s, QC_ID)
			_assert_skipped(s, "%s in %s" % [kind, phase])
			_free(s)

	# QC stall skip without a TT enters the wait without depositing.
	s = _sim("fast")
	_tt(s, false)
	_qc(s, high)
	_stall(s, QC_ID)
	_assert(str(s._active_commands.get(QC_ID, {}).get("work_state", "")) == "waiting_for_tt", "QC stall skip without TT waits")
	_assert(_names(s).count("container_picked_up") == 1 and not _names(s).has("handoff_completed"), "forced pickup only")
	_arrive(s)
	_step(s)
	_assert(_names(s).has("handoff_resumed"), "late TT after forced pickup resumes")
	_finish(s)
	_assert(_names(s).count("handoff_completed") == 1 and _names(s).has("completed"), "and completes once")
	_free(s)

	# After deposit, a stall finishes only the clear.
	s = _sim("realistic")
	_tt(s, true)
	_qc(s, high)
	_until_phase(s, "hoist_up_clear")
	_stall(s, QC_ID)
	var n = _names(s)
	_assert(not s._active_commands.has(QC_ID) and n.count("completed") == 1 and n.count("handoff_completed") == 1, "final-clear stall emits completed once: %s" % str(n))
	_assert(_names(s, "TT01").count("handoff_completed") == 1, "final-clear stall does not release TT twice")
	_assert(_near(s._ches[QC_ID].get("hoist_height_m"), SpreaderModel.QC_TOP_HEIGHT_M), "final-clear skip keeps default parking")
	_free(s)

	for phase in ["trolley_to_source", "waiting", "lower", "hoist_up_clear"]:
		var c = _sim("fast")
		_tt(c, phase != "waiting")
		var id = _qc(c, high)
		_step(c)
		_until_phase(c, "hoist_up_loaded" if phase == "waiting" else phase)
		_cancel(c, id)
		n = _names(c)
		_assert(n.count("cancelled") == 1 and not n.has("completed") and not c._active_commands.has(QC_ID), "cancel in %s: %s" % [phase, str(n)])
		_assert(_near(c._ches[QC_ID].get("hoist_height_m"), SpreaderModel.QC_TOP_HEIGHT_M) and not bool(c._ches[QC_ID].get("twistlock_closed", true)), "cancel parks at default height: " + phase)
		var after_deposit = phase == "hoist_up_clear"
		_step(c, 3)
		_assert(_names(c, "TT01").count("handoff_completed") == (1 if after_deposit else 0), "cancel keeps the hand-off count: " + phase)
		if after_deposit:
			_assert(str(c._active_commands[TT_ID].get("tt_phase", "")) == "driving_to_destination" and int(c._active_commands[TT_ID].get("load_container_visit_id", 0)) == 101, "cancel during final clear leaves container on TT")
		_free(c)


func _restore(a: HeadlessSimulator, saved: String, profile := "realistic") -> HeadlessSimulator:
	var b = _sim(profile)
	b._random = a._random
	b._persisted_runtime_state = JSON.parse_string(saved)
	b._restore_runtime_state()
	return b


func _test_checkpoints():
	var hold = _geo(-13.91, 68.35, true, 14.0)
	for point in ["approach", "landing", "hold descent", "waiting_for_tt", "lowering", "final clear"]:
		var a = _sim("realistic")
		var late = point == "waiting_for_tt"
		_tt(a, not late)
		if late:
			a._ches[TT_ID]["latitude"] = LAT - 1.0
		_qc(a, hold)
		match point:
			"approach":
				_step(a, 10)
			"landing":
				_until_phase(a, "hoist_down_source")
				var sp = _sp(a)
				while _phase(a) == "hoist_down_source" and int(sp.get("phase_end_ms", 0)) - a._clock.now_ms > 1000:
					_step(a)
			"hold descent":
				_until_phase(a, "hoist_down_source")
				_step(a, 50)
			"waiting_for_tt":
				_until_phase(a, "hoist_up_loaded")
			"lowering":
				_until_phase(a, "lower")
				_step(a, 5)
			"final clear":
				_until_phase(a, "hoist_up_clear")
				_step(a, 5)
		var b = _restore(a, a._runtime_state_json())
		_assert(str(b._active_commands.get(QC_ID, {}).get("qc_geometry", {}).get("source", "")) == "vessel_slot", "checkpoint keeps resolved geometry: " + point)
		# A later snapshot change must not alter the stored move.
		b._ches[QC_ID]["equipment_type_details"] = {"lifting_speed_empty_m_per_min": 1.0}
		if late:
			_arrive(a)
			_arrive(b)
		for _i in range(2000):
			if not a._active_commands.has(QC_ID) and not b._active_commands.has(QC_ID):
				break
			_step(a)
			_step(b)
		var tail: Array = _names(a)
		var restored: Array = _names(b)
		_assert(restored == tail.slice(tail.size() - restored.size()), "restored events at %s: %s vs %s" % [point, str(restored), str(tail)])
		_assert(_time(a, "completed") >= 0.0 and _find(a, "completed").get("Sim/TimeMs") == _find(b, "completed").get("Sim/TimeMs"), "restored completion time at " + point)
		_assert(_near(b._ches[QC_ID].get("hoist_height_m"), 17.5), "restored QC parks at h_top: " + point)
		var transfers = _names(a, "TT01").count("handoff_completed")
		_assert(transfers == 1, "uninterrupted transfer at " + point)
		_assert(_names(b).count("handoff_completed") == (0 if point == "final clear" else 1), "restored run deposits only if needed: " + point)
		_free(a)
		_free(b)

	# Determinism: same inputs, same events.
	var runs: Array = []
	for _i in range(2):
		var s = _sim("fast")
		_tt(s, true)
		_qc(s, {})
		_finish(s)
		var sig: Array = []
		for m in _res(s):
			sig.append([m.get("Command/Result/Event"), m.get("Sim/TimeMs"), m.get("Command/Result/QcGeometryFallback")])
		runs.append(sig)
		_free(s)
	_assert(runs[0] == runs[1], "same inputs give the same events")

	# Old checkpoints are unsupported but must restore without crashing.
	var old = _sim("fast")
	_tt(old, true)
	_qc(old)
	var cmd: Dictionary = old._active_commands[QC_ID]
	for k in ["qc_geometry", "lowering_counterpart_id", "deposited", "hold_wait_ms", "final_park_height_m"]:
		cmd.erase(k)
	for k in ["below_deck", "landing_dwell_ms"]:
		(cmd["spreader"] as Dictionary).erase(k)
	cmd["wait_until_ms"] = 5000
	var restored_old = _restore(old, old._runtime_state_json(), "fast")
	_finish(restored_old)
	_assert(not restored_old._active_commands.has(QC_ID), "old checkpoint fields do not prevent completion")
	_free(old)
	_free(restored_old)

	var old_wait = _late("fast")
	var wc: Dictionary = old_wait._active_commands[QC_ID]
	for k in ["qc_geometry", "lowering_counterpart_id", "deposited"]:
		wc.erase(k)
	wc["spreader"] = {}
	var restored_wait = _restore(old_wait, old_wait._runtime_state_json(), "fast")
	_arrive(restored_wait)
	_finish(restored_wait)
	_assert(not restored_wait._active_commands.has(QC_ID), "old waiting checkpoint without a spreader still ends")
	_free(old_wait)
	_free(restored_wait)


func _bootstrap(s: HeadlessSimulator, empty, laden, max_tier = 3):
	var ches: Array = []
	for id in [QC_ID, TT_ID]:
		ches.append({"id": id, "name": "QC01" if id == QC_ID else "TT01", "equipment_type_id": id, "powered_on": true, "latitude": LAT, "longitude": LON})
	s._load_equipment({"projection": {
		"layout": {"storage_grids": [{"id": 1, "name": "BLOCK01", "max_bays": 4, "max_rows": 2, "max_tier": max_tier}], "piles": []},
		"equipment": {
			"types": [
				{"id": QC_ID, "equipment_type": "QC", "lifting_speed_empty_m_per_min": empty, "lifting_speed_full_load_m_per_min": laden},
				{"id": TT_ID, "equipment_type": "TT"},
			],
			"ches": ches,
		},
	}})


func _expect_bounds(s: HeadlessSimulator, lo: int, hi: int, label: String):
	_assert(_metric(s, "Sim/Timing/QcCycleMinS") == lo and _metric(s, "Sim/Timing/QcCycleMaxS") == hi, "%s: cycle bounds %s..%s expected %d..%d" % [label, str(_metric(s, "Sim/Timing/QcCycleMinS")), str(_metric(s, "Sim/Timing/QcCycleMaxS")), lo, hi])
	_assert(_metric(s, "Sim/Timing/QcHoldMinS") == lo and _metric(s, "Sim/Timing/QcHoldMaxS") == hi, label + ": deprecated aliases match")


func _test_lift_speeds_and_bounds():
	for profile in ["realistic", "fast"]:
		var s = _sim(profile)
		var lo = 48 if profile == "realistic" else 3
		var hi = 132 if profile == "realistic" else 4
		_expect_bounds(s, lo, hi, profile + " defaults")
		_bootstrap(s, null, null)
		s.configure_timing_profile(profile)
		_expect_bounds(s, lo, hi, profile + " null speeds")
		_bootstrap(s, 10.0, 10.0)
		s.configure_timing_profile(profile)
		if profile == "realistic":
			_assert(int(_metric(s, "Sim/Timing/QcCycleMaxS")) > 300, "slow QC lift speeds raise the cycle bound")
			s._rtg_layout_known = true
			var warned := false
			for v in s.timing_margin_violations():
				if str(v).begins_with("QcNoShowTimeoutS"):
					warned = true
			_assert(warned, "slow QC lift speeds violate the QC margin")
		else:
			_expect_bounds(s, lo, hi, "fast ignores lift speeds")
		_tt(s, true)
		_qc(s, _geo(16.59, 23.35, false, 16.59))
		var d: Dictionary = _sp(s).get("durations_ms", {})
		if profile == "realistic":
			# 10 m/min = 1/6 m/s; clear from 4.1 to 20.09 m = 95.94 s -> 96.0 s.
			_assert(int(d.get("hoist_up_clear", 0)) == 96000, "realistic QC uses snapshot empty lift speed: %s" % str(d))
			_assert(int(d.get("clear_up", 0)) == 9000, "realistic QC uses snapshot laden lift speed: %s" % str(d))
		else:
			_assert(_near(float(d.get("hoist_up_clear", 0)), 300.0), "fast QC ignores lift speed")
		# Restore recomputes bounds for the restored equipment.
		var saved = s._runtime_state_json()
		s._qc_wait_s["hold"] = [0, 0]
		s._persisted_runtime_state = JSON.parse_string(saved)
		s._restore_runtime_state()
		_assert(int(s._qc_wait_s["hold"][1]) > 0, "restore recomputes QC bounds")
		_free(s)

	var e = _sim("realistic")
	OS.set_environment("SIMULATOR_QC_HOLD_WAIT_MIN_S", "1")
	OS.set_environment("SIMULATOR_QC_HOLD_WAIT_MAX_S", "1")
	OS.set_environment("SIMULATOR_TIMING_PROFILE", "realistic")
	e._configure_timing()
	OS.unset_environment("SIMULATOR_QC_HOLD_WAIT_MIN_S")
	OS.unset_environment("SIMULATOR_QC_HOLD_WAIT_MAX_S")
	OS.set_environment("SIMULATOR_TIMING_PROFILE", "fast")
	_expect_bounds(e, 48, 132, "legacy env ignored")
	_assert(not e.configure_qc_wait("hold", "1", "2"), "explicit QC hold override ignored")
	_expect_bounds(e, 48, 132, "explicit override ignored")
	var keys: Array = []
	for violation in e.timing_margin_violations():
		keys.append(violation)
	OS.set_environment("SIMULATOR_TIMING_PROFILE", "fast")
	e.configure_timing_profile("fast")
	_expect_bounds(e, 3, 4, "profile change")
	_free(e)

	# Pre-bootstrap margins still include the QC, not the RTG.
	var p = _sim("realistic")
	p._rtg_layout_known = false
	p._qc_no_show_timeout_s = 200
	var before: Array = p.timing_margin_violations()
	_assert(not p._rtg_layout_known and str(before).contains("QcNoShowTimeoutS") and not str(before).contains("RtgNoShowTimeoutS") and not str(before).contains("(W1"), "pre-bootstrap margin check covers QC only: %s" % str(before))
	_free(p)


func _test_null_max_tier():
	var s = _sim("realistic")
	var doc := {"projection": {
		"layout": {
			"storage_grids": [{"id": 1, "name": "BLOCK01", "max_bays": 2, "max_rows": 1, "max_tier": null}],
			"piles": [{"storage_grid_id": 1, "bay": 1, "bay_name": "1", "row": 1, "latitude": LAT, "longitude": LON}],
		},
		"equipment": {"types": [], "ches": []},
	}}
	s._load_equipment(doc)
	var blocks: Dictionary = s._rtg_layout.get("blocks", {})
	_assert(int(blocks.get("BLOCK01", {}).get("max_tier", 0)) == SpreaderModel.RTG_MAX_BLOCK_TIERS, "null max_tier uses the default three tiers")
	_assert((blocks.get("BLOCK01", {}).get("bays", {}) as Dictionary).size() == 1, "null max_tier still loads the piles")
	_bootstrap(s, 0.0, 0.0, 5)
	_assert(int(s._rtg_layout.get("blocks", {}).get("BLOCK01", {}).get("max_tier", 0)) == 5, "numeric max_tier unchanged")
	_free(s)


func _snapshot_qc_run(profile: String, speeds: Dictionary, extra: Dictionary = {}) -> Dictionary:
	var s = _sim(profile)
	var qc_type := {"id": QC_ID, "equipment_type": "QC"}
	qc_type.merge(speeds)
	var doc := {"projection": {
		"layout": {"storage_grids": [], "piles": []},
		"equipment": {
			"types": [qc_type, {"id": TT_ID, "equipment_type": "TT"}],
			"ches": [
				{"id": QC_ID, "name": "QC01", "equipment_type_id": QC_ID, "powered_on": true, "latitude": LAT, "longitude": LON},
				{"id": TT_ID, "name": "TT01", "equipment_type_id": TT_ID, "powered_on": true, "latitude": LAT, "longitude": LON},
			],
		},
	}}
	# JSON round trip gives the same numeric types as a bootstrap response.
	s._load_equipment(JSON.parse_string(JSON.stringify(doc)))
	s._recompute_qc_timing_bounds()
	var loaded: Dictionary = s._ches[QC_ID].get("equipment_type_details", {}).duplicate(true)
	var lo = _metric(s, "Sim/Timing/QcCycleMinS")
	var hi = _metric(s, "Sim/Timing/QcCycleMaxS")
	_tt(s, true)
	var g = _geo(16.59, 23.35, false, 16.59)
	g.merge(extra)
	_qc(s, g)
	var durations: Dictionary = _sp(s).get("durations_ms", {}).duplicate(true)
	_finish(s)
	var out := {
		"loaded": loaded, "lo": lo, "hi": hi, "durations": durations,
		"picked": _time(s, "container_picked_up"), "deposited": _time(s, "handoff_completed"),
		"completed": _time(s, "completed"),
		"fallback": _find(s, "started").get("Command/Result/QcGeometryFallback", null),
	}
	_free(s)
	return out


func _test_unconfigured_snapshot_lift_speeds():
	var e := "lifting_speed_empty_m_per_min"
	var l := "lifting_speed_full_load_m_per_min"
	var cases := [
		["both keys missing (older snapshot)", {}],
		["both keys 0.0", {e: 0.0, l: 0.0}],
		["empty missing, laden 0.0", {l: 0.0}],
		["empty 0.0, laden missing", {e: 0.0}],
	]
	# Lift speeds sent as command metrics are not part of the contract.
	for profile in ["realistic", "fast"]:
		var baseline = _snapshot_qc_run(profile, {}, {
			"Command/LiftEmptyMPerMin": 10.0,
			"Command/LiftLadenMPerMin": 10.0,
			"Command/lifting_speed_empty_m_per_min": 10.0,
			"Command/lifting_speed_full_load_m_per_min": 10.0,
		})
		_assert(_near(baseline.completed, 47.4 if profile == "realistic" else 2.1), "%s: command lift metrics ignored (%s)" % [profile, str(baseline)])
		for c in cases:
			var label = "%s, %s" % [profile, c[0]]
			var run = _snapshot_qc_run(profile, c[1])
			_assert(run.loaded.has(e) == c[1].has(e) and run.loaded.has(l) == c[1].has(l), label + ": bootstrap keeps the snapshot keys as sent")
			_assert(run.lo == (48 if profile == "realistic" else 3) and run.hi == (132 if profile == "realistic" else 4), label + ": default cycle bounds (%s, %s)" % [str(run.lo), str(run.hi)])
			_assert(not run.durations.is_empty() and run.durations == baseline.durations, label + ": default phase durations")
			_assert(_near(run.picked, baseline.picked) and _near(run.deposited, baseline.deposited) and _near(run.completed, baseline.completed), label + ": default event times")
			_assert(run.fallback == null, label + ": lift speeds do not cause a geometry fallback")

	# Each speed is independent: an unset one defaults without hiding the other.
	var empty_only = _snapshot_qc_run("realistic", {e: 10.0})
	var laden_only = _snapshot_qc_run("realistic", {e: 0.0, l: 10.0})
	var defaults = _snapshot_qc_run("realistic", {})
	_assert(int(empty_only.durations.get("hoist_up_clear", 0)) == 96000 and empty_only.durations.get("clear_up") == defaults.durations.get("clear_up"), "missing laden speed defaults; configured empty speed applies")
	_assert(int(laden_only.durations.get("clear_up", 0)) == 9000 and laden_only.durations.get("hoist_up_clear") == defaults.durations.get("hoist_up_clear"), "0.0 empty speed defaults; configured laden speed applies")
	_assert(int(defaults.durations.get("clear_up", 0)) != 9000, "laden override differs from the default")


func _raw_result_metric(s: HeadlessSimulator, event: String, name: String) -> Dictionary:
	for call in s._mqtt._manager.calls:
		if str(call[0]) == "RESULT" and str(call[1]) == "QC01":
			var found := {}
			var is_event := false
			for metric in call[2]:
				if str(metric.name) == name:
					found = metric
				if str(metric.name) == "Command/Result/Event" and str(metric.value) == event:
					is_event = true
			if is_event:
				return found
	return {}


func _test_contract_pin():
	var pin_path := "../../contracts/sparkplug/tcl-002.7-qc-discharge.json"
	var parsed = JSON.parse_string(FileAccess.get_file_as_string(pin_path))
	_assert(parsed is Dictionary, "tcl-002.7 QC discharge pin JSON loads")
	if not parsed is Dictionary:
		return
	var pin: Dictionary = parsed
	const QC = preload("res://source/headless/QcDischarge.gd")
	_assert(str(pin.get("contract_version", "")) == HeadlessSimulator.CONTRACT_VERSION, "QC pin keeps Contract/Version")
	var command: Dictionary = pin.get("command", {})
	_assert(str(command.get("type", "")) == "qc_discharge", "QC pin command type")

	var types := {}
	var fallback_command := {}
	for m in command.get("metrics", []):
		types[str(m.name)] = str(m.type)
		var fb = str(m.fallback)
		if fb == "omitted":
			continue
		if str(m.type) == "String":
			fallback_command[str(m.name)] = "vessel_profile_missing"
		else:
			fallback_command[str(m.name)] = float(fb)
	_assert(types == {
		QC.PICK: "Double", QC.TROLLEY: "Double", QC.BELOW: "Boolean",
		QC.COAMING: "Double", QC.NEIGHBOUR: "Double", QC.FALLBACK: "String",
	}, "QC pin command metric names and types: %s" % str(types))
	var real: Dictionary = _geo(16.59, 23.35, false, 16.59)
	for name in real:
		_assert(types.has(name), "QC pin names real geometry metric " + str(name))
	_assert(fallback_command.size() == 3 and fallback_command.has("Command/PickHeightM") and fallback_command.has("Command/TrolleyOffsetM") and fallback_command.has("Command/QcGeometryFallback"),
		"QC pin fallback sends only pick, trolley and the fallback flag")

	var fb: Dictionary = pin.get("fallback", {})
	var s = _sim("fast")
	_tt(s, false)
	_qc(s, fallback_command)
	_assert(_near(_sp(s).get("pick_height_m"), float(fb.get("pick_height_m", -1))) and _near(_sp(s).get("source_offset_m"), float(fb.get("trolley_offset_m", -1))), "pinned fallback pick and trolley")
	_assert(_sp(s).get("below_deck") == fb.get("below_deck"), "pinned fallback is above deck")
	_assert(_near(_sp(s).get("h_clear"), float(fb.get("clear_height_m", -1))) and _near(_sp(s).get("h_top"), float(fb.get("top_height_m", -1))), "pinned fallback clearance and top")
	var results: Array = pin.get("result_metrics", [])
	_assert(results.size() == 2, "QC pin has two result metrics")
	var result_code = str(results[0].get("name", "")) if results.size() > 0 else ""
	var code = _raw_result_metric(s, "started", result_code)
	_assert(results.size() > 0 and str(code.get("type", "")) == str(results[0].get("type", "?")) and str(code.get("value", "")) == "vessel_profile_missing", "pinned fallback result name and type: %s" % str(code))
	_free(s)

	var late = _late("fast")
	_arrive(late)
	_finish(late)
	var resumed = _find(late, "handoff_resumed")
	_assert(results.size() == 2 and str(results[1].get("name", "")) == "Command/Result/Event = handoff_resumed" and str(results[1].get("type", "")) == "String", "QC pin names handoff_resumed")
	_assert(str(resumed.get("Work/State", "")) == "holding", "pinned handoff_resumed is sent holding")
	_free(late)

	var full = _sim("fast")
	_tt(full, true)
	_qc(full, real)
	_finish(full)
	var order: Array = []
	for e in pin.get("event_order", []):
		if not str(e).begins_with("["):
			order.append(str(e))
	_assert(_names(full) == order, "pinned QC event order: %s" % str(_names(full)))
	_free(full)

	for profile in ["realistic", "fast"]:
		var b = _sim(profile)
		var birth := {}
		for m in b.node_birth_metrics():
			birth[str(m.name)] = m
		var nbirth: Array = pin.get("nbirth_metrics", [])
		_assert(nbirth.size() == 4, "QC pin has four NBIRTH metrics")
		for m in nbirth:
			var name = str(m.name)
			_assert(birth.has(name) and str(birth[name].type) == str(m.type), "%s: pinned NBIRTH %s type" % [profile, name])
			if not birth.has(name):
				continue
			if m.has("deprecated_alias_of"):
				var target = str(m.deprecated_alias_of)
				_assert(birth.has(target) and birth[name].value == birth[target].value, "%s: pinned alias %s" % [profile, name])
			else:
				var key = "default_" + str(profile)
				_assert(int(birth[name].value) == int(m.get(key, -1)), "%s: pinned %s = %s" % [profile, name, str(m.get(key))])
		_free(b)

	var snapshot: Dictionary = pin.get("snapshot", {})
	var fields: Dictionary = snapshot.get("fields", {})
	_assert(fields.keys().size() == 2 and fields.has("lifting_speed_empty_m_per_min") and fields.has("lifting_speed_full_load_m_per_min"), "QC pin snapshot lift-speed fields")
	var speeds := {}
	for field in fields:
		speeds[str(field)] = 10.0
		_assert(str(fields[field].get("type", "")) == "number" and str(fields[field].get("unit", "")) == "m/min", "QC pin lift speed is a number in m/min: " + str(field))
	var run = _snapshot_qc_run("realistic", speeds)
	_assert(int(run.durations.get("clear_up", 0)) == 9000 and int(run.durations.get("hoist_up_clear", 0)) == 96000, "pinned snapshot fields reach the QC: %s" % str(run.durations))


func _test_bootstrap_recomputes_qc_bounds():
	for profile in ["realistic", "fast"]:
		var s = _sim(profile)
		var lo = 48 if profile == "realistic" else 3
		var hi = 132 if profile == "realistic" else 4
		_expect_bounds(s, lo, hi, profile + " before bootstrap")
		var document := {
			"session": {
				"id": s._session_id, "site_id": s._site_id,
				"configuration_revision": 0, "configuration_checksum": "",
				"sparkplug_group_id": "G", "sparkplug_node_id": "N",
			},
			"projection": {
				"layout": {"storage_grids": [], "piles": []},
				"equipment": {
					"types": [
						{"id": QC_ID, "equipment_type": "QC", "lifting_speed_empty_m_per_min": 60.0, "lifting_speed_full_load_m_per_min": 50.0},
						{"id": TT_ID, "equipment_type": "TT"},
					],
					"ches": [
						{"id": QC_ID, "name": "QC01", "equipment_type_id": QC_ID, "powered_on": true, "latitude": LAT, "longitude": LON},
						{"id": TT_ID, "name": "TT01", "equipment_type_id": TT_ID, "powered_on": true, "latitude": LAT, "longitude": LON},
					],
				},
			},
		}
		s._on_bootstrap_loaded(true, document, "")
		_assert(s._configuration_loaded, profile + ": bootstrap loaded")
		var SimTiming = preload("res://source/headless/SimTiming.gd")
		var expected: Array = SimTiming.qc_cycle_bounds(profile, [[60.0, 50.0]])
		if profile == "realistic":
			_assert(expected != [48, 132], "configured bootstrap speeds differ from defaults")
		else:
			_assert(expected == [3, 4], "fast bootstrap ignores configured speeds")
		_expect_bounds(s, int(expected[0]), int(expected[1]), profile + " bootstrap recomputes bounds")
		_free(s)


func _test_invalid_lift_speeds():
	const QC = preload("res://source/headless/QcDischarge.gd")
	var g = _geo(16.59, 23.35, false, 16.59)
	var geometry: Dictionary = QC.resolve_geometry(g)
	var defaults = SpreaderModel.new_qc_state("realistic", 0, 16.59, 23.35, 0.0, 0.0, geometry)
	var empty_only = SpreaderModel.new_qc_state("realistic", 0, 16.59, 23.35, 30.0, 0.0, geometry)
	var laden_only = SpreaderModel.new_qc_state("realistic", 0, 16.59, 23.35, 0.0, 20.0, geometry)
	_assert(empty_only.durations_ms != defaults.durations_ms and laden_only.durations_ms != defaults.durations_ms, "valid lift speeds change QC durations")
	var cases := [
		[[-5.0, -5.0], defaults, [[0.0, 0.0]]],
		[[-5.0, 20.0], laden_only, [[0.0, 20.0]]],
		[[30.0, -5.0], empty_only, [[30.0, 0.0]]],
	]
	# Negative values also come through the snapshot, as a real bootstrap would.
	var run = _snapshot_qc_run("realistic", {"lifting_speed_empty_m_per_min": -5.0, "lifting_speed_full_load_m_per_min": -5.0})
	_assert(run.lo == 48 and run.hi == 132 and run.durations == defaults.durations_ms, "negative snapshot lift speeds use QC defaults: %s" % str(run))
	for bad in [-1, INF, -INF, NAN]:
		cases.append([[bad, bad], defaults, [[0.0, 0.0]]])
		cases.append([[bad, 20.0], laden_only, [[0.0, 20.0]]])
		cases.append([[30.0, bad], empty_only, [[30.0, 0.0]]])
	cases.append([[0.0, 0.0], defaults, [[0.0, 0.0]]])
	const SimTiming = preload("res://source/headless/SimTiming.gd")
	for c in cases:
		var s = _sim("realistic")
		# Non-finite values cannot round-trip through JSON; set them after loading.
		s._ches[QC_ID]["equipment_type_details"] = {
			"lifting_speed_empty_m_per_min": c[0][0],
			"lifting_speed_full_load_m_per_min": c[0][1],
		}
		s._recompute_qc_timing_bounds()
		var label = "lift speeds %s" % str(c[0])
		var bounds: Array = SimTiming.qc_cycle_bounds("realistic", c[2])
		_expect_bounds(s, int(bounds[0]), int(bounds[1]), label)
		_qc(s, g)
		_assert(not _sp(s).is_empty() and _sp(s).get("durations_ms") == c[1].get("durations_ms"), "%s: invalid values replaced by defaults (%s)" % [label, str(_sp(s).get("durations_ms"))])
		_free(s)
	for bad in [-5.0, -1, INF, -INF, NAN, "60", true, null]:
		_assert(SpreaderModel.lift_override(bad) == 0.0, "lift_override rejects %s" % str(bad))


## D-142 / #192 m-1: only a restored pre-D-152 checkpoint leaves a pending
## spreader_return on an idle QC. The next QC command continues from there.
func _test_legacy_d142_resume():
	for delay in [0, 10, 70]:
		var label = "legacy D-142 QC resume, delay %d" % delay
		var a = _sim("realistic")
		_tt(a, true)
		_qc(a, _geo(16.59, 23.35, false, 16.59))
		_until_phase(a, "hoist_up_clear")
		var pending = SpreaderModel.begin_post_release_clear(_sp(a), a._clock.now_ms)
		_assert(not pending.is_empty(), label + ": post-release clear exists")
		# Turn the checkpoint into the pre-D-152 shape: the QC was already idle
		# after releasing the container, and its clear continued on the CHE.
		a._active_commands.clear()
		a._ches[QC_ID]["working"] = false
		a._ches[QC_ID]["is_dispatched"] = false
		a._ches[QC_ID]["is_available"] = true
		a._ches[QC_ID]["work_state"] = "idle"
		a._ches[QC_ID]["spreader_return"] = pending
		SpreaderModel.apply_state_to_che(a._ches[QC_ID], pending)
		var b = _restore(a, a._runtime_state_json())
		_free(a)
		_assert(b._ches[QC_ID].has("spreader_return") and not b._active_commands.has(QC_ID), label + ": restored pending return")
		_step(b, delay)
		var before = SpreaderModel.post_release_position(b._ches[QC_ID].get("spreader_return", {}), b._clock.now_ms)
		_assert(not before.is_empty() and bool(before.get("active", false)), label + ": clear still running")
		if before.is_empty():
			_free(b)
			continue
		var next_handoff := "55555555-5555-4555-8555-555555555556"
		var g = _geo(16.59, 23.35, false, 16.59)
		g["Command/HandoffId"] = next_handoff
		_qc(b, g)
		_assert(b._active_commands.has(QC_ID), label + ": next QC command accepted")
		_assert(not b._ches[QC_ID].has("spreader_return"), label + ": pending return consumed")
		var sp = _sp(b)
		_assert(bool(sp.get("resume_clear", false)), label + ": new command resumes the clear")
		_assert(_near(sp.get("hoist_height_m"), float(before.hoist_height_m)) and _near(sp.get("trolley_offset_m"), float(before.trolley_offset_m)),
			"%s: starts at %.3f m, %.3f m (got %s, %s)" % [label, float(before.hoist_height_m), float(before.trolley_offset_m), str(sp.get("hoist_height_m")), str(sp.get("trolley_offset_m"))])
		var h_clear = float(sp.get("h_clear", 0.0))
		if delay < 70:
			_assert(float(before.hoist_height_m) < h_clear, label + ": starts below h_clear")
		else:
			_assert(float(before.hoist_height_m) >= h_clear, label + ": starts at or above h_clear")
		var prev_h = float(before.hoist_height_m)
		var prev_x = float(before.trolley_offset_m)
		var unsafe := 0
		for _i in range(3000):
			if not b._active_commands.has(QC_ID) or b._active_commands[QC_ID].get("work_state", "") == "":
				break
			_step(b)
			if not _find(b, "container_picked_up").is_empty():
				break
			var cur = _sp(b)
			var h = float(cur.get("hoist_height_m", 0.0))
			var x = float(cur.get("trolley_offset_m", 0.0))
			if (h < h_clear - 0.001 or prev_h < h_clear - 0.001) and absf(x - prev_x) > 0.001 and absf(h - float(g["Command/PickHeightM"])) > 0.001:
				# Lowering below h_clear is vertical and above the pick position.
				unsafe += 1
			if b._ches[QC_ID].has("spreader_return"):
				unsafe += 1
			prev_h = h
			prev_x = x
		_assert(unsafe == 0, "%s: no trolley motion below h_clear and no stale return (%d)" % [label, unsafe])
		_assert(not _find(b, "container_picked_up").is_empty(), label + ": resumed QC picks up the container")
		_free(b)

	# Without a pending return, a new QC command starts at its own h_top.
	var fresh = _sim("realistic")
	_qc(fresh, _geo(16.59, 23.35, false, 16.59))
	_assert(not bool(_sp(fresh).get("resume_clear", false)) and _near(_sp(fresh).get("hoist_height_m"), float(_sp(fresh).get("h_top", -1))), "D-152: fresh QC command starts at h_top")
	_free(fresh)


func _test_arc_dominated_traverse():
	# 2 m up at 2.06 m/s + 2 m down at 1.63 m/s = 2.198 s -> 2.2 s.
	# A short trolley move must still take the whole arc.
	for profile in ["realistic", "fast"]:
		for offset in [0.0, 1.0]:
			var s = _sim(profile)
			_tt(s, true)
			_qc(s, _geo(16.59, offset, false, 16.59))
			var d: Dictionary = _sp(s).get("durations_ms", {})
			var expected = 2200 if profile == "realistic" else 200
			var label = "%s arc-dominated traverse, trolley %s m" % [profile, str(offset)]
			_assert(int(d.get(SpreaderModel.PHASE_TRAVERSE, -1)) == expected, "%s: expected %d ms, got %s" % [label, expected, str(d)])
			_finish(s)
			_assert(_names(s).has("completed"), label + ": completes")
			if profile == "realistic" and offset == 0.0:
				_assert(_near(_time(s, "handoff_completed"), 21.1) and _near(_time(s, "completed"), 28.2),
					"%s: deposit %.1f s, completed %.1f s" % [label, _time(s, "handoff_completed"), _time(s, "completed")])
			_free(s)
	# Slow configured laden lift increases the arc time at a short offset.
	var s = _sim("realistic")
	s._ches[QC_ID]["equipment_type_details"] = {"lifting_speed_full_load_m_per_min": 60.0}
	_qc(s, _geo(16.59, 1.0, false, 16.59))
	var d: Dictionary = _sp(s).get("durations_ms", {})
	_assert(int(d.get(SpreaderModel.PHASE_TRAVERSE, -1)) == 4000, "arc traverse at 60 m/min: %s" % str(d))
	_free(s)


func _test_legacy_deck_boundary():
	for profile in ["realistic", "fast"]:
		# [pick, below deck, clear height]
		for c in [[15.999, true, 17.5], [16.0, false, 19.6], [16.005, false, 19.6], [16.01, false, 19.6]]:
			var s = _sim(profile)
			_tt(s, true)
			_qc(s, {"Command/PickHeightM": c[0], "Command/TrolleyOffsetM": 30.0})
			var label = "%s legacy pick %s m" % [profile, str(c[0])]
			var g: Dictionary = s._active_commands.get(QC_ID, {}).get("qc_geometry", {})
			_assert(str(g.get("source", "")) == "legacy" and g.get("below_deck") == c[1], label + ": resolved legacy geometry " + str(g))
			_assert(_sp(s).get("below_deck") == c[1] and _near(_sp(s).get("h_clear"), float(c[2])), label + ": spreader below-deck flag and clearance")
			_assert(_find(s, "started").get("Command/Result/QcGeometryFallback", null) == null, label + ": no fallback")
			_free(s)


func _test_unlock_counterpart_identity_and_latch():
	const QC = preload("res://source/headless/QcDischarge.gd")
	for profile in ["realistic", "fast"]:
		for late in [false, true]:
			# -1 = control (same TT throughout); 0 = TT disappears; 7 = another TT.
			for at_unlock in [-1, 0, 7]:
				var label = "%s late=%s, TT %d at unlock" % [profile, str(late), at_unlock]
				var cmd: Dictionary = {"container_visit_id": 101, "qc_geometry": QC.resolve_geometry(_geo(16.59, 23.35, false, 16.59))}
				QC.start(cmd, 0, 0, 300000, profile)
				var now := 0
				while now < 200000:
					if late:
						if str(cmd.get("work_state", "")) == QC.WAITING_FOR_TT:
							break
					elif str((cmd.get("spreader", {}) as Dictionary).get("phase", "")) == SpreaderModel.PHASE_LOWER:
						break
					now += 100
					QC.step(cmd, now, 0 if late else TT_ID)
				var events: Array = []
				for _i in range(2000):
					var sp: Dictionary = cmd.get("spreader", {})
					var phase = str(sp.get("phase", ""))
					var last_unlock = phase == SpreaderModel.PHASE_UNLOCKING and now + 100 >= int(sp.get("phase_end_ms", 0))
					now += 100
					var ready = TT_ID
					if last_unlock and at_unlock != -1:
						ready = at_unlock
					events.append_array(QC.step(cmd, now, ready))
					if last_unlock:
						break
				var names: Array = []
				for e in events:
					names.append(str(e.get("event", "")))
				if at_unlock == -1:
					_assert(names.has("handoff_completed") and int(cmd.get("counterpart_che_id_actual", 0)) == TT_ID, label + ": deposits onto the TT that allowed lowering")
					continue
				_assert(int(cmd.get("lowering_counterpart_id", 0)) == TT_ID, label + ": lowering started for the original TT")
				_assert(not names.has("handoff_completed") and not bool(cmd.get("deposited", false)), label + ": no deposit at unlock")
				_assert(bool(cmd.get("handoff_blocked", false)), label + ": blocked state latched")
				# The original TT returns, and later another TT is ready. Neither
				# releases the latch: only cancel or stall ends this move.
				var later: Array = []
				for i in range(300):
					now += 100
					later.append_array(QC.step(cmd, now, TT_ID if i < 150 else 7))
				var held: Dictionary = cmd.get("spreader", {})
				_assert(later.is_empty() and not bool(cmd.get("deposited", false)) and not QC.is_finished(cmd), label + ": returning TT does not resume or deposit")
				_assert(bool(cmd.get("handoff_blocked", false)) and bool(held.get("twistlock_closed", false)) and bool(held.get("laden", false)) and int(cmd.get("load_container_visit_id", 0)) == 101,
					label + ": QC keeps holding the container")
				QC.cancel(cmd)
				_assert(str(cmd.get("work_state", "")) == QC.IDLE, label + ": cancel ends the blocked move")
