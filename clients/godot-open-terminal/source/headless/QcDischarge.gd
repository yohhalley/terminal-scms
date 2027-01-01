extends RefCounted

## QC discharge state machine (vessel -> QC -> TT), pure and serialisable.
##
## D-152 / T-QC and S6: no fixed hold. The leg lasts as long as the spreader
## path. Unlock deposits the container and releases the TT; the QC stays
## active until hoist_up_clear ends. Cancel or skip resets the spreader to
## parked with twistlock false.

const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")

const IDLE := "idle"
const COMMANDED := "commanded"
const HOLDING := "holding"
const WAITING_FOR_TT := "waiting_for_tt"
const DONE := "done"
const SOURCE_VESSEL := "VESSEL"
const DEFAULT_TT_NO_SHOW_TIMEOUT_MS := 300000

const PICK := "Command/PickHeightM"
const TROLLEY := "Command/TrolleyOffsetM"
const BELOW := "Command/BelowDeck"
const COAMING := "Command/CoamingTopM"
const NEIGHBOUR := "Command/NeighbourTopM"
const FALLBACK := "Command/QcGeometryFallback"
const NUMERIC_GEOMETRY := [PICK, TROLLEY, COAMING, NEIGHBOUR]


static func is_finished(command: Dictionary) -> bool:
	return str(command.get("work_state", IDLE)) == DONE


static func _finite_number(value) -> bool:
	if typeof(value) != TYPE_INT and typeof(value) != TYPE_FLOAT:
		return false
	return is_finite(float(value))


## Resolves the dispatched geometry once. Never rejects a command: invalid
## geometry falls back to the whole placeholder move.
static func resolve_geometry(metrics: Dictionary) -> Dictionary:
	var real_details := [BELOW, COAMING, NEIGHBOUR]
	var any_detail := false
	var valid := true
	for key in real_details:
		if metrics.has(key):
			any_detail = true
	for key in NUMERIC_GEOMETRY:
		if metrics.has(key) and not _finite_number(metrics[key]):
			valid = false
	if valid and metrics.has(TROLLEY) and float(metrics[TROLLEY]) < 0.0:
		valid = false

	var source := "legacy"
	var code := ""
	if metrics.has(FALLBACK):
		source = "fallback"
		var flag = metrics[FALLBACK]
		if typeof(flag) != TYPE_STRING:
			valid = false
		elif str(flag).strip_edges().is_empty():
			valid = false
		else:
			code = str(flag)
		if any_detail or not metrics.has(PICK) or not metrics.has(TROLLEY):
			valid = false
	elif any_detail:
		source = "vessel_slot"
		for key in [PICK, TROLLEY, BELOW, COAMING, NEIGHBOUR]:
			if not metrics.has(key):
				valid = false
		if metrics.has(BELOW) and typeof(metrics[BELOW]) != TYPE_BOOL:
			valid = false
	elif not metrics.has(PICK) or not metrics.has(TROLLEY):
		code = "vessel_slot_missing"

	if not valid:
		push_warning("Invalid QC geometry metrics on %s; using the whole placeholder move (invalid_command_metrics)" % str(metrics.get("Command/Id", "")))
		source = "fallback"
		code = "invalid_command_metrics"

	var pick = SpreaderModel.QC_DECK_TIER1_TOP_M
	var trolley = SpreaderModel.QC_DEFAULT_TROLLEY_M
	if source != "fallback":
		pick = float(metrics.get(PICK, pick))
		trolley = float(metrics.get(TROLLEY, trolley))
	var geometry := {
		"source": source,
		"pick_height_m": pick,
		"trolley_offset_m": trolley,
		"fallback": code,
	}
	if source == "vessel_slot":
		geometry["below_deck"] = bool(metrics[BELOW])
		geometry["coaming_top_m"] = float(metrics[COAMING])
		geometry["neighbour_top_m"] = float(metrics[NEIGHBOUR])
	elif source == "fallback":
		geometry["below_deck"] = false
	else:
		geometry["below_deck"] = pick < SpreaderModel.QC_COAMING_TOP_M
	return geometry


