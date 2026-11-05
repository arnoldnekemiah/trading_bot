"""Market data helpers for the live loop: closed-candle detection (FR-3, NFR-9) and journal charts (FR-21)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

from bot.domain import Timeframe
from bot.mt5_client import MT5Client


def closed_bars(client: MT5Client, symbol: str, timeframe: str, count: int, now: datetime) -> pd.DataFrame:
    """The last `count` CLOSED bars. Filters by time instead of trusting position 0 to be the forming bar
    (in a quiet market the new bar only appears with its first tick)."""
    tf = timedelta(seconds=Timeframe(timeframe).seconds)
    bars = client.bars(symbol, timeframe, 0, count + 1)
    if bars.empty:
        return bars
    closed = bars[bars.index + tf <= pd.Timestamp(now)]
    return closed.iloc[-count:]


class CandleTracker:
    """Reports each newly closed bar once per (consumer, symbol, timeframe): two strategies on the same symbol
    and timeframe each see every candle. A bar is reported only while its close is at most `catch_up` ago: a
    restart or reconnect still evaluates a candle that closed moments earlier (FR-46), while an older one, which
    closed while the bot was down, is counted in `missed` and never acted on.

    The terminal is asked only when a new bar can have closed: after the last seen bar's close + one timeframe,
    once per (symbol, timeframe) for all consumers, and at most every RECHECK seconds of market time while the
    new bar has not appeared yet (a quiet market only shows a bar with its first tick)."""

    RECHECK = timedelta(seconds=5)

    def __init__(self, catch_up: timedelta = timedelta(minutes=2)) -> None:
        self.catch_up = catch_up
        self.last: dict[tuple[str, str, str], pd.Timestamp] = {}
        self._latest: dict[tuple[str, str], pd.Timestamp | None] = {}  # newest closed bar open per (symbol, tf)
        self._next_look: dict[tuple[str, str], pd.Timestamp] = {}  # market time of the next terminal read
        self.missed: dict[tuple[str, str, str], int] = {}  # (consumer, symbol, tf) -> candles seen too late

    @property
    def missed_total(self) -> int:
        return sum(self.missed.values())

    def latest_closed(self, client: MT5Client, symbol: str, timeframe: str, now: datetime) -> pd.Timestamp | None:
        key = (symbol, timeframe)
        t_now = pd.Timestamp(now)
        if key in self._latest and t_now < self._next_look[key]:
            return self._latest[key]
        bars = closed_bars(client, symbol, timeframe, 1, now)
        latest = None if bars.empty else bars.index[-1]
        tf = timedelta(seconds=Timeframe(timeframe).seconds)
        prev = self._latest.get(key)
        self._latest[key] = latest
        if latest is not None and latest != prev:
            self._next_look[key] = latest + 2 * tf  # the following bar closes then
        else:
            self._next_look[key] = t_now + self.RECHECK
        return latest

    def new_closed(self, client: MT5Client, symbol: str, timeframe: str, now: datetime,
                   consumer: str = "") -> datetime | None:
        t = self.latest_closed(client, symbol, timeframe, now)
        if t is None:
            return None
        key = (consumer, symbol, timeframe)
        prev = self.last.get(key)
        self.last[key] = t
        if prev is not None and t <= prev:
            return None
        closed_at = t + timedelta(seconds=Timeframe(timeframe).seconds)
        if pd.Timestamp(now) - closed_at > self.catch_up:  # closed while the bot was away: too late to act on
            if prev is not None:  # the very first look sets the baseline; later ones are missed candles
                self.missed[key] = self.missed.get(key, 0) + 1
            return None
        return t.to_pydatetime()


def chart_payload(client: MT5Client, symbol: str, start: datetime, end: datetime, timeframe: str = "M5",
                  before: timedelta = timedelta(hours=3), after: timedelta = timedelta(hours=1)) -> dict | None:
    """Bars around a trade, stored with the trade for the journal page."""
    try:
        bars = client.bars_range(symbol, timeframe, start - before, end + after)
    except Exception:
        return None
    if bars.empty:
        return None
    return {"timeframe": timeframe, "t": [ts.isoformat() for ts in bars.index], "o": bars["open"].round(6).tolist(),
            "h": bars["high"].round(6).tolist(), "l": bars["low"].round(6).tolist(),
            "c": bars["close"].round(6).tolist()}
