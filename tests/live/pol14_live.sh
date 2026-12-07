#!/usr/bin/env bash
# POL-14 (b): live Docker Compose 10-box auto run, realistic or fast.
#
#   make pol14-live PROFILE=realistic            # ~11 min at TIME_SCALE=1
#   make pol14-live PROFILE=fast                 # ~5 min
#   make pol14-live PROFILE=fast DRY_RUN=1       # print the steps, run nothing
#
# Steps (spec: vault Design/POL-14 10-box seed.md section 5b; Yael's starting
# state, D-109 addendum: reset at Arrived, then In Operation, Release, Run):
#   1. pre-flight: compose services running (POL14_UP=1 builds and starts them)
#   2. make scenario-reset CONTAINERS=N SIM=1 with SIMULATOR_TIMING_PROFILE=PROFILE
#      exported, so terminal-oes is recreated with that profile and the new
#      simulation session runs it
#   3. wait for the session: running, node connected, profile as asked
#   4. make scenario-step STEP=visit-in-operation (N planned orders)
#   5. MiniTOS "Run scenario (Release all)" (tests/live/minitos_release_all.py)
#   6. wait until OES has the N released orders
#   7. OES "Run scenario (auto-dispatch)" (tests/live/oes_probe.py enable)
#   8. poll until N orders complete, an order fails, or the timeout
#   9. wait for the next simulator checkpoint stats line, collect OES state and
#      the simulator-runner log, switch auto-dispatch off
#  10. put terminal-oes back on the .env timing profile (POL14_RESTORE_PROFILE=1)
#  11. tests/live/pol14_assert.py live -> report.md / report.json, exit code
#
# Never reads .env or prints secrets. Never edits the seed. Not a PR gate.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$HERE/../.." && pwd)"

PROFILE="${PROFILE:-}"
CONTAINERS="${CONTAINERS:-10}"
SEED="${SEED:-1}"
TIME_SCALE="${TIME_SCALE:-1}"
SITE="${SITE:-test-terminal}"
COMPOSE="${COMPOSE:-docker compose}"
MAKE="${MAKE:-make}"
DRY_RUN="${DRY_RUN:-0}"
POL14_UP="${POL14_UP:-0}"
POL14_POLL_S="${POL14_POLL_S:-5}"
POL14_PER_BOX_ALLOWANCE_S="${POL14_PER_BOX_ALLOWANCE_S:-10}"
POL14_RESTORE_PROFILE="${POL14_RESTORE_PROFILE:-1}"
POL14_SESSION_TIMEOUT_S="${POL14_SESSION_TIMEOUT_S:-180}"
POL14_FAKE_COLLECT="${POL14_FAKE_COLLECT:-}"
POL14_FAKE_RUNNER_LOG="${POL14_FAKE_RUNNER_LOG:-}"
STATS_PATTERN='HEADLESS checkpoint stats:'

die() { echo "pol14-live: $*" >&2; exit 2; }

case "$PROFILE" in
  fast|realistic) ;;
  *) die "PROFILE=fast|realistic is required (got '${PROFILE}')" ;;
esac
if ! [[ "$CONTAINERS" =~ ^[0-9]+$ ]] || (( CONTAINERS < 1 || CONTAINERS > 10 )); then
  die "CONTAINERS must be 1-10 (got '${CONTAINERS}')"
fi
[[ "$TIME_SCALE" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "TIME_SCALE must be a positive number (got '${TIME_SCALE}')"
if ! [[ "$POL14_POLL_S" =~ ^[0-9]+$ ]] || (( POL14_POLL_S < 1 )); then
  die "POL14_POLL_S must be a whole number >= 1"
fi

# Wall-clock timeout for step 8: the sim-time bound divided by TIME_SCALE, plus
# 300 s of set-up slack. Realistic bound N*60+60 plus the per-box allowance
# (POL-14-sim-bounds item 3); fast about 35 s per box plus 60 s (~245-310 s for
# N=10). Override with POL14_TIMEOUT_S.
default_timeout() {
  python3 - "$PROFILE" "$CONTAINERS" "$TIME_SCALE" "$POL14_PER_BOX_ALLOWANCE_S" <<'PY'
import sys
profile, n, scale, allowance = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4])
sim = n * 60 + 60 + n * allowance if profile == "realistic" else n * 35 + 60
print(int(sim / scale + 300))
PY
}
POL14_TIMEOUT_S="${POL14_TIMEOUT_S:-$(default_timeout)}"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
REPORT_DIR="${POL14_REPORT_DIR:-$REPO_ROOT/pol14-report/${PROFILE}-${STAMP}}"
mkdir -p "$REPORT_DIR"
LOG="$REPORT_DIR/harness.log"
: > "$LOG"

