#!/usr/bin/env bash
# launchd wrapper for the MT5 bridge (com.tradingbot.bridge).
#
# - waits until the MT5 terminal is running (opening the MT5 app logs in with the saved account);
# - starts the rpyc server under Wine Python (bridge/start_bridge.sh);
# - health-checks the port: quitting MT5 kills every Wine process and can leave the server alive but deaf,
#   so after two failed checks it stops the server and exits non-zero -> launchd/supervise start a fresh one.
#   A failing pgrep ("Cannot get process list", seen after sleep) is UNKNOWN, not "MT5 down": it is ignored.
set -uo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${MT5_BRIDGE_PORT:-18812}"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') run_bridge: $*"; }

mt5_running() {
  # 0 = running, 1 = not running, 2 = unknown (pgrep itself failed)
  local err rc
  err="$(pgrep -f 'terminal64.exe' 2>&1 >/dev/null)"
  rc=$?
  [ $rc -eq 0 ] && return 0
  if [ $rc -eq 1 ] && [ -z "$err" ]; then
    return 1
  fi
  log "pgrep failed (rc $rc: ${err:-no message}), ignored"
  return 2
}

until mt5_running; do
  sleep 15
done
log "MT5 terminal is running; starting bridge on port $PORT"

"$HERE/bridge/start_bridge.sh" &
SERVER=$!
trap 'kill $SERVER 2>/dev/null; pkill -f rpyc_server.py 2>/dev/null; exit 0' TERM INT

sleep 20
fails=0
while kill -0 $SERVER 2>/dev/null; do
  mt5_running
  mt5=$?
  if nc -z 127.0.0.1 "$PORT" >/dev/null 2>&1 && [ $mt5 -ne 1 ]; then
    fails=0
  else
    fails=$((fails + 1))
    log "health check failed ($fails): port $(nc -z 127.0.0.1 "$PORT" >/dev/null 2>&1 && echo open || echo closed), mt5 $mt5"
    if [ "$fails" -ge 2 ]; then
      kill $SERVER 2>/dev/null
      pkill -f rpyc_server.py 2>/dev/null
      sleep 2
      pkill -9 -f rpyc_server.py 2>/dev/null
      exit 1
    fi
  fi
  sleep 15
done
log "bridge process exited"
exit 1
