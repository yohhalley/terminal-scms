extends RefCounted

## D-157 S1: bootstrap road graph reader, edge-list route validation and the
## staged Dijkstra fallback (design note rev 3, §1, §2, §4).
##
## Reads projection.layout.route_nodes / route_edges. Truck routing uses enabled
## edges with movement_mode "road" whose endpoints are enabled, and never
## aggregate hub edges. Distances use the same WGS-84 approximation as
## HeadlessSimulator._drive_towards (earth radius 6378137 m).

const RouteContract = preload("res://source/headless/RouteContract.gd")

const EARTH_RADIUS_M := 6378137.0

var nodes_by_id := {}
var nodes_by_code := {}
## Edge code -> edge dictionary, in bootstrap (pk) order.
var edges_by_code := {}
var edge_order: Array = []
## node id -> Array of edge codes leaving it, in bootstrap order.
var outgoing := {}
var loaded := false
var _lane_rules := {}
var _timing_distances := {}
var load_error := ""


static func distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
	var east = deg_to_rad(lon2 - lon1) * EARTH_RADIUS_M * cos(deg_to_rad(lat1))
	var north = deg_to_rad(lat2 - lat1) * EARTH_RADIUS_M
	return sqrt(east * east + north * north)


static func heading_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
	var east = deg_to_rad(lon2 - lon1) * EARTH_RADIUS_M * cos(deg_to_rad(lat1))
	var north = deg_to_rad(lat2 - lat1) * EARTH_RADIUS_M
	return fposmod(rad_to_deg(atan2(east, north)), 360.0)


func load_layout(layout) -> bool:
	nodes_by_id.clear()
	nodes_by_code.clear()
	edges_by_code.clear()
	edge_order.clear()
	outgoing.clear()
	loaded = false
	load_error = ""
	_lane_rules.clear()
	_timing_distances.clear()
	if not layout is Dictionary:
		load_error = "bootstrap projection.layout is missing"
		return false
	var raw_nodes = layout.get("route_nodes", [])
	var raw_edges = layout.get("route_edges", [])
	if not raw_nodes is Array or not raw_edges is Array or raw_nodes.is_empty() or raw_edges.is_empty():
		load_error = "bootstrap layout has no route_nodes/route_edges"
		return false
	for item in raw_nodes:
		if not item is Dictionary:
			continue
		var point = item.get("point", {})
		var coords = point.get("coordinates", []) if point is Dictionary else []
		if not coords is Array or coords.size() < 2:
			continue
		var node := {
			"id": int(item.get("id", 0)),
			"code": str(item.get("code", "")),
			"longitude": float(coords[0]),
			"latitude": float(coords[1]),
			"enabled": bool(item.get("is_enabled", true)),
			"hub": _is_hub_metadata(item.get("metadata", {})),
			"lane_role": str(item.metadata.get("lane_role", "")) if item.get("metadata") is Dictionary else "",
			"metadata": (item.metadata as Dictionary).duplicate(true) if item.get("metadata") is Dictionary else {},
		}
		nodes_by_id[node.id] = node
		nodes_by_code[node.code] = node
	# Bootstrap lists route edges in pk order; keep that order for the tie-break.
	var ordered: Array = []
	for item in raw_edges:
		if item is Dictionary:
			ordered.append(item)
	ordered.sort_custom(func(a, b): return int(a.get("id", 0)) < int(b.get("id", 0)))
	for item in ordered:
		var code = str(item.get("code", ""))
		if code.is_empty() or edges_by_code.has(code):
			continue
		var raw_cost = item.get("base_cost", 0.0)
		var edge := {
			"id": int(item.get("id", 0)),
			"code": code,
			"from": int(item.get("from_node_id", 0)),
			"to": int(item.get("to_node_id", 0)),
			"cost": _edge_cost(item),
			"truck_road": _truck_road_flag(item.get("metadata", {})),
			"enabled": bool(item.get("is_enabled", true)),
			"mode": str(item.get("movement_mode", "")),
			"hub": _is_hub_metadata(item.get("metadata", {})),
			"lane_role": str(item.metadata.get("lane_role", "")) if item.get("metadata") is Dictionary else "",
			"metadata": (item.metadata as Dictionary).duplicate(true) if item.get("metadata") is Dictionary else {},
		}
		edges_by_code[code] = edge
		edge_order.append(code)
		if not outgoing.has(edge.from):
			outgoing[edge.from] = []
		outgoing[edge.from].append(code)
	loaded = not nodes_by_id.is_empty() and not edge_order.is_empty()
	if not loaded:
		load_error = "bootstrap layout route graph is empty"
	return loaded


