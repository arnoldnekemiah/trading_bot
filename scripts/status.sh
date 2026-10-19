#!/usr/bin/env bash
# One-screen health check: Docker services, MT5, bridge, bot heartbeat and mode, launchd agents.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "== docker"
docker compose --profile telegram ps --format '  {{.Service}}: {{.Status}}' 2>/dev/null || echo "  docker not running"
echo "== mt5 / bridge"
pgrep -qf terminal64.exe && echo "  MT5 terminal: running" || echo "  MT5 terminal: NOT running (open MetaTrader 5)"
nc -z 127.0.0.1 "${MT5_BRIDGE_PORT:-18812}" 2>/dev/null && echo "  bridge: listening" || echo "  bridge: NOT listening"
echo "== bot"
.venv/bin/python - <<'EOF'
import time
from bot.bus import Bus
from bot.config import get_settings
s = get_settings()
try:
    b = Bus.from_url(s.redis_url)
    hb = b.heartbeat()
    st = b.read_state() or {}
    if hb is None:
        print("  no heartbeat yet")
    else:
        age = time.time() - hb["ts"]
        print(f"  heartbeat {age:.0f}s ago ({'online' if age <= s.heartbeat_stale_s else 'STALE'}), "
              f"mode {hb.get('mode')}, MT5 {'connected' if hb.get('connected') else 'disconnected'}")
        acc = st.get("account") or {}
        if acc:
            print(f"  account {acc.get('login')} {acc.get('trade_mode')}: equity {acc.get('equity')} {acc.get('currency')}")
        if st.get("risk_missing"):
            print("  risk settings missing:", ", ".join(st["risk_missing"]))
except Exception as e:
    print("  redis unavailable:", e)
EOF
echo "== supervision"
pgrep -qf "ops/supervise.sh" && echo "  ops/supervise.sh: running (restarts bridge/bot)" || echo "  ops/supervise.sh: not running"
for n in bridge bot; do
  launchctl print "gui/$UID/com.tradingbot.$n" >/dev/null 2>&1 && echo "  com.tradingbot.$n: loaded" || echo "  com.tradingbot.$n: not installed"
done
