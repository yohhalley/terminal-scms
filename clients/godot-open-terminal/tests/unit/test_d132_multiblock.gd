extends "res://tests/unit/test_headless_sim.gd"

## D-132 readiness (Plan 1 volume: 100 containers across BLOCK01 and BLOCK02,
## 1 QC, 4 TTs, 2 RTGs, one RTG per block). Headless, no broker or OES: the
## test plays the OES dispatcher (H1 QC -> TT, H2 TT -> the RTG of the
## destination block, as OES does since D-128 D).
##
## SME defaults for the D-132 scenario: BLOCK01 and BLOCK02 are both
## 10 x 4 x 3 (odd bays 01..19, 4 rows, 3 tiers); boxes alternate between the
## blocks, 50/50 (POL-16 Y3); lane capacities QC01-L1 = 2, BLOCK01-TL = 2,
## BLOCK02-TL = 2. The headless simulator does not model lane occupancy, so
## the capacities are recorded here only; they are enforced by OES/MiniTOS.
##
## CI runs D132_BOXES boxes on the fast profile. Set D132_MEASURE=1 to also
## run the 100-box scale and queueing measurements (not part of CI).
##
##   ../../.github/scripts/run-godot-test.sh 600 tests/unit/test_d132_multiblock.gd

const TT3_ID := 5
const TT4_ID := 6
const RTG2_ID := 7
const D132_TTS := [TT_ID, TT2_ID, TT3_ID, TT4_ID]
const D132_RTGS := {"BLOCK01": RTG_ID, "BLOCK02": RTG2_ID}
const D132_BLOCKS := ["BLOCK01", "BLOCK02"]
const D132_BOXES := 12
const D132_SCALE_BOXES := 100
const D132_MAX_STEPS := 400000
const D132_LANE_CAPACITY := {"QC01-L1": 2, "BLOCK01-TL": 2, "BLOCK02-TL": 2}
## Odd bays 01..19 (10 bays), 4 rows, 3 tiers.
const D132_BAYS := [1, 3, 5, 7, 9, 11, 13, 15, 17, 19]
const D132_ROWS := 4
const D132_TIERS := 3


func _initialize():
	_saved_profile = OS.get_environment("SIMULATOR_TIMING_PROFILE")
	_test_d132_cross_block_pairing()
	_test_d132_cross_block_refusal()
	_test_d132_same_seed_determinism()
	_test_d132_checkpoint_restart_mid_run()
	# #174 QA n-2: this suite alone must catch a restored silent BLOCK01
	# fallback in `_rtg_slot` (inherited probes from test_headless_sim.gd).
	_test_d132_rtg_slot_fail_closed()
	if OS.get_environment("D132_MEASURE") == "1":
		_d132_measure()
	_cleanup_state_file()
	if not _failed:
		print("D-132 multi-block checks passed")
	quit(1 if _failed else 0)


# --- fleet and slots -----------------------------------------------------------

func _d132_new_simulator(run_seed: int, profile: String) -> HeadlessSimulator:
	var simulator = _new_chain_simulator(run_seed, BLOCK_LAT)
	simulator._ches[TT2_ID] = _che(TT2_ID, "TT02", BLOCK_LAT, QC_LON)
	simulator._ches[TT3_ID] = _che(TT3_ID, "TT03", BLOCK_LAT, QC_LON)
	simulator._ches[TT4_ID] = _che(TT4_ID, "TT04", BLOCK_LAT, QC_LON)
	var rtg2 = _che(RTG2_ID, "RTG02", BLOCK_LAT, QC_LON)
	rtg2["equipment_type_code"] = "RTG"
	rtg2["block_code"] = "BLOCK02"
	simulator._ches[RTG2_ID] = rtg2
	simulator.configure_timing_profile(profile)
	return simulator


## 50/50 alternating split (POL-16 Y3): even boxes to BLOCK01, odd to BLOCK02.
func _d132_block_of(i: int) -> String:
	return D132_BLOCKS[i % 2]