static func _is_hub_metadata(metadata) -> bool:
	if not metadata is Dictionary:
		return false
	var kind = str(metadata.get("aggregate_kind", ""))
	return kind == "asset" or kind == "interface" or str(metadata.get("lane_role", "")) == "hub"


func is_hub_edge(edge: Dictionary) -> bool:
	if bool(edge.get("hub", false)):
		return true
	for key in ["from", "to"]:
		var node: Dictionary = nodes_by_id.get(int(edge[key]), {})
		if bool(node.get("hub", false)):
			return true
	return false


## Agreed truck-edge predicate (BE agreement §6): metadata.truck_road is Boolean
## true, edge and both endpoints enabled, movement_mode road, and neither
## endpoint is an asset or interface hub. interface_position nodes are allowed.
static func _truck_road_flag(metadata) -> bool:
	if not metadata is Dictionary:
		return false
	var flag = metadata.get("truck_road", false)
	return typeof(flag) == TYPE_BOOL and bool(flag)


## Cost is distance_m (metres). Missing or negative is treated as 0, as MiniTOS does.
static func _edge_cost(item: Dictionary) -> float:
	var raw = item.get("distance_m", null)
	if raw == null:
		raw = item.get("base_cost", 0.0)
	if raw == null:
		return 0.0
	return max(0.0, float(raw))


func is_truck_edge(edge: Dictionary) -> bool:
	if not bool(edge.get("truck_road", false)):
		return false
	if not bool(edge.get("enabled", false)) or str(edge.get("mode", "")) != "road" or is_hub_edge(edge):
		return false
	for key in ["from", "to"]:
		var node: Dictionary = nodes_by_id.get(int(edge[key]), {})
		if node.is_empty() or not bool(node.get("enabled", false)):
			return false
	return true


## Nearest enabled node to a WGS-84 point within the match tolerance, or {}.
func nearest_node(latitude: float, longitude: float, tolerance_m := RouteContract.NODE_MATCH_TOLERANCE_M) -> Dictionary:
	var best := {}
	var best_d := INF
	var ids: Array = nodes_by_id.keys()
	ids.sort()
	for id in ids:
		var node: Dictionary = nodes_by_id[id]
		if not bool(node.enabled):
			continue
		var d = distance_m(latitude, longitude, float(node.latitude), float(node.longitude))
		if d < best_d - 1e-9:
			best_d = d
			best = node
	if best.is_empty() or best_d > tolerance_m:
		return {}
	return best


func node_by_code(code: String) -> Dictionary:
	return nodes_by_code.get(code, {})


