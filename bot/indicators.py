"""Plain pandas indicators (Wilder ATR/RSI, Bollinger). No TA-Lib dependency."""

from __future__ import annotations

import numpy as np
import pandas as pd


def true_range(bars: pd.DataFrame) -> pd.Series:
    h, lo, c = (bars[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
    prev = np.concatenate([[np.nan], c[:-1]])
    tr = np.fmax(h - lo, np.fmax(np.abs(h - prev), np.abs(lo - prev)))
    return pd.Series(tr, index=bars.index)


def atr(bars: pd.DataFrame, period: int = 14) -> pd.Series:
    return true_range(bars).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def vol_ratio(bars: pd.DataFrame, period: int = 14, window: int | None = None) -> float | None:
    """Current ATR(period) over the median ATR of the last `window` bars (all of them when None): the adaptive
    risk's high-volatility ratio (FR-49), the same live (the strategy's history bars) and in backtests."""
    if bars is None or len(bars) < period * 3:
        return None
    a = atr(bars, period).dropna()
    if a.empty:
        return None
    ref = a.iloc[-window:] if window else a
    med = float(ref.median())
    return round(float(a.iloc[-1]) / med, 3) if med > 0 else None


def atr_percentile(a: pd.Series, lookback: int) -> pd.Series:
    """Percentile rank (0-100) of each ATR value among the previous `lookback` values, known at the bar's close
    (FR-48 volatility band); NaN until a quarter of the lookback is available."""
    return a.rolling(lookback, min_periods=max(lookback // 4, 5)).rank(pct=True) * 100


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss
    out = 100 - 100 / (1 + rs)
    return out.where(loss != 0, 100.0)


def bollinger(close: pd.Series, period: int = 20, std: float = 2.0) -> tuple[pd.Series, pd.Series, pd.Series]:
    mid = close.rolling(period).mean()
    dev = close.rolling(period).std(ddof=0)
    return mid - std * dev, mid, mid + std * dev


def bb_width(close: pd.Series, period: int = 20, std: float = 2.0) -> pd.Series:
    lower, mid, upper = bollinger(close, period, std)
    return (upper - lower) / mid


def percentile_rank(series: pd.Series, value: float) -> float:
    """Percent of `series` values strictly below `value` (0-100)."""
    s = series.dropna()
    if s.empty:
        return float("nan")
    return float((s < value).mean() * 100)


class AtrAsOf:
    """The ATR of a strategy's own timeframe as it was known at any moment: the value of the last bar that had
    closed by then. One lookup for the backtester, the paper tracker and the live bot (FR-56), so a trailing stop
    is the same distance in all three: the strategy's `atr_period` on the strategy's bars (the live bot used
    ATR(14) on 50 bars whatever the strategy said)."""

    def __init__(self, bars: pd.DataFrame, tf_seconds: float, period: int = 14):
        # both in nanoseconds: the exports mix datetime64[ms] (M1) and [us] (resampled bars)
        self._ends = bars.index.as_unit("ns").asi8 + int(tf_seconds * 1e9) if len(bars) else np.array([], dtype="int64")
        self._values = atr(bars, period).to_numpy(float) if len(bars) else np.array([], dtype=float)

    def at_ns(self, when_ns: int) -> float:
        """The ATR known at `when_ns` (UTC nanoseconds); NaN before the first full period."""
        j = int(np.searchsorted(self._ends, when_ns, side="right")) - 1
        return float(self._values[j]) if j >= 0 else float("nan")

    def at(self, when) -> float:
        return self.at_ns(int(pd.Timestamp(when).as_unit("ns").value))

    @property
    def last_end_ns(self) -> int | None:
        """When the newest bar it knows closed (to decide when to read the bars again)."""
        return int(self._ends[-1]) if len(self._ends) else None