## Slot block.bay.row.tier inside the SME block: ground slots first (tier 1),
## rows then bays, then the next tier. Unique per block for up to 120 boxes.
func _d132_slot_code(block: String, k: int) -> String:
	var ground = D132_BAYS.size() * D132_ROWS
	var tier = k / ground + 1
	var bay = D132_BAYS[(k % ground) / D132_ROWS]
	var row = k % D132_ROWS + 1
	return "%s.%02d.%d.%d" % [block, bay, row, tier]


# --- OES-style dispatcher ------------------------------------------------------

func _d132_new_state(run_seed: int, profile: String, boxes: int) -> Dictionary:
	_command_counter = 5000
	return {
		"sim": _d132_new_simulator(run_seed, profile), "n": boxes, "boxes": [], "next_box": 0,
		"qc_free": true, "rtg_free": {"BLOCK01": true, "BLOCK02": true},
		"tt_free": {TT_ID: true, TT2_ID: true, TT3_ID: true, TT4_ID: true},
		"tt_idle_since": {TT_ID: 0, TT2_ID: 0, TT3_ID: 0, TT4_ID: 0},
		"h2_queue": {"BLOCK01": [], "BLOCK02": []}, "in_block": {"BLOCK01": 0, "BLOCK02": 0},
		"cmd_to_box": {}, "seen": 0, "trace": [], "bad": [], "steps": 0,
	}


func _d132_pick_tt(st: Dictionary) -> int:
	var best := 0
	for tt_id in D132_TTS:
		if not st.tt_free[tt_id]:
			continue
		if best == 0 or int(st.tt_idle_since[tt_id]) < int(st.tt_idle_since[best]):
			best = tt_id
	return best


func _d132_send_h1(st: Dictionary, tt_id: int):
	var i = int(st.next_box)
	st.next_box = i + 1
	var block = _d132_block_of(i)
	var k = int(st.in_block[block])
	st.in_block[block] = k + 1
	var order_id = 600 + i
	var box = {
		"i": i, "tt_id": tt_id, "block": block, "slot": _d132_slot_code(block, k), "visit": 6000 + i,
		"number": "QZXU%07d" % (6000000 + i), "h1": _d102_uuid("d1320001", i), "h2": _d102_uuid("d1320002", i),
		"tt_assignment": _d102_uuid("d132a000", i), "h2_sent": false, "done": false,
		"h1_from": 0, "h1_to": 0, "h2_from": 0, "h2_to": 0, "rtg_device": "", "drop_code": "", "block_check": "",
		"qc_cmd_ms": -1, "arrived_source_ms": -1, "h1_ms": -1, "arrived_dest_ms": -1, "h2_sent_ms": -1,
		"h2_ms": -1, "end_ms": -1,
	}
	st.boxes.append(box)
	var qc = _command(QC_ID, {
		"Command/Type": "qc_discharge", "Command/AssignmentId": _d102_uuid("d132b000", i),
		"Command/OrderId": order_id, "Command/LegId": order_id * 10 + 1,
		"Command/ContainerVisitId": box.visit, "Command/ContainerNumber": box.number,
		"Command/HandoffId": box.h1, "Command/CounterpartCheId": tt_id,
		"Command/DestinationInventoryPositionId": 112, "Command/MoveKind": "discharge",
	})
	var tt = _command(tt_id, {
		"Command/Type": "execute_order_leg", "Command/AssignmentId": box.tt_assignment,
		"Command/OrderId": order_id, "Command/LegId": order_id * 10 + 2,
		"Command/ContainerVisitId": box.visit, "Command/HandoffId": box.h1, "Command/CounterpartCheId": QC_ID,
		"Command/SourcePositionId": 112, "Command/SourceLatitude": QC_LAT, "Command/SourceLongitude": QC_LON,
		"Command/DestinationLatitude": BLOCK_LAT, "Command/DestinationLongitude": QC_LON,
		"Command/DestinationInventoryPositionId": 900 if block == "BLOCK01" else 901,
	})
	st.cmd_to_box[str(qc["Command/Id"])] = [i, "qc"]
	st.cmd_to_box[str(tt["Command/Id"])] = [i, "tt"]
	st.qc_free = false
	st.tt_free[tt_id] = false
	box.qc_cmd_ms = int(st.sim._clock.now_ms)
	_send(st.sim, QC_ID, qc)
	_send(st.sim, tt_id, tt)