log() { printf '%s %s\n' "$(date -u +%H:%M:%SZ)" "$*" | tee -a "$LOG" >&2; }

# shellcheck disable=SC2206  # COMPOSE is a command line ("docker compose -f a -f b").
COMPOSE_CMD=($COMPOSE)

run() {
  log "+ $*"
  if [[ "$DRY_RUN" == "1" ]]; then
    return 0
  fi
  "$@" 2>&1 | tee -a "$LOG"
  return "${PIPESTATUS[0]}"
}

# Canned probe answers for DRY_RUN, so the whole flow can be walked without Docker.
fake_json() {
  local action="$1"
  # POL14_TEST_HOLD_POLL: after auto-dispatch is on, status stays incomplete so
  # the poll loop sleeps; the SIGINT unit test can interrupt that wait.
  if [[ "$action" == "status" && "${POL14_TEST_HOLD_POLL:-}" == "1" && "$AUTO_SWITCHED" == "1" ]]; then
    echo "POL14_JSON {\"ok\": true, \"action\": \"status\", \"oes_orders\": $CONTAINERS, \"oes_released_orders\": $CONTAINERS, \"session\": {\"actual_state\": \"running\", \"node_connected\": true, \"timing_profile\": \"$PROFILE\", \"time_scale\": $TIME_SCALE}, \"auto_dispatch\": {\"state\": \"running\", \"auto_dispatch_enabled\": true, \"completed_orders\": 0, \"remaining_orders\": $CONTAINERS, \"active_orders\": 1, \"failed_orders\": 0, \"cancelled_orders\": 0, \"simulation_running\": true}}"
    return 0
  fi
  case "$action" in
    release-all) echo "POL14_JSON {\"ok\": true, \"released_count\": $CONTAINERS, \"remaining_planned\": 0, \"visit\": \"V001\", \"visit_status\": \"InOperation\"}" ;;
    status|enable|collect)
      echo "POL14_JSON {\"ok\": true, \"action\": \"$action\", \"oes_orders\": $CONTAINERS, \"oes_released_orders\": $CONTAINERS, \"session\": {\"actual_state\": \"running\", \"node_connected\": true, \"timing_profile\": \"$PROFILE\", \"time_scale\": $TIME_SCALE}, \"auto_dispatch\": {\"state\": \"idle\", \"completed_orders\": $CONTAINERS, \"remaining_orders\": 0, \"active_orders\": 0, \"failed_orders\": 0, \"cancelled_orders\": 0, \"simulation_running\": true}}" ;;
    *) echo "POL14_JSON {\"ok\": true, \"action\": \"$action\"}" ;;
  esac
}

# OES probe (inside terminal-oes). Prints the POL14_JSON line on stdout.
oes_probe() {
  local action="$1"
  log "+ ${COMPOSE} exec -T -e POL14_ACTION=$action -e POL14_SITE=$SITE terminal-oes python manage.py shell < tests/live/oes_probe.py"
  if [[ "$DRY_RUN" == "1" ]]; then
    fake_json "$action"
    return 0
  fi
  "${COMPOSE_CMD[@]}" exec -T -e "POL14_ACTION=$action" -e "POL14_SITE=$SITE" terminal-oes \
    python manage.py shell < "$HERE/oes_probe.py" | grep '^POL14_JSON ' | tail -n 1 || true
}

minitos_release_all() {
  log "+ ${COMPOSE} exec -T minitos python manage.py shell < tests/live/minitos_release_all.py"
  if [[ "$DRY_RUN" == "1" ]]; then
    fake_json release-all
    return 0
  fi
  "${COMPOSE_CMD[@]}" exec -T minitos python manage.py shell < "$HERE/minitos_release_all.py" \
    | grep '^POL14_JSON ' | tail -n 1 || true
}

