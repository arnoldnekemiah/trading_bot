"""Honest evidence for the strategy lab (FR-47): how much of a result could be luck, which setting to deploy, and
what the live rules, wider spreads, news and market regimes do to it. Pure functions on the lab's trade frames
(the cached backtests): no data loading, no MT5, shared by research/run_research.py and research/profiles.py.

- t_stat / bootstrap_ci: is the average R per trade distinguishable from zero.
- best_of_n_p: with N settings tried, how often the best of N settings with NO edge would look this good.
- fold_windows / fold_stats / stability_pick: deploy the setting that was positive in most walk-forward test
  windows and whose grid neighbours agree (a plateau), instead of the in-sample best.
- spread_stressed_r: each trade's R after a wider spread.
- regime_tags / tag_regimes / regime_table: trend or range, calm or busy, at each trade's entry.
- apply_news_filter: drop the entries the live news blackout would have refused.
- live_rules: the live portfolio rules on merged trades (daily count per pair or per strategy-pair, one open per
  pair, max open, currency cap).
- live_slippage: the broker's measured slippage per symbol from scripts/export_execution.py.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from bot.indicators import atr
from bot.risk import exposure_block
from bot.strategies.structure import ema

STATS = ("trades", "win_rate", "pf_r", "avg_r", "sum_r")


# --------------------------------------------------------------------------- significance


def r_stats(t: pd.DataFrame) -> dict:
    """The lab's R statistics of a trade frame (trades, win rate, R profit factor, average and summed R)."""
    if t is None or t.empty:
        return {"trades": 0}
    r = t["r_multiple"].astype(float)
    gl = -r[r < 0].sum()
    pf = float(r[r > 0].sum() / gl) if gl > 0 else float("inf")
    return {"trades": int(len(r)), "win_rate": round(float((r > 0).mean()), 3), "pf_r": round(pf, 3),
            "avg_r": round(float(r.mean()), 3), "sum_r": round(float(r.sum()), 2)}


def t_stat(r: Iterable[float]) -> float | None:
    """Average R over its standard error: below 1 the average is indistinguishable from zero, 1.64 is the usual
    one-sided 5% bar. None with fewer than 2 trades or no dispersion."""
    a = np.asarray(list(r), dtype=float)
    if a.size < 2:
        return None
    sd = a.std(ddof=1)
    if not sd > 0:
        return None
    return round(float(a.mean() / (sd / np.sqrt(a.size))), 2)


def bootstrap_ci(r: Iterable[float], n_boot: int = 2000, seed: int = 1) -> dict:
    """5th and 95th percentiles of the average R, the summed R and the R profit factor when the trades are
    resampled with replacement."""
    a = np.asarray(list(r), dtype=float)
    if a.size == 0:
        return {}
    rng = np.random.default_rng(seed)
    samples = a[rng.integers(0, a.size, size=(n_boot, a.size))]
    sums, avgs = samples.sum(axis=1), samples.mean(axis=1)
    gp = np.where(samples > 0, samples, 0).sum(axis=1)
    gl = -np.where(samples < 0, samples, 0).sum(axis=1)
    pf = np.divide(gp, gl, out=np.full(n_boot, np.nan), where=gl > 0)

    def pct(x: np.ndarray, q: float) -> float | None:
        v = np.nanpercentile(x, q) if np.isfinite(x).any() else np.nan
        return None if np.isnan(v) else round(float(v), 3)

    return {"avg_r_p05": pct(avgs, 5), "avg_r_p95": pct(avgs, 95), "sum_r_p05": pct(sums, 5),
            "sum_r_p95": pct(sums, 95), "pf_r_p05": pct(pf, 5), "pf_r_p95": pct(pf, 95)}


def best_of_n_p(oos_r_by_key: dict[str, np.ndarray], observed_sum: float, n_boot: int = 300,
                seed: int = 1) -> float | None:
    """How often the best of N settings with NO edge would reach `observed_sum`: every setting's R is demeaned
    (the null: no edge, same dispersion and trade count) and resampled with replacement; the share of worlds whose
    best summed R is at least the observed one. Near 0: the result stands out even among N tries; large: N tries
    alone explain it."""
    arrays = [np.asarray(v, dtype=float) for v in oos_r_by_key.values() if len(v) >= 2]
    if not arrays:
        return None
    rng = np.random.default_rng(seed)
    best = np.full(n_boot, -np.inf)
    for a in arrays:
        a0 = a - a.mean()
        sums = a0[rng.integers(0, a.size, size=(n_boot, a.size))].sum(axis=1)
        best = np.maximum(best, sums)
    return round(float((best >= observed_sum).mean()), 3)


# --------------------------------------------------------------------------- walk-forward windows and stability


def fold_windows(is_start, holdout_start, train_months: int = 12, test_months: int = 3) -> list[tuple]:
    """(test start, test end) of each rolling walk-forward fold: train `train_months`, test the following
    `test_months`, stepping by `test_months`, never into the holdout."""
    out, fold_start = [], pd.Timestamp(is_start).normalize()
    while True:
        tr_end = fold_start + pd.DateOffset(months=train_months)
        te_end = tr_end + pd.DateOffset(months=test_months)
        if te_end > pd.Timestamp(holdout_start):
            break
        out.append((tr_end, te_end))
        fold_start += pd.DateOffset(months=test_months)
    return out