## Accepts the command: emits acknowledged + started and starts the empty
## spreader approach. container_picked_up fires later when twistlock locks.
## The third argument is the retired hold time; it is ignored (D-152).
static func start(
	command: Dictionary,
	now_ms: int,
	_retired_hold_wait_ms: int = 0,
	tt_no_show_timeout_ms: int = DEFAULT_TT_NO_SHOW_TIMEOUT_MS,
	timing_profile: String = SpreaderModel.PROFILE_REALISTIC,
	pick_height_m: float = SpreaderModel.QC_DECK_TIER1_TOP_M,
	slot_offset_m: float = SpreaderModel.QC_DEFAULT_TROLLEY_M,
	lift_empty_m_per_min: float = 0.0,
	lift_laden_m_per_min: float = 0.0
) -> Array:
	command["work_state"] = COMMANDED
	command["tt_no_show_timeout_ms"] = tt_no_show_timeout_ms
	command["waiting_since_ms"] = 0
	command["handoff_timed_out"] = false
	command["counterpart_che_id_actual"] = 0
	command["pickup_emitted"] = false
	command["load_container_visit_id"] = 0
	command["skip_force_deposit"] = false
	command["lowering_counterpart_id"] = 0
	command["deposited"] = false
	command["handoff_blocked"] = false
	var geometry: Dictionary = command.get("qc_geometry", {})
	if not geometry.is_empty():
		pick_height_m = float(geometry.get("pick_height_m", pick_height_m))
		slot_offset_m = float(geometry.get("trolley_offset_m", slot_offset_m))
	command["spreader"] = SpreaderModel.new_qc_state(
		timing_profile, now_ms, pick_height_m, slot_offset_m,
		lift_empty_m_per_min, lift_laden_m_per_min, geometry
	)
	var events: Array = [_event("acknowledged"), _event("started")]
	for item in events:
		item["work_state"] = COMMANDED
	command["work_state"] = HOLDING
	command["wait_until_ms"] = 0
	return events


## Advances the machine to now_ms. ready_counterpart_id is the CHE id of a
## TT that is ready to receive this container now, or 0.
static func step(command: Dictionary, now_ms: int, ready_counterpart_id: int, emit_no_show := true) -> Array:
	var events: Array = []
	var state = str(command.get("work_state", IDLE))
	var force_skip = bool(command.get("skip_force_deposit", false))
	var spreader: Dictionary = command.get("spreader", {})
	if state != HOLDING and state != WAITING_FOR_TT:
		return events

	# After deposit only the final clear remains; never deposit a second time.
	if bool(command.get("deposited", false)):
		if force_skip:
			return [_complete(command, true)]
		SpreaderModel.step(spreader, now_ms, true)
		command["spreader"] = spreader
		if spreader.is_empty() or str(spreader.get("phase", SpreaderModel.PHASE_IDLE)) == SpreaderModel.PHASE_IDLE:
			return [_complete(command, false)]
		return events

	if force_skip:
		if not bool(command.get("pickup_emitted", false)):
			events.append(_emit_pickup(command))
			if not spreader.is_empty():
				spreader["twistlock_closed"] = true
				spreader["laden"] = true
				spreader.erase("resume_stage")
				spreader["phase"] = SpreaderModel.PHASE_HOIST_UP_LOADED
				spreader["phase_start_ms"] = now_ms
				spreader["phase_end_ms"] = now_ms
				spreader["hoist_height_m"] = float(spreader.get("h_clear", SpreaderModel.QC_CLEAR_HEIGHT_M))
				spreader["trolley_offset_m"] = float(spreader.get("target_offset_m", 0.0))
				spreader["hoist_speed_mps"] = 0.0
				spreader["trolley_speed_mps"] = 0.0
		if ready_counterpart_id > 0:
			events.append_array(_deposit(command, ready_counterpart_id))
			events.append(_complete(command, true))
		elif state == HOLDING:
			command["skip_force_deposit"] = false
			command["lowering_counterpart_id"] = 0
			command["handoff_blocked"] = false
			if not spreader.is_empty():
				# The forced cycle ends above the lane until a TT arrives.
				spreader.erase("resume_stage")
				spreader["phase"] = SpreaderModel.PHASE_HOIST_UP_LOADED
				spreader["phase_start_ms"] = now_ms
				spreader["phase_end_ms"] = now_ms
				SpreaderModel.step(spreader, now_ms, false)
			events.append(_enter_wait(command, now_ms))
		return events

	if bool(command.get("handoff_blocked", false)):
		# The TT that allowed lowering was gone at unlock. Wait for stall/cancel.
		return events

	if state == WAITING_FOR_TT:
		if bool(command.get("handoff_timed_out", false)):
			return events
		if ready_counterpart_id > 0:
			if not bool(command.get("pickup_emitted", false)):
				events.append(_emit_pickup(command))
			command["work_state"] = HOLDING
			command["wait_until_ms"] = 0
			command["lowering_counterpart_id"] = ready_counterpart_id
			var resumed = _event("handoff_resumed", int(command.get("transfer_position_id", 0)), ready_counterpart_id)
			resumed["work_state"] = HOLDING
			events.append(resumed)
			if spreader.is_empty():
				# Unsupported old checkpoint: no spreader to continue.
				events.append_array(_deposit(command, ready_counterpart_id))
				events.append(_complete(command, false))
				return events
			if str(spreader.get("phase", "")) != SpreaderModel.PHASE_HOIST_UP_LOADED:
				spreader["phase"] = SpreaderModel.PHASE_HOIST_UP_LOADED
			SpreaderModel.step(spreader, now_ms, true)
			command["spreader"] = spreader
		elif emit_no_show and _no_show_due(command, now_ms):
			command["handoff_timed_out"] = true
			events.append(_event("handoff_timed_out"))
		return events

	if spreader.is_empty():
		return events

	var before = str(spreader.get("phase", SpreaderModel.PHASE_IDLE))
	var sp_ev = SpreaderModel.step(spreader, now_ms, ready_counterpart_id > 0)
	command["spreader"] = spreader
	if bool(sp_ev.get("locked", false)) and not bool(command.get("pickup_emitted", false)):
		events.append(_emit_pickup(command))
	var phase = str(spreader.get("phase", SpreaderModel.PHASE_IDLE))
	var was_lowering = before == SpreaderModel.PHASE_LOWER or before == SpreaderModel.PHASE_UNLOCKING
	if not was_lowering and before != SpreaderModel.PHASE_HOIST_UP_CLEAR and (
		phase == SpreaderModel.PHASE_LOWER or phase == SpreaderModel.PHASE_UNLOCKING or bool(sp_ev.get("unlocked", false))
	):
		command["lowering_counterpart_id"] = ready_counterpart_id
	if bool(sp_ev.get("unlocked", false)):
		var expected = int(command.get("lowering_counterpart_id", 0))
		# Old checkpoints have no stored counterpart.
		if not command.has("lowering_counterpart_id"):
			expected = ready_counterpart_id
		if expected > 0 and ready_counterpart_id == expected:
			events.append_array(_deposit(command, expected))
			if str(spreader.get("phase", SpreaderModel.PHASE_IDLE)) == SpreaderModel.PHASE_IDLE:
				events.append(_complete(command, false))
		else:
			# Keep the container on the QC and wait for stall or cancel.
			command["handoff_blocked"] = true
			spreader["phase"] = SpreaderModel.PHASE_UNLOCKING
			spreader["twistlock_closed"] = true
			spreader["laden"] = true
			spreader["hoist_height_m"] = float(spreader.get("drop_height_m", SpreaderModel.TT_CHASSIS_TOP_M))
			spreader["hoist_speed_mps"] = 0.0
			spreader["trolley_speed_mps"] = 0.0
		return events
	if str(spreader.get("phase", "")) == SpreaderModel.PHASE_HOIST_UP_LOADED:
		events.append(_enter_wait(command, now_ms))
	return events


