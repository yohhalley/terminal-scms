extends Node

const OESBootstrapClient = preload("res://source/headless/OESBootstrapClient.gd")
const MQTTNodeClient = preload("res://source/terminal-sandbox/MQTTNodeClient.gd")
const SimIds = preload("res://source/headless/SimIds.gd")
const SimClock = preload("res://source/headless/SimClock.gd")
const SimRandom = preload("res://source/headless/SimRandom.gd")
const QcDischarge = preload("res://source/headless/QcDischarge.gd")
const RtgStack = preload("res://source/headless/RtgStack.gd")
const RtgLayout = preload("res://source/headless/RtgLayout.gd")
const SpreaderModel = preload("res://source/headless/SpreaderModel.gd")
const SimTiming = preload("res://source/headless/SimTiming.gd")
const RouteContract = preload("res://source/headless/RouteContract.gd")
## D-157 TL m4: once backend T2 seeds truck_routing, a missing flag on import_2qc_v1 fails startup.
## Before T2 the stub fixture sets the flag itself, so a missing flag only leaves road-following off.
const ROAD_FLAG_REQUIRED := false
const RoadGraph = preload("res://source/headless/RoadGraph.gd")
const RoadRoute = preload("res://source/headless/RoadRoute.gd")
const RoadTraffic = preload("res://source/headless/RoadTraffic.gd")
const FaultInject = preload("res://source/headless/FaultInject.gd")
const COMMAND_EXECUTE_ORDER_LEG := "execute_order_leg"
const COMMAND_QC_DISCHARGE := "qc_discharge"
const COMMAND_CANCEL := "cancel"
## Gives an active TT leg its next (giver) hand-off, e.g. H2 TT -> RTG after H1
## QC -> TT has completed (Q18). Name and shape assumed; contract leaves it to TCL-028.
const COMMAND_ASSIGN_HANDOFF := "assign_handoff"
const SUPPORTED_COMMAND_TYPES := [
	COMMAND_EXECUTE_ORDER_LEG, COMMAND_QC_DISCHARGE, COMMAND_CANCEL, COMMAND_ASSIGN_HANDOFF
]
## Equipment type codes that run the RTG stack machine for a hand-off leg.
const RTG_EQUIPMENT_CODES := ["RTG", "ARTG"]
## Dummy yard slots per block when OES sends no destination position (D-009).
const RTG_DUMMY_SLOT_COUNT := 20
## Command/Result/Reason machine codes on `failed` (contract §3.2: consumers branch
## on the code; the human-readable text goes in Command/Result/Detail).
const REASON_UNKNOWN_COMMAND_TARGET := "unknown_command_target"
const REASON_SESSION_MISMATCH := "session_mismatch"
const REASON_SITE_MISMATCH := "site_mismatch"
const REASON_CONFIGURATION_REVISION_MISMATCH := "configuration_revision_mismatch"
const REASON_COMMAND_EXPIRED := "command_expired"
const REASON_ASSIGNMENT_ID_MISSING := "assignment_id_missing"
const REASON_UNSUPPORTED_COMMAND_TYPE := "unsupported_command_type"
const REASON_CHE_BUSY := "che_busy"
const REASON_CONTAINER_NUMBER_INVALID := "container_number_invalid"
const REASON_DESTINATION_MISSING := "destination_missing"
const REASON_HANDOFF_ID_MISSING := "handoff_id_missing"
const REASON_CONTAINER_VISIT_ID_MISSING := "container_visit_id_missing"
const REASON_HANDOFF_ALREADY_ACTIVE := "handoff_already_active"
const REASON_CHE_NOT_EXECUTABLE := "che_not_executable"
const REASON_CANCEL_TARGET_MISSING := "cancel_target_missing"
const REASON_NO_ACTIVE_COMMAND := "no_active_command"
const REASON_CANCEL_TARGET_MISMATCH := "cancel_target_mismatch"
## TCL-014b codes (RTG legs and assign_handoff); not yet in the contract code list.
const REASON_HANDOFF_ROLE_INVALID := "handoff_role_invalid"
const REASON_RTG_BLOCK_MISMATCH := "rtg_block_mismatch"
## D-128 C: the RTG block or the move block cannot be read (fail closed).
const REASON_RTG_BLOCK_UNKNOWN := "rtg_block_unknown"
const REASON_HANDOFF_TARGET_MISMATCH := "handoff_target_mismatch"
const REASON_COUNTERPART_CHE_MISSING := "counterpart_che_missing"
const REASON_HANDOFF_NOT_READY := "handoff_not_ready"
const REASON_HANDOFF_ID_REUSED := "handoff_id_reused"
## TCL-034 (TCL-011 §8 d): leg stall clock fired. Same code as the D-017 OES
## exception reason, so OES can treat it like a no-show (BE side, §6.3).
const REASON_SIMULATOR_FAILURE := "SIMULATOR_FAILURE"
const TT_DRIVING_TO_SOURCE := "driving_to_source"
const TT_AT_SOURCE_WAITING := "at_source_waiting"
const TT_DRIVING_TO_DESTINATION := "driving_to_destination"
const TT_AT_DESTINATION_WAITING := "at_destination_waiting"
## TCL-034 timing defaults (TCL-011 hand-off design §6.1). The hold ranges come
## from Sim/Timing/Profile (SimTiming.gd); explicit env keys override them.
## D-053 (TCL-034e): one global on/off switch for every no-show clock (W1 to
## W4), Sim/Timing/NoShowTimeoutEnabled / SIMULATOR_NO_SHOW_TIMEOUT_ENABLED,
## default on. It gates only the no-show clocks, never the leg stall clock.
## D-060: with the switch off the stall clock also runs in open hand-off waits,
## so LegStallTimeoutS (default 600 s) still ends a wait that never ends.
## The old W4-only SIMULATOR_RTG_NO_SHOW_TIMEOUT_ENABLED stays retired.
const DEFAULT_TT_NO_SHOW_TIMEOUT_S := SimTiming.DEFAULT_TT_NO_SHOW_TIMEOUT_S
const DEFAULT_QC_NO_SHOW_TIMEOUT_S := SimTiming.DEFAULT_QC_NO_SHOW_TIMEOUT_S
const DEFAULT_RTG_NO_SHOW_TIMEOUT_S := SimTiming.DEFAULT_RTG_NO_SHOW_TIMEOUT_S
const DEFAULT_LEG_STALL_TIMEOUT_S := SimTiming.DEFAULT_LEG_STALL_TIMEOUT_S
const DEFAULT_NO_SHOW_TIMEOUT_ENABLED := true
## TCL-011 rev 2 (S4): retired keys. Godot only warns when one is present;
## the runner no longer allowlists them.
const RETIRED_ENV_KEYS := ["SIMULATOR_RTG_NO_SHOW_TIMEOUT_ENABLED", "SIM_RTG_NO_SHOW_TIMEOUT_ENABLED"]
## TCL-011 rev 2 (B1): states in which the leg stall clock is PAUSED (contract
## rev 9.4). (i) hand-off waits that have their own no-show clock: TT at the QC
## lane (W2), TT at the block lane with H2 (W3), QC / RTG waiting_for_tt (W1,
## W4), also after the no-show fired while OES has not cancelled yet; (ii)
## waiting on OES: the TT in at_destination_waiting with no hand-off (the S2
## manual-dispatch gap before dispatch-next #2), and finished legs waiting for
## the next DCMD. "idle" also pauses a crane leg that never leaves idle after
## start. The clock runs only in motion/work states (driving, gantrying,
## holding, picking, dropping). D-060: with the no-show switch off, (i) does
## not pause it (_stall_clock_paused).
const STALL_PAUSED_STATES := [TT_AT_SOURCE_WAITING, TT_AT_DESTINATION_WAITING, "waiting_for_tt", "done", "idle"]
## Sim-time command TTL (seconds) applied when a DCMD carries no ExpiresAtMs.
const DEFAULT_COMMAND_TTL_S := 600
## Sim time is checkpointed at least this often, so a restart loses at most this much.
const SIM_TIME_CHECKPOINT_MS := 1000
const RUNTIME_STATE_PATH = "user://simulation_runtime_state.json"
## POL-14 (b): how often (sim time) the cumulative checkpoint statistics line is
## printed, so a live compose run can read write count and wall-clock cost from
## the runner log. Output only; nothing reads it back.
const CHECKPOINT_STATS_LOG_MS := 60000
## S6 checkpoint throttling: the checkpoint is written to this sibling file and
## renamed over RUNTIME_STATE_PATH, so a crash mid-write leaves the previous
## complete checkpoint instead of a truncated one.
const RUNTIME_STATE_TMP_PATH = "user://simulation_runtime_state.json.tmp"
## NBIRTH Contract/Version (TCL-002 §3.1, S2): "tcl-002.<minor>". OES refuses an
## unsupported major version. tcl-002.2 (TCL-034): Sim/Timing/Profile,
## Qc/RtgNoShowTimeoutS, LegStallTimeoutS added, RtgNoShowTimeoutEnabled removed
## (contract rev 9.4 assumed; names confirmed by BE on 15 Nov 2026).
## tcl-002.3 (TCL-034e, D-053): Sim/Timing/NoShowTimeoutEnabled (Boolean) added.
## tcl-002.4 (TCL-034e, D-058): Sim/Timing/RtgPositioningS (Int64) added;
## D-059: the waiter repeats handoff_timed_out every time-out period while it
## keeps waiting (was: at most one report per HandoffId).
## tcl-002.5 (D-056 GD-1, v0.3 §3.1): "Godot applies D-056 skips". A stuck
## hand-off wait (W1 to W4) is skipped instead of reported: the absent machine
## is made to arrive and the real hand-off helpers run in the same tick, and
## every result of the skip carries the optional skip metrics (Synthetic,
## SkipReason, SkipDetail, SkipWait, SkippedStep, SkipId, SkippedCommandId,
## StuckSinceMs; contracts/sparkplug/tcl-002.5-skip.json). OES needs its BE-0
## version gate first (deploy order MiniTOS, then OES, then Godot).
## D-056 GD-2 (v0.3 §2.2): a stall in one of the five motion/work phases is
## skipped too (SkipWait STALL): the stuck machine finishes its step in the
## stall tick and keeps the box; no `failed`, no box clear. The 002.4 stall
## `failed` stays only as the §2.5 fallback (skip not applicable).
## tcl-002.6 (D-128 B, minor bump, additive): an accepted RTG receiver leg's
## `started` result carries the optional Command/Result/BlockCheck (String,
## "<RTG block>=<move block>", e.g. BLOCK01=BLOCK01) so a passed block check is
## observable; pin contracts/sparkplug/tcl-002.6-block-check.json. Everything of
## tcl-002.5 is unchanged.
## tcl-002.7 (D-135, D-134, D-140, minor bump, additive): QC/RTG spreader
## position/speed/phase and crane energy telemetry, D-140 locked speeds and
## TT fuel rates (3.5/1.8 L/h), Sim/Timing/Representative, and QC
## container_picked_up emitted on twistlock lock. Pin:
## contracts/sparkplug/tcl-002.7-spreader-telemetry.json.
const CONTRACT_VERSION := "tcl-002.7"
## D-128 B: result metric that records a passed RTG block check (tcl-002.6).
const METRIC_BLOCK_CHECK := "Command/Result/BlockCheck"
## D-056 GD-3: NBIRTH Sim/FaultInject (String, empty when unset, test-only) is
## optional and does not bump the version (tcl-002.5 is already on main from #105).
## D-056 skip-step (CT-1 pin, N10): closed lists, copied from
## contracts/sparkplug/tcl-002.5-skip.json. SkipWait is informational and is
## not part of SkipId (E6). GD-1 emits W1 to W4; GD-2 emits STALL.
const SKIP_WAIT_W1 := "W1"
const SKIP_WAIT_W2 := "W2"
const SKIP_WAIT_W3 := "W3"
const SKIP_WAIT_W4 := "W4"
const SKIP_WAIT_STALL := "STALL"
const SKIP_WAITS := [SKIP_WAIT_W1, SKIP_WAIT_W2, SKIP_WAIT_W3, SKIP_WAIT_W4, SKIP_WAIT_STALL]
## qc_cycle is the QC discharge cycle (never qc_hold / "QC hold"). rtg_drop
## covers the RTG post-pick cycle and the set-down (GD-2 stall skip only).
const SKIPPED_STEP_TT_DRIVE_TO_SOURCE := "tt_drive_to_source"
const SKIPPED_STEP_QC_CYCLE := "qc_cycle"
const SKIPPED_STEP_RTG_POSITIONING := "rtg_positioning"
const SKIPPED_STEP_TT_DRIVE_TO_DESTINATION := "tt_drive_to_destination"
const SKIPPED_STEP_RTG_DROP := "rtg_drop"
const SKIPPED_STEPS := [
	SKIPPED_STEP_TT_DRIVE_TO_SOURCE, SKIPPED_STEP_QC_CYCLE, SKIPPED_STEP_RTG_POSITIONING,
	SKIPPED_STEP_TT_DRIVE_TO_DESTINATION, SKIPPED_STEP_RTG_DROP,
]
## Command/Result/SkipReason: the same code as the stall `failed`.
const SKIP_REASON := REASON_SIMULATOR_FAILURE

var _bootstrap := OESBootstrapClient.new()
var _mqtt := MQTTNodeClient.new()
var _oes_url := ""
var _site_id := ""
var _session_id := ""
var _session_token := ""
var _configuration_revision := 0
var _configuration_checksum := ""
var _sparkplug_group_id := ""
var _sparkplug_node_id := ""
var _mqtt_connected := false
var _configuration_loaded := false
## D-152 n-3: false only between _configure_simulation() and bootstrap, while
## the RTG bounds are still the missing-layout fallback.
var _rtg_layout_known := true
var _bootstrap_retry_pending := false
var _mqtt_retry_pending := false
var _ches := {}
var _active_commands := {}
var _command_outcomes := {}
## Result journal (contract §5.2, B4): every result in Sim/EventSeq order, persisted.
## Entry: {seq, che_id, result_id, metrics, packet_id, acked}. An entry stays
## pending until the broker's PUBACK for its packet id arrives; packet_id 0 means
## "not sent on the current connection". After a disconnect or restart every
## pending entry is resent, in Sim/EventSeq order, with the same Result/Id.
## Acked entries are kept until session end/reset (Q20). Full-session replay
## after an OES rebirth request is S2 (Tech Lead review B15-2), not done here.
var _result_outbox: Array = []
var _persisted_runtime_state := {}
var _last_publish_ms := {}
var _default_speed_mps := 4.0
var _clock := SimClock.new()
var _random := SimRandom.new()
var _event_seq := 0
var _start_epoch_ms := 0
## NBIRTH Sim/ScenarioId: OES bootstrap session.scenario_id, else SIMULATOR_SCENARIO_ID.
var _scenario_id := ""
## D-157 §5 dual gate. _bootstrap_scenario_id is session.scenario_id only
## (never SIMULATOR_SCENARIO_ID). Road-following is on only when that id is
## the gated scenario and projection.layout.truck_routing.enabled is Boolean true.
var _bootstrap_scenario_id := ""
var _road_following := false
var _road_allow_missing := false
var _road_graph = null
var _road_traffic: RoadTraffic = RoadTraffic.new()
var _road_wait_warnings: Array = []
var _road_rtg_states := {}
var _road_gate_error := ""
var _last_checkpoint_sim_ms := 0
## Checkpoint write statistics (S6; tests and the run summary, not persisted).
var _checkpoint_writes := 0
var _checkpoint_last_chars := 0
var _checkpoint_chars_total := 0
## POL-14 (b) live measurement (not persisted, no behaviour depends on them):
## wall-clock microseconds spent in checkpoint writes, writes made by the
## periodic SIM_TIME_CHECKPOINT_MS cadence with nothing dirty, and the longest
## sim-time gap between two writes.
var _checkpoint_wall_us_total := 0
var _checkpoint_periodic_writes := 0
var _checkpoint_max_gap_ms := 0
var _last_checkpoint_stats_log_ms := 0
## Serialized journal fragments, re-used while the entry is unchanged (the
## journal only grows, and re-serializing all of it on every write was the
## O(N^2) cost). Key: result_id / command_id.
var _outbox_json_cache := {}
var _outcome_json_cache := {}
## Sim/Timing/Profile (`fast` | `realistic`); sets the hold ranges below
## (realistic: hold = cycle - simulated motion, D-051; SimTiming.gd).
var _timing_profile := SimTiming.DEFAULT_PROFILE
## D-152: shortest and longest full QC cycle, whole seconds (internal name kept).
var _qc_wait_s := {
	"hold": SimTiming.hold_range(SimTiming.DEFAULT_PROFILE, "qc"),
}
## D-152 / T-RTG (option 1): Sim/Timing/RtgHold{Min,Max}S carry the shortest and
## longest RTG spreader path (pick to end of hoist_up_clear, incl. landing dwell),
## computed from the bootstrap layout and effective lift speed (or missing-layout
## fallback before bootstrap). No fixed RTG hold is added at pick.
var _rtg_wait_s := {
	"hold": SimTiming.missing_layout_rtg_bounds(SimTiming.DEFAULT_PROFILE).path_range,
}
## D-152 / T-RTG: worst-case RTG positioning bound (worst gantry + worst empty
## trolley return, whole seconds rounded up). Sim/Timing/RtgPositioningS.
var _rtg_positioning_s := SimTiming.rtg_positioning_s(SimTiming.DEFAULT_PROFILE)
## D-152 / T-RTG: parsed bootstrap projection.layout (storage_grids, piles, even_bays).
var _rtg_layout := {"blocks": {}}
## Whole seconds of sim time before handoff_timed_out, per ABSENT CHE type:
## TT absent: QC at H1 (W1) and RTG at H2 (W4); QC absent: TT at H1 (W2);
## RTG absent: TT at H2 (W3).
var _tt_no_show_timeout_s := DEFAULT_TT_NO_SHOW_TIMEOUT_S
var _qc_no_show_timeout_s := DEFAULT_QC_NO_SHOW_TIMEOUT_S
var _rtg_no_show_timeout_s := DEFAULT_RTG_NO_SHOW_TIMEOUT_S
## Per-leg stall clock (sim seconds without a progress result -> failed).
var _leg_stall_timeout_s := DEFAULT_LEG_STALL_TIMEOUT_S
## Sim/Timing/NoShowTimeoutEnabled (D-053): false = no CHE ever publishes
## handoff_timed_out; waits still open and are reported (waiting_for_handoff).
var _no_show_timeout_enabled := DEFAULT_NO_SHOW_TIMEOUT_ENABLED
var _command_ttl_s := DEFAULT_COMMAND_TTL_S
## D-056 GD-3: test-only fault injection (SIMULATOR_FAULT_INJECT, FaultInject.gd).
## Fast profile only; empty = no fault and no behaviour change. NBIRTH
## Sim/FaultInject carries the canonical text (empty when unset).
var _fault_inject: Array = []
var _fault_inject_text := ""
var _fault_inject_error := ""
## D-056 GD-1: the skip being applied ({} outside a skip). While set, every
## result published gets the skip metrics (_skip_result_metrics). Keys:
## skip_id, wait, step, detail, skipped_command_id, stuck_since_ms, handoff_id.
var _skip_batch := {}
## Checkpoint batching, ONE mechanism for D-056 §2.4 (GD S4: one checkpoint per
## skip) and S6 (throttled writes). _checkpoint_dirty is the only dirty flag: a
## state change only marks it (_mark_checkpoint_dirty); the checkpoint is
## written by _flush_checkpoint (before a result is published, at the end of
## every DCMD and simulation step with pending changes, when a skip batch
## closes) and, dirty or not, every SIM_TIME_CHECKPOINT_MS. While
## _checkpoint_batch_depth > 0 nothing is written, _flush_result_outbox sends
## nothing and _publish_equipment_state is deferred; _end_skip_batch flushes
## once, then the results, then the CHE states (results before DDATA).
var _checkpoint_batch_depth := 0
var _checkpoint_dirty := false
var _batch_equipment: Array = []
## Skips applied in this process (run summary and tests; not persisted).
var _skips_applied := 0
## TEST SEAM ONLY: called with (outbox size, event seq) on every real write.
var _checkpoint_probe := Callable()


func _ready():
	_oes_url = OS.get_environment("OES_URL").strip_edges()
	_site_id = OS.get_environment("SIMULATOR_SITE_ID").strip_edges()
	_session_id = OS.get_environment("SIMULATOR_SESSION_ID").strip_edges()
	_session_token = OS.get_environment("SIMULATOR_TOKEN").strip_edges()
	if _oes_url.is_empty() or _site_id.is_empty() or _session_id.is_empty() or _session_token.is_empty():
		push_error("OES_URL, SIMULATOR_SITE_ID, SIMULATOR_SESSION_ID, and SIMULATOR_TOKEN are required")
		get_tree().quit(2)
		return
	_default_speed_mps = max(float(_env("SIMULATOR_DEFAULT_SPEED_MPS", "4.0")), 0.1)
	_configure_simulation()
	var fault_error = _configure_fault_inject_from_env()
	if not fault_error.is_empty():
		# A refused fault must never run as a silent normal run (D-056 GD-3).
		push_error(fault_error)
		get_tree().quit(2)
		return
	_load_runtime_state()
	add_child(_bootstrap)
	add_child(_mqtt)
	_bootstrap.bootstrap_loaded.connect(_on_bootstrap_loaded)
	_mqtt.broker_checked.connect(_on_broker_checked)
	_mqtt.sparkplug_command_received.connect(_on_sparkplug_command)
	_mqtt.message_rejected.connect(_on_message_rejected)
	_mqtt.publish_acknowledged.connect(_on_result_acknowledged)
	_load_bootstrap()
	print("HEADLESS simulator requesting OES session %s for Site %s" % [_session_id, _site_id])


func _configure_simulation():
	_rtg_layout_known = false
	var seed_text = _env_any(["SIMULATOR_SEED", "SIM_SEED"], str(SimRandom.DEFAULT_SEED))
	var run_seed = SimRandom.parse_seed(seed_text, SimRandom.DEFAULT_SEED)
	if str(run_seed) != seed_text.strip_edges():
		push_warning("Invalid simulator seed %s; using %s" % [seed_text, run_seed])
	var run_id = _env_any(["SIMULATOR_RUN_ID", "SIM_RUN_ID"], _session_id)
	_random = SimRandom.new(run_seed, run_id)
	var step_ms = int(_env_any(["SIMULATOR_FIXED_STEP_MS", "SIM_FIXED_STEP_MS"], str(SimClock.DEFAULT_STEP_MS)))
	var time_scale = float(_env_any(["SIMULATOR_TIME_SCALE", "SIM_TIME_SCALE"], "1.0"))
	_clock = SimClock.new(step_ms, time_scale)
	_start_epoch_ms = int(_env_any(["SIMULATOR_START_EPOCH_MS", "SIM_START_EPOCH_MS"], "0"))
	_scenario_id = _env_any(["SIMULATOR_SCENARIO_ID", "SIM_SCENARIO_ID"], "")
	SimIds.use_che_name = _env_any(["SIMULATOR_DEVICE_ID_MODE", "SIM_DEVICE_ID_MODE"], "name") != "legacy"
	_mqtt.session_id = _session_id
	_configure_timing()
	configure_command_ttl(
		_env_any(["SIMULATOR_COMMAND_TTL_S", "SIM_COMMAND_TTL_S"], str(DEFAULT_COMMAND_TTL_S))
	)


## TCL-034 timing: profile first, then explicit env keys win (env > profile >
## default). Names are spelled out so the allowlist test can find every key.
## SIM_* aliases are for local runs only (not passed by the runner).
func _configure_timing():
	configure_timing_profile(_env_any(["SIMULATOR_TIMING_PROFILE", "SIM_TIMING_PROFILE"], SimTiming.DEFAULT_PROFILE))
	# D-152: QC fixed holds are dropped; keep keys recognised so existing
	# configs still start, but ignore them with a warning.
	for qc_key in [
		"SIMULATOR_QC_WAIT_MIN_S", "SIM_QC_WAIT_MIN_S",
		"SIMULATOR_QC_WAIT_MAX_S", "SIM_QC_WAIT_MAX_S",
		"SIMULATOR_QC_HOLD_WAIT_MIN_S", "SIM_QC_HOLD_WAIT_MIN_S",
		"SIMULATOR_QC_HOLD_WAIT_MAX_S", "SIM_QC_HOLD_WAIT_MAX_S",
	]:
		if OS.has_environment(qc_key) and not OS.get_environment(qc_key).strip_edges().is_empty():
			push_warning("IGNORED %s: D-152 dropped fixed QC holds; QC cycle follows its position-based spreader path" % qc_key)
	# D-152 (answer 9): RTG fixed holds are dropped; keep keys recognised so
	# existing configs still start, but ignore them for the RTG with a warning.
	for rtg_key in [
		"SIMULATOR_RTG_WAIT_MIN_S", "SIM_RTG_WAIT_MIN_S",
		"SIMULATOR_RTG_WAIT_MAX_S", "SIM_RTG_WAIT_MAX_S",
		"SIMULATOR_RTG_HOLD_WAIT_MIN_S", "SIM_RTG_HOLD_WAIT_MIN_S",
		"SIMULATOR_RTG_HOLD_WAIT_MAX_S", "SIM_RTG_HOLD_WAIT_MAX_S",
	]:
		if OS.has_environment(rtg_key) and not OS.get_environment(rtg_key).strip_edges().is_empty():
			push_warning("IGNORED %s: D-152 dropped fixed RTG holds; RTG cycle follows position-based gantry, empty return and spreader path" % rtg_key)
	configure_tt_no_show_timeout(
		_env_any(["SIMULATOR_TT_NO_SHOW_TIMEOUT_S", "SIM_TT_NO_SHOW_TIMEOUT_S"], str(DEFAULT_TT_NO_SHOW_TIMEOUT_S))
	)
	configure_qc_no_show_timeout(
		_env_any(["SIMULATOR_QC_NO_SHOW_TIMEOUT_S", "SIM_QC_NO_SHOW_TIMEOUT_S"], str(DEFAULT_QC_NO_SHOW_TIMEOUT_S))
	)
	configure_rtg_no_show_timeout(
		_env_any(["SIMULATOR_RTG_NO_SHOW_TIMEOUT_S", "SIM_RTG_NO_SHOW_TIMEOUT_S"], str(DEFAULT_RTG_NO_SHOW_TIMEOUT_S))
	)
	configure_leg_stall_timeout(
		_env_any(["SIMULATOR_LEG_STALL_TIMEOUT_S", "SIM_LEG_STALL_TIMEOUT_S"], str(DEFAULT_LEG_STALL_TIMEOUT_S))
	)
	configure_no_show_timeout_enabled(
		_env_any(["SIMULATOR_NO_SHOW_TIMEOUT_ENABLED", "SIM_NO_SHOW_TIMEOUT_ENABLED"], str(DEFAULT_NO_SHOW_TIMEOUT_ENABLED))
	)
	for key in RETIRED_ENV_KEYS:
		if OS.has_environment(key):
			var value = OS.get_environment(key).strip_edges().to_lower()
			var off = value in ["0", "false", "no", "off"]
			push_warning("%s%s is ignored: use SIMULATOR_NO_SHOW_TIMEOUT_ENABLED, one switch for every no-show (D-053); set SIMULATOR_TT_NO_SHOW_TIMEOUT_S to change the W4 time-out" % [
				"DEPRECATED, VALUE OFF IGNORED: " if off else "DEPRECATED: ", key,
			])
	for violation in timing_margin_violations():
		# Allowed (CI failure-path tests set short time-outs on purpose), but loud.
		push_warning("Timing margin (TCL-011 §8 g): %s" % violation)


