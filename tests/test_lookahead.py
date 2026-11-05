"""FR-47: no strategy reads the future. On random-walk bars, every engine's decision at bar i is the same whether
it sees the history up to i only (the live path) or the whole series (the backtester's precomputed features and
evaluate_at), at many bars, for every engine the lab compares."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from bot.config import StrategyConfig, load_strategy_config
from bot.domain import Tick, Timeframe
from bot.strategies import STRATEGIES
from bot.strategies.base import MarketData
from tests.conftest import FIXTURE_CONFIG

SYMBOL = "GBPUSD"
IN_WINDOW_ONLY = ("outside session", "outside window", "outside entry window", "not enough history",
                  "outside its entry hours")


def random_bars(tf_minutes: int, days: int = 30, seed: int = 3, px: float = 1.27, step: float = 0.0004) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-08-03", periods=days * 1440 // tf_minutes, freq=f"{tf_minutes}min", tz="UTC")
    n = len(idx)
    close = px + rng.normal(0, step, n).cumsum()
    open_ = np.concatenate([[px], close[:-1]])
    high = np.maximum(open_, close) + rng.uniform(0, step, n)
    low = np.minimum(open_, close) - rng.uniform(0, step, n)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                         "tick_volume": rng.integers(50, 500, n), "spread": 10}, index=idx)


def _config(name: str) -> StrategyConfig:
    base = load_strategy_config(name, FIXTURE_CONFIG)
    return StrategyConfig(name=name, version=1, magic=base.magic, timeframe=base.timeframe, symbols=[SYMBOL],
                          defaults=base.defaults)


def _same(a, b, where: str) -> None:
    assert a.reason == b.reason, f"{where}: {a.reason!r} != {b.reason!r}"
    assert (a.signal is None) == (b.signal is None), where
    if a.signal is not None:
        for k in ("side", "entry", "sl", "tp", "expires_at"):
            assert getattr(a.signal, k) == getattr(b.signal, k), f"{where}: {k}"


@pytest.mark.parametrize("name", sorted(STRATEGIES))
def test_decisions_do_not_depend_on_bars_after_the_decision_bar(name, client):
    strat, cfg, spec = STRATEGIES[name], _config(name), client.spec(SYMBOL)
    tf_min = Timeframe(cfg.timeframe).seconds // 60
    bars = random_bars(tf_min, days=60 if tf_min < 15 else 150 if tf_min >= 60 else 30)
    feats = strat.prepare(bars, cfg, SYMBOL)
    ctx = strat.context(bars, feats) if hasattr(strat, "context") else None
    first = strat.history_bars(cfg, SYMBOL)
    assert first < len(bars) - 1000, (name, first, len(bars))
    checked = in_window = 0
    for i in range(first, len(bars), 7):
        close_t = (bars.index[i] + pd.Timedelta(minutes=tf_min)).to_pydatetime()
        if not strat.wants(bars.index[i].to_pydatetime(), cfg, SYMBOL):
            continue
        c = float(bars["close"].iat[i])
        tick = Tick(SYMBOL, close_t, round(c, 5), round(c + 10 * spec.point, 5))
        prefix = bars.iloc[:i + 1]
        live = strat.evaluate(MarketData(SYMBOL, prefix, tick, spec), cfg)  # features from the prefix only
        # the backtester's features, computed on the whole series, sliced to the prefix: must agree
        sliced = strat.evaluate(MarketData(SYMBOL, prefix, tick, spec, feats.iloc[:i + 1]), cfg)
        _same(live, sliced, f"{name} features @ {bars.index[i]}")
        if ctx is not None:  # and the whole-series fast path at index i
            fast = strat.evaluate_at(ctx, i, SYMBOL, spec, tick, cfg)
            _same(live, fast, f"{name} evaluate_at @ {bars.index[i]}")
        checked += 1
        in_window += live.reason not in IN_WINDOW_ONLY
    assert checked >= 20 and in_window >= 5, (name, checked, in_window)
