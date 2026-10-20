#!/usr/bin/env bash
# Keep the bridge and the bot running without launchd (started in the background by scripts/start.sh).
#
# Why not launchd by default: the project lives in ~/Documents, which macOS privacy protection (TCC) hides from
# launchd jobs ("Operation not permitted") unless you grant access (see README "Auto-start at login").
# This supervisor runs from your session, so it has access; it restarts either process 10 s after it exits,
# and restarts the bot when its heartbeat goes stale (a hung loop keeps its process alive: bot/liveness.py).
# scripts/stop.sh stops it (it creates logs/.stop first so nothing is restarted).
set -uo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"
mkdir -p logs
rm -f logs/.stop
LIVENESS_EVERY_S="${LIVENESS_EVERY_S:-60}"
LIVENESS_MAX_AGE_S="${LIVENESS_MAX_AGE_S:-180}"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') supervise: $*" >> logs/supervise.log; }

keep_running() {
  local name=$1
  shift
  while [ ! -f logs/.stop ]; do
    "$@" >> "logs/$name.out.log" 2>&1
    local code=$?
    [ -f logs/.stop ] && break
    log "$name exited with $code; restarting in 10 s"
    sleep 10
  done
}

watch_bot() {
  # every LIVENESS_EVERY_S: a bot whose heartbeat is older than LIVENESS_MAX_AGE_S is hung. bot/liveness.py finds it
  # by the pid in its own heartbeat (no command-line matching) and, with --kill, terminates it; keep_running then
  # starts a fresh one, which boots in Off. "Unknown" (no heartbeat, pid gone) never kills anything.
  while [ ! -f logs/.stop ]; do
    sleep "$LIVENESS_EVERY_S"
    "$HERE/.venv/bin/python" -m bot.liveness --max-age "$LIVENESS_MAX_AGE_S" --kill >> logs/supervise.log 2>&1
  done
}

keep_running bridge "$HERE/ops/run_bridge.sh" &
keep_running bot "$HERE/ops/run_bot.sh" &
watch_bot &
log "started (pid $$)"
wait
