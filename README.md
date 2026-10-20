# MT5 trading bot (Exness demo, macOS)

A Python bot that runs one quiet-range strategy on forex majors and BTCUSD against an Exness MT5 **demo** account,
controlled from a Streamlit dashboard and Telegram. Spec: [docs/PRD.md](docs/PRD.md) · research results:
[docs/research-report.md](docs/research-report.md) · rules for Claude Code: [CLAUDE.md](CLAUDE.md).

```
MT5 for Mac (Wine) ── Windows Python 3.11 + MetaTrader5 ── rpyc 127.0.0.1:18812 ──┐
                                                                                  │
            bot (macOS .venv, launchd) ── Redis bus ── API (Docker :8000) ── Dashboard (Docker :8501)
                     │                         └─────── Telegram (Docker, when a token is set)
                     └── Postgres (Docker :5433)
```

- The bot **always boots in Off**; only you switch it to Watch / Approve / Auto.
- Every order carries SL and TP at the broker. Non-demo accounts are refused unless `ALLOW_LIVE=true`.
- Only the bot talks to MT5; the API, dashboard and Telegram send commands over Redis, and every change is audited.

## What is already set up on this Mac

| Piece | State |
|---|---|
| Windows Python 3.11.9 + MetaTrader5 5.0.6231 + rpyc 6.0.2 in MT5's Wine (`C:\Python311`) | installed; the bridge helper's calling convention is tested against this MetaTrader5 version (`bridge/install_windows_python.sh` pins it) |
| `.env` | created: bridge `mt5linux`, demo login + server, generated DB password, JWT secret and dashboard password (`OWNER_PASSWORD`) |
| Docker: Postgres 5433, Redis 6380, API 8000, dashboard 8501 | running (`restart: unless-stopped`) |
| Exness history 2023-01 → 2026-10 (M1 + M5, 4 symbols) | exported to `research/data/` |
| Research (windows, walk-forward, holdout, Monte Carlo, stress) | done: **does NOT meet the PRD success criteria** (see below); best parameters in `config/strategies/quiet_range.yaml` for Watch-mode comparison |
| Risk limits (your choice) | 0.5% per trade, 2% daily loss, 10% max drawdown, 1 trade per symbol, 4 total; per-symbol max spreads from the research |
| Bridge + bot | running under `ops/supervise.sh` (restarts either if it exits); bot in **Off**, connected to the demo account |

## What is left for you

