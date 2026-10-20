"""Price-structure helpers shared by the price-action engines. Pure numpy/pandas and causal: a value at bar t only
uses bars <= t (swing points count only once confirmed, k bars after the swing)."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from bot.config import parse_hhmm


def minutes(hhmm: str) -> int:
    h, m = parse_hhmm(hhmm)
    return h * 60 + m


def clock_minutes(ts: datetime | pd.DatetimeIndex, tz: str | None = None) -> int | np.ndarray:
    """Minute of day on the clock of `tz` (UTC when None) for one aware datetime or a whole DatetimeIndex."""
    if isinstance(ts, pd.DatetimeIndex):
        idx = ts if tz is None else ts.tz_convert(tz)
        return np.asarray(idx.hour * 60 + idx.minute)
    t = ts if tz is None else ts.astimezone(ZoneInfo(tz))
    return t.hour * 60 + t.minute


def in_window(minute_of_day: np.ndarray | int, start: str, end: str) -> np.ndarray | bool:
    """[start, end) on the clock; windows may cross midnight."""
    s, e = minutes(start), minutes(end)
    x = np.asarray(minute_of_day)
    out = (x >= s) & (x < e) if s < e else (x >= s) | (x < e)
    return out if out.ndim else bool(out)


def ema(close: pd.Series, period: int) -> pd.Series:
    return close.ewm(span=period, adjust=False, min_periods=period).mean()


def confirmed_swings(high: np.ndarray, low: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    """Level of the most recent CONFIRMED swing high / low at each bar (NaN before the first).

    A swing high at j is the max of high[j-k .. j+k]; it is only known at bar j+k, so its level is placed
    there and carried forward."""
    n = len(high)
    win = 2 * k + 1
    hi_max = pd.Series(high).rolling(win, center=True).max().to_numpy()
    lo_min = pd.Series(low).rolling(win, center=True).min().to_numpy()
    sh = np.where(high == hi_max, high, np.nan)
    sl = np.where(low == lo_min, low, np.nan)
    conf_h, conf_l = np.full(n, np.nan), np.full(n, np.nan)
    if n > k:
        conf_h[k:] = sh[: n - k]
        conf_l[k:] = sl[: n - k]
    return pd.Series(conf_h).ffill().to_numpy(), pd.Series(conf_l).ffill().to_numpy()


def exit_time(close_t: datetime, max_hold_minutes: int, before_rollover: bool, rollover_utc: str) -> datetime:
    """Time exit: after max_hold_minutes, and before the next rollover if requested (5 minutes early)."""
    out = close_t + timedelta(minutes=max_hold_minutes)
    if before_rollover:
        h, m = parse_hhmm(rollover_utc)
        roll = close_t.replace(hour=h, minute=m, second=0, microsecond=0)
        if roll <= close_t:
            roll += timedelta(days=1)
        out = min(out, roll - timedelta(minutes=5))
    return out
