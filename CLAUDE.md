# Rules for Claude Code in this repo

Product spec and workplan: `docs/PRD.md` (FR-x / NFR-x ids). Setup state and runbook: `README.md`. Research: `docs/research-report.md`.

## Safety (non-negotiable)
- Never place orders on a live account. `bot/mt5_client.py` refuses unless `account_info().trade_mode` is DEMO, or the owner set `ALLOW_LIVE=true`.
- Claude sessions never run anything that places, modifies or closes orders on Exness (`scripts/smoke_trade.py`, the bot in Approve/Auto). The owner runs those. Read-only checks (`scripts/check_connection.py`, `research/export_history.py`) are fine.
- Every order must carry SL and TP. Position sizing goes through `bot/risk.py` only.
- The bot boots in Off. Never add code that starts trading without an owner mode change.
- AI chart ideas (FR-33, strategy `ai_chart`) and rule setups taken from an analysis (FR-32) trade only after
  the owner's Confirm (`AI_TRADE` / `EXECUTE_SETUP`). The one exception, chosen by the owner on 2026-10-28 and
  extended to live accounts on 2026-10-31: the AI scanner (FR-36) trades by itself only in Auto, after the owner's
  `/ai on` (`AI_AUTO`, off at every boot), on a demo account or a live one the bot may trade (`ALLOW_LIVE=true`).
  Never widen that further (no other mode, no switching it on in code, no bypass of the `ALLOW_LIVE` guard).
- Loss limits count only the bot's own trades, each in % of the equity it was sized on (`bot/risk.py` `bot_result`):
  deposits, withdrawals, manual trades and account switches must never trip them.
- Never print or commit `.env` secret values (report keys as set/empty only). Risk limits in `config/risk.yaml` are set by the owner, not by Claude.

## Architecture rules
- Only files under `bot/adapters/` import `MetaTrader5` or `rpyc`. Everything else uses `bot/mt5_client.py` and the types in `bot/domain.py`, so tests run on the mock adapter.
- Only bot processes talk to MT5 (`ROLE=single` bot, `ROLE=signal` signal engine, `ROLE=executor` executors). API, dashboard
  and Telegram use Postgres/Redis and send commands on the Redis bus (`bot/bus.py`).
- Multi-account (PRD FR-25 to FR-31): per-account data goes through `Repo.for_account(n)` / `Bus.for_account(n)`; never
  read or change another account's rows. Executors only attach (never send an MT5 login) and trade only a terminal on
  their account's own MT5 login (`MT5Client(expect_login=...)`, checked at connect and before every order). A client
  account trades live only with the admin's per-account `allow_live` AND `ALLOW_LIVE=true` in its executor's env.
  The signal engine places no orders and never touches per-account data. Account 1 is the owner's. Claude places no orders on any account, the owner's or a client's.
- The bot is the only writer of the mode key. Every mode change writes `mode_changes` + `audit_log`.
- Strategy, sizing, exit resolution and metrics are shared by live and backtest: `bot/strategies/`, `bot/risk.py`, `bot/fills.py`, `bot/analytics/metrics.py`. Do not fork them in `research/`.
- Timestamps are UTC (tz-aware) everywhere. Config changes create a new version; never overwrite.

## This Mac (facts that are easy to get wrong)
- MT5 for Mac ships a 64-bit-only Wine: Windows Python is the embeddable 3.11.9 build in `C:\Python311` (the .exe
  installer is 32-bit and cannot run). `bridge/install_windows_python.sh` reproduces it.
- The rpyc client connects as `ClassicClient` (the Wine side gets no access to the Mac). Quitting the MT5 app kills
  every Wine process incl. the bridge; `ops/run_bridge.sh` waits for MT5 and health-checks the port.
- The adapter attaches to the logged-in terminal first and only logs in with `.env` credentials when the terminal is
  on another account. Claude's own read-only runs should blank `MT5_LOGIN/MT5_PASSWORD/MT5_SERVER` (attach only).
- MT5 "Max bars in chart" (100,000) caps exportable history; raise it temporarily for multi-year exports.
- One MT5 terminal: a client account runs here only by hand, with the owner's bot stopped
  (`docs/mac-client-account.md`, owner-run). The owner set `ALLOW_LIVE=true` in `.env` (2026-10-31); the owner's bot
  is pinned to `.env`'s `MT5_LOGIN` (`expect_login`), so it never trades a client's login on the shared terminal.
- Docker ports 5433/6380 (Homebrew Postgres/Redis own 5432/6379). Do not change `POSTGRES_PASSWORD` once the
  `trading_bot_pgdata` volume exists.
- Tests use `tests/fixtures/config/`, never `config/` (which holds the owner's limits and research output).

## Workflow
- Each feature ships with pytest tests. Run `.venv/bin/pytest` and `.venv/bin/ruff check .` before declaring a task done.
- Cite FR numbers in commit messages.
