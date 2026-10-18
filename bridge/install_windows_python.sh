#!/usr/bin/env bash
# OWNER-RUN, one time (PRD setup step 3): install Windows Python 3.11 + MetaTrader5 + rpyc into
# MT5 for Mac's Wine prefix. Downloads python-3.11.9-amd64.exe from python.org.
set -euo pipefail

WINE_BIN="${WINE_BIN:-/Applications/MetaTrader 5.app/Contents/SharedSupport/wine/bin}"
export WINEPREFIX="${WINEPREFIX:-$HOME/Library/Application Support/net.metaquotes.wine.metatrader5}"
export PATH="$WINE_BIN:$PATH"
export WINEDEBUG=-all
RPYC_VERSION="6.0.2"   # must match pyproject.toml [bridge]

[ -d "$WINEPREFIX/drive_c" ] || { echo "Wine prefix not found: $WINEPREFIX" >&2; exit 1; }

TMP="$(mktemp -d)"
cd "$TMP"
curl -fLO https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe
wine python-3.11.9-amd64.exe /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
WIN_PY="$(find "$WINEPREFIX/drive_c" -iname python.exe -ipath '*python311*' | head -1)"
[ -n "$WIN_PY" ] || { echo "python.exe not found after install" >&2; exit 1; }
echo "Windows Python: $WIN_PY"
wine "$WIN_PY" -m pip install --upgrade pip
wine "$WIN_PY" -m pip install MetaTrader5 "rpyc==$RPYC_VERSION"
wine "$WIN_PY" -c "import MetaTrader5, rpyc; print('MetaTrader5', MetaTrader5.__version__, 'rpyc', rpyc.__version__)"
rm -rf "$TMP"
