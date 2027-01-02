extends RefCounted

## D-157 S2: traffic, queue, reservation and RTG interlock engine
## (design note rev 3, §3, §7). Pure data logic; deterministic, zero RNG draws,
## and JSON-checkpointable alongside HeadlessSimulator state.

const RouteContract = preload("res://source/headless/RouteContract.gd")
const RoadGraph = preload("res://source/headless/RoadGraph.gd")
const RoadRoute = preload("res://source/headless/RoadRoute.gd")

const INTERSECTION_LOOKAHEAD_M := 25.0
const INTERSECTION_CLEAR_M := 8.0
const LANE_APPROACH_M := 15.0
const SAME_CORRIDOR_LATERAL_M := 5.0
const SAME_HEADING_DEG := 45.0
const OVERLAP_TOLERANCE_M := 0.01
const BLOCK01_GIVE_WAY_M := 35.0

## lane_id -> Array[int] of che_ids in strict FIFO order (front-most first).
var lane_queues := {}
## che_id -> lane_id for trucks that hold an entry reservation but have not yet
## physically crossed into the lane.
var entering_lanes := {}
## lane_id -> Array[{che_id, che_code, sim_ms}] pending entry requests.
var lane_requests := {}
## node_code -> int che_id holding the intersection reservation.
var node_reservations := {}
## node_code -> Array[{che_id, che_code, sim_ms, priority}] pending requests.
var node_requests := {}
## Ordered trucks held at their starting place until their QC (or parking) lane has room.
var dispatch_waits: Array = []


func clear() -> void:
	dispatch_waits.clear()
	lane_queues.clear()
	entering_lanes.clear()
	lane_requests.clear()
	node_reservations.clear()
	node_requests.clear()


## Register initial physical occupancy of all TTs at bootstrap (before restore).
func init_from_ches(graph, ches: Dictionary) -> void:
	clear()
	if graph == null:
		return
	var by_lane := {}
	var ids: Array = ches.keys()
	ids.sort()
	for raw_id in ids:
		var che_id := int(raw_id)
		var che: Dictionary = ches[raw_id]
		if not _is_tt(che):
			continue
		var node: Dictionary = graph.nearest_node(float(che.get("latitude", 0.0)), float(che.get("longitude", 0.0)))
		if node.is_empty():
			continue
		var lane: String = graph.lane_of_node(str(node.code))
		if lane.is_empty():
			continue
		if not by_lane.has(lane):
			by_lane[lane] = []
		by_lane[lane].append({
			"che_id": che_id,
			"lon": float(che.get("longitude", 0.0)),
			"code": str(che.get("name", "")),
			"role": str(node.get("lane_role", "")),
		})
	var lanes: Array = by_lane.keys()
	lanes.sort()
	for lane in lanes:
		var items: Array = by_lane[lane]
		var is_eastbound: bool = (not items.is_empty() and str(items[0].role) == RouteContract.LANE_ROLE_BLOCK_WORKING)
		items.sort_custom(func(a, b):
			if abs(float(a.lon) - float(b.lon)) > 1e-9:
				return float(a.lon) > float(b.lon) if is_eastbound else float(a.lon) < float(b.lon)
			return str(a.code) < str(b.code)
		)
		var q: Array = []
		for item in items:
			q.append(int(item.che_id))
		lane_queues[lane] = q


func to_dict() -> Dictionary:
	var out_queues := {}
	var q_keys: Array = lane_queues.keys()
	q_keys.sort()
	for k in q_keys:
		out_queues[str(k)] = (lane_queues[k] as Array).duplicate()
	var out_entering := {}
	var e_keys: Array = entering_lanes.keys()
	e_keys.sort()
	for k in e_keys:
		out_entering[str(int(k))] = str(entering_lanes[k])
	var out_lreq := {}
	var lr_keys: Array = lane_requests.keys()
	lr_keys.sort()
	for k in lr_keys:
		out_lreq[str(k)] = (lane_requests[k] as Array).duplicate(true)
	var out_nres := {}
	var nr_keys: Array = node_reservations.keys()
	nr_keys.sort()
	for k in nr_keys:
		out_nres[str(k)] = int(node_reservations[k])
	var out_nreq := {}
	var nq_keys: Array = node_requests.keys()
	nq_keys.sort()
	for k in nq_keys:
		out_nreq[str(k)] = (node_requests[k] as Array).duplicate(true)
	return {
		"dispatch_waits": dispatch_waits.duplicate(true),
		"lane_queues": out_queues,
		"entering_lanes": out_entering,
		"lane_requests": out_lreq,
		"node_reservations": out_nres,
		"node_requests": out_nreq,
	}


