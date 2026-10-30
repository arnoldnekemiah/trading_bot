"""News calendar for the blackout guard (FR-9) and the owner's view of it (FR-34): /news, pre-news warnings, the
morning briefing, the assistant and the dashboard all read the events the bot publishes in its state.

Interim: a manual CSV (config/news.csv: time_utc,currency,impact,title) plus, optionally, a free weekly
calendar JSON feed. The feed is unofficial and may change or disappear: failures are logged and the bot keeps
the last good copy, which also survives a restart (every fetched week is archived and read back at start-up).
When the feed has not answered for FEED_STALE_S the calendar reports itself stale: the owner is warned, entries
are not blocked. Backtests use a curated CSV of historical high-impact events in the same format.
"""

from __future__ import annotations

import csv
import json
import time
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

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


def event_dict(e: NewsEvent) -> dict:
    return {"time": e.time.isoformat(), "currency": e.currency, "impact": e.impact, "title": e.title}


# --------------------------------------------------------------------------- owner-facing view (FR-34)

IMPACT_ICON = {"high": "🔴", "medium": "🟠", "low": "⚪", "holiday": "🏖"}
PRE_NEWS_LEAD_MIN = 30  # warn this long before a high-impact event that touches an enabled instrument
FEED_STALE_S = 12 * 3600  # the feed has not answered for this long: the calendar may be missing events


def _when(e: dict) -> datetime:
    return datetime.fromisoformat(e["time"]).astimezone(UTC)


def affected_symbols(currency: str, symbols: list[str]) -> list[str]:
    return [s for s in symbols if currency in symbol_currencies(s)]


def guard_text(guard: dict | None) -> str:
    if not guard or not guard.get("enabled"):
        return "The news guard is OFF: the bot may enter around news."
    icons = " ".join(IMPACT_ICON.get(i, i) for i in guard.get("impact", ["high"]))
    return (f"New entries pause {guard.get('minutes_before', 30)} min before to {guard.get('minutes_after', 30)} "
            f"min after {icons} events on the affected instruments; open trades keep their SL/TP.")


def feed_text(status: dict | None) -> str:
    """A warning line when the calendar feed is stale, else ''."""
    if not status or not status.get("stale"):
        return ""
    last = status.get("last_ok")
    since = f"since {last[:16].replace('T', ' ')} UTC" if last else "since the bot started"
    return (f"⚠️ The calendar feed has not answered {since}: only {status.get('source', 'cached')} events are known, "
            "so news may be missing. The bot keeps trading; check the news yourself.")


def format_calendar(events: list[dict], now: datetime, tz: str, hours: float = 48, guard: dict | None = None,
                    symbols: list[str] | None = None, impacts: tuple[str, ...] = ("high", "medium"),
                    status: dict | None = None) -> str:
    """Telegram text: the events of the next `hours`, grouped by local day, with UTC times and affected pairs."""
    warn = feed_text(status)
    if warn:
        return warn + "\n\n" + format_calendar(events, now, tz, hours, guard, symbols, impacts)
    local = ZoneInfo(tz)
    hi = now + timedelta(hours=hours)
    rows = sorted((e for e in events if e.get("impact") in impacts and _when(e) <= hi
                   and _when(e) >= now - timedelta(minutes=30)), key=_when)
    syms = symbols or []
    currencies = sorted({c for s in syms for c in symbol_currencies(s)})
    head = f"📰 Economic calendar, next {hours:g} h" + (f" ({', '.join(currencies)})" if currencies else "")
    if not rows:
        return f"{head}\nNo high or medium-impact events.\n{guard_text(guard)}"
    lines, day = [head], None
    today = now.astimezone(local).date()
    for e in rows:
        t = _when(e)
        lt = t.astimezone(local)
        if lt.date() != day:
            day = lt.date()
            label = "Today" if day == today else "Tomorrow" if day == today + timedelta(days=1) else f"{lt:%A}"
            lines.append(f"\n{label} ({lt:%a %d %b}):")
        pairs = affected_symbols(e["currency"], syms)
        past = " (just released)" if t <= now else ""
        lines.append(f"{IMPACT_ICON.get(e['impact'], '')} {lt:%H:%M} ({t:%H:%M} UTC) {e['currency']} {e['title']}"
                     f"{past}" + (f" → {', '.join(pairs)}" if pairs else ""))
    lines += ["", f"Times in {tz.split('/')[-1]} time.", guard_text(guard)]
    return "\n".join(lines)