## Validate a present route metric. value is the raw decoded metric value.
## Returns {"ok": true, "edges": [...]} or {"ok": false, "class": "<validation class>"}.
## An empty string is valid only when start and end are the same node.
func validate_route(value, start_code: String, end_code: String, revision_present: bool, revision_value, expected_revision: int, command_revision: int, entry_heading := -1.0) -> Dictionary:
	if value == null:
		return _bad("null")
	if typeof(value) != TYPE_STRING:
		return _bad("wrong_type")
	var text: String = value
	var codes: Array = []
	if not text.is_empty():
		for part in text.split(",", true):
			var code := str(part)
			if code.is_empty():
				return _bad("empty_element")
			if not _edge_code_ok(code):
				return _bad("bad_encoding")
			codes.append(code)
	if codes.size() > RouteContract.MAX_ROUTE_EDGES:
		return _bad("too_many_edges")
	if not revision_present:
		return _bad("missing_revision")
	if revision_value == null:
		return _bad("null")
	# Int64 (and Int32) decode to int. A Double or String revision is the wrong type.
	if typeof(revision_value) != TYPE_INT:
		return _bad("wrong_type")
	if int(revision_value) != expected_revision or int(revision_value) != command_revision:
		return _bad("stale_revision")
	if start_code.is_empty():
		return _bad("start_mismatch")
	if end_code.is_empty():
		return _bad("end_mismatch")
	if codes.is_empty():
		if start_code == end_code:
			if entry_heading >= 0.0 and _zero_length_heading_opposes(start_code, entry_heading):
				return _bad("forbidden_reversal")
			return {"ok": true, "edges": [], "nodes": [start_code]}
		return _bad("empty_route")
	var node_codes: Array = [start_code]
	var previous := {}
	for code in codes:
		if not edges_by_code.has(code):
			return _bad("unknown_edge")
		var edge: Dictionary = edges_by_code[code]
		if not bool(edge.enabled):
			return _bad("disabled_edge")
		var a: Dictionary = nodes_by_id.get(int(edge.from), {})
		var b: Dictionary = nodes_by_id.get(int(edge.to), {})
		if a.is_empty() or b.is_empty():
			return _bad("unknown_node")
		if not bool(a.enabled) or not bool(b.enabled):
			return _bad("disabled_node")
		if is_hub_edge(edge):
			return _bad("hub_edge")
		if str(edge.mode) != "road":
			return _bad("non_road_edge")
		if not bool(edge.get("truck_road", false)):
			return _bad("not_truck_road")
		if previous.is_empty():
			if str(a.code) != start_code:
				return _bad("start_mismatch")
			if entry_heading >= 0.0 and _opposes(entry_heading, a, b):
				return _bad("forbidden_reversal")
		else:
			if int(previous.to) != int(edge.from):
				if int(previous.from) == int(edge.to) and int(previous.to) == int(edge.from):
					return _bad("forbidden_reversal")
				return _bad("disconnected")
			if int(edge.to) == int(previous.from):
				return _bad("forbidden_reversal")
		node_codes.append(str(b.code))
		previous = edge
	var last: Dictionary = nodes_by_id.get(int(previous.to), {})
	if str(last.get("code", "")) != end_code:
		return _bad("end_mismatch")
	return {"ok": true, "edges": codes, "nodes": node_codes}


## Edge codes: [A-Za-z0-9_.:-], 1-100 characters, no trimming or case folding.
static func _edge_code_ok(code: String) -> bool:
	if code.length() < 1 or code.length() > 100:
		return false
	for i in range(code.length()):
		var c = code.unicode_at(i)
		var ok = (c >= 65 and c <= 90) or (c >= 97 and c <= 122) or (c >= 48 and c <= 57) or c == 95 or c == 46 or c == 58 or c == 45
		if not ok:
			return false
	return true


static func _bad(validation_class: String) -> Dictionary:
	return {"ok": false, "class": validation_class}


