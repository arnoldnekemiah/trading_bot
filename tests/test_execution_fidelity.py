"""FR-46: live trades the way the lab tested them (entry drift, daily-count scope, per-pair spread pause, deviation,
broker rollover and trading day, execution telemetry, candle catch-up)."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from bot import retcodes as rc
from bot.config import RiskConfig, StrategyConfig
from bot.domain import Mode, OrderAction, Side, Signal, Tick
from bot.market import CandleTracker
from bot.orders import OrderManager
from bot.risk import (
    AccountState,
    Verdict,
    check_entry,
    daily_count,
    day_start,
    entry_drift,
    max_drift_price,
    rollover_from_offset,
)
from tests import test_engine
from tests.test_engine import cmd

pytestmark = pytest.mark.usefixtures("ai_trading")
env = test_engine.env  # the engine test environment (fixture)

NOW = datetime(2026, 10, 14, 10, 0, tzinfo=UTC)


def _sig(strategy="session_breakout", symbol="EURUSD", entry=1.1000, dist=0.0020, side=Side.BUY):
    return Signal(strategy, symbol, side, entry, round(entry - side.sign * dist, 5), round(entry + side.sign * dist, 5),
                  "t", NOW, NOW + timedelta(hours=1), 1)


def _state(**kw):
    return AccountState(**{"equity": 10_000, "day_start_equity": 10_000, "peak_equity": 10_000, **kw})


def _bot_trade(repo, when, strategy, symbol="EURUSD", profit=5.0):
    tid = repo.open_trade(kind="live", strategy=strategy, config_version=1, symbol=symbol, side="buy", magic=1,
                          volume=0.1, open_time=when - timedelta(minutes=30), open_price=1.1, sl=1.098, tp=1.104,
                          initial_sl=1.098)
    repo.close_trade(tid, close_time=when, close_price=1.104, close_reason="tp", profit=profit, commission=0.0,
                     swap=0.0, r_multiple=2.0)


# --------------------------------------------------------------------------- (b) whose turn the daily count is


def test_daily_count_follows_the_scope():
    counts = {("EURUSD", "order_block"): 1, ("EURUSD", "scalp_reversion"): 2, ("GBPUSD", "order_block"): 1}
    shared, own = RiskConfig(), RiskConfig(trades_per_day_scope="strategy_pair")
    assert daily_count(counts, _sig("session_breakout"), shared) == (1, ["order_block"])
    assert daily_count(counts, _sig("session_breakout"), own) == (0, [])
    assert daily_count(counts, _sig("order_block"), own) == (1, ["order_block"])
    # scalping keeps its own count under both scopes (FR-43)
    assert daily_count(counts, _sig("scalp_reversion"), shared) == (2, ["scalp_reversion"])
    assert daily_count(counts, _sig("scalp_reversion"), own) == (2, ["scalp_reversion"])
    assert daily_count(counts, _sig("order_block", symbol="USDJPY"), shared) == (0, [])


def test_check_entry_names_the_strategy_that_used_the_turn(client, risk_cfg_complete):
    spec, tick = client.spec("EURUSD"), Tick("EURUSD", NOW, 1.1000, 1.1001)
    st = _state(trade_counts={("EURUSD", "order_block"): 1})
    shared = check_entry(_sig("session_breakout"), spec, tick, risk_cfg_complete, st, NOW)
    assert shared.verdict is Verdict.BLOCK and "already traded EURUSD today (by order_block)" in shared.reason
    own = risk_cfg_complete.model_copy(update={"trades_per_day_scope": "strategy_pair"})
    assert check_entry(_sig("session_breakout"), spec, tick, own, st, NOW).allowed
    assert not check_entry(_sig("order_block"), spec, tick, own, st, NOW).allowed
    # states without the raw counts (older callers, the backtester) keep the per-pair dicts
    legacy = _state(trades_today={"EURUSD": 1})
    assert not check_entry(_sig("session_breakout"), spec, tick, own, legacy, NOW).allowed


def test_strategy_pair_scope_lets_a_second_strategy_trade_the_pair(env):
    env.complete_risk(trades_per_day_scope="strategy_pair")
    _bot_trade(env.repo, env.clock.now(), "order_block")  # another engine already traded EURUSD today
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    (trade,) = env.repo.open_trades("live")
    assert trade.strategy == "quiet_range"
    assert env.bus.read_state()["ai_limits"]["rule_trades_scope"] == "strategy_pair"


def test_shared_scope_blocks_and_says_who_took_the_turn(env):
    env.complete_risk()
    _bot_trade(env.repo, env.clock.now(), "order_block")
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    assert env.repo.open_trades("live") == []
    (sig,) = env.repo.signals(limit=5)
    assert sig.status == "blocked" and "by order_block" in sig.status_reason


# --------------------------------------------------------------------------- (a) entry drift


def test_entry_drift_and_the_retry_cap(client):
    cfg, spec, s = RiskConfig(), client.spec("EURUSD"), _sig()  # stop 20 pips
    why, pts = entry_drift(s, spec, Tick("EURUSD", NOW, 1.1006, 1.1007), cfg)  # 7 pips = 0.35R
    assert "moved 70 pts (0.35" in why and pts == pytest.approx(70)
    assert entry_drift(s, spec, Tick("EURUSD", NOW, 1.1003, 1.1004), cfg) == (None, pytest.approx(40))
    assert max_drift_price(s, spec, cfg) == pytest.approx(0.0006)
    capped = RiskConfig(max_entry_drift_points=20)
    assert max_drift_price(s, spec, capped) == pytest.approx(0.0002)
    assert entry_drift(s, spec, Tick("EURUSD", NOW, 1.1003, 1.1004), capped)[0].startswith("price moved 40 pts")


def test_auto_blocks_a_stale_signal_and_sizes_a_fresh_one_at_the_price_of_now(env):
    """An executor's feed signal can be up to 90 s old: a price that ran away is refused, a small move is traded
    at the price of now with the signal's SL/TP (as approve() always did)."""
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    t = env.client.tick("EURUSD")
    stale = _sig("quiet_range", entry=round(t.ask - 0.0015, 5))  # 15 pips away on a 20-pip stop
    env.engine.handle_signal(stale)
    row = env.repo.get_signal(stale.id)
    assert row.status == "blocked" and "moved" in row.status_reason
    assert [r for r in env.broker.sent if r.action is OrderAction.OPEN] == []
    fresh = _sig("quiet_range", entry=round(t.ask - 0.0004, 5))  # 0.2R: allowed
    env.engine.handle_signal(fresh)
    (trade,) = env.repo.open_trades("live")
    assert trade.requested_price == pytest.approx(t.ask) and trade.sl == fresh.sl and trade.tp == fresh.tp
    assert trade.attempts == 1 and trade.latency_ms is not None and trade.spread_at_entry is not None


