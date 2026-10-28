"""AI scanner (FR-36): hourly AI read of each open market; trades by itself only on a demo account in Auto with the
scanner on, asks Yes/No in Approve; skips (no AI call) whatever the bot would refuse anyway."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from bot.ai_scanner import (
    IDEA_TTL_S,
    AiScanner,
    analysis_skip,
    decide,
    in_scan_hours,
    next_scan,
    parse_idea,
    state_skip,
)
from bot.bus import Ack, CommandType

NOW = datetime(2026, 10, 28, 10, 2, tzinfo=UTC)  # Wednesday, London open
GOOD = {"trade": True, "side": "buy", "stop_loss": 2645.0, "take_profit": 2660.0, "grade": "moderate",
        "reasoning": "H1 uptrend, bounce off the Asian high"}


def run(coro):
    return asyncio.run(coro)


def analysis(**kw) -> dict:
    a = {"symbol": "XAUUSD", "time": NOW.isoformat(), "bid": 2650.0, "ask": 2650.4, "spread_points": 40,
         "max_spread_points": 300, "spread_ok": True, "market_open": True, "is_crypto": False,
         "sessions": ["London"], "atr": {"H1": 5.0, "M15": 2.0}, "bias": "up",
         "strategies": [{"strategy": "order_block", "enabled": True, "decision": "no fresh order block touched"}],
         "chart": {"t": []}}
    return {**a, **kw}


def state(**kw) -> dict:
    s = {"mode": "auto", "connected": True, "ai_auto": True, "account": {"trade_mode": "demo"}, "positions": [],
         "today": {"trades_today": {"XAUUSD": 0}}, "risk_budget": {"open_trades": 0, "max_open_trades": 4},
         "news_guard": {"enabled": True, "minutes_before": 30, "minutes_after": 30, "impact": ["high"]},
         "calendar": []}
    return {**s, **kw}


class LLM:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    async def complete(self, messages, tools):
        self.calls.append(messages)
        return {"role": "assistant", "content": self.answers.pop(0)}, "m"


def scanner(llm, st, a=None, ok=True):
    sent, notes = [], []

    async def read_state():
        return st

    async def analyze(sym):
        return a or analysis(symbol=sym)

    async def chart(_a):
        return b"png"

    async def command(cmd):
        sent.append(cmd)
        return Ack(cmd.id, ok, "order sent" if ok else "blocked: spread")

    async def notify(text, **kw):
        notes.append((text, kw))

    clock = [1000.0]
    sc = AiScanner(llm, symbols=["XAUUSD"], read_state=read_state, analyze=analyze, chart=chart, command=command,
                   notify=notify, clock=lambda: clock[0])
    return sc, sent, notes, clock


def test_next_scan_runs_just_after_the_candle_closes():
    assert next_scan(datetime(2026, 10, 28, 10, 0, 30, tzinfo=UTC), 60) == datetime(2026, 10, 28, 10, 2, tzinfo=UTC)
    assert next_scan(datetime(2026, 10, 28, 10, 5, tzinfo=UTC), 60) == datetime(2026, 10, 28, 11, 2, tzinfo=UTC)
    assert next_scan(datetime(2026, 10, 28, 10, 5, tzinfo=UTC), 30) == datetime(2026, 10, 28, 10, 32, tzinfo=UTC)


def test_scan_hours_london_new_york_and_crypto_daytime():
    assert in_scan_hours(analysis(), NOW)
    assert not in_scan_hours(analysis(sessions=["Tokyo"]), NOW)
    assert not in_scan_hours(analysis(market_open=False), NOW)
    saturday = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
    assert in_scan_hours(analysis(is_crypto=True, sessions=[]), saturday)
    assert not in_scan_hours(analysis(is_crypto=True, sessions=[]), saturday.replace(hour=22))


@pytest.mark.parametrize(("st", "why"), [
    (None, "no state"),
    (state(ai_auto=False), "scanner off"),
    (state(mode="watch"), "mode watch"),
    (state(positions=[{"ours": True, "symbol": "XAUUSD"}]), "position is open"),
    (state(today={"trades_today": {"XAUUSD": 1}}), "already traded today"),
    (state(risk_budget={"open_trades": 4, "max_open_trades": 4}), "slot"),
    (state(calendar=[{"time": (NOW + timedelta(minutes=40)).isoformat(), "currency": "USD", "impact": "high",
                      "title": "CPI"}]), "news: USD CPI"),
])
def test_state_skips_before_any_ai_call(st, why):
    assert why in state_skip(st, "XAUUSD", NOW)


def test_state_allows_news_after_the_window_and_other_currencies():
    later = [{"time": (NOW + timedelta(minutes=50)).isoformat(), "currency": "USD", "impact": "high", "title": "x"},
             {"time": (NOW + timedelta(minutes=5)).isoformat(), "currency": "JPY", "impact": "high", "title": "y"}]
    assert state_skip(state(calendar=later), "XAUUSD", NOW) is None


def test_analysis_skips_rule_signals_wide_spread_and_closed_markets():
    sig = analysis(strategies=[{"strategy": "order_block", "enabled": True, "signal": {"side": "buy"}}])
    assert "tested rules take it" in analysis_skip(sig, NOW)
    not_enabled = analysis(strategies=[{"strategy": "order_block", "enabled": False, "signal": {"side": "buy"}}])
    assert analysis_skip(not_enabled, NOW) is None
    assert "spread" in analysis_skip(analysis(spread_ok=False), NOW)
    assert "closed" in analysis_skip(analysis(market_open=False), NOW)
    assert analysis_skip({"error": "MT5 not connected"}, NOW) == "MT5 not connected"


def test_parse_idea_reads_the_json_inside_any_text():
    assert parse_idea('Sure: {"trade": false, "reasoning": "closed"} ok')["reasoning"] == "closed"
    assert parse_idea("no json")["trade"] is False
    assert parse_idea("{oops}")["trade"] is False


def test_decide_retries_once_with_the_failed_check_then_accepts():
    bad = {**GOOD, "stop_loss": 2655.0}  # wrong side for a buy
    llm = LLM(json.dumps(bad), json.dumps(GOOD))
    idea, note = run(decide(llm, analysis(), b"png"))
    assert idea["side"] == "buy" and note == "ok"
    assert "wrong side" in llm.calls[1][-1]["content"]
    assert llm.calls[0][1]["content"][1]["type"] == "image_url"  # the chart goes to the model
    idea, note = run(decide(LLM(json.dumps(bad), json.dumps(bad)), analysis(), None))
    assert idea is None and "wrong side" in note
    idea, note = run(decide(LLM('{"trade": false, "reasoning": "NFP in 20 min"}'), analysis(), None))
    assert idea is None and "NFP" in note


def test_auto_on_demo_trades_by_itself_with_sl_and_tp():
    sc, sent, notes, _ = scanner(LLM(json.dumps(GOOD)), state())
    out = run(sc.scan(NOW))
    assert out["XAUUSD"].startswith("traded")
    (cmd,) = sent
    assert cmd.type is CommandType.AI_TRADE and cmd.args["auto"] is True and cmd.actor == "ai-scanner"
    assert cmd.args["sl"] == 2645.0 and cmd.args["tp"] == 2660.0 and cmd.args["reasoning"].startswith("[moderate]")
    assert "✅ traded" in notes[0][0]


def test_a_refused_auto_trade_is_reported():
    sc, sent, notes, _ = scanner(LLM(json.dumps(GOOD)), state(), ok=False)
    assert run(sc.scan(NOW))["XAUUSD"] == "not traded: blocked: spread"
    assert "❌ not traded" in notes[0][0]


def test_approve_asks_yes_no_and_yes_sends_it_as_the_owner():
    sc, sent, notes, clock = scanner(LLM(json.dumps(GOOD), json.dumps(GOOD)), state(mode="approve"))
    assert run(sc.scan(NOW))["XAUUSD"] == "sent for Yes/No" and sent == []
    text, kw = notes[0]
    assert "Trade it?" in text and kw["photo"] == b"png"
    (yes, no) = kw["buttons"]
    idea_id = yes[1].split(":")[1]
    assert run(sc.scan(NOW))["XAUUSD"].startswith("skipped: an idea on it is waiting")
    assert run(sc.resolve(idea_id, True, "telegram:owner")) == "✅ order sent"
    (cmd,) = sent
    assert cmd.type is CommandType.AI_TRADE and "auto" not in cmd.args and cmd.actor == "telegram:owner"
    assert run(sc.resolve(idea_id, True, "telegram:owner")).startswith("This idea expired")


def test_ideas_expire_and_no_skips():
    sc, sent, notes, clock = scanner(LLM(json.dumps(GOOD), json.dumps(GOOD)), state(mode="approve"))
    run(sc.scan(NOW))
    first = notes[0][1]["buttons"][1][1].split(":")[1]
    assert run(sc.resolve(first, False, "owner")) == "Skipped."
    run(sc.scan(NOW))
    second = notes[1][1]["buttons"][0][1].split(":")[1]
    clock[0] += IDEA_TTL_S + 1
    assert run(sc.resolve(second, True, "owner")).startswith("This idea expired") and sent == []


def test_live_account_in_auto_still_asks():
    sc, sent, notes, _ = scanner(LLM(json.dumps(GOOD)), state(account={"trade_mode": "real"}))
    assert run(sc.scan(NOW))["XAUUSD"] == "sent for Yes/No" and sent == []


def test_no_ai_call_when_skipped():
    llm = LLM()
    sc, sent, notes, _ = scanner(llm, state(ai_auto=False))
    assert run(sc.scan(NOW))["XAUUSD"] == "skipped: AI scanner off" and llm.calls == [] and notes == []
