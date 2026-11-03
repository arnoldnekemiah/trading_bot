"""Protecting winners and the other result improvements (FR-13, FR-36, FR-38): break-even / trailing stops shared by
the backtester, the paper tracker and the live bot; the bigger-trend filter without look-ahead; the currency
exposure cap; the AI paper trades and the open-AI-trade cap."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import fakeredis
import numpy as np
import pandas as pd
import pytest
from loguru import logger

from bot.adapters.base import BAR_COLUMNS
from bot.adapters.mt5_api import empty_frame
from bot.analysis import AI_MAGIC, AI_STRATEGY
from bot.bus import Bus
from bot.config import Management, StrategyConfig
from bot.domain import Side, Signal, Tick
from bot.fills import exit_label, managed_sl
from bot.paper import PaperTracker
from bot.risk import AccountState, check_entry, currency_legs, exposure_block
from bot.strategies import OrderBlock, QuietRange
from bot.strategies.structure import htf_block, htf_trend
from db.repo import Repo
from research.backtest.costs import CostModel
from research.backtest.engine import Backtester, SymbolData, research_risk_config
from tests import test_engine
from tests.test_analysis import _ai_levels
from tests.test_engine import cmd
from tests.test_strategy import cfg

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on

env = test_engine.env

T0 = datetime(2026, 10, 14, 10, 0, tzinfo=UTC)
UP = [1.1005, 1.1011, 1.1004, 1.0995, 1.0985]  # +1.1R, then back through the entry to below the stop
RUN = [1.1005, 1.1012, 1.1020, 1.1018, 1.1010]  # runs to +2R, then gives back 1R


# --------------------------------------------------------------------------- managed_sl


def test_managed_sl_trails_only_after_the_profit_threshold():
    buy = (Side.BUY, 1.1000, 1.0990)
    assert managed_sl(*buy, 1.0990, 1.1008, None, 0.0004, trail_after_r=1.0) is None  # +0.8R: not yet
    assert managed_sl(*buy, 1.0990, 1.1012, None, 0.0004, trail_after_r=1.0) == pytest.approx(1.1008)
    assert managed_sl(*buy, 1.1008, 1.1010, None, 0.0004, trail_after_r=1.0) is None  # never loosens
    assert managed_sl(Side.SELL, 1.1000, 1.1010, 1.1010, 1.0988, 1.0, None) == 1.1000  # break-even on a sell
    assert exit_label(Side.BUY, 1.1, 1.099, 1.099) == "sl" and exit_label(Side.BUY, 1.1, 1.099, 1.1) == "be"
    assert exit_label(Side.BUY, 1.1, 1.099, 1.1008) == "trail"


# --------------------------------------------------------------------------- backtester


def _bars(path: list[float]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """M5 history with a steady 0.0004 range (ATR 0.0004) before T0, then M1 bars following `path`."""
    idx5 = pd.date_range(T0 - timedelta(hours=10), T0 - timedelta(minutes=5), freq="5min", tz=UTC)
    m5 = pd.DataFrame({"open": 1.1, "high": 1.1002, "low": 1.0998, "close": 1.1, "tick_volume": 100, "spread": 0},
                      index=idx5)
    rows, prev = [], 1.1000
    for c in path:
        rows.append({"open": prev, "high": max(prev, c) + 0.00005, "low": min(prev, c) - 0.00005, "close": c,
                     "tick_volume": 10, "spread": 0})
        prev = c
    m1 = pd.DataFrame(rows, index=pd.date_range(T0, periods=len(path), freq="1min", tz=UTC))
    return m5, m1


def _exit(spec, risk_cfg, path, management=None):
    strat = cfg(management=management or {})
    bt = Backtester(QuietRange(), strat, research_risk_config(risk_cfg, 1.0, ["EURUSD"]), {"EURUSD": spec},
                    CostModel(), 10_000)
    m5, m1 = _bars(path)
    sig = Signal("quiet_range", "EURUSD", Side.BUY, 1.1000, 1.0990, 1.1050, "t", T0, T0 + timedelta(hours=2), 1)
    return bt._simulate_exit("EURUSD", SymbolData(m5, m1), sig, T0, 1.1000)


def test_backtest_break_even_turns_a_loser_into_a_scratch(client, risk_cfg):
    spec = client.spec("EURUSD")
    _, price, reason, mfe, mae = _exit(spec, risk_cfg, UP)
    assert reason == "sl" and price == pytest.approx(1.0990)  # unmanaged: the full stop
    assert mfe == pytest.approx(1.15, abs=0.01) and mae >= 1.0
    _, price, reason, *_ = _exit(spec, risk_cfg, UP, {"breakeven_at_r": 1.0})
    assert reason == "be" and price == pytest.approx(1.1000)


def test_backtest_trailing_locks_in_profit(client, risk_cfg):
    spec = client.spec("EURUSD")
    _, price, reason, *_ = _exit(spec, risk_cfg, RUN, {"trail_atr_mult": 1.0, "trail_after_r": 1.0})
    assert reason == "trail" and price == pytest.approx(1.1016, abs=1e-5)  # 2.0R high minus 1 ATR (0.0004)
    _, price, reason, *_ = _exit(spec, risk_cfg, RUN)
    assert reason == "time"  # unmanaged it rides the 5R target that never comes


def test_backtest_trailing_with_mixed_time_units(client, risk_cfg):
    """The exports store M1 in milliseconds and resampled bars in microseconds: trailing must still find the ATR
    (a unit mix-up once made every trailing variant identical to no management)."""
    spec = client.spec("EURUSD")
    strat = cfg(management={"trail_atr_mult": 1.0, "trail_after_r": 1.0})
    bt = Backtester(QuietRange(), strat, research_risk_config(risk_cfg, 1.0, ["EURUSD"]), {"EURUSD": spec},
                    CostModel(), 10_000)
    m5, m1 = _bars(RUN)
    m5.index, m1.index = m5.index.as_unit("us"), m1.index.as_unit("ms")
    sig = Signal("quiet_range", "EURUSD", Side.BUY, 1.1000, 1.0990, 1.1050, "t", T0, T0 + timedelta(hours=2), 1)
    _, price, reason, *_ = bt._simulate_exit("EURUSD", SymbolData(m5, m1), sig, T0, 1.1000)
    assert reason == "trail" and price == pytest.approx(1.1016, abs=1e-5)


def test_backtest_trades_carry_their_excursions(client, risk_cfg):
    from research.backtest.engine import EXCURSION_COLUMNS, TRADE_COLUMNS

    assert EXCURSION_COLUMNS == ["mfe_r", "mae_r"] and "mfe_r" not in TRADE_COLUMNS  # the lab cache keeps its shape


# --------------------------------------------------------------------------- paper tracker (same rule)


class FakeClient:
    def __init__(self, spec, m1: pd.DataFrame):
        self._spec, self.m1 = spec, m1

    def spec(self, symbol):
        return self._spec

    def bars_range(self, symbol, tf, start, end):
        return self.m1[(self.m1.index >= pd.Timestamp(start)) & (self.m1.index < pd.Timestamp(end))]

    def tick(self, symbol):
        last = float(self.m1["close"].iloc[-1])
        return Tick(symbol, self.m1.index[-1].to_pydatetime(), last, last)


def test_paper_trades_use_the_same_break_even(client):
    spec = client.spec("EURUSD")
    _, m1 = _bars(UP)
    repo = Repo("sqlite://")
    repo.create_all()
    tracker = PaperTracker(FakeClient(spec, m1), repo, Bus(fakeredis.FakeRedis(decode_responses=True)))
    tracker.management = lambda strategy, symbol: (Management(breakeven_at_r=1.0), None)
    sig = Signal("order_block", "EURUSD", Side.BUY, 1.1000, 1.0990, 1.1050, "t", T0, T0 + timedelta(hours=2), 1)
    tracker.open(sig, Tick("EURUSD", T0 - timedelta(seconds=1), 1.1000, 1.1000), 0.0)
    assert tracker.update(T0 + timedelta(minutes=10)) == 1
    (t,) = repo.trades(kind="paper")
    assert t.close_reason == "be" and t.r_multiple == pytest.approx(0.0)


def test_paper_trade_without_a_new_m1_bar_closes_on_the_tick_without_an_error(client):
    """MT5 has no closed M1 bar since the last check: the adapter's empty frame is filtered by time without
    raising, and the live tick still closes the trade at its target."""
    class NoBarsClient(FakeClient):
        def bars_range(self, symbol, tf, start, end):
            return empty_frame(BAR_COLUMNS)

        def tick(self, symbol):
            return Tick(symbol, T0 + timedelta(minutes=5), 1.1051, 1.1051)

    repo = Repo("sqlite://")
    repo.create_all()
    tracker = PaperTracker(NoBarsClient(client.spec("EURUSD"), None), repo,
                           Bus(fakeredis.FakeRedis(decode_responses=True)))
    sig = Signal("order_block", "EURUSD", Side.BUY, 1.1000, 1.0990, 1.1050, "t", T0, T0 + timedelta(hours=2), 1)
    tracker.open(sig, Tick("EURUSD", T0, 1.1000, 1.1000), 0.0)
    errors: list[str] = []
    sink = logger.add(lambda m: errors.append(str(m)), level="ERROR", format="{message}")
    try:
        assert tracker.update(T0 + timedelta(minutes=5)) == 1
    finally:
        logger.remove(sink)
    assert errors == []
    (t,) = repo.trades(kind="paper")
    assert t.close_reason == "tp" and t.r_multiple == pytest.approx(5.0)


# --------------------------------------------------------------------------- bigger-trend filter


def test_htf_trend_has_no_look_ahead_and_blocks_counter_trend():
    idx = pd.date_range("2026-01-05", periods=4000, freq="15min", tz=UTC)
    c = pd.Series(np.linspace(1.0, 2.0, 4000), index=idx)
    bars = pd.DataFrame({"open": c, "high": c, "low": c, "close": c}, index=idx)
    v = htf_trend(bars, "h4", timedelta(minutes=15))
    later = bars.copy()
    later.iloc[3000:] = 0.5  # the future changes ...
    w = htf_trend(later, "h4", timedelta(minutes=15))
    assert np.array_equal(v[:3000], w[:3000])  # ... the past does not
    assert v[-1] == 1 and v[0] == 0  # rising: up once warmed up
    assert htf_block("h4", -1, 1.0) == "against the H4 trend" and htf_block("h4", 1, 1.0) is None
    assert htf_block("h1", 1, 0.0) == "H1 trend warming up" and htf_block("none", -1, 1.0) is None


def test_strategy_param_and_history_grow_with_the_filter():
    base = {"htf_trend": "h4", "trend_filter": "none"}
    on = StrategyConfig(name="order_block", version=1, magic=1, symbols=["XAUUSD"], timeframe="M15", defaults=base)
    off = StrategyConfig(name="order_block", version=1, magic=1, symbols=["XAUUSD"], timeframe="M15",
                         defaults={"trend_filter": "none"})
    ob = OrderBlock()
    assert ob.history_bars(on, "XAUUSD") > ob.history_bars(off, "XAUUSD") >= 300
    assert on.params_for("XAUUSD").management.breakeven_at_r is None


# --------------------------------------------------------------------------- currency exposure cap


def test_currency_legs_and_the_exposure_cap(client, risk_cfg_complete):
    assert currency_legs("EURUSD", "sell") == {"EUR": -1, "USD": 1}
    assert currency_legs("XAUUSD", "buy") == {"XAU": 1, "USD": -1}
    held = [("EURUSD", "sell")]
    assert "long USD already held by EURUSD" in exposure_block("GBPUSD", "sell", held, 1)
    assert exposure_block("GBPUSD", "sell", held, 2) is None and exposure_block("BTCUSD", "buy", held, 1) is None
    eur = client.spec("EURUSD")
    now = datetime(2026, 10, 14, 10, 30, tzinfo=UTC)
    sig = Signal("order_block", "EURUSD", Side.SELL, 1.1000, 1.1020, 1.0980, "t", now, now + timedelta(hours=1), 1)
    state = AccountState(10_000, 10_000, 10_000, open_total=1, open_by_symbol={"GBPUSD": 1},
                         open_positions=[("GBPUSD", "sell")])
    tick = Tick("EURUSD", now, 1.1000, 1.1001)
    assert check_entry(sig, eur, tick, risk_cfg_complete, state, now).allowed  # off by default
    capped = risk_cfg_complete.model_copy(update={"max_same_currency_direction": 1})
    d = check_entry(sig, eur, tick, capped, state, now)
    assert not d.allowed and "long USD already held by GBPUSD" in d.reason


# --------------------------------------------------------------------------- AI paper trades, AI cap


def test_ai_paper_trade_in_any_mode(env):
    sl, tp = _ai_levels(env)
    ack = env.engine.handle_command(cmd("ai_paper", symbol="EURUSD", side="buy", sl=sl, tp=tp, reasoning="[weak] x",
                                        why="lower-ranked idea this scan"))
    assert ack.ok, ack.message
    (t,) = env.repo.open_trades("paper")
    assert t.strategy == AI_STRATEGY and t.sl == sl and env.broker.sent == []
    (s,) = [s for s in env.repo.signals() if s.strategy == AI_STRATEGY]
    assert s.status == "paper" and "lower-ranked idea this scan" in s.reason
    bad = env.engine.handle_command(cmd("ai_paper", symbol="EURUSD", side="sell", sl=sl, tp=tp, reasoning="x"))
    assert not bad.ok  # the stop is on the wrong side for a sell


def test_ai_scanner_never_holds_more_than_two_ai_trades(env, monkeypatch):
    env.complete_risk()
    eng = env.engine
    eng.handle_command(cmd("set_mode", mode="auto"))
    eng.handle_command(cmd("ai_auto", enabled=True))
    monkeypatch.setattr(eng.client, "positions",
                        lambda magics=None: [SimpleNamespace(magic=AI_MAGIC), SimpleNamespace(magic=AI_MAGIC)])
    sl, tp = _ai_levels(env)
    ack = eng.handle_command(cmd("ai_trade", symbol="EURUSD", side="buy", sl=sl, tp=tp, reasoning="x", auto=True))
    assert not ack.ok and "2 AI trades open or waiting as entry plans (max 2)" in ack.message and env.broker.sent == []
