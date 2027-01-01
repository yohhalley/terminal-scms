extends RefCounted

## D-157 S1 road follower (design note rev 3, §2). Pure data logic, separate
## from the straight-line driver _drive_towards.
##
## Stores the validated polyline (WGS-84 points), cumulative segment lengths and
## the distance travelled. Each fixed step advances by speed x step and carries
## leftover distance across as many waypoints as needed. It reaches the exact
## final point by distance (no 0.5 m snap). Corners change heading immediately.

const RoadGraph = preload("res://source/headless/RoadGraph.gd")

## [[lat, lon], ...]
var points: Array = []
## cumulative[i] = distance from the start to points[i]
var cumulative: Array = []
var length_m := 0.0
var travelled_m := 0.0


## Build from node codes (start node first). Returns false if a node is unknown.
func build(graph, node_codes: Array) -> bool:
	points.clear()
	cumulative.clear()
	length_m = 0.0
	travelled_m = 0.0
	for code in node_codes:
		var node: Dictionary = graph.node_by_code(str(code))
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
		cumulative.append(length_m)
	return not points.is_empty()


func to_dict() -> Dictionary:
	return {"points": points.duplicate(true), "travelled_m": travelled_m}


func from_dict(data: Dictionary) -> void:
	points = (data.get("points", []) as Array).duplicate(true)
	travelled_m = float(data.get("travelled_m", 0.0))
	cumulative.clear()
	length_m = 0.0
	for i in range(points.size()):
		if i > 0:
			var a: Array = points[i - 1]
			var b: Array = points[i]
			length_m += RoadGraph.distance_m(float(a[0]), float(a[1]), float(b[0]), float(b[1]))
		cumulative.append(length_m)


func is_arrived() -> bool:
	return travelled_m >= length_m - 1e-9


## Advance by distance_m. Returns the distance actually driven this call.
func advance(distance_m: float) -> float:
	var before = travelled_m
	travelled_m = min(length_m, travelled_m + max(0.0, distance_m))
	return travelled_m - before


## Current position and heading: {"latitude", "longitude", "heading", "moving"}.
func pose() -> Dictionary:
	if points.is_empty():
		return {}
	if points.size() == 1 or length_m <= 0.0:
		var only: Array = points[0]
		return {"latitude": float(only[0]), "longitude": float(only[1]), "heading": -1.0, "moving": false}
	var last = points.size() - 1
	if is_arrived():
		var end: Array = points[last]
		var before_end: Array = points[last - 1]
		return {
			"latitude": float(end[0]), "longitude": float(end[1]),
			"heading": RoadGraph.heading_deg(float(before_end[0]), float(before_end[1]), float(end[0]), float(end[1])),
			"moving": false,
		}
	var seg = 0
	while seg < last - 1 and travelled_m >= float(cumulative[seg + 1]) - 1e-9:
		seg += 1
	var a: Array = points[seg]
	var b: Array = points[seg + 1]
	var seg_len = float(cumulative[seg + 1]) - float(cumulative[seg])
	var ratio = 0.0 if seg_len <= 0.0 else clamp((travelled_m - float(cumulative[seg])) / seg_len, 0.0, 1.0)
	return {
		"latitude": float(a[0]) + (float(b[0]) - float(a[0])) * ratio,
		"longitude": float(a[1]) + (float(b[1]) - float(a[1])) * ratio,
		"heading": RoadGraph.heading_deg(float(a[0]), float(a[1]), float(b[0]), float(b[1])),
		"moving": true,
	}


## Uncongested ticks needed: ceil(length / speed / step).
static func uncongested_ticks(route_length_m: float, speed_mps: float, step_s: float) -> int:
	if route_length_m <= 0.0:
		return 0
	return int(ceil(route_length_m / speed_mps / step_s - 1e-9))