## Sets Sim/Timing/Profile and the hold ranges it implies. Unknown names keep
## the current profile. Explicit hold keys are applied after this (env wins).
func configure_timing_profile(text: String) -> bool:
	var name = text.strip_edges().to_lower()
	if not SimTiming.is_profile(name):
		push_warning("Unknown timing profile %s; keeping %s" % [text, _timing_profile])
		return false
	_timing_profile = name
	_recompute_qc_timing_bounds()
	_recompute_rtg_timing_bounds()
	return true


## D-056 GD-3: applies SIMULATOR_FAULT_INJECT (or the local SIM_ alias) after the
## timing profile. Returns "" when applied or unset, else the refusal text.
func _configure_fault_inject_from_env() -> String:
	var text = _env_any(["SIMULATOR_FAULT_INJECT", "SIM_FAULT_INJECT"], "")
	if configure_fault_inject(text):
		return ""
	return "Refused SIMULATOR_FAULT_INJECT '%s': %s" % [text, _fault_inject_error]


## Sets the fault list from the spec text (syntax: FaultInject.gd). Blank clears
## it. A refused or invalid spec applies nothing (any earlier fault is cleared)
## and returns false; fault injection needs the fast timing profile.
func configure_fault_inject(text: String) -> bool:
	var parsed = FaultInject.parse(text, _timing_profile)
	_fault_inject = parsed.entries
	_fault_inject_text = str(parsed.canonical)
	_fault_inject_error = str(parsed.error)
	if not bool(parsed.ok):
		push_warning("SIMULATOR_FAULT_INJECT refused: %s" % _fault_inject_error)
		return false
	return true


## D-056 GD-3 x skips (Tech Lead, 2 Dec): a frozen CHE is eligible for W1 to W4
## and stall skips. Freeze stops the CHE's own progress, so on its own it never
## becomes "ready" for a counterpart (normal pairing in _simulation_step). A
## skip is the simulator's synthetic completion, not the CHE's own progress:
## the applicability check (`ignore_phase`) and the pairing inside a skip batch
## (_skip_batch set) therefore see a frozen CHE like any other, and the skip
## may snap or finish it. The CHE stays frozen afterwards (it does not run again).
func _frozen_blocks_pairing(che_id, ignore_phase: bool) -> bool:
	if ignore_phase or not _skip_batch.is_empty():
		return false
	return _fault_frozen(che_id)


## True while a freeze fault holds this CHE (sim time, so reruns agree).
func _fault_frozen(che_id) -> bool:
	if _fault_inject.is_empty() or not _ches.has(che_id):
		return false
	return FaultInject.is_frozen(_fault_inject, str(_ches[che_id].get("name", "")), _clock.now_ms)


## Margin rule of TCL-011 §8(g) for the current values ([] = ok).
func timing_margin_violations() -> Array:
	# D-152 n-3: before bootstrap the layout is unknown and the RTG bounds are
	# the missing-layout fallback, so the RTG-dependent checks wait until the
	# layout is known (post-bootstrap check, after checkpoint restore).
	if _road_following and _road_graph != null:
		var ds: Dictionary = _road_graph.timing_distances()
		var via := float(ds.get("via_parking_m", 0.0))
		if via <= 0.0:
			via = RouteContract.W1_RETURN_VIA_PARKING_M
		# One truck may already wait upstream at the QC: allow one QC cycle.
		var queue_s := int(_qc_wait_s.hold[1])
		var longest := float(ds.get("longest_drive_m", 0.0))
		if longest <= 0.0:
			longest = via
		return SimTiming.margin_violations(_qc_wait_s.hold, _rtg_wait_s.hold, _default_speed_mps, {
			"tt": _tt_no_show_timeout_s, "qc": _qc_no_show_timeout_s,
			"rtg": _rtg_no_show_timeout_s, "leg_stall": _leg_stall_timeout_s,
		}, _no_show_timeout_enabled, _rtg_positioning_s, _rtg_layout_known, via, queue_s, longest)
	return SimTiming.margin_violations(_qc_wait_s.hold, _rtg_wait_s.hold, _default_speed_mps, {
		"tt": _tt_no_show_timeout_s, "qc": _qc_no_show_timeout_s,
		"rtg": _rtg_no_show_timeout_s, "leg_stall": _leg_stall_timeout_s,
	}, _no_show_timeout_enabled, _rtg_positioning_s, _rtg_layout_known)


static func _positive_s(text: String) -> int:
	var value_text = text.strip_edges()
	if value_text.is_valid_int() and int(value_text) > 0:
		return int(value_text)
	return 0


## Sets Sim/Timing/QcNoShowTimeoutS (W2: TT at the QC lane waits for its QC).
func configure_qc_no_show_timeout(text: String) -> bool:
	var value = _positive_s(text)
	if value > 0:
		_qc_no_show_timeout_s = value
		return true
	push_warning("Invalid QC no-show timeout %s; keeping %s s" % [text, _qc_no_show_timeout_s])
	return false


## Sets Sim/Timing/RtgNoShowTimeoutS (W3: TT at the block lane waits for its RTG).
func configure_rtg_no_show_timeout(text: String) -> bool:
	var value = _positive_s(text)
	if value > 0:
		_rtg_no_show_timeout_s = value
		return true
	push_warning("Invalid RTG no-show timeout %s; keeping %s s" % [text, _rtg_no_show_timeout_s])
	return false


## Sets Sim/Timing/NoShowTimeoutEnabled (D-053) from true/false, 1/0, yes/no
## or on/off (case-insensitive). Invalid values keep the current value (default
## true) and warn. Returns true when applied.
func configure_no_show_timeout_enabled(text: String) -> bool:
	var value = text.strip_edges().to_lower()
	if value in ["true", "1", "yes", "on"]:
		_no_show_timeout_enabled = true
		return true
	if value in ["false", "0", "no", "off"]:
		_no_show_timeout_enabled = false
		return true
	push_warning("Invalid no-show switch %s; keeping %s" % [text, _no_show_timeout_enabled])
	return false


## Sets Sim/Timing/LegStallTimeoutS (any CHE on a live leg, TCL-011 §8 d).
func configure_leg_stall_timeout(text: String) -> bool:
	var value = _positive_s(text)
	if value > 0:
		_leg_stall_timeout_s = value
		return true
	push_warning("Invalid leg stall timeout %s; keeping %s s" % [text, _leg_stall_timeout_s])
	return false


## Sets Sim/Timing/CommandTtlS (whole seconds, > 0). Invalid values keep the
## previous value. Returns true when applied.
func configure_command_ttl(text: String) -> bool:
	var value_text = text.strip_edges()
	if value_text.is_valid_int() and int(value_text) > 0:
		_command_ttl_s = int(value_text)
		return true
	push_warning("Invalid command TTL %s; keeping %s s" % [text, _command_ttl_s])
	return false


## Sim-time deadline for a DCMD. Command/ExpiresAtMs is in Sim/TimeMs units
## (OES sets it to Sim/TimeMs at dispatch + TTL). Without it, the deadline is
## receipt time + Sim/Timing/CommandTtlS.
func command_deadline_sim_ms(metrics: Dictionary) -> int:
	var expires_at = int(metrics.get("Command/ExpiresAtMs", 0))
	if expires_at > 0:
		return expires_at
	return _clock.now_ms + _command_ttl_s * 1000


func is_command_expired(metrics: Dictionary) -> bool:
	return command_deadline_sim_ms(metrics) <= _clock.now_ms


## RTG no-show (W4) time-out in ms for RtgStack.start (D-027), gated by the
## global D-053 switch in _no_show_due_for,
## measured with Sim/Timing/TtNoShowTimeoutS (the TT is the absent CHE).
func rtg_no_show_timeout_ms() -> int:
	return _tt_no_show_timeout_s * 1000


## Sets Sim/Timing/TtNoShowTimeoutS (whole seconds, > 0). Invalid values keep the
## previous value. Returns true when applied.
func configure_tt_no_show_timeout(text: String) -> bool:
	var value_text = text.strip_edges()
	if value_text.is_valid_int() and int(value_text) > 0:
		_tt_no_show_timeout_s = int(value_text)
		return true
	push_warning("Invalid TT no-show timeout %s; keeping %s s" % [text, _tt_no_show_timeout_s])
	return false


## D-152: QC fixed holds are dropped; ignore overrides with a warning.
func configure_qc_wait(step_name: String, min_text: String, max_text: String) -> bool:
	push_warning("Ignoring QC %s wait override %s..%s: D-152 dropped fixed QC holds" % [step_name, min_text, max_text])
	return false


func _qc_lifts(che: Dictionary) -> Array:
	var eq = che.get("equipment_type_details", {})
	if not eq is Dictionary:
		return [0.0, 0.0]
	return [
		SpreaderModel.lift_override(eq.get("lifting_speed_empty_m_per_min")),
		SpreaderModel.lift_override(eq.get("lifting_speed_full_load_m_per_min")),
	]


## The same validated lookup (_qc_lifts) serves QC and RTG lift speeds.
## Overall bounds across every loaded QC; default speeds before bootstrap.
func _recompute_qc_timing_bounds():
	var lifts: Array = []
	for che in _ches.values():
		if che is Dictionary and SpreaderModel.is_qc_type(str(che.get("equipment_type_code", ""))):
			lifts.append(_qc_lifts(che))
	_qc_wait_s["hold"] = SimTiming.qc_cycle_bounds(_timing_profile, lifts)


## D-152 (answer 9): RTG fixed holds are dropped; ignore overrides with a
## warning so no configuration brings back a fixed RTG hold.
func configure_rtg_wait(step_name: String, min_text: String, max_text: String) -> bool:
	push_warning("Ignoring RTG %s wait override %s..%s: D-152 dropped fixed RTG holds" % [step_name, min_text, max_text])
	return false


## Recomputes _rtg_positioning_s and _rtg_wait_s["hold"] (spreader path range,
## option 1) from _rtg_layout and the loaded RTGs' effective lift speeds, or
## falls back to SimTiming.missing_layout_rtg_bounds when no layout is loaded.
func _recompute_rtg_timing_bounds():
	var blocks: Dictionary = _rtg_layout.get("blocks", {})
	var lifts_by_block := {}
	var min_lift_mps := SimTiming.DEFAULT_RTG_HOIST_MPS
	for che in _ches.values():
		if not che is Dictionary or not _is_rtg_che(che):
			continue
		var eq_lifts = _qc_lifts(che)
		var le = float(eq_lifts[0])
		var ll = float(eq_lifts[1])
		if le > 0.0:
			min_lift_mps = minf(min_lift_mps, le / 60.0)
		if ll > 0.0:
			min_lift_mps = minf(min_lift_mps, ll / 60.0)
		var bcode = _rtg_block_code(che)
		if not bcode.is_empty():
			if not lifts_by_block.has(bcode):
				lifts_by_block[bcode] = []
			(lifts_by_block[bcode] as Array).append([le, ll])

	if blocks.is_empty():
		var fb = SimTiming.missing_layout_rtg_bounds(_timing_profile, min_lift_mps)
		_rtg_positioning_s = int(fb.positioning_s)
		_rtg_wait_s["hold"] = (fb.path_range as Array).duplicate()
		return

	var worst_pos_ms := 0
	var min_path_ms := 2147483647
	var max_path_ms := 0
	for bcode in blocks.keys():
		var block: Dictionary = blocks[bcode]
		var max_bays = maxi(1, int(block.get("max_bays", 1)))
		var max_rows = maxi(1, int(block.get("max_rows", 1)))
		var max_tier = maxi(1, int(block.get("max_tier", SpreaderModel.RTG_MAX_BLOCK_TIERS)))
		var gantry_ms = SpreaderModel.rtg_gantry_ms(float(max_bays - 1), _timing_profile)
		var return_ms = SpreaderModel.rtg_empty_trolley_ms(SpreaderModel.rtg_row_offset_m(max_rows), 0.0, _timing_profile)
		worst_pos_ms = maxi(worst_pos_ms, gantry_ms + return_ms)
		var speed_pairs: Array = lifts_by_block.get(bcode, [[0.0, 0.0]])
		for pair in speed_pairs:
			var le = float(pair[0])
			var ll = float(pair[1])
			for row in range(1, max_rows + 1):
				for tier in range(1, max_tier + 1):
					var path_ms = SpreaderModel.rtg_spreader_path_ms(_timing_profile, row, tier, max_tier, le, ll)
					min_path_ms = mini(min_path_ms, path_ms)
					max_path_ms = maxi(max_path_ms, path_ms)

	if min_path_ms == 2147483647:
		min_path_ms = 0
	_rtg_positioning_s = int((worst_pos_ms + 999) / 1000)
	_rtg_wait_s["hold"] = [int((min_path_ms + 999) / 1000), int((max_path_ms + 999) / 1000)]


func _process(delta: float):
	if not _configuration_loaded:
		return
	var steps = _clock.steps_for_real_delta(delta)
	for _i in range(steps):
		_clock.step()
		_simulation_step(_clock.step_seconds())


## One fixed simulation step. Only sim time enters here, never frame delta.
## Movement runs first and QC/RTG handlers second, so a TT that reaches the
## transfer point in this step is seen by the crane in the same step, whatever
## the CHE order. No-show clocks are evaluated last, in one place, after that
## hand-off chance: giver first (TCL-011 rev 2, S1).
func _simulation_step(step_s: float):
	if _road_following:
		_road_rtg_states = _collect_road_rtg_states()
		_road_traffic.begin_tick(_clock.now_ms, _road_graph, _ches, _active_commands, _road_rtg_states)
	for che_id in _ches.keys():
		if _fault_frozen(che_id):
			continue
		var che: Dictionary = _ches[che_id]
		if _active_commands.has(che_id):
			if not _is_crane_command(_active_commands[che_id]):
				_step_command(int(che_id), che, _active_commands[che_id], step_s)
		elif che.has("spreader_return"):
			_step_spreader_return(int(che_id), che, step_s)
		else:
			_consume_idle_energy(che, step_s)
			_publish_when_due(che)
	for che_id in _ches.keys():
		if _active_commands.has(che_id) and _is_qc_command(_active_commands[che_id]) and not _fault_frozen(che_id):
			_step_qc(int(che_id), _ches[che_id], _active_commands[che_id])
	for che_id in _ches.keys():
		if _active_commands.has(che_id) and _is_rtg_command(_active_commands[che_id]) and not _fault_frozen(che_id):
			_step_rtg(int(che_id), _ches[che_id], _active_commands[che_id])
	# D-056: at most one skip per HandoffId per tick, across the switch-on
	# no-show pass and both stall passes (local, never persisted).
	var skipped := {}
	_publish_due_handoff_timeouts(skipped)
	_check_leg_stalls(int(round(step_s * 1000.0)), skipped)
	if _checkpoint_dirty or _clock.now_ms - _last_checkpoint_sim_ms >= SIM_TIME_CHECKPOINT_MS:
		_save_runtime_state()
	if _checkpoint_writes > 0 and _clock.now_ms - _last_checkpoint_stats_log_ms >= CHECKPOINT_STATS_LOG_MS:
		_log_checkpoint_stats()


func _load_bootstrap():
	_bootstrap.load_bootstrap(_oes_url, _session_id, _session_token)


func _on_bootstrap_loaded(ok: bool, document: Dictionary, message: String):
	if not ok:
		push_error(message)
		_schedule_bootstrap_retry()
		return
	var session: Dictionary = document.get("session", {})
	if str(session.get("id", "")) != _session_id or str(session.get("site_id", "")) != _site_id:
		_fail_bootstrap("OES bootstrap identity does not match this process")
		return
	_configuration_revision = int(session.get("configuration_revision", 0))
	_configuration_checksum = str(session.get("configuration_checksum", ""))
	if _configuration_revision != int(_env("SIMULATOR_CONFIG_REVISION", str(_configuration_revision))):
		_fail_bootstrap("OES bootstrap revision does not match the runner claim")
		return
	if _configuration_checksum != _env("SIMULATOR_CONFIG_CHECKSUM", _configuration_checksum):
		_fail_bootstrap("OES bootstrap checksum does not match the runner claim")
		return
	_sparkplug_group_id = str(session.get("sparkplug_group_id", ""))
	_sparkplug_node_id = str(session.get("sparkplug_node_id", ""))
	if _sparkplug_group_id.is_empty() or _sparkplug_node_id.is_empty():
		_fail_bootstrap("OES bootstrap is missing the Sparkplug identity")
		return
	_clock.set_time_scale(float(session.get("time_scale", _clock.time_scale)))
	_mqtt.session_id = _session_id
	if _start_epoch_ms <= 0:
		_start_epoch_ms = int(session.get("start_epoch_ms", 0)) if session.get("start_epoch_ms") != null else 0
	var scenario_id = session.get("scenario_id")
	if scenario_id != null and not str(scenario_id).strip_edges().is_empty():
		_scenario_id = str(scenario_id).strip_edges()
	_bootstrap_scenario_id = "" if scenario_id == null else str(scenario_id).strip_edges()
	var gate_error = _configure_road_following(document)
	if not gate_error.is_empty():
		_fail_bootstrap(gate_error)
		return
	if session.has("seed") and session.get("seed") != null:
		_random.run_seed = SimRandom.parse_seed(str(session.get("seed")), _random.run_seed)
	_load_equipment(document)
	if _road_following:
		for che_id in _ches.keys():
			var road_che: Dictionary = _ches[che_id]
			if _is_tt_che(road_che) and (not road_che.has("rotation") or road_che.get("rotation") == null):
				# Trucks start in the westbound parking line facing west.
				road_che["rotation"] = 270.0
				_ches[che_id] = road_che
		_road_traffic.init_from_ches(_road_graph, _ches)
	_restore_runtime_state()
	_rtg_layout_known = true
	_recompute_qc_timing_bounds()
	_recompute_rtg_timing_bounds()
	for violation in timing_margin_violations():
		push_warning("Timing margin (TCL-011 §8 g, post-bootstrap): %s" % violation)
	if _start_epoch_ms <= 0:
		# Wall clock only anchors Event/TimeMs; it never enters simulated state.
		_start_epoch_ms = int(Time.get_unix_time_from_system() * 1000.0)
	_configuration_loaded = true
	_bootstrap_retry_pending = false
	_mqtt.set_node_birth_metrics(node_birth_metrics())
	_connect_mqtt()
	print("HEADLESS loaded %s CHE records from OES revision %s" % [_ches.size(), _configuration_revision])


## NBIRTH metrics (contract §1, §2.1, §3.1, §5.1).
func node_birth_metrics() -> Array:
	return [
		{"name": "Contract/Version", "type": "String", "value": CONTRACT_VERSION},
		{"name": "Session/Id", "type": "String", "value": _session_id},
		{"name": "Site/Id", "type": "String", "value": _site_id},
		{"name": "Configuration/Revision", "type": "Int64", "value": _configuration_revision},
		{"name": "Configuration/Checksum", "type": "String", "value": _configuration_checksum},
		{"name": "Sim/Seed", "type": "Int64", "value": _random.run_seed},
		{"name": "Sim/RunId", "type": "String", "value": _random.run_id},
		{"name": "Sim/TimeScale", "type": "Double", "value": _clock.time_scale},
		{"name": "Sim/FixedStepMs", "type": "Int64", "value": _clock.step_ms},
		{"name": "Sim/ScenarioId", "type": "String", "value": _scenario_id},
		{"name": "Sim/StartEpochMs", "type": "Int64", "value": _start_epoch_ms},
		{"name": "Sim/Timing/QcCycleMinS", "type": "Int64", "value": int(_qc_wait_s.hold[0])},
		{"name": "Sim/Timing/QcCycleMaxS", "type": "Int64", "value": int(_qc_wait_s.hold[1])},
		# Deprecated aliases, retained for the transition release.
		{"name": "Sim/Timing/QcHoldMinS", "type": "Int64", "value": int(_qc_wait_s.hold[0])},
		{"name": "Sim/Timing/QcHoldMaxS", "type": "Int64", "value": int(_qc_wait_s.hold[1])},
		{"name": "Sim/Timing/RtgHoldMinS", "type": "Int64", "value": int(_rtg_wait_s.hold[0])},
		{"name": "Sim/Timing/RtgHoldMaxS", "type": "Int64", "value": int(_rtg_wait_s.hold[1])},
		{"name": "Sim/Timing/RtgPositioningS", "type": "Int64", "value": _rtg_positioning_s},
		{"name": "Sim/Timing/Profile", "type": "String", "value": _timing_profile},
		{"name": "Sim/Timing/Representative", "type": "Boolean", "value": SpreaderModel.is_representative(_timing_profile)},
		{"name": "Sim/Timing/TtNoShowTimeoutS", "type": "Int64", "value": _tt_no_show_timeout_s},
		{"name": "Sim/Timing/QcNoShowTimeoutS", "type": "Int64", "value": _qc_no_show_timeout_s},
		{"name": "Sim/Timing/RtgNoShowTimeoutS", "type": "Int64", "value": _rtg_no_show_timeout_s},
		{"name": "Sim/Timing/LegStallTimeoutS", "type": "Int64", "value": _leg_stall_timeout_s},
		{"name": "Sim/Timing/NoShowTimeoutEnabled", "type": "Boolean", "value": _no_show_timeout_enabled},
		{"name": "Sim/Timing/CommandTtlS", "type": "Int64", "value": _command_ttl_s},
		{"name": "Sim/FaultInject", "type": "String", "value": _fault_inject_text},
	]


func _fail_bootstrap(message: String):
	push_error(message)
	get_tree().quit(3)


func _load_equipment(document: Dictionary):
	_ches.clear()
	var projection: Dictionary = document.get("projection", {})
	_rtg_layout = RtgLayout.from_projection(projection)
	var equipment: Dictionary = projection.get("equipment", {})
	var type_by_id := {}
	for item in equipment.get("types", []):
		if item is Dictionary:
			type_by_id[int(item.get("id", 0))] = item
	var state_by_id := {}
	for item in document.get("equipment_state", []):
		if item is Dictionary:
			state_by_id[int(item.get("tos_che_id", 0))] = item
	for source_che in equipment.get("ches", []):
		if not source_che is Dictionary:
			continue
		var che: Dictionary = source_che.duplicate(true)
		var che_id = int(che.get("id", 0))
		if che_id <= 0:
			continue
		for key in state_by_id.get(che_id, {}).keys():
			var value = state_by_id[che_id][key]
			if value != null:
				che[key] = value
		var equipment_type_id = int(che.get("equipment_type_id", 0))
		var equipment_type: Dictionary = type_by_id.get(equipment_type_id, {})
		che["pk"] = che_id
		che["equipment_type"] = equipment_type_id
		che["equipment_type_details"] = equipment_type
		che["equipment_type_code"] = str(equipment_type.get("equipment_type", "CHE"))
		che["speed_mps"] = 0.0
		che["fuel_consumption_rate_lph"] = 0.0
		che["fuel_consumed_liters"] = float(che.get("fuel_consumed_liters", 0.0))
		che["energy_power_kw"] = float(che.get("energy_power_kw", 0.0))
		che["energy_consumed_kwh"] = float(che.get("energy_consumed_kwh", 0.0))
		if SpreaderModel.is_crane_type(str(che.get("equipment_type_code", ""))):
			var parked = SpreaderModel.parked_che_fields(str(che.get("equipment_type_code", "")))
			for key in parked.keys():
				if not che.has(key):
					che[key] = parked[key]
		if _is_rtg_che(che):
			if not che.has("bootstrap_latitude"):
				che["bootstrap_latitude"] = float(che.get("latitude", 0.0))
			if not che.has("bootstrap_longitude"):
				che["bootstrap_longitude"] = float(che.get("longitude", 0.0))
			if not che.has("spreader_offset_m"):
				che["spreader_offset_m"] = 0.0
			if not che.has("spreader_offset_known"):
				che["spreader_offset_known"] = false
			if not che.has("spreader_park_height_m"):
				che["spreader_park_height_m"] = SpreaderModel.RTG_TOP_HEIGHT_M
		_ches[che_id] = che


func _connect_mqtt():
	_mqtt.connect_to_broker(
		_env("MQTT_HOST", "hivemq"), int(_env("MQTT_PORT", "1883")),
		_env("MQTT_USERNAME", ""), _env("MQTT_PASSWORD", ""),
		_env("MQTT_PROTOCOL", ""), _sparkplug_group_id, _sparkplug_node_id,
		_env("MQTT_CLIENT_ID", "godot-headless-%s" % _session_id)
	)


func _on_broker_checked(ok: bool, message: String):
	_mqtt_connected = ok
	if not ok:
		_on_broker_lost()
		push_warning(message)
		_schedule_mqtt_retry()
		return
	_mqtt_retry_pending = false
	if not _mqtt.subscribe_sparkplug_commands(_sparkplug_group_id, _sparkplug_node_id):
		push_error("Could not subscribe to Sparkplug NCMD/DCMD topics")
		return
	_publish_birth_and_state()
	_flush_result_outbox()
	print("HEADLESS Sparkplug Edge Node is online and subscribed to commands")


func _on_sparkplug_command(topic: String, message_type: String, device_id: String, metrics: Dictionary):
	_handle_sparkplug_command(topic, message_type, device_id, metrics)
	# Whatever the command changed is on disk before the next message is handled.
	_flush_checkpoint()


