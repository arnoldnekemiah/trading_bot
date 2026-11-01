"""Bot entry point: `.venv/bin/python -m bot.main`. Boots in Off (FR-5); the owner changes the mode.

Started by launchd at login it may come up before Docker: it waits for Postgres (with the schema migrated)
and Redis instead of crash-looping.

`ROLE` (.env) picks the process:
- single (default): today's one-owner bot, strategies and execution on account 1;
- signal: the central signal engine; publishes signals for every account, never trades;
- executor: one account (`ACCOUNT_ID`) trading the published signals in its own mode, size and limits.
"""

from __future__ import annotations

import time
from pathlib import Path

import sqlalchemy as sa
from loguru import logger

from bot.adapters import make_adapter
from bot.bus import Bus
from bot.config import get_settings, load_risk_config
from bot.engine import Engine
from bot.feed import SignalFeed
from bot.logging_setup import setup_logging
from bot.mt5_client import MT5Client
from bot.news import LiveCalendar
from bot.signal_engine import SignalEngine
from db.repo import Repo

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"


def head_revision() -> str:
    """The newest migration in db/migrations (what the code expects the schema to be at)."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    return ScriptDirectory.from_config(cfg).get_current_head()


def schema_ready(repo: Repo) -> bool:
    """The schema is migrated to the newest revision. An older schema (the API container that runs the migrations
    was not rebuilt) would make every per-account query fail, so the bot waits instead of crash-looping."""
    try:
        with repo.engine.connect() as c:
            return c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() == head_revision()
    except Exception:
        return False


def wait_for_services(repo: Repo, bus: Bus, max_wait_s: float = 1800, sleep=time.sleep) -> bool:
    """Wait (with backoff) until Postgres has the schema and Redis answers. False after max_wait_s."""
    delay, waited = 2.0, 0.0
    while True:
        db_ok, redis_ok = schema_ready(repo), bus.ping()
        if db_ok and redis_ok:
            return True
        if waited >= max_wait_s:
            return False
        logger.warning("waiting for {}{} (docker compose up -d? .venv/bin/alembic upgrade head?)",
                       "" if db_ok else "Postgres+schema ",
                       "" if redis_ok else "Redis")
        sleep(delay)
        waited += delay
        delay = min(delay * 2, 60)


def executor_account(repo: Repo, account_id: int):
    """The account an executor may run, or SystemExit: it must exist and be active (the admin activates it), and
    its user must be active and within access_until. The executor re-checks this every minute (Engine.check_access)."""
    problem = repo.access_problem(account_id)
    if problem:
        raise SystemExit(f"{problem}: nothing to run")
    return repo.get_account(account_id)


def build_engine(settings, repo: Repo, bus: Bus, news) -> Engine:
    """The engine for this process's ROLE (see the module docstring)."""
    if settings.role == "signal":
        client = MT5Client(make_adapter(settings), allow_live=settings.allow_live)
        return SignalEngine(settings, client, repo, bus.central(), news=news)
    scoped = repo.for_account(settings.account_id)
    allow_live = settings.allow_live
    feed, expect_login, refusal = None, None, "ALLOW_LIVE is not true"
    if settings.role == "executor":
        acct = executor_account(repo, settings.account_id)
        allow_live = settings.allow_live and acct.allow_live  # both the node and the admin must allow it
        if settings.allow_live and not acct.allow_live:
            refusal = (f"live trading is not allowed for account {acct.id}: Administration -> Accounts -> Allow "
                       "live trading, then restart this executor")
        elif not settings.allow_live:
            refusal = "ALLOW_LIVE is not true in this executor's environment"
        expect_login = acct.mt5_login  # trade only a terminal on this account's own MT5 login
        feed = SignalFeed(bus.for_account(settings.account_id), settings.feed_max_age_s)
        # attach only: an MT5 login in .env (the owner's) must never log this account's terminal in
        settings = settings.model_copy(update={"mt5_login": None, "mt5_password": None, "mt5_server": None})
    else:
        repo.ensure_account(settings.account_id)
        # the owner's bot trades only its own MT5 login (.env): the terminal may be switched to a client's account
        expect_login = settings.mt5_login
    client = MT5Client(make_adapter(settings), allow_live=allow_live, expect_login=expect_login,
                       live_refusal=refusal)
    return Engine(settings, client, scoped, bus.for_account(settings.account_id), news=news, feed=feed)


def main() -> None:
    settings = get_settings()
    setup_logging("bot" if settings.role == "single" else f"{settings.role}_{settings.account_id}",
                  settings.log_dir, file_level=settings.log_file_level)
    repo = Repo(settings.database_url)
    bus = Bus.from_url(settings.redis_url)
    if not wait_for_services(repo, bus):
        raise SystemExit("Postgres/Redis not available: start them with `docker compose up -d`")
    news_cfg = load_risk_config(settings.config_dir).news  # the engine applies the ACTIVE (DB) risk config's switch
    archive = settings.config_dir.parent / "research" / "data" / "news" / "forexfactory.csv"
    news = LiveCalendar(settings.config_dir / "news.csv", use_feed=news_cfg.feed, archive_path=archive)
    build_engine(settings, repo, bus, news).run_forever()


if __name__ == "__main__":
    main()
