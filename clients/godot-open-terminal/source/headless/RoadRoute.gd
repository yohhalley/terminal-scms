extends RefCounted

## D-157 S1/S2 road follower (design note rev 3, §2, §3). Pure data logic,
## separate from the straight-line driver _drive_towards.
##
## Stores the validated polyline (WGS-84 points), node codes, cumulative segment
## lengths and distance travelled. Each fixed step advances by speed x step
## (optionally capped by RoadTraffic for queues, reservations or RTG interlocks)
## and carries leftover distance across as many waypoints as needed. It reaches
## the exact final point by distance (no 0.5 m snap).

const RoadGraph = preload("res://source/headless/RoadGraph.gd")

## [[lat, lon], ...]
var points: Array = []
## Node codes matching points (1:1 when built via build()).
var node_codes: Array = []
## cumulative[i] = distance from the start to points[i]
var cumulative: Array = []
var length_m := 0.0
var travelled_m := 0.0


## Build from node codes (start node first). Returns false if a node is unknown.
func build(graph, codes: Array) -> bool:
	points.clear()
	node_codes.clear()
	cumulative.clear()
	length_m = 0.0
	travelled_m = 0.0
	for code in codes:
		var code_str := str(code)
		var node: Dictionary = graph.node_by_code(code_str)
		if node.is_empty():
			return false
		var p := [float(node.latitude), float(node.longitude)]
		if not points.is_empty():
			var prev: Array = points[points.size() - 1]
			var d = RoadGraph.distance_m(float(prev[0]), float(prev[1]), p[0], p[1])
			# Drop repeated points (zero-length segments) but keep the first.
			if d <= 1e-9:
				continue
			length_m += d
		points.append(p)
		node_codes.append(code_str)
		cumulative.append(length_m)
	return not points.is_empty()


func to_dict() -> Dictionary:
	return {
		"points": points.duplicate(true),
		"node_codes": node_codes.duplicate(true),
		"travelled_m": travelled_m,
	}


func from_dict(data: Dictionary) -> void:
	points = (data.get("points", []) as Array).duplicate(true)
	var raw_codes = data.get("node_codes", [])
	node_codes = (raw_codes as Array).duplicate(true) if raw_codes is Array else []
	travelled_m = float(data.get("travelled_m", 0.0))
	cumulative.clear()
	length_m = 0.0
	for i in range(points.size()):
		if i > 0:
			var a: Array = points[i - 1]
			var b: Array = points[i]
			length_m += RoadGraph.distance_m(float(a[0]), float(a[1]), float(b[0]), float(b[1]))
		cumulative.append(length_m)
	if travelled_m > length_m:
		travelled_m = length_m
	elif travelled_m < 0.0:
		travelled_m = 0.0


func is_arrived() -> bool:
	return points.size() <= 1 or travelled_m >= length_m - 1e-9


func remaining_m() -> float:
	return max(0.0, length_m - travelled_m)


## Advance along the polyline by step_m, returning the actual distance driven.
func advance(step_m: float) -> float:
	return advance_capped(step_m, length_m)


## Advance along the polyline by at most step_m without exceeding max_travelled_m.
func advance_capped(step_m: float, max_travelled_m: float) -> float:
	if step_m <= 0.0 or is_arrived():
		return 0.0
	var cap = minf(length_m, maxf(travelled_m, max_travelled_m))
	var before = travelled_m
	travelled_m = minf(cap, travelled_m + step_m)
	return travelled_m - before


## Snap follower to the end of the route (used by D-056 skip; adds no distance).
func snap_to_end() -> void:
	travelled_m = length_m


## Distance along the route of a given node code, or -1.0 if absent.
func distance_of_node(code: String) -> float:
	for i in range(node_codes.size()):
		if str(node_codes[i]) == code:
			return float(cumulative[i])
	return -1.0


## Next node ahead on the route (at or strictly ahead of travelled_m, never behind).
func next_node_ahead() -> String:
	if node_codes.is_empty():
		return ""
	for i in range(node_codes.size()):
		if float(cumulative[i]) >= travelled_m - 1e-6:
			return str(node_codes[i])
	return str(node_codes[node_codes.size() - 1])


