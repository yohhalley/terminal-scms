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
	_test_review_holding_and_oncoming()
	_test_review_idle_give_way()
	_test_review_cancel_and_skip_recovery()
	_test_review_rtg_before_truck()
	_test_review_bay_cross_check()
	_test_review_metadata()
	_test_review_wait_warning()
	_test_qa_grouped_junctions()
	_test_qa_zero_separation()
	_test_rear_trucks_served_before_front()
	_test_review_repeated_pooled_cycles()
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


func _xy(lat: float, lon: float) -> Vector2:
	return Vector2(
		deg_to_rad(lon + 102.1677284) * RoadGraph.EARTH_RADIUS_M * cos(deg_to_rad(17.9680731)),
		deg_to_rad(lat - 17.9680731) * RoadGraph.EARTH_RADIUS_M
	)


func rm_lat(g: RoadGraph) -> float:
	return float(_node_ll(g, "ROAD-M.X074")[0])


func rm_lon(g: RoadGraph) -> float:
	return float(_node_ll(g, "ROAD-M.X074")[1])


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
	_assert(not str(f_dis.get("Command/Result/Detail", "")).is_empty(), "SME disabled parking node reports a detail message")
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
	var entered_qc02 := false
	var qc02_lat: float = _node_ll(_graph(), "QC02-L1.01")[0]
	var apron_lat: float = _node_ll(_graph(), "ROAD-Q.X224")[0]
	var lat_scale := absf(qc02_lat - apron_lat) / 25.0
	for _i in range(1500):
		_step(s2)
		var px := _xy(float(s2._ches[TT01].latitude), float(s2._ches[TT01].longitude))
		if s2._road_traffic.lane_queue("QC02-L1").has(TT01) or (px.x >= 184.0 and px.x <= 224.0 and (float(s2._ches[TT01].latitude) - apron_lat) / lat_scale > 1.0):
			entered_qc02 = true
		if _events(s2, "TT01").has("arrived_at_source"):
			break
	_assert(not entered_qc02, "TT01 never enters QC02-L1 while passing QC02")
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
	var hold3 := _xy(float(s._ches[TT01 + 2].latitude), float(s._ches[TT01 + 2].longitude))
	var junction := _xy(rm_lat(g), rm_lon(g))
	_assert(hold3.distance_to(junction) >= 19.9 and _near(hold3.y, junction.y, 0.2), "3rd truck holds at least 20 m before ROAD-M junction, at %s" % str(hold3))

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
	_place_at(s2, TT01, "ROAD-W.Y157", 90.0)
	_place_at(s2, TT01 + 1, "ROAD-M.X074", 270.0)
	# Place TT02 15 m east of ROAD-M.X074 heading westbound on ROAD-M toward ROAD-W.Y157.
	var rm074 = _node_ll(g, "ROAD-M.X074")
	var rm306 = _node_ll(g, "ROAD-M.X306")
	var t_frac = 35.0 / RoadGraph.distance_m(rm074[0], rm074[1], rm306[0], rm306[1])
	s2._ches[TT01 + 1]["latitude"] = lerpf(rm074[0], rm306[0], t_frac)
	s2._ches[TT01 + 1]["longitude"] = lerpf(rm074[1], rm306[1], t_frac)
	s2._ches[TT01 + 1]["rotation"] = 270.0
	# Give TT02 an active road command heading west on ROAD-M.
	var r_west = RoadRoute.new()
	r_west.build(g, ["ROAD-M.X306", "ROAD-M.X074", "ROAD-W.Y157"])
	r_west.travelled_m = r_west.distance_of_node("ROAD-M.X074") - 35.0
	s2._active_commands[TT01 + 1] = {
		"command_id": _next_cmd_id(), "command_type": "execute_order_leg",
		"tt_phase": "driving_to_destination", "destination_latitude": rm074[0], "destination_longitude": rm074[1],
		"destination_inventory_position_id": 0,
		"road": {"leg": "destination", "routes": {"destination": ["ROAD-M.X306", "ROAD-M.X074", "ROAD-W.Y157"]}, "follower": r_west.to_dict(), "sources": {"destination": "minitos"}, "fallbacks": [], "distance_m": 0.0},
	}
	# TT01 drives east from ROAD-W.Y157 towards BLOCK01-TL.
	_send(s2, TT01, {
		"Command/DestinationLatitude": bay17[0], "Command/DestinationLongitude": bay17[1],
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, "ROAD-W.Y157", "BLOCK01-TL.BAY17"),
		RouteContract.CMD_ROUTE_GRAPH_REVISION: 1,
	})
	_step(s2, 30)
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
		if str(item).contains("W1") and str(item).contains("(294 s"):
			has_w1 = true
	_assert(has_w1, "import_2qc_v1 reports W1 road-loop warning: %s" % str(v_road))
	_assert(s_road._tt_no_show_timeout_s == 300 and s_road._leg_stall_timeout_s == 600, "Timeouts remain unchanged (300/600)")
	_free(s_road)

	var s_legacy = _sim("realistic", "import_v1")
	var v_legacy: Array = s_legacy.timing_margin_violations()
	for item in v_legacy:
		_assert(not str(item).contains("(294 s"), "Legacy scenario does not emit road-loop W1 warning: %s" % str(v_legacy))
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
	_assert(_find(s, "cancelled", "TT01", leg.cmd_id).is_empty(), "Cancel between nodes completes only after reaching the stop node")
	for _i in range(100):
		_step(s)
		if not s._active_commands.has(TT01):
			break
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
	_assert(skip_stop == "QC01-L1.01", "D-056 skip StopNodeCode is the actual leg end QC01-L1.01, got '%s'" % skip_stop)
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


## PR #241 SME and TL review regressions.
func _dev(tt: int) -> String:
	return "TT%02d" % (tt - TT01 + 1)


func _pos(s, tt: int) -> Vector2:
	return _xy(float(s._ches[tt].latitude), float(s._ches[tt].longitude))


func _at(code: String) -> Vector2:
	var p = _node_ll(_graph(), code)
	return _xy(float(p[0]), float(p[1]))


func _keep(s, keep: Array):
	for i in range(6):
		var tt: int = TT01 + i
		if not keep.has(tt) and s._ches.has(tt):
			s._ches.erase(tt)
	s._road_traffic.init_from_ches(s._road_graph, s._ches)


func _drive(s, tt: int, target: String, start_override := "") -> String:
	var g = _graph()
	var dst = _node_ll(g, target)
	var start := start_override
	if start.is_empty():
		start = str(g.nearest_node(float(s._ches[tt].latitude), float(s._ches[tt].longitude)).get("code", ""))
	return _send(s, tt, {
		"Command/DestinationLatitude": dst[0], "Command/DestinationLongitude": dst[1],
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, start, target),
		RouteContract.CMD_ROUTE_GRAPH_REVISION: s._configuration_revision,
	})


func _cancel(s, tt: int, cmd_id: String) -> String:
	return _send(s, tt, {"Command/Type": "cancel", "Command/CancelCommandId": cmd_id})


