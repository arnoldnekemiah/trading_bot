# MT5 trading bot (Exness demo, macOS)

A Python bot that runs one quiet-range strategy on forex majors and BTCUSD against an Exness MT5 **demo** account.
The owner controls it from a Streamlit dashboard and Telegram. Spec: [docs/PRD.md](docs/PRD.md). Rules for Claude
Code: [CLAUDE.md](CLAUDE.md).

```
MT5 for Mac (Wine) ── Windows Python + MetaTrader5 ── rpyc :18812 ──┐
                                                                    │
                     bot (macOS, .venv)  ── Redis bus ── API (FastAPI, Docker :8000) ── Dashboard (Streamlit :8501)
                          │                    └──────── Telegram process (Docker, optional)
                          └── Postgres (Docker :5433)
```

- Only the bot talks to MT5. The API, dashboard and Telegram read Postgres/Redis and send commands over Redis.
- The bot **always boots in Off**. Approve/Auto stay locked until you set the risk limits in `config/risk.yaml` (or on
  the dashboard Settings page).
- Every order carries SL and TP. Non-demo accounts are refused unless you set `ALLOW_LIVE=true`.

## Status

| Milestone | State |
|---|---|
| M0 repo, Docker, tests | done |
| M1 MT5 client, adapters, bridge scripts | code done and tested on the mock. **You:** install Windows Python in Wine, run the connection and smoke tests |
| M2 data export + window research | tools done. **Waits on:** Exness history |
| M3 backtester + baseline | engine done and tested on synthetic data. **Waits on:** Exness data |
| M4 walk-forward / Monte Carlo / stress | tools done. **Waits on:** M3 baseline |
| M5 execution bot + Telegram | done and tested on the mock. **You:** a week in Watch, then Approve |
| M6 API + dashboard | done. **You:** run it in Docker and drive the bot from it |
| M7 demo forward test | **You** |

Strategy parameters in `config/strategies/quiet_range.yaml` are **placeholders** until M2/M4 research replaces them.

## 1. Mac setup (M0)

```bash
brew install python@3.11
```

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e '.[bridge,api,dashboard,telegram,research,dev]'
```

```bash
cp .env.example .env
```

Fill in `.env`:

- `POSTGRES_PASSWORD`, plus the same password inside `DATABASE_URL`.
- `JWT_SECRET`, generated with `.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- `OWNER_PASSWORD_HASH`, generated with `.venv/bin/python -m api.auth hash`. Paste the whole line it prints.
- `TELEGRAM_*` later.

Docker uses ports **5433/6380** because Homebrew Postgres/Redis already use 5432/6379 on this Mac.

Start Docker Desktop (Settings → Resources: about 4 GB of memory), then:

```bash
docker compose up -d postgres redis
```

```bash
.venv/bin/alembic upgrade head
```

```bash
.venv/bin/pytest
```

In MT5 for Mac:

1. Log in to the Exness **demo** account.
2. Enable Tools → Options → Expert Advisors → **Allow algorithmic trading**. The Algo Trading button turns green.
3. Market Watch → Show All.

## 2. Bridge (M1)

mt5linux 1.x has turned into a container runtime, so the bridge is now a plain **rpyc** server under Windows Python in
MT5's Wine: `bridge/rpyc_server.py`, bound to 127.0.0.1 only. The Mac side, `bot/adapters/mt5_api.py`, ships a small
helper there and exchanges JSON with it.

One-time install. This downloads `python-3.11.9-amd64.exe` from python.org, then installs `MetaTrader5` and
`rpyc==6.0.2` into the Wine prefix:

```bash
bridge/install_windows_python.sh
```

Start the bridge in its own terminal, with MT5 open:

```bash
bridge/start_bridge.sh
```

Set `MT5_BRIDGE=mt5linux` in `.env`, then run the read-only check. It prints the balance, the broker symbol names and
the specs:

```bash
.venv/bin/python scripts/check_connection.py
```

Phase 2 gate. **You run this.** It places and closes one minimum-size DEMO trade, then watches reconnects while you
quit and reopen MT5:

```bash
.venv/bin/python scripts/smoke_trade.py --symbol EURUSD
```

If the rpyc bridge proves unstable, the fallback is the EA file bridge (`bridge/ea/README.md`), then a Parallels VM.

## 3. Research (M2–M4)

```bash
.venv/bin/python -m research.export_history --start 2023-01-01 --timeframes M1,M5
```