# jget '<json line>' 'python expression over d'  (d = the parsed object)
jget() {
  python3 -c '
import json, sys
line = sys.argv[1]
d = json.loads(line[line.index("{"):]) if "{" in line else {}
try:
    value = eval(sys.argv[2], {"__builtins__": {}}, {"d": d})
except Exception:
    value = None
print("" if value is None else (json.dumps(value) if isinstance(value, (dict, list, bool)) else value))
' "$1" "$2"
}

runner_log() {
  if [[ "$DRY_RUN" == "1" ]]; then
    if [[ -n "$POL14_FAKE_RUNNER_LOG" ]]; then cat "$POL14_FAKE_RUNNER_LOG"; fi
    return 0
  fi
  "${COMPOSE_CMD[@]}" --profile simulation logs --no-color --since "$RUN_SINCE" simulator-runner 2>/dev/null || true
}

stats_count() {
  local count
  count="$(runner_log | grep -c "$STATS_PATTERN" || true)"
  echo "${count:-0}"
}

# Sleep that a SIGINT/SIGTERM can interrupt immediately. A foreground `sleep`
# in a `while` loop only kills the sleep; the loop would start the next poll
# (S-2). `wait` is a shell builtin, so the trap runs at once.
poll_sleep() {
  sleep "$1" &
  _poll_sleep_pid=$!
  wait "$_poll_sleep_pid" || true
  _poll_sleep_pid=""
}

ORIGINAL_PROFILE="${POL14_TEST_ORIGINAL_PROFILE:-}"
AUTO_WAS_ENABLED=""
AUTO_SWITCHED=""
CLEANED=""
# shellcheck disable=SC2329  # invoked by the EXIT trap below.
restore_profile() {
  if [[ "$POL14_RESTORE_PROFILE" != "1" ]]; then
    return 0
  fi
  if [[ -n "$ORIGINAL_PROFILE" && "$ORIGINAL_PROFILE" != "$PROFILE" ]]; then
    log "Restoring terminal-oes to the .env timing profile ($ORIGINAL_PROFILE); the running session keeps $PROFILE until the next reset"
    if [[ "$DRY_RUN" == "1" ]]; then
      return 0
    fi
    env -u SIMULATOR_TIMING_PROFILE SIMULATOR_SEED="$SEED" "${COMPOSE_CMD[@]}" up --detach --no-deps --wait terminal-oes \
      >> "$LOG" 2>&1 || log "WARNING: could not recreate terminal-oes; check its SIMULATOR_TIMING_PROFILE by hand"
  fi
}

# n-3: if the harness is killed after auto-dispatch is switched on, put it back
# to the state it had just before step 7 (normally off). The normal path also
# calls disable before this trap runs; repeating it is a no-op.
# shellcheck disable=SC2329  # invoked by the EXIT trap below.
restore_auto_dispatch() {
  if [[ "$AUTO_SWITCHED" != "1" ]]; then
    return 0
  fi
  AUTO_SWITCHED=""
  if [[ "$AUTO_WAS_ENABLED" == "true" ]]; then
    oes_probe enable >> "$LOG" || log "WARNING: could not restore auto-dispatch on"
    log "Restored auto-dispatch to on (its state before this run)"
  else
    oes_probe disable >> "$LOG" || log "WARNING: could not switch auto-dispatch off"
    log "Auto-dispatch restored to off"
  fi
}

