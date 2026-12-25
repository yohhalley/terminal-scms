extends RefCounted

## RTG stack state machine (TT -> RTG -> yard slot), pure and serialisable.
##
## D-135 / D-140:
## - Keeps gantry_to_bay positioning (D-058) with spreader parked.
## - On pick from TT, runs a deterministic parabolic spreader path (SpreaderModel)
##   with D-140 speeds (1.1 m/s hoist empty/laden, 1.27 m/s trolley in realistic)
##   and twistlock lock/unlock dwells.
## - Cancel or skip resets spreader to parked with twistlock false.

const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")

const IDLE := "idle"
const GANTRY_TO_BAY := "gantry_to_bay"
const WAITING_FOR_TT := "waiting_for_tt"
const PICKING_FROM_TT := "picking_from_tt"
const HOLDING := "holding"
const DEPOSITING_TO_STACK := "depositing_to_stack"
const DEFAULT_TT_NO_SHOW_TIMEOUT_MS := 300000


static func is_finished(command: Dictionary) -> bool:
	return bool(command.get("rtg_finished", false))


static func start(
	command: Dictionary,
	hold_wait_ms: int,
	slot: Dictionary,
	tt_no_show_timeout_ms: int = DEFAULT_TT_NO_SHOW_TIMEOUT_MS,
	positioning_ms: int = 0,
	now_ms: int = 0,
	timing_profile: String = SpreaderModel.PROFILE_REALISTIC,
	lift_empty_m_per_min: float = 0.0,
	lift_laden_m_per_min: float = 0.0
) -> Array:
	command["work_state"] = GANTRY_TO_BAY
	command["positioned_at_ms"] = now_ms + maxi(0, positioning_ms)
	command["rtg_finished"] = false
	command["hold_wait_ms"] = hold_wait_ms
	command["tt_no_show_timeout_ms"] = tt_no_show_timeout_ms
	command["waiting_since_ms"] = 0
	command["ready_to_pick_at_ms"] = -1
	command["wait_until_ms"] = 0
	command["handoff_timed_out"] = false
	command["counterpart_che_id_actual"] = 0
	command["load_container_visit_id"] = 0
	command["slot_position_id"] = int(slot.get("position_id", 0))
	command["slot_position_code"] = str(slot.get("position_code", ""))
	command["spreader_profile"] = timing_profile
	command["spreader_lift_empty_m_per_min"] = lift_empty_m_per_min
	command["spreader_lift_laden_m_per_min"] = lift_laden_m_per_min
	command["skip_force_deposit"] = false
	command["spreader"] = {}
	var events: Array = [_event("acknowledged"), _event("started")]
	for item in events:
		item["work_state"] = GANTRY_TO_BAY
	return events


static func step(command: Dictionary, now_ms: int, ready_counterpart_id: int, emit_no_show := true) -> Array:
	var events: Array = []
	var force_skip = bool(command.get("skip_force_deposit", false))
	for _guard in range(4):
		var state = str(command.get("work_state", IDLE))
		if state == GANTRY_TO_BAY:
			if now_ms < int(command.get("positioned_at_ms", 0)):
				break
			_enter_ready_to_pick(command, now_ms)
			if ready_counterpart_id > 0:
				events.append_array(_pick(command, now_ms, ready_counterpart_id))
			else:
				command["work_state"] = WAITING_FOR_TT
				command["waiting_since_ms"] = int(command.ready_to_pick_at_ms)
				events.append(_event("waiting_for_handoff"))
		elif state == WAITING_FOR_TT and bool(command.get("handoff_timed_out", false)):
			break
		elif state == WAITING_FOR_TT and ready_counterpart_id > 0:
			events.append_array(_pick(command, now_ms, ready_counterpart_id))
		elif state == WAITING_FOR_TT and emit_no_show and _no_show_due(command, now_ms):
			command["handoff_timed_out"] = true
			events.append(_event("handoff_timed_out"))
			break
		elif state == HOLDING:
			var spreader: Dictionary = command.get("spreader", {})
			var sp_done = true
			if not spreader.is_empty():
				if force_skip:
					sp_done = true
				else:
					var sp_ev = SpreaderModel.step(spreader, now_ms, true)
					command["spreader"] = spreader
					var sp_phase_now = str(spreader.get("phase", SpreaderModel.PHASE_IDLE))
					# Unlock now enters hoist_up_clear (D-139 §5); the drop stays timed
					# at unlock, so hoist_up_clear counts as released like idle did.
					sp_done = (
						bool(sp_ev.get("unlocked", false))
						or sp_phase_now == SpreaderModel.PHASE_IDLE
						or sp_phase_now == SpreaderModel.PHASE_HOIST_UP_CLEAR
					)
					# #192 m-1 Option A: a resumed spreader still clearing before its
					# pick is not a released spreader.
					if SpreaderModel.resume_in_progress(spreader):
						sp_done = false
			if force_skip or (sp_done and now_ms >= int(command.get("wait_until_ms", 0))):
				events.append_array(_drop(command, now_ms))
			else:
				break
		else:
			break
	return events


