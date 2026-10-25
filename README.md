# MT5 trading bot (Exness demo, macOS)

A Python bot with plug-in strategy engines (the research lab currently enables one: an Asian-range breakout on
XAUUSD) trading an Exness MT5 **demo** account, controlled from a Streamlit dashboard and Telegram. Spec: [docs/PRD.md](docs/PRD.md) · research results:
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
| Research (4 engines x 4 symbols, walk-forward, holdout, Monte Carlo, stress; 2026-10-20) | done: only `session_breakout` on XAUUSD holds up out of sample and is enabled; every other engine is off (verdict below) |
| Volume profile engine (`bot/strategies/volume_profile.py`; 2026-10-25) | added and tested in the same walk-forward/holdout comparison (`--from-results research/reports/lab_results.parquet --also-results research/reports/lab_results_vp.parquet`): it also holds up on USDJPY (breakout + POC bounce, 3R; 32 out-of-sample and 14 holdout trades, a small sample). **Not enabled**: `config/strategies/volume_profile.yaml` has no symbols until you decide (add `--write-config --save-db` to that command) |
| Risk limits (your choice) | 0.5% per trade, 2% daily loss, 10% max drawdown, 1 trade per symbol, 4 total; max spreads XAUUSD 300, GBPUSD 18, EURUSD 15, USDJPY 17, BTCUSD 7704 points; 60 s connection grace |
| Bridge + bot | running under `ops/supervise.sh` (restarts either if it exits, restarts a hung bot); the bot boots in **Off** |

## What is left for you

