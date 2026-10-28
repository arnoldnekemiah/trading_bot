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
    and timeframe each see every candle. The first look only sets a baseline, so a restart never acts on a
    candle that closed while the bot was down."""

    def __init__(self) -> None:
        self.last: dict[tuple[str, str, str], pd.Timestamp] = {}

    def new_closed(self, client: MT5Client, symbol: str, timeframe: str, now: datetime,
                   consumer: str = "") -> datetime | None:
        bars = closed_bars(client, symbol, timeframe, 1, now)
        if bars.empty:
            return None
        t = bars.index[-1]
        key = (consumer, symbol, timeframe)
        prev = self.last.get(key)
        self.last[key] = t
        if prev is None or t <= prev:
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
