extends "res://tests/unit/test_headless_sim.gd"

## POL-14 (b): checkpoint throttling bench on the D-102 10-box run (1 QC, 2 TTs,
## 1 RTG; the headless test layout of _test_d102_ten_moves_two_tts, not the
## import_v1 distances). Not a CI suite; run it with
##   make pol14-checkpoint-bench GODOT_BIN=... [BENCH_PROFILE=realistic|fast] [BENCH_PACE=1]
## or directly:
##   BENCH_PROFILE=realistic BENCH_PACE=0 $GODOT_BIN --headless --path . --script tests/perf/bench_checkpoint_d102.gd
##
## BENCH_PACE=1 paces the fixed-step loop to wall clock at TIME_SCALE x1 (a
## realistic run then takes about 11 minutes, as live). BENCH_PACE=0 runs the
## steps back to back: the write cost per checkpoint is the same work, only the
## sleeps between steps are missing.
##
## Prints one machine-readable line, "POL14_BENCH {json}", and exits 0 when the
## run completed 10/10 with no bad result, else 1. The pass/fail limits for
## throttling are applied by tests/live/pol14_assert.py (bench mode), not here.

const BenchSimulator = preload("res://tests/perf/checkpoint_bench_simulator.gd")


## Same set-up as the unit-test simulator, with the bench subclass.
func _new_simulator(run_seed: int, tt_lat: float) -> HeadlessSimulator:
	_cleanup_state_file()
	var simulator = BenchSimulator.new()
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
	simulator.configure_timing_profile(_harness_profile())
	simulator._ches = {
		QC_ID: _che(QC_ID, "QC01", QC_LAT, QC_LON),
		TT_ID: _che(TT_ID, "TT01", tt_lat, QC_LON),
	}
	return simulator


func _env_or(name: String, fallback: String) -> String:
	var value = OS.get_environment(name)
	return value if not value.is_empty() else fallback


func _bench(profile: String, pace: bool) -> Dictionary:
	var st = _d102_new_state(42, profile, [])
	var simulator = st.sim
	var started_us = Time.get_ticks_usec()
	_d102_dispatch(st)
	var steps := 0
	var sleep_us := 0
	while steps < D102_MAX_STEPS and not _d102_all_done(st):
		simulator._clock.step()
		simulator._simulation_step(simulator._clock.step_seconds())
		steps += 1
		_d102_process(st)
		_d102_dispatch(st)
		if pace:
			var due_us = started_us + int(simulator._clock.now_ms) * 1000
			var now_us = Time.get_ticks_usec()
			if due_us > now_us:
				OS.delay_usec(due_us - now_us)
				sleep_us += due_us - now_us
	_d102_process(st)
	var wall_us = Time.get_ticks_usec() - started_us
	var per_tt := {}
	for box in st.boxes:
		per_tt[str(box.tt_id)] = int(per_tt.get(str(box.tt_id), 0)) + 1
	var gaps: Array = []
	var writes_ms: Array = simulator.write_sim_ms
	for i in range(1, writes_ms.size()):
		gaps.append(int(writes_ms[i]) - int(writes_ms[i - 1]))
	var max_gap := 0
	var min_gap := -1
	for gap in gaps:
		max_gap = maxi(max_gap, gap)
		min_gap = gap if min_gap < 0 else mini(min_gap, gap)
	var result := {
		"profile": profile,
		"paced_x1": pace,
		"sim_checkpoint_ms": HeadlessSimulator.SIM_TIME_CHECKPOINT_MS,
		"fixed_step_ms": int(simulator._clock.step_ms),
		"all_done": _d102_all_done(st),
		"boxes": st.boxes.size(),
		"bad": st.bad.size(),
		"per_tt": per_tt,
		"steps": steps,
		"sim_ms": int(simulator._clock.now_ms),
		"wall_ms": wall_us / 1000.0,
		"sleep_ms": sleep_us / 1000.0,
		"results": st.trace.size(),
		"writes": simulator._checkpoint_writes,
		"periodic_writes": simulator._checkpoint_periodic_writes,
		"max_gap_ms": max_gap,
		"min_gap_ms": min_gap,
		"hs_max_gap_ms": simulator._checkpoint_max_gap_ms,
		"checkpoint_wall_us": simulator._checkpoint_wall_us_total,
		"last_chars": simulator._checkpoint_last_chars,
		"chars_total": simulator._checkpoint_chars_total,
	}
	st.erase("sim")
	_free_simulator(simulator)
	return result


func _initialize():
	var profile = _env_or("BENCH_PROFILE", "realistic")
	var pace = _env_or("BENCH_PACE", "0") == "1"
	_saved_profile = profile
	OS.set_environment("SIMULATOR_TIMING_PROFILE", profile)
	var result = _bench(profile, pace)
	print("POL14_BENCH " + JSON.stringify(result, "", true))
	_cleanup_state_file()
	quit(0 if bool(result.all_done) and int(result.bad) == 0 and int(result.boxes) == D102_BOXES else 1)