def slice_open(df: pd.DataFrame, a, b) -> pd.DataFrame:
    if df.empty:
        return df
    return df[(df["open_time"] >= pd.Timestamp(a)) & (df["open_time"] < pd.Timestamp(b))]


def fold_stats(runs: dict[str, pd.DataFrame], windows: list[tuple]) -> dict[str, list[dict]]:
    """Per setting, its R statistics in every test window (the same windows for every setting, no selection)."""
    return {key: [r_stats(slice_open(df, a, b)) for a, b in windows] for key, df in runs.items()}


def oos_r(runs: dict[str, pd.DataFrame], windows: list[tuple]) -> dict[str, np.ndarray]:
    """Per setting, its R values over all test windows (the best-of-N null's input)."""
    out = {}
    for key, df in runs.items():
        parts = [slice_open(df, a, b)["r_multiple"].to_numpy(float) for a, b in windows]
        out[key] = np.concatenate(parts) if parts else np.array([])
    return out


def neighbours(key: str, keys: Iterable[str]) -> list[str]:
    """Grid points whose parameters differ from `key` in exactly one value (a missing key counts as a value)."""
    me = json.loads(key)
    out = []
    for k in keys:
        if k == key:
            continue
        other = json.loads(k)
        if sum(1 for p in set(me) | set(other) if me.get(p) != other.get(p)) == 1:
            out.append(k)
    return out


def stability_pick(fstats: dict[str, list[dict]], min_trades: int, min_fold_share: float = 0.5,
                   plateau_min: float = 0.5) -> tuple[str | None, dict]:
    """The setting to deploy: positive in at least `min_fold_share` of the test windows it traded in (at least two),
    at least `min_trades` test trades in all, ranked by the median window average R; the first whose grid
    neighbours are mostly positive too (`plateau_min`) wins, else the top one with "plateau": False. (None, why)
    when nothing qualifies. Chosen on the test windows, so its own numbers are still a best-of-N pick: the report
    shows best_of_n_p for it."""
    rows = []
    for key, folds in fstats.items():
        used = [f for f in folds if f.get("trades")]
        n = sum(f.get("trades", 0) for f in folds)
        if len(used) < 2 or n < min_trades:
            continue
        share = sum(1 for f in used if f["sum_r"] > 0) / len(used)
        if share < min_fold_share:
            continue
        rows.append((key, share, float(np.median([f["avg_r"] for f in used])), n,
                     round(sum(f["sum_r"] for f in used), 2)))
    if not rows:
        return None, {"pick": "in-sample best", "why": f"no setting was positive in {min_fold_share:.0%} of the "
                                                       f"walk-forward windows with {min_trades}+ test trades"}
    rows.sort(key=lambda r: (r[2], r[1], r[3]), reverse=True)
    keys = list(fstats)
    first = None
    for key, share, med, n, total in rows:
        nb = neighbours(key, keys)
        plateau = (sum(1 for k in nb if sum(f.get("sum_r", 0) for f in fstats[k]) > 0) / len(nb)) if nb else None
        info = {"pick": "stability", "folds_positive": round(share, 2), "median_fold_avg_r": round(med, 3),
                "oos_trades": n, "oos_sum_r": total, "neighbours": len(nb),
                "plateau_share": None if plateau is None else round(plateau, 2),
                "plateau": plateau is None or plateau >= plateau_min}
        if info["plateau"]:
            return key, info
        first = first or (key, info)
    return first[0], {**first[1], "why": "no stable setting had a plateau of positive neighbours"}


# --------------------------------------------------------------------------- stress, regimes, news, live rules


def spread_stressed_r(t: pd.DataFrame, point: float, multiplier: float = 1.5) -> pd.Series:
    """Each trade's R if the spread had been `multiplier` times wider: the extra spread is paid once per round
    trip, against the stop distance."""
    if t.empty:
        return pd.Series(dtype=float)
    risk_pts = (t["open_price"].astype(float) - t["sl"].astype(float)).abs() / point
    extra = (multiplier - 1) * t["spread_at_entry"].astype(float).fillna(0)
    return t["r_multiple"].astype(float) - extra / risk_pts.where(risk_pts > 0)