func _until(s, tt: int, event: String, cmd_id := "", limit := 4000) -> Dictionary:
	for _i in range(limit):
		var found = _find(s, event, _dev(tt), cmd_id)
		if not found.is_empty():
			return found
		_step(s)
	return _find(s, event, _dev(tt), cmd_id)


func _node_at(s, tt: int) -> String:
	return str(_graph().nearest_node(float(s._ches[tt].latitude), float(s._ches[tt].longitude)).get("code", ""))


func _test_review_holding_and_oncoming():
	for block in [1, 2]:
		var s = _sim("fast")
		_keep(s, [TT01, TT01 + 1, TT01 + 2, TT01 + 3])
		var lane: String = "BLOCK0%d-TL" % block
		_place_at(s, TT01, lane + ".BAY17", 90.0)
		_place_at(s, TT01 + 1, lane + ".BAY09", 90.0)
		# BAY09 is 25.8 m behind BAY17.
		_place_at(s, TT01 + 2, "ROAD-W.Y157", 90.0)
		_place_at(s, TT01 + 3, "ROAD-M.X306", 270.0)
		_drive(s, TT01 + 2, lane + ".BAY09")
		_step(s, 400)
		var waiting := _pos(s, TT01 + 2)
		var junction := _at("ROAD-M.X074")
		_assert(waiting.distance_to(junction) >= 19.9 and _near(waiting.y, junction.y, 0.2),
			"%s: third truck waits 20 m before the junction, got %s" % [lane, str(waiting)])
		_assert(not s._road_traffic.lane_queue(lane).has(TT01 + 2), "%s: third truck stays outside full lane" % lane)

		# Oncoming truck travels to the junction that the waiting truck left clear.
		var opposing := _drive(s, TT01 + 3, "ROAD-M.X074")
		var min_sep := INF
		var reached := false
		for _i in range(1500):
			_step(s)
			min_sep = minf(min_sep, _tt_dist(s, TT01 + 2, TT01 + 3))
			if not _find(s, "completed", _dev(TT01 + 3), opposing).is_empty():
				reached = true
				break
		_assert(reached, "%s: oncoming truck reaches and crosses towards the clear junction" % lane)
		_assert(min_sep >= 19.9, "%s: oncoming truck keeps >= 20 m from waiting truck (min %.2f m)" % [lane, min_sep])
		_free(s)

	# The TL case: an oncoming truck tries to drive through the junction while
	# another truck waits for a full block lane.
	var st = _sim("fast")
	_keep(st, [TT01, TT01 + 1, TT01 + 2, TT01 + 3])
	_place_at(st, TT01, "BLOCK01-TL.BAY17", 90.0)
	_place_at(st, TT01 + 1, "BLOCK01-TL.BAY09", 90.0)
	_place_at(st, TT01 + 2, "ROAD-W.Y157", 90.0)
	_place_at(st, TT01 + 3, "BLOCK02-TL.BAY23", 90.0)
	_drive(st, TT01 + 2, "BLOCK01-TL.BAY09")
	_step(st, 400)
	var crossing := _drive(st, TT01 + 3, "ROAD-W.Y157")
	var crossing_min := INF
	var crossing_west := INF
	for _i in range(1600):
		_step(st)
		crossing_min = minf(crossing_min, _tt_dist(st, TT01 + 2, TT01 + 3))
		crossing_west = minf(crossing_west, _pos(st, TT01 + 3).x if absf(_pos(st, TT01 + 3).y - 157.0) < 0.5 else INF)
	_assert(st._active_commands.has(TT01 + 3) and str(st._active_commands[TT01 + 3].command_id) == crossing,
		"Oncoming truck waits while the opposing truck holds for the full block lane")
	_assert(crossing_west <= _at("ROAD-M.X074").x + 0.1, "Oncoming truck approaches the junction on ROAD-M")
	_assert(crossing_min >= 19.9, "Oncoming truck crossing the block junction keeps >= 20 m from the waiting truck (min %.2f m)" % crossing_min)
	_free(st)

	# Oncoming traffic must also stop for an idle truck on the through road.
	var so = _sim("fast")
	_keep(so, [TT01, TT01 + 1])
	_place_at(so, TT01, "ROAD-M.X074", 90.0)
	_place_at(so, TT01 + 1, "ROAD-M.X306", 270.0)
	_drive(so, TT01 + 1, "ROAD-W.Y157")
	var idle_min := INF
	for _i in range(1000):
		_step(so)
		idle_min = minf(idle_min, _tt_dist(so, TT01, TT01 + 1))
	_assert(idle_min >= 19.9, "Oncoming truck stops >= 20 m before an idle opposing truck (min %.2f m)" % idle_min)
	_place_at(so, TT01, "BLOCK02-TL.BAY17", 90.0)
	var continued = _until(so, TT01 + 1, "completed")
	_assert(not continued.is_empty(), "Oncoming truck continues after the opposing truck leaves")
	_free(so)

	for qc in [1, 2]:
		var sq = _sim("fast")
		var target: String = "QC0%d-L1.01" % qc
		_tt_leg(sq, TT01, target, "BLOCK01-TL.BAY17", qc)
		_tt_leg(sq, TT01 + 1, target, "BLOCK01-TL.BAY17", qc)
		var initial := _pos(sq, TT01 + 2)
		var third = _tt_leg(sq, TT01 + 2, target, "BLOCK01-TL.BAY17", qc)
		var stayed := true
		for _i in range(1500):
			_step(sq)
			if _pos(sq, TT01 + 2).distance_to(initial) > 0.05:
				stayed = false
		_assert(stayed, "QC0%d: third truck waits in parking, got %s" % [qc, str(_pos(sq, TT01 + 2))])
		_assert(sq._active_commands.has(TT01 + 2), "QC0%d: waiting third truck keeps its accepted command" % qc)
		_assert(sq._road_traffic.lane_queue("QC0%d-L1" % qc).size() == 2, "QC0%d: capacity remains two" % qc)

		# Checkpoint while waiting in parking.
		var restored = _restore_boot(sq)
		_assert(restored._road_traffic.to_dict() == sq._road_traffic.to_dict(), "QC0%d: checkpoint restores dispatch reservation and waiting truck" % qc)
		_free(restored)

		if sq._active_commands.has(TT01) and str(sq._active_commands[TT01].get("tt_phase", "")) == "at_source_waiting":
			sq._complete_tt_handoff(TT01, qc)
		var arrived := false
		for _i in range(5000):
			_step(sq)
			if sq._active_commands.has(TT01 + 1) and str(sq._active_commands[TT01 + 1].get("tt_phase", "")) == "at_source_waiting":
				sq._complete_tt_handoff(TT01 + 1, qc)
			if not _find(sq, "arrived_at_source", _dev(TT01 + 2), str(third.cmd_id)).is_empty():
				arrived = true
				break
		_assert(arrived, "QC0%d: third truck reaches the QC after a place is released" % qc)
		_free(sq)

	# Full parking: add a seventh truck only for this defensive capacity case.
	var sp = _sim("fast")
	var extra: int = TT01 + 6
	sp._ches[extra] = (sp._ches[TT01] as Dictionary).duplicate(true)
	sp._ches[extra]["id"] = extra
	sp._ches[extra]["name"] = "TT07"
	_place_at(sp, extra, "BLOCK02-TL.BAY17", 90.0)
	var start_park := _pos(sp, extra)
	_park(sp, extra, "PARK.06")
	var apron_wait := false
	for _i in range(1800):
		_step(sp)
		var p := _pos(sp, extra)
		if absf(p.y - 215.0) < 1.0 and float(sp._ches[extra].get("speed_mps", 0.0)) == 0.0:
			apron_wait = true
	_assert(_pos(sp, extra).distance_to(start_park) < 0.05, "Full parking: returning truck waits at its starting block, got %s" % str(_pos(sp, extra)))
	_assert(not apron_wait, "Full parking: returning truck never waits on ROAD-Q")
	_free(sp)