func from_dict(data: Dictionary) -> void:
	clear()
	if data.is_empty():
		return
	var raw_dispatch = data.get("dispatch_waits", [])
	if raw_dispatch is Array:
		for item in raw_dispatch:
			if item is Dictionary:
				dispatch_waits.append({
					"che_id": int(item.get("che_id", 0)),
					"che_code": str(item.get("che_code", "")),
					"lane_id": str(item.get("lane_id", "")),
					"sim_ms": int(item.get("sim_ms", 0)),
				})
	var raw_q = data.get("lane_queues", {})
	if raw_q is Dictionary:
		for k in raw_q.keys():
			var q: Array = []
			if raw_q[k] is Array:
				for item in raw_q[k]:
					q.append(int(item))
			lane_queues[str(k)] = q
	var raw_e = data.get("entering_lanes", {})
	if raw_e is Dictionary:
		for k in raw_e.keys():
			entering_lanes[int(k)] = str(raw_e[k])
	var raw_lr = data.get("lane_requests", {})
	if raw_lr is Dictionary:
		for k in raw_lr.keys():
			var arr: Array = []
			if raw_lr[k] is Array:
				for r in raw_lr[k]:
					if r is Dictionary:
						arr.append({
							"che_id": int(r.get("che_id", 0)),
							"che_code": str(r.get("che_code", "")),
							"sim_ms": int(r.get("sim_ms", 0)),
						})
			lane_requests[str(k)] = arr
	var raw_nr = data.get("node_reservations", {})
	if raw_nr is Dictionary:
		for k in raw_nr.keys():
			node_reservations[str(k)] = int(raw_nr[k])
	var raw_nq = data.get("node_requests", {})
	if raw_nq is Dictionary:
		for k in raw_nq.keys():
			var arr: Array = []
			if raw_nq[k] is Array:
				for r in raw_nq[k]:
					if r is Dictionary:
						arr.append({
							"che_id": int(r.get("che_id", 0)),
							"che_code": str(r.get("che_code", "")),
							"sim_ms": int(r.get("sim_ms", 0)),
							"priority": int(r.get("priority", 1)),
						})
			node_requests[str(k)] = arr


## Reserve the destination of the first leg when the command is accepted.
## QC overflow must remain in parking (never wait on ROAD-Q); returning trucks
## wait in their starting lane when parking is full.
func reserve_at_dispatch(che_id: int, follower: RoadRoute, graph, sim_ms: int, ches: Dictionary) -> void:
	if graph == null or follower.node_codes.is_empty():
		return
	var end_code := str(follower.node_codes[follower.node_codes.size() - 1])
	var role: String = graph.lane_role_of_node(end_code)
	if role != RouteContract.LANE_ROLE_QC_WORKING and role != RouteContract.LANE_ROLE_PARKING:
		return
	var lane: String = graph.lane_of_node(end_code)
	var start_code := str(follower.node_codes[0])
	if graph.lane_of_node(start_code) == lane or (lane_queues.get(lane, []) as Array).has(che_id):
		return
	var earlier := false
	for w in dispatch_waits:
		if str(w.lane_id) == lane and int(w.che_id) != che_id:
			earlier = true
	var q: Array = lane_queues.get(lane, [])
	if not earlier and q.size() < graph.lane_capacity(lane):
		_append_to_lane_queue(lane, che_id)
		entering_lanes[che_id] = lane
		return
	dispatch_waits.append({
		"che_id": che_id,
		"che_code": str((ches.get(che_id, {}) as Dictionary).get("name", "")),
		"lane_id": lane,
		"sim_ms": sim_ms,
	})


func is_dispatch_waiting(che_id: int) -> bool:
	for w in dispatch_waits:
		if int(w.che_id) == che_id:
			return true
	return false


func _drop_dispatch_wait(che_id: int) -> void:
	for i in range(dispatch_waits.size() - 1, -1, -1):
		if int(dispatch_waits[i].che_id) == che_id:
			dispatch_waits.remove_at(i)


## Ordered copy of a working lane's queue (che_ids, front-most first).
func lane_queue(lane_id: String) -> Array:
	return (lane_queues.get(lane_id, []) as Array).duplicate()


## Keep physical occupancy on cancel, but release any un-entered lane reservation
## and pending/held junction reservations.
func on_cancel(che_id: int) -> void:
	_drop_dispatch_wait(che_id)
	if entering_lanes.has(che_id):
		var lane := str(entering_lanes[che_id])
		entering_lanes.erase(che_id)
		_remove_from_lane_queue(lane, che_id)
	_remove_from_all_requests(che_id)
	for node_code in node_reservations.keys():
		if int(node_reservations[node_code]) == che_id:
			node_reservations.erase(node_code)


## Update occupancy and reservations immediately after a D-056 forced snap.
func on_snap(che_id: int, graph, ches: Dictionary) -> void:
	_drop_dispatch_wait(che_id)
	entering_lanes.erase(che_id)
	_remove_from_all_requests(che_id)
	for node_code in node_reservations.keys():
		if int(node_reservations[node_code]) == che_id:
			node_reservations.erase(node_code)
	for lane in lane_queues.keys():
		_remove_from_lane_queue(str(lane), che_id)
	if graph == null or not ches.has(che_id):
		return
	var che: Dictionary = ches[che_id]
	var node: Dictionary = graph.nearest_node(float(che.get("latitude", 0.0)), float(che.get("longitude", 0.0)))
	if node.is_empty():
		return
	var lane: String = graph.lane_of_node(str(node.code))
	if not lane.is_empty():
		_append_to_lane_queue(lane, che_id)