## Shortest truck route by edge cost, same algorithm and tie-break as MiniTOS
## routing._shortest_path (strict improvement only; heap ordered by cost, then
## insertion serial; outgoing edges in pk order), restricted to truck edges.
## Returns edge codes, [] when start == end, or null when no road path exists.
func shortest_route(start_code: String, end_code: String):
	var start: Dictionary = node_by_code(start_code)
	var end: Dictionary = node_by_code(end_code)
	if start.is_empty() or end.is_empty():
		return null
	if int(start.id) == int(end.id):
		return []
	var serial := 0
	var pending: Array = [[0.0, 0, int(start.id)]]
	var best := {int(start.id): 0.0}
	var previous := {}
	while not pending.is_empty():
		pending.sort_custom(func(a, b): return a[0] < b[0] if a[0] != b[0] else a[1] < b[1])
		var top: Array = pending.pop_front()
		var cost = float(top[0])
		var node_id = int(top[2])
		if cost > float(best.get(node_id, INF)):
			continue
		if node_id == int(end.id):
			break
		for code in outgoing.get(node_id, []):
			var edge: Dictionary = edges_by_code[code]
			if not is_truck_edge(edge):
				continue
			var candidate = cost + float(edge.cost)
			var to_id = int(edge.to)
			if candidate >= float(best.get(to_id, INF)):
				continue
			best[to_id] = candidate
			previous[to_id] = code
			serial += 1
			pending.append([candidate, serial, to_id])
	if not previous.has(int(end.id)):
		return null
	var path: Array = []
	var cursor = int(end.id)
	while cursor != int(start.id):
		var code = str(previous[cursor])
		path.append(code)
		cursor = int(edges_by_code[code].from)
	path.reverse()
	return path


## Node codes along a route, starting at the first edge's from node.
func route_nodes(edge_codes: Array, start_code: String) -> Array:
	var result: Array = [start_code]
	for code in edge_codes:
		var edge: Dictionary = edges_by_code[code]
		result.append(str(nodes_by_id[int(edge.to)].code))
	return result


## True when travelling from node a to node b goes against heading_deg by more
## than 90 degrees (a reversal). Headings are degrees true north, clockwise.
func _opposes(entry_heading_deg: float, a: Dictionary, b: Dictionary) -> bool:
	var h = heading_deg(float(a.latitude), float(a.longitude), float(b.latitude), float(b.longitude))
	var diff = abs(fposmod(h - entry_heading_deg + 180.0, 360.0) - 180.0)
	return diff > 90.0 + 1e-6


## Lane identifier for a working/parking node (e.g. "QC01-L1", "BLOCK01-TL", "PARK"),
## or "" for through-road / hub nodes.
func lane_of_node(code: String) -> String:
	var node: Dictionary = nodes_by_code.get(code, {})
	if node.is_empty():
		return ""
	var role := str(node.get("lane_role", ""))
	if role in [RouteContract.LANE_ROLE_QC_WORKING, RouteContract.LANE_ROLE_BLOCK_WORKING, RouteContract.LANE_ROLE_PARKING]:
		var explicit := str((node.get("metadata", {}) as Dictionary).get("lane_id", ""))
		if not explicit.is_empty():
			return explicit
		var dot := code.find(".")
		return code.substr(0, dot) if dot > 0 else code
	return ""


static func local_offset(a_lat: float, a_lon: float, b_lat: float, b_lon: float) -> Vector2:
	return Vector2(
		deg_to_rad(b_lon - a_lon) * EARTH_RADIUS_M * cos(deg_to_rad(a_lat)),
		deg_to_rad(b_lat - a_lat) * EARTH_RADIUS_M
	)


func lane_nodes(lane_id: String) -> Array:
	var result: Array = []
	for code in nodes_by_code.keys():
		if lane_of_node(str(code)) == lane_id:
			result.append(str(code))
	return result


func lane_role(lane_id: String) -> String:
	if lane_id.is_empty():
		return ""
	for code in nodes_by_code.keys():
		if lane_of_node(str(code)) == lane_id:
			return lane_role_of_node(str(code))
	return ""


func lane_block(lane_id: String) -> String:
	for code in lane_nodes(lane_id):
		var meta: Dictionary = nodes_by_code[code].get("metadata", {})
		var block := str(meta.get("block_code", ""))
		if not block.is_empty():
			return block
	return lane_id.substr(0, lane_id.length() - 3) if lane_id.ends_with("-TL") else ""


