#!/usr/bin/env bash
# Keep the bridge and the bot running without launchd (started in the background by scripts/start.sh).
#
# Why not launchd by default: the project lives in ~/Documents, which macOS privacy protection (TCC) hides from
# launchd jobs ("Operation not permitted") unless you grant access (see README "Auto-start at login").
# This supervisor runs from your session, so it has access; it restarts either process 10 s after it exits.
# scripts/stop.sh stops it (it creates logs/.stop first so nothing is restarted).
set -uo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"
mkdir -p logs
rm -f logs/.stop

keep_running() {
  local name=$1
  shift
  while [ ! -f logs/.stop ]; do
    "$@" >> "logs/$name.out.log" 2>&1
    local code=$?
    [ -f logs/.stop ] && break
    echo "$(date '+%Y-%m-%d %H:%M:%S') supervise: $name exited with $code; restarting in 10 s" >> logs/supervise.log
    sleep 10
  done
}

keep_running bridge "$HERE/ops/run_bridge.sh" &
keep_running bot "$HERE/ops/run_bot.sh" &
echo "$(date '+%Y-%m-%d %H:%M:%S') supervise: started (pid $$)" >> logs/supervise.log
wait
