"""Walk-forward optimisation (PRD Phase 5). The last `holdout_months` are never touched by the folds;
evaluate them once, at the very end, with holdout_eval()."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

import pandas as pd

from bot.analytics.metrics import summarize
from bot.config import StrategyConfig, deep_merge
from research.backtest.engine import BacktestResult

RunFn = Callable[[StrategyConfig, datetime, datetime], BacktestResult]


def with_params(cfg: StrategyConfig, params: dict[str, object]) -> StrategyConfig:
    """Apply dotted overrides (e.g. {"exit.sl_atr_mult": 1.5}) to the config defaults."""
    nested: dict = {}
    for dotted, value in params.items():
        cur = nested
        *path, leaf = dotted.split(".")
        for k in path:
            cur = cur.setdefault(k, {})
        cur[leaf] = value
    data = cfg.model_dump()
    data["defaults"] = deep_merge(data["defaults"], nested)
    return StrategyConfig.model_validate(data)


def grid(space: dict[str, list]) -> list[dict]:
    keys = list(space)
    return [dict(zip(keys, combo, strict=True)) for combo in itertools.product(*space.values())]


def score(metrics: dict, objective: str, min_trades: int) -> float:
    if (metrics.get("trades") or 0) < min_trades:
        return float("-inf")
    v = metrics.get(objective)
    return float("-inf") if v is None else float(v)


@dataclass
class WalkForwardResult:
    folds: pd.DataFrame
    oos_trades: pd.DataFrame
    oos_metrics: dict
    holdout_start: datetime


def walk_forward(run: RunFn, cfg: StrategyConfig, space: dict[str, list], start: datetime, end: datetime, *,
                 train_months: int = 12, test_months: int = 3, holdout_months: int = 12,
                 objective: str = "profit_factor", min_trades: int = 20,
                 starting_equity: float = 10_000.0) -> WalkForwardResult:
    holdout_start = (pd.Timestamp(end) - pd.DateOffset(months=holdout_months)).to_pydatetime()
    combos = grid(space)
    folds, oos = [], []
    fold_start = pd.Timestamp(start)
    while True:
        train_end = fold_start + pd.DateOffset(months=train_months)
        test_end = train_end + pd.DateOffset(months=test_months)
        if test_end > pd.Timestamp(holdout_start):
            break
        scored = []
        for params in combos:
            res = run(with_params(cfg, params), fold_start.to_pydatetime(), train_end.to_pydatetime())
            scored.append((score(res.metrics, objective, min_trades), params, res.metrics))
        best_score, best, train_metrics = max(scored, key=lambda x: x[0])
        test = run(with_params(cfg, best), train_end.to_pydatetime(), test_end.to_pydatetime())
        folds.append({"train_start": fold_start, "train_end": train_end, "test_end": test_end, "params": best,
                      "train_score": best_score, "train_trades": train_metrics.get("trades"),
                      "test_trades": test.metrics.get("trades"), f"test_{objective}": test.metrics.get(objective),
                      "test_net": test.metrics.get("net_profit")})
        if not test.trades.empty:
            oos.append(test.trades)
        fold_start = fold_start + pd.DateOffset(months=test_months)
    oos_trades = pd.concat(oos, ignore_index=True) if oos else pd.DataFrame()
    return WalkForwardResult(pd.DataFrame(folds), oos_trades, summarize(oos_trades, starting_equity), holdout_start)


def holdout_eval(run: RunFn, cfg: StrategyConfig, params: dict, holdout_start: datetime,
                 end: datetime) -> BacktestResult:
    """Run ONCE on the untouched holdout with the final parameters."""
    return run(with_params(cfg, params), holdout_start, end)
