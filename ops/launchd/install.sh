#!/usr/bin/env bash
# Install / remove the launchd user agents for the bridge and the bot (OWNER-RUN).
#   ops/launchd/install.sh install [bridge|bot|all]
#   ops/launchd/install.sh uninstall [bridge|bot|all]
set -euo pipefail
PROJECT="$(cd "$(dirname "$0")/../.." && pwd)"
AGENTS="$HOME/Library/LaunchAgents"
ACTION="${1:-install}"
WHICH="${2:-all}"
mkdir -p "$AGENTS" "$PROJECT/logs"

names=()
[[ "$WHICH" == "all" || "$WHICH" == "bridge" ]] && names+=(bridge)
[[ "$WHICH" == "all" || "$WHICH" == "bot" ]] && names+=(bot)

for n in "${names[@]}"; do
  label="com.tradingbot.$n"
  dest="$AGENTS/$label.plist"
  launchctl bootout "gui/$UID/$label" 2>/dev/null || true
  if [[ "$ACTION" == "install" ]]; then
    sed "s|__PROJECT__|$PROJECT|g" "$PROJECT/ops/launchd/$label.plist" > "$dest"
    launchctl bootstrap "gui/$UID" "$dest"
    echo "installed and started $label"
  else
    rm -f "$dest"
    echo "removed $label"
  fi
done
