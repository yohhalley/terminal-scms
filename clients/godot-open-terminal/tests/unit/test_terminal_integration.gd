extends SceneTree

const MQTTNodeClient = preload("res://source/terminal-sandbox/MQTTNodeClient.gd")
const SparkPlugManager = preload("res://source/sparkplugB/SparkPlugMQTTManager.gd")
const HeadlessSimulator = preload("res://source/headless/HeadlessSimulator.gd")
const TerminalWorld3D = preload("res://source/terminal-sandbox/TerminalWorld3D.gd")
const CheIntegrationPolicy = preload("res://source/terminal-sandbox/CheIntegrationPolicy.gd")
const MinitosClient = preload("res://source/terminal-sandbox/MinitosClient.gd")
const TTScene = preload("res://source/terminal-sandbox/che/TT.tscn")

var _failed := false


class FakeSparkplugManager:
	extends Node
	var calls: Array = []

	func is_broker_connected():
		return true

	func publish_device_birth(device_id: String, metrics: Array = []):
		calls.append(["DBIRTH", device_id, metrics])
		return true

	func publish_device_data(device_id: String, metrics: Array):
		calls.append(["DDATA", device_id, metrics])
		return true

	func publish_device_result(device_id: String, metrics: Array):
		calls.append(["DDATA", device_id, metrics])
		return true

	func publish_device_death(device_id: String):
		calls.append(["DDEATH", device_id, []])
		return true


class FakeMQTT:
	extends Node
	signal broker_connected
	signal broker_disconnected
	signal broker_connection_failed
	signal publish_acknowledge(packet_id: int)

	var packets: Array = []
	var last_will: Array = []
	var connected_url := ""
	var client_id := ""
	var binarymessages := false
	var verbose_level := 0
	var pinginterval := 30

	func set_last_will(topic: String, payload: PackedByteArray, retain := false, qos := 0):
		last_will = [topic, payload, retain, qos]

	func connect_to_broker(url: String):
		connected_url = url
		return true

	func set_user_pass(_username, _password):
		pass

	func disconnect_from_server():
		pass

	func cleanupsockets():
		pass

	func publish(topic: String, payload: PackedByteArray, retain := false, qos := 0):
		packets.append([topic, payload, retain, qos])
		return 0


func _initialize():
	_test_mqtt_node_che_lifecycle()
	_test_node_session_birth_and_death_certificate()
	_test_mqtt_cadence()
	_test_power_transition_contract()
	_test_headless_command_idempotency_and_restart_recovery()
	_test_move_order_state_contract()
	_test_sparkplug_topics_and_payloads()
	_test_canvas_viewport_coordinate_conversion()
	_test_che_moves_to_world_target()
	_test_che_finishes_when_step_crosses_arrival_radius()
	_test_che_zero_profile_still_translates()
	_test_layout_api_adapter()
	_test_yard_pile_outlines_follow_bay_axis()
	if _failed:
		quit(1)
	else:
		print("Terminal integration checks passed")
		quit(0)


func _test_mqtt_node_che_lifecycle():
	var client = MQTTNodeClient.new()
	var fake = FakeSparkplugManager.new()
	client._manager = fake
	client._connected = true
	var che = {
		"pk": 4,
		"name": "SC-04",
		"powered_on": true,
		"working": false,
		"latitude": 41.352,
		"longitude": 2.171,
		"fuel_level": 87.5,
	}
	_assert(client.publish_che_data(che), "First DDATA should be accepted")
	_assert(fake.calls.size() == 2, "First DDATA must publish DBIRTH followed by DDATA")
	_assert(fake.calls[0][0] == "DBIRTH" and fake.calls[1][0] == "DDATA", "CHE birth/data order is invalid")
	_assert(client.publish_che_data(che), "Subsequent DDATA should be accepted")
	_assert(fake.calls.size() == 3 and fake.calls[2][0] == "DDATA", "Subsequent telemetry must not repeat DBIRTH")
	_assert(client.publish_che_death(che), "DDEATH should be accepted for a born CHE")
	_assert(fake.calls.back()[0] == "DDEATH", "CHE death did not publish DDEATH")
	var powered_off = {"pk": 5, "name": "SC-05", "powered_on": false}
	client.publish_powered_devices([powered_off])
	_assert(fake.calls[-2][0] == "DBIRTH", "A participating powered-off CHE must still be born")
	_assert(fake.calls[-1][0] == "DDATA", "A powered-off CHE must report PoweredOn=false as data")
	_assert(client._format_broker_url("broker.example", 8883, "") == "ssl://broker.example:8883", "Port 8883 must default to TLS")
	client.free()
	fake.free()


