"""Market analysis on demand (FR-32), owner-confirmed rule setups and AI chart trades (FR-33), setup-forming alerts."""

import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from bot.analysis import (
    AI_MAGIC,
    AI_STRATEGY,
    check_ai_trade,
    forex_open,
    format_analysis,
    key_levels,
    open_sessions,
    trend,
)
from bot.bus import EventType
from bot.domain import AccountTradeMode, Mode
from bot.indicators import atr
from bot.market import closed_bars
from bot.strategies.base import Decision
from tests import test_engine
from tests.test_engine import OneShot, cmd

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on

env = test_engine.env  # the engine test environment (fixture)


def bars_from(close: np.ndarray, start=datetime(2026, 10, 1, tzinfo=UTC), freq="1h", wiggle=0.0004) -> pd.DataFrame:
    idx = pd.date_range(start, periods=len(close), freq=freq, tz=UTC)
    c = close + wiggle * np.sin(np.arange(len(close)) / 2.0)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + 0.0003, "low": np.minimum(o, c) - 0.0003, "close": c,
                         "tick_volume": np.full(len(c), 100.0)}, index=idx)


# --------------------------------------------------------------------------- pure analysis


def test_trend_reads_up_and_down_markets():
    legs = np.cumsum(np.tile([0.001] * 15 + [-0.0015] * 5, 15))  # zigzag: each leg up longer than the pullback
    up = trend(bars_from(1.10 + legs, wiggle=0))
    down = trend(bars_from(1.30 - legs, wiggle=0))
    assert up["bias"] == "up" and up["above_ema"] and up["ema_slope_atr"] > 0
    assert down["bias"] == "down" and not down["above_ema"] and down["ema_slope_atr"] < 0
    assert "higher highs" in up["structure"] and "lower lows" in down["structure"]
    assert trend(bars_from(np.full(10, 1.1)))["bias"] == "unknown"


def test_sessions_follow_the_trading_centres_and_the_weekend():
    assert open_sessions(datetime(2026, 10, 14, 10, 0, tzinfo=UTC)) == ["London"]
    assert set(open_sessions(datetime(2026, 10, 14, 13, 30, tzinfo=UTC))) == {"London", "New York"}
    assert "Tokyo" in open_sessions(datetime(2026, 10, 14, 2, 0, tzinfo=UTC))
    saturday = datetime(2026, 10, 17, 12, 0, tzinfo=UTC)
    assert not forex_open(saturday) and open_sessions(saturday) == []
    assert forex_open(datetime(2026, 10, 18, 22, 0, tzinfo=UTC))  # Sunday evening: the week has opened


def test_key_levels_previous_day_today_and_asian_range():
    m15 = bars_from(np.linspace(1.10, 1.12, 4 * 24 * 3), start=datetime(2026, 10, 12, tzinfo=UTC), freq="15min")
    h1 = m15.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                 "tick_volume": "sum"})
    now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
    lv = key_levels(h1[h1.index < now], m15[m15.index < now], now)
    prev = m15[(m15.index >= "2026-10-13") & (m15.index < "2026-10-14")]
    assert lv["prev day high"] == pytest.approx(prev["high"].max())
    assert lv["prev day low"] == pytest.approx(prev["low"].min())
    assert lv["prev day VAL"] < lv["prev day POC"] < lv["prev day VAH"]
    asia = m15[(m15.index >= "2026-10-14") & (m15.index < "2026-10-14 07:00")]
    assert lv["Asian high"] == pytest.approx(asia["high"].max()) and "today high" in lv


