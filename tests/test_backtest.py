from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from bot.domain import Side
from bot.strategies import QuietRange
from research.backtest.costs import CostModel
from research.backtest.engine import Backtester, SymbolData, research_risk_config
from research.montecarlo import monte_carlo
from research.walkforward import grid, walk_forward, with_params
from tests.helpers import WINDOW_DAY, push_last, quiet_bars
from tests.test_strategy import LAST_OPEN, cfg

RISE = [1.1005, 1.1006, 1.1007, 1.1008, 1.1009, 1.1010]


def scenario(after: list[float]) -> pd.DataFrame:
    """Signal bar closes 22:30 (sell at range high); then bars following `after` closes."""
    bars = push_last(quiet_bars(LAST_OPEN), RISE)
    idx = pd.date_range(LAST_OPEN + timedelta(minutes=5), periods=len(after), freq="5min", tz="UTC")
    prev = 1.1010
    rows = []
    for c in after:
        rows.append({"open": prev, "high": max(prev, c) + 0.00005, "low": min(prev, c) - 0.00005, "close": c,
                     "tick_volume": 100, "spread": 10})
        prev = c
    return pd.concat([bars, pd.DataFrame(rows, index=idx)])


@pytest.fixture
def setup(client, risk_cfg):
    spec = client.spec("EURUSD")
    strat = cfg(exit={"sl_atr_mult": 2.0})
    risk = research_risk_config(risk_cfg, 1.0, ["EURUSD"])
    return spec, strat, risk


def run(setup, bars, costs=None, **kw):
    spec, strat, risk = setup
    bt = Backtester(QuietRange(), strat, risk, {"EURUSD": spec}, costs or CostModel(), 10_000, **kw)
    return bt.run({"EURUSD": SymbolData(bars)}, start=WINDOW_DAY)


def test_take_profit_trade(setup):
    res = run(setup, scenario([1.1008, 1.1006, 1.1004, 1.1003, 1.1003]))
    assert len(res.trades) == 1
    t = res.trades.iloc[0]
    assert t.side == Side.SELL.value and t.close_reason == "tp"
    assert t.open_time == WINDOW_DAY + timedelta(hours=22, minutes=30)
    assert t.open_price == pytest.approx(1.1010)  # sell at bid on the signal bar close
    assert t.close_price == pytest.approx(t.tp)
    assert t.r_multiple > 0 and t.profit > 0
    assert res.metrics["trades"] == 1


def test_stop_loss_trade(setup):
    res = run(setup, scenario([1.1012, 1.1016, 1.1020]))
    t = res.trades.iloc[0]
    assert t.close_reason == "sl" and t.r_multiple == pytest.approx(-1.0, abs=0.05)


def test_time_exit_when_window_closes(setup):
    res = run(setup, scenario([1.1009, 1.1010] * 6))
    t = res.trades.iloc[0]
    assert t.close_reason == "time"
    assert t.close_time == WINDOW_DAY + timedelta(hours=23)


def test_spread_blocks_entry(setup):
    spec, strat, risk = setup
    data = risk.model_dump()
    data["symbols"]["EURUSD"]["max_spread_points"] = 5  # data has 10-point spreads
    tight = type(risk).model_validate(data)
    bt = Backtester(QuietRange(), strat, tight, {"EURUSD": spec}, CostModel(), 10_000)
    res = bt.run({"EURUSD": SymbolData(scenario([1.1008, 1.1004]))}, start=WINDOW_DAY)
    assert res.trades.empty and res.blocks


def test_costs_are_charged(setup):
    res = run(setup, scenario([1.1008, 1.1006, 1.1004, 1.1003]), CostModel(commission_per_lot_side=3.5))
    t = res.trades.iloc[0]
    assert t.commission == pytest.approx(-7.0 * t.volume)


def test_swap_triple_wednesday(client):
    spec = client.spec("EURUSD")  # mock swap_long -5 points
    c = CostModel(rollover_utc="21:00")
    wed = datetime(2026, 10, 14, 20, 0, tzinfo=UTC)
    assert c.swap(spec, Side.BUY, 1.0, wed, wed + timedelta(hours=2)) == pytest.approx(-15.0)
    assert c.swap(spec, Side.BUY, 1.0, wed, wed + timedelta(minutes=30)) == 0.0
    sat = datetime(2026, 10, 17, 20, 0, tzinfo=UTC)
    assert c.swap(spec, Side.BUY, 1.0, sat, sat + timedelta(hours=2)) == 0.0  # forex: no weekend rollover charge


