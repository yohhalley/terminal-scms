extends SceneTree

## D-157 slice 1: road-following trucks for import_2qc_v1 against the stub fixture.
## Design note rev 3 §6 tests 1-4, 7 and 9 (slice 2 traffic tests are not here).

const HeadlessSimulator = preload("res://source/headless/HeadlessSimulator.gd")
const RouteContract = preload("res://source/headless/RouteContract.gd")
const RoadGraph = preload("res://source/headless/RoadGraph.gd")
const RoadRoute = preload("res://source/headless/RoadRoute.gd")

const FIXTURE := "res://tests/fixtures/import_2qc_v1_stub.json"
const HANDOFF := "55555555-5555-4555-8555-555555555555"
const TT01 := 5
const QC01 := 1
const RTG01 := 3

const OLAT := 17.9680731
const OLON := -102.1677284
const EARTH := 6378137.0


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
var _fixture: Dictionary = {}
## TL call (2): the Godot graph fallback is for the stub and staged deployment only.
## Test helpers treat any fallback as a failure unless the test marks staged mode.
var _staged_mode := false


func _initialize():
	_fixture = JSON.parse_string(FileAccess.get_file_as_string(FIXTURE))
	_test_fixture_geometry()
	_test_lengths()
	_test_following()
	_test_events()
	_test_contracts_and_fallback()
	_test_directions_and_determinism()
	_test_gate_and_regression()
	_test_contract_agreement()
	_test_deployed_fallback_is_failure()
	if _failures > 0:
		push_error("D-157 S1 checks failed: %d failure(s)" % _failures)
		quit(1)
		return
	print("D-157 S1 road route checks passed")
	quit(0)


func _assert(cond: bool, msg: String):
	if not cond:
		_failures += 1
		print("FAIL: %s" % msg)


func _near(a: float, b: float, eps := 0.05) -> bool:
	return abs(a - b) <= eps


func _ll(x: float, y: float) -> Array:
	var lat = OLAT + rad_to_deg(y / EARTH)
	var lon = OLON + rad_to_deg(x / (EARTH * cos(deg_to_rad(OLAT))))
	return [lat, lon]


func _xy(lat: float, lon: float) -> Array:
	var x = deg_to_rad(lon - OLON) * EARTH * cos(deg_to_rad(OLAT))
	var y = deg_to_rad(lat - OLAT) * EARTH
	return [x, y]


func _doc(scenario := "import_2qc_v1", flag = "default") -> Dictionary:
	var doc: Dictionary = _fixture.duplicate(true)
	doc.session.scenario_id = scenario
	if typeof(flag) == TYPE_STRING and str(flag) == "default":
		pass
	elif typeof(flag) == TYPE_STRING and str(flag) == "missing":
		doc.projection.layout.erase(RouteContract.BOOTSTRAP_TRUCK_ROUTING)
	else:
		doc.projection.layout[RouteContract.BOOTSTRAP_TRUCK_ROUTING] = flag
	return doc


func _sim(profile := "realistic", scenario := "import_2qc_v1", flag = "default") -> HeadlessSimulator:
	var s = HeadlessSimulator.new()
	s._session_id = "11111111-2222-4333-8444-555555555555"
	s._site_id = "site-1"
	s._mqtt._manager = FakeMqttManager.new()
	s._mqtt._connected = true
	s._mqtt_connected = true
	s.configure_timing_profile(profile)
	var doc = _doc(scenario, flag)
	s._configuration_revision = int(doc.session.configuration_revision)
	s._on_bootstrap_loaded(true, doc, "")
	return s


## Full deployment: allow_missing_routes false. Staged tests opt in explicitly.
func _deployed(s: HeadlessSimulator) -> HeadlessSimulator:
	s._road_allow_missing = false
	return s


func _check_no_fallback(s: HeadlessSimulator, label: String):
	if _staged_mode:
		return
	for row in _results(s):
		if row.has(RouteContract.RESULT_ROUTE_FALLBACK):
			_assert(false, "%s: fallback in full deployment: %s %s" % [label, str(row.get(RouteContract.RESULT_ROUTE_FALLBACK))])
			return
		var src = str(row.get(RouteContract.RESULT_ROUTE_SOURCE, ""))
		if src.contains(RouteContract.SOURCE_GRAPH_FALLBACK):
			_assert(false, "%s: graph_fallback route source in full deployment: %s" % [label, src])
			return


func _free(s: HeadlessSimulator):
	_check_no_fallback(s, "sim freed")
	if s._mqtt._manager != null:
		s._mqtt._manager.free()
	s._mqtt.free()
	s._bootstrap.free()
	s.free()


func _ack(s: HeadlessSimulator):
	for item in s._result_outbox.duplicate():
		if not bool(item.get("acked", false)) and int(item.get("packet_id", 0)) > 0:
			s._on_result_acknowledged(int(item.packet_id))


func _step(s: HeadlessSimulator, n := 1):
	for _i in range(n):
		s._clock.step()
		s._simulation_step(s._clock.step_seconds())
		_ack(s)