static func _enter_wait(command: Dictionary, now_ms: int) -> Dictionary:
	command["work_state"] = WAITING_FOR_TT
	command["wait_until_ms"] = 0
	command["waiting_since_ms"] = now_ms
	return _event("waiting_for_handoff")


static func _emit_pickup(command: Dictionary) -> Dictionary:
	command["pickup_emitted"] = true
	command["load_container_visit_id"] = int(command.get("container_visit_id", 0))
	var appeared = _event("container_picked_up", int(command.get("source_position_id", 0)))
	appeared["source"] = SOURCE_VESSEL
	appeared["work_state"] = HOLDING
	return appeared


## True when this QC is in waiting_for_tt and its no-show clock has expired.
static func no_show_due(command: Dictionary, now_ms: int) -> bool:
	return (
		str(command.get("work_state", IDLE)) == WAITING_FOR_TT
		and not bool(command.get("handoff_timed_out", false))
		and _no_show_due(command, now_ms)
	)


## OES cancel: stop wherever the machine is, reset spreader to parked with
## twistlock false, clear the container and return to idle. A TT already
## released at unlock keeps its container.
static func cancel(command: Dictionary) -> Array:
	command["work_state"] = IDLE
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
	command["pickup_emitted"] = false
	command["skip_force_deposit"] = false
	command["spreader"] = {}
	var item = _event("cancelled")
	item["work_state"] = IDLE
	return [item]


static func _no_show_due(command: Dictionary, now_ms: int) -> bool:
	var timeout_ms = int(command.get("tt_no_show_timeout_ms", DEFAULT_TT_NO_SHOW_TIMEOUT_MS))
	return timeout_ms > 0 and now_ms - int(command.get("waiting_since_ms", now_ms)) >= timeout_ms


static func _deposit(command: Dictionary, counterpart_id: int) -> Array:
	var position_id = int(command.get("transfer_position_id", 0))
	command["work_state"] = HOLDING
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
	command["counterpart_che_id_actual"] = counterpart_id
	command["deposited"] = true
	command["handoff_blocked"] = false
	var item = _event("handoff_completed", position_id, counterpart_id)
	item["handoff_role"] = "giver"
	item["work_state"] = HOLDING
	return [item]


## Normal completion parks at this move's h_top; a skip keeps default parking.
static func _complete(command: Dictionary, skipped: bool) -> Dictionary:
	var spreader: Dictionary = command.get("spreader", {})
	command["work_state"] = DONE
	command["wait_until_ms"] = 0
	command["skip_force_deposit"] = false
	if skipped:
		command.erase("final_park_height_m")
	else:
		command["final_park_height_m"] = float(spreader.get("h_top", SpreaderModel.QC_TOP_HEIGHT_M))
	command["post_release_spreader"] = {}
	command["spreader"] = {}
	return _event("completed", int(command.get("transfer_position_id", 0)), int(command.get("counterpart_che_id_actual", 0)))


static func _event(name: String, position_id: int = 0, counterpart_id: int = 0) -> Dictionary:
	return {"event": name, "position_id": position_id, "counterpart_che_id": counterpart_id}