static func _enter_ready_to_pick(command: Dictionary, now_ms: int):
	if int(command.get("ready_to_pick_at_ms", -1)) < 0:
		command["ready_to_pick_at_ms"] = now_ms


static func no_show_due(command: Dictionary, now_ms: int) -> bool:
	return (
		str(command.get("work_state", IDLE)) == WAITING_FOR_TT
		and not bool(command.get("handoff_timed_out", false))
		and _no_show_due(command, now_ms)
	)


static func picked_in(events: Array) -> bool:
	for item in events:
		if str(item.get("event", "")) == "handoff_completed":
			return true
	return false


static func cancel(command: Dictionary) -> Array:
	command["work_state"] = IDLE
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
	command["skip_force_deposit"] = false
	command["spreader"] = {}
	var item = _event("cancelled")
	item["work_state"] = IDLE
	return [item]


static func _no_show_due(command: Dictionary, now_ms: int) -> bool:
	var timeout_ms = int(command.get("tt_no_show_timeout_ms", DEFAULT_TT_NO_SHOW_TIMEOUT_MS))
	return timeout_ms > 0 and now_ms - int(command.get("waiting_since_ms", now_ms)) >= timeout_ms


static func _pick(command: Dictionary, now_ms: int, counterpart_id: int) -> Array:
	var position_id = int(command.get("transfer_position_id", 0))
	command["counterpart_che_id_actual"] = counterpart_id
	command["load_container_visit_id"] = int(command.get("container_visit_id", 0))
	command["waiting_since_ms"] = 0
	var fresh_spreader = SpreaderModel.new_rtg_state(
		str(command.get("spreader_profile", SpreaderModel.PROFILE_REALISTIC)),
		now_ms,
		str(command.get("slot_position_code", "")),
		float(command.get("spreader_lift_empty_m_per_min", 0.0)),
		float(command.get("spreader_lift_laden_m_per_min", 0.0))
	)
	# #192 m-1 Option A: a spreader resumed from the previous post-release
	# clear keeps its current position instead of restarting at h_top.
	command["spreader"] = SpreaderModel.rtg_pick_state(
		command.get("spreader", {}), fresh_spreader, now_ms
	)
	var handoff = _event("handoff_completed", position_id, counterpart_id)
	handoff["handoff_role"] = "receiver"
	handoff["work_state"] = PICKING_FROM_TT
	command["work_state"] = HOLDING
	command["wait_until_ms"] = now_ms + int(command.get("hold_wait_ms", 0))
	return [handoff]


static func _drop(command: Dictionary, now_ms: int = 0) -> Array:
	var counterpart_id = int(command.get("counterpart_che_id_actual", 0))
	var position_id = int(command.get("slot_position_id", 0))
	command["work_state"] = IDLE
	command["rtg_finished"] = true
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
	var was_skip = bool(command.get("skip_force_deposit", false))
	command["skip_force_deposit"] = false
	# D-139 §5: after a normal release the empty spreader hoists clear to h_top
	# while the RTG is idle again. A D-056 skip parks immediately (GD note §3).
	var released: Dictionary = command.get("spreader", {})
	if not was_skip and not released.is_empty():
		command["post_release_spreader"] = SpreaderModel.begin_post_release_clear(
			released, now_ms
		)
	else:
		command["post_release_spreader"] = {}
	command["spreader"] = {}
	var dropped = _event("container_dropped", position_id, counterpart_id)
	dropped["work_state"] = DEPOSITING_TO_STACK
	var done = _event("completed", position_id, counterpart_id)
	done["work_state"] = IDLE
	var code = str(command.get("slot_position_code", ""))
	if not code.is_empty():
		dropped["position_code"] = code
		done["position_code"] = code
	return [dropped, done]


static func _event(name: String, position_id: int = 0, counterpart_id: int = 0) -> Dictionary:
	return {"event": name, "position_id": position_id, "counterpart_che_id": counterpart_id}