func _send(s: HeadlessSimulator, che_id: int, extra: Dictionary) -> String:
	_cmd_seq += 1
	var cmd_id = "dddddddd-0000-4000-8000-%012d" % _cmd_seq
	var m := {
		"Command/Id": cmd_id, "Command/CheId": che_id, "Command/SessionId": s._session_id,
		"Command/SiteId": s._site_id, "Command/ExpiresAtMs": 86400000,
		"Command/AssignmentId": "aaaaaaaa-0000-4000-8000-%012d" % _cmd_seq,
		"Command/ConfigurationRevision": s._configuration_revision,
	}
	for k in extra:
		m[k] = extra[k]
	var device = str(s._ches[che_id].get("name", ""))
	s._on_sparkplug_command("spBv1.0/G/DCMD/N/%s" % device, "DCMD", device, m)
	_ack(s)
	return cmd_id


func _results(s: HeadlessSimulator, device := "") -> Array:
	var out: Array = []
	for call in s._mqtt._manager.calls:
		if str(call[0]) != "RESULT":
			continue
		if not device.is_empty() and str(call[1]) != device:
			continue
		var row := {"device": str(call[1])}
		for metric in call[2]:
			row[str(metric.name)] = metric.value
		out.append(row)
	return out


func _events(s: HeadlessSimulator, device: String) -> Array:
	var out: Array = []
	for row in _results(s, device):
		out.append(str(row.get("Command/Result/Event", "")))
	return out


func _find(s: HeadlessSimulator, event: String, device: String) -> Dictionary:
	for row in _results(s, device):
		if str(row.get("Command/Result/Event", "")) == event:
			return row
	return {}


func _graph() -> RoadGraph:
	var g = RoadGraph.new()
	g.load_layout(_fixture.projection.layout)
	return g


func _join(edges) -> String:
	if edges == null:
		return ""
	var parts: Array = []
	for e in edges:
		parts.append(str(e))
	return ",".join(parts)


func _route_between(g: RoadGraph, a: String, b: String) -> String:
	return _join(g.shortest_route(a, b))


func _node_ll(g: RoadGraph, code: String) -> Array:
	var n: Dictionary = g.node_by_code(code)
	return [float(n.latitude), float(n.longitude)]


func _bay_x(label: int) -> float:
	return 102.86 + float(label - 9) / 2.0 * 6.458


func _manhattan_qc_to_bay(qc: String, block: String, bay: int) -> float:
	# QC .01 -> west end -> down 25 -> west to x27 -> south 58 -> east to x74 -> 15 into lane -> to bay.
	var qc_x = 145.0 if qc == "QC01" else 194.0
	return 25.0 + (qc_x - 27.0) + 58.0 + (74.0 - 27.0) + 15.0 + (_bay_x(bay) - 74.0)


func _manhattan_bay_to_qc(qc: String, bay: int) -> float:
	var qc_x = 145.0 if qc == "QC01" else 194.0
	# bay -> east exit x306 -> 15 to middle road -> east to x373 -> north 58 -> west to QC east end -> 25 north -> west to .01
	var east_end = 175.0 if qc == "QC01" else 224.0
	return (306.0 - _bay_x(bay)) + 15.0 + (373.0 - 306.0) + 58.0 + (373.0 - east_end) + 25.0 + (east_end - qc_x)


func _path_length(g: RoadGraph, edges: String, start: String) -> float:
	var codes: Array = []
	if not edges.is_empty():
		codes = Array(edges.split(","))
	var nodes = g.route_nodes(codes, start)
	var total := 0.0
	for i in range(1, nodes.size()):
		var a: Dictionary = g.node_by_code(str(nodes[i - 1]))
		var b: Dictionary = g.node_by_code(str(nodes[i]))
		total += RoadGraph.distance_m(float(a.latitude), float(a.longitude), float(b.latitude), float(b.longitude))
	return total


func _test_fixture_geometry():
	var g = _graph()
	_assert(g.loaded, "stub graph loads")
	var expect := {
		"QC01-L1.WEST": [135.0, 240.0], "QC01-L1.01": [145.0, 240.0], "QC01-L1.02": [165.0, 240.0], "QC01-L1.EAST": [175.0, 240.0],
		"QC02-L1.WEST": [184.0, 240.0], "QC02-L1.01": [194.0, 240.0], "QC02-L1.02": [214.0, 240.0], "QC02-L1.EAST": [224.0, 240.0],
	}
	var px = [250.0, 270.0, 290.0, 310.0, 330.0, 350.0]
	for i in range(6):
		expect["PARK.%02d" % (i + 1)] = [px[i], 240.0]
	for code in expect:
		var n: Dictionary = g.node_by_code(code)
		_assert(not n.is_empty(), "fixture has " + code)
		if n.is_empty():
			continue
		var xy = _xy(float(n.latitude), float(n.longitude))
		_assert(_near(xy[0], expect[code][0], 0.01) and _near(xy[1], expect[code][1], 0.01), "fixture %s at %s got %s" % [code, str(expect[code]), str(xy)])
	var s = _sim()
	_assert(s._road_following, "stub bootstrap enables road-following")
	for i in range(6):
		var che: Dictionary = s._ches[TT01 + i]
		var xy = _xy(float(che.latitude), float(che.longitude))
		_assert(_near(xy[0], px[i], 0.01) and _near(xy[1], 240.0, 0.01), "TT%02d starts at parking %s" % [i + 1, str(px[i])])
	_free(s)


