extends RefCounted

## RTG stack state machine (TT -> RTG -> yard slot), pure and serialisable.
##
## D-152 / T-RTG & S4:
## - Position-based gantry_to_bay positioning followed sequentially (D-139 §5) by
##   the timed empty trolley return (Spreader/Phase = trolley_to_source, still
##   inside Work/State = gantry_to_bay).
## - D-052 ready-to-pick / no-show clock starts once the RTG is at the bay AND
##   the spreader is over the pick (end of empty trolley return).
## - No fixed RTG pick-to-drop hold; on pick from TT, runs the deterministic
##   parabolic spreader path (SpreaderModel) including the 2.0 s landing dwell
##   and BlockMaxTier clearance (S4).
## - container_dropped is emitted at unlock (Work/State = depositing_to_stack);
##   the leg stays open through hoist_up_clear and emits completed (idle) when
##   hoist_up_clear finishes, leaving the idle spreader at the set-down row.
## - Cancel or D-056 drop skip parks the spreader at the lane (offset 0).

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


static func _move_h_top(slot_code: String, block_max_tier: int) -> float:
	var rt = SpreaderModel.parse_slot_row_tier(slot_code)
	var drop_h = SpreaderModel.rtg_tier_top_m(int(rt.tier))
	var eff = block_max_tier if block_max_tier >= 1 else SpreaderModel.RTG_MAX_BLOCK_TIERS
	var h_clear = maxf(float(eff) * SpreaderModel.CONTAINER_HEIGHT_M + SpreaderModel.RTG_CLEARANCE_MARGIN_M, drop_h + SpreaderModel.RTG_CLEARANCE_MARGIN_M)
	return h_clear + SpreaderModel.RTG_ARC_RISE_M


static func start(
	command: Dictionary,
	hold_wait_ms: int,
	slot: Dictionary,
	tt_no_show_timeout_ms: int = DEFAULT_TT_NO_SHOW_TIMEOUT_MS,
	positioning_ms: int = 0,
	now_ms: int = 0,
	timing_profile: String = SpreaderModel.PROFILE_REALISTIC,
	lift_empty_m_per_min: float = 0.0,
	lift_laden_m_per_min: float = 0.0,
	block_max_tier: int = SpreaderModel.RTG_MAX_BLOCK_TIERS,
	empty_return_from_offset_m: float = 0.0,
	empty_return_ms: int = 0
) -> Array:
	var gantry_ms = maxi(0, positioning_ms)
	var ret_ms = maxi(0, empty_return_ms)
	var gantry_end = now_ms + gantry_ms
	var slot_code = str(slot.get("position_code", ""))
	var eff_tier = block_max_tier if block_max_tier >= 1 else SpreaderModel.RTG_MAX_BLOCK_TIERS
	var ret_h_top = _move_h_top(slot_code, eff_tier)
	command["work_state"] = GANTRY_TO_BAY
	command["gantry_start_ms"] = now_ms
	command["gantry_end_ms"] = gantry_end
	command["positioned_at_ms"] = gantry_end + ret_ms
	command["empty_return_from_offset_m"] = empty_return_from_offset_m
	command["empty_return_ms"] = ret_ms
	command["empty_return_h_top"] = ret_h_top
	command["empty_return_started"] = false
	command["rtg_finished"] = false
	command["dropped"] = false
	command["skip_parked"] = false
	command["hold_wait_ms"] = hold_wait_ms
	command["tt_no_show_timeout_ms"] = tt_no_show_timeout_ms
	command["waiting_since_ms"] = 0
	command["ready_to_pick_at_ms"] = -1
	command["wait_until_ms"] = 0
	command["handoff_timed_out"] = false
	command["counterpart_che_id_actual"] = 0
	command["load_container_visit_id"] = 0
	command["slot_position_id"] = int(slot.get("position_id", 0))
	command["slot_position_code"] = slot_code
	command["spreader_profile"] = timing_profile
	command["spreader_lift_empty_m_per_min"] = lift_empty_m_per_min
	command["spreader_lift_laden_m_per_min"] = lift_laden_m_per_min
	command["block_max_tier"] = eff_tier
	command["skip_force_deposit"] = false
	command["spreader"] = {}
	if gantry_ms == 0 and ret_ms > 0:
		command["spreader"] = SpreaderModel.new_rtg_empty_return_state(
			timing_profile, now_ms, empty_return_from_offset_m, 0.0, ret_h_top, ret_ms
		)
		command["empty_return_started"] = true
	var events: Array = [_event("acknowledged"), _event("started")]
	for item in events:
		item["work_state"] = GANTRY_TO_BAY
	return events