@pytest.mark.parametrize(("side", "sl", "tp", "why"), [
    ("buy", 1.1010, 1.1100, "wrong side"),  # stop above the price
    ("buy", 1.0990, 1.0980, "wrong side"),  # target below the price
    ("buy", 1.0998, 1.1010, "between 0.5 and 4"),  # 0.2 ATR stop: too tight
    ("sell", 1.1300, 1.0700, "between 0.5 and 4"),  # 30 ATR stop: too wide
    ("buy", 1.0990, 1.1010, "reward:risk is 1.00"),
    ("hold", 1.0990, 1.1020, "buy or sell"),
])
def test_ai_trade_checks(side, sl, tp, why):
    assert why in check_ai_trade(side, 1.1000, sl, tp, atr_h1=0.0010)


def test_ai_trade_check_accepts_a_sane_idea():
    assert check_ai_trade("buy", 1.1000, 1.0985, 1.1030, atr_h1=0.0010) is None
    assert check_ai_trade("sell", 1.1000, 1.1020, 1.0960, atr_h1=0.0010) is None
    assert "no H1 ATR" in check_ai_trade("buy", 1.1000, 1.0985, 1.1030, atr_h1=None)


# --------------------------------------------------------------------------- the bot's ANALYZE command


class Always(OneShot):
    """Signals on every evaluation (EURUSD), so a confirmed setup is still there when the bot re-checks."""

    def evaluate(self, data, config):
        self.fired = 0
        return super().evaluate(data, config)


def test_analyze_returns_the_view_every_verdict_and_a_chart(env):
    ack = env.engine.handle_command(cmd("analyze", symbol="eur/usd"))
    assert ack.ok, ack.message
    a = ack.data
    assert a["symbol"] == "EURUSD" and set(a["trend"]) == {"H4", "H1", "M15"}
    assert a["bias"] in ("up", "down", "sideways", "conflicting") and a["atr"]["H1"] > 0
    assert "prev day high" in a["levels"] and a["sessions"] == ["London"]
    (s,) = a["strategies"]
    assert s["strategy"] == "quiet_range" and s["signal"]["side"] == "buy" and s["signal"]["rr"] == 1.0
    assert len(a["chart"]["t"]) == 120 and a["mode"] == "off"
    assert len(json.dumps(a, default=str)) < 100_000  # travels in one Redis ack
    text = format_analysis(a)
    assert "EURUSD analysis" in text and "Overall bias" in text and "quiet_range (enabled): BUY" in text
    assert env.repo.signals() == [] and env.broker.sent == []  # analysis places nothing


def test_analyze_unknown_symbol_is_a_clean_error(env):
    ack = env.engine.handle_command(cmd("analyze", symbol="XAUUSD"))  # the mock broker has no gold
    assert not ack.ok and "not available" in ack.message


def _setup_id(env, symbol="EURUSD") -> str:
    """The id of the setup an analysis shows now (FR-55: a setup is taken by the id of the analysis that showed it)."""
    ack = env.engine.handle_command(cmd("analyze", symbol=symbol))
    assert ack.ok, ack.message
    (s,) = ack.data["strategies"]
    return s["signal"]["setup_id"]


def test_execute_setup_refused_in_off_and_watch(env):
    env.engine.strategies["quiet_range"] = Always()
    sid = _setup_id(env)
    assert "switch to Approve or Auto" in env.engine.handle_command(cmd("execute_setup", setup_id=sid)).message
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="watch"))
    ack = env.engine.handle_command(cmd("execute_setup", setup_id=_setup_id(env)))
    assert not ack.ok and ack.data["code"] == "mode" and env.broker.sent == []


@pytest.mark.parametrize("mode", ["approve", "auto"])
def test_execute_setup_trades_the_rule_signal_with_sl_tp_and_risk_sizing(env, mode):
    env.engine.strategies["quiet_range"] = Always()
    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode=mode)).ok
    sid = _setup_id(env)
    ack = env.engine.handle_command(cmd("execute_setup", setup_id=sid))
    assert ack.ok and "sent" in ack.message and ack.data["code"] == "sent", ack.message
    (trade,) = env.repo.open_trades("live")
    assert trade.strategy == "quiet_range" and trade.sl and trade.tp and trade.signal_id == sid
    opened = [r for r in env.broker.sent if r.sl and r.tp]
    assert opened and opened[-1].volume > 0
    assert not env.bus.pending_approvals()  # the owner's confirmation was the approval
    again = env.engine.handle_command(cmd("execute_setup", setup_id=sid))  # a second tap: the id is used up
    assert not again.ok and again.data["code"] == "gone" and len(env.repo.open_trades("live")) == 1