func _test_sparkplug_topics_and_payloads():
	var manager = SparkPlugManager.new()
	var mqtt = FakeMQTT.new()
	manager.mqtt = mqtt
	manager.group_id = "GROUP"
	manager.node_id = "NODE"
	manager._state = 2
	manager.publish_device_birth("CHE_4", [{"name": "State/PoweredOn", "type": "Boolean", "value": true}])
	manager.publish_device_data("CHE_4", [{"name": "Position/Latitude", "type": "Double", "value": 41.352}])
	manager.publish_device_death("CHE_4")
	_assert(mqtt.packets.size() == 3, "Expected one Sparkplug packet per lifecycle event")
	_assert(mqtt.packets[0][0] == "spBv1.0/GROUP/DBIRTH/NODE/CHE_4", "DBIRTH topic is invalid")
	_assert(mqtt.packets[1][0] == "spBv1.0/GROUP/DDATA/NODE/CHE_4", "DDATA topic is invalid")
	_assert(mqtt.packets[2][0] == "spBv1.0/GROUP/DDEATH/NODE/CHE_4", "DDEATH topic is invalid")
	for packet in mqtt.packets:
		_assert((packet[1] as PackedByteArray).size() > 0, "Sparkplug payload must not be empty")
	var decoded = SparkPlugManager.decode_payload(mqtt.packets[0][1])
	var metrics = SparkPlugManager.metrics_by_name(decoded)
	_assert(decoded.get("seq") == 0, "First Sparkplug payload must use sequence zero")
	_assert(metrics.get("State/PoweredOn") == true, "Sparkplug decoder must preserve Boolean metrics")
	manager.free()
	mqtt.free()


func _test_node_session_birth_and_death_certificate():
	var manager = SparkPlugManager.new()
	var mqtt = FakeMQTT.new()
	manager.mqtt = mqtt
	manager.add_child(mqtt)
	get_root().add_child(manager)
	manager.group_id = "GROUP"
	manager.node_id = "NODE"
	manager.broker_url = "ssl://broker.example:8883"
	manager.birth_death_sequence = 7
	manager.set_node_birth_metrics([
		{"name": "Session/Id", "type": "String", "value": "session-1"},
	])
	manager.connect_to_broker()
	_assert(mqtt.connected_url == manager.broker_url, "Sparkplug manager must connect to the configured broker URL")
	_assert(mqtt.last_will.size() == 4, "Broker connection must include a death certificate")
	_assert(mqtt.last_will[0] == "spBv1.0/GROUP/NDEATH/NODE", "Death certificate must use the NDEATH topic")
	_assert((mqtt.last_will[1] as PackedByteArray).size() > 0, "Death certificate payload must include bdSeq")
	_assert(not _protobuf_top_level_fields(mqtt.last_will[1]).has(3), "NDEATH last will must omit the seq field")
	manager._on_transport_connected()
	_assert(mqtt.packets.size() == 1, "Broker connection must immediately emit NBIRTH")
	_assert(mqtt.packets[0][0] == "spBv1.0/GROUP/NBIRTH/NODE", "NBIRTH topic is invalid")
	var birth_metrics = SparkPlugManager.metrics_by_name(SparkPlugManager.decode_payload(mqtt.packets[0][1]))
	_assert(birth_metrics.get("Session/Id") == "session-1", "NBIRTH must carry the OES session identity")
	_assert(manager.publish_node_death(), "Intentional NDEATH should be queued before disconnect")
	_assert(mqtt.packets[1][0] == "spBv1.0/GROUP/NDEATH/NODE", "Intentional NDEATH topic is invalid")
	_assert(mqtt.packets[1][3] == 1, "Intentional NDEATH must use QoS 1")
	_assert(not _protobuf_top_level_fields(mqtt.packets[1][1]).has(3), "Intentional NDEATH must omit the seq field")
	manager.free()