func _handle_sparkplug_command(topic: String, message_type: String, device_id: String, metrics: Dictionary):
	if message_type == "NCMD":
		if bool(metrics.get("Node Control/Rebirth", false)):
			if _mqtt.publish_rebirth():
				_publish_birth_and_state()
				_flush_result_outbox()
		return
	var command_id = str(metrics.get("Command/Id", ""))
	if command_id.is_empty():
		return
	if _command_outcomes.has(command_id):
		_replay_command_result(command_id)
		return
	var che_id = int(metrics.get("Command/CheId", 0))
	if not _ches.has(che_id) or device_id != SimIds.device_id(_ches[che_id]):
		_fail(che_id, command_id, REASON_UNKNOWN_COMMAND_TARGET, "Unknown command target")
		return
	if str(metrics.get("Command/SessionId", "")) != _session_id:
		_fail(che_id, command_id, REASON_SESSION_MISMATCH, "Session mismatch")
		return
	if str(metrics.get("Command/SiteId", "")) != _site_id:
		_fail(che_id, command_id, REASON_SITE_MISMATCH, "Site mismatch")
		return
	if int(metrics.get("Command/ConfigurationRevision", -1)) != _configuration_revision:
		_fail(che_id, command_id, REASON_CONFIGURATION_REVISION_MISMATCH, "Configuration revision mismatch")
		return
	# ExpiresAtMs is a sim-time deadline (Sim/TimeMs units), checked on receipt
	# against the sim clock, never the wall clock.
	if is_command_expired(metrics):
		_fail(che_id, command_id, REASON_COMMAND_EXPIRED, "Command expired")
		return
	if str(metrics.get("Command/AssignmentId", "")).is_empty():
		_fail(che_id, command_id, REASON_ASSIGNMENT_ID_MISSING, "Assignment identity is missing")
		return
	var command_type = str(metrics.get("Command/Type", "")).strip_edges()
	if command_type.is_empty():
		command_type = COMMAND_EXECUTE_ORDER_LEG
	var reposition = command_type == RouteContract.COMMAND_REPOSITION_TT and _road_following
	if not command_type in SUPPORTED_COMMAND_TYPES and not reposition:
		_fail(che_id, command_id, REASON_UNSUPPORTED_COMMAND_TYPE, "Unsupported command type: %s" % command_type)
		return
	if reposition:
		var reposition_error = _reposition_envelope_error(_ches[che_id], metrics)
		if not reposition_error.is_empty():
			_fail(che_id, command_id, RouteContract.REASON_ROUTE_INVALID, reposition_error)
			return
	if command_type == COMMAND_CANCEL:
		_handle_cancel(che_id, command_id, metrics)
		return
	if command_type == COMMAND_ASSIGN_HANDOFF:
		_handle_assign_handoff(che_id, command_id, metrics)
		return
	if _active_commands.has(che_id):
		# Contract §3.2: a hand-off assignment for a CHE that already holds one
		# is handoff_already_active; any other second command is che_busy.
		var holds_handoff = not str(_active_commands[che_id].get("handoff_id", "")).is_empty()
		var wants_handoff = not str(metrics.get("Command/HandoffId", "")).strip_edges().is_empty()
		_fail(
			che_id, command_id,
			REASON_HANDOFF_ALREADY_ACTIVE if holds_handoff and wants_handoff else REASON_CHE_BUSY,
			"CHE already has an active command"
		)
		return
	var container_number = str(metrics.get("Command/ContainerNumber", "")).strip_edges().to_upper()
	if not container_number.is_empty() and not is_container_number_format(container_number):
		_fail(che_id, command_id, REASON_CONTAINER_NUMBER_INVALID, "Container number format is invalid")
		return
	var rtg_leg = command_type == COMMAND_EXECUTE_ORDER_LEG and _is_rtg_che(_ches[che_id]) and not str(
		metrics.get("Command/HandoffId", "")
	).strip_edges().is_empty()
	if rtg_leg:
		var rtg_reason: Array = _rtg_leg_rejection(_ches[che_id], metrics)
		if not rtg_reason.is_empty():
			_fail(che_id, command_id, rtg_reason[0], rtg_reason[1])
			return
		if _road_following:
			var bay_reason := _road_rtg_bay_check(che_id, metrics)
			if not bay_reason.is_empty():
				_fail(che_id, command_id, RouteContract.REASON_ROUTE_INVALID, bay_reason)
				return
	elif command_type == COMMAND_EXECUTE_ORDER_LEG or reposition:
		if not metrics.has("Command/DestinationLatitude") or not metrics.has("Command/DestinationLongitude"):
			_fail(che_id, command_id, REASON_DESTINATION_MISSING, "Command has no destination coordinates")
			return
	elif command_type == COMMAND_QC_DISCHARGE:
		if str(metrics.get("Command/HandoffId", "")).strip_edges().is_empty():
			_fail(che_id, command_id, REASON_HANDOFF_ID_MISSING, "qc_discharge requires Command/HandoffId")
			return
		if int(metrics.get("Command/ContainerVisitId", 0)) <= 0:
			_fail(che_id, command_id, REASON_CONTAINER_VISIT_ID_MISSING, "qc_discharge requires Command/ContainerVisitId")
			return
	var handoff_id = str(metrics.get("Command/HandoffId", "")).strip_edges()
	var side = "giver" if command_type == COMMAND_QC_DISCHARGE else "receiver"
	if not handoff_id.is_empty() and _handoff_side_taken(handoff_id, side):
		_fail(che_id, command_id, REASON_HANDOFF_ALREADY_ACTIVE, "HandoffId is already held by another active command")
		return
	var che: Dictionary = _ches[che_id]
	if not bool(che.get("powered_on", false)) or bool(che.get("is_in_maintenance", false)):
		_fail(che_id, command_id, REASON_CHE_NOT_EXECUTABLE, "CHE is not executable")
		return
	var command = _build_command(command_type, command_id, metrics, che)
	command["container_number"] = container_number
	# D-157 S1: validate the whole truck command, both routes, before moving.
	if _road_following and _is_tt_che(che) and (command_type == COMMAND_EXECUTE_ORDER_LEG or reposition):
		var planned = _plan_road_routes(che, command, metrics, reposition)
		if not bool(planned.get("ok", false)):
			_fail(che_id, command_id, str(planned.reason), str(planned.detail))
			return
		command["road"] = planned.road
	if not handoff_id.is_empty():
		command["handoff_side"] = side
	if rtg_leg:
		command["rtg_stack"] = true
		# D-128 B: published on this leg's `started` (the check passed above).
		command["block_check"] = str(_rtg_block_check(che, metrics).get("value", ""))
	che["working"] = true
	che["is_dispatched"] = true
	che["is_available"] = false
	# #192 m-1 Option A: a back-to-back crane command accepted while the
	# post-release hoist_up_clear is still running takes over the spreader at
	# its current height and trolley offset (no teleport to h_top).
	var pending_return = che.get("spreader_return", {})
	if not pending_return is Dictionary:
		pending_return = {}
	che.erase("spreader_return")
	_ches[che_id] = che
	_active_commands[che_id] = command
	if command_type == COMMAND_QC_DISCHARGE:
		command["qc_geometry"] = QcDischarge.resolve_geometry(metrics)
		var lifts = _qc_lifts(che)
		var events = QcDischarge.start(
			command, _clock.now_ms, 0, _tt_no_show_timeout_s * 1000,
			_timing_profile,
			float(command.qc_geometry.pick_height_m), float(command.qc_geometry.trolley_offset_m),
			float(lifts[0]), float(lifts[1])
		)
		_resume_spreader_from_clear(command, pending_return, float(lifts[0]))
		SpreaderModel.apply_state_to_che(che, command.get("spreader", {}))
		_ches[che_id] = che
		_active_commands[che_id] = command
		_mark_checkpoint_dirty()
		_publish_events(che_id, command, events)
	elif rtg_leg:
		var rtg_key = _command_seed_key(command)
		var rtg_slot = _rtg_slot(che, command, rtg_key)
		if bool(rtg_slot.get("refused", false)):
			# Unreachable after _rtg_leg_rejection (D-128 C); kept fail closed.
			# A refused command leaves a pending post-release clear running.
			if not pending_return.is_empty():
				che["spreader_return"] = pending_return
			_mark_che_idle(che)
			_ches[che_id] = che
			_active_commands.erase(che_id)
			_fail(che_id, command_id, str(rtg_slot.reason), str(rtg_slot.detail))
			return
		var slot_code = str(rtg_slot.get("position_code", ""))
		var parsed_slot = RtgLayout.parse_yard_slot_code(slot_code)
		var had_prev_bay = che.has("prev_bay") and che["prev_bay"] is Dictionary and not (che["prev_bay"] as Dictionary).is_empty()
		command["had_prev_bay_before"] = had_prev_bay
		command["prev_bay_before"] = (che["prev_bay"] as Dictionary).duplicate(true) if had_prev_bay else {}
		command["was_skipped"] = false
		var gantry_ms := 0
		command["has_gantry_target"] = false
		if not parsed_slot.is_empty():
			var block_name = str(parsed_slot.block)
			var bay_label = str(parsed_slot.bay_label)
			var grid: Dictionary = _rtg_layout.get("blocks", {}).get(block_name, {})
			if had_prev_bay and str(che["prev_bay"].get("block", "")) == block_name:
				var steps = RtgLayout.bay_steps(str(che["prev_bay"].get("bay_label", "")), bay_label, grid)
				if steps > 0.0:
					gantry_ms = SpreaderModel.rtg_gantry_ms(steps, _timing_profile)
			che["prev_bay"] = {"block": block_name, "bay_label": bay_label}
			var anchor_lat = float(che.get("bootstrap_latitude", che.get("latitude", 0.0)))
			var anchor_lon = float(che.get("bootstrap_longitude", che.get("longitude", 0.0)))
			var target_pos = RtgLayout.bay_target_lat_lon(_rtg_layout, block_name, bay_label, anchor_lat, anchor_lon)
			if not target_pos.is_empty():
				command["gantry_start_lat"] = float(che.get("latitude", anchor_lat))
				command["gantry_start_lon"] = float(che.get("longitude", anchor_lon))
				command["gantry_target_lat"] = float(target_pos.latitude)
				command["gantry_target_lon"] = float(target_pos.longitude)
				command["has_gantry_target"] = true
				if gantry_ms == 0:
					che["latitude"] = float(target_pos.latitude)
					che["longitude"] = float(target_pos.longitude)
		var from_offset_m = float(che.get("spreader_offset_m", 0.0)) if bool(che.get("spreader_offset_known", false)) else 0.0
		var empty_return_ms = SpreaderModel.rtg_empty_trolley_ms(from_offset_m, 0.0, _timing_profile)
		var rtg_lifts = _qc_lifts(che)
		var block_max_tier = int(command.get("block_max_tier", SpreaderModel.RTG_MAX_BLOCK_TIERS))
		var rtg_events = RtgStack.start(
			command, 0, rtg_slot, rtg_no_show_timeout_ms(),
			gantry_ms, _clock.now_ms, _timing_profile,
			float(rtg_lifts[0]),
			float(rtg_lifts[1]),
			block_max_tier,
			from_offset_m,
			empty_return_ms
		)
		if _resume_rtg_from_clear(command, pending_return, float(rtg_lifts[0])):
			SpreaderModel.apply_state_to_che(che, command.get("spreader", {}))
		elif not (command.get("spreader", {}) as Dictionary).is_empty():
			SpreaderModel.apply_state_to_che(che, command.get("spreader", {}))
		else:
			var park_h = float(che.get("spreader_park_height_m", float(command.get("empty_return_h_top", SpreaderModel.RTG_TOP_HEIGHT_M))))
			SpreaderModel.reset_che_to_parked(che, from_offset_m, park_h)
		_ches[che_id] = che
		_active_commands[che_id] = command
		_mark_checkpoint_dirty()
		_publish_events(che_id, command, rtg_events)
	else:
		if not str(command.get("handoff_id", "")).is_empty() and command.has("source_latitude"):
			command["tt_phase"] = TT_DRIVING_TO_SOURCE
		_active_commands[che_id] = command
		if _road_following and command.get("road") is Dictionary:
			var first_follower := RoadRoute.new()
			first_follower.from_dict(command.road.get("follower", {}))
			_road_traffic.reserve_at_dispatch(che_id, first_follower, _road_graph, _clock.now_ms, _ches)
		_mark_checkpoint_dirty()
		_publish_command_result(che_id, command_id, "acknowledged", 0, "", "", command)
		_publish_command_result(che_id, command_id, "started", 0, "", "", command)
	_publish_equipment_state(che, true)
	print("HEADLESS accepted %s %s for CHE %s from %s" % [command_type, command_id, che_id, topic])


## OES cancel DCMD (Command/Type = cancel). Command/CancelCommandId names the
## command to cancel and is required (OES always sets it; "cancel whatever is
## active" is unsafe after a re-dispatch).
## The active command stops, the CHE goes idle with no container, `cancelled`
## is published for the cancelled command, and the CHE accepts a new command.
func _handle_cancel(che_id: int, cancel_id: String, metrics: Dictionary):
	var target_id = str(metrics.get("Command/CancelCommandId", "")).strip_edges()
	if target_id.is_empty():
		_fail(che_id, cancel_id, REASON_CANCEL_TARGET_MISSING, "Cancel requires Command/CancelCommandId")
		return
	if not _active_commands.has(che_id):
		if (
			_command_outcomes.has(target_id)
			and str(_command_outcomes[target_id].get("event", "")) == "cancelled"
		):
			_command_outcomes[cancel_id] = _command_outcomes[target_id]
			_mark_checkpoint_dirty()
			_replay_command_result(target_id)
			return
		_fail(che_id, cancel_id, REASON_NO_ACTIVE_COMMAND, "No active command to cancel")
		return
	var command: Dictionary = _active_commands[che_id]
	if target_id != str(command.command_id):
		_fail(che_id, cancel_id, REASON_CANCEL_TARGET_MISMATCH, "Cancel target is not the active command")
		return
	if _road_following and command.get("road") is Dictionary:
		var pending_road: Dictionary = command.road
		if pending_road.has("cancel_id"):
			var extra_cancels: Array = pending_road.get("extra_cancel_ids", [])
			if cancel_id != str(pending_road.cancel_id) and not extra_cancels.has(cancel_id):
				extra_cancels.append(cancel_id)
			pending_road["extra_cancel_ids"] = extra_cancels
			return
		var cancel_follower := RoadRoute.new()
		cancel_follower.from_dict(pending_road.get("follower", {}))
		for i in range(cancel_follower.node_codes.size()):
			var node_d := float(cancel_follower.cumulative[i])
			if node_d < cancel_follower.travelled_m - 1e-6:
				continue
			if node_d <= cancel_follower.travelled_m + 1e-6:
				break
			# Drive forward to the next node ahead; complete the cancellation there.
			var truncated := cancel_follower.to_dict()
			truncated["points"] = cancel_follower.points.slice(0, i + 1)
			truncated["node_codes"] = cancel_follower.node_codes.slice(0, i + 1)
			pending_road["stop_node_code"] = str(cancel_follower.node_codes[i])
			pending_road["follower"] = truncated
			pending_road["cancel_id"] = cancel_id
			var target_lane := str(_road_graph.lane_of_node(str(cancel_follower.node_codes[i])))
			# Keep a lane reservation only if the stop node itself lies in that lane.
			if _road_traffic.entering_lanes.has(che_id) and str(_road_traffic.entering_lanes[che_id]) != target_lane:
				_road_traffic.on_cancel(che_id)
			else:
				if _road_traffic.is_dispatch_waiting(che_id):
					_road_traffic.on_cancel(che_id)
			command["load_container_visit_id"] = 0
			command["wait_until_ms"] = 0
			command["tt_phase"] = TT_DRIVING_TO_DESTINATION if str(pending_road.get("leg", "")) == "destination" else TT_DRIVING_TO_SOURCE
			if not str(command.get("handoff_id", "")).is_empty():
				command["handoff_timed_out_id"] = str(command.handoff_id)
			command["road"] = pending_road
			_active_commands[che_id] = command
			_mark_checkpoint_dirty()
			return
	_finish_cancel(che_id, cancel_id, command)


func _finish_cancel(che_id: int, cancel_id: String, command: Dictionary):
	var events: Array
	if _is_qc_command(command):
		events = QcDischarge.cancel(command)
	elif _is_rtg_command(command):
		events = RtgStack.cancel(command)
	else:
		if _road_following and command.get("road") is Dictionary:
			var cancel_road: Dictionary = command.road
			cancel_road["stop_node_code"] = _road_stop_node_code(_ches[che_id], command)
			command["road"] = cancel_road
			_road_traffic.on_cancel(che_id)
		command["load_container_visit_id"] = 0
		command["wait_until_ms"] = 0
		command["tt_phase"] = ""
		events = [{"event": "cancelled", "position_id": 0, "counterpart_che_id": 0, "work_state": "idle"}]
	var che: Dictionary = _ches[che_id]
	che.erase("spreader_return")
	if _is_rtg_command(command):
		_restore_rtg_prev_bay(che, command)
		che["spreader_offset_m"] = 0.0
		che["spreader_offset_known"] = true
	_mark_che_idle(che)
	_ches[che_id] = che
	_active_commands.erase(che_id)
	_publish_events(che_id, command, events)
	# A redelivered cancel replays the same cancelled result instead of
	# cancelling whatever command the CHE runs by then.
	_command_outcomes[cancel_id] = _command_outcomes[str(command.command_id)]
	if command.get("road") is Dictionary:
		for extra_id in command.road.get("extra_cancel_ids", []):
			_command_outcomes[str(extra_id)] = _command_outcomes[str(command.command_id)]
	_mark_checkpoint_dirty()
	_publish_equipment_state(che, true)
	print("HEADLESS cancelled %s for CHE %s (cancel %s)" % [command.command_id, che_id, cancel_id])


func _build_command(command_type: String, command_id: String, metrics: Dictionary, che: Dictionary) -> Dictionary:
	var command := {
		"command_id": command_id,
		"command_type": command_type,
		"assignment_id": str(metrics.get("Command/AssignmentId", "")),
		"destination_latitude": float(metrics.get("Command/DestinationLatitude", che.get("latitude", 0.0))),
		"destination_longitude": float(metrics.get("Command/DestinationLongitude", che.get("longitude", 0.0))),
		"source_inventory_position_id": int(metrics.get("Command/SourceInventoryPositionId", 0)),
		"destination_inventory_position_id": int(metrics.get("Command/DestinationInventoryPositionId", 0)),
		"picked_up": false,
		"order_id": int(metrics.get("Command/OrderId", 0)),
		"leg_id": int(metrics.get("Command/LegId", 0)),
		"container_visit_id": int(metrics.get("Command/ContainerVisitId", 0)),
		"handoff_id": str(metrics.get("Command/HandoffId", "")).strip_edges(),
		"counterpart_che_id": int(metrics.get("Command/CounterpartCheId", 0)),
		"move_kind": str(metrics.get("Command/MoveKind", "")),
		"source_position_id": int(metrics.get("Command/SourcePositionId", 0)),
		"destination_position_id": int(metrics.get("Command/DestinationPositionId", 0)),
		"destination_position_code": str(metrics.get("Command/DestinationPositionCode", "")).strip_edges(),
	}
	if metrics.has("Command/SourceLatitude") and metrics.has("Command/SourceLongitude"):
		command["source_latitude"] = float(metrics["Command/SourceLatitude"])
		command["source_longitude"] = float(metrics["Command/SourceLongitude"])
	var transfer_code = str(metrics.get("Command/TransferPositionCode", "")).strip_edges()
	if not transfer_code.is_empty():
		command["transfer_position_code"] = transfer_code
	if int(metrics.get("Command/TransferPositionId", 0)) > 0:
		command["transfer_position_id"] = int(metrics["Command/TransferPositionId"])
	elif _is_rtg_che(che):
		# Import: the RTG receives at its source, the block transfer lane.
		var lane_id = int(command.source_inventory_position_id)
		command["transfer_position_id"] = lane_id if lane_id > 0 else int(command.source_position_id)
	elif command_type == COMMAND_QC_DISCHARGE:
		# Only when OES sends none (S15-4): the QC falls back to its destination,
		# the QC transfer point (TT lane) where the TT receives.
		var transfer_id = int(command.destination_inventory_position_id)
		command["transfer_position_id"] = transfer_id if transfer_id > 0 else int(command.destination_position_id)
	if _is_rtg_che(che):
		var tier_res = RtgLayout.parse_block_max_tier(metrics.has("Command/BlockMaxTier"), metrics.get("Command/BlockMaxTier", null))
		if not bool(tier_res.ok):
			push_warning("Invalid Command/BlockMaxTier %s on %s; falling back to %d" % [str(metrics.get("Command/BlockMaxTier")), command_id, SpreaderModel.RTG_MAX_BLOCK_TIERS])
		command["block_max_tier"] = int(tier_res.value)
	return command


## One HandoffId per transfer: each side (QC giver, TT receiver) can be held by
## one active command only. A CHE holds one active command, so a TT also holds
## at most one handoff.
func _handoff_side_taken(handoff_id: String, side: String) -> bool:
	for other in _active_commands.values():
		if str(other.get("handoff_id", "")) == handoff_id and _handoff_side(other) == side:
			return true
	return false


## Which side of its current HandoffId a command holds: the QC gives, a TT
## receives (H1) and then gives (H2), an RTG receives.
func _handoff_side(command: Dictionary) -> String:
	if command.has("handoff_side"):
		return str(command.handoff_side)
	return "giver" if _is_qc_command(command) else "receiver"


func _is_rtg_command(command: Dictionary) -> bool:
	return bool(command.get("rtg_stack", false))


## QC and RTG commands run their own state machines and do not drive.
func _is_crane_command(command: Dictionary) -> bool:
	return _is_qc_command(command) or _is_rtg_command(command)


func _is_rtg_che(che: Dictionary) -> bool:
	return str(che.get("equipment_type_code", "")).to_upper() in RTG_EQUIPMENT_CODES


## Block an RTG serves, when the bootstrap names it (D-011: one RTG per block).
## OES bootstrap sends equipment_state[].block_code when MiniTOS current_asset
## is a yard block (BL-53c / #68); MiniTOS also has current_asset_name.
func _rtg_block_code(che: Dictionary) -> String:
	for key in ["block_code", "current_asset_name"]:
		var code = str(che.get(key, "")).strip_edges()
		if not code.is_empty():
			return code
	return ""


## Block of a transfer lane code such as BLOCK01-TL ("" if unknown).
static func lane_block_code(lane_code: String) -> String:
	var code = lane_code.strip_edges()
	if code.ends_with("-TL"):
		return code.substr(0, code.length() - 3)
	return ""


## D-128 A: block of a yard slot code ("" if the code is not a slot code). Both
## slot formats seen: BLOCK01.7.3.01 (MiniTOS block.bay.row.tier) and
## BLOCK01-03-02-1 (older Godot tests). A lane or position code is not a slot.
static func destination_block_code(position_code: String) -> String:
	var pattern := RegEx.new()
	pattern.compile("^([A-Za-z][A-Za-z0-9]*)(?:\\.[0-9]+\\.[0-9]+\\.[0-9]+|-[0-9]+-[0-9]+-[0-9]+)$")
	var found = pattern.search(position_code.strip_edges())
	return found.get_string(1) if found != null else ""


## D-011 RTG block check (one RTG per block), D-128 A and C. Returns
## {"reason", "detail"} on a refusal, else {"value": "<RTG block>=<move block>"}
## for Command/Result/BlockCheck (B). The move's block is the destination
## slot's block (A); only when OES sent no destination code, the H2 lane's
## block. Unknown is refused (C, rtg_block_unknown): an RTG with no block (a session bootstrapped
## without block data refuses until it is reset), a destination code that names
## no block, or neither a destination nor a `-TL` lane code. A lane that names
## another block is still refused (rtg_block_mismatch, real mismatches only).
## D-129: a Command/TransferPositionCode that is sent but yields no block
## (BLOCK01-TL.01, BLOCK01.TL, QC01-L1, ...) is refused too, rtg_block_unknown
## "Lane of the move is unknown", even with a readable destination slot. When no
## lane code is sent at all, a readable destination still decides.
func _rtg_block_check(che: Dictionary, metrics: Dictionary) -> Dictionary:
	var served = _rtg_block_code(che)
	if served.is_empty():
		return {"reason": REASON_RTG_BLOCK_UNKNOWN, "detail": "RTG block is unknown"}
	var lane_block = lane_block_code(str(metrics.get("Command/TransferPositionCode", "")))
	var destination_code = str(metrics.get("Command/DestinationPositionCode", "")).strip_edges()
	var move_block = destination_block_code(destination_code) if not destination_code.is_empty() else lane_block
	if move_block.is_empty():
		return {"reason": REASON_RTG_BLOCK_UNKNOWN, "detail": "Block of the move is unknown"}
	if move_block != served:
		return {"reason": REASON_RTG_BLOCK_MISMATCH, "detail": "RTG does not serve block %s" % move_block}
	# D-129 (Yael, 21 Dec 2026, option A): a lane code that is sent but yields no
	# block is refused even when the destination slot is readable. An unreadable
	# block source, so rtg_block_unknown (D-128 C), not a real mismatch.
	if metrics.has("Command/TransferPositionCode") and lane_block.is_empty():
		return {"reason": REASON_RTG_BLOCK_UNKNOWN, "detail": "Lane of the move is unknown"}
	if not lane_block.is_empty() and lane_block != served:
		return {"reason": REASON_RTG_BLOCK_MISMATCH, "detail": "RTG does not serve block %s" % lane_block}
	return {"value": "%s=%s" % [served, move_block]}


## Returns [] when accepted, else [reason code, detail].
func _rtg_leg_rejection(che: Dictionary, metrics: Dictionary) -> Array:
	if int(metrics.get("Command/ContainerVisitId", 0)) <= 0:
		return [REASON_CONTAINER_VISIT_ID_MISSING, "RTG hand-off leg requires Command/ContainerVisitId"]
	var role = str(metrics.get("Command/HandoffRole", "receiver")).strip_edges()
	if role != "receiver":
		return [REASON_HANDOFF_ROLE_INVALID, "RTG hand-off leg must be the receiver (import)"]
	var check = _rtg_block_check(che, metrics)
	if check.has("reason"):
		return [check.reason, check.detail]
	return []


func _draw_rtg_wait_s(che: Dictionary, command_key: String, wait_index: int, step_name: String) -> int:
	var bounds: Array = _rtg_wait_s[step_name]
	return _random.draw_wait_s(SimIds.seed_key(che), "rtg:" + command_key, wait_index, int(bounds[0]), int(bounds[1]))