def test_execute_setup_without_a_signal_says_why(env):
    class Never(OneShot):
        def evaluate(self, data, config):
            return Decision(None, "no breakout")

    env.engine.strategies["quiet_range"] = Always()
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    sid = _setup_id(env)
    env.engine.strategies["quiet_range"] = Never()  # the rules stopped signalling before the tap
    ack = env.engine.handle_command(cmd("execute_setup", setup_id=sid))
    assert not ack.ok and "no quiet_range buy setup on EURUSD any more: no breakout" in ack.message
    assert ack.data["code"] == "no_signal" and env.broker.sent == []
    # the form used before FR-55 (a symbol and a strategy, re-evaluated at tap time) is refused
    old = env.engine.handle_command(cmd("execute_setup", symbol="EURUSD", strategy="quiet_range"))
    assert not old.ok and old.data["code"] == "legacy" and "names no setup" in old.message


def _ai_levels(env, side="buy", stop_atr=1.0, rr=2.0):
    now = env.engine.now()
    a = float(atr(closed_bars(env.client, "EURUSD", "H1", 60, now)).iloc[-1])
    t = env.client.tick("EURUSD")
    entry = t.ask if side == "buy" else t.bid
    sign = 1 if side == "buy" else -1
    return round(entry - sign * stop_atr * a, 5), round(entry + sign * rr * stop_atr * a, 5)


def test_ai_trade_refused_in_off_and_when_the_stop_is_wrong(env):
    sl, tp = _ai_levels(env)
    off = env.engine.handle_command(cmd("ai_trade", symbol="EURUSD", side="buy", sl=sl, tp=tp, reasoning="x"))
    assert not off.ok and "switch to Approve or Auto" in off.message
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    tight_sl, tight_tp = _ai_levels(env, stop_atr=0.1)
    bad = env.engine.handle_command(cmd("ai_trade", symbol="EURUSD", side="buy", sl=tight_sl, tp=tight_tp,
                                        reasoning="x"))
    assert not bad.ok and "AI idea refused" in bad.message and env.broker.sent == []
    wrong = env.engine.handle_command(cmd("ai_trade", symbol="EURUSD", side="sell", sl=sl, tp=tp, reasoning="x"))
    assert not wrong.ok and "wrong side" in wrong.message


