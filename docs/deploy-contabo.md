# Deploying the trading bot to Contabo

This guide moves the bot off the Mac onto two Contabo servers that run 24/7. Do the steps in order. Each one ends
with a check; don't go on until it passes. Budget about 2–3 hours for the first deployment.

```
Internet ──443──> Linux services server (Ubuntu)                  Windows trading node (Windows Server)
                  Caddy (HTTPS) ─> dashboard ─> API                 MT5 terminal (Exness, demo)
                  Telegram service                                   bot (python -m bot.main, ROLE=single)
                  Postgres + Redis  <──── WireGuard tunnel 10.8.0.1 <──> 10.8.0.2 ────┘
```

- **Linux services server:** the database, Redis, the API, the dashboard (HTTPS on your domain) and Telegram.
- **Windows trading node:** MetaTrader 5 and the bot. MT5 is a Windows desktop program, so this server must be
  Windows.
- **The tunnel:** the two servers talk through an encrypted WireGuard tunnel. Postgres and Redis can't be reached
  from the internet at all.

**What this deploys today:** your own bot, as it runs on the Mac (`ROLE=single`, account 1), but always on. Client
accounts come later, on the same two servers; see the last section.

> **Two rules that protect your account**
> 1. **One bot per MT5 account.** Never run the Mac bot and the Contabo bot at the same time on the same account:
>    both would trade. Step 5 stops the Mac before the node starts.
> 2. **One Telegram service per bot token.** Two pollers of the same token make Telegram reject both. Step 5 stops the
>    Mac's Telegram container too.

---

## 0. Before you start

- [ ] **The code is committed and pushed** (`git push`), so the servers can `git clone` it. If you'd rather not use
  git on the servers, `deploy/contabo/mac/package.sh` makes a zip of the working tree (secrets excluded) that you
  can copy over instead.
- [ ] **A domain or subdomain** for the dashboard, e.g. `bot.yourdomain.com`. You need to be able to edit its DNS.
- [ ] **Your Telegram token and chat id**: the values of `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID` in the Mac's `.env`.
- [ ] **Your Exness demo login, password and server**, as used in MT5 on the Mac.
- [ ] **Your home or office IP address** (search "what is my ip"), used to restrict Remote Desktop.

## 1. Order the two servers

Order both in the **same region** (Germany or the UK suit Exness and Uganda alike).

| Server | Contabo product | Operating system | Minimum size |
|---|---|---|---|
| Services | Cloud VPS | Ubuntu 24.04 | 2 vCPU, 4 GB RAM, 50 GB disk |
| Trading node | Cloud VPS (or VDS for dedicated CPU cores) | Windows Server 2022, with the Windows licence add-on | 4 vCPU, 8 GB RAM |

Each MT5 terminal needs about 300–500 MB of RAM, so 8 GB leaves room for client terminals later. If prices or
plan names changed, pick the nearest plan that meets these minimums.

Contabo emails each server's IP address and its root / Administrator password. Also turn on two-factor
authentication for your Contabo customer account.

**Check:**
- `ssh root@<services-ip>` logs in.
- Remote Desktop to `<node-ip>` as `Administrator` logs in. On the Mac, use "Windows App" (formerly Microsoft Remote
  Desktop) from the App Store.

## 2. Point your domain at the services server

At your DNS provider, add an **A record**: `bot.yourdomain.com` → `<services-ip>`.

**Check:** on the Mac, `dig +short bot.yourdomain.com` prints `<services-ip>`. It can take a few minutes.

## 3. Set up the services server

Log in with `ssh root@<services-ip>`, then:

```bash
# 1. Get the code (private repository: add a read-only deploy key first, see below)
apt-get update && apt-get install -y git
git clone git@github.com:arnoldnekemiah/trading_bot.git /opt/trading_bot
cd /opt/trading_bot

# 2. Firewall, Docker, WireGuard, automatic security updates, nightly backups (safe to run again)
sudo deploy/contabo/linux/setup.sh
```