## H2: the TT gives, the RTG that serves the box's block receives (D-128 D).
func _d132_send_h2(st: Dictionary, i: int):
	var box: Dictionary = st.boxes[i]
	var order_id = 600 + i
	var rtg_id = int(D132_RTGS[box.block])
	var lane = "%s-TL" % box.block
	var assign = _command(box.tt_id, {
		"Command/Type": "assign_handoff", "Command/AssignmentId": box.tt_assignment,
		"Command/OrderId": order_id, "Command/LegId": order_id * 10 + 2,
		"Command/ContainerVisitId": box.visit, "Command/ContainerNumber": box.number,
		"Command/HandoffId": box.h2, "Command/HandoffRole": "giver",
		"Command/CounterpartCheId": rtg_id, "Command/TransferPositionId": 900,
		"Command/TransferPositionCode": lane,
	})
	var rtg = _command(rtg_id, {
		"Command/Type": "execute_order_leg", "Command/AssignmentId": _d102_uuid("d132c000", i),
		"Command/OrderId": order_id, "Command/LegId": order_id * 10 + 3,
		"Command/ContainerVisitId": box.visit, "Command/ContainerNumber": box.number,
		"Command/HandoffId": box.h2, "Command/HandoffRole": "receiver", "Command/CounterpartCheId": box.tt_id,
		"Command/TransferPositionCode": lane, "Command/SourcePositionId": 900,
		"Command/DestinationLatitude": BLOCK_LAT, "Command/DestinationLongitude": QC_LON,
		"Command/DestinationPositionId": 8000 + i, "Command/DestinationPositionCode": box.slot,
		"Command/MoveKind": "discharge",
	})
	st.cmd_to_box[str(assign["Command/Id"])] = [i, "assign"]
	st.cmd_to_box[str(rtg["Command/Id"])] = [i, "rtg"]
	box.h2_sent = true
	box.h2_sent_ms = int(st.sim._clock.now_ms)
	st.rtg_free[box.block] = false
	_send(st.sim, box.tt_id, assign)
	_send(st.sim, rtg_id, rtg)


## One dispatcher tick: H2 per block (FIFO), then the next H1 pair.
func _d132_dispatch(st: Dictionary):
	for block in D132_BLOCKS:
		while not st.h2_queue[block].is_empty() and st.rtg_free[block]:
			_d132_send_h2(st, int(st.h2_queue[block].pop_front()))
	if st.qc_free and int(st.next_box) < int(st.n):
		var tt_id = _d132_pick_tt(st)
		if tt_id > 0:
			_d132_send_h1(st, tt_id)