def pre_news_warnings(state: dict | None, now: datetime, tz: str,
                      lead_min: float = PRE_NEWS_LEAD_MIN) -> list[tuple[str, str]]:
    """(dedupe key, text) for each high-impact event starting within `lead_min` that touches an enabled
    instrument; the caller sends each key once."""
    if not state:
        return []
    local = ZoneInfo(tz)
    syms = state.get("enabled_symbols") or []
    guard = state.get("news_guard") or {}
    out = []
    for e in state.get("calendar") or []:
        t = _when(e)
        mins = (t - now).total_seconds() / 60
        if e.get("impact") != "high" or not 0 < mins <= lead_min:
            continue
        pairs = affected_symbols(e["currency"], syms)
        if not pairs:
            continue
        text = (f"📰 High-impact news in {mins:.0f} min: {e['currency']} {e['title']} at "
                f"{t.astimezone(local):%H:%M} {tz.split('/')[-1]} ({t:%H:%M} UTC).\nAffects {', '.join(pairs)}.\n")
        if guard.get("enabled") and "high" in guard.get("impact", ["high"]):
            a = (t - timedelta(minutes=guard.get("minutes_before", 30))).astimezone(local)
            b = (t + timedelta(minutes=guard.get("minutes_after", 30))).astimezone(local)
            text += f"No new entries on them {a:%H:%M}-{b:%H:%M}; open trades keep their SL/TP."
        else:
            text += "The news guard is OFF: the bot may still enter. Spreads can widen sharply."
        out.append((f"news:{e['time']}:{e['currency']}:{e['title']}", text))
    return out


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

    def upcoming(self, now: datetime, hours: float = 48, currencies: set[str] | None = None,
                 impacts: tuple[str, ...] = ("high", "medium"), past_minutes: float = 30) -> list[NewsEvent]:
        """Events from `past_minutes` ago (a blackout may still be running) to `hours` ahead, for `currencies`."""
        lo, hi = now - timedelta(minutes=past_minutes), now + timedelta(hours=hours)
        return [e for e in self.events if lo <= e.time <= hi and e.impact in impacts
                and (currencies is None or e.currency in currencies)]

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
        self._started = time.time()
        self.last_ok: float | None = None  # wall time of the last successful feed fetch
        self.source = "manual CSV"
        if use_feed and archive_path is not None:  # a restart while the feed fails must not lose the week
            now = datetime.now(UTC)
            try:
                self._feed = [e for e in load_csv(archive_path) if abs(e.time - now) <= timedelta(days=8)]
            except (OSError, ValueError, KeyError) as e:
                logger.warning("news archive unreadable: {}", e)
            if self._feed:
                self.source = "archived"
        self.events = sorted(load_csv(csv_path) + self._feed, key=lambda e: e.time)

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
                self.last_ok, self.source = now, "feed"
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

    def status(self, now: float | None = None) -> dict:
        """Where the events come from and whether the feed is stale (FEED_STALE_S without an answer)."""
        now = time.time() if now is None else now
        silent = now - (self.last_ok if self.last_ok is not None else self._started)
        return {"feed": self.use_feed, "source": self.source, "events": len(self.events),
                "last_ok": (datetime.fromtimestamp(self.last_ok, UTC).isoformat() if self.last_ok is not None
                            else None),
                "stale": bool(self.use_feed and silent > FEED_STALE_S)}
