"""Trade frequency (FR-41, owner decision 2026-11-01): the administrator's limits on how often the rule strategies and
the AI scanner trade (separate daily counts per pair), and the AI's entry plans that the bot watches, so one AI call
can trade later without another call."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from bot.ai_scanner import (
    IDEA_SYSTEM,
    AiScanner,
    check_idea,
    entries_lines,
    in_scan_hours,
    limits,
    limits_text,
    state_skip,
)
from bot.analysis import AI_STRATEGY, check_ai_entry
from bot.bus import Ack, CommandType, EventType
from bot.config import AiLimits, RiskConfig
from bot.domain import Mode, Side, Signal, Tick
from bot.engine import Engine
from bot.indicators import atr
from bot.market import closed_bars
from bot.mt5_client import MT5Client
from bot.risk import AccountState, check_entry, split_trade_counts, trade_group
from tests import test_engine
from tests.test_ai_scanner import GOOD, LLM, NOW, analysis, state
from tests.test_engine import OneShot, cmd

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on

env = test_engine.env  # the engine test environment (fixture)


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- the settings


def test_old_risk_configs_keep_the_rules_before_2026_11_01():
    cfg = RiskConfig.model_validate({"limits": {}})
    assert cfg.max_trades_per_symbol_per_day == 1 and cfg.ai.max_trades_per_symbol_per_day == 1
    assert cfg.ai.max_per_scan == 1 and cfg.ai.max_open == 2
    assert cfg.ai.auto_symbols == ["USDJPY", "XAUUSD"] and cfg.ai.auto_grades == ["strong", "moderate"]  # BTC: FR-42
    assert cfg.ai.sessions == ["London", "New York"] and (cfg.ai.crypto_start_utc, cfg.ai.crypto_end_utc) == (7, 21)


def test_ai_limits_are_checked():
    assert AiLimits(auto_symbols=["usd/jpy", " xauusd", "ETHUSD"]).auto_symbols == ["USDJPY", "XAUUSD"]
    with pytest.raises(ValidationError, match="crypto_end_utc must be after"):
        AiLimits(crypto_start_utc=10, crypto_end_utc=10)
    with pytest.raises(ValidationError):
        AiLimits(auto_grades=["great"])
    with pytest.raises(ValidationError):
        AiLimits(max_per_scan=0)


# --------------------------------------------------------------------------- separate daily counts


def _sig(strategy: str) -> Signal:
    now = datetime(2026, 10, 14, 10, 0, tzinfo=UTC)
    return Signal(strategy, "EURUSD", Side.BUY, 1.1000, 1.0980, 1.1040, "t", now, now + timedelta(minutes=30), 1)


def test_rule_strategies_and_the_ai_each_have_their_own_daily_count(client, risk_cfg_complete):
    spec, now = client.spec("EURUSD"), datetime(2026, 10, 14, 10, 0, tzinfo=UTC)
    tick = Tick("EURUSD", now, 1.1000, 1.1001)
    st = AccountState(equity=10_000, day_start_equity=10_000, peak_equity=10_000,
                      trades_today={"EURUSD": 1}, ai_trades_today={})
    ai = replace(_sig(AI_STRATEGY), strategy=AI_STRATEGY)
    assert check_entry(ai, spec, tick, risk_cfg_complete, st, now).allowed  # a rule trade used only its own turn
    rule = check_entry(_sig("quiet_range"), spec, tick, risk_cfg_complete, st, now)
    assert not rule.allowed and "already traded EURUSD today" in rule.reason
    st_ai = replace(st, trades_today={}, ai_trades_today={"EURUSD": 1})
    assert check_entry(_sig("quiet_range"), spec, tick, risk_cfg_complete, st_ai, now).allowed
    assert not check_entry(ai, spec, tick, risk_cfg_complete, st_ai, now).allowed
    more = risk_cfg_complete.model_copy(update={"max_trades_per_symbol_per_day": 2})
    assert check_entry(_sig("quiet_range"), spec, tick, more, st, now).allowed
    two = check_entry(_sig("quiet_range"), spec, tick, more, replace(st, trades_today={"EURUSD": 2}), now)
    assert not two.allowed and "(2 of max 2)" in two.reason


def test_the_day_counts_come_apart_from_one_query(env):
    day = datetime(2026, 1, 1, tzinfo=UTC)
    for strategy, sym in (("quiet_range", "GBPUSD"), (AI_STRATEGY, "GBPUSD"), (AI_STRATEGY, "EURUSD")):
        env.repo.open_trade(kind="live", signal_id=None, strategy=strategy, config_version=1, symbol=sym, side="buy",
                            magic=1, position_ticket=None, volume=0.1, open_time=day + timedelta(hours=1),
                            open_price=1.1, sl=1.09, tp=1.12, initial_sl=1.09)
    counts = split_trade_counts(env.repo.count_trades_by_strategy(day))
    assert counts == {"rule": {"GBPUSD": 1}, "ai": {"GBPUSD": 1, "EURUSD": 1}, "scalp": {}}


# --------------------------------------------------------------------------- scalping's own count (FR-43)


def test_scalping_has_its_own_daily_count(client, risk_cfg_complete):
    spec, now = client.spec("EURUSD"), datetime(2026, 10, 14, 10, 0, tzinfo=UTC)
    tick = Tick("EURUSD", now, 1.1000, 1.1001)
    assert (trade_group("scalp_reversion"), trade_group(AI_STRATEGY), trade_group("order_block"),
            trade_group("manual")) == ("scalp", "ai", "rule", "rule")
    st = AccountState(equity=10_000, day_start_equity=10_000, peak_equity=10_000, trades_today={"EURUSD": 1},
                      scalp_trades_today={})
    assert check_entry(_sig("scalp_reversion"), spec, tick, risk_cfg_complete, st, now).allowed  # rules' turn used
    st = replace(st, trades_today={}, scalp_trades_today={"EURUSD": 1})
    assert check_entry(_sig("order_block"), spec, tick, risk_cfg_complete, st, now).allowed  # a scalp: not theirs
    blocked = check_entry(_sig("scalp_reversion"), spec, tick, risk_cfg_complete, st, now)
    assert not blocked.allowed and "already traded EURUSD today" in blocked.reason
    more = risk_cfg_complete.model_copy(update={"scalp_trades_per_symbol_per_day": 10})
    assert check_entry(_sig("scalp_reversion"), spec, tick, more, replace(st, scalp_trades_today={"EURUSD": 9}),
                       now).allowed
    ten = check_entry(_sig("scalp_reversion"), spec, tick, more, replace(st, scalp_trades_today={"EURUSD": 10}), now)
    assert not ten.allowed and "(10 of max 10)" in ten.reason


def test_scalping_limit_is_owner_set_and_old_versions_keep_one():
    assert RiskConfig.model_validate({"limits": {}}).scalp_trades_per_symbol_per_day == 1
    cfg = RiskConfig.model_validate({"limits": {}, "scalp_trades_per_symbol_per_day": 12})
    assert (cfg.max_trades_per_day("scalp"), cfg.max_trades_per_day("rule"), cfg.max_trades_per_day("ai")) == (12, 1, 1)
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"limits": {}, "scalp_trades_per_symbol_per_day": 0})


def test_scalps_are_counted_apart_from_the_day_counts(env):
    day = datetime(2026, 1, 1, tzinfo=UTC)
    for strategy in ("scalp_reversion", "scalp_reversion", "order_block"):
        env.repo.open_trade(kind="live", signal_id=None, strategy=strategy, config_version=1, symbol="XAUUSD",
                            side="buy", magic=1, position_ticket=None, volume=0.01, open_time=day + timedelta(hours=1),
                            open_price=4000.0, sl=3995.0, tp=4005.0, initial_sl=3995.0)
    assert split_trade_counts(env.repo.count_trades_by_strategy(day)) == {"rule": {"XAUUSD": 1}, "ai": {},
                                                                          "scalp": {"XAUUSD": 2}}


def test_an_ai_trade_no_longer_blocks_a_rule_signal_on_the_same_pair(env, risk_cfg_complete):
    """30 Oct 2026: an AI gold trade blocked a session-breakout signal ("open trades on XAUUSD >= max 1")."""
    limits_ = {**risk_cfg_complete.limits.model_dump(), "max_open_trades_per_symbol": 2}
    env.complete_risk(limits=limits_)
    eng = env.engine
    eng.handle_command(cmd("set_mode", mode="auto"))
    eng.handle_command(cmd("ai_auto", enabled=True))
    sl, tp = _levels(env)
    assert eng.handle_command(cmd("ai_trade", symbol="EURUSD", side="buy", sl=sl, tp=tp, reasoning="x",
                                  auto=True)).ok
    env.tick()  # the rule strategy's EURUSD signal
    trades = env.repo.open_trades("live")
    assert sorted(t.strategy for t in trades) == [AI_STRATEGY, "quiet_range"]


# --------------------------------------------------------------------------- the scanner reads the limits


def _lim(**kw) -> dict:
    return {**AiLimits().model_dump(), "max_open_per_symbol": 1, **kw}


def test_the_scanner_reads_the_administrators_limits_from_the_bots_state():
    st = state(ai_limits=_lim(max_per_scan=3, auto_symbols=["GBPUSD"]))
    assert limits(st).max_per_scan == 3 and limits(st).auto_symbols == ["GBPUSD"]
    assert limits(state(ai_limits={"max_per_scan": 0})) == AiLimits()  # unreadable: the defaults
    assert limits(None) == AiLimits()
    assert "GBPUSD" in limits_text(st) and "3 per scan" in limits_text(st)


def test_more_trades_per_pair_when_the_limits_allow_them():
    pos = [{"ours": True, "symbol": "XAUUSD", "side": "buy"}]
    assert "position is open" in state_skip(state(positions=pos), "XAUUSD", NOW)  # the old rule (no limits yet)
    two = state(positions=pos, ai_limits=_lim(max_open_per_symbol=2, max_trades_per_symbol_per_day=3),
                today={"trades_today": {"XAUUSD": 1}, "ai_trades_today": {"XAUUSD": 1}})
    assert state_skip(two, "XAUUSD", NOW) is None
    full = {**two, "positions": pos * 2}
    assert "2 bot positions open on it (max 2 per pair)" in state_skip(full, "XAUUSD", NOW)
    done = {**two, "today": {"ai_trades_today": {"XAUUSD": 3}}}
    assert "already traded today (3 AI trade(s); max 3" in state_skip(done, "XAUUSD", NOW)
    waiting = {**two, "ai_entries": [{"symbol": "XAUUSD", "paper": True}]}
    assert "entry plan is waiting" in state_skip(waiting, "XAUUSD", NOW)  # no AI call while it waits


def test_scan_hours_are_the_administrators():
    tokyo = AiLimits(sessions=["Tokyo"], crypto_start_utc=0, crypto_end_utc=24)
    assert in_scan_hours(analysis(sessions=["Tokyo"]), NOW, tokyo)
    assert not in_scan_hours(analysis(sessions=["London"]), NOW, tokyo)
    assert not in_scan_hours(analysis(is_crypto=True, sessions=["Tokyo"]), NOW, tokyo)  # never crypto (FR-42)


def _scanner(llm, st, symbols, a_for=None):
    sent, notes = [], []

    async def read_state():
        return st

    async def analyze(sym):
        return (a_for or {}).get(sym) or analysis(symbol=sym)

    async def chart(_a):
        return b"png"

    async def command(c):
        sent.append(c)
        return Ack(c.id, True, "entry plan waiting" if c.type is CommandType.AI_ENTRY else "order sent")

    async def notify(text, **kw):
        notes.append(text)

    sc = AiScanner(llm, symbols=symbols, read_state=read_state, analyze=analyze, chart=chart, command=command,
                   notify=notify, clock=lambda: 1000.0)
    return sc, sent, notes


# a pull-back 0.7 ATR below the ask (2650.4, ATR(H1) 5), stop 1 ATR below it
PLAN = {**GOOD, "entry": "limit", "entry_price": 2647.0, "valid_hours": 3, "stop_loss": 2642.0}


def test_check_idea_accepts_market_ideas_and_sound_entry_plans():
    a = analysis()  # XAUUSD ask 2650.4, ATR(H1) 5
    assert check_idea(GOOD, a) is None and check_idea(PLAN, a) is None
    assert "limit must be below" in check_idea({**PLAN, "entry_price": 2652.0}, a)
    assert "x ATR(H1) from the price" in check_idea({**PLAN, "entry_price": 2639.0, "stop_loss": 2635.0}, a)
    assert "needs a numeric entry_price" in check_idea({**PLAN, "entry_price": None}, a)
    assert "market, limit or stop" in check_idea({**PLAN, "entry": "pullback"}, a)
    assert check_ai_entry("sell", "stop", 2645.0, 2650.0, 2650.0, 2635.0, 5.0) is None  # a break lower


def test_an_entry_plan_is_sent_for_the_bot_to_watch():
    sc, sent, notes = _scanner(LLM(json.dumps(PLAN)), state(), ["XAUUSD"])
    out = run(sc.scan(NOW))
    (c,) = sent
    assert c.type is CommandType.AI_ENTRY and c.args["paper"] is False
    assert (c.args["kind"], c.args["price"], c.args["sl"]) == ("limit", 2647.0, 2642.0)
    assert datetime.fromisoformat(c.args["until"]) == NOW + timedelta(hours=3)
    assert out["XAUUSD"].startswith("entry plan: ")
    assert "AI entry plan (untested) BUY XAUUSD limit at 2647" in notes[0] and "waiting for its price" in notes[0]
    assert '"entry": "market" or "limit" or "stop"' in IDEA_SYSTEM  # the model is told about plans


def test_an_entry_plan_never_asks_yes_no_it_becomes_a_paper_plan():
    sc, sent, _ = _scanner(LLM(json.dumps(PLAN)), state(mode="approve"), ["XAUUSD"])
    out = run(sc.scan(NOW))
    (c,) = sent
    assert c.type is CommandType.AI_ENTRY and c.args["paper"] is True
    assert "entry plans trade only by themselves in Auto (mode approve)" in c.args["why"]
    assert out["XAUUSD"].startswith("paper plan: ")


def test_more_ideas_per_scan_and_other_pairs_when_the_administrator_allows_them():
    st = state(ai_limits=_lim(max_per_scan=2, max_open=3, auto_symbols=["XAUUSD", "EURUSD"],
                              auto_grades=["strong", "moderate", "weak"]))
    eur = analysis(symbol="EURUSD", bid=1.1000, ask=1.1001, atr={"H1": 0.0020})
    weak = {**GOOD, "grade": "weak", "stop_loss": 1.0981, "take_profit": 1.1041}
    sc, sent, _ = _scanner(LLM(json.dumps(GOOD), json.dumps(weak)), st, ["XAUUSD", "EURUSD"], {"EURUSD": eur})
    out = run(sc.scan(NOW))
    assert [c.type for c in sent] == [CommandType.AI_TRADE, CommandType.AI_TRADE]
    assert all(c.args.get("auto") for c in sent) and out["EURUSD"].startswith("traded")


def test_a_pair_the_ai_does_not_trade_by_itself_is_paper_and_says_so():
    sc, sent, _ = _scanner(LLM(json.dumps(GOOD)), state(ai_limits=_lim(auto_symbols=["BTCUSD"])), ["XAUUSD"])
    out = run(sc.scan(NOW))
    (c,) = sent
    assert c.type is CommandType.AI_PAPER and "does not trade XAUUSD by itself" in out["XAUUSD"]


def test_a_waiting_entry_plan_holds_an_ai_slot():
    st = state(ai_limits=_lim(max_open=1), ai_entries=[{"symbol": "BTCUSD", "paper": False}])
    sc, sent, _ = _scanner(LLM(json.dumps(GOOD)), st, ["XAUUSD"])
    out = run(sc.scan(NOW))
    assert sent[0].type is CommandType.AI_PAPER and "1 AI trades open or waiting (max 1)" in out["XAUUSD"]


def test_a_second_trade_on_the_same_pair_is_not_an_exposure_problem():
    """The currency guard is about other pairs; the per-pair limits decide about the same pair."""
    pos = [{"ours": True, "symbol": "XAUUSD", "side": "buy", "magic": 1}]
    st = state(positions=pos, ai_limits=_lim(max_open_per_symbol=2))
    sc, sent, _ = _scanner(LLM(json.dumps(GOOD)), st, ["XAUUSD"])
    run(sc.scan(NOW))
    assert sent[0].type is CommandType.AI_TRADE


def test_entries_show_in_ai_status():
    st = state(ai_entries=[{"symbol": "BTCUSD", "side": "buy", "kind": "limit", "price": 77500.0, "sl": 77100.0,
                            "tp": 78300.0, "until": "2026-11-01T14:00:00+00:00", "paper": False}])
    assert entries_lines(st) == ["Entry plans waiting for their price:",
                                 "⏳ BUY BTCUSD limit at 77500 until 14:00 UTC (SL 77100 TP 78300)"]
    assert entries_lines(state()) == []


# --------------------------------------------------------------------------- the bot watches entry plans


def _atr(env) -> float:
    return float(atr(closed_bars(env.client, "EURUSD", "H1", 60, env.engine.now())).iloc[-1])


def _levels(env, stop_atr=1.0, rr=2.0):
    a, t = _atr(env), env.client.tick("EURUSD")
    return round(t.ask - stop_atr * a, 5), round(t.ask + rr * stop_atr * a, 5)


def _plan(env, below_atr=0.5, **kw) -> dict:
    a, t = _atr(env), env.client.tick("EURUSD")
    price = round(t.ask - below_atr * a, 5)
    until = (env.engine.now() + timedelta(hours=2)).isoformat()
    return {"symbol": "EURUSD", "side": "buy", "kind": "limit", "price": price, "sl": round(price - a, 5),
            "tp": round(price + 2 * a, 5), "until": until, "reasoning": "[moderate] pull-back to the H1 level", **kw}


def _auto(env, **risk):
    env.complete_risk(**risk)
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.engine.handle_command(cmd("ai_auto", enabled=True))


def _move(env, monkeypatch, shift: float):
    real = env.broker.tick
    monkeypatch.setattr(env.broker, "tick", lambda name: replace(real(name), bid=round(real(name).bid + shift, 5),
                                                                 ask=round(real(name).ask + shift, 5)))


def test_an_entry_plan_waits_then_trades_at_its_price_through_the_normal_checks(env, monkeypatch):
    _auto(env)
    eng, plan = env.engine, _plan(env)
    ack = eng.handle_command(cmd("ai_entry", **plan))
    assert ack.ok and "entry plan waiting: BUY EURUSD limit at" in ack.message, ack.message
    eng.publish_state(force=True)
    (waiting,) = env.bus.read_state()["ai_entries"]
    assert waiting["symbol"] == "EURUSD" and waiting["paper"] is False
    eng.check_ai_entries(eng.now())
    assert env.broker.sent == [] and eng.ai_entries  # not reached yet
    _move(env, monkeypatch, plan["price"] - env.client.tick("EURUSD").ask - 0.00001)
    eng.check_ai_entries(eng.now())
    (trade,) = env.repo.open_trades("live")
    assert trade.strategy == AI_STRATEGY and trade.sl == plan["sl"] and trade.tp == plan["tp"]
    (sig,) = [s for s in env.repo.signals() if s.strategy == AI_STRATEGY]
    assert "entry plan traded by the AI scanner (demo, Auto)" in sig.reason and "limit at" in sig.reason
    assert not eng.ai_entries


def test_an_entry_plan_expires_and_trading_plans_stop_with_the_scanner_or_auto(env):
    _auto(env)
    eng = env.engine
    assert eng.handle_command(cmd("ai_entry", **_plan(env))).ok
    eng.check_ai_entries(eng.now() + timedelta(hours=3))
    assert not eng.ai_entries and env.broker.sent == []
    assert eng.handle_command(cmd("ai_entry", **_plan(env))).ok
    eng.handle_command(cmd("ai_auto", enabled=False))
    assert not eng.ai_entries
    eng.handle_command(cmd("ai_auto", enabled=True))
    assert eng.handle_command(cmd("ai_entry", **_plan(env))).ok
    eng.handle_command(cmd("set_mode", mode="approve"))
    eng.check_ai_entries(eng.now())
    assert not eng.ai_entries and eng.modes.mode is Mode.APPROVE


def test_an_entry_plan_needs_auto_holds_a_slot_and_waits_once_per_pair(env):
    eng = env.engine
    env.complete_risk(ai={**AiLimits().model_dump(), "max_open": 1})
    eng.handle_command(cmd("set_mode", mode="auto"))
    off = eng.handle_command(cmd("ai_entry", **_plan(env)))
    assert not off.ok and "AI scanner on (/ai on) and Auto" in off.message
    eng.handle_command(cmd("ai_auto", enabled=True))
    assert eng.handle_command(cmd("ai_entry", **_plan(env))).ok
    full = eng.handle_command(cmd("ai_entry", **_plan(env, symbol="GBPUSD")))
    assert not full.ok and "1 AI trades open or waiting (max 1)" in full.message
    sl, tp = _levels(env)
    market = eng.handle_command(cmd("ai_trade", symbol="EURUSD", side="buy", sl=sl, tp=tp, reasoning="x", auto=True))
    assert not market.ok and "waiting as entry plans" in market.message and env.broker.sent == []
    paper = eng.handle_command(cmd("ai_entry", **_plan(env), paper=True))
    assert not paper.ok and "one on EURUSD is already waiting" in paper.message


def test_an_entry_plan_on_the_wrong_side_or_too_far_is_refused(env):
    _auto(env)
    above = env.engine.handle_command(cmd("ai_entry", **_plan(env, below_atr=-0.5)))
    assert not above.ok and "buy limit must be below the price" in above.message
    far = env.engine.handle_command(cmd("ai_entry", **_plan(env, below_atr=3.0)))
    assert not far.ok and "x ATR(H1) from the price" in far.message
    assert not env.engine.ai_entries


def test_a_paper_entry_plan_opens_a_paper_trade_when_reached(env, monkeypatch):
    eng, plan = env.engine, _plan(env, paper=True, why="lower-ranked idea this scan")
    assert eng.modes.mode is Mode.OFF
    assert eng.handle_command(cmd("ai_entry", **plan)).ok  # any mode: no order is ever sent
    _move(env, monkeypatch, plan["price"] - env.client.tick("EURUSD").ask - 0.00001)
    eng.check_ai_entries(eng.now())
    (sig,) = [s for s in env.repo.signals() if s.strategy == AI_STRATEGY]
    assert sig.status == "paper" and "lower-ranked idea this scan" in sig.reason
    assert env.broker.sent == [] and not eng.ai_entries


def test_a_price_that_jumps_past_the_plan_is_a_miss(env, monkeypatch):
    _auto(env)
    eng, plan = env.engine, _plan(env)
    assert eng.handle_command(cmd("ai_entry", **plan)).ok
    events = []
    monkeypatch.setattr(env.bus, "publish_event", lambda t, d=None: events.append((t, d)))
    _move(env, monkeypatch, plan["price"] - env.client.tick("EURUSD").ask - 0.6 * _atr(env))
    eng.check_ai_entries(eng.now())
    assert env.broker.sent == [] and not eng.ai_entries
    assert any(t is EventType.SIGNAL_BLOCKED and "AI entry plan missed" in d["reason"] for t, d in events)


def test_a_restart_drops_the_plans(env, settings):
    _auto(env)
    assert env.engine.handle_command(cmd("ai_entry", **_plan(env))).ok
    fresh = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), env.repo, env.bus,
                   strategies={"quiet_range": OneShot()}, wall=env.wall, order_sleep=lambda s: None)
    fresh.boot(connect_attempts=1)
    assert fresh.ai_entries == {} and fresh.modes.mode is Mode.OFF and fresh.ai_auto is False


def test_the_bot_publishes_its_limits_for_the_scanner(env):
    env.complete_risk(max_trades_per_symbol_per_day=2, ai={**AiLimits().model_dump(), "max_per_scan": 3})
    env.engine.publish_state(force=True)
    lim = env.bus.read_state()["ai_limits"]
    assert lim["max_per_scan"] == 3 and lim["rule_trades_per_day"] == 2 and lim["max_open_per_symbol"] == 1
    assert "ai_trades_today" in env.bus.read_state()["today"]