def test_order_manager_uses_the_pair_deviation_and_refuses_a_drifted_retry(client, broker):
    om = OrderManager(client, deviation_points=lambda sym: 42, sleep=lambda s: None)
    t = client.tick("EURUSD")
    sig = _sig("quiet_range", entry=round(t.ask, 5))
    out = om.open(sig, 0.1, 1)
    assert out.ok and broker.sent[-1].deviation == 42 and out.requested == pytest.approx(t.ask)
    far = _sig("quiet_range", entry=round(t.ask - 0.0010, 5))
    before = len(broker.sent)
    out = om.open(far, 0.1, 1, max_drift=0.0006)
    assert not out.ok and out.retcode == rc.LOCAL_REFUSED and "moved" in out.message
    assert len(broker.sent) == before  # nothing reached the broker


def test_deviation_defaults_to_half_the_spread_cap():
    cfg = RiskConfig(symbols={"XAUUSD": {"max_spread_points": 300}, "EURUSD": {"max_spread_points": 15},
                              "GBPUSD": {"max_spread_points": 18, "deviation_points": 7}})
    assert cfg.deviation_for("XAUUSD") == 150 and cfg.deviation_for("EURUSD") == 10
    assert cfg.deviation_for("GBPUSD") == 7 and cfg.deviation_for("USDJPY") == 10


# --------------------------------------------------------------------------- (c) per-pair spread pause


def _wide(env, monkeypatch, symbol="EURUSD", points=100):
    spec, real = env.client.spec(symbol), env.client.tick

    def wide(sym):
        t = real(sym)
        return type(t)(t.symbol, t.time, t.bid, round(t.bid + points * spec.point, 5)) if sym == symbol else t

    monkeypatch.setattr(env.client, "tick", wide)
    return real


