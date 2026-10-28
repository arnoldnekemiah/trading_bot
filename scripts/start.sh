#!/usr/bin/env bash
# Start everything: Docker services (Postgres, Redis, API, dashboard[, Telegram]), MT5, bridge and bot.
#   scripts/start.sh
# The bot boots in Off; switch modes from the dashboard (http://127.0.0.1:8501) or Telegram.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

[ -f .env ] || .venv/bin/python scripts/init_env.py
.venv/bin/python scripts/init_env.py >/dev/null   # adds any new keys, keeps your values

missing=$(.venv/bin/python - <<'EOF'
from dotenv import dotenv_values
v = dotenv_values(".env")
print(" ".join(k for k in ("OWNER_PASSWORD", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID")
               if not v.get(k) and not (k == "OWNER_PASSWORD" and v.get("OWNER_PASSWORD_HASH"))))
EOF
)
[ -n "$missing" ] && echo "note: .env still has empty: $missing"

if ! docker info >/dev/null 2>&1; then
  echo "starting Docker Desktop..."
  open -a Docker
  until docker info >/dev/null 2>&1; do sleep 2; done
fi

profiles=()
if .venv/bin/python -c "from dotenv import dotenv_values as d; v=d('.env'); exit(0 if v.get('TELEGRAM_TOKEN') and v.get('TELEGRAM_CHAT_ID') else 1)"; then
  profiles=(--profile telegram)
fi
docker compose ${profiles[@]+"${profiles[@]}"} up -d --build
API="http://$(docker compose port api 8000)"   # the host port docker-compose.yml publishes
echo -n "waiting for the API on $API"
for i in $(seq 60); do
  curl -sf "$API/health" >/dev/null && break
  if [ "$i" = 60 ]; then
    echo " no answer after 120 s; last API log lines:"
    docker compose logs --tail=30 api
    exit 1
  fi
  echo -n "."; sleep 2
done
echo " ok"

pgrep -qf terminal64.exe || { echo "opening MetaTrader 5..."; open -a "MetaTrader 5"; }

if launchctl print "gui/$UID/com.tradingbot.bot" >/dev/null 2>&1; then
  launchctl kickstart -k "gui/$UID/com.tradingbot.bridge"
  launchctl kickstart -k "gui/$UID/com.tradingbot.bot"
  echo "bridge and bot (re)started by launchd"
elif pgrep -qf "ops/supervise.sh"; then
  echo "bridge and bot already supervised (scripts/stop.sh to stop)"
else
  mkdir -p logs
  nohup ops/supervise.sh >/dev/null 2>&1 &
  echo "bridge and bot started under ops/supervise.sh (auto-restart; logs/)"
fi
echo "dashboard: http://127.0.0.1:8501   api: $API/docs   status: scripts/status.sh"
