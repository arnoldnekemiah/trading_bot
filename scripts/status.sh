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
        if st.get("connection_lost_for_s") is not None:
            print(f"  MT5 link lost {st['connection_lost_for_s']:.0f}s ago (grace {st.get('connection_grace_s')}s)")
        if st.get("pending_approvals"):
            print(f"  pending approvals: {st['pending_approvals']}")
except Exception as e:
    print("  redis unavailable:", e)
EOF
echo "== database"
.venv/bin/python - <<'EOF'
from bot.config import get_settings
from bot.main import schema_ready
from db.repo import Repo
try:
    repo = Repo(get_settings().database_url)
    if not repo.ping():
        print("  postgres: NOT reachable (docker compose up -d)")
    elif not schema_ready(repo):
        print("  postgres: reachable, schema NOT at the latest migration (.venv/bin/alembic upgrade head)")
    else:
        print("  postgres: ok")
        mc = repo.mode_changes(1)
        if mc:
            m = mc[0]
            print(f"  last mode change: {m.from_mode} -> {m.to_mode} by {m.actor} via {m.source} at {m.time:%Y-%m-%d %H:%M:%S} UTC: {m.reason}")
        sig = repo.signals(1)
        if sig:
            x = sig[0]
            print(f"  last signal: {x.created_at:%Y-%m-%d %H:%M:%S} UTC {x.strategy} {x.side} {x.symbol} -> {x.status} ({x.status_reason or ''})")
        err = repo.errors(1)
        if err:
            e = err[0]
            print(f"  last error: {e.time:%Y-%m-%d %H:%M:%S} UTC [{e.component}] {e.message}")
except Exception as e:
    print("  database check failed:", e)
EOF
echo "== supervision"
pgrep -qf "ops/supervise.sh" && echo "  ops/supervise.sh: running (restarts bridge/bot)" || echo "  ops/supervise.sh: not running"
for n in bridge bot; do
  launchctl print "gui/$UID/com.tradingbot.$n" >/dev/null 2>&1 && echo "  com.tradingbot.$n: loaded" || echo "  com.tradingbot.$n: not installed"
done