## Destination slot (O6, contract §4 steps 10/13): OES always sends the RTG
## leg's destination PositionId / PositionCode (MiniTOS picks the slot), and
## container_dropped echoes it. Only when both are absent: the deterministic
## dummy slot BLOCKxx-DUMMY-nn drawn from the seed (D-009), in the lane's block
## or else the RTG's block. If neither block can be read, {"refused": true,
## "reason": rtg_block_unknown, "detail": ...} instead of a BLOCK01 default.
func _rtg_slot(che: Dictionary, command: Dictionary, command_key: String) -> Dictionary:
	var position_id = int(command.get("destination_inventory_position_id", 0))
	if position_id <= 0:
		position_id = int(command.get("destination_position_id", 0))
	var position_code = str(command.get("destination_position_code", ""))
	if position_id > 0 or not position_code.is_empty():
		return {"position_id": max(position_id, 0), "position_code": position_code}
	var block = lane_block_code(str(command.get("transfer_position_code", "")))
	if block.is_empty():
		block = _rtg_block_code(che)
	if block.is_empty():
		# D-132 readiness (POL-16 G3): no silent BLOCK01 default. With no
		# destination slot and no readable lane or RTG block the slot is
		# refused (fail closed, like D-128 C); the caller fails the leg.
		return {"refused": true, "reason": REASON_RTG_BLOCK_UNKNOWN, "detail": "Block of the move is unknown"}
	var slot = _random.draw_wait_s(SimIds.seed_key(che), "slot:" + command_key, 0, 1, RTG_DUMMY_SLOT_COUNT)
	return {"position_id": 0, "position_code": "%s-DUMMY-%02d" % [block, slot]}


## OES gives an active TT leg its next hand-off (H2: TT giver, RTG receiver),
## shaped as in BE TCL-003a `queue_assign_handoff_dcmd`: the base envelope with
## AssignmentId = the TT leg's own assignment, plus Command/LegId (the giver
## leg), ContainerVisitId, ContainerNumber, HandoffId, HandoffRole=giver,
## CounterpartCheId (the RTG) and TransferPositionId. The target leg is the
## TT's active leg with that AssignmentId (and LegId / ContainerVisitId when
## both sides carry one). Allowed only once H1 (receiver) has completed, so a
## TT never holds two active hand-offs (Q18 / T-006).
## Success publishes nothing on the assign id (OES expects no ack there); the
## TT's H2 handoff_completed (giver) is later reported on the assign id, and
## completed on the leg id. A rejected assign_handoff is reported on the
## assign id. A later leg stall's failed/SIMULATOR_FAILURE is reported on
## the live leg command id, not the assign id.
func _handle_assign_handoff(che_id: int, assign_id: String, metrics: Dictionary):
	var reason: Array = _assign_handoff_rejection(che_id, metrics)
	if not reason.is_empty():
		_fail(che_id, assign_id, reason[0], reason[1])
		return
	if _road_following and _active_commands[che_id].get("road") is Dictionary:
		var tt_command: Dictionary = _active_commands[che_id]
		var rtg_id := int(metrics.get("Command/CounterpartCheId", 0))
		if _active_commands.has(rtg_id) and _is_rtg_command(_active_commands[rtg_id]):
			var rtg_command: Dictionary = _active_commands[rtg_id]
			if str(rtg_command.get("handoff_id", "")) == str(metrics.get("Command/HandoffId", "")).strip_edges():
				var slot := RtgLayout.parse_yard_slot_code(str(rtg_command.get("destination_position_code", "")))
				if not slot.is_empty():
					var bay_error := _road_bay_alignment(_road_end_code(tt_command.road), str(slot.block), str(slot.bay_label))
					if not bay_error.is_empty():
						_fail(che_id, assign_id, RouteContract.REASON_ROUTE_INVALID, bay_error)
						return
	var command: Dictionary = _active_commands[che_id]
	var done_ids: Array = command.get("completed_handoff_ids", [])
	done_ids.append(str(command.get("handoff_id", "")))
	command["completed_handoff_ids"] = done_ids
	command["handoff_id"] = str(metrics["Command/HandoffId"]).strip_edges()
	command["handoff_side"] = "giver"
	command["counterpart_che_id"] = int(metrics["Command/CounterpartCheId"])
	command["assign_command_id"] = assign_id
	command["giver_transfer_position_id"] = int(metrics.get("Command/TransferPositionId", 0))
	# H2 results must echo the H2 lane (e.g. BLOCK01-TL), not the H1 lane
	# left on the TT leg (QC01-L1). Erase it when the assign omits the code.
	var transfer_code = str(metrics.get("Command/TransferPositionCode", "")).strip_edges()
	if transfer_code.is_empty():
		command.erase("transfer_position_code")
	else:
		command["transfer_position_code"] = transfer_code
	if str(command.get("tt_phase", "")) == TT_AT_DESTINATION_WAITING:
		# W3 starts now: the manual-dispatch gap before the assign is not a wait.
		_start_tt_wait_period(command)
	_active_commands[che_id] = command
	# Silent outcome: a redelivered assign is deduplicated without a reply.
	_command_outcomes[assign_id] = {"che_id": che_id, "event": "", "silent": true}
	_mark_checkpoint_dirty()
	if str(command.get("tt_phase", "")) == TT_AT_DESTINATION_WAITING:
		_publish_command_result(che_id, str(command.command_id), "waiting_for_handoff", 0, "", "", command)


## Returns [] when accepted, else [reason code, detail].
func _assign_handoff_rejection(che_id: int, metrics: Dictionary) -> Array:
	if not _active_commands.has(che_id):
		return [REASON_NO_ACTIVE_COMMAND, "No active command for hand-off assignment"]
	var cancelling_cmd: Dictionary = _active_commands[che_id]
	if cancelling_cmd.get("road") is Dictionary and (cancelling_cmd.road as Dictionary).has("cancel_id"):
		return [REASON_NO_ACTIVE_COMMAND, "The truck command is being cancelled"]
	var command: Dictionary = _active_commands[che_id]
	if _is_crane_command(command):
		return [REASON_HANDOFF_TARGET_MISMATCH, "Hand-off assignment is only for a TT leg"]
	if str(metrics.get("Command/AssignmentId", "")) != str(command.get("assignment_id", "")):
		return [REASON_HANDOFF_TARGET_MISMATCH, "Hand-off assignment does not match the active TT leg"]
	var leg_id = int(metrics.get("Command/LegId", 0))
	if leg_id > 0 and int(command.get("leg_id", 0)) > 0 and leg_id != int(command.leg_id):
		return [REASON_HANDOFF_TARGET_MISMATCH, "Hand-off assignment LegId does not match the active TT leg"]
	var visit_id = int(metrics.get("Command/ContainerVisitId", 0))
	if visit_id > 0 and int(command.get("container_visit_id", 0)) > 0 and visit_id != int(command.container_visit_id):
		return [REASON_HANDOFF_TARGET_MISMATCH, "Hand-off assignment ContainerVisitId does not match the TT leg"]
	var handoff_id = str(metrics.get("Command/HandoffId", "")).strip_edges()
	if handoff_id.is_empty():
		return [REASON_HANDOFF_ID_MISSING, "assign_handoff requires Command/HandoffId"]
	if int(metrics.get("Command/CounterpartCheId", 0)) <= 0:
		return [REASON_COUNTERPART_CHE_MISSING, "assign_handoff requires Command/CounterpartCheId"]
	if str(metrics.get("Command/HandoffRole", "")).strip_edges() != "giver":
		return [REASON_HANDOFF_ROLE_INVALID, "Only a giver hand-off can be assigned to a TT leg (import)"]
	var phase = str(command.get("tt_phase", ""))
	if phase in [TT_DRIVING_TO_SOURCE, TT_AT_SOURCE_WAITING] or _handoff_side(command) == "giver":
		return [REASON_HANDOFF_ALREADY_ACTIVE, "TT already holds an active hand-off"]
	if phase not in [TT_DRIVING_TO_DESTINATION, TT_AT_DESTINATION_WAITING]:
		return [REASON_HANDOFF_NOT_READY, "TT leg has no completed receiver hand-off"]
	if handoff_id == str(command.get("handoff_id", "")) or handoff_id in command.get("completed_handoff_ids", []):
		return [REASON_HANDOFF_ID_REUSED, "HandoffId was already used by this TT"]
	if _handoff_side_taken(handoff_id, "giver"):
		return [REASON_HANDOFF_ALREADY_ACTIVE, "HandoffId is already held by another active command"]
	return []


func _is_qc_command(command: Dictionary) -> bool:
	return str(command.get("command_type", COMMAND_EXECUTE_ORDER_LEG)) == COMMAND_QC_DISCHARGE


## Leg id when OES sends one (stable for a seeded MiniTOS fixture), else the command id.
func _command_seed_key(command: Dictionary) -> String:
	var leg_id = int(command.get("leg_id", 0))
	return "leg:%d" % leg_id if leg_id > 0 else "cmd:%s" % str(command.get("command_id", ""))


## Light ISO 6346 shape check (owner code + category U/J/Z + 6 digits + check digit).
## The check digit itself is validated by MiniTOS.
static func is_container_number_format(container_number: String) -> bool:
	var pattern = RegEx.new()
	pattern.compile("^[A-Z]{3}[UJZ][0-9]{7}$")
	return pattern.search(container_number) != null


func _step_qc(che_id: int, che: Dictionary, command: Dictionary):
	var ready_id = _ready_counterpart_for(che_id, command)
	var events = QcDischarge.step(command, _clock.now_ms, ready_id, false)
	var finished = QcDischarge.is_finished(command)
	var spreader_changed = false
	var park_height = float(command.get("final_park_height_m", -1.0))
	if finished:
		spreader_changed = SpreaderModel.reset_che_to_parked(che, 0.0, park_height)
	else:
		var sp: Dictionary = command.get("spreader", {})
		spreader_changed = SpreaderModel.apply_state_to_che(che, sp)
		_consume_crane_resources(che, str(sp.get("phase", SpreaderModel.PHASE_IDLE)), bool(sp.get("laden", false)), false, _clock.step_seconds())
	_ches[che_id] = che
	_active_commands[che_id] = command
	if events.is_empty():
		if spreader_changed:
			_publish_equipment_state(che, true)
		else:
			_publish_when_due(che)
		return
	if finished:
		_mark_che_idle(che, 0.0, park_height)
		_begin_spreader_return(che, command)
		_ches[che_id] = che
		_active_commands.erase(che_id)
	_mark_checkpoint_dirty()
	_publish_events(che_id, command, events)
	for item in events:
		if str(item.get("event", "")) == "handoff_completed":
			# Release the TT at unlock; the QC continues its final clear.
			_complete_tt_handoff(int(item.get("counterpart_che_id", 0)), che_id)
	if finished:
		print("HEADLESS completed qc_discharge %s for CHE %s" % [command.command_id, che_id])
	_publish_equipment_state(che, true)


## Godot-side readiness gate: a TT is ready for this QC when its active command
## carries the same HandoffId, it is waiting at its source (the transfer point)
## and, where either side names a counterpart, the names match. Pairing is by
## HandoffId only, never by container id.
## D-056: `ignore_phase` skips only the TT phase test, so the skip applicability
## check (_skip_target_for) reuses the exact pairing rules (E10).
func _ready_counterpart_for(qc_id: int, qc_command: Dictionary, ignore_phase := false) -> int:
	var handoff_id = str(qc_command.get("handoff_id", ""))
	if handoff_id.is_empty():
		return 0
	var expected_id = int(qc_command.get("counterpart_che_id", 0))
	for other_key in _ches.keys():
		var other_id = int(other_key)
		if other_id == qc_id or (expected_id > 0 and other_id != expected_id):
			continue
		if not _active_commands.has(other_id) or _frozen_blocks_pairing(other_id, ignore_phase):
			continue
		var other: Dictionary = _active_commands[other_id]
		if str(other.get("handoff_id", "")) != handoff_id:
			continue
		if not ignore_phase and str(other.get("tt_phase", "")) != TT_AT_SOURCE_WAITING:
			continue
		if str(other.get("handoff_timed_out_id", "")) == handoff_id:
			continue
		var named_qc = int(other.get("counterpart_che_id", 0))
		if named_qc > 0 and named_qc != qc_id:
			continue
		return other_id
	return 0


func _complete_tt_handoff(tt_id: int, qc_id: int):
	if tt_id <= 0 or not _active_commands.has(tt_id):
		return
	var command: Dictionary = _active_commands[tt_id]
	if command.get("road") is Dictionary and (command.road as Dictionary).has("cancel_id"):
		return
	command["tt_phase"] = TT_DRIVING_TO_DESTINATION
	if command.get("road") is Dictionary:
		_road_begin_leg(command, "destination")
	# D-053: W2 is over; nothing carries into the manual-dispatch gap or W3.
	command.erase("handoff_wait_since_ms")
	command["picked_up"] = true
	command["load_container_visit_id"] = int(command.get("container_visit_id", 0))
	command["counterpart_che_id_actual"] = qc_id
	_active_commands[tt_id] = command
	_mark_checkpoint_dirty()
	var position_id = int(command.get("transfer_position_id", 0))
	if position_id <= 0:
		position_id = int(command.get("source_inventory_position_id", 0))
	if position_id <= 0:
		position_id = int(command.get("source_position_id", 0))
	# The receiver's pick is the hand-off itself: handoff_completed only.
	_publish_events(tt_id, command, [
		{"event": "handoff_completed", "position_id": position_id, "counterpart_che_id": qc_id, "handoff_role": "receiver"},
	])


func _restore_rtg_prev_bay(che: Dictionary, command: Dictionary):
	if bool(command.get("had_prev_bay_before", false)):
		che["prev_bay"] = (command.get("prev_bay_before", {}) as Dictionary).duplicate(true)
	else:
		che.erase("prev_bay")


func _update_rtg_reported_position(che: Dictionary, command: Dictionary, gantry_held: bool):
	if not bool(command.get("has_gantry_target", false)):
		return
	var target_lat = float(command.get("gantry_target_lat", che.get("latitude", 0.0)))
	var target_lon = float(command.get("gantry_target_lon", che.get("longitude", 0.0)))
	var start_ms = int(command.get("gantry_start_ms", _clock.now_ms))
	var end_ms = int(command.get("gantry_end_ms", command.get("positioned_at_ms", _clock.now_ms)))
	if end_ms <= start_ms or _clock.now_ms >= end_ms:
		che["latitude"] = target_lat
		che["longitude"] = target_lon
		return
	if gantry_held:
		return
	var start_lat = float(command.get("gantry_start_lat", che.get("latitude", 0.0)))
	var start_lon = float(command.get("gantry_start_lon", che.get("longitude", 0.0)))
	var u = clampf(float(_clock.now_ms - start_ms) / float(end_ms - start_ms), 0.0, 1.0)
	che["latitude"] = lerpf(start_lat, target_lat, u)
	che["longitude"] = lerpf(start_lon, target_lon, u)


func _step_rtg(che_id: int, che: Dictionary, command: Dictionary):
	var ready_id = _ready_tt_for_rtg(che_id, command)
	var gantry_held_this_step = _step_rtg_resume_before_pick(command, _clock.step_seconds())
	if _road_following and str(command.get("work_state", "")) == RtgStack.GANTRY_TO_BAY:
		var rtg_gantry_end = int(command.get("gantry_end_ms", command.get("positioned_at_ms", 0)))
		if _clock.now_ms < rtg_gantry_end:
			var rtg_lane = _rtg_block_lane(che)
			if _road_traffic.rtg_gantry_blocked_by_truck(che_id, rtg_lane, che, command, _road_graph, _ches, _active_commands):
				var hold_step_ms = int(round(_clock.step_seconds() * 1000.0))
				command["gantry_start_ms"] = int(command.get("gantry_start_ms", _clock.now_ms)) + hold_step_ms
				command["gantry_end_ms"] = rtg_gantry_end + hold_step_ms
				command["positioned_at_ms"] = int(command.get("positioned_at_ms", rtg_gantry_end)) + hold_step_ms
				gantry_held_this_step = true
			elif not gantry_held_this_step:
				command["gantry_moving"] = true
		else:
			command["gantry_moving"] = false
	var events = RtgStack.step(command, _clock.now_ms, ready_id, false)
	var finished = RtgStack.is_finished(command)
	var spreader_changed = false
	if finished:
		var skip_parked = bool(command.get("skip_parked", false))
		if skip_parked or bool(command.get("was_skipped", false)):
			_restore_rtg_prev_bay(che, command)
		if skip_parked:
			che["spreader_offset_m"] = 0.0
			che["spreader_offset_known"] = true
			spreader_changed = SpreaderModel.reset_che_to_parked(che, 0.0)
		else:
			var final_x = float(command.get("final_trolley_offset_m", 0.0))
			var final_h = float(command.get("final_park_height_m", SpreaderModel.RTG_TOP_HEIGHT_M))
			che["spreader_offset_m"] = final_x
			che["spreader_offset_known"] = true
			che["spreader_park_height_m"] = final_h
			spreader_changed = SpreaderModel.reset_che_to_parked(che, final_x, final_h)
		che["speed_mps"] = 0.0
	else:
		_update_rtg_reported_position(che, command, gantry_held_this_step)
		var sp: Dictionary = command.get("spreader", {})
		var gantry_end = int(command.get("gantry_end_ms", command.get("positioned_at_ms", 0)))
		var is_gantry = (str(command.get("work_state", "")) == RtgStack.GANTRY_TO_BAY and _clock.now_ms < gantry_end)
		# #198 F-1: while the gantry positioning clock is held because a resumed
		# spreader is still below this move's h_clear, the RTG stands and hoists:
		# report driving speed 0 and the hoist/motion rate, not the gantry ones.
		# Telemetry only; the hold itself and all timing are unchanged.
		# #200 n-1: use this step's own hold decision (taken on the pre-step
		# height), so the step on which the spreader crosses h_clear, which is
		# still held, also reports the held telemetry.
		if gantry_held_this_step:
			is_gantry = false
		che["speed_mps"] = SpreaderModel.g_mps(_timing_profile) if is_gantry else 0.0
		if sp.is_empty():
			var idle_x = float(command.get("empty_return_from_offset_m", 0.0)) if is_gantry else 0.0
			var idle_h = float(command.get("empty_return_h_top", float(che.get("spreader_park_height_m", SpreaderModel.RTG_TOP_HEIGHT_M))))
			spreader_changed = SpreaderModel.reset_che_to_parked(che, idle_x, idle_h)
			_consume_crane_resources(che, SpreaderModel.PHASE_IDLE, false, is_gantry, _clock.step_seconds())
		else:
			spreader_changed = SpreaderModel.apply_state_to_che(che, sp)
			_consume_crane_resources(che, str(sp.get("phase", SpreaderModel.PHASE_IDLE)), bool(sp.get("laden", false)), is_gantry, _clock.step_seconds())
	_ches[che_id] = che
	_active_commands[che_id] = command
	if events.is_empty():
		if spreader_changed:
			_publish_equipment_state(che, true)
		else:
			_publish_when_due(che)
		return
	if finished:
		var final_offset = 0.0 if bool(command.get("skip_parked", false)) else float(command.get("final_trolley_offset_m", 0.0))
		var final_height = -1.0 if bool(command.get("skip_parked", false)) else float(command.get("final_park_height_m", SpreaderModel.RTG_TOP_HEIGHT_M))
		_mark_che_idle(che, final_offset, final_height)
		_begin_spreader_return(che, command)
		_ches[che_id] = che
		_active_commands.erase(che_id)
	_mark_checkpoint_dirty()
	# Same fixed step, giver first (as for QC -> TT): the TT gives, then the RTG receives.
	if RtgStack.picked_in(events):
		_complete_tt_giver(int(command.get("counterpart_che_id_actual", 0)), che_id)
	_publish_events(che_id, command, events)
	if finished:
		print("HEADLESS completed rtg stack %s for CHE %s" % [command.command_id, che_id])
	_publish_equipment_state(che, true)


## A TT is ready to give to this RTG when its active leg holds the same HandoffId
## as giver, it waits at its destination (the block lane) and, where either side
## names a counterpart, the names match. Pairing is by HandoffId only (T-006).
## D-056: `ignore_phase` as for _ready_counterpart_for.
func _ready_tt_for_rtg(rtg_id: int, rtg_command: Dictionary, ignore_phase := false) -> int:
	var handoff_id = str(rtg_command.get("handoff_id", ""))
	if handoff_id.is_empty():
		return 0
	var expected_id = int(rtg_command.get("counterpart_che_id", 0))
	for other_key in _ches.keys():
		var other_id = int(other_key)
		if other_id == rtg_id or (expected_id > 0 and other_id != expected_id):
			continue
		if not _active_commands.has(other_id) or _frozen_blocks_pairing(other_id, ignore_phase):
			continue
		var other: Dictionary = _active_commands[other_id]
		if str(other.get("handoff_id", "")) != handoff_id or _handoff_side(other) != "giver":
			continue
		if not ignore_phase and str(other.get("tt_phase", "")) != TT_AT_DESTINATION_WAITING:
			continue
		if str(other.get("handoff_timed_out_id", "")) == handoff_id:
			continue
		var named_rtg = int(other.get("counterpart_che_id", 0))
		if named_rtg > 0 and named_rtg != rtg_id:
			continue
		return other_id
	return 0


## TT side of H2: handoff_completed (giver) + completed, empty and idle. No
## container_dropped: the contract rejects it for hand-off-role commands (Q8-R5).
func _complete_tt_giver(tt_id: int, rtg_id: int):
	if tt_id <= 0 or not _active_commands.has(tt_id):
		return
	var command: Dictionary = _active_commands[tt_id]
	if command.get("road") is Dictionary and (command.road as Dictionary).has("cancel_id"):
		return
	var che: Dictionary = _ches[tt_id]
	command["tt_phase"] = ""
	command["load_container_visit_id"] = 0
	command["counterpart_che_id_actual"] = rtg_id
	_mark_che_idle(che)
	_ches[tt_id] = che
	_active_commands.erase(tt_id)
	_mark_checkpoint_dirty()
	var position_id = int(command.get("destination_inventory_position_id", 0))
	if position_id <= 0:
		position_id = int(command.get("destination_position_id", 0))
	var handoff_position_id = int(command.get("giver_transfer_position_id", 0))
	if handoff_position_id <= 0:
		handoff_position_id = position_id
	# BE interface: the giver's handoff_completed answers the assign_handoff
	# command; completed closes the TT leg itself.
	var handoff_command = command.duplicate()
	var assign_id = str(command.get("assign_command_id", ""))
	if not assign_id.is_empty():
		handoff_command["command_id"] = assign_id
	_publish_events(tt_id, handoff_command, [
		{"event": "handoff_completed", "position_id": handoff_position_id, "counterpart_che_id": rtg_id,
			"handoff_role": "giver", "work_state": "idle"},
	])
	_publish_events(tt_id, command, [
		{"event": "completed", "position_id": position_id, "counterpart_che_id": rtg_id, "work_state": "idle"},
	])
	_publish_equipment_state(che, true)
	print("HEADLESS completed TT leg %s for CHE %s (handed to %s)" % [command.command_id, tt_id, rtg_id])


func _publish_events(che_id: int, command: Dictionary, events: Array):
	for item in events:
		var context = command.duplicate()
		if int(item.get("counterpart_che_id", 0)) > 0:
			context["counterpart_che_id"] = int(item.counterpart_che_id)
		if item.has("work_state"):
			context["work_state"] = str(item.work_state)
		if item.has("handoff_role"):
			context["handoff_role"] = str(item.handoff_role)
		if item.has("source"):
			context["source"] = str(item.source)
		if item.has("position_code"):
			context["position_code"] = str(item.position_code)
		if str(item.event) == "handoff_completed":
			# Contract §3.3: both sides report the same FromCheId/ToCheId/TransferPositionId.
			var counterpart_id = int(item.get("counterpart_che_id", 0))
			var giver = str(item.get("handoff_role", "")) != "receiver"
			context["from_che_id"] = che_id if giver else counterpart_id
			context["to_che_id"] = counterpart_id if giver else che_id
			context["result_transfer_position_id"] = int(item.get("position_id", 0))
		_publish_command_result(
			che_id, str(command.command_id), str(item.event), int(item.get("position_id", 0)), "", "", context
		)


func _step_command(che_id: int, che: Dictionary, command: Dictionary, delta: float):
	if command.get("road") is Dictionary:
		_step_road_command(che_id, che, command, delta)
		return
	var phase = str(command.get("tt_phase", ""))
	if phase == TT_DRIVING_TO_SOURCE:
		if _drive_towards(che_id, che, float(command.source_latitude), float(command.source_longitude), delta):
			command["tt_phase"] = TT_AT_SOURCE_WAITING
			_start_tt_wait_period(command)
			_active_commands[che_id] = command
			_mark_checkpoint_dirty()
			_publish_command_result(che_id, str(command.command_id), "arrived_at_source", 0, "", "", command)
			_publish_command_result(che_id, str(command.command_id), "waiting_for_handoff", 0, "", "", command)
			_publish_equipment_state(che, true)
		return
	if phase == TT_DRIVING_TO_DESTINATION:
		# After H1 the TT carries the container to the block lane and waits there
		# for the RTG (contract §4 steps 9-12); it no longer drops it itself.
		if _drive_towards(
			che_id, che, float(command.destination_latitude), float(command.destination_longitude), delta
		):
			command["tt_phase"] = TT_AT_DESTINATION_WAITING
			if _handoff_side(command) == "giver":
				_start_tt_wait_period(command)
			_active_commands[che_id] = command
			_mark_checkpoint_dirty()
			_publish_command_result(che_id, str(command.command_id), "arrived_at_destination", 0, "", "", command)
			if _handoff_side(command) == "giver":
				_publish_command_result(che_id, str(command.command_id), "waiting_for_handoff", 0, "", "", command)
			_publish_equipment_state(che, true)
		return
	if phase == TT_AT_SOURCE_WAITING or phase == TT_AT_DESTINATION_WAITING:
		che["speed_mps"] = 0.0
		_consume_idle_energy(che, delta)
		_ches[che_id] = che
		_publish_when_due(che)
		return
	var latitude = float(che.get("latitude", 0.0))
	var longitude = float(che.get("longitude", 0.0))
	var target_latitude = float(command.destination_latitude)
	var target_longitude = float(command.destination_longitude)
	var latitude_radians = deg_to_rad(latitude)
	var east_m = deg_to_rad(target_longitude - longitude) * 6378137.0 * cos(latitude_radians)
	var north_m = deg_to_rad(target_latitude - latitude) * 6378137.0
	var distance_m = sqrt(east_m * east_m + north_m * north_m)
	if distance_m <= 0.5:
		_complete_command(che_id, che, command)
		return
	if not bool(command.picked_up) and int(command.source_inventory_position_id) > 0:
		command["picked_up"] = true
		_active_commands[che_id] = command
		_mark_checkpoint_dirty()
		_publish_command_result(che_id, str(command.command_id), "container_picked_up", 0, "", "", command)
	var speed_mps = _che_speed_mps(che)
	var travel_m = min(speed_mps * delta, distance_m)
	var ratio = travel_m / distance_m
	che["latitude"] = latitude + (target_latitude - latitude) * ratio
	che["longitude"] = longitude + (target_longitude - longitude) * ratio
	che["rotation"] = fposmod(rad_to_deg(atan2(east_m, north_m)), 360.0)
	che["speed_mps"] = speed_mps
	var drive_rate = SpreaderModel.fuel_rate_lph(che, true)
	che["fuel_consumption_rate_lph"] = drive_rate
	_consume_fuel(che, drive_rate, delta)
	_ches[che_id] = che
	_publish_when_due(che)