**Private repository:** make a deploy key on the server, then add it in GitHub under the repository's Settings →
Deploy keys → Add (leave "Allow write access" off):

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519 && cat ~/.ssh/id_ed25519.pub
```

**Without git:** copy the zip from `package.sh` with `scp dist/trading-bot-*.zip root@<services-ip>:/opt/`, then
unzip it on the server into `/opt/trading_bot`.

`setup.sh` prints the location of the **Windows node's tunnel file**, `/root/wireguard/windows-node.conf`. You need it
in step 7.

**Check:**
- `ufw status` shows only 22, 80, 443 and 51820/udp open.
- `wg show` shows interface `wg0`.

## 4. Configure and start the services

```bash
cd /opt/trading_bot
deploy/contabo/linux/services.sh init            # creates deploy/contabo/.env with random database/Redis/JWT secrets
nano deploy/contabo/.env                          # fill in the lines below
deploy/contabo/linux/services.sh hash-password    # the dashboard's outer login password
deploy/contabo/linux/services.sh up               # builds and starts everything (first build takes ~5 min)
```

What to fill in, in `deploy/contabo/.env`:

| Key | Value |
|---|---|
| `DOMAIN` | `bot.yourdomain.com` |
| `ACME_EMAIL` | Your email, for certificate notices |
| `OWNER_PASSWORD` | The dashboard's own login password (user `owner`) |
| `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` | Copy from the Mac's `.env`. Leave empty to start without Telegram, and add them after step 5. |
| `S3_*` (optional) | A Contabo Object Storage bucket and keys, for off-server backup copies |

Never change `POSTGRES_PASSWORD` after the first `up`: the database is created with it.

**Check:**
- `deploy/contabo/linux/services.sh ps` lists postgres, redis, api, dashboard and caddy as running (healthy), plus
  telegram if you set a token.
- `https://bot.yourdomain.com` asks for the outer login (`BASIC_AUTH_USER`), then shows the dashboard's own login.
  The dashboard will show "bot offline" until step 8.

## 5. Stop the bot on the Mac

On the Mac, in the project folder:

```bash
scripts/stop.sh              # the bot goes Off (open positions keep their SL/TP at the broker), bridge stops
```

Leave the Mac's Docker running for now: step 6 needs its database. Then quit MetaTrader 5 on the Mac.

## 6. Move your data from the Mac (recommended)

This carries over:
- your strategy settings (which engines and symbols are enabled);
- **your risk limits**;
- your trade history and audit log.

Without it, the server starts from the YAML defaults in `config/`, and you would have to enable strategies and set
your risk limits again.

```bash
# on the Mac
deploy/contabo/mac/export-db.sh                                   # -> dist/trading_mac_<date>.dump
scp dist/trading_mac_*.dump root@<services-ip>:/root/
scripts/stop.sh --all                                             # now stop the Mac's Docker services too (incl. Telegram)

# on the services server
cd /opt/trading_bot
deploy/contabo/linux/services.sh restore /root/trading_mac_<date>.dump   # asks for 'yes'; backs up first
deploy/contabo/linux/services.sh up                                      # (re)starts everything, Telegram included
```