func _test_mqtt_cadence():
	_assert(not CheIntegrationPolicy.should_publish_data(true, true, 1000, 2999), "WORKING telemetry must wait two seconds")
	_assert(CheIntegrationPolicy.should_publish_data(true, true, 1000, 3000), "WORKING telemetry must publish every two seconds")
	_assert(not CheIntegrationPolicy.should_publish_data(true, false, 1000, 20999), "IDLE telemetry must wait twenty seconds")
	_assert(CheIntegrationPolicy.should_publish_data(true, false, 1000, 21000), "IDLE telemetry must publish every twenty seconds")
	_assert(not CheIntegrationPolicy.should_publish_data(false, false, 0, 999999), "Powered-off CHE must not publish DDATA")


func _test_power_transition_contract():
	_assert(CheIntegrationPolicy.transition_events(false, true) == ["DDATA"], "Turning a born CHE on must emit DDATA")
	_assert(CheIntegrationPolicy.transition_events(true, true).is_empty(), "No power transition must remain silent")
	_assert(CheIntegrationPolicy.transition_events(true, false) == ["DDATA"], "Turning a CHE off must emit PoweredOn=false as DDATA")
	_assert(CheIntegrationPolicy.transition_events(false, false).is_empty(), "An already-off CHE must remain silent")


func _test_headless_command_idempotency_and_restart_recovery():
	var state_path = ProjectSettings.globalize_path("user://simulation_runtime_state.json")
	DirAccess.remove_absolute(state_path)
	var simulator = HeadlessSimulator.new()
	var fake = FakeSparkplugManager.new()
	simulator._session_id = "11111111-1111-4111-8111-111111111111"
	simulator._site_id = "22222222-2222-4222-8222-222222222222"
	simulator._configuration_revision = 7
	simulator._configuration_checksum = "checksum-7"
	simulator._mqtt._manager = fake
	simulator._mqtt._connected = true
	simulator._mqtt_connected = true
	simulator._ches = {17: {
		"pk": 17,
		"name": "SC01",
		"powered_on": true,
		"working": false,
		"is_available": true,
		"is_dispatched": false,
		"is_in_maintenance": false,
		"latitude": 41.35,
		"longitude": 2.17,
	}}
	var command_id = "33333333-3333-4333-8333-333333333333"
	var metrics = {
		"Command/Id": command_id,
		"Command/CheId": 17,
		"Command/SessionId": simulator._session_id,
		"Command/SiteId": simulator._site_id,
		"Command/ConfigurationRevision": 7,
		"Command/ExpiresAtMs": 600000,
		"Command/AssignmentId": "44444444-4444-4444-8444-444444444444",
		"Command/DestinationLatitude": 41.351,
		"Command/DestinationLongitude": 2.171,
	}
	simulator._on_sparkplug_command("spBv1.0/GROUP/DCMD/NODE/SC01", "DCMD", "SC01", metrics)
	var original_call_count = fake.calls.size()
	var result_id = str(simulator._command_outcomes[command_id].result_id)
	_assert(simulator._active_commands.size() == 1, "A valid DCMD must create one physical action")
	simulator._on_sparkplug_command("spBv1.0/GROUP/DCMD/NODE/SC01", "DCMD", "SC01", metrics)
	_assert(simulator._active_commands.size() == 1, "A duplicate DCMD must not create a second physical action")
	_assert(fake.calls.size() == original_call_count + 1, "A duplicate DCMD must only replay the recorded result")
	_assert(str(simulator._command_outcomes[command_id].result_id) == result_id, "A duplicate DCMD must preserve the original result identity")
	var moved_che: Dictionary = simulator._ches[17]
	moved_che.latitude = 41.3505
	moved_che.longitude = 2.1705
	simulator._ches[17] = moved_che
	simulator._save_runtime_state()

	var restarted = HeadlessSimulator.new()
	restarted._session_id = simulator._session_id
	restarted._site_id = simulator._site_id
	restarted._configuration_revision = simulator._configuration_revision
	restarted._configuration_checksum = simulator._configuration_checksum
	restarted._ches = {17: {
		"pk": 17,
		"name": "SC01",
		"powered_on": true,
		"latitude": 41.35,
		"longitude": 2.17,
	}}
	restarted._load_runtime_state()
	restarted._restore_runtime_state()
	_assert(restarted._active_commands.size() == 1, "A same-session restart must recover the in-flight action")
	_assert(is_equal_approx(float(restarted._ches[17].latitude), 41.3505), "A restart must recover the latest persisted CHE position")
	_assert(restarted._command_outcomes.has(command_id), "A restart must retain the command idempotency record")

	DirAccess.remove_absolute(state_path)
	simulator._mqtt.free()
	simulator._bootstrap.free()
	simulator.free()
	restarted._mqtt.free()
	restarted._bootstrap.free()
	restarted.free()
	fake.free()


