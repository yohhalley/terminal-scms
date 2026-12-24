extends RefCounted

## QC discharge state machine (vessel -> QC -> TT), pure and serialisable.
##
## D-135 / D-140:
## - The spreader follows a deterministic parabolic path (SpreaderModel).
## - On command receipt: acknowledged + started (no container_picked_up yet).
## - After approach and twistlock lock dwell, twistlock closes and
##   container_picked_up (source VESSEL) is emitted.
## - Deposit on the TT happens after lower + twistlock unlock dwell at
##   max(hold wait end, TT ready): handoff_completed (giver) + completed.
## - Cancel or skip resets the spreader to parked with twistlock false.

const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")

const IDLE := "idle"
const COMMANDED := "commanded"
const HOLDING := "holding"
const WAITING_FOR_TT := "waiting_for_tt"
const DONE := "done"
const SOURCE_VESSEL := "VESSEL"
const DEFAULT_TT_NO_SHOW_TIMEOUT_MS := 300000


static func is_finished(command: Dictionary) -> bool:
	return str(command.get("work_state", IDLE)) == DONE


## Accepts the command: emits acknowledged + started and starts the empty
## spreader approach. container_picked_up fires later when twistlock locks.
static func start(
	command: Dictionary,
	now_ms: int,
	hold_wait_ms: int,
	tt_no_show_timeout_ms: int = DEFAULT_TT_NO_SHOW_TIMEOUT_MS,
	timing_profile: String = SpreaderModel.PROFILE_REALISTIC,
	pick_height_m: float = SpreaderModel.QC_DECK_TIER1_TOP_M,
	slot_offset_m: float = SpreaderModel.QC_DEFAULT_TROLLEY_M,
	lift_empty_m_per_min: float = 0.0,
	lift_laden_m_per_min: float = 0.0
) -> Array:
	command["work_state"] = COMMANDED
	command["hold_wait_ms"] = hold_wait_ms
	command["tt_no_show_timeout_ms"] = tt_no_show_timeout_ms
	command["waiting_since_ms"] = 0
	command["handoff_timed_out"] = false
	command["counterpart_che_id_actual"] = 0
	command["pickup_emitted"] = false
	command["load_container_visit_id"] = 0
	command["skip_force_deposit"] = false
	command["spreader"] = SpreaderModel.new_qc_state(
		timing_profile, now_ms, pick_height_m, slot_offset_m,
		lift_empty_m_per_min, lift_laden_m_per_min
	)
	var events: Array = [_event("acknowledged"), _event("started")]
	for item in events:
		item["work_state"] = COMMANDED
	command["work_state"] = HOLDING
	command["wait_until_ms"] = now_ms + hold_wait_ms
	return events


## Advances the machine to `now_ms`. `ready_counterpart_id` is the CHE id of a
## TT that is ready to receive this container now, or 0.
static func step(command: Dictionary, now_ms: int, ready_counterpart_id: int, emit_no_show := true) -> Array:
	var events: Array = []
	var state = str(command.get("work_state", IDLE))
	var wait_until = int(command.get("wait_until_ms", 0))
	var force_skip = bool(command.get("skip_force_deposit", false))
	var spreader: Dictionary = command.get("spreader", {})

	if state == HOLDING:
		var lower_unlock_ms = SpreaderModel.lower_and_unlock_ms(spreader)
		var allow_lower = force_skip or (ready_counterpart_id > 0 and now_ms >= wait_until - lower_unlock_ms)
		if not spreader.is_empty():
			var sp_ev = SpreaderModel.step(spreader, now_ms, allow_lower)
			command["spreader"] = spreader
			if bool(sp_ev.get("locked", false)) and not bool(command.get("pickup_emitted", false)):
				events.append(_emit_pickup(command))
			if bool(sp_ev.get("unlocked", false)) and ready_counterpart_id > 0:
				events.append_array(_deposit(command, ready_counterpart_id, now_ms))
				return events
		var sp_phase = str(spreader.get("phase", SpreaderModel.PHASE_IDLE))
		var active_finish = sp_phase == SpreaderModel.PHASE_LOWER or sp_phase == SpreaderModel.PHASE_UNLOCKING
		if (force_skip or (now_ms >= wait_until and not active_finish)):
			if not bool(command.get("pickup_emitted", false)):
				events.append(_emit_pickup(command))
				if not spreader.is_empty():
					spreader["twistlock_closed"] = true
					spreader["laden"] = true
					spreader["phase"] = SpreaderModel.PHASE_HOIST_UP_LOADED
					command["spreader"] = spreader
			if ready_counterpart_id > 0:
				events.append_array(_deposit(command, ready_counterpart_id, now_ms))
			else:
				command["work_state"] = WAITING_FOR_TT
				command["wait_until_ms"] = 0
				command["waiting_since_ms"] = now_ms
				events.append(_event("waiting_for_handoff"))
		return events

	if state == WAITING_FOR_TT:
		if bool(command.get("handoff_timed_out", false)):
			return events
		if ready_counterpart_id > 0:
			if not bool(command.get("pickup_emitted", false)):
				events.append(_emit_pickup(command))
			events.append_array(_deposit(command, ready_counterpart_id, now_ms))
		elif emit_no_show and _no_show_due(command, now_ms):
			command["handoff_timed_out"] = true
			events.append(_event("handoff_timed_out"))
	return events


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
## twistlock false, clear the container and return to idle.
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


static func _deposit(command: Dictionary, counterpart_id: int, now_ms: int = 0) -> Array:
	var position_id = int(command.get("transfer_position_id", 0))
	command["work_state"] = DONE
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
	var was_skip = bool(command.get("skip_force_deposit", false))
	command["skip_force_deposit"] = false
	command["counterpart_che_id_actual"] = counterpart_id
	# D-139 §5: after a normal release the empty spreader hoists clear to h_top
	# while the QC is idle again. A D-056 skip parks immediately (GD note §3).
	var released: Dictionary = command.get("spreader", {})
	if not was_skip and not released.is_empty():
		command["post_release_spreader"] = SpreaderModel.begin_post_release_clear(
			released, now_ms
		)
	else:
		command["post_release_spreader"] = {}
	command["spreader"] = {}
	return [
		_handoff_event(position_id, counterpart_id),
		_event("completed", position_id, counterpart_id),
	]


static func _handoff_event(position_id: int, counterpart_id: int) -> Dictionary:
	var item = _event("handoff_completed", position_id, counterpart_id)
	item["handoff_role"] = "giver"
	return item


static func _event(name: String, position_id: int = 0, counterpart_id: int = 0) -> Dictionary:
	return {"event": name, "position_id": position_id, "counterpart_che_id": counterpart_id}