func _d132_process(st: Dictionary):
	var calls: Array = st.sim._mqtt._manager.calls
	while int(st.seen) < calls.size():
		var call = calls[int(st.seen)]
		st.seen = int(st.seen) + 1
		if str(call[0]) != "RESULT":
			continue
		var m := {}
		for metric in call[2]:
			m[str(metric.name)] = metric.value
		var event = str(m["Command/Result/Event"])
		var ms = int(m["Sim/TimeMs"])
		st.trace.append([str(call[1]), event, str(m.get("Work/State", "")), ms, str(m["Command/Result/CommandId"]), str(m.get("Command/Result/PositionCode", ""))])
		var reason = str(m.get("Command/Result/Reason", ""))
		if event in ["failed", "handoff_timed_out", "cancelled"] or reason in ["che_busy", "handoff_already_active"]:
			st.bad.append("%s %s %s %s at %s" % [call[1], event, reason, m.get("Command/Result/Detail", ""), ms])
		var ref = st.cmd_to_box.get(str(m["Command/Result/CommandId"]), [])
		if ref.is_empty():
			continue
		var box: Dictionary = st.boxes[int(ref[0])]
		var role = str(ref[1])
		if role == "qc" and event == "handoff_completed":
			box.h1_from = int(m.get("Command/Result/FromCheId", 0))
			box.h1_to = int(m.get("Command/Result/ToCheId", 0))
		elif role == "qc" and event == "completed":
			st.qc_free = true
		elif role == "tt" and event == "arrived_at_source":
			box.arrived_source_ms = ms
		elif role == "tt" and event == "handoff_completed" and str(m.get("Command/Result/HandoffRole", "")) == "receiver":
			box.h1_ms = ms
			st.h2_queue[box.block].append(int(box.i))
		elif role == "tt" and event == "arrived_at_destination":
			box.arrived_dest_ms = ms
		elif role == "tt" and event == "completed":
			st.tt_free[int(box.tt_id)] = true
			st.tt_idle_since[int(box.tt_id)] = ms
		elif role == "assign" and event == "handoff_completed":
			box.h2_ms = ms
		elif role == "rtg" and event == "handoff_completed":
			box.h2_from = int(m.get("Command/Result/FromCheId", 0))
			box.h2_to = int(m.get("Command/Result/ToCheId", 0))
		elif role == "rtg" and event == "container_dropped":
			box.drop_code = str(m.get("Command/Result/PositionCode", ""))
			box.rtg_device = str(call[1])
		elif role == "rtg" and event == "started":
			box.block_check = str(m.get(D128_BLOCK_CHECK_METRIC, ""))
		elif role == "rtg" and event == "completed":
			st.rtg_free[box.block] = true
			box.done = true
			box.end_ms = ms
	_ack_all(st.sim)


func _d132_all_done(st: Dictionary) -> bool:
	if int(st.next_box) < int(st.n) or not st.sim._active_commands.is_empty():
		return false
	for box in st.boxes:
		if not box.done:
			return false
	return true


## Runs st until done, or until stop.call(st) is true (mid-run checkpoint).
func _d132_run_until(st: Dictionary, stop := Callable()) -> bool:
	var simulator: HeadlessSimulator = st.sim
	_d132_dispatch(st)
	while int(st.steps) < D132_MAX_STEPS and not _d132_all_done(st):
		if stop.is_valid() and stop.call(st):
			return true
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())
		st.steps = int(st.steps) + 1
		_d132_process(st)
		_d132_dispatch(st)
	_d132_process(st)
	return false


func _d132_run(run_seed: int, profile: String, boxes: int) -> Dictionary:
	var st = _d132_new_state(run_seed, profile, boxes)
	var started_us = Time.get_ticks_usec()
	_d132_run_until(st)
	st["wall_ms"] = (Time.get_ticks_usec() - started_us) / 1000.0
	st["end_ms"] = st.sim._clock.now_ms
	st["all_done"] = _d132_all_done(st)
	st["margins"] = st.sim.timing_margin_violations()
	return st


func _d132_finish(st: Dictionary):
	var simulator = st.sim
	st.erase("sim")
	_free_simulator(simulator)


## Outcome of a run: per box, who carried it, which RTG dropped it where, and when.
func _d132_outcome(st: Dictionary) -> Array:
	var out: Array = []
	for box in st.boxes:
		out.append([box.i, box.block, box.tt_id, box.rtg_device, box.drop_code, box.h1_ms, box.h2_ms, box.end_ms])
	return out


# --- assertions ----------------------------------------------------------------