## Moves straight towards a point. Returns true (snapped, stopped) on arrival.
func _drive_towards(che_id: int, che: Dictionary, target_latitude: float, target_longitude: float, delta: float) -> bool:
	var latitude = float(che.get("latitude", 0.0))
	var longitude = float(che.get("longitude", 0.0))
	var east_m = deg_to_rad(target_longitude - longitude) * 6378137.0 * cos(deg_to_rad(latitude))
	var north_m = deg_to_rad(target_latitude - latitude) * 6378137.0
	var distance_m = sqrt(east_m * east_m + north_m * north_m)
	if distance_m <= 0.5:
		che["latitude"] = target_latitude
		che["longitude"] = target_longitude
		che["speed_mps"] = 0.0
		_ches[che_id] = che
		return true
	var speed_mps = _che_speed_mps(che)
	var ratio = min(speed_mps * delta, distance_m) / distance_m
	che["latitude"] = latitude + (target_latitude - latitude) * ratio
	che["longitude"] = longitude + (target_longitude - longitude) * ratio
	che["rotation"] = fposmod(rad_to_deg(atan2(east_m, north_m)), 360.0)
	che["speed_mps"] = speed_mps
	var drive_rate = SpreaderModel.fuel_rate_lph(che, true)
	che["fuel_consumption_rate_lph"] = drive_rate
	_consume_fuel(che, drive_rate, delta)
	_ches[che_id] = che
	_publish_when_due(che)
	return false


## TCL-011 rev 2 (S1): evaluate both clocks of each open hand-off in one place
## per tick, giver first. If the giver's no-show is due, publish only the
## giver's handoff_timed_out and close the hand-off locally so the receiver
## does not publish. The receiver publishes only if its clock expired and the
## giver's did not. One reporter per HandoffId, independent of CHE iteration
## order (D-016). D-059: that reporter reports again every time-out period
## while it keeps waiting (OES has not cancelled it yet); see
## _publish_due_repeat_timeouts. OES still applies "first arrived wins" as the safety net;
## this does not invent OES behaviour. Timeouts run after movement and crane
## steps so a counterpart that became ready in this tick can still complete
## the transfer (if both CHEs are at the lane, the hand-off happens).
## D-056 (tcl-002.5): a due wait goes through _on_wait_due, which skips the
## stuck step when the skip applies and otherwise keeps today's report.
func _publish_due_handoff_timeouts(skipped := {}):
	var sides_by_id := {}
	for che_key in _active_commands.keys():
		var che_id = int(che_key)
		var command: Dictionary = _active_commands[che_key]
		var handoff_id = str(command.get("handoff_id", ""))
		if handoff_id.is_empty() or _command_handoff_closed(command):
			continue
		if not sides_by_id.has(handoff_id):
			sides_by_id[handoff_id] = {}
		sides_by_id[handoff_id][_handoff_side(command)] = che_id
	var handoff_ids: Array = sides_by_id.keys()
	handoff_ids.sort()
	for handoff_id in handoff_ids:
		var sides: Dictionary = sides_by_id[handoff_id]
		var giver_id = int(sides.get("giver", 0))
		var receiver_id = int(sides.get("receiver", 0))
		if skipped.has(str(handoff_id)):
			continue
		if giver_id > 0 and _no_show_due_for(giver_id):
			_on_wait_due(str(handoff_id), giver_id, skipped)
		elif receiver_id > 0 and _no_show_due_for(receiver_id):
			_on_wait_due(str(handoff_id), receiver_id, skipped)
	# Only a fallback reporter has no_show_reported_at_ms, so a skip never repeats.
	_publish_due_repeat_timeouts()


## D-056: the single decision point for a due switch-on wait. Skip when it
## applies (§2.1); otherwise today's lines exactly (§2.5 fallback, switch on):
## handoff_timed_out, close the hand-off locally, D-059 repeats.
func _on_wait_due(handoff_id: String, waiter_id: int, skipped: Dictionary):
	if _try_apply_wait_skip(handoff_id, waiter_id, false):
		skipped[handoff_id] = true
		return
	_publish_handoff_timeout(waiter_id)
	_mark_handoff_closed(handoff_id)


## D-056: a wait due on the waiter's leg stall clock (switch off, D-060, N14).
## Skip when it applies; otherwise today's stall `failed` (§2.5 fallback,
## switch off: Carrying/ContainerVisitId 0 on the wire, no internal keep).
func _on_stall_wait_due(handoff_id: String, waiter_id: int, skipped: Dictionary):
	if _try_apply_wait_skip(handoff_id, waiter_id, true):
		skipped[handoff_id] = true
		return
	if _active_commands.has(waiter_id):
		_fail_stalled_leg(waiter_id, _active_commands[waiter_id])


## D-056 §2 teleport target (S3, N9, E4). Returns {} (not applicable, §2.5)
## unless all hold: the waiter's hand-off is open; a command holds the
## opposite side of that HandoffId (at most one can, _handoff_side_taken); the
## counterpart names match in both directions, checked with the real pairing
## gate (ignore_phase, E10); and the absent CHE is in the one state the skip
## knows how to finish, with every snap position present:
##   W1 QC giver waiting_for_tt      <- TT driving_to_source (Source lat/lon)
##   W2 TT receiver at the QC lane   <- QC holding (the rest of the cycle)
##   W3 TT giver at the block lane   <- RTG gantry_to_bay, still positioning
##   W4 RTG receiver waiting_for_tt  <- TT giver driving_to_destination
func _skip_target_for(waiter_id: int) -> Dictionary:
	if not _active_commands.has(waiter_id):
		return {}
	var waiter: Dictionary = _active_commands[waiter_id]
	var handoff_id = str(waiter.get("handoff_id", ""))
	if handoff_id.is_empty() or _command_handoff_closed(waiter):
		return {}
	var side = _handoff_side(waiter)
	var absent_id := 0
	for other_key in _active_commands.keys():
		if int(other_key) == waiter_id:
			continue
		var other: Dictionary = _active_commands[other_key]
		if str(other.get("handoff_id", "")) == handoff_id and _handoff_side(other) != side:
			absent_id = int(other_key)
			break
	if absent_id <= 0:
		return {}
	var absent: Dictionary = _active_commands[absent_id]
	if _command_handoff_closed(absent):
		return {}
	var target := {"handoff_id": handoff_id, "waiter_id": waiter_id, "absent_id": absent_id}
	if _is_qc_command(waiter):
		if side != "giver" or str(waiter.get("work_state", "")) != QcDischarge.WAITING_FOR_TT:
			return {}
		if _is_crane_command(absent) or str(absent.get("tt_phase", "")) != TT_DRIVING_TO_SOURCE:
			return {}
		if not absent.has("source_latitude") or not absent.has("source_longitude"):
			return {}
		if _ready_counterpart_for(waiter_id, waiter, true) != absent_id:
			return {}
		target["wait"] = SKIP_WAIT_W1
		target["step"] = SKIPPED_STEP_TT_DRIVE_TO_SOURCE
		target["skipped_command_id"] = str(absent.command_id)
		target["stuck_since_ms"] = int(waiter.get("waiting_since_ms", 0))
		target["absent_type"] = "TT"
		return target
	if _is_rtg_command(waiter):
		if str(waiter.get("work_state", "")) != RtgStack.WAITING_FOR_TT:
			return {}
		if _is_crane_command(absent) or _handoff_side(absent) != "giver":
			return {}
		if str(absent.get("tt_phase", "")) != TT_DRIVING_TO_DESTINATION:
			return {}
		if _ready_tt_for_rtg(waiter_id, waiter, true) != absent_id:
			return {}
		target["wait"] = SKIP_WAIT_W4
		target["step"] = SKIPPED_STEP_TT_DRIVE_TO_DESTINATION
		target["skipped_command_id"] = str(absent.command_id)
		var ready_at = int(waiter.get("ready_to_pick_at_ms", -1))
		target["stuck_since_ms"] = ready_at if ready_at >= 0 else int(waiter.get("waiting_since_ms", 0))
		target["absent_type"] = "TT"
		return target
	# The waiter is a TT at a lane with its wait open.
	if not waiter.has("handoff_wait_since_ms"):
		return {}
	var phase = str(waiter.get("tt_phase", ""))
	if phase == TT_AT_SOURCE_WAITING and side == "receiver":
		if not _is_qc_command(absent) or str(absent.get("work_state", "")) != QcDischarge.HOLDING:
			return {}
		if _ready_counterpart_for(absent_id, absent, true) != waiter_id:
			return {}
		target["wait"] = SKIP_WAIT_W2
		target["step"] = SKIPPED_STEP_QC_CYCLE
		target["absent_type"] = "QC"
	elif phase == TT_AT_DESTINATION_WAITING and side == "giver":
		if not _is_rtg_command(absent) or str(absent.get("work_state", "")) != RtgStack.GANTRY_TO_BAY:
			return {}
		if _clock.now_ms >= int(absent.get("positioned_at_ms", 0)):
			return {}
		if _ready_tt_for_rtg(absent_id, absent, true) != waiter_id:
			return {}
		target["wait"] = SKIP_WAIT_W3
		target["step"] = SKIPPED_STEP_RTG_POSITIONING
		target["absent_type"] = "RTG"
	else:
		return {}
	target["skipped_command_id"] = str(absent.command_id)
	target["stuck_since_ms"] = int(waiter.handoff_wait_since_ms)
	return target


## Command/Result/SkipId = uuid5(Session/Id, HandoffId + ":" + SkippedStep)
## (v0.3 §3.2). SkipWait is not part of it (E6). Pure, so every result of one
## skip, and a rerun after a restart, gets the same id. The session id is the
## uuid namespace; OES session ids are uuids (E11, see is_uuid_text).
static func skip_id_for(session_id: String, handoff_id: String, skipped_step: String) -> String:
	return SimRandom.uuid5(session_id, "%s:%s" % [handoff_id, skipped_step])


## E11: a canonical 8-4-4-4-12 hex uuid. SkipId hex-decodes Session/Id as its
## uuid5 namespace, so a skip is not applied in a session whose id is not one
## (today's outputs stand instead of a meaningless SkipId).
static func is_uuid_text(text: String) -> bool:
	var parts = text.split("-")
	if parts.size() != 5 or text.length() != 36:
		return false
	for i in range(5):
		if parts[i].length() != [8, 4, 4, 4, 12][i]:
			return false
	for c in text.replace("-", ""):
		if not c in "0123456789abcdefABCDEF":
			return false
	return true


## D-056 §2.4 SkipDetail (E8). Switch on: "no <ABSENT_TYPE> within <N> s" with
## N the no-show time-out that fired. Switch off: the same shape with N =
## LegStallTimeoutS (the waiter's stall clock fired).
func _wait_skip_detail(target: Dictionary, waiter: Dictionary, switch_off: bool) -> String:
	var n_s = _leg_stall_timeout_s if switch_off else int(_no_show_period_ms(waiter) / 1000)
	return "no %s within %d s" % [str(target.absent_type), n_s]


## D-056 GD-1: applies a W1 to W4 skip in this tick, or returns false (not
## applicable; the caller keeps today's outputs). The skip is the existing
## hand-off run early: the absent CHE arrives (W1/W4 snap, no
## waiting_for_handoff, E7) or finishes its timer (W2 QC cycle, W3 RTG
## positioning), then the real _step_qc / _step_rtg pairing produces the
## real result order (§2.1). No RNG draw. One exit path between begin and end.
func _try_apply_wait_skip(handoff_id: String, waiter_id: int, switch_off: bool) -> bool:
	var target := _skip_target_for(waiter_id)
	if target.is_empty() or str(target.handoff_id) != handoff_id:
		return false
	if not is_uuid_text(_session_id):
		push_warning("D-056: Session/Id %s is not a uuid; no skip (E11), today's outputs instead" % _session_id)
		return false
	var waiter: Dictionary = _active_commands[waiter_id]
	var absent_id = int(target.absent_id)
	var wait = str(target.wait)
	var step = str(target.step)
	_begin_skip_batch({
		"skip_id": skip_id_for(_session_id, handoff_id, step),
		"wait": wait,
		"step": step,
		"detail": _wait_skip_detail(target, waiter, switch_off),
		"skipped_command_id": str(target.skipped_command_id),
		"stuck_since_ms": int(target.stuck_since_ms),
		"handoff_id": handoff_id,
	})
	var giver_id := 0
	if wait == SKIP_WAIT_W1:
		_snap_tt_to_source(absent_id)
		_active_commands[waiter_id]["skip_force_deposit"] = true
		_step_qc(waiter_id, _ches[waiter_id], _active_commands[waiter_id])
		giver_id = waiter_id
	elif wait == SKIP_WAIT_W2:
		_active_commands[absent_id]["skip_force_deposit"] = true
		_active_commands[absent_id]["wait_until_ms"] = _clock.now_ms
		_step_qc(absent_id, _ches[absent_id], _active_commands[absent_id])
		giver_id = absent_id
	elif wait == SKIP_WAIT_W3:
		_end_rtg_positioning_for_skip(_active_commands[absent_id])
		_step_rtg(absent_id, _ches[absent_id], _active_commands[absent_id])
		giver_id = waiter_id
	elif wait == SKIP_WAIT_W4:
		_snap_tt_to_destination(absent_id)
		_step_rtg(waiter_id, _ches[waiter_id], _active_commands[waiter_id])
		giver_id = absent_id
	_skips_applied += 1
	_end_skip_batch()
	if _active_commands.has(giver_id):
		# Unreachable while _skip_target_for shares the pairing gates (E10).
		push_error("D-056 skip %s on HandoffId %s did not finish the giver leg (CHE %s)" % [wait, handoff_id, giver_id])
	print("HEADLESS skipped %s (%s) on HandoffId %s: waiter CHE %s, absent CHE %s" % [step, wait, handoff_id, waiter_id, absent_id])
	return true


## W1 and the GD-2 tt_drive_to_source stall: the TT is at the QC lane now. Same state
## change as a normal arrival (HS _step_command), but arrived_at_source is not
## followed by waiting_for_handoff (E7): the hand-off completes in this tick.
func _snap_tt_to_source(tt_id: int):
	var che: Dictionary = _ches[tt_id]
	var command: Dictionary = _active_commands[tt_id]
	if _road_following and command.get("road") is Dictionary:
		_prepare_road_snap(tt_id, che, command, "source")
	che["latitude"] = float(command.source_latitude)
	che["longitude"] = float(command.source_longitude)
	che["speed_mps"] = 0.0
	_ches[tt_id] = che
	if _road_following and command.get("road") is Dictionary:
		_road_traffic.on_snap(tt_id, _road_graph, _ches)
	command["tt_phase"] = TT_AT_SOURCE_WAITING
	_start_tt_wait_period(command)
	_active_commands[tt_id] = command
	_mark_checkpoint_dirty()
	_publish_command_result(tt_id, str(command.command_id), "arrived_at_source", 0, "", "", command)
	_publish_equipment_state(che, true)


## W4 and the GD-2 tt_drive_to_destination stall: the TT is at the block lane now.
## No waiting_for_handoff after the synthetic arrival (E7).
func _snap_tt_to_destination(tt_id: int):
	var che: Dictionary = _ches[tt_id]
	var command: Dictionary = _active_commands[tt_id]
	if _road_following and command.get("road") is Dictionary:
		_prepare_road_snap(tt_id, che, command, "destination")
	che["latitude"] = float(command.destination_latitude)
	che["longitude"] = float(command.destination_longitude)
	che["speed_mps"] = 0.0
	_ches[tt_id] = che
	if _road_following and command.get("road") is Dictionary:
		_road_traffic.on_snap(tt_id, _road_graph, _ches)
	command["tt_phase"] = TT_AT_DESTINATION_WAITING
	if _handoff_side(command) == "giver":
		_start_tt_wait_period(command)
	_active_commands[tt_id] = command
	_mark_checkpoint_dirty()
	_publish_command_result(tt_id, str(command.command_id), "arrived_at_destination", 0, "", "", command)
	_publish_equipment_state(che, true)


func _begin_skip_batch(context: Dictionary):
	_skip_batch = context
	_checkpoint_batch_depth += 1


## Closes the batch: write #1 holds the CHEs, every result and the event seq;
## the results go on the wire only after it (no result is sent before the
## checkpoint that contains it), then the deferred CHE states, sorted.
func _end_skip_batch():
	_skip_batch = {}
	_checkpoint_batch_depth -= 1
	# Redundant with the depth guards in _save_runtime_state and _flush_result_outbox; kept as defence in depth so a nested close never flushes or publishes.
	if _checkpoint_batch_depth > 0:
		return
	_flush_checkpoint()
	_flush_result_outbox()
	var che_ids: Array = []
	for che_id in _batch_equipment:
		if not che_ids.has(che_id):
			che_ids.append(che_id)
	che_ids.sort()
	_batch_equipment.clear()
	for che_id in che_ids:
		if _ches.has(che_id):
			_publish_equipment_state(_ches[che_id], true)


## D-056 §3.2 result metrics (N10 types), on every result inside a skip batch
## and on no other result.
func _skip_result_metrics() -> Array:
	if _skip_batch.is_empty():
		return []
	return [
		{"name": "Command/Result/Synthetic", "type": "Boolean", "value": true},
		{"name": "Command/Result/SkipReason", "type": "String", "value": SKIP_REASON},
		{"name": "Command/Result/SkipDetail", "type": "String", "value": str(_skip_batch.detail)},
		{"name": "Command/Result/SkipWait", "type": "String", "value": str(_skip_batch.wait)},
		{"name": "Command/Result/SkippedStep", "type": "String", "value": str(_skip_batch.step)},
		{"name": "Command/Result/SkipId", "type": "String", "value": str(_skip_batch.skip_id)},
		{"name": "Command/Result/SkippedCommandId", "type": "String", "value": str(_skip_batch.skipped_command_id)},
		{"name": "Command/Result/StuckSinceMs", "type": "Int64", "value": int(_skip_batch.stuck_since_ms)},
	]


## D-059: "Report again every 5 minutes while it keeps waiting." The CHE that
## reported handoff_timed_out reports it again each time its own time-out
## period (the same N as the first report, default 300 s) has passed since its
## last report, as long as it is still in the same wait for that HandoffId and
## OES has not cancelled the leg. The hand-off stays closed locally (a late
## counterpart still gets no transfer). Gated by the D-053 switch. Every report
## has its own Command/Result/Id; OES treats a repeat on an `exception`
## hand-off as an INFORMATIONAL no-op, and raises the exception if the first
## report never arrived (the hand-off is still `pending`).
func _publish_due_repeat_timeouts():
	if not _no_show_timeout_enabled:
		return
	var che_ids: Array = _active_commands.keys()
	che_ids.sort()
	for che_key in che_ids:
		var che_id = int(che_key)
		var command: Dictionary = _active_commands[che_key]
		if not command.has("no_show_reported_at_ms"):
			continue
		var period_ms = int(command.get("no_show_repeat_ms", 0))
		if period_ms <= 0 or _clock.now_ms - int(command.no_show_reported_at_ms) < period_ms:
			continue
		if not _still_waiting_after_no_show(command):
			continue
		_publish_handoff_timeout(che_id)


## True while the reporter of a no-show is still in the wait it reported.
func _still_waiting_after_no_show(command: Dictionary) -> bool:
	var handoff_id = str(command.get("handoff_id", ""))
	if handoff_id.is_empty() or str(command.get("handoff_timed_out_id", "")) != handoff_id:
		return false
	if _is_crane_command(command):
		return str(command.get("work_state", "")) == QcDischarge.WAITING_FOR_TT
	return str(command.get("tt_phase", "")) == str(command.get("no_show_phase", ""))


## The no-show period (ms) of the waiter `command` (QC/RTG: TtNoShowTimeoutS;
## TT: QcNoShowTimeoutS at the QC lane, RtgNoShowTimeoutS at the block lane).
func _no_show_period_ms(command: Dictionary) -> int:
	if _is_crane_command(command):
		return int(command.get("tt_no_show_timeout_ms", _tt_no_show_timeout_s * 1000))
	return _tt_no_show_timeout_s_for(command) * 1000


func _command_handoff_closed(command: Dictionary) -> bool:
	var handoff_id = str(command.get("handoff_id", ""))
	return bool(command.get("handoff_timed_out", false)) or (
		not handoff_id.is_empty() and str(command.get("handoff_timed_out_id", "")) == handoff_id
	)


func _mark_handoff_closed(handoff_id: String):
	if handoff_id.is_empty():
		return
	for che_key in _active_commands.keys():
		var command: Dictionary = _active_commands[che_key]
		if str(command.get("handoff_id", "")) != handoff_id:
			continue
		command["handoff_timed_out_id"] = handoff_id
		if _is_crane_command(command):
			command["handoff_timed_out"] = true
		_active_commands[che_key] = command
	_mark_checkpoint_dirty()


## The single no-show gate for W1 to W4 (the crane state machines run with
## emit_no_show = false, so every handoff_timed_out goes through here).
## D-053: with Sim/Timing/NoShowTimeoutEnabled false nothing is ever due.
func _no_show_due_for(che_id: int) -> bool:
	if not _no_show_timeout_enabled:
		return false
	if not _active_commands.has(che_id):
		return false
	var command: Dictionary = _active_commands[che_id]
	if _command_handoff_closed(command):
		return false
	if _is_qc_command(command):
		return QcDischarge.no_show_due(command, _clock.now_ms)
	if _is_rtg_command(command):
		return RtgStack.no_show_due(command, _clock.now_ms)
	return _tt_no_show_due(command)


## D-053: a TT waiting period (W2 at the QC lane with H1, W3 at the block lane
## with H2) starts its own no-show clock from now. Clocks are never cumulative
## per leg or per CHE; the QC (W1) and RTG (W4) do the same in their state
## machines (waiting_since_ms on entering waiting_for_tt).
func _start_tt_wait_period(command: Dictionary):
	command["handoff_wait_since_ms"] = _clock.now_ms


## TCL-034, D-027 "same logic" on the TT side: W2 (TT at the QC lane waits for
## its QC with H1, Sim/Timing/QcNoShowTimeoutS) and W3 (TT at the block lane
## waits for its RTG with H2, Sim/Timing/RtgNoShowTimeoutS).
func _tt_no_show_due(command: Dictionary) -> bool:
	var handoff_id = str(command.get("handoff_id", ""))
	if handoff_id.is_empty() or _command_handoff_closed(command):
		return false
	if not command.has("handoff_wait_since_ms"):
		return false
	var timeout_s := _tt_no_show_timeout_s_for(command)
	if timeout_s <= 0:
		return false
	return _clock.now_ms - int(command.handoff_wait_since_ms) >= timeout_s * 1000


func _tt_no_show_timeout_s_for(command: Dictionary) -> int:
	var phase = str(command.get("tt_phase", ""))
	var side = _handoff_side(command)
	if phase == TT_AT_SOURCE_WAITING and side == "receiver":
		return _qc_no_show_timeout_s
	if phase == TT_AT_DESTINATION_WAITING and side == "giver":
		return _rtg_no_show_timeout_s
	return 0


func _publish_handoff_timeout(che_id: int):
	if not _active_commands.has(che_id):
		return
	var command: Dictionary = _active_commands[che_id]
	var handoff_id = str(command.get("handoff_id", ""))
	# D-059: remember when and in which wait this CHE reported, for repeats.
	command["no_show_reported_at_ms"] = _clock.now_ms
	command["no_show_report_count"] = int(command.get("no_show_report_count", 0)) + 1
	if not command.has("no_show_repeat_ms"):
		command["no_show_repeat_ms"] = _no_show_period_ms(command)
		command["no_show_phase"] = str(command.get("tt_phase", ""))
	if _is_crane_command(command):
		command["handoff_timed_out"] = true
		command["handoff_timed_out_id"] = handoff_id
		_active_commands[che_id] = command
		_mark_checkpoint_dirty()
		_publish_events(che_id, command, [{"event": "handoff_timed_out"}])
		_publish_equipment_state(_ches[che_id], true)
		return
	# As for the QC (D-013): handoff_timed_out (again every period, D-059), the TT keeps its state
	# (and the box at H2), the HandoffId no longer pairs, and the TT waits for
	# OES to cancel. The waiter reports; OES accepting a TT-side report is BE
	# work (TCL-011 §6.3). BE confirmed: H1 reports on the leg command id
	# (receiver); H2 on the assign_handoff id (giver), like the H2
	# handoff_completed.
	var side = _handoff_side(command)
	command["handoff_timed_out_id"] = handoff_id
	_active_commands[che_id] = command
	_mark_checkpoint_dirty()
	var report = command.duplicate()
	if side == "giver" and not str(command.get("assign_command_id", "")).is_empty():
		report["command_id"] = str(command.assign_command_id)
	var counterpart_id = int(command.get("counterpart_che_id", 0))
	_publish_events(che_id, report, [
		{"event": "handoff_timed_out", "counterpart_che_id": counterpart_id, "handoff_role": side},
	])
	print("HEADLESS TT %s timed out waiting %s s at %s for HandoffId %s" % [
		che_id, _tt_no_show_timeout_s_for(command), str(command.get("tt_phase", "")), handoff_id
	])


## True when a result for this command id moves the CHE's active leg on (its
## own id, or the assign_handoff id the TT reports H2 on).
func _is_active_leg_result(che_id: int, command_id: String) -> bool:
	if not _active_commands.has(che_id):
		return false
	var command: Dictionary = _active_commands[che_id]
	return command_id == str(command.get("command_id", "")) or command_id == str(command.get("assign_command_id", ""))


## The state the stall clock looks at: the TT phase, else the crane work state.
## A TT leg without a phase (legacy straight move) is driving.
func _stall_state(command: Dictionary) -> String:
	if _is_crane_command(command):
		return str(command.get("work_state", ""))
	return str(command.get("tt_phase", ""))