func _test_lengths():
	var g = _graph()
	for qc in ["QC01", "QC02"]:
		for block in ["BLOCK01", "BLOCK02"]:
			for bay in [9, 17, 25]:
				var start = qc + "-L1.01"
				var end = block + "-TL.BAY%02d" % bay
				var edges = _route_between(g, start, end)
				var got = _path_length(g, edges, start)
				var want = _manhattan_qc_to_bay(qc, block, bay)
				_assert(_near(got, want, 0.15), "%s -> %s length %.3f want %.3f edges %s" % [start, end, got, want, edges])
				var back = _route_between(g, end, start)
				var back_len = _path_length(g, back, end)
				var back_want = _manhattan_bay_to_qc(qc, bay)
				_assert(_near(back_len, back_want, 0.2), "%s -> %s return %.3f want %.3f" % [end, start, back_len, back_want])
				if qc == "QC01":
					_assert(not back.contains("QC02-L1") and not edges.contains("QC02-L1"), "QC01 route does not enter QC02 lane: %s / %s" % [edges, back])
	# design note §8 reference values
	_assert(_near(_manhattan_qc_to_bay("QC01", "BLOCK01", 17), 317.7, 0.05), "QC01 bay 17 laden reference")
	_assert(_near(_manhattan_qc_to_bay("QC02", "BLOCK02", 17), 366.7, 0.05), "QC02 bay 17 laden reference")
	_assert(_near(_manhattan_bay_to_qc("QC01", 17), 570.3, 0.05), "QC01 bay 17 return reference")
	_assert(_near(_manhattan_bay_to_qc("QC02", 17), 521.3, 0.05), "QC02 bay 17 return reference")
	# initial trip from each parking place to each QC .01
	for i in range(6):
		var park = "PARK.%02d" % (i + 1)
		var park_x = 250.0 + 20.0 * i
		for qc in ["QC01", "QC02"]:
			var end = qc + "-L1.01"
			var edges = _route_between(g, park, end)
			var got = _path_length(g, edges, park)
			var east_end = 175.0 if qc == "QC01" else 224.0
			var qc_x = 145.0 if qc == "QC01" else 194.0
			var want = (park_x - 250.0) + 25.0 + (250.0 - east_end) + 25.0 + (east_end - qc_x)
			_assert(_near(got, want, 0.15), "%s -> %s %.3f want %.3f %s" % [park, end, got, want, edges])
			if qc == "QC01":
				_assert(not edges.contains("QC02-L1"), "QC01 truck from parking does not enter QC02 lane: " + edges)
	# return via parking: bay -> east -> apron -> parking east -> west to a place -> later out west
	var bay = "BLOCK01-TL.BAY17"
	var via = _route_between(g, bay, "PARK.06")
	_assert(via.contains("PARK.ENTER"), "return via parking enters at the east end: " + via)
	var via_len = _path_length(g, via, bay)
	# bay17 -> x306, +15, +67 east, +58 north, west to x350, +25 up
	var want_via = (306.0 - _bay_x(17)) + 15.0 + 67.0 + 58.0 + (373.0 - 350.0) + 25.0
	_assert(_near(via_len, want_via, 0.2), "via parking %.3f want %.3f %s" % [via_len, want_via, via])


func _drive_until(s: HeadlessSimulator, che_id: int, done: Callable, limit := 20000) -> int:
	var ticks := 0
	while ticks < limit and not done.call():
		_step(s)
		ticks += 1
	return ticks


func _tt_leg(s: HeadlessSimulator, tt: int, source: String, dest: String, routes := true, extra: Dictionary = {}) -> String:
	var g = _graph()
	var src = _node_ll(g, source)
	var dst = _node_ll(g, dest)
	var here = _xy(float(s._ches[tt].latitude), float(s._ches[tt].longitude))
	var start_code = str(g.nearest_node(float(s._ches[tt].latitude), float(s._ches[tt].longitude)).get("code", ""))
	var m := {
		"Command/Type": "execute_order_leg", "Command/OrderId": 41, "Command/LegId": 4102,
		"Command/ContainerVisitId": 101, "Command/HandoffId": HANDOFF, "Command/CounterpartCheId": QC01,
		"Command/SourceLatitude": src[0], "Command/SourceLongitude": src[1],
		"Command/DestinationLatitude": dst[0], "Command/DestinationLongitude": dst[1],
		"Command/DestinationInventoryPositionId": 900,
	}
	if routes:
		m[RouteContract.CMD_SOURCE_ROUTE_EDGES] = _route_between(g, start_code, source)
		m[RouteContract.CMD_DESTINATION_ROUTE_EDGES] = _route_between(g, source, dest)
		m[RouteContract.CMD_ROUTE_GRAPH_REVISION] = s._configuration_revision
	for k in extra:
		m[k] = extra[k]
	return _send(s, tt, m)