func _d132_assert_clean(st: Dictionary, label: String):
	var n = int(st.n)
	_assert(st.all_done, "%s: all %s boxes finish within %s steps" % [label, n, D132_MAX_STEPS])
	_assert(st.bad.is_empty(), "%s: no failed / cancelled / no-show / busy (%s)" % [label, st.bad])
	_assert(st.boxes.size() == n, "%s: %s boxes dispatched" % [label, n])
	_assert(st.margins.is_empty(), "%s: timing margins hold (%s)" % [label, st.margins])
	var per_tt := {}
	for tt_id in D132_TTS:
		per_tt[tt_id] = 0
	var per_block := {"BLOCK01": 0, "BLOCK02": 0}
	var slots := {}
	for box in st.boxes:
		var i = int(box.i)
		var block = _d132_block_of(i)
		var rtg_name = "RTG01" if block == "BLOCK01" else "RTG02"
		per_tt[int(box.tt_id)] += 1
		per_block[block] += 1
		_assert(str(box.block) == block, "%s box %s: routed to %s" % [label, i, block])
		_assert(box.h1_from == QC_ID and box.h1_to == box.tt_id, "%s box %s: H1 QC01 -> its TT (%s -> %s)" % [label, i, box.h1_from, box.h1_to])
		_assert(box.h2_from == box.tt_id and box.h2_to == int(D132_RTGS[block]), "%s box %s: H2 its TT -> %s (%s -> %s)" % [label, i, rtg_name, box.h2_from, box.h2_to])
		_assert(str(box.rtg_device) == rtg_name, "%s box %s: dropped by %s, got '%s'" % [label, i, rtg_name, box.rtg_device])
		_assert(str(box.drop_code) == str(box.slot) and str(box.drop_code).begins_with(block + "."), "%s box %s: dropped at %s, got '%s'" % [label, i, box.slot, box.drop_code])
		_assert(str(box.block_check) == "%s=%s" % [block, block], "%s box %s: BlockCheck %s=%s, got '%s'" % [label, i, block, block, box.block_check])
		_assert(not slots.has(box.slot), "%s box %s: slot %s used once" % [label, i, box.slot])
		slots[box.slot] = true
		_assert(box.h1_ms >= 0 and box.h2_ms > box.h1_ms and box.end_ms >= box.h2_ms, "%s box %s: H1 < H2 <= RTG completed" % [label, i])
	_assert(per_block.BLOCK01 == (n + 1) / 2 and per_block.BLOCK02 == n / 2, "%s: 50/50 split (%s)" % [label, per_block])
	for tt_id in D132_TTS:
		_assert(int(per_tt[tt_id]) > 0, "%s: TT %s carries boxes (%s)" % [label, tt_id, per_tt])


# --- tests ---------------------------------------------------------------------

func _test_d132_cross_block_pairing():
	var st = _d132_run(42, "fast", D132_BOXES)
	_d132_assert_clean(st, "D-132 pairing")
	print("D-132 pairing: %s boxes, end %s ms, %s steps, %s results, wall %.0f ms" % [D132_BOXES, st.end_ms, st.steps, st.trace.size(), st.wall_ms])
	_d132_finish(st)


func _d132_refusal(rtg_id: int, rtg_block: String, slot: String, lane: String) -> Array:
	var simulator = _d132_new_simulator(42, "fast")
	var metrics = {
		"Command/Type": "execute_order_leg", "Command/OrderId": 41, "Command/LegId": 4103,
		"Command/ContainerVisitId": 101, "Command/ContainerNumber": "QZXU1234568",
		"Command/HandoffId": HANDOFF_ID_2, "Command/HandoffRole": "receiver", "Command/CounterpartCheId": TT_ID,
		"Command/TransferPositionCode": lane, "Command/SourcePositionId": 900,
		"Command/DestinationLatitude": BLOCK_LAT, "Command/DestinationLongitude": QC_LON,
		"Command/DestinationPositionId": 8001, "Command/DestinationPositionCode": slot,
		"Command/MoveKind": "discharge",
	}
	_send(simulator, rtg_id, _command(rtg_id, metrics))
	var device = "RTG01" if rtg_id == RTG_ID else "RTG02"
	var result = _last_result(simulator)
	var refused = (
		str(result.get("Command/Result/Event", "")) == "failed"
		and not simulator._active_commands.has(rtg_id)
	)
	var last_device = ""
	for call in simulator._mqtt._manager.calls:
		if str(call[0]) == "RESULT":
			last_device = str(call[1])
	var out = [refused and last_device == device, str(result.get("Command/Result/Reason", "")), str(result.get("Command/Result/Detail", "")), rtg_block]
	_free_simulator(simulator)
	return out


