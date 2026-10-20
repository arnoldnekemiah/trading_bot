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
# The feed answers 403 to urllib's default agent and 429 when polled too often: identify as a browser, poll gently.
FEED_USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/124.0 Safari/537.36")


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
    with open(path, newline="") as f:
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


def archive_events(path: Path, events: list[NewsEvent]) -> int:
    """Append feed events to a CSV archive (deduplicated) so Forex Factory history builds up for backtests."""
    have = {(e.time, e.currency, e.title) for e in load_csv(path)}
    new = [e for e in events if (e.time.replace(tzinfo=UTC), e.currency, e.title) not in have]
    if not new:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    first = not path.exists()
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if first:
            w.writerow(["time_utc", "currency", "impact", "title"])
        for e in sorted(new, key=lambda e: e.time):
            w.writerow([e.time.astimezone(UTC).strftime("%Y-%m-%d %H:%M"), e.currency, e.impact, e.title])
    return len(new)


class LiveCalendar(StaticCalendar):
    """Manual CSV + (optional) Forex Factory weekly feed, refreshed every `refresh_s`; feed weeks are archived."""

    def __init__(self, csv_path: Path, use_feed: bool = True, refresh_s: float = 6 * 3600, timeout_s: float = 10,
                 archive_path: Path | None = None, retry_s: float = 900):
        super().__init__()
        self.csv_path, self.use_feed, self.archive_path = csv_path, use_feed, archive_path
        self.refresh_s, self.timeout_s, self.retry_s = refresh_s, timeout_s, retry_s
        self._feed: list[NewsEvent] = []
        self._next_refresh = 0.0

    def refresh(self, force: bool = False) -> None:
        """Reload the CSV and the feed. A failed fetch is retried after `retry_s`, not after `refresh_s`."""
        now = time.time()
        if not force and now < self._next_refresh:
            return
        self._next_refresh = now + self.refresh_s
        if self.use_feed:
            try:
                req = urllib.request.Request(WEEKLY_FEED_URL, headers={"User-Agent": FEED_USER_AGENT})
                with urllib.request.urlopen(req, timeout=self.timeout_s) as r:  # noqa: S310
                    self._feed = parse_weekly_feed(r.read().decode())
                logger.info("news feed: {} events this week", len(self._feed))
                if self.archive_path is not None:
                    added = archive_events(self.archive_path, self._feed)
                    if added:
                        logger.info("archived {} Forex Factory events to {}", added, self.archive_path)
            except Exception as e:
                self._next_refresh = now + self.retry_s
                logger.warning("news feed unavailable (retry in {:.0f}s), keeping {} cached events: {}",
                               self.retry_s, len(self._feed), e)
        self.events = sorted(load_csv(self.csv_path) + self._feed, key=lambda e: e.time)

    def blackout(self, symbol: str, at: datetime, minutes_before: int, minutes_after: int,
                 impacts: list[str]) -> str | None:
        self.refresh()
        return super().blackout(symbol, at, minutes_before, minutes_after, impacts)