func _test_review_idle_give_way():
	var s = _sim("fast")
	_keep(s, [TT01, TT01 + 1])
	_place_at(s, TT01, "ROAD-W.Y157", 90.0)
	_place_at(s, TT01 + 1, "ROAD-M.X306", 270.0)
	var a := _node_ll(_graph(), "ROAD-M.X074")
	# Idle westbound truck 15 m east of the entry junction.
	s._ches[TT01 + 1]["latitude"] = float(a[0])
	s._ches[TT01 + 1]["longitude"] = float(a[1]) + rad_to_deg(15.0 / (RoadGraph.EARTH_RADIUS_M * cos(deg_to_rad(float(a[0])))))
	_drive(s, TT01, "BLOCK01-TL.BAY17")
	_step(s, 300)
	_assert(not s._road_traffic.lane_queue("BLOCK01-TL").has(TT01), "BLOCK01 entry gives way to an idle westbound truck")
	_assert(_pos(s, TT01).distance_to(_at("ROAD-M.X074")) >= 19.9, "Giving-way truck holds 20 m before the junction")
	_place_at(s, TT01 + 1, "ROAD-W.Y157", 270.0)
	var done = _until(s, TT01, "completed")
	_assert(not done.is_empty(), "Truck enters BLOCK01 after idle westbound truck moves away")
	_free(s)