func _test_d132_cross_block_refusal():
	# RTG01 (BLOCK01) refuses BLOCK02 work; RTG02 (BLOCK02) refuses BLOCK01 work.
	var cases = [
		[RTG_ID, "BLOCK01", "BLOCK02.05.1.1", "BLOCK02-TL", "RTG does not serve block BLOCK02"],
		[RTG_ID, "BLOCK01", "BLOCK02.05.1.1", "BLOCK01-TL", "RTG does not serve block BLOCK02"],
		[RTG_ID, "BLOCK01", "BLOCK01.05.1.1", "BLOCK02-TL", "RTG does not serve block BLOCK02"],
		[RTG2_ID, "BLOCK02", "BLOCK01.05.1.1", "BLOCK01-TL", "RTG does not serve block BLOCK01"],
		[RTG2_ID, "BLOCK02", "BLOCK01.05.1.1", "BLOCK02-TL", "RTG does not serve block BLOCK01"],
		[RTG2_ID, "BLOCK02", "BLOCK02.05.1.1", "BLOCK01-TL", "RTG does not serve block BLOCK01"],
	]
	for c in cases:
		var r = _d132_refusal(c[0], c[1], c[2], c[3])
		_assert(r[0] and r[1] == "rtg_block_mismatch" and r[2] == c[4], "D-132: %s (%s) refuses slot %s / lane %s with rtg_block_mismatch '%s' (%s)" % [c[1], "RTG01" if c[0] == RTG_ID else "RTG02", c[2], c[3], c[4], r])
	# Each RTG accepts its own block.
	for c in [[RTG_ID, "BLOCK01.05.1.1", "BLOCK01-TL"], [RTG2_ID, "BLOCK02.05.1.1", "BLOCK02-TL"]]:
		var simulator = _d132_new_simulator(42, "fast")
		var metrics = _rtg_metrics()
		metrics["Command/TransferPositionCode"] = c[2]
		metrics["Command/DestinationPositionCode"] = c[1]
		_send(simulator, c[0], _command(c[0], metrics))
		_assert(simulator._active_commands.has(c[0]) and str(_last_result(simulator).get("Command/Result/Event", "")) != "failed", "D-132: %s accepts its own block (%s / %s)" % [c[0], c[1], c[2]])
		_free_simulator(simulator)


func _test_d132_same_seed_determinism():
	var a = _d132_run(42, "fast", D132_BOXES)
	var b = _d132_run(42, "fast", D132_BOXES)
	var c = _d132_run(43, "fast", D132_BOXES)
	_assert(a.trace == b.trace and a.trace.size() > 0, "D-132: same seed -> identical result sequence (%s vs %s results)" % [a.trace.size(), b.trace.size()])
	_assert(_d132_outcome(a) == _d132_outcome(b), "D-132: same seed -> identical outcome")
	_assert(a.trace == c.trace, "D-132: D-152 position-based cycles do not depend on the seed")
	_d132_finish(a)
	_d132_finish(b)
	_d132_finish(c)


## Dispatcher state without the simulator (JSON round trip, ints kept as ints).
func _d132_snapshot_driver(st: Dictionary) -> Dictionary:
	var copy := {}
	for key in st.keys():
		if key != "sim":
			copy[key] = st[key]
	return JSON.parse_string(JSON.stringify(copy))


func _d132_restore_driver(saved: Dictionary, simulator: HeadlessSimulator) -> Dictionary:
	var st := {"sim": simulator}
	for key in saved.keys():
		st[key] = saved[key]
	# JSON turns ints into floats and dictionary keys into strings.
	for key in ["n", "next_box", "seen", "steps"]:
		st[key] = int(st[key])
	for group in ["tt_free", "tt_idle_since"]:
		var fixed := {}
		for k in st[group].keys():
			fixed[int(k)] = st[group][k] if group == "tt_free" else int(st[group][k])
		st[group] = fixed
	var cmd_to_box := {}
	for k in st.cmd_to_box.keys():
		cmd_to_box[str(k)] = [int(st.cmd_to_box[k][0]), str(st.cmd_to_box[k][1])]
	st.cmd_to_box = cmd_to_box
	for block in D132_BLOCKS:
		var q: Array = []
		for i in st.h2_queue[block]:
			q.append(int(i))
		st.h2_queue[block] = q
		st.in_block[block] = int(st.in_block[block])
	var int_fields = ["i", "tt_id", "visit", "h1_from", "h1_to", "h2_from", "h2_to", "qc_cmd_ms", "arrived_source_ms", "h1_ms", "arrived_dest_ms", "h2_sent_ms", "h2_ms", "end_ms"]
	for box in st.boxes:
		for f in int_fields:
			box[f] = int(box[f])
	var trace: Array = []
	for row in st.trace:
		trace.append([str(row[0]), str(row[1]), str(row[2]), int(row[3]), str(row[4]), str(row[5])])
	st.trace = trace
	st.seen = 0
	return st


