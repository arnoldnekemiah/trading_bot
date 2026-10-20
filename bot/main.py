"""Bot entry point: `.venv/bin/python -m bot.main`. Boots in Off (FR-5); the owner changes the mode.

Started by launchd at login it may come up before Docker: it waits for Postgres (with the schema migrated)
and Redis instead of crash-looping.
"""

from __future__ import annotations

import time

import sqlalchemy as sa
from loguru import logger

from bot.adapters import make_adapter
from bot.bus import Bus
from bot.config import get_settings, load_risk_config
from bot.engine import Engine
from bot.logging_setup import setup_logging
from bot.mt5_client import MT5Client
from bot.news import LiveCalendar
from db.repo import Repo


def schema_ready(repo: Repo) -> bool:
    try:
        with repo.engine.connect() as c:
            return c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar() is not None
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
        logger.warning("waiting for {}{} (docker compose up -d?)", "" if db_ok else "Postgres+schema ",
                       "" if redis_ok else "Redis")
        sleep(delay)
        waited += delay
        delay = min(delay * 2, 60)


def main() -> None:
    settings = get_settings()
    setup_logging("bot", settings.log_dir, file_level=settings.log_file_level)
    repo = Repo(settings.database_url)
    bus = Bus.from_url(settings.redis_url)
    if not wait_for_services(repo, bus):
        raise SystemExit("Postgres/Redis not available: start them with `docker compose up -d`")
    client = MT5Client(make_adapter(settings), allow_live=settings.allow_live)
    news_cfg = load_risk_config(settings.config_dir).news  # the engine applies the ACTIVE (DB) risk config's switch
    archive = settings.config_dir.parent / "research" / "data" / "news" / "forexfactory.csv"
    news = LiveCalendar(settings.config_dir / "news.csv", use_feed=news_cfg.feed, archive_path=archive)
    Engine(settings, client, repo, bus, news=news).run_forever()


if __name__ == "__main__":
    main()