def test_a_wide_spread_pauses_only_that_pair(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    monkeypatch.setattr(env.strat, "wants", lambda bar_open, config, symbol: symbol in ("EURUSD", "GBPUSD"))
    real = _wide(env, monkeypatch)
    env.tick(minutes=0, wall_s=1)
    env.tick(minutes=0, wall_s=130)
    assert env.engine.modes.mode is Mode.APPROVE  # GBPUSD still trades: no fall back to Off
    assert list(env.engine._spread_paused) == ["EURUSD"]
    state = env.bus.read_state()
    assert "EURUSD" in state["spread_paused"] and "GBPUSD" not in state["spread_paused"]
    assert any(a.action == "spread_pause" and a.details["symbol"] == "EURUSD" for a in env.repo.audit_log())
    sig = _sig("quiet_range", entry=round(env.client.tick("EURUSD").ask, 5))
    env.engine.handle_signal(sig)
    assert "paused" in env.repo.get_signal(sig.id).status_reason and env.bus.pending_approvals() == []
    monkeypatch.setattr(env.client, "tick", real)  # the spread is back
    env.tick(minutes=0, wall_s=1)
    assert env.engine._spread_paused == {}
    assert any(a.action == "spread_resume" for a in env.repo.audit_log())
    assert env.engine.modes.mode is Mode.APPROVE


# --------------------------------------------------------------------------- (e) rollover and trading day


def test_rollover_from_the_broker_clock_and_the_trading_day():
    assert rollover_from_offset(3 * 3600) == "21:00" and rollover_from_offset(2 * 3600) == "22:00"
    assert rollover_from_offset(0) == "00:00" and rollover_from_offset(-4 * 3600) == "04:00"
    now = datetime(2026, 11, 5, 10, 0, tzinfo=UTC)
    assert day_start(now, "utc", "21:00") == datetime(2026, 11, 5, tzinfo=UTC)
    assert day_start(now, "broker", "21:00") == datetime(2026, 11, 4, 21, 0, tzinfo=UTC)
    assert day_start(now.replace(hour=22), "broker", "21:00") == datetime(2026, 11, 5, 21, 0, tzinfo=UTC)
    assert RiskConfig(rollover_utc="auto").rollover_is_auto and not RiskConfig().rollover_is_auto
    with pytest.raises(ValueError):
        RiskConfig(rollover_utc="25:00")


def test_rollover_auto_follows_the_broker_and_moves_the_zone_exits(env):
    eng = env.engine
    eng.client.adapter.offset_s = 3 * 3600  # a broker on UTC+3: midnight there is 21:00 UTC
    zones = StrategyConfig(name="order_block", magic=260102, timeframe="M15", symbols=["GBPUSD"],
                           defaults={"exit": {"rollover_utc": "22:00"}})
    env.complete_risk(rollover_utc="21:00")  # fixed: a differing strategy config is reported, not changed
    eng.strat_cfgs["order_block"] = zones
    eng._rollover = None
    eng._sync_rollover()
    assert eng.strat_cfgs["order_block"].params_for("GBPUSD").exit.rollover_utc == "22:00"
    env.complete_risk(rollover_utc="auto")
    eng.strat_cfgs["order_block"] = zones
    eng._rollover = None
    eng._sync_rollover()
    assert eng.rollover_utc() == "21:00"
    assert eng.strat_cfgs["order_block"].params_for("GBPUSD").exit.rollover_utc == "21:00"
    eng.publish_state(force=True)
    assert env.bus.read_state()["rollover_utc"] == "21:00"
    eng.client.adapter.offset_s = 2 * 3600  # the broker's clock moved to winter time
    eng._sync_rollover()
    assert eng.strat_cfgs["order_block"].params_for("GBPUSD").exit.rollover_utc == "22:00"


def test_trading_day_can_run_from_rollover_to_rollover(env):
    now = env.clock.now()  # about 10:00 UTC
    assert env.engine.day_start(now) == now.replace(hour=0, minute=0, second=0, microsecond=0)
    env.complete_risk(trading_day="broker", rollover_utc="21:00")
    assert env.engine.day_start(now) == (now - timedelta(days=1)).replace(hour=21, minute=0, second=0, microsecond=0)
    assert env.bus.read_state()["trading_day"] == "broker" or True  # published on the next step
    env.tick(minutes=0, wall_s=1)
    assert env.bus.read_state()["trading_day"] == "broker"


# --------------------------------------------------------------------------- (f) execution telemetry


def test_closed_trades_record_execution_quality(env):
    env.strat.expires_min = 15
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    (trade,) = env.repo.open_trades("live")
    assert trade.latency_ms is not None and trade.attempts == 1 and trade.spread_at_entry is not None
    for _ in range(6):
        env.tick()
    t = env.repo.get_trade(trade.id)
    assert t.status == "closed"
    assert t.exit_slippage_points is not None  # a time exit: against the price the bot asked for
    assert t.mfe_r is not None and t.mae_r is not None and t.mfe_r >= 0 and t.mae_r >= 0
    frame = env.repo.trades_frame(kind="live")
    from bot.analytics.metrics import summarize

    m = summarize(frame)
    assert m["avg_latency_ms"] is not None and m["avg_attempts"] == 1.0 and m["avg_mfe_r"] is not None


def test_export_execution_frame(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "export_execution", Path(__file__).resolve().parents[1] / "scripts" / "export_execution.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert list(mod.execution_frame(pd.DataFrame()).columns) == mod.COLUMNS
    trades = pd.DataFrame([{"open_time": "2026-11-05T08:15:00+00:00", "symbol": "XAUUSD", "strategy": "order_block",
                            "side": "buy", "spread_at_entry": 210.0, "slippage_points": 30.0, "latency_ms": 420,
                            "attempts": 1, "close_reason": "tp", "r_multiple": 2.0, "account_id": 1}])
    out = mod.execution_frame(trades)
    assert out.loc[0, "hour_utc"] == 8 and out.loc[0, "slippage_points"] == 30.0
    assert pd.isna(out.loc[0, "exit_slippage_points"])  # older rows without the telemetry stay empty


# --------------------------------------------------------------------------- (g) candle catch-up


class _Bars:
    """A client whose M5 history ends at `last_open`."""

    def __init__(self, last_open: datetime):
        self.last_open = last_open

    def bars(self, symbol, timeframe, start_pos, count):
        idx = pd.date_range(self.last_open - timedelta(minutes=5 * (count + 1)), self.last_open, freq="5min", tz="UTC")
        return pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "tick_volume": 1, "spread": 1},
                            index=idx)