```bash
.venv/bin/python -m research.windows
```

```bash
.venv/bin/python -m research.run_backtest --risk-pct 1.0 --commission 3.5 --montecarlo --save "baseline v1"
```

```bash
.venv/bin/python -m research.run_backtest --synthetic --risk-pct 1.0
```

- `research.windows` ranks the quiet windows per symbol and writes them to `research/reports/`.
- `run_backtest` with `--save` keeps the run for the dashboard's Backtest vs live page. `--risk-pct` and `--commission`
  are research assumptions you choose.
- The `--synthetic` run is a plumbing check only; the numbers mean nothing.
- Walk-forward (`research/walkforward.py`) keeps the last 12 months untouched. Call `holdout_eval` once, at the end.
- Monte Carlo is in `research/montecarlo.py`. Spread, rollover and news-day stress tests are in `research/stress.py`.

## 4. Run the bot, API and dashboard (M5–M6)

```bash
docker compose up -d --build
```

```bash
.venv/bin/python -m bot.main
```

Then:

- Dashboard: http://127.0.0.1:8501. Log in with `OWNER_USERNAME` and your password.
- API docs: http://127.0.0.1:8000/docs.
- Telegram (after setting `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID`):

  ```bash
  docker compose --profile telegram up -d telegram
  ```

  Commands: `/status /off /watch /approve /auto /closeall`. Approvals arrive with Yes/No buttons. It also alerts if
  the bot heartbeat goes stale.

Keep the bridge and the bot alive with launchd: they restart if they die, and the bot still boots in Off.

```bash
ops/launchd/install.sh install all
```

Keep the Mac awake during trading windows (on power, sleep disabled):

```bash
caffeinate -dis
```

### Try everything without MT5

`MT5_BRIDGE=mock` replays a synthetic market. `MOCK_SPEED=60` means one simulated minute per second.
`MOCK_START=21:45` starts just before the placeholder 22:00 window.

```bash
MT5_BRIDGE=mock MOCK_SPEED=60 MOCK_START=21:45 .venv/bin/python -m bot.main
```

## Layout

| Path | What |
|---|---|
| `bot/adapters/` | `mock` (replay broker), `mt5_api` (rpyc bridge + native), `ea_files` stub. The only place MT5 is imported |
| `bot/mt5_client.py` | Connection and backoff, demo guard, symbol suffix resolver, serialized and logged calls (FR-1 to FR-3) |
| `bot/strategies/` | Plug-in interface + `quiet_range` (FR-4) |
| `bot/risk.py` | Sizing (rounds down) and limits (FR-8 to FR-10); shared with the backtester |
| `bot/orders.py` | SL/TP mandatory, filling fallback, bounded retries, break-even/trailing (FR-11 to FR-13) |
| `bot/modes.py` | Off/Watch/Approve/Auto, boots Off, audited (FR-5) |
| `bot/reconciler.py`, `bot/paper.py` | Broker vs DB reconciliation (FR-6); Watch-mode paper trades |
| `bot/engine.py`, `bot/main.py` | The loop: commands, heartbeat (FR-7), fallbacks, strategies, management |
| `bot/bus.py` | Redis keys, commands, acks, events (FR-15) |
| `bot/alerts.py` | Telegram process + heartbeat watchdog (FR-24) |
| `db/` | SQLAlchemy models, Alembic migrations, repository (FR-14) |
| `api/` | FastAPI: JWT login, REST, WebSocket, audit (FR-16 to FR-18) |
| `dashboard/` | Streamlit: Live, Analytics, Journal, Settings, Backtest vs live (FR-19 to FR-23) |
| `research/` | Export, window ranking, backtester, walk-forward, Monte Carlo, stress |
| `scripts/` | `check_connection.py` (read-only), `smoke_trade.py` (owner-run) |
| `bridge/`, `ops/launchd/` | Wine bridge scripts; launchd agents |

## Open decisions (from the PRD)

| Decision | Interim default |
|---|---|
| Symbols | EURUSD, GBPUSD, USDJPY + BTCUSD |
| Account type | Whichever you open; costs come from the symbol specs and `--commission` |
| Risk limits | `null`, so Approve/Auto stay locked |
| News source | `config/news.csv` + free weekly calendar feed (`news.feed` in risk.yaml) |
| Telegram / Mac off | Your chat id only. Mac off means no trading; broker SL/TP protect open positions; the bot boots Off afterwards |