func _stall_clock_paused(command: Dictionary) -> bool:
	if not _no_show_timeout_enabled and _in_open_handoff_wait(command):
		# D-060: with the no-show switch off the leg stall clock is the backstop
		# and keeps running in hand-off waits (W1 to W4), so a wait that never
		# ends still ends the job after LegStallTimeoutS (default 600 s).
		return false
	return STALL_PAUSED_STATES.has(_stall_state(command))


## D-060: the leg waits at a hand-off that is still open (W1/W4: crane in
## waiting_for_tt; W2/W3: TT at the lane with its H1/H2 wait started). Waits on
## OES (manual-dispatch gap, finished legs, after a close) do not count.
func _in_open_handoff_wait(command: Dictionary) -> bool:
	if str(command.get("handoff_id", "")).is_empty() or _command_handoff_closed(command):
		return false
	if _is_crane_command(command):
		return str(command.get("work_state", "")) == QcDischarge.WAITING_FOR_TT
	return command.has("handoff_wait_since_ms") and _tt_no_show_timeout_s_for(command) > 0


## TCL-011 §8(d), rev 2 (B1): per-leg stall clock on sim time. It measures
## unexplained silence only: it advances only while the leg is in a motion or
## work state, is paused in STALL_PAUSED_STATES, and restarts on every progress
## result. A leg fires only in the tick in which it was counted (E9).
## D-056 (v0.3 §2 precedence, GD S2/N14) splits today's single loop:
## - Pass 0 counts every clock exactly as before.
## - Pass 1 (switch off only, D-060): open hand-off waits whose leg clock
##   reached LegStallTimeoutS, by sorted HandoffId, giver first. The wait is
##   skipped when the skip applies, else the waiter's leg gets today's `failed`.
## - Pass 2: motion and work stalls, by sorted CHE id, skipping a HandoffId
##   that already had a skip this tick. D-056 GD-2 (v0.3 §2.2): the stall is
##   skipped (_try_apply_stall_skip, SkipWait STALL) when it applies; only
##   when it does not (§2.5) does today's _fail_stalled_leg run (`failed` /
##   SIMULATOR_FAILURE "no progress on <CHE> within N s", CHE idle, box
##   cleared). GD N4: a stall skip that moves the counterpart publishes on the
##   counterpart's live leg (or assign) id, which resets its clock, and marks
##   the HandoffId skipped, so the counterpart cannot also fire in this pass.
func _check_leg_stalls(step_ms: int, skipped := {}):
	var stall_ms = _leg_stall_timeout_s * 1000
	var counted := {}
	for che_key in _active_commands.keys():
		var command: Dictionary = _active_commands[che_key]
		if not command.has("stall_running_ms"):
			command["stall_running_ms"] = 0
			command["stall_progress_at_ms"] = _clock.now_ms
			continue
		if _stall_clock_paused(command) or int(command.get("stall_progress_at_ms", -1)) == _clock.now_ms:
			continue
		command["stall_running_ms"] = int(command.stall_running_ms) + step_ms
		counted[che_key] = true
	if not _no_show_timeout_enabled:
		var due := {}
		for che_key in counted:
			if not _active_commands.has(che_key):
				continue
			var command: Dictionary = _active_commands[che_key]
			if int(command.stall_running_ms) < stall_ms or not _in_open_handoff_wait(command):
				continue
			var handoff_id = str(command.handoff_id)
			if not due.has(handoff_id):
				due[handoff_id] = {}
			due[handoff_id][_handoff_side(command)] = int(che_key)
		var handoff_ids: Array = due.keys()
		handoff_ids.sort()
		for handoff_id in handoff_ids:
			if skipped.has(handoff_id):
				continue
			var sides: Dictionary = due[handoff_id]
			var waiter_id = int(sides.get("giver", 0))
			if waiter_id <= 0 or not _active_commands.has(waiter_id):
				waiter_id = int(sides.get("receiver", 0))
			if waiter_id > 0 and _active_commands.has(waiter_id):
				_on_stall_wait_due(str(handoff_id), waiter_id, skipped)
	var che_ids: Array = _active_commands.keys()
	che_ids.sort()
	for che_key in che_ids:
		# E1: an earlier pass can have finished (erased) another CHE's leg.
		if not _active_commands.has(che_key) or not counted.has(che_key):
			continue
		var command: Dictionary = _active_commands[che_key]
		var handoff_id = str(command.get("handoff_id", ""))
		if not handoff_id.is_empty() and skipped.has(handoff_id):
			continue
		# Re-checked here as today's single loop did at this leg's turn: a
		# hand-off closed earlier in this tick pauses a waiting counterpart.
		if _stall_clock_paused(command) or int(command.stall_running_ms) < stall_ms:
			continue
		if _try_apply_stall_skip(int(che_key), skipped):
			continue
		_fail_stalled_leg(int(che_key), command)


## D-056 GD-2 (v0.3 §2.2): the one motion/work phase a stalled leg is in, as
## its SkippedStep, or "" when the stall is not one of the five phases (for
## example a legacy straight TT move without a hand-off phase):
##   TT driving_to_source (Source lat/lon present)  -> tt_drive_to_source
##   QC holding (the discharge cycle)               -> qc_cycle
##   RTG gantry_to_bay, still positioning           -> rtg_positioning
##   TT driving_to_destination (loaded)             -> tt_drive_to_destination
##   RTG holding (post-pick cycle, then set-down)   -> rtg_drop
func _stall_skipped_step(command: Dictionary) -> String:
	if _is_qc_command(command):
		return SKIPPED_STEP_QC_CYCLE if str(command.get("work_state", "")) == QcDischarge.HOLDING else ""
	if _is_rtg_command(command):
		var work_state = str(command.get("work_state", ""))
		if work_state == RtgStack.GANTRY_TO_BAY and _clock.now_ms < int(command.get("positioned_at_ms", 0)):
			return SKIPPED_STEP_RTG_POSITIONING
		if work_state == RtgStack.HOLDING or work_state == RtgStack.DEPOSITING_TO_STACK:
			return SKIPPED_STEP_RTG_DROP
		return ""
	var phase = str(command.get("tt_phase", ""))
	if phase == TT_DRIVING_TO_SOURCE and command.has("source_latitude") and command.has("source_longitude"):
		return SKIPPED_STEP_TT_DRIVE_TO_SOURCE
	if phase == TT_DRIVING_TO_DESTINATION:
		return SKIPPED_STEP_TT_DRIVE_TO_DESTINATION
	return ""


## D-056 GD-2 counterpart guard (GD N4 / §2 target rule). Returns the CHE id
## holding the opposite side of the stalled leg's HandoffId (0 when none
## does), or -1 when that counterpart is not in a valid state for the skip:
## its hand-off is closed, or a counterpart name does not match in either
## direction (checked with the real pairing gates, ignore_phase, E10).
func _stall_counterpart(che_id: int, command: Dictionary) -> int:
	var handoff_id = str(command.get("handoff_id", ""))
	var side = _handoff_side(command)
	var other_id := 0
	var ids: Array = _active_commands.keys()
	ids.sort()
	for other_key in ids:
		if int(other_key) == che_id:
			continue
		var candidate: Dictionary = _active_commands[other_key]
		if str(candidate.get("handoff_id", "")) == handoff_id and _handoff_side(candidate) != side:
			other_id = int(other_key)
			break
	if other_id <= 0:
		return 0
	var other: Dictionary = _active_commands[other_id]
	if _command_handoff_closed(other):
		return -1
	var qc_id := 0
	var rtg_id := 0
	if _is_qc_command(command):
		qc_id = che_id
	elif _is_qc_command(other):
		qc_id = other_id
	elif _is_rtg_command(command):
		rtg_id = che_id
	elif _is_rtg_command(other):
		rtg_id = other_id
	if qc_id > 0:
		var tt_id = other_id if qc_id == che_id else che_id
		return other_id if _ready_counterpart_for(qc_id, _active_commands[qc_id], true) == tt_id else -1
	if rtg_id > 0:
		var giver_id = other_id if rtg_id == che_id else che_id
		return other_id if _ready_tt_for_rtg(rtg_id, _active_commands[rtg_id], true) == giver_id else -1
	return -1


## D-056 GD-2 (v0.3 §2.2, §2.4, §2.6): applies a motion/work stall skip in
## this tick, or returns false (not applicable, §2.5: the caller keeps
## today's `failed`). Applies when the leg is in one of the five phases, its
## hand-off is open, the counterpart guard passes and the session id is a
## uuid (E11). The stuck machine finishes its step and keeps the box:
##   tt_drive_to_source      snap to the QC lane, arrived_at_source (no
##                           waiting_for_handoff, E7); a QC already in W1 hands
##                           over now, else W2 opens.
##   qc_cycle                the cycle ends: the normal hand-off to a TT at the
##                           lane, else W1 opens.
##   rtg_positioning         positioning ends: the pick from a TT at the lane,
##                           else W4 opens at ready-to-pick.
##   tt_drive_to_destination snap to the block lane, arrived_at_destination (no
##                           waiting_for_handoff); an RTG already in W4 picks
##                           now, else W3 opens; before the H2 assign the TT
##                           stays in the manual-dispatch gap (paused, raises
##                           nothing).
##   rtg_drop                container_dropped into the planned slot and
##                           completed; the RTG is in service.
## Every result carries the skip metrics (SkipWait STALL, the stuck leg's id,
## StuckSinceMs = its last progress) in one checkpoint. No RNG draw.
func _try_apply_stall_skip(che_id: int, skipped: Dictionary) -> bool:
	if not _active_commands.has(che_id):
		return false
	var command: Dictionary = _active_commands[che_id]
	var handoff_id = str(command.get("handoff_id", ""))
	if handoff_id.is_empty() or _command_handoff_closed(command) or skipped.has(handoff_id):
		return false
	var step := _stall_skipped_step(command)
	if step.is_empty():
		return false
	var counterpart_id := _stall_counterpart(che_id, command)
	if _is_qc_command(command) and bool(command.get("deposited", false)):
		# Final clear: the container is already on the TT; only finish the clear.
		counterpart_id = 0
	if counterpart_id < 0:
		return false
	if not is_uuid_text(_session_id):
		push_warning("D-056: Session/Id %s is not a uuid; no stall skip (E11), today's failed instead" % _session_id)
		return false
	var che: Dictionary = _ches[che_id]
	_begin_skip_batch({
		"skip_id": skip_id_for(_session_id, handoff_id, step),
		"wait": SKIP_WAIT_STALL,
		"step": step,
		"detail": "no progress on %s within %s s" % [str(che.get("name", che_id)), _leg_stall_timeout_s],
		"skipped_command_id": str(command.command_id),
		"stuck_since_ms": int(command.get("stall_progress_at_ms", _clock.now_ms)),
		"handoff_id": handoff_id,
	})
	if step == SKIPPED_STEP_TT_DRIVE_TO_SOURCE:
		_snap_tt_to_source(che_id)
		if counterpart_id > 0 and _work_state_of(counterpart_id) == QcDischarge.WAITING_FOR_TT:
			_active_commands[counterpart_id]["skip_force_deposit"] = true
			_step_qc(counterpart_id, _ches[counterpart_id], _active_commands[counterpart_id])
	elif step == SKIPPED_STEP_QC_CYCLE:
		command["skip_force_deposit"] = true
		command["wait_until_ms"] = _clock.now_ms
		_step_qc(che_id, che, command)
	elif step == SKIPPED_STEP_RTG_POSITIONING:
		_end_rtg_positioning_for_skip(command)
		_step_rtg(che_id, che, command)
	elif step == SKIPPED_STEP_TT_DRIVE_TO_DESTINATION:
		_snap_tt_to_destination(che_id)
		if counterpart_id > 0 and _work_state_of(counterpart_id) == RtgStack.WAITING_FOR_TT:
			_step_rtg(counterpart_id, _ches[counterpart_id], _active_commands[counterpart_id])
	elif step == SKIPPED_STEP_RTG_DROP:
		command["was_skipped"] = true
		command["skip_force_deposit"] = true
		command["wait_until_ms"] = _clock.now_ms
		_step_rtg(che_id, che, command)
	_skips_applied += 1
	_end_skip_batch()
	skipped[handoff_id] = true
	print("HEADLESS skipped %s (STALL) on HandoffId %s: CHE %s, counterpart %s" % [step, handoff_id, che_id, counterpart_id])
	return true


func _work_state_of(che_id: int) -> String:
	if not _active_commands.has(che_id):
		return ""
	return str(_active_commands[che_id].get("work_state", ""))


## Today's stall outcome, unchanged on the wire (moved verbatim from the
## single-loop _check_leg_stalls): `failed` ends the leg for OES (terminal
## like completed / cancelled), so the CHE goes idle here too and the flow
## continues (D-017). D-056: only the §2.5 fallback now: a switch-off wait
## whose skip does not apply (Pass 1), and a motion/work stall whose skip does
## not apply (Pass 2, GD-2). OT-4: Carrying/ContainerVisitId 0, no internal keep.
func _end_rtg_positioning_for_skip(command: Dictionary):
	command["was_skipped"] = true
	command["gantry_end_ms"] = _clock.now_ms
	command["positioned_at_ms"] = _clock.now_ms
	command["empty_return_ms"] = 0
	var sp: Dictionary = command.get("spreader", {})
	if bool(sp.get("empty_return_only", false)):
		command["spreader"] = {}


func _fail_stalled_leg(che_id: int, command: Dictionary):
	var che: Dictionary = _ches[che_id]
	var che_name = str(che.get("name", che_id))
	var handoff_id = str(command.get("handoff_id", ""))
	if _is_rtg_command(command):
		_restore_rtg_prev_bay(che, command)
		che["spreader_offset_m"] = 0.0
		che["spreader_offset_known"] = true
	_mark_che_idle(che)
	_ches[che_id] = che
	_active_commands.erase(che_id)
	# One outcome per HandoffId: a stall must close the hand-off so the
	# counterpart's no-show clock cannot later publish handoff_timed_out
	# (and, with no reporter, nothing repeats under D-059).
	if not handoff_id.is_empty():
		_mark_handoff_closed(handoff_id)
	_mark_checkpoint_dirty()
	var context = command.duplicate()
	context["detail"] = "no progress on %s within %s s" % [che_name, _leg_stall_timeout_s]
	context["work_state"] = "idle"
	context["load_container_visit_id"] = 0
	_publish_command_result(che_id, str(command.command_id), "failed", 0, REASON_SIMULATOR_FAILURE, "", context)
	_publish_equipment_state(che, true)
	print("HEADLESS leg %s on CHE %s stalled (%s s)" % [command.command_id, che_id, _leg_stall_timeout_s])


## #192 m-1 Option A (Yael, Board 7, 25 Dec 2026): when a new QC command is
## accepted while the QC's post-release hoist_up_clear is still running, the new
## command's spreader starts from the clear's current height and trolley offset.
func _resume_spreader_from_clear(command: Dictionary, pending_return: Dictionary, lift_empty_m_per_min: float):
	var pos = _pending_clear_position(pending_return)
	if pos.is_empty():
		return
	var sp: Dictionary = command.get("spreader", {})
	command["spreader"] = SpreaderModel.resume_from_post_release(
		sp, float(pos.hoist_height_m), float(pos.trolley_offset_m), _clock.now_ms, lift_empty_m_per_min
	)


## Same for an RTG: the resumed spreader state is carried on the command from
## acceptance (gantry_to_bay) and keeps clearing / returning to the truck lane
## until the TT hand-off starts the pick. Returns true when a resume was set up.
func _resume_rtg_from_clear(command: Dictionary, pending_return: Dictionary, lift_empty_m_per_min: float) -> bool:
	var pos = _pending_clear_position(pending_return)
	if pos.is_empty():
		return false
	var fresh = SpreaderModel.new_rtg_state(
		str(command.get("spreader_profile", SpreaderModel.PROFILE_REALISTIC)),
		_clock.now_ms,
		str(command.get("slot_position_code", "")),
		lift_empty_m_per_min,
		float(command.get("spreader_lift_laden_m_per_min", 0.0)),
		int(command.get("block_max_tier", SpreaderModel.RTG_MAX_BLOCK_TIERS))
	)
	var resumed = SpreaderModel.resume_from_post_release(
		fresh, float(pos.hoist_height_m), float(pos.trolley_offset_m), _clock.now_ms, lift_empty_m_per_min
	)
	if not bool(resumed.get("resume_clear", false)):
		return false
	command["spreader"] = resumed
	command["empty_return_ms"] = 0
	command["positioned_at_ms"] = int(command.get("gantry_end_ms", _clock.now_ms))
	return true


func _pending_clear_position(pending_return: Dictionary) -> Dictionary:
	if pending_return.is_empty():
		return {}
	var pos = SpreaderModel.post_release_position(pending_return, _clock.now_ms)
	if pos.is_empty() or not bool(pos.get("active", false)):
		return {}
	return pos


## #192 m-1 Option A: before the TT hand-off, a resumed RTG spreader keeps
## clearing and returning to the truck lane. While it is still below this
## move's h_clear the gantry positioning clock is held (the RTG does not gantry
## out of the bay with the spreader under the stack clearance height).
## Returns true when this step held the gantry positioning clock (#200 n-1:
## the decision is taken on the pre-step height and reused for telemetry).
func _step_rtg_resume_before_pick(command: Dictionary, step_s: float) -> bool:
	var sp: Dictionary = command.get("spreader", {})
	if sp.is_empty() or not bool(sp.get("resume_clear", false)):
		return false
	var ws = str(command.get("work_state", ""))
	if ws != RtgStack.GANTRY_TO_BAY and ws != RtgStack.WAITING_FOR_TT:
		return false
	var step_ms = int(round(step_s * 1000.0))
	var held = (
		ws == RtgStack.GANTRY_TO_BAY
		and SpreaderModel.resume_in_progress(sp)
		and float(sp.get("hoist_height_m", 0.0)) < float(sp.get("h_clear", SpreaderModel.RTG_CLEAR_HEIGHT_M)) - 0.001
	)
	if held:
		command["positioned_at_ms"] = int(command.get("positioned_at_ms", 0)) + step_ms
		if command.has("gantry_end_ms"):
			command["gantry_end_ms"] = int(command.get("gantry_end_ms", 0)) + step_ms
	if str(sp.get("resume_stage", "")) != SpreaderModel.RESUME_HOLD:
		SpreaderModel.step(sp, _clock.now_ms, true)
		command["spreader"] = sp
	return held


## D-139 §5: after a normal QC/RTG release the finished command hands its
## post-release hoist_up_clear state to the idle crane (stored on the CHE, so it
## survives checkpoint save/restore). Skips and cancels leave it empty.
func _begin_spreader_return(che: Dictionary, command: Dictionary):
	var ret = command.get("post_release_spreader", {})
	if ret is Dictionary and not ret.is_empty() and bool(che.get("powered_on", false)):
		che["spreader_return"] = ret
		SpreaderModel.apply_state_to_che(che, ret)


## Advances an idle crane's post-release hoist_up_clear. Phase edges publish
## immediately; the crane is parked (idle, h_top) when the clear ends.
func _step_spreader_return(che_id: int, che: Dictionary, step_s: float):
	var ret = che.get("spreader_return", {})
	if not ret is Dictionary or ret.is_empty() or not bool(che.get("powered_on", false)):
		che.erase("spreader_return")
		if SpreaderModel.is_crane_type(str(che.get("equipment_type_code", ""))):
			SpreaderModel.reset_che_to_parked(che)
		_ches[che_id] = che
		_mark_checkpoint_dirty()
		_publish_equipment_state(che, true)
		return
	SpreaderModel.step(ret, _clock.now_ms, true)
	var changed = SpreaderModel.apply_state_to_che(che, ret)
	_consume_crane_resources(
		che, str(ret.get("phase", SpreaderModel.PHASE_IDLE)), false, false, step_s
	)
	if str(ret.get("phase", SpreaderModel.PHASE_IDLE)) == SpreaderModel.PHASE_IDLE:
		che.erase("spreader_return")
		# Parked at the finished move's travel height (idle phase).
		SpreaderModel.apply_state_to_che(che, ret)
		changed = true
	if che.has("spreader_return"):
		che["spreader_return"] = ret
	_ches[che_id] = che
	if changed:
		# Phase edges only, like the in-command spreader updates; positions in
		# between ride the periodic checkpoint and publish cadence.
		_mark_checkpoint_dirty()
		_publish_equipment_state(che, true)
	else:
		_publish_when_due(che)


func _mark_che_idle(che: Dictionary, trolley_offset_m: float = 0.0, park_height: float = -1.0):
	che["working"] = false
	che["is_dispatched"] = false
	che["is_available"] = bool(che.get("powered_on", false)) and not bool(che.get("is_in_maintenance", false))
	che["speed_mps"] = 0.0
	che["fuel_consumption_rate_lph"] = SpreaderModel.fuel_rate_lph(che, false)
	if SpreaderModel.is_crane_type(str(che.get("equipment_type_code", ""))):
		SpreaderModel.reset_che_to_parked(che, trolley_offset_m, park_height)
		che["energy_power_kw"] = SpreaderModel.energy_power_kw(che, SpreaderModel.PHASE_IDLE, false)


func _complete_command(che_id: int, che: Dictionary, command: Dictionary):
	che["latitude"] = float(command.destination_latitude)
	che["longitude"] = float(command.destination_longitude)
	var is_reposition = str(command.get("command_type", "")) == RouteContract.COMMAND_REPOSITION_TT
	if command.get("road") is Dictionary:
		var road_end: Dictionary = command.road
		is_reposition = is_reposition or bool(road_end.get("reposition", false))
		var follower_data = road_end.get("follower", {})
		var end_points = follower_data.get("points", []) if follower_data is Dictionary else []
		if end_points is Array and not end_points.is_empty():
			var end_point: Array = end_points[end_points.size() - 1]
			che["latitude"] = float(end_point[0])
			che["longitude"] = float(end_point[1])
	_mark_che_idle(che)
	_ches[che_id] = che
	_active_commands.erase(che_id)
	_mark_checkpoint_dirty()
	var command_id = str(command.command_id)
	var destination_position_id = int(command.destination_inventory_position_id)
	if destination_position_id > 0 and not is_reposition:
		_publish_command_result(che_id, command_id, "container_dropped", destination_position_id, "", "", command)
	_publish_command_result(che_id, command_id, "completed", destination_position_id, "", "", command)
	_publish_equipment_state(che, true)
	print("HEADLESS completed command %s for CHE %s" % [command_id, che_id])


func _publish_birth_and_state():
	var all_ches: Array = []
	for che in _ches.values():
		all_ches.append(che)
	_mqtt.publish_powered_devices(all_ches)
	for che in all_ches:
		_last_publish_ms[int(che.pk)] = _clock.now_ms


func _publish_when_due(che: Dictionary):
	if not _mqtt_connected or not bool(che.get("powered_on", false)):
		return
	var che_id = int(che.pk)
	var interval_ms = 2000 if bool(che.get("working", false)) else 20000
	var now_ms = _clock.now_ms
	if now_ms - int(_last_publish_ms.get(che_id, 0)) < interval_ms:
		return
	_publish_equipment_state(che)


func _publish_equipment_state(che: Dictionary, _force := false):
	if _checkpoint_batch_depth > 0:
		# D-056 batch (E3): keep today's wire order, results before CHE state.
		_batch_equipment.append(int(che.pk))
		return
	_mqtt.sim_time_ms = _clock.now_ms
	if _mqtt_connected and _mqtt.publish_che_data(che):
		# Not a checkpoint trigger: _last_publish_ms is not persisted and the CHE
		# state itself is covered by the SIM_TIME_CHECKPOINT_MS cadence.
		_last_publish_ms[int(che.pk)] = _clock.now_ms


func _publish_command_result(
	che_id: int, command_id: String, event: String, position_id := 0, reason := "", result_id := "", context := {}
):
	if command_id.is_empty():
		return
	if _is_active_leg_result(che_id, command_id):
		# Stall clock (TCL-011 §8 d): every result on the live leg is progress.
		_active_commands[che_id]["stall_running_ms"] = 0
		_active_commands[che_id]["stall_progress_at_ms"] = _clock.now_ms
	_event_seq += 1
	if result_id.is_empty():
		result_id = SimRandom.result_id(_session_id, _event_seq)
	var metrics: Array = [
		{"name": "Command/Result/Id", "type": "String", "value": result_id},
		{"name": "Command/Result/CommandId", "type": "String", "value": command_id},
		{"name": "Command/Result/Event", "type": "String", "value": event},
	]
	if position_id > 0:
		metrics.append({"name": "Command/Result/PositionId", "type": "Int64", "value": position_id})
	if not reason.is_empty():
		metrics.append({"name": "Command/Result/Reason", "type": "String", "value": reason})
	metrics.append_array(_result_context_metrics(context))
	if event == "started" and not str(context.get("block_check", "")).is_empty():
		# D-128 B (tcl-002.6): a passed RTG block check, on `started` only.
		metrics.append({"name": METRIC_BLOCK_CHECK, "type": "String", "value": str(context.block_check)})
	if context.get("road") is Dictionary:
		metrics.append_array(_road_result_metrics(context.road, event, not _skip_batch.is_empty()))
	if event == "started" and _is_qc_command(context) and context.get("qc_geometry") is Dictionary:
		var fallback = str(context.qc_geometry.get("fallback", ""))
		if not fallback.is_empty():
			metrics.append({"name": "Command/Result/QcGeometryFallback", "type": "String", "value": fallback})
	# D-056: skip metrics on every result of a skip, independent of the
	# context (E2); nothing on any other result.
	metrics.append_array(_skip_result_metrics())
	metrics.append({"name": "Session/Id", "type": "String", "value": _session_id})
	metrics.append({"name": "Sim/TimeMs", "type": "Int64", "value": _clock.now_ms})
	metrics.append({"name": "Event/TimeMs", "type": "Int64", "value": _start_epoch_ms + _clock.now_ms})
	metrics.append({"name": "Sim/EventSeq", "type": "Int64", "value": _event_seq})
	_command_outcomes[command_id] = {
		"che_id": che_id, "event": event, "position_id": position_id,
		"reason": reason, "result_id": result_id, "metrics": metrics,
	}
	_result_outbox.append({
		"seq": _event_seq, "che_id": che_id, "result_id": result_id,
		"metrics": metrics, "packet_id": 0, "acked": false,
	})
	# Marked dirty here; _flush_result_outbox writes the checkpoint before the
	# result goes out (write-ahead), so one write covers this result and the
	# state change that led to it.
	_mark_checkpoint_dirty()
	_flush_result_outbox()