## Run once at the start of each fixed simulation step before stepping trucks.
func begin_tick(sim_ms: int, graph, ches: Dictionary, active_commands: Dictionary, rtg_states: Dictionary) -> void:
	if graph == null:
		return
	var tt_ids := _sorted_tt_ids(ches)
	# 1. Sync physical lane occupancy (mark entered, release exited).
	for che_id in tt_ids:
		var che: Dictionary = ches[che_id]
		var phys_lane := _physical_lane(che_id, che, active_commands.get(che_id, {}), graph)
		if not phys_lane.is_empty():
			if str(entering_lanes.get(che_id, "")) == phys_lane:
				entering_lanes.erase(che_id)
			_append_to_lane_queue(phys_lane, che_id)
		# Release any lane this truck is no longer physically inside and not entering.
		var q_lanes: Array = lane_queues.keys()
		q_lanes.sort()
		for lane in q_lanes:
			var lane_s := str(lane)
			if not (lane_queues[lane_s] as Array).has(che_id):
				continue
			if lane_s == phys_lane:
				continue
			if str(entering_lanes.get(che_id, "")) == lane_s:
				continue
			_remove_from_lane_queue(lane_s, che_id)

	# Grant dispatch reservations in dispatch order before gathering traffic requests.
	var remaining_dispatch: Array = []
	for w in dispatch_waits:
		var wid := int(w.che_id)
		if not ches.has(wid) or not active_commands.has(wid):
			continue
		var wlane := str(w.lane_id)
		var wq: Array = lane_queues.get(wlane, [])
		var blocked_by_earlier := false
		for prev in remaining_dispatch:
			if str(prev.lane_id) == wlane:
				blocked_by_earlier = true
		if not blocked_by_earlier and wq.size() < graph.lane_capacity(wlane):
			_append_to_lane_queue(wlane, wid)
			entering_lanes[wid] = wlane
		else:
			remaining_dispatch.append(w)
	dispatch_waits = remaining_dispatch

	# 2. Gather lane-entry requests and intersection node requests from driving TTs.
	var active_lane_reqs := {}
	var active_node_reqs := {}
	var truck_junction_groups := {}
	for che_id in tt_ids:
		var cmd = active_commands.get(che_id, {})
		if not (cmd is Dictionary) or not (cmd.get("road") is Dictionary):
			continue
		var phase := str(cmd.get("tt_phase", ""))
		if phase == "at_source_waiting" or phase == "at_destination_waiting":
			continue
		var follower := _follower_of(cmd)
		if follower.is_arrived() or is_dispatch_waiting(che_id):
			continue
		var che_code := str(ches[che_id].get("name", ""))
		# Lane entry request?
		var next_entry := _next_unheld_lane_entry(che_id, follower, graph)
		if not next_entry.is_empty():
			var lane_id := str(next_entry.lane_id)
			var hold_d := float(next_entry.hold_dist)
			if follower.travelled_m >= hold_d - LANE_APPROACH_M:
				if not active_lane_reqs.has(lane_id):
					active_lane_reqs[lane_id] = []
				var req_ms := _existing_lane_request_ms(lane_id, che_id, sim_ms)
				active_lane_reqs[lane_id].append({"che_id": che_id, "che_code": che_code, "sim_ms": req_ms})
		# Intersection node requests?
		var hold_node := ""
		if not next_entry.is_empty():
			var hn_lane := str(next_entry.lane_id)
			var cap_ok: bool = (lane_queues.get(hn_lane, []) as Array).size() < graph.lane_capacity(hn_lane)
			var rtg_ok: bool = not _rtg_gantrying_on_lane(hn_lane, rtg_states)
			var gw_ok: bool = not _give_way_conflict(hn_lane, graph, ches, active_commands, che_id)
			if not (cap_ok and rtg_ok and gw_ok):
				hold_node = str(next_entry.get("hold_node", ""))
		truck_junction_groups[che_id] = []
		for group in _upcoming_junction_groups(follower, graph):
			var codes: Array = []
			var contains_hold := false
			for j in group:
				codes.append(str(j.code))
				if not hold_node.is_empty() and str(j.code) == hold_node:
					contains_hold = true
			# Do not take any part of a group while waiting for a full lane.
			if contains_hold:
				continue
			(truck_junction_groups[che_id] as Array).append(codes)
			for j in group:
				var j_code := str(j.code)
				var prio := int(j.priority)
				if not active_node_reqs.has(j_code):
					active_node_reqs[j_code] = []
				var req_ms := _existing_node_request_ms(j_code, che_id, sim_ms)
				active_node_reqs[j_code].append({
					"che_id": che_id,
					"che_code": che_code,
					"sim_ms": req_ms,
					"priority": prio,
				})

	# 3. Resolve lane entry reservations (FIFO by sim_ms, then che_code).
	lane_requests = active_lane_reqs
	var req_lanes: Array = lane_requests.keys()
	req_lanes.sort()
	for lane_id in req_lanes:
		var lane_s := str(lane_id)
		var cap: int = graph.lane_capacity(lane_s)
		if cap <= 0:
			continue
		var reqs: Array = lane_requests[lane_s]
		reqs.sort_custom(func(a, b):
			if int(a.sim_ms) != int(b.sim_ms):
				return int(a.sim_ms) < int(b.sim_ms)
			return str(a.che_code) < str(b.che_code)
		)
		lane_requests[lane_s] = reqs
		if _rtg_gantrying_on_lane(lane_s, rtg_states):
			continue
		for req in reqs:
			var cid := int(req.che_id)
			if _give_way_conflict(lane_s, graph, ches, active_commands, cid):
				continue
			var q: Array = lane_queues.get(lane_s, [])
			if q.has(cid):
				continue
			if q.size() >= cap:
				break
			_append_to_lane_queue(lane_s, cid)
			entering_lanes[cid] = lane_s

	# 4. Resolve intersection node reservations (holder -> priority -> sim_ms -> che_code).
	node_requests = active_node_reqs
	# Drop reservations for nodes whose holder is no longer requesting/crossing.
	for n_code in node_reservations.keys():
		var holder := int(node_reservations[n_code])
		if not _list_has_che(node_requests.get(n_code, []), holder):
			node_reservations.erase(n_code)
	var req_nodes: Array = node_requests.keys()
	req_nodes.sort()
	for n_code in req_nodes:
		var reqs: Array = node_requests[n_code]
		reqs.sort_custom(func(a, b):
			if int(a.priority) != int(b.priority):
				return int(a.priority) < int(b.priority)
			if int(a.sim_ms) != int(b.sim_ms):
				return int(a.sim_ms) < int(b.sim_ms)
			return str(a.che_code) < str(b.che_code)
		)
		node_requests[n_code] = reqs
	_resolve_junction_groups(truck_junction_groups)


