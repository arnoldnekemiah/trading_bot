"""AI scanner (FR-36): hourly AI read of each open market; trades by itself in Auto with the scanner on (demo or live
account), asks Yes/No in Approve; skips (no AI call) whatever the bot would refuse anyway."""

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

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on

NOW = datetime(2026, 10, 28, 10, 2, tzinfo=UTC)  # Wednesday, London open
GOOD = {"trade": True, "side": "buy", "stop_loss": 2645.0, "take_profit": 2660.0, "grade": "moderate",
        "reasoning": "H1 uptrend, bounce off the Asian high"}


def run(coro):
    return asyncio.run(coro)


def analysis(**kw) -> dict:
    a = {"symbol": "XAUUSD", "time": NOW.isoformat(), "bid": 2650.0, "ask": 2650.4, "spread_points": 40,
         "max_spread_points": 300, "spread_ok": True, "market_open": True, "is_crypto": False,
         "sessions": ["London"], "atr": {"H1": 5.0, "M15": 2.0}, "bias": "up",
         "trend": {"H4": {"bias": "up"}, "H1": {"bias": "up"}, "M15": {"bias": "sideways"}},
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


def test_scan_hours_london_new_york_and_never_crypto():
    assert in_scan_hours(analysis(), NOW)
    assert not in_scan_hours(analysis(sessions=["Tokyo"]), NOW)
    assert not in_scan_hours(analysis(market_open=False), NOW)
    saturday = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
    assert not in_scan_hours(analysis(is_crypto=True, sessions=[]), saturday)  # FR-42: crypto is not traded
    assert not in_scan_hours(analysis(is_crypto=True, sessions=["London"]), NOW)


@pytest.mark.parametrize(("st", "why"), [
    (None, "no state"),
    (state(ai_auto=False), "scanner off"),
    (state(mode="watch"), "mode watch"),
    (state(positions=[{"ours": True, "symbol": "XAUUSD"}]), "position is open"),
    (state(today={"trades_today": {"XAUUSD": 1}}), "already traded today"),
    (state(risk_budget={"open_trades": 4, "max_open_trades": 4}), "slot"),
    (state(calendar=[{"time": (NOW + timedelta(minutes=110)).isoformat(), "currency": "USD", "impact": "high",
                      "title": "CPI"}]), "news: USD CPI"),  # 2 h buffer before high-impact news
])
def test_state_skips_before_any_ai_call(st, why):
    assert why in state_skip(st, "XAUUSD", NOW)


def test_state_allows_news_after_the_window_and_other_currencies():
    later = [{"time": (NOW + timedelta(minutes=130)).isoformat(), "currency": "USD", "impact": "high", "title": "x"},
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


def test_live_account_in_auto_trades_by_itself_too():
    """Owner decision 2026-10-31: the scanner trades a live account like a demo one (Auto, /ai on)."""
    sc, sent, notes, _ = scanner(LLM(json.dumps(GOOD)), state(account={"trade_mode": "real"}))
    assert run(sc.scan(NOW))["XAUUSD"].startswith("traded")
    (cmd,) = sent
    assert cmd.type is CommandType.AI_TRADE and cmd.args["auto"] is True


def test_live_account_in_approve_asks():
    sc, sent, notes, _ = scanner(LLM(json.dumps(GOOD)), state(mode="approve", account={"trade_mode": "real"}))
    assert run(sc.scan(NOW))["XAUUSD"] == "sent for Yes/No" and sent == []


def test_no_ai_call_when_skipped():
    llm = LLM()
    sc, sent, notes, _ = scanner(llm, state(ai_auto=False))
    assert run(sc.scan(NOW))["XAUUSD"] == "skipped: AI scanner off" and llm.calls == [] and notes == []


# --------------------------------------------------------------------------- discipline (after 28 Oct 2026)


def multi(answers: dict[str, dict], st: dict, trends: dict[str, tuple[str, str]] | None = None):
    """A scanner over several pairs: per pair an idea (side/grade) and an H4/H1 trend."""
    syms = list(answers)
    sent, notes = [], []
    prices = {"XAUUSD": 2650.0, "EURUSD": 1.1000, "GBPUSD": 1.3000}

    async def read_state():
        return st

    async def analyze(sym):
        px = prices[sym]
        h4, h1 = (trends or {}).get(sym, ("up", "up"))
        return analysis(symbol=sym, bid=px, ask=px, atr={"H1": px * 0.002, "M15": px * 0.001},
                        trend={"H4": {"bias": h4}, "H1": {"bias": h1}})

    async def chart(_a):
        return None

    async def command(cmd):
        sent.append(cmd)
        return Ack(cmd.id, True, "done")

    async def notify(text, **kw):
        notes.append((text, kw))

    class PerPairLLM:
        async def complete(self, messages, tools):
            sym = json.loads(messages[1]["content"].split("(JSON):\n", 1)[1])["symbol"]
            px, idea = prices[sym], answers[sym]
            sign = 1 if idea["side"] == "buy" else -1
            body = {"trade": True, "side": idea["side"], "stop_loss": px - sign * px * 0.003,
                    "take_profit": px + sign * px * 0.006, "grade": idea["grade"], "reasoning": "r"}
            return {"role": "assistant", "content": json.dumps(body)}, "m"

    sc = AiScanner(PerPairLLM(), symbols=syms, read_state=read_state, analyze=analyze, chart=chart,
                   command=command, notify=notify, clock=lambda: 1000.0)
    return sc, sent, notes


def _types(sent):
    return [(c.type, c.args["symbol"]) for c in sent]


def test_one_trade_per_scan_the_best_grade_the_rest_on_paper():
    answers = {"XAUUSD": {"side": "buy", "grade": "moderate"}, "EURUSD": {"side": "buy", "grade": "strong"},
               "GBPUSD": {"side": "buy", "grade": "weak"}}
    sc, sent, _ = multi(answers, state())
    out = run(sc.scan(NOW))
    # EURUSD ranks first but is not a pair the scanner trades by itself (the replay): paper; gold is traded
    assert out["EURUSD"] == ("paper: the AI does not trade EURUSD by itself (Administration → Instruments): "
                             "paper only")
    assert out["XAUUSD"].startswith("traded") and out["GBPUSD"] == "paper: lower-ranked idea this scan"
    assert _types(sent) == [(CommandType.AI_PAPER, "EURUSD"), (CommandType.AI_TRADE, "XAUUSD"),
                            (CommandType.AI_PAPER, "GBPUSD")]
    assert sent[1].args["auto"] is True and sent[2].args["why"] == "lower-ranked idea this scan"


def test_approve_still_asks_about_every_pair():
    sc, sent, notes = multi({"EURUSD": {"side": "buy", "grade": "moderate"}}, state(mode="approve"))
    assert run(sc.scan(NOW))["EURUSD"] == "sent for Yes/No" and sent == []


def test_a_weak_best_idea_asks_even_in_auto():
    sc, sent, notes = multi({"XAUUSD": {"side": "buy", "grade": "weak"}}, state())
    assert run(sc.scan(NOW))["XAUUSD"] == "sent for Yes/No (weak idea)" and sent == []
    assert "Trade it?" in notes[0][0]


def test_counter_trend_and_doubled_currency_bets_go_to_paper():
    st = state(positions=[{"ours": True, "symbol": "EURUSD", "side": "sell", "magic": 1}],
               today={"trades_today": {}})
    answers = {"XAUUSD": {"side": "sell", "grade": "strong"}, "GBPUSD": {"side": "sell", "grade": "strong"}}
    sc, sent, _ = multi(answers, st, trends={"XAUUSD": ("up", "down"), "GBPUSD": ("down", "down")})
    out = run(sc.scan(NOW))
    assert out["XAUUSD"] == "paper: against the H4 trend (up)"  # H1 down but H4 up: no sell
    assert out["GBPUSD"].startswith("paper: long USD already held by EURUSD")  # EURUSD sell = long USD too
    assert {c.type for c in sent} == {CommandType.AI_PAPER}
    sc, sent, _ = multi({"XAUUSD": {"side": "buy", "grade": "strong"}}, state(),
                        trends={"XAUUSD": ("up", "sideways")})
    assert run(sc.scan(NOW))["XAUUSD"] == "paper: against the H1 trend (sideways)"


def test_no_new_ai_trade_beyond_the_open_limit():
    ai = [{"ours": True, "symbol": s, "side": "sell", "magic": 260198} for s in ("EURUSD", "GBPUSD")]  # long USD
    sc, sent, _ = multi({"XAUUSD": {"side": "buy", "grade": "strong"}}, state(positions=ai))
    assert run(sc.scan(NOW))["XAUUSD"] == "paper: 2 AI trades open or waiting (max 2)"
    assert _types(sent) == [(CommandType.AI_PAPER, "XAUUSD")]


def test_a_timed_out_ai_trade_reports_the_late_answer():
    import asyncio

    sc, sent, notes, _ = scanner(LLM(json.dumps(GOOD)), state())

    async def no_answer(cmd):
        sent.append(cmd)
        return None

    async def late(cid):
        return Ack(cid, True, "sent, 0.05 lots") if cid == sent[0].id else None

    sc.command, sc.late_ack, sc.late_ack_wait_s = no_answer, late, 0

    async def go():
        out = await sc.scan(NOW)
        await asyncio.gather(*sc.follow_ups)
        return out

    out = run(go())
    assert out["XAUUSD"].startswith("not traded: no answer from the bot yet")
    assert "✅ traded after all: sent, 0.05 lots" in notes[-1][0]


# --------------------------------------------------------------------------- client accounts (2026-10-31)


def with_client(llm, owner_state, client_state, ok=True):
    """The owner's scanner plus one client account (id 2) whose own bot answers its commands."""
    from bot.ai_scanner import Target

    sc, sent, notes, clock = scanner(llm, owner_state)
    client_sent = []

    async def client_command(cmd):
        client_sent.append(cmd)
        return Ack(cmd.id, ok, "EURUSD: waiting for a Yes/No" if cmd.args.get("ask") else "order sent")

    async def clients():
        return [Target(2, client_state, client_command)]

    sc.clients = clients
    return sc, sent, notes, client_sent


def test_one_ai_read_serves_the_owner_and_a_client():
    llm = LLM(json.dumps(GOOD))
    sc, sent, notes, client_sent = with_client(llm, state(), state())
    assert run(sc.scan(NOW))["XAUUSD"].startswith("traded")
    assert len(llm.calls) == 1  # one AI call for both accounts
    (mine,), (theirs,) = sent, client_sent
    assert mine.args["auto"] is True and theirs.type is CommandType.AI_TRADE and theirs.args["auto"] is True
    assert sc.last[2]["XAUUSD"] == "traded: order sent"
    assert len(notes) == 1  # the client's trade reaches the client's chat as its bot's event, not the owner's


def test_a_client_in_approve_gets_the_idea_as_its_own_approval():
    sc, sent, notes, client_sent = with_client(LLM(json.dumps(GOOD)), state(ai_auto=False), state(mode="approve"))
    run(sc.scan(NOW))
    assert sc.last[1]["XAUUSD"] == "skipped: AI scanner off" and sent == [] and notes == []
    (cmd,) = client_sent
    assert cmd.type is CommandType.AI_TRADE and cmd.args["ask"] is True and "auto" not in cmd.args
    assert sc.last[2]["XAUUSD"] == "sent for Yes/No" and sc.ideas == {}  # not the owner's Telegram Yes/No


def test_each_account_applies_its_own_state():
    busy = state(positions=[{"ours": True, "symbol": "XAUUSD", "side": "buy", "magic": 1}])
    llm = LLM(json.dumps(GOOD))
    sc, sent, _, client_sent = with_client(llm, busy, state())
    run(sc.scan(NOW))
    assert sc.last[1]["XAUUSD"] == "skipped: a bot position is open on it"
    assert sc.last[2]["XAUUSD"].startswith("traded") and len(llm.calls) == 1
    sc, sent, _, client_sent = with_client(LLM(), busy, busy)
    run(sc.scan(NOW))  # no account may act: no AI call at all
    assert sc.last == {1: {"XAUUSD": "skipped: a bot position is open on it"},
                       2: {"XAUUSD": "skipped: a bot position is open on it"}}


def test_a_client_scans_only_its_own_ai_pairs():
    from bot.ai_scanner import Target

    llm = LLM()
    sc, sent, notes, _ = scanner(llm, state(ai_auto=False))
    client_sent = []

    async def client_command(cmd):
        client_sent.append(cmd)
        return Ack(cmd.id, True, "ok")

    async def clients():
        return [Target(2, state(), client_command, frozenset({"BTCUSD"}))]

    sc.clients = clients
    run(sc.scan(NOW))
    assert sc.last[2]["XAUUSD"] == "skipped: not one of this account's AI pairs"
    assert llm.calls == [] and client_sent == []  # nobody may act on gold: no AI call at all


def test_out_of_credits_stops_the_scan_and_alerts_the_administrator_once():
    """1 Nov 2026: OpenRouter answered 402 'requires more credits' to every call and nobody was told."""
    from bot.ai_scanner import CREDITS_ALERT_S, NO_CREDITS, out_of_credits

    class Broke:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools):
            self.calls += 1
            raise RuntimeError("anthropic/claude-sonnet-5.5: 402: {'message': 'This request requires more credits, "
                               "or fewer max_tokens.'}")

    answers = {"XAUUSD": {"side": "buy", "grade": "strong"}, "EURUSD": {"side": "buy", "grade": "strong"},
               "GBPUSD": {"side": "buy", "grade": "strong"}}
    sc, sent, notes = multi(answers, state())
    sc.llm = Broke()
    out = run(sc.scan(NOW))
    assert sc.llm.calls == 1  # the first refusal stops every later AI call this scan
    assert out["XAUUSD"] == f"error: {NO_CREDITS}"
    assert out["EURUSD"] == out["GBPUSD"] == f"skipped: {NO_CREDITS}" and sent == []
    ((text, kw),) = notes
    assert "out of credits" in text and kw["key"] == "ai-credits" and kw["window_s"] == CREDITS_ALERT_S
    assert out_of_credits("402: requires more credits") and not out_of_credits("timeout")
