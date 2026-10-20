#!/usr/bin/env bash
# One time (PRD setup step 3): install 64-bit Windows Python 3.11 + MetaTrader5 + rpyc into MT5 for Mac's
# Wine prefix.
#
# MT5 for Mac ships a 64-bit-only Wine, and python.org's .exe installer is a 32-bit bootstrapper
# that cannot run there ("failed to load ...syswow64\ntdll.dll"). So this uses python.org's official
# 64-bit *embeddable* zip, unpacked to C:\Python311, plus pip's official get-pip.py.
set -euo pipefail

WINE_BIN="${WINE_BIN:-/Applications/MetaTrader 5.app/Contents/SharedSupport/wine/bin}"
export WINEPREFIX="${WINEPREFIX:-$HOME/Library/Application Support/net.metaquotes.wine.metatrader5}"
export PATH="$WINE_BIN:$PATH"
export WINEDEBUG=-all
PY_VERSION="3.11.9"
RPYC_VERSION="6.0.2"   # must match pyproject.toml [bridge]
MT5_VERSION="5.0.6231"  # must match pyproject.toml [native]; the helper's calling convention is tested against it
TARGET="$WINEPREFIX/drive_c/Python311"

[ -d "$WINEPREFIX/drive_c" ] || { echo "Wine prefix not found: $WINEPREFIX" >&2; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cd "$TMP"

if [ ! -f "$TARGET/python.exe" ]; then
  curl -fsSLO "https://www.python.org/ftp/python/$PY_VERSION/python-$PY_VERSION-embed-amd64.zip"
  mkdir -p "$TARGET"
  unzip -q -o "python-$PY_VERSION-embed-amd64.zip" -d "$TARGET"
  # enable site-packages (the embeddable build disables it by default)
  sed -i '' 's/^#import site/import site/' "$TARGET/python311._pth"
  grep -q '^Lib\\site-packages' "$TARGET/python311._pth" || printf 'Lib\\site-packages\r\n' >> "$TARGET/python311._pth"
fi

WIN_PY='C:\Python311\python.exe'
if ! wine "$WIN_PY" -m pip --version >/dev/null 2>&1; then
  curl -fsSLO https://bootstrap.pypa.io/get-pip.py
  cp get-pip.py "$TARGET/get-pip.py"
  wine "$WIN_PY" 'C:\Python311\get-pip.py' --no-warn-script-location
  rm -f "$TARGET/get-pip.py"
fi
wine "$WIN_PY" -m pip install --no-warn-script-location "MetaTrader5==$MT5_VERSION" "rpyc==$RPYC_VERSION"
wine "$WIN_PY" -c "import MetaTrader5, rpyc, numpy; print('Windows Python OK: MetaTrader5', MetaTrader5.__version__, '| rpyc', rpyc.__version__, '| numpy', numpy.__version__)"
