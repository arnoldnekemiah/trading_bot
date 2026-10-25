#!/usr/bin/env bash
# One-time setup of the Linux services server (Contabo Cloud VPS, Ubuntu 24.04), run as root from the repository:
#   sudo deploy/contabo/linux/setup.sh
# Optional environment: SSH_PORT (default 22), WG_PORT (51820), WG_SUBNET (10.8.0), PUBLIC_IP (auto-detected).
#
# What it does (safe to run again; existing keys and configs are kept):
#   1. security updates on, base packages, 2 GB swap if the server has none;
#   2. firewall (ufw): SSH, 80, 443 and the WireGuard port only; fail2ban for SSH;
#   3. Docker Engine + Compose plugin (Docker's official apt repository);
#   4. WireGuard: this server is 10.8.0.1; it writes the Windows trading node's tunnel config to
#      /root/wireguard/windows-node.conf (copy it to the node, import it, then delete the copy);
#   5. Docker starts after the tunnel (Postgres/Redis publish on the tunnel address only);
#   6. a nightly database backup (systemd timer, 02:30 UTC).
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "run as root: sudo $0"; exit 1; }
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
SSH_PORT="${SSH_PORT:-22}"
WG_PORT="${WG_PORT:-51820}"
WG_SUBNET="${WG_SUBNET:-10.8.0}"
export DEBIAN_FRONTEND=noninteractive

step() { echo; echo "== $*"; }

step "packages and automatic security updates"
apt-get update -q
apt-get upgrade -yq
apt-get install -yq ca-certificates curl gnupg ufw fail2ban unattended-upgrades wireguard wireguard-tools git
dpkg-reconfigure -f noninteractive unattended-upgrades
timedatectl set-timezone UTC

if ! swapon --show | grep -q .; then
  step "2 GB swap file (Docker image builds need the headroom)"
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

step "firewall: SSH ($SSH_PORT), HTTP, HTTPS, WireGuard ($WG_PORT/udp)"
ufw default deny incoming
ufw default allow outgoing
ufw allow "$SSH_PORT/tcp"
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow "$WG_PORT/udp"
ufw --force enable
systemctl enable --now fail2ban

if ! command -v docker >/dev/null; then
  step "Docker Engine"
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -yq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker

step "WireGuard tunnel (this server ${WG_SUBNET}.1, Windows node ${WG_SUBNET}.2)"
install -d -m 700 /etc/wireguard /root/wireguard
if [ ! -f /etc/wireguard/wg0.conf ]; then
  umask 077
  wg genkey | tee /etc/wireguard/server.key | wg pubkey > /etc/wireguard/server.pub
  wg genkey | tee /root/wireguard/node.key | wg pubkey > /root/wireguard/node.pub
  PUBLIC_IP="${PUBLIC_IP:-$(ip -4 route get 1.1.1.1 | awk '{for (i = 1; i < NF; i++) if ($i == "src") print $(i + 1)}')}"
  cat > /etc/wireguard/wg0.conf <<EOF
[Interface]
Address = ${WG_SUBNET}.1/24
ListenPort = ${WG_PORT}
PrivateKey = $(cat /etc/wireguard/server.key)

[Peer]
# Windows trading node
PublicKey = $(cat /root/wireguard/node.pub)
AllowedIPs = ${WG_SUBNET}.2/32
EOF
  cat > /root/wireguard/windows-node.conf <<EOF
[Interface]
PrivateKey = $(cat /root/wireguard/node.key)
Address = ${WG_SUBNET}.2/32

[Peer]
PublicKey = $(cat /etc/wireguard/server.pub)
Endpoint = ${PUBLIC_IP}:${WG_PORT}
AllowedIPs = ${WG_SUBNET}.1/32
PersistentKeepalive = 25
EOF
  rm -f /root/wireguard/node.key
  echo "Windows node tunnel config: /root/wireguard/windows-node.conf (contains a private key: delete after import)"
fi
systemctl enable --now wg-quick@wg0

step "Docker waits for the tunnel (Postgres/Redis bind to ${WG_SUBNET}.1)"
install -d /etc/systemd/system/docker.service.d
cat > /etc/systemd/system/docker.service.d/10-wireguard.conf <<EOF
[Unit]
After=wg-quick@wg0.service
Wants=wg-quick@wg0.service
EOF
systemctl daemon-reload

step "nightly database backup (02:30 UTC)"
cat > /etc/systemd/system/trading-bot-backup.service <<EOF
[Unit]
Description=Trading bot database backup
After=docker.service

[Service]
Type=oneshot
ExecStart=${ROOT}/deploy/contabo/linux/backup.sh
EOF
cat > /etc/systemd/system/trading-bot-backup.timer <<EOF
[Unit]
Description=Nightly trading bot database backup

[Timer]
OnCalendar=*-*-* 02:30:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now trading-bot-backup.timer

step "done"
echo "Next: deploy/contabo/linux/services.sh init   (then edit deploy/contabo/.env)"
echo "      deploy/contabo/linux/services.sh hash-password"
echo "      deploy/contabo/linux/services.sh up"
echo "WireGuard config for the Windows node: /root/wireguard/windows-node.conf"