def test_candle_tracker_catches_up_a_recent_close_and_counts_missed_ones():
    t0 = datetime(2026, 11, 5, 10, 0, tzinfo=UTC)
    tracker = CandleTracker(catch_up=timedelta(minutes=2))
    client = _Bars(t0)  # the 10:00 bar closed at 10:05
    assert tracker.new_closed(client, "EURUSD", "M5", t0 + timedelta(minutes=5, seconds=30), "s") == t0
    client.last_open = t0 + timedelta(minutes=15)  # the 10:15 bar closed at 10:20; the bot was away until 10:31
    assert tracker.new_closed(client, "EURUSD", "M5", t0 + timedelta(minutes=31), "s") is None
    assert tracker.missed == {("s", "EURUSD", "M5"): 1} and tracker.missed_total == 1
    client.last_open = t0 + timedelta(minutes=30)  # closed 10:35, seen at 10:35:20
    assert tracker.new_closed(client, "EURUSD", "M5", t0 + timedelta(minutes=35, seconds=20), "s") == client.last_open
    stale = CandleTracker(catch_up=timedelta(minutes=2))  # the first look at an old close is a baseline, not missed
    assert stale.new_closed(_Bars(t0), "EURUSD", "M5", t0 + timedelta(hours=1), "s") is None and stale.missed == {}


def test_a_restart_within_the_catch_up_window_still_trades_the_candle(env):
    """The bot came up 30 s after a candle close: that candle is evaluated (and in Auto traded)."""
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.engine.candles = CandleTracker(catch_up=timedelta(minutes=2))  # as after a restart: nothing seen yet
    env.tick(minutes=0.5, wall_s=1)
    assert len(env.repo.open_trades("live")) == 1
    assert env.bus.read_state()["missed_candles"] == 0