func _resolve_junction_groups(truck_groups: Dictionary) -> void:
	var candidates: Array = []
	var retained := {}
	var truck_ids: Array = truck_groups.keys()
	truck_ids.sort()
	for raw_id in truck_ids:
		var cid := int(raw_id)
		for group in truck_groups[cid]:
			var codes: Array = group
			if codes.is_empty():
				continue
			var owned := 0
			var first_ms := 9223372036854775807
			var priority := -1
			var che_code := ""
			for n in codes:
				if int(node_reservations.get(str(n), 0)) == cid:
					owned += 1
				for req in node_requests.get(str(n), []):
					if int(req.che_id) == cid:
						first_ms = mini(first_ms, int(req.sim_ms))
						if priority < 0:
							priority = int(req.priority)
						che_code = str(req.che_code)
						break
			var complete := owned == codes.size()
			if complete:
				for n in codes:
					retained[str(n)] = cid
			candidates.append({
				"che_id": cid,
				"che_code": che_code,
				"nodes": codes,
				"holder": owned > 0,
				"complete": complete,
				"priority": priority,
				"sim_ms": first_ms,
			})

	# Keep complete holders. Drop partial groups, including split reservations
	# restored from an older checkpoint, and grant those groups atomically.
	for n in node_reservations.keys():
		if int(retained.get(n, 0)) != int(node_reservations[n]):
			node_reservations.erase(n)

	candidates.sort_custom(func(a, b):
		if bool(a.holder) != bool(b.holder):
			return bool(a.holder)
		if int(a.priority) != int(b.priority):
			return int(a.priority) < int(b.priority)
		if int(a.sim_ms) != int(b.sim_ms):
			return int(a.sim_ms) < int(b.sim_ms)
		if str(a.che_code) != str(b.che_code):
			return str(a.che_code) < str(b.che_code)
		return int(a.che_id) < int(b.che_id)
	)
	for c in candidates:
		if bool(c.complete):
			continue
		var cid := int(c.che_id)
		var available := true
		for n in c.nodes:
			var holder := int(node_reservations.get(str(n), 0))
			if node_reservations.has(str(n)) and holder != cid:
				available = false
				break
		if available:
			for n in c.nodes:
				node_reservations[str(n)] = cid