func _test_move_order_state_contract():
	var started = CheIntegrationPolicy.move_started_state()
	_assert(started.working and started.is_dispatched and not started.is_available, "A move order must set Working and Dispatched")
	var completed = CheIntegrationPolicy.move_completed_state()
	_assert(not completed.working and not completed.is_dispatched, "Arrival must return the CHE to Idle and Not Dispatched")


func _test_che_moves_to_world_target():
	var root = Node3D.new()
	get_root().add_child(root)
	var movement = TTScene.instantiate()
	root.add_child(movement)
	var completion = [false]
	movement.movement_finished.connect(func(): completion[0] = true)
	movement.configure_terminal_che({"name": "TT01"}, Vector3(6.0, 2.0, 3.0), {
		"speed_mps": 5.5,
		"acceleration_mps2": 1.2,
		"turning_radius_m": 5.0,
	}, 1.0, StandardMaterial3D.new())
	var target = Vector3(20.0, 0.0, 0.0)
	movement.move_to(target)
	for _step in range(2400):
		movement._physics_process(1.0 / 60.0)
		if not movement.is_moving():
			break
	_assert(not movement.is_moving(), "CHE movement controller must reach its commanded world target")
	_assert(completion[0], "Reaching the 50 cm arrival range must emit movement_finished")
	_assert(Vector2(movement.position.x, movement.position.z).distance_to(Vector2(target.x, target.z)) <= 0.5, "CHE must finish within 50 cm of the clicked X/Z destination")
	var visual = movement.get_node("Geometry/Body")
	_assert(visual.get_parent().get_parent() == movement, "CHE visual must be parented to the moving unit/root")
	_assert(abs(movement.rotation.y) > 0.2, "CHE must visibly rotate toward a target outside its initial heading")
	_assert(is_equal_approx(visual.rotation.y, 0.0), "CHE visual local rotation must stay relative to the moving collider/root")
	root.queue_free()


func _test_che_finishes_when_step_crosses_arrival_radius():
	var root = Node3D.new()
	get_root().add_child(root)
	var movement = TTScene.instantiate()
	root.add_child(movement)
	var completion = [false]
	movement.movement_finished.connect(func(): completion[0] = true)
	movement.configure_terminal_che({"name": "TT01"}, Vector3(6.0, 2.0, 3.0), {
		"speed_mps": 20.0,
		"acceleration_mps2": 40.0,
		"turn_speed_deg_s": 360.0,
	}, 1.0, StandardMaterial3D.new())
	movement.position = Vector3(0.0, 0.0, -2.0)
	movement.rotation.y = PI
	var target = Vector3(0.0, 0.0, 0.0)
	movement.move_to(target)
	for _step in range(30):
		movement._physics_process(0.1)
		if not movement.is_moving():
			break
	_assert(not movement.is_moving(), "CHE movement must stop when a frame segment crosses the 50 cm arrival radius")
	_assert(completion[0], "Crossing the arrival radius must emit movement_finished")
	_assert(Vector2(movement.position.x, movement.position.z).distance_to(Vector2(target.x, target.z)) <= 0.5, "CHE must snap into the commanded destination when completing")
	root.queue_free()


