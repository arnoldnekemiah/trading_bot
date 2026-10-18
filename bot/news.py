"""News calendar for the blackout guard (FR-9). Open decision: free vs paid source.

Interim: a manual CSV (config/news.csv: time_utc,currency,impact,title) plus, optionally, a free weekly
calendar JSON feed. The feed is unofficial and may change or disappear: failures are logged and the bot keeps
the last good copy. Backtests use a curated CSV of historical high-impact events in the same format.
"""

from __future__ import annotations

import csv
import json
import time
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from loguru import logger

WEEKLY_FEED_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


@dataclass(frozen=True)
class NewsEvent:
    time: datetime
    currency: str
    impact: str  # high | medium | low | holiday
    title: str


def symbol_currencies(symbol: str) -> set[str]:
    return {symbol[:3], symbol[3:6]} if len(symbol) >= 6 else {symbol}


class StaticCalendar:
    def __init__(self, events: list[NewsEvent] | None = None):
        self.events = sorted(events or [], key=lambda e: e.time)

    def blackout(self, symbol: str, at: datetime, minutes_before: int, minutes_after: int,
                 impacts: list[str]) -> str | None:
        currencies = symbol_currencies(symbol)
        lo, hi = at - timedelta(minutes=minutes_after), at + timedelta(minutes=minutes_before)
        for e in self.events:
            if e.time > hi:
                break
            if e.time >= lo and e.impact in impacts and e.currency in currencies:
                return f"{e.currency} {e.title} at {e.time:%Y-%m-%d %H:%M} UTC"
        return None

    def days(self, impacts: tuple[str, ...] = ("high",)) -> set:
        return {e.time.date() for e in self.events if e.impact in impacts}


def load_csv(path: Path) -> list[NewsEvent]:
    if not path.exists():
        return []
    with open(path) as f:
        return [NewsEvent(datetime.fromisoformat(r["time_utc"]).replace(tzinfo=UTC), r["currency"].upper(),
                          r["impact"].lower(), r["title"]) for r in csv.DictReader(f)]


def parse_weekly_feed(raw: str) -> list[NewsEvent]:
    out = []
    for item in json.loads(raw):
        try:
            t = datetime.fromisoformat(item["date"]).astimezone(UTC)
        except (KeyError, ValueError):
            continue
        out.append(NewsEvent(t, str(item.get("country", "")).upper(), str(item.get("impact", "")).lower(),
                             str(item.get("title", ""))))
    return out


class LiveCalendar(StaticCalendar):
    """Manual CSV + (optional) weekly feed, refreshed every `refresh_s`."""

    def __init__(self, csv_path: Path, use_feed: bool = True, refresh_s: float = 6 * 3600, timeout_s: float = 10):
        super().__init__()
        self.csv_path, self.use_feed = csv_path, use_feed
        self.refresh_s, self.timeout_s = refresh_s, timeout_s
        self._feed: list[NewsEvent] = []
        self._loaded_at = 0.0

    def refresh(self, force: bool = False) -> None:
        if not force and time.time() - self._loaded_at < self.refresh_s:
            return
        self._loaded_at = time.time()
        if self.use_feed:
            try:
                with urllib.request.urlopen(WEEKLY_FEED_URL, timeout=self.timeout_s) as r:  # noqa: S310
                    self._feed = parse_weekly_feed(r.read().decode())
                logger.info("news feed: {} events this week", len(self._feed))
            except Exception as e:
                logger.warning("news feed unavailable, keeping {} cached events: {}", len(self._feed), e)
        self.events = sorted(load_csv(self.csv_path) + self._feed, key=lambda e: e.time)

    def blackout(self, symbol: str, at: datetime, minutes_before: int, minutes_after: int,
                 impacts: list[str]) -> str | None:
        self.refresh()
        return super().blackout(symbol, at, minutes_before, minutes_after, impacts)