**Check:**
- The dashboard's Settings page shows your strategy and risk versions.
- In Telegram, `/status` answers that the bot is offline (it isn't running yet). An answer at all means the
  Telegram service works.

## 7. Set up the Windows trading node

Connect with Remote Desktop as `Administrator`.

1. **The tunnel file.** On the Mac, run `scp root@<services-ip>:/root/wireguard/windows-node.conf ~/Desktop/`. Copy
   it into the Remote Desktop session (paste the file, or use a shared folder) at
   `C:\Users\Administrator\Desktop\windows-node.conf`. It contains a private key, so afterwards delete the copies on
   the Mac and on the server (`rm /root/wireguard/windows-node.conf`).
2. **MetaTrader 5.**
   - Download the Exness MT5 installer from your Exness personal area and install it.
   - Log in to your **demo** account and tick "save password".
   - In Tools → Options → Expert Advisors, tick **Allow algorithmic trading**; the **Algo Trading** button turns
     green.
   - Right-click the MT5 shortcut → Properties and note the path of `terminal64.exe`.
3. **The code.** Either:
   - **git:** install Git for Windows from git-scm.com, then run
     `git clone https://github.com/arnoldnekemiah/trading_bot.git C:\trading-bot`. For a private repository, add a
     deploy key as in step 3, or use a read-only token.
   - **zip:** copy the zip from `package.sh`, then in PowerShell run
     `Expand-Archive C:\Users\Administrator\Desktop\trading-bot-*.zip C:\trading-bot`.
4. **Setup.** Open **PowerShell as Administrator** and run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File C:\trading-bot\deploy\contabo\windows\setup-node.ps1 `
       -WireGuardConfig C:\Users\Administrator\Desktop\windows-node.conf `
       -Mt5Path "C:\Program Files\MetaTrader 5\terminal64.exe" `
       -AllowRdpFrom <your-home-ip>
   ```

   - It asks for `POSTGRES_PASSWORD` and `REDIS_PASSWORD`. Read them on the services server with
     `grep -E '^(POSTGRES|REDIS)_PASSWORD' /opt/trading_bot/deploy/contabo/.env`.
   - It installs Python 3.11, the bot's packages (MetaTrader5 pinned to the tested version) and the WireGuard tunnel
     (as a service, up at every boot).
   - It writes `C:\trading-bot\.env` and creates the **TradingBot** scheduled task.
   - It never starts a trading mode.
   - `-AllowRdpFrom` limits Remote Desktop to your IP. If your IP changes, get back in through the **VNC console** in
     the Contabo control panel and re-run the script with the new IP.
5. **MT5 login in `.env`.** Open `C:\trading-bot\.env` in Notepad and set `MT5_LOGIN` and `MT5_SERVER`, plus
   `MT5_PASSWORD` if you want the bot to be able to log in again after a terminal restart. Keep `ALLOW_LIVE=false`.
6. **Automatic log-on after reboots.** MT5 needs a logged-in desktop. Install Microsoft's **Sysinternals Autologon**
   (learn.microsoft.com/sysinternals/downloads/autologon) and enable it for `Administrator`. It stores the password
   encrypted.
7. **Disconnect, don't sign out.** From now on, leave Remote Desktop by **closing the window (X)**. "Sign out" would
   stop MT5 and the bot.

**Check:** `powershell -ExecutionPolicy Bypass -File C:\trading-bot\deploy\contabo\windows\status.ps1` shows:
- `10.8.0.1:5432` and `:6379` reachable;
- the WireGuard tunnel service Running;
- the TradingBot task Ready;
- `database: ok`.

## 8. First start: prove the order path again, then run

This is a new machine with a different MetaTrader5 setup, so repeat the Phase 2 checks **before** starting the
bot. In PowerShell, in `C:\trading-bot`:

```powershell
.\.venv\Scripts\python scripts\check_connection.py                                  # read-only: account, Algo Trading, specs
.\.venv\Scripts\python scripts\check_connection.py --attach-only --order-check EURUSD  # read-only order check: retcode 0 DONE
.\.venv\Scripts\python scripts\smoke_trade.py --symbol EURUSD --watch-seconds 0     # opens and closes 0.01 lot on DEMO; type yes
```

The smoke trade must end with **"Smoke trade OK."** Then start the bot:

```powershell
Start-ScheduledTask -TaskName TradingBot
powershell -ExecutionPolicy Bypass -File deploy\contabo\windows\status.ps1
```

**Check:**
- `status.ps1` shows `heartbeat …s ago (online), mode off, MT5 connected`, with your demo account and equity.
- Telegram shows "Bot started (mode Off)", and `/status` answers.
- The dashboard shows the bot online.

Only now choose the mode: `/watch` first, then `/approve` or `/auto` when you're ready.

## 9. Reboot test

1. **Node:** in PowerShell, run `Restart-Computer`. After a few minutes, Autologon signs in, the TradingBot task
   starts MT5 and the bot, and Telegram reports "Bot started (mode Off)".
2. **Services server:** run `reboot`. The containers come back by themselves (`restart: unless-stopped`) after the
   tunnel is up.

After any restart **the bot is in Off by design**. It never resumes trading on its own, so switch the mode again.

---

## Everyday operations

| Task | Where | Command |
|---|---|---|
| Health check | Node | `powershell -ExecutionPolicy Bypass -File deploy\contabo\windows\status.ps1` |
| Health check | Services | `deploy/contabo/linux/services.sh ps` |
| Logs | Services | `deploy/contabo/linux/services.sh logs [api\|dashboard\|telegram\|caddy]` |
| Logs | Node | `C:\trading-bot\logs\bot.jsonl` (bot), `logs\supervise.log` (restarts) |
| Stop the bot (Off, positions keep SL/TP) | Node | `powershell -ExecutionPolicy Bypass -File deploy\contabo\windows\stop-bot.ps1` |
| Start the bot | Node | `Start-ScheduledTask -TaskName TradingBot` |
| Update the code | Services **first**, then node | `deploy/contabo/linux/services.sh update`, then `deploy\contabo\windows\update.ps1` (or `-Zip <file>`) |
| Backup now | Services | `deploy/contabo/linux/services.sh backup` (also nightly at 02:30 UTC, 14 days kept) |
| Restore a backup | Services | stop the bot, then `deploy/contabo/linux/services.sh restore /var/backups/trading_bot/<file>.dump` |

**Update order:** services first, because the API container applies database migrations on start, and the bot
waits for the newest migration before it runs.

## Security checklist

- [ ] **SSH keys** on the services server, then password logins off:
  - `ssh-copy-id root@<services-ip>` from the Mac;
  - on the server, set `PasswordAuthentication no` in `/etc/ssh/sshd_config`;
  - `systemctl restart ssh`, then test a new login **before** closing the old session.
- [ ] Remote Desktop restricted to your IP (`-AllowRdpFrom`); Contabo's VNC console is the way back in.
- [ ] Two-factor authentication on the Contabo, GitHub, Exness and Telegram accounts.
- [ ] `deploy/contabo/.env` and `C:\trading-bot\.env` hold secrets. Never commit them (both are git-ignored) and
  never paste them anywhere.
- [ ] The tunnel file is deleted from the Mac and from `/root/wireguard/`.
- [ ] Backups are copied off the server (`S3_*` set to a Contabo Object Storage bucket).
- [ ] `ALLOW_LIVE=false` until you decide otherwise, as the owner.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| Browser shows a certificate error, or the site doesn't load | DNS doesn't point at the services server yet, or port 80/443 is blocked. Check `dig +short <domain>` and `ufw status`, then `services.sh logs caddy`. |
| `status.ps1`: `10.8.0.1` NOT reachable | The tunnel is down. Check the `WireGuardTunnel$trading` service on the node and `wg show` on the server (a recent "handshake" line). UDP 51820 must be open on the server (`ufw status`). |
| Bot log: "waiting for Postgres+schema" | The database isn't at the newest migration. Run `services.sh logs api` on the services server; `services.sh up` re-runs the migrations. |
| Telegram: "Conflict: terminated by other getUpdates request" | Another Telegram service uses the same token, usually the Mac's container. Run `scripts/stop.sh --all` on the Mac. |
| Mode change refused: "Algo Trading is disabled" | Turn on the Algo Trading button in MT5 on the node. |
| Bot not running after a node reboot | Autologon isn't set (step 7.6), or you signed out instead of disconnecting. Log in once; the task starts it. |
| Bot keeps restarting (`logs\supervise.log`) | Read `logs\bot.err.log`. Common causes: a wrong `MT5_PATH`, or MT5 not logged in. |

## Rough monthly cost

- **Linux services server:** a few euros a month.
- **Windows trading node:** a VPS plus Contabo's Windows licence add-on (about €5/month).
- **Object Storage:** a few euros a month.

Prices change, so check contabo.com. Expect well under a third of the AWS estimate in the plan.

## Next: client accounts

Today the node runs **your** bot only (`ROLE=single`). Decided 2026-10-30: the multi-client product (PRD FR-25 to
FR-31) moves to **one Linux server**, with the MT5 terminals under Wine as on the Mac; the Windows node above will be
replaced once the Linux node agent (phase C) exists.

Since phase B, every dashboard login needs a password and an authenticator code. Before updating the services
server to it, add `AUTH_ENC_KEY` to `deploy/contabo/.env` (`openssl rand -base64 32 | tr '+/' '-_'`, quoted) and
never change it afterwards; set `NODE_PUBLIC_KEY` (`python scripts/node_keys.py` on the server) before clients connect
MT5 accounts, and `DASHBOARD_LOCK=open` when the first client needs to log in.

- **Done (phase A):** per-account data, the central signal engine (`ROLE=signal`) and per-account executors
  (`ROLE=executor`), all tested on the mock adapter.
- **Done (phase B):** users with invites, suspension and access end dates; 2FA on every login; the admin and client
  dashboards; Telegram linked per user; client MT5 passwords sealed to the node's key.
- **Still to build before the first tester:**
  - **phase C:** the Linux node agent that starts one Wine MT5 terminal + executor per active client account.
- **Then:** the node switches from `ROLE=single` to the signal engine + executors. Clients log in at
  `https://bot.yourdomain.com` with their own accounts, which replaces the basic-auth lock.
- **Before paying clients or live accounts:**
  - legal advice on licensing (e.g. Uganda's Capital Markets Authority);
  - client terms;
  - Exness's terms on third-party accounts;
  - a live track record.
