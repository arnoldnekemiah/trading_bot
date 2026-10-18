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