func _test_che_zero_profile_still_translates():
	var root = Node3D.new()
	get_root().add_child(root)
	var movement = TTScene.instantiate()
	root.add_child(movement)
	movement.configure_terminal_che({"name": "TT01"}, Vector3(6.0, 2.0, 3.0), {
		"speed_mps": 0.0,
		"acceleration_mps2": 0.0,
		"turn_speed_deg_s": 90.0,
	}, 1.0, StandardMaterial3D.new())
	movement.move_to(Vector3(0.0, 0.0, -10.0))
	for _step in range(20):
		movement._physics_process(0.1)
	var motion_state: Dictionary = movement.debug_motion_state()
	_assert(movement.position.distance_to(Vector3.ZERO) > 0.01, "CHE must translate even when API equipment speed/acceleration values are zero")
	_assert(float(motion_state.get("speed_mps", 0.0)) >= 0.5, "Movement profile must clamp speed to a useful minimum")
	_assert(float(motion_state.get("acceleration_mps2", 0.0)) >= 0.25, "Movement profile must clamp acceleration to a useful minimum")
	root.queue_free()


func _test_canvas_viewport_coordinate_conversion():
	var world = TerminalWorld3D.new()
	world.size = Vector2(1000, 500)
	world._viewport = SubViewport.new()
	world._viewport.size = Vector2i(2000, 1000)
	var converted: Vector2 = world._canvas_to_viewport_position(Vector2(250, 125))
	_assert(converted.is_equal_approx(Vector2(500, 250)), "Screen clicks must be scaled into viewport coordinates")
	var round_trip: Vector2 = world._viewport_to_canvas_position(converted)
	_assert(round_trip.is_equal_approx(Vector2(250, 125)), "Viewport projection must round-trip to HUD coordinates")
	world.map_origin_latitude = 41.35
	world.map_origin_longitude = 2.17
	world.map_angle_deg = 71.4
	world.map_units_per_meter = 1.5
	var geographic = world.world_to_geographic(world._geographic_to_world(41.351, 2.172))
	_assert(is_equal_approx(float(geographic.latitude), 41.351), "Destination latitude must round-trip through world coordinates")
	_assert(is_equal_approx(float(geographic.longitude), 2.172), "Destination longitude must round-trip through world coordinates")
	world._viewport.free()
	world.free()


func _test_layout_api_adapter():
	var client = MinitosClient.new()
	var assets = client._layout_assets_as_areas([{
		"id": 4,
		"code": "A01",
		"name": "Block A01",
		"asset_kind": "yard_block",
		"geometry": {
			"type": "Polygon",
			"coordinates": [[[-3.0, 40.0], [-2.99, 40.0], [-2.99, 40.01], [-3.0, 40.0]]],
		},
		"storage_grid": {"id": 8, "max_bays": 10, "max_rows": 6},
	}])
	_assert(assets.size() == 1, "Layout asset adapter must retain polygon assets")
	_assert(assets[0].area_type == "yard block", "Layout asset kinds must map to existing world area types")
	_assert(assets[0].block_config.max_bays == 10, "Storage-grid settings must reach TerminalWorld3D")
	var roads = client._linear_axes_as_roads([{
		"id": 5, "name": "Main road", "axis_kind": "road_centerline",
		"points": [[-3.0, 40.0], [-2.99, 40.01]], "lane_count": 2,
	}, {
		"id": 6, "name": "QC rail", "axis_kind": "crane_rail",
		"points": [[-3.0, 40.0], [-3.0, 40.01]],
	}])
	_assert(roads.size() == 1, "Only world-visible travel axes should map to legacy road rendering")
	_assert(roads[0].lane_count == 2, "Axis lane configuration must survive the adapter")
	client.free()


## GD-outline: pile outlines follow the bay axis, as the terminal editor draws
## them (terminal_editor_map_tools.js yardGridGuides). Uses the import_v1 seed's
## BLOCK01 (heading 0, bay_use_heading_axis=false: 10 bays east along the 90 m
## side, 4 rows north) from the OES scenario fixture, the layout #51 targeted.
const IMPORT_V1_FIXTURE := "../../apps/terminal-oes/execution/fixtures/scenario_import_v1_events.json"
const OUTLINE_TOLERANCE_M := 0.05