def test_montecarlo_shapes():
    out = monte_carlo(np.array([100, -50, 80, -40, 60, -30] * 5), 10_000, n=500)
    assert out["trades"] == 30 and 0 <= out["max_dd_pct_p50"] <= out["max_dd_pct_p95"]
    assert 0 <= out["prob_loss"] <= 1


def test_with_params_and_grid(strat_cfg):
    c = with_params(strat_cfg, {"exit.sl_atr_mult": 1.7, "range_bars": 20})
    assert c.params_for("EURUSD").exit.sl_atr_mult == 1.7 and c.params_for("BTCUSD").range_bars == 20
    assert len(grid({"a": [1, 2], "b": [3, 4, 5]})) == 6


def test_walk_forward_keeps_holdout_untouched(strat_cfg):
    seen = []

    class R:
        def __init__(self, m):
            self.metrics, self.trades = m, pd.DataFrame()

    def fake_run(c, start, end):
        seen.append((start, end))
        return R({"trades": 30, "profit_factor": c.params_for("EURUSD").exit.sl_atr_mult})

    s, e = datetime(2022, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)
    res = walk_forward(fake_run, strat_cfg, {"exit.sl_atr_mult": [1.0, 2.0]}, s, e)
    assert res.holdout_start == datetime(2025, 1, 1, tzinfo=UTC)
    assert all(end <= res.holdout_start for _, end in seen)
    assert all(p == {"exit.sl_atr_mult": 2.0} for p in res.folds["params"])


def test_research_risk_never_binds_account_limits(risk_cfg_complete):
    r = research_risk_config(risk_cfg_complete, 0.5, ["XAUUSD"])
    assert r.limits.risk_per_trade_pct == 0.5
    assert r.limits.max_drawdown_pct == 100 and r.limits.max_daily_loss_pct == 100  # owner's 10%/3% ignored here
    assert r.symbol("XAUUSD").max_spread_points == 1e9


def test_backtester_simulates_management(setup):
    """Break-even / trailing is simulated now (tests/test_management.py), so a config with it is accepted."""
    spec, _, risk = setup
    with_trailing = cfg(management={"breakeven_at_r": 1.0, "trail_atr_mult": 2.0, "trail_after_r": 1.5})
    bt = Backtester(QuietRange(), with_trailing, risk, {"EURUSD": spec}, CostModel(), 10_000)
    assert bt._mgmt["EURUSD"][0].trail_after_r == 1.5


def test_fast_path_equals_slow_path(client, broker, risk_cfg):
    """The vectorised context/evaluate_at path and the per-bar evaluate() path must trade identically."""
    from bot.config import StrategyConfig
    from bot.strategies import OrderBlock
    from bot.synthetic import resample

    m1 = broker.m1_bars("GBPUSDm")
    bars = resample(m1, 900)
    spec = client.spec("GBPUSD")
    strat_cfg = StrategyConfig(name="order_block", version=1, magic=1, timeframe="M15", symbols=["GBPUSD"],
                               defaults={"trend_filter": "none", "require_bos": False, "displacement_atr": 1.0,
                                         "session": {"start_utc": "00:00", "end_utc": "23:59"}})
    risk = research_risk_config(risk_cfg, 1.0, ["GBPUSD"])
    fast = Backtester(OrderBlock(), strat_cfg, risk, {"GBPUSD": spec}, CostModel(), 10_000)
    res_fast = fast.run({"GBPUSD": SymbolData(bars, m1)})

    class Slow:  # the same engine without the fast-path hooks
        name = "order_block"

        def __init__(self, inner):
            self._i = inner

        def history_bars(self, c, s):
            return self._i.history_bars(c, s)

        def wants(self, *a):
            return self._i.wants(*a)

        def wanted_mask(self, *a):
            return self._i.wanted_mask(*a)

        def prepare(self, *a):
            return self._i.prepare(*a)

        def evaluate(self, data, c):
            return self._i.evaluate(data, c)

        def generate_signal(self, data, c):
            return self.evaluate(data, c).signal

    slow = Backtester(Slow(OrderBlock()), strat_cfg, risk, {"GBPUSD": spec}, CostModel(), 10_000)
    res_slow = slow.run({"GBPUSD": SymbolData(bars, m1)})
    assert len(res_fast.trades) > 0
    pd.testing.assert_frame_equal(res_fast.trades, res_slow.trades)
    assert res_fast.skips == res_slow.skips and res_fast.blocks == res_slow.blocks