## Compute the furthest distance along follower this truck may reach this tick.
func compute_max_travelled_m(
	che_id: int,
	follower: RoadRoute,
	command: Dictionary,
	graph,
	ches: Dictionary,
	active_commands: Dictionary,
	rtg_states: Dictionary
) -> float:
	var limit := follower.length_m
	if graph == null or follower.is_arrived():
		return limit

	if is_dispatch_waiting(che_id):
		return follower.travelled_m

	# Rule 1: Working lane capacity & entry reservation gate.
	var next_entry := _next_unheld_lane_entry(che_id, follower, graph)
	if not next_entry.is_empty():
		limit = minf(limit, maxf(follower.travelled_m, float(next_entry.hold_dist)))

	# Rule 2: a block entry that crosses the opposite lane gives way to oncoming traffic.
	for i in range(1, follower.node_codes.size()):
		var prev_code := str(follower.node_codes[i - 1])
		var cur_code := str(follower.node_codes[i])
		var entry_lane: String = graph.lane_of_node(cur_code)
		if entry_lane.is_empty() or graph.lane_of_node(prev_code) == entry_lane:
			continue
		var entry_d := float(follower.cumulative[i - 1])
		if entry_d < follower.travelled_m - 1e-6:
			continue
		var rule: Dictionary = graph.lane_give_way(entry_lane)
		if not rule.is_empty() and str(rule.node) == prev_code:
			if _give_way_conflict(entry_lane, graph, ches, active_commands, che_id):
				limit = minf(limit, maxf(follower.travelled_m, entry_d - RouteContract.JUNCTION_HOLD_M))
		break

	# Rule 3: Intersection / junction node reservation.
	for group in _upcoming_junction_groups(follower, graph):
		var group_held := true
		for j in group:
			if int(node_reservations.get(str(j.code), 0)) != che_id:
				group_held = false
				break
		if group_held:
			continue
		for j in group:
			var j_dist := float(j.dist)
			if j_dist < follower.travelled_m - 1e-6:
				continue
			limit = minf(limit, maxf(follower.travelled_m, j_dist - RouteContract.JUNCTION_HOLD_M))
			break

	# Rule 4: 20 m centre-to-centre following distance behind any truck ahead
	# on the same lane or same road corridor (no overtaking).
	var my_lane := _physical_lane(che_id, ches[che_id], command, graph)
	var tt_ids := _sorted_tt_ids(ches)
	for other_id in tt_ids:
		if other_id == che_id:
			continue
		var other_che: Dictionary = ches[other_id]
		var other_cmd = active_commands.get(other_id, {})
		var other_lane := _physical_lane(other_id, other_che, other_cmd, graph)
		var same_lane_ahead := false
		if not my_lane.is_empty() and my_lane == other_lane:
			var q: Array = lane_queues.get(my_lane, [])
			var i_me := q.find(che_id)
			var i_other := q.find(other_id)
			if i_other >= 0 and (i_me < 0 or i_other < i_me):
				same_lane_ahead = true
		var proj := follower.project_point(
			float(other_che.get("latitude", 0.0)),
			float(other_che.get("longitude", 0.0)),
			maxf(0.0, follower.travelled_m - 1.0)
		)
		if proj.is_empty():
			continue
		var proj_d := float(proj.distance_m)
		var lat_m := float(proj.lateral_m)
		var seg_h := float(proj.heading)
		var coincident := false
		if proj_d <= follower.travelled_m + 1e-6:
			var me: Dictionary = ches[che_id]
			coincident = RoadGraph.distance_m(
				float(me.get("latitude", 0.0)), float(me.get("longitude", 0.0)),
				float(other_che.get("latitude", 0.0)), float(other_che.get("longitude", 0.0))
			) <= OVERLAP_TOLERANCE_M
			var queued_leader := false
			if same_lane_ahead:
				var lane_q: Array = lane_queues.get(my_lane, [])
				queued_leader = lane_q.find(che_id) >= 0
			if coincident:
				if not _overlapping_truck_blocks(che_id, other_id, my_lane, ches, active_commands):
					continue
			elif not queued_leader:
				continue
		if not same_lane_ahead:
			if lat_m > SAME_CORRIDOR_LATERAL_M:
				continue
			var other_h := float(other_che.get("rotation", -1.0))
			if other_h >= 0.0 and seg_h >= 0.0:
				var diff := absf(fposmod(other_h - seg_h + 180.0, 360.0) - 180.0)
				if diff > SAME_HEADING_DEG:
					# Opposite through traffic passes in the directional lanes of a two-way
					# road. Idle or cancelled trucks are physical obstacles in any direction.
					# A truck turning into or out of a working lane also yields to oncoming
					# through traffic. Other crossing conflicts use junction reservations.
					var other_idle: bool = not (other_cmd is Dictionary) or not (other_cmd.get("road") is Dictionary)
					if not other_idle:
						var my_through := _drives_through_at(follower, graph, proj_d)
						var other_f := _follower_of(other_cmd)
						var other_through := _drives_through_at(other_f, graph, other_f.travelled_m + 0.01)
						if my_through or not other_through or diff < 135.0:
							# Through traffic still stops short of an oncoming truck held at a
							# lane entry whose capacity is full, if that truck blocks its path.
							if not (my_through and diff >= 135.0 and _full_lane_holding(int(other_id), other_cmd, graph)):
								continue
			# Also check lane queue ordering: if other is in a working lane ahead
			# that we are entering or already inside, respect 20 m spacing.
		var eff_d := proj_d
		if same_lane_ahead and proj_d >= follower.length_m - 1e-6 and not follower.points.is_empty():
			var end_pt: Array = follower.points[follower.points.size() - 1]
			var past_m := RoadGraph.distance_m(float(end_pt[0]), float(end_pt[1]), float(other_che.get("latitude", 0.0)), float(other_che.get("longitude", 0.0)))
			if past_m > 1e-3:
				eff_d += past_m
		var safe_d := maxf(follower.travelled_m, eff_d - RouteContract.FOLLOWING_DISTANCE_M)
		# Avoid WGS-84 sub-millimetre rounding leaving a truck stuck 0.1 mm short of
		# an exact 20 m spaced stop node (e.g. PARK.02 behind PARK.01, QC .02 behind .01).
		if eff_d - RouteContract.FOLLOWING_DISTANCE_M >= follower.length_m - 0.05:
			safe_d = follower.length_m
		limit = minf(limit, safe_d)

	# Rule 5: RTG interlocks inside block lanes.
	for rtg_id in rtg_states.keys():
		var st: Dictionary = rtg_states[rtg_id]
		var rtg_lane := str(st.get("lane", ""))
		if rtg_lane.is_empty():
			continue
		var rtg_dist := _project_onto_lane_portion(
			follower, graph, rtg_lane,
			float(st.get("latitude", 0.0)),
			float(st.get("longitude", 0.0))
		)
		if rtg_dist < 0.0:
			continue
		var gantrying := bool(st.get("gantrying", false))
		var over_lane := bool(st.get("over_lane", false))
		if gantrying:
			if follower.travelled_m < rtg_dist - RouteContract.RTG_CLEARANCE_M + 1.0:
				var hold_rtg := maxf(follower.travelled_m, rtg_dist - RouteContract.RTG_CLEARANCE_M)
				limit = minf(limit, hold_rtg)
		elif over_lane:
			# A truck whose own transfer point is at (or before) a stationary RTG
			# may reach that point. Trucks that would pass under the RTG still hold.
			var ends_here := false
			if not follower.node_codes.is_empty():
				var last_code := str(follower.node_codes[follower.node_codes.size() - 1])
				if graph.lane_of_node(last_code) == rtg_lane and follower.length_m <= rtg_dist + 0.5:
					ends_here = true
			if ends_here:
				continue
			if follower.travelled_m < rtg_dist - RouteContract.RTG_CLEARANCE_M + 1.0:
				var hold_rtg := maxf(follower.travelled_m, rtg_dist - RouteContract.RTG_CLEARANCE_M)
				limit = minf(limit, hold_rtg)
			elif follower.travelled_m <= rtg_dist + 2.5:
				limit = minf(limit, follower.travelled_m)

	return limit