## `failed` result: Reason is a machine code, Detail the human-readable text.
func _fail(che_id: int, command_id: String, code: String, detail := ""):
	_publish_command_result(che_id, command_id, "failed", 0, code, "", {"detail": detail})


## Optional result metrics taken from the command (absent fields are omitted).
func _result_context_metrics(context: Dictionary) -> Array:
	var metrics: Array = []
	if context.is_empty():
		return metrics
	if not str(context.get("detail", "")).is_empty():
		metrics.append({"name": "Command/Result/Detail", "type": "String", "value": str(context.detail)})
	if int(context.get("container_visit_id", 0)) > 0:
		metrics.append({"name": "Command/Result/ContainerVisitId", "type": "Int64", "value": int(context.container_visit_id)})
	if not str(context.get("container_number", "")).is_empty():
		metrics.append({"name": "Command/Result/ContainerNumber", "type": "String", "value": str(context.container_number)})
	if not str(context.get("handoff_id", "")).is_empty():
		metrics.append({"name": "Command/Result/HandoffId", "type": "String", "value": str(context.handoff_id)})
	if int(context.get("counterpart_che_id", 0)) > 0:
		metrics.append({"name": "Command/Result/CounterpartCheId", "type": "Int64", "value": int(context.counterpart_che_id)})
	if not str(context.get("handoff_role", "")).is_empty():
		metrics.append({"name": "Command/Result/HandoffRole", "type": "String", "value": str(context.handoff_role)})
	if int(context.get("from_che_id", 0)) > 0:
		metrics.append({"name": "Command/Result/FromCheId", "type": "Int64", "value": int(context.from_che_id)})
	if int(context.get("to_che_id", 0)) > 0:
		metrics.append({"name": "Command/Result/ToCheId", "type": "Int64", "value": int(context.to_che_id)})
	if int(context.get("result_transfer_position_id", 0)) > 0:
		metrics.append({"name": "Command/Result/TransferPositionId", "type": "Int64", "value": int(context.result_transfer_position_id)})
	if not str(context.get("source", "")).is_empty():
		metrics.append({"name": "Command/Result/Source", "type": "String", "value": str(context.source)})
	if not str(context.get("position_code", "")).is_empty():
		metrics.append({"name": "Command/Result/PositionCode", "type": "String", "value": str(context.position_code)})
	if not str(context.get("transfer_position_code", "")).is_empty():
		metrics.append({"name": "Work/TransferPositionCode", "type": "String", "value": str(context.transfer_position_code)})
	if not str(context.get("move_kind", "")).is_empty():
		metrics.append({"name": "Command/Result/MoveKind", "type": "String", "value": str(context.move_kind)})
	var work_state = str(context.get("work_state", context.get("tt_phase", "")))
	if not work_state.is_empty():
		metrics.append({"name": "Work/State", "type": "String", "value": work_state})
		metrics.append({"name": "Work/WaitUntilSimMs", "type": "Int64", "value": int(context.get("wait_until_ms", 0))})
		metrics.append({"name": "Carrying/ContainerVisitId", "type": "Int64", "value": int(context.get("load_container_visit_id", 0))})
	return metrics


## Sends every pending journal entry not yet sent on this connection, in
## Sim/EventSeq order. Nothing is removed here: an entry stays pending until its
## PUBACK (_on_result_acknowledged). Stops at the first failed publish.
func _flush_result_outbox():
	if not _mqtt_connected or _checkpoint_batch_depth > 0:
		# D-056 batch: nothing goes on the wire before the checkpoint holding it.
		return
	_mqtt.sim_time_ms = _clock.now_ms
	for item in _pending_results_in_order():
		if int(item.get("packet_id", 0)) != 0:
			continue
		# Write-ahead: a result is never published before the checkpoint that
		# holds its journal entry (and the state change behind it) is on disk.
		# No-op when nothing changed since the last write.
		_flush_checkpoint()
		var che_id = int(item.get("che_id", 0))
		var che: Dictionary = _ches.get(che_id, {"pk": che_id})
		if not _mqtt.publish_command_result(che, item.get("metrics", [])):
			break
		var packet_id = int(_mqtt.last_result_packet_id)
		if packet_id <= 0:
			# Transport without PUBACK (QoS 0): nothing more to wait for.
			item["acked"] = true
		else:
			# A wrapped packet id still held by an older unacked entry: that
			# entry's PUBACK can no longer be told apart, so resend it later.
			for other in _result_outbox:
				if not is_same(other, item) and not bool(other.get("acked", false)) and int(other.get("packet_id", 0)) == packet_id:
					other["packet_id"] = 0
			item["packet_id"] = packet_id
	# Packet ids are not persisted state (a restart resets them to 0) and the
	# PUBACK bookkeeping below is picked up by the next checkpoint.


## Unacked journal entries sorted by Sim/EventSeq (stable for equal seq).
func _pending_results_in_order() -> Array:
	var pending: Array = []
	for item in _result_outbox:
		if not bool(item.get("acked", false)):
			pending.append(item)
	pending.sort_custom(func(a, b): return int(a.get("seq", 0)) < int(b.get("seq", 0)))
	return pending


func pending_result_count() -> int:
	return _pending_results_in_order().size()


## PUBACK from the broker: the matching in-flight entry is acked.
func _on_result_acknowledged(packet_id: int):
	if packet_id <= 0:
		return
	for item in _result_outbox:
		if not bool(item.get("acked", false)) and int(item.get("packet_id", 0)) == packet_id:
			# Not a checkpoint trigger of its own: the ack reaches disk with the
			# next write (<= SIM_TIME_CHECKPOINT_MS of sim time). A restart before
			# that resends this result with its original Result/Id, the same path
			# every unacked entry takes after a restart.
			item["acked"] = true
			return


func _on_broker_lost():
	_mqtt_connected = false
	_requeue_unacked_results()


## Connection lost (or process restarted): in-flight entries never got a PUBACK
## on that connection, so they are resent after the next connect.
func _requeue_unacked_results():
	for item in _result_outbox:
		if not bool(item.get("acked", false)) and int(item.get("packet_id", 0)) != 0:
			item["packet_id"] = 0


## A redelivered DCMD replays the recorded result with the same Result/Id and
## Sim/EventSeq: its journal entry goes back to pending.
func _replay_command_result(command_id: String):
	var outcome: Dictionary = _command_outcomes[command_id]
	if bool(outcome.get("silent", false)):
		return
	if outcome.get("metrics") is Array:
		var result_id = str(outcome.get("result_id", ""))
		var entry = null
		for item in _result_outbox:
			if str(item.get("result_id", "")) == result_id and not result_id.is_empty():
				entry = item
				break
		if entry == null:
			entry = {
				"seq": _metric_value(outcome.metrics, "Sim/EventSeq", 0), "che_id": int(outcome.get("che_id", 0)),
				"result_id": result_id, "metrics": outcome.metrics, "packet_id": 0, "acked": false,
			}
			_result_outbox.append(entry)
		entry["acked"] = false
		entry["packet_id"] = 0
		_mark_checkpoint_dirty()
		_flush_result_outbox()
		return
	_publish_command_result(
		int(outcome.get("che_id", 0)), command_id, str(outcome.get("event", "failed")),
		int(outcome.get("position_id", 0)), str(outcome.get("reason", "")),
		str(outcome.get("result_id", ""))
	)


static func _metric_value(metrics: Array, name: String, fallback):
	for metric in metrics:
		if metric is Dictionary and str(metric.get("name", "")) == name:
			return metric.get("value", fallback)
	return fallback


func _load_runtime_state():
	if not FileAccess.file_exists(RUNTIME_STATE_PATH):
		return
	var file = FileAccess.open(RUNTIME_STATE_PATH, FileAccess.READ)
	if file == null:
		return
	var json = JSON.new()
	if json.parse(file.get_as_text()) == OK and json.get_data() is Dictionary:
		_persisted_runtime_state = json.get_data()


func _restore_runtime_state():
	if _persisted_runtime_state.is_empty():
		return
	if str(_persisted_runtime_state.get("session_id", "")) != _session_id:
		return
	if str(_persisted_runtime_state.get("site_id", "")) != _site_id:
		return
	if int(_persisted_runtime_state.get("configuration_revision", -1)) != _configuration_revision:
		return
	if str(_persisted_runtime_state.get("configuration_checksum", "")) != _configuration_checksum:
		return
	var saved_ches: Dictionary = _persisted_runtime_state.get("ches", {})
	for saved_id in saved_ches:
		var che_id = int(saved_id)
		if not _ches.has(che_id) or not saved_ches[saved_id] is Dictionary:
			continue
		var restored: Dictionary = _ches[che_id]
		for key in saved_ches[saved_id]:
			restored[key] = saved_ches[saved_id][key]
		_ches[che_id] = restored
	var saved_commands: Dictionary = _persisted_runtime_state.get("active_commands", {})
	for saved_id in saved_commands:
		var che_id = int(saved_id)
		if _ches.has(che_id) and saved_commands[saved_id] is Dictionary:
			_active_commands[che_id] = saved_commands[saved_id]
	_clock.restore(int(_persisted_runtime_state.get("sim_time_ms", 0)))
	_event_seq = maxi(_event_seq, int(_persisted_runtime_state.get("event_seq", 0)))
	if int(_persisted_runtime_state.get("start_epoch_ms", 0)) > 0:
		_start_epoch_ms = int(_persisted_runtime_state.get("start_epoch_ms", 0))
	var saved_outcomes = _persisted_runtime_state.get("command_outcomes", {})
	if saved_outcomes is Dictionary:
		_command_outcomes = saved_outcomes
	var saved_outbox = _persisted_runtime_state.get("result_outbox", [])
	if saved_outbox is Array:
		_result_outbox = []
		for saved in saved_outbox:
			if not saved is Dictionary:
				continue
			var item: Dictionary = saved
			# JSON turns ints into floats; nothing was acked on the new connection.
			item["seq"] = int(item.get("seq", _metric_value(item.get("metrics", []), "Sim/EventSeq", 0)))
			item["che_id"] = int(item.get("che_id", 0))
			item["acked"] = bool(item.get("acked", false))
			item["packet_id"] = 0
			_result_outbox.append(item)
	if _road_following and _persisted_runtime_state.get("road_traffic") is Dictionary:
		_road_traffic.from_dict(_persisted_runtime_state["road_traffic"])
	_persisted_runtime_state.clear()
	_recompute_qc_timing_bounds()


## A state change the checkpoint must hold (the batch primitive's dirty flag).
func _mark_checkpoint_dirty():
	_checkpoint_dirty = true


## Writes the checkpoint if something changed since the last write. Inside a
## skip batch _save_runtime_state defers (_end_skip_batch flushes on close).
func _flush_checkpoint():
	if _checkpoint_dirty:
		_save_runtime_state()


func checkpoint_write_count() -> int:
	return _checkpoint_writes


## Writes the checkpoint now (the periodic write; inside a skip batch it only
## marks the state dirty). State changes use _mark_checkpoint_dirty instead.
func _save_runtime_state():
	if _session_id.is_empty() or _site_id.is_empty() or _configuration_revision <= 0:
		return
	if _checkpoint_batch_depth > 0:
		# D-056 batch (GD S4): one write when the skip batch closes.
		# Redundant: every caller already marks dirty first; kept so a direct _save_runtime_state() inside a batch still defers.
		_checkpoint_dirty = true
		return
	if _checkpoint_probe.is_valid():
		_checkpoint_probe.call(_result_outbox.size(), _event_seq)
	var started_us := Time.get_ticks_usec()
	if not _checkpoint_dirty:
		_checkpoint_periodic_writes += 1
	if _checkpoint_writes > 0:
		_checkpoint_max_gap_ms = maxi(_checkpoint_max_gap_ms, _clock.now_ms - _last_checkpoint_sim_ms)
	_last_checkpoint_sim_ms = _clock.now_ms
	_checkpoint_dirty = false
	var text := _runtime_state_json()
	# Temp file + rename: a crash mid-write keeps the previous complete file.
	var file = FileAccess.open(RUNTIME_STATE_TMP_PATH, FileAccess.WRITE)
	if file == null:
		file = FileAccess.open(RUNTIME_STATE_PATH, FileAccess.WRITE)
		if file == null:
			return
		file.store_string(text)
		file.close()
	else:
		file.store_string(text)
		file.close()
		var renamed = DirAccess.rename_absolute(
			ProjectSettings.globalize_path(RUNTIME_STATE_TMP_PATH),
			ProjectSettings.globalize_path(RUNTIME_STATE_PATH)
		)
		if renamed != OK:
			var direct = FileAccess.open(RUNTIME_STATE_PATH, FileAccess.WRITE)
			if direct != null:
				direct.store_string(text)
				direct.close()
	_checkpoint_writes += 1
	_checkpoint_last_chars = text.length()
	_checkpoint_chars_total += _checkpoint_last_chars
	_checkpoint_wall_us_total += Time.get_ticks_usec() - started_us


## POL-14 (b): one cumulative line for this process, parsed by
## tests/live/pol14_assert.py from the simulator-runner log. Keep the format.
func _log_checkpoint_stats():
	_last_checkpoint_stats_log_ms = _clock.now_ms
	print("HEADLESS checkpoint stats: sim_ms=%d writes=%d periodic=%d max_gap_ms=%d wall_us=%d last_chars=%d chars_total=%d" % [
		_clock.now_ms, _checkpoint_writes, _checkpoint_periodic_writes, _checkpoint_max_gap_ms,
		_checkpoint_wall_us_total, _checkpoint_last_chars, _checkpoint_chars_total,
	])


## The checkpoint document, byte-identical to JSON.stringify of the state
## dictionary (sorted keys). The journal (command_outcomes, result_outbox) only
## grows and is the bulk of the file: its entries are serialized once and the
## text re-used while the entry is unchanged, so a write no longer costs a full
## re-serialization of the whole session.
func _runtime_state_json() -> String:
	return "".join([
		'{"active_commands":', JSON.stringify(_active_commands),
		',"ches":', JSON.stringify(_ches),
		',"command_outcomes":', _command_outcomes_json(),
		',"configuration_checksum":', JSON.stringify(_configuration_checksum),
		',"configuration_revision":', JSON.stringify(_configuration_revision),
		',"event_seq":', JSON.stringify(_event_seq),
		',"result_outbox":', _result_outbox_json(),
		(',"road_traffic":' + JSON.stringify(_road_traffic.to_dict())) if _road_following else '',
		',"run_seed":', JSON.stringify(_random.run_seed),
		',"session_id":', JSON.stringify(_session_id),
		',"sim_time_ms":', JSON.stringify(_clock.now_ms),
		',"site_id":', JSON.stringify(_site_id),
		',"start_epoch_ms":', JSON.stringify(_start_epoch_ms),
		'}',
	])


func _command_outcomes_json() -> String:
	var ids: Array = _command_outcomes.keys()
	ids.sort()
	var parts := PackedStringArray()
	var seen := {}
	for command_id in ids:
		var outcome = _command_outcomes[command_id]
		var text := ""
		if outcome is Dictionary and outcome.get("metrics") is Array and command_id is String:
			# Every field but the (shared, never edited) metrics array in the key.
			var signature := "%s|%s|%s|%s|%s|%s|%s" % [
				outcome.size(), outcome.get("che_id"), outcome.get("event"), outcome.get("position_id"),
				outcome.get("reason"), outcome.get("result_id"), outcome.get("silent"),
			]
			var cached = _outcome_json_cache.get(command_id)
			if cached != null and cached.signature == signature and is_same(cached.metrics, outcome.metrics) and cached.metrics_size == outcome.metrics.size():
				text = cached.text
			else:
				text = JSON.stringify(outcome)
				_outcome_json_cache[command_id] = {
					"signature": signature, "metrics": outcome.metrics, "metrics_size": outcome.metrics.size(), "text": text,
				}
			seen[command_id] = true
		else:
			text = JSON.stringify(outcome)
		parts.append("%s:%s" % [JSON.stringify(str(command_id)), text])
	if _outcome_json_cache.size() > seen.size():
		for command_id in _outcome_json_cache.keys():
			if not seen.has(command_id):
				_outcome_json_cache.erase(command_id)
	return "{%s}" % ",".join(parts)


func _result_outbox_json() -> String:
	var parts := PackedStringArray()
	var seen := {}
	for item in _result_outbox:
		var result_id = item.get("result_id", "") if item is Dictionary else ""
		if not (item is Dictionary and item.get("metrics") is Array and result_id is String and not result_id.is_empty()) or seen.has(result_id):
			parts.append(JSON.stringify(item))
			continue
		var signature := "%s|%s|%s|%s|%s" % [
			item.size(), item.get("seq"), item.get("che_id"), item.get("packet_id"), item.get("acked"),
		]
		var cached = _outbox_json_cache.get(result_id)
		if cached != null and cached.signature == signature and is_same(cached.metrics, item.metrics) and cached.metrics_size == item.metrics.size():
			parts.append(cached.text)
		else:
			var text := JSON.stringify(item)
			_outbox_json_cache[result_id] = {
				"signature": signature, "metrics": item.metrics, "metrics_size": item.metrics.size(), "text": text,
			}
			parts.append(text)
		seen[result_id] = true
	if _outbox_json_cache.size() > seen.size():
		for result_id in _outbox_json_cache.keys():
			if not seen.has(result_id):
				_outbox_json_cache.erase(result_id)
	return "[%s]" % ",".join(parts)


func _exit_tree():
	_flush_checkpoint()
	if _checkpoint_writes > 0:
		_log_checkpoint_stats()


func _che_speed_mps(che: Dictionary) -> float:
	var equipment: Dictionary = che.get("equipment_type_details", {})
	var speed_kmh = float(equipment.get("driving_speed_empty_kmh", 0.0))
	return speed_kmh / 3.6 if speed_kmh > 0.0 else _default_speed_mps


func _consume_idle_energy(che: Dictionary, delta: float):
	if not bool(che.get("powered_on", false)):
		che["fuel_consumption_rate_lph"] = 0.0
		if SpreaderModel.is_crane_type(str(che.get("equipment_type_code", ""))):
			che["energy_power_kw"] = 0.0
		return
	var rate_lph = SpreaderModel.fuel_rate_lph(che, false)
	che["fuel_consumption_rate_lph"] = rate_lph
	if rate_lph > 0.0:
		_consume_fuel(che, rate_lph, delta)
	if SpreaderModel.is_crane_type(str(che.get("equipment_type_code", ""))):
		var power_kw = SpreaderModel.energy_power_kw(che, SpreaderModel.PHASE_IDLE, false)
		che["energy_power_kw"] = power_kw
		if power_kw > 0.0:
			che["energy_consumed_kwh"] = float(che.get("energy_consumed_kwh", 0.0)) + power_kw * delta / 3600.0


func _consume_crane_resources(che: Dictionary, phase: String, laden: bool, is_gantry: bool, delta: float):
	if not bool(che.get("powered_on", false)):
		che["fuel_consumption_rate_lph"] = 0.0
		che["energy_power_kw"] = 0.0
		return
	var rate_lph = SpreaderModel.fuel_rate_lph(che, is_gantry, phase, laden)
	che["fuel_consumption_rate_lph"] = rate_lph
	if rate_lph > 0.0:
		_consume_fuel(che, rate_lph, delta)
	var power_kw = SpreaderModel.energy_power_kw(che, phase, laden)
	che["energy_power_kw"] = power_kw
	if power_kw > 0.0:
		che["energy_consumed_kwh"] = float(che.get("energy_consumed_kwh", 0.0)) + power_kw * delta / 3600.0


func _consume_fuel(che: Dictionary, rate_lph: float, delta: float):
	var consumed_liters = rate_lph * delta / 3600.0
	che["fuel_consumed_liters"] = float(che.get("fuel_consumed_liters", 0.0)) + consumed_liters
	var equipment: Dictionary = che.get("equipment_type_details", {})
	var capacity = float(equipment.get("fuel_tank_capacity", 0.0))
	if capacity > 0.0 and che.get("fuel_level") != null:
		che["fuel_level"] = max(float(che.fuel_level) - consumed_liters / capacity * 100.0, 0.0)


func _schedule_bootstrap_retry():
	if _bootstrap_retry_pending:
		return
	_bootstrap_retry_pending = true
	await get_tree().create_timer(5.0).timeout
	_bootstrap_retry_pending = false
	_load_bootstrap()


func _schedule_mqtt_retry():
	if _mqtt_retry_pending:
		return
	_mqtt_retry_pending = true
	await get_tree().create_timer(5.0).timeout
	_mqtt_retry_pending = false
	_connect_mqtt()


func _on_message_rejected(message_type: String, device_id: String, reason: String):
	push_warning("%s %s rejected: %s" % [message_type, device_id, reason])


func _env(name: String, fallback: String) -> String:
	var value = OS.get_environment(name)
	return value if not value.is_empty() else fallback


func _env_any(names: Array, fallback: String) -> String:
	for name in names:
		var value = OS.get_environment(str(name)).strip_edges()
		if not value.is_empty():
			return value
	return fallback


func _is_tt_che(che: Dictionary) -> bool:
	return str(che.get("equipment_type_code", "")).to_upper() == "TT"


## D-157 §5. Returns an error message when bootstrap must fail, else "".
## Malformed truck_routing always fails. For the gated scenario, a missing flag
## fails only once backend T2 seeds it (RouteContract documents the staged rule);
## before that a missing flag leaves road-following off.
func _configure_road_following(document: Dictionary) -> String:
	_road_following = false
	_road_allow_missing = false
	_road_graph = null
	_road_gate_error = ""
	var projection = document.get("projection", {})
	var layout = projection.get("layout", {}) if projection is Dictionary else {}
	if not layout is Dictionary:
		layout = {}
	var scenario_is_road = _bootstrap_scenario_id == RouteContract.ROAD_SCENARIO_ID
	if not layout.has(RouteContract.BOOTSTRAP_TRUCK_ROUTING):
		if scenario_is_road and ROAD_FLAG_REQUIRED:
			return "D-157: %s bootstrap is missing projection.layout.%s" % [
				RouteContract.ROAD_SCENARIO_ID, RouteContract.BOOTSTRAP_TRUCK_ROUTING
			]
		return ""
	var flag = layout.get(RouteContract.BOOTSTRAP_TRUCK_ROUTING)
	if not flag is Dictionary:
		return "D-157: projection.layout.%s is malformed (not an object)" % RouteContract.BOOTSTRAP_TRUCK_ROUTING
	var enabled = flag.get(RouteContract.FLAG_ENABLED)
	if typeof(enabled) != TYPE_BOOL:
		return "D-157: projection.layout.%s.%s is malformed (not a Boolean)" % [
			RouteContract.BOOTSTRAP_TRUCK_ROUTING, RouteContract.FLAG_ENABLED
		]
	var mode = flag.get(RouteContract.FLAG_MODE)
	if typeof(mode) != TYPE_STRING or str(mode) != RouteContract.FLAG_MODE_ROAD:
		return "D-157: projection.layout.%s.%s is malformed or missing" % [RouteContract.BOOTSTRAP_TRUCK_ROUTING, RouteContract.FLAG_MODE]
	var version = flag.get(RouteContract.FLAG_VERSION)
	if not (typeof(version) == TYPE_INT or typeof(version) == TYPE_FLOAT) or float(version) != float(RouteContract.FLAG_VERSION_SUPPORTED):
		return "D-157: projection.layout.%s.%s is malformed or missing" % [RouteContract.BOOTSTRAP_TRUCK_ROUTING, RouteContract.FLAG_VERSION]
	if flag.has(RouteContract.FLAG_ALLOW_MISSING_ROUTES) and typeof(flag.get(RouteContract.FLAG_ALLOW_MISSING_ROUTES)) != TYPE_BOOL:
		return "D-157: projection.layout.%s.%s is malformed (not a Boolean)" % [
			RouteContract.BOOTSTRAP_TRUCK_ROUTING, RouteContract.FLAG_ALLOW_MISSING_ROUTES
		]
	if not scenario_is_road or not bool(enabled):
		return ""
	var graph = RoadGraph.new()
	if not graph.load_layout(layout):
		return "D-157: road-following is enabled but %s" % graph.load_error
	_road_graph = graph
	_road_following = true
	_road_allow_missing = bool(flag.get(RouteContract.FLAG_ALLOW_MISSING_ROUTES, false))
	print("HEADLESS D-157 road-following enabled for scenario %s" % _bootstrap_scenario_id)
	return ""


func _road_node_code(latitude, longitude) -> String:
	if _road_graph == null:
		return ""
	var node: Dictionary = _road_graph.nearest_node(float(latitude), float(longitude))
	return str(node.get("code", ""))


## Resolve one route of a truck command. leg is "source" or "destination".
## Returns {"ok": true, "edges": [...], "nodes": [...], "origin": ..., "fallback": bool}
## or {"ok": false, "reason": ..., "detail": ...}.
func _road_invalid(detail: String) -> Dictionary:
	return {"ok": false, "reason": RouteContract.REASON_ROUTE_INVALID, "detail": detail}


## Heading the truck has when a route starts, or -1 when unknown.
func _road_che_heading(che: Dictionary) -> float:
	if not che.has("rotation") or che.get("rotation") == null:
		return -1.0
	return float(che.rotation)


func _road_route_end_heading(nodes: Array) -> float:
	if nodes.size() < 2:
		return -1.0
	var a: Dictionary = _road_graph.node_by_code(str(nodes[nodes.size() - 2]))
	var b: Dictionary = _road_graph.node_by_code(str(nodes[nodes.size() - 1]))
	if a.is_empty() or b.is_empty():
		return -1.0
	return RoadGraph.heading_deg(float(a.latitude), float(a.longitude), float(b.latitude), float(b.longitude))