def regime_tags(bars: pd.DataFrame, ema_period: int = 50, slope_bars: int = 20, atr_period: int = 14,
                vol_window: int | None = None) -> pd.DataFrame:
    """Per bar, known at its close: "trend" up / down / range from the EMA(ema_period) slope over `slope_bars` in
    ATR units (beyond +-1 ATR = trending), and "vol" low / mid / high from ATR against its rolling median over
    `vol_window` bars (60 days of M15 by default): below 0.8 calm, above 1.25 busy."""
    close = bars["close"].astype(float)
    e, a = ema(close, ema_period), atr(bars, atr_period)
    slope = (e - e.shift(slope_bars)) / a.where(a > 0)
    trend = np.where(slope > 1, "up", np.where(slope < -1, "down", "range"))
    window = vol_window or 60 * 96
    ratio = a / a.rolling(window, min_periods=max(window // 4, 2)).median()
    vol = np.where(ratio < 0.8, "low", np.where(ratio > 1.25, "high", "mid"))
    out = pd.DataFrame({"trend": trend, "vol": vol}, index=bars.index)
    out.loc[slope.isna(), "trend"] = "range"
    out.loc[ratio.isna(), "vol"] = "mid"
    return out


def tag_regimes(trades: pd.DataFrame, tags: pd.DataFrame, bar_tf: timedelta) -> pd.DataFrame:
    """`trades` with the trend and vol of the last bar closed by each entry."""
    if trades.empty or tags.empty:
        return trades.assign(trend="range", vol="mid") if not trades.empty else trades
    known = tags.copy()
    known.index = (pd.DatetimeIndex(known.index) + bar_tf).astype("datetime64[ns, UTC]")
    t = trades.copy()
    t["open_time"] = pd.to_datetime(t["open_time"], utc=True).astype("datetime64[ns, UTC]")
    t = t.sort_values("open_time")
    return pd.merge_asof(t, known.sort_index(), left_on="open_time", right_index=True)


def regime_table(t: pd.DataFrame) -> dict[str, dict[str, dict]]:
    """{"trend": {"up": stats, ...}, "vol": {"low": stats, ...}} of tagged trades."""
    if t.empty or "trend" not in t:
        return {}
    out: dict[str, dict[str, dict]] = {}
    for col, order in (("trend", ("up", "down", "range")), ("vol", ("low", "mid", "high"))):
        out[col] = {k: {s: v for s, v in r_stats(g).items() if s in ("trades", "avg_r", "sum_r", "win_rate")}
                    for k in order for g in [t[t[col] == k]] if len(g)}
    return out


def apply_news_filter(trades: pd.DataFrame, calendar, minutes_before: int, minutes_after: int,
                      impacts: list[str]) -> pd.DataFrame:
    """The trades the live news guard would have let through: entries inside a blackout are dropped (the guard
    blocks entries only, so this is exact for the entry rule)."""
    if trades.empty or calendar is None:
        return trades
    keep = [calendar.blackout(sym, pd.Timestamp(t).to_pydatetime(), minutes_before, minutes_after, impacts) is None
            for sym, t in zip(trades["symbol"], trades["open_time"], strict=True)]
    return trades[np.asarray(keep)]


def live_rules(trades: pd.DataFrame, max_total: int = 4, per_symbol: int = 1, cap: int | None = None,
               scope: str = "pair") -> pd.DataFrame:
    """The live portfolio rules on merged trades, earlier trades first: the daily count per pair (`scope` "pair",
    shared by every strategy) or per strategy and pair ("strategy_pair"), at most `per_symbol` open per pair,
    `max_total` open in all, and the currency exposure cap (`cap`, None = off)."""
    if trades.empty:
        return trades
    kept, open_ = [], []
    day_count: dict[tuple, int] = {}
    has_strategy = "strategy" in trades
    for t in trades.sort_values("open_time").itertuples():
        open_ = [o for o in open_ if o.close_time > t.open_time]
        day = pd.Timestamp(t.open_time).date()
        key = (t.symbol, getattr(t, "strategy", None), day) if scope == "strategy_pair" and has_strategy \
            else (t.symbol, day)
        if day_count.get(key) or sum(1 for o in open_ if o.symbol == t.symbol) >= per_symbol \
                or len(open_) >= max_total:
            continue
        if exposure_block(t.symbol, t.side, [(o.symbol, o.side) for o in open_], cap):
            continue
        kept.append(t)
        open_.append(t)
        day_count[key] = 1
    return pd.DataFrame(kept).drop(columns=["Index"], errors="ignore") if kept else trades.iloc[0:0]


def live_slippage(path: Path, min_trades: int = 20) -> dict[str, dict]:
    """Per symbol with at least `min_trades` closed live trades in scripts/export_execution.py's CSV: the median
    entry slippage and the median exit slippage of take-profit closes (points, never below 0), to replace the
    lab's assumptions."""
    if not Path(path).exists():
        return {}
    df = pd.read_csv(path)
    if df.empty or "symbol" not in df:
        return {}
    out = {}
    for sym, g in df.groupby("symbol"):
        if len(g) < min_trades:
            continue
        entry = pd.to_numeric(g.get("slippage_points"), errors="coerce").dropna()
        tp = g[g.get("close_reason", pd.Series(dtype=str)) == "tp"] if "close_reason" in g else g.iloc[0:0]
        tp_slip = pd.to_numeric(tp.get("exit_slippage_points"), errors="coerce").dropna() if len(tp) else tp
        out[str(sym)] = {"trades": int(len(g)),
                         "entry": round(max(0.0, float(entry.median())), 1) if len(entry) else None,
                         "tp_exit": round(max(0.0, float(tp_slip.median())), 1) if len(tp_slip) else None}
    return out