func _import_v1_block01() -> Dictionary:
	var path = ProjectSettings.globalize_path("res://").path_join(IMPORT_V1_FIXTURE).simplify_path()
	var text = FileAccess.get_file_as_string(path)
	_assert(not text.is_empty(), "import_v1 fixture must be readable at %s" % path)
	if text.is_empty():
		return {}
	var layout: Dictionary = JSON.parse_string(text)["snapshot_document"]["payload"]["layout"]
	var asset: Dictionary = {}
	for candidate in layout["assets"]:
		if candidate["code"] == "BLOCK01":
			asset = candidate
	var grid: Dictionary = {}
	for candidate in layout["storage_grids"]:
		if int(candidate["layout_asset_id"]) == int(asset.get("id", -1)):
			grid = candidate.duplicate(true)
	var piles: Array = []
	for pile in layout["piles"]:
		if int(pile["storage_grid_id"]) == int(grid.get("id", -1)):
			piles.append(pile)
	grid["piles"] = piles
	_assert(not asset.is_empty() and piles.size() == 40, "import_v1 fixture must hold BLOCK01 with its 40 piles")
	return {"asset": asset, "grid": grid}


## Builds the yard grid and returns each pile outline's corners in terminal
## metres (x east, y north), in pile order.
func _yard_outline_corners(world, grid: Dictionary) -> Array:
	world._content = Node3D.new()
	world._build_yard_grid({"block_config": grid}, 0.0)
	var outlines: Array = []
	var visual = world._content.get_node_or_null("YardGrid")
	_assert(visual != null, "Yard grid outlines must be built")
	if visual != null:
		var vertices: PackedVector3Array = visual.mesh.surface_get_arrays(0)[Mesh.ARRAY_VERTEX]
		for start in range(0, vertices.size(), 8):
			var corners: Array[Vector2] = []
			for offset in range(0, 8, 2):
				var vertex: Vector3 = vertices[start + offset]
				corners.append(Vector2(vertex.x, -vertex.z) / world.map_units_per_meter)
			outlines.append(corners)
	world._content.free()
	world._content = null
	return outlines


func _bounds(points: Array) -> Rect2:
	var rect = Rect2(points[0], Vector2.ZERO)
	for point in points:
		rect = rect.expand(point)
	return rect