## Resolve one route of a truck command. leg is "source" or "destination".
func _resolve_road_leg(metrics: Dictionary, metric_name: String, leg: String, start_code: String, end_code: String, entry_heading: float) -> Dictionary:
	if metrics.has(metric_name):
		var checked: Dictionary = _road_graph.validate_route(
			metrics.get(metric_name), start_code, end_code,
			metrics.has(RouteContract.CMD_ROUTE_GRAPH_REVISION),
			metrics.get(RouteContract.CMD_ROUTE_GRAPH_REVISION),
			_configuration_revision,
			int(metrics.get("Command/ConfigurationRevision", -1)),
			entry_heading
		)
		if not bool(checked.ok):
			return _road_invalid("%s route invalid: %s" % [leg, str(checked["class"])])
		return {
			"ok": true, "edges": checked.edges,
			"nodes": _road_graph.route_nodes(checked.edges, start_code),
			"origin": RouteContract.SOURCE_MINITOS, "fallback": false,
		}
	if not _road_allow_missing:
		return {
			"ok": false, "reason": RouteContract.REASON_ROUTE_MISSING,
			"detail": "%s route absent" % leg,
		}
	if start_code.is_empty() or end_code.is_empty():
		return {
			"ok": false, "reason": RouteContract.REASON_ROUTE_UNAVAILABLE,
			"detail": "%s route absent and its start or end is not a road node" % leg,
		}
	var computed = _road_graph.shortest_route(start_code, end_code)
	if computed == null:
		return {
			"ok": false, "reason": RouteContract.REASON_ROUTE_UNAVAILABLE,
			"detail": "%s route absent and no road path exists" % leg,
		}
	var computed_parts: Array = []
	for edge_code in computed:
		computed_parts.append(str(edge_code))
	var fallback_checked: Dictionary = _road_graph.validate_route(
		",".join(computed_parts), start_code, end_code,
		true, _configuration_revision, _configuration_revision, _configuration_revision,
		entry_heading
	)
	if not bool(fallback_checked.ok):
		return {
			"ok": false, "reason": RouteContract.REASON_ROUTE_UNAVAILABLE,
			"detail": "%s fallback route unusable: %s" % [leg, str(fallback_checked["class"])],
		}
	return {
		"ok": true, "edges": computed,
		"nodes": _road_graph.route_nodes(computed, start_code),
		"origin": RouteContract.SOURCE_GRAPH_FALLBACK, "fallback": true,
	}


## PR #236 M-1: an empty-truck move to parking. Returns an error detail or "".
func _reposition_envelope_error(che: Dictionary, metrics: Dictionary) -> String:
	if not _is_tt_che(che):
		return "reposition_tt target is not a truck"
	for key in metrics.keys():
		var name = str(key)
		if not name.begins_with("Command/"):
			continue
		var field = name.substr(len("Command/"))
		if (
			field.begins_with("Container") or field.contains("Inventory")
			or field.begins_with("Handoff") or field.begins_with("Transfer")
			or field == "CounterpartCheId" or field.begins_with("Source")
			or field == "MoveKind"
		):
			return "reposition_tt must not carry %s" % name
	var movement_mode = metrics.get("Command/MovementMode", null)
	if typeof(movement_mode) != TYPE_STRING or str(movement_mode) != RouteContract.MOVEMENT_MODE_ROAD:
		return "reposition_tt requires Command/MovementMode=road"
	if _road_graph == null:
		return "reposition_tt road graph not loaded"
	if not metrics.has("Command/DestinationPositionCode"):
		return "reposition_tt destination node code missing or unknown"
	var raw_code = metrics["Command/DestinationPositionCode"]
	if raw_code == null or typeof(raw_code) != TYPE_STRING or str(raw_code).is_empty():
		return "reposition_tt destination node code missing or unknown"
	var code: String = raw_code
	var node: Dictionary = _road_graph.node_by_code(code)
	if node.is_empty():
		return "reposition_tt destination node code missing or unknown"
	var parking = str(node.get("lane_role", "")) == RouteContract.LANE_ROLE_PARKING or code in RouteContract.STUB_PARKING_NODES
	if not parking or not bool(node.get("enabled", false)) or bool(node.get("hub", false)):
		return "reposition_tt destination is not a parking node"
	for key in ["Command/DestinationLatitude", "Command/DestinationLongitude"]:
		var value = metrics.get(key, null)
		if not (typeof(value) == TYPE_FLOAT or typeof(value) == TYPE_INT) or not is_finite(float(value)):
			return "reposition_tt destination coordinates do not match Command/DestinationPositionCode"
	var offset = RoadGraph.distance_m(
		float(node.latitude), float(node.longitude),
		float(metrics["Command/DestinationLatitude"]), float(metrics["Command/DestinationLongitude"])
	)
	if offset > RouteContract.NODE_MATCH_TOLERANCE_M:
		return "reposition_tt destination coordinates do not match Command/DestinationPositionCode"
	return ""


## Plan both routes of a TT command before it is accepted. Never falls back to a straight line.
## Present routes are validated first, so an invalid route wins over a missing one.
func _plan_road_routes(che: Dictionary, command: Dictionary, metrics: Dictionary, reposition: bool) -> Dictionary:
	if _road_graph == null:
		return {"ok": false, "reason": RouteContract.REASON_ROUTE_UNAVAILABLE, "detail": "road graph not loaded"}
	var src_present = metrics.has(RouteContract.CMD_SOURCE_ROUTE_EDGES)
	var dst_present = metrics.has(RouteContract.CMD_DESTINATION_ROUTE_EDGES)
	var rev_present = metrics.has(RouteContract.CMD_ROUTE_GRAPH_REVISION)
	if reposition and src_present:
		return _road_invalid("reposition_tt must not carry %s" % RouteContract.CMD_SOURCE_ROUTE_EDGES)
	if rev_present and not src_present and not dst_present:
		return _road_invalid("%s supplied without a route" % RouteContract.CMD_ROUTE_GRAPH_REVISION)
	var here = _road_node_code(che.get("latitude", 0.0), che.get("longitude", 0.0))
	var dest_end = _road_node_code(command.destination_latitude, command.destination_longitude)
	var road := {
		"distance_m": 0.0,
		"sources": {},
		"fallbacks": [],
		"routes": {},
		"leg": "",
		"reposition": reposition,
	}
	var legs: Array = []
	var heading = _road_che_heading(che)
	if not reposition and not str(command.get("handoff_id", "")).is_empty() and not command.has("source_latitude"):
		return _road_invalid("hand-off command has no source coordinates")
	if reposition or not command.has("source_latitude") or str(command.get("handoff_id", "")).is_empty():
		if src_present:
			return _road_invalid("destination-only command must not carry %s" % RouteContract.CMD_SOURCE_ROUTE_EDGES)
		if reposition:
			var reposition_error = _reposition_envelope_error(che, metrics)
			if not reposition_error.is_empty():
				return _road_invalid(reposition_error)
			dest_end = str(metrics.get("Command/DestinationPositionCode", ""))
		legs.append(["destination", RouteContract.CMD_DESTINATION_ROUTE_EDGES, here, dest_end, heading])
	else:
		var source_end = _road_node_code(command.source_latitude, command.source_longitude)
		legs.append(["source", RouteContract.CMD_SOURCE_ROUTE_EDGES, here, source_end, heading])
		legs.append(["destination", RouteContract.CMD_DESTINATION_ROUTE_EDGES, source_end, dest_end, -1.0])
	# Validate every present route before any absence decision.
	for leg in legs:
		if metrics.has(str(leg[1])):
			var checked = _resolve_road_leg(metrics, str(leg[1]), str(leg[0]), str(leg[2]), str(leg[3]), float(leg[4]))
			if not bool(checked.ok):
				return checked
	var resolved_legs: Array = []
	for i in range(legs.size()):
		var leg: Array = legs[i]
		var entry = float(leg[4])
		if str(leg[0]) == "destination" and legs.size() == 2:
			var src_nodes: Array = resolved_legs[0].nodes
			var h = _road_route_end_heading(src_nodes)
			entry = h if h >= 0.0 else heading
		var resolved = _resolve_road_leg(metrics, str(leg[1]), str(leg[0]), str(leg[2]), str(leg[3]), entry)
		if not bool(resolved.ok):
			return resolved
		resolved_legs.append(resolved)
		road.routes[str(leg[0])] = resolved.nodes
		road.sources[str(leg[0])] = str(resolved.origin)
		if bool(resolved.fallback):
			road.fallbacks.append(str(leg[0]))
	if not reposition:
		var bay_error := _road_bay_check(che, command, road)
		if not bay_error.is_empty():
			return _road_invalid(bay_error)
	road.leg = str(legs[0][0])
	_road_begin_leg(road_command_view(command, road), str(legs[0][0]))
	return {"ok": true, "road": road}


func road_command_view(command: Dictionary, road: Dictionary) -> Dictionary:
	command["road"] = road
	return command


func _road_begin_leg(command: Dictionary, leg: String) -> void:
	var road: Dictionary = command.road
	var follower = RoadRoute.new()
	var nodes: Array = road.routes.get(leg, [])
	follower.build(_road_graph, nodes)
	road.leg = leg
	road.follower = follower.to_dict()
	road.erase("stop_node_code")
	command["road"] = road


func _step_road_command(che_id: int, che: Dictionary, command: Dictionary, delta: float) -> void:
	var road: Dictionary = command.road
	var phase = str(command.get("tt_phase", ""))
	var cancelling := bool(road.has("cancel_id"))
	if not cancelling and (phase == TT_AT_SOURCE_WAITING or phase == TT_AT_DESTINATION_WAITING):
		che["speed_mps"] = 0.0
		_consume_idle_energy(che, delta)
		_ches[che_id] = che
		_publish_when_due(che)
		return
	var follower = RoadRoute.new()
	follower.from_dict(road.get("follower", {}))
	var arrived = follower.is_arrived()
	if not arrived:
		var speed_mps = _che_speed_mps(che)
		var max_d = _road_traffic.compute_max_travelled_m(
			che_id, follower, command, _road_graph, _ches, _active_commands, _road_rtg_states
		)
		var driven = follower.advance_capped(speed_mps * delta, max_d)
		road.distance_m = float(road.get("distance_m", 0.0)) + driven
		var pose: Dictionary = follower.pose()
		che["latitude"] = float(pose.latitude)
		che["longitude"] = float(pose.longitude)
		if float(pose.heading) >= 0.0:
			che["rotation"] = float(pose.heading)
		arrived = follower.is_arrived()
		if driven > 1e-9 or arrived:
			road.erase("traffic_waiting")
			road.erase("traffic_wait_ms")
			road.erase("traffic_wait_warned")
		if arrived:
			che["speed_mps"] = 0.0
		elif driven <= 1e-9:
			# Design §2: a queued truck reports speed 0 and uses the idle fuel rule.
			che["speed_mps"] = 0.0
			_consume_idle_energy(che, delta)
			road["traffic_waiting"] = true
			var waited_ms := int(road.get("traffic_wait_ms", 0)) + int(round(delta * 1000.0))
			road["traffic_wait_ms"] = waited_ms
			if waited_ms >= RouteContract.ROAD_WAIT_WARNING_S * 1000 and not bool(road.get("traffic_wait_warned", false)):
				road["traffic_wait_warned"] = true
				var warning := "HEADLESS D-157 road wait warning: %s has waited %d s (command %s)" % [
					str(che.get("name", che_id)), int(waited_ms / 1000), str(command.get("command_id", ""))]
				_road_wait_warnings.append(warning)
				if _road_wait_warnings.size() > 100:
					_road_wait_warnings.pop_front()
				push_warning(warning)
		else:
			che["speed_mps"] = speed_mps
			var drive_rate = SpreaderModel.fuel_rate_lph(che, true)
			che["fuel_consumption_rate_lph"] = drive_rate
			_consume_fuel(che, drive_rate, delta)
		road.follower = follower.to_dict()
		command["road"] = road
		_ches[che_id] = che
		_active_commands[che_id] = command
		if not arrived:
			_publish_when_due(che)
			return
	else:
		var end_pose: Dictionary = follower.pose()
		if not end_pose.is_empty():
			che["latitude"] = float(end_pose.latitude)
			che["longitude"] = float(end_pose.longitude)
		che["speed_mps"] = 0.0
		_ches[che_id] = che
	if cancelling:
		_finish_cancel(che_id, str(road.cancel_id), command)
		return
	# Arrived at the final transfer point of this leg.
	if phase == TT_DRIVING_TO_SOURCE:
		command["tt_phase"] = TT_AT_SOURCE_WAITING
		_start_tt_wait_period(command)
		_active_commands[che_id] = command
		_mark_checkpoint_dirty()
		_publish_command_result(che_id, str(command.command_id), "arrived_at_source", 0, "", "", command)
		_publish_command_result(che_id, str(command.command_id), "waiting_for_handoff", 0, "", "", command)
		_publish_equipment_state(che, true)
		return
	if phase == TT_DRIVING_TO_DESTINATION:
		command["tt_phase"] = TT_AT_DESTINATION_WAITING
		if _handoff_side(command) == "giver":
			_start_tt_wait_period(command)
		_active_commands[che_id] = command
		_mark_checkpoint_dirty()
		_publish_command_result(che_id, str(command.command_id), "arrived_at_destination", 0, "", "", command)
		if _handoff_side(command) == "giver":
			_publish_command_result(che_id, str(command.command_id), "waiting_for_handoff", 0, "", "", command)
		_publish_equipment_state(che, true)
		return
	_complete_command(che_id, che, command)


func _road_result_metrics(road: Dictionary, event: String, is_skip := false) -> Array:
	var metrics: Array = []
	if event == "started":
		var parts: Array = []
		var legs: Array = []
		if road.sources.has("source"):
			legs.append("source")
		if road.sources.has("destination"):
			legs.append("destination")
		for leg in legs:
			if legs.size() == 1 and str(leg) == "destination":
				parts.append("destination=%s" % str(road.sources[leg]))
			else:
				parts.append("%s=%s" % [str(leg), str(road.sources[leg])])
		metrics.append({"name": RouteContract.RESULT_ROUTE_SOURCE, "type": "String", "value": ",".join(parts)})
		var fallbacks: Array = road.get("fallbacks", [])
		if not fallbacks.is_empty():
			var fb: Array = []
			for leg in fallbacks:
				fb.append("%s:%s" % [str(leg), RouteContract.FALLBACK_ROUTE_MISSING])
			metrics.append({"name": RouteContract.RESULT_ROUTE_FALLBACK, "type": "String", "value": ",".join(fb)})
	if event == "completed" or event == "cancelled":
		var driven = float(road.get("distance_m", 0.0))
		if not is_finite(driven) or driven < 0.0:
			driven = 0.0
		driven = snapped(driven, 0.001)
		metrics.append({
			"name": RouteContract.RESULT_ROUTE_DISTANCE_M, "type": "Double",
			"value": driven,
		})
	if event == "cancelled" or is_skip:
		var stop_code := str(road.get("stop_node_code", ""))
		if not stop_code.is_empty():
			metrics.append({
				"name": RouteContract.RESULT_STOP_NODE_CODE, "type": "String",
				"value": stop_code,
			})
	return metrics


func _road_stop_node_code(che: Dictionary, command: Dictionary) -> String:
	if not (command.get("road") is Dictionary):
		return ""
	var road: Dictionary = command.road
	var follower = RoadRoute.new()
	follower.from_dict(road.get("follower", {}))
	var ahead := follower.next_node_ahead()
	if not ahead.is_empty():
		return ahead
	if _road_graph != null:
		var near: Dictionary = _road_graph.nearest_node(float(che.get("latitude", 0.0)), float(che.get("longitude", 0.0)), 100.0)
		if not near.is_empty():
			return str(near.code)
	return ""


func _prepare_road_snap(tt_id: int, che: Dictionary, command: Dictionary, leg: String) -> void:
	var road: Dictionary = command.road
	var follower = RoadRoute.new()
	if str(road.get("leg", "")) != leg:
		var leg_nodes: Array = road.routes.get(leg, [])
		follower.build(_road_graph, leg_nodes)
		road["leg"] = leg
	else:
		follower.from_dict(road.get("follower", {}))
	follower.snap_to_end()
	var end_pose: Dictionary = follower.pose()
	if float(end_pose.get("heading", -1.0)) >= 0.0:
		che["rotation"] = float(end_pose.heading)
	else:
		var nodes: Array = road.routes.get(leg, [])
		var h = _road_route_end_heading(nodes)
		if h >= 0.0:
			che["rotation"] = h
	road["follower"] = follower.to_dict()
	# A forced snap ends at the leg end: report the node the truck actually occupies.
	if not follower.node_codes.is_empty():
		road["stop_node_code"] = str(follower.node_codes[follower.node_codes.size() - 1])
	road.erase("traffic_waiting")
	road.erase("traffic_wait_ms")
	road.erase("traffic_wait_warned")
	command["road"] = road


func _road_end_code(road: Dictionary) -> String:
	var nodes = (road.get("routes", {}) as Dictionary).get("destination", [])
	if nodes is Array and not nodes.is_empty():
		return str(nodes[nodes.size() - 1])
	return ""


func _road_bay_label(node_code: String) -> String:
	var node: Dictionary = _road_graph.node_by_code(node_code)
	var explicit := str((node.get("metadata", {}) as Dictionary).get("bay_label", ""))
	if not explicit.is_empty():
		return explicit
	var parts := node_code.split(".")
	if parts.size() == 2 and parts[1].begins_with("BAY") and parts[1].substr(3).is_valid_int():
		return str(int(parts[1].substr(3)))
	return ""


## Longitudinal difference between a truck-lane node and an RTG bay centre.
func _road_bay_alignment(node_code: String, block: String, bay_label: String) -> String:
	var node: Dictionary = _road_graph.node_by_code(node_code)
	if node.is_empty():
		return ""
	var lane: String = _road_graph.lane_of_node(node_code)
	if _road_graph.lane_role_of_node(node_code) != RouteContract.LANE_ROLE_BLOCK_WORKING:
		return ""
	var lane_blk: String = _road_graph.lane_block(lane)
	if not block.is_empty() and not lane_blk.is_empty() and block != lane_blk:
		return "bay mismatch: %s is not in block %s" % [node_code, block]
	var own_bay := _road_bay_label(node_code)
	if not own_bay.is_empty() and own_bay.is_valid_int() and bay_label.is_valid_int():
		if int(own_bay) != int(bay_label):
			return "bay mismatch: truck destination %s differs from RTG bay %s" % [node_code, bay_label]
	elif not own_bay.is_empty() and own_bay != bay_label:
		return "bay mismatch: truck destination %s differs from RTG bay %s" % [node_code, bay_label]
	var blocks: Dictionary = _rtg_layout.get("blocks", {})
	if not blocks.has(block):
		return ""
	var grid: Dictionary = blocks[block]
	var centre: Dictionary = RtgLayout.bay_centre(_rtg_layout, block, bay_label)
	if centre.is_empty():
		return ""
	var lat := float(node.latitude)
	var lon := float(node.longitude)
	var east := deg_to_rad(float(centre.longitude) - lon) * RoadGraph.EARTH_RADIUS_M * cos(deg_to_rad(lat))
	var north := deg_to_rad(float(centre.latitude) - lat) * RoadGraph.EARTH_RADIUS_M
	var ux := 1.0
	var uy := 0.0
	if bool(grid.get("axis_ready", false)):
		ux = float(grid.axis_ux)
		uy = float(grid.axis_uy)
	else:
		for code in _road_graph.edge_order:
			var e: Dictionary = _road_graph.edges_by_code[code]
			var a: Dictionary = _road_graph.nodes_by_id.get(int(e.from), {})
			var b: Dictionary = _road_graph.nodes_by_id.get(int(e.to), {})
			if a.is_empty() or b.is_empty():
				continue
			if _road_graph.lane_of_node(str(a.code)) == lane and _road_graph.lane_of_node(str(b.code)) == lane:
				var dx := deg_to_rad(float(b.longitude) - float(a.longitude)) * cos(deg_to_rad(lat))
				var dy := float(b.latitude) - float(a.latitude)
				var n := sqrt(dx * dx + dy * dy)
				if n > 0.0:
					ux = dx / n
					uy = dy / n
					break
	var along := absf(east * ux + north * uy)
	if along > RouteContract.NODE_MATCH_TOLERANCE_M:
		return "bay mismatch: truck destination %s is %.2f m from RTG bay %s.%s centre" % [node_code, along, block, bay_label]
	return ""


func _road_bay_check(che: Dictionary, command: Dictionary, road: Dictionary) -> String:
	var end_code := _road_end_code(road)
	if end_code.is_empty() or _road_graph.lane_role_of_node(end_code) != RouteContract.LANE_ROLE_BLOCK_WORKING:
		return ""
	var block: String = _road_graph.lane_block(_road_graph.lane_of_node(end_code))
	var own_bay := _road_bay_label(end_code)
	if not own_bay.is_empty():
		var err := _road_bay_alignment(end_code, block, own_bay)
		if not err.is_empty():
			return err
	var slot := RtgLayout.parse_yard_slot_code(str(command.get("destination_position_code", "")))
	if not slot.is_empty():
		var err := _road_bay_alignment(end_code, str(slot.block), str(slot.bay_label))
		if not err.is_empty():
			return err
	# An RTG command may arrive before its truck command.
	var tt_id := -1
	for id in _ches.keys():
		if str((_ches[id] as Dictionary).get("name", "")) == str(che.get("name", "")):
			tt_id = int(id)
			break
	for id in _active_commands.keys():
		var other: Dictionary = _active_commands[id]
		if not _is_rtg_command(other):
			continue
		if _road_handoffs_pair(tt_id, command, int(id), other):
			var rtg_slot := RtgLayout.parse_yard_slot_code(str(other.get("destination_position_code", "")))
			if not rtg_slot.is_empty():
				var err := _road_bay_alignment(end_code, str(rtg_slot.block), str(rtg_slot.bay_label))
				if not err.is_empty():
					return err
	return ""


func _road_handoffs_pair(tt_id: int, tt_command: Dictionary, rtg_id: int, rtg_command: Dictionary) -> bool:
	if tt_command.get("road") is Dictionary and (tt_command.road as Dictionary).has("cancel_id"):
		return false
	var rtg_h := str(rtg_command.get("handoff_id", ""))
	if not rtg_h.is_empty() and rtg_h == str(tt_command.get("handoff_id", "")):
		return true
	var counterpart := int(rtg_command.get("counterpart_che_id", 0))
	if counterpart <= 0 or counterpart != tt_id:
		return false
	# Different hand-off ids with different containers are different moves.
	var tt_visit := int(tt_command.get("container_visit_id", 0))
	var rtg_visit := int(rtg_command.get("container_visit_id", 0))
	if tt_visit > 0 and rtg_visit > 0:
		return tt_visit == rtg_visit
	return str(tt_command.get("handoff_side", "")) == "giver" and int(tt_command.get("counterpart_che_id", 0)) == rtg_id


func _road_rtg_bay_check(rtg_id: int, metrics: Dictionary) -> String:
	var slot := RtgLayout.parse_yard_slot_code(str(metrics.get("Command/DestinationPositionCode", "")))
	if slot.is_empty():
		return ""
	var rtg_command := {
		"handoff_id": str(metrics.get("Command/HandoffId", "")).strip_edges(),
		"counterpart_che_id": int(metrics.get("Command/CounterpartCheId", 0)),
		"container_visit_id": int(metrics.get("Command/ContainerVisitId", 0)),
	}
	for id in _active_commands.keys():
		var other: Dictionary = _active_commands[id]
		if _is_crane_command(other) or not (other.get("road") is Dictionary):
			continue
		if _road_handoffs_pair(int(id), other, rtg_id, rtg_command):
			var err := _road_bay_alignment(_road_end_code(other.road), str(slot.block), str(slot.bay_label))
			if not err.is_empty():
				return err
	return ""


func _rtg_block_lane(che: Dictionary) -> String:
	if _road_graph == null:
		return ""
	var block := _rtg_block_code(che)
	if not block.is_empty():
		var lane: String = _road_graph.block_lane_for(block)
		if not lane.is_empty():
			return lane
	# Without an explicit block, use the closest block-lane edge.
	var lat := float(che.get("latitude", 0.0))
	var lon := float(che.get("longitude", 0.0))
	var best := ""
	var best_d := 30.0
	for code in _road_graph.edge_order:
		var e: Dictionary = _road_graph.edges_by_code[code]
		var a: Dictionary = _road_graph.nodes_by_id.get(int(e.from), {})
		var b: Dictionary = _road_graph.nodes_by_id.get(int(e.to), {})
		if a.is_empty() or b.is_empty():
			continue
		if _road_graph.lane_role_of_node(str(a.code)) != RouteContract.LANE_ROLE_BLOCK_WORKING:
			continue
		var lane_a: String = _road_graph.lane_of_node(str(a.code))
		if lane_a != _road_graph.lane_of_node(str(b.code)):
			continue
		var ab := RoadGraph.local_offset(float(a.latitude), float(a.longitude), float(b.latitude), float(b.longitude))
		var ap := RoadGraph.local_offset(float(a.latitude), float(a.longitude), lat, lon)
		var t := 0.0
		if ab.length_squared() > 0.0:
			t = clampf(ap.dot(ab) / ab.length_squared(), 0.0, 1.0)
		var d := (ap - ab * t).length()
		if d < best_d:
			best_d = d
			best = lane_a
	if best.is_empty():
		var near: Dictionary = _road_graph.nearest_node(lat, lon, 30.0)
		if not near.is_empty() and _road_graph.lane_role_of_node(str(near.code)) == RouteContract.LANE_ROLE_BLOCK_WORKING:
			return _road_graph.lane_of_node(str(near.code))
	return best


func _collect_road_rtg_states() -> Dictionary:
	var states := {}
	for raw_id in _ches.keys():
		var che_id := int(raw_id)
		var che: Dictionary = _ches[che_id]
		if not _is_rtg_che(che):
			continue
		var lane := _rtg_block_lane(che)
		if lane.is_empty():
			continue
		var gantrying := false
		var over_lane := false
		if _active_commands.has(che_id):
			var cmd: Dictionary = _active_commands[che_id]
			var gantry_end := int(cmd.get("gantry_end_ms", cmd.get("positioned_at_ms", 0)))
			if str(cmd.get("work_state", "")) == RtgStack.GANTRY_TO_BAY and _clock.now_ms < gantry_end:
				var sp_check: Dictionary = cmd.get("spreader", {})
				var resume_held := SpreaderModel.resume_in_progress(sp_check)
				if not resume_held and not _road_traffic.rtg_gantry_blocked_by_truck(che_id, lane, che, cmd, _road_graph, _ches, _active_commands):
					gantrying = true
			var sp: Dictionary = cmd.get("spreader", {})
			if not sp.is_empty():
				var phase := str(sp.get("phase", SpreaderModel.PHASE_IDLE))
				var offset := absf(float(che.get("spreader_offset_m", 0.0)))
				if offset < 2.0 and phase in [
					SpreaderModel.PHASE_HOIST_DOWN_SOURCE,
					SpreaderModel.PHASE_LOCKING,
					SpreaderModel.PHASE_CLEAR_UP,
					SpreaderModel.PHASE_HOIST_UP_LOADED,
					SpreaderModel.PHASE_LOWER,
					SpreaderModel.PHASE_UNLOCKING,
					SpreaderModel.PHASE_HOIST_UP_CLEAR,
				]:
					over_lane = true
		states[che_id] = {
			"lane": lane,
			"latitude": float(che.get("latitude", 0.0)),
			"longitude": float(che.get("longitude", 0.0)),
			"gantrying": gantrying,
			"over_lane": over_lane,
		}
	return states