# shellcheck disable=SC2329  # EXIT / INT / TERM traps.
cleanup() {
  if [[ "$CLEANED" == "1" ]]; then
    return 0
  fi
  CLEANED=1
  if [[ -n "${_poll_sleep_pid:-}" ]]; then
    kill "$_poll_sleep_pid" 2>/dev/null || true
    wait "$_poll_sleep_pid" 2>/dev/null || true
    _poll_sleep_pid=""
  fi
  restore_auto_dispatch
  restore_profile
  log "cleanup: ran"
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

cd "$REPO_ROOT"
log "POL-14 (b) live run: PROFILE=$PROFILE CONTAINERS=$CONTAINERS SEED=$SEED TIME_SCALE=$TIME_SCALE SITE=$SITE timeout=${POL14_TIMEOUT_S}s"
log "Repo $(git rev-parse --short HEAD 2>/dev/null || echo '?') ; report dir $REPORT_DIR"
[[ "$DRY_RUN" == "1" ]] && log "DRY_RUN=1: commands are printed, not run; probe answers are canned"

# 1. Pre-flight.
if [[ "$POL14_UP" == "1" ]]; then
  run "${COMPOSE_CMD[@]}" up --build --detach --wait
  run "${COMPOSE_CMD[@]}" --profile simulation up --build --detach --wait simulator-runner
fi
if [[ "$DRY_RUN" != "1" ]]; then
  running="$("${COMPOSE_CMD[@]}" --profile simulation ps --status running --services 2>/dev/null || true)"
  for service in hivemq minitos terminal-oes simulator-runner; do
    grep -qx "$service" <<<"$running" || die "compose service '$service' is not running (start the stack, or POL14_UP=1)"
  done
  ORIGINAL_PROFILE="$("${COMPOSE_CMD[@]}" exec -T terminal-oes printenv SIMULATOR_TIMING_PROFILE 2>/dev/null | tr -d '\r' || true)"
  log "terminal-oes SIMULATOR_TIMING_PROFILE before the run: ${ORIGINAL_PROFILE:-unset}"
fi

# 2. Reset with the profile exported (scenario-reset recreates terminal-oes).
RUN_SINCE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
export SIMULATOR_TIMING_PROFILE="$PROFILE"
run "$MAKE" --no-print-directory scenario-reset SCENARIO=import_v1 SEED="$SEED" CONTAINERS="$CONTAINERS" \
  SIM=1 TIME_SCALE="$TIME_SCALE" SITE="$SITE" COMPOSE="$COMPOSE" \
  || die "scenario-reset failed"

# 3. Session up with the asked profile.
deadline=$(( $(date +%s) + POL14_SESSION_TIMEOUT_S ))
while :; do
  status="$(oes_probe status)"
  state="$(jget "$status" 'd["session"]["actual_state"]')"
  connected="$(jget "$status" 'd["session"]["node_connected"]')"
  session_profile="$(jget "$status" 'd["session"]["timing_profile"]')"
  if [[ "$state" == "running" && "$connected" == "true" && "$session_profile" == "$PROFILE" ]]; then
    log "Session running, node connected, profile $session_profile, time scale $(jget "$status" 'd["session"]["time_scale"]')"
    break
  fi
  (( $(date +%s) < deadline )) || die "session not ready after ${POL14_SESSION_TIMEOUT_S}s (state=$state connected=$connected profile=$session_profile)"
  poll_sleep "$POL14_POLL_S"
done

# 4. In Operation.
run "$MAKE" --no-print-directory scenario-step SCENARIO=import_v1 STEP=visit-in-operation COMPOSE="$COMPOSE" \
  || die "visit-in-operation failed"

# 5. Release all.
released="$(minitos_release_all)"
echo "$released" >> "$LOG"
[[ "$(jget "$released" 'd["ok"]')" == "true" ]] || die "release-all refused: $(jget "$released" 'd.get("error")')"
[[ "$(jget "$released" 'd["released_count"]')" == "$CONTAINERS" ]] \
  || die "release-all released $(jget "$released" 'd["released_count"]') orders, expected $CONTAINERS"
log "Released $CONTAINERS discharge orders in MiniTOS"

# 6. OES has them.
deadline=$(( $(date +%s) + 60 ))
while :; do
  status="$(oes_probe status)"
  have="$(jget "$status" 'd["oes_released_orders"]')"
  [[ "$have" == "$CONTAINERS" ]] && break
  (( $(date +%s) < deadline )) || die "OES has ${have:-0} released orders after 60 s, expected $CONTAINERS"
  poll_sleep 2
done
log "OES has $CONTAINERS released orders"

# 7. Run scenario (auto-dispatch).
if [[ "$DRY_RUN" == "1" ]]; then
  STATS_START="${POL14_FAKE_STATS_START:-0}"
else
  STATS_START="$(stats_count)"
fi
AUTO_WAS_ENABLED="$(jget "$status" 'd["auto_dispatch"]["auto_dispatch_enabled"]')"
T0="$(date +%s.%N)"
enabled="$(oes_probe enable)"
AUTO_SWITCHED=1
echo "$enabled" >> "$LOG"
log "Auto-dispatch on at $(date -u +%H:%M:%SZ): first sweep dispatched $(jget "$enabled" 'd.get("dispatched_order_ids")') (reason $(jget "$enabled" 'd.get("sweep_reason")'))"

# 8. Wait for completion.
deadline=$(( $(date +%s) + POL14_TIMEOUT_S ))
outcome="timeout"
while :; do
  status="$(oes_probe status)"
  completed="$(jget "$status" 'd["auto_dispatch"]["completed_orders"]')"
  remaining="$(jget "$status" 'd["auto_dispatch"]["remaining_orders"]')"
  active="$(jget "$status" 'd["auto_dispatch"]["active_orders"]')"
  failed="$(jget "$status" 'd["auto_dispatch"]["failed_orders"]')"
  cancelled="$(jget "$status" 'd["auto_dispatch"]["cancelled_orders"]')"
  state="$(jget "$status" 'd["auto_dispatch"]["state"]')"
  log "progress: completed=${completed:-?}/$CONTAINERS remaining=${remaining:-?} active=${active:-?} failed=${failed:-?} cancelled=${cancelled:-?} state=${state:-?}"
  if [[ "$completed" == "$CONTAINERS" && "$remaining" == "0" && "$active" == "0" ]]; then
    outcome="complete"; break
  fi
  if [[ -n "$failed" && "$failed" != "0" ]] || [[ -n "$cancelled" && "$cancelled" != "0" ]]; then
    outcome="failed"; break
  fi
  (( $(date +%s) < deadline )) || break
  poll_sleep "$POL14_POLL_S"
done
T1="$(date +%s.%N)"
WALL_S="$(python3 -c "import sys; print(round(float(sys.argv[2]) - float(sys.argv[1]), 1))" "$T0" "$T1")"
log "Run outcome: $outcome after ${WALL_S}s wall (poll resolution ${POL14_POLL_S}s)"

# 9. One more stats line (printed every 60 s of sim time), then collect.
if [[ "$DRY_RUN" != "1" ]]; then
  done_count="$(stats_count)"
  wait_s="$(python3 -c "import sys; print(int(75 / float(sys.argv[1])) + 15)" "$TIME_SCALE")"
  deadline=$(( $(date +%s) + wait_s ))
  while (( $(stats_count) <= done_count )) && (( $(date +%s) < deadline )); do poll_sleep 2; done
fi
oes_probe collect > "$REPORT_DIR/collect.json"
if [[ -n "$POL14_FAKE_COLLECT" && "$DRY_RUN" == "1" ]]; then
  cp "$POL14_FAKE_COLLECT" "$REPORT_DIR/collect.json"
fi
runner_log > "$REPORT_DIR/simulator-runner.log"
if [[ "$DRY_RUN" != "1" ]]; then
  "${COMPOSE_CMD[@]}" --profile simulation ps --all > "$REPORT_DIR/compose-ps.txt" 2>&1 || true
fi
oes_probe disable >> "$LOG" || log "WARNING: could not switch auto-dispatch off"
log "Auto-dispatch off. Leave a clean demo seed afterwards with: make scenario-reset SIM=1 (and CONTAINERS=... as Yael wants)"

# 10. restore_profile runs on exit (trap).

# 11. Assert.
if [[ "$DRY_RUN" == "1" && -z "$POL14_FAKE_COLLECT" ]]; then
  log "DRY_RUN without POL14_FAKE_COLLECT: skipping the assert step"
  exit 0
fi
set +e
python3 "$HERE/pol14_assert.py" live \
  --collect "$REPORT_DIR/collect.json" --runner-log "$REPORT_DIR/simulator-runner.log" \
  --profile "$PROFILE" --containers "$CONTAINERS" --time-scale "$TIME_SCALE" --wall-s "$WALL_S" \
  --stats-start-index "$STATS_START" --per-box-allowance-s "$POL14_PER_BOX_ALLOWANCE_S" \
  --report-dir "$REPORT_DIR" | tee -a "$LOG"
rc="${PIPESTATUS[0]}"
set -e
log "Report: $REPORT_DIR/report.md (exit $rc)"
exit "$rc"