## True when an RTG must hold its gantry because a truck is already passing
## inside its block lane (prevents RTG from gantrying into a passing truck).
func rtg_gantry_blocked_by_truck(
	rtg_id: int,
	rtg_lane: String,
	rtg_che: Dictionary,
	rtg_command: Dictionary,
	graph,
	ches: Dictionary,
	active_commands: Dictionary
) -> bool:
	if rtg_lane.is_empty() or graph == null:
		return false
	# Once the RTG has already begun moving its gantry, trucks yield to it.
	if bool(rtg_command.get("gantry_moving", false)):
		return false
	var rtg_lat := float(rtg_che.get("latitude", 0.0))
	var rtg_lon := float(rtg_che.get("longitude", 0.0))
	var tgt_lon := float(rtg_command.get("gantry_target_lon", rtg_lon))
	var min_lon := minf(rtg_lon, tgt_lon)
	var max_lon := maxf(rtg_lon, tgt_lon)
	for raw_id in _sorted_tt_ids(ches):
		var che_id := int(raw_id)
		var che: Dictionary = ches[che_id]
		var cmd = active_commands.get(che_id, {})
		var phys := _physical_lane(che_id, che, cmd, graph)
		if phys != rtg_lane:
			continue
		# A truck stopped at its own transfer point waiting for THIS RTG does not
		# block this RTG from gantrying to serve it.
		if cmd is Dictionary:
			var phase := str(cmd.get("tt_phase", ""))
			if phase == "at_destination_waiting" and int(cmd.get("counterpart_che_id", 0)) == rtg_id:
				continue
		var tt_lat := float(che.get("latitude", 0.0))
		var tt_lon := float(che.get("longitude", 0.0))
		var d := RoadGraph.distance_m(rtg_lat, rtg_lon, tt_lat, tt_lon)
		if d <= RouteContract.RTG_CLEARANCE_M + 1.0:
			return true
		if tt_lon >= min_lon and tt_lon <= max_lon:
			return true
	return false


# --- Internal helpers ---

func _full_lane_holding(che_id: int, cmd, graph) -> bool:
	if not (cmd is Dictionary) or not (cmd.get("road") is Dictionary):
		return false
	if not bool((cmd.road as Dictionary).get("traffic_waiting", false)):
		return false
	var f := _follower_of(cmd)
	var entry := _next_unheld_lane_entry(che_id, f, graph)
	if entry.is_empty():
		return false
	var lane := str(entry.lane_id)
	return (lane_queues.get(lane, []) as Array).size() >= graph.lane_capacity(lane)


func _drives_through_at(follower: RoadRoute, graph, dist_m: float) -> bool:
	var codes: Array = follower.node_codes
	for i in range(codes.size() - 1):
		if dist_m <= float(follower.cumulative[i + 1]) + 1e-6 or i == codes.size() - 2:
			return graph.lane_role_of_node(str(codes[i])) == RouteContract.LANE_ROLE_THROUGH and graph.lane_role_of_node(str(codes[i + 1])) == RouteContract.LANE_ROLE_THROUGH
	return false


func _is_held(che_id: int, che: Dictionary, cmd) -> bool:
	if not (cmd is Dictionary) or not (cmd.get("road") is Dictionary):
		return true
	if is_dispatch_waiting(che_id):
		return true
	var phase := str(cmd.get("tt_phase", ""))
	if phase == "at_source_waiting" or phase == "at_destination_waiting":
		return true
	return bool((cmd.road as Dictionary).get("traffic_waiting", false))


func _other_drives_through(che_id: int, che: Dictionary, cmd, graph) -> bool:
	if _is_held(che_id, che, cmd):
		return false
	var f := _follower_of(cmd)
	var seg := f.current_segment_nodes()
	if seg.size() != 2:
		return false
	return graph.lane_role_of_node(str(seg[0])) == RouteContract.LANE_ROLE_THROUGH and graph.lane_role_of_node(str(seg[1])) == RouteContract.LANE_ROLE_THROUGH


