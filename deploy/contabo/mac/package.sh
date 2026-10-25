#!/usr/bin/env bash
# On the Mac: zip the code for a server that cannot `git clone` (private repository without a token):
#   deploy/contabo/mac/package.sh            -> dist/trading-bot-<date>-<commit>.zip
# The zip holds every tracked file plus new files that are not git-ignored, so uncommitted work is included while
# secrets (.env), the virtualenv, logs, research data and reports never are (.gitignore).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$ROOT"
mkdir -p dist
out="dist/trading-bot-$(date -u +%Y%m%d_%H%M)-$(git rev-parse --short HEAD).zip"
git ls-files -co --exclude-standard -z | xargs -0 zip -q "$out"
if unzip -l "$out" | awk '{print $4}' | grep -qE '(^|/)\.env$'; then
  rm -f "$out"; echo "refusing: a .env file ended up in the zip"; exit 1
fi
echo "wrote $out ($(du -h "$out" | cut -f1)); copy it to the server (RDP drive or scp)"
