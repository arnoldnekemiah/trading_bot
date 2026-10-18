"""Deterministic bar series for strategy/backtest tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd

from bot.domain import Tick

WINDOW_DAY = datetime(2026, 10, 14, tzinfo=UTC)  # Wednesday


def quiet_bars(last_open: datetime, days: int = 8, base: float = 1.1005, wiggle: float = 0.00003,
               bar_range: float = 0.0003) -> pd.DataFrame:
    """M5 bars oscillating around `base` ending with a bar opening at `last_open`."""
    idx = pd.date_range(last_open - timedelta(days=days), last_open, freq="5min", tz="UTC")
    n = len(idx)
    close = base + np.where(np.arange(n) % 2 == 0, -wiggle, wiggle)
    open_ = np.concatenate([[base], close[:-1]])
    half = bar_range / 2
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + half, "low": np.minimum(open_, close) - half,
                         "close": close, "tick_volume": 100, "spread": 10}, index=idx)


def push_last(bars: pd.DataFrame, closes: list[float], bar_range: float = 0.0003) -> pd.DataFrame:
    """Overwrite the last len(closes) bars with a path through `closes`."""
    b = bars.copy()
    k = len(closes)
    prev = float(b["close"].iloc[-k - 1])
    for i, c in enumerate(closes):
        j = len(b) - k + i
        b.iloc[j, b.columns.get_loc("open")] = prev
        b.iloc[j, b.columns.get_loc("close")] = c
        b.iloc[j, b.columns.get_loc("high")] = max(prev, c) + bar_range / 2
        b.iloc[j, b.columns.get_loc("low")] = min(prev, c) - bar_range / 2
        prev = c
    return b


def tick_at(bars: pd.DataFrame, symbol: str = "EURUSD", spread: float = 0.0001) -> Tick:
    t = bars.index[-1].to_pydatetime() + timedelta(minutes=5)
    bid = float(bars["close"].iloc[-1])
    return Tick(symbol, t, round(bid, 5), round(bid + spread, 5))
