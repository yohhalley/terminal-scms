extends SceneTree

## D-157 slice 2 headless traffic, queue, reservation, interlock, checkpoint,
## W1 warning, StopNodeCode, carried #236 items, and 6-truck deadlock tests.

const HeadlessSimulator = preload("res://source/headless/HeadlessSimulator.gd")
const RoadGraph = preload("res://source/headless/RoadGraph.gd")
const RoadRoute = preload("res://source/headless/RoadRoute.gd")
const RoadTraffic = preload("res://source/headless/RoadTraffic.gd")
const RouteContract = preload("res://source/headless/RouteContract.gd")
const RtgStack = preload("res://source/headless/RtgStack.gd")
const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")

const FIXTURE_PATH := "res://tests/fixtures/import_2qc_v1_stub.json"
const QC01 := 1
const QC02 := 2
const RTG01 := 3
const RTG02 := 4
const TT01 := 5

var _failures: Array = []
var _cmd_seq := 0
var _handoff_seq := 0
var _fixture_cache := {}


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
	func publish_device_death(_device: String):
		return true
	func set_node_birth_metrics(_metrics: Array):
		pass
	func configure(_host, _port, _user, _password, _protocol, _group, _node, _client_id = ""):
		pass


func _initialize():
	_test_carried_236_items()
	_test_qc_queue_and_passing()
	_test_block_queue_and_give_way()
	_test_intersection_tie_break()
	_test_rtg_interlocks()
	_test_checkpoint_restore_queued()
	_test_w1_warning()
	_test_stop_node_code_cancel_and_skip()
	_test_six_truck_rtg_deadlock()
	if _failures.is_empty():
		print("D-157 S2 road traffic checks passed")
		quit(0)
	else:
		for f in _failures:
			print("FAIL: " + str(f))
		push_error("D-157 S2 checks failed: %d failure(s)" % _failures.size())
		quit(1)


func _assert(cond: bool, msg: String):
	if not cond:
		_failures.append(msg)


func _near(a: float, b: float, eps := 1e-4) -> bool:
	return abs(a - b) <= eps


func _fixture() -> Dictionary:
	if _fixture_cache.is_empty():
		var text = FileAccess.get_file_as_string(FIXTURE_PATH)
		_fixture_cache = JSON.parse_string(text)
	return _fixture_cache.duplicate(true)


func _graph(doc := {}) -> RoadGraph:
	var d = _fixture() if doc.is_empty() else doc
	var g = RoadGraph.new()
	g.load_layout(d.projection.layout)
	return g


func _sim(profile := "fast", scenario_id := RouteContract.ROAD_SCENARIO_ID, custom_doc := {}) -> HeadlessSimulator:
	var doc = _fixture() if custom_doc.is_empty() else custom_doc
	doc.session["scenario_id"] = scenario_id
	if scenario_id == RouteContract.ROAD_SCENARIO_ID:
		doc.projection.layout[RouteContract.BOOTSTRAP_TRUCK_ROUTING]["allow_missing_routes"] = false
	else:
		doc.projection.layout.erase(RouteContract.BOOTSTRAP_TRUCK_ROUTING)
	var s = HeadlessSimulator.new()
	s._session_id = str(doc.session.id)
	s._site_id = str(doc.session.site_id)
	s._mqtt._manager = FakeMqttManager.new()
	s._mqtt._connected = true
	s._mqtt_connected = true
	s.configure_timing_profile(profile)
	s._on_bootstrap_loaded(true, doc, "")
	if s._ches.has(RTG01):
		s._ches[RTG01]["block_code"] = "BLOCK01"
	if s._ches.has(RTG02):
		s._ches[RTG02]["block_code"] = "BLOCK02"
	return s


func _free(s: HeadlessSimulator):
	if s != null:
		if s._mqtt != null:
			if s._mqtt._manager != null:
				s._mqtt._manager.free()
			s._mqtt.free()
		if s._bootstrap != null:
			s._bootstrap.free()
		s.free()


func _step(s: HeadlessSimulator, n := 1):
	for _i in range(n):
		s._clock.step()
		s._simulation_step(s._clock.step_seconds())
		_ack(s)


func _next_cmd_id() -> String:
	_cmd_seq += 1
	return "eeeeeeee-0000-4000-8000-%012d" % _cmd_seq


func _next_handoff_id() -> String:
	_handoff_seq += 1
	return "66666666-0000-4000-8000-%012d" % _handoff_seq


func _node_ll(g: RoadGraph, code: String) -> Array:
	var n: Dictionary = g.node_by_code(code)
	return [float(n.latitude), float(n.longitude)]


func _route_between(g: RoadGraph, a: String, b: String) -> String:
	var edges = g.shortest_route(a, b)
	if edges == null:
		return ""
	var parts := PackedStringArray()
	for e in edges:
		parts.append(str(e))
	return ",".join(parts)


func _place_at(s: HeadlessSimulator, che_id: int, code: String, heading: float):
	var p = _node_ll(_graph(), code)
	s._ches[che_id]["latitude"] = p[0]
	s._ches[che_id]["longitude"] = p[1]
	s._ches[che_id]["rotation"] = heading
	if s._road_following:
		s._road_traffic.init_from_ches(s._road_graph, s._ches)


func _ack(s: HeadlessSimulator):
	for item in s._result_outbox.duplicate():
		if not bool(item.get("acked", false)) and int(item.get("packet_id", 0)) > 0:
			s._on_result_acknowledged(int(item.packet_id))


func _send(s: HeadlessSimulator, che_id: int, metrics: Dictionary) -> String:
	var cid = _next_cmd_id()
	var m = {
		"Command/SessionId": s._session_id,
		"Command/SiteId": s._site_id,
		"Command/CheId": che_id,
		"Command/Id": cid,
		"Command/Type": "execute_order_leg",
		"Command/ExpiresAtMs": 86400000,
		"Command/AssignmentId": "99999999-0000-4000-8000-000000000001",
		"Command/ConfigurationRevision": s._configuration_revision,
	}
	for k in metrics:
		m[k] = metrics[k]
	var dev = str(s._ches[che_id].name)
	s._on_sparkplug_command("spBv1.0/G/DCMD/N/" + dev, "DCMD", dev, m)
	_ack(s)
	return cid


