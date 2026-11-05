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
