extends "res://source/headless/HeadlessSimulator.gd"

## POL-14 (b) bench only (tests/perf/bench_checkpoint_d102.gd), never shipped
## in a session. The D-102 test drives the simulator at configuration revision 0,
## which skips every checkpoint write (HS _save_runtime_state). The live
## simulator runs at revision >= 1, so this subclass lifts the revision for the
## duration of each write only: commands keep matching revision 0, and every
## write takes the same path as the live sim. It also keeps the sim time of each
## write so the bench can report the gaps between writes.

const BENCH_REVISION := 7

var write_sim_ms: Array = []


func _save_runtime_state():
	var saved := _configuration_revision
	if saved <= 0:
		_configuration_revision = BENCH_REVISION
	var before := _checkpoint_writes
	super()
	_configuration_revision = saved
	if _checkpoint_writes > before:
		write_sim_ms.append(_clock.now_ms)
