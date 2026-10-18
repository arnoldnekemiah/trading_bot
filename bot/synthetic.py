"""Synthetic M1 bid bars with a realistic-ish daily rhythm: quiet late-NY/Asia hours, busy London/NY,
spread spikes at rollover and closed forex weekends. Used by the mock broker and by research tests.
Not market data: never draw strategy conclusions from it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SymbolProfile:
    base: str
    broker_name: str
    price: float
    digits: int
    point: float
    contract_size: float
    daily_vol: float  # fraction of price, 1 day stdev
    spread_points: float
    rollover_spread_mult: float = 6.0
    category: str = "forex"
    currency_base: str = ""
    currency_profit: str = "USD"
    volume_min: float = 0.01
    volume_max: float = 100.0
    volume_step: float = 0.01
    stops_level: int = 0


DEFAULT_PROFILES: dict[str, SymbolProfile] = {
    "EURUSD": SymbolProfile("EURUSD", "EURUSDm", 1.0850, 5, 1e-5, 100_000, 0.005, 10, currency_base="EUR"),
    "GBPUSD": SymbolProfile("GBPUSD", "GBPUSDm", 1.2700, 5, 1e-5, 100_000, 0.006, 13, currency_base="GBP"),
    "USDJPY": SymbolProfile("USDJPY", "USDJPYm", 150.00, 3, 1e-3, 100_000, 0.006, 12, currency_base="USD",
                            currency_profit="JPY"),
    "BTCUSD": SymbolProfile("BTCUSD", "BTCUSDm", 65_000.0, 2, 1e-2, 1, 0.03, 1_500, rollover_spread_mult=2.0,
                            category="crypto", currency_base="BTC", volume_max=20.0),
}

# Relative volatility by UTC hour: quiet 21:00-01:00, London and NY busy.
HOURLY_VOL = np.array([0.5, 0.6, 0.7, 0.8, 0.8, 0.8, 0.9, 1.3, 1.4, 1.3, 1.2, 1.1,
                       1.3, 1.5, 1.5, 1.4, 1.2, 1.0, 0.9, 0.8, 0.7, 0.4, 0.4, 0.45])
ROLLOVER_HOUR = 21


def forex_open(index: pd.DatetimeIndex) -> np.ndarray:
    """True when the forex market is open: Sunday 22:00 UTC to Friday 21:00 UTC."""
    wd = index.weekday  # Monday=0 .. Sunday=6
    hr = index.hour
    closed = (wd == 5) | ((wd == 6) & (hr < 22)) | ((wd == 4) & (hr >= 21))
    return ~np.asarray(closed)


def generate_m1(profile: SymbolProfile, start: datetime, end: datetime, seed: int = 7) -> pd.DataFrame:
    """M1 bars (bid OHLC, tick_volume, spread in points), UTC index, forex weekends removed."""
    idx = pd.date_range(pd.Timestamp(start).floor("min"), pd.Timestamp(end).floor("min"), freq="1min", tz="UTC")
    if profile.category != "crypto":
        idx = idx[forex_open(idx)]
    n = len(idx)
    rng = np.random.default_rng(seed + sum(map(ord, profile.base)))

    sigma_min = profile.daily_vol / np.sqrt(1440)
    vol = sigma_min * HOURLY_VOL[idx.hour]
    shocks = rng.standard_normal(n) * vol

    # log-price: slow random-walk anchor + mean reversion toward it (gives ranges something to do)
    anchor = np.cumsum(rng.standard_normal(n) * sigma_min * 0.3)
    theta = np.where(HOURLY_VOL[idx.hour] < 0.6, 0.02, 0.005)
    x = np.empty(n)
    acc = 0.0
    for i in range(n):
        acc += theta[i] * (anchor[i] - acc) + shocks[i]
        x[i] = acc
    close = profile.price * np.exp(x)
    open_ = np.concatenate([[profile.price], close[:-1]])
    wick = np.abs(rng.standard_normal((2, n))) * vol * profile.price * 0.6
    high = np.maximum(open_, close) + wick[0]
    low = np.minimum(open_, close) - wick[1]

    spread = np.full(n, profile.spread_points, dtype=float) * (1 + 0.3 * rng.random(n))
    at_rollover = (idx.hour == ROLLOVER_HOUR) & (idx.minute < 10)
    spread[at_rollover] *= profile.rollover_spread_mult

    d = profile.digits
    return pd.DataFrame(
        {
            "open": np.round(open_, d),
            "high": np.round(high, d),
            "low": np.round(low, d),
            "close": np.round(close, d),
            "tick_volume": rng.integers(20, 200, n) * HOURLY_VOL[idx.hour],
            "spread": np.round(spread).astype(int),
        },
        index=idx,
    )


def resample(m1: pd.DataFrame, seconds: int) -> pd.DataFrame:
    if seconds == 60:
        return m1
    rule = f"{seconds // 60}min"
    out = m1.resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "tick_volume": "sum", "spread": "max"}
    )
    return out.dropna(subset=["open"])