## [from_node_code, to_node_code] for the segment containing travelled_m.
func current_segment_nodes() -> Array:
	if node_codes.is_empty():
		return []
	if node_codes.size() == 1:
		return [str(node_codes[0]), str(node_codes[0])]
	for i in range(points.size() - 1):
		if travelled_m <= float(cumulative[i + 1]) + 1e-9 or i == points.size() - 2:
			return [str(node_codes[i]), str(node_codes[i + 1])]
	return [str(node_codes[node_codes.size() - 2]), str(node_codes[node_codes.size() - 1])]


## Current pose: {latitude, longitude, heading}. Heading is -1.0 for a zero-length route.
func pose() -> Dictionary:
	return pose_at(travelled_m)


func pose_at(dist_m: float) -> Dictionary:
	if points.is_empty():
		return {}
	if points.size() == 1:
		var p: Array = points[0]
		return {"latitude": float(p[0]), "longitude": float(p[1]), "heading": -1.0, "moving": false}
	var clamped = clampf(dist_m, 0.0, length_m)
	for i in range(points.size() - 1):
		var start_d = float(cumulative[i])
		var end_d = float(cumulative[i + 1])
		if clamped <= end_d + 1e-9 or i == points.size() - 2:
			var seg_len = end_d - start_d
			var a: Array = points[i]
			var b: Array = points[i + 1]
			var t = 1.0 if seg_len <= 1e-9 else clampf((clamped - start_d) / seg_len, 0.0, 1.0)
			return {
				"latitude": lerpf(float(a[0]), float(b[0]), t),
				"longitude": lerpf(float(a[1]), float(b[1]), t),
				"heading": RoadGraph.heading_deg(float(a[0]), float(a[1]), float(b[0]), float(b[1])),
				"moving": clamped < length_m - 1e-9,
			}
	return {}


## Project a WGS-84 point onto the polyline starting from min_dist_m.
## Returns {distance_m, lateral_m, heading} or {} if no segment matches.
func project_point(lat: float, lon: float, min_dist_m := 0.0) -> Dictionary:
	if points.size() < 2:
		if points.size() == 1:
			var p: Array = points[0]
			return {
				"distance_m": 0.0,
				"lateral_m": RoadGraph.distance_m(lat, lon, float(p[0]), float(p[1])),
				"heading": -1.0,
			}
		return {}
	var best_lat_m := INF
	var best_dist_m := -1.0
	var best_heading := -1.0
	for i in range(points.size() - 1):
		var end_d = float(cumulative[i + 1])
		if end_d < min_dist_m - 1e-6:
			continue
		var start_d = float(cumulative[i])
		var a: Array = points[i]
		var b: Array = points[i + 1]
		var seg_len = end_d - start_d
		if seg_len <= 1e-9:
			continue
		var lat0 = float(a[0])
		var cos_lat = cos(deg_to_rad(lat0))
		var bx = deg_to_rad(float(b[1]) - float(a[1])) * RoadGraph.EARTH_RADIUS_M * cos_lat
		var by = deg_to_rad(float(b[0]) - float(a[0])) * RoadGraph.EARTH_RADIUS_M
		var px = deg_to_rad(lon - float(a[1])) * RoadGraph.EARTH_RADIUS_M * cos_lat
		var py = deg_to_rad(lat - float(a[0])) * RoadGraph.EARTH_RADIUS_M
		var t = clampf((px * bx + py * by) / (seg_len * seg_len), 0.0, 1.0)
		var proj_d = start_d + t * seg_len
		if proj_d < min_dist_m - 1e-6:
			continue
		var dx = px - t * bx
		var dy = py - t * by
		var lat_m = sqrt(dx * dx + dy * dy)
		if lat_m < best_lat_m - 1e-9 or (abs(lat_m - best_lat_m) <= 1e-9 and proj_d < best_dist_m):
			best_lat_m = lat_m
			best_dist_m = proj_d
			best_heading = RoadGraph.heading_deg(float(a[0]), float(a[1]), float(b[0]), float(b[1]))
	if best_dist_m < 0.0:
		return {}
	return {"distance_m": best_dist_m, "lateral_m": best_lat_m, "heading": best_heading}


## Uncongested ticks needed: ceil(length / speed / step).
static func uncongested_ticks(route_length_m: float, speed_mps: float, step_s: float) -> int:
	if route_length_m <= 0.0:
		return 0
	return int(ceil(route_length_m / speed_mps / step_s - 1e-9))