## At the same position, a stationary truck blocks the other truck. If both are
## driving, lane order and then equipment code decide which one leaves first.
func _overlapping_truck_blocks(che_id: int, other_id, my_lane: String, ches: Dictionary, active_commands: Dictionary) -> bool:
	var other_cmd = active_commands.get(int(other_id), {})
	if _is_held(int(other_id), ches[other_id], other_cmd):
		return true
	if not my_lane.is_empty():
		var q: Array = lane_queues.get(my_lane, [])
		var i_me := q.find(che_id)
		var i_other := q.find(int(other_id))
		if i_me >= 0 and i_other >= 0:
			return i_other < i_me
	var mine := str((ches[che_id] as Dictionary).get("name", ""))
	var theirs := str((ches[other_id] as Dictionary).get("name", ""))
	if mine != theirs:
		return theirs < mine
	return int(other_id) < che_id


static func _is_tt(che: Dictionary) -> bool:
	var kind := str(che.get("equipment_type", "")).to_upper()
	if kind == "TT" or kind == "TERMINAL_TRACTOR":
		return true
	return str(che.get("name", "")).to_upper().begins_with("TT")


static func _sorted_tt_ids(ches: Dictionary) -> Array:
	var ids: Array = []
	for raw_id in ches.keys():
		var che: Dictionary = ches[raw_id]
		if _is_tt(che):
			ids.append(int(raw_id))
	ids.sort()
	return ids


static func _follower_of(command: Dictionary) -> RoadRoute:
	var f := RoadRoute.new()
	var road = command.get("road", {})
	if road is Dictionary:
		f.from_dict(road.get("follower", {}))
	return f


func _physical_lane(che_id: int, che: Dictionary, command, graph) -> String:
	var lat := float(che.get("latitude", 0.0))
	var lon := float(che.get("longitude", 0.0))
	var node: Dictionary = graph.nearest_node(lat, lon)
	if not node.is_empty():
		var nl: String = graph.lane_of_node(str(node.code))
		if not nl.is_empty():
			return nl
	if command is Dictionary and command.get("road") is Dictionary:
		var f := _follower_of(command)
		var seg := f.current_segment_nodes()
		if seg.size() == 2:
			var l0: String = graph.lane_of_node(str(seg[0]))
			var l1: String = graph.lane_of_node(str(seg[1]))
			if not l0.is_empty() and l0 == l1:
				return l0
			# Halfway across entry/exit connector: consider physically inside if
			# closer to the lane endpoint than the through-road endpoint.
			if not l1.is_empty() and l0.is_empty():
				var d0 := f.distance_of_node(str(seg[0]))
				var d1 := f.distance_of_node(str(seg[1]))
				if d0 >= 0.0 and d1 > d0 and f.travelled_m > d0 + 1.0:
					return l1
			if not l0.is_empty() and l1.is_empty():
				var d1 := f.distance_of_node(str(seg[1]))
				if d1 >= 0.0 and f.travelled_m < d1 - 1.0:
					return l0
	return ""


func _next_unheld_lane_entry(che_id: int, follower: RoadRoute, graph) -> Dictionary:
	var codes: Array = follower.node_codes
	for i in range(1, codes.size()):
		var prev_code := str(codes[i - 1])
		var cur_code := str(codes[i])
		var prev_lane: String = graph.lane_of_node(prev_code)
		var cur_lane: String = graph.lane_of_node(cur_code)
		if cur_lane.is_empty() or cur_lane == prev_lane:
			continue
		var entry_d := float(follower.cumulative[i - 1])
		if entry_d < follower.travelled_m - 1e-6:
			continue
		if (lane_queues.get(cur_lane, []) as Array).has(che_id):
			continue
		var hold_d := maxf(0.0, entry_d - RouteContract.JUNCTION_HOLD_M)
		return {"lane_id": cur_lane, "hold_dist": hold_d, "entry_dist": entry_d, "hold_node": prev_code, "entry_node": cur_code}
	return {}


func _upcoming_or_crossing_junctions(follower: RoadRoute, graph) -> Array:
	var result: Array = []
	for group in _upcoming_junction_groups(follower, graph):
		result.append_array(group)
	return result


## Consecutive junctions on a route that are closer than lookahead + clear
## distance form one reservation unit, held until the truck clears the last one.
func _upcoming_junction_groups(follower: RoadRoute, graph) -> Array:
	var result: Array = []
	var group: Array = []
	var codes: Array = follower.node_codes
	var grouping_m := INTERSECTION_LOOKAHEAD_M + INTERSECTION_CLEAR_M
	for i in range(codes.size()):
		var code := str(codes[i])
		var d := float(follower.cumulative[i])
		var through: bool = graph.lane_role_of_node(code) == RouteContract.LANE_ROLE_THROUGH
		var close := false
		if through and not group.is_empty():
			close = d - float(group[group.size() - 1].dist) < grouping_m
		if not close and not group.is_empty():
			if float(group[group.size() - 1].dist) >= follower.travelled_m - INTERSECTION_CLEAR_M:
				result.append(group)
			group = []
		if d > follower.travelled_m + INTERSECTION_LOOKAHEAD_M and group.is_empty():
			return result
		if not through:
			continue
		var prev_role: String = str(graph.lane_role_of_node(str(codes[i - 1]))) if i > 0 else RouteContract.LANE_ROLE_THROUGH
		var next_role: String = str(graph.lane_role_of_node(str(codes[i + 1]))) if i + 1 < codes.size() else RouteContract.LANE_ROLE_THROUGH
		# Priority 0: through-road traffic; Priority 1: entering or leaving a working lane.
		var prio := 0 if (prev_role == RouteContract.LANE_ROLE_THROUGH and next_role == RouteContract.LANE_ROLE_THROUGH) else 1
		group.append({"code": code, "dist": d, "priority": prio})
	if not group.is_empty() and float(group[group.size() - 1].dist) >= follower.travelled_m - INTERSECTION_CLEAR_M:
		result.append(group)
	return result


