# Rules for Claude Code in this repo

Product spec: `docs/PRD.md` (FR-x / NFR-x ids). Build plan: milestones M0–M7 in the README.

## Safety (non-negotiable)
- Never place orders on a live account. `bot/mt5_client.py` refuses unless `account_info().trade_mode` is DEMO, or the owner set `ALLOW_LIVE=true`.
- Claude sessions never run anything that places, modifies or closes orders on Exness (`scripts/smoke_trade.py`, the bot in Approve/Auto). The owner runs those. Read-only checks (`scripts/check_connection.py`, `research/export_history.py`) are fine.
- Every order must carry SL and TP. Position sizing goes through `bot/risk.py` only.
- The bot boots in Off. Never add code that starts trading without an owner mode change.
- Never read, print or commit `.env` values. Risk limits in `config/risk.yaml` are set by the owner, not by Claude.

## Architecture rules
- Only files under `bot/adapters/` import `MetaTrader5` or `rpyc`. Everything else uses `bot/mt5_client.py` and the types in `bot/domain.py`, so tests run on the mock adapter.
- Only the bot process talks to MT5. API, dashboard and Telegram use Postgres/Redis and send commands on the Redis bus (`bot/bus.py`).
- The bot is the only writer of the mode key. Every mode change writes `mode_changes` + `audit_log`.
- Strategy, sizing, exit resolution and metrics are shared by live and backtest: `bot/strategies/`, `bot/risk.py`, `bot/fills.py`, `bot/analytics/metrics.py`. Do not fork them in `research/`.
- Timestamps are UTC (tz-aware) everywhere. Config changes create a new version; never overwrite.

## Workflow
- Each feature ships with pytest tests. Run `.venv/bin/pytest` and `.venv/bin/ruff check .` before declaring a task done.
- Cite FR numbers in commit messages.