func _test_yard_pile_outlines_follow_bay_axis():
	var block = _import_v1_block01()
	if block.is_empty():
		return
	var grid: Dictionary = block.grid
	_assert(float(grid.heading_deg) == 0.0 and grid.bay_use_heading_axis == false, "BLOCK01 must be the east-running block from #51")
	var world = TerminalWorld3D.new()
	var ring: Array = block.asset.geometry.coordinates[0]
	world.map_origin_latitude = float(ring[0][1])
	world.map_origin_longitude = float(ring[0][0])
	world.map_units_per_meter = 1.5
	var polygon_points: Array = []
	for point in ring:
		var world_point: Vector3 = world._geographic_to_world(float(point[1]), float(point[0]))
		polygon_points.append(Vector2(world_point.x, -world_point.z) / world.map_units_per_meter)
	var polygon = _bounds(polygon_points)
	var anchor_world: Vector3 = world._geographic_to_world(float(grid.latitude), float(grid.longitude))
	var anchor = Vector2(anchor_world.x, -anchor_world.z) / world.map_units_per_meter
	var length = float(grid.pile_length_m)
	var width = float(grid.pile_width_m)
	# The editor's yardFootprint: anchor -> bays east -> rows north.
	var bay_extent = int(grid.max_bays) * length + (int(grid.max_bays) - 1) * float(grid.bay_spacing_m)
	var row_extent = int(grid.max_rows) * width + (int(grid.max_rows) - 1) * float(grid.row_spacing_m)
	var footprint = Rect2(anchor, Vector2(bay_extent, row_extent))

	var outlines = _yard_outline_corners(world, grid)
	_assert(outlines.size() == 40, "One outline per BLOCK01 pile (got %d)" % outlines.size())
	var all_corners: Array = []
	var by_cell := {}
	for index in range(outlines.size()):
		var pile: Dictionary = grid.piles[index]
		var cell = _bounds(outlines[index])
		by_cell[Vector2i(int(pile.bay), int(pile.row))] = cell
		all_corners.append_array(outlines[index])
		_assert(abs(cell.size.x - length) <= OUTLINE_TOLERANCE_M and abs(cell.size.y - width) <= OUTLINE_TOLERANCE_M,
			"Pile %s/%s outline must be %.3f m east x %.3f m north, got %.3f x %.3f" % [pile.bay, pile.row, length, width, cell.size.x, cell.size.y])
		_assert(polygon.grow(OUTLINE_TOLERANCE_M).encloses(cell), "Pile %s/%s outline %s must lie inside the BLOCK01 polygon %s" % [pile.bay, pile.row, cell, polygon])
	var union = _bounds(all_corners)
	print("GD-outline BLOCK01: polygon %s, editor footprint %s, outlines %s" % [polygon, footprint, union])
	_assert(union.position.distance_to(footprint.position) <= OUTLINE_TOLERANCE_M and union.end.distance_to(footprint.end) <= OUTLINE_TOLERANCE_M,
		"BLOCK01 outlines %s must cover the editor footprint %s" % [union, footprint])
	_assert(abs(union.position.x - polygon.position.x) <= OUTLINE_TOLERANCE_M and union.size.x <= polygon.size.x and union.size.y <= polygon.size.y,
		"BLOCK01 bays must start at the polygon's west edge and fit its 90 x 30 m footprint")
	# Neighbouring outlines are separated by the bay and row spacing, never overlap.
	for bay in range(1, int(grid.max_bays)):
		var gap = by_cell[Vector2i(bay + 1, 1)].position.x - by_cell[Vector2i(bay, 1)].end.x
		_assert(abs(gap - float(grid.bay_spacing_m)) <= OUTLINE_TOLERANCE_M, "Bay %d/%d gap must be %.2f m, got %.3f" % [bay, bay + 1, grid.bay_spacing_m, gap])
	for row in range(1, int(grid.max_rows)):
		var gap = by_cell[Vector2i(1, row + 1)].position.y - by_cell[Vector2i(1, row)].end.y
		_assert(abs(gap - float(grid.row_spacing_m)) <= OUTLINE_TOLERANCE_M, "Row %d/%d gap must be %.2f m, got %.3f" % [row, row + 1, grid.row_spacing_m, gap])

	# Bays on the heading axis keep the length along the heading (north here).
	var heading_grid: Dictionary = grid.duplicate(true)
	heading_grid["bay_use_heading_axis"] = true
	var heading_cell = _bounds(_yard_outline_corners(world, heading_grid)[0])
	_assert(abs(heading_cell.size.x - width) <= OUTLINE_TOLERANCE_M and abs(heading_cell.size.y - length) <= OUTLINE_TOLERANCE_M,
		"bay_use_heading_axis=true must draw the pile length along the heading, got %s" % heading_cell.size)
	world.free()


func _assert(condition: bool, message: String):
	if condition:
		return
	push_error(message)
	_failed = true


func _protobuf_top_level_fields(payload: PackedByteArray) -> Array[int]:
	var fields: Array[int] = []
	var offset := 0
	while offset < payload.size():
		var key_result = _read_varint(payload, offset)
		var key = int(key_result[0])
		offset = int(key_result[1])
		fields.append(key >> 3)
		match key & 0x07:
			0:
				offset = int(_read_varint(payload, offset)[1])
			1:
				offset += 8
			2:
				var length_result = _read_varint(payload, offset)
				offset = int(length_result[1]) + int(length_result[0])
			5:
				offset += 4
			_:
				return fields
	return fields


func _read_varint(payload: PackedByteArray, offset: int) -> Array:
	var value := 0
	var shift := 0
	while offset < payload.size():
		var byte = int(payload[offset])
		offset += 1
		value |= (byte & 0x7f) << shift
		if byte & 0x80 == 0:
			break
		shift += 7
	return [value, offset]
