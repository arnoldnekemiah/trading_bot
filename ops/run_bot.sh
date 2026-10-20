#!/usr/bin/env bash
# launchd wrapper for the bot (com.tradingbot.bot).
#
# - idles (exit 0, no restart loop) until .env exists;
# - keeps the Mac from idle/system/display sleep while the bot runs (caffeinate -dis; -s needs mains power);
# - the bot itself waits for Docker (Postgres + Redis), boots in Off and reconciles with MT5.
set -uo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"

if [ ! -f .env ]; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') run_bot: no .env yet (run scripts/init_env.py); not starting"
  exit 0
fi

exec /usr/bin/caffeinate -dis "$HERE/.venv/bin/python" -m bot.main