func _tt_leg(s: HeadlessSimulator, tt: int, src_code: String, dst_code: String, qc_id := QC01, extra := {}) -> Dictionary:
	var g = _graph()
	var src = _node_ll(g, src_code)
	var dst = _node_ll(g, dst_code)
	var start_code = str(g.nearest_node(float(s._ches[tt].latitude), float(s._ches[tt].longitude)).get("code", ""))
	var h1_id = _next_handoff_id()
	var m := {
		"Command/SourceLatitude": src[0], "Command/SourceLongitude": src[1],
		"Command/DestinationLatitude": dst[0], "Command/DestinationLongitude": dst[1],
		"Command/HandoffId": h1_id,
		"Command/CounterpartCheId": qc_id,
		"Command/HandoffRole": "receiver",
		"Command/TransferPositionCode": src_code.split(".")[0],
		RouteContract.CMD_SOURCE_ROUTE_EDGES: _route_between(g, start_code, src_code),
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, src_code, dst_code),
		RouteContract.CMD_ROUTE_GRAPH_REVISION: s._configuration_revision,
	}
	for k in extra:
		m[k] = extra[k]
	var cid = _send(s, tt, m)
	return {"cmd_id": cid, "handoff_id": h1_id}


func _assign_h2(s: HeadlessSimulator, tt: int, rtg_id: int, lane_code: String) -> String:
	var h2_id = _next_handoff_id()
	_send(s, tt, {
		"Command/Type": "assign_handoff",
		"Command/HandoffId": h2_id,
		"Command/HandoffRole": "giver",
		"Command/CounterpartCheId": rtg_id,
		"Command/TransferPositionCode": lane_code,
		"Command/TransferPositionId": 1001,
	})
	return h2_id


func _park(s: HeadlessSimulator, tt: int, place: String, extra := {}) -> String:
	var g = _graph()
	var dst = _node_ll(g, place)
	var start_code = str(g.nearest_node(float(s._ches[tt].latitude), float(s._ches[tt].longitude)).get("code", ""))
	var m := {
		"Command/Type": RouteContract.COMMAND_REPOSITION_TT,
		"Command/MovementMode": RouteContract.MOVEMENT_MODE_ROAD,
		"Command/DestinationLatitude": dst[0], "Command/DestinationLongitude": dst[1],
		"Command/DestinationPositionCode": place,
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, start_code, place),
		RouteContract.CMD_ROUTE_GRAPH_REVISION: s._configuration_revision,
	}
	for k in extra:
		if typeof(extra[k]) == TYPE_STRING and str(extra[k]) == "__ERASE__":
			m.erase(k)
		else:
			m[k] = extra[k]
	return _send(s, tt, m)


func _results(s: HeadlessSimulator, device: String) -> Array:
	var out: Array = []
	for call in s._mqtt._manager.calls:
		if str(call[0]) == "RESULT" and str(call[1]) == device:
			var d := {}
			for metric in call[2]:
				d[str(metric.name)] = metric.value
			if d.has("Command/Result/Event"):
				out.append(d)
	return out


func _find(s: HeadlessSimulator, event: String, device: String, cmd_id := "") -> Dictionary:
	for r in _results(s, device):
		if str(r.get("Command/Result/Event", "")) == event:
			if cmd_id.is_empty() or str(r.get("Command/Result/CommandId", "")) == cmd_id:
				return r
	return {}


func _events(s: HeadlessSimulator, device: String, cmd_id := "") -> Array:
	var out: Array = []
	for r in _results(s, device):
		if cmd_id.is_empty() or str(r.get("Command/Result/CommandId", "")) == cmd_id:
			out.append(str(r.get("Command/Result/Event", "")))
	return out


func _tt_dist(s: HeadlessSimulator, a: int, b: int) -> float:
	return RoadGraph.distance_m(
		float(s._ches[a].latitude), float(s._ches[a].longitude),
		float(s._ches[b].latitude), float(s._ches[b].longitude)
	)


func _restore_boot(s: HeadlessSimulator, profile := "fast") -> HeadlessSimulator:
	var saved = JSON.parse_string(s._runtime_state_json())
	var doc = _fixture()
	doc.session["scenario_id"] = RouteContract.ROAD_SCENARIO_ID
	doc.projection.layout[RouteContract.BOOTSTRAP_TRUCK_ROUTING]["allow_missing_routes"] = false
	var b = HeadlessSimulator.new()
	b._session_id = str(doc.session.id)
	b._site_id = str(doc.session.site_id)
	b._mqtt._manager = FakeMqttManager.new()
	b._mqtt._connected = true
	b._mqtt_connected = true
	b.configure_timing_profile(profile)
	b._persisted_runtime_state = saved
	b._on_bootstrap_loaded(true, doc, "")
	return b


