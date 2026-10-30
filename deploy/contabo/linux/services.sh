#!/usr/bin/env bash
# Everyday commands for the services server (run from anywhere in the repository):
#   deploy/contabo/linux/services.sh init            create deploy/contabo/.env with random secrets (once)
#   deploy/contabo/linux/services.sh hash-password   set BASIC_AUTH_HASH (the dashboard's outer login)
#   deploy/contabo/linux/services.sh up              build and start everything (Telegram too if a token is set)
#   deploy/contabo/linux/services.sh update          git pull, rebuild, restart (migrations run on API start)
#   deploy/contabo/linux/services.sh ps | logs [service] | down | restart [service]
#   deploy/contabo/linux/services.sh backup          database dump now (also nightly by the systemd timer)
#   deploy/contabo/linux/services.sh restore FILE    replace the database with a dump (e.g. from the Mac)
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"   # deploy/contabo
ROOT="$(cd "$HERE/../.." && pwd)"
ENV_FILE="$HERE/.env"
COMPOSE=(docker compose -f "$HERE/docker-compose.yml" --env-file "$ENV_FILE")

env_get() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- | sed -e "s/^'//" -e "s/'$//"; }

env_set() {  # env_set KEY VALUE  (single-quoted, so $ in hashes stays literal for Compose)
  local key=$1 value=$2 tmp
  tmp="$(mktemp)"
  if grep -qE "^$key=" "$ENV_FILE"; then
    awk -v k="$key" -v v="'$value'" 'BEGIN{FS=OFS="="} $1==k {print k "=" v; next} {print}' "$ENV_FILE" > "$tmp"
  else
    cat "$ENV_FILE" > "$tmp"; echo "$key='$value'" >> "$tmp"
  fi
  cat "$tmp" > "$ENV_FILE" && rm -f "$tmp"
}

need_env() { [ -f "$ENV_FILE" ] || { echo "no $ENV_FILE: run '$0 init' first"; exit 1; }; }

profiles() {
  if [ -n "$(env_get TELEGRAM_TOKEN)" ] && [ -n "$(env_get TELEGRAM_CHAT_ID)" ]; then echo "--profile telegram"; fi
}

cmd="${1:-help}"
shift || true
case "$cmd" in
  init)
    if [ -f "$ENV_FILE" ]; then echo "$ENV_FILE exists; keeping it"; exit 0; fi
    cp "$HERE/services.env.example" "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    for k in POSTGRES_PASSWORD REDIS_PASSWORD; do env_set "$k" "$(openssl rand -hex 24)"; done
    env_set JWT_SECRET "$(openssl rand -hex 32)"
    env_set AUTH_ENC_KEY "$(openssl rand -base64 32 | tr '+/' '-_')"
    echo "created $ENV_FILE with random POSTGRES_PASSWORD, REDIS_PASSWORD, JWT_SECRET and AUTH_ENC_KEY"
    echo "now edit it: DOMAIN, ACME_EMAIL, OWNER_PASSWORD, TELEGRAM_TOKEN/CHAT_ID; then '$0 hash-password'"
    ;;
  hash-password)
    need_env
    read -r -s -p "Password for the dashboard's outer login (user $(env_get BASIC_AUTH_USER)): " pw; echo
    [ -n "$pw" ] || { echo "empty password"; exit 1; }
    hash="$(docker run --rm caddy:2 caddy hash-password --plaintext "$pw")"
    env_set BASIC_AUTH_HASH "$hash"
    echo "BASIC_AUTH_HASH set; apply with '$0 up'"
    ;;
  up)
    need_env
    # shellcheck disable=SC2046
    "${COMPOSE[@]}" $(profiles) up -d --build
    "${COMPOSE[@]}" $(profiles) ps
    echo "dashboard: https://$(env_get DOMAIN)"
    ;;
  update)
    need_env
    git -C "$ROOT" pull --ff-only
    # shellcheck disable=SC2046
    "${COMPOSE[@]}" $(profiles) up -d --build
    ;;
  ps) need_env; "${COMPOSE[@]}" --profile telegram ps ;;
  logs) need_env; "${COMPOSE[@]}" --profile telegram logs --tail 200 -f "$@" ;;
  restart) need_env; "${COMPOSE[@]}" --profile telegram restart "$@" ;;
  down) need_env; "${COMPOSE[@]}" --profile telegram down ;;
  backup) "$HERE/linux/backup.sh" ;;
  restore)
    need_env
    dump="${1:?usage: $0 restore FILE.dump}"
    [ -f "$dump" ] || { echo "no such file: $dump"; exit 1; }
    echo "This REPLACES the database with $dump. Stop the Windows bot first. Type 'yes' to continue:"
    read -r answer; [ "$answer" = "yes" ] || { echo "cancelled"; exit 1; }
    "$HERE/linux/backup.sh"   # a safety copy of what is there now
    "${COMPOSE[@]}" --profile telegram stop api dashboard telegram || true
    "${COMPOSE[@]}" up -d postgres redis
    until "${COMPOSE[@]}" exec -T postgres pg_isready -U bot -d trading >/dev/null 2>&1; do sleep 1; done
    # an empty schema first: a dump from an older revision must not meet tables a newer migration created
    "${COMPOSE[@]}" exec -T postgres psql -U bot -d trading -v ON_ERROR_STOP=1 \
      -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
    "${COMPOSE[@]}" exec -T postgres pg_restore -U bot -d trading --no-owner --exit-on-error < "$dump"
    # shellcheck disable=SC2046
    "${COMPOSE[@]}" $(profiles) up -d   # the API container migrates the restored schema to the newest revision
    echo "restored $dump"
    ;;
  *)
    sed -n '2,10p' "$0"
    ;;
esac
