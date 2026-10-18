"""Stress tests (PRD "Validation"): wider spreads, rollover spread spikes, and news-day vs normal-day splits."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import date

import pandas as pd

from bot.analytics.metrics import summarize
from research.backtest.costs import CostModel
from research.backtest.engine import BacktestResult

RunWithCosts = Callable[[CostModel], BacktestResult]


def spread_stress(run: RunWithCosts, base: CostModel,
                  multipliers: Iterable[float] = (1.0, 1.5, 2.0, 3.0)) -> pd.DataFrame:
    rows = []
    for m in multipliers:
        res = run(replace(base, spread_multiplier=m))
        rows.append({"spread_x": m, **{k: res.metrics.get(k) for k in
                                       ("trades", "net_profit", "profit_factor", "max_drawdown_pct", "win_rate")}})
    return pd.DataFrame(rows)


def rollover_stress(run: RunWithCosts, base: CostModel, multipliers: Iterable[float] = (1.0, 3.0, 6.0)) -> pd.DataFrame:
    rows = []
    for m in multipliers:
        res = run(replace(base, rollover_spread_multiplier=m))
        rows.append({"rollover_spread_x": m, **{k: res.metrics.get(k) for k in
                                                ("trades", "net_profit", "profit_factor", "max_drawdown_pct")}})
    return pd.DataFrame(rows)


def news_day_split(trades: pd.DataFrame, news_days: Iterable[date], starting_equity: float) -> dict:
    """Metrics on high-impact news days vs all other days."""
    if trades.empty:
        return {"news_days": {"trades": 0}, "other_days": {"trades": 0}}
    days = set(news_days)
    on_news = pd.to_datetime(trades["open_time"], utc=True, format="ISO8601").dt.date.isin(days)
    return {"news_days": summarize(trades[on_news], starting_equity),
            "other_days": summarize(trades[~on_news], starting_equity)}
