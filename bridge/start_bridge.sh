#!/usr/bin/env bash
# Start the MT5 bridge (MT5_BRIDGE=mt5linux): Windows Python inside MT5 for Mac's Wine, serving rpyc
# on 127.0.0.1:${MT5_BRIDGE_PORT:-18812}. MT5 for Mac must be running and logged in.
# launchd can keep this alive: see ops/launchd/.
set -euo pipefail

WINE_BIN="${WINE_BIN:-/Applications/MetaTrader 5.app/Contents/SharedSupport/wine/bin}"
export WINEPREFIX="${WINEPREFIX:-$HOME/Library/Application Support/net.metaquotes.wine.metatrader5}"
export PATH="$WINE_BIN:$PATH"
export WINEDEBUG="${WINEDEBUG:--all}"
PORT="${MT5_BRIDGE_PORT:-18812}"
HERE="$(cd "$(dirname "$0")" && pwd)"

WIN_PY="${WIN_PYTHON:-}"
if [ -z "$WIN_PY" ]; then
  WIN_PY="$(find "$WINEPREFIX/drive_c" -iname python.exe -ipath '*python311*' 2>/dev/null | head -1 || true)"
fi
if [ -z "$WIN_PY" ]; then
  echo "Windows python.exe not found under $WINEPREFIX/drive_c - run bridge/install_windows_python.sh first" >&2
  exit 1
fi

# Windows Python reads the server script from C:\tradingbot
mkdir -p "$WINEPREFIX/drive_c/tradingbot"
cp "$HERE/rpyc_server.py" "$WINEPREFIX/drive_c/tradingbot/rpyc_server.py"

# Wine's DXVK/WebView write settings.dat and *.dxvk-cache into the current directory: keep them out of the repo.
cd "$WINEPREFIX/drive_c/tradingbot"
echo "starting bridge with $WIN_PY on port $PORT"
exec wine "$WIN_PY" 'C:\tradingbot\rpyc_server.py' --host 127.0.0.1 --port "$PORT"