# ------------------------------------------------------------------------------
# 1. Carried #236 QA m-1, m-2, m-3 and SME tests
# ------------------------------------------------------------------------------
func _test_carried_236_items():
	var tt = TT01
	# QA m-1: missing, null, integer, empty, unknown parking code all fail route_invalid
	# with the exact missing/unknown parking code detail.
	for bad in ["__ERASE__", null, 3, "", "PARK.99"]:
		var s = _sim()
		_place_at(s, tt, "BLOCK01-TL.BAY17", 90.0)
		var lat = float(s._ches[tt].latitude)
		var lon = float(s._ches[tt].longitude)
		_park(s, tt, "PARK.03", {"Command/DestinationPositionCode": bad})
		var f = _find(s, "failed", "TT01")
		_assert(str(f.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID, "QA m-1 bad parking code %s fails route_invalid" % str(bad))
		_assert(str(f.get("Command/Result/Detail", "")) == "reposition_tt destination node code missing or unknown", "QA m-1 detail for %s: %s" % [str(bad), str(f.get("Command/Result/Detail", ""))])
		_assert(not s._active_commands.has(tt), "QA m-1 bad parking code %s not active" % str(bad))
		_step(s, 3)
		_assert(_near(float(s._ches[tt].latitude), lat, 1e-9) and _near(float(s._ches[tt].longitude), lon, 1e-9), "QA m-1 truck stays put for %s" % str(bad))
		_free(s)

	# QA m-2: zero-length parking route must have the right heading (270 deg west in parking).
	for place in ["PARK.03", "PARK.01"]:
		var s_bad = _sim()
		_place_at(s_bad, tt, place, 90.0)
		_park(s_bad, tt, place, {RouteContract.CMD_DESTINATION_ROUTE_EDGES: ""})
		var f_bad = _find(s_bad, "failed", "TT01")
		_assert(str(f_bad.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID, "QA m-2 zero-length parking facing east at %s fails route_invalid" % place)
		_assert(str(f_bad.get("Command/Result/Detail", "")).contains("forbidden_reversal"), "QA m-2 detail forbidden_reversal at %s: %s" % [place, str(f_bad.get("Command/Result/Detail", ""))])
		_free(s_bad)

		var s_ok = _sim()
		_place_at(s_ok, tt, place, 270.0)
		_park(s_ok, tt, place, {RouteContract.CMD_DESTINATION_ROUTE_EDGES: ""})
		_step(s_ok, 2)
		var done = _find(s_ok, "completed", "TT01")
		_assert(not done.is_empty(), "QA m-2 zero-length parking facing west at %s completes" % place)
		_assert(_near(float(s_ok._ches[tt].rotation), 270.0, 1e-6), "QA m-2 zero-length parking ends facing west at %s" % place)
		_free(s_ok)

	# QA m-3: reject reposition_tt unless Command/MovementMode == "road".
	for bad_mode in ["__ERASE__", "rail", null, 1]:
		var s = _sim()
		_place_at(s, tt, "BLOCK01-TL.BAY17", 90.0)
		_park(s, tt, "PARK.03", {"Command/MovementMode": bad_mode})
		var f = _find(s, "failed", "TT01")
		_assert(str(f.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID, "QA m-3 bad MovementMode %s fails route_invalid" % str(bad_mode))
		_assert(not s._active_commands.has(tt), "QA m-3 bad MovementMode %s not active" % str(bad_mode))
		_free(s)

	# SME: disabled parking node is rejected.
	var doc_dis = _fixture()
	for node in doc_dis.projection.layout.route_nodes:
		if str(node.get("code", "")) == "PARK.03":
			node["is_enabled"] = false
	var s_dis = _sim("fast", RouteContract.ROAD_SCENARIO_ID, doc_dis)
	_place_at(s_dis, tt, "BLOCK01-TL.BAY17", 90.0)
	var lat_d = float(s_dis._ches[tt].latitude)
	var lon_d = float(s_dis._ches[tt].longitude)
	_park(s_dis, tt, "PARK.03")
	var f_dis = _find(s_dis, "failed", "TT01")
	_assert(str(f_dis.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID, "SME disabled parking node fails route_invalid")
	_assert(not s_dis._active_commands.has(tt), "SME disabled parking node not active")
	_step(s_dis, 3)
	_assert(_near(float(s_dis._ches[tt].latitude), lat_d, 1e-9) and _near(float(s_dis._ches[tt].longitude), lon_d, 1e-9), "SME disabled parking node truck stays put")
	_free(s_dis)

	# SME: reposition leaves QC and RTG KPIs unchanged (identical crane events/timestamps).
	var crane_snapshots: Array = []
	for with_reposition in [false, true]:
		var s = _sim("fast")
		# Remove other trucks so TT01 drives freely to QC01 -> BLOCK01 -> PARK.01
		for i in range(1, 6):
			s._ches.erase(TT01 + i)
		s._road_traffic.init_from_ches(s._road_graph, s._ches)
		var leg = _tt_leg(s, TT01, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
		_send(s, QC01, {
			"Command/Type": "qc_discharge",
			"Command/HandoffId": leg.handoff_id,
			"Command/CounterpartCheId": TT01,
			"Command/HandoffRole": "giver",
			"Command/ContainerNumber": "MSCU1234567",
			"Command/ContainerVisitId": 101,
		})
		for _i in range(2500):
			_step(s)
			if str(s._active_commands.get(TT01, {}).get("tt_phase", "")) == "driving_to_destination":
				break
		var h2_id = _assign_h2(s, TT01, RTG01, "BLOCK01-TL")
		var bay17 = _node_ll(_graph(), "BLOCK01-TL.BAY17")
		_send(s, RTG01, {
			"Command/Type": "execute_order_leg",
			"Command/HandoffId": h2_id,
			"Command/CounterpartCheId": TT01,
			"Command/HandoffRole": "receiver",
			"Command/TransferPositionCode": "BLOCK01-TL",
			"Command/DestinationLatitude": bay17[0], "Command/DestinationLongitude": bay17[1],
			"Command/DestinationPositionCode": "BLOCK01.17.1.01",
			"Command/ContainerNumber": "MSCU1234567",
			"Command/ContainerVisitId": 101,
		})
		for _i in range(3000):
			_step(s)
			if not s._active_commands.has(TT01) and not s._active_commands.has(QC01) and not s._active_commands.has(RTG01):
				break
		_assert(not _find(s, "completed", "QC01").is_empty(), "SME KPI QC01 completed")
		_assert(not _find(s, "completed", "RTG01").is_empty(), "SME KPI RTG01 completed")
		if with_reposition:
			var p_cmd = _park(s, TT01, "PARK.01")
			for _i in range(3000):
				_step(s)
				if not s._active_commands.has(TT01):
					break
			var p_events = _events(s, "TT01", p_cmd)
			_assert(p_events == ["acknowledged", "started", "completed"], "SME reposition emits no container/handoff events: %s" % str(p_events))
		else:
			_step(s, 50)
		var qc_ev: Array = []
		for r in _results(s, "QC01"):
			qc_ev.append([str(r.get("Command/Result/Event", "")), int(r.get("Sim/TimeMs", 0))])
		var rtg_ev: Array = []
		for r in _results(s, "RTG01"):
			rtg_ev.append([str(r.get("Command/Result/Event", "")), int(r.get("Sim/TimeMs", 0))])
		crane_snapshots.append({"qc": qc_ev, "rtg": rtg_ev})
		_free(s)
	_assert(crane_snapshots[0].qc == crane_snapshots[1].qc, "SME reposition leaves QC KPIs unchanged")
	_assert(crane_snapshots[0].rtg == crane_snapshots[1].rtg, "SME reposition leaves RTG KPIs unchanged")


# ------------------------------------------------------------------------------
# 2. QC queue, 20 m following, passing on ROAD-Q, no reordering
# ------------------------------------------------------------------------------
func _test_qc_queue_and_passing():
	var s = _sim("fast")
	# Dispatch TT01 and TT02 to QC01-L1.01; TT03 stays in parking (overflow).
	# TT04 goes to QC02-L1.01; TT05 stays in parking; TT06 stays in parking.
	var l1 = _tt_leg(s, TT01, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
	var l2 = _tt_leg(s, TT01 + 1, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
	var min_sep := INF
	var saw_tt2_queued := false
	for _i in range(1500):
		_step(s)
		if s._road_traffic.lane_queue("QC01-L1").has(TT01) and s._road_traffic.lane_queue("QC01-L1").has(TT01 + 1):
			var p1_node = _graph().nearest_node(float(s._ches[TT01].latitude), float(s._ches[TT01].longitude), 15.0)
			var p2_node = _graph().nearest_node(float(s._ches[TT01 + 1].latitude), float(s._ches[TT01 + 1].longitude), 15.0)
			var qc_y = _node_ll(_graph(), "QC01-L1.01")[0]
			if abs(float(s._ches[TT01].latitude) - qc_y) < 1e-7 and abs(float(s._ches[TT01 + 1].latitude) - qc_y) < 1e-7:
				min_sep = minf(min_sep, _tt_dist(s, TT01, TT01 + 1))
		var p1 = str(s._active_commands.get(TT01, {}).get("tt_phase", ""))
		var p2 = str(s._active_commands.get(TT01 + 1, {}).get("tt_phase", ""))
		if p1 == "at_source_waiting" and p2 == "driving_to_source" and float(s._ches[TT01 + 1].get("speed_mps", 1.0)) == 0.0:
			saw_tt2_queued = true
			break
	_assert(min_sep >= 19.5, "QC queue maintains >= 20 m spacing, min %.2f m" % min_sep)
	_assert(saw_tt2_queued, "TT02 queues behind TT01 at QC01 with speed 0")
	_assert(not _events(s, "TT02").has("arrived_at_source"), "queued TT02 has NOT reported arrived_at_source")
	_assert(s._road_traffic.lane_queue("QC01-L1") == [TT01, TT01 + 1], "QC01-L1 queue order is [TT01, TT02]: %s" % str(s._road_traffic.lane_queue("QC01-L1")))
	# Even if QC01 is paired with TT02 (behind TT01), Godot never reorders the lane.
	_send(s, QC01, {
		"Command/Type": "qc_discharge",
		"Command/HandoffId": l2.handoff_id,
		"Command/CounterpartCheId": TT01 + 1,
		"Command/HandoffRole": "giver",
		"Command/ContainerNumber": "MSCU2222222",
		"Command/ContainerVisitId": 202,
	})
	_step(s, 30)
	_assert(not _events(s, "TT02").has("arrived_at_source"), "Godot never reorders QC lane for paired back truck")
	_assert(s._road_traffic.lane_queue("QC01-L1") == [TT01, TT01 + 1], "QC01-L1 queue order preserved")

	# Release TT01 (H1 completes) -> TT01 departs westbound, TT02 advances to .01 and arrives.
	s._complete_tt_handoff(TT01, QC01)
	for _i in range(400):
		_step(s)
		if _events(s, "TT02").has("arrived_at_source"):
			break
	_assert(_events(s, "TT02").has("arrived_at_source"), "TT02 advances to .01 and arrives after TT01 leaves")
	_assert(_events(s, "TT02").has("waiting_for_handoff"), "TT02 emits waiting_for_handoff at .01")
	_free(s)

	# Passing on ROAD-Q: TT02 occupies QC02-L1.01; TT01 passes QC02 on ROAD-Q to reach QC01-L1.01.
	var s2 = _sim("fast")
	_place_at(s2, TT01 + 1, "QC02-L1.01", 270.0)
	_tt_leg(s2, TT01, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
	for _i in range(1500):
		_step(s2)
		if _events(s2, "TT01").has("arrived_at_source"):
			break
	_assert(_events(s2, "TT01").has("arrived_at_source"), "TT01 passes occupied QC02 on ROAD-Q and reaches QC01-L1.01")
	_free(s2)


# ------------------------------------------------------------------------------
# 3. Block queue (capacity 2, hold short on ROAD-M, same bay, BLOCK01 give-way)
# ------------------------------------------------------------------------------
func _test_block_queue_and_give_way():
	var s = _sim("fast")
	# Place TT01 at QC01-L1.01, TT02 at QC01-L1.02, TT03 at ROAD-Q.X135, all heading to BLOCK01-TL.BAY17.
	_place_at(s, TT01, "BLOCK01-TL.BAY17", 90.0)
	_place_at(s, TT01 + 1, "ROAD-M.X074", 90.0)
	_place_at(s, TT01 + 2, "ROAD-W.Y157", 90.0)
	# Keep TT01 occupying BLOCK01-TL.BAY17 (waiting at destination for H2).
	var g = _graph()
	var bay17 = _node_ll(g, "BLOCK01-TL.BAY17")
	_send(s, TT01, {
		"Command/DestinationLatitude": bay17[0], "Command/DestinationLongitude": bay17[1],
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: "",
		RouteContract.CMD_ROUTE_GRAPH_REVISION: 1,
	})
	# TT01 completes zero-length destination? Keep TT01 parked as a physical occupant at BAY17.
	_step(s, 2)
	_assert(s._road_traffic.lane_queue("BLOCK01-TL") == [TT01], "TT01 physically occupies BLOCK01-TL")

	# TT02 and TT03 drive to BLOCK01-TL.BAY17 (same bay!).
	for cid in [TT01 + 1, TT01 + 2]:
		var start_c = str(g.nearest_node(float(s._ches[cid].latitude), float(s._ches[cid].longitude)).get("code", ""))
		_send(s, cid, {
			"Command/DestinationLatitude": bay17[0], "Command/DestinationLongitude": bay17[1],
			RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, start_c, "BLOCK01-TL.BAY17"),
			RouteContract.CMD_ROUTE_GRAPH_REVISION: 1,
		})
	var min_sep_12 := INF
	for _i in range(400):
		_step(s)
		min_sep_12 = minf(min_sep_12, _tt_dist(s, TT01, TT01 + 1))
	_assert(min_sep_12 >= 19.5, "Block follower TT02 holds >= 20 m behind TT01 at same bay, min %.2f m" % min_sep_12)
	_assert(not _events(s, "TT02").has("completed"), "Queued TT02 has not arrived/completed at BAY17 while TT01 occupies it")
	_assert(s._road_traffic.lane_queue("BLOCK01-TL").size() == 2, "BLOCK01-TL capacity capped at 2: %s" % str(s._road_traffic.lane_queue("BLOCK01-TL")))
	_assert(not s._road_traffic.lane_queue("BLOCK01-TL").has(TT01 + 2), "3rd truck TT03 holds outside full BLOCK01-TL on ROAD-M")

	# Move TT01 out of BLOCK01-TL via reposition_tt to PARK.01 -> TT02 completes at BAY17, TT03 enters!
	_park(s, TT01, "PARK.01")
	for _i in range(800):
		_step(s)
		if _events(s, "TT02").has("completed") and s._road_traffic.lane_queue("BLOCK01-TL").has(TT01 + 2):
			break
	_assert(_events(s, "TT02").has("completed"), "TT02 advances to BAY17 and completes after TT01 exits")
	_assert(s._road_traffic.lane_queue("BLOCK01-TL").has(TT01 + 2), "TT03 enters BLOCK01-TL once space opens")
	_free(s)

	# BLOCK01 give-way: westbound traffic on ROAD-M has priority over truck entering BLOCK01-TL.
	var s2 = _sim("fast")
	_place_at(s2, TT01, "ROAD-M.X074", 90.0)
	_place_at(s2, TT01 + 1, "ROAD-M.X074", 270.0)
	# Place TT02 15 m east of ROAD-M.X074 heading westbound on ROAD-M toward ROAD-W.Y157.
	var rm074 = _node_ll(g, "ROAD-M.X074")
	var rm306 = _node_ll(g, "ROAD-M.X306")
	var t_frac = 15.0 / RoadGraph.distance_m(rm074[0], rm074[1], rm306[0], rm306[1])
	s2._ches[TT01 + 1]["latitude"] = lerpf(rm074[0], rm306[0], t_frac)
	s2._ches[TT01 + 1]["longitude"] = lerpf(rm074[1], rm306[1], t_frac)
	s2._ches[TT01 + 1]["rotation"] = 270.0
	# Give TT02 an active road command heading west on ROAD-M.
	var r_west = RoadRoute.new()
	r_west.build(g, ["ROAD-M.X306", "ROAD-M.X074", "ROAD-W.Y157"])
	r_west.travelled_m = r_west.distance_of_node("ROAD-M.X074") - 15.0
	s2._active_commands[TT01 + 1] = {
		"command_id": _next_cmd_id(), "command_type": "execute_order_leg",
		"tt_phase": "driving_to_destination", "destination_latitude": rm074[0], "destination_longitude": rm074[1],
		"destination_inventory_position_id": 0,
		"road": {"leg": "destination", "routes": {"destination": ["ROAD-M.X306", "ROAD-M.X074", "ROAD-W.Y157"]}, "follower": r_west.to_dict(), "sources": {"destination": "minitos"}, "fallbacks": [], "distance_m": 0.0},
	}
	# Now send TT01 into BLOCK01-TL from ROAD-M.X074.
	_send(s2, TT01, {
		"Command/DestinationLatitude": bay17[0], "Command/DestinationLongitude": bay17[1],
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, "ROAD-M.X074", "BLOCK01-TL.BAY17"),
		RouteContract.CMD_ROUTE_GRAPH_REVISION: 1,
	})
	_step(s2, 10)
	_assert(not s2._road_traffic.lane_queue("BLOCK01-TL").has(TT01), "BLOCK01 entry gives way to westbound traffic on ROAD-M")
	for _i in range(200):
		_step(s2)
		if s2._road_traffic.lane_queue("BLOCK01-TL").has(TT01):
			break
	_assert(s2._road_traffic.lane_queue("BLOCK01-TL").has(TT01), "TT01 enters BLOCK01-TL once westbound truck clears ROAD-M.X074")
	_free(s2)


# ------------------------------------------------------------------------------
# 4. Deterministic intersection tie-break independent of dictionary order
# ------------------------------------------------------------------------------
func _test_intersection_tie_break():
	var g = _graph()
	var winners: Array = []
	for reverse_order in [false, true]:
		var tr = RoadTraffic.new()
		var ches := {}
		var cmds := {}
		var ids := [TT01 + 1, TT01] if reverse_order else [TT01, TT01 + 1]
		for cid in ids:
			var ll = _node_ll(g, "ROAD-M.X074")
			ches[cid] = {"id": cid, "name": "TT%02d" % (cid - TT01 + 1), "equipment_type": "TT", "latitude": ll[0], "longitude": ll[1], "rotation": 90.0}
			var f = RoadRoute.new()
			f.build(g, ["ROAD-W.Y157", "ROAD-M.X074", "ROAD-M.X306"])
			f.travelled_m = f.distance_of_node("ROAD-M.X074") - 5.0
			cmds[cid] = {"tt_phase": "driving_to_destination", "road": {"follower": f.to_dict()}}
		tr.begin_tick(1000, g, ches, cmds, {})
		winners.append(int(tr.node_reservations.get("ROAD-M.X074", 0)))
	_assert(winners[0] == TT01 and winners[1] == TT01, "Tie-break picks TT01 over TT02 independent of dict order: %s" % str(winners))

	# Through traffic (priority 0) beats lane entry (priority 1) even if lane entry has smaller CHE code.
	var tr2 = RoadTraffic.new()
	var ll2 = _node_ll(g, "ROAD-M.X074")
	var ches2 := {
		TT01: {"id": TT01, "name": "TT01", "equipment_type": "TT", "latitude": ll2[0], "longitude": ll2[1], "rotation": 90.0},
		TT01 + 1: {"id": TT01 + 1, "name": "TT02", "equipment_type": "TT", "latitude": ll2[0], "longitude": ll2[1], "rotation": 270.0},
	}
	var f_enter = RoadRoute.new()
	f_enter.build(g, ["ROAD-W.Y157", "ROAD-M.X074", "BLOCK01-TL.WEST"])
	f_enter.travelled_m = f_enter.distance_of_node("ROAD-M.X074") - 5.0
	var f_through = RoadRoute.new()
	f_through.build(g, ["ROAD-M.X306", "ROAD-M.X074", "ROAD-W.Y157"])
	f_through.travelled_m = f_through.distance_of_node("ROAD-M.X074") - 5.0
	var cmds2 := {
		TT01: {"tt_phase": "driving_to_destination", "road": {"follower": f_enter.to_dict()}},
		TT01 + 1: {"tt_phase": "driving_to_destination", "road": {"follower": f_through.to_dict()}},
	}
	tr2.begin_tick(1000, g, ches2, cmds2, {})
	_assert(int(tr2.node_reservations.get("ROAD-M.X074", 0)) == TT01 + 1, "Through road has priority over lane entry at ROAD-M.X074")


# ------------------------------------------------------------------------------
# 5. RTG interlocks: hoisting/lowering over lane, gantrying, RTG yields to exiting truck
# ------------------------------------------------------------------------------
func _test_rtg_interlocks():
	var g = _graph()
	var bay17 = _node_ll(g, "BLOCK01-TL.BAY17")
	var bay23 = _node_ll(g, "BLOCK01-TL.BAY23")

	# (a) Hoisting/lowering over lane holds passing truck 20 m before RTG01.
	var s = _sim("fast")
	_place_at(s, TT01, "BLOCK01-TL.WEST", 90.0)
	s._ches[RTG01]["latitude"] = bay17[0]
	s._ches[RTG01]["longitude"] = bay17[1]
	s._ches[RTG01]["spreader_offset_m"] = 0.0
	s._active_commands[RTG01] = {
		"command_id": _next_cmd_id(), "command_type": "execute_order_leg",
		"rtg_stack": true, "work_state": RtgStack.PICKING_FROM_TT,
		"spreader": {"phase": SpreaderModel.PHASE_HOIST_UP_LOADED, "laden": true},
	}
	_send(s, TT01, {
		"Command/DestinationLatitude": bay23[0], "Command/DestinationLongitude": bay23[1],
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, "BLOCK01-TL.WEST", "BLOCK01-TL.BAY23"),
		RouteContract.CMD_ROUTE_GRAPH_REVISION: 1,
	})
	_step(s, 300)
	var dist_to_rtg = RoadGraph.distance_m(float(s._ches[TT01].latitude), float(s._ches[TT01].longitude), bay17[0], bay17[1])
	_assert(dist_to_rtg >= 19.5 and not _events(s, "TT01").has("completed"), "Passing truck holds >= 20 m before RTG01 hoisting over lane, dist %.2f m" % dist_to_rtg)
	# Move RTG spreader trolley off the lane -> truck passes and reaches BAY23!
	s._ches[RTG01]["spreader_offset_m"] = 6.0
	s._active_commands[RTG01]["spreader"]["phase"] = SpreaderModel.PHASE_TRAVERSE
	for _i in range(400):
		_step(s)
		if _events(s, "TT01").has("completed"):
			break
	_assert(_events(s, "TT01").has("completed"), "Truck passes under RTG01 once spreader moves off the truck lane")
	_free(s)

	# (b) Gantrying RTG blocks entry into block lane, and RTG yields to already-exiting truck.
	var s2 = _sim("fast")
	_place_at(s2, TT01, "ROAD-M.X074", 90.0)
	s2._ches[RTG01]["latitude"] = bay17[0]
	s2._ches[RTG01]["longitude"] = bay17[1]
	s2._active_commands[RTG01] = {
		"command_id": _next_cmd_id(), "command_type": "execute_order_leg",
		"rtg_stack": true, "work_state": RtgStack.GANTRY_TO_BAY,
		"has_gantry_target": true,
		"gantry_start_lat": bay17[0], "gantry_start_lon": bay17[1],
		"gantry_target_lat": bay23[0], "gantry_target_lon": bay23[1],
		"gantry_start_ms": 0, "gantry_end_ms": 5000, "positioned_at_ms": 5000,
		"gantry_moving": true, "spreader": {},
	}
	_send(s2, TT01, {
		"Command/DestinationLatitude": bay23[0], "Command/DestinationLongitude": bay23[1],
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, "ROAD-M.X074", "BLOCK01-TL.BAY23"),
		RouteContract.CMD_ROUTE_GRAPH_REVISION: 1,
	})
	_step(s2, 20)
	_assert(not s2._road_traffic.lane_queue("BLOCK01-TL").has(TT01), "Truck does not enter BLOCK01-TL while RTG01 is gantrying")
	# Once RTG gantry finishes, TT01 enters and completes.
	s2._active_commands.erase(RTG01)
	for _i in range(600):
		_step(s2)
		if _events(s2, "TT01").has("completed"):
			break
	_assert(_events(s2, "TT01").has("completed"), "Truck enters BLOCK01-TL after RTG01 finishes gantrying")
	_free(s2)

	# (c) RTG does not start gantrying into a truck already exiting under it.
	var s3 = _sim("fast")
	_place_at(s3, TT01, "BLOCK01-TL.BAY17", 90.0)
	s3._ches[RTG01]["latitude"] = bay17[0]
	s3._ches[RTG01]["longitude"] = bay17[1]
	_park(s3, TT01, "PARK.01")
	s3._active_commands[RTG01] = {
		"command_id": _next_cmd_id(), "command_type": "execute_order_leg",
		"rtg_stack": true, "work_state": RtgStack.GANTRY_TO_BAY,
		"has_gantry_target": true,
		"gantry_start_lat": bay17[0], "gantry_start_lon": bay17[1],
		"gantry_target_lat": bay23[0], "gantry_target_lon": bay23[1],
		"gantry_start_ms": s3._clock.now_ms, "gantry_end_ms": s3._clock.now_ms + 3000,
		"positioned_at_ms": s3._clock.now_ms + 3000, "spreader": {},
	}
	var start_gantry_end = int(s3._active_commands[RTG01].gantry_end_ms)
	_step(s3, 10)
	_assert(int(s3._active_commands[RTG01].gantry_end_ms) > start_gantry_end, "RTG01 holds gantry while TT01 exits under it")
	_assert(float(s3._ches[TT01].longitude) > bay17[1], "Unloaded TT01 drives out under held RTG01")
	_free(s3)


# ------------------------------------------------------------------------------
# 6. Checkpoints restore lane occupancy, reservations and queue order
# ------------------------------------------------------------------------------
func _test_checkpoint_restore_queued():
	var s = _sim("fast")
	var g = _graph()
	var bay17 = _node_ll(g, "BLOCK01-TL.BAY17")
	_place_at(s, TT01, "BLOCK01-TL.BAY17", 90.0)
	_place_at(s, TT01 + 1, "ROAD-M.X074", 90.0)
	_place_at(s, TT01 + 2, "ROAD-W.Y157", 90.0)
	for cid in [TT01 + 1, TT01 + 2]:
		var start_c = str(g.nearest_node(float(s._ches[cid].latitude), float(s._ches[cid].longitude)).get("code", ""))
		_send(s, cid, {
			"Command/DestinationLatitude": bay17[0], "Command/DestinationLongitude": bay17[1],
			RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, start_c, "BLOCK01-TL.BAY17"),
			RouteContract.CMD_ROUTE_GRAPH_REVISION: 1,
		})
	_step(s, 180)
	var b = _restore_boot(s, "fast")
	_assert(b._road_traffic.lane_queue("BLOCK01-TL") == s._road_traffic.lane_queue("BLOCK01-TL"), "Checkpoint restores BLOCK01-TL queue order")
	_assert(b._road_traffic.to_dict() == s._road_traffic.to_dict(), "Checkpoint restores full RoadTraffic state")
	# Release TT01 on both simulators and confirm identical trace to completion.
	_park(s, TT01, "PARK.01")
	_park(b, TT01, "PARK.01")
	for _i in range(600):
		_step(s)
		_step(b)
	for cid in [TT01, TT01 + 1, TT01 + 2]:
		_assert(_near(float(s._ches[cid].latitude), float(b._ches[cid].latitude), 1e-10) and _near(float(s._ches[cid].longitude), float(b._ches[cid].longitude), 1e-10), "Restored queued truck %d matches uninterrupted run" % cid)
	_free(b)
	_free(s)


# ------------------------------------------------------------------------------
# 7. W1 warning (scenario-specific, timeouts unchanged)
# ------------------------------------------------------------------------------
func _test_w1_warning():
	var s_road = _sim("realistic", RouteContract.ROAD_SCENARIO_ID)
	var v_road: Array = s_road.timing_margin_violations()
	var has_w1 := false
	for item in v_road:
		if str(item).contains("W1") and str(item).contains("222"):
			has_w1 = true
	_assert(has_w1, "import_2qc_v1 reports W1 road-loop warning: %s" % str(v_road))
	_assert(s_road._tt_no_show_timeout_s == 300 and s_road._leg_stall_timeout_s == 600, "Timeouts remain unchanged (300/600)")
	_free(s_road)

	var s_legacy = _sim("realistic", "import_v1")
	var v_legacy: Array = s_legacy.timing_margin_violations()
	for item in v_legacy:
		_assert(not str(item).contains("222"), "Legacy scenario does not emit road-loop W1 warning: %s" % str(v_legacy))
	_free(s_legacy)


# ------------------------------------------------------------------------------
# 8. Command/Result/StopNodeCode on cancel and D-056 skip
# ------------------------------------------------------------------------------
func _test_stop_node_code_cancel_and_skip():
	var g = _graph()
	# Cancel mid-route: TT01 drives from PARK.01 toward QC01-L1.01, cancel while between ROAD-Q.X250 and ROAD-Q.X224.
	var s = _sim("fast")
	for i in range(1, 6):
		s._ches.erase(TT01 + i)
	s._road_traffic.init_from_ches(s._road_graph, s._ches)
	var leg = _tt_leg(s, TT01, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
	# Step 80 ticks (8 s * 4 m/s = 32 m: past PARK.01 -> ROAD-Q.X250 (25 m), 7 m into ROAD-Q.X250 -> ROAD-Q.X224 (26 m)).
	_step(s, 80)
	_send(s, TT01, {"Command/Type": "cancel", "Command/CancelCommandId": leg.cmd_id})
	var canc = _find(s, "cancelled", "TT01", leg.cmd_id)
	var stop_code = str(canc.get(RouteContract.RESULT_STOP_NODE_CODE, ""))
	_assert(stop_code == "ROAD-Q.X224", "Cancel StopNodeCode is next node ahead ROAD-Q.X224 (never behind), got '%s'" % stop_code)
	_assert(RoadGraph._edge_code_ok(stop_code), "Cancel StopNodeCode satisfies node code grammar")
	_free(s)

	# Physical occupancy kept on cancel inside a working lane.
	var s_occ = _sim("fast")
	_place_at(s_occ, TT01, "QC01-L1.01", 270.0)
	var bay17 = _node_ll(g, "BLOCK01-TL.BAY17")
	var cid_occ = _send(s_occ, TT01, {
		"Command/DestinationLatitude": bay17[0], "Command/DestinationLongitude": bay17[1],
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, "QC01-L1.01", "BLOCK01-TL.BAY17"),
		RouteContract.CMD_ROUTE_GRAPH_REVISION: 1,
	})
	_step(s_occ, 5)
	_send(s_occ, TT01, {"Command/Type": "cancel", "Command/CancelCommandId": cid_occ})
	_assert(s_occ._road_traffic.lane_queue("QC01-L1").has(TT01), "Cancelled truck keeps physical occupancy in QC01-L1")
	_free(s_occ)

	# D-056 skip mid-route: trigger stall skip while driving to source.
	var s_skip = _sim("fast")
	for i in range(1, 6):
		s_skip._ches.erase(TT01 + i)
	s_skip._road_traffic.init_from_ches(s_skip._road_graph, s_skip._ches)
	var l_skip = _tt_leg(s_skip, TT01, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
	_step(s_skip, 80)  # 32 m -> next node ahead is ROAD-Q.X224
	var dist_before_snap = float(s_skip._active_commands[TT01].road.distance_m)
	# Trigger D-056 W1/stall snap inside a skip batch directly as HeadlessSimulator does.
	s_skip._begin_skip_batch({
		"skip_id": "skip-test-1", "wait": "STALL", "step": "tt_drive_to_source",
		"detail": "test skip", "skipped_command_id": l_skip.cmd_id,
		"stuck_since_ms": 0, "handoff_id": l_skip.handoff_id,
	})
	s_skip._snap_tt_to_source(TT01)
	s_skip._end_skip_batch()
	var arr = _find(s_skip, "arrived_at_source", "TT01", l_skip.cmd_id)
	var skip_stop = str(arr.get(RouteContract.RESULT_STOP_NODE_CODE, ""))
	_assert(skip_stop == "ROAD-Q.X224", "D-056 skip StopNodeCode is next node ahead ROAD-Q.X224, got '%s'" % skip_stop)
	_assert(_near(float(s_skip._active_commands[TT01].road.distance_m), dist_before_snap, 1e-6), "D-056 forced snap adds no distance")
	_assert(_near(float(s_skip._ches[TT01].rotation), 270.0, 1.0), "D-056 skip updates truck heading to arrival heading (270 deg)")
	_assert(s_skip._road_traffic.lane_queue("QC01-L1").has(TT01), "D-056 skip updates physical occupancy to QC01-L1 in same tick")
	_free(s_skip)


# ------------------------------------------------------------------------------
# 9. Six-truck + RTG-hold deadlock test (Design §6 #11)
# ------------------------------------------------------------------------------
func _test_six_truck_rtg_deadlock():
	var s = _sim("fast")
	var g = _graph()
	# All 6 trucks start at PARK.01..PARK.06 and execute a full discharge cycle:
	# - TT01, TT02, TT03 serve QC01 -> BLOCK01 (TT01 & TT02 both to BAY17, TT03 to BAY19)
	# - TT04, TT05, TT06 serve QC02 -> BLOCK02 (TT04 & TT05 both to BAY17, TT06 to BAY19)
	# Every truck returns to parking (PARK.01..PARK.06) after H2 completes.
	var jobs := [
		{"tt": TT01 + 0, "qc": QC01, "qc_node": "QC01-L1.01", "rtg": RTG01, "lane": "BLOCK01-TL", "bay": "BLOCK01-TL.BAY17", "slot": "BLOCK01.17.1.01", "park": "PARK.01", "state": "queued_park"},
		{"tt": TT01 + 1, "qc": QC01, "qc_node": "QC01-L1.01", "rtg": RTG01, "lane": "BLOCK01-TL", "bay": "BLOCK01-TL.BAY17", "slot": "BLOCK01.17.2.01", "park": "PARK.02", "state": "queued_park"},
		{"tt": TT01 + 2, "qc": QC01, "qc_node": "QC01-L1.01", "rtg": RTG01, "lane": "BLOCK01-TL", "bay": "BLOCK01-TL.BAY19", "slot": "BLOCK01.19.1.01", "park": "PARK.03", "state": "queued_park"},
		{"tt": TT01 + 3, "qc": QC02, "qc_node": "QC02-L1.01", "rtg": RTG02, "lane": "BLOCK02-TL", "bay": "BLOCK02-TL.BAY17", "slot": "BLOCK02.17.1.01", "park": "PARK.04", "state": "queued_park"},
		{"tt": TT01 + 4, "qc": QC02, "qc_node": "QC02-L1.01", "rtg": RTG02, "lane": "BLOCK02-TL", "bay": "BLOCK02-TL.BAY17", "slot": "BLOCK02.17.2.01", "park": "PARK.05", "state": "queued_park"},
		{"tt": TT01 + 5, "qc": QC02, "qc_node": "QC02-L1.01", "rtg": RTG02, "lane": "BLOCK02-TL", "bay": "BLOCK02-TL.BAY19", "slot": "BLOCK02.19.1.01", "park": "PARK.06", "state": "queued_park"},
	]
	var qc_dispatched := {QC01: 0, QC02: 0}
	var park_assigned := 0
	var park_slots := ["PARK.01", "PARK.02", "PARK.03", "PARK.04", "PARK.05", "PARK.06"]
	var last_progress_tick := {}
	var max_wait_ticks := 0
	var min_lane_sep := INF
	for j in jobs:
		last_progress_tick[int(j.tt)] = 0

	for tick in range(25000):
		# Dispatch from parking respecting QC lane capacity 2 (overflow stays in parking!).
		for j in jobs:
			var tt := int(j.tt)
			if str(j.state) == "queued_park":
				var qc_lane := "QC01-L1" if int(j.qc) == QC01 else "QC02-L1"
				if int(qc_dispatched[int(j.qc)]) < 2 and s._road_traffic.lane_queue(qc_lane).size() < 2:
					var leg = _tt_leg(s, tt, str(j.qc_node), str(j.bay), int(j.qc))
					j["h1_id"] = leg.handoff_id
					j["state"] = "to_qc"
					qc_dispatched[int(j.qc)] = int(qc_dispatched[int(j.qc)]) + 1
					last_progress_tick[tt] = tick
			elif str(j.state) == "to_qc":
				# Pair QC with the truck at the front of its lane once it arrives.
				var cmd = s._active_commands.get(tt, {})
				if str(cmd.get("tt_phase", "")) == "at_source_waiting" and not s._active_commands.has(int(j.qc)):
					_send(s, int(j.qc), {
						"Command/Type": "qc_discharge",
						"Command/HandoffId": str(j.h1_id),
						"Command/CounterpartCheId": tt,
						"Command/HandoffRole": "giver",
						"Command/ContainerNumber": "MSCU%07d" % (1000000 + tt),
						"Command/ContainerVisitId": 500 + tt,
					})
					j["state"] = "at_qc"
					last_progress_tick[tt] = tick
			elif str(j.state) == "at_qc":
				var cmd = s._active_commands.get(tt, {})
				if str(cmd.get("tt_phase", "")) == "driving_to_destination":
					qc_dispatched[int(j.qc)] = maxi(0, int(qc_dispatched[int(j.qc)]) - 1)
					j["state"] = "to_block"
					last_progress_tick[tt] = tick
			elif str(j.state) == "to_block":
				var cmd = s._active_commands.get(tt, {})
				if str(cmd.get("tt_phase", "")) == "at_destination_waiting" and not s._active_commands.has(int(j.rtg)):
					var h2_id = _assign_h2(s, tt, int(j.rtg), str(j.lane))
					var bay_ll = _node_ll(g, str(j.bay))
					_send(s, int(j.rtg), {
						"Command/Type": "execute_order_leg",
						"Command/HandoffId": h2_id,
						"Command/CounterpartCheId": tt,
						"Command/HandoffRole": "receiver",
						"Command/TransferPositionCode": str(j.lane),
						"Command/DestinationLatitude": bay_ll[0], "Command/DestinationLongitude": bay_ll[1],
						"Command/DestinationPositionCode": str(j.slot),
						"Command/ContainerNumber": "MSCU%07d" % (1000000 + tt),
						"Command/ContainerVisitId": 500 + tt,
					})
					j["state"] = "at_block"
					last_progress_tick[tt] = tick
			elif str(j.state) == "at_block":
				if not s._active_commands.has(tt):
					# Leg completed at H2 -> send empty truck to next free FIFO parking place.
					var target_park = park_slots[park_assigned]
					park_assigned += 1
					j["park"] = target_park
					_park(s, tt, target_park)
					j["state"] = "to_park"
					last_progress_tick[tt] = tick
			elif str(j.state) == "to_park":
				if not s._active_commands.has(tt):
					j["state"] = "done"
					last_progress_tick[tt] = tick
			if str(j.state) != "done" and str(j.state) != "queued_park":
				max_wait_ticks = maxi(max_wait_ticks, tick - int(last_progress_tick[tt]))

		_step(s)

		# Check 20 m minimum spacing inside every working lane every tick.
		for lane_id in ["QC01-L1", "QC02-L1", "BLOCK01-TL", "BLOCK02-TL"]:
			var q: Array = s._road_traffic.lane_queue(lane_id)
			for i in range(q.size()):
				if s._road_traffic.entering_lanes.has(int(q[i])):
					continue
				for k in range(i + 1, q.size()):
					if s._road_traffic.entering_lanes.has(int(q[k])):
						continue
					if abs(float(s._ches[int(q[i])].latitude) - float(s._ches[int(q[k])].latitude)) < 1e-7:
						min_lane_sep = minf(min_lane_sep, _tt_dist(s, int(q[i]), int(q[k])))

		var all_done := true
		for j in jobs:
			if str(j.state) != "done":
				all_done = false
				break
		if all_done and not s._active_commands.has(RTG01) and not s._active_commands.has(RTG02):
			break

	for j in jobs:
		_assert(str(j.state) == "done", "Deadlock test: TT%02d finished full cycle and reached parking (state=%s)" % [int(j.tt) - TT01 + 1, str(j.state)])
		var p_node = _node_ll(g, str(j.park))
		_assert(_near(float(s._ches[int(j.tt)].latitude), p_node[0], 1e-6) and _near(float(s._ches[int(j.tt)].longitude), p_node[1], 1e-6), "Deadlock test: TT%02d parked at %s" % [int(j.tt) - TT01 + 1, str(j.park)])
	_assert(s._skips_applied == 0, "Deadlock test: zero skips/stalls (got %d)" % s._skips_applied)
	for j in jobs:
		var dev = "TT%02d" % (int(j.tt) - TT01 + 1)
		_assert(not _events(s, dev).has("failed"), "Deadlock test: %s has no failed/stalled command" % dev)
	_assert(max_wait_ticks < 2000, "Deadlock test: bounded wait (%d ticks < 2000)" % max_wait_ticks)
	_assert(min_lane_sep >= 19.5, "Deadlock test: min working-lane separation >= 20 m (got %.2f m)" % min_lane_sep)
	_free(s)