func block_lane_for(block: String) -> String:
	if block.is_empty():
		return ""
	for code in nodes_by_code.keys():
		if lane_role_of_node(str(code)) == RouteContract.LANE_ROLE_BLOCK_WORKING:
			var lane := lane_of_node(str(code))
			if lane_block(lane) == block:
				return lane
	return ""


## Right-hand traffic: a block entry that turns left across the opposite lane of a
## two-way road gives way to traffic coming from the opposite direction.
## The block lane's own direction gives the normal approach direction.
func lane_give_way(lane_id: String) -> Dictionary:
	if _lane_rules.has(lane_id):
		return _lane_rules[lane_id]
	var result := {}
	if lane_role(lane_id) == RouteContract.LANE_ROLE_BLOCK_WORKING:
		var lane_dir := Vector2.ZERO
		for code in edge_order:
			var e: Dictionary = edges_by_code[code]
			if not is_truck_edge(e):
				continue
			var a: Dictionary = nodes_by_id.get(int(e.from), {})
			var b: Dictionary = nodes_by_id.get(int(e.to), {})
			if a.is_empty() or b.is_empty():
				continue
			if lane_of_node(str(a.code)) == lane_id and lane_of_node(str(b.code)) == lane_id:
				lane_dir = local_offset(float(a.latitude), float(a.longitude), float(b.latitude), float(b.longitude))
				if lane_dir.length() > 0.001:
					break
		for code in edge_order:
			var e: Dictionary = edges_by_code[code]
			if not is_truck_edge(e):
				continue
			var a: Dictionary = nodes_by_id.get(int(e.from), {})
			var b: Dictionary = nodes_by_id.get(int(e.to), {})
			if a.is_empty() or b.is_empty():
				continue
			if lane_role_of_node(str(a.code)) != RouteContract.LANE_ROLE_THROUGH or lane_of_node(str(b.code)) != lane_id:
				continue
			var turn := local_offset(float(a.latitude), float(a.longitude), float(b.latitude), float(b.longitude))
			var crosses := lane_dir.x * turn.y - lane_dir.y * turn.x > 0.001
			var forced = (e.get("metadata", {}) as Dictionary).get("give_way", (b.get("metadata", {}) as Dictionary).get("give_way", null))
			if typeof(forced) == TYPE_BOOL:
				crosses = bool(forced)
			if crosses and lane_dir.length() > 0.001:
				var approach := fposmod(rad_to_deg(atan2(lane_dir.x, lane_dir.y)), 360.0)
				result = {
					"node": str(a.code),
					"direction": lane_dir.normalized(),
					"opposing_heading": fposmod(approach + 180.0, 360.0),
				}
			break
	_lane_rules[lane_id] = result
	return result


func _geometric_distances(start_code: String) -> Dictionary:
	var start: Dictionary = node_by_code(start_code)
	if start.is_empty():
		return {}
	var best := {int(start.id): 0.0}
	var done := {}
	while true:
		var current := -1
		var current_d := INF
		for id in best.keys():
			if not done.has(id) and float(best[id]) < current_d:
				current = int(id)
				current_d = float(best[id])
		if current < 0:
			break
		done[current] = true
		var a: Dictionary = nodes_by_id[current]
		for code in outgoing.get(current, []):
			var e: Dictionary = edges_by_code[code]
			if not is_truck_edge(e):
				continue
			var to_id := int(e.to)
			var b: Dictionary = nodes_by_id.get(to_id, {})
			if b.is_empty():
				continue
			var d := current_d + distance_m(float(a.latitude), float(a.longitude), float(b.latitude), float(b.longitude))
			if d < float(best.get(to_id, INF)):
				best[to_id] = d
	var result := {}
	for id in best.keys():
		result[str(nodes_by_id[int(id)].code)] = float(best[id])
	return result