def test_ai_trade_in_auto_is_its_own_strategy_with_a_time_exit(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    sl, tp = _ai_levels(env, side="sell")
    ack = env.engine.handle_command(cmd("ai_trade", symbol="EURUSD", side="sell", sl=sl, tp=tp,
                                        reasoning="H1 lower highs under the 200 EMA; rejected prev day high"))
    assert ack.ok, ack.message
    (trade,) = env.repo.open_trades("live")
    now = env.engine.now()
    assert trade.strategy == AI_STRATEGY and trade.magic == AI_MAGIC and trade.sl == sl and trade.tp == tp
    expires = trade.expires_at if trade.expires_at.tzinfo else trade.expires_at.replace(tzinfo=UTC)
    assert now < expires <= now + timedelta(hours=8)
    (sig,) = [s for s in env.repo.signals() if s.strategy == AI_STRATEGY]
    assert "AI chart idea (untested)" in sig.reason and "owner" in sig.reason
    assert AI_MAGIC in env.engine.magics and AI_MAGIC in env.engine.reconciler.magics
    env.engine.reconcile(now)
    assert env.engine.modes.mode is Mode.AUTO  # the reconciler knows the AI magic: no "unexplained" fall-back


def test_ai_ideas_never_trade_by_themselves(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    for _ in range(4):
        env.tick(minutes=15)
    assert not [s for s in env.repo.signals() if s.strategy == AI_STRATEGY]


# --------------------------------------------------------------------------- AI scanner switch (FR-36)


def test_ai_scanner_is_off_at_boot_audited_and_works_on_a_live_account(env):
    eng = env.engine
    eng.publish_state(force=True)
    assert eng.ai_auto is False and env.bus.read_state()["ai_auto"] is False
    assert eng.handle_command(cmd("ai_auto", enabled=True)).ok and eng.ai_auto
    eng.publish_state(force=True)
    assert env.bus.read_state()["ai_auto"] is True
    (row,) = env.repo.audit_log(action="ai_auto")
    assert row.details == {"from": False, "to": True, "mode": "off", "account": "demo"}
    assert eng.handle_command(cmd("ai_auto", enabled=False)).ok and not eng.ai_auto
    # owner decision 2026-10-31: a live account too (the bot reaches one only with ALLOW_LIVE=true)
    env.broker.trade_mode = AccountTradeMode.REAL
    env.client.account_info()
    on = eng.handle_command(cmd("ai_auto", enabled=True))
    assert on.ok and eng.ai_auto and "LIVE account: real money" in on.message
    assert env.repo.audit_log(action="ai_auto")[0].details["account"] == "LIVE"


def test_ai_scanner_needs_the_account(env):
    env.engine.client.account = None
    refused = env.engine.handle_command(cmd("ai_auto", enabled=True))
    assert not refused.ok and "MT5 is not connected" in refused.message and not env.engine.ai_auto


def test_ai_trade_by_itself_on_a_live_account(env):
    eng = env.engine
    env.complete_risk()
    env.broker.trade_mode = AccountTradeMode.REAL
    env.client.account_info()
    sl, tp = _ai_levels(env)
    eng.handle_command(cmd("set_mode", mode="auto"))
    eng.handle_command(cmd("ai_auto", enabled=True))
    idea = dict(symbol="EURUSD", side="buy", sl=sl, tp=tp, reasoning="[strong] x", auto=True)
    refused = eng.handle_command(cmd("ai_trade", **idea))  # the live guard still holds without ALLOW_LIVE
    assert not refused.ok and "ALLOW_LIVE" in refused.message and env.broker.sent == []
    assert eng.modes.mode is Mode.OFF  # FR-54: an order refused for the account falls back to Off
    env.client.allow_live = True  # the owner's ALLOW_LIVE=true
    eng.handle_command(cmd("set_mode", mode="auto"))
    eng.handle_command(cmd("ai_auto", enabled=True))
    ack = eng.handle_command(cmd("ai_trade", **idea))
    assert ack.ok, ack.message
    (sig,) = [s for s in env.repo.signals() if s.strategy == AI_STRATEGY and s.status == "filled"]
    assert "traded by the AI scanner (LIVE, Auto)" in sig.reason


def test_an_ai_idea_can_ask_yes_no_through_the_approvals_even_in_auto(env):
    """A client account's AI idea (2026-10-31): a normal approval request, traded only after the Yes."""
    eng = env.engine
    env.complete_risk()
    sl, tp = _ai_levels(env)
    idea = dict(symbol="EURUSD", side="buy", sl=sl, tp=tp, reasoning="[weak] range low", ask=True)
    eng.handle_command(cmd("set_mode", mode="auto"))
    off = eng.handle_command(cmd("ai_trade", **idea))
    assert not off.ok and "AI scanner is off" in off.message
    eng.handle_command(cmd("ai_auto", enabled=True))
    ack = eng.handle_command(cmd("ai_trade", **idea))
    assert ack.ok and "waiting for a Yes/No" in ack.message and env.broker.sent == []
    (pending,) = env.bus.pending_approvals()
    (sig,) = [s for s in env.repo.signals() if s.strategy == AI_STRATEGY]
    assert sig.status == "pending" and "offered by the AI scanner (demo): Yes/No" in sig.reason
    assert eng.handle_command(cmd("approve", signal_id=pending["signal_id"])).ok  # Auto: the Yes still trades it
    (trade,) = env.repo.open_trades("live")
    assert trade.strategy == AI_STRATEGY and trade.sl == sl


def test_ai_trade_by_itself_needs_the_scanner_and_auto(env):
    eng = env.engine
    env.complete_risk()
    sl, tp = _ai_levels(env)
    auto_idea = dict(symbol="EURUSD", side="buy", sl=sl, tp=tp, reasoning="[weak] range low", auto=True)
    eng.handle_command(cmd("set_mode", mode="auto"))
    off = eng.handle_command(cmd("ai_trade", **auto_idea))
    assert not off.ok and "AI scanner on" in off.message and env.broker.sent == []
    eng.handle_command(cmd("ai_auto", enabled=True))
    eng.handle_command(cmd("set_mode", mode="approve"))
    approve = eng.handle_command(cmd("ai_trade", **auto_idea))
    assert not approve.ok and env.broker.sent == []  # Approve: the owner's Yes is needed
    eng.handle_command(cmd("set_mode", mode="auto"))
    ack = eng.handle_command(cmd("ai_trade", **auto_idea))
    assert ack.ok, ack.message
    (trade,) = env.repo.open_trades("live")
    assert trade.strategy == AI_STRATEGY and trade.sl == sl and trade.tp == tp
    (sig,) = [s for s in env.repo.signals() if s.strategy == AI_STRATEGY]
    assert "traded by the AI scanner (demo, Auto)" in sig.reason and "[weak]" in sig.reason


# --------------------------------------------------------------------------- setup forming


class NearLevel(OneShot):
    def __init__(self, offset_atr: float):
        super().__init__()
        self.offset_atr = offset_atr

    def plan_levels(self, bars, config, symbol, spec):
        mid = float(bars["close"].iloc[-1])
        a = float(atr(bars).iloc[-1])
        return {"lines": [], "levels": {"buy above": mid + self.offset_atr * a, "range high": mid}}


def _forming(env, monkeypatch, offset_atr):
    eng = env.engine
    events = []
    monkeypatch.setattr(env.bus, "publish_event", lambda t, d=None: events.append((t, d)))
    eng.strategies["quiet_range"] = NearLevel(offset_atr)
    now = eng.now()
    bars = closed_bars(env.client, "EURUSD", "M5", 100, now)
    cfg = eng.strat_cfgs["quiet_range"]

    def run(at=now):
        last = bars.iloc[-1:].copy()  # the tick sits on the last close, so the distance is the offset
        tick = env.client.tick("EURUSD")
        tick = type(tick)(tick.symbol, tick.time, float(last["close"].iloc[0]), float(last["close"].iloc[0]))
        eng.setup_forming("quiet_range", cfg, "EURUSD", bars, tick, at)

    return run, [d for t, d in events if t == EventType.ALERT], events


def test_setup_forming_alert_once_per_level_per_day(env, monkeypatch):
    run, _, events = _forming(env, monkeypatch, 0.2)
    run()
    run()
    alerts = [d for t, d in events if t == EventType.ALERT]
    assert len(alerts) == 1  # "range high" is not a trigger; "buy above" once
    assert "Setup forming: EURUSD quiet range" in alerts[0]["title"] and "buy above" in alerts[0]["message"]
    run(env.engine.now() + timedelta(days=1))
    assert len([d for t, d in events if t == EventType.ALERT]) == 2


def test_no_setup_forming_alert_when_price_is_far(env, monkeypatch):
    run, _, events = _forming(env, monkeypatch, 1.0)
    run()
    assert not [d for t, d in events if t == EventType.ALERT]
