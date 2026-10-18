"""Bot entry point: `.venv/bin/python -m bot.main`. Boots in Off (FR-5); the owner changes the mode."""

from __future__ import annotations

from bot.adapters import make_adapter
from bot.bus import Bus
from bot.config import get_settings, load_risk_config
from bot.engine import Engine
from bot.logging_setup import setup_logging
from bot.mt5_client import MT5Client
from bot.news import LiveCalendar
from db.repo import Repo


def main() -> None:
    settings = get_settings()
    setup_logging("bot", settings.log_dir)
    repo = Repo(settings.database_url)
    bus = Bus.from_url(settings.redis_url)
    client = MT5Client(make_adapter(settings), allow_live=settings.allow_live)
    news_cfg = load_risk_config(settings.config_dir).news
    news = LiveCalendar(settings.config_dir / "news.csv", use_feed=news_cfg.feed) if news_cfg.enabled else None
    Engine(settings, client, repo, bus, news=news).run_forever()


if __name__ == "__main__":
    main()