func _test_review_cancel_and_skip_recovery():
	var s = _sim("fast")
	_keep(s, [TT01])
	var leg = _tt_leg(s, TT01, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
	_step(s, 80)
	var before := _pos(s, TT01)
	var cancel_id := _cancel(s, TT01, str(leg.cmd_id))
	_step(s, 5)
	_assert(_pos(s, TT01).x < before.x and _pos(s, TT01).x >= _at("ROAD-Q.X224").x - 0.05, "Cancelled truck drives forward towards the next node")
	var restored = _restore_boot(s)
	_free(s)
	s = restored
	# Restore may recreate bootstrap trucks that the isolated test removed.
	for i in range(1, 6):
		s._ches.erase(TT01 + i)
	var park_q: Array = s._road_traffic.lane_queues.get("PARK", [])
	for i in range(1, 6):
		park_q.erase(TT01 + i)
	var duplicate := _cancel(s, TT01, str(leg.cmd_id))
	var cancelled = _until(s, TT01, "cancelled", str(leg.cmd_id), 300)
	_assert(not cancelled.is_empty(), "Cancellation completes after checkpoint restore")
	var stop_code := str(cancelled.get(RouteContract.RESULT_STOP_NODE_CODE, ""))
	_assert(stop_code == "ROAD-Q.X224" and _node_at(s, TT01) == stop_code, "Cancelled truck ends on reported StopNodeCode, got '%s' at '%s'" % [stop_code, _node_at(s, TT01)])
	_assert(_near(float(cancelled.get(RouteContract.RESULT_ROUTE_DISTANCE_M, -1.0)), 51.0, 0.1), "Cancelled distance includes the drive to the stop node: %s" % str(cancelled.get(RouteContract.RESULT_ROUTE_DISTANCE_M)))
	_assert(s._command_outcomes.has(cancel_id) and s._command_outcomes.has(duplicate), "Repeated cancellation is recorded for replay")
	if not stop_code.is_empty():
		var next = _tt_leg(s, TT01, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
		var arrived = _until(s, TT01, "arrived_at_source", str(next.cmd_id))
		_assert(not arrived.is_empty(), "Next route starts from cancellation StopNodeCode and arrives")

		s._complete_tt_handoff(TT01, QC01)
		_step(s, 20)
		s._begin_skip_batch({
			"skip_id": "skip-review-2", "wait": "STALL", "step": "tt_drive_to_destination",
			"detail": "test skip", "skipped_command_id": next.cmd_id,
			"stuck_since_ms": 0, "handoff_id": next.handoff_id,
		})
		var distance_before := float(s._active_commands[TT01].road.distance_m)
		s._snap_tt_to_destination(TT01)
		s._end_skip_batch()
		var skip = _find(s, "arrived_at_destination", "TT01", str(next.cmd_id))
		var skip_code := str(skip.get(RouteContract.RESULT_STOP_NODE_CODE, ""))
		_assert(skip_code == "BLOCK01-TL.BAY17" and _node_at(s, TT01) == skip_code, "Skip reports actual end node, got '%s'" % skip_code)
		_assert(_near(float(s._active_commands[TT01].road.distance_m), distance_before, 1e-6), "Skip adds no distance")
		_cancel(s, TT01, str(next.cmd_id))
		_assert(not s._active_commands.has(TT01), "Cancel on a node completes immediately")
		if not skip_code.is_empty():
			var dest = _node_ll(_graph(), "PARK.01")
			var park_id := _park(s, TT01, "PARK.01", {
				RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(_graph(), skip_code, "PARK.01"),
				"Command/DestinationLatitude": dest[0], "Command/DestinationLongitude": dest[1],
			})
			_assert(not _until(s, TT01, "completed", park_id).is_empty(), "Next route starts from skip StopNodeCode and completes")
	_free(s)

	# Cancelling an undispatched overflow truck releases no other truck's place.
	var sw = _sim("fast")
	_tt_leg(sw, TT01, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
	_tt_leg(sw, TT01 + 1, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
	var w = _tt_leg(sw, TT01 + 2, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01)
	_cancel(sw, TT01 + 2, str(w.cmd_id))
	_assert(not _find(sw, "cancelled", _dev(TT01 + 2), str(w.cmd_id)).is_empty(), "Overflow truck waiting in parking cancels immediately")
	_assert(sw._road_traffic.lane_queue("QC01-L1").size() == 2, "Cancelling overflow truck preserves the other two QC reservations")
	_free(sw)


func _test_review_rtg_before_truck():
	for phase in [SpreaderModel.PHASE_HOIST_DOWN_SOURCE, SpreaderModel.PHASE_LOWER]:
		var s = _sim("fast")
		_keep(s, [TT01, TT01 + 1])
		_place_at(s, TT01, "ROAD-M.X074", 90.0)
		_place_at(s, TT01 + 1, "BLOCK02-TL.WEST", 90.0)
		var bay := _node_ll(_graph(), "BLOCK01-TL.BAY17")
		s._ches[RTG01]["latitude"] = bay[0]
		s._ches[RTG01]["longitude"] = bay[1]
		s._ches[RTG01]["spreader_offset_m"] = 0.0
		s._active_commands[RTG01] = {
			"command_id": _next_cmd_id(), "command_type": "execute_order_leg",
			"rtg_stack": true, "work_state": RtgStack.PICKING_FROM_TT,
			"spreader": {"phase": phase, "laden": false},
		}
		var cid := _drive(s, TT01, "BLOCK01-TL.BAY17")
		var done = _until(s, TT01, "completed", cid, 800)
		_assert(not done.is_empty() and _node_at(s, TT01) == "BLOCK01-TL.BAY17",
			"Truck reaches its own transfer point while RTG is already %s" % str(phase))
		_free(s)

	# Actual RTG command arrives before the truck.
	var s2 = _sim("realistic")
	_keep(s2, [TT01])
	_place_at(s2, TT01, "QC01-L1.01", 270.0)
	var bay2 := _node_ll(_graph(), "BLOCK01-TL.BAY17")
	s2._ches[RTG01]["latitude"] = bay2[0]
	s2._ches[RTG01]["longitude"] = bay2[1]
	var cid2 := _drive(s2, TT01, "BLOCK01-TL.BAY17")
	if s2._active_commands.has(TT01):
		s2._active_commands[TT01]["tt_phase"] = "driving_to_destination"
	var h2 := _assign_h2(s2, TT01, RTG01, "BLOCK01-TL")
	var rtg_cmd := _send(s2, RTG01, {
		"Command/Type": "execute_order_leg",
		"Command/HandoffId": h2,
		"Command/CounterpartCheId": TT01,
		"Command/HandoffRole": "receiver",
		"Command/TransferPositionCode": "BLOCK01-TL",
		"Command/DestinationLatitude": bay2[0], "Command/DestinationLongitude": bay2[1],
		"Command/DestinationPositionCode": "BLOCK01.17.1.01",
		"Command/ContainerNumber": "MSCU1000005",
		"Command/ContainerVisitId": 505,
	})
	_assert(s2._active_commands.has(RTG01), "RTG command sent before the truck is accepted: %s" % str(_results(s2, "RTG01")))
	var reached := false
	for _i in range(12000):
		_step(s2)
		if _node_at(s2, TT01) == "BLOCK01-TL.BAY17":
			reached = true
			break
	_assert(reached, "Truck reaches transfer point when actual RTG command arrived first (%s, %s)" % [cid2, rtg_cmd])
	_free(s2)


func _add_layout(s, shift_bay := 0):
	var grids: Array = []
	var piles: Array = []
	for block in [1, 2]:
		grids.append({"id": block, "name": "BLOCK0%d" % block, "max_bays": 25, "max_rows": 2, "max_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"})
		for bay in range(9, 26, 2):
			var p = _node_ll(_graph(), "BLOCK0%d-TL.BAY%02d" % [block, bay])
			var shift := 6.458 if bay == shift_bay else 0.0
			piles.append({
				"storage_grid_id": block, "bay": bay, "bay_name": str(bay), "row": 1,
				"latitude": float(p[0]) + rad_to_deg(10.0 / RoadGraph.EARTH_RADIUS_M),
				"longitude": float(p[1]) + rad_to_deg(shift / (RoadGraph.EARTH_RADIUS_M * cos(deg_to_rad(float(p[0]))))),
			})
	s._rtg_layout = preload("res://source/headless/RtgLayout.gd").from_projection({"layout": {"storage_grids": grids, "piles": piles}})


func _send_rtg(s, h2: String, tt: int, slot: String) -> String:
	var bay := _node_ll(_graph(), "BLOCK01-TL.BAY17")
	return _send(s, RTG01, {
		"Command/Type": "execute_order_leg",
		"Command/HandoffId": h2,
		"Command/CounterpartCheId": tt,
		"Command/HandoffRole": "receiver",
		"Command/TransferPositionCode": "BLOCK01-TL",
		"Command/DestinationLatitude": bay[0], "Command/DestinationLongitude": bay[1],
		"Command/DestinationPositionCode": slot,
		"Command/ContainerNumber": "MSCU1000005",
		"Command/ContainerVisitId": 505,
	})


func _test_review_bay_cross_check():
	var s = _sim("fast")
	_keep(s, [TT01])
	_place_at(s, TT01, "ROAD-M.X074", 90.0)
	_add_layout(s)
	var ok := _drive(s, TT01, "BLOCK01-TL.BAY17")
	_assert(s._active_commands.has(TT01), "Bay-aligned truck destination is accepted: %s" % str(_results(s, "TT01")))
	if s._active_commands.has(TT01):
		s._active_commands[TT01]["tt_phase"] = "driving_to_destination"
		var h2 := _assign_h2(s, TT01, RTG01, "BLOCK01-TL")
		var bad := _send_rtg(s, h2, TT01, "BLOCK01.19.1.01")
		var failed = _find(s, "failed", "RTG01", bad)
		_assert(str(failed.get("Command/Result/Detail", "")).contains("bay mismatch"), "RTG command for a different bay is rejected: %s" % str(failed))
		var good := _send_rtg(s, h2, TT01, "BLOCK01.17.1.01")
		_assert(s._active_commands.has(RTG01) and _find(s, "failed", "RTG01", good).is_empty(), "RTG command for the same bay is accepted")
		_assert(s._active_commands.has(TT01) and str(s._active_commands[TT01].command_id) == ok, "Rejected RTG command leaves truck command active")
	_free(s)

	var sm = _sim("fast")
	_keep(sm, [TT01])
	_place_at(sm, TT01, "ROAD-M.X074", 90.0)
	_add_layout(sm, 17)
	var start := _pos(sm, TT01)
	var mismatch := _drive(sm, TT01, "BLOCK01-TL.BAY17")
	var f = _find(sm, "failed", "TT01", mismatch)
	_assert(str(f.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID and str(f.get("Command/Result/Detail", "")).contains("bay mismatch"),
		"Truck destination away from RtgLayout bay centre is rejected: %s" % str(f))
	_step(sm, 5)
	_assert(not sm._active_commands.has(TT01) and _pos(sm, TT01).distance_to(start) < 0.01, "Mismatched bay command does not move the truck")
	_free(sm)

	# RTG command first, then a truck command for the same container.
	var sr = _sim("fast")
	_keep(sr, [TT01])
	_add_layout(sr)
	_send_rtg(sr, _next_handoff_id(), TT01, "BLOCK01.19.1.01")
	_assert(sr._active_commands.has(RTG01), "Earlier RTG command is accepted")
	var late = _tt_leg(sr, TT01, "QC01-L1.01", "BLOCK01-TL.BAY17", QC01, {"Command/ContainerVisitId": 505})
	var lf = _find(sr, "failed", "TT01", str(late.cmd_id))
	_assert(str(lf.get("Command/Result/Detail", "")).contains("bay mismatch"), "Truck command is rejected when earlier RTG command names another bay: %s" % str(lf))
	_free(sr)


func _test_review_metadata():
	var s = _sim("fast")
	s._ches[RTG01]["name"] = "CRANE-A"
	_assert(s._rtg_block_lane(s._ches[RTG01]) == "BLOCK01-TL", "RTG lane comes from its served block, independent of RTG name")
	s._ches[RTG01]["block_code"] = "BLOCK02"
	_assert(s._rtg_block_lane(s._ches[RTG01]) == "BLOCK02-TL", "Moving an RTG to another block changes its lane")
	_free(s)

	var doc = _fixture()
	for n in doc.projection.layout.route_nodes:
		if str(n.code).begins_with("BLOCK02-TL."):
			n.metadata["block_code"] = "YARD9"
		if str(n.code) == "BLOCK01-TL.WEST":
			n.metadata["give_way"] = false
	for e in doc.projection.layout.route_edges:
		if str(e.code) == "BLOCK01-TL.ENTER":
			e.metadata["give_way"] = false
	var sc = _sim("fast", RouteContract.ROAD_SCENARIO_ID, doc)
	sc._ches[RTG01]["block_code"] = "YARD9"
	_assert(sc._rtg_block_lane(sc._ches[RTG01]) == "BLOCK02-TL", "Explicit lane metadata maps a block to its RTG lane")

	if sc._road_graph.has_method("lane_give_way"):
		_assert((sc._road_graph.call("lane_give_way", "BLOCK01-TL") as Dictionary).is_empty(), "Lane metadata can disable give-way")
		var g = _graph()
		_assert(not (g.call("lane_give_way", "BLOCK01-TL") as Dictionary).is_empty(), "Left turn across opposing traffic gives way by default")
		_assert((g.call("lane_give_way", "BLOCK02-TL") as Dictionary).is_empty(), "Right turn into a block does not give way")
	else:
		_assert(false, "Road graph derives give-way rules from lane geometry")
	_free(sc)


func _test_review_wait_warning():
	var s = _sim("fast")
	_keep(s, [TT01, TT01 + 1, TT01 + 2])
	_place_at(s, TT01, "BLOCK02-TL.BAY17", 90.0)
	_place_at(s, TT01 + 1, "BLOCK02-TL.BAY09", 90.0)
	_place_at(s, TT01 + 2, "ROAD-W.Y157", 90.0)
	_drive(s, TT01 + 2, "BLOCK02-TL.BAY09")
	_step(s, 1500)
	var warnings = s.get("_road_wait_warnings")
	_assert(warnings is Array and warnings.size() == 1, "A truck waiting 120 s produces one early warning: %s" % str(warnings))
	_assert(s._tt_no_show_timeout_s == 300 and s._leg_stall_timeout_s == 600, "Early warning does not change timeouts")
	# Lower only this test simulator's no-show timeout to expose the W4 bound.
	var original_no_show = s._tt_no_show_timeout_s
	s._tt_no_show_timeout_s = 200
	var margins: Array = s.timing_margin_violations()
	s._tt_no_show_timeout_s = original_no_show
	var w4 := false
	var w1 := false
	var expected_w1 := int(ceil(646.13534 / float(s._default_speed_mps))) + int(s._qc_wait_s.hold[1])
	for item in margins:
		if str(item).contains("W4 (150 s"):
			w4 = true
		if str(item).contains("W1") and str(item).contains("(%d s" % expected_w1):
			w1 = true
	_assert(w1, "Fast-profile W1 includes longest return through parking and queue time: %s" % str(margins))
	_assert(w4, "Road scenario uses its longest road drive for the RTG waiting margin: %s" % str(margins))
	_free(s)


func _test_review_repeated_pooled_cycles():
	var s = _sim("fast")
	var g = _graph()
	var cancelled_mid_lane := false
	var rtg_predispatched := false
	var assignments := {}
	for cycle in range(3):
		var jobs := [
			{"tt": TT01 + 0, "qc": QC01, "qc_node": "QC01-L1.01", "rtg": RTG01, "lane": "BLOCK01-TL", "bay": "BLOCK01-TL.BAY17", "slot": "BLOCK01.17.1.01", "park": "PARK.01", "state": "queued_park"},
			{"tt": TT01 + 1, "qc": QC01, "qc_node": "QC01-L1.01", "rtg": RTG01, "lane": "BLOCK01-TL", "bay": "BLOCK01-TL.BAY17", "slot": "BLOCK01.17.2.01", "park": "PARK.02", "state": "queued_park"},
			{"tt": TT01 + 2, "qc": QC01, "qc_node": "QC01-L1.01", "rtg": RTG01, "lane": "BLOCK01-TL", "bay": "BLOCK01-TL.BAY19", "slot": "BLOCK01.19.1.01", "park": "PARK.03", "state": "queued_park"},
			{"tt": TT01 + 3, "qc": QC02, "qc_node": "QC02-L1.01", "rtg": RTG02, "lane": "BLOCK02-TL", "bay": "BLOCK02-TL.BAY17", "slot": "BLOCK02.17.1.01", "park": "PARK.04", "state": "queued_park"},
			{"tt": TT01 + 4, "qc": QC02, "qc_node": "QC02-L1.01", "rtg": RTG02, "lane": "BLOCK02-TL", "bay": "BLOCK02-TL.BAY17", "slot": "BLOCK02.17.2.01", "park": "PARK.05", "state": "queued_park"},
			{"tt": TT01 + 5, "qc": QC02, "qc_node": "QC02-L1.01", "rtg": RTG02, "lane": "BLOCK02-TL", "bay": "BLOCK02-TL.BAY19", "slot": "BLOCK02.19.1.01", "park": "PARK.06", "state": "queued_park"},
		]
		# Pool: dispatch the longest available parked trucks and cross QCs and blocks.
		# Initial cycle dispatches from west to east; later cycles use the same FIFO rule.
		var parked_order: Array = []
		for tt_id in range(TT01, TT01 + 6):
			parked_order.append(tt_id)
		parked_order.sort_custom(func(a, b): return _pos(s, int(a)).x < _pos(s, int(b)).x)
		for i in range(jobs.size()):
			var job: Dictionary = jobs[i]
			var qc_index := 1 if i < 3 else 2
			var block_index := qc_index
			if cycle % 2 == 1:
				block_index = 3 - qc_index
			job["tt"] = int(parked_order[i])
			job["qc"] = qc_index
			job["qc_node"] = "QC0%d-L1.01" % qc_index
			job["rtg"] = RTG01 + block_index - 1
			job["lane"] = "BLOCK0%d-TL" % block_index
			var bay_no := 17 if i % 3 < 2 else 19
			job["bay"] = "BLOCK0%d-TL.BAY%d" % [block_index, bay_no]
			job["slot"] = "BLOCK0%d.%d.%d.01" % [block_index, bay_no, 1 if i % 3 != 1 else 2]
			var key := "%d:%d" % [qc_index, block_index]
			if not assignments.has(int(job.tt)):
				assignments[int(job.tt)] = []
			if not (assignments[int(job.tt)] as Array).has(key):
				assignments[int(job.tt)].append(key)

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
					if cycle == 1 and not cancelled_mid_lane and not bool(j.get("redispatched", false)):
						var cp := _pos(s, tt)
						var cur_lane := str(s._road_traffic.entering_lanes.get(tt, ""))
						if cur_lane.is_empty() and absf(cp.y - 240.0) < 0.5 and _node_at(s, tt).is_empty() and (cp.x > 146.0 and cp.x < 164.0 or cp.x > 195.0 and cp.x < 213.0):
							cancelled_mid_lane = true
							var old_cmd := str(s._active_commands[tt].command_id)
							_cancel(s, tt, old_cmd)
							j["state"] = "cancelling"
							j["cancelled_cmd"] = old_cmd
				elif str(j.state) == "cancelling":
					if not s._active_commands.has(tt):
						var cr = _find(s, "cancelled", _dev(tt), str(j.cancelled_cmd))
						var stop := str(cr.get(RouteContract.RESULT_STOP_NODE_CODE, ""))
						_assert(not stop.is_empty() and _node_at(s, tt) == stop, "Repeated cycles: mid-lane cancellation ends on StopNodeCode")
						# Continue towards the same QC from the node where cancellation ended.
						var again = _tt_leg(s, tt, str(j.qc_node), str(j.bay), int(j.qc))
						j["h1_id"] = again.handoff_id
						j["state"] = "to_qc"
						j["redispatched"] = true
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
					if cycle == 0 and not rtg_predispatched and not s._active_commands.has(int(j.rtg)):
						var bp := _pos(s, tt)
						if absf(bp.y - _at(str(j.bay)).y) < 0.5 and bp.x > 75.0 and _node_at(s, tt) != str(j.bay):
							rtg_predispatched = true
							var pre_h2 := _assign_h2(s, tt, int(j.rtg), str(j.lane))
							var pre_bay := _node_ll(g, str(j.bay))
							_send(s, int(j.rtg), {
								"Command/Type": "execute_order_leg",
								"Command/HandoffId": pre_h2,
								"Command/CounterpartCheId": tt,
								"Command/HandoffRole": "receiver",
								"Command/TransferPositionCode": str(j.lane),
								"Command/DestinationLatitude": pre_bay[0], "Command/DestinationLongitude": pre_bay[1],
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
	_assert(cancelled_mid_lane, "Repeated cycles: one truck was cancelled mid-lane")
	_assert(rtg_predispatched, "Repeated cycles: an RTG command was sent before its truck arrived")
	for tt_id in range(TT01, TT01 + 6):
		var seen: Array = assignments.get(tt_id, [])
		_assert(seen.size() >= 2, "Repeated cycles: %s served different QC/block pairs: %s" % [_dev(tt_id), str(seen)])
	_free(s)

## PR #241 QA: close junctions and overlapping trucks.
func _qa_place_pose(s, tt: int, pose: Dictionary) -> void:
	s._ches[tt]["latitude"] = float(pose.latitude)
	s._ches[tt]["longitude"] = float(pose.longitude)
	s._ches[tt]["rotation"] = float(pose.heading)


func _test_qa_grouped_junctions():
	for reverse_order in [false, true]:
		var s = _sim("fast")
		_keep(s, [TT01, TT01 + 1])
		_place_at(s, TT01, "ROAD-Q.X135", 90.0)
		_place_at(s, TT01 + 1, "ROAD-Q.X224", 270.0)
		var east := ""
		var west := ""
		if reverse_order:
			west = _drive(s, TT01 + 1, "ROAD-Q.X027")
			east = _drive(s, TT01, "PARK.06")
		else:
			east = _drive(s, TT01, "PARK.06")
			west = _drive(s, TT01 + 1, "ROAD-Q.X027")
		var atomic := true
		var seen_group := false
		for _i in range(2000):
			_step(s)
			var r: Dictionary = s._road_traffic.node_reservations
			if r.has("ROAD-Q.X175") and r.has("ROAD-Q.X184"):
				seen_group = true
				if int(r["ROAD-Q.X175"]) != int(r["ROAD-Q.X184"]):
					atomic = false
			if not _find(s, "completed", _dev(TT01), east).is_empty() and not _find(s, "completed", _dev(TT01 + 1), west).is_empty():
				break
		_assert(seen_group and atomic, "Opposing trucks reserve ROAD-Q.X175 and ROAD-Q.X184 as one unit")
		_assert(not _find(s, "completed", _dev(TT01), east).is_empty(), "Eastbound truck clears ROAD-Q.X175/X184 (reverse=%s, at %s)" % [str(reverse_order), str(_pos(s, TT01))])
		_assert(not _find(s, "completed", _dev(TT01 + 1), west).is_empty(), "Westbound truck clears ROAD-Q.X175/X184 (reverse=%s, at %s)" % [str(reverse_order), str(_pos(s, TT01 + 1))])
		_free(s)

	# Direct arbitration, including a checkpoint restored from a split reservation.
	var g = _graph()
	for restored_split in [false, true]:
		var tr = RoadTraffic.new()
		var ches := {}
		var cmds := {}
		for idx in range(2):
			var cid: int = TT01 + idx
			var f = RoadRoute.new()
			if idx == 0:
				f.build(g, ["ROAD-Q.X135", "ROAD-Q.X175", "ROAD-Q.X184", "ROAD-Q.X224"])
				f.travelled_m = f.distance_of_node("ROAD-Q.X175") - 24.0
			else:
				f.build(g, ["ROAD-Q.X224", "ROAD-Q.X184", "ROAD-Q.X175", "ROAD-Q.X135"])
				f.travelled_m = f.distance_of_node("ROAD-Q.X184") - 24.0
			var pose: Dictionary = f.pose()
			ches[cid] = {"id": cid, "name": _dev(cid), "equipment_type": "TT", "latitude": pose.latitude, "longitude": pose.longitude, "rotation": pose.heading}
			cmds[cid] = {"tt_phase": "driving_to_destination", "road": {"follower": f.to_dict()}}
		if restored_split:
			tr.node_reservations = {"ROAD-Q.X175": TT01 + 1, "ROAD-Q.X184": TT01}
			tr = _qa_restore_traffic(tr)
		tr.begin_tick(1000, g, ches, cmds, {})
		_assert(int(tr.node_reservations.get("ROAD-Q.X175", 0)) == TT01 and int(tr.node_reservations.get("ROAD-Q.X184", 0)) == TT01,
			"One truck holds both close junctions; equipment code breaks the tie (restored=%s): %s" % [str(restored_split), str(tr.node_reservations)])
		tr.begin_tick(1100, g, ches, cmds, {})
		_assert(int(tr.node_reservations.get("ROAD-Q.X175", 0)) == TT01 and int(tr.node_reservations.get("ROAD-Q.X184", 0)) == TT01,
			"Existing holder keeps both close junctions: %s" % str(tr.node_reservations))
		cmds.erase(TT01)
		tr.on_cancel(TT01)
		tr.begin_tick(1200, g, ches, cmds, {})
		_assert(int(tr.node_reservations.get("ROAD-Q.X175", 0)) == TT01 + 1 and int(tr.node_reservations.get("ROAD-Q.X184", 0)) == TT01 + 1,
			"Waiting opposing truck gets both junctions after release: %s" % str(tr.node_reservations))


func _qa_restore_traffic(tr: RoadTraffic) -> RoadTraffic:
	var restored = RoadTraffic.new()
	restored.from_dict(tr.to_dict())
	return restored


func _test_qa_zero_separation():
	var g = _graph()
	var park_edges = g.shortest_route("PARK.06", "PARK.01")
	var park_nodes: Array = g.route_nodes(park_edges, "PARK.06")
	var routes := [
		{"name": "ROAD-M", "nodes": ["ROAD-M.X074", "ROAD-M.X306"], "at": 60.0},
		{"name": "PARK", "nodes": park_nodes, "at": 60.0},
	]
	for route in routes:
		for gap in [0.01, 0.0, -0.5]:
			var s = _sim("fast")
			_keep(s, [TT01, TT01 + 1])
			var f = RoadRoute.new()
			f.build(g, route.nodes)
			f.travelled_m = float(route["at"])
			_qa_place_pose(s, TT01 + 1, f.pose())
			_qa_place_pose(s, TT01, f.pose_at(f.travelled_m + float(gap)))
			s._road_traffic.init_from_ches(g, s._ches)
			if float(gap) < 0.0:
				# The leader's projected position is behind; keep its lane order.
				var lane: String = g.lane_of_node(str(route.nodes[0]))
				if not lane.is_empty():
					s._road_traffic.lane_queues[lane] = [TT01, TT01 + 1]
			var max_d: float = s._road_traffic.compute_max_travelled_m(TT01 + 1, f, {}, g, s._ches, s._active_commands, {})
			var allowed: float = max_d - float(f.travelled_m)
			if float(gap) >= 0.0 or str(route.name) == "PARK":
				_assert(allowed <= 1e-6, "%s: stationary leader at gap %.2f m blocks follower (allowed %.3f m)" % [str(route.name), float(gap), allowed])
			s._ches.erase(TT01)
			var free_d: float = s._road_traffic.compute_max_travelled_m(TT01 + 1, f, {}, g, s._ches, s._active_commands, {})
			_assert(free_d > f.travelled_m, "%s: follower can move after the leader is removed" % str(route.name))
			_free(s)

	# End to end: a truck starting on top of a stationary truck stays put.
	var se = _sim("fast")
	_keep(se, [TT01, TT01 + 1])
	_place_at(se, TT01, "ROAD-M.X074", 90.0)
	_place_at(se, TT01 + 1, "ROAD-M.X074", 90.0)
	var start := _pos(se, TT01 + 1)
	var cid := _drive(se, TT01 + 1, "ROAD-M.X306")
	_step(se, 50)
	_assert(_pos(se, TT01 + 1).distance_to(start) < 0.01, "Truck does not drive through a stationary truck at 0 m, got %s" % str(_pos(se, TT01 + 1)))
	_place_at(se, TT01, "BLOCK02-TL.BAY17", 90.0)
	_assert(not _until(se, TT01 + 1, "completed", cid, 1500).is_empty(), "Truck continues once the stationary truck leaves")
	_free(se)

	# A leader is not blocked by a normal follower behind it.
	var sl = _sim("fast")
	_keep(sl, [TT01, TT01 + 1])
	var fl = RoadRoute.new()
	fl.build(g, ["ROAD-M.X074", "ROAD-M.X306"])
	fl.travelled_m = 60.0
	_qa_place_pose(sl, TT01, fl.pose())
	_qa_place_pose(sl, TT01 + 1, fl.pose_at(59.5))
	var lead_d: float = sl._road_traffic.compute_max_travelled_m(TT01, fl, {}, g, sl._ches, {}, {})
	_assert(lead_d > fl.travelled_m, "A following truck behind does not block the lead truck")
	_free(sl)

## The RTG may serve the rear truck first; that truck still follows the front truck out.
func _rtg_serve_block_truck(s, tt: int, block: int, bay_no: int, bay_tt: int) -> String:
	var lane := "BLOCK0%d-TL" % block
	var bay := "%s.BAY%02d" % [lane, bay_no]
	var ll = _node_ll(_graph(), bay)
	var rtg := RTG01 + block - 1
	var h2 := _assign_h2(s, tt, rtg, lane)
	return _send(s, rtg, {
		"Command/Type": "execute_order_leg",
		"Command/HandoffId": h2,
		"Command/CounterpartCheId": tt,
		"Command/HandoffRole": "receiver",
		"Command/TransferPositionCode": lane,
		"Command/DestinationLatitude": ll[0], "Command/DestinationLongitude": ll[1],
		"Command/DestinationPositionCode": "BLOCK0%d.%d.%d.01" % [block, bay_no, 1 if bay_tt == 0 else 2],
		"Command/ContainerNumber": "MSCU%07d" % (1000000 + tt),
		"Command/ContainerVisitId": 500 + tt,
	})


func _test_rear_truck_served_first(block: int, rear_bay: int, front_bay: int):
	var g = _graph()
	var s = _sim("fast")
	var front: int = TT01
	var rear: int = TT01 + 1
	var lane := "BLOCK0%d-TL" % block
	var label := "%s front BAY%d / rear BAY%d" % [lane, front_bay, rear_bay]
	_keep(s, [front, rear])
	var rtg := RTG01 + block - 1
	var rear_ll = _node_ll(g, "%s.BAY%02d" % [lane, rear_bay])
	s._ches[rtg]["latitude"] = float(rear_ll[0])
	s._ches[rtg]["longitude"] = float(rear_ll[1])

	# Bring both trucks through their QC and into the block with real hand-offs.
	var legs := {}
	for idx in range(2):
		_place_at(s, front + idx, "QC0%d-L1.01" % (idx + 1), 270.0)
	for idx in range(2):
		var tt: int = front + idx
		var bay_no := front_bay if idx == 0 else rear_bay
		var qc_node := "QC0%d-L1.01" % (idx + 1)
		var leg = _tt_leg(s, tt, qc_node, "%s.BAY%02d" % [lane, bay_no], idx + 1)
		legs[tt] = leg
		var at_qc = _until(s, tt, "arrived_at_source", str(leg.cmd_id), 100)
		_assert(not at_qc.is_empty(), "%s: %s starts at its QC" % [label, _dev(tt)])
		_send(s, idx + 1, {
			"Command/Type": "qc_discharge",
			"Command/HandoffId": str(leg.handoff_id),
			"Command/CounterpartCheId": tt,
			"Command/HandoffRole": "giver",
			"Command/ContainerNumber": "MSCU%07d" % (1000000 + tt),
			"Command/ContainerVisitId": 500 + tt,
		})
		var at_block = _until(s, tt, "arrived_at_destination", str(leg.cmd_id), 4000)
		_assert(not at_block.is_empty(), "%s: %s reaches the block lane" % [label, _dev(tt)])

	if not s._active_commands.has(front) or not s._active_commands.has(rear):
		_assert(false, "%s: both trucks have active commands before the RTG hand-off" % label)
		_free(s)
		return
	var front_start := _pos(s, front)
	_assert(s._road_traffic.lane_queue(lane) == [front, rear], "%s: front and rear trucks occupy the lane in order: %s" % [label, str(s._road_traffic.lane_queue(lane))])

	# Serve the rear truck while the front truck is still waiting for its RTG hand-off.
	_rtg_serve_block_truck(s, rear, block, rear_bay, 1)
	var rear_h2 = _until(s, rear, "completed", str(legs[rear].cmd_id), 6000)
	_assert(not rear_h2.is_empty() and not _find(s, "handoff_completed", _dev(rear)).is_empty(),
		"%s: rear truck completes H2 first (%s)" % [label, str(_results(s, _dev(rear)).slice(-2))])
	_assert(s._active_commands.has(front) and _pos(s, front).distance_to(front_start) < 0.05,
		"%s: front truck is still waiting in the lane when the rear truck finishes" % label)
	for _i in range(3000):
		if not s._active_commands.has(rtg):
			break
		_step(s)

	if rear_h2.is_empty():
		_free(s)
		return
	_park(s, rear, "PARK.02")
	_assert(s._active_commands.has(rear), "%s: rear truck accepts its exit command" % label)
	var min_sep := INF
	var rear_ahead := false
	var rear_exited_early := false
	var east_x := _at(lane + ".EAST").x
	var lane_y := _at(lane + ".WEST").y
	for _i in range(600):
		_step(s)
		min_sep = minf(min_sep, _tt_dist(s, front, rear))
		if _pos(s, rear).x >= _pos(s, front).x:
			rear_ahead = true
		if absf(_pos(s, rear).y - lane_y) > 0.5 or _pos(s, rear).x >= east_x:
			rear_exited_early = true

	_assert(absf(_pos(s, rear).x - (front_start.x - 20.0)) <= 0.1 and absf(_pos(s, rear).y - lane_y) < 0.5,
		"%s: rear truck waits 20 m behind the front truck, got %s (front %s)" % [label, str(_pos(s, rear)), str(_pos(s, front))])
	_assert(absf(float(s._ches[rear].get("speed_mps", 0.0))) < 1e-6 and s._active_commands.has(rear),
		"%s: rear truck remains stopped and has not completed its exit" % label)
	_assert(not rear_exited_early, "%s: rear truck does not leave the block lane before the front truck" % label)
	_assert(_pos(s, front).distance_to(front_start) < 0.05, "%s: front truck stays at its bay" % label)

	# Now serve the front truck and send it out; the rear truck follows.
	_rtg_serve_block_truck(s, front, block, front_bay, 0)
	for _i in range(6000):
		_step(s)
		min_sep = minf(min_sep, _tt_dist(s, front, rear))
		var fp := _pos(s, front)
		var rp := _pos(s, rear)
		if absf(fp.y - lane_y) < 0.5 and absf(rp.y - lane_y) < 0.5 and rp.x >= fp.x:
			rear_ahead = true
		if not s._active_commands.has(front) and not s._active_commands.has(rtg):
			break
	_assert(not _find(s, "completed", _dev(front), str(legs[front].cmd_id)).is_empty(), "%s: front truck completes H2" % label)

	var rear_before_front_exit := _pos(s, rear)
	_assert(rear_before_front_exit.x <= front_start.x - 19.99 and absf(rear_before_front_exit.y - lane_y) < 0.5,
		"%s: rear truck still waits after the front truck finishes H2, until the front truck leaves" % label)

	_park(s, front, "PARK.01")
	var front_left := false
	var rear_left := false
	var min_route_sep := INF
	var middle_y := _xy(rm_lat(g), rm_lon(g)).y
	for _i in range(6000):
		_step(s)
		var fp2 := _pos(s, front)
		var rp2 := _pos(s, rear)
		var front_in := absf(fp2.y - lane_y) < 0.05 and fp2.x >= _at(lane + ".WEST").x - 0.1 and fp2.x <= east_x + 0.1
		var rear_in := absf(rp2.y - lane_y) < 0.05 and rp2.x >= _at(lane + ".WEST").x - 0.1 and rp2.x <= east_x + 0.1
		var front_progress := _block_exit_progress(fp2, east_x, lane_y, middle_y)
		var rear_progress := _block_exit_progress(rp2, east_x, lane_y, middle_y)
		# Following distance is measured along the route. When the front truck
		# turns at the east end, the straight-line distance between centres is
		# shorter; the two trucks are then on perpendicular segments.
		min_route_sep = minf(min_route_sep, front_progress - rear_progress)
		if front_in and rear_in:
			min_sep = minf(min_sep, _tt_dist(s, front, rear))
		if rear_progress >= front_progress:
			rear_ahead = true
		if not front_in:
			front_left = true
		if not rear_in:
			rear_left = true
			if not front_left:
				rear_exited_early = true
		if front_left and rear_left:
			break
	_assert(min_sep < INF and min_sep >= 19.99, "%s: trucks in the block lane keep at least 20 m between centres, without overlap (min %.3f m)" % [label, min_sep])
	_assert(min_route_sep < INF and min_route_sep >= 19.9, "%s: rear truck stays at least 20 m behind the front truck along the exit route (min %.3f m)" % [label, min_route_sep])
	_assert(not rear_ahead, "%s: rear truck never passes the front truck" % label)
	_assert(front_left and rear_left and not rear_exited_early, "%s: rear truck exits only after the front truck" % label)
	_assert(s._skips_applied == 0, "%s: no forced skips during the scenario" % label)
	_free(s)


## Progress from the block lane, through its east exit, and east along ROAD-M.
func _block_exit_progress(pos: Vector2, east_x: float, lane_y: float, middle_y: float) -> float:
	if absf(pos.y - lane_y) < 0.05 and pos.x <= east_x + 0.1:
		return pos.x
	if absf(pos.x - east_x) < 0.05:
		return east_x + absf(pos.y - lane_y)
	return east_x + absf(middle_y - lane_y) + (pos.x - east_x)


func _test_rear_trucks_served_before_front():
	# After H2 the rear truck drives forward and must stop 20 m behind the front truck.
	_test_rear_truck_served_first(1, 9, 17)
	_test_rear_truck_served_first(2, 9, 25)