func _test_d132_checkpoint_restart_mid_run():
	var reference = _d132_run(42, "fast", D132_BOXES)
	# Stop mid-run: half the boxes dropped, with legs active on both blocks.
	var half = D132_BOXES / 2
	var st = _d132_new_state(42, "fast", D132_BOXES)
	var stopped = _d132_run_until(st, func(s): return s.boxes.filter(func(b): return b.done).size() >= half)
	var simulator: HeadlessSimulator = st.sim
	var active_at_stop = simulator._active_commands.size()
	_assert(stopped and active_at_stop > 0, "D-132 restart: stopped mid-run with %s active legs" % active_at_stop)
	simulator._save_runtime_state()
	var text = _checkpoint_text()
	_assert(text.length() > 0, "D-132 restart: checkpoint written (%s chars)" % text.length())
	var driver = _d132_snapshot_driver(st)
	var seq_at_stop = simulator._event_seq
	st.erase("sim")
	_free_simulator_keep_state(simulator)

	# _new_simulator clears user://; keep the checkpoint across the restart.
	var checkpoint_copy = text
	var restarted = _d132_new_simulator(42, "fast")
	var f = FileAccess.open("user://simulation_runtime_state.json", FileAccess.WRITE)
	f.store_string(checkpoint_copy)
	f.close()
	restarted._load_runtime_state()
	restarted._restore_runtime_state()
	_assert(restarted._event_seq == seq_at_stop and restarted._active_commands.size() == active_at_stop, "D-132 restart: EventSeq and %s active legs restored" % active_at_stop)
	var resumed = _d132_restore_driver(driver, restarted)
	_d132_run_until(resumed)
	resumed["end_ms"] = restarted._clock.now_ms
	resumed["all_done"] = _d132_all_done(resumed)
	resumed["margins"] = restarted.timing_margin_violations()
	_d132_assert_clean(resumed, "D-132 restart")
	_assert(_d132_outcome(resumed) == _d132_outcome(reference), "D-132 restart: same outcome as the uninterrupted run")
	_assert(resumed.trace == reference.trace, "D-132 restart: same result sequence as the uninterrupted run (%s vs %s)" % [resumed.trace.size(), reference.trace.size()])
	_assert(int(resumed.end_ms) == int(reference.end_ms), "D-132 restart: same end time (%s vs %s)" % [resumed.end_ms, reference.end_ms])
	_d132_finish(resumed)
	_d132_finish(reference)


## Like _free_simulator, but keeps user:// so the checkpoint survives.
func _free_simulator_keep_state(simulator):
	var fake = simulator._mqtt._manager
	simulator._mqtt.free()
	simulator._bootstrap.free()
	simulator.free()
	fake.free()


# --- measurements (D132_MEASURE=1, not in CI) -----------------------------------

func _d132_waits(st: Dictionary) -> Dictionary:
	# QC side: TT waits at QC01-L1 from arrived_at_source to H1 (0 if it arrived after the QC was ready).
	# Block side: TT waits at BLOCKnn-TL from arrived_at_destination to H2; also the wait for OES to send H2.
	var qc_waits: Array = []
	var block_waits: Array = []
	var h2_dispatch_waits: Array = []
	var per_tt := {}
	for box in st.boxes:
		var qc_wait = max(0, int(box.h1_ms) - int(box.arrived_source_ms)) if int(box.arrived_source_ms) >= 0 else -1
		var block_wait = max(0, int(box.h2_ms) - int(box.arrived_dest_ms)) if int(box.arrived_dest_ms) >= 0 else -1
		var dispatch_wait = max(0, int(box.h2_sent_ms) - max(int(box.arrived_dest_ms), int(box.h1_ms)))
		qc_waits.append(qc_wait)
		block_waits.append(block_wait)
		h2_dispatch_waits.append(dispatch_wait)
		var tt = int(box.tt_id)
		if not per_tt.has(tt):
			per_tt[tt] = [0, 0]
		per_tt[tt][0] = max(int(per_tt[tt][0]), qc_wait)
		per_tt[tt][1] = max(int(per_tt[tt][1]), block_wait)
	return {"qc": qc_waits, "block": block_waits, "h2_dispatch": h2_dispatch_waits, "per_tt_max": per_tt}


