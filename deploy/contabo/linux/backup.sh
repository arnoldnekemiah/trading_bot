#!/usr/bin/env bash
# Database backup: a compressed pg_dump to /var/backups/trading_bot (kept BACKUP_KEEP_DAYS days), uploaded to an
# S3-compatible bucket (Contabo Object Storage) when S3_BUCKET is set in deploy/contabo/.env.
# Run nightly by the trading-bot-backup systemd timer (linux/setup.sh); by hand: deploy/contabo/linux/services.sh backup
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$HERE/.env"
COMPOSE=(docker compose -f "$HERE/docker-compose.yml" --env-file "$ENV_FILE")
OUT_DIR="${BACKUP_DIR:-/var/backups/trading_bot}"

env_get() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- | sed -e "s/^'//" -e "s/'$//"; }

mkdir -p "$OUT_DIR"
chmod 700 "$OUT_DIR"
file="$OUT_DIR/trading_$(date -u +%Y%m%d_%H%M).dump"
"${COMPOSE[@]}" exec -T postgres pg_dump -U bot -d trading -Fc > "$file.tmp"
mv "$file.tmp" "$file"
echo "$(date -u '+%F %T') backup: $file ($(du -h "$file" | cut -f1))"

keep="$(env_get BACKUP_KEEP_DAYS)"
find "$OUT_DIR" -name 'trading_*.dump' -mtime +"${keep:-14}" -delete

bucket="$(env_get S3_BUCKET)"
if [ -n "$bucket" ]; then
  docker run --rm -v "$OUT_DIR:/backups:ro" \
    -e AWS_ACCESS_KEY_ID="$(env_get S3_ACCESS_KEY)" -e AWS_SECRET_ACCESS_KEY="$(env_get S3_SECRET_KEY)" \
    -e AWS_DEFAULT_REGION=default \
    amazon/aws-cli s3 cp "/backups/$(basename "$file")" "s3://$bucket/trading_bot/$(basename "$file")" \
    --endpoint-url "$(env_get S3_ENDPOINT)"
  echo "$(date -u '+%F %T') backup: uploaded to s3://$bucket/trading_bot/"
fi
