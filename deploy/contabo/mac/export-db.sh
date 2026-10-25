#!/usr/bin/env bash
# On the Mac: dump the local database (trades, signals, configs, the owner's risk limits, audit log) for the move to
# the Contabo services server. Stop the Mac bot first so nothing changes during and after the dump:
#   scripts/stop.sh
#   deploy/contabo/mac/export-db.sh          -> dist/trading_mac_<date>.dump
# Then copy it to the server and restore it there (docs/deploy-contabo.md, step 6):
#   scp dist/trading_mac_*.dump root@<server>:/root/
#   deploy/contabo/linux/services.sh restore /root/trading_mac_<date>.dump
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$ROOT"
mkdir -p dist
out="dist/trading_mac_$(date -u +%Y%m%d_%H%M).dump"
docker compose exec -T postgres pg_dump -U bot -d trading -Fc > "$out.tmp"
mv "$out.tmp" "$out"
echo "wrote $out ($(du -h "$out" | cut -f1))"