func _d132_stats(values: Array) -> String:
	var v = values.duplicate()
	v.sort()
	if v.is_empty():
		return "n/a"
	var total := 0
	for x in v:
		total += int(x)
	return "max %.1f s, median %.1f s, mean %.1f s" % [int(v[-1]) / 1000.0, int(v[v.size() / 2]) / 1000.0, float(total) / v.size() / 1000.0]


func _d132_measure():
	for profile in ["fast", "realistic"]:
		for boxes in [D132_BOXES, D132_SCALE_BOXES]:
			var st = _d132_run(42, profile, boxes)
			_d132_assert_clean(st, "D-132 measure %s %s" % [profile, boxes])
			var simulator: HeadlessSimulator = st.sim
			# End-of-run checkpoint as the live simulator writes it.
			simulator._save_runtime_state()
			var end_text = _checkpoint_text()
			var end_chars = end_text.length()
			var end_bytes = end_text.to_utf8_buffer().size()
			_d132_finish(st)
			# Mid-run checkpoint (peak: legs active), and the largest checkpoint of the run.
			var mid = _d132_new_state(42, profile, boxes)
			_d132_run_until(mid, func(s): return s.boxes.filter(func(b): return b.done).size() >= boxes / 2)
			mid.sim._save_runtime_state()
			var mid_text = _checkpoint_text()
			var mid_active = mid.sim._active_commands.size()
			# Largest checkpoint seen: sample every step is costly; sample at each result instead.
			var peak = _d132_peak_checkpoint(profile, boxes)
			var w = _d132_waits(st)
			print("D132 MEASURE %s %s boxes: end %.1f s sim, wall %.0f ms, results %s; checkpoint end %s chars / %s bytes, mid-run (%s active legs) %s chars / %s bytes, peak over run %s chars" % [
				profile, boxes, int(st.end_ms) / 1000.0, st.wall_ms, st.trace.size(), end_chars, end_bytes, mid_active, mid_text.length(), mid_text.to_utf8_buffer().size(), peak])
			print("D132 MEASURE %s %s boxes: TT wait at QC01-L1 for H1: %s" % [profile, boxes, _d132_stats(w.qc)])
			print("D132 MEASURE %s %s boxes: TT wait at BLOCKnn-TL for H2: %s" % [profile, boxes, _d132_stats(w.block)])
			print("D132 MEASURE %s %s boxes: TT at lane before OES sent H2: %s" % [profile, boxes, _d132_stats(w.h2_dispatch)])
			print("D132 MEASURE %s %s boxes: per-TT max [QC wait, block wait] ms %s; no-show 300 s, leg stall 600 s" % [profile, boxes, w.per_tt_max])
			_d132_finish(mid)


func _d132_peak_checkpoint(profile: String, boxes: int) -> int:
	var st = _d132_new_state(42, profile, boxes)
	var simulator: HeadlessSimulator = st.sim
	var peak := [0]
	var last_seen := [0]
	_d132_dispatch(st)
	while int(st.steps) < D132_MAX_STEPS and not _d132_all_done(st):
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())
		st.steps = int(st.steps) + 1
		_d132_process(st)
		_d132_dispatch(st)
		if st.trace.size() != last_seen[0]:
			last_seen[0] = st.trace.size()
			simulator._save_runtime_state()
			peak[0] = max(peak[0], _checkpoint_text().length())
	_d132_finish(st)
	return peak[0]
