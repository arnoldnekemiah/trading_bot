#!/usr/bin/env bash
# Stop the bot (it switches to Off first; open positions keep their broker-side SL/TP) and the bridge.
#   scripts/stop.sh            bot + bridge
#   scripts/stop.sh --all      also stop the Docker services
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

for n in bot bridge; do
  if launchctl print "gui/$UID/com.tradingbot.$n" >/dev/null 2>&1; then
    launchctl bootout "gui/$UID/com.tradingbot.$n" && echo "stopped launchd agent com.tradingbot.$n (re-enable: ops/launchd/install.sh install)"
  fi
done
mkdir -p logs && touch logs/.stop   # tells ops/supervise.sh not to restart anything
pkill -f "ops/supervise.sh" 2>/dev/null && echo "supervisor stopped"
pkill -TERM -f "[P]ython -m bot.main|[p]ython -m bot.main" && echo "bot stopping (falls back to Off)"
for _ in $(seq 1 20); do pgrep -qf "bot.main" || break; sleep 0.5; done
pkill -f "run_bridge.sh" 2>/dev/null
pkill -f rpyc_server.py 2>/dev/null && echo "bridge stopped"

if [ "${1:-}" = "--all" ]; then
  docker compose --profile telegram stop
fi
