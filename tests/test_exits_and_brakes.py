"""FR-48 exits (partial take-profit, stale exit, structure / previous-day targets, volatility band, the trend
pullback engine) and FR-49 brakes (weekly loss, open risk, strategy pauses, drift auto-pause), FR-50 fidelity line."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from bot.analytics.scorecards import significance
from bot.config import RiskConfig, StrategyConfig
from bot.domain import Side, Signal, Tick
from bot.fills import blended_exit, partial_hit, partial_level, profit_r, stale
from bot.indicators import atr_percentile, vol_ratio
from bot.paper import PaperTracker
from bot.risk import AccountState, Verdict, check_entry, open_risk
from bot.strategies import OrderBlock, QuietRange, SessionBreakout, TrendPullback
from bot.strategies.base import MarketData
from dashboard.tables import fidelity_items
from research.backtest.costs import CostModel
from research.backtest.engine import Backtester, SymbolData, research_risk_config
from tests import test_engine
from tests.test_engine import cmd
from tests.test_management import T0, FakeClient, _bars
from tests.test_price_action import DAY, bullish_ob_bars, flat, frame, tick, zone_cfg
from tests.test_strategy import cfg as qr_cfg

pytestmark = pytest.mark.usefixtures("ai_trading")
env = test_engine.env  # the engine test environment (fixture)


@pytest.fixture
def spec(client):
    return client.spec("GBPUSD")


# M1 paths from 1.1000 (stop 1.0990, target 1.1050): a 1R+ excursion then back through the stop; a slow drift
UP_THEN_STOP = [1.1005, 1.1010, 1.1012, 1.1005, 1.0995, 1.0989]
FLAT = [1.1001, 1.1000, 1.1001, 1.1000, 1.1001, 1.1000, 1.1001, 1.1000, 1.1001, 1.1000, 1.1001, 1.1000]


def _exit(spec, risk_cfg, path, management=None, sig=None):
    strat = qr_cfg(management=management or {})
    bt = Backtester(QuietRange(), strat, research_risk_config(risk_cfg, 1.0, ["EURUSD"]), {"EURUSD": spec},
                    CostModel(), 10_000)
    m5, m1 = _bars(path)
    sig = sig or Signal("quiet_range", "EURUSD", Side.BUY, 1.1000, 1.0990, 1.1050, "t", T0, T0 + timedelta(hours=2), 1)
    return bt._simulate_exit("EURUSD", SymbolData(m5, m1), sig, T0, 1.1000)


# --------------------------------------------------------------------------- fills helpers


def test_partial_and_stale_helpers():
    assert partial_level(Side.BUY, 1.1000, 1.0990, 1.0) == pytest.approx(1.1010)
    assert partial_level(Side.SELL, 1.1000, 1.1010, 1.5) == pytest.approx(1.0985)
    assert partial_hit(Side.BUY, 1.1010, 1.1011, 1.1000, 0.0001) and not partial_hit(Side.BUY, 1.1010, 1.1009, 1.1, 0)
    assert not partial_hit(Side.SELL, 1.0985, 1.1000, 1.0985, 0.0001)  # the ask low (1.0986) stays above it
    assert partial_hit(Side.SELL, 1.0985, 1.1000, 1.0984, 0.0001)  # the ask low reaches it exactly
    assert blended_exit(None, 0.5, 1.2) == 1.2 and blended_exit(1.1010, 0.5, 1.0990) == pytest.approx(1.1000)
    assert profit_r(Side.BUY, 1.1000, 1.0990, 1.1005) == pytest.approx(0.5)
    assert stale(Side.BUY, 1.1000, 1.0990, 1.1002, 0.3) and not stale(Side.BUY, 1.1000, 1.0990, 1.1004, 0.3)


# --------------------------------------------------------------------------- backtest and paper exits


def test_backtest_partial_take_profit_blends_the_exit(client, risk_cfg):
    spec = client.spec("EURUSD")
    _, price, reason, *_ = _exit(spec, risk_cfg, UP_THEN_STOP)
    assert reason == "sl" and price == pytest.approx(1.0990)  # unmanaged: the full loss
    _, price, reason, *_ = _exit(spec, risk_cfg, UP_THEN_STOP, {"partial_tp_r": 1.0})
    assert reason == "sl" and price == pytest.approx(1.1000, abs=1e-5)  # half banked at +1R, half at -1R: scratch


def test_backtest_stale_exit_closes_a_trade_going_nowhere(client, risk_cfg):
    spec = client.spec("EURUSD")
    _, _, reason, *_ = _exit(spec, risk_cfg, FLAT)
    assert reason == "time"  # unmanaged it just sits there until the time exit
    when, price, reason, *_ = _exit(spec, risk_cfg, FLAT, {"stale_after_bars": 1})  # one M5 bar = 5 M1 bars
    assert reason == "stale" and when == T0 + timedelta(minutes=4, seconds=59) and price == pytest.approx(1.1001)
    _, _, reason, *_ = _exit(spec, risk_cfg, [1.1004] * 12, {"stale_after_bars": 1, "stale_min_r": 0.3})
    assert reason == "time"  # 0.4R in profit at the check: it runs on


def test_paper_tracker_banks_the_partial_and_blends_the_result(client):
    from db.repo import Repo

    spec = client.spec("EURUSD")
    _, m1 = _bars(UP_THEN_STOP)
    repo = Repo("sqlite://")
    repo.create_all()
    tracker = PaperTracker(FakeClient(spec, m1), repo, SimpleNamespace(publish_event=lambda *a, **k: None))
    mgmt = StrategyConfig(name="quiet_range", version=1, magic=1, symbols=["EURUSD"],
                          defaults={"management": {"partial_tp_r": 1.0}}).params_for("EURUSD").management
    tracker.management = lambda s, sym: (mgmt, None, timedelta(minutes=5))
    sig = Signal("quiet_range", "EURUSD", Side.BUY, 1.1000, 1.0990, 1.1050, "t", T0, T0 + timedelta(hours=2), 1)
    tid = tracker.open(sig, Tick("EURUSD", T0, 1.1, 1.1), 0.0)
    tracker.update(T0 + timedelta(minutes=len(UP_THEN_STOP)))
    t = repo.get_trade(tid)
    assert t.status == "closed" and t.close_reason == "sl" and t.r_multiple == pytest.approx(0.0, abs=0.01)


# --------------------------------------------------------------------------- strategy exits and filters


def test_zone_structure_target_uses_the_next_opposing_level(spec):
    bars = bullish_ob_bars(1.2704, 1.2712)
    plain = OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), zone_cfg("order_block"))
    assert plain.signal is not None
    structured = OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec),
                                       zone_cfg("order_block", exit={"tp": "structure", "min_target_r": 0.5}))
    assert structured.signal is not None and "structure target" in structured.signal.reason
    assert structured.signal.tp == pytest.approx(1.2760, abs=1e-4)  # the confirmed swing high after the impulse
    assert structured.signal.tp != plain.signal.tp and structured.signal.sl == plain.signal.sl
    far = OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec),
                                zone_cfg("order_block", exit={"tp": "structure", "min_target_r": 5.0}))
    assert far.signal.tp == plain.signal.tp  # no level far enough away: the rr target stays


def test_volatility_band_blocks_outside_its_percentiles(spec):
    bars = bullish_ob_bars(1.2704, 1.2712)
    quiet = zone_cfg("order_block", vol_band={"lookback_bars": 50, "min_percentile": 0, "max_percentile": 100})
    assert OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), quiet).signal is not None
    narrow = zone_cfg("order_block", vol_band={"lookback_bars": 50, "min_percentile": 0, "max_percentile": 1})
    d = OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), narrow)
    assert d.signal is None and "volatility outside band" in d.reason
    pct = atr_percentile(pd.Series(np.arange(100, dtype=float)), 20)
    assert pct.iloc[-1] == 100.0 and np.isnan(pct.iloc[3])


def test_breakout_previous_day_target(spec):
    from tests.test_price_action import br_cfg

    day = DAY
    rows = flat(96 * 2 + 28, 1.2700, 0.0004)  # two flat days (prev day high ~1.2704) then the London bar
    rows[-1] = (1.2703, 1.2741, 1.2702, 1.2740)
    bars = frame(rows, day + timedelta(hours=7))
    plain = SessionBreakout().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), br_cfg())
    prev = SessionBreakout().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), br_cfg(tp="prev_day"))
    assert plain.signal is not None and prev.signal is not None
    assert prev.signal.tp == plain.signal.tp  # the previous day's high is below the entry: rr target stays
    assert "R" in prev.signal.reason


def _trend_bars(direction: int, n: int = 700) -> pd.DataFrame:
    """H1 bars trending `direction` with a 3-bar pullback to the fast EMA and a rejection candle at the end."""
    idx = pd.date_range("2026-06-01", periods=n, freq="1h", tz="UTC")
    close = 1.2 + direction * np.linspace(0, 0.06, n)
    close[-4:-1] -= direction * np.array([0.0015, 0.0030, 0.0040])  # the pullback
    close[-1] = close[-5] + direction * 0.0005  # closes back with the trend
    open_ = np.concatenate([[close[0]], close[:-1]])
    open_[-1] = close[-2]
    hi, lo = np.maximum(open_, close) + 0.0005, np.minimum(open_, close) - 0.0005
    return pd.DataFrame({"open": open_, "high": hi, "low": lo, "close": close, "tick_volume": 100, "spread": 10},
                        index=idx)


def _tp_cfg(**defaults) -> StrategyConfig:
    return StrategyConfig(name="trend_pullback", version=1, magic=260107, timeframe="H1", symbols=["GBPUSD"],
                          defaults={"exit": {"rr": 2.0, "sl_buffer_atr": 0.3, "max_hold_minutes": 4320,
                                             "exit_before_rollover": False}, **defaults})


def test_trend_pullback_buys_the_rejection_in_an_uptrend_and_sells_in_a_downtrend(spec):
    strat = TrendPullback()
    for direction, side in ((1, Side.BUY), (-1, Side.SELL)):
        bars = _trend_bars(direction)
        t = Tick("GBPUSD", bars.index[-1].to_pydatetime() + timedelta(hours=1), float(bars["close"].iat[-1]),
                 float(bars["close"].iat[-1]) + 0.0001)
        d = strat.evaluate(MarketData("GBPUSD", bars, t, spec), _tp_cfg())
        assert d.signal is not None, d.reason
        assert d.signal.side is side and d.signal.expires_at == t.time + timedelta(days=3)
        risk = abs(d.signal.entry - d.signal.sl)
        assert abs(d.signal.tp - d.signal.entry) == pytest.approx(2 * risk, rel=1e-3)
    flat_bars = _trend_bars(1)
    flat_bars["close"] = 1.2
    flat_bars["open"] = 1.2
    flat_bars["high"], flat_bars["low"] = 1.2005, 1.1995
    t = Tick("GBPUSD", flat_bars.index[-1].to_pydatetime() + timedelta(hours=1), 1.2, 1.2001)
    assert strat.evaluate(MarketData("GBPUSD", flat_bars, t, spec), _tp_cfg()).reason == "no trend"
    assert strat.history_bars(_tp_cfg(), "GBPUSD") >= 600 and strat.wants(T0, _tp_cfg(), "GBPUSD")
    with pytest.raises(ValueError):
        _tp_cfg(ema_fast=60)


# --------------------------------------------------------------------------- brakes


def test_open_risk_cap_and_weekly_loss(client, risk_cfg_complete):
    spec = client.spec("EURUSD")
    positions = [SimpleNamespace(symbol="EURUSD", side=Side.BUY, price_open=1.1000, sl=1.0980, volume=0.5),
                 SimpleNamespace(symbol="EURUSD", side=Side.SELL, price_open=1.1000, sl=1.0990, volume=0.5)]  # 2nd: BE+
    assert open_risk(positions, {"EURUSD": spec}) == pytest.approx(100.0)  # 20 pips x 0.5 lot
    sig = Signal("quiet_range", "EURUSD", Side.BUY, 1.1000, 1.0980, 1.1040, "t", T0, T0 + timedelta(hours=1), 1)
    t = Tick("EURUSD", T0, 1.1000, 1.1001)
    capped = risk_cfg_complete.model_copy(update={"max_open_risk_pct": 1.5})
    st = AccountState(equity=10_000, day_start_equity=10_000, peak_equity=10_000, open_risk_pct=1.0)
    d = check_entry(sig, spec, t, capped, st, T0)  # 1% open + 1% new > 1.5%
    assert d.verdict is Verdict.BLOCK and "open risk would be 2.00%" in d.reason
    assert check_entry(sig, spec, t, capped, AccountState(10_000, 10_000, 10_000, open_risk_pct=0.4), T0).allowed
    weekly = risk_cfg_complete.model_copy(update={"max_weekly_loss_pct": 4.0})
    lost = AccountState(10_000, 10_000, 10_000, bot_day_pct=-0.5, bot_week_pct=-4.2)
    d = check_entry(sig, spec, t, weekly, lost, T0)
    assert d.verdict is Verdict.FORCE_OFF and "weekly loss 4.20%" in d.reason
    assert check_entry(sig, spec, t, risk_cfg_complete, lost, T0).allowed  # no weekly limit set: as before


def test_vol_ratio_feeds_the_adaptive_risk(client, risk_cfg_complete):
    idx = pd.date_range("2026-01-01", periods=120, freq="15min", tz="UTC")
    rng = np.concatenate([np.full(100, 0.0004), np.full(20, 0.0012)])  # the last 20 bars three times as wild
    bars = pd.DataFrame({"open": 1.1, "high": 1.1 + rng, "low": 1.1 - rng, "close": 1.1, "spread": 1}, index=idx)
    ratio = vol_ratio(bars)
    assert ratio is not None and ratio > 2.0 and vol_ratio(bars.iloc[:10]) is None
    spec = client.spec("EURUSD")
    sig = Signal("quiet_range", "EURUSD", Side.BUY, 1.1000, 1.0980, 1.1040, "t", T0, T0 + timedelta(hours=1), 1)
    from bot.config import AdaptiveRisk

    adaptive = AdaptiveRisk(high_vol_atr_ratio=1.5, high_vol_multiplier=0.5)
    cfg = risk_cfg_complete.model_copy(update={"adaptive": adaptive})
    st = AccountState(10_000, 10_000, 10_000)
    calm = check_entry(sig, spec, Tick("EURUSD", T0, 1.1, 1.1001), cfg, st, T0, atr_ratio=1.0)
    wild = check_entry(sig, spec, Tick("EURUSD", T0, 1.1, 1.1001), cfg, st, T0, atr_ratio=ratio)
    assert wild.volume == pytest.approx(calm.volume / 2, rel=0.05)


def _losing_trades(repo, when, n, strategy="quiet_range", symbol="EURUSD", r=-1.0):
    ids = []
    for k in range(n):
        tid = repo.open_trade(kind="live", strategy=strategy, config_version=1, symbol=symbol, side="buy", magic=1,
                              volume=0.1, open_time=when - timedelta(hours=2 * (n - k)), open_price=1.1, sl=1.098,
                              tp=1.104, initial_sl=1.098)
        repo.close_trade(tid, close_time=when - timedelta(hours=2 * (n - k) - 1), close_price=1.098, close_reason="sl",
                         profit=-10.0 * (1 if r < 0 else -1), commission=0.0, swap=0.0, r_multiple=r)
        ids.append(tid)
    return ids


def test_a_strategy_pair_pauses_itself_after_losses_in_a_row(env):
    env.complete_risk(strategy_pause={"max_consecutive_losses": 3, "max_daily_loss_r": None})
    now = env.clock.now()
    ids = _losing_trades(env.repo, now, 2)
    env.engine._check_strategy_pause({"trade_id": ids[-1]}, now)
    assert env.bus.is_enabled("quiet_range", "EURUSD")  # two in a row: not yet
    ids = _losing_trades(env.repo, now, 1)
    env.engine._check_strategy_pause({"trade_id": ids[-1]}, now)
    assert not env.bus.is_enabled("quiet_range", "EURUSD")
    assert any(a.action == "strategy_paused_losses" for a in env.repo.audit_log())
    env.bus.set_switch("quiet_range", "EURUSD", True)
    env.complete_risk(strategy_pause={"max_consecutive_losses": None, "max_daily_loss_r": 2.5})
    env.engine._check_strategy_pause({"trade_id": ids[-1]}, now)  # three trades today at -1R each = -3R
    assert not env.bus.is_enabled("quiet_range", "EURUSD")
    assert any(a.action == "strategy_paused_daily_r" for a in env.repo.audit_log())


def test_drift_significance_and_the_daily_auto_pause(env, monkeypatch):
    live = pd.Series([-0.6] * 15 + [0.4] * 10)  # avg -0.2R over 25 trades
    assert significance(live, 0.3)["significant"] and significance(live, 0.3)["z"] > 2
    assert not significance(live.iloc[:10], 0.3)["significant"]  # too few trades
    assert significance(None, 0.3) == {"z": None, "significant": False}
    assert not significance(live, -0.1)["significant"]  # the backtest was no better
    import bot.analytics.scorecards as sc

    rows = [{"kind": "live", "strategy": "quiet_range", "symbol": "EURUSD", "significant": True, "avg_r": -0.2,
             "trades": 25, "bt_avg_r": 0.3},
            {"kind": "paper", "strategy": "quiet_range", "symbol": "GBPUSD", "significant": True, "avg_r": -0.5,
             "trades": 30, "bt_avg_r": 0.3}]
    monkeypatch.setattr(sc, "drift_check", lambda repo, tol, now: rows)
    env.engine._daily_drift_check(env.clock.now())
    assert env.bus.is_enabled("quiet_range", "EURUSD")  # drift_auto_pause is off by default
    env.complete_risk(drift_auto_pause=True)
    env.engine._daily_drift_check(env.clock.now())
    assert not env.bus.is_enabled("quiet_range", "EURUSD") and env.bus.is_enabled("quiet_range", "GBPUSD")
    assert any(a.action == "strategy_paused_drift" for a in env.repo.audit_log())


def test_brakes_default_off_and_the_fidelity_strip():
    r = RiskConfig()
    assert r.max_weekly_loss_pct is None and r.max_open_risk_pct is None and not r.drift_auto_pause
    assert r.strategy_pause.max_consecutive_losses is None and r.strategy_pause.max_daily_loss_r is None
    labels = [i[0] for i in fidelity_items({"missed_candles": 2, "disconnects_today": 1,
                                            "spread_paused": {"XAUUSD": "x"}, "rollover_utc": "21:00",
                                            "trading_day": "utc"})]
    assert any("2 missed candle" in x for x in labels) and any("XAUUSD" in x for x in labels)
    assert fidelity_items({})  # an empty state still draws the strip


def test_live_partial_take_profit_closes_half_and_keeps_the_rest(env, monkeypatch):
    """The owner set partial_tp_r on the strategy: once the trade is 1R up, half the lots are banked; the rest keeps
    its SL/TP, and the closed trade carries one blended result."""
    from tests.test_engine import _shift_market

    env.strat.expires_min = 240
    env.strat.dist = 0.0040  # a 40-pip stop and a 40-pip (1R) target: the partial is taken at +0.5R
    env.complete_risk()
    eng = env.engine
    base = eng.strat_cfgs["quiet_range"]
    eng.strat_cfgs["quiet_range"] = base.model_copy(update={"defaults": {**base.defaults, "management": {
        "partial_tp_r": 0.5}}})
    eng.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    (trade,) = env.repo.open_trades("live")
    (pos,) = env.broker.positions()
    assert pos.volume == trade.volume == 0.25  # 1% of 10,000 over 40 pips
    _shift_market(env, monkeypatch, +0.0025)  # past +0.5R, short of the +1R target
    env.tick(minutes=1)
    (pos,) = env.broker.positions()
    assert pos.volume == pytest.approx(0.13) and env.repo.get_trade(trade.id).status == "open"  # 0.12 banked
    assert any(a.action == "partial_close" and a.details["lots"] == 0.12 for a in env.repo.audit_log())
    env.tick(minutes=1)  # no second partial
    assert env.broker.positions()[0].volume == pytest.approx(0.13)
    eng.close_all("test")
    t = env.repo.get_trade(trade.id)
    assert t.status == "closed" and t.volume == 0.25 and t.profit is not None and t.r_multiple is not None
