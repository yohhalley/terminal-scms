extends RefCounted

## RTG stack state machine (TT -> RTG -> dummy yard slot), pure and serialisable.
##
## Mirror of QcDischarge for the receiving end of the import flow (TCL-014b).
## The state lives in the command Dictionary so it survives the runtime-state
## JSON round trip. The caller passes the sim time and the id of a TT that is
## ready to give this container right now (0 = none); the simulator owns that
## gate (same HandoffId, TT waiting at the block lane, counterparts match).
##
## Contract rev 9.1 §3.4 canonical RTG states:
## idle -> gantry_to_bay -> [waiting_for_tt] -> picking_from_tt -> holding
##      -> depositing_to_stack -> idle
## - On command receipt: acknowledged + started (gantry_to_bay). D-058: the
##   RTG positions at the bay for `positioning_ms` of sim time from the command
##   (realistic ~30 s, SimTiming.REALISTIC_RTG_POSITIONING_S; fast 0 s). It
##   cannot pick while positioning, even if the TT is already at the lane.
## - D-052 (closes E22): the RTG is "at the bay and ready to pick" when it
##   leaves gantry_to_bay (_enter_ready_to_pick, `ready_to_pick_at_ms`). That
##   is the only W4 start: not the command, not the TT's arrival, not the H2
##   assign. With 0 s positioning (fast) it is the first step after the
##   command; with D-058 positioning it is the first step at or after
##   command time + positioning_ms. Only that moment moves; W4 still starts here.
## - The pick from the TT happens at the first step the TT is ready. If the TT
##   is not ready yet, the RTG enters waiting_for_tt (waiting_for_handoff)
##   and the W4 clock starts at ready_to_pick_at_ms.
## - Pick = handoff_completed (receiver), then the seeded hold (whole seconds,
##   Sim/Timing/RtgHold*) before the container is put down in the commanded
##   slot (or the dummy slot when OES sent none): container_dropped
##   (depositing_to_stack, slot echoed) + completed (idle).
## - D-013 analogue: after `tt_no_show_timeout_ms` of sim time in
##   waiting_for_tt the RTG publishes handoff_timed_out (the simulator repeats it
##   every period while the RTG keeps waiting, D-059) and the HandoffId
##   is no longer valid here (a late TT gets no transfer). OES cancels.
##   With tcl-002.5 the simulator skips the stuck step instead (D-056 GD-1:
##   W3 ends positioning, W4 TT no-show; GD-2: a stall ends positioning,
##   rtg_positioning, or the post-pick hold with the set-down, rtg_drop); the
##   report, the stall `failed` and the cancel stay the §2.5 fallback when the
##   skip does not apply. No code change here.

const IDLE := "idle"
const GANTRY_TO_BAY := "gantry_to_bay"
## Canonical since contract rev 9.1 (Tech Lead decision (a), mirrors the QC).
const WAITING_FOR_TT := "waiting_for_tt"
const PICKING_FROM_TT := "picking_from_tt"
const HOLDING := "holding"
const DEPOSITING_TO_STACK := "depositing_to_stack"
const DEFAULT_TT_NO_SHOW_TIMEOUT_MS := 300000


static func is_finished(command: Dictionary) -> bool:
	return bool(command.get("rtg_finished", false))


## Accepts the command. `hold_wait_ms` is the seeded stack hold used after the
## pick; `slot` is the yard slot the container ends in ({"position_id", "position_code"}).
static func start(
	command: Dictionary,
	hold_wait_ms: int,
	slot: Dictionary,
	tt_no_show_timeout_ms: int = DEFAULT_TT_NO_SHOW_TIMEOUT_MS,
	positioning_ms: int = 0,
	now_ms: int = 0
) -> Array:
	command["work_state"] = GANTRY_TO_BAY
	# D-058: ready to pick no earlier than this sim time.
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
	var events: Array = [_event("acknowledged"), _event("started")]
	for item in events:
		item["work_state"] = GANTRY_TO_BAY
	return events


## Advances the machine to `now_ms`. `ready_counterpart_id` is the CHE id of a
## TT that is ready to give this container now, or 0.
## `emit_no_show` (default true for isolated tests): the simulator passes false
## and publishes no-shows itself, giver first, after every side has had a
## chance to complete the hand-off in this tick (TCL-011 rev 2, S1).
static func step(command: Dictionary, now_ms: int, ready_counterpart_id: int, emit_no_show := true) -> Array:
	var events: Array = []
	for _guard in range(4):
		var state = str(command.get("work_state", IDLE))
		if state == GANTRY_TO_BAY:
			if now_ms < int(command.get("positioned_at_ms", 0)):
				# D-058: still positioning; no W4, no pick yet.
				break
			_enter_ready_to_pick(command, now_ms)
			if ready_counterpart_id > 0:
				# The TT is already at the lane: pick at once, no W4 opens.
				events.append_array(_pick(command, now_ms, ready_counterpart_id))
			else:
				# W4 starts here (D-052): at the bay, ready to pick, no TT.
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
		elif state == HOLDING and now_ms >= int(command.get("wait_until_ms", 0)):
			events.append_array(_drop(command))
		else:
			break
	return events


## D-052: the RTG is positioned at the bay of its TransferPositionId and ready
## to pick. Records the sim time once per leg; W4 (if any) starts from it.
static func _enter_ready_to_pick(command: Dictionary, now_ms: int):
	if int(command.get("ready_to_pick_at_ms", -1)) < 0:
		command["ready_to_pick_at_ms"] = now_ms


## True when this RTG is in waiting_for_tt and its no-show clock has expired.
static func no_show_due(command: Dictionary, now_ms: int) -> bool:
	return (
		str(command.get("work_state", IDLE)) == WAITING_FOR_TT
		and not bool(command.get("handoff_timed_out", false))
		and _no_show_due(command, now_ms)
	)


## True when the last step() picked the container from the TT (the simulator
## then completes the TT side of the hand-off in the same fixed step).
static func picked_in(events: Array) -> bool:
	for item in events:
		if str(item.get("event", "")) == "handoff_completed":
			return true
	return false


## OES cancel: stop wherever the machine is, clear any container and return to
## idle. Returns the result events to publish.
static func cancel(command: Dictionary) -> Array:
	command["work_state"] = IDLE
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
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
	var handoff = _event("handoff_completed", position_id, counterpart_id)
	handoff["handoff_role"] = "receiver"
	handoff["work_state"] = PICKING_FROM_TT
	command["work_state"] = HOLDING
	command["wait_until_ms"] = now_ms + int(command.get("hold_wait_ms", 0))
	return [handoff]


static func _drop(command: Dictionary) -> Array:
	var counterpart_id = int(command.get("counterpart_che_id_actual", 0))
	var position_id = int(command.get("slot_position_id", 0))
	command["work_state"] = IDLE
	command["rtg_finished"] = true
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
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