- **Credentials in `.env`** (lines marked `<-- FILL IN`): `MT5_PASSWORD` (optional while MT5 stays logged in: the bot
  attaches to the terminal's session), `OWNER_PASSWORD` (dashboard login, user `owner`), and Telegram
  (`TELEGRAM_TOKEN` from @BotFather, then `.venv/bin/python -m bot.alerts --find-chat-id` writes `TELEGRAM_CHAT_ID`).
- The steps below: prove the order path once, run Watch, then Approve, then Auto.

## Run the bot and let it trade

The bot only ever trades signals from an engine that is enabled for a symbol, inside that engine's session, and
only in Approve or Auto. There is no "trade now" command: you choose the mode, the engine chooses the trades, and
every order carries SL and TP at the broker.

1. **Start everything** (Docker services, MT5, bridge, bot) and check it:

```bash
scripts/start.sh
scripts/status.sh
```

   `status.sh` must show MT5 running, the bridge listening, the bot online with MT5 connected, `postgres: ok` and no
   `risk settings missing`. The bot always boots in **Off**.

2. **In MT5**: logged in to the demo account, **Algo Trading** button green. Without it the bot refuses Approve/Auto.

3. **Prove the order path once** (and again after any bridge or MetaTrader5 change): the read-only order check, then
   the smoke trade that opens and closes 0.01 lots on the demo account. Run it with the bot in Off (the bot reports
   the smoke position as "manual"), on a symbol whose market is open (forex: Sunday 22:00 to Friday 21:00 UTC;
   crypto symbols all week):

```bash
.venv/bin/python scripts/check_connection.py --attach-only --order-check EURUSD
.venv/bin/python scripts/smoke_trade.py --symbol EURUSD
```

   Expect `order_check OK`, then `open: OrderOutcome(ok=True, retcode=10009 ...)`, `close: ...ok=True` and
   `Smoke trade OK`.

4. **Know what is enabled and when it trades.** After the 2026-10-20 lab only `session_breakout` on **XAUUSD** is
   enabled: the Asian range until 08:00 London time, an entry on the first close beyond it until 09:00 London, an ATR
   stop, a 1.5R target, a time exit at 16:00 London, at most one trade per symbol per day. Every other engine has
   `symbols: []`. The dashboard **Settings** page shows the active config versions. To enable or disable a symbol by
   hand (your decision; `--from-yaml` copies the lab's parameters from `config/strategies/<engine>.yaml`):

```bash
.venv/bin/python scripts/enable_strategy.py session_breakout XAUUSD --from-yaml --max-spread XAUUSD=300
.venv/bin/python scripts/enable_strategy.py order_block --off
```

   A newly enabled symbol needs a max spread (points) in the risk config or the bot refuses Approve/Auto; the
   research report suggests one per symbol. The running bot reloads the new version at once.

5. **Choose the mode** on the dashboard Live page (http://127.0.0.1:8501, user `owner`) or in Telegram:
   - `/watch`: analyses every closed candle and records paper trades, sends no orders. Run this first for a few
     sessions and compare on the **Backtest vs live** page.
   - `/approve`: every signal arrives on Telegram and the Live page with Yes/No buttons and a 5-minute window
     (`approval_timeout_seconds`). On Yes the bot re-checks the price (`max_entry_drift_r`), sizes the order at the
     price of now with the signal's SL/TP, and sends it.
   - `/auto`: signals are sent without asking, within the risk limits.
   On every switch, config reload and reconnect the bot re-checks Algo Trading and the risk settings and falls back
   to Off, with the reason, when they lapse.

6. **Sizing and limits** live in `config/risk.yaml`; the active version is the one in the database (edit it on
   Settings, every save is a new version). Lots come from 0.5% of equity over the SL distance; 2% daily loss and 10%
   drawdown force Off; max 1 open trade per symbol and 4 in total; per-symbol max spread; news blackout 30 minutes
   around high-impact events; forex weekend rule; no crypto entries held over rollover.

7. **When "nothing trades"**, read the dashboard **Signals** page (every signal with its status and reason: paper,
   blocked, pending, expired, failed, filled), **Errors & modes** (every fall-back to Off with its reason) or
   `scripts/status.sh` (last signal, last error, last mode change). The usual reasons: outside the engine's session,
   no signal yet (the XAUUSD engine produced about one trade a month in the holdout), spread above the cap, already
   traded that symbol today, news blackout, weekend rule, Algo Trading off, a risk setting missing.

8. **Test the whole path on demand** with one owner-triggered trade through the bot's own pipeline (risk checks,
   sizing, SL/TP, journal, Telegram messages, reconciliation, a 30-minute time exit), on a symbol whose market is
   open and that has a max spread in the risk config:

```
/trade EURUSD buy
/trade BTCJPY sell 50000
```

   In Approve the request arrives with Yes/No like any signal; in Auto it is sent at once; Off and Watch refuse it.
   The stop is the given number of points, else 0.25% of the price (at least 300 points and 3 spreads); the target
   is 1R. The journal records it under the strategy `manual`.

9. **Stop or pause**: `/stop` (mode Off, open trades keep their broker-side SL/TP), `/stop close` (also closes every
   bot position), `/closeall`, or `scripts/stop.sh`. A restart always comes back in Off.

Keep the Mac on, on power and awake during the trading window (the bot holds a `caffeinate -dis` assertion while it
runs) and MT5 open and logged in. A lost MT5 link keeps your mode for 60 s (`connection_grace_seconds`), then the bot
falls back to Off and tells you.

**Research verdict (2026-10-20 lab, 4,160 backtests):** on Exness Standard-account data 2023-01 → 2026-10, only
XAUUSD holds up out of sample, with the session-breakout engine on the London clock (walk-forward 109 trades,
profit factor 1.10, +5.8R; holdout 12 trades, +10.4R), and the PRD criteria pass on it alone. GBPUSD, EURUSD and
USDJPY are negative out of sample with every engine and are off; the quiet-range baseline loses everywhere. The
evidence is thin (three of six walk-forward folds negative, twelve holdout trades): treat it as a forward-test
configuration, run Watch first and compare on the Backtest vs live page. Full details:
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
  - `/trade SYMBOL buy|sell [stop points]` - one test trade through the bot's pipeline (Approve: Yes/No first;
    Auto: sent at once; Off/Watch: refused);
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

- MT5 must be open and logged in, and the Mac on and on power, during the trading window (XAUUSD: 08:00-16:00
  London time). The bot holds a `caffeinate -dis` assertion while it runs.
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

## Deploy to Contabo (always-on hosting)

[docs/deploy-contabo.md](docs/deploy-contabo.md) is the step-by-step guide: a Linux services server (Postgres,
Redis, API, dashboard over HTTPS, Telegram, nightly backups) and a Windows trading node (MT5 + the bot), joined by a
WireGuard tunnel. The files are in `deploy/contabo/` (`linux/setup.sh`, `linux/services.sh`, `windows/setup-node.ps1`,
`mac/export-db.sh` to move this Mac's database). Never run the Mac bot and the Contabo bot on the same MT5 account.

## Windows VPS (PRD Phase 9 preparation)

The same code runs on a Windows VPS with `MT5_BRIDGE=native` (in-process MetaTrader5, no Wine bridge):
[docs/vps-windows.md](docs/vps-windows.md) is the runbook and `scripts/windows/*.ps1` the start/stop/status
scripts. They were written on this Mac and not yet run on Windows; the Phase 2 checks (connection, read-only order
check, owner-run smoke trade) must be repeated there before any trading mode.

## Multi-client product (in progress, PRD FR-25 to FR-31)

The bot is being turned into a hosted product: one central **signal engine** publishes signals, and each client's
MT5 account runs its own **executor** (own terminal, mode, size and limits) on an AWS Windows node; the owner
controls access from an admin dashboard. Plan: `docs/PRD.md` (Phase 10).

Done (phase A, tested on the mock adapter): per-account database rows and Redis names, the published signal feed,
the signal engine (`bot/signal_engine.py`) and feed-driven executors (`bot/feed.py`), chosen by `ROLE` in `.env`:

| `ROLE` | Process | Account |
|---|---|---|
| `single` (default) | today's bot: strategies + execution | 1 (the owner; unchanged `bot:` Redis names) |
| `signal` | central signal engine: Watch publishes, Off stops; never trades | none |
| `executor` | trades published signals in its own mode | `ACCOUNT_ID` (must be `active`) |

The schema moved to migration 0003 (accounts, users, published signals; existing history belongs to account 1). The
API container applies it on start; on this Mac you can also run `.venv/bin/alembic upgrade head`. The bot waits until
the schema is at the newest migration. Next: users and access control, client dashboard and Telegram per user
(phase B), the Windows node agent (C), AWS deployment (D).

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
