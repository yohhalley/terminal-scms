extends SceneTree

## TCL-014a: seed determinism, fixed-step sim clock, QC discharge state machine
## (incl. late TT), HandoffId pairing, command type routing, result outbox and
## MQTT packet-id wrap. TCL-014b: TT -> RTG at BLOCK01-TL, RTG stack to a dummy
## slot (full QC -> TT -> RTG chain). Runs without a broker or OES.
##
##   ../../.github/scripts/run-godot-test.sh 600 tests/unit/test_headless_sim.gd

const HeadlessSimulator = preload("res://source/headless/HeadlessSimulator.gd")
const SimClock = preload("res://source/headless/SimClock.gd")
const SimRandom = preload("res://source/headless/SimRandom.gd")
const SimIds = preload("res://source/headless/SimIds.gd")
const QcDischarge = preload("res://source/headless/QcDischarge.gd")
const RtgStack = preload("res://source/headless/RtgStack.gd")
const RtgLayout = preload("res://source/headless/RtgLayout.gd")
const SimTiming = preload("res://source/headless/SimTiming.gd")
const FaultInject = preload("res://source/headless/FaultInject.gd")
const MQTTClient = preload("res://addons/mqtt/mqtt.gd")

const SESSION_ID := "11111111-1111-4111-8111-111111111111"
const SITE_ID := "22222222-2222-4222-8222-222222222222"
const QC_ID := 1
const TT_ID := 2
const QC_LAT := 41.35
const QC_LON := 2.17
const HANDOFF_ID := "55555555-5555-4555-8555-555555555555"
const RTG_ID := 3
## Block transfer lane BLOCK01-TL = the TT leg's destination.
const BLOCK_LAT := QC_LAT + 0.001
const HANDOFF_ID_2 := "66666666-6666-4666-8666-666666666666"
const HANDOFF_ID_WRONG := "77777777-7777-4777-8777-777777777777"
## Sim-time deadline (Sim/TimeMs units) far beyond every test run.
const COMMAND_EXPIRES_AT_SIM_MS := 86400000

var _failed := false
var _command_counter := 0


class FakeSparkplugManager:
	extends Node
	var calls: Array = []
	var connected := true
	## QoS 1 packet ids as the real manager hands them out (PUBACK simulated by the test).
	var last_packet_id := 0
	var _next_packet_id := 0
	## Test hook: called with (device_id, metrics) right before a result is recorded as published.
	var on_result := Callable()

	func is_broker_connected():
		return connected

	func publish_device_birth(device_id: String, metrics: Array = []):
		calls.append(["DBIRTH", device_id, metrics])
		return true

	func publish_device_data(device_id: String, metrics: Array):
		calls.append(["DDATA", device_id, metrics])
		return true

	func publish_device_result(device_id: String, metrics: Array):
		if not connected:
			return false
		_next_packet_id = _next_packet_id % 65535 + 1
		last_packet_id = _next_packet_id
		if on_result.is_valid():
			on_result.call(device_id, metrics)
		calls.append(["RESULT", device_id, metrics, last_packet_id])
		return true

	func publish_device_death(device_id: String):
		calls.append(["DDEATH", device_id, []])
		return true


var _saved_profile := "fast"

func _initialize():
	_test_harness_sets_fast_profile()
	_test_seed_determinism()
	_test_result_ids()
	_test_sim_clock()
	_test_qc_state_machine_tt_early()
	_test_qc_state_machine_tt_late()
	_test_qc_state_machine_no_show_and_cancel()
	_test_sim_qc_tt_late_end_to_end()
	_test_sim_qc_tt_early_end_to_end()
	_test_sim_replay_same_seed()
	_test_command_type_routing()
	_test_handoff_id_rules()
	_test_cancel_releases_che()
	_test_periodic_ddata_carries_sim_time()
	_test_command_expiry_uses_sim_time()
	_test_sim_tt_no_show_then_cancel()
	_test_configurable_qc_waits()
	_test_result_outbox_replays_in_order()
	_test_results_pending_until_puback()
	_test_duplicate_dcmd_replays_same_result()
	_test_carrying_metric_name()
	_test_handoff_completed_fields()
	_test_node_birth_metrics()
	_test_failure_reason_codes()
	_test_device_id_mapping()
	_test_mqtt_packet_id_wraps()
	_test_rtg_state_machine()
	_test_w4_starts_at_ready_to_pick()
	_test_rtg_positioning_before_w4_d058()
	_test_chain_happy_path_d016()
	_test_rtg_commanded_slot()
	_test_chain_late_tt_at_rtg()
	_test_chain_rtg_cancel()
	_test_chain_determinism()
	_test_chain_wrong_handoff_id()
	_test_no_show_switch_default_on()
	_test_rtg_rules_and_config()
	_test_assign_handoff_echoes_h2_lane()
	_test_bootstrap_block_code_drives_rtg_check()
	_test_d128_a_destination_block_refused()
	_test_d128_b_block_check_metric()
	_test_d128_c_unknown_block_refused()
	_test_d129_unreadable_lane_refused()
	_test_d132_rtg_slot_fail_closed()
	_test_d132_rtg_start_refusal_branch()
	# TCL-034: timing profiles, W2/W3 no-shows, leg stall clock, margins.
	_test_hold_derived_from_cycle()
	_test_import_spec_cycle_matches_constants()
	_test_timing_profiles_and_precedence()
	_test_timing_env_precedence()
	_test_fast_profile_steps_capped()
	_test_profile_determinism()
	_test_timing_margins_both_profiles()
	_test_tt_waits_for_qc_no_show_w2()
	_test_realistic_hold_is_not_a_w2_no_show()
	_test_tt_waits_for_rtg_no_show_w3()
	_test_same_tick_giver_first_w3_w4()
	_test_same_tick_giver_first_w1_w2()
	_test_receiver_due_first_giver_not_yet()
	_test_leg_stall_clock()
	_test_no_show_paths_do_not_stall()
	# TCL-011 rev 2 (B1): the stall clock runs only in motion/work states.
	_test_stall_paused_in_manual_dispatch_wait()
	_test_stall_fires_while_moving()
	_test_stall_fires_while_working()
	_test_stall_paused_in_no_show_waits()
	_test_stall_closes_pending_handoff()
	_test_retired_rtg_key_only_warns()
	# TCL-034e (D-053): one global no-show switch, one clock per waiting period.
	_test_no_show_switch_parsing()
	_test_no_show_switch_off_all_waits()
	_test_no_show_clock_restarts_per_period()
	_test_no_show_repeats_while_waiting()
	_test_margins_skip_no_show_when_off()
	# S6: checkpoint throttling (coalesced writes, write-ahead, cached journal text).
	_test_checkpoint_writes_are_throttled()
	_test_checkpoint_throttling_uses_the_batch_flag()
	_test_checkpoint_is_written_before_result_goes_out()
	_test_checkpoint_json_matches_stringify()
	_test_checkpoint_restart_after_throttling()
	_test_checkpoint_flush_at_end_of_simulation_step()
	_test_checkpoint_flush_at_end_of_dcmd()
	_test_checkpoint_flush_on_exit_tree()
	_test_checkpoint_stats_for_live_runs()
	# D-056 GD-1 (tcl-002.5): hand-off skip W1 to W4.
	_test_skip_contract_pins_and_golden_ids()
	_test_skip_w1_to_w4_switch_on()
	_test_skip_w1_to_w4_switch_off()
	_test_skip_tie_wait_beats_absent_stall()
	_test_skip_determinism_same_seed_and_order()
	_test_skip_not_applicable_names_both_directions()
	_test_skip_not_applicable_no_counterpart_both_switch_states()
	_test_skip_not_applicable_tt_without_source_position()
	_test_skip_not_applicable_absent_in_other_state()
	_test_skip_atomic_single_checkpoint()
	_test_skip_restart_before_checkpoint_replays_identically()
	_test_skip_restart_after_checkpoint_does_not_rerun()
	_test_skip_none_without_timeout()
	_test_skip_cancel_after_skip()
	# D-056 GD-3: test-only fault injection (SIMULATOR_FAULT_INJECT).
	_test_fault_inject_parse()
	_test_fault_inject_fast_profile_only()
	_test_fault_inject_nbirth_and_env()
	_test_fault_inject_unset_is_a_noop()
	_test_fault_inject_frozen_window()
	_test_fault_inject_freeze_tt_w1()
	_test_fault_inject_freeze_tt_mid_leg_stalls()
	_test_fault_inject_freeze_qc_w2()
	_test_fault_inject_freeze_rtg_w3()
	_test_fault_inject_frozen_che_is_skipped_w1_to_w4()
	_test_fault_inject_frozen_che_skip_is_not_applicable_keeps_no_show()
	_test_fault_inject_normal_pairing_excludes_frozen_che()
	_test_fault_inject_frozen_che_stall_skips()
	# POL-14 groundwork (D-102): 10 moves, 1 QC, 2 TTs, 1 RTG, auto-dispatch style.
	_test_d102_ten_moves_two_tts()
	# D-056 GD-2: stall skip, five phases (v0.3 §2.2).
	_test_stall_skip_tt_drive_to_source()
	_test_stall_skip_qc_cycle()
	_test_stall_skip_rtg_positioning()
	_test_stall_skip_tt_drive_to_destination()
	_test_stall_skip_rtg_drop()
	_test_stall_skip_counterpart_guard_gd_n4()
	_test_stall_skip_two_legs_same_handoff_one_tick()
	_test_stall_skip_manual_dispatch_gap_raises_nothing()
	_test_stall_skip_not_applicable_keeps_failed()
	_test_stall_skip_determinism_same_seed_and_order()
	_test_stall_skip_restart_before_checkpoint_replays_identically()
	# QA-1 / D-103 #1 (F1): documenting test, today's real-failure path (v0.3 §2.3).
	_test_d103_f1_real_failure_box_cleared()
	_cleanup_state_file()
	if not _failed:
		print("Headless simulation checks passed")
	quit(1 if _failed else 0)


# --- seed -------------------------------------------------------------------

func _test_seed_determinism():
	var a = SimRandom.new(42)
	var b = SimRandom.new(42)
	var c = SimRandom.new(43)
	var seq_a: Array = []
	var seq_b: Array = []
	var seq_c: Array = []
	for leg in range(20):
		for index in range(2):
			seq_a.append(a.draw_wait_s("QC01", "leg:%d" % leg, index, 10, 30))
			seq_b.append(b.draw_wait_s("QC01", "leg:%d" % leg, index, 10, 30))
			seq_c.append(c.draw_wait_s("QC01", "leg:%d" % leg, index, 10, 30))
	_assert(seq_a == seq_b, "Same seed must give the same wait sequence")
	_assert(seq_a != seq_c, "A different seed must change the wait sequence")
	for value in seq_a:
		_assert(typeof(value) == TYPE_INT and value >= 10 and value <= 30, "Waits must be whole seconds in 10..30")
	# Per-draw derivation: a draw does not depend on draws made before it.
	var fresh = SimRandom.new(42)
	_assert(fresh.draw_wait_s("QC01", "leg:7", 1, 10, 30) == seq_a[15], "A draw must not depend on earlier draws")
	_assert(fresh.draw_wait_s("QC01", "leg:7", 1, 10, 30) == seq_a[15], "Repeating a draw must give the same value")
	# Both bounds are reachable (uniform inclusive) over many keys.
	var seen := {}
	for leg in range(400):
		seen[a.draw_wait_s("CHE_9", "leg:%d" % leg, 0, 10, 30)] = true
	_assert(seen.has(10) and seen.has(30) and seen.size() == 21, "All 21 whole-second values 10..30 must be drawable")
	_assert(SimRandom.parse_seed("123") == 123, "Integer seed text must parse")
	_assert(SimRandom.parse_seed("abc", 7) == 7, "Invalid seed text must fall back")
	_assert(SimRandom.fnv1a32("a") == 0xe40c292c, "FNV-1a must match the reference value")


## S15-1: Result/Id = uuid5(NS_TCL002, "{Session/Id}:{Sim/EventSeq}") (contract §5.2).
## Reference values from Python: uuid.uuid5(uuid.UUID(NS_TCL002), f"{session}:{seq}").
func _test_result_ids():
	var uuid = RegEx.new()
	uuid.compile("^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
	_assert(SimRandom.NS_TCL002 == SimRandom.uuid5("6ba7b811-9dad-11d1-80b4-00c04fd430c8", "urn:scms:contract:tcl-002:result-id"), "NS_TCL002 is uuid5(NAMESPACE_URL, urn:scms:contract:tcl-002:result-id)")
	var id_a = SimRandom.result_id(SESSION_ID, 3)
	_assert(uuid.search(id_a) != null, "Result ids are UUID v5 (RFC 4122 variant): %s" % id_a)
	_assert(id_a == "7d422a93-a77f-54c7-9a08-c1970096d39d", "Result/Id matches Python uuid5 for seq 3: %s" % id_a)
	_assert(SimRandom.result_id(SESSION_ID, 4) == "653ce639-35c3-5a62-bfd0-b42e91905699", "Result/Id matches Python uuid5 for seq 4")
	_assert(SimRandom.result_id("99999999-1111-4111-8111-111111111111", 3) != id_a, "A new Session/Id gives new ids")
	var simulator = _new_simulator(1, QC_LAT)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	for item in _results(simulator):
		_assert(str(item.m["Command/Result/Id"]) == SimRandom.result_id(SESSION_ID, int(item.m["Sim/EventSeq"])), "Published Result/Id is uuid5(Session/Id:EventSeq)")
	_free_simulator(simulator)


# --- clock ------------------------------------------------------------------

func _test_sim_clock():
	var clock = SimClock.new(100, 1.0)
	_assert(clock.steps_for_real_delta(0.05) == 0, "Half a step of real time must not run a step")
	_assert(clock.steps_for_real_delta(0.05) == 1, "Accumulated real time must run one step")
	_assert(clock.now_ms == 0, "steps_for_real_delta must not advance the clock itself")
	clock.step()
	_assert(clock.now_ms == 100, "A step must advance sim time by the fixed step")
	var fast = SimClock.new(100, 50.0)
	_assert(fast.steps_for_real_delta(1.0) == 500, "x50 must run 500 x 100 ms steps per real second")
	var odd_frames = SimClock.new(100, 1.0)
	var total := 0
	for frame in [0.016, 0.017, 0.033, 0.25, 0.684]:
		total += odd_frames.steps_for_real_delta(frame)
	_assert(total == 10, "Irregular frames must sum to whole steps of real time")
	var stalled = SimClock.new(100, 50.0)
	_assert(stalled.steps_for_real_delta(60.0) == SimClock.MAX_STEPS_PER_FRAME, "A stalled frame must be capped")
	_assert(stalled.steps_for_real_delta(0.0) == 0, "The dropped backlog must not run later")
	clock.restore(123400)
	_assert(clock.now_ms == 123400, "Restore must set sim time")
	_assert(is_equal_approx(SimClock.new(250, 1.0).step_seconds(), 0.25), "Step seconds must follow the fixed step")
	_assert(SimClock.new(100, 0.0).time_scale >= 0.01, "Time scale must stay positive")


# --- pure QC state machine ---------------------------------------------------

func _qc_command() -> Dictionary:
	return {"command_id": "c", "container_visit_id": 101, "transfer_position_id": 112, "handoff_id": HANDOFF_ID}


func _names(events: Array) -> Array:
	var names: Array = []
	for item in events:
		names.append(str(item.event))
	return names


func _test_qc_state_machine_tt_early():
	var command = _qc_command()
	var events = QcDischarge.start(command, 1000, 15000, QcDischarge.DEFAULT_TT_NO_SHOW_TIMEOUT_MS, "fast")
	_assert(_names(events) == ["acknowledged", "started"], "D-135: start emits ack + started only (no pickup before lock)")
	_assert(str(events[0].work_state) == QcDischarge.COMMANDED, "Acknowledged is reported in commanded")
	_assert(command.work_state == QcDischarge.HOLDING and int(command.load_container_visit_id) == 0, "QC not carrying before twistlock lock")
	_assert(int(command.wait_until_ms) == 0, "D-152: no fixed hold deadline")
	_assert(QcDischarge.step(command, 2000, 7).is_empty(), "No pickup before the landing and lock end")
	var lock_events = QcDischarge.step(command, 2100, 7)
	_assert(_names(lock_events) == ["container_picked_up"] and int(command.load_container_visit_id) == 101, "D-135: container_picked_up fires on twistlock lock")
	_assert(QcDischarge.step(command, 3200, 7).is_empty(), "No deposit before unlock")
	events = QcDischarge.step(command, 3300, 7)
	_assert(_names(events) == ["handoff_completed"] and not QcDischarge.is_finished(command), "D-152: deposit at unlock; QC stays active for the final clear")
	events = QcDischarge.step(command, 3600, 0)
	_assert(_names(events) == ["completed"], "D-152: completed at the end of the final clear")
	_assert(int(command.get("final_park_height_m", 0) * 10) == 216, "Normal completion parks at h_top")
	var position_events = _qc_command()
	QcDischarge.start(position_events, 0, 0, QcDischarge.DEFAULT_TT_NO_SHOW_TIMEOUT_MS, "fast")
	events = QcDischarge.step(position_events, 2600, 7)
	_assert(_names(events) == ["container_picked_up", "handoff_completed", "completed"], "One long step keeps the event order")
	_assert(int(events[1].position_id) == 112 and int(events[2].counterpart_che_id) == 7, "Deposit reports position and TT")
	_assert(str(events[1].get("handoff_role", "")) == "giver", "QC is the giver in discharge")
	_assert(QcDischarge.is_finished(command) and int(command.load_container_visit_id) == 0, "QC ends empty in done")
	_assert(not QcDischarge.new().has_method("picking"), "No picking phase exists")


func _test_qc_state_machine_tt_late():
	var command = _qc_command()
	QcDischarge.start(command, 0, 10000)
	var d: Dictionary = command.spreader.durations_ms
	var lane := 0
	for phase in ["trolley_to_source", "hoist_down_source", "locking", "clear_up", "traverse"]:
		lane += int(d[phase])
	_assert(_names(QcDischarge.step(command, lane - 100, 0)) == ["container_picked_up"], "Pickup at lock before the lane")
	var events = QcDischarge.step(command, lane, 0)
	_assert(_names(events) == ["waiting_for_handoff"], "QC reaches the lane without a TT and waits")
	_assert(command.work_state == QcDischarge.WAITING_FOR_TT and int(command.wait_until_ms) == 0, "QC enters waiting_for_tt")
	_assert(QcDischarge.step(command, lane + 20000, 0).is_empty(), "QC keeps waiting while no TT is ready")
	var arrival = lane + 20100
	events = QcDischarge.step(command, arrival, 9)
	_assert(_names(events) == ["handoff_resumed"], "Late TT resumes lowering")
	events = QcDischarge.step(command, arrival + int(d["lower"]) + int(d["unlocking"]), 9)
	_assert(_names(events) == ["handoff_completed"], "Deposit after lowering and unlocking onto the late TT")
	events = QcDischarge.step(command, arrival + int(d["lower"]) + int(d["unlocking"]) + int(d["hoist_up_clear"]), 9)
	_assert(_names(events) == ["completed"] and int(events[0].counterpart_che_id) == 9, "Completion names the TT")


func _test_qc_state_machine_no_show_and_cancel():
	var command = _qc_command()
	QcDischarge.start(command, 0, 10000, 300000, "fast")
	_assert(_names(QcDischarge.step(command, 10000, 0)) == ["container_picked_up", "waiting_for_handoff"], "QC emits pickup and waits for the TT")
	_assert(QcDischarge.step(command, 309900, 0).is_empty(), "No time-out before 300 s of waiting")
	var events = QcDischarge.step(command, 310000, 0)
	_assert(_names(events) == ["handoff_timed_out"], "D-013: handoff_timed_out after 300 s sim time in waiting_for_tt")
	_assert(command.work_state == QcDischarge.WAITING_FOR_TT and int(command.load_container_visit_id) == 101, "QC keeps the container after the time-out")
	_assert(QcDischarge.step(command, 400000, 0).is_empty(), "QcDischarge alone emits handoff_timed_out once (D-059 repeats come from the simulator)")
	_assert(QcDischarge.step(command, 410000, 9).is_empty(), "A TT arriving after the time-out gets no transfer")
	events = QcDischarge.cancel(command)
	_assert(_names(events) == ["cancelled"] and str(events[0].work_state) == QcDischarge.IDLE, "Cancel emits cancelled in idle")
	_assert(command.work_state == QcDischarge.IDLE and int(command.load_container_visit_id) == 0, "Cancel clears the container from the QC")
	var disabled = _qc_command()
	QcDischarge.start(disabled, 0, 1000, 60000, "fast")
	QcDischarge.step(disabled, 1800, 0)
	_assert(_names(QcDischarge.step(disabled, 61800, 0)) == ["handoff_timed_out"], "The no-show timeout is configurable")


# --- simulator end to end ------------------------------------------------------

func _new_simulator(run_seed: int, tt_lat: float) -> HeadlessSimulator:
	_cleanup_state_file()
	var simulator = HeadlessSimulator.new()
	var fake = FakeSparkplugManager.new()
	simulator._session_id = SESSION_ID
	simulator._site_id = SITE_ID
	simulator._configuration_revision = 7
	simulator._configuration_checksum = "checksum-7"
	simulator._mqtt._manager = fake
	simulator._mqtt._connected = true
	simulator._mqtt_connected = true
	simulator._random = SimRandom.new(run_seed, "test-run")
	simulator._clock = SimClock.new(100, 1.0)
	simulator._start_epoch_ms = 1764583200000
	# The default profile is realistic (D-039); unit tests run the profile the
	# harness sets (SIMULATOR_TIMING_PROFILE=fast, see _test_harness_sets_fast_profile).
	simulator.configure_timing_profile(_harness_profile())
	simulator._ches = {
		QC_ID: _che(QC_ID, "QC01", QC_LAT, QC_LON),
		TT_ID: _che(TT_ID, "TT01", tt_lat, QC_LON),
	}
	return simulator


func _harness_profile() -> String:
	var value = OS.get_environment("SIMULATOR_TIMING_PROFILE")
	return value if not value.is_empty() else _saved_profile


## CI, the harness (run-godot-test.sh) and the broker job must pass
## SIMULATOR_TIMING_PROFILE=fast explicitly: the built-in default is realistic.
func _test_harness_sets_fast_profile():
	_saved_profile = OS.get_environment("SIMULATOR_TIMING_PROFILE")
	_assert(_saved_profile == "fast", "The test harness passes SIMULATOR_TIMING_PROFILE=fast (got '%s')" % _saved_profile)
	_assert(SimTiming.DEFAULT_PROFILE == "realistic", "Built-in default profile is realistic (D-039)")


func _che(id: int, name: String, lat: float, lon: float) -> Dictionary:
	return {
		"pk": id, "name": name, "powered_on": true, "working": false, "is_available": true,
		"is_dispatched": false, "is_in_maintenance": false, "latitude": lat, "longitude": lon,
	}


func _free_simulator(simulator):
	var fake = simulator._mqtt._manager
	simulator._mqtt.free()
	simulator._bootstrap.free()
	simulator.free()
	fake.free()
	_cleanup_state_file()


func _cleanup_state_file():
	DirAccess.remove_absolute(ProjectSettings.globalize_path("user://simulation_runtime_state.json"))


func _command(che_id: int, extra: Dictionary) -> Dictionary:
	_command_counter += 1
	var metrics = {
		"Command/Id": "33333333-3333-4333-8333-%012d" % _command_counter,
		"Command/CheId": che_id,
		"Command/SessionId": SESSION_ID,
		"Command/SiteId": SITE_ID,
		"Command/ConfigurationRevision": 7,
		"Command/ExpiresAtMs": COMMAND_EXPIRES_AT_SIM_MS,
		"Command/AssignmentId": "44444444-4444-4444-8444-444444444444",
	}
	for key in extra:
		metrics[key] = extra[key]
	return metrics


func _send(simulator, che_id: int, metrics: Dictionary):
	var device_id = SimIds.device_id_for(che_id, simulator._ches)
	simulator._on_sparkplug_command("spBv1.0/G/DCMD/N/%s" % device_id, "DCMD", device_id, metrics)


func _qc_metrics() -> Dictionary:
	return {
		"Command/Type": "qc_discharge", "Command/OrderId": 41, "Command/LegId": 4101,
		"Command/ContainerVisitId": 101, "Command/ContainerNumber": "QZXU1234568",
		"Command/HandoffId": HANDOFF_ID, "Command/CounterpartCheId": TT_ID,
		"Command/DestinationInventoryPositionId": 112, "Command/MoveKind": "discharge",
	}


func _tt_metrics() -> Dictionary:
	return {
		"Command/Type": "execute_order_leg", "Command/OrderId": 41, "Command/LegId": 4102,
		"Command/ContainerVisitId": 101, "Command/HandoffId": HANDOFF_ID, "Command/CounterpartCheId": QC_ID,
		"Command/SourcePositionId": 112, "Command/SourceLatitude": QC_LAT, "Command/SourceLongitude": QC_LON,
		"Command/DestinationLatitude": QC_LAT + 0.001, "Command/DestinationLongitude": QC_LON,
		"Command/DestinationInventoryPositionId": 900,
	}


func _run_steps(simulator, max_steps: int):
	for _i in range(max_steps):
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())
		if simulator._active_commands.is_empty():
			return


## Decoded command results in publish order: [{device, metrics by name}].
func _results(simulator) -> Array:
	var out: Array = []
	for call in simulator._mqtt._manager.calls:
		if str(call[0]) != "RESULT":
			continue
		var by_name := {}
		for metric in call[2]:
			by_name[str(metric.name)] = metric.value
		out.append({"device": str(call[1]), "m": by_name})
	return out


func _events_of(results: Array, device: String) -> Array:
	var names: Array = []
	for item in results:
		if item.device == device:
			names.append(str(item.m["Command/Result/Event"]))
	return names


func _find(results: Array, device: String, event: String) -> Dictionary:
	for item in results:
		if item.device == device and str(item.m["Command/Result/Event"]) == event:
			return item.m
	return {}


func _test_sim_qc_tt_late_end_to_end():
	# TT starts 400 m away at 4 m/s: it reaches the QC after ~100 s, after the hold wait (fast: <= 5 s).
	var simulator = _new_simulator(42, QC_LAT - 0.0036)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(simulator._active_commands.size() == 2, "QC and TT commands must both be accepted")
	_run_steps(simulator, 3000)
	_assert(simulator._active_commands.keys() == [TT_ID], "QC finishes; the TT keeps its leg (%s)" % [simulator._active_commands.keys()])
	_assert(_tt_phase(simulator) == "at_destination_waiting", "TCL-014b: the loaded TT waits at the block lane for the RTG")
	var results = _results(simulator)
	var qc_events = _events_of(results, "QC01")
	_assert(qc_events == [
		"acknowledged", "started", "container_picked_up", "waiting_for_handoff", "handoff_resumed",
		"handoff_completed", "completed",
	], "Late TT: QC event order: %s" % [qc_events])
	var tt_events = _events_of(results, "TT01")
	_assert(tt_events == [
		"acknowledged", "started", "arrived_at_source", "waiting_for_handoff",
		"handoff_completed", "arrived_at_destination",
	], "Late TT: TT event order: %s" % [tt_events])
	var picked = _find(results, "QC01", "container_picked_up")
	var waiting = _find(results, "QC01", "waiting_for_handoff")
	var arrived = _find(results, "TT01", "arrived_at_source")
	_assert(not _events_of(results, "QC01").has("container_dropped"), "A hand-off giver never publishes container_dropped")
	var dropped = _find(results, "QC01", "handoff_completed")
	var pick_ms = int(picked["Sim/TimeMs"])
	var started_ms = int(_find(results, "QC01", "started")["Sim/TimeMs"])

	_assert(pick_ms > started_ms and pick_ms <= 1200, "D-135: container_picked_up fires after twistlock lock (%s ms)" % pick_ms)
	_assert(str(picked.get("Command/Result/Source", "")) == "VESSEL", "T-007: the container appears from source VESSEL")
	_assert(int(waiting["Sim/TimeMs"]) == started_ms + 1800, "QC waits for the TT when the loaded spreader reaches the lane")
	_assert(int(dropped["Sim/TimeMs"]) == int(arrived["Sim/TimeMs"]) + 500, "Deposit must happen after lowering and unlocking onto the late TT")
	_assert(int(dropped["Command/Result/PositionId"]) == 112, "handoff_completed must carry the transfer PositionId")
	_assert(int(dropped["Command/Result/ContainerVisitId"]) == 101, "Results must carry ContainerVisitId")
	_assert(int(dropped["Command/Result/CounterpartCheId"]) == TT_ID, "QC deposit must name the TT")
	_assert(str(dropped["Command/Result/ContainerNumber"]) == "QZXU1234568", "Results echo the container number")
	_assert(str(dropped["Command/Result/MoveKind"]) == "discharge", "MoveKind is echoed back unchanged")
	_assert(str(dropped["Session/Id"]) == SESSION_ID, "Session/Id must be on every result")
	_assert(int(dropped["Event/TimeMs"]) == 1764583200000 + int(dropped["Sim/TimeMs"]), "Event/TimeMs = StartEpochMs + Sim/TimeMs")
	var qc_handoff = _find(results, "QC01", "handoff_completed")
	var tt_handoff = _find(results, "TT01", "handoff_completed")
	_assert(str(qc_handoff["Command/Result/HandoffId"]) == HANDOFF_ID and str(tt_handoff["Command/Result/HandoffId"]) == HANDOFF_ID, "Both sides report the HandoffId")
	_assert(str(qc_handoff["Command/Result/HandoffRole"]) == "giver", "QC handoff role is giver")
	_assert(str(tt_handoff["Command/Result/HandoffRole"]) == "receiver", "TT handoff role is receiver")
	_assert(int(tt_handoff["Command/Result/CounterpartCheId"]) == QC_ID, "TT handoff names the QC")
	_assert(str(_find(results, "QC01", "acknowledged")["Work/State"]) == "commanded", "Acknowledged is published in commanded")
	_assert(str(waiting["Work/State"]) == "waiting_for_tt", "QC Work/State waiting_for_tt")
	_assert(str(_find(results, "QC01", "completed")["Work/State"]) == "done", "QC Work/State done on completion")
	var seqs: Array = []
	for item in results:
		seqs.append(int(item.m["Sim/EventSeq"]))
	var sorted_seqs = seqs.duplicate()
	sorted_seqs.sort()
	_assert(seqs == sorted_seqs and seqs.size() == results.size(), "Sim/EventSeq must increase in publish order")
	_assert(not bool(simulator._ches[QC_ID].working) and bool(simulator._ches[QC_ID].is_available), "QC is idle again")
	_free_simulator(simulator)


func _test_sim_qc_tt_early_end_to_end():
	# TT starts at the transfer point: it is ready before the hold wait ends, so the QC never waits.
	var simulator = _new_simulator(7, QC_LAT)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_steps(simulator, 3000)
	var results = _results(simulator)
	_assert(not _events_of(results, "QC01").has("waiting_for_handoff"), "Early TT: QC must not wait")
	var started = _find(results, "QC01", "started")
	var dropped = _find(results, "QC01", "handoff_completed")
	_assert(int(dropped["Sim/TimeMs"]) == int(started["Sim/TimeMs"]) + 2300, "Early TT: deposit at unlock from started")
	_assert(int(_find(results, "QC01", "completed").get("Sim/TimeMs", -1)) == int(started["Sim/TimeMs"]) + 2600, "Early TT: completed after the final clear")
	_assert(not simulator._active_commands.has(QC_ID), "Early TT: the QC command finishes")
	_free_simulator(simulator)


func _trace(run_seed: int) -> Array:
	var simulator = _new_simulator(run_seed, QC_LAT - 0.0036)
	_command_counter = 100
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_steps(simulator, 3000)
	var trace: Array = []
	for item in _results(simulator):
		trace.append([item.device, item.m["Command/Result/Event"], int(item.m["Sim/TimeMs"]), item.m["Command/Result/Id"]])
	_free_simulator(simulator)
	return trace


func _test_sim_replay_same_seed():
	var first = _trace(1234)
	var second = _trace(1234)
	var other = _trace(4321)
	_assert(not first.is_empty() and first == second, "Same seed and inputs must replay the same events, times and ids")
	_assert(first == other, "D-152: QC timing and result ids do not depend on the seed")


# --- command routing and validation ---------------------------------------------

func _last_result(simulator) -> Dictionary:
	var results = _results(simulator)
	return results[-1].m if not results.is_empty() else {}


func _test_command_type_routing():
	var simulator = _new_simulator(1, QC_LAT)
	var legacy = _command(TT_ID, {"Command/DestinationLatitude": QC_LAT + 0.001, "Command/DestinationLongitude": QC_LON})
	_send(simulator, TT_ID, legacy)
	_assert(simulator._active_commands.has(TT_ID), "A DCMD without Command/Type stays execute_order_leg")
	_assert(str(simulator._active_commands[TT_ID].command_type) == "execute_order_leg", "Legacy type is execute_order_leg")
	_assert(not simulator._active_commands[TT_ID].has("tt_phase"), "Legacy commands keep legacy movement")
	_send(simulator, QC_ID, _command(QC_ID, {"Command/Type": "qc_load", "Command/HandoffId": "h"}))
	var last = _last_result(simulator)
	_assert(str(last["Command/Result/Event"]) == "failed" and str(last["Command/Result/Reason"]) == "unsupported_command_type" and str(last["Command/Result/Detail"]) == "Unsupported command type: qc_load", "Unknown types are rejected with the contract code; text in Detail")
	_assert(not simulator._active_commands.has(QC_ID), "A rejected type creates no action")
	var no_handoff = _qc_metrics()
	no_handoff.erase("Command/HandoffId")
	_send(simulator, QC_ID, _command(QC_ID, no_handoff))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "handoff_id_missing", "qc_discharge needs a HandoffId")
	var bad_number = _qc_metrics()
	bad_number["Command/ContainerNumber"] = "MSC-1234"
	_send(simulator, QC_ID, _command(QC_ID, bad_number))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "container_number_invalid", "Malformed container numbers are rejected")
	_assert(HeadlessSimulator.is_container_number_format("QZXU1234568"), "A well-formed container number passes")
	for category in ["J", "Z"]:
		_assert(HeadlessSimulator.is_container_number_format("QZX%s1234568" % category), "ISO 6346 category %s passes" % category)
	_assert(not HeadlessSimulator.is_container_number_format("QZXR1234568"), "Category R is rejected (contract [UJZ])")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_assert(simulator._active_commands.has(QC_ID), "A valid qc_discharge is accepted")
	_free_simulator(simulator)


func _test_handoff_id_rules():
	var simulator = _new_simulator(1, QC_LAT - 0.0036)
	simulator._ches[3] = _che(3, "TT02", QC_LAT - 0.0036, QC_LON)
	simulator._ches[4] = _che(4, "QC02", QC_LAT, QC_LON)
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	var second_tt = _tt_metrics()
	second_tt["Command/CounterpartCheId"] = QC_ID
	_send(simulator, 3, _command(3, second_tt))
	_assert(not simulator._active_commands.has(3), "A second receiver for the same HandoffId is rejected")
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "handoff_already_active" and str(_last_result(simulator)["Command/Result/Detail"]).contains("HandoffId"), "A held HandoffId is handoff_already_active (contract §3.2)")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, 4, _command(4, _qc_metrics()))
	_assert(simulator._active_commands.has(QC_ID) and not simulator._active_commands.has(4), "A second giver for the same HandoffId is rejected")
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "handoff_already_active", "A TT holds one handoff at a time (handoff_already_active)")
	# Pairing is by HandoffId, not by container: a TT with the same container but another HandoffId is never used.
	var simulator2 = _new_simulator(1, QC_LAT)
	var other_tt = _tt_metrics()
	other_tt["Command/HandoffId"] = "66666666-6666-4666-8666-666666666666"
	var qc = _qc_metrics()
	qc.erase("Command/CounterpartCheId")
	_send(simulator2, QC_ID, _command(QC_ID, qc))
	_send(simulator2, TT_ID, _command(TT_ID, other_tt))
	_run_steps(simulator2, 1200)
	_assert(simulator2._active_commands.has(QC_ID), "QC must keep waiting when only a TT with another HandoffId is present")
	_assert(str(simulator2._active_commands[QC_ID].work_state) == "waiting_for_tt", "QC waits for its own HandoffId")
	_free_simulator(simulator2)
	_free_simulator(simulator)


func _cancel(che_id: int, target_id := "") -> Dictionary:
	var extra = {"Command/Type": "cancel"}
	if not target_id.is_empty():
		extra["Command/CancelCommandId"] = target_id
	return _command(che_id, extra)


func _test_cancel_releases_che():
	var simulator = _new_simulator(1, QC_LAT - 0.0036)
	var leg = _command(TT_ID, {"Command/DestinationLatitude": QC_LAT + 0.001, "Command/DestinationLongitude": QC_LON})
	_send(simulator, TT_ID, leg)
	_run_steps(simulator, 10)
	_send(simulator, TT_ID, _cancel(TT_ID, "99999999-9999-4999-8999-999999999999"))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "cancel_target_mismatch", "A cancel for another command is rejected")
	_assert(simulator._active_commands.has(TT_ID), "A rejected cancel leaves the command running")
	var cancel = _cancel(TT_ID, str(leg["Command/Id"]))
	_send(simulator, TT_ID, cancel)
	var last = _last_result(simulator)
	_assert(str(last["Command/Result/Event"]) == "cancelled", "Cancel publishes cancelled")
	_assert(str(last["Command/Result/CommandId"]) == str(leg["Command/Id"]), "cancelled is reported for the cancelled command")
	_assert(str(last["Work/State"]) == "idle" and int(last["Carrying/ContainerVisitId"]) == 0, "Cancelled CHE is idle and empty")
	_assert(not simulator._active_commands.has(TT_ID), "Cancel clears the active command")
	_assert(not bool(simulator._ches[TT_ID].working) and bool(simulator._ches[TT_ID].is_available), "Cancelled CHE is available")
	var next_leg = _command(TT_ID, {"Command/DestinationLatitude": QC_LAT + 0.001, "Command/DestinationLongitude": QC_LON})
	_send(simulator, TT_ID, next_leg)
	_assert(simulator._active_commands.has(TT_ID) and str(simulator._active_commands[TT_ID].command_id) == str(next_leg["Command/Id"]), "The next command after a cancel is accepted")
	var before = _results(simulator).size()
	_send(simulator, TT_ID, cancel)
	_assert(str(_last_result(simulator)["Command/Result/Id"]) == str(last["Command/Result/Id"]), "A redelivered cancel replays the same cancelled result")
	_assert(_results(simulator).size() == before + 1 and simulator._active_commands.has(TT_ID), "A redelivered cancel does not cancel the next command")
	_send(simulator, TT_ID, _cancel(TT_ID))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "cancel_target_missing", "A cancel without a target is rejected")
	_assert(simulator._active_commands.has(TT_ID), "A rejected cancel leaves the next command running")
	_send(simulator, TT_ID, _cancel(TT_ID, str(next_leg["Command/Id"])))
	_assert(str(_last_result(simulator)["Command/Result/Event"]) == "cancelled" and not simulator._active_commands.has(TT_ID), "A cancel naming the active command cancels it")
	_send(simulator, TT_ID, _cancel(TT_ID, "99999999-9999-4999-8999-999999999999"))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "no_active_command", "Cancel on an idle CHE fails cleanly")
	# A TT that already holds the container is emptied by the cancel.
	var simulator2 = _new_simulator(3, QC_LAT)
	_send(simulator2, QC_ID, _command(QC_ID, _qc_metrics()))
	var tt = _command(TT_ID, _tt_metrics())
	_send(simulator2, TT_ID, tt)
	for _i in range(400):
		simulator2._clock.step()
		simulator2._simulation_step(simulator2._clock.step_seconds())
		if not simulator2._active_commands.has(QC_ID):
			break
	_assert(int(simulator2._active_commands[TT_ID].get("load_container_visit_id", 0)) == 101, "TT holds the container after the handoff")
	_send(simulator2, TT_ID, _cancel(TT_ID, str(tt["Command/Id"])))
	_assert(int(_last_result(simulator2)["Carrying/ContainerVisitId"]) == 0 and simulator2._active_commands.is_empty(), "Cancel clears the TT's container")
	_free_simulator(simulator2)
	_free_simulator(simulator)


func _leg(che_id: int, expires_at) -> Dictionary:
	var metrics = _command(che_id, {"Command/DestinationLatitude": QC_LAT + 0.001, "Command/DestinationLongitude": QC_LON})
	if expires_at == null:
		metrics.erase("Command/ExpiresAtMs")
	else:
		metrics["Command/ExpiresAtMs"] = expires_at
	return metrics


func _test_periodic_ddata_carries_sim_time():
	var simulator = _new_simulator(1, QC_LAT)
	simulator._mqtt.session_id = SESSION_ID
	simulator._clock.restore(40000)
	for _i in range(250):
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())
	var samples: Array = []
	for call in simulator._mqtt._manager.calls:
		if str(call[0]) != "DDATA":
			continue
		var by_name := {}
		for metric in call[2]:
			by_name[str(metric.name)] = metric.value
		samples.append(by_name)
	_assert(samples.size() >= 2, "Idle CHE publish periodic DDATA (%s)" % samples.size())
	var previous := -1
	for sample in samples:
		_assert(sample.has("Sim/TimeMs") and str(sample.get("Session/Id", "")) == SESSION_ID, "Periodic DDATA carries Sim/TimeMs and Session/Id")
		_assert(int(sample.get("Sim/TimeMs", -1)) >= 40000 and int(sample.get("Sim/TimeMs", -1)) >= previous, "Sim/TimeMs is the sim clock and never goes back")
		previous = int(sample.get("Sim/TimeMs", -1))
	_assert(int(samples[-1]["Sim/TimeMs"]) - int(samples[0]["Sim/TimeMs"]) == 20000, "Idle cadence is 20 s of sim time")
	_free_simulator(simulator)


func _test_command_expiry_uses_sim_time():
	var simulator = _new_simulator(1, QC_LAT)
	simulator._clock.restore(120000)
	_send(simulator, TT_ID, _leg(TT_ID, 120000))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "command_expired", "ExpiresAtMs at the current Sim/TimeMs is expired")
	_send(simulator, TT_ID, _leg(TT_ID, 60000))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "command_expired", "ExpiresAtMs in the sim past is expired")
	_assert(not simulator._active_commands.has(TT_ID), "Expired commands create no action")
	var wall_now = int(Time.get_unix_time_from_system() * 1000.0)
	_assert(not simulator.is_command_expired({"Command/ExpiresAtMs": 120001}), "A deadline 1 ms after Sim/TimeMs is valid even though it is long past in wall time")
	_assert(wall_now > 120001, "Sanity: the sim deadline is far behind the wall clock")
	_send(simulator, TT_ID, _leg(TT_ID, 120100))
	_assert(simulator._active_commands.has(TT_ID), "A command within its sim-time deadline is accepted")
	_assert(simulator._command_ttl_s == 600, "Default sim command TTL is 600 s")
	_assert(simulator.command_deadline_sim_ms({}) == 120000 + 600000, "Without ExpiresAtMs the deadline is receipt + Sim/Timing/CommandTtlS")
	_assert(simulator.configure_command_ttl("30") and simulator.command_deadline_sim_ms({}) == 150000, "Command TTL is configurable")
	_assert(not simulator.configure_command_ttl("0") and not simulator.configure_command_ttl("x") and simulator._command_ttl_s == 30, "Invalid TTLs are rejected")
	_send(simulator, QC_ID, _leg(QC_ID, null))
	_assert(simulator._active_commands.has(QC_ID), "A DCMD without ExpiresAtMs gets the default sim TTL and is accepted")
	_free_simulator(simulator)


func _test_sim_tt_no_show_then_cancel():
	var simulator = _new_simulator(11, QC_LAT - 0.0036)
	_assert(simulator.configure_tt_no_show_timeout("300"), "A whole-second timeout applies")
	_assert(not simulator.configure_tt_no_show_timeout("0") and not simulator.configure_tt_no_show_timeout("x"), "Invalid timeouts are rejected")
	_assert(simulator._tt_no_show_timeout_s == 300, "Default Sim/Timing/TtNoShowTimeoutS is 300")
	var qc = _command(QC_ID, _qc_metrics())
	_send(simulator, QC_ID, qc)
	var lane_ms = 1800  # D-152: fast placeholder move reaches the QC lane
	for _i in range(3500):
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())
	var results = _results(simulator)
	_assert(_events_of(results, "QC01") == [
		"acknowledged", "started", "container_picked_up", "waiting_for_handoff", "handoff_timed_out",
	], "No-show: QC event order: %s" % [_events_of(results, "QC01")])
	var timed_out = _find(results, "QC01", "handoff_timed_out")
	_assert(int(timed_out["Sim/TimeMs"]) == lane_ms + 300000, "Time-out fires 300 s sim time after the QC reaches the lane")
	_assert(str(timed_out["Command/Result/HandoffId"]) == HANDOFF_ID, "handoff_timed_out carries the HandoffId")
	_assert(str(timed_out["Work/State"]) == "waiting_for_tt" and int(timed_out["Carrying/ContainerVisitId"]) == 101, "QC still holds the container until OES cancels")
	# A TT that shows up after the time-out but before the cancel gets no transfer.
	simulator._ches[TT_ID].latitude = QC_LAT
	var tt = _command(TT_ID, _tt_metrics())
	_send(simulator, TT_ID, tt)
	for _i in range(50):
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())
	_assert(_find(_results(simulator), "QC01", "handoff_completed").is_empty(), "No transfer after handoff_timed_out")
	_send(simulator, QC_ID, _cancel(QC_ID, str(qc["Command/Id"])))
	_send(simulator, TT_ID, _cancel(TT_ID, str(tt["Command/Id"])))
	var qc_cancel = _find(_results(simulator), "QC01", "cancelled")
	_assert(str(qc_cancel.get("Work/State", "")) == "idle" and int(qc_cancel.get("Carrying/ContainerVisitId", -1)) == 0, "OES cancel clears the QC")
	_assert(simulator._active_commands.is_empty(), "Both legs are cancelled")
	var retry = _qc_metrics()
	retry["Command/HandoffId"] = "77777777-7777-4777-8777-777777777777"
	_send(simulator, QC_ID, _command(QC_ID, retry))
	_assert(simulator._active_commands.has(QC_ID), "The QC accepts a new command after the cancel")
	_free_simulator(simulator)


func _test_configurable_qc_waits():
	var simulator = _new_simulator(5, QC_LAT)
	_assert(not simulator.configure_qc_wait("hold", "4", "4"), "D-152: QC hold overrides are ignored")
	_assert(not simulator.configure_qc_wait("hold", "9", "2"), "min > max must be rejected")
	_assert(not simulator.configure_qc_wait("hold", "x", "3"), "Non-integer bounds must be rejected")
	_assert(not simulator.configure_qc_wait("pick", "3", "3"), "D-012: there is no pick wait to configure")
	_assert(simulator._qc_wait_s.keys() == ["hold"] and simulator._qc_wait_s.hold == SimTiming.hold_range(simulator._timing_profile, "qc"), "Ignored ranges keep the cycle bounds")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	var command = simulator._active_commands[QC_ID]
	_assert(not command.has("hold_wait_ms") and int(command.wait_until_ms) == 0, "D-152: QC command has no hold")
	var defaults = HeadlessSimulator.new()
	_assert(defaults._qc_wait_s.hold == _realistic_hold("qc") and defaults._rtg_wait_s.hold == [24, 70], "TCL-034/D-152: built-in default profile realistic (missing-layout RTG bounds [24, 70])")
	defaults._mqtt.free()
	defaults._bootstrap.free()
	defaults.free()
	_free_simulator(simulator)


func _test_result_outbox_replays_in_order():
	var simulator = _new_simulator(2, QC_LAT)
	var fake = simulator._mqtt._manager
	simulator._mqtt_connected = false
	fake.connected = false
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_run_steps(simulator, 400)
	_assert(_results(simulator).is_empty(), "No results go out while disconnected")
	var buffered = simulator._result_outbox.size()
	_assert(buffered >= 3, "Results are buffered while disconnected (%s)" % buffered)
	var restarted = HeadlessSimulator.new()
	restarted._session_id = SESSION_ID
	restarted._site_id = SITE_ID
	restarted._configuration_revision = 7
	restarted._configuration_checksum = "checksum-7"
	restarted._ches = {QC_ID: _che(QC_ID, "QC01", QC_LAT, QC_LON)}
	restarted._load_runtime_state()
	restarted._restore_runtime_state()
	_assert(restarted._result_outbox.size() == buffered, "The outbox survives a same-session restart")
	var lost_ms = simulator._clock.now_ms - restarted._clock.now_ms
	_assert(lost_ms >= 0 and lost_ms <= HeadlessSimulator.SIM_TIME_CHECKPOINT_MS, "Sim time survives a restart within one checkpoint (%s ms lost)" % lost_ms)
	restarted._mqtt.free()
	restarted._bootstrap.free()
	restarted.free()
	fake.connected = true
	simulator._mqtt_connected = true
	simulator._flush_result_outbox()
	var events: Array = []
	var seqs: Array = []
	for item in _results(simulator):
		events.append(str(item.m["Command/Result/Event"]))
		seqs.append(int(item.m["Sim/EventSeq"]))
	_assert(events.size() == buffered and simulator.pending_result_count() == buffered, "Every pending result is replayed after reconnect and stays pending until PUBACK")
	_ack_all(simulator)
	_assert(simulator.pending_result_count() == 0 and simulator._result_outbox.size() == buffered, "PUBACKs clear the pending set; the journal keeps acked entries")
	_assert(events.slice(0, 4) == ["acknowledged", "started", "container_picked_up", "waiting_for_handoff"], "Replay keeps publish order: %s" % [events])
	var sorted_seqs = seqs.duplicate()
	sorted_seqs.sort()
	_assert(seqs == sorted_seqs, "Replayed results keep their EventSeq order")
	_free_simulator(simulator)


## Test PUBACK: acks every in-flight journal entry.
func _ack_all(simulator):
	for item in simulator._result_outbox.duplicate():
		if not bool(item.get("acked", false)) and int(item.get("packet_id", 0)) > 0:
			simulator._on_result_acknowledged(int(item.packet_id))


## B15-2: a result written to the socket is not delivered until its PUBACK. A
## disconnect before the PUBACK resends it (same Result/Id) after reconnect, in
## Sim/EventSeq order, together with results produced while offline.
func _test_results_pending_until_puback():
	var simulator = _new_simulator(2, QC_LAT)
	var fake = simulator._mqtt._manager
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	var first = _results(simulator)
	_assert(first.size() == 2, "D-135: acknowledged and started go out at once (%s)" % first.size())
	_assert(simulator.pending_result_count() == 2, "Results written to the socket stay pending until PUBACK")
	simulator._on_result_acknowledged(int(fake.calls[-2][3]))
	_assert(simulator.pending_result_count() == 1, "A PUBACK acks exactly its own entry")
	simulator._on_result_acknowledged(999)
	_assert(simulator.pending_result_count() == 1, "An unknown packet id acks nothing")
	var acked_ids := {}
	for item in simulator._result_outbox:
		if bool(item.acked):
			acked_ids[str(item.result_id)] = true
	# Connection drops before the other two PUBACKs arrive.
	fake.connected = false
	simulator._on_broker_lost()
	for item in simulator._result_outbox:
		if not bool(item.acked):
			_assert(int(item.packet_id) == 0, "Unacked entries are re-queued on disconnect")
	var before = _results(simulator).size()
	_run_steps(simulator, 400)
	_assert(_results(simulator).size() == before, "Nothing is sent while disconnected")
	var pending = simulator.pending_result_count()
	_assert(pending >= 3, "Offline results join the pending set (%s)" % pending)
	# Restart while offline: the journal and its pending state survive.
	var restarted = HeadlessSimulator.new()
	restarted._session_id = SESSION_ID
	restarted._site_id = SITE_ID
	restarted._configuration_revision = 7
	restarted._configuration_checksum = "checksum-7"
	restarted._ches = {QC_ID: _che(QC_ID, "QC01", QC_LAT, QC_LON)}
	restarted._load_runtime_state()
	restarted._restore_runtime_state()
	_assert(restarted.pending_result_count() == pending, "Pending results survive a restart")
	var all_unsent := true
	for item in restarted._result_outbox:
		if not bool(item.acked) and int(item.packet_id) != 0:
			all_unsent = false
	_assert(all_unsent, "After a restart every unacked entry is resent")
	restarted._mqtt.free()
	restarted._bootstrap.free()
	restarted.free()
	# Reconnect: everything unacked goes out again, in EventSeq order.
	fake.connected = true
	simulator._mqtt_connected = true
	simulator._flush_result_outbox()
	var resent = _results(simulator).slice(before)
	var seqs: Array = []
	var resent_ids := {}
	for item in resent:
		seqs.append(int(item.m["Sim/EventSeq"]))
		resent_ids[str(item.m["Command/Result/Id"])] = true
	var sorted_seqs = seqs.duplicate()
	sorted_seqs.sort()
	_assert(resent.size() == pending and seqs == sorted_seqs, "Every unacked result is resent in EventSeq order: %s" % [seqs])
	for result_id in acked_ids:
		_assert(not resent_ids.has(result_id), "An acked result is not resent")
	for item in first:
		var id = str(item.m["Command/Result/Id"])
		if not acked_ids.has(id):
			_assert(resent_ids.has(id), "An unacked result is resent with the same Result/Id")
	simulator._flush_result_outbox()
	_assert(_results(simulator).size() == before + pending, "In-flight entries are not sent twice on one connection")
	_ack_all(simulator)
	_assert(simulator.pending_result_count() == 0, "All PUBACKs clear the pending set")
	simulator._on_broker_lost()
	fake.connected = true
	simulator._mqtt_connected = true
	simulator._flush_result_outbox()
	_assert(_results(simulator).size() == before + pending, "Acked results are not resent after another reconnect")
	_free_simulator(simulator)


## N15-3: a DCMD redelivered after completion replays the recorded result with the same Result/Id
## and Sim/EventSeq, and it is tracked until PUBACK like any other.
func _test_duplicate_dcmd_replays_same_result():
	var simulator = _new_simulator(2, QC_LAT)
	var metrics = _command(QC_ID, _qc_metrics())
	_send(simulator, QC_ID, metrics)
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_steps(simulator, 3000)
	_assert(not simulator._active_commands.has(QC_ID), "The QC command completed before the redelivery")
	_ack_all(simulator)
	var last: Dictionary = {}
	for item in _results(simulator):
		if str(item.m["Command/Result/CommandId"]) == str(metrics["Command/Id"]):
			last = item.m
	_assert(str(last.get("Command/Result/Event", "")) == "completed", "The QC's last result is completed")
	var count = _results(simulator).size()
	var seq_before = simulator._event_seq
	_send(simulator, QC_ID, metrics)
	var replay = _last_result(simulator)
	_assert(_results(simulator).size() == count + 1, "A redelivered DCMD sends exactly one replay")
	_assert(str(replay["Command/Result/Id"]) == str(last["Command/Result/Id"]), "The replay keeps the Result/Id")
	_assert(int(replay["Sim/EventSeq"]) == int(last["Sim/EventSeq"]) and simulator._event_seq == seq_before, "The replay keeps its EventSeq and allocates none")
	_assert(simulator.pending_result_count() == 1, "The replay is pending until its PUBACK")
	_ack_all(simulator)
	_assert(simulator.pending_result_count() == 0, "The replay's PUBACK acks it")
	_free_simulator(simulator)



## S15-2: the custody key on result DDATA is Carrying/ContainerVisitId (contract §2), never Load/.
func _test_carrying_metric_name():
	var simulator = _new_simulator(2, QC_LAT)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_steps(simulator, 3000)
	var with_state := 0
	var carrying_values: Array = []
	for item in _results(simulator):
		for name in item.m.keys():
			_assert(not str(name).begins_with("Load/"), "No Load/ metric on results: %s" % name)
		if item.m.has("Work/State"):
			with_state += 1
			_assert(item.m.has("Carrying/ContainerVisitId"), "Results with Work/State carry Carrying/ContainerVisitId")
			carrying_values.append(int(item.m.get("Carrying/ContainerVisitId", -1)))
	_assert(with_state > 0 and carrying_values.has(101) and carrying_values.has(0), "Carrying/ContainerVisitId reports 101 while held and 0 when empty: %s" % [carrying_values])
	_free_simulator(simulator)


## S15-3/S15-4: both handoff_completed results carry FromCheId (QC), ToCheId (TT)
## and the TransferPositionId OES sent, not a lane derived from destination ids.
func _test_handoff_completed_fields():
	for oes_sends_lane in [true, false]:
		var simulator = _new_simulator(2, QC_LAT)
		var qc = _qc_metrics()
		var tt = _tt_metrics()
		if oes_sends_lane:
			qc["Command/TransferPositionId"] = 777
			tt["Command/TransferPositionId"] = 777
		_send(simulator, QC_ID, _command(QC_ID, qc))
		_send(simulator, TT_ID, _command(TT_ID, tt))
		_run_steps(simulator, 3000)
		var handoffs: Array = []
		for item in _results(simulator):
			if str(item.m["Command/Result/Event"]) == "handoff_completed":
				handoffs.append(item)
		_assert(handoffs.size() == 2, "Both sides report handoff_completed (%s)" % handoffs.size())
		var expected_lane = 777 if oes_sends_lane else 112
		for item in handoffs:
			var m: Dictionary = item.m
			_assert(int(m.get("Command/Result/FromCheId", 0)) == QC_ID and int(m.get("Command/Result/ToCheId", 0)) == TT_ID, "%s: FromCheId = QC, ToCheId = TT" % item.device)
			_assert(int(m.get("Command/Result/TransferPositionId", 0)) == expected_lane, "%s: TransferPositionId %s (got %s)" % [item.device, expected_lane, m.get("Command/Result/TransferPositionId")])
			_assert(int(m.get("Command/Result/PositionId", 0)) == expected_lane, "%s: PositionId is the transfer lane" % item.device)
		var other_events_clean := true
		for item in _results(simulator):
			if str(item.m["Command/Result/Event"]) != "handoff_completed" and item.m.has("Command/Result/FromCheId"):
				other_events_clean = false
		_assert(other_events_clean, "Only handoff_completed carries FromCheId/ToCheId")
		_free_simulator(simulator)


## S15-5: NBIRTH carries Contract/Version and Sim/ScenarioId; Sim/StartEpochMs and
## Event/TimeMs are Int64 epoch ms (contract §2, §2.1), not Sparkplug DateTime.
func _test_node_birth_metrics():
	var simulator = _new_simulator(2, QC_LAT)
	simulator._scenario_id = "import-discharge-ci"
	var by_name := {}
	for metric in simulator.node_birth_metrics():
		by_name[str(metric.name)] = metric
	_assert(by_name.has("Contract/Version") and str(by_name["Contract/Version"].value) == HeadlessSimulator.CONTRACT_VERSION, "NBIRTH has Contract/Version")
	_assert(str(by_name["Contract/Version"].value).begins_with("tcl-002."), "Contract/Version is tcl-002.<minor>")
	_assert(HeadlessSimulator.CONTRACT_VERSION == "tcl-002.7", "D-135: Contract/Version is tcl-002.7 (tcl-002.6 + spreader/telemetry)")
	_assert(by_name.has("Sim/Timing/NoShowTimeoutEnabled") and str(by_name["Sim/Timing/NoShowTimeoutEnabled"].type) == "Boolean" and by_name["Sim/Timing/NoShowTimeoutEnabled"].value == true, "NBIRTH has Sim/Timing/NoShowTimeoutEnabled (Boolean, default true)")
	_assert(by_name.has("Sim/ScenarioId") and str(by_name["Sim/ScenarioId"].value) == "import-discharge-ci" and str(by_name["Sim/ScenarioId"].type) == "String", "NBIRTH has Sim/ScenarioId")
	_assert(str(by_name["Sim/StartEpochMs"].type) == "Int64" and int(by_name["Sim/StartEpochMs"].value) == 1764583200000, "Sim/StartEpochMs is Int64 epoch ms")
	for name in ["Session/Id", "Sim/Seed", "Sim/TimeScale", "Sim/Timing/TtNoShowTimeoutS"]:
		_assert(by_name.has(name), "NBIRTH keeps %s" % name)
	for metric in simulator.node_birth_metrics():
		_assert(str(metric.type) != "DateTime", "No DateTime metric on NBIRTH: %s" % metric.name)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	for call in simulator._mqtt._manager.calls:
		if str(call[0]) != "RESULT":
			continue
		for metric in call[2]:
			if str(metric.name) == "Event/TimeMs":
				_assert(str(metric.type) == "Int64", "Event/TimeMs is Int64")
	_free_simulator(simulator)


## S15-6: every failed result carries a machine code in Reason (snake_case) and
## the human text in Detail; a second plain command is che_busy.
func _test_failure_reason_codes():
	var simulator = _new_simulator(1, QC_LAT)
	var plain = {"Command/DestinationLatitude": QC_LAT + 0.001, "Command/DestinationLongitude": QC_LON}
	_send(simulator, TT_ID, _command(TT_ID, plain))
	_send(simulator, TT_ID, _command(TT_ID, plain))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "che_busy", "A second command without a hand-off is che_busy")
	var bad_session = _command(QC_ID, _qc_metrics())
	bad_session["Command/SessionId"] = "00000000-0000-4000-8000-000000000000"
	_send(simulator, QC_ID, bad_session)
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "session_mismatch", "Session mismatch code")
	var no_assignment = _command(QC_ID, _qc_metrics())
	no_assignment.erase("Command/AssignmentId")
	_send(simulator, QC_ID, no_assignment)
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "assignment_id_missing", "Missing assignment code")
	var code = RegEx.new()
	code.compile("^[a-z]+(_[a-z]+)*$")
	for item in _results(simulator):
		if str(item.m["Command/Result/Event"]) == "failed":
			_assert(code.search(str(item.m["Command/Result/Reason"])) != null, "Reason is a code: %s" % item.m["Command/Result/Reason"])
			_assert(not str(item.m.get("Command/Result/Detail", "")).is_empty(), "Detail holds the text")
	_free_simulator(simulator)

func _test_device_id_mapping():
	var che = {"pk": 12, "name": "QC01"}
	_assert(SimIds.use_che_name, "Name mode (MiniTOS Che.name) is the default")
	_assert(SimIds.device_id(che) == "QC01", "Name mode uses MiniTOS Che.name")
	_assert(SimIds.device_id({"pk": 3, "name": ""}) == "CHE_3", "Name mode falls back when the name is empty")
	SimIds.warnings.clear()
	_assert(SimIds.device_id({"pk": 3, "name": "TT/1"}) == "TT_1", "Device ids are made valid for Sparkplug")
	_assert(SimIds.warnings.size() == 1 and str(SimIds.warnings[0]).contains("TT/1") and str(SimIds.warnings[0]).contains("TT_1"), "S15-8: normalising a device name logs a warning naming both forms")
	SimIds.device_id({"pk": 3, "name": "TT/1"})
	_assert(SimIds.warnings.size() == 1, "The warning is logged once per name")
	SimIds.device_id({"pk": 4, "name": "QC01"})
	_assert(SimIds.warnings.size() == 1, "Valid names log no warning")
	SimIds.use_che_name = false
	_assert(SimIds.device_id(che) == "CHE_12", "Legacy mode device id is CHE_{id}")
	_assert(SimIds.device_id({"pk": 3, "device_id": "RTG01"}) == "RTG01", "An explicit device_id wins")
	SimIds.use_che_name = true


func _test_mqtt_packet_id_wraps():
	var client = MQTTClient.new()
	_assert(client.next_packet_id() == 1, "First packet id is 1")
	client.pid = 65534
	_assert(client.next_packet_id() == 65535, "65535 is a valid packet id")
	_assert(client.next_packet_id() == 1, "Packet id wraps from 65535 to 1, never 0")
	client.pid = 0
	for _i in range(70000):
		var value = client.next_packet_id()
		if value < 1 or value > 65535:
			_assert(false, "Packet id out of range: %s" % value)
			break
	client.free()


# --- TCL-014b: TT -> RTG at the block ---------------------------------------------

func _rtg_command() -> Dictionary:
	return {
		"command_id": "rtg", "handoff_id": HANDOFF_ID_2, "container_visit_id": 101, "transfer_position_id": 900,
	}


func _test_rtg_state_machine():
	var slot = {"position_id": 0, "position_code": "BLOCK01-DUMMY-03"}
	# TT ready at once: gantry_to_bay -> pick -> holding -> depositing_to_stack -> idle.
	var command = _rtg_command()
	_assert(_names(RtgStack.start(command, 12000, slot, RtgStack.DEFAULT_TT_NO_SHOW_TIMEOUT_MS, 0, 0, "fast")) == ["acknowledged", "started"], "RTG start publishes ack + started")
	var picked = RtgStack.step(command, 1000, TT_ID)
	_assert(_names(picked) == ["handoff_completed"] and RtgStack.picked_in(picked), "RTG picks from a ready TT at once")
	_assert(str(picked[0].handoff_role) == "receiver" and str(picked[0].work_state) == "picking_from_tt", "RTG pick is the receiver side")
	_assert(str(command.work_state) == "holding" and int(command.wait_until_ms) == 13000, "RTG holds for the seeded wait after the pick")
	_assert(RtgStack.step(command, 12999, 0).is_empty(), "No drop before the hold ends")
	var dropped = RtgStack.step(command, 13000, 0)
	_assert(_names(dropped) == ["container_dropped", "completed"], "RTG drops into the slot, then completes")
	_assert(str(dropped[0].position_code) == "BLOCK01-DUMMY-03" and RtgStack.is_finished(command), "Drop names the dummy slot")
	_assert(str(dropped[0].work_state) == RtgStack.DEPOSITING_TO_STACK and str(dropped[1].work_state) == RtgStack.IDLE, "Drop is depositing_to_stack, completed is idle")
	_assert(str(command.work_state) == RtgStack.IDLE, "RTG returns to idle after the deposit")
	_assert(int(command.load_container_visit_id) == 0, "RTG is empty when done")
	# TT late: waiting_for_tt, then the pick.
	command = _rtg_command()
	RtgStack.start(command, 10000, slot)
	_assert(_names(RtgStack.step(command, 0, 0)) == ["waiting_for_handoff"], "RTG waits for a missing TT")
	_assert(str(command.work_state) == "waiting_for_tt", "RTG Work/State waiting_for_tt")
	_assert(_names(RtgStack.step(command, 50000, TT_ID)) == ["handoff_completed"], "Late TT: pick when it is ready")
	# No-show: one handoff_timed_out, the late TT gets nothing, cancel clears.
	command = _rtg_command()
	RtgStack.start(command, 10000, slot, 300000)
	RtgStack.step(command, 0, 0)
	_assert(RtgStack.step(command, 299999, 0).is_empty(), "No time-out before 300 s")
	_assert(_names(RtgStack.step(command, 300000, 0)) == ["handoff_timed_out"], "RTG times out after 300 s")
	_assert(RtgStack.step(command, 300100, TT_ID).is_empty(), "A TT after the time-out gets no transfer")
	_assert(_names(RtgStack.cancel(command)) == ["cancelled"] and str(command.work_state) == "idle", "Cancel clears the RTG")


## TCL-034e (D-058): the RTG positions for RtgPositioningS (realistic 30 s)
## from its command before it is ready to pick; it cannot pick meanwhile, and
## the W4 no-show clock starts only when positioning ends (D-052 moment).
func _test_rtg_positioning_before_w4_d058():
	var slot = {"position_id": 0, "position_code": "BLOCK01-DUMMY-01"}
	var command = _rtg_command()
	RtgStack.start(command, 30000, slot, 300000, 30000, 1000)
	_assert(int(command.positioned_at_ms) == 31000, "D-058: positioned at command + 30 s")
	_assert(RtgStack.step(command, 30999, TT_ID).is_empty() and str(command.work_state) == "gantry_to_bay", "D-058: no pick while positioning, even with the TT at the lane")
	_assert(int(command.ready_to_pick_at_ms) == -1 and int(command.waiting_since_ms) == 0, "D-058: no W4 clock while positioning")
	_assert(_names(RtgStack.step(command, 31000, 0)) == ["waiting_for_handoff"] and int(command.waiting_since_ms) == 31000, "D-058: W4 starts when positioning ends")
	_assert(RtgStack.step(command, 330999, 0).is_empty(), "D-058: no W4 time-out before positioned + 300 s")
	_assert(_names(RtgStack.step(command, 331000, 0)) == ["handoff_timed_out"], "D-058: W4 times out at positioned + 300 s")
	command = _rtg_command()
	RtgStack.start(command, 30000, slot, 300000, 30000, 1000)
	_assert(_names(RtgStack.step(command, 31000, TT_ID)) == ["handoff_completed"] and int(command.wait_until_ms) == 61000, "D-058: TT waiting -> pick when positioned; cycle 30 + 30 = 60 s")
	# Simulator, realistic: the RTG's ready-to-pick is 30 s after its command.
	var simulator = _new_chain_simulator(42, QC_LAT)
	simulator.configure_timing_profile("realistic")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000), "D-058 setup: H1 completes")
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	simulator._ches[RTG_ID]["prev_bay"] = {"block": "BLOCK01", "bay_label": "1"}
	var rtg_m = _rtg_metrics()
	rtg_m["Command/DestinationPositionCode"] = "BLOCK01.19.1.01"
	var commanded_ms = int(simulator._clock.now_ms)
	_send(simulator, RTG_ID, _command(RTG_ID, rtg_m))
	_assert(_run_until(simulator, func(): return int(simulator._active_commands.get(RTG_ID, {}).get("ready_to_pick_at_ms", -1)) >= 0, 1000), "D-152: the RTG becomes ready to pick")
	var ready_ms = int(simulator._active_commands[RTG_ID].ready_to_pick_at_ms)
	_assert(ready_ms == commanded_ms + 31600, "D-152: ready to pick after 9-step gantry 31.6 s (%s -> %s)" % [commanded_ms, ready_ms])
	_assert(_run_until(simulator, func(): return simulator._active_commands.is_empty(), 6000), "D-152: realistic chain finishes")
	var results = _results(simulator)
	var picked = _find(results, "RTG01", "handoff_completed")
	var dropped = _find(results, "RTG01", "container_dropped")
	var completed = _find(results, "RTG01", "completed")
	_assert(int(dropped["Sim/TimeMs"]) - int(picked["Sim/TimeMs"]) == 25900 and int(completed["Sim/TimeMs"]) - int(picked["Sim/TimeMs"]) == 32900, "D-152: RTG drop at 25.9 s and completed after hoist_up_clear at 32.9 s")
	_assert(not _events_of(results, "RTG01").has("handoff_timed_out"), "D-058: positioning is not a no-show")
	_free_simulator(simulator)


## TCL-034e (D-052): W4 starts when the RTG leaves gantry_to_bay (at the bay,
## ready to pick), never at the command; a TT already at the lane means no W4.
func _test_w4_starts_at_ready_to_pick():
	var slot = {"position_id": 0, "position_code": "BLOCK01-DUMMY-01"}
	var command = _rtg_command()
	RtgStack.start(command, 10000, slot, 30000)
	_assert(int(command.ready_to_pick_at_ms) == -1 and int(command.waiting_since_ms) == 0, "D-052: no ready-to-pick time at the command")
	_assert(_names(RtgStack.step(command, 4000, 0)) == ["waiting_for_handoff"], "D-052: RTG at the bay with no TT waits")
	_assert(int(command.ready_to_pick_at_ms) == 4000 and int(command.waiting_since_ms) == 4000, "D-052: W4 starts at ready-to-pick")
	_assert(RtgStack.step(command, 33999, 0).is_empty(), "D-052: no W4 time-out before ready-to-pick + 30 s")
	_assert(_names(RtgStack.step(command, 34000, 0)) == ["handoff_timed_out"], "D-052: W4 times out at ready-to-pick + 30 s")
	command = _rtg_command()
	RtgStack.start(command, 10000, slot, 30000)
	var picked = RtgStack.step(command, 2500, TT_ID)
	_assert(_names(picked) == ["handoff_completed"] and int(command.ready_to_pick_at_ms) == 2500, "D-052: TT already at the lane -> pick at ready-to-pick")
	_assert(int(command.waiting_since_ms) == 0 and str(command.work_state) == "holding", "D-052: no W4 opens when the TT is ready")
	# Simulator: the RTG is commanded while the loaded TT still drives to the block.
	var simulator = _new_chain_simulator(42, QC_LAT)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "D-052 setup: H1 completes")
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	var commanded_ms = int(simulator._clock.now_ms)
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	_assert(_run_until(simulator, func(): return str(simulator._active_commands.get(RTG_ID, {}).get("work_state", "")) == "waiting_for_tt", 50), "D-052: RTG waits for the driving TT")
	var rtg: Dictionary = simulator._active_commands[RTG_ID]
	var waiting = _find(_results(simulator), "RTG01", "waiting_for_handoff")
	_assert(int(rtg.ready_to_pick_at_ms) > commanded_ms, "D-052: ready-to-pick is the first step after the command (0 s gantry)")
	_assert(int(rtg.waiting_since_ms) == int(rtg.ready_to_pick_at_ms) and int(waiting["Sim/TimeMs"]) == int(rtg.ready_to_pick_at_ms), "D-052: W4 clock and waiting_for_handoff carry the ready-to-pick time")
	_assert(_run_until(simulator, func(): return simulator._active_commands.is_empty(), 3000), "D-052: the chain still finishes")
	_assert(not _events_of(_results(simulator), "RTG01").has("handoff_timed_out"), "D-052: a normal TT drive is not a W4 no-show")
	_free_simulator(simulator)


func _new_chain_simulator(run_seed: int, tt_lat: float) -> HeadlessSimulator:
	var simulator = _new_simulator(run_seed, tt_lat)
	var rtg = _che(RTG_ID, "RTG01", BLOCK_LAT, QC_LON)
	rtg["equipment_type_code"] = "RTG"
	# A fresh bootstrap names the RTG's block (OES che_block_codes, BL-53c);
	# D-128 C refuses RTG moves without it.
	rtg["block_code"] = "BLOCK01"
	simulator._ches[RTG_ID] = rtg
	return simulator


func _apply_4x3_layout(simulator: HeadlessSimulator):
	var piles: Array = []
	for i in range(10):
		var bay = str(1 + i * 2)
		for r in range(1, 5):
			piles.append({"storage_grid_id": 1, "bay": i + 1, "bay_name": bay, "row": r, "latitude": BLOCK_LAT, "longitude": QC_LON + float(i) * 0.00008})
	simulator._rtg_layout = RtgLayout.from_projection({"layout": {"storage_grids": [{"id": 1, "name": "BLOCK01", "max_bays": 10, "max_rows": 4, "max_tier": 3, "bay_naming": "1,3,5...", "initial_bay": "1"}], "piles": piles}})
	simulator._recompute_rtg_timing_bounds()


func _rtg_metrics(handoff_id := HANDOFF_ID_2) -> Dictionary:
	return {
		"Command/Type": "execute_order_leg", "Command/OrderId": 41, "Command/LegId": 4103,
		"Command/ContainerVisitId": 101, "Command/ContainerNumber": "QZXU1234568",
		"Command/HandoffId": handoff_id, "Command/HandoffRole": "receiver", "Command/CounterpartCheId": TT_ID,
		"Command/TransferPositionCode": "BLOCK01-TL", "Command/SourcePositionId": 900,
		"Command/DestinationLatitude": BLOCK_LAT, "Command/DestinationLongitude": QC_LON,
		"Command/MoveKind": "discharge",
	}


## BE TCL-003a `queue_assign_handoff_dcmd` shape, plus BL-53c / #68
## Command/TransferPositionCode (the H2 lane). Base envelope (same
## AssignmentId as the TT leg) + LegId of the giver leg, visit, number,
## HandoffId, HandoffRole=giver, CounterpartCheId, TransferPositionId and
## TransferPositionCode.
func _assign_metrics(handoff_id := HANDOFF_ID_2) -> Dictionary:
	return {
		"Command/Type": "assign_handoff", "Command/OrderId": 41, "Command/LegId": 4102,
		"Command/ContainerVisitId": 101, "Command/ContainerNumber": "QZXU1234568",
		"Command/HandoffId": handoff_id, "Command/HandoffRole": "giver",
		"Command/CounterpartCheId": RTG_ID, "Command/TransferPositionId": 900,
		"Command/TransferPositionCode": "BLOCK01-TL",
	}


func _tt_phase(simulator) -> String:
	return str(simulator._active_commands.get(TT_ID, {}).get("tt_phase", ""))


func _run_until(simulator, condition: Callable, max_steps: int) -> bool:
	for _i in range(max_steps):
		if condition.call():
			return true
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())
	return condition.call()


## "DEVICE event Work/State" for every result, in publish order (D-016).
func _sequence(results: Array) -> Array:
	var out: Array = []
	for item in results:
		out.append("%s %s %s" % [item.device, item.m["Command/Result/Event"], item.m.get("Work/State", "-")])
	return out


## Drives the chain: QC + TT (H1), H2 to the TT once H1 is done, RTG command
## once the TT waits at BLOCK01-TL (or at once when `rtg_early`), run to the end.
func _run_chain(simulator, rtg_early: bool, rtg_extra := {}) -> Dictionary:
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000), "H1 completes")
	var assign = _command(TT_ID, _assign_metrics())
	_send(simulator, TT_ID, assign)
	if not rtg_early:
		_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 3000), "TT reaches BLOCK01-TL")
	var rtg = _rtg_metrics()
	for key in rtg_extra:
		rtg[key] = rtg_extra[key]
	_send(simulator, RTG_ID, _command(RTG_ID, rtg))
	_run_until(simulator, func(): return simulator._active_commands.is_empty(), 3000)
	return assign


## O6: OES sends the RTG destination (MiniTOS picks the slot); Godot echoes it
## in container_dropped and never invents a dummy slot then.
func _test_rtg_commanded_slot():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_run_chain(simulator, false, {"Command/DestinationPositionId": 5012, "Command/DestinationPositionCode": "BLOCK01-03-02-1"})
	_assert(simulator._active_commands.is_empty(), "Commanded slot: all legs finish")
	var results = _results(simulator)
	var drop = _find(results, "RTG01", "container_dropped")
	_assert(int(drop.get("Command/Result/PositionId", 0)) == 5012, "container_dropped echoes the commanded PositionId")
	_assert(str(drop.get("Command/Result/PositionCode", "")) == "BLOCK01-03-02-1", "container_dropped echoes the commanded PositionCode")
	_assert(str(drop["Work/State"]) == "depositing_to_stack", "Deposit is depositing_to_stack")
	_assert(int(_find(results, "RTG01", "completed").get("Command/Result/PositionId", 0)) == 5012, "completed carries the commanded slot")
	_free_simulator(simulator)
	# PositionCode only: echoed as is, no dummy.
	simulator = _new_chain_simulator(42, QC_LAT)
	_run_chain(simulator, false, {"Command/DestinationPositionCode": "BLOCK01-05-01-2"})
	drop = _find(_results(simulator), "RTG01", "container_dropped")
	_assert(str(drop.get("Command/Result/PositionCode", "")) == "BLOCK01-05-01-2" and not drop.has("Command/Result/PositionId"), "A commanded PositionCode alone is echoed")
	_free_simulator(simulator)
	# Absent: deterministic dummy slot (D-009), same on a rerun.
	var dummies: Array = []
	for _run in range(2):
		simulator = _new_chain_simulator(42, QC_LAT)
		_run_chain(simulator, false)
		dummies.append(str(_find(_results(simulator), "RTG01", "container_dropped").get("Command/Result/PositionCode", "")))
		_free_simulator(simulator)
	_assert(dummies[0].begins_with("BLOCK01-DUMMY-") and dummies[0] == dummies[1], "No destination: seeded dummy slot %s" % [dummies])


func _test_chain_happy_path_d016():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_command_counter = 200
	var assign = _run_chain(simulator, false)
	_assert(simulator._active_commands.is_empty(), "QC, TT and RTG legs all finish")
	var results = _results(simulator)
	var sequence = _sequence(results)
	var expected = [
		"QC01 acknowledged commanded", "QC01 started commanded",
		"TT01 acknowledged driving_to_source", "TT01 started driving_to_source",
		"TT01 arrived_at_source at_source_waiting", "TT01 waiting_for_handoff at_source_waiting",
		"QC01 container_picked_up holding",
		"QC01 handoff_completed holding",
		"TT01 handoff_completed driving_to_destination",
		"QC01 completed done",
		"TT01 arrived_at_destination at_destination_waiting", "TT01 waiting_for_handoff at_destination_waiting",
		"RTG01 acknowledged gantry_to_bay", "RTG01 started gantry_to_bay",
		"TT01 handoff_completed idle", "TT01 completed idle",
		"RTG01 handoff_completed picking_from_tt", "RTG01 container_dropped depositing_to_stack", "RTG01 completed idle",
	]
	_assert(sequence == expected, "D-016 ordered states/events:\n%s" % "\n".join(PackedStringArray(sequence)))
	var tt_give: Dictionary = {}
	for item in results:
		if item.device == "TT01" and str(item.m["Command/Result/Event"]) == "handoff_completed":
			tt_give = item.m
	var rtg_take = _find(results, "RTG01", "handoff_completed")
	var rtg_drop = _find(results, "RTG01", "container_dropped")
	_assert(str(tt_give["Command/Result/HandoffId"]) == HANDOFF_ID_2 and str(rtg_take["Command/Result/HandoffId"]) == HANDOFF_ID_2, "Both sides report H2")
	_assert(str(tt_give["Command/Result/HandoffRole"]) == "giver" and str(rtg_take["Command/Result/HandoffRole"]) == "receiver", "TT gives, RTG receives")
	_assert(int(tt_give["Command/Result/CounterpartCheId"]) == RTG_ID and int(rtg_take["Command/Result/CounterpartCheId"]) == TT_ID, "Each side names the other")
	_assert(int(tt_give["Event/TimeMs"]) == int(rtg_take["Event/TimeMs"]), "H2 is one instant on both sides")
	_assert(int(tt_give["Carrying/ContainerVisitId"]) == 0 and int(rtg_take["Carrying/ContainerVisitId"]) == 101, "Custody moves from TT to RTG")
	_assert(str(tt_give["Command/Result/CommandId"]) == str(assign["Command/Id"]), "BE: the TT giver's handoff_completed answers the assign_handoff command")
	_assert(int(tt_give["Command/Result/PositionId"]) == 900, "TT giver reports the assign TransferPositionId")
	var tt_done = _find(results, "TT01", "completed")
	_assert(str(tt_done["Command/Result/CommandId"]) == "33333333-3333-4333-8333-%012d" % 202, "TT completed closes the TT leg itself")
	for item in results:
		_assert(str(item.m["Command/Result/CommandId"]) != str(assign["Command/Id"]) or str(item.m["Command/Result/Event"]) == "handoff_completed", "Only handoff_completed is published on the assign id (no ack)")
	var rtg_drop_gap = int(rtg_drop["Sim/TimeMs"]) - int(rtg_take["Sim/TimeMs"])
	_assert(rtg_drop_gap > 0 and rtg_drop_gap <= 5000, "D-152: fast RTG drops at spreader unlock (got %s ms)" % rtg_drop_gap)
	var slot = SimRandom.new(42).draw_wait_s("RTG01", "slot:leg:4103", 0, 1, 20)
	_assert(str(rtg_drop.get("Command/Result/PositionCode", "")) == "BLOCK01-DUMMY-%02d" % slot, "D-009: dummy slot from the seed (%s)" % rtg_drop.get("Command/Result/PositionCode", ""))
	_assert(int(rtg_drop["Carrying/ContainerVisitId"]) == 0 and str(rtg_drop["Command/Result/ContainerNumber"]) == "QZXU1234568", "RTG drop echoes the container and is empty after")
	_assert(not _events_of(results, "RTG01").has("waiting_for_handoff"), "TT already at the lane: RTG never waits")
	for che_id in [QC_ID, TT_ID, RTG_ID]:
		var che: Dictionary = simulator._ches[che_id]
		_assert(not bool(che.working) and bool(che.is_available), "CHE %s is idle again" % che_id)
	_free_simulator(simulator)


func _test_chain_late_tt_at_rtg():
	# TT 400 m from the QC: late at the QC, then the RTG is commanded before the TT reaches the block.
	var simulator = _new_chain_simulator(42, QC_LAT - 0.0036)
	_run_chain(simulator, true)
	_assert(simulator._active_commands.is_empty(), "Late TT at RTG: all legs finish")
	var results = _results(simulator)
	var rtg_events = _events_of(results, "RTG01")
	_assert(rtg_events == [
		"acknowledged", "started", "waiting_for_handoff", "handoff_completed", "container_dropped", "completed",
	], "Late TT at RTG: RTG event order %s" % [rtg_events])
	_assert(str(_find(results, "RTG01", "waiting_for_handoff")["Work/State"]) == "waiting_for_tt", "RTG Work/State waiting_for_tt")
	var arrived = _find(results, "TT01", "arrived_at_destination")
	var take = _find(results, "RTG01", "handoff_completed")
	_assert(int(take["Sim/TimeMs"]) == int(arrived["Sim/TimeMs"]), "RTG picks in the step the late TT arrives")
	_assert(int(take["Sim/TimeMs"]) > int(_find(results, "RTG01", "acknowledged")["Sim/TimeMs"]), "RTG was commanded before the TT arrived")
	_free_simulator(simulator)


func _test_chain_rtg_cancel():
	# Cancel while waiting_for_tt: RTG idle, TT keeps the container and H2, a new RTG command completes the chain.
	var simulator = _new_chain_simulator(42, QC_LAT)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000)
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	var rtg_cmd = _command(RTG_ID, _rtg_metrics())
	_send(simulator, RTG_ID, rtg_cmd)
	_run_steps(simulator, 3)
	_assert(str(simulator._active_commands[RTG_ID].work_state) == "waiting_for_tt", "RTG waits for the TT")
	_send(simulator, RTG_ID, _command(RTG_ID, _cancel(RTG_ID, str(rtg_cmd["Command/Id"]))))
	var cancelled = _last_result(simulator)
	_assert(str(cancelled["Command/Result/Event"]) == "cancelled" and str(cancelled["Work/State"]) == "idle", "RTG cancel publishes cancelled/idle")
	_assert(not simulator._active_commands.has(RTG_ID) and bool(simulator._ches[RTG_ID].is_available), "Cancel releases the RTG")
	_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 3000)
	_run_steps(simulator, 20)
	_assert(_tt_phase(simulator) == "at_destination_waiting", "Without an RTG the TT keeps waiting at the lane")
	_assert(int(simulator._active_commands[TT_ID].load_container_visit_id) == 101, "TT still carries the container")
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	_run_until(simulator, func(): return simulator._active_commands.is_empty(), 3000)
	_assert(simulator._active_commands.is_empty(), "A new RTG command with the same H2 completes the chain")
	_free_simulator(simulator)
	# Cancel while holding: the container is cleared and never dropped.
	simulator = _new_chain_simulator(42, QC_LAT)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000)
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 3000)
	var holding_rtg = _command(RTG_ID, _rtg_metrics())
	_send(simulator, RTG_ID, holding_rtg)
	_run_steps(simulator, 2)
	_assert(str(simulator._active_commands[RTG_ID].work_state) == "holding", "RTG holds the container")
	_send(simulator, RTG_ID, _cancel(RTG_ID, str(holding_rtg["Command/Id"])))
	cancelled = _last_result(simulator)
	_assert(str(cancelled["Command/Result/Event"]) == "cancelled" and int(cancelled["Carrying/ContainerVisitId"]) == 0, "Cancel in holding clears the RTG load")
	_run_steps(simulator, 400)
	_assert(not _events_of(_results(simulator), "RTG01").has("container_dropped"), "A cancelled RTG never drops")
	_free_simulator(simulator)


func _chain_trace(run_seed: int) -> Array:
	var simulator = _new_chain_simulator(run_seed, QC_LAT - 0.0036)
	_command_counter = 300
	_run_chain(simulator, true)
	var trace: Array = []
	for item in _results(simulator):
		trace.append([
			item.device, item.m["Command/Result/Event"], item.m.get("Work/State", ""), int(item.m["Sim/TimeMs"]),
			item.m.get("Command/Result/PositionCode", ""),
		])
	_free_simulator(simulator)
	return trace


func _test_chain_determinism():
	var first = _chain_trace(2024)
	var second = _chain_trace(2024)
	_assert(not first.is_empty() and first == second, "D-016: same seed, same chain states, order and times")
	_assert(first != _chain_trace(77), "Another seed changes the chain")


## D17-1 / TCL-034: wrong HandoffId at H2. The RTG no-show (W4) is always on.
func _test_chain_wrong_handoff_id():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_steps(simulator, 2)
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "handoff_already_active", "H2 before H1 completes is rejected")
	_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000)
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics(HANDOFF_ID)))
	_assert(str(_last_result(simulator)["Command/Result/Event"]) == "failed", "Re-using H1 as H2 is rejected")
	var mismatched = _command(TT_ID, _assign_metrics())
	mismatched["Command/AssignmentId"] = "55555555-5555-4555-8555-555555555555"
	_send(simulator, TT_ID, mismatched)
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "handoff_target_mismatch" and str(_last_result(simulator)["Command/Result/Detail"]) == "Hand-off assignment does not match the active TT leg", "assign_handoff for another assignment is rejected")
	var wrong_leg = _command(TT_ID, _assign_metrics())
	wrong_leg["Command/LegId"] = 9999
	_send(simulator, TT_ID, wrong_leg)
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "handoff_target_mismatch" and str(_last_result(simulator)["Command/Result/Detail"]).contains("LegId"), "assign_handoff for another leg is rejected")
	var no_role = _command(TT_ID, _assign_metrics())
	no_role.erase("Command/HandoffRole")
	_send(simulator, TT_ID, no_role)
	_assert(str(_last_result(simulator)["Command/Result/Event"]) == "failed", "assign_handoff requires HandoffRole=giver")
	var before = _results(simulator).size()
	var assign = _command(TT_ID, _assign_metrics())
	_send(simulator, TT_ID, assign)
	_assert(_results(simulator).size() == before, "H2 after H1 is accepted silently (no ack on the assign id)")
	_assert(str(simulator._active_commands[TT_ID].handoff_id) == HANDOFF_ID_2, "The TT leg now holds H2")
	_send(simulator, TT_ID, assign)
	_assert(_results(simulator).size() == before and str(simulator._active_commands[TT_ID].handoff_id) == HANDOFF_ID_2, "A redelivered assign_handoff is deduplicated without a reply")
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics(HANDOFF_ID_WRONG)))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "handoff_already_active", "A TT holds at most one active hand-off")
	_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 3000)
	# RTG with a HandoffId the TT does not hold: never pairs. Both waiters time
	# out after 300 s sim (D-027 same logic): RTG W4, TT W3.
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics(HANDOFF_ID_WRONG)))
	_run_steps(simulator, 3100)
	var rtg_events = _events_of(_results(simulator), "RTG01")
	_assert(not rtg_events.has("handoff_completed"), "Wrong HandoffId: the RTG must not take the container (%s)" % [rtg_events])
	_assert(rtg_events.has("handoff_timed_out"), "W4 always on: the RTG times out (D-027)")
	_assert(_events_of(_results(simulator), "TT01").has("handoff_timed_out"), "W3: the TT times out waiting for its RTG")
	_assert(_tt_phase(simulator) == "at_destination_waiting" and int(simulator._active_commands[TT_ID].load_container_visit_id) == 101, "The TT keeps the container")
	_free_simulator(simulator)


## TCL-034e (D-053): the global no-show switch is on by default, W4 uses
## Sim/Timing/TtNoShowTimeoutS; the retired W4-only switch stays gone from
## NBIRTH. RtgStack keeps "0 = never" internally.
func _test_no_show_switch_default_on():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_assert(simulator._no_show_timeout_enabled == true and _birth_metric(simulator, "Sim/Timing/NoShowTimeoutEnabled") == true, "D-053: the no-show switch defaults to on")
	_assert(simulator.rtg_no_show_timeout_ms() == 300000, "W4 uses Sim/Timing/TtNoShowTimeoutS (300 s)")
	_assert(simulator.configure_tt_no_show_timeout("120") and simulator.rtg_no_show_timeout_ms() == 120000, "W4 follows TtNoShowTimeoutS")
	_assert(_birth_metric(simulator, "Sim/Timing/RtgNoShowTimeoutEnabled") == null, "NBIRTH no longer has RtgNoShowTimeoutEnabled")
	_assert(not simulator.has_method("configure_rtg_no_show_timeout_enabled"), "The retired switch has no setter")
	_free_simulator(simulator)
	var command = _rtg_command()
	RtgStack.start(command, 10000, {"position_id": 0, "position_code": "BLOCK01-DUMMY-01"}, 0)
	RtgStack.step(command, 0, 0)
	_assert(RtgStack.step(command, 10000000, 0).is_empty(), "RtgStack with timeout 0 never times out")


func _birth_metric(simulator: HeadlessSimulator, name: String):
	for metric in simulator.node_birth_metrics():
		if str(metric.name) == name:
			return metric.value
	return null


func _test_rtg_rules_and_config():
	var simulator = _new_chain_simulator(42, QC_LAT)
	var giver = _rtg_metrics()
	giver["Command/HandoffRole"] = "giver"
	_send(simulator, RTG_ID, _command(RTG_ID, giver))
	_assert(str(_last_result(simulator)["Command/Result/Event"]) == "failed", "RTG must be the receiver in import")
	var no_visit = _rtg_metrics()
	no_visit.erase("Command/ContainerVisitId")
	_send(simulator, RTG_ID, _command(RTG_ID, no_visit))
	_assert(str(_last_result(simulator)["Command/Result/Event"]) == "failed", "RTG hand-off leg needs a ContainerVisitId")
	simulator._ches[RTG_ID]["block_code"] = "BLOCK02"
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "rtg_block_mismatch" and str(_last_result(simulator)["Command/Result/Detail"]) == "RTG does not serve block BLOCK01", "D-011: RTG rejects another block's lane")
	simulator._ches[RTG_ID]["block_code"] = "BLOCK01"
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	_assert(str(_last_result(simulator)["Command/Result/Event"]) == "failed", "assign_handoff without an active TT leg fails")
	_free_simulator(simulator)
	simulator = _new_chain_simulator(42, QC_LAT)
	_assert(not simulator.configure_rtg_wait("hold", "7", "7"), "D-152: RTG hold override is ignored")
	_assert(not simulator.configure_rtg_wait("hold", "9", "3"), "Inverted RTG range is refused")
	_run_chain(simulator, false)
	var results = _results(simulator)
	var gap = int(_find(results, "RTG01", "container_dropped")["Sim/TimeMs"]) - int(_find(results, "RTG01", "handoff_completed")["Sim/TimeMs"])
	_assert(gap > 0 and gap < 5000, "D-152: fast RTG uses spreader timing, ignoring hold override (%s ms)" % gap)
	_free_simulator(simulator)


## S1: after assign_handoff, the TT's H2 results echo the H2 lane, not the
## H1 lane that the TT leg originally carried.
func _test_assign_handoff_echoes_h2_lane():
	var simulator = _new_chain_simulator(42, QC_LAT)
	var qc = _qc_metrics()
	qc["Command/TransferPositionCode"] = "QC01-L1"
	var tt = _tt_metrics()
	tt["Command/TransferPositionCode"] = "QC01-L1"
	_send(simulator, QC_ID, _command(QC_ID, qc))
	_send(simulator, TT_ID, _command(TT_ID, tt))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000), "S1 setup: H1 completes")
	_assert(str(_find(_results(simulator), "TT01", "handoff_completed").get("Work/TransferPositionCode", "")) == "QC01-L1", "Before assign_handoff the TT still echoes the H1 lane")
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 3000), "S1 setup: TT waits at the block")
	_assert(str(_find(_results(simulator), "TT01", "arrived_at_destination").get("Work/TransferPositionCode", "")) == "QC01-L1", "arrived_at_destination still echoes the H1 lane until assign_handoff")
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	_assert(str(simulator._active_commands[TT_ID].get("transfer_position_code", "")) == "BLOCK01-TL", "assign_handoff stores the H2 lane on the TT leg")
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	_assert(_run_until(simulator, func(): return simulator._active_commands.is_empty(), 3000), "S1: the chain finishes")
	var tt_h2: Dictionary = {}
	var tt_done: Dictionary = {}
	for item in _results(simulator):
		if item.device != "TT01":
			continue
		if str(item.m["Command/Result/Event"]) == "handoff_completed":
			tt_h2 = item.m
		elif str(item.m["Command/Result/Event"]) == "completed":
			tt_done = item.m
	_assert(str(tt_h2.get("Command/Result/HandoffId", "")) == HANDOFF_ID_2, "S1 looks at the TT H2 handoff_completed")
	_assert(str(tt_h2.get("Work/TransferPositionCode", "")) == "BLOCK01-TL", "TT H2 handoff_completed echoes the H2 lane, not QC01-L1")
	_assert(str(tt_done.get("Work/TransferPositionCode", "")) == "BLOCK01-TL", "TT completed after H2 echoes the H2 lane")
	_free_simulator(simulator)
	# An assign that omits the code must not keep echoing the H1 lane.
	simulator = _new_chain_simulator(42, QC_LAT)
	qc = _qc_metrics()
	qc["Command/TransferPositionCode"] = "QC01-L1"
	tt = _tt_metrics()
	tt["Command/TransferPositionCode"] = "QC01-L1"
	_send(simulator, QC_ID, _command(QC_ID, qc))
	_send(simulator, TT_ID, _command(TT_ID, tt))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 3000), "S1 omit: TT waits at the block")
	var bare = _assign_metrics()
	bare.erase("Command/TransferPositionCode")
	_send(simulator, TT_ID, _command(TT_ID, bare))
	_assert(not simulator._active_commands[TT_ID].has("transfer_position_code"), "An assign without a lane code clears the H1 code")
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	_assert(_run_until(simulator, func(): return simulator._active_commands.is_empty(), 3000), "S1 omit: the chain finishes")
	tt_h2 = {}
	for item in _results(simulator):
		if item.device == "TT01" and str(item.m["Command/Result/Event"]) == "handoff_completed":
			tt_h2 = item.m
	_assert(str(tt_h2.get("Command/Result/HandoffId", "")) == HANDOFF_ID_2 and not tt_h2.has("Work/TransferPositionCode"), "H2 results omit Work/TransferPositionCode when the assign sent no lane")
	_free_simulator(simulator)


## S2: OES bootstrap-shaped document (simulations.py che_block_codes :45-67,
## _equipment_snapshot / _frozen_projection :29-86, start_simulation :119,
## bootstrap_document :239). Only a CHE whose MiniTOS current_asset is a yard
## block gets equipment_state[].block_code (import_v1: RTG01 -> BLOCK01).
func _oes_bootstrap_equipment_document() -> Dictionary:
	return {
		"schema": "scms.oes.simulation-bootstrap.v1",
		"projection": {
			"equipment": {
				"types": [
					{"id": 1, "equipment_type": "STS"},
					{"id": 2, "equipment_type": "TT"},
					{"id": 3, "equipment_type": "RTG"},
				],
				"ches": [
					{"id": QC_ID, "name": "QC01", "equipment_type_id": 1, "latitude": QC_LAT, "longitude": QC_LON, "powered_on": true, "working": false, "is_available": true, "is_dispatched": false, "is_in_maintenance": false},
					{"id": TT_ID, "name": "TT01", "equipment_type_id": 2, "latitude": QC_LAT, "longitude": QC_LON, "powered_on": true, "working": false, "is_available": true, "is_dispatched": false, "is_in_maintenance": false},
					{"id": RTG_ID, "name": "RTG01", "equipment_type_id": 3, "latitude": BLOCK_LAT, "longitude": QC_LON, "powered_on": true, "working": false, "is_available": true, "is_dispatched": false, "is_in_maintenance": false},
				],
			},
		},
		"equipment_state": [
			{"tos_che_id": QC_ID, "name": "QC01", "equipment_type_id": 1, "equipment_type_code": "STS", "powered_on": true, "working": false, "is_available": true, "is_dispatched": false, "is_in_maintenance": false, "latitude": QC_LAT, "longitude": QC_LON, "rotation": 0.0, "fuel_level": null, "energy_level": null, "speed_mps": 0.0},
			{"tos_che_id": TT_ID, "name": "TT01", "equipment_type_id": 2, "equipment_type_code": "TT", "powered_on": true, "working": false, "is_available": true, "is_dispatched": false, "is_in_maintenance": false, "latitude": QC_LAT, "longitude": QC_LON, "rotation": 0.0, "fuel_level": null, "energy_level": null, "speed_mps": 0.0},
			{"tos_che_id": RTG_ID, "name": "RTG01", "equipment_type_id": 3, "equipment_type_code": "RTG", "powered_on": true, "working": false, "is_available": true, "is_dispatched": false, "is_in_maintenance": false, "latitude": BLOCK_LAT, "longitude": QC_LON, "rotation": 0.0, "fuel_level": null, "energy_level": null, "speed_mps": 0.0, "block_code": "BLOCK01"},
		],
	}


func _test_bootstrap_block_code_drives_rtg_check():
	var simulator = _new_simulator(42, QC_LAT)
	simulator._load_equipment(_oes_bootstrap_equipment_document())
	_assert(simulator._ches.has(QC_ID) and simulator._ches.has(TT_ID) and simulator._ches.has(RTG_ID), "Bootstrap document loads QC, TT and RTG")
	_assert(str(simulator._ches[RTG_ID].get("block_code", "")) == "BLOCK01" and str(simulator._ches[RTG_ID].get("equipment_type_code", "")) == "RTG", "RTG merges equipment_state.block_code BLOCK01")
	_assert(not simulator._ches[QC_ID].has("block_code") and not simulator._ches[TT_ID].has("block_code"), "QC and TT have no block_code")
	var wrong = _rtg_metrics()
	wrong["Command/TransferPositionCode"] = "BLOCK02-TL"
	_send(simulator, RTG_ID, _command(RTG_ID, wrong))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "rtg_block_mismatch" and str(_last_result(simulator)["Command/Result/Detail"]) == "RTG does not serve block BLOCK02", "Bootstrap BLOCK01 rejects another block's lane")
	_assert(not simulator._active_commands.has(RTG_ID), "A rejected RTG leg is not kept")
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	_assert(simulator._active_commands.has(RTG_ID) and str(_last_result(simulator)["Command/Result/Event"]) != "failed", "Bootstrap BLOCK01 accepts BLOCK01-TL")
	var qc = _qc_metrics()
	qc["Command/TransferPositionCode"] = "BLOCK02-TL"
	_send(simulator, QC_ID, _command(QC_ID, qc))
	_assert(simulator._active_commands.has(QC_ID) and str(_last_result(simulator).get("Command/Result/Reason", "")) != "rtg_block_mismatch", "A QC is unaffected by the RTG block check")
	var tt = _tt_metrics()
	tt["Command/TransferPositionCode"] = "BLOCK02-TL"
	_send(simulator, TT_ID, _command(TT_ID, tt))
	_assert(simulator._active_commands.has(TT_ID) and str(_last_result(simulator).get("Command/Result/Reason", "")) != "rtg_block_mismatch", "A TT is unaffected by the RTG block check")
	_free_simulator(simulator)


## D-128 (Yael, 14 Dec 2026: all four options A-D) acceptance tests for the
## RTG block check (D-011, one RTG per block). They replace the GD-block-check
## reproduction (#116), whose INERT asserts pinned the old fail-open check and
## are inverted here. Design note: vault "Dev Team Notes/Design/GD-block-check.md".
## A: the block is read from the destination slot; a mismatch is refused.
## B: a passed check is observable on the RTG 'started' result
##    (Command/Result/BlockCheck, contract tcl-002.6).
## C: an unknown RTG block or move block is refused (fail closed); a session
##    bootstrapped without block data refuses until it is reset.
## D (OES picks the RTG by the destination block) is Archer's OES task.
const D128_BLOCK_CHECK_METRIC := "Command/Result/BlockCheck"
const CONTRACT_BLOCK_CHECK_JSON := "../../contracts/sparkplug/tcl-002.6-block-check.json"


func _d128_rtg_leg(simulator, extra := {}) -> Dictionary:
	var metrics = _rtg_metrics()
	for key in extra:
		if extra[key] == null:
			metrics.erase(key)
		else:
			metrics[key] = extra[key]
	_send(simulator, RTG_ID, _command(RTG_ID, metrics))
	return _last_result(simulator)


## A real mismatch is rtg_block_mismatch; an unreadable block is rtg_block_unknown (D-128 C).
func _d128_refused(simulator, result: Dictionary, detail: String, reason := "rtg_block_mismatch") -> bool:
	return (
		str(result.get("Command/Result/Event", "")) == "failed"
		and str(result.get("Command/Result/Reason", "")) == reason
		and str(result.get("Command/Result/Detail", "")) == detail
		and not simulator._active_commands.has(RTG_ID)
	)


## Called by name so this file still loads on code without the helper (tests first).
func _d128_dest_block(probe, code: String) -> String:
	if not probe.has_method("destination_block_code"):
		return "<no destination_block_code()>"
	return str(probe.call("destination_block_code", code))


func _test_d128_a_destination_block_refused():
	var probe = _new_chain_simulator(42, QC_LAT)
	# Parser: both slot formats seen (MiniTOS BLOCK01.7.3.01, older BLOCK01-03-02-1).
	_assert(_d128_dest_block(probe, "BLOCK02.7.3.01") == "BLOCK02", "D-128 A: block of a MiniTOS slot code BLOCK02.7.3.01 is BLOCK02")
	_assert(_d128_dest_block(probe, " BLOCK01.5.1.01 ") == "BLOCK01", "D-128 A: block of BLOCK01.5.1.01 is BLOCK01")
	_assert(_d128_dest_block(probe, "BLOCK02-03-02-1") == "BLOCK02", "D-128 A: block of an older slot code BLOCK02-03-02-1 is BLOCK02")
	for code in ["", "QC01-L1", "BLOCK01-TL", "BLOCK01-TL.01", "BLOCK01.TL", "BLOCK01", "garbage"]:
		_assert(_d128_dest_block(probe, code) == "", "D-128 A: '%s' is not a slot code, no block" % code)
	_free_simulator(probe)
	# Matching lane, destination slot in ANOTHER block: refused at receipt.
	for code in ["BLOCK02.7.3.01", "BLOCK02-03-02-1"]:
		var simulator = _new_chain_simulator(42, QC_LAT)
		var result = _d128_rtg_leg(simulator, {"Command/DestinationPositionId": 5012, "Command/DestinationPositionCode": code})
		_assert(_d128_refused(simulator, result, "RTG does not serve block BLOCK02"), "D-128 A: a BLOCK01 RTG refuses destination %s with rtg_block_mismatch (%s)" % [code, result])
		_free_simulator(simulator)
	# Whole chain: the box is never dropped in BLOCK02 and the RTG never completes.
	var chain = _new_chain_simulator(42, QC_LAT)
	_run_chain(chain, false, {"Command/DestinationPositionId": 5012, "Command/DestinationPositionCode": "BLOCK02.7.3.01"})
	var results = _results(chain)
	_assert(_find(results, "RTG01", "container_dropped").is_empty(), "D-128 A: no container_dropped in BLOCK02 by the BLOCK01 RTG")
	_assert(_find(results, "RTG01", "completed").is_empty(), "D-128 A: the BLOCK01 RTG does not complete a BLOCK02 slot")
	_assert(str(_find(results, "RTG01", "failed").get("Command/Result/Reason", "")) == "rtg_block_mismatch", "D-128 A: the RTG leg ends as a visible failed / rtg_block_mismatch")
	_free_simulator(chain)
	# Destination in the RTG's block: accepted, the slot is echoed as before.
	var ok = _new_chain_simulator(42, QC_LAT)
	_run_chain(ok, false, {"Command/DestinationPositionId": 5012, "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(ok._active_commands.is_empty() and str(_find(_results(ok), "RTG01", "container_dropped").get("Command/Result/PositionCode", "")) == "BLOCK01.5.1.01", "D-128 A: a BLOCK01 destination is accepted and dropped at BLOCK01.5.1.01")
	_free_simulator(ok)
	# The destination decides even without a lane code.
	var no_lane = _new_chain_simulator(42, QC_LAT)
	var bare = _d128_rtg_leg(no_lane, {"Command/TransferPositionCode": null, "Command/DestinationPositionCode": "BLOCK02.7.3.01"})
	_assert(_d128_refused(no_lane, bare, "RTG does not serve block BLOCK02"), "D-128 A: no lane code and a BLOCK02 destination is refused")
	_free_simulator(no_lane)
	# The lane check stays: a BLOCK02 lane is refused even with a BLOCK01 slot.
	var lane = _new_chain_simulator(42, QC_LAT)
	var wrong_lane = _d128_rtg_leg(lane, {"Command/TransferPositionCode": "BLOCK02-TL", "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(_d128_refused(lane, wrong_lane, "RTG does not serve block BLOCK02"), "D-128 A: a BLOCK02 lane is still refused")
	_free_simulator(lane)


func _test_d128_b_block_check_metric():
	_assert(HeadlessSimulator.CONTRACT_VERSION == "tcl-002.7", "D-135: Contract/Version is tcl-002.7 (builds on tcl-002.6)")
	var pin = _contract_block_check_pin()
	_assert(str(pin.get("contract_version", "")) == "tcl-002.6" and str(pin.get("previous_version", "")) == "tcl-002.5", "D-128 B: contract pin is tcl-002.6, previous tcl-002.5")
	var pinned: Dictionary = {}
	for item in pin.get("result_metrics", []):
		if item is Dictionary:
			pinned[str(item.get("name", ""))] = item
	_assert(pinned.has(D128_BLOCK_CHECK_METRIC) and str(pinned[D128_BLOCK_CHECK_METRIC].get("type", "")) == "String" and str(pinned[D128_BLOCK_CHECK_METRIC].get("event", "")) == "started", "D-128 B: the pin names Command/Result/BlockCheck, String, on started")
	# Accepted RTG leg: 'started' carries BlockCheck = <RTG block>=<move block>.
	var simulator = _new_chain_simulator(42, QC_LAT)
	_run_chain(simulator, false, {"Command/DestinationPositionId": 5012, "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	var started := {}
	var typed := ""
	var carriers: Array = []
	for call in simulator._mqtt._manager.calls:
		if str(call[0]) != "RESULT":
			continue
		var by_name := {}
		for metric in call[2]:
			by_name[str(metric.name)] = metric
		if by_name.has(D128_BLOCK_CHECK_METRIC):
			carriers.append("%s %s" % [call[1], by_name["Command/Result/Event"].value])
			if str(call[1]) == "RTG01" and str(by_name["Command/Result/Event"].value) == "started":
				started = by_name
				typed = str(by_name[D128_BLOCK_CHECK_METRIC].type)
	_assert(not started.is_empty() and str(started[D128_BLOCK_CHECK_METRIC].value) == "BLOCK01=BLOCK01", "D-128 B: RTG started carries Command/Result/BlockCheck BLOCK01=BLOCK01")
	_assert(typed == "String", "D-128 B: Command/Result/BlockCheck is a String")
	_assert(carriers == ["RTG01 started"], "D-128 B: only the RTG started result carries BlockCheck (%s)" % [carriers])
	_free_simulator(simulator)
	# Lane only (no destination code): the lane block is the move block.
	var lane_only = _new_chain_simulator(42, QC_LAT)
	_d128_rtg_leg(lane_only)
	_assert(str(_find(_results(lane_only), "RTG01", "started").get(D128_BLOCK_CHECK_METRIC, "")) == "BLOCK01=BLOCK01", "D-128 B: lane-only leg reports BLOCK01=BLOCK01")
	_free_simulator(lane_only)
	# A refused leg carries no BlockCheck.
	var refused = _new_chain_simulator(42, QC_LAT)
	var failed = _d128_rtg_leg(refused, {"Command/DestinationPositionCode": "BLOCK02.7.3.01"})
	_assert(str(failed.get("Command/Result/Event", "")) == "failed" and not failed.has(D128_BLOCK_CHECK_METRIC), "D-128 B: a refused leg has no BlockCheck")
	_free_simulator(refused)


func _contract_block_check_pin() -> Dictionary:
	var path = ProjectSettings.globalize_path("res://").path_join(CONTRACT_BLOCK_CHECK_JSON).simplify_path()
	var text = FileAccess.get_file_as_string(path)
	var json = JSON.new()
	if text.is_empty() or json.parse(text) != OK or not json.get_data() is Dictionary:
		_assert(false, "D-128 B: contract pin %s is readable JSON" % path)
		return {}
	return json.get_data()


func _test_d128_c_unknown_block_refused():
	# RTG with no block (a session bootstrapped before the block data existed).
	var unnamed = _new_chain_simulator(42, QC_LAT)
	unnamed._ches[RTG_ID].erase("block_code")
	_assert(unnamed._rtg_block_code(unnamed._ches[RTG_ID]) == "", "D-128 C setup: an RTG without block_code serves no known block")
	var result = _d128_rtg_leg(unnamed, {"Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(_d128_refused(unnamed, result, "RTG block is unknown", "rtg_block_unknown"), "D-128 C: an RTG without a block is refused with rtg_block_unknown (%s)" % [result])
	result = _d128_rtg_leg(unnamed, {"Command/TransferPositionCode": "BLOCK02-TL"})
	_assert(_d128_refused(unnamed, result, "RTG block is unknown", "rtg_block_unknown"), "D-128 C: an RTG without a block refuses a BLOCK02 lane too")
	_free_simulator(unnamed)
	# A destination code that names no block is refused, even with a good lane.
	for code in ["QC01-L1", "BLOCK01-TL.01", "garbage"]:
		var bad_dest = _new_chain_simulator(42, QC_LAT)
		result = _d128_rtg_leg(bad_dest, {"Command/DestinationPositionCode": code})
		_assert(_d128_refused(bad_dest, result, "Block of the move is unknown", "rtg_block_unknown"), "D-128 C: unreadable destination '%s' is refused" % code)
		_free_simulator(bad_dest)
	# No destination code: the lane must name the block; the codes that used to
	# switch the check off (position code, pre-0051 code, QC lane, none) refuse.
	for lane in ["BLOCK01-TL.01", "BLOCK01.TL", "QC01-L1", null]:
		var open = _new_chain_simulator(42, QC_LAT)
		result = _d128_rtg_leg(open, {"Command/TransferPositionCode": lane})
		_assert(_d128_refused(open, result, "Block of the move is unknown", "rtg_block_unknown"), "D-128 C: no destination and lane '%s' is refused" % [lane])
		_free_simulator(open)
	# A readable destination with a position-code lane was accepted under D-128 C;
	# D-129 (Yael, 21 Dec 2026) refuses it. See _test_d129_unreadable_lane_refused.
	var dest_ok = _new_chain_simulator(42, QC_LAT)
	result = _d128_rtg_leg(dest_ok, {"Command/TransferPositionCode": "BLOCK01-TL.01", "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(_d128_refused(dest_ok, result, "Lane of the move is unknown", "rtg_block_unknown"), "D-129: a BLOCK01 destination with a position-code lane is refused")
	_free_simulator(dest_ok)
	# rtg_block_unknown is only for unreadable blocks; a real mismatch keeps rtg_block_mismatch.
	var real = _new_chain_simulator(42, QC_LAT)
	result = _d128_rtg_leg(real, {"Command/DestinationPositionCode": "BLOCK02.7.3.01"})
	_assert(str(result.get("Command/Result/Reason", "")) == "rtg_block_mismatch", "D-128 C: a readable foreign block stays rtg_block_mismatch, not rtg_block_unknown")
	_free_simulator(real)
	# Old session: a bootstrap without block_code refuses RTG moves until reset;
	# a fresh bootstrap (reset) with block_code accepts them again.
	var document = _oes_bootstrap_equipment_document()
	var old_document = document.duplicate(true)
	for row in old_document["equipment_state"]:
		row.erase("block_code")
	var session = _new_simulator(42, QC_LAT)
	session._load_equipment(old_document)
	result = _d128_rtg_leg(session, {"Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(_d128_refused(session, result, "RTG block is unknown", "rtg_block_unknown"), "D-128 C: a session bootstrapped without block data refuses RTG moves")
	result = _d128_rtg_leg(session, {"Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(_d128_refused(session, result, "RTG block is unknown", "rtg_block_unknown"), "D-128 C: ... and keeps refusing until reset")
	session._load_equipment(document)
	result = _d128_rtg_leg(session, {"Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(session._active_commands.has(RTG_ID) and str(result.get("Command/Result/Event", "")) != "failed", "D-128 C: after reset (bootstrap with block_code) the RTG move is accepted")
	_free_simulator(session)
	# QC and TT legs are not block-checked.
	var others = _new_chain_simulator(42, QC_LAT)
	others._ches[RTG_ID].erase("block_code")
	var qc = _qc_metrics()
	qc["Command/TransferPositionCode"] = "BLOCK02-TL"
	_send(others, QC_ID, _command(QC_ID, qc))
	var tt = _tt_metrics()
	tt["Command/DestinationPositionCode"] = "garbage"
	_send(others, TT_ID, _command(TT_ID, tt))
	_assert(others._active_commands.has(QC_ID) and others._active_commands.has(TT_ID), "D-128 C: QC and TT legs are not block-checked")
	_free_simulator(others)


## D-129 (Yael, 21 Dec 2026, option A): an unreadable yard lane code refuses the
## RTG leg even when the destination slot is readable. Refusal is the D-128 C
## visible `failed` / `rtg_block_unknown` (an unreadable block source, not a real
## mismatch), detail "Lane of the move is unknown"; no BlockCheck is recorded.
func _test_d129_unreadable_lane_refused():
	# (a) Valid destination slot in the RTG's block, lane code that yields no block:
	# a position code, the pre-0051 code, a QC lane, garbage, an empty code.
	for lane in ["BLOCK01-TL.01", "BLOCK01.TL", "QC01-L1", "garbage", "", "-TL"]:
		var bad = _new_chain_simulator(42, QC_LAT)
		var result = _d128_rtg_leg(bad, {"Command/TransferPositionCode": lane, "Command/DestinationPositionId": 5012, "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
		_assert(_d128_refused(bad, result, "Lane of the move is unknown", "rtg_block_unknown"), "D-129: a BLOCK01 destination with unreadable lane '%s' is refused with rtg_block_unknown (%s)" % [lane, result])
		_assert(not result.has(D128_BLOCK_CHECK_METRIC), "D-129: a leg refused for lane '%s' carries no BlockCheck" % lane)
		_free_simulator(bad)
	# Older slot format, same rule.
	var old_fmt = _new_chain_simulator(42, QC_LAT)
	var result = _d128_rtg_leg(old_fmt, {"Command/TransferPositionCode": "BLOCK01-TL.01", "Command/DestinationPositionCode": "BLOCK01-05-01-2"})
	_assert(_d128_refused(old_fmt, result, "Lane of the move is unknown", "rtg_block_unknown"), "D-129: an older-format BLOCK01 slot with a position-code lane is refused (%s)" % [result])
	_free_simulator(old_fmt)
	# Whole chain: the box is never dropped and the RTG never completes.
	var chain = _new_chain_simulator(42, QC_LAT)
	_run_chain(chain, false, {"Command/TransferPositionCode": "BLOCK01-TL.01", "Command/DestinationPositionId": 5012, "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	var results = _results(chain)
	_assert(_find(results, "RTG01", "container_dropped").is_empty(), "D-129: no container_dropped when the lane code is unreadable")
	_assert(_find(results, "RTG01", "completed").is_empty(), "D-129: the RTG does not complete a leg with an unreadable lane code")
	_assert(str(_find(results, "RTG01", "failed").get("Command/Result/Reason", "")) == "rtg_block_unknown", "D-129: the RTG leg ends as a visible failed / rtg_block_unknown")
	_free_simulator(chain)
	# Refused until the leg is sent again with a readable lane (same session).
	var retry = _new_chain_simulator(42, QC_LAT)
	result = _d128_rtg_leg(retry, {"Command/TransferPositionCode": "BLOCK01.TL", "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(_d128_refused(retry, result, "Lane of the move is unknown", "rtg_block_unknown"), "D-129: the pre-0051 lane BLOCK01.TL with a BLOCK01 slot is refused")
	result = _d128_rtg_leg(retry, {"Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(retry._active_commands.has(RTG_ID) and str(result.get("Command/Result/Event", "")) != "failed", "D-129: the same slot with the readable lane BLOCK01-TL is accepted afterwards")
	_free_simulator(retry)
	# Order of checks: an unreadable RTG block is still "RTG block is unknown";
	# a readable foreign slot is still a real mismatch.
	var unnamed = _new_chain_simulator(42, QC_LAT)
	unnamed._ches[RTG_ID].erase("block_code")
	result = _d128_rtg_leg(unnamed, {"Command/TransferPositionCode": "BLOCK01-TL.01", "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(_d128_refused(unnamed, result, "RTG block is unknown", "rtg_block_unknown"), "D-129: an RTG without a block keeps 'RTG block is unknown'")
	_free_simulator(unnamed)
	var foreign = _new_chain_simulator(42, QC_LAT)
	result = _d128_rtg_leg(foreign, {"Command/TransferPositionCode": "BLOCK01-TL.01", "Command/DestinationPositionCode": "BLOCK02.7.3.01"})
	_assert(_d128_refused(foreign, result, "RTG does not serve block BLOCK02"), "D-129: a readable BLOCK02 slot stays rtg_block_mismatch even with an unreadable lane")
	_free_simulator(foreign)
	# (b) Valid destination slot with a valid lane passes and records the check.
	var ok = _new_chain_simulator(42, QC_LAT)
	_run_chain(ok, false, {"Command/TransferPositionCode": "BLOCK01-TL", "Command/DestinationPositionId": 5012, "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(ok._active_commands.is_empty() and str(_find(_results(ok), "RTG01", "container_dropped").get("Command/Result/PositionCode", "")) == "BLOCK01.5.1.01", "D-129: a BLOCK01 destination with the valid lane BLOCK01-TL is accepted and dropped")
	_assert(str(_find(_results(ok), "RTG01", "started").get(D128_BLOCK_CHECK_METRIC, "")) == "BLOCK01=BLOCK01", "D-129: the valid slot and valid lane record BlockCheck BLOCK01=BLOCK01")
	_free_simulator(ok)
	# No lane code at all (OES omits it when the lane is unknown) with a readable
	# slot: unchanged, the destination decides (pinned; see PR open question).
	var omitted = _new_chain_simulator(42, QC_LAT)
	result = _d128_rtg_leg(omitted, {"Command/TransferPositionCode": null, "Command/DestinationPositionCode": "BLOCK01.5.1.01"})
	_assert(omitted._active_commands.has(RTG_ID) and str(result.get("Command/Result/Event", "")) != "failed", "D-129 edge: no lane code sent and a readable BLOCK01 slot is still accepted")
	_free_simulator(omitted)



## D-132 readiness: `_rtg_slot` must not fall back to a silent BLOCK01-DUMMY-nn
## slot when an RTG leg has no destination slot and no readable lane or RTG
## block (POL-16 G3). `_rtg_block_check` refuses those legs at receipt today,
## so `_rtg_slot` is probed directly: it is the last line if a leg ever gets
## past the check (a bypass, a restored leg, a future caller).
func _test_d132_rtg_slot_fail_closed():
	var simulator = _new_chain_simulator(42, QC_LAT)
	var no_dest := {"destination_inventory_position_id": 0, "destination_position_id": 0, "destination_position_code": ""}
	# No destination, no lane, RTG without a block.
	var unnamed: Dictionary = simulator._ches[RTG_ID].duplicate(true)
	unnamed.erase("block_code")
	unnamed.erase("current_asset_name")
	var slot: Dictionary = simulator._rtg_slot(unnamed, no_dest.duplicate(), "leg:4103")
	_assert(not str(slot.get("position_code", "")).begins_with("BLOCK01-DUMMY-"), "D-132 G3: no destination, no lane, RTG without a block never yields a silent BLOCK01 dummy slot (%s)" % [slot])
	_assert(bool(slot.get("refused", false)), "D-132 G3: that leg is refused instead of dropped in a dummy slot (%s)" % [slot])
	_assert(str(slot.get("reason", "")) == "rtg_block_unknown", "D-132 G3: the refusal reason is rtg_block_unknown (%s)" % [slot])
	# No destination, an unreadable lane code, RTG without a block.
	var bad_lane = no_dest.duplicate()
	bad_lane["transfer_position_code"] = "BLOCK01-TL.01"
	slot = simulator._rtg_slot(unnamed, bad_lane, "leg:4103")
	_assert(not str(slot.get("position_code", "")).begins_with("BLOCK01-DUMMY-") and bool(slot.get("refused", false)), "D-132 G3: an unreadable lane and an RTG without a block is refused, no BLOCK01 dummy (%s)" % [slot])
	_assert(str(slot.get("reason", "")) == "rtg_block_unknown", "D-132 G3: that refusal reason is rtg_block_unknown too (%s)" % [slot])
	# No destination, RTG without a block, but a readable lane: the dummy slot
	# takes the lane's own block (BLOCK02), never BLOCK01.
	var lane02 = no_dest.duplicate()
	lane02["transfer_position_code"] = "BLOCK02-TL"
	slot = simulator._rtg_slot(unnamed, lane02, "leg:4103")
	_assert(str(slot.get("position_code", "")).begins_with("BLOCK02-DUMMY-"), "D-132 G3: a readable BLOCK02 lane names the dummy slot's block (%s)" % [slot])
	# Unchanged (D-009): no destination, readable own lane, RTG in BLOCK01 ->
	# the seeded BLOCK01 dummy slot, same on a rerun.
	var own_lane = no_dest.duplicate()
	own_lane["transfer_position_code"] = "BLOCK01-TL"
	var a: Dictionary = simulator._rtg_slot(simulator._ches[RTG_ID], own_lane, "leg:4103")
	var b: Dictionary = simulator._rtg_slot(simulator._ches[RTG_ID], own_lane, "leg:4103")
	var seeded = SimRandom.new(42).draw_wait_s("RTG01", "slot:leg:4103", 0, 1, 20)
	_assert(str(a.get("position_code", "")) == "BLOCK01-DUMMY-%02d" % seeded and a == b and not a.has("refused"), "D-009 unchanged: no destination with the readable own lane keeps the seeded dummy slot (%s)" % [a])
	# Unchanged: a commanded destination slot is echoed as is.
	var commanded = {"destination_inventory_position_id": 0, "destination_position_id": 5012, "destination_position_code": "BLOCK01.5.1.01"}
	slot = simulator._rtg_slot(unnamed, commanded, "leg:4103")
	_assert(int(slot.get("position_id", 0)) == 5012 and str(slot.get("position_code", "")) == "BLOCK01.5.1.01", "Commanded slot echoed (%s)" % [slot])
	_free_simulator(simulator)
	# Command path (already fail closed by D-128 C): no destination and no lane
	# is a visible failed / rtg_block_unknown, and nothing is dropped.
	var chain = _new_chain_simulator(42, QC_LAT)
	_run_chain(chain, false, {"Command/TransferPositionCode": null})
	var results = _results(chain)
	var failed = _find(results, "RTG01", "failed")
	_assert(str(failed.get("Command/Result/Reason", "")) == "rtg_block_unknown" and _find(results, "RTG01", "container_dropped").is_empty(), "D-128 C: RTG leg with no destination and no lane fails rtg_block_unknown and drops nothing (%s)" % [failed])
	_free_simulator(chain)


## #174 QA n-1: the defence-in-depth refusal in the RTG start path (when
## `_rtg_slot` returns refused) is unreachable through commands, because
## `_rtg_leg_rejection` (D-128 C / D-129) refuses such legs at receipt. This
## subclass accepts every RTG leg at receipt, standing in for a bypass, a
## restored leg or a future caller, so the start path itself is exercised.
class _D132BypassReceiptCheck:
	extends "res://source/headless/HeadlessSimulator.gd"
	var rtg_slot_calls := 0

	func _rtg_leg_rejection(_che: Dictionary, _metrics: Dictionary) -> Array:
		return []

	func _rtg_slot(che: Dictionary, command: Dictionary, command_key: String) -> Dictionary:
		rtg_slot_calls += 1
		return super._rtg_slot(che, command, command_key)


## Same setup as `_new_chain_simulator`, on the receipt-check bypass.
func _d132_bypass_simulator() -> HeadlessSimulator:
	_cleanup_state_file()
	var simulator = _D132BypassReceiptCheck.new()
	var fake = FakeSparkplugManager.new()
	simulator._session_id = SESSION_ID
	simulator._site_id = SITE_ID
	simulator._configuration_revision = 7
	simulator._configuration_checksum = "checksum-7"
	simulator._mqtt._manager = fake
	simulator._mqtt._connected = true
	simulator._mqtt_connected = true
	simulator._random = SimRandom.new(42, "test-run")
	simulator._clock = SimClock.new(100, 1.0)
	simulator._start_epoch_ms = 1764583200000
	simulator.configure_timing_profile(_harness_profile())
	simulator._ches = {
		QC_ID: _che(QC_ID, "QC01", QC_LAT, QC_LON),
		TT_ID: _che(TT_ID, "TT01", QC_LAT, QC_LON),
	}
	var rtg = _che(RTG_ID, "RTG01", BLOCK_LAT, QC_LON)
	rtg["equipment_type_code"] = "RTG"
	simulator._ches[RTG_ID] = rtg
	return simulator


func _test_d132_rtg_start_refusal_branch():
	# RTG without a block, leg with no destination and no lane: `_rtg_slot`
	# refuses, and the start path must fail the leg and release the RTG.
	var simulator = _d132_bypass_simulator()
	var metrics = _rtg_metrics()
	metrics.erase("Command/TransferPositionCode")
	_send(simulator, RTG_ID, _command(RTG_ID, metrics))
	var result = _last_result(simulator)
	var che: Dictionary = simulator._ches[RTG_ID]
	_assert(int(simulator.rtg_slot_calls) == 1, "#174 n-1: the leg passed the receipt check and reached _rtg_slot (calls=%s)" % simulator.rtg_slot_calls)
	_assert(
		str(result.get("Command/Result/Event", "")) == "failed"
		and str(result.get("Command/Result/Reason", "")) == "rtg_block_unknown"
		and str(result.get("Command/Result/Detail", "")) == "Block of the move is unknown",
		"#174 n-1: _rtg_slot refusal in the RTG start path publishes failed / rtg_block_unknown 'Block of the move is unknown' (%s)" % [result]
	)
	_assert(not simulator._active_commands.has(RTG_ID), "#174 n-1: the refused RTG leg is not left active")
	_assert(
		not bool(che.get("working", true)) and not bool(che.get("is_dispatched", true)) and bool(che.get("is_available", false)),
		"#174 n-1: the RTG is released (idle, available) after the refusal (%s)" % [che]
	)
	_assert(_sequence(_results(simulator)) == ["RTG01 failed -"], "#174 n-1: the RTG stack is not started (no acknowledged / started) (%s)" % [_sequence(_results(simulator))])
	# Released for real: the RTG accepts its next leg.
	var retry = _rtg_metrics()
	_send(simulator, RTG_ID, _command(RTG_ID, retry))
	_assert(
		simulator._active_commands.has(RTG_ID) and str(_last_result(simulator).get("Command/Result/Event", "")) == "started",
		"#174 n-1: after the refusal the RTG accepts a valid BLOCK01 leg (%s)" % [_last_result(simulator)]
	)
	_free_simulator(simulator)
	# Control: with the bypass, a valid leg still starts normally.
	var ok = _d132_bypass_simulator()
	ok._ches[RTG_ID]["block_code"] = "BLOCK01"
	_send(ok, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	_assert(ok._active_commands.has(RTG_ID) and _sequence(_results(ok)) == ["RTG01 acknowledged gantry_to_bay", "RTG01 started gantry_to_bay"], "#174 n-1 control: a valid RTG leg through the bypass starts the RTG stack (%s)" % [_sequence(_results(ok))])
	_free_simulator(ok)


# --- TCL-034: timing profiles, no-shows on every side, leg stall clock --------

const TIMING_ENV_KEYS := [
	"SIMULATOR_TIMING_PROFILE", "SIMULATOR_QC_WAIT_MIN_S", "SIMULATOR_QC_WAIT_MAX_S",
	"SIMULATOR_QC_HOLD_WAIT_MIN_S", "SIMULATOR_QC_HOLD_WAIT_MAX_S", "SIMULATOR_RTG_WAIT_MIN_S",
	"SIMULATOR_RTG_WAIT_MAX_S", "SIMULATOR_RTG_HOLD_WAIT_MIN_S", "SIMULATOR_RTG_HOLD_WAIT_MAX_S",
	"SIMULATOR_TT_NO_SHOW_TIMEOUT_S", "SIMULATOR_QC_NO_SHOW_TIMEOUT_S", "SIMULATOR_RTG_NO_SHOW_TIMEOUT_S",
	"SIMULATOR_LEG_STALL_TIMEOUT_S", "SIMULATOR_NO_SHOW_TIMEOUT_ENABLED",
]


func _clear_timing_env():
	for key in TIMING_ENV_KEYS:
		OS.unset_environment(key)
		OS.unset_environment(key.replace("SIMULATOR_", "SIM_"))


## D-051: the realistic hold the profile implies (cycle - simulated motion).
func _realistic_hold(che_kind: String) -> Array:
	return SimTiming.hold_range("realistic", che_kind)


## TCL-034e (D-051): realistic is a full cycle; hold = max(0, cycle - motion).
func _test_hold_derived_from_cycle():
	_assert(SimTiming.PROFILES.realistic.has("rtg_cycle"), "realistic stores the crane cycle (D-051)")
	_assert(SimTiming.QC_REPRESENTATIVE_MOVES.size() == 5, "D-152: QC bounds use five representative moves")
	_assert(SimTiming.RTG_SIMULATED_MOTION_S == SimTiming.REALISTIC_RTG_POSITIONING_S and SimTiming.REALISTIC_RTG_POSITIONING_S == 30, "D-058: the RTG's simulated motion is its ~30 s positioning")
	_assert(SimTiming.hold_range("realistic", "qc") == [48, 132], "D-152: realistic QC cycle bounds")
	_assert(SimTiming.hold_range("realistic", "rtg") == SimTiming.hold_from_cycle(SimTiming.REALISTIC_RTG_CYCLE_S, SimTiming.RTG_SIMULATED_MOTION_S), "RTG hold = cycle - motion")
	_assert(SimTiming.REALISTIC_RTG_CYCLE_S == [60, 60], "Realistic RTG cycle is 60 s (D-054)")
	_assert(SimTiming.hold_from_cycle([60, 70], 15) == [45, 55], "Simulated motion shrinks the hold")
	_assert(SimTiming.hold_from_cycle([60, 70], 65) == [0, 5], "The hold never goes below 0")
	_assert(SimTiming.hold_range("fast", "qc") == [3, 4] and SimTiming.hold_range("fast", "rtg") == [2, 5], "fast keeps its 2..5 s holds as is")


## TCL-034e drift check: docs/scenarios/import_v1.md states the realistic
## cycle as "`SimTiming.REALISTIC_{QC,RTG}_CYCLE_S` ..., currently N s" (or
## "N–M s"); every such figure must equal the constant. Skipped (with a note)
## when the repo docs are not next to the project (e.g. the Docker image).
func _test_import_spec_cycle_matches_constants():
	var path = ProjectSettings.globalize_path("res://").path_join("../../docs/scenarios/import_v1.md").simplify_path()
	if not FileAccess.file_exists(path):
		print("SKIP import_v1.md drift check: %s not found" % path)
		return
	var text = FileAccess.get_file_as_string(path)
	var pattern = RegEx.new()
	pattern.compile("currently (\\d+)(?:\\D(\\d+))? s")
	var checked := {"QC": 0, "RTG": 0}
	for found in pattern.search_all(text):
		var window = text.substr(maxi(0, found.get_start() - 160), mini(160, found.get_start()))
		var low = int(found.get_string(1))
		var high = int(found.get_string(2)) if not found.get_string(2).is_empty() else low
		for kind in ["QC", "RTG"]:
			var token = "QC_CYCLE_BOUNDS_S" if kind == "QC" else "REALISTIC_RTG_CYCLE_S"
			if not window.contains(token):
				continue
			var cycle: Array = SimTiming.qc_cycle_bounds("realistic") if kind == "QC" else SimTiming.REALISTIC_RTG_CYCLE_S
			_assert([low, high] == [int(cycle[0]), int(cycle[1])], "import_v1.md says the realistic %s cycle is %s..%s s but SimTiming has %s" % [kind, low, high, cycle])
			checked[kind] += 1
	_assert(checked.QC >= 1 and checked.RTG >= 1, "import_v1.md names both realistic cycle constants with their figure (%s)" % [checked])


func _test_timing_profiles_and_precedence():
	var plain = HeadlessSimulator.new()
	_assert(plain._timing_profile == "realistic" and plain._qc_wait_s.hold == _realistic_hold("qc") and plain._rtg_wait_s.hold == [24, 70], "Built-in default Sim/Timing/Profile is realistic (D-039, D-152)")
	plain._mqtt.free()
	plain._bootstrap.free()
	plain.free()
	var simulator = _new_chain_simulator(42, QC_LAT)
	_assert(simulator._timing_profile == "fast", "Tests run the harness profile fast")
	_assert(_birth_metric(simulator, "Sim/Timing/Profile") == "fast", "NBIRTH reports Sim/Timing/Profile")
	for name in ["Sim/Timing/TtNoShowTimeoutS", "Sim/Timing/QcNoShowTimeoutS", "Sim/Timing/RtgNoShowTimeoutS"]:
		_assert(_birth_metric(simulator, name) == 300, "NBIRTH %s defaults to 300" % name)
	_assert(_birth_metric(simulator, "Sim/Timing/LegStallTimeoutS") == 600, "NBIRTH LegStallTimeoutS defaults to 600")
	_assert(simulator.configure_timing_profile("REALISTIC"), "realistic profile applies (case-insensitive)")
	_assert(simulator._qc_wait_s.hold == _realistic_hold("qc") and simulator._rtg_wait_s.hold == [24, 70], "realistic: QC hold = cycle - motion; RTG uses D-152 missing-layout bounds [24, 70]")
	_assert(simulator._qc_wait_s.hold == [48, 132], "realistic: D-152 QC cycle bounds 48..132 s")
	_assert(simulator._rtg_wait_s.hold == [24, 70] and simulator._rtg_positioning_s == 140, "realistic missing-layout fallback: RtgPositioningS=140, RtgHold=[24, 70] (D-152)")
	_assert(_birth_metric(simulator, "Sim/Timing/RtgPositioningS") == 140, "NBIRTH reports Sim/Timing/RtgPositioningS (missing-layout fallback 140)")
	_assert(_birth_metric(simulator, "Sim/Timing/QcCycleMinS") == 48 and _birth_metric(simulator, "Sim/Timing/QcCycleMaxS") == 132, "NBIRTH reports QC cycle bounds")
	_assert(_birth_metric(simulator, "Sim/Timing/QcHoldMinS") == _realistic_hold("qc")[0] and _birth_metric(simulator, "Sim/Timing/RtgHoldMaxS") == 70, "NBIRTH reports the actual (effective) hold values")
	_assert(not simulator.configure_timing_profile("turbo") and simulator._timing_profile == "realistic", "Unknown profile keeps the current one")
	_assert(simulator.configure_timing_profile("fast") and simulator._qc_wait_s.hold == [3, 4], "fast: QC hold 2..5 s")
	_assert(simulator._rtg_positioning_s == 1 and _birth_metric(simulator, "Sim/Timing/RtgPositioningS") == 1, "fast: RTG positioning bound 1 s (0 s gantry + 0.2 s return floor, D-152)")
	_assert(not simulator.configure_qc_no_show_timeout("0") and not simulator.configure_rtg_no_show_timeout("x") and not simulator.configure_leg_stall_timeout("-5"), "Invalid time-outs are refused")
	_assert(simulator._qc_no_show_timeout_s == 300 and simulator._rtg_no_show_timeout_s == 300 and simulator._leg_stall_timeout_s == 600, "Refused values keep the defaults")
	_free_simulator(simulator)


## env > profile > default, through the real _configure_timing().
func _test_timing_env_precedence():
	_clear_timing_env()
	var simulator = _new_chain_simulator(42, QC_LAT)
	simulator._configure_timing()
	var qc_real = _realistic_hold("qc")
	var rtg_real = _realistic_hold("rtg")
	_assert(simulator._timing_profile == "realistic" and simulator._qc_wait_s.hold == qc_real, "No env: built-in default profile realistic")
	OS.set_environment("SIMULATOR_TIMING_PROFILE", "fast")
	simulator._configure_timing()
	_assert(simulator._timing_profile == "fast" and simulator._qc_wait_s.hold == [3, 4] and simulator._rtg_wait_s.hold == [2, 3], "env fast beats the default (D-152 fast RTG bounds [2, 3])")
	OS.set_environment("SIMULATOR_TIMING_PROFILE", "realistic")
	OS.set_environment("SIMULATOR_RTG_HOLD_WAIT_MAX_S", str(rtg_real[1] + 40))
	OS.set_environment("SIMULATOR_QC_WAIT_MIN_S", str(qc_real[1] - 5))
	simulator._configure_timing()
	_assert(simulator._qc_wait_s.hold == qc_real, "D-152: generic QC wait key is ignored (%s)" % [simulator._qc_wait_s.hold])
	_assert(simulator._rtg_wait_s.hold == [24, 70], "D-152: RTG hold env override is ignored (%s)" % [simulator._rtg_wait_s.hold])
	OS.set_environment("SIMULATOR_QC_HOLD_WAIT_MIN_S", str(qc_real[1] - 1))
	OS.set_environment("SIMULATOR_QC_NO_SHOW_TIMEOUT_S", "301")
	OS.set_environment("SIMULATOR_RTG_NO_SHOW_TIMEOUT_S", "302")
	OS.set_environment("SIMULATOR_TT_NO_SHOW_TIMEOUT_S", "303")
	OS.set_environment("SIMULATOR_LEG_STALL_TIMEOUT_S", "900")
	simulator._configure_timing()
	_assert(simulator._qc_wait_s.hold == qc_real, "D-152: QC hold key is ignored")
	_assert(simulator._qc_no_show_timeout_s == 301 and simulator._rtg_no_show_timeout_s == 302 and simulator._tt_no_show_timeout_s == 303, "No-show time-outs come from env")
	_assert(simulator._leg_stall_timeout_s == 900 and _birth_metric(simulator, "Sim/Timing/LegStallTimeoutS") == 900, "Leg stall time-out comes from env and is on NBIRTH")
	_clear_timing_env()
	OS.set_environment("SIMULATOR_TIMING_PROFILE", _saved_profile)
	var fresh = _new_chain_simulator(42, QC_LAT)
	OS.set_environment("SIMULATOR_TIMING_PROFILE", "turbo")
	fresh._configure_timing()
	_assert(fresh._timing_profile == "fast" and fresh._qc_wait_s.hold == [3, 4], "Unknown env profile keeps the current one")
	_clear_timing_env()
	OS.set_environment("SIMULATOR_TIMING_PROFILE", _saved_profile)
	_free_simulator(fresh)
	_free_simulator(simulator)


## D-037: in `fast` no step takes longer than 5 s (team assumption, pending E3/Q22).
func _test_fast_profile_steps_capped():
	var simulator = _new_chain_simulator(1, QC_LAT)
	var worst := 0
	for run_seed in range(1, 41):
		simulator._random = SimRandom.new(run_seed, "test-run")
		for leg in range(1, 26):
			worst = maxi(worst, int(simulator._qc_wait_s.hold[1]))
			worst = maxi(worst, simulator._draw_rtg_wait_s(simulator._ches[RTG_ID], "rtg:leg:%d" % leg, 0, "hold"))
	_assert(worst <= SimTiming.FAST_STEP_CAP_S and worst >= 2, "fast: every drawn hold is 2..5 s (max %s)" % worst)
	_free_simulator(simulator)
	for run_seed in [3, 42, 2024]:
		var chain = _new_chain_simulator(run_seed, QC_LAT)
		_run_chain(chain, true)
		var results = _results(chain)
		var qc_hold = int(_find(results, "QC01", "handoff_completed")["Sim/TimeMs"]) - int(_find(results, "QC01", "container_picked_up")["Sim/TimeMs"])
		var rtg_hold = int(_find(results, "RTG01", "container_dropped")["Sim/TimeMs"]) - int(_find(results, "RTG01", "handoff_completed")["Sim/TimeMs"])
		_assert(qc_hold <= 5000 and rtg_hold <= 5000, "fast chain (seed %s): QC %s ms, RTG %s ms <= 5 s" % [run_seed, qc_hold, rtg_hold])
		_assert(chain._active_commands.is_empty(), "fast chain (seed %s) finishes" % run_seed)
		_free_simulator(chain)


func _profile_trace(run_seed: int, profile: String) -> Array:
	var simulator = _new_chain_simulator(run_seed, QC_LAT - 0.0036)
	simulator.configure_timing_profile(profile)
	_command_counter = 400
	_run_chain(simulator, true)
	var trace: Array = []
	for item in _results(simulator):
		trace.append([item.device, item.m["Command/Result/Event"], item.m.get("Work/State", ""), int(item.m["Sim/TimeMs"])])
	_assert(simulator._active_commands.is_empty(), "%s chain (seed %s) finishes" % [profile, run_seed])
	_free_simulator(simulator)
	return trace


## D-016 per profile: same seed -> same states, order and sim times.
func _test_profile_determinism():
	var fast_a = _profile_trace(2024, "fast")
	var fast_b = _profile_trace(2024, "fast")
	var real_a = _profile_trace(2024, "realistic")
	var real_b = _profile_trace(2024, "realistic")
	_assert(not fast_a.is_empty() and fast_a == fast_b, "fast: deterministic per seed")
	_assert(not real_a.is_empty() and real_a == real_b, "realistic: deterministic per seed")
	_assert(fast_a != real_a, "The profile changes the run")
	# A fixed realistic cycle (TCL-034e default [60, 60]) draws no randomness, so
	# another seed only changes the run when the cycle is a range (D-054 fixed it at 60 s).
	# D-152: crane timing is position-based; other seeds give the same crane cycles.
	_assert(_profile_trace(77, "realistic") == real_a, "realistic: D-152 position-based cycles do not depend on the seed")
	_assert(_profile_trace(1, "fast") == fast_a and _profile_trace(3, "fast") == fast_a, "fast: D-152 position-based cycles do not depend on the seed")
	var qc_hold := 0
	var picked := -1
	for row in real_a:
		if row[0] == "QC01" and row[1] == "container_picked_up":
			picked = row[3]
		if row[0] == "QC01" and row[1] == "handoff_completed":
			qc_hold = row[3] - picked
	_assert(qc_hold >= _realistic_hold("qc")[0] * 1000, "realistic: the QC holds >= the cycle minimum (%s ms)" % qc_hold)


## TCL-011 §8(g): every time-out >= 2 x the profile's worst normal wait.
func _test_timing_margins_both_profiles():
	for profile in SimTiming.profile_names():
		var simulator = _new_chain_simulator(42, QC_LAT)
		_apply_4x3_layout(simulator)
		_assert(simulator.configure_timing_profile(profile), "%s applies" % profile)
		var violations = simulator.timing_margin_violations()
		_assert(violations.is_empty(), "%s: time-outs >= 2 x worst normal wait (%s)" % [profile, violations])
		var waits = SimTiming.worst_normal_waits_s(simulator._qc_wait_s.hold, simulator._rtg_wait_s.hold, simulator._default_speed_mps, simulator._rtg_positioning_s)
		for key in waits:
			var timeout = simulator._tt_no_show_timeout_s if key in ["W1", "W4"] else (simulator._qc_no_show_timeout_s if key == "W2" else simulator._rtg_no_show_timeout_s)
			_assert(timeout >= 2 * int(waits[key]), "%s %s: %s s >= 2 x %s s" % [profile, key, timeout, waits[key]])
		var phase_s = SimTiming.longest_motion_or_work_s(simulator._qc_wait_s.hold, simulator._rtg_wait_s.hold, simulator._default_speed_mps, simulator._rtg_positioning_s)
		_assert(simulator._leg_stall_timeout_s >= 2 * phase_s, "%s: stall %s s >= 2 x longest motion/work phase %s s (N2)" % [profile, simulator._leg_stall_timeout_s, phase_s])
		_free_simulator(simulator)
	var tight = _new_chain_simulator(42, QC_LAT)
	_apply_4x3_layout(tight)
	tight.configure_timing_profile("realistic")
	# W2 worst = realistic QC hold max; one second under 2 x that must be reported.
	tight.configure_qc_no_show_timeout(str(2 * _realistic_hold("qc")[1] - 1))
	_assert(tight.timing_margin_violations().size() == 1, "A too-short W2 time-out is reported (%s)" % [tight.timing_margin_violations()])
	_free_simulator(tight)


## W2: the TT waits at the QC lane with H1 and the QC never comes.
func _test_tt_waits_for_qc_no_show_w2():
	var simulator = _new_simulator(13, QC_LAT - 0.0036)
	_assert(simulator.configure_qc_no_show_timeout("30"), "Short test-only W2 time-out")
	var tt = _command(TT_ID, _tt_metrics())
	_send(simulator, TT_ID, tt)
	_run_until(simulator, func(): return _events_of(_results(simulator), "TT01").has("handoff_timed_out"), 2000)
	var results = _results(simulator)
	var arrived = _find(results, "TT01", "arrived_at_source")
	var timed_out = _find(results, "TT01", "handoff_timed_out")
	_assert(not timed_out.is_empty(), "W2: the TT reports handoff_timed_out")
	_assert(int(timed_out.get("Sim/TimeMs", 0)) == int(arrived["Sim/TimeMs"]) + 30000, "W2 fires 30 s sim after the TT arrived at the QC lane")
	_assert(str(timed_out.get("Command/Result/CommandId", "")) == str(tt["Command/Id"]), "W2 is reported on the TT leg")
	_assert(str(timed_out.get("Command/Result/HandoffRole", "")) == "receiver" and int(timed_out.get("Command/Result/CounterpartCheId", 0)) == QC_ID, "W2: TT is the receiver, the absent QC its counterpart")
	_assert(str(timed_out.get("Command/Result/HandoffId", "")) == HANDOFF_ID, "W2 carries H1")
	_run_steps(simulator, 600)
	_assert(_events_of(_results(simulator), "TT01").count("handoff_timed_out") == 3, "W2 repeats every 30 s while the TT keeps waiting (D-059)")
	_assert(_tt_phase(simulator) == "at_source_waiting", "The TT waits for OES to cancel")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_run_steps(simulator, 200)
	_assert(_find(_results(simulator), "QC01", "handoff_completed").is_empty(), "A QC after the TT time-out gets no transfer")
	_send(simulator, TT_ID, _cancel(TT_ID, str(tt["Command/Id"])))
	_assert(not simulator._active_commands.has(TT_ID), "OES cancel clears the TT")
	_free_simulator(simulator)


## W2 during a realistic hold is normal waiting (TCL-011 §4): no time-out.
func _test_realistic_hold_is_not_a_w2_no_show():
	var simulator = _new_chain_simulator(21, QC_LAT)
	simulator.configure_timing_profile("realistic")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "realistic H1 completes")
	var results = _results(simulator)
	var waited = int(_find(results, "TT01", "handoff_completed")["Sim/TimeMs"]) - int(_find(results, "TT01", "arrived_at_source")["Sim/TimeMs"])
	# The TT arrives one fixed step after the QC command, so it waits hold - 1 step.
	_assert(waited >= _realistic_hold("qc")[0] * 1000 - simulator._clock.step_ms and not _events_of(results, "TT01").has("handoff_timed_out"), "TT waited %s ms through the hold without a time-out" % waited)
	_free_simulator(simulator)


## W3: the TT waits at the block lane with H2 and the RTG never comes.
func _test_tt_waits_for_rtg_no_show_w3():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_assert(simulator.configure_rtg_no_show_timeout("30"), "Short test-only W3 time-out")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "H1 completes")
	var assign = _command(TT_ID, _assign_metrics())
	_send(simulator, TT_ID, assign)
	_assert(_run_until(simulator, func(): return _events_of(_results(simulator), "TT01").has("handoff_timed_out"), 2000), "W3 fires")
	var results = _results(simulator)
	var arrived = _find(results, "TT01", "arrived_at_destination")
	var timed_out = _find(results, "TT01", "handoff_timed_out")
	_assert(int(timed_out["Sim/TimeMs"]) == int(arrived["Sim/TimeMs"]) + 30000, "W3 fires 30 s sim after the TT waits at the block lane with H2")
	_assert(str(timed_out["Command/Result/CommandId"]) == str(assign["Command/Id"]), "W3 is reported on the assign_handoff id (like the H2 handoff_completed)")
	_assert(str(timed_out["Command/Result/HandoffRole"]) == "giver" and int(timed_out["Command/Result/CounterpartCheId"]) == RTG_ID, "W3: TT is the giver, the absent RTG its counterpart")
	_assert(str(timed_out["Command/Result/HandoffId"]) == HANDOFF_ID_2, "W3 carries H2")
	_assert(int(simulator._active_commands[TT_ID].load_container_visit_id) == 101, "The TT keeps the box until OES cancels")
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	_run_steps(simulator, 200)
	_assert(_find(_results(simulator), "RTG01", "handoff_completed").is_empty(), "An RTG after the TT time-out gets no transfer")
	_free_simulator(simulator)


## TCL-011 rev 2 (S1): when W3 (TT giver waiting for the RTG) and W4 (RTG
## receiver waiting for the TT) fall due in the same tick, Godot publishes the
## giver's handoff_timed_out first, closes the hand-off locally, and the
## receiver does not publish. One required event, deterministic for a seed,
## independent of CHE iteration order.
func _test_same_tick_giver_first_w3_w4():
	_assert_same_tick_w3_w4(false)
	_assert_same_tick_w3_w4(true)


func _assert_same_tick_w3_w4(reversed_order: bool):
	var label = "reversed CHE order" if reversed_order else "default CHE order"
	var simulator = _waiting_h2_simulator()
	if reversed_order:
		_reverse_iteration_order(simulator)
	# Both clocks already running on the same HandoffId; pairing was blocked
	# in the setup so the no-shows can fall due (if both CHEs were ready, the
	# hand-off would happen).
	var start_ms = int(simulator._clock.now_ms)
	simulator._active_commands[TT_ID]["handoff_wait_since_ms"] = start_ms
	simulator._active_commands[RTG_ID]["waiting_since_ms"] = start_ms
	var before = _timeout_results(_results(simulator)).size()
	_assert(_run_until(simulator, func(): return _timeout_results(_results(simulator)).size() > before, 2000), "W3 and W4 due in the same tick must publish (%s)" % label)
	var timeouts = _timeout_results(_results(simulator)).slice(before)
	_assert(timeouts.size() == 1, "S1: exactly one handoff_timed_out when W3 and W4 fall due together (%s: %s)" % [label, timeouts])
	var item = timeouts[0]
	_assert(item.device == "TT01", "S1: the giver (TT / W3) publishes (%s: %s)" % [label, item.device])
	_assert(str(item.m.get("Command/Result/HandoffRole", "")) == "giver", "S1: the report is the giver's (%s)" % label)
	_assert(str(item.m.get("Command/Result/HandoffId", "")) == HANDOFF_ID_2, "S1: the report carries H2 (%s)" % label)
	_assert(int(item.m.get("Sim/TimeMs", 0)) == start_ms + 30000, "S1: both clocks expire at wait start + 30 s (%s)" % label)
	_assert(_events_of(_results(simulator), "RTG01").count("handoff_timed_out") == 0, "S1: the receiver (RTG / W4) does not publish (%s)" % label)
	_assert(_events_of(_results(simulator), "TT01").count("handoff_timed_out") == 1, "S1: the giver alone publishes the first report (%s)" % label)
	_assert(str(simulator._active_commands[RTG_ID].get("handoff_timed_out_id", "")) == HANDOFF_ID_2 and bool(simulator._active_commands[RTG_ID].get("handoff_timed_out", false)), "S1: the hand-off is closed locally on the receiver too (%s)" % label)
	_assert(not _events_of(_results(simulator), "RTG01").has("handoff_completed") and not _events_of(_results(simulator), "TT01").has("failed"), "S1: no transfer and no stall (%s)" % label)
	# A later step must not let the closed receiver publish or complete.
	_run_steps(simulator, 20)
	_assert(_timeout_results(_results(simulator)).size() == before + 1, "S1: still one report after further steps (%s)" % label)
	_free_simulator(simulator)


## H1 completed, H2 assigned, TT at the block lane and RTG in waiting_for_tt,
## both no-show clocks 30 s (test-only).
func _waiting_h2_simulator() -> HeadlessSimulator:
	var simulator = _new_chain_simulator(42, QC_LAT)
	_assert(simulator.configure_rtg_no_show_timeout("30") and simulator.configure_tt_no_show_timeout("30"), "Short test-only W3 and W4 time-outs")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "S1 setup: H1 completes")
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 2000), "S1 setup: TT at the block lane")
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	# Block pairing before the first RTG step, otherwise H2 would complete.
	simulator._active_commands[RTG_ID]["counterpart_che_id"] = 999
	_assert(_run_until(simulator, func(): return str(simulator._active_commands.get(RTG_ID, {}).get("work_state", "")) == "waiting_for_tt", 200), "S1 setup: RTG waiting for the TT")
	return simulator


func _timeout_results(results: Array) -> Array:
	var out: Array = []
	for item in results:
		if str(item.m.get("Command/Result/Event", "")) == "handoff_timed_out":
			out.append(item)
	return out


## Rebuild _ches and _active_commands in reverse insertion order so a bug that
## published in CHE-map order would show up as the receiver going first.
func _reverse_iteration_order(simulator: HeadlessSimulator):
	simulator._ches = _reversed_dict(simulator._ches)
	simulator._active_commands = _reversed_dict(simulator._active_commands)


func _reversed_dict(source: Dictionary) -> Dictionary:
	var keys: Array = source.keys()
	keys.reverse()
	var out := {}
	for key in keys:
		out[key] = source[key]
	return out


## TCL-011 rev 2 (S1): same giver-first rule at H1, when W1 (QC giver waiting
## for the TT) and W2 (TT receiver waiting for the QC) fall due together.
func _test_same_tick_giver_first_w1_w2():
	_assert_same_tick_w1_w2(false)
	_assert_same_tick_w1_w2(true)


func _assert_same_tick_w1_w2(reversed_order: bool):
	var label = "reversed CHE order" if reversed_order else "default CHE order"
	var simulator = _waiting_h1_simulator()
	if reversed_order:
		_reverse_iteration_order(simulator)
	var start_ms = int(simulator._clock.now_ms)
	simulator._active_commands[QC_ID]["waiting_since_ms"] = start_ms
	simulator._active_commands[TT_ID]["handoff_wait_since_ms"] = start_ms
	var before = _timeout_results(_results(simulator)).size()
	_assert(_run_until(simulator, func(): return _timeout_results(_results(simulator)).size() > before, 2000), "W1 and W2 due in the same tick must publish (%s)" % label)
	var timeouts = _timeout_results(_results(simulator)).slice(before)
	_assert(timeouts.size() == 1, "S1: exactly one handoff_timed_out when W1 and W2 fall due together (%s: %s)" % [label, timeouts])
	var item = timeouts[0]
	_assert(item.device == "QC01", "S1: the giver (QC / W1) publishes (%s: %s)" % [label, item.device])
	_assert(str(item.m.get("Command/Result/HandoffId", "")) == HANDOFF_ID, "S1: the report carries H1 (%s)" % label)
	_assert(int(item.m.get("Sim/TimeMs", 0)) == start_ms + 30000, "S1: both clocks expire at wait start + 30 s (%s)" % label)
	_assert(_events_of(_results(simulator), "TT01").count("handoff_timed_out") == 0, "S1: the receiver (TT / W2) does not publish (%s)" % label)
	_assert(_events_of(_results(simulator), "QC01").count("handoff_timed_out") == 1, "S1: the giver alone publishes the first report (%s)" % label)
	_assert(str(simulator._active_commands[TT_ID].get("handoff_timed_out_id", "")) == HANDOFF_ID, "S1: the hand-off is closed locally on the receiver too (%s)" % label)
	_assert(not _events_of(_results(simulator), "QC01").has("handoff_completed") and not _events_of(_results(simulator), "TT01").has("failed"), "S1: no transfer and no stall (%s)" % label)
	_run_steps(simulator, 20)
	_assert(_timeout_results(_results(simulator)).size() == before + 1, "S1: still one report after further steps (%s)" % label)
	_free_simulator(simulator)


## Receiver clock expires first, giver not yet due: only the receiver publishes,
## the hand-off is closed, and the giver does not publish when its clock later
## falls due. Same H1 harness as the W1+W2 same-tick case.
func _test_receiver_due_first_giver_not_yet():
	var simulator = _waiting_h1_simulator("60", "30")
	var start_ms = int(simulator._clock.now_ms)
	simulator._active_commands[QC_ID]["waiting_since_ms"] = start_ms
	simulator._active_commands[TT_ID]["handoff_wait_since_ms"] = start_ms
	var before = _timeout_results(_results(simulator)).size()
	_assert(_run_until(simulator, func(): return _timeout_results(_results(simulator)).size() > before, 2000), "Receiver-due-first must publish W2")
	var timeouts = _timeout_results(_results(simulator)).slice(before)
	_assert(timeouts.size() == 1, "Receiver-due-first: exactly one handoff_timed_out (%s)" % [timeouts])
	var item = timeouts[0]
	_assert(item.device == "TT01", "Receiver-due-first: the receiver (TT / W2) publishes (%s)" % item.device)
	_assert(str(item.m.get("Command/Result/HandoffRole", "")) == "receiver", "Receiver-due-first: the report is the receiver's")
	_assert(str(item.m.get("Command/Result/HandoffId", "")) == HANDOFF_ID, "Receiver-due-first: the report carries H1")
	_assert(int(item.m.get("Sim/TimeMs", 0)) == start_ms + 30000, "Receiver-due-first: W2 expires at wait start + 30 s")
	_assert(_events_of(_results(simulator), "QC01").count("handoff_timed_out") == 0, "Receiver-due-first: the giver (QC / W1) does not publish")
	_assert(str(simulator._active_commands[QC_ID].get("handoff_timed_out_id", "")) == HANDOFF_ID and bool(simulator._active_commands[QC_ID].get("handoff_timed_out", false)), "Receiver-due-first: the hand-off is closed locally on the giver too")
	_run_until(simulator, func(): return int(simulator._clock.now_ms) >= start_ms + 60000, 1000)
	_run_steps(simulator, 20)
	var later = _timeout_results(_results(simulator)).slice(before)
	_assert(later.size() == 2 and later.all(func(r): return r.device == "TT01"), "Receiver-due-first: giver still silent after its own clock falls due; only the receiver repeats (D-059) (%s)" % [later.size()])
	_assert(_events_of(_results(simulator), "QC01").count("handoff_timed_out") == 0, "Receiver-due-first: QC never publishes")
	_free_simulator(simulator)


## QC in waiting_for_tt and TT at the QC lane, pairing blocked, both no-show
## clocks as given (defaults 30 s, test-only).
func _waiting_h1_simulator(tt_timeout_s := "30", qc_timeout_s := "30") -> HeadlessSimulator:
	var simulator = _new_simulator(13, QC_LAT)
	_assert(simulator.configure_tt_no_show_timeout(tt_timeout_s) and simulator.configure_qc_no_show_timeout(qc_timeout_s), "Short test-only W1 and W2 time-outs")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	# Block pairing before the first step, otherwise H1 would complete.
	simulator._active_commands[QC_ID]["counterpart_che_id"] = 999
	_assert(_run_until(simulator, func(): return str(simulator._active_commands.get(QC_ID, {}).get("work_state", "")) == "waiting_for_tt" and _tt_phase(simulator) == "at_source_waiting", 2000), "S1 setup: QC waiting for the TT and TT at the QC lane")
	return simulator


## TCL-011 §8(d): a live leg without progress for LegStallTimeoutS stalls.
## Here the TT crawls (0.1 m/s) so it is still driving when the clock expires:
## it starts at the QC lane, so H1 completes and the stall is in the loaded
## drive before the H2 assign. D-056 GD-2 (§2.2): the stall is skipped
## (tt_drive_to_source/destination are motion phases): the TT snaps to the
## block lane with the box, no `failed`, no box clear; it then waits in the
## manual-dispatch gap. GD-2 rewrite (was: failed, CHE idle, box cleared).
func _test_leg_stall_clock():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_assert(simulator.configure_leg_stall_timeout("60"), "Short test-only stall clock")
	simulator._default_speed_mps = 0.1
	var tt = _command(TT_ID, _tt_metrics())
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, tt)
	_run_steps(simulator, 700)
	var results = _results(simulator)
	var skip = _synthetic(results)
	_assert(skip.size() == 1 and str(skip[0].m["Command/Result/Event"]) == "arrived_at_destination", "Stall: one synthetic arrived_at_destination (%s)" % skip.size())
	_assert(not _events_of(results, "TT01").has("failed"), "Stall: no failed under tcl-002.5 (skip applies)")
	if skip.size() == 1:
		var m: Dictionary = skip[0].m
		var at = int(m["Sim/TimeMs"])
		_assert(str(m["Command/Result/CommandId"]) == str(tt["Command/Id"]) and str(m["Command/Result/SkippedCommandId"]) == str(tt["Command/Id"]), "Stall skip is reported on the leg")
		_assert(str(m["Command/Result/SkipWait"]) == "STALL" and str(m["Command/Result/SkippedStep"]) == "tt_drive_to_destination", "Stall skip: STALL / tt_drive_to_destination")
		_assert(str(m["Command/Result/SkipReason"]) == "SIMULATOR_FAILURE", "Stall skip reason is SIMULATOR_FAILURE")
		_assert(str(m["Command/Result/SkipDetail"]) == "no progress on TT01 within 60 s", "Stall detail names the CHE and N (%s)" % m["Command/Result/SkipDetail"])
		_assert(at == _last_result_ms(results, "TT01", at) + 60000 and int(m["Command/Result/StuckSinceMs"]) == at - 60000, "Stall fires 60 s after the last progress; StuckSinceMs is that progress")
		_assert(str(m["Command/Result/SkipId"]) == SKIP_ID_H1_TT_DRIVE_TO_DESTINATION, "Before the H2 assign the stall SkipId uses H1")
		_assert(int(m.get("Carrying/ContainerVisitId", -1)) == 101, "The synthetic arrival still carries the box")
	_assert(simulator._active_commands.has(TT_ID) and bool(simulator._ches[TT_ID].is_dispatched), "The TT stays on its live leg (no failed, flow continues)")
	_assert(_tt_phase(simulator) == "at_destination_waiting" and int(simulator._active_commands[TT_ID].load_container_visit_id) == 101, "The TT waits at the block lane with the box")
	_assert(skip.size() == 1 and simulator._skips_applied == 1, "Stall fires once")
	_free_simulator(simulator)


## Time of the last result on `device` before `before_ms` (the last progress).
func _last_result_ms(results: Array, device: String, before_ms: int) -> int:
	var last := -1
	for item in results:
		var at = int(item.m["Sim/TimeMs"])
		if item.device == device and at < before_ms:
			last = maxi(last, at)
	return last


## B1 (ii): the loaded TT waiting at the block lane for the manual dispatch #2
## (no H2 yet) is waiting on OES: > 600 s of sim time raises nothing, and a
## 10 x LegStallTimeoutS wait with a short clock raises nothing either.
func _test_stall_paused_in_manual_dispatch_wait():
	for stall_s in [600, 60]:
		var simulator = _new_chain_simulator(42, QC_LAT)
		simulator.configure_leg_stall_timeout(str(stall_s))
		var tt = _command(TT_ID, _tt_metrics())
		_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
		_send(simulator, TT_ID, tt)
		_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 2000), "TT reaches the block lane")
		var wait_s = maxi(650, 10 * stall_s)
		_run_steps(simulator, wait_s * 10)
		var events = _events_of(_results(simulator), "TT01")
		_assert(not events.has("failed") and not events.has("handoff_timed_out"), "Stall %s s: %s s waiting for manual H2 dispatch raises nothing (%s)" % [stall_s, wait_s, events])
		_assert(_tt_phase(simulator) == "at_destination_waiting" and int(simulator._active_commands[TT_ID].get("stall_running_ms", -1)) == 0, "The stall clock stayed paused")
		# Dispatch #2 arrives late: the hand-off still works.
		_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
		_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
		_run_until(simulator, func(): return simulator._active_commands.is_empty(), 3000)
		_assert(not _find(_results(simulator), "TT01", "handoff_completed").is_empty() and simulator._active_commands.is_empty(), "Late dispatch #2 completes H2 normally")
		_free_simulator(simulator)


## B1: a real stall while moving still fires after 600 s (default clock).
## D-056 GD-2 (§2.2, tt_drive_to_source): it is skipped, not failed: the TT
## (no QC command) snaps to the QC lane, arrived_at_source without
## waiting_for_handoff, and W2 opens with its own clock; with no QC at all
## that wait later takes today's §2.5 report. GD-2 rewrite (was: failed).
func _test_stall_fires_while_moving():
	var simulator = _new_simulator(5, QC_LAT - 0.0036)
	simulator._default_speed_mps = 0.1
	var tt = _command(TT_ID, _tt_metrics())
	_send(simulator, TT_ID, tt)
	_run_steps(simulator, 6200)
	var results = _results(simulator)
	var skip = _synthetic(results)
	_assert(skip.size() == 1 and str(skip[0].m["Command/Result/Event"]) == "arrived_at_source", "Moving stall: one synthetic arrived_at_source (%s)" % skip.size())
	_assert(not _events_of(results, "TT01").has("failed") and not _events_of(results, "TT01").has("waiting_for_handoff"), "Moving stall: no failed, no waiting_for_handoff (E7)")
	if skip.size() == 1:
		var at = int(skip[0].m["Sim/TimeMs"])
		_assert(at == _last_result_ms(results, "TT01", at) + 600000, "Moving stall fires 600 s after the last progress result")
		_assert(str(skip[0].m["Command/Result/SkipDetail"]) == "no progress on TT01 within 600 s", "Detail quotes 600 s")
		_assert(str(skip[0].m["Command/Result/SkippedStep"]) == "tt_drive_to_source" and str(skip[0].m["Command/Result/SkipId"]) == SKIP_ID_H1_TT_DRIVE_TO_SOURCE, "Moving stall: tt_drive_to_source on H1")
		_assert(is_equal_approx(float(simulator._ches[TT_ID].latitude), QC_LAT) and _tt_phase(simulator) == "at_source_waiting", "Moving stall: the TT is at the QC lane")
		_assert(int(simulator._active_commands[TT_ID].handoff_wait_since_ms) == at, "Moving stall: W2 opens at the skip tick")
		_run_until(simulator, func(): return not _timeout_results(_results(simulator)).is_empty(), 4000)
		var report = _timeout_results(_results(simulator))
		_assert(report.size() == 1 and int(report[0].m["Sim/TimeMs"]) == at + 300000 and not report[0].m.has("Command/Result/Synthetic"), "Moving stall: no QC command, the new W2 reports at 300 s (§2.5)")
	_free_simulator(simulator)


## B1: a real stall while working (a crane hold longer than the clock) fires.
## D-056 GD-2 (§2.2, qc_cycle): the cycle ends at the stall instead of a
## `failed`; with no TT command the QC keeps the box and W1 opens with its
## own clock, later today's §2.5 report. GD-2 rewrite (was: failed).
func _extend_qc_phase(simulator: HeadlessSimulator, phase: String, ms: int):
	if not simulator._active_commands.has(QC_ID):
		return
	var sp: Dictionary = simulator._active_commands[QC_ID].get("spreader", {})
	if sp.is_empty():
		return
	sp["durations_ms"][phase] = ms
	if str(sp.get("phase", "")) == phase:
		sp["phase_end_ms"] = int(sp.phase_start_ms) + ms


func _test_stall_fires_while_working():
	var simulator = _new_simulator(5, QC_LAT - 0.0036)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_extend_qc_phase(simulator, "clear_up", 700000)
	_run_steps(simulator, 6200)
	var results = _results(simulator)
	var skip = _synthetic(results)
	_assert(skip.size() == 1 and str(skip[0].m["Command/Result/Event"]) == "waiting_for_handoff", "Working stall: the cycle ends, W1 opens (%s)" % skip.size())
	_assert(not _events_of(results, "QC01").has("failed"), "Working stall: the holding QC does not fail")
	if skip.size() == 1:
		var at = int(skip[0].m["Sim/TimeMs"])
		_assert(at == int(_find(results, "QC01", "container_picked_up")["Sim/TimeMs"]) + 600000, "Working stall fires 600 s after last progress (container_picked_up)")
		_assert(str(skip[0].m["Command/Result/SkippedStep"]) == "qc_cycle" and str(skip[0].m["Command/Result/SkipId"]) == SKIP_ID_H1_QC_CYCLE, "Working stall: qc_cycle on H1")
		_assert(_work_state(simulator, QC_ID) == "waiting_for_tt" and int(simulator._active_commands[QC_ID].waiting_since_ms) == at, "Working stall: W1 opens at the skip tick")
		_assert(int(simulator._active_commands[QC_ID].load_container_visit_id) == 101, "Working stall: the QC keeps the box")
		_run_until(simulator, func(): return not _timeout_results(_results(simulator)).is_empty(), 4000)
		var report = _timeout_results(_results(simulator))
		_assert(report.size() == 1 and int(report[0].m["Sim/TimeMs"]) == at + 300000 and not report[0].m.has("Command/Result/Synthetic"), "Working stall: no TT command, the new W1 reports at 300 s (§2.5)")
	_free_simulator(simulator)


## B1 (i): the stall clock is paused in every no-show wait, so it never
## pre-empts a no-show even when the no-show time-out is longer than the
## stall clock, and stays paused after the no-show until OES cancels.
func _test_stall_paused_in_no_show_waits():
	# W1: QC waits for a TT that never comes.
	var w1 = _new_simulator(11, QC_LAT - 0.0036)
	w1.configure_leg_stall_timeout("60")
	w1.configure_tt_no_show_timeout("120")
	_send(w1, QC_ID, _command(QC_ID, _qc_metrics()))
	_run_steps(w1, 6000)
	var events = _events_of(_results(w1), "QC01")
	_assert(events.has("handoff_timed_out") and not events.has("failed"), "W1 (TtNoShow 120 > stall 60): no-show, never a stall (%s)" % [events])
	_free_simulator(w1)
	# W2: TT at the QC lane waits for a QC that never comes.
	var w2 = _new_simulator(13, QC_LAT - 0.0036)
	# The ~100 s drive to the QC lane is motion, so the clock must exceed it.
	w2.configure_leg_stall_timeout("150")
	w2.configure_qc_no_show_timeout("300")
	_send(w2, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_steps(w2, 6000)
	events = _events_of(_results(w2), "TT01")
	_assert(events.has("handoff_timed_out") and not events.has("failed"), "W2 (QcNoShow 300 > stall 150): no-show, never a stall (%s)" % [events])
	_free_simulator(w2)
	# W3: TT at the block lane with H2 waits for an RTG that never comes.
	var w3 = _new_chain_simulator(42, QC_LAT)
	w3.configure_leg_stall_timeout("60")
	w3.configure_rtg_no_show_timeout("120")
	_send(w3, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(w3, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(w3, func(): return _tt_phase(w3) == "driving_to_destination", 2000), "W3 setup: H1 completes")
	_send(w3, TT_ID, _command(TT_ID, _assign_metrics()))
	_run_steps(w3, 6000)
	var timed_out = _find(_results(w3), "TT01", "handoff_timed_out")
	_assert(not timed_out.is_empty() and str(timed_out.get("Command/Result/HandoffId", "")) == HANDOFF_ID_2, "W3 (RtgNoShow 120 > stall 60) times out as no RTG")
	_assert(not _events_of(_results(w3), "TT01").has("failed"), "W3: never a stall")
	_free_simulator(w3)
	# W4: RTG waits at the bay for a TT that never comes.
	var w4 = _new_chain_simulator(42, QC_LAT)
	w4.configure_leg_stall_timeout("60")
	w4.configure_tt_no_show_timeout("120")
	_send(w4, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	_run_steps(w4, 6000)
	events = _events_of(_results(w4), "RTG01")
	_assert(events.has("handoff_timed_out") and not events.has("failed"), "W4 (TtNoShow 120 > stall 60): no-show, never a stall (%s)" % [events])
	_free_simulator(w4)


## Default clocks: a W1 no-show reports, and while OES has not cancelled the
## QC is waiting on OES, so the stall clock stays paused (B1 ii).
func _test_no_show_paths_do_not_stall():
	var simulator = _new_simulator(11, QC_LAT - 0.0036)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_run_steps(simulator, 8000)
	var events = _events_of(_results(simulator), "QC01")
	_assert(events.has("handoff_timed_out") and not events.has("failed"), "W1 fires; no stall (%s)" % [events])
	_run_steps(simulator, 7000)
	_assert(not _events_of(_results(simulator), "QC01").has("failed"), "Never cancelled: still no stall (waiting on OES)")
	_free_simulator(simulator)


## A stall on one side of an open hand-off settles it once: the TT stalls
## while driving to the block with H2 assigned mid-drive; the RTG is already
## in W4. D-056 GD-2 (§2.2 tt_drive_to_destination, E6): the stall is skipped
## and pairs in the same tick (TT arrived_at_destination, TT giver on the
## assign id, TT completed, RTG receiver), with the same SkipId a W4 skip would
## carry (SkipWait STALL, not part of the id). The RTG's W4 clock never
## reports; the RTG drops normally. GD-2 rewrite (was: TT failed, H2 closed).
func _test_stall_closes_pending_handoff():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_assert(simulator.configure_leg_stall_timeout("60") and simulator.configure_tt_no_show_timeout("120"), "Short stall, longer W4")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	var tt = _command(TT_ID, _tt_metrics())
	_send(simulator, TT_ID, tt)
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "Stall-closes setup: H1 completes")
	simulator._default_speed_mps = 0.1
	var assign = _command(TT_ID, _assign_metrics())
	var rtg = _command(RTG_ID, _rtg_metrics())
	_send(simulator, TT_ID, assign)
	_send(simulator, RTG_ID, rtg)
	_assert(_run_until(simulator, func(): return str(simulator._active_commands.get(RTG_ID, {}).get("work_state", "")) == "waiting_for_tt", 200), "Stall-closes setup: RTG waiting for the TT")
	_assert(_tt_phase(simulator) == "driving_to_destination", "Stall-closes setup: TT still driving to the block")
	var wait_since = int(simulator._active_commands[RTG_ID].get("waiting_since_ms", 0))
	_assert(_run_until(simulator, func(): return not _synthetic(_results(simulator)).is_empty(), 2000), "TT stall must fire while driving with H2 assigned")
	var skip = _synthetic(_results(simulator))
	var got: Array = []
	for item in skip:
		got.append([item.device, str(item.m["Command/Result/Event"]), str(item.m["Command/Result/CommandId"])])
	_assert(got == [
		["TT01", "arrived_at_destination", str(tt["Command/Id"])],
		["TT01", "handoff_completed", str(assign["Command/Id"])],
		["TT01", "completed", str(tt["Command/Id"])],
		["RTG01", "handoff_completed", str(rtg["Command/Id"])],
	], "Stall-closes: the stall skip pairs in the same tick (%s)" % [got])
	for item in skip:
		_assert(str(item.m["Command/Result/SkipWait"]) == "STALL" and str(item.m["Command/Result/SkipId"]) == SKIP_ID_H2_TT_DRIVE_TO_DESTINATION, "Stall-closes: STALL with the W4 SkipId (E6)")
	_assert(not _events_of(_results(simulator), "TT01").has("failed"), "Stall-closes: no TT failed")
	_assert(not simulator._active_commands.has(TT_ID) and _work_state(simulator, RTG_ID) == "holding", "Stall-closes: TT leg done, RTG holds the box")
	_assert(_events_of(_results(simulator), "RTG01").count("handoff_timed_out") == 0 and _events_of(_results(simulator), "TT01").count("handoff_timed_out") == 0, "Stall-closes: no handoff_timed_out at the stall")
	_run_until(simulator, func(): return int(simulator._clock.now_ms) >= wait_since + 120000, 2000)
	_run_steps(simulator, 20)
	_assert(_events_of(_results(simulator), "RTG01").count("handoff_timed_out") == 0, "Stall-closes: RTG no-show stays silent after its clock falls due")
	_assert(_timeout_results(_results(simulator)).is_empty(), "Stall-closes: no handoff_timed_out for H2 at all")
	_assert(simulator._active_commands.is_empty() and not _find(_results(simulator), "RTG01", "container_dropped").has("Command/Result/Synthetic"), "Stall-closes: the RTG drops normally")
	_free_simulator(simulator)


## TCL-011 rev 2 (S4): the retired key only produces a warning; W4 stays on.
func _test_retired_rtg_key_only_warns():
	OS.set_environment("SIMULATOR_RTG_NO_SHOW_TIMEOUT_ENABLED", "false")
	var simulator = _new_chain_simulator(42, QC_LAT)
	simulator._configure_timing()
	_assert(simulator.rtg_no_show_timeout_ms() == simulator._tt_no_show_timeout_s * 1000, "Retired key =false is ignored: W4 stays on")
	_assert(simulator._no_show_timeout_enabled and _birth_metric(simulator, "Sim/Timing/NoShowTimeoutEnabled") == true, "Retired key =false does not turn the D-053 switch off")
	_assert(not HeadlessSimulator.RETIRED_ENV_KEYS.has("SIMULATOR_NO_SHOW_TIMEOUT_ENABLED"), "The new switch is not a retired key")
	OS.unset_environment("SIMULATOR_RTG_NO_SHOW_TIMEOUT_ENABLED")
	_free_simulator(simulator)


## D-053: SIMULATOR_NO_SHOW_TIMEOUT_ENABLED parsing, env path and NBIRTH.
func _test_no_show_switch_parsing():
	var simulator = _new_chain_simulator(42, QC_LAT)
	for text in ["false", "0", "no", "off", " OFF "]:
		_assert(simulator.configure_no_show_timeout_enabled(text) and not simulator._no_show_timeout_enabled, "D-053: '%s' turns the switch off" % text)
	for text in ["true", "1", "yes", "on", "True"]:
		simulator._no_show_timeout_enabled = false
		_assert(simulator.configure_no_show_timeout_enabled(text) and simulator._no_show_timeout_enabled, "D-053: '%s' turns the switch on" % text)
	_assert(not simulator.configure_no_show_timeout_enabled("maybe") and simulator._no_show_timeout_enabled, "D-053: an invalid value keeps the current value")
	_clear_timing_env()
	OS.set_environment("SIMULATOR_TIMING_PROFILE", _saved_profile)
	OS.set_environment("SIMULATOR_NO_SHOW_TIMEOUT_ENABLED", "off")
	simulator._configure_timing()
	_assert(not simulator._no_show_timeout_enabled and _birth_metric(simulator, "Sim/Timing/NoShowTimeoutEnabled") == false, "D-053: env off reaches NBIRTH")
	OS.unset_environment("SIMULATOR_NO_SHOW_TIMEOUT_ENABLED")
	simulator._configure_timing()
	_assert(simulator._no_show_timeout_enabled and _birth_metric(simulator, "Sim/Timing/NoShowTimeoutEnabled") == true, "D-053: no env -> default on")
	_clear_timing_env()
	OS.set_environment("SIMULATOR_TIMING_PROFILE", _saved_profile)
	_free_simulator(simulator)


## D-053 off: no handoff_timed_out ever, the waits are still reported, and
## D-060: the leg stall clock is the backstop in hand-off waits. After
## LegStallTimeoutS (here 60 s) without progress one waiter's leg ends with
## failed / SIMULATOR_FAILURE; that closes the hand-off, so its counterpart
## does not fail too and waits for OES to cancel it.
func _test_no_show_switch_off_all_waits():
	for harness in ["h1", "h2"]:
		var simulator = _waiting_h1_simulator() if harness == "h1" else _waiting_h2_simulator()
		_assert(simulator.configure_no_show_timeout_enabled("false"), "D-053 off (%s)" % harness)
		_assert(simulator.configure_leg_stall_timeout("60"), "Short stall clock (%s)" % harness)
		var start_ms = int(simulator._clock.now_ms)
		_run_until(simulator, func(): return int(simulator._clock.now_ms) >= start_ms + 10 * 30000, 4000)
		var results = _results(simulator)
		var giver = "QC01" if harness == "h1" else "TT01"
		var receiver = "TT01" if harness == "h1" else "RTG01"
		_assert(_timeout_results(results).is_empty(), "D-053 off (%s): no handoff_timed_out after 10 x the time-out" % harness)
		_assert(_events_of(results, giver).has("waiting_for_handoff") and _events_of(results, receiver).has("waiting_for_handoff"), "D-053 off (%s): the waits are still reported" % harness)
		var failed: Array = []
		for item in results:
			if str(item.m["Command/Result/Event"]) == "failed":
				failed.append(item)
		_assert(failed.size() == 1, "D-060 (%s): the stall backstop ends exactly one waiting leg (%s)" % [harness, failed.size()])
		if failed.size() == 1:
			var item = failed[0]
			_assert(str(item.m.get("Command/Result/Reason", "")) == "SIMULATOR_FAILURE", "D-060 (%s): failed with SIMULATOR_FAILURE" % harness)
			_assert(str(item.m.get("Command/Result/Detail", "")).ends_with("within 60 s"), "D-060 (%s): detail names the stall time-out (%s)" % [harness, item.m.get("Command/Result/Detail", "")])
			var last_ms := -1
			for other in results:
				if other == item:
					break
				if other.device == item.device:
					last_ms = int(other.m["Sim/TimeMs"])
			var gap_ms = int(item.m["Sim/TimeMs"]) - last_ms
			_assert(gap_ms >= 60000 and gap_ms <= 60100, "D-060 (%s): fails 60 s (+ at most one 100 ms step) after the leg's last result (%s)" % [harness, gap_ms])
		_assert(simulator._active_commands.size() == 1, "D-060 (%s): the counterpart keeps its leg until OES cancels it" % harness)
		_free_simulator(simulator)
	# Switch on: the stall clock stays paused in waits (the no-show clock owns them).
	var on = _waiting_h1_simulator("600", "600")
	_assert(on.configure_leg_stall_timeout("60"), "Short stall clock (on)")
	var on_start = int(on._clock.now_ms)
	_run_until(on, func(): return int(on._clock.now_ms) >= on_start + 5 * 60000, 4000)
	_assert(not _events_of(_results(on), "QC01").has("failed") and not _events_of(_results(on), "TT01").has("failed"), "D-060: switch on, no stall in waits")
	_free_simulator(on)


## D-053: every waiting period starts its own clock. W2 ends at H1; the
## manual-dispatch gap at the block is not a wait; W3 counts from the H2
## assign. A second QC leg starts W1 from its own hold end.
func _test_no_show_clock_restarts_per_period():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_assert(simulator.configure_qc_no_show_timeout("30") and simulator.configure_rtg_no_show_timeout("30"), "Short test-only W2 and W3 time-outs")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "Periods: W2 ends with H1")
	_assert(not simulator._active_commands[TT_ID].has("handoff_wait_since_ms"), "Periods: the W2 clock is cleared at H1")
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 2000), "Periods: TT at the block without H2")
	var gap_start = int(simulator._clock.now_ms)
	_run_until(simulator, func(): return int(simulator._clock.now_ms) >= gap_start + 60000, 1000)
	_assert(_timeout_results(_results(simulator)).is_empty(), "Periods: the manual-dispatch gap (2 x W3) raises nothing")
	var assign = _command(TT_ID, _assign_metrics())
	var assign_ms = int(simulator._clock.now_ms)
	_send(simulator, TT_ID, assign)
	_assert(int(simulator._active_commands[TT_ID].handoff_wait_since_ms) == assign_ms, "Periods: W3 starts at the assign")
	_assert(_run_until(simulator, func(): return not _timeout_results(_results(simulator)).is_empty(), 1000), "Periods: W3 fires")
	var timed_out = _timeout_results(_results(simulator))[0]
	_assert(timed_out.device == "TT01" and int(timed_out.m["Sim/TimeMs"]) == assign_ms + 30000, "Periods: W3 fires 30 s after the assign, not after the arrival or W2 (%s)" % timed_out.m["Sim/TimeMs"])
	_free_simulator(simulator)
	var first = _qc_command()
	QcDischarge.start(first, 0, 5000, 30000, "fast")
	QcDischarge.step(first, 5000, 0)
	_assert(int(first.waiting_since_ms) == 5000, "Periods: W1 starts at the hold end")
	QcDischarge.step(first, 20000, TT_ID)
	var second = _qc_command()
	QcDischarge.start(second, 100000, 5000, 30000, "fast")
	_assert(int(second.waiting_since_ms) == 0, "Periods: a new QC leg starts with no clock")
	QcDischarge.step(second, 105000, 0)
	_assert(QcDischarge.step(second, 134999, 0).is_empty(), "Periods: second W1 not due before its own lane arrival + 30 s")
	_assert(_names(QcDischarge.step(second, 135000, 0)) == ["handoff_timed_out"], "Periods: second W1 times out 30 s after its own lane arrival")


## D-059 (replaces "one report per hand-off"): after handoff_timed_out the
## waiter stays put until OES cancels, and the same CHE reports again every
## time-out period (here 30 s) while it keeps waiting. Its counterpart never
## reports. Each report has its own Command/Result/Id; OES cancel stops them.
func _test_no_show_repeats_while_waiting():
	for harness in ["h1", "h2"]:
		var simulator = _waiting_h1_simulator() if harness == "h1" else _waiting_h2_simulator()
		var start_ms = int(simulator._clock.now_ms)
		_assert(_run_until(simulator, func(): return not _timeout_results(_results(simulator)).is_empty(), 2000), "Repeat (%s): the first report" % harness)
		_run_until(simulator, func(): return int(simulator._clock.now_ms) >= start_ms + 6 * 30000, 3000)
		var reports = _timeout_results(_results(simulator))
		_assert(reports.size() >= 5, "Repeat (%s): reports keep coming every period (%s)" % [harness, reports.size()])
		var ids := {}
		for i in range(reports.size()):
			ids[str(reports[i].m["Command/Result/Id"])] = true
			_assert(reports[i].device == reports[0].device and str(reports[i].m.get("Command/Result/HandoffRole", "")) == str(reports[0].m.get("Command/Result/HandoffRole", "")), "Repeat (%s): same reporter and role" % harness)
			_assert(str(reports[i].m["Command/Result/CommandId"]) == str(reports[0].m["Command/Result/CommandId"]), "Repeat (%s): same command id" % harness)
			if i > 0:
				_assert(int(reports[i].m["Sim/TimeMs"]) - int(reports[i - 1].m["Sim/TimeMs"]) == 30000, "Repeat (%s): one report per 30 s period" % harness)
		_assert(ids.size() == reports.size(), "Repeat (%s): every report has its own Command/Result/Id" % harness)
		var reporter_id = TT_ID if reports[0].device == "TT01" else (QC_ID if reports[0].device == "QC01" else RTG_ID)
		var leg_id = str(simulator._active_commands[reporter_id].command_id)
		_send(simulator, reporter_id, _cancel(reporter_id, leg_id))
		var after_cancel = reports.size()
		_run_steps(simulator, 900)
		_assert(_timeout_results(_results(simulator)).size() == after_cancel, "Repeat (%s): OES cancel stops the reports" % harness)
		_free_simulator(simulator)


## D-053 off: no no-show can cut a wait short, so only the stall row is checked.
func _test_margins_skip_no_show_when_off():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_apply_4x3_layout(simulator)
	simulator.configure_timing_profile("realistic")
	simulator.configure_qc_no_show_timeout("1")
	_assert(simulator.timing_margin_violations().size() == 1, "On: a 1 s W2 time-out breaks the margin")
	simulator.configure_no_show_timeout_enabled("false")
	_assert(simulator.timing_margin_violations().is_empty(), "Off: no-show margins are skipped (%s)" % [simulator.timing_margin_violations()])
	simulator.configure_leg_stall_timeout("1")
	_assert(simulator.timing_margin_violations().size() == 1, "Off: the stall margin is still checked")
	_free_simulator(simulator)


# --- D-056 GD-3: fault injection ----------------------------------------------

## "device event sim-ms" per result, plus the number of Sparkplug calls: the
## whole observable output of a run, for same-output comparisons.
func _signature(simulator) -> Array:
	var out: Array = []
	for item in _results(simulator):
		out.append("%s %s %s" % [item.device, item.m["Command/Result/Event"], item.m["Sim/TimeMs"]])
	out.append("calls=%d" % simulator._mqtt._manager.calls.size())
	return out


func _ddata_count(simulator, device: String) -> int:
	var count := 0
	for call in simulator._mqtt._manager.calls:
		if str(call[0]) == "DDATA" and str(call[1]) == device:
			count += 1
	return count


# --- POL-14 / D-102: 10-move discharge, 1 QC, 2 TTs, 1 RTG ----------------
#
# A test-side stand-in for OES auto-dispatch (POL-13 rules, DSP _plan_dispatch /
# _choose): H1 goes out as a QC + TT pair only when the QC and a TT are both free
# (TT idle longest, tie -> lowest id); the chained H2 (assign_handoff + RTG leg)
# goes out when the H1 has transferred AND RTG01 is free, else it is queued and
# retried when RTG01 completes. A CHE is free again only on its terminal
# `completed`. Dispatch runs after every fixed step, so a DCMD goes out at the
# same Sim/TimeMs as the result that freed the CHE (zero OES latency).
# Both TTs start at BLOCK01-TL; QC01-L1 -> BLOCK01-TL is BLOCK_LAT - QC_LAT
# (~111.3 m, ~27.9 s at the 4 m/s default).

const D102_BOXES := 10
const TT2_ID := 4
const D102_MAX_STEPS := 20000
## Allowed dispatch/tick slack per box on top of the duration formula.
const D102_SLACK_PER_BOX_MS := 500
## The runs checkpoint once at the end instead of on every result: the full
## runtime-state rewrite (HS _save_runtime_state, skipped while the revision
## is 0) costs ~17 s wall per 10-box realistic run; the end-of-run checkpoint
## below still checks what it holds. Commands carry the same revision 0.
const D102_REVISION := 0


func _d102_uuid(prefix: String, n: int) -> String:
	return "%s-0000-4000-8000-%012d" % [prefix, n]


func _d102_new_state(run_seed: int, profile: String, qc_hold: Array) -> Dictionary:
	var simulator = _new_chain_simulator(run_seed, BLOCK_LAT)
	_apply_4x3_layout(simulator)
	simulator._ches[TT2_ID] = _che(TT2_ID, "TT02", BLOCK_LAT, QC_LON)
	simulator.configure_timing_profile(profile)
	simulator._configuration_revision = D102_REVISION
	_command_counter = 1000
	return {
		"sim": simulator, "boxes": [], "next_box": 0, "qc_free": true, "rtg_free": true,
		"short_qc": not qc_hold.is_empty(),
		"tt_free": {TT_ID: true, TT2_ID: true}, "tt_idle_since": {TT_ID: 0, TT2_ID: 0},
		"h2_queue": [], "cmd_to_box": {}, "seen": 0, "trace": [], "bad": [],
		"deferred_h2": 0, "tt_waiting_no_h2": 0, "rtg_busy_while_tt_waits": 0,
	}


func _d102_pick_tt(st: Dictionary) -> int:
	var best := 0
	for tt_id in [TT_ID, TT2_ID]:
		if not st.tt_free[tt_id]:
			continue
		if best == 0 or int(st.tt_idle_since[tt_id]) < int(st.tt_idle_since[best]):
			best = tt_id
	return best


func _d102_send_h1(st: Dictionary, tt_id: int):
	var i = int(st.next_box)
	st.next_box = i + 1
	var order_id = 500 + i
	var box = {
		"i": i, "tt_id": tt_id, "visit": 5000 + i, "number": "QZXU%07d" % (5000000 + i),
		"h1": _d102_uuid("d1020001", i), "h2": _d102_uuid("d1020002", i),
		"tt_assignment": _d102_uuid("d102a000", i), "h2_sent": false, "done": false,
		"h1_from": 0, "h1_to": 0, "h2_from": 0, "h2_to": 0, "h1_ms": -1, "h2_ms": -1, "end_ms": -1,
	}
	st.boxes.append(box)
	var qc = _command(QC_ID, {
		"Command/Type": "qc_discharge", "Command/AssignmentId": _d102_uuid("d102b000", i),
		"Command/ConfigurationRevision": D102_REVISION,
		"Command/OrderId": order_id, "Command/LegId": order_id * 10 + 1,
		"Command/ContainerVisitId": box.visit, "Command/ContainerNumber": box.number,
		"Command/HandoffId": box.h1, "Command/CounterpartCheId": tt_id,
		"Command/DestinationInventoryPositionId": 112, "Command/MoveKind": "discharge",
	})
	var tt = _command(tt_id, {
		"Command/Type": "execute_order_leg", "Command/AssignmentId": box.tt_assignment,
		"Command/ConfigurationRevision": D102_REVISION,
		"Command/OrderId": order_id, "Command/LegId": order_id * 10 + 2,
		"Command/ContainerVisitId": box.visit, "Command/HandoffId": box.h1, "Command/CounterpartCheId": QC_ID,
		"Command/SourcePositionId": 112, "Command/SourceLatitude": QC_LAT, "Command/SourceLongitude": QC_LON,
		"Command/DestinationLatitude": BLOCK_LAT, "Command/DestinationLongitude": QC_LON,
		"Command/DestinationInventoryPositionId": 900,
	})
	if st.get("short_qc", false):
		qc["Command/PickHeightM"] = 16.59
		qc["Command/TrolleyOffsetM"] = 5.0
		qc["Command/BelowDeck"] = false
		qc["Command/CoamingTopM"] = 14.0
		qc["Command/NeighbourTopM"] = 14.0
	st.cmd_to_box[str(qc["Command/Id"])] = [i, "qc"]
	st.cmd_to_box[str(tt["Command/Id"])] = [i, "tt"]
	st.qc_free = false
	st.tt_free[tt_id] = false
	_send(st.sim, QC_ID, qc)
	_send(st.sim, tt_id, tt)


func _d102_send_h2(st: Dictionary, i: int):
	var box: Dictionary = st.boxes[i]
	var order_id = 500 + i
	var assign = _command(box.tt_id, {
		"Command/Type": "assign_handoff", "Command/AssignmentId": box.tt_assignment,
		"Command/ConfigurationRevision": D102_REVISION,
		"Command/OrderId": order_id, "Command/LegId": order_id * 10 + 2,
		"Command/ContainerVisitId": box.visit, "Command/ContainerNumber": box.number,
		"Command/HandoffId": box.h2, "Command/HandoffRole": "giver",
		"Command/CounterpartCheId": RTG_ID, "Command/TransferPositionId": 900,
	})
	var rtg = _command(RTG_ID, {
		"Command/Type": "execute_order_leg", "Command/AssignmentId": _d102_uuid("d102c000", i),
		"Command/ConfigurationRevision": D102_REVISION,
		"Command/OrderId": order_id, "Command/LegId": order_id * 10 + 3,
		"Command/ContainerVisitId": box.visit, "Command/ContainerNumber": box.number,
		"Command/HandoffId": box.h2, "Command/HandoffRole": "receiver", "Command/CounterpartCheId": box.tt_id,
		"Command/TransferPositionCode": "BLOCK01-TL", "Command/SourcePositionId": 900,
		"Command/DestinationLatitude": BLOCK_LAT, "Command/DestinationLongitude": QC_LON,
		"Command/DestinationPositionId": 7000 + i, "Command/DestinationPositionCode": "BLOCK01-%02d-01-1" % (i + 1),
		"Command/MoveKind": "discharge",
	})
	st.cmd_to_box[str(assign["Command/Id"])] = [i, "assign"]
	st.cmd_to_box[str(rtg["Command/Id"])] = [i, "rtg"]
	box.h2_sent = true
	st.rtg_free = false
	_send(st.sim, box.tt_id, assign)
	_send(st.sim, RTG_ID, rtg)


## OES side of one tick: H2 first (FIFO, Q18), then the next H1 pair.
func _d102_dispatch(st: Dictionary):
	while not st.h2_queue.is_empty() and st.rtg_free:
		_d102_send_h2(st, int(st.h2_queue.pop_front()))
	if st.qc_free and int(st.next_box) < D102_BOXES:
		var tt_id = _d102_pick_tt(st)
		if tt_id > 0:
			_d102_send_h1(st, tt_id)


## Reads the results published since the last call (PUBACK'd like a broker).
func _d102_process(st: Dictionary):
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
		st.trace.append([str(call[1]), event, str(m.get("Work/State", "")), ms])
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
		elif role == "tt" and event == "handoff_completed" and str(m.get("Command/Result/HandoffRole", "")) == "receiver":
			box.h1_ms = ms
			if not st.rtg_free or not st.h2_queue.is_empty():
				st.deferred_h2 = int(st.deferred_h2) + 1
			st.h2_queue.append(int(box.i))
		elif role == "tt" and event == "arrived_at_destination" and not box.h2_sent:
			# TT at BLOCK01-TL with no H2 yet: waiting for OES (no clock runs).
			st.tt_waiting_no_h2 = int(st.tt_waiting_no_h2) + 1
			if not st.rtg_free:
				st.rtg_busy_while_tt_waits = int(st.rtg_busy_while_tt_waits) + 1
		elif role == "tt" and event == "completed":
			st.tt_free[int(box.tt_id)] = true
			st.tt_idle_since[int(box.tt_id)] = ms
		elif role == "assign" and event == "handoff_completed":
			box.h2_ms = ms
		elif role == "rtg" and event == "handoff_completed":
			box.h2_from = int(m.get("Command/Result/FromCheId", 0))
			box.h2_to = int(m.get("Command/Result/ToCheId", 0))
		elif role == "rtg" and event == "completed":
			st.rtg_free = true
			box.done = true
			box.end_ms = ms
	_ack_all(st.sim)


func _d102_all_done(st: Dictionary) -> bool:
	if int(st.next_box) < D102_BOXES or not st.sim._active_commands.is_empty():
		return false
	for box in st.boxes:
		if not box.done:
			return false
	return true


func _d102_run(run_seed: int, profile: String, qc_hold := []) -> Dictionary:
	var st = _d102_new_state(run_seed, profile, qc_hold)
	var simulator: HeadlessSimulator = st.sim
	if st.get("short_qc", false):
		simulator._ches[QC_ID]["equipment_type_details"] = {
			"lifting_speed_empty_m_per_min": 600.0,
			"lifting_speed_full_load_m_per_min": 600.0,
		}
	var started_us = Time.get_ticks_usec()
	_d102_dispatch(st)
	var steps := 0
	while steps < D102_MAX_STEPS and not _d102_all_done(st):
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())
		steps += 1
		_d102_process(st)
		_d102_dispatch(st)
	_d102_process(st)
	st["wall_ms"] = (Time.get_ticks_usec() - started_us) / 1000.0
	st["steps"] = steps
	st["end_ms"] = simulator._clock.now_ms
	st["all_done"] = _d102_all_done(st)
	st["margins"] = simulator.timing_margin_violations()
	# One checkpoint of the whole run (as the live sim writes it), read back.
	simulator._configuration_revision = 7
	simulator._save_runtime_state()
	var text = FileAccess.get_file_as_string("user://simulation_runtime_state.json")
	var saved = JSON.parse_string(text)
	st["checkpoint_bytes"] = text.length()
	st["checkpoint_outcomes"] = saved.get("command_outcomes", {}).size() if saved is Dictionary else -1
	st["checkpoint_outbox"] = saved.get("result_outbox", []).size() if saved is Dictionary else -1
	st["checkpoint_active"] = saved.get("active_commands", {}).size() if saved is Dictionary else -1
	st.erase("sim")
	_free_simulator(simulator)
	return st


## Straight-line drive QC01-L1 <-> BLOCK01-TL in ms, as the simulator moves
## (0.4 m per 100 ms step at 4 m/s, snap within 0.5 m: HS _drive_towards).
func _d102_drive_ms() -> int:
	var distance_m = deg_to_rad(BLOCK_LAT - QC_LAT) * 6378137.0
	return int(ceil((distance_m - 0.5) / 0.4)) * 100


func _d102_assert_clean(st: Dictionary, label: String):
	_assert(st.all_done, "%s: all %s moves finish within %s steps" % [label, D102_BOXES, D102_MAX_STEPS])
	_assert(st.bad.is_empty(), "%s: no failed / che_busy / handoff_already_active / handoff_timed_out (%s)" % [label, st.bad])
	_assert(st.boxes.size() == D102_BOXES, "%s: %s boxes dispatched" % [label, D102_BOXES])
	var per_tt := {TT_ID: 0, TT2_ID: 0}
	for box in st.boxes:
		per_tt[int(box.tt_id)] += 1
		_assert(box.h1_from == QC_ID and box.h1_to == box.tt_id, "%s box %s: H1 QC01 -> its TT (%s -> %s)" % [label, box.i, box.h1_from, box.h1_to])
		_assert(box.h2_from == box.tt_id and box.h2_to == RTG_ID, "%s box %s: H2 its TT -> RTG01 (%s -> %s)" % [label, box.i, box.h2_from, box.h2_to])
		_assert(box.h1_ms >= 0 and box.h2_ms > box.h1_ms and box.end_ms > box.h2_ms, "%s box %s: H1 < H2 < RTG completed" % [label, box.i])
	_assert(per_tt[TT_ID] == 5 and per_tt[TT2_ID] == 5, "%s: TT01 and TT02 carry 5 boxes each (%s)" % [label, per_tt])
	_assert(st.margins.is_empty(), "%s: timing margins hold (%s)" % [label, st.margins])
	_assert(st.checkpoint_outcomes == 4 * D102_BOXES and st.checkpoint_outbox == st.trace.size() and st.checkpoint_active == 0, "%s: checkpoint holds %s command outcomes, every result, no active leg (%s / %s / %s)" % [label, 4 * D102_BOXES, st.checkpoint_outcomes, st.checkpoint_outbox, st.checkpoint_active])


func _d102_summary(st: Dictionary) -> String:
	return "end %d ms, %d steps, %d results, deferred H2 %d, TT at BLOCK01-TL before H2 %d (RTG busy %d), checkpoint %d B, wall %.0f ms" % [
		st.end_ms, st.steps, st.trace.size(), st.deferred_h2, st.tt_waiting_no_h2, st.rtg_busy_while_tt_waits, st.checkpoint_bytes, st.wall_ms,
	]


## POL-14 groundwork (D-102): 10 import moves, 1 QC, 2 TTs, 1 RTG, auto-dispatch
## style. Duration formulas (vault Design/POL-14-sim-bounds.md):
## fast      T = (N + 1) x drive + last RTG hold (QC hold 2..5 s < drive: the QC
##           waits for the TT each box; the RTG is ready when the TT arrives)
## realistic T = N x QC cycle (60 s) + RTG positioning (30 s) + RTG hold (30 s)
##           (QC and RTG cycles are both 60 s; drive ~27.9 s < 30 s positioning)
func _test_d102_ten_moves_two_tts():
	var drive_ms = _d102_drive_ms()
	var n = D102_BOXES
	var expected := {
		# D-152: fast late TT -> the QC still lowers and unlocks after arrival.
		"fast": [(n + 1) * drive_ms + 2000, 316500],
		# #192 m-1 Option A (Yael, Board 7, 25 Dec 2026): each back-to-back QC
		# command lands right after the previous release and the empty spreader
		# now climbs from the TT set-down height (4.1 m) to h_clear before
		# trolleying out, instead of teleporting to h_top. That adds ~6.9 s per
		# chained box (9 gaps), 665000 -> 727100 ms.
		"realistic": [756000, 756000],
		# D-087 preview (D-152): fast-moving QC lift speeds, then realistic RTG spreader + empty return per box.
		"preview": [475500, 475500],
	}
	for profile in ["fast", "realistic"]:
		var a = _d102_run(42, profile)
		var b = _d102_run(42, profile)
		var label = "D-102 %s" % profile
		_d102_assert_clean(a, label)
		_assert(a.trace == b.trace and a.end_ms == b.end_ms and a.trace.size() == b.trace.size(), "%s: same seed -> same events and sim times" % label)
		var low = int(expected[profile][0])
		var high = int(expected[profile][1]) + n * D102_SLACK_PER_BOX_MS
		_assert(a.end_ms >= low and a.end_ms <= high, "%s: duration %s ms within [%s, %s]" % [label, a.end_ms, low, high])
		print("POL-14 %s: %s; box end ms %s" % [label, _d102_summary(a), a.boxes.map(func(box): return box.end_ms)])
		# Both profiles: each H1 after the first transfers before RTG01's
		# `completed` for the previous box (realistic: in the same fixed step, the
		# QC steps before the RTG, HS _simulation_step), so every chained H2 after
		# the first must wait for RTG01 `completed` (retry path). With one 60 s
		# QC a TT never reaches BLOCK01-TL before its H2 is sent.
		if profile == "fast":
			_assert(a.deferred_h2 == n - 1 and a.tt_waiting_no_h2 == 0, "%s: H2 retried on RTG01 completed %s x, no TT waits for H2 (%s)" % [label, a.deferred_h2, a.tt_waiting_no_h2])
		else:
			# D-140 realistic QC cycle (60.5 s) slightly exceeds 60.0 s RTG cycle, so RTG finishes before next H1.
			_assert(a.tt_waiting_no_h2 == 0, "%s: no TT waits for H2 (%s)" % [label, a.tt_waiting_no_h2])
	# D-087 preview (QC cycle 30 s, RTG 60 s, S6): the RTG is the bottleneck, a
	# TT reaches BLOCK01-TL while RTG01 still works the previous box and waits
	# there with no H2 (no clock runs) until RTG01 completes and H2 is sent.
	var preview = _d102_run(42, "realistic", [30, 30])
	_d102_assert_clean(preview, "D-087 preview")
	_assert(preview.end_ms >= int(expected.preview[0]) and preview.end_ms <= int(expected.preview[1]) + n * D102_SLACK_PER_BOX_MS, "D-087 preview: duration %s ms is RTG-bound (%s)" % [preview.end_ms, expected.preview])
	_assert(preview.rtg_busy_while_tt_waits > 0 and preview.deferred_h2 > 0, "D-087 preview: a TT waits at BLOCK01-TL behind RTG01 and H2 is retried (%s)" % _d102_summary(preview))
	print("POL-14 D-087 preview (QC 30 s): %s" % _d102_summary(preview))

# --- S6: checkpoint throttling ------------------------------------------------------

func _checkpoint_text() -> String:
	return FileAccess.get_file_as_string("user://simulation_runtime_state.json")


func _ddata_total(simulator) -> int:
	var count := 0
	for call in simulator._mqtt._manager.calls:
		if str(call[0]) == "DDATA":
			count += 1
	return count


func _test_fault_inject_parse():
	var ok_cases := {
		"freeze:TT01": "freeze:TT01@0",
		"freeze:TT01@120": "freeze:TT01@120",
		"  freeze:TT01@5 ,\tfreeze:QC01  ": "freeze:QC01@0,freeze:TT01@5",
		"freeze:RTG01@86400": "freeze:RTG01@86400",
		"freeze:Che_1.a-b@007": "freeze:Che_1.a-b@7",
		"freeze:TT01,freeze:TT02,freeze:RTG01,freeze:QC01": "freeze:QC01@0,freeze:RTG01@0,freeze:TT01@0,freeze:TT02@0",
	}
	for text in ok_cases:
		var parsed = FaultInject.parse(text, "fast")
		_assert(bool(parsed.ok) and str(parsed.canonical) == ok_cases[text], "Fault spec '%s' parses to '%s' (got '%s' %s)" % [text, ok_cases[text], parsed.canonical, parsed.error])
	var parsed = FaultInject.parse("freeze:TT01@120,freeze:QC01", "fast")
	_assert(parsed.entries.size() == 2 and str(parsed.entries[0].che) == "QC01" and int(parsed.entries[0].at_ms) == 0, "Entries are sorted by CHE name, default start 0")
	_assert(str(parsed.entries[1].mode) == "freeze" and int(parsed.entries[1].at_ms) == 120000 and int(parsed.entries[1].at_s) == 120, "Start seconds are whole sim seconds, kept in ms")
	# Blank is valid and empty, whatever the profile.
	for blank in ["", "   ", "\t\n"]:
		for profile in ["fast", "realistic", ""]:
			var empty = FaultInject.parse(blank, profile)
			_assert(bool(empty.ok) and empty.entries.is_empty() and str(empty.canonical) == "", "Blank spec is a valid no-op (profile '%s')" % profile)
	var too_many: Array = []
	for index in range(FaultInject.MAX_ENTRIES + 1):
		too_many.append("freeze:TT%02d" % index)
	var bad_cases: Array = [
		"freeze", "freeze:", ":TT01", "TT01", "freeze:TT01@", "freeze:TT01@-1", "freeze:TT01@+1",
		"freeze:TT01@1.5", "freeze:TT01@1e3", "freeze:TT01@ 5", "freeze:TT01@86401", "freeze:TT01@1234567",
		"freeze:TT01@0@1", "freeze:TT01:2", "FREEZE:TT01", "Freeze:TT01", "stall:TT01", "hang:TT01",
		"freeze:TT01,", ",freeze:TT01", "freeze:TT01,,freeze:QC01", "freeze:TT01,freeze:TT01",
		"freeze:TT01@0,freeze:TT01@9", "freeze:TT 01", "freeze:tt/01", "freeze:TT01;freeze:QC01",
		"freeze:" + "A".repeat(33), "freeze:TT\u00e901", ",".join(too_many),
	]
	for text in bad_cases:
		var bad = FaultInject.parse(text, "fast")
		_assert(not bool(bad.ok) and bad.entries.is_empty() and str(bad.canonical) == "" and not str(bad.error).is_empty(), "Fault spec '%s' is refused as a whole" % text)
	_assert(bool(FaultInject.parse("freeze:" + "A".repeat(32), "fast").ok), "A 32-character CHE name is accepted")
	_assert(bool(FaultInject.parse(",".join(too_many.slice(0, FaultInject.MAX_ENTRIES)), "fast").ok), "Eight entries are accepted")
	var entries = FaultInject.parse("freeze:TT01@10", "fast").entries
	_assert(not FaultInject.is_frozen(entries, "TT01", 9999) and FaultInject.is_frozen(entries, "TT01", 10000) and FaultInject.is_frozen(entries, "TT01", 99999999), "A freeze is active from its start second on")
	_assert(not FaultInject.is_frozen(entries, "QC01", 99999999) and not FaultInject.is_frozen([], "TT01", 99999999), "Other CHEs and an empty list are never frozen")


## D-056 GD-3: refused unless SIMULATOR_TIMING_PROFILE=fast, in Godot too.
func _test_fault_inject_fast_profile_only():
	var simulator = _new_simulator(1, QC_LAT)
	simulator.configure_timing_profile("fast")
	_assert(simulator.configure_fault_inject("freeze:TT01@30") and simulator._fault_inject_text == "freeze:TT01@30", "fast: the fault applies")
	simulator.configure_timing_profile("realistic")
	_assert(not simulator.configure_fault_inject("freeze:TT01@30"), "realistic: the fault is refused")
	_assert(simulator._fault_inject.is_empty() and simulator._fault_inject_text == "" and not simulator._fault_inject_error.is_empty(), "A refused spec applies nothing and clears an earlier fault")
	_assert(simulator.configure_fault_inject("") and simulator.configure_fault_inject("  "), "realistic: blank is fine")
	# The profile the simulator really runs decides (default is realistic, D-039).
	var fresh = HeadlessSimulator.new()
	_assert(fresh._timing_profile == "realistic" and not fresh.configure_fault_inject("freeze:TT01"), "The built-in default profile (realistic) refuses a fault")
	fresh._mqtt.free()
	fresh._bootstrap.free()
	fresh.free()
	# The env path reports the refusal text (the process then exits 2).
	var saved = OS.get_environment("SIMULATOR_FAULT_INJECT")
	OS.set_environment("SIMULATOR_FAULT_INJECT", "freeze:TT01")
	_assert(simulator._configure_fault_inject_from_env().contains("SIMULATOR_TIMING_PROFILE=fast"), "Refusal text names the fast-profile rule")
	_restore_env("SIMULATOR_FAULT_INJECT", saved)
	_free_simulator(simulator)


func _restore_env(name: String, saved: String):
	if saved.is_empty():
		OS.unset_environment(name)
	else:
		OS.set_environment(name, saved)


func _test_fault_inject_nbirth_and_env():
	var simulator = _new_simulator(2, QC_LAT)
	simulator.configure_timing_profile("fast")
	var metric = _nbirth_metric(simulator, "Sim/FaultInject")
	_assert(not metric.is_empty() and str(metric.type) == "String" and str(metric.value) == "", "NBIRTH Sim/FaultInject is an empty String when unset")
	_assert(HeadlessSimulator.CONTRACT_VERSION == "tcl-002.7", "D-135 bumped Contract/Version to tcl-002.7")
	_assert(simulator.configure_fault_inject(" freeze:TT01@120, freeze:QC01 "), "A valid spec applies")
	metric = _nbirth_metric(simulator, "Sim/FaultInject")
	_assert(str(metric.type) == "String" and str(metric.value) == "freeze:QC01@0,freeze:TT01@120", "NBIRTH carries the canonical text: %s" % metric.value)
	_assert(not simulator.configure_fault_inject("freeze:TT01@x"), "An invalid spec returns false")
	_assert(str(_nbirth_metric(simulator, "Sim/FaultInject").value) == "" and simulator._fault_inject.is_empty(), "An invalid spec leaves NBIRTH empty and applies nothing")
	_assert(simulator.configure_fault_inject("freeze:TT01") and simulator.configure_fault_inject("") and str(_nbirth_metric(simulator, "Sim/FaultInject").value) == "", "A blank spec clears the fault")
	var names: Array = []
	for item in simulator.node_birth_metrics():
		names.append(str(item.name))
	_assert(names.count("Sim/FaultInject") == 1, "Sim/FaultInject is published once")
	# Env: SIMULATOR_FAULT_INJECT wins over the local SIM_ alias; unset is "".
	var saved_main = OS.get_environment("SIMULATOR_FAULT_INJECT")
	var saved_alias = OS.get_environment("SIM_FAULT_INJECT")
	OS.unset_environment("SIMULATOR_FAULT_INJECT")
	OS.unset_environment("SIM_FAULT_INJECT")
	_assert(simulator._configure_fault_inject_from_env() == "" and simulator._fault_inject_text == "", "Unset env: no fault, no error")
	OS.set_environment("SIM_FAULT_INJECT", "freeze:QC01@3")
	_assert(simulator._configure_fault_inject_from_env() == "" and simulator._fault_inject_text == "freeze:QC01@3", "The local SIM_ alias works")
	OS.set_environment("SIMULATOR_FAULT_INJECT", "freeze:TT01@4")
	_assert(simulator._configure_fault_inject_from_env() == "" and simulator._fault_inject_text == "freeze:TT01@4", "SIMULATOR_FAULT_INJECT wins over the alias")
	OS.set_environment("SIMULATOR_FAULT_INJECT", "   ")
	OS.unset_environment("SIM_FAULT_INJECT")
	_assert(simulator._configure_fault_inject_from_env() == "" and simulator._fault_inject_text == "", "A blank env value is unset")
	OS.set_environment("SIMULATOR_FAULT_INJECT", "freeze:TT01@-5")
	var message = simulator._configure_fault_inject_from_env()
	_assert(message.begins_with("Refused SIMULATOR_FAULT_INJECT 'freeze:TT01@-5'") and simulator._fault_inject_text == "", "An invalid env value is refused with its text: %s" % message)
	_restore_env("SIMULATOR_FAULT_INJECT", saved_main)
	_restore_env("SIM_FAULT_INJECT", saved_alias)
	_free_simulator(simulator)


func _nbirth_metric(simulator, name: String) -> Dictionary:
	for item in simulator.node_birth_metrics():
		if str(item.name) == name:
			return item
	return {}


## Unset, blank, another CHE's name and a freeze that starts after the run all
## give exactly the output of a normal run (calls included).
func _test_fault_inject_unset_is_a_noop():
	var signatures: Array = []
	for spec in [null, "", "   ", "freeze:TT99@0", "freeze:RTG01@86400", "freeze:TT01@86400"]:
		_command_counter = 400
		var simulator = _new_chain_simulator(42, QC_LAT)
		if spec != null:
			simulator.configure_timing_profile("fast")
			_assert(simulator.configure_fault_inject(str(spec)), "Spec '%s' applies" % [spec])
		_run_chain(simulator, false)
		_assert(simulator._active_commands.is_empty(), "Spec '%s': the chain still finishes" % [spec])
		signatures.append(_signature(simulator))
		_free_simulator(simulator)
	for index in range(1, signatures.size()):
		_assert(signatures[index] == signatures[0], "No fault effect on the run (case %d)" % index)
	_assert(signatures[0].size() >= 15, "The compared run is a full chain (%d lines)" % signatures[0].size())


func _test_fault_inject_frozen_window():
	var simulator = _new_chain_simulator(3, QC_LAT)
	simulator.configure_timing_profile("fast")
	simulator.configure_fault_inject("freeze:TT01@120")
	simulator._clock.now_ms = 119900
	_assert(not simulator._fault_frozen(TT_ID), "Not frozen before its start second")
	simulator._clock.now_ms = 120000
	_assert(simulator._fault_frozen(TT_ID) and not simulator._fault_frozen(QC_ID) and not simulator._fault_frozen(RTG_ID), "Frozen from the start second, only the named CHE")
	_assert(not simulator._fault_frozen(999), "An unknown CHE id is never frozen")
	_free_simulator(simulator)


## W1 setup: the TT is genuinely absent (frozen). The QC waits; on the normal
## no-show clock the skip applies (D-056 GD-1) and snaps the frozen TT to the QC
## lane, which hands over the box. The frozen TT then stays where the skip left
## it and publishes nothing but the skip's own state publish.
func _test_fault_inject_freeze_tt_w1():
	var runs: Array = []
	for _run in range(2):
		_command_counter = 500
		var simulator = _new_simulator(11, QC_LAT - 0.0036)
		simulator._mqtt.session_id = SESSION_ID  # periodic DDATA needs the session id
		simulator.configure_timing_profile("fast")
		simulator.configure_tt_no_show_timeout("30")
		_assert(simulator.configure_fault_inject("freeze:TT01"), "freeze:TT01 applies")
		var start_lat = float(simulator._ches[TT_ID].latitude)
		_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
		_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
		_assert(simulator._active_commands.size() == 2, "A frozen CHE still receives its DCMD")
		var tt_ddata_at_accept = _ddata_count(simulator, "TT01")
		var skip_ms = 1800 + 30000  # D-152: W1 starts when the QC reaches the lane
		# Until the skip the TT is genuinely absent: no move, no telemetry.
		_assert(_run_until(simulator, func(): return simulator._clock.now_ms >= skip_ms - 100, 1500), "Run up to the no-show tick")
		_assert(float(simulator._ches[TT_ID].latitude) == start_lat and float(simulator._ches[TT_ID].get("speed_mps", 0.0)) == 0.0, "The frozen TT never moves")
		_assert(str(simulator._active_commands[TT_ID].get("tt_phase", "")) == "driving_to_source", "The frozen TT stays in its first phase")
		_assert(_ddata_count(simulator, "TT01") == tt_ddata_at_accept and _ddata_count(simulator, "QC01") > 5, "The frozen TT publishes no telemetry, the QC still does")
		_assert(_events_of(_results(simulator), "TT01") == ["acknowledged", "started"] and simulator._skips_applied == 0, "Before the no-show tick the frozen TT only acknowledged and started: %s" % [_events_of(_results(simulator), "TT01")])
		_tick(simulator, 3)
		var results = _results(simulator)
		var skip = _synthetic(results)
		_assert(simulator._skips_applied == 1 and skip.size() == 4, "W1: the no-show skip applies to the frozen TT (%s results)" % skip.size())
		_assert(not skip.is_empty() and int(skip[0].m["Sim/TimeMs"]) == skip_ms and str(skip[0].m["Command/Result/SkipWait"]) == "W1" and str(skip[0].m["Command/Result/SkippedStep"]) == "tt_drive_to_source", "W1: Synthetic at 30 s after the hold end, step tt_drive_to_source")
		_assert(_events_of(results, "TT01") == ["acknowledged", "started", "arrived_at_source", "handoff_completed"], "The frozen TT is snapped to the lane and receives the box: %s" % [_events_of(results, "TT01")])
		_assert(_find(results, "QC01", "handoff_timed_out").is_empty(), "No handoff_timed_out when the skip applies")
		_assert(is_equal_approx(float(simulator._ches[TT_ID].latitude), QC_LAT) and str(simulator._active_commands[TT_ID].tt_phase) == "driving_to_destination", "The TT is at the QC lane with the box")
		var ddata_after_skip = _ddata_count(simulator, "TT01")
		var results_after_skip = _events_of(results, "TT01").size()
		_tick(simulator, 600)
		_assert(simulator._fault_frozen(TT_ID) and is_equal_approx(float(simulator._ches[TT_ID].latitude), QC_LAT), "The TT stays frozen at the lane: it does not drive on")
		_assert(_ddata_count(simulator, "TT01") == ddata_after_skip and _events_of(_results(simulator), "TT01").size() == results_after_skip, "Nothing more from the frozen TT after the skip")
		runs.append(_signature(simulator))
		_free_simulator(simulator)
	_assert(runs[0] == runs[1], "Same fault, same seed: the same output on a rerun (D-016)")
	# Control: without the fault the same setup transfers the box and the TT reports telemetry.
	_command_counter = 500
	var control = _new_simulator(11, QC_LAT - 0.0036)
	control._mqtt.session_id = SESSION_ID
	_send(control, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(control, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_until(control, func(): return _tt_phase(control) == "driving_to_destination", 3000)
	_assert(not _find(_results(control), "QC01", "handoff_completed").is_empty() and _ddata_count(control, "TT01") > 0 and control._skips_applied == 0, "Control: without the fault the hand-off completes by itself, no skip, and the TT reports")
	_free_simulator(control)


## Phase setup: the TT stops 20 s into its drive. Godot's own stall clock then
## fires on sim time. A frozen TT is eligible for the STALL skip like any CHE
## (Tech Lead, 2 Dec / GD-2, now on main): it is snapped to the QC lane
## (tt_drive_to_source) and stays frozen. The stall check is stopped short of
## the clock first, so "the frozen TT stands still" is tested before the skip
## moves it.
func _test_fault_inject_freeze_tt_mid_leg_stalls():
	var skipped_at: Array = []
	for _run in range(2):
		var simulator = _new_simulator(5, QC_LAT - 0.0036)
		simulator.configure_timing_profile("fast")
		simulator.configure_leg_stall_timeout("60")
		_assert(simulator.configure_fault_inject("freeze:TT01@20"), "freeze:TT01@20 applies")
		_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
		for _i in range(199):
			simulator._clock.step()
			simulator._simulation_step(simulator._clock.step_seconds())
		var before = float(simulator._ches[TT_ID].latitude)
		_assert(before > QC_LAT - 0.0036 and simulator._clock.now_ms == 19900, "The TT drove before the freeze (lat moved, t=19.9 s)")
		for _i in range(395):
			simulator._clock.step()
			simulator._simulation_step(simulator._clock.step_seconds())
		var frozen_lat = float(simulator._ches[TT_ID].latitude)
		_assert(frozen_lat >= before and frozen_lat - before < 0.00001, "At most the 20 s step is driven, then the TT stands still (%s -> %s)" % [before, frozen_lat])
		for _i in range(400):
			simulator._clock.step()
			simulator._simulation_step(simulator._clock.step_seconds())
		var results = _results(simulator)
		var failed = _find(results, "TT01", "failed")
		var stall_skips = _synthetic(results)
		_assert(failed.is_empty() and stall_skips.size() >= 1, "A frozen leg gets the STALL skip, not `failed`")
		var first: Dictionary = stall_skips[0].m
		_assert(str(first["Command/Result/SkipWait"]) == "STALL" and str(first["Command/Result/SkippedStep"]) == "tt_drive_to_source", "STALL skip of tt_drive_to_source on the frozen TT")
		_assert(int(first["Sim/TimeMs"]) == _last_result_ms(results, "TT01", int(first["Sim/TimeMs"])) + 60000, "The skip fires 60 s after the last progress result")
		skipped_at.append(int(first["Sim/TimeMs"]))
		_assert(simulator._fault_frozen(TT_ID) and is_equal_approx(float(simulator._ches[TT_ID].latitude), QC_LAT), "The frozen TT was moved to the QC lane by the skip only, and stays frozen")
		_free_simulator(simulator)
	_assert(skipped_at.size() == 2 and skipped_at[0] == skipped_at[1], "Same fault, same stall tick on a rerun")


## W2 setup: the QC is genuinely absent (frozen): it never finishes its cycle.
## The TT's no-show fires and the skip finishes the frozen QC's cycle (qc_cycle),
## so it hands over the box; the QC stays frozen and idle afterwards.
func _test_fault_inject_freeze_qc_w2():
	_command_counter = 600
	var simulator = _new_simulator(13, QC_LAT)
	simulator._mqtt.session_id = SESSION_ID
	simulator.configure_timing_profile("fast")
	simulator.configure_qc_no_show_timeout("30")
	_assert(simulator.configure_fault_inject("freeze:QC01"), "freeze:QC01 applies")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	var qc_ddata_at_accept = _ddata_count(simulator, "QC01")
	_run_until(simulator, func(): return _tt_phase(simulator) == "at_source_waiting", 800)
	_run_steps(simulator, 295)
	var results = _results(simulator)
	_assert(_events_of(results, "QC01") == ["acknowledged", "started"], "Before the no-show the frozen QC stops at start (no lock, no wait, no transfer): %s" % [_events_of(results, "QC01")])
	_assert(_ddata_count(simulator, "QC01") == qc_ddata_at_accept and _synthetic(results).is_empty(), "The frozen QC publishes no telemetry and nothing is skipped yet")
	var arrived = _find(results, "TT01", "arrived_at_source")
	_assert(_run_until(simulator, func(): return not _synthetic(_results(simulator)).is_empty(), 100), "W2: the skip fires")
	results = _results(simulator)
	var skip = _synthetic(results)
	_assert(simulator._skips_applied == 1 and not skip.is_empty() and int(skip[0].m["Sim/TimeMs"]) == int(arrived["Sim/TimeMs"]) + 30000, "W2: the TT no-show skip fires 30 s after it arrives")
	_assert(str(skip[0].m["Command/Result/SkipWait"]) == "W2" and str(skip[0].m["Command/Result/SkippedStep"]) == "qc_cycle", "W2: SkipWait W2, step qc_cycle")
	_assert(_events_of(results, "QC01") == ["acknowledged", "started", "container_picked_up", "handoff_completed", "completed"], "The skip finishes the frozen QC's cycle: %s" % [_events_of(results, "QC01")])
	_assert(_find(results, "TT01", "handoff_timed_out").is_empty() and not _find(results, "TT01", "handoff_completed").is_empty(), "The TT receives the box, no handoff_timed_out")
	_assert(_tt_phase(simulator) == "driving_to_destination" and not simulator._active_commands.has(QC_ID), "The TT carries the box on; the QC leg is done")
	var qc_ddata_after_skip = _ddata_count(simulator, "QC01")
	_tick(simulator, 300)
	_assert(simulator._fault_frozen(QC_ID) and _ddata_count(simulator, "QC01") == qc_ddata_after_skip, "The QC stays frozen and publishes no periodic telemetry after the skip")
	_free_simulator(simulator)


## W3 setup: the RTG is genuinely absent (frozen): the TT's H2 wait times out
## and the skip ends the frozen RTG's positioning (rtg_positioning), so it picks.
func _test_fault_inject_freeze_rtg_w3():
	_command_counter = 700
	var simulator = _new_chain_simulator(42, QC_LAT)
	simulator.configure_timing_profile("fast")
	simulator.configure_rtg_no_show_timeout("30")
	simulator._rtg_positioning_s = 120
	_assert(simulator.configure_fault_inject("freeze:RTG01"), "freeze:RTG01 applies")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000), "H1 is not affected by an RTG fault")
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_skip_metrics()))
	simulator._active_commands[RTG_ID]["gantry_end_ms"] = simulator._clock.now_ms + 120000
	simulator._active_commands[RTG_ID]["positioned_at_ms"] = simulator._clock.now_ms + 120000
	_assert(_work_state(simulator, RTG_ID) == "gantry_to_bay", "The frozen RTG accepted its command and is still positioning")
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 2000), "The TT reaches the block lane")
	_run_steps(simulator, 200)
	var results = _results(simulator)
	_assert(_events_of(results, "RTG01") == ["acknowledged", "started"] and simulator._skips_applied == 0, "The frozen RTG never positions or picks before the no-show: %s" % [_events_of(results, "RTG01")])
	_assert(_run_until(simulator, func(): return simulator._skips_applied == 1, 1000), "W3: the skip fires on the normal clock")
	results = _results(simulator)
	var skip = _synthetic(results)
	_assert(not skip.is_empty() and str(skip[0].m["Command/Result/SkipWait"]) == "W3" and str(skip[0].m["Command/Result/SkippedStep"]) == "rtg_positioning", "W3: SkipWait W3, step rtg_positioning")
	_assert(_find(results, "TT01", "handoff_timed_out").is_empty() and not _find(results, "RTG01", "handoff_completed").is_empty() and not _find(results, "TT01", "completed").is_empty(), "H2 transfers: the frozen RTG receives the box, no handoff_timed_out")
	_assert(_work_state(simulator, RTG_ID) == "holding" and simulator._fault_frozen(RTG_ID), "The RTG holds the box and stays frozen")
	_run_steps(simulator, 300)
	_assert(_work_state(simulator, RTG_ID) == "holding" and _find(results, "RTG01", "container_dropped").is_empty(), "The frozen RTG does not drop: it never runs again")
	_free_simulator(simulator)


## D-056 GD-3 x GD-1 (Tech Lead, 2 Dec): a frozen CHE is eligible for W1 to W4
## skips. Freeze stops the CHE's own progress; the skip is the simulator's
## synthetic completion, so it may snap or finish the frozen CHE. The full skip
## oracle applies (order, metrics, ids, one checkpoint), switch on and off. After
## it the CHE stays frozen: it does not move or work and publishes nothing new.
func _test_fault_inject_frozen_che_is_skipped_w1_to_w4():
	for off in [false, true]:
		for wait in ["W1", "W2", "W3", "W4"]:
			var s = _skip_setup(wait, {"switch_off": off, "freeze_absent": true})
			s.label = "frozen %s %s switch %s" % [s.frozen_name, wait, "off" if off else "on"]
			var simulator = s.sim
			var absent = int(s.absent)
			var device = str(s.frozen_name)
			_assert(simulator._skip_target_for(int(s.waiter)).get("wait", "") == wait, "%s: a frozen absent CHE is a skip target" % s.label)
			_assert_skip(s)
			var after_skip = {
				"lat": float(simulator._ches[absent].latitude), "lon": float(simulator._ches[absent].longitude),
				"ddata": _ddata_count(simulator, device), "results": _events_of(_results(simulator), device).size(),
				"phase": _tt_phase(simulator) if device == "TT01" else _work_state(simulator, absent),
			}
			_assert(simulator._fault_frozen(absent), "%s: still frozen after the skip" % s.label)
			_tick(simulator, 100)
			var now_phase = _tt_phase(simulator) if device == "TT01" else _work_state(simulator, absent)
			_assert(float(simulator._ches[absent].latitude) == after_skip.lat and float(simulator._ches[absent].longitude) == after_skip.lon, "%s: the frozen CHE does not move after the skip" % s.label)
			_assert(now_phase == after_skip.phase, "%s: the frozen CHE does not advance after the skip (%s)" % [s.label, now_phase])
			_assert(_ddata_count(simulator, device) == after_skip.ddata, "%s: the frozen CHE publishes no telemetry after the skip" % s.label)
			_assert(_events_of(_results(simulator), device).size() == after_skip.results, "%s: the frozen CHE reports nothing more (no repeat, no second skip)" % s.label)
			_assert(simulator._skips_applied == 1, "%s: exactly one skip" % s.label)
			_free_simulator(simulator)


## The skip is still decided by the §2 rules, not by freeze: with no Source
## position the frozen TT cannot be skipped, so the genuine no-show stays
## today's handoff_timed_out (and its D-059 repeats), nothing Synthetic.
func _test_fault_inject_frozen_che_skip_is_not_applicable_keeps_no_show():
	var s = _skip_setup("W1", {"tt_no_source": true, "freeze_absent": true})
	var simulator = s.sim
	_assert(simulator._skip_target_for(QC_ID).is_empty(), "W1: no Source position, no skip target even when the TT is frozen")
	_run_until(simulator, func(): return _timeout_results(_results(simulator)).size() >= 2, 700)
	var results = _results(simulator)
	_assert(_synthetic(results).is_empty() and simulator._skips_applied == 0, "Nothing Synthetic")
	var reports = _timeout_results(results)
	_assert(reports.size() >= 2 and reports[0].device == "QC01" and int(reports[0].m["Sim/TimeMs"]) == int(s.due), "The QC reports handoff_timed_out at the no-show time and repeats (D-059)")
	_assert(_events_of(results, "TT01") == ["acknowledged", "started"], "The frozen TT stays where it was")
	_free_simulator(simulator)


## D-056 GD-3 / S-1 (QA, 4 Dec): normal pairing, outside a skip batch, must
## still exclude a frozen CHE (Tech Lead: freeze stops the CHE's own progress;
## only a skip may complete it). Covers both lookup helpers: QC
## `_ready_counterpart_for` and RTG `_ready_tt_for_rtg`. The counterpart (the
## TT) is already at the lane and then frozen, so the crane's own cycle ending
## is the thing that would hand off if the exclusion were dropped. A control
## without the freeze completes the transfer in the same window. No-show clocks
## are left at 300 s so a skip cannot fire here.
func _test_fault_inject_normal_pairing_excludes_frozen_che():
	# QC lookup: TT is already at_source_waiting when it freezes; the QC hold
	# then ends. Neither side hands off; the QC enters waiting_for_tt.
	_command_counter = 900
	var simulator = _new_simulator(7, QC_LAT)
	simulator.configure_timing_profile("fast")
	# D-152: the QC reaches the lane by its spreader path.
	simulator.configure_tt_no_show_timeout("300")
	simulator.configure_qc_no_show_timeout("300")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_source_waiting", 50), "QC path: TT at the QC lane")
	_assert(_work_state(simulator, QC_ID) == "holding", "QC path: QC still holding when the TT arrives")
	_assert(simulator.configure_fault_inject("freeze:TT01") and simulator._fault_frozen(TT_ID), "QC path: TT frozen at the lane")
	_assert(simulator._ready_counterpart_for(QC_ID, simulator._active_commands[QC_ID], false) == 0, "QC lookup (normal pairing) does not see the frozen TT")
	_assert(simulator._ready_counterpart_for(QC_ID, simulator._active_commands[QC_ID], true) == TT_ID, "QC skip-applicability lookup still sees the frozen TT")
	var hold_end = int(simulator._clock.now_ms) + 5000
	_tick(simulator, maxi(1, int((hold_end + 2000 - int(simulator._clock.now_ms)) / simulator._clock.step_ms)))
	var results = _results(simulator)
	_assert(_find(results, "QC01", "handoff_completed").is_empty() and _find(results, "TT01", "handoff_completed").is_empty(), "QC path: no transfer to the frozen TT")
	_assert(_tt_phase(simulator) == "at_source_waiting" and _work_state(simulator, QC_ID) == "waiting_for_tt", "QC path: TT stays at the lane, QC enters waiting_for_tt")
	_assert(simulator._skips_applied == 0 and _synthetic(results).is_empty(), "QC path: no skip in this window")
	_assert(simulator._fault_frozen(TT_ID), "QC path: still frozen after the hold")
	_assert(simulator._active_commands.has(QC_ID) and simulator._ready_counterpart_for(QC_ID, simulator._active_commands[QC_ID], false) == 0, "QC path: still excluded after the hold")
	_free_simulator(simulator)
	# Control: the same setup without the freeze hands off when the hold ends.
	_command_counter = 900
	var control = _new_simulator(7, QC_LAT)
	control.configure_timing_profile("fast")
	control.configure_tt_no_show_timeout("300")
	control.configure_qc_no_show_timeout("300")
	_send(control, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(control, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(control, func(): return not _find(_results(control), "QC01", "handoff_completed").is_empty(), 400), "QC control: the hand-off completes when the hold ends")
	_assert(control._skips_applied == 0 and _tt_phase(control) == "driving_to_destination", "QC control: no skip, TT has the box")
	_free_simulator(control)

	# RTG lookup: TT is already at_destination_waiting when it freezes; the RTG
	# then finishes positioning. It must open W4, not pick from the frozen TT.
	_command_counter = 910
	simulator = _new_chain_simulator(42, QC_LAT)
	simulator.configure_timing_profile("fast")
	simulator._rtg_positioning_s = 120
	simulator.configure_tt_no_show_timeout("300")
	simulator.configure_rtg_no_show_timeout("300")
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000), "RTG path: H1 completes")
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_skip_metrics()))
	simulator._active_commands[RTG_ID]["gantry_end_ms"] = simulator._clock.now_ms + 120000
	simulator._active_commands[RTG_ID]["positioned_at_ms"] = simulator._clock.now_ms + 120000
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 2000), "RTG path: TT at the block lane")
	_assert(_work_state(simulator, RTG_ID) == "gantry_to_bay", "RTG path: RTG still positioning")
	_assert(simulator.configure_fault_inject("freeze:TT01") and simulator._fault_frozen(TT_ID), "RTG path: TT frozen at the lane")
	_assert(simulator._ready_tt_for_rtg(RTG_ID, simulator._active_commands[RTG_ID], false) == 0, "RTG lookup (normal pairing) does not see the frozen TT")
	_assert(simulator._ready_tt_for_rtg(RTG_ID, simulator._active_commands[RTG_ID], true) == TT_ID, "RTG skip-applicability lookup still sees the frozen TT")
	var positioned_at = int(simulator._active_commands[RTG_ID].positioned_at_ms)
	_tick(simulator, maxi(1, int((positioned_at + 2000 - int(simulator._clock.now_ms)) / simulator._clock.step_ms)))
	results = _results(simulator)
	var h2 = results.filter(func(item): return str(item.m.get("Command/Result/HandoffId", "")) == HANDOFF_ID_2)
	_assert(_find(h2, "RTG01", "handoff_completed").is_empty() and _find(h2, "TT01", "handoff_completed").is_empty() and _find(results, "TT01", "completed").is_empty(), "RTG path: no H2 transfer from the frozen TT")
	_assert(_tt_phase(simulator) == "at_destination_waiting" and _work_state(simulator, RTG_ID) == "waiting_for_tt", "RTG path: TT stays at the lane, RTG opens W4")
	_assert(simulator._skips_applied == 0 and _synthetic(results).is_empty(), "RTG path: no skip in this window")
	_assert(simulator._fault_frozen(TT_ID), "RTG path: still frozen after positioning")
	_assert(simulator._active_commands.has(RTG_ID) and simulator._ready_tt_for_rtg(RTG_ID, simulator._active_commands[RTG_ID], false) == 0, "RTG path: still excluded after positioning")
	_free_simulator(simulator)
	# Control: the same setup without the freeze picks when positioning ends.
	_command_counter = 910
	control = _new_chain_simulator(42, QC_LAT)
	control.configure_timing_profile("fast")
	control._rtg_positioning_s = 120
	control.configure_tt_no_show_timeout("300")
	control.configure_rtg_no_show_timeout("300")
	_send(control, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(control, TT_ID, _command(TT_ID, _tt_metrics()))
	_assert(_run_until(control, func(): return _tt_phase(control) == "driving_to_destination", 3000), "RTG control: H1 completes")
	_send(control, TT_ID, _command(TT_ID, _assign_metrics()))
	_send(control, RTG_ID, _command(RTG_ID, _rtg_skip_metrics()))
	control._active_commands[RTG_ID]["gantry_end_ms"] = control._clock.now_ms + 120000
	control._active_commands[RTG_ID]["positioned_at_ms"] = control._clock.now_ms + 120000
	_assert(_run_until(control, func(): return _tt_phase(control) == "at_destination_waiting", 2000), "RTG control: TT at the block lane")
	var control_at = int(control._active_commands[RTG_ID].positioned_at_ms)
	_tick(control, maxi(1, int((control_at + 500 - int(control._clock.now_ms)) / control._clock.step_ms)))
	_assert(not _find(_results(control), "RTG01", "handoff_completed").is_empty() and not _find(_results(control), "TT01", "completed").is_empty(), "RTG control: the pick happens when positioning ends")
	_assert(control._skips_applied == 0 and _work_state(control, RTG_ID) == "holding", "RTG control: no skip, RTG holds the box")
	_free_simulator(control)


## D-056 GD-3 x GD-2 / S-2 (QA, 4 Dec): a frozen CHE is eligible for every
## stall skip (Tech Lead, 2 Dec). Covers all five SkippedStep values, with
## only the stuck CHE frozen and with QC01, RTG01 and TT01 all frozen. The
## full `_assert_stall_skip` oracle applies, exactly one skip fires, and the
## stuck CHE stays frozen afterwards.
func _test_fault_inject_frozen_che_stall_skips():
	for mode in ["stuck_only", "everyone"]:
		for step in ["tt_drive_to_source", "qc_cycle", "rtg_positioning", "tt_drive_to_destination", "rtg_drop"]:
			var s = _stall_setup(step)
			if step == "qc_cycle":
				s.expected.push_front(["QC01", "container_picked_up", s.qc])
			var simulator = s.sim
			s.label += " frozen(%s)" % mode
			var spec = "freeze:%s" % simulator._ches[int(s.stuck)].name
			if mode == "everyone":
				spec = "freeze:QC01,freeze:RTG01,freeze:TT01"
			_assert(simulator.configure_fault_inject(spec) and simulator._fault_frozen(int(s.stuck)), "%s: frozen" % s.label)
			if _stall_fire(s):
				_assert_stall_skip(s)
				_assert(simulator._skips_applied == 1, "%s: one skip" % s.label)
			_assert(simulator._fault_frozen(int(s.stuck)), "%s: still frozen after the skip" % s.label)
			_free_simulator(simulator)


## Two QC -> TT -> RTG chains with checkpoints on. Old behaviour: a write per
## journal append, per post-publish bookkeeping, per PUBACK and per DDATA publish.
## Now: one write-ahead per result (state change included) plus the
## SIM_TIME_CHECKPOINT_MS cadence; PUBACKs, packet ids and DDATA never write.
func _test_checkpoint_writes_are_throttled():
	var simulator = _new_chain_simulator(42, QC_LAT)
	for run in range(2):
		_command_counter = 200 + run * 10
		_run_chain(simulator, false)
		_assert(simulator._active_commands.is_empty(), "Checkpoint throttling: chain %s finishes" % run)
	var results = _results(simulator).size()
	var ddata = _ddata_total(simulator)
	var sim_seconds = int(simulator._clock.now_ms / 1000)
	var writes = simulator.checkpoint_write_count()
	var old_lower_bound = 3 * results + ddata
	_assert(writes > 0, "Checkpoint throttling: the checkpoint is still written (%s writes)" % writes)
	_assert(writes <= results + sim_seconds + 8, "At most one write per result plus the 1 s cadence: %s writes, %s results, %s s" % [writes, results, sim_seconds])
	_assert(writes * 4 < old_lower_bound * 3, "Far fewer writes than the per-event scheme (>= %s): %s" % [old_lower_bound, writes])
	# PUBACKs and DDATA publishes are not checkpoint triggers.
	var before = simulator.checkpoint_write_count()
	_ack_all(simulator)
	for che_id in simulator._ches.keys():
		simulator._publish_equipment_state(simulator._ches[che_id], true)
	simulator._on_broker_lost()
	_assert(simulator.checkpoint_write_count() == before, "PUBACKs, DDATA publishes and a broker loss write nothing (%s -> %s)" % [before, simulator.checkpoint_write_count()])
	# Many state changes in one go: one write; nothing changed: no write.
	for _i in range(5):
		simulator._mark_checkpoint_dirty()
	simulator._flush_checkpoint()
	simulator._flush_checkpoint()
	_assert(simulator.checkpoint_write_count() == before + 1, "Five state changes are coalesced into one write")
	# The write is a complete, parseable checkpoint; no temp file is left behind.
	var saved = JSON.parse_string(_checkpoint_text())
	_assert(saved is Dictionary and int(saved.get("event_seq", -1)) == simulator._event_seq, "The checkpoint holds the current Sim/EventSeq")
	_assert(not FileAccess.file_exists("user://simulation_runtime_state.json.tmp"), "No temp checkpoint file is left behind")
	_free_simulator(simulator)


## One mechanism: S6 throttling and the D-056 skip batch share _checkpoint_dirty.
## A state change marks it; a write clears it; inside a skip batch nothing is
## written (flush included) until _end_skip_batch writes once.
func _test_checkpoint_throttling_uses_the_batch_flag():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_assert(simulator.get("_runtime_state_dirty") == null, "Checkpoint throttling has no second dirty flag of its own")
	_assert(not simulator._checkpoint_dirty, "Checkpoint flag starts clear")
	var base = simulator.checkpoint_write_count()
	simulator._mark_checkpoint_dirty()
	_assert(simulator._checkpoint_dirty and simulator.checkpoint_write_count() == base, "A state change only marks the batch flag")
	simulator._flush_checkpoint()
	_assert(not simulator._checkpoint_dirty and simulator.checkpoint_write_count() == base + 1, "The flush writes once and clears the flag")
	simulator._flush_checkpoint()
	_assert(simulator.checkpoint_write_count() == base + 1, "Nothing changed: the flush writes nothing")
	# Inside a skip batch: marks and flushes write nothing, the close writes once.
	simulator._begin_skip_batch({})
	for _i in range(3):
		simulator._mark_checkpoint_dirty()
		simulator._flush_checkpoint()
		simulator._save_runtime_state()
	_assert(simulator._checkpoint_dirty and simulator.checkpoint_write_count() == base + 1, "No write inside a skip batch (%s)" % simulator.checkpoint_write_count())
	simulator._end_skip_batch()
	_assert(not simulator._checkpoint_dirty and simulator.checkpoint_write_count() == base + 2, "Closing the batch writes once (%s)" % simulator.checkpoint_write_count())
	# A nested batch writes only when the outermost one closes.
	simulator._begin_skip_batch({})
	simulator._begin_skip_batch({})
	simulator._mark_checkpoint_dirty()
	simulator._end_skip_batch()
	_assert(simulator.checkpoint_write_count() == base + 2, "Inner close writes nothing")
	simulator._end_skip_batch()
	_assert(simulator.checkpoint_write_count() == base + 3, "Outer close writes once")
	_free_simulator(simulator)


## Write-ahead: when a result reaches the broker, the checkpoint on disk already
## holds its journal entry (and the Sim/EventSeq that produced it).
func _test_checkpoint_is_written_before_result_goes_out():
	var simulator = _new_chain_simulator(42, QC_LAT)
	var fake = simulator._mqtt._manager
	var checked := [0, 0]
	fake.on_result = func(_device_id: String, metrics: Array):
		var result_id := ""
		var seq := -1
		for metric in metrics:
			if str(metric.name) == "Command/Result/Id":
				result_id = str(metric.value)
			elif str(metric.name) == "Sim/EventSeq":
				seq = int(metric.value)
		var saved = JSON.parse_string(_checkpoint_text())
		checked[0] += 1
		if not saved is Dictionary:
			return
		var found := false
		for entry in saved.get("result_outbox", []):
			if str(entry.get("result_id", "")) == result_id:
				found = true
		if found and int(saved.get("event_seq", -1)) >= seq:
			checked[1] += 1
	_command_counter = 200
	_run_chain(simulator, false)
	_assert(checked[0] >= 19, "Write-ahead: the hook saw every result (%s)" % checked[0])
	_assert(checked[1] == checked[0], "Write-ahead: the checkpoint held %s of %s results before they were published" % [checked[1], checked[0]])
	fake.on_result = Callable()
	_free_simulator(simulator)


func _runtime_state_dictionary(simulator) -> Dictionary:
	return {
		"session_id": simulator._session_id, "site_id": simulator._site_id,
		"configuration_revision": simulator._configuration_revision,
		"configuration_checksum": simulator._configuration_checksum,
		"ches": simulator._ches, "active_commands": simulator._active_commands,
		"command_outcomes": simulator._command_outcomes, "result_outbox": simulator._result_outbox,
		"sim_time_ms": simulator._clock.now_ms, "start_epoch_ms": simulator._start_epoch_ms,
		"event_seq": simulator._event_seq, "run_seed": simulator._random.run_seed,
	}


## The checkpoint text re-uses serialized journal entries; it must stay
## byte-identical to a plain JSON.stringify of the state, also after entries
## change (PUBACK, replay, resend) and after a restore from disk.
func _test_checkpoint_json_matches_stringify():
	var simulator = _new_chain_simulator(42, QC_LAT)
	var same = func(label: String):
		_assert(simulator._runtime_state_json() == JSON.stringify(_runtime_state_dictionary(simulator)), "Checkpoint text matches JSON.stringify: %s" % label)
	_command_counter = 200
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	var tt = _command(TT_ID, _tt_metrics())
	_send(simulator, TT_ID, tt)
	same.call("after the first commands")
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000), "H1 completes")
	same.call("mid-run (cache warm)")
	_ack_all(simulator)
	same.call("after PUBACKs")
	# A redelivered DCMD puts its journal entry back to pending (same result_id).
	_send(simulator, TT_ID, tt)
	same.call("after a duplicate DCMD replay")
	simulator._on_broker_lost()
	same.call("after a broker loss")
	simulator._result_outbox[0]["acked"] = false
	same.call("after an edited entry")
	_run_until(simulator, func(): return simulator._active_commands.is_empty() or _tt_phase(simulator) == "at_destination_waiting", 3000)
	same.call("later in the run")
	simulator._save_runtime_state()
	var restarted = HeadlessSimulator.new()
	restarted._session_id = SESSION_ID
	restarted._site_id = SITE_ID
	restarted._configuration_revision = 7
	restarted._configuration_checksum = "checksum-7"
	restarted._ches = {QC_ID: _che(QC_ID, "QC01", QC_LAT, QC_LON), TT_ID: _che(TT_ID, "TT01", QC_LAT, QC_LON)}
	restarted._load_runtime_state()
	restarted._restore_runtime_state()
	_assert(restarted._runtime_state_json() == JSON.stringify(_runtime_state_dictionary(restarted)), "Checkpoint text matches JSON.stringify after a restore")
	_assert(JSON.parse_string(restarted._runtime_state_json()) is Dictionary, "The restored checkpoint text parses")
	restarted._mqtt.free()
	restarted._bootstrap.free()
	restarted.free()
	_free_simulator(simulator)


## Crash and restart with throttled writes: the recovered simulator has the same
## Sim/EventSeq, journal, outcomes and active legs, dedups a redelivered DCMD
## and goes on exactly as the one that did not crash (same next result: id,
## Sim/EventSeq, Sim/TimeMs), without re-emitting what was already published.
func _test_checkpoint_restart_after_throttling():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_command_counter = 200
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	var tt = _command(TT_ID, _tt_metrics())
	_send(simulator, TT_ID, tt)
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 3000), "H1 completes")
	_run_until(simulator, func(): return not simulator._active_commands.has(QC_ID), 3000)
	_ack_all(simulator)
	# Cross the cadence while the TT drives: the PUBACKs reach the checkpoint.
	_run_steps(simulator, 12)
	var published = _results(simulator).size()
	var seq_at_crash = simulator._event_seq
	var restarted = HeadlessSimulator.new()
	var fake = FakeSparkplugManager.new()
	restarted._session_id = SESSION_ID
	restarted._site_id = SITE_ID
	restarted._configuration_revision = 7
	restarted._configuration_checksum = "checksum-7"
	restarted._mqtt._manager = fake
	restarted._mqtt._connected = true
	restarted._mqtt_connected = true
	restarted._random = SimRandom.new(42, "test-run")
	restarted._clock = SimClock.new(100, 1.0)
	restarted._start_epoch_ms = 1764583200000
	restarted.configure_timing_profile(_harness_profile())
	restarted._ches = {
		QC_ID: _che(QC_ID, "QC01", QC_LAT, QC_LON),
		TT_ID: _che(TT_ID, "TT01", QC_LAT, QC_LON),
		RTG_ID: _che(RTG_ID, "RTG01", BLOCK_LAT, QC_LON),
	}
	restarted._load_runtime_state()
	restarted._restore_runtime_state()
	_assert(restarted._event_seq == simulator._event_seq, "Restart: Sim/EventSeq survives (%s vs %s)" % [restarted._event_seq, simulator._event_seq])
	_assert(restarted._active_commands.keys() == simulator._active_commands.keys(), "Restart: the active legs survive")
	_assert(str(restarted._active_commands[TT_ID].command_id) == str(simulator._active_commands[TT_ID].command_id), "Restart: the TT leg is the same command")
	var outcome_ids = simulator._command_outcomes.keys()
	outcome_ids.sort()
	var restored_outcome_ids = restarted._command_outcomes.keys()
	restored_outcome_ids.sort()
	_assert(restored_outcome_ids == outcome_ids, "Restart: every command outcome survives")
	var journal: Array = []
	for item in simulator._result_outbox:
		journal.append(str(item.result_id))
	var restored_journal: Array = []
	for item in restarted._result_outbox:
		restored_journal.append(str(item.result_id))
	_assert(restored_journal == journal, "Restart: the whole result journal survives, in order (%s entries)" % journal.size())
	_assert(restarted.pending_result_count() == 0, "Restart: acknowledged results stay acknowledged")
	var lost_ms = simulator._clock.now_ms - restarted._clock.now_ms
	_assert(lost_ms >= 0 and lost_ms <= HeadlessSimulator.SIM_TIME_CHECKPOINT_MS, "Restart: at most one cadence of sim time is lost (%s ms)" % lost_ms)
	# A redelivered DCMD replays the recorded result and starts nothing new.
	var tt_outcome_id = str(restarted._command_outcomes[str(tt["Command/Id"])].result_id)
	_send(restarted, TT_ID, tt)
	var replayed = _results(restarted)
	_assert(replayed.size() == 1 and str(replayed[0].m["Command/Result/Id"]) == tt_outcome_id, "Restart: a redelivered DCMD replays the recorded Result/Id")
	_assert(restarted._active_commands.size() == simulator._active_commands.size() and restarted._event_seq == simulator._event_seq, "Restart: a redelivered DCMD starts nothing new")
	# Both go on: the next result of the recovered simulator is the next one of the original.
	var arrived = func(sim) -> bool:
		for item in _results(sim):
			if str(item.m["Command/Result/Event"]) == "arrived_at_destination":
				return true
		return false
	_assert(_run_until(simulator, func(): return arrived.call(simulator), 3000), "Original reaches BLOCK01-TL")
	_assert(_run_until(restarted, func(): return arrived.call(restarted), 3000), "Recovered simulator reaches BLOCK01-TL")
	var original_next = _find(_results(simulator).slice(published), "TT01", "arrived_at_destination")
	var restarted_next = _find(_results(restarted).slice(1), "TT01", "arrived_at_destination")
	for name in ["Command/Result/Id", "Sim/EventSeq", "Sim/TimeMs", "Command/Result/CommandId"]:
		_assert(original_next.get(name) == restarted_next.get(name), "Restart: next result matches the original on %s (%s vs %s)" % [name, original_next.get(name), restarted_next.get(name)])
	for item in _results(restarted).slice(1):
		_assert(int(item.m["Sim/EventSeq"]) > seq_at_crash, "Restart: %s %s is new (Sim/EventSeq %s > %s), nothing published before the crash is emitted again" % [item.device, item.m["Command/Result/Event"], item.m["Sim/EventSeq"], seq_at_crash])
	restarted._mqtt.free()
	restarted._bootstrap.free()
	restarted.free()
	fake.free()
	_free_simulator(simulator)


## A pending change is written at the end of the same simulation step, even
## inside the 1 s cadence window (not deferred to the next cadence write).
func _test_checkpoint_flush_at_end_of_simulation_step():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_tick(simulator, 2)
	var base = simulator.checkpoint_write_count()
	var last_ms = simulator._last_checkpoint_sim_ms
	_assert(int(simulator._clock.now_ms) - int(last_ms) < 1000, "End-of-step flush: setup is inside the 1 s cadence (%s ms)" % (int(simulator._clock.now_ms) - int(last_ms)))
	simulator._mark_checkpoint_dirty()
	_tick(simulator, 1)
	_assert(simulator.checkpoint_write_count() == base + 1 and not simulator._checkpoint_dirty, "End-of-step flush: a pending change is written in the same tick (%s -> %s)" % [base, simulator.checkpoint_write_count()])
	_free_simulator(simulator)


## A DCMD that changes state but publishes no result (silent assign_handoff)
## is on disk when the handler returns.
func _test_checkpoint_flush_at_end_of_dcmd():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	var tt = _command(TT_ID, _tt_metrics())
	_send(simulator, TT_ID, tt)
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "End-of-DCMD flush: H1 done, TT driving")
	_tick(simulator, 1)
	var writes = simulator.checkpoint_write_count()
	var results0 = _results(simulator).size()
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	_assert(_results(simulator).size() == results0, "End-of-DCMD flush: the assign is silent (no result: %s -> %s)" % [results0, _results(simulator).size()])
	_assert(simulator.checkpoint_write_count() == writes + 1 and not simulator._checkpoint_dirty, "End-of-DCMD flush: the silent state change is written before the handler returns (%s -> %s)" % [writes, simulator.checkpoint_write_count()])
	_free_simulator(simulator)


## Leaving the tree writes a pending change (process exit / node freed).
func _test_checkpoint_flush_on_exit_tree():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_tick(simulator, 1)
	simulator._flush_checkpoint()
	simulator._event_seq += 7
	simulator._mark_checkpoint_dirty()
	var seq = simulator._event_seq
	simulator._exit_tree()
	var saved = JSON.parse_string(_checkpoint_text())
	_assert(saved is Dictionary and int(saved.get("event_seq", -1)) == seq, "Exit-tree flush: the pending checkpoint is on disk (event_seq %s)" % [saved.get("event_seq") if saved is Dictionary else "n/a"])
	_free_simulator(simulator)


## POL-14 (b): the live-run statistics (output only, never persisted) count the
## periodic SIM_TIME_CHECKPOINT_MS writes apart from the dirty ones, keep the
## longest sim-time gap between two writes and the wall-clock cost, and the
## cumulative line is printed at most once per CHECKPOINT_STATS_LOG_MS.
func _test_checkpoint_stats_for_live_runs():
	var simulator = _new_chain_simulator(42, QC_LAT)
	_assert(simulator._checkpoint_wall_us_total == 0 and simulator._checkpoint_periodic_writes == 0 and simulator._checkpoint_max_gap_ms == 0 and simulator._last_checkpoint_stats_log_ms == 0, "Checkpoint stats start at zero")
	_tick(simulator, 35)
	var writes = simulator.checkpoint_write_count()
	_assert(writes == 3 and simulator._checkpoint_periodic_writes == 3, "Idle 3.5 s: three periodic writes on the 1 s cadence (%s writes, %s periodic)" % [writes, simulator._checkpoint_periodic_writes])
	_assert(simulator._checkpoint_max_gap_ms == HeadlessSimulator.SIM_TIME_CHECKPOINT_MS, "Longest gap between writes is the 1 s cadence (%s ms)" % simulator._checkpoint_max_gap_ms)
	_assert(simulator._checkpoint_wall_us_total > 0, "Wall-clock cost of the writes is counted (%s us)" % simulator._checkpoint_wall_us_total)
	simulator._mark_checkpoint_dirty()
	simulator._flush_checkpoint()
	_assert(simulator.checkpoint_write_count() == writes + 1 and simulator._checkpoint_periodic_writes == 3, "A dirty write is not counted as periodic")
	_assert(simulator._last_checkpoint_stats_log_ms == 0, "No stats line before %s ms of sim time" % HeadlessSimulator.CHECKPOINT_STATS_LOG_MS)
	_tick(simulator, int(HeadlessSimulator.CHECKPOINT_STATS_LOG_MS / 100) - 35)
	_assert(simulator._last_checkpoint_stats_log_ms == HeadlessSimulator.CHECKPOINT_STATS_LOG_MS, "Stats line printed at %s ms (%s)" % [HeadlessSimulator.CHECKPOINT_STATS_LOG_MS, simulator._last_checkpoint_stats_log_ms])
	_tick(simulator, 10)
	_assert(simulator._last_checkpoint_stats_log_ms == HeadlessSimulator.CHECKPOINT_STATS_LOG_MS, "Not printed again within the interval")
	_assert(simulator._checkpoint_max_gap_ms == HeadlessSimulator.SIM_TIME_CHECKPOINT_MS, "Idle minute: the gap never exceeds the cadence (%s ms)" % simulator._checkpoint_max_gap_ms)
	_free_simulator(simulator)

func _assert(condition: bool, message: String):
	if condition:
		return
	push_error(message)
	_failed = true


# --- D-056 / GD-1: hand-off skip W1 to W4 (tcl-002.5) ------------------------
# Contract pin: contracts/sparkplug/tcl-002.5-skip.json (CT-1, PR #92). Design:
# D-056 v0.3 §2.1, §2.4-§2.6, §3.1-§3.2. Stall skips (STALL): GD-2, below.

const CONTRACT_SKIP_JSON := "../../contracts/sparkplug/tcl-002.5-skip.json"
const SKIP_METRIC_TYPES := {
	"Command/Result/Synthetic": "Boolean",
	"Command/Result/SkipReason": "String",
	"Command/Result/SkipDetail": "String",
	"Command/Result/SkipWait": "String",
	"Command/Result/SkippedStep": "String",
	"Command/Result/SkipId": "String",
	"Command/Result/SkippedCommandId": "String",
	"Command/Result/StuckSinceMs": "Int64",
}
## uuid5(SESSION_ID, HandoffId + ":" + SkippedStep), Python uuid.uuid5.
const SKIP_ID_H1_TT_DRIVE_TO_SOURCE := "37ce52a8-ae88-5137-ad94-a1fcaa54739c"
const SKIP_ID_H1_QC_CYCLE := "32abdb12-4300-5e19-9b0e-4979235d5e70"
const SKIP_ID_H2_RTG_POSITIONING := "e9b905df-d249-5a0f-86dc-3dbff174fcca"
const SKIP_ID_H2_TT_DRIVE_TO_DESTINATION := "6ffc73cc-835d-5402-af94-90b3af424653"
const SKIP_ID_H2_RTG_DROP := "ca180375-ba84-5500-b420-cfa63a452d38"
const SKIP_SLOT_ID := 5012
const SKIP_SLOT_CODE := "BLOCK01-03-02-1"


func _contract_skip_pin() -> Dictionary:
	var path = ProjectSettings.globalize_path("res://").path_join(CONTRACT_SKIP_JSON).simplify_path()
	var text = FileAccess.get_file_as_string(path)
	var json = JSON.new()
	if text.is_empty() or json.parse(text) != OK or not json.get_data() is Dictionary:
		_assert(false, "D-056: contract pin %s is readable JSON" % path)
		return {}
	return json.get_data()


func _tick(simulator, steps: int):
	for _i in range(steps):
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())


func _work_state(simulator, che_id: int) -> String:
	return str(simulator._active_commands.get(che_id, {}).get("work_state", ""))


func _has_skip_metric(m: Dictionary) -> bool:
	for name in SKIP_METRIC_TYPES:
		if m.has(name):
			return true
	return false


func _synthetic(results: Array) -> Array:
	return results.filter(func(item): return item.m.has("Command/Result/Synthetic"))


## RESULT calls that carry the synthetic flag, with the raw typed metrics.
func _raw_synthetic(simulator) -> Array:
	var out: Array = []
	for call in simulator._mqtt._manager.calls:
		if str(call[0]) != "RESULT":
			continue
		for metric in call[2]:
			if str(metric.name) == "Command/Result/Synthetic":
				out.append(call[2])
				break
	return out


func _rtg_skip_metrics() -> Dictionary:
	var metrics = _rtg_metrics()
	metrics["Command/DestinationPositionId"] = SKIP_SLOT_ID
	metrics["Command/DestinationPositionCode"] = SKIP_SLOT_CODE
	return metrics


## Builds an applicable W1..W4 skip setup (D-056 GD-1 prep §3.3): the absent
## CHE is genuinely absent (crawling TT, 700 s QC hold, 120 s RTG positioning)
## and the counterpart names match. Options: switch_off (D-053 off, stall 60 s),
## tie (the absent CHE's own stall clock due in the same tick, switch off),
## no_absent (no counterpart command), tt_no_source (TT leg without Source
## lat/lon), reversed (reverse CHE iteration order), seed.
func _skip_setup(wait: String, opts := {}) -> Dictionary:
	var off = bool(opts.get("switch_off", false))
	var tie = bool(opts.get("tie", false))
	var no_absent = bool(opts.get("no_absent", false))
	var run_seed = int(opts.get("seed", 13 if wait in ["W1", "W2"] else 42))
	var n_ms = 60000 if off else 30000
	var s := {"wait": wait, "off": off, "n_s": n_ms / 1000, "label": "%s switch %s" % [wait, "off" if off else "on"]}
	var simulator: HeadlessSimulator
	if wait == "W1":
		simulator = _new_simulator(run_seed, QC_LAT - 0.0036)
	elif wait == "W2":
		simulator = _new_simulator(run_seed, QC_LAT)
	else:
		simulator = _new_chain_simulator(run_seed, QC_LAT)
	s["sim"] = simulator
	if off:
		_assert(simulator.configure_no_show_timeout_enabled("false") and simulator.configure_leg_stall_timeout("60"), "Skip setup: switch off, 60 s stall clock")
	if wait == "W1":
		simulator._default_speed_mps = 0.1
		if not off:
			simulator.configure_tt_no_show_timeout("30")
		var qc = _command(QC_ID, _qc_metrics())
		_send(simulator, QC_ID, qc)
		_assert(_run_until(simulator, func(): return _work_state(simulator, QC_ID) == "waiting_for_tt", 200), "W1 setup: QC waiting for the TT")
		_tick(simulator, 1)
		var tt_metrics = _tt_metrics()
		if bool(opts.get("tt_no_source", false)):
			tt_metrics.erase("Command/SourceLatitude")
			tt_metrics.erase("Command/SourceLongitude")
		var tt = _command(TT_ID, tt_metrics)
		if not no_absent:
			_send(simulator, TT_ID, tt)
			if tie:
				simulator._active_commands[TT_ID]["stall_running_ms"] = 100
		s.merge({
			"qc": str(qc["Command/Id"]), "tt": str(tt["Command/Id"]),
			"stuck": int(simulator._active_commands[QC_ID].waiting_since_ms),
			"waiter": QC_ID, "waiter_device": "QC01", "absent": TT_ID, "giver": QC_ID, "receiver": TT_ID,
			"step": "tt_drive_to_source", "skip_id": SKIP_ID_H1_TT_DRIVE_TO_SOURCE, "absent_type": "TT",
			"handoff": HANDOFF_ID, "skipped_command": str(tt["Command/Id"]),
			"expected": [
				["TT01", "arrived_at_source", str(tt["Command/Id"])],
				["QC01", "handoff_completed", str(qc["Command/Id"])],
				["QC01", "completed", str(qc["Command/Id"])],
				["TT01", "handoff_completed", str(tt["Command/Id"])],
			],
		})
	elif wait == "W2":
		if not off:
			simulator.configure_qc_no_show_timeout("30")
		var tt = _command(TT_ID, _tt_metrics())
		_send(simulator, TT_ID, tt)
		_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_source_waiting", 50), "W2 setup: TT at the QC lane")
		_tick(simulator, 1)
		var qc = _command(QC_ID, _qc_metrics())
		if not no_absent:
			_send(simulator, QC_ID, qc)
			_extend_qc_phase(simulator, "clear_up", 700000)
		s.merge({
			"qc": str(qc["Command/Id"]), "tt": str(tt["Command/Id"]),
			"stuck": int(simulator._active_commands[TT_ID].handoff_wait_since_ms),
			"waiter": TT_ID, "waiter_device": "TT01", "absent": QC_ID, "giver": QC_ID, "receiver": TT_ID,
			"step": "qc_cycle", "skip_id": SKIP_ID_H1_QC_CYCLE, "absent_type": "QC",
			"handoff": HANDOFF_ID, "skipped_command": str(qc["Command/Id"]),
			"expected": [
				["QC01", "handoff_completed", str(qc["Command/Id"])],
				["QC01", "completed", str(qc["Command/Id"])],
				["TT01", "handoff_completed", str(tt["Command/Id"])],
			],
		})
	elif wait == "W3":
		simulator._rtg_positioning_s = 120
		if not off:
			simulator.configure_rtg_no_show_timeout("30")
		var qc = _command(QC_ID, _qc_metrics())
		var tt = _command(TT_ID, _tt_metrics())
		_send(simulator, QC_ID, qc)
		_send(simulator, TT_ID, tt)
		_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "W3 setup: H1 completes")
		var assign = _command(TT_ID, _assign_metrics())
		_send(simulator, TT_ID, assign)
		_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 2000), "W3 setup: TT waits at the block lane with H2")
		_tick(simulator, 1)
		var rtg = _command(RTG_ID, _rtg_skip_metrics())
		if not no_absent:
			_send(simulator, RTG_ID, rtg)
			simulator._active_commands[RTG_ID]["gantry_end_ms"] = simulator._clock.now_ms + 120000
			simulator._active_commands[RTG_ID]["positioned_at_ms"] = simulator._clock.now_ms + 120000
			_assert(_work_state(simulator, RTG_ID) == "gantry_to_bay", "W3 setup: RTG still positioning")
			if tie:
				simulator._active_commands[RTG_ID]["stall_running_ms"] = 100
		s.merge({
			"qc": str(qc["Command/Id"]), "tt": str(tt["Command/Id"]), "assign": str(assign["Command/Id"]), "rtg": str(rtg["Command/Id"]),
			"stuck": int(simulator._active_commands[TT_ID].handoff_wait_since_ms),
			"waiter": TT_ID, "waiter_device": "TT01", "absent": RTG_ID, "giver": TT_ID, "receiver": RTG_ID,
			"step": "rtg_positioning", "skip_id": SKIP_ID_H2_RTG_POSITIONING, "absent_type": "RTG",
			"handoff": HANDOFF_ID_2, "skipped_command": str(rtg["Command/Id"]),
			"expected": [
				["TT01", "handoff_completed", str(assign["Command/Id"])],
				["TT01", "completed", str(tt["Command/Id"])],
				["RTG01", "handoff_completed", str(rtg["Command/Id"])],
			],
		})
	else:
		if not off:
			simulator.configure_tt_no_show_timeout("30")
		var qc = _command(QC_ID, _qc_metrics())
		var tt = _command(TT_ID, _tt_metrics())
		var assign = _command(TT_ID, _assign_metrics())
		var rtg = _command(RTG_ID, _rtg_skip_metrics())
		if not no_absent:
			_send(simulator, QC_ID, qc)
			_send(simulator, TT_ID, tt)
			_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "W4 setup: H1 completes")
			simulator._default_speed_mps = 0.1
			_send(simulator, TT_ID, assign)
		_send(simulator, RTG_ID, rtg)
		_assert(_run_until(simulator, func(): return _work_state(simulator, RTG_ID) == "waiting_for_tt", 200), "W4 setup: RTG waits at the bay")
		_tick(simulator, 1)
		if off and not no_absent:
			# Poke the absent TT's own stall clock (as THS :1760 pokes waits) so
			# it is due one step after the wait, or in the same tick (tie).
			simulator._active_commands[TT_ID]["stall_running_ms"] = 100 if tie else 0
		s.merge({
			"qc": str(qc["Command/Id"]), "tt": str(tt["Command/Id"]), "assign": str(assign["Command/Id"]), "rtg": str(rtg["Command/Id"]),
			"stuck": int(simulator._active_commands[RTG_ID].ready_to_pick_at_ms),
			"waiter": RTG_ID, "waiter_device": "RTG01", "absent": TT_ID, "giver": TT_ID, "receiver": RTG_ID,
			"step": "tt_drive_to_destination", "skip_id": SKIP_ID_H2_TT_DRIVE_TO_DESTINATION, "absent_type": "TT",
			"handoff": HANDOFF_ID_2, "skipped_command": str(tt["Command/Id"]),
			"expected": [
				["TT01", "arrived_at_destination", str(tt["Command/Id"])],
				["TT01", "handoff_completed", str(assign["Command/Id"])],
				["TT01", "completed", str(tt["Command/Id"])],
				["RTG01", "handoff_completed", str(rtg["Command/Id"])],
			],
		})
	s["due"] = int(s.stuck) + n_ms
	if bool(opts.get("freeze_absent", false)):
		# D-056 GD-3: the absent CHE is genuinely frozen (from now on), as with
		# SIMULATOR_FAULT_INJECT=freeze:<CHE> in the fast profile.
		s["frozen_name"] = str(simulator._ches[int(s.absent)].name)
		_assert(simulator.configure_fault_inject("freeze:%s" % s.frozen_name) and simulator._fault_frozen(int(s.absent)), "Skip setup: %s is frozen" % s.frozen_name)
	if bool(opts.get("reversed", false)):
		_reverse_iteration_order(simulator)
	return s


func _run_to_skip(s: Dictionary) -> bool:
	var simulator = s.sim
	var steps = maxi(0, int((int(s.due) - int(simulator._clock.now_ms)) / simulator._clock.step_ms)) + 20
	return _run_until(simulator, func(): return not _synthetic(_results(simulator)).is_empty(), steps)


## Comparable digest of a skip batch (D-016 determinism). Numbers are
## normalised to int (a restored journal comes back from JSON as floats).
func _skip_digest(simulator) -> Array:
	var out: Array = []
	for item in _synthetic(_results(simulator)):
		var row: Array = [item.device]
		var names: Array = ["Command/Result/Event", "Command/Result/CommandId", "Command/Result/Id", "Sim/TimeMs", "Sim/EventSeq"]
		names.append_array(SKIP_METRIC_TYPES.keys())
		for name in names:
			var value = item.m.get(name)
			row.append(int(value) if typeof(value) in [TYPE_INT, TYPE_FLOAT] else str(value))
		out.append(row)
	return out


## The common oracle of every applicable skip (D-056 v0.3 §2.1, §2.4, §2.6,
## §3.2, §5 invariants 1-2; GD-1 prep §3.3).
func _assert_skip(s: Dictionary, expected_wait := ""):
	var simulator = s.sim
	var label = str(s.label)
	var wait = str(s.wait) if expected_wait.is_empty() else expected_wait
	_assert(_run_to_skip(s), "%s: the skip fires" % label)
	var results = _results(simulator)
	var skip = _synthetic(results)
	var expected: Array = s.expected
	if str(s.get("step", "")) == "qc_cycle" and str(label).begins_with("frozen "):
		expected = expected.duplicate()
		expected.push_front(["QC01", "container_picked_up", str(s.qc)])
	_assert(skip.size() == expected.size(), "%s: %s results in the skip batch (E13), got %s" % [label, expected.size(), skip.size()])
	var got: Array = []
	for item in skip:
		got.append([item.device, str(item.m["Command/Result/Event"]), str(item.m["Command/Result/CommandId"])])
	_assert(got == expected, "%s: real hand-off order and command ids (§2.1): %s" % [label, got])
	var detail = "no %s within %s s" % [s.absent_type, s.n_s]
	var seqs: Array = []
	for item in skip:
		var m: Dictionary = item.m
		_assert(m["Command/Result/Synthetic"] == true, "%s: Synthetic=true on %s" % [label, m["Command/Result/Event"]])
		_assert(str(m.get("Command/Result/SkipReason", "")) == "SIMULATOR_FAILURE", "%s: SkipReason" % label)
		_assert(str(m.get("Command/Result/SkipDetail", "")) == detail, "%s: SkipDetail E8 '%s' (got '%s')" % [label, detail, m.get("Command/Result/SkipDetail", "")])
		_assert(str(m.get("Command/Result/SkipWait", "")) == wait, "%s: SkipWait %s (got %s)" % [label, wait, m.get("Command/Result/SkipWait", "")])
		_assert(str(m.get("Command/Result/SkippedStep", "")) == str(s.step), "%s: SkippedStep %s" % [label, s.step])
		_assert(str(m.get("Command/Result/SkipId", "")) == str(s.skip_id), "%s: SkipId %s (got %s)" % [label, s.skip_id, m.get("Command/Result/SkipId", "")])
		_assert(str(m.get("Command/Result/SkippedCommandId", "")) == str(s.skipped_command), "%s: SkippedCommandId is the absent CHE's live leg id" % label)
		_assert(int(m.get("Command/Result/StuckSinceMs", -1)) == int(s.stuck), "%s: StuckSinceMs = §2.6 interval start %s (got %s)" % [label, s.stuck, m.get("Command/Result/StuckSinceMs", -1)])
		_assert(str(m.get("Command/Result/HandoffId", "")) == str(s.handoff), "%s: HandoffId on %s" % [label, m["Command/Result/Event"]])
		_assert(int(m["Sim/TimeMs"]) == int(s.due), "%s: skip at the due tick %s (got %s)" % [label, s.due, m["Sim/TimeMs"]])
		_assert(int(m["Event/TimeMs"]) == int(skip[0].m["Event/TimeMs"]), "%s: same Event/TimeMs on every result" % label)
		_assert(str(m["Command/Result/Id"]) == SimRandom.result_id(SESSION_ID, int(m["Sim/EventSeq"])), "%s: Result/Id = uuid5(session:seq)" % label)
		_assert(str(m["Command/Result/SkipId"]) != str(m["Command/Result/Id"]), "%s: SkipId never equals a Result/Id" % label)
		seqs.append(int(m["Sim/EventSeq"]))
	for i in range(1, seqs.size()):
		_assert(seqs[i] == seqs[i - 1] + 1, "%s: consecutive EventSeq in the batch %s" % [label, seqs])
	for raw in _raw_synthetic(simulator):
		var types := {}
		for metric in raw:
			types[str(metric.name)] = str(metric.type)
		for name in SKIP_METRIC_TYPES:
			_assert(types.get(name, "") == SKIP_METRIC_TYPES[name], "%s: %s is %s (N10)" % [label, name, SKIP_METRIC_TYPES[name]])
	# Both handoff_completed sides (§2.1, handoffs.py:229-233).
	var handoffs = skip.filter(func(item): return str(item.m["Command/Result/Event"]) == "handoff_completed")
	_assert(handoffs.size() == 2, "%s: both handoff_completed sides are in the batch" % label)
	if handoffs.size() == 2:
		_assert(handoffs[0].m["Sim/TimeMs"] == handoffs[1].m["Sim/TimeMs"] and handoffs[0].m["Event/TimeMs"] == handoffs[1].m["Event/TimeMs"], "%s: both sides share Sim/TimeMs and Event/TimeMs" % label)
		_assert(str(handoffs[0].m["Command/Result/HandoffRole"]) == "giver" and str(handoffs[1].m["Command/Result/HandoffRole"]) == "receiver", "%s: giver first" % label)
	for item in results:
		var event = str(item.m["Command/Result/Event"])
		_assert(event != "handoff_timed_out" and event != "failed", "%s: no handoff_timed_out or failed (%s %s)" % [label, item.device, event])
		if not item.m.has("Command/Result/Synthetic"):
			_assert(not _has_skip_metric(item.m), "%s: no skip metric on a normal result (%s %s)" % [label, item.device, event])
		if int(item.m["Sim/TimeMs"]) == int(s.due):
			_assert(event != "waiting_for_handoff", "%s: no waiting_for_handoff in the skip tick (E7)" % label)
	# §5 invariants 1-2: box on one CHE; giver idle with its leg done; receiver on its live leg.
	var giver = int(s.giver)
	var receiver = int(s.receiver)
	_assert(not simulator._active_commands.has(giver), "%s: giver leg done" % label)
	_assert(bool(simulator._ches[giver].is_available) and not bool(simulator._ches[giver].is_dispatched), "%s: giver idle and available" % label)
	_assert(simulator._active_commands.has(receiver) and bool(simulator._ches[receiver].is_dispatched), "%s: receiver dispatched on its live leg" % label)
	var holders: Array = []
	for che_id in simulator._active_commands:
		if int(simulator._active_commands[che_id].get("load_container_visit_id", 0)) == 101:
			holders.append(int(che_id))
	_assert(holders == [receiver], "%s: the box is on the receiver only (%s)" % [label, holders])
	if str(s.wait) in ["W1", "W2"]:
		_assert(_tt_phase(simulator) == "driving_to_destination", "%s: TT on its way to the block" % label)
		_assert(is_equal_approx(float(simulator._ches[TT_ID].latitude), QC_LAT), "%s: TT at the QC lane" % label)
	else:
		_assert(_work_state(simulator, RTG_ID) == "holding", "%s: RTG holds the box (post-pick cycle)" % label)
		_assert(is_equal_approx(float(simulator._ches[TT_ID].latitude), BLOCK_LAT), "%s: TT at the block lane" % label)
	_assert(simulator._skips_applied == 1, "%s: one skip applied" % label)


## After a skip: no repeats and no second skip for 700 s (D-059), the RTG
## drops into the planned slot (W3/W4), normal results only.
func _assert_after_skip(s: Dictionary):
	var simulator = s.sim
	var label = str(s.label)
	var skip_count = _synthetic(_results(simulator)).size()
	simulator._default_speed_mps = 4.0
	_tick(simulator, 7000)
	var results = _results(simulator)
	_assert(_synthetic(results).size() == skip_count, "%s: no second skip" % label)
	_assert(_timeout_results(results).is_empty() and not _events_of(results, "TT01").has("failed"), "%s: no repeats and no stall after the skip" % label)
	for command in simulator._active_commands.values():
		_assert(not command.has("no_show_reported_at_ms"), "%s: no no-show bookkeeping after a skip" % label)
	if str(s.wait) in ["W3", "W4"]:
		var drop = _find(results, "RTG01", "container_dropped")
		_assert(int(drop.get("Command/Result/PositionId", 0)) == SKIP_SLOT_ID and str(drop.get("Command/Result/PositionCode", "")) == SKIP_SLOT_CODE, "%s: RTG drops into the planned slot" % label)
		_assert(not drop.has("Command/Result/Synthetic") and not _find(results, "RTG01", "completed").is_empty(), "%s: the drop and completed are normal results" % label)
		_assert(simulator._active_commands.is_empty(), "%s: every leg finishes" % label)
	else:
		_assert(_tt_phase(simulator) == "at_destination_waiting", "%s: TT carries the box to the block lane" % label)


func _test_skip_contract_pins_and_golden_ids():
	var pin = _contract_skip_pin()
	_assert(str(pin.get("contract_version", "")) == "tcl-002.5", "D-056: the CT-1 skip pin stays tcl-002.5 (%s)" % pin.get("contract_version", ""))
	# D-128 B: tcl-002.6 builds on the skip pin; CONTRACT_VERSION follows the newest pin.
	var block_pin = _contract_block_check_pin()
	_assert(str(block_pin.get("previous_version", "")) == str(pin.get("contract_version", "")) and str(block_pin.get("contract_version", "")) == "tcl-002.6", "D-128 B: tcl-002.6 pin follows the CT-1 pin")
	var metrics := {}
	for item in pin.get("skip_only_result_metrics", []):
		metrics[str(item.name)] = item
	_assert(metrics.size() == SKIP_METRIC_TYPES.size(), "D-056: eight skip-only result metrics in the pin")
	for name in SKIP_METRIC_TYPES:
		_assert(metrics.has(name) and str(metrics[name].type) == SKIP_METRIC_TYPES[name], "D-056 N10: %s is %s in the pin" % [name, SKIP_METRIC_TYPES[name]])
	_assert(metrics.get("Command/Result/SkipWait", {}).get("closed", []) == HeadlessSimulator.SKIP_WAITS, "D-056: SkipWait closed list = W1..W4, STALL")
	_assert(metrics.get("Command/Result/SkippedStep", {}).get("closed", []) == HeadlessSimulator.SKIPPED_STEPS, "D-056: SkippedStep closed list matches the pin")
	_assert(HeadlessSimulator.SKIPPED_STEPS.has("qc_cycle") and not HeadlessSimulator.SKIPPED_STEPS.has("qc_hold"), "D-056: qc_cycle, never qc_hold")
	_assert(str(metrics.get("Command/Result/SkipReason", {}).get("value", "")) == HeadlessSimulator.SKIP_REASON, "D-056: SkipReason SIMULATOR_FAILURE")
	# The simulator's own metric block has the same names and types.
	var simulator = _new_simulator(1, QC_LAT)
	simulator._skip_batch = {"skip_id": "x", "wait": "W1", "step": "tt_drive_to_source", "detail": "d", "skipped_command_id": "c", "stuck_since_ms": 5, "handoff_id": HANDOFF_ID}
	var block := {}
	for metric in simulator._skip_result_metrics():
		block[str(metric.name)] = str(metric.type)
	_assert(block == SKIP_METRIC_TYPES, "D-056: _skip_result_metrics names and types (%s)" % [block])
	simulator._skip_batch = {}
	_assert(simulator._skip_result_metrics().is_empty(), "D-056: no skip metrics outside a batch")
	_free_simulator(simulator)
	# Golden SkipId vectors from the contract (CT-1).
	var golden: Dictionary = pin.get("golden_skip_ids", {})
	var session = str(golden.get("session_id", ""))
	for prefix in ["w1", "stall", "drop"]:
		var got = HeadlessSimulator.skip_id_for(session, str(golden.get(prefix + "_handoff_id", "")), str(golden.get(prefix + "_skipped_step", "")))
		_assert(not got.is_empty() and got == str(golden.get(prefix + "_skip_id", "-")), "D-056: golden %s SkipId %s (got %s)" % [prefix, golden.get(prefix + "_skip_id", ""), got])
	_assert(HeadlessSimulator.skip_id_for(session, "ff1be656-c6ee-5cb2-890e-f421e99a7e8d", "tt_drive_to_source") == "c2f45251-7a79-5117-8636-80d8f81652f5", "D-056: golden W1 SkipId (literal)")
	_assert(HeadlessSimulator.skip_id_for(session, "ff1be656-c6ee-5cb2-890e-f421e99a7e8d", "qc_cycle") == "fa62e469-c3ef-5cca-94b4-eaf211759916", "D-056: golden stall qc_cycle SkipId (literal)")
	_assert(HeadlessSimulator.skip_id_for(session, "bb0b0b0b-0000-4000-8000-0000000000b2", "rtg_drop") == "f0a77b46-6cb0-5196-96d2-009a65380131", "D-056: golden rtg_drop SkipId (literal)")
	# This suite's session (Python uuid.uuid5) and non-collision.
	var uuid = RegEx.new()
	uuid.compile("^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
	var pairs = [
		[HANDOFF_ID, "tt_drive_to_source", SKIP_ID_H1_TT_DRIVE_TO_SOURCE],
		[HANDOFF_ID, "qc_cycle", SKIP_ID_H1_QC_CYCLE],
		[HANDOFF_ID_2, "rtg_positioning", SKIP_ID_H2_RTG_POSITIONING],
		[HANDOFF_ID_2, "tt_drive_to_destination", SKIP_ID_H2_TT_DRIVE_TO_DESTINATION],
		[HANDOFF_ID_2, "rtg_drop", SKIP_ID_H2_RTG_DROP],
	]
	var seen := {}
	for pair in pairs:
		var id = HeadlessSimulator.skip_id_for(SESSION_ID, pair[0], pair[1])
		_assert(id == pair[2], "D-056: SkipId %s:%s = %s (got %s)" % [pair[0].substr(0, 8), pair[1], pair[2], id])
		_assert(uuid.search(id) != null, "D-056: SkipId is a v5 uuid (%s)" % id)
		_assert(id != HeadlessSimulator.skip_id_for("99999999-1111-4111-8111-111111111111", pair[0], pair[1]), "D-056: another session gives another SkipId")
		seen[id] = true
	_assert(seen.size() == pairs.size(), "D-056: distinct (HandoffId, SkippedStep) pairs give distinct SkipIds")
	# E11: the session id is the uuid5 namespace; a non-uuid session gets no skip.
	_assert(HeadlessSimulator.is_uuid_text(SESSION_ID) and HeadlessSimulator.is_uuid_text(session), "D-056 E11: uuid session ids are accepted")
	for bad in ["", "not-a-uuid", "11111111-1111-4111-8111-11111111111", "1111111g-1111-4111-8111-111111111111", "11111111111141118111111111111111"]:
		_assert(not HeadlessSimulator.is_uuid_text(bad), "D-056 E11: '%s' is not a uuid" % bad)
	var s = _skip_setup("W1")
	s.sim._session_id = "site-a-run-1"
	_tick(s.sim, int((int(s.due) - int(s.sim._clock.now_ms)) / 100) + 5)
	_assert(_synthetic(_results(s.sim)).is_empty() and _events_of(_results(s.sim), "QC01").has("handoff_timed_out"), "D-056 E11: no skip in a non-uuid session; today's handoff_timed_out")
	_free_simulator(s.sim)


## W1..W4, switch on: skip at the first no-show time-out (N = 30 s here).
func _test_skip_w1_to_w4_switch_on():
	for wait in ["W1", "W2", "W3", "W4"]:
		var s = _skip_setup(wait)
		_assert_skip(s)
		_assert_after_skip(s)
		_free_simulator(s.sim)


## W1..W4, switch off (D-053 off, D-060): the wait is due on the waiter's leg
## stall clock at LegStallTimeoutS (N14); SkipDetail quotes that N (E8).
func _test_skip_w1_to_w4_switch_off():
	for wait in ["W1", "W2", "W3", "W4"]:
		var s = _skip_setup(wait, {"switch_off": true})
		_assert_skip(s)
		_assert_after_skip(s)
		_free_simulator(s.sim)


## N12 / E6 pairs, switch off: the wait clock and the absent CHE's own stall
## clock fall due in the same tick. One skip (Pass 1 before Pass 2), no
## failed, no STALL skip, one SkipId; the SkipId is the same one the GD-2
## STALL skip of that step carries (SkipWait is not in the id, E6).
## Independent of CHE order.
func _test_skip_tie_wait_beats_absent_stall():
	for wait in ["W1", "W3", "W4"]:
		var digests: Array = []
		for reversed_order in [false, true]:
			_command_counter = 800
			var s = _skip_setup(wait, {"switch_off": true, "tie": true, "reversed": reversed_order})
			s.label = "%s tie%s" % [wait, " reversed" if reversed_order else ""]
			var absent: Dictionary = s.sim._active_commands[int(s.absent)]
			var waiter: Dictionary = s.sim._active_commands[int(s.waiter)]
			_assert(int(absent.stall_running_ms) == int(waiter.stall_running_ms), "%s: both clocks on the same count" % s.label)
			_assert_skip(s)
			var skip = _synthetic(_results(s.sim))
			if not skip.is_empty():
				var step = "tt_drive_to_source" if wait == "W1" else ("rtg_positioning" if wait == "W3" else "tt_drive_to_destination")
				_assert(str(skip[0].m["Command/Result/SkipId"]) == HeadlessSimulator.skip_id_for(SESSION_ID, str(s.handoff), step), "%s: SkipId = uuid5(HandoffId:%s), no SkipWait in it (E6)" % [s.label, step])
			digests.append(_skip_digest(s.sim))
			_free_simulator(s.sim)
		_assert(digests[0] == digests[1], "%s tie: identical results in both CHE orders" % wait)


## D-016: the same seed gives the same skip tick, SkipId, results and ids,
## on a rerun and with the CHE iteration order reversed.
func _test_skip_determinism_same_seed_and_order():
	for wait in ["W1", "W2", "W3", "W4"]:
		var digests: Array = []
		for run in [{}, {}, {"reversed": true}]:
			_command_counter = 900
			var s = _skip_setup(wait, run)
			_assert(_run_to_skip(s), "Determinism %s: skip fires" % wait)
			digests.append(_skip_digest(s.sim))
			_free_simulator(s.sim)
		_assert(not digests[0].is_empty() and digests[0] == digests[1], "Determinism %s: same seed, same skip" % wait)
		_assert(digests[0] == digests[2], "Determinism %s: CHE order does not matter" % wait)


## §2 rule 3 (E4): a counterpart name that does not match, on either side,
## makes the skip not applicable: today's handoff_timed_out, nothing
## Synthetic. A counterpart that shows up after that fallback never skips
## and gets no transfer (the hand-off stays closed).
func _test_skip_not_applicable_names_both_directions():
	for wait in ["W1", "W2", "W3", "W4"]:
		for side in ["waiter", "absent"]:
			var s = _skip_setup(wait)
			var simulator = s.sim
			var label = "%s, %s names 999" % [wait, side]
			var che_id = int(s.waiter) if side == "waiter" else int(s.absent)
			var original = int(simulator._active_commands[che_id].counterpart_che_id)
			simulator._active_commands[che_id]["counterpart_che_id"] = 999
			_run_until(simulator, func(): return not _timeout_results(_results(simulator)).is_empty(), 400)
			var reports = _timeout_results(_results(simulator))
			_assert(reports.size() == 1 and reports[0].device == str(s.waiter_device), "%s: the waiter reports handoff_timed_out (%s)" % [label, reports.size()])
			if reports.size() == 1:
				_assert(int(reports[0].m["Sim/TimeMs"]) == int(s.due), "%s: at the same due tick" % label)
			# The counterpart turns up after the fallback.
			if simulator._active_commands.has(che_id):
				simulator._active_commands[che_id]["counterpart_che_id"] = original
			simulator._default_speed_mps = 4.0
			if wait == "W2":
				simulator._active_commands[QC_ID]["wait_until_ms"] = simulator._clock.now_ms
			elif wait == "W3":
				simulator._active_commands[RTG_ID]["positioned_at_ms"] = simulator._clock.now_ms
			_tick(simulator, 1500)
			var results = _results(simulator)
			_assert(_synthetic(results).is_empty() and simulator._skips_applied == 0, "%s: nothing Synthetic" % label)
			if wait in ["W1", "W4"]:
				_assert(_tt_phase(simulator) in ["at_source_waiting", "at_destination_waiting"], "%s: the late TT did arrive (%s)" % [label, _tt_phase(simulator)])
			var late = results.filter(func(item): return str(item.m["Command/Result/Event"]) == "handoff_completed" and str(item.m.get("Command/Result/HandoffId", "")) == str(s.handoff))
			_assert(late.is_empty(), "%s: a late counterpart gets no transfer" % label)
			_free_simulator(simulator)


## §2.5 fallback with no counterpart command, both switch states: switch on
## keeps handoff_timed_out; switch off keeps the stall `failed` with
## Carrying/ContainerVisitId 0 and Work/State idle (OT-4). Nothing Synthetic.
func _test_skip_not_applicable_no_counterpart_both_switch_states():
	for wait in ["W1", "W2", "W3", "W4"]:
		for off in [false, true]:
			var s = _skip_setup(wait, {"no_absent": true, "switch_off": off})
			var simulator = s.sim
			var label = "%s no counterpart, switch %s" % [wait, "off" if off else "on"]
			_tick(simulator, int((int(s.due) - int(simulator._clock.now_ms)) / 100) + 5)
			var results = _results(simulator)
			_assert(_synthetic(results).is_empty() and simulator._skips_applied == 0, "%s: nothing Synthetic" % label)
			if not off:
				var reports = _timeout_results(results)
				_assert(not reports.is_empty() and reports[0].device == str(s.waiter_device) and int(reports[0].m["Sim/TimeMs"]) == int(s.due), "%s: handoff_timed_out at N" % label)
			else:
				var failed = _find(results, str(s.waiter_device), "failed")
				_assert(str(failed.get("Command/Result/Reason", "")) == "SIMULATOR_FAILURE" and int(failed.get("Sim/TimeMs", 0)) == int(s.due), "%s: stall failed at LegStallTimeoutS" % label)
				_assert(str(failed.get("Command/Result/Detail", "")).begins_with("no progress on ") and int(failed.get("Carrying/ContainerVisitId", -1)) == 0 and str(failed.get("Work/State", "")) == "idle", "%s: today's wire (OT-4)" % label)
				_assert(not simulator._active_commands.has(int(s.waiter)), "%s: the waiter's leg ends" % label)
			_free_simulator(simulator)


## §2 snap positions: a TT leg with a HandoffId but no Source lat/lon has no
## H1 phase, so W1 falls back.
func _test_skip_not_applicable_tt_without_source_position():
	var s = _skip_setup("W1", {"tt_no_source": true})
	var simulator = s.sim
	_assert(_tt_phase(simulator) == "", "No Source lat/lon: the TT leg has no H1 phase")
	_tick(simulator, int((int(s.due) - int(simulator._clock.now_ms)) / 100) + 5)
	var results = _results(simulator)
	_assert(_synthetic(results).is_empty(), "No Source lat/lon: nothing Synthetic")
	_assert(_events_of(results, "QC01").has("handoff_timed_out"), "No Source lat/lon: today's W1 handoff_timed_out")
	_free_simulator(simulator)


## Rule 4: the absent CHE must be in the state the skip finishes. W2 with the
## QC not holding and W4 with the TT not driving to the block fall back.
func _test_skip_not_applicable_absent_in_other_state():
	for wait in ["W2", "W4"]:
		var s = _skip_setup(wait)
		var simulator = s.sim
		if wait == "W2":
			simulator._active_commands[QC_ID]["work_state"] = "commanded"
		else:
			simulator._active_commands[TT_ID]["tt_phase"] = ""
		_tick(simulator, int((int(s.due) - int(simulator._clock.now_ms)) / 100) + 5)
		var results = _results(simulator)
		_assert(_synthetic(results).is_empty(), "%s, absent in another state: nothing Synthetic" % wait)
		_assert(_events_of(results, str(s.waiter_device)).has("handoff_timed_out"), "%s, absent in another state: today's handoff_timed_out" % wait)
		_free_simulator(simulator)


## §2.4 (GD S4): one checkpoint per skip. The first write that holds a skip
## result already holds all of them and the final EventSeq; no RESULT of the
## batch reaches the broker before that write; the RESULTs go out together,
## then the deferred CHE states (results before DDATA, E3).
func _test_skip_atomic_single_checkpoint():
	var s = _skip_setup("W4")
	var simulator = s.sim
	var fake = simulator._mqtt._manager
	_run_until(simulator, func(): return int(simulator._clock.now_ms) >= int(s.due) - 100, 2000)
	var outbox_before = simulator._result_outbox.size()
	var seq_before = simulator._event_seq
	var calls_before = fake.calls.size()
	var writes: Array = []
	simulator._checkpoint_probe = func(size, seq): writes.append([simulator._clock.now_ms, size, seq, fake.calls.size()])
	_tick(simulator, 1)
	simulator._checkpoint_probe = Callable()
	var skip = _synthetic(_results(simulator))
	_assert(skip.size() == 4, "Atomic: the W4 skip has 4 results (%s)" % skip.size())
	var first_with_results: Array = []
	for write in writes:
		_assert(int(write[1]) == outbox_before or int(write[1]) == outbox_before + 4, "Atomic: no write holds part of the batch (%s)" % [write])
		if first_with_results.is_empty() and int(write[1]) > outbox_before:
			first_with_results = write
	_assert(not first_with_results.is_empty() and int(first_with_results[2]) == seq_before + 4, "Atomic: the first write with results holds the final EventSeq (%s)" % [first_with_results])
	if not first_with_results.is_empty():
		var sent_before_write = fake.calls.slice(calls_before, int(first_with_results[3])).filter(func(call): return str(call[0]) == "RESULT")
		_assert(sent_before_write.is_empty(), "Atomic: no RESULT went out before the checkpoint")
	var first_result := -1
	for i in range(calls_before, fake.calls.size()):
		if str(fake.calls[i][0]) == "RESULT":
			first_result = i
			break
	_assert(first_result >= 0 and first_result + 4 < fake.calls.size(), "Atomic: results and states published")
	if first_result >= 0 and first_result + 4 < fake.calls.size():
		for i in range(first_result, first_result + 4):
			_assert(str(fake.calls[i][0]) == "RESULT", "Atomic: the 4 results go out back to back")
		_assert(str(fake.calls[first_result + 4][0]) in ["DDATA", "DBIRTH"], "Atomic: the CHE states follow the results")
	_free_simulator(simulator)


func _restart_from(bytes: PackedByteArray, wait_seed: int, tt_lat: float) -> HeadlessSimulator:
	var restarted = _new_simulator(wait_seed, tt_lat)
	var file = FileAccess.open("user://simulation_runtime_state.json", FileAccess.WRITE)
	file.store_buffer(bytes)
	file.close()
	restarted._default_speed_mps = 0.1
	restarted.configure_tt_no_show_timeout("30")
	restarted._load_runtime_state()
	restarted._restore_runtime_state()
	return restarted


## S4, crash before the write: restoring the pre-skip checkpoint and running
## the due tick re-runs the skip with the same Result/Ids, SkipId, order and
## Sim/TimeMs (deterministic ids, no RNG).
func _test_skip_restart_before_checkpoint_replays_identically():
	var s = _skip_setup("W1")
	var simulator = s.sim
	_run_until(simulator, func(): return int(simulator._clock.now_ms) >= int(s.due) - 100, 2000)
	simulator._save_runtime_state()
	var before = FileAccess.get_file_as_bytes("user://simulation_runtime_state.json")
	_tick(simulator, 1)
	var original = _skip_digest(simulator)
	_assert(original.size() == 4, "Restart before: the skip ran in the due tick")
	_free_simulator(simulator)
	var restarted = _restart_from(before, 13, QC_LAT - 0.0036)
	_assert(int(restarted._clock.now_ms) == int(s.due) - 100, "Restart before: the clock is restored to the pre-skip tick")
	_tick(restarted, 1)
	_assert(_skip_digest(restarted) == original, "Restart before: identical skip after the restart")
	_free_simulator(restarted)


## S4, crash after the write: the post-skip checkpoint holds the 4 results as
## pending; they are resent in EventSeq order with unchanged ids, and the
## skip does not run again.
func _test_skip_restart_after_checkpoint_does_not_rerun():
	var s = _skip_setup("W1")
	var simulator = s.sim
	_assert(_run_to_skip(s), "Restart after: the skip fires")
	var after = FileAccess.get_file_as_bytes("user://simulation_runtime_state.json")
	var original = _skip_digest(simulator)
	_free_simulator(simulator)
	var restarted = _restart_from(after, 13, QC_LAT - 0.0036)
	var pending = restarted._result_outbox.filter(func(item): return not bool(item.acked) and str(item.metrics).contains("Command/Result/Synthetic"))
	_assert(pending.size() == 4 and pending.all(func(item): return int(item.packet_id) == 0), "Restart after: 4 skip results pending with packet id 0 (%s)" % pending.size())
	restarted._flush_result_outbox()
	_assert(_skip_digest(restarted) == original, "Restart after: resent in order with the same ids")
	restarted._default_speed_mps = 4.0
	_tick(restarted, 7000)
	_assert(_skip_digest(restarted) == original and restarted._skips_applied == 0, "Restart after: no second skip")
	_free_simulator(restarted)


## No time-out, no skip: normal runs carry no skip metric, a normal arrival
## still emits waiting_for_handoff (E7 is for synthetic arrivals only), and
## nothing is counted as a skip (traces stay identical).
func _test_skip_none_without_timeout():
	var simulator = _new_chain_simulator(2024, QC_LAT - 0.0036)
	_run_chain(simulator, true)
	var results = _results(simulator)
	_assert(simulator._active_commands.is_empty() and simulator._skips_applied == 0, "No time-out: the chain finishes with no skip")
	_assert(not results.any(func(item): return _has_skip_metric(item.m)), "No time-out: no Synthetic or Skip* metric on any result")
	var tt_events = _events_of(results, "TT01")
	var arrived = tt_events.find("arrived_at_source")
	_assert(arrived >= 0 and arrived + 1 < tt_events.size() and tt_events[arrived + 1] == "waiting_for_handoff", "A normal arrival still emits waiting_for_handoff (%s)" % [tt_events])
	_free_simulator(simulator)
	simulator = _new_simulator(1, QC_LAT - 0.0036)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	_send(simulator, TT_ID, _command(TT_ID, _tt_metrics()))
	_run_steps(simulator, 3000)
	_assert(not _results(simulator).any(func(item): return _has_skip_metric(item.m)) and simulator._skips_applied == 0, "No time-out: H1 trace carries no skip metric")
	_free_simulator(simulator)


## OT-1 / E12 (documents today; GD-1 does not change _handle_cancel): after a
## W1 skip a cancel of the finished QC leg is no_active_command, and a cancel
## of the TT leg clears the box in Godot.
func _test_skip_cancel_after_skip():
	var s = _skip_setup("W1")
	var simulator = s.sim
	_assert(_run_to_skip(s), "Cancel after skip: the skip fires")
	_send(simulator, QC_ID, _cancel(QC_ID, str(s.qc)))
	_assert(str(_last_result(simulator).get("Command/Result/Reason", "")) == "no_active_command", "Cancel after skip: the finished QC has no active command")
	_send(simulator, TT_ID, _cancel(TT_ID, str(s.tt)))
	var cancelled = _find(_results(simulator), "TT01", "cancelled")
	_assert(not cancelled.is_empty() and int(cancelled.get("Carrying/ContainerVisitId", -1)) == 0, "Cancel after skip: the TT cancel clears the box (OT-1, today)")
	_assert(not cancelled.has("Command/Result/Synthetic"), "Cancel after skip: the cancel is not synthetic")
	_free_simulator(simulator)


# --- D-056 / GD-2: stall skip, five phases (tcl-002.5) ------------------------
# Design: D-056 v0.3 §2.2 (phases), §2.4 (one checkpoint, E8 detail), §2.5
# (fallback keeps today's `failed`), §2.6 (StuckSinceMs = last progress), §3.2
# (SkipId, SkipWait STALL informational, E6). GD-1 prep §2.3 (GD N4).

const GOLDEN_SESSION_ID := "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
const GOLDEN_STALL_HANDOFF_ID := "ff1be656-c6ee-5cb2-890e-f421e99a7e8d"
const GOLDEN_DROP_HANDOFF_ID := "bb0b0b0b-0000-4000-8000-0000000000b2"
## uuid5(SESSION_ID, HANDOFF_ID + ":tt_drive_to_destination"), Python uuid.uuid5:
## the loaded drive before the H2 assign still carries H1 (§3.2).
const SKIP_ID_H1_TT_DRIVE_TO_DESTINATION := "d52f9043-d29e-527d-96a2-9013ff074230"
const STALL_STEPS := ["tt_drive_to_source", "qc_cycle", "rtg_positioning", "tt_drive_to_destination", "rtg_drop"]


## Builds a stall in one of the five phases with the counterpart (if any) in
## the open wait that the skip ends. LegStallTimeoutS is 60 s; every no-show
## stays at its 300 s default, so only the stall clock can be due. Options:
## switch_off (D-053 off), alone (no counterpart command: the next wait opens
## instead), golden (contract golden session/HandoffId, qc_cycle and rtg_drop),
## reversed (reverse CHE iteration order), seed.
func _stall_setup(step: String, opts := {}) -> Dictionary:
	var off = bool(opts.get("switch_off", false))
	var alone = bool(opts.get("alone", false))
	var simulator: HeadlessSimulator
	var s := {"step": step, "stall_s": 60, "session": SESSION_ID, "label": "STALL %s%s%s" % [step, " alone" if alone else "", " switch off" if off else ""]}
	if step == "tt_drive_to_source":
		simulator = _new_simulator(int(opts.get("seed", 13)), QC_LAT - 0.0036)
	elif step == "qc_cycle":
		simulator = _new_simulator(int(opts.get("seed", 13)), QC_LAT)
	else:
		simulator = _new_chain_simulator(int(opts.get("seed", 42)), QC_LAT)
	s["sim"] = simulator
	_assert(simulator.configure_leg_stall_timeout("60"), "%s: 60 s stall clock" % s.label)
	if off:
		_assert(simulator.configure_no_show_timeout_enabled("false"), "%s: switch off" % s.label)
	var qc = _command(QC_ID, _qc_metrics())
	var tt = _command(TT_ID, _tt_metrics())
	var assign = _command(TT_ID, _assign_metrics())
	var rtg = _command(RTG_ID, _rtg_skip_metrics())
	s.merge({"qc": str(qc["Command/Id"]), "tt": str(tt["Command/Id"]), "assign": str(assign["Command/Id"]), "rtg": str(rtg["Command/Id"])})
	if step == "tt_drive_to_source":
		# W1 open: the QC waits for a TT that crawls (0.1 m/s) to the QC lane.
		simulator._default_speed_mps = 0.1
		if not alone:
			_send(simulator, QC_ID, qc)
			_assert(_run_until(simulator, func(): return _work_state(simulator, QC_ID) == "waiting_for_tt", 200), "%s setup: QC in W1" % s.label)
		_send(simulator, TT_ID, tt)
		s.merge({"stuck": TT_ID, "device": "TT01", "handoff": HANDOFF_ID, "skip_id": SKIP_ID_H1_TT_DRIVE_TO_SOURCE, "skipped_command": s.tt})
		s["expected"] = [["TT01", "arrived_at_source", s.tt]] if alone else [
			["TT01", "arrived_at_source", s.tt],
			["QC01", "handoff_completed", s.qc],
			["QC01", "completed", s.qc],
			["TT01", "handoff_completed", s.tt],
		]
	elif step == "qc_cycle":
		# W2 open: the TT waits at the QC lane; the QC cycle (700 s) outlasts the clock.
		if not alone:
			_send(simulator, TT_ID, tt)
			_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_source_waiting", 50), "%s setup: TT in W2" % s.label)
			_tick(simulator, 1)
		_send(simulator, QC_ID, qc)
		_extend_qc_phase(simulator, "clear_up", 700000)
		s.merge({"stuck": QC_ID, "device": "QC01", "handoff": HANDOFF_ID, "skip_id": SKIP_ID_H1_QC_CYCLE, "skipped_command": s.qc})
		s["expected"] = [["QC01", "waiting_for_handoff", s.qc]] if alone else [
			["QC01", "handoff_completed", s.qc],
			["QC01", "completed", s.qc],
			["TT01", "handoff_completed", s.tt],
		]
	elif step == "rtg_positioning":
		# W3 open: the TT waits at the block lane with H2; RTG positioning is 900 s.
		simulator._rtg_positioning_s = 900
		if not alone:
			_send(simulator, QC_ID, qc)
			_send(simulator, TT_ID, tt)
			_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "%s setup: H1 completes" % s.label)
			_send(simulator, TT_ID, assign)
			_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 2000), "%s setup: TT in W3" % s.label)
			_tick(simulator, 1)
		_send(simulator, RTG_ID, rtg)
		simulator._active_commands[RTG_ID]["gantry_end_ms"] = simulator._clock.now_ms + 900000
		simulator._active_commands[RTG_ID]["positioned_at_ms"] = simulator._clock.now_ms + 900000
		_assert(_work_state(simulator, RTG_ID) == "gantry_to_bay", "%s setup: RTG positioning" % s.label)
		s.merge({"stuck": RTG_ID, "device": "RTG01", "handoff": HANDOFF_ID_2, "skip_id": SKIP_ID_H2_RTG_POSITIONING, "skipped_command": s.rtg})
		s["expected"] = [["RTG01", "waiting_for_handoff", s.rtg]] if alone else [
			["TT01", "handoff_completed", s.assign],
			["TT01", "completed", s.tt],
			["RTG01", "handoff_completed", s.rtg],
		]
	elif step == "tt_drive_to_destination":
		# W4 open: H2 assigned mid-drive, the RTG waits at the bay, the loaded TT crawls.
		_send(simulator, QC_ID, qc)
		_send(simulator, TT_ID, tt)
		_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "%s setup: H1 completes" % s.label)
		simulator._default_speed_mps = 0.1
		# D-152: let the QC finish its final clear before freezing everything.
		_assert(_run_until(simulator, func(): return not simulator._active_commands.has(QC_ID), 2000), "%s setup: QC completed its final clear" % s.label)
		_send(simulator, TT_ID, assign)
		if not alone:
			_send(simulator, RTG_ID, rtg)
			_assert(_run_until(simulator, func(): return _work_state(simulator, RTG_ID) == "waiting_for_tt", 200), "%s setup: RTG in W4" % s.label)
		s.merge({"stuck": TT_ID, "device": "TT01", "handoff": HANDOFF_ID_2, "skip_id": SKIP_ID_H2_TT_DRIVE_TO_DESTINATION, "skipped_command": s.tt})
		s["expected"] = [["TT01", "arrived_at_destination", s.tt]] if alone else [
			["TT01", "arrived_at_destination", s.tt],
			["TT01", "handoff_completed", s.assign],
			["TT01", "completed", s.tt],
			["RTG01", "handoff_completed", s.rtg],
		]
	else:
		# Post-pick cycle: extend RTG hold to 700 s, longer than the stall clock.
		_send(simulator, QC_ID, qc)
		_send(simulator, TT_ID, tt)
		_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "%s setup: H1 completes" % s.label)
		_send(simulator, TT_ID, assign)
		_send(simulator, RTG_ID, rtg)
		_assert(_run_until(simulator, func(): return _work_state(simulator, RTG_ID) == "holding", 2000), "%s setup: RTG picked and holds" % s.label)
		simulator._active_commands[RTG_ID]["wait_until_ms"] = simulator._clock.now_ms + 700000
		s.merge({"stuck": RTG_ID, "device": "RTG01", "handoff": HANDOFF_ID_2, "skip_id": SKIP_ID_H2_RTG_DROP, "skipped_command": s.rtg})
		s["expected"] = [["RTG01", "container_dropped", s.rtg], ["RTG01", "completed", s.rtg]]
	if bool(opts.get("golden", false)):
		# Contract golden vectors (CT-1): same formula end to end in the simulator.
		simulator._session_id = GOLDEN_SESSION_ID
		var golden_handoff = GOLDEN_STALL_HANDOFF_ID if step == "qc_cycle" else GOLDEN_DROP_HANDOFF_ID
		for che_id in simulator._active_commands:
			if str(simulator._active_commands[che_id].get("handoff_id", "")) == str(s.handoff):
				simulator._active_commands[che_id]["handoff_id"] = golden_handoff
		s["session"] = GOLDEN_SESSION_ID
		s["handoff"] = golden_handoff
		s["skip_id"] = "fa62e469-c3ef-5cca-94b4-eaf211759916" if step == "qc_cycle" else "f0a77b46-6cb0-5196-96d2-009a65380131"
		s.label += " golden"
	if bool(opts.get("reversed", false)):
		_reverse_iteration_order(simulator)
	return s


## Runs to the tick before the stall is due (the leg's clock one step short).
func _stall_run_to_due(s: Dictionary) -> bool:
	var simulator = s.sim
	var stall_ms = int(s.stall_s) * 1000
	var stuck = int(s.stuck)
	return _run_until(simulator, func(): return int(simulator._active_commands.get(stuck, {}).get("stall_running_ms", 0)) >= stall_ms - 100, 8000)


## Fires the stall tick with the checkpoint probe on and checks §2.4 (GD S4):
## no write holds part of the batch, the first write with results holds the
## final EventSeq, no RESULT reaches the broker before it, the results go out
## back to back, then the deferred CHE states (results before DDATA, E3).
func _stall_fire(s: Dictionary) -> bool:
	var simulator = s.sim
	var label = str(s.label)
	if not _stall_run_to_due(s):
		_assert(false, "%s: the stall clock reaches the tick before LegStallTimeoutS" % label)
		return false
	var stuck_command: Dictionary = simulator._active_commands[int(s.stuck)]
	s["stuck_since"] = int(stuck_command.stall_progress_at_ms)
	var fake = simulator._mqtt._manager
	var outbox_before = simulator._result_outbox.size()
	var seq_before = simulator._event_seq
	var calls_before = fake.calls.size()
	var n = (s.expected as Array).size()
	var writes: Array = []
	simulator._checkpoint_probe = func(size, seq): writes.append([size, seq, fake.calls.size()])
	_tick(simulator, 1)
	simulator._checkpoint_probe = Callable()
	s["due"] = int(simulator._clock.now_ms)
	var first_with_results: Array = []
	for write in writes:
		_assert(int(write[0]) == outbox_before or int(write[0]) == outbox_before + n, "%s atomic: no write holds part of the batch (%s)" % [label, write])
		if first_with_results.is_empty() and int(write[0]) > outbox_before:
			first_with_results = write
	_assert(not first_with_results.is_empty() and int(first_with_results[1]) == seq_before + n, "%s atomic: one checkpoint holds every result and the final EventSeq (%s)" % [label, first_with_results])
	if not first_with_results.is_empty():
		var early = fake.calls.slice(calls_before, int(first_with_results[2])).filter(func(call): return str(call[0]) == "RESULT")
		_assert(early.is_empty(), "%s atomic: no RESULT went out before the checkpoint" % label)
	var first_result := -1
	for i in range(calls_before, fake.calls.size()):
		if str(fake.calls[i][0]) == "RESULT":
			first_result = i
			break
	_assert(first_result >= 0 and first_result + n < fake.calls.size(), "%s atomic: results and CHE states published" % label)
	if first_result >= 0 and first_result + n < fake.calls.size():
		for i in range(first_result, first_result + n):
			_assert(str(fake.calls[i][0]) == "RESULT", "%s atomic: the %s results go out back to back" % [label, n])
		_assert(str(fake.calls[first_result + n][0]) in ["DDATA", "DBIRTH"], "%s atomic: the CHE states follow the results" % label)
	return true


## The common oracle of a stall skip (v0.3 §2.2, §2.4, §2.6, §3.2, N10): the
## expected results in order on the expected command ids, every one Synthetic
## with all eight skip metrics (pinned types), SkipWait STALL, the E8 stall
## detail, SkipId = uuid5(Session/Id, HandoffId:SkippedStep), the stuck leg's
## id, StuckSinceMs = its last progress = due - LegStallTimeoutS, one tick,
## consecutive EventSeq; no `failed`, no handoff_timed_out, no skip metric on
## any other result, no waiting_for_handoff after a synthetic arrival (E7).
func _assert_stall_skip(s: Dictionary):
	var simulator = s.sim
	var label = str(s.label)
	var results = _results(simulator)
	var skip = _synthetic(results)
	var got: Array = []
	for item in skip:
		got.append([item.device, str(item.m["Command/Result/Event"]), str(item.m["Command/Result/CommandId"])])
	_assert(got == s.expected, "%s: results and command ids %s (got %s)" % [label, s.expected, got])
	var detail = "no progress on %s within %s s" % [s.device, s.stall_s]
	var stall_ms = int(s.stall_s) * 1000
	_assert(int(s.stuck_since) == int(s.due) - stall_ms, "%s: the stall fires LegStallTimeoutS after the last progress (%s, %s)" % [label, s.stuck_since, s.due])
	_assert(int(s.stuck_since) == _last_result_ms(results, str(s.device), int(s.due)), "%s: StuckSinceMs is the stuck CHE's last progress result (§2.6)" % label)
	var skip_id = HeadlessSimulator.skip_id_for(str(s.session), str(s.handoff), str(s.step))
	_assert(skip_id == str(s.skip_id), "%s: pinned SkipId %s = uuid5(Session/Id, HandoffId:%s) (got %s)" % [label, s.skip_id, s.step, skip_id])
	var seqs: Array = []
	for item in skip:
		var m: Dictionary = item.m
		var event = str(m["Command/Result/Event"])
		_assert(m["Command/Result/Synthetic"] == true, "%s: Synthetic=true on %s" % [label, event])
		_assert(str(m.get("Command/Result/SkipReason", "")) == "SIMULATOR_FAILURE", "%s: SkipReason on %s" % [label, event])
		_assert(str(m.get("Command/Result/SkipDetail", "")) == detail, "%s: SkipDetail E8 '%s' (got '%s')" % [label, detail, m.get("Command/Result/SkipDetail", "")])
		_assert(str(m.get("Command/Result/SkipWait", "")) == "STALL", "%s: SkipWait STALL (got %s)" % [label, m.get("Command/Result/SkipWait", "")])
		_assert(str(m.get("Command/Result/SkippedStep", "")) == str(s.step), "%s: SkippedStep %s" % [label, s.step])
		_assert(str(m.get("Command/Result/SkipId", "")) == str(s.skip_id), "%s: SkipId %s on %s (got %s)" % [label, s.skip_id, event, m.get("Command/Result/SkipId", "")])
		_assert(str(m.get("Command/Result/SkippedCommandId", "")) == str(s.skipped_command), "%s: SkippedCommandId is the stuck leg id" % label)
		_assert(int(m.get("Command/Result/StuckSinceMs", -1)) == int(s.stuck_since), "%s: StuckSinceMs %s (got %s)" % [label, s.stuck_since, m.get("Command/Result/StuckSinceMs", -1)])
		_assert(str(m.get("Command/Result/HandoffId", "")) == str(s.handoff), "%s: HandoffId on %s" % [label, event])
		_assert(int(m["Sim/TimeMs"]) == int(s.due) and int(m["Event/TimeMs"]) == int(skip[0].m["Event/TimeMs"]), "%s: one tick, one Event/TimeMs" % label)
		_assert(str(m["Command/Result/Id"]) == SimRandom.result_id(str(s.session), int(m["Sim/EventSeq"])), "%s: Result/Id = uuid5(session:seq)" % label)
		seqs.append(int(m["Sim/EventSeq"]))
	for i in range(1, seqs.size()):
		_assert(seqs[i] == seqs[i - 1] + 1, "%s: consecutive EventSeq %s" % [label, seqs])
	for raw in _raw_synthetic(simulator):
		var types := {}
		for metric in raw:
			types[str(metric.name)] = str(metric.type)
		for name in SKIP_METRIC_TYPES:
			_assert(types.get(name, "") == SKIP_METRIC_TYPES[name], "%s: %s is %s (N10)" % [label, name, SKIP_METRIC_TYPES[name]])
	var handoffs = skip.filter(func(item): return str(item.m["Command/Result/Event"]) == "handoff_completed")
	if handoffs.size() == 2:
		_assert(str(handoffs[0].m["Command/Result/HandoffRole"]) == "giver" and str(handoffs[1].m["Command/Result/HandoffRole"]) == "receiver", "%s: giver first" % label)
	var synthetic_arrival = skip.any(func(item): return str(item.m["Command/Result/Event"]).begins_with("arrived_at_"))
	for item in results:
		var event = str(item.m["Command/Result/Event"])
		_assert(event != "failed" and event != "handoff_timed_out", "%s: no failed or handoff_timed_out (%s %s)" % [label, item.device, event])
		if not item.m.has("Command/Result/Synthetic"):
			_assert(not _has_skip_metric(item.m), "%s: no skip metric on a normal result (%s %s)" % [label, item.device, event])
		if synthetic_arrival and int(item.m["Sim/TimeMs"]) == int(s.due) and item.device == "TT01":
			_assert(event != "waiting_for_handoff", "%s: no waiting_for_handoff after the synthetic arrival (E7)" % label)
	_assert(simulator._skips_applied == 1, "%s: one skip applied (%s)" % [label, simulator._skips_applied])


## The box is on exactly `holder` (or on no CHE when holder is 0).
func _assert_box_on(s: Dictionary, holder: int):
	var simulator = s.sim
	var holders: Array = []
	for che_id in simulator._active_commands:
		if int(simulator._active_commands[che_id].get("load_container_visit_id", 0)) == 101:
			holders.append(int(che_id))
	_assert(holders == ([holder] if holder > 0 else []), "%s: box on %s only, not cleared (%s)" % [s.label, holder, holders])


func _assert_idle_done(s: Dictionary, che_id: int):
	var simulator = s.sim
	_assert(not simulator._active_commands.has(che_id), "%s: CHE %s leg done" % [s.label, che_id])
	_assert(bool(simulator._ches[che_id].is_available) and not bool(simulator._ches[che_id].is_dispatched), "%s: CHE %s idle, in service" % [s.label, che_id])


## Phase 1 (§2.2 row 1): TT empty drive, a QC already in W1. The TT snaps to
## the QC lane (arrived_at_source, no waiting_for_handoff) and the QC hands
## over in the same tick: the TT holds the box on its way to the block.
func _test_stall_skip_tt_drive_to_source():
	var s = _stall_setup("tt_drive_to_source")
	if _stall_fire(s):
		_assert_stall_skip(s)
		var simulator = s.sim
		_assert(_tt_phase(simulator) == "driving_to_destination" and is_equal_approx(float(simulator._ches[TT_ID].latitude), QC_LAT), "%s: TT at the QC lane, now on its way to the block" % s.label)
		_assert(bool(simulator._active_commands[TT_ID].picked_up) and bool(simulator._ches[TT_ID].is_dispatched), "%s: TT on its live leg" % s.label)
		_assert_box_on(s, TT_ID)
		_assert_idle_done(s, QC_ID)
		_assert(int(simulator._active_commands[TT_ID].stall_running_ms) == 0, "%s: the TT clock restarts after the skip" % s.label)
	_free_simulator(s.sim)


## Phase 2 (§2.2 row 3): QC discharge cycle, a TT already in W2. The cycle
## ends and the normal hand-off runs; golden session/HandoffId give the CT-1
## golden stall SkipId end to end.
func _test_stall_skip_qc_cycle():
	for golden in [false, true]:
		var s = _stall_setup("qc_cycle", {"golden": golden})
		if _stall_fire(s):
			_assert_stall_skip(s)
			var simulator = s.sim
			_assert(int(s.due) - int(s.stuck_since) == 60000 and int(s.due) < int(s.stuck_since) + 700000, "%s: skipped before the 700 s cycle ends" % s.label)
			_assert(_tt_phase(simulator) == "driving_to_destination", "%s: TT on its way to the block with the box" % s.label)
			_assert_box_on(s, TT_ID)
			_assert_idle_done(s, QC_ID)
		_free_simulator(s.sim)


## Phase 3 (§2.2 row 4): RTG positioning, a TT already in W3 at the block
## lane. Positioning ends and the RTG picks in the same tick (TT giver on the
## assign id, TT completed on the leg id, RTG receiver); the RTG then drops
## into the planned slot with normal results.
func _test_stall_skip_rtg_positioning():
	var s = _stall_setup("rtg_positioning")
	if _stall_fire(s):
		_assert_stall_skip(s)
		var simulator = s.sim
		_assert(_work_state(simulator, RTG_ID) == "holding" and int(simulator._active_commands[RTG_ID].ready_to_pick_at_ms) == int(s.due), "%s: positioning ended at the skip, RTG holds the box" % s.label)
		_assert_box_on(s, RTG_ID)
		_assert_idle_done(s, TT_ID)
		_run_until(simulator, func(): return simulator._active_commands.is_empty(), 2000)
		var drop = _find(_results(simulator), "RTG01", "container_dropped")
		_assert(int(drop.get("Command/Result/PositionId", 0)) == SKIP_SLOT_ID and not drop.has("Command/Result/Synthetic"), "%s: normal drop into the planned slot" % s.label)
		_assert(simulator._skips_applied == 1 and _synthetic(_results(simulator)).size() == 3, "%s: no second skip" % s.label)
	_free_simulator(s.sim)
	# No TT at the lane yet: positioning ends and W4 opens at ready-to-pick
	# (fresh clock); with no TT command at all that wait later takes today's
	# §2.5 path (handoff_timed_out, not Synthetic) at the TT no-show time-out.
	s = _stall_setup("rtg_positioning", {"alone": true})
	if _stall_fire(s):
		_assert_stall_skip(s)
		var simulator = s.sim
		var rtg: Dictionary = simulator._active_commands[RTG_ID]
		_assert(str(rtg.work_state) == "waiting_for_tt" and int(rtg.ready_to_pick_at_ms) == int(s.due) and int(rtg.waiting_since_ms) == int(s.due), "%s: W4 opens at the skip tick" % s.label)
		_run_until(simulator, func(): return not _timeout_results(_results(simulator)).is_empty(), 4000)
		var report = _timeout_results(_results(simulator))
		_assert(report.size() == 1 and int(report[0].m["Sim/TimeMs"]) == int(s.due) + 300000 and not report[0].m.has("Command/Result/Synthetic"), "%s: the new W4 has its own 300 s clock, §2.5 fallback" % s.label)
	_free_simulator(s.sim)


## Phase 4 (§2.2 row 2): TT loaded drive with H2 assigned mid-drive. Without
## an RTG at the bay the TT snaps to the block lane (arrived_at_destination,
## no waiting_for_handoff) and W3 opens with a fresh clock, ending in today's
## §2.5 report when no RTG command exists. With the RTG in W4: see
## _test_stall_closes_pending_handoff (pairs in the same tick).
func _test_stall_skip_tt_drive_to_destination():
	var s = _stall_setup("tt_drive_to_destination")
	if _stall_fire(s):
		_assert_stall_skip(s)
		_assert_box_on(s, RTG_ID)
		_assert_idle_done(s, TT_ID)
		_assert(is_equal_approx(float(s.sim._ches[TT_ID].latitude), BLOCK_LAT), "%s: TT snapped to the block lane" % s.label)
	_free_simulator(s.sim)
	s = _stall_setup("tt_drive_to_destination", {"alone": true})
	if _stall_fire(s):
		_assert_stall_skip(s)
		var simulator = s.sim
		var tt: Dictionary = simulator._active_commands[TT_ID]
		_assert(str(tt.tt_phase) == "at_destination_waiting" and int(tt.handoff_wait_since_ms) == int(s.due), "%s: W3 opens at the skip tick" % s.label)
		_assert(is_equal_approx(float(simulator._ches[TT_ID].latitude), BLOCK_LAT), "%s: TT at the block lane" % s.label)
		_assert_box_on(s, TT_ID)
		_run_until(simulator, func(): return not _timeout_results(_results(simulator)).is_empty(), 4000)
		var report = _timeout_results(_results(simulator))
		_assert(report.size() == 1 and int(report[0].m["Sim/TimeMs"]) == int(s.due) + 300000, "%s: the new W3 has its own 300 s clock" % s.label)
		_assert(report.size() == 1 and str(report[0].m["Command/Result/CommandId"]) == str(s.assign) and not report[0].m.has("Command/Result/Synthetic"), "%s: §2.5 fallback report on the assign id" % s.label)
	_free_simulator(s.sim)


## Phase 5 (§2.2 row 5): RTG post-pick cycle and set-down. The RTG drops into
## the planned slot now (container_dropped, completed) and is in service.
## Golden session/HandoffId give the CT-1 golden drop SkipId end to end.
func _test_stall_skip_rtg_drop():
	for golden in [false, true]:
		var s = _stall_setup("rtg_drop", {"golden": golden})
		if _stall_fire(s):
			_assert_stall_skip(s)
			var simulator = s.sim
			var drop = _find(_results(simulator), "RTG01", "container_dropped")
			_assert(int(drop.get("Command/Result/PositionId", 0)) == SKIP_SLOT_ID and str(drop.get("Command/Result/PositionCode", "")) == SKIP_SLOT_CODE, "%s: dropped into the planned slot" % s.label)
			_assert(str(drop.get("Work/State", "")) == "depositing_to_stack", "%s: the drop reports depositing_to_stack" % s.label)
			_assert_idle_done(s, RTG_ID)
			_assert(simulator._active_commands.is_empty(), "%s: every leg finished" % s.label)
		_free_simulator(s.sim)


## GD N4 (GD-1 prep §2.3): a stall skip that moves the counterpart publishes on
## its live leg, which restarts its clock, and marks the HandoffId, so the
## counterpart cannot also fire in this pass or one tick later, in either
## switch state. Then the guard proper: a counterpart that names another CHE
## (either direction) or a hand-off already closed makes the stall skip not
## applicable, and today's §2.5 `failed` stays.
func _test_stall_skip_counterpart_guard_gd_n4():
	for off in [false, true]:
		var s = _stall_setup("tt_drive_to_destination", {"switch_off": off})
		var simulator = s.sim
		var stall_ms = int(s.stall_s) * 1000
		if not _stall_run_to_due(s):
			_assert(false, "%s N4: reaches the due tick" % s.label)
			_free_simulator(simulator)
			continue
		# The RTG's own clock one step from due (switch off it is counted in its
		# open W4; switch on it is paused there), so only the reset keeps it quiet.
		simulator._active_commands[RTG_ID]["stall_running_ms"] = stall_ms - 200 if off else stall_ms * 3
		s["stuck_since"] = int(simulator._active_commands[TT_ID].stall_progress_at_ms)
		_tick(simulator, 1)
		s["due"] = int(simulator._clock.now_ms)
		_assert_stall_skip(s)
		var rtg: Dictionary = simulator._active_commands.get(RTG_ID, {})
		_assert(int(rtg.get("stall_running_ms", -1)) == 0 and int(rtg.get("stall_progress_at_ms", -1)) == int(s.due), "%s N4: the skip results restarted the counterpart's clock" % s.label)
		_tick(simulator, 2)
		_assert(_synthetic(_results(simulator)).size() == 4 and simulator._skips_applied == 1, "%s N4: the counterpart does not fire in the same pass or the next tick" % s.label)
		_run_until(simulator, func(): return simulator._active_commands.is_empty(), 2000)
		var events = _events_of(_results(simulator), "RTG01")
		_assert(not events.has("failed") and events.has("container_dropped") and simulator._skips_applied == 1, "%s N4: the RTG finishes normally (%s)" % [s.label, events])
		_free_simulator(simulator)
	# Counterpart named wrong, either side, at H1 (QC in W1) and H2 (RTG in W4).
	for step in ["tt_drive_to_source", "tt_drive_to_destination"]:
		for side in ["counterpart", "stuck"]:
			var s = _stall_setup(step)
			var simulator = s.sim
			var other = QC_ID if step == "tt_drive_to_source" else RTG_ID
			simulator._active_commands[other if side == "counterpart" else TT_ID]["counterpart_che_id"] = 999
			s.label = "%s, %s names 999" % [s.label, side]
			_stall_run_to_due(s)
			_tick(simulator, 1)
			_assert_stall_fallback(s, int(simulator._clock.now_ms))
			_assert(simulator._active_commands.has(other) and _command_closed(simulator, other), "%s: the counterpart is left alone, its hand-off closed (one outcome per HandoffId)" % s.label)
			_free_simulator(simulator)
	# Hand-off already closed by a §2.5 W1 report (QC names 999, 30 s TT no-show):
	# the TT's later empty-drive stall is not skipped.
	var c = _stall_setup("tt_drive_to_source")
	var sim_c = c.sim
	sim_c._active_commands[QC_ID]["counterpart_che_id"] = 999
	sim_c._active_commands[QC_ID]["tt_no_show_timeout_ms"] = 30000
	c.label += ", hand-off closed"
	_assert(_run_until(sim_c, func(): return not _timeout_results(_results(sim_c)).is_empty(), 600), "%s: W1 fallback report first" % c.label)
	_assert(_command_closed(sim_c, TT_ID), "%s: H1 closed on the TT" % c.label)
	_stall_run_to_due(c)
	_tick(sim_c, 1)
	_assert_stall_fallback(c, int(sim_c._clock.now_ms))
	_free_simulator(sim_c)


## D-056 §2 / GD-2: at most one skip per HandoffId per tick. Both legs of H2
## stall in the same tick: the TT in its loaded drive (tt_drive_to_destination)
## and the RTG still positioning (rtg_positioning). The TT goes first (sorted
## CHE id) and its skip marks the HandoffId (`skipped`), so in that tick the RTG
## is neither skipped nor failed. Its clock is still over the limit, so one tick
## later it gets its own skip: a different SkippedStep, hence a different SkipId
## (uuid5(Session/Id, HandoffId:SkippedStep)); never a second skip of the same
## step and never `failed`.
func _test_stall_skip_two_legs_same_handoff_one_tick():
	for reversed in [false, true]:
		var label = "Two stalls, one HandoffId%s" % (", reversed CHE order" if reversed else "")
		var simulator = _new_chain_simulator(42, QC_LAT)
		_assert(simulator.configure_leg_stall_timeout("60"), "%s: 60 s stall clock" % label)
		var qc = _command(QC_ID, _qc_metrics())
		var tt = _command(TT_ID, _tt_metrics())
		var assign = _command(TT_ID, _assign_metrics())
		var rtg = _command(RTG_ID, _rtg_skip_metrics())
		_send(simulator, QC_ID, qc)
		_send(simulator, TT_ID, tt)
		_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "%s setup: H1 completes" % label)
		simulator._default_speed_mps = 0.1
		simulator._rtg_positioning_s = 900
		_send(simulator, TT_ID, assign)
		_send(simulator, RTG_ID, rtg)
		simulator._active_commands[RTG_ID]["gantry_end_ms"] = simulator._clock.now_ms + 900000
		simulator._active_commands[RTG_ID]["positioned_at_ms"] = simulator._clock.now_ms + 900000
		_assert(_work_state(simulator, RTG_ID) == "gantry_to_bay" and _tt_phase(simulator) == "driving_to_destination", "%s setup: RTG positioning, TT driving" % label)
		if reversed:
			_reverse_iteration_order(simulator)
		var stall_ms = 60000
		_assert(_run_until(simulator, func(): return int(simulator._active_commands.get(TT_ID, {}).get("stall_running_ms", 0)) >= stall_ms - 100, 8000), "%s: the TT clock reaches the tick before the limit" % label)
		# Put the RTG's clock on the same tick (its progress result came earlier).
		simulator._active_commands[RTG_ID]["stall_running_ms"] = int(simulator._active_commands[TT_ID].stall_running_ms)
		var skip_tt = HeadlessSimulator.skip_id_for(SESSION_ID, HANDOFF_ID_2, "tt_drive_to_destination")
		var skip_rtg = HeadlessSimulator.skip_id_for(SESSION_ID, HANDOFF_ID_2, "rtg_positioning")
		_assert(skip_tt != skip_rtg, "%s: the two steps have distinct SkipIds" % label)
		_assert(skip_tt == SKIP_ID_H2_TT_DRIVE_TO_DESTINATION and skip_rtg == SKIP_ID_H2_RTG_POSITIONING, "%s: SkipIds are the uuid5 pins" % label)
		var skips_before = simulator._skips_applied
		var results_before = _results(simulator).size()
		_tick(simulator, 1)
		var due = int(simulator._clock.now_ms)
		# Tick 1: exactly one skip (the TT's), the RTG untouched.
		var first = _results(simulator).slice(results_before)
		var first_syn = _synthetic(first)
		_assert(simulator._skips_applied == skips_before + 1, "%s: one skip in the tick (%s)" % [label, simulator._skips_applied - skips_before])
		_assert(not first_syn.is_empty() and first_syn.all(func(item): return str(item.m["Command/Result/SkipId"]) == skip_tt and str(item.m["Command/Result/SkippedStep"]) == "tt_drive_to_destination" and str(item.m["Command/Result/SkipWait"]) == "STALL"), "%s: every skip result of the tick is the TT's tt_drive_to_destination skip (%s)" % [label, first_syn.size()])
		_assert(first.filter(func(item): return item.m.has("Command/Result/SkipId") and str(item.m["Command/Result/SkipId"]) == skip_rtg).is_empty(), "%s: no RTG skip result in the same tick" % label)
		_assert(first.filter(func(item): return str(item.m["Command/Result/Event"]) == "failed").is_empty(), "%s: nothing failed in the tick" % label)
		_assert(simulator._active_commands.has(RTG_ID) and _work_state(simulator, RTG_ID) == "gantry_to_bay" and not _command_closed(simulator, RTG_ID), "%s: the RTG is left alone: still positioning, hand-off open" % label)
		_assert(_tt_phase(simulator) == "at_destination_waiting", "%s: the TT skip opened W3 (the RTG was not yet in W4)" % label)
		_assert(int(simulator._active_commands[RTG_ID].stall_running_ms) >= stall_ms, "%s: the RTG clock is still over the limit" % label)
		# Tick 2: the RTG's own skip, a different SkippedStep and SkipId.
		var mid = _results(simulator).size()
		_tick(simulator, 1)
		var second = _results(simulator).slice(mid)
		var second_syn = _synthetic(second)
		_assert(simulator._skips_applied == skips_before + 2, "%s: the RTG skip follows one tick later (%s)" % [label, simulator._skips_applied - skips_before])
		_assert(not second_syn.is_empty() and second_syn.all(func(item): return str(item.m["Command/Result/SkipId"]) == skip_rtg and str(item.m["Command/Result/SkippedStep"]) == "rtg_positioning" and str(item.m["Command/Result/SkippedCommandId"]) == str(rtg["Command/Id"]) and int(item.m["Sim/TimeMs"]) == due + 100), "%s: every result of tick 2 is the RTG's rtg_positioning skip, SkipId and command id" % label)
		_assert(second.filter(func(item): return str(item.m["Command/Result/Event"]) == "failed").is_empty(), "%s: nothing failed in tick 2" % label)
		# Whole run: one skip per step, SkipIds do not repeat across steps, state ends consistent.
		_assert(_run_until(simulator, func(): return simulator._active_commands.is_empty(), 4000), "%s: every leg finishes" % label)
		var all_syn = _synthetic(_results(simulator)).filter(func(item): return str(item.m["Command/Result/SkipWait"]) == "STALL" and str(item.m["Command/Result/SkipId"]) in [skip_tt, skip_rtg])
		var steps_by_id := {}
		for item in all_syn:
			var sid = str(item.m["Command/Result/SkipId"])
			if not steps_by_id.has(sid):
				steps_by_id[sid] = {}
			steps_by_id[sid][str(item.m["Command/Result/SkippedStep"])] = true
		_assert(steps_by_id.size() == 2 and steps_by_id[skip_tt].keys() == ["tt_drive_to_destination"] and steps_by_id[skip_rtg].keys() == ["rtg_positioning"], "%s: each SkipId maps to exactly one SkippedStep (%s)" % [label, steps_by_id])
		_assert(simulator._skips_applied == skips_before + 2, "%s: no further skip (%s)" % [label, simulator._skips_applied - skips_before])
		var rtg_events = _events_of(_results(simulator), "RTG01")
		var tt_events = _events_of(_results(simulator), "TT01")
		_assert(not rtg_events.has("failed") and not tt_events.has("failed") and not rtg_events.has("handoff_timed_out") and not tt_events.has("handoff_timed_out"), "%s: no failed, no handoff_timed_out (%s, %s)" % [label, rtg_events, tt_events])
		_assert(rtg_events.count("handoff_completed") == 1 and tt_events.count("handoff_completed") == 2 and rtg_events.has("container_dropped"), "%s: each hand-off completed once (%s, %s)" % [label, rtg_events, tt_events])
		for che_id in [TT_ID, RTG_ID]:
			_assert(bool(simulator._ches[che_id].is_available) and not bool(simulator._ches[che_id].is_dispatched), "%s: CHE %s idle, in service at the end" % [label, che_id])
		_free_simulator(simulator)


func _command_closed(simulator, che_id: int) -> bool:
	return simulator._command_handoff_closed(simulator._active_commands.get(che_id, {}))


## §2.5: the stalled leg gets today's outputs exactly: `failed` /
## SIMULATOR_FAILURE "no progress on <CHE> within N s", Work/State idle,
## Carrying/ContainerVisitId 0, leg erased, CHE free; nothing Synthetic.
func _assert_stall_fallback(s: Dictionary, at_ms: int):
	var simulator = s.sim
	var results = _results(simulator)
	var failed = _find(results, str(s.device), "failed")
	_assert(str(failed.get("Command/Result/Reason", "")) == "SIMULATOR_FAILURE" and int(failed.get("Sim/TimeMs", -1)) == at_ms, "%s: today's stall failed at the due tick" % s.label)
	_assert(str(failed.get("Command/Result/Detail", "")) == "no progress on %s within %s s" % [s.device, s.stall_s], "%s: today's detail" % s.label)
	_assert(str(failed.get("Work/State", "")) == "idle" and int(failed.get("Carrying/ContainerVisitId", -1)) == 0, "%s: today's wire, box cleared (OT-4)" % s.label)
	_assert(not simulator._active_commands.has(int(s.stuck)) and bool(simulator._ches[int(s.stuck)].is_available), "%s: the leg ends, CHE free" % s.label)
	_assert(_synthetic(results).is_empty() and simulator._skips_applied == 0, "%s: nothing Synthetic" % s.label)


## The manual-dispatch gap raises nothing (§2.2 row 2): a loaded-drive stall
## before the H2 assign snaps the TT to the block lane on H1 (SkipId
## H1:tt_drive_to_destination); the TT then waits on OES, paused, for
## 10 x LegStallTimeoutS without any result, in both switch states; the late
## dispatch #2 completes H2 normally (no skip metric).
func _test_stall_skip_manual_dispatch_gap_raises_nothing():
	for off in [false, true]:
		var simulator = _new_chain_simulator(42, QC_LAT)
		var label = "Manual-dispatch gap, switch %s" % ("off" if off else "on")
		_assert(simulator.configure_leg_stall_timeout("60"), "%s: 60 s stall clock" % label)
		if off:
			simulator.configure_no_show_timeout_enabled("false")
		var qc = _command(QC_ID, _qc_metrics())
		var tt = _command(TT_ID, _tt_metrics())
		_send(simulator, QC_ID, qc)
		_send(simulator, TT_ID, tt)
		_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "driving_to_destination", 2000), "%s: H1 completes" % label)
		simulator._default_speed_mps = 0.1
		var s := {"sim": simulator, "label": label, "step": "tt_drive_to_destination", "stall_s": 60, "session": SESSION_ID,
			"stuck": TT_ID, "device": "TT01", "handoff": HANDOFF_ID, "skip_id": SKIP_ID_H1_TT_DRIVE_TO_DESTINATION,
			"skipped_command": str(tt["Command/Id"]), "expected": [["TT01", "arrived_at_destination", str(tt["Command/Id"])]]}
		if not _stall_fire(s):
			_free_simulator(simulator)
			continue
		_assert_stall_skip(s)
		var command: Dictionary = simulator._active_commands[TT_ID]
		_assert(str(command.tt_phase) == "at_destination_waiting" and not command.has("handoff_wait_since_ms"), "%s: at the block lane, no wait opened before the assign" % label)
		_assert_box_on(s, TT_ID)
		var count = _results(simulator).size()
		_tick(simulator, 6000)
		_assert(_results(simulator).size() == count, "%s: 600 s in the gap raise nothing (%s new results)" % [label, _results(simulator).size() - count])
		_assert(int(simulator._active_commands[TT_ID].stall_running_ms) == 0 and simulator._skips_applied == 1, "%s: the clock stays paused, no second skip" % label)
		simulator._default_speed_mps = 4.0
		_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
		_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
		_assert(_run_until(simulator, func(): return simulator._active_commands.is_empty(), 3000), "%s: dispatch #2 completes H2" % label)
		var later = _results(simulator).slice(count)
		_assert(not later.any(func(item): return _has_skip_metric(item.m)) and _find(later, "TT01", "waiting_for_handoff").size() > 0, "%s: H2 is a normal hand-off (W3 opens with waiting_for_handoff on the assign)" % label)
		_free_simulator(simulator)


## §2.5 pins for stalls: a stall outside the five phases (a TT leg without a
## hand-off phase, with or without a HandoffId) and a stall in a session whose
## id is not a uuid (E11) keep today's `failed` and clear the box.
func _test_stall_skip_not_applicable_keeps_failed():
	for variant in ["no_handoff", "no_source"]:
		var simulator = _new_simulator(5, QC_LAT - 0.0036)
		_assert(simulator.configure_leg_stall_timeout("60"), "Legacy stall: 60 s clock")
		simulator._default_speed_mps = 0.1
		var metrics = _tt_metrics()
		metrics.erase("Command/SourceLatitude")
		metrics.erase("Command/SourceLongitude")
		if variant == "no_handoff":
			metrics.erase("Command/HandoffId")
		var tt = _command(TT_ID, metrics)
		_send(simulator, TT_ID, tt)
		_assert(_tt_phase(simulator) == "", "Legacy %s: no hand-off phase" % variant)
		var s := {"sim": simulator, "label": "Legacy straight move (%s)" % variant, "stuck": TT_ID, "device": "TT01", "stall_s": 60}
		var stall_ms = 60000
		_run_until(simulator, func(): return int(simulator._active_commands.get(TT_ID, {}).get("stall_running_ms", 0)) >= stall_ms - 100, 8000)
		_tick(simulator, 1)
		_assert_stall_fallback(s, int(simulator._clock.now_ms))
		_free_simulator(simulator)
	for step in STALL_STEPS:
		var s = _stall_setup(step)
		s.sim._session_id = "site-a-run-1"
		s.label += ", non-uuid session"
		_stall_run_to_due(s)
		_tick(s.sim, 1)
		_assert_stall_fallback(s, int(s.sim._clock.now_ms))
		_free_simulator(s.sim)


## D-016: the same seed gives the same stall tick, SkipId, results and ids on
## a rerun and with the CHE iteration order reversed, for all five phases.
func _test_stall_skip_determinism_same_seed_and_order():
	for step in STALL_STEPS:
		var digests: Array = []
		for run in [{}, {}, {"reversed": true}]:
			_command_counter = 950
			var s = _stall_setup(step, run)
			_stall_fire(s)
			digests.append(_skip_digest(s.sim))
			_free_simulator(s.sim)
		_assert(not digests[0].is_empty() and digests[0] == digests[1], "Stall determinism %s: same seed, same skip" % step)
		_assert(digests[0] == digests[2], "Stall determinism %s: CHE order does not matter" % step)


## §2.4 (GD S4), crash before the write: restoring the pre-stall checkpoint and
## running the due tick re-runs the stall skip with the same Result/Ids,
## SkipId and order.
func _test_stall_skip_restart_before_checkpoint_replays_identically():
	var s = _stall_setup("tt_drive_to_source")
	var simulator = s.sim
	_stall_run_to_due(s)
	simulator._save_runtime_state()
	var before = FileAccess.get_file_as_bytes("user://simulation_runtime_state.json")
	_tick(simulator, 1)
	var original = _skip_digest(simulator)
	_assert(original.size() == 4, "Stall restart: the skip ran in the due tick")
	_free_simulator(simulator)
	var restarted = _new_simulator(13, QC_LAT - 0.0036)
	var file = FileAccess.open("user://simulation_runtime_state.json", FileAccess.WRITE)
	file.store_buffer(before)
	file.close()
	restarted._default_speed_mps = 0.1
	restarted.configure_leg_stall_timeout("60")
	restarted._load_runtime_state()
	restarted._restore_runtime_state()
	_tick(restarted, 1)
	_assert(_skip_digest(restarted) == original, "Stall restart: identical skip after the restart")
	_free_simulator(restarted)


# --- QA-1 / D-103 #1 (F1): real (non-stuck) failure, documenting test --------
## D-056 design note v0.3 §2.3 and §5 invariant 10. Pins TODAY's Godot side on
## main 8e24cdf; the recovery is a follow-up card, not this test.
## Target (D-103 #1 = A): a real failure is not skipped; after the TT pickup
## the box STAYS on its machine and an operator decides.
## Today: a real failure is rejected at DCMD receipt (no skip, the TT keeps the
## box), but OES then sends a cancel DCMD for the counterpart TT leg
## (abort_handoffs_for_operation, pinned in apps/terminal-oes/execution/
## test_d103_real_failure.py) and the TT cancel clears the box: it disappears
## from the simulator while MiniTOS still shows it on the TT
## (apps/minitos/minitos_core/test_d103_real_failure.py).
func _test_d103_f1_real_failure_box_cleared():
	# After the TT pickup: H2, the RTG serves another block (D-011, rtg_block_mismatch).
	var simulator = _new_chain_simulator(42, QC_LAT)
	_send(simulator, QC_ID, _command(QC_ID, _qc_metrics()))
	var tt_leg = _command(TT_ID, _tt_metrics())
	_send(simulator, TT_ID, tt_leg)
	_assert(_run_until(simulator, func(): return _tt_phase(simulator) == "at_destination_waiting", 3000), "F1 setup: H1 done, TT waits at the block")
	_assert(int(simulator._active_commands[TT_ID].get("load_container_visit_id", 0)) == 101, "F1 setup: the TT holds the box")
	_send(simulator, TT_ID, _command(TT_ID, _assign_metrics()))
	simulator._ches[RTG_ID]["block_code"] = "BLOCK02"
	_send(simulator, RTG_ID, _command(RTG_ID, _rtg_metrics()))
	var rejected = _last_result(simulator)
	_assert(str(rejected["Command/Result/Event"]) == "failed" and str(rejected["Command/Result/Reason"]) == "rtg_block_mismatch", "F1: real failure is failed/rtg_block_mismatch, not SIMULATOR_FAILURE")
	_assert(not rejected.has("Command/Result/Synthetic") and simulator._skips_applied == 0, "F1: a real failure is not skipped")
	_assert(not simulator._active_commands.has(RTG_ID), "F1: the rejected RTG leg is not kept")
	# Target and today agree up to here: the box is still on the TT.
	_assert(int(simulator._active_commands[TT_ID].get("load_container_visit_id", 0)) == 101, "F1: right after the failure the TT still holds the box")
	# TODAY: OES answers leg_failed with a cancel DCMD for the TT leg (B-2).
	_send(simulator, TT_ID, _cancel(TT_ID, str(tt_leg["Command/Id"])))
	var cancelled = _last_result(simulator)
	_assert(str(cancelled["Command/Result/Event"]) == "cancelled" and str(cancelled["Command/Result/CommandId"]) == str(tt_leg["Command/Id"]), "F1 TODAY: the TT leg is cancelled")
	_assert(int(cancelled["Carrying/ContainerVisitId"]) == 0, "F1 TODAY: the cancelled TT reports Carrying/ContainerVisitId 0 (target: still 101)")
	_assert(not simulator._active_commands.has(TT_ID) and bool(simulator._ches[TT_ID].is_available), "F1 TODAY: the TT is idle and available (target: held for an operator)")
	_run_steps(simulator, 400)
	var holders: Array = []
	for che_id in simulator._active_commands:
		if int(simulator._active_commands[che_id].get("load_container_visit_id", 0)) == 101:
			holders.append(int(che_id))
	_assert(holders.is_empty(), "F1 TODAY: the box is on no CHE in Godot, it disappeared (%s)" % [holders])
	var dropped := false
	for item in _results(simulator):
		if str(item.m["Command/Result/Event"]) == "container_dropped":
			dropped = true
	_assert(not dropped, "F1 TODAY: the box is never dropped anywhere either")
	_free_simulator(simulator)
	# Before the TT pickup: the QC rejects its command (container_visit_id_missing).
	simulator = _new_chain_simulator(42, QC_LAT)
	var bad_qc = _qc_metrics()
	bad_qc.erase("Command/ContainerVisitId")
	_send(simulator, QC_ID, _command(QC_ID, bad_qc))
	_assert(str(_last_result(simulator)["Command/Result/Reason"]) == "container_visit_id_missing" and not simulator._active_commands.has(QC_ID), "F1 before pickup: the QC rejects at receipt, nothing picked from the vessel")
	var empty_tt = _command(TT_ID, _tt_metrics())
	_send(simulator, TT_ID, empty_tt)
	_send(simulator, TT_ID, _cancel(TT_ID, str(empty_tt["Command/Id"])))
	cancelled = _last_result(simulator)
	_assert(str(cancelled["Command/Result/Event"]) == "cancelled" and int(cancelled["Carrying/ContainerVisitId"]) == 0, "F1 before pickup: the empty TT is cancelled, no box lost (target and today agree)")
	_assert(simulator._active_commands.is_empty(), "F1 before pickup: no CHE holds a command or the box")
	_free_simulator(simulator)
