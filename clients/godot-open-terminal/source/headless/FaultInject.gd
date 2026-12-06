extends RefCounted

## D-056 GD-3: test-only fault injection (SIMULATOR_FAULT_INJECT / SIM_FAULT_INJECT).
##
## A fault makes one CHE genuinely absent or stuck, so QA can drive the D-056
## no-show and stall paths end to end without hand-made timing. It is allowed
## only with SIMULATOR_TIMING_PROFILE=fast (the simulator and the runner both
## refuse it otherwise). Empty or unset means no fault and no behaviour change.
##
## Syntax (ASCII, case-sensitive):
##
##   spec  := entry ("," entry)*            (spaces around entries are ignored)
##   entry := mode ":" che ["@" seconds]
##   mode  := "freeze"
##   che   := the CHE name (MiniTOS Che.name, e.g. TT01, QC01, RTG01): [A-Za-z0-9_.-]{1,32}
##   seconds := whole sim seconds from sim time 0, digits only, 0..86400 (default 0)
##
## `freeze:TT01@120` freezes the state machine of TT01 from sim time 120 s on:
## it does not move, work, pair or publish telemetry, and no counterpart sees it
## as ready. DCMDs are still received and acknowledged, and the simulator's own
## watchdogs (leg stall clock, no-show clocks) keep running on sim time. Each CHE
## may appear once; at most MAX_ENTRIES entries. Any other input is invalid and
## the whole spec is refused (nothing is applied).
##
## NBIRTH Sim/FaultInject (String) carries the canonical text: entries sorted by
## CHE name, "@seconds" always written, e.g. "freeze:QC01@0,freeze:TT01@120";
## empty when no fault is set.

const MODE_FREEZE := "freeze"
const MODES := [MODE_FREEZE]
const MAX_ENTRIES := 8
const MAX_SECONDS := 86400
const REQUIRED_PROFILE := "fast"


## Returns {"ok": bool, "error": String, "entries": Array, "canonical": String}.
## entries: [{"mode": String, "che": String, "at_s": int, "at_ms": int}] sorted by CHE name.
## Blank text is valid and yields no entries. `profile` is the active timing
## profile name; anything but REQUIRED_PROFILE refuses a non-blank spec.
static func parse(text: String, profile: String) -> Dictionary:
	var stripped = text.strip_edges()
	if stripped.is_empty():
		return {"ok": true, "error": "", "entries": [], "canonical": ""}
	if profile != REQUIRED_PROFILE:
		return _refused("SIMULATOR_FAULT_INJECT is test-only and needs SIMULATOR_TIMING_PROFILE=%s (profile is %s)" % [REQUIRED_PROFILE, profile])
	var che_pattern = RegEx.new()
	che_pattern.compile("^[A-Za-z0-9_.\\-]{1,32}$")
	var seconds_pattern = RegEx.new()
	seconds_pattern.compile("^[0-9]{1,6}$")
	var parts = stripped.split(",", true)
	if parts.size() > MAX_ENTRIES:
		return _refused("at most %d fault entries" % MAX_ENTRIES)
	var entries: Array = []
	var seen := {}
	for raw in parts:
		var entry = str(raw).strip_edges()
		var colon = entry.find(":")
		if colon <= 0:
			return _refused("entry '%s' must look like mode:CHE[@seconds]" % entry)
		var mode = entry.substr(0, colon)
		if not MODES.has(mode):
			return _refused("unknown fault mode '%s' (known: %s)" % [mode, ", ".join(MODES)])
		var target = entry.substr(colon + 1)
		var seconds_text := "0"
		var at = target.find("@")
		if at >= 0:
			seconds_text = target.substr(at + 1)
			target = target.substr(0, at)
		if che_pattern.search(target) == null:
			return _refused("invalid CHE name '%s' in '%s'" % [target, entry])
		if seconds_pattern.search(seconds_text) == null or int(seconds_text) > MAX_SECONDS:
			return _refused("invalid seconds '%s' in '%s' (whole seconds 0..%d)" % [seconds_text, entry, MAX_SECONDS])
		if seen.has(target):
			return _refused("CHE %s appears more than once" % target)
		seen[target] = true
		entries.append({"mode": mode, "che": target, "at_s": int(seconds_text), "at_ms": int(seconds_text) * 1000})
	entries.sort_custom(func(a, b): return str(a.che) < str(b.che))
	var canonical: Array = []
	for item in entries:
		canonical.append("%s:%s@%d" % [item.mode, item.che, int(item.at_s)])
	return {"ok": true, "error": "", "entries": entries, "canonical": ",".join(canonical)}


## True when `che_name` has a freeze fault that is active at `now_ms` (sim time).
static func is_frozen(entries: Array, che_name: String, now_ms: int) -> bool:
	for item in entries:
		if str(item.mode) == MODE_FREEZE and str(item.che) == che_name and now_ms >= int(item.at_ms):
			return true
	return false


static func _refused(message: String) -> Dictionary:
	return {"ok": false, "error": message, "entries": [], "canonical": ""}