## Longest return from a block transfer point through parking to a QC front stop,
## and longest single road drive between the scenario's transfer points.
func timing_distances() -> Dictionary:
	if not _timing_distances.is_empty():
		return _timing_distances
	var blocks: Array = []
	var parking: Array = []
	var cranes: Array = []
	for code in nodes_by_code.keys():
		var n: Dictionary = nodes_by_code[code]
		if not bool(n.enabled):
			continue
		var meta: Dictionary = n.get("metadata", {})
		var role := str(n.lane_role)
		if role == RouteContract.LANE_ROLE_BLOCK_WORKING and meta.has("position_code"):
			blocks.append(str(code))
		elif role == RouteContract.LANE_ROLE_PARKING:
			parking.append(str(code))
		elif role == RouteContract.LANE_ROLE_QC_WORKING and meta.has("position_code") and str(code).ends_with(".01"):
			cranes.append(str(code))
	var via := 0.0
	var longest := 0.0
	var from_parking := {}
	for pk in parking:
		from_parking[pk] = _geometric_distances(pk)
	for b in blocks:
		var ds := _geometric_distances(b)
		for c in cranes:
			longest = maxf(longest, float(ds.get(c, 0.0)))
		for pk in parking:
			if not ds.has(pk):
				continue
			longest = maxf(longest, float(ds[pk]))
			for c in cranes:
				if (from_parking[pk] as Dictionary).has(c):
					via = maxf(via, float(ds[pk]) + float(from_parking[pk][c]))
	for c in cranes:
		var ds := _geometric_distances(c)
		for b in blocks:
			longest = maxf(longest, float(ds.get(b, 0.0)))
	for pk in parking:
		for c in cranes:
			longest = maxf(longest, float(from_parking[pk].get(c, 0.0)))
	_timing_distances = {"via_parking_m": via, "longest_drive_m": longest}
	return _timing_distances


func lane_role_of_node(code: String) -> String:
	var node: Dictionary = nodes_by_code.get(code, {})
	return str(node.get("lane_role", ""))


func lane_capacity(lane_id: String) -> int:
	if lane_id.is_empty():
		return 0
	for code in nodes_by_code.keys():
		if lane_of_node(str(code)) == lane_id:
			var role := lane_role_of_node(str(code))
			if role == RouteContract.LANE_ROLE_QC_WORKING:
				return RouteContract.QC_LANE_CAPACITY
			if role == RouteContract.LANE_ROLE_BLOCK_WORKING:
				return RouteContract.BLOCK_LANE_CAPACITY
			if role == RouteContract.LANE_ROLE_PARKING:
				return RouteContract.PARKING_LANE_CAPACITY
			return 0
	return 0


## QA m-2: an empty route is valid only when the truck can continue forward
## from start_code without reversing (and aligns with a one-way working lane).
func _zero_length_heading_opposes(start_code: String, entry_heading_deg: float) -> bool:
	var node: Dictionary = nodes_by_code.get(start_code, {})
	if node.is_empty():
		return false
	var node_id := int(node.id)
	var out_count := 0
	var out_ok := false
	for code in outgoing.get(node_id, []):
		var edge: Dictionary = edges_by_code[code]
		if not is_truck_edge(edge):
			continue
		var b: Dictionary = nodes_by_id.get(int(edge.to), {})
		if b.is_empty():
			continue
		out_count += 1
		if not _opposes(entry_heading_deg, node, b):
			out_ok = true
			break
	if out_count > 0 and not out_ok:
		return true
	var lane := lane_of_node(start_code)
	if not lane.is_empty():
		var in_same_lane := 0
		var in_ok := false
		for code in edge_order:
			var edge: Dictionary = edges_by_code[code]
			if int(edge.to) != node_id or not is_truck_edge(edge):
				continue
			var a: Dictionary = nodes_by_id.get(int(edge.from), {})
			if a.is_empty() or lane_of_node(str(a.code)) != lane:
				continue
			in_same_lane += 1
			if not _opposes(entry_heading_deg, a, node):
				in_ok = true
				break
		if in_same_lane > 0 and not in_ok:
			return true
	return false