func _give_way_conflict(lane_id: String, graph, ches: Dictionary, active_commands: Dictionary, exclude_che_id := 0) -> bool:
	var rule: Dictionary = graph.lane_give_way(lane_id)
	if rule.is_empty():
		return false
	var entry_node: Dictionary = graph.node_by_code(str(rule.node))
	if entry_node.is_empty():
		return false
	var elat := float(entry_node.latitude)
	var elon := float(entry_node.longitude)
	var direction: Vector2 = rule.direction
	var opposing := float(rule.opposing_heading)
	for che_id in _sorted_tt_ids(ches):
		if che_id == exclude_che_id:
			continue
		# Physical traffic counts even when the truck is idle or was cancelled.
		var che: Dictionary = ches[che_id]
		var h := float(che.get("rotation", -1.0))
		if h < 0.0 or absf(fposmod(h - opposing + 180.0, 360.0) - 180.0) > SAME_HEADING_DEG:
			continue
		var off := RoadGraph.local_offset(elat, elon, float(che.get("latitude", 0.0)), float(che.get("longitude", 0.0)))
		var along := off.dot(direction)
		var lateral := absf(off.x * direction.y - off.y * direction.x)
		if lateral > 5.0:
			continue
		# Idle trucks parked in nearby working lanes are not on the through road.
		if not _physical_lane(che_id, che, active_commands.get(che_id, {}), graph).is_empty():
			continue
		if along >= -5.0 and along <= BLOCK01_GIVE_WAY_M:
			return true
	return false


func _rtg_gantrying_on_lane(lane_id: String, rtg_states: Dictionary) -> bool:
	for rtg_id in rtg_states.keys():
		var st: Dictionary = rtg_states[rtg_id]
		if str(st.get("lane", "")) == lane_id and bool(st.get("gantrying", false)):
			return true
	return false


func _project_onto_lane_portion(follower: RoadRoute, graph, lane_id: String, lat: float, lon: float) -> float:
	var codes: Array = follower.node_codes
	var best_lat := INF
	var best_d := -1.0
	for i in range(codes.size() - 1):
		if graph.lane_of_node(str(codes[i])) != lane_id and graph.lane_of_node(str(codes[i + 1])) != lane_id:
			continue
		var a: Array = follower.points[i]
		var b: Array = follower.points[i + 1]
		var start_d := float(follower.cumulative[i])
		var end_d := float(follower.cumulative[i + 1])
		var seg_len := end_d - start_d
		if seg_len <= 1e-9:
			continue
		var lat0 := float(a[0])
		var cos_lat := cos(deg_to_rad(lat0))
		var bx := deg_to_rad(float(b[1]) - float(a[1])) * RoadGraph.EARTH_RADIUS_M * cos_lat
		var by := deg_to_rad(float(b[0]) - float(a[0])) * RoadGraph.EARTH_RADIUS_M
		var px := deg_to_rad(lon - float(a[1])) * RoadGraph.EARTH_RADIUS_M * cos_lat
		var py := deg_to_rad(lat - float(a[0])) * RoadGraph.EARTH_RADIUS_M
		var t := clampf((px * bx + py * by) / (seg_len * seg_len), 0.0, 1.0)
		var dx := px - t * bx
		var dy := py - t * by
		var lat_m := sqrt(dx * dx + dy * dy)
		if lat_m < best_lat:
			best_lat = lat_m
			best_d = start_d + t * seg_len
	return best_d if best_lat <= 25.0 else -1.0


func _append_to_lane_queue(lane_id: String, che_id: int) -> void:
	if not lane_queues.has(lane_id):
		lane_queues[lane_id] = []
	var q: Array = lane_queues[lane_id]
	if not q.has(che_id):
		q.append(che_id)


func _remove_from_lane_queue(lane_id: String, che_id: int) -> void:
	if not lane_queues.has(lane_id):
		return
	var q: Array = lane_queues[lane_id]
	q.erase(che_id)


func _remove_from_all_requests(che_id: int) -> void:
	for k in lane_requests.keys():
		var filtered: Array = []
		for r in lane_requests[k]:
			if int(r.che_id) != che_id:
				filtered.append(r)
		lane_requests[k] = filtered
	for k in node_requests.keys():
		var filtered: Array = []
		for r in node_requests[k]:
			if int(r.che_id) != che_id:
				filtered.append(r)
		node_requests[k] = filtered


func _existing_lane_request_ms(lane_id: String, che_id: int, fallback_ms: int) -> int:
	for r in lane_requests.get(lane_id, []):
		if int(r.che_id) == che_id:
			return int(r.sim_ms)
	return fallback_ms


func _existing_node_request_ms(node_code: String, che_id: int, fallback_ms: int) -> int:
	for r in node_requests.get(node_code, []):
		if int(r.che_id) == che_id:
			return int(r.sim_ms)
	return fallback_ms


static func _list_has_che(reqs: Array, che_id: int) -> bool:
	for r in reqs:
		if int(r.che_id) == che_id:
			return true
	return false