1. **Credentials in `.env`** (lines marked `<-- FILL IN`):
   - `MT5_PASSWORD`: your demo trading password (optional while MT5 stays logged in: the bot attaches to the
     terminal's session and only uses the password if the terminal is on another account).
   - `OWNER_PASSWORD`: already generated; change it if you like (it is your dashboard login, user `owner`).
   - Telegram (optional): create a bot with @BotFather, put its token in `TELEGRAM_TOKEN`, send the bot any
     message, then run `.venv/bin/python -m bot.alerts --find-chat-id` (writes `TELEGRAM_CHAT_ID`).
2. **In MT5**, click the **Algo Trading** button (green). Without it the bot refuses Approve/Auto.
3. Start or restart everything:

```bash
scripts/start.sh
```

4. **PRD Phase 2 gate** (once, after any bridge change): the read-only order check, then the smoke trade that opens
   and closes 0.01 lots on the demo account:

```bash
.venv/bin/python scripts/check_connection.py --attach-only --order-check EURUSD
.venv/bin/python scripts/smoke_trade.py --symbol EURUSD
```

Then open http://127.0.0.1:8501, log in as `owner`, and switch to **Watch** (paper signals). The **Signals** page
shows every signal with what the bot did with it and why; **Errors & modes** shows every fall-back to Off.

**Research verdict (read before leaving Watch):** on Exness Standard-account data 2023-01 → 2026-10, the baseline
quiet-range engine loses money in-sample, walk-forward out-of-sample and in the untouched 12-month holdout for all four
symbols (holdout portfolio profit factor 0.38; best in-sample R profit factor per symbol 0.56-0.82 across 256
parameter sets). The PRD gate for Phase 5 is therefore not met: keep the bot in Watch to compare paper signals with the
backtest, and treat Approve/Auto as unproven. Ideas worth testing next are in the report (different windows, a
Raw/Zero account with tighter spreads, trend/breakout engine). Full details:
[docs/research-report.md](docs/research-report.md).

## Everyday commands

```bash
scripts/status.sh
```

```bash
scripts/stop.sh
```

```bash
scripts/start.sh
```

- `start.sh`: Docker services, opens MT5, starts the bridge + bot under `ops/supervise.sh` (auto-restart).
- `status.sh`: Docker, MT5, bridge, bot heartbeat/mode/equity and MT5 link state, database (schema, last mode
  change, last signal, last error), supervisor and launchd agents.
- `stop.sh`: switches the bot to Off and stops it and the bridge (`--all` also stops Docker). Open positions keep their
  broker-side SL/TP.
- Logs: `logs/bot.jsonl` (structured, INFO, daily rotation, gzipped; `LOG_FILE_LEVEL=DEBUG` in `.env` logs every
  MT5 call), `logs/bot.err.log`, `logs/bridge.out.log`, `logs/supervise.log` (restarts and liveness checks).
- A lost MT5 link keeps your mode for `connection_grace_seconds` (risk config, 60 s) before falling back to Off;
  the supervisor restarts a bot whose heartbeat is older than 3 minutes (`bot/liveness.py`).
- Telegram (@neketrader_bot, only your chat is obeyed):
  - `/stop` - stop trading now (mode Off; open trades keep their broker-side SL/TP); `/stop close` - stop and close
    every bot position;
  - `/status`, `/off /watch /approve /auto`, `/closeall`, `/report [days]` (performance PDF, default 7 days);
  - `/plan` - the trade plan: fresh order-block / supply-demand zones with planned entry, SL, TP and lots (chart
    attached). It is also sent on every switch to Watch/Approve/Auto, and a "new zone" message when one forms;
  - approvals arrive with Yes/No buttons; alerts when the bot heartbeat goes stale.

## Performance reports (PDF)

- **After every bot run**: when the bot stops, it writes `reports/sessions/session_<start>_<end>.pdf` and Telegram
  sends the same report.
- **Daily**: Telegram sends the daily summary with a PDF of the day.
- **On demand**: `/report 30` in Telegram, or Analytics → "Build PDF report for this period" on the dashboard.
- **After every research run**: `reports/research/research_<timestamp>.pdf`, the latest also at
  `docs/research-report.pdf`.

Each report has the summary metrics, equity and drawdown, the R distribution, breakdowns by strategy, symbol,
session and weekday, the trade list, and (for live reports) the paper trades from Watch mode and the signal log.

Keep in mind (macOS):

- MT5 must be open and logged in, and the Mac on and on power, during the trading windows (see the report; several are
  around 22:00-23:59 and 03:30-05:30 UTC). The bot holds a `caffeinate -is` assertion while it runs.
- Quitting MT5 kills every Wine process, including the bridge; the supervisor restarts the bridge once MT5 is back.
- Docker Desktop should start at login (Docker Desktop → Settings → General) so the database is there for the bot.

### Auto-start at login (optional)

`scripts/start.sh` runs everything until you log out or restart the Mac. To have macOS start it at login with
launchd (`ops/launchd/`), macOS must let background jobs read this folder: the project is in `~/Documents`, which
privacy protection hides from launchd jobs ("Operation not permitted" in `logs/bot.err.log`). Either:

- System Settings → Privacy & Security → Full Disk Access → `+` → add `/bin/bash` (press Cmd+Shift+G and type the
  path), then run `ops/launchd/install.sh install all`; or
- move the project out of `~/Documents` (e.g. `~/trading-bot`), recreate `.venv` there, and install the agents.

Only one of the supervisor and the launchd agents should run; `scripts/stop.sh` stops both.

Moving the project folder keeps the database because `COMPOSE_PROJECT_NAME=trading_bot` in `.env` fixes the volume
name (`trading_bot_pgdata`): run `scripts/stop.sh --all`, make sure `.env` has that key (`scripts/start.sh` adds it),
move the folder, recreate `.venv` (`pip install -e '.[bridge,api,dashboard,telegram,research,dev]'`), then
`scripts/start.sh` (and `ops/launchd/install.sh install all` if you want launchd).

## Windows VPS (PRD Phase 9 preparation)

The same code runs on a Windows VPS with `MT5_BRIDGE=native` (in-process MetaTrader5, no Wine bridge):
[docs/vps-windows.md](docs/vps-windows.md) is the runbook and `scripts/windows/*.ps1` the start/stop/status
scripts. They were written on this Mac and not yet run on Windows; the Phase 2 checks (connection, read-only order
check, owner-run smoke trade) must be repeated there before any trading mode.

## Study book: Neketrader guide to Forex

`docs/Neketrader-guide-to-Forex.pdf` (about 175 pages, 43 chapters) is a self-contained course for an independent
trader: market basics, MetaTrader 5, fundamentals, technicals, risk, four trading styles, five strategies with exact
rules, real trades and per-year test results, trade management, testing, a trading plan, psychology and a complete
trading day. By design it never mentions this bot (`tests/test_book.py` enforces that). The text lives in
`book/chapters/*.md`; figures and tables are generated by `book/figures.py` and `book/tables.py`, and the teaching-only
strategies (trend pullback, range reversal) in `book/strategies.py` are not used for trading. Rebuild it after new
data or a new research run (a few minutes on first run, backtests are cached in `book/.cache`; it reads only
`research/data` and `research/reports`, never MT5):

    .venv/bin/python -m book.build

## Optional checks

Read-only connection check (balance, symbol names, specs):

```bash
.venv/bin/python scripts/check_connection.py
```

Read-only order check (the terminal validates a minimum-size request and reports margin; nothing is sent). This is
the only trade-family call a Claude session may run; `--attach-only` never logs in, it attaches to the terminal:

```bash
.venv/bin/python scripts/check_connection.py --attach-only --order-check EURUSD
```

PRD Phase 2 gate, run by you: opens and closes one minimum-size **demo** trade, then watches reconnects while you quit
and reopen MT5:

```bash
.venv/bin/python scripts/smoke_trade.py --symbol EURUSD
```

## Research again (new data or new ideas)

```bash
.venv/bin/python -m research.export_history --symbols XAUUSD,GBPUSD --start 2023-01-01 --timeframes M1,M5
```

```bash
.venv/bin/python -u -m research.run_research --symbols XAUUSD,GBPUSD --write-config --save-db
```

Engines compared by the lab (all share the live bot's sizing, risk guards and exit code):

| Engine | Idea | Timeframe |
|---|---|---|
| `order_block` | last opposite candle before an impulse that breaks structure; first return to it | M15 |
| `supply_demand` | base of small candles + explosive leg-out; first return to the fresh zone | M15 |
| `session_breakout` | close beyond the Asian range (00:00-07:00 UTC) in the London morning | M15 |
| `quiet_range` | fade the edges of the quietest hour's range (the PRD baseline) | M5 |

- The export is read-only. MT5's "Max bars in chart" (100,000 by default) caps how far back the terminal serves
  history; raise it in Tools → Options → Charts for multi-year exports.
- `run_research` backtests every grid combination (`research/grids.py`), walk-forward tests each engine (12 m train /
  3 m test), chooses the engine per symbol on out-of-sample results only, checks the last 12 months (holdout) as
  validation, runs Monte Carlo and spread stress, and writes the PDF. Every backtest is cached in
  `research/reports/lab_results.parquet`; `--from-results <file>` re-runs the analysis from the cache in seconds, so
  decide on writing after reading the PDF. `--write-config` enables ONLY the symbols that pass (the other engines get
  `symbols: []`), writes their per-symbol overrides and max spreads (never the limits, which are yours); `--save-db`
  saves them as new config versions (your dashboard-edited limits survive), one FR-23 baseline run per live engine,
  and tells the running bot to reload. `--quick` is a plumbing check (2 combinations) that touches nothing.
  `research/holdout_looks.json` counts how often each holdout has been evaluated: after the first look it is
  validation, not out-of-sample.
- Enabling symbols by hand: `scripts/enable_strategy.py order_block XAUUSD --from-yaml --max-spread XAUUSD=300`
  (a newly enabled symbol needs a max spread, your value; `--from-yaml` copies the lab's overrides).
- News: the live bot uses Forex Factory's weekly calendar and archives every week it fetches to
  `research/data/news/forexfactory.csv`, which future backtests can use.
- `research.run_backtest --synthetic --risk-pct 1.0` is a plumbing check on synthetic data (numbers mean nothing).

## Try everything without MT5

```bash
MT5_BRIDGE=mock MOCK_SPEED=60 MOCK_START=21:45 .venv/bin/python -m bot.main
```

`MT5_BRIDGE=mock` replays a synthetic market at 60x speed; use a separate database if you do this next to the real
setup.

## Development

```bash
.venv/bin/pytest
```

```bash
.venv/bin/ruff check .
```

| Path | What |
|---|---|
| `bot/adapters/` | `mock` (replay broker), `mt5_api` (rpyc bridge + native), `ea_files` stub. Only place MT5 is imported |
| `bot/mt5_client.py` | Connection + backoff, demo guard, symbol suffix resolver, serialized and logged calls (FR-1 to FR-3) |
| `bot/strategies/` | Plug-in interface + `quiet_range` (FR-4) |
| `bot/risk.py` | Sizing (rounds down) and limits (FR-8 to FR-10); shared with the backtester |
| `bot/orders.py` | SL/TP mandatory, filling fallback, bounded retries, break-even/trailing (FR-11 to FR-13) |
| `bot/modes.py` | Off/Watch/Approve/Auto, boots Off, audited (FR-5) |
| `bot/reconciler.py`, `bot/paper.py` | Broker vs DB reconciliation (FR-6); Watch-mode paper trades |
| `bot/engine.py`, `bot/main.py` | The loop: commands, heartbeat (FR-7), fallbacks, strategies, management |
| `bot/bus.py` | Redis keys, commands, acks, events (FR-15) |
| `bot/alerts.py` | Telegram process + heartbeat watchdog (FR-24) |
| `bot/liveness.py` | Heartbeat check used by `ops/supervise.sh` to restart a hung bot |
| `db/` | SQLAlchemy models, Alembic migrations, repository (FR-14) |
| `api/` | FastAPI: JWT login, REST, WebSocket, audit (FR-16 to FR-18) |
| `dashboard/` | Streamlit: Live, Analytics, Journal, Signals, Errors & modes, Settings, Backtest vs live (FR-19 to FR-23) |
| `research/` | Export, window ranking, event-driven backtester, walk-forward, Monte Carlo, stress, `run_research` |
| `scripts/` | `start/stop/status.sh`, `init_env.py`, `check_connection.py` (`--order-check`), `smoke_trade.py`, `enable_strategy.py`, `windows/*.ps1` |
| `bridge/`, `ops/` | Wine bridge install/start; `supervise.sh`; launchd agents and their wrappers |

The EA file bridge (`bridge/ea/README.md`) is a documented fallback only; the rpyc bridge works on this Mac.
