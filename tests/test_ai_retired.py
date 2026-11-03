"""AI trading retired (owner decision 2026-11-03, FR-44): no AI idea trades on any account, by itself, after a Yes or
after a Confirm; the hourly AI scanner does not run; the rule strategies trade as before. These tests run with the
default (bot.analysis.AI_TRADING = False); the dormant AI code's own tests switch it on with the ai_trading fixture."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

from bot import analysis
from bot.alerts import TelegramService
from bot.analysis import AI_MAGIC, AI_RETIRED, AI_STRATEGY, ai_trading
from bot.assistant import Assistant, tools
from bot.bus import CommandType, EventType
from bot.domain import Mode, Side, Signal
from bot.signal_engine import NO_ORDERS
from bot.telegram_clients import CLIENT_HELP
from bot.telegram_schedule import ScheduleMixin
from bot.telegram_text import HELP, format_status, resume_buttons, resume_command
from tests import test_engine
from tests.test_analysis import _ai_levels
from tests.test_api import headers, stack  # noqa: F401 - the API stack fixture
from tests.test_engine import cmd
from tests.test_trade_frequency import _plan

env = test_engine.env  # the engine test environment (fixture)


def _ai_signal(env) -> Signal:
    now, t = env.engine.now(), env.client.tick("EURUSD")
    sl, tp = _ai_levels(env)
    return Signal(AI_STRATEGY, "EURUSD", Side.BUY, t.ask, sl, tp, "AI chart idea", now, now + timedelta(hours=8), 0)


def test_ai_trading_is_retired_by_default():
    assert analysis.AI_TRADING is False and not ai_trading()
    assert "retired" in AI_RETIRED and "rule strategies only" in AI_RETIRED


def test_no_ai_idea_trades_by_itself_after_a_yes_or_after_a_confirm(env):
    env.complete_risk()
    eng = env.engine
    assert eng.handle_command(cmd("set_mode", mode="auto")).ok
    on = eng.handle_command(cmd("ai_auto", enabled=True))
    assert not on.ok and AI_RETIRED in on.message and not eng.ai_auto
    assert eng.handle_command(cmd("ai_auto", enabled=False)).ok  # switching off always works
    sl, tp = _ai_levels(env)
    for how in ({}, {"auto": True}, {"ask": True}):  # Confirm, the scanner by itself, a Yes/No request
        ack = eng.handle_command(cmd("ai_trade", symbol="EURUSD", side="buy", sl=sl, tp=tp, reasoning="x", **how))
        assert not ack.ok and AI_RETIRED in ack.message
    plan = eng.handle_command(cmd("ai_entry", **_plan(env, paper=False)))
    assert not plan.ok and AI_RETIRED in plan.message and not eng.ai_entries
    assert env.broker.sent == [] and not env.repo.open_trades("live")
    assert eng.modes.mode is Mode.AUTO  # nothing else changes: the rule strategies keep trading


def test_the_last_stops_refuse_an_ai_idea(env):
    env.complete_risk()
    eng = env.engine
    assert eng.handle_command(cmd("set_mode", mode="auto")).ok
    sig = _ai_signal(env)
    env.repo.add_signal(sig, "auto", "approved")
    assert eng.execute(sig, 0.01, AI_MAGIC, "owner") is False
    assert env.repo.get_signal(sig.id).status == "blocked" and AI_RETIRED in env.repo.get_signal(sig.id).status_reason
    waiting = _ai_signal(env)  # an AI Yes/No left over from before the retirement
    env.repo.add_signal(waiting, "approve", "pending")
    env.bus.put_approval(waiting.id, {"signal_id": waiting.id, "symbol": "EURUSD"}, 60)
    ok, why = eng.approve(waiting.id, "owner")
    assert not ok and AI_RETIRED in why and env.repo.get_signal(waiting.id).status == "rejected"
    assert env.broker.sent == []
    assert AI_MAGIC in eng.magics and AI_MAGIC in eng.reconciler.magics  # an open AI trade is still managed


def test_a_waiting_ai_plan_is_dropped_and_a_restart_offers_no_ai(env, monkeypatch):
    eng = env.engine
    from bot.engine_ai import AiEntry

    eng.ai_entries["x1"] = AiEntry("x1", "EURUSD", Side.BUY, "limit", 1.1, 1.09, 1.12, eng.now() + timedelta(hours=1),
                                   "left over", paper=False)
    eng.check_ai_entries(eng.now())
    assert "x1" not in eng.ai_entries
    events = []
    monkeypatch.setattr(env.bus, "publish_event", lambda t, d=None: events.append((t, d)))
    eng._offer_resume({"mode": "auto", "ai_auto": True})
    ((kind, data),) = events
    assert kind is EventType.ALERT and data["resume"]["ai_auto"] is False and "AI scanner" not in data["message"]
    assert resume_buttons({"mode": "auto", "ai_auto": True, "at": 1}) == [("▶️ Resume AUTO", "rs:auto:1")]
    command, why = resume_command("ai:100", "owner", 101)
    assert command is None and AI_RETIRED in why


def test_no_hourly_scan_and_telegram_says_it_is_retired():
    fake = SimpleNamespace(scanner=SimpleNamespace(targets=None))  # a scan would call targets(): it must not
    assert asyncio.run(ScheduleMixin.ai_scan_once(fake, None)) is False
    for text in ("/ai", "/ai on"):
        assert AI_RETIRED in asyncio.run(TelegramService.ai_command(SimpleNamespace(), text, None))
    assert "AI trading is retired" in HELP and "AI trading is retired" in CLIENT_HELP
    assert "AI trading: retired" in format_status({"mode": "auto", "connected": True}, 1.0)
    assert CommandType.AI_ENTRY in NO_ORDERS  # the central signal engine never takes one either


def test_the_assistant_offers_no_ai_trade():
    names = {t["function"]["name"] for t in tools()}
    assert "propose_ai_trade" not in names and "take_setup" in names
    text = Assistant.ai_text(SimpleNamespace(), "XAUUSD", "XAUUSD", "strong")
    assert "AI trading is retired" in text and "propose_ai_trade" not in text


def test_the_api_refuses_to_switch_the_ai_scanner_on(stack):  # noqa: F811 - the imported fixture
    client, eng, repo, bus, settings = stack
    h = headers(client)
    r = client.post("/ai-scanner", json={"enabled": True}, headers=h)
    assert r.status_code == 410 and AI_RETIRED in r.text and not eng.ai_auto
    assert client.post("/ai-scanner", json={"enabled": False}, headers=h).json()["ok"]