static func step(command: Dictionary, now_ms: int, ready_counterpart_id: int, emit_no_show := true) -> Array:
	var events: Array = []
	var force_skip = bool(command.get("skip_force_deposit", false))
	for _guard in range(6):
		var state = str(command.get("work_state", IDLE))
		if state == GANTRY_TO_BAY:
			var positioned_at = int(command.get("positioned_at_ms", 0))
			var gantry_end = int(command.get("gantry_end_ms", positioned_at))
			if now_ms < gantry_end:
				break
			if now_ms < positioned_at:
				var sp_ret: Dictionary = command.get("spreader", {})
				if not bool(command.get("empty_return_started", false)) and not SpreaderModel.resume_in_progress(sp_ret):
					var ret_dur = maxi(positioned_at - gantry_end, 0)
					sp_ret = SpreaderModel.new_rtg_empty_return_state(
						str(command.get("spreader_profile", SpreaderModel.PROFILE_REALISTIC)),
						gantry_end,
						float(command.get("empty_return_from_offset_m", 0.0)),
						0.0,
						float(command.get("empty_return_h_top", SpreaderModel.RTG_TOP_HEIGHT_M)),
						ret_dur
					)
					command["empty_return_started"] = true
				if not sp_ret.is_empty():
					SpreaderModel.step(sp_ret, now_ms, true)
					command["spreader"] = sp_ret
				break
			# Both gantry and empty trolley return are done.
			var sp_done_ret: Dictionary = command.get("spreader", {})
			if bool(sp_done_ret.get("empty_return_only", false)):
				SpreaderModel.step(sp_done_ret, now_ms, true)
				command["spreader"] = {}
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
					# Unlock enters hoist_up_clear (D-139 §5); container_dropped is
					# emitted at unlock and the leg stays open through hoist_up_clear.
					sp_done = (
						bool(sp_ev.get("unlocked", false))
						or sp_phase_now == SpreaderModel.PHASE_IDLE
						or sp_phase_now == SpreaderModel.PHASE_HOIST_UP_CLEAR
					)
					# #192 m-1 Option A: a resumed spreader still clearing before its
					# pick is not a released spreader.
					if SpreaderModel.resume_in_progress(spreader):
						sp_done = false
			if force_skip:
				events.append_array(_drop_skip(command))
			elif sp_done and now_ms >= int(command.get("wait_until_ms", 0)):
				events.append_array(_emit_drop(command))
			else:
				break
		elif state == DEPOSITING_TO_STACK:
			if force_skip:
				events.append_array(_complete_skip(command))
				break
			var clear_sp: Dictionary = command.get("spreader", {})
			if not clear_sp.is_empty():
				SpreaderModel.step(clear_sp, now_ms, true)
				command["spreader"] = clear_sp
			if clear_sp.is_empty() or str(clear_sp.get("phase", SpreaderModel.PHASE_IDLE)) == SpreaderModel.PHASE_IDLE:
				events.append_array(_complete_after_clear(command, clear_sp))
				break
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
		float(command.get("spreader_lift_laden_m_per_min", 0.0)),
		int(command.get("block_max_tier", SpreaderModel.RTG_MAX_BLOCK_TIERS))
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


static func _emit_drop(command: Dictionary) -> Array:
	var counterpart_id = int(command.get("counterpart_che_id_actual", 0))
	var position_id = int(command.get("slot_position_id", 0))
	command["work_state"] = DEPOSITING_TO_STACK
	command["dropped"] = true
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
	var dropped = _event("container_dropped", position_id, counterpart_id)
	dropped["work_state"] = DEPOSITING_TO_STACK
	var code = str(command.get("slot_position_code", ""))
	if not code.is_empty():
		dropped["position_code"] = code
	return [dropped]


static func _complete_after_clear(command: Dictionary, clear_sp: Dictionary) -> Array:
	var counterpart_id = int(command.get("counterpart_che_id_actual", 0))
	var position_id = int(command.get("slot_position_id", 0))
	var slot_code = str(command.get("slot_position_code", ""))
	var rt = SpreaderModel.parse_slot_row_tier(slot_code)
	var fallback_offset = SpreaderModel.rtg_row_offset_m(int(rt.row))
	var fallback_h_top = _move_h_top(slot_code, int(command.get("block_max_tier", SpreaderModel.RTG_MAX_BLOCK_TIERS)))
	command["final_trolley_offset_m"] = float(clear_sp.get("target_offset_m", fallback_offset))
	command["final_park_height_m"] = float(clear_sp.get("h_top", fallback_h_top))
	command["work_state"] = IDLE
	command["rtg_finished"] = true
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
	command["post_release_spreader"] = {}
	command["spreader"] = {}
	var done = _event("completed", position_id, counterpart_id)
	done["work_state"] = IDLE
	if not slot_code.is_empty():
		done["position_code"] = slot_code
	return [done]


static func _drop_skip(command: Dictionary) -> Array:
	var counterpart_id = int(command.get("counterpart_che_id_actual", 0))
	var position_id = int(command.get("slot_position_id", 0))
	command["work_state"] = IDLE
	command["rtg_finished"] = true
	command["dropped"] = true
	command["skip_parked"] = true
	command["skip_force_deposit"] = false
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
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


static func _complete_skip(command: Dictionary) -> Array:
	var counterpart_id = int(command.get("counterpart_che_id_actual", 0))
	var position_id = int(command.get("slot_position_id", 0))
	command["work_state"] = IDLE
	command["rtg_finished"] = true
	command["skip_parked"] = true
	command["skip_force_deposit"] = false
	command["wait_until_ms"] = 0
	command["load_container_visit_id"] = 0
	command["post_release_spreader"] = {}
	command["spreader"] = {}
	var done = _event("completed", position_id, counterpart_id)
	done["work_state"] = IDLE
	var code = str(command.get("slot_position_code", ""))
	if not code.is_empty():
		done["position_code"] = code
	return [done]


static func _event(name: String, position_id: int = 0, counterpart_id: int = 0) -> Dictionary:
	return {"event": name, "position_id": position_id, "counterpart_che_id": counterpart_id}
