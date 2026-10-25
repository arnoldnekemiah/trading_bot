# Running the bot on a Windows VPS (PRD Phase 9 preparation)

> For Contabo (or any host with a separate Linux server for the database and dashboard), follow
> [deploy-contabo.md](deploy-contabo.md) instead: it uses the `deploy/contabo/` scripts and a WireGuard tunnel, with no
> Docker on the Windows node. This page covers a single Windows VPS that runs everything itself.

The bot was built and tested on a Mac through the Wine rpyc bridge (`MT5_BRIDGE=mt5linux`). On Windows the same
code talks to the MetaTrader5 package in-process (`MT5_BRIDGE=native`): `bot/adapters/mt5_api.py` has both
backends and they share `bot/adapters/_mt5_helper.py`, so the calling convention that was fixed for
MetaTrader5 5.0.6231 applies to both. **This runbook was written on the Mac and has not been executed on a
Windows machine yet**: treat the first run as a Phase 2 test again (connection check, read-only order check,
owner-run smoke trade) before any trading mode.

## 1. Prerequisites on the VPS

- Windows Server 2019/2022 or Windows 10/11 x64, 4 GB RAM or more, always on.
- MetaTrader 5 from Exness, installed and logged in to the **demo** account; **Algo Trading** enabled.
- Python 3.11 x64 (python.org installer, "Add to PATH").
- Docker Desktop for Windows (WSL2 backend) for Postgres, Redis, the API and the dashboard, or run Postgres and
  Redis as Windows services and point `DATABASE_URL`/`REDIS_URL` at them.
- Git (to clone the repository) and the Telegram token/chat id from the Mac `.env`.

## 2. Install

```powershell
git clone <your repo> C:\trading-bot
cd C:\trading-bot
python -m venv .venv
.\.venv\Scripts\pip install -e ".[native,api,dashboard,telegram,research,dev]"
.\.venv\Scripts\python scripts\init_env.py --bridge native --login <demo login> --server <Exness server>
```

Then edit `.env`:

- `MT5_BRIDGE=native`
- `MT5_PATH=C:\Program Files\MetaTrader 5\terminal64.exe` (where Exness installed the terminal)
- `MT5_LOGIN`, `MT5_SERVER`, `MT5_PASSWORD` (demo)
- `ALLOW_LIVE=false` until the Phase 9 decision is taken explicitly
- `OWNER_PASSWORD` or `OWNER_PASSWORD_HASH`, `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `COMPOSE_PROJECT_NAME`
- `DISPLAY_TZ` is not needed; the dashboard shows Kampala time by default.

Power: set the Windows power plan to **never sleep** (this replaces `caffeinate` on the Mac).

## 3. Verify before any trading mode

```powershell
.\.venv\Scripts\python scripts\check_connection.py
.\.venv\Scripts\python scripts\check_connection.py --attach-only --order-check EURUSD
.\.venv\Scripts\python scripts\smoke_trade.py --symbol EURUSD      # owner-run: opens and closes 0.01 lots on DEMO
.\.venv\Scripts\pytest                                               # the unit tests also run on Windows
```

`--order-check` must print `retcode 0 DONE`, margin figures and `helper fallbacks 0` (or 1 if the package took
the named-field path). The smoke trade must print `Smoke trade OK`.

## 4. Run

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\start.ps1
powershell -ExecutionPolicy Bypass -File scripts\windows\status.ps1
powershell -ExecutionPolicy Bypass -File scripts\windows\stop.ps1 [-All]
```

`start.ps1` starts Docker Compose, waits for the API, and starts `python -m bot.main`. For auto-restart create a
Scheduled Task named `TradingBot` (Task Scheduler: "Run whether user is logged on or not", trigger At log on,
action `C:\trading-bot\.venv\Scripts\python.exe -m bot.main`, start in `C:\trading-bot`, "If the task fails,
restart every 1 minute"); `start.ps1` then uses the task. The bot boots in Off every time, as on the Mac.

## 5. Access and safety

- The API (8000) and the dashboard (8501) bind to `127.0.0.1` in `docker-compose.yml`. Reach them through an
  SSH or RDP tunnel; never expose them on the VPS's public address (NFR-5).
- Logs: `logs\bot.jsonl` (INFO; `LOG_FILE_LEVEL=DEBUG` logs every MT5 call), `logs\bot.out.log`.
- Everything in CLAUDE.md still holds: demo only unless `ALLOW_LIVE=true` is set by the owner, every order
  carries SL and TP, the bot never leaves Off on its own.

## 6. Differences from the Mac setup

| Mac | Windows VPS |
|---|---|
| `MT5_BRIDGE=mt5linux`, rpyc bridge under Wine (`bridge/`, `ops/run_bridge.sh`) | `MT5_BRIDGE=native`, in-process MetaTrader5; no bridge process |
| `scripts/start.sh`, `ops/supervise.sh`, launchd | `scripts\windows\*.ps1`, Scheduled Task |
| `caffeinate -dis` | power plan: never sleep |
| Docker Desktop for Mac | Docker Desktop for Windows (WSL2) |