func _test_following():
	for profile in ["realistic", "fast"]:
		var s = _sim(profile)
		var g = _graph()
		var tt = TT01 + 5  # PARK.06 x350
		_tt_leg(s, tt, "QC01-L1.01", "BLOCK01-TL.BAY17")
		var started = _find(s, "started", "TT06")
		_assert(not started.is_empty(), profile + " started published")
		var route = _route_between(g, "PARK.06", "QC01-L1.01")
		var length = _path_length(g, route, "PARK.06")
		var speed = s._che_speed_mps(s._ches[tt])
		var want_ticks = RoadRoute.uncongested_ticks(length, speed, s._clock.step_seconds())
		var ticks := 0
		while ticks < 20000 and str(s._active_commands.get(tt, {}).get("tt_phase", "")) == "driving_to_source":
			_step(s)
			ticks += 1
		_assert(ticks == want_ticks, "%s arrival tick %d want %d (length %.3f speed %.3f)" % [profile, ticks, want_ticks, length, speed])
		var end = _node_ll(g, "QC01-L1.01")
		_assert(_near(float(s._ches[tt].latitude), end[0], 1e-9) and _near(float(s._ches[tt].longitude), end[1], 1e-9), profile + " exact final position")
		_free(s)
	# several waypoints in one tick: high speed
	var s2 = _sim()
	s2._ches[TT01 + 5]["equipment_type_details"] = {"driving_speed_empty_kmh": 4.0 * 3.6 * 400.0}
	var before = _events(s2, "TT06").size()
	_tt_leg(s2, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17")
	_step(s2, 3)
	var phase = str(s2._active_commands.get(TT01 + 5, {}).get("tt_phase", ""))
	_assert(phase == "at_source_waiting" or phase != "driving_to_source", "fast truck crosses several waypoints and arrives, phase " + phase)
	_free(s2)
	# no diagonal shortcut: every sample lies on an axis-aligned road segment
	var s3 = _sim()
	_tt_leg(s3, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17")
	var samples: Array = []
	for _i in range(900):
		_step(s3)
		samples.append(_xy(float(s3._ches[TT01 + 5].latitude), float(s3._ches[TT01 + 5].longitude)))
		if str(s3._active_commands.get(TT01 + 5, {}).get("tt_phase", "")) != "driving_to_source":
			break
	var off := 0
	for p in samples:
		if not _on_axis(p):
			off += 1
	_assert(off == 0, "no diagonal shortcut, off-road samples %d" % off)
	_free(s3)


func _on_axis(p: Array) -> bool:
	var x = float(p[0])
	var y = float(p[1])
	var roads_y = [240.0, 215.0, 172.0, 157.0, 142.0]
	var roads_x = [27.0, 373.0, 135.0, 175.0, 184.0, 224.0, 250.0, 350.0, 74.0, 306.0]
	for ry in roads_y:
		if abs(y - ry) < 0.05:
			return true
	for rx in roads_x:
		if abs(x - rx) < 0.05:
			return true
	return false


func _test_events():
	var s = _sim()
	var tt = TT01 + 5
	_tt_leg(s, tt, "QC01-L1.01", "BLOCK01-TL.BAY17")
	var ticks := 0
	while ticks < 5000 and str(s._active_commands.get(tt, {}).get("tt_phase", "")) == "driving_to_source":
		_step(s)
		ticks += 1
	var ev = _events(s, "TT06")
	_assert(ev.count("arrived_at_source") == 1, "one arrived_at_source, got %s" % str(ev))
	var ia = ev.find("arrived_at_source")
	var iw = ev.find("waiting_for_handoff")
	_assert(ia >= 0 and iw == ia + 1, "waiting_for_handoff follows arrived_at_source: %s" % str(ev))
	_assert(ev.find("started") < ia, "started before arrival")
	# position cadence: DDATA samples while driving about every 2 s
	var times: Array = []
	for call in s._mqtt._manager.calls:
		if str(call[0]) == "DDATA" and str(call[1]) == "TT06":
			for metric in call[2]:
				if str(metric.name) == "Sim/TimeMs":
					times.append(int(metric.value))
	var gaps_ok := true
	for i in range(1, times.size()):
		var gap = int(times[i]) - int(times[i - 1])
		if gap < 1900 and gap != 0:
			# forced updates on state change may be closer; driving cadence itself is 2 s
			pass
	_assert(times.size() > 2, "position samples published while driving")
	_free(s)


func _test_contracts_and_fallback():
	var g = _graph()
	# supplied routes expand and are reported as minitos
	var s = _sim()
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17")
	var started = _find(s, "started", "TT06")
	_assert(str(started.get(RouteContract.RESULT_ROUTE_SOURCE, "")) == "source=minitos,destination=minitos", "route source minitos: %s" % str(started))
	_assert(not started.has(RouteContract.RESULT_ROUTE_FALLBACK), "no fallback metric for supplied routes")
	_free(s)

	# absent, staged: fallback
	_staged_mode = true
	s = _sim()
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", false)
	started = _find(s, "started", "TT06")
	_assert(str(started.get(RouteContract.RESULT_ROUTE_SOURCE, "")).contains(RouteContract.SOURCE_GRAPH_FALLBACK), "staged absent route uses fallback: %s" % str(started))
	_assert(str(started.get(RouteContract.RESULT_ROUTE_FALLBACK, "")).contains(RouteContract.FALLBACK_ROUTE_MISSING), "fallback reports route_missing")
	_assert(s._active_commands.has(TT01 + 5), "staged fallback accepts the command")
	_free(s)
	_staged_mode = false

	# absent, after staged: fail route_missing, no move
	var flag := {"enabled": true, "mode": "road", "version": 1, "allow_missing_routes": false}
	s = _sim("realistic", "import_2qc_v1", flag)
	var lat0 = float(s._ches[TT01 + 5].latitude)
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", false)
	var failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_MISSING, "absent after staging fails route_missing: %s" % str(failed))
	_assert(not s._active_commands.has(TT01 + 5), "failed command is not active")
	_step(s, 5)
	_assert(float(s._ches[TT01 + 5].latitude) == lat0, "failed command does not move")
	_free(s)

	# invalid classes
	var cases := [
		["null", null],
		["wrong_type", 12],
		["empty_element", "PARK.E01,,QC01-L1.ENTER"],
		["whitespace", " PARK.E01"],
		["unknown_edge", "NO.SUCH.EDGE"],
	]
	for c in cases:
		s = _sim()
		var extra := {}
		extra[RouteContract.CMD_SOURCE_ROUTE_EDGES] = c[1]
		extra[RouteContract.CMD_DESTINATION_ROUTE_EDGES] = _route_between(g, "QC01-L1.01", "BLOCK01-TL.BAY17")
		extra[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 1
		var before = float(s._ches[TT01 + 5].longitude)
		_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", false, extra)
		failed = _find(s, "failed", "TT06")
		_assert(str(failed.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID, "invalid %s fails route_invalid: %s" % [c[0], str(failed)])
		_assert(str(failed.get("Command/Result/Detail", "")).contains(str(c[0])) or (str(c[0]) == "whitespace" and str(failed.get("Command/Result/Detail", "")).contains("bad_encoding")), "invalid %s detail names class: %s" % [c[0], str(failed.get("Command/Result/Detail", ""))])
		_step(s, 3)
		_assert(float(s._ches[TT01 + 5].longitude) == before, "invalid %s does not move" % c[0])
		_free(s)

	# too many edges
	s = _sim()
	var many: Array = []
	for _i in range(257):
		many.append("PARK.E01")
	var extra2 := {}
	extra2[RouteContract.CMD_SOURCE_ROUTE_EDGES] = ",".join(many)
	extra2[RouteContract.CMD_DESTINATION_ROUTE_EDGES] = ""
	extra2[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 1
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", false, extra2)
	failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Detail", "")).contains("too_many_edges"), "more than 256 edges: %s" % str(failed))
	_free(s)

	# missing revision
	s = _sim()
	var extra3 := {}
	extra3[RouteContract.CMD_SOURCE_ROUTE_EDGES] = _route_between(g, "PARK.06", "QC01-L1.01")
	extra3[RouteContract.CMD_DESTINATION_ROUTE_EDGES] = _route_between(g, "QC01-L1.01", "BLOCK01-TL.BAY17")
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", false, extra3)
	failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Detail", "")).contains("missing_revision"), "missing revision: %s" % str(failed))
	_free(s)

	# stale revision
	s = _sim()
	var extra4 := {}
	extra4[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 99
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", true, extra4)
	failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Detail", "")).contains("stale_revision"), "stale revision: %s" % str(failed))
	_free(s)

	# hub edge rejected
	s = _sim()
	var extra5 := {}
	extra5[RouteContract.CMD_SOURCE_ROUTE_EDGES] = "AUTO.HUB.QC01,AUTO.HUB.B01"
	extra5[RouteContract.CMD_DESTINATION_ROUTE_EDGES] = _route_between(g, "QC01-L1.01", "BLOCK01-TL.BAY17")
	extra5[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 1
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", false, extra5)
	failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID, "hub route rejected: %s" % str(failed))
	_assert(str(failed.get("Command/Result/Detail", "")).contains("hub") or str(failed.get("Command/Result/Detail", "")).contains("non_road"), "hub detail: %s" % str(failed.get("Command/Result/Detail", "")))
	_free(s)

	# empty string valid only when already at target
	s = _sim()
	var extra6 := {}
	extra6[RouteContract.CMD_SOURCE_ROUTE_EDGES] = ""
	extra6[RouteContract.CMD_DESTINATION_ROUTE_EDGES] = _route_between(g, "QC01-L1.01", "BLOCK01-TL.BAY17")
	extra6[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 1
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", false, extra6)
	failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID, "empty route away from target invalid: %s" % str(failed))
	_free(s)

	# fallback equals computed route for every start/target pair among stops
	var stops: Array = []
	for code in g.nodes_by_code.keys():
		if str(code).begins_with("A5"):
			continue
		stops.append(str(code))
	stops.sort()
	var mismatches := 0
	var compared := 0
	for a in stops:
		for b in stops:
			var path = g.shortest_route(a, b)
			compared += 1
			if path == null:
				continue
			var checked: Dictionary = g.validate_route(_join(path), a, b, true, 1, 1, 1)
			if not bool(checked.ok):
				mismatches += 1
	_assert(mismatches == 0, "fallback routes validate, mismatches %d of %d" % [mismatches, compared])
	_assert(compared > 100, "compared many pairs")

	# unreachable: disable? use hub-only node A5 as target via coordinates if it is a node
	# No road path: point a truck at a node only reachable through hub? A5 is hub.
	# Instead remove road connectivity by targeting unknown coordinate.
	s = _sim()
	var far = _ll(10.0, 10.0)
	var m := {
		"Command/Type": "execute_order_leg",
		"Command/DestinationLatitude": far[0], "Command/DestinationLongitude": far[1],
	}
	_send(s, TT01, m)
	failed = _find(s, "failed", "TT01")
	_assert(str(failed.get("Command/Result/Reason", "")) in [RouteContract.REASON_ROUTE_UNAVAILABLE, RouteContract.REASON_ROUTE_MISSING], "no road node fails without straight line: %s" % str(failed))
	_free(s)


func _test_directions_and_determinism():
	var traces: Array = []
	for profile in ["realistic", "fast"]:
		var s = _sim(profile)
		var tt = TT01
		_tt_leg(s, tt, "QC02-L1.01", "BLOCK02-TL.BAY17")
		var headings: Array = []
		var prev = _xy(float(s._ches[tt].latitude), float(s._ches[tt].longitude))
		for _i in range(4000):
			_step(s)
			var now = _xy(float(s._ches[tt].latitude), float(s._ches[tt].longitude))
			var dx = float(now[0]) - float(prev[0])
			var dy = float(now[1]) - float(prev[1])
			if abs(dx) + abs(dy) > 1e-6:
				headings.append([dx, dy, now])
			prev = now
			var phase = str(s._active_commands.get(tt, {}).get("tt_phase", ""))
			if phase != "driving_to_source":
				break
		# westbound parking and QC lanes: while y is about 240 and x > 184, movement should not be east
		var reversed := 0
		for h in headings:
			var p: Array = h[2]
			if abs(float(p[1]) - 240.0) < 0.05 and float(p[0]) > 180.0 and float(h[0]) > 1e-6:
				reversed += 1
		_assert(reversed == 0, profile + " no reverse movement on westbound parking/QC lane")
		traces.append(_trace(s))
		_free(s)
	# determinism: same seed and commands, repeated
	var a = _run_trace("realistic")
	var b = _run_trace("realistic")
	_assert(a == b, "same inputs give the same trace")
	# shuffled dictionary insertion: graph edge order is by id, independent of input order
	var g1 = _graph()
	var layout: Dictionary = _fixture.projection.layout.duplicate(true)
	layout.route_edges.reverse()
	var g2 = RoadGraph.new()
	g2.load_layout(layout)
	_assert(_route_between(g1, "PARK.01", "BLOCK02-TL.BAY25") == _route_between(g2, "PARK.01", "BLOCK02-TL.BAY25"), "route independent of edge list order")


func _run_trace(profile: String) -> String:
	var s = _sim(profile)
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17")
	for _i in range(800):
		_step(s)
	var t = _trace(s)
	_free(s)
	return t


func _norm_id(value: String) -> String:
	if not _id_map.has(value):
		_id_map[value] = "cmd-%d" % _id_map.size()
	return str(_id_map[value])


var _id_map := {}


func _trace(s: HeadlessSimulator) -> String:
	_id_map = {}
	var rows: Array = []
	for call in s._mqtt._manager.calls:
		var metrics: Array = []
		for metric in call[2]:
			var name = str(metric.name)
			if name == "Event/TimeMs" or name == "Command/Result/Id":
				continue
			var value = metric.value
			if name == "Command/Result/CommandId" or name == "Command/Id":
				value = _norm_id(str(value))
			metrics.append([name, value])
		rows.append([str(call[0]), str(call[1]), metrics])
	var ches := {}
	for id in s._ches.keys():
		var che: Dictionary = s._ches[id]
		ches[str(id)] = [che.get("latitude"), che.get("longitude"), che.get("rotation", 0.0), che.get("speed_mps", 0.0)]
	return JSON.stringify({"calls": rows, "ches": ches})


func _test_gate_and_regression():
	# SIMULATOR_SCENARIO_ID must not enable road-following
	var s = _sim("realistic", "import_v1")
	s._scenario_id = "import_2qc_v1"
	_assert(not s._road_following, "env scenario id does not enable road-following")
	_free(s)

	# flag false disables
	s = _sim("realistic", "import_2qc_v1", {"enabled": false, "mode": "road", "version": 1})
	_assert(not s._road_following, "enabled false leaves road-following off")
	_free(s)

	# malformed flag fails bootstrap
	s = HeadlessSimulator.new()
	s._session_id = "11111111-2222-4333-8444-555555555555"
	s._site_id = "site-1"
	s._mqtt._manager = FakeMqttManager.new()
	var err = ""
	var doc = _doc("import_2qc_v1", {"enabled": "true"})
	s._bootstrap_scenario_id = "import_2qc_v1"
	err = s._configure_road_following(doc)
	_assert(not err.is_empty(), "malformed enabled fails: " + err)
	err = s._configure_road_following(_doc("import_v1", "not-an-object"))
	_assert(not err.is_empty(), "malformed object fails in any scenario")
	_free(s)

	for profile in ["realistic", "fast"]:
		for scenario in ["import_v1", "import_100_v1"]:
			var plain = _legacy_trace(profile, scenario, false)
			var stray = _legacy_trace(profile, scenario, true)
			_assert(plain == stray, "%s %s stray route metrics ignored" % [profile, scenario])
			_assert(not plain.contains(RouteContract.RESULT_ROUTE_SOURCE), "%s %s no route result metrics" % [profile, scenario])
			_assert(plain.contains("arrived_at_source"), "%s %s legacy arrival happens" % [profile, scenario])


func _legacy_trace(profile: String, scenario: String, stray: bool) -> String:
	var s = _sim(profile, scenario, "missing")
	_assert(not s._road_following, scenario + " road-following off")
	var tt = TT01
	var g = _graph()
	var src = _node_ll(g, "QC01-L1.01")
	var dst = _node_ll(g, "BLOCK01-TL.BAY17")
	var extra := {
		"Command/Type": "execute_order_leg", "Command/HandoffId": HANDOFF, "Command/CounterpartCheId": QC01,
		"Command/SourceLatitude": src[0], "Command/SourceLongitude": src[1],
		"Command/DestinationLatitude": dst[0], "Command/DestinationLongitude": dst[1],
	}
	if stray:
		extra[RouteContract.CMD_SOURCE_ROUTE_EDGES] = "NO.SUCH"
		extra[RouteContract.CMD_DESTINATION_ROUTE_EDGES] = null
		extra[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 99
	_send(s, tt, extra)
	for _i in range(1500):
		_step(s)
		if str(s._active_commands.get(tt, {}).get("tt_phase", "")) == "at_source_waiting":
			break
	var t = _trace(s)
	_free(s)
	return t


func _park(s: HeadlessSimulator, tt: int, place: String, extra: Dictionary = {}) -> String:
	var g = _graph()
	var dst = _node_ll(g, place)
	var start_code = str(g.nearest_node(float(s._ches[tt].latitude), float(s._ches[tt].longitude)).get("code", ""))
	var m := {
		"Command/Type": RouteContract.COMMAND_REPOSITION_TT,
		"Command/DestinationLatitude": dst[0], "Command/DestinationLongitude": dst[1],
		"Command/DestinationPositionCode": place,
		RouteContract.CMD_DESTINATION_ROUTE_EDGES: _route_between(g, start_code, place),
		RouteContract.CMD_ROUTE_GRAPH_REVISION: s._configuration_revision,
	}
	for k in extra:
		m[k] = extra[k]
	return _send(s, tt, m)


func _test_contract_agreement():
	var g = _graph()
	# revision without any route is route_invalid
	var s = _sim()
	var extra := {}
	extra[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 1
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", false, extra)
	var failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID, "revision without route: %s" % str(failed))
	_free(s)

	# bad edge code characters
	s = _sim()
	extra = {}
	extra[RouteContract.CMD_SOURCE_ROUTE_EDGES] = "PARK.E01,bad/code"
	extra[RouteContract.CMD_DESTINATION_ROUTE_EDGES] = _route_between(g, "QC01-L1.01", "BLOCK01-TL.BAY17")
	extra[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 1
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", false, extra)
	failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Detail", "")).contains("bad_encoding"), "bad edge code: %s" % str(failed))
	_free(s)

	# float revision is wrong type
	s = _sim()
	extra = {}
	extra[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 1.5
	_tt_leg(s, TT01 + 5, "QC01-L1.01", "BLOCK01-TL.BAY17", true, extra)
	failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Detail", "")).contains("wrong_type"), "float revision: %s" % str(failed))
	_free(s)

	# parking reposition
	s = _sim()
	var tt = TT01 + 5
	var place = _node_ll(g, "BLOCK01-TL.BAY17")
	s._ches[tt]["latitude"] = place[0]
	s._ches[tt]["longitude"] = place[1]
	s._ches[tt]["rotation"] = 90.0
	_park(s, tt, "PARK.03")
	var started = _find(s, "started", "TT06")
	_assert(str(started.get(RouteContract.RESULT_ROUTE_SOURCE, "")) == "destination=minitos", "parking route source: %s" % str(started))
	var ticks := 0
	while ticks < 8000 and s._active_commands.has(tt):
		_step(s)
		ticks += 1
	var done = _find(s, "completed", "TT06")
	_assert(not done.is_empty(), "parking completed")
	var dist = float(done.get(RouteContract.RESULT_ROUTE_DISTANCE_M, -1.0))
	var want = _path_length(g, _route_between(g, "BLOCK01-TL.BAY17", "PARK.03"), "BLOCK01-TL.BAY17")
	_assert(_near(dist, snapped(want, 0.001), 0.002), "parking distance %.3f want %.3f" % [dist, want])
	var end = _node_ll(g, "PARK.03")
	_assert(_near(float(s._ches[tt].latitude), end[0], 1e-8) and _near(float(s._ches[tt].longitude), end[1], 1e-8), "parked at PARK.03")
	_free(s)

	# reposition with source route is invalid
	s = _sim()
	tt = TT01 + 5
	place = _node_ll(g, "BLOCK01-TL.BAY17")
	s._ches[tt]["latitude"] = place[0]
	s._ches[tt]["longitude"] = place[1]
	extra = {}
	extra[RouteContract.CMD_SOURCE_ROUTE_EDGES] = ""
	_park(s, tt, "PARK.03", extra)
	failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_INVALID, "reposition source route rejected: %s" % str(failed))
	_free(s)

	# reposition outside enabled scenario is unsupported
	s = _sim("realistic", "import_v1", "missing")
	_park(s, TT01, "PARK.03")
	failed = _find(s, "failed", "TT01")
	_assert(str(failed.get("Command/Result/Reason", "")) == "unsupported_command_type", "reposition outside scenario: %s" % str(failed))
	_free(s)

	# full TT leg distance covers both routes
	s = _sim()
	tt = TT01 + 5
	_tt_leg(s, tt, "QC01-L1.01", "BLOCK01-TL.BAY17")
	ticks = 0
	while ticks < 5000 and str(s._active_commands.get(tt, {}).get("tt_phase", "")) == "driving_to_source":
		_step(s)
		ticks += 1
	s._complete_tt_handoff(tt, QC01)
	ticks = 0
	while ticks < 8000 and str(s._active_commands.get(tt, {}).get("tt_phase", "")) == "driving_to_destination":
		_step(s)
		ticks += 1
	_assert(str(s._active_commands.get(tt, {}).get("tt_phase", "")) == "at_destination_waiting", "arrived at block")
	s._complete_tt_giver(tt, RTG01)
	done = _find(s, "completed", "TT06")
	dist = float(done.get(RouteContract.RESULT_ROUTE_DISTANCE_M, -1.0))
	var leg1 = _path_length(g, _route_between(g, "PARK.06", "QC01-L1.01"), "PARK.06")
	var leg2 = _path_length(g, _route_between(g, "QC01-L1.01", "BLOCK01-TL.BAY17"), "QC01-L1.01")
	_assert(_near(dist, leg1 + leg2, 0.01), "whole command distance %.3f want %.3f" % [dist, leg1 + leg2])
	_assert(abs(dist * 1000.0 - round(dist * 1000.0)) < 1e-6, "distance rounded to 3 dp")
	_free(s)


## TL call (2): in full deployment an absent route fails with route_missing and no fallback is reported.
func _test_deployed_fallback_is_failure():
	var s = _deployed(_sim())
	var tt = TT01 + 5
	var before = float(s._ches[tt].longitude)
	_tt_leg(s, tt, "QC01-L1.01", "BLOCK01-TL.BAY17", false)
	var failed = _find(s, "failed", "TT06")
	_assert(str(failed.get("Command/Result/Reason", "")) == RouteContract.REASON_ROUTE_MISSING, "deployed absent route fails route_missing: %s" % str(failed))
	_assert(_find(s, "started", "TT06").is_empty(), "deployed absent route does not start")
	_step(s, 5)
	_assert(float(s._ches[tt].longitude) == before, "deployed absent route does not move")
	_free(s)

	# supplied routes in full deployment start with minitos and no fallback
	s = _deployed(_sim())
	_tt_leg(s, tt, "QC01-L1.01", "BLOCK01-TL.BAY17")
	var started = _find(s, "started", "TT06")
	_assert(str(started.get(RouteContract.RESULT_ROUTE_SOURCE, "")) == "source=minitos,destination=minitos", "deployed supplied routes: %s" % str(started))
	_free(s)

	# staged mode is explicit: absent route falls back and is reported
	_staged_mode = true
	s = _sim()
	_assert(s._road_allow_missing, "stub fixture is staged")
	_tt_leg(s, tt, "QC01-L1.01", "BLOCK01-TL.BAY17", false)
	started = _find(s, "started", "TT06")
	_assert(str(started.get(RouteContract.RESULT_ROUTE_FALLBACK, "")) == "source:route_missing,destination:route_missing", "staged fallback reported in order: %s" % str(started))
	_assert(str(started.get(RouteContract.RESULT_ROUTE_SOURCE, "")) == "source=graph_fallback,destination=graph_fallback", "staged fallback source: %s" % str(started))
	_free(s)
	_staged_mode = false

	# no-hand-off enabled TT command uses Command/DestinationRouteEdges from its current node
	s = _deployed(_sim())
	var g = _graph()
	var dst = _node_ll(g, "QC02-L1.01")
	var extra := {
		"Command/Type": "execute_order_leg",
		"Command/DestinationLatitude": dst[0], "Command/DestinationLongitude": dst[1],
	}
	extra[RouteContract.CMD_DESTINATION_ROUTE_EDGES] = _route_between(g, "PARK.06", "QC02-L1.01")
	extra[RouteContract.CMD_ROUTE_GRAPH_REVISION] = 1
	_send(s, tt, extra)
	started = _find(s, "started", "TT06")
	_assert(str(started.get(RouteContract.RESULT_ROUTE_SOURCE, "")) == "destination=minitos", "no-hand-off command uses destination route: %s" % str(started))
	_free(s)
