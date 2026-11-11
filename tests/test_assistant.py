"""Telegram conversation mode: read tools answer at once, actions wait for Confirm, inputs are validated, OpenRouter
fallback, strategy changes become new config versions."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import fakeredis
import httpx
import pandas as pd
import pytest

from bot.alerts import HELP, TELEGRAM_COMMANDS, chunks
from bot.assistant import (
    CONFIRM_TTL_S,
    Assistant,
    LLMError,
    OpenRouterChat,
    build_assistant,
)
from bot.bus import Ack, Bus, CommandType
from bot.config import load_strategy_config
from bot.domain import Mode
from db.repo import Repo
from tests.conftest import FIXTURE_CONFIG

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on


def call(name: str, **args) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"c_{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def say(text: str) -> dict:
    return {"role": "assistant", "content": text}


class ScriptedLLM:
    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    async def complete(self, messages, tools):
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0), "test-model"


class Clock:
    def __init__(self):
        self.t = 1_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def world(settings, risk_cfg_complete):
    repo = Repo("sqlite://")
    repo.create_all()
    for name in ("order_block", "supply_demand", "session_breakout", "volume_profile", "quiet_range"):
        repo.seed_config(name, load_strategy_config(name, FIXTURE_CONFIG).model_dump())
    repo.save_config("risk", risk_cfg_complete.model_dump(), "owner")  # max spreads for EURUSD/GBPUSD/USDJPY/BTCUSD
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    bus.write_state({"mode": "watch", "connected": True, "positions": [{"symbol": "XAUUSD", "ours": True},
                                                                       {"symbol": "EURUSD", "ours": False}],
                     "account": {"login": 1, "equity": 10_000.0, "trade_mode": "demo"}})
    bus.beat(pid=1, mode="watch", connected=True)
    sent = []

    def send_command(cmd, timeout=5.0):
        sent.append(cmd)
        return Ack(cmd.id, True, f"did {cmd.type.value}")

    bus.send_command = send_command
    clock = Clock()

    def make(*replies):
        return Assistant(settings, bus, repo, ScriptedLLM(*replies), clock=clock)

    return {"repo": repo, "bus": bus, "sent": sent, "make": make, "clock": clock}


def run(coro):
    return asyncio.run(coro)


def test_read_tool_result_goes_back_to_the_model(world):
    a = world["make"](call("get_status"), say("You are in WATCH mode with one open trade."))
    reply = run(a.reply(7, "what is happening?", "telegram:me"))
    assert reply.text.startswith("You are in WATCH") and reply.pending is None
    tool_msg = a.llm.seen[1][-1]
    status = json.loads(tool_msg["content"])
    assert tool_msg["role"] == "tool" and status["mode"] == "watch" and status["bot_online"]
    assert [p["symbol"] for p in status["positions"]] == ["XAUUSD"]  # only the bot's own positions
    assert world["sent"] == []


def test_actions_wait_for_confirm_and_run_once(world):
    a = world["make"](call("set_mode", mode="auto", reason="owner asked"), say("Tap Confirm to switch to AUTO."))
    reply = run(a.reply(7, "go auto", "telegram:me"))
    assert reply.pending is not None and "AUTO" in reply.pending.summary
    assert world["sent"] == []  # proposing sends nothing
    result = run(a.confirm(7, reply.pending.id, "telegram:me"))
    (cmd,) = world["sent"]
    assert cmd.type is CommandType.SET_MODE and cmd.args["mode"] == Mode.AUTO.value
    assert cmd.actor == "telegram:me" and cmd.source == "telegram-chat" and result.startswith("✅")  # FR-55
    assert "already answered" in run(a.confirm(7, reply.pending.id, "telegram:me"))
    assert len(world["sent"]) == 1


def test_cancel_wrong_chat_and_expiry(world):
    a = world["make"](call("close_all_positions"), say("Confirm to close everything."))
    reply = run(a.reply(7, "close everything", "telegram:me"))
    assert "nothing was done" in run(a.confirm(8, reply.pending.id, "telegram:x"))  # another chat
    assert "Cancelled" in a.cancel(7, reply.pending.id)
    a.llm.replies += [call("close_all_positions"), say("Confirm?")]
    reply = run(a.reply(7, "close everything", "telegram:me"))
    world["clock"].t += CONFIRM_TTL_S + 1
    assert "expired" in run(a.confirm(7, reply.pending.id, "telegram:me"))
    assert world["sent"] == []


def test_inputs_are_validated_not_trusted(world):
    a = world["make"](call("set_mode", mode="turbo"), say("Sorry."))
    reply = run(a.reply(7, "turbo mode", "telegram:me"))
    assert reply.pending is None and "mode must be one of" in a.llm.seen[1][-1]["content"]
    a.llm.replies += [call("request_trade", symbol="DOGEUSD", side="buy"), say("Unknown.")]
    assert run(a.reply(7, "buy doge", "telegram:me")).pending is None
    a.llm.replies += [call("request_trade", symbol="gold", side="sell", stop_points=-5), say("No.")]
    assert run(a.reply(7, "sell gold", "telegram:me")).pending is None
    a.llm.replies += [call("request_trade", symbol="gold", side="sell"), say("Confirm the test trade.")]
    reply = run(a.reply(7, "sell gold", "telegram:me"))
    assert reply.pending.args == {"symbol": "XAUUSD", "side": "sell", "stop_points": None}
    run(a.confirm(7, reply.pending.id, "telegram:me"))
    (cmd,) = world["sent"]
    assert cmd.type is CommandType.MANUAL_TRADE and cmd.args["symbol"] == "XAUUSD"


def test_crypto_is_refused_by_name_or_nickname(world):
    """FR-42: "buy bitcoin" or "analyse ETH" never reaches the bot: the tool tells the model crypto is not traded."""
    a = world["make"](call("request_trade", symbol="bitcoin", side="buy"), say("The bot does not trade crypto."))
    assert run(a.reply(7, "buy bitcoin", "telegram:me")).pending is None
    assert "BTCUSD: the bot does not trade crypto" in a.llm.seen[1][-1]["content"]
    a.llm.replies += [call("analyze_market", symbol="ETH"), say("No.")]
    run(a.reply(7, "analyse eth", "telegram:me"))
    assert "ETHUSD: the bot does not trade crypto" in a.llm.seen[-1][-1]["content"] and not world["sent"]
    assert "does not trade crypto" in a.system_prompt()


def test_one_action_per_message(world):
    two = {"role": "assistant", "content": "", "tool_calls": [
        call("set_mode", mode="watch")["tool_calls"][0] | {"id": "a"},
        call("close_all_positions")["tool_calls"][0] | {"id": "b"}]}
    a = world["make"](two, say("Confirm the mode change first."))
    reply = run(a.reply(7, "watch and close all", "telegram:me"))
    assert reply.pending.tool == "set_mode"
    assert "one action at a time" in a.llm.seen[1][-1]["content"]


def test_strategy_change_is_a_new_version_and_reloads(world):
    repo = world["repo"]
    a = world["make"](call("set_strategy_symbol", strategy="volume_profile", symbol="USDJPY", enabled=True),
                      say("Confirm to enable it."))
    reply = run(a.reply(7, "turn on volume profile for usdjpy", "telegram:me"))
    before = repo.active_config("volume_profile")[0]
    msg = run(a.confirm(7, reply.pending.id, "telegram:me"))
    version, data = repo.active_config("volume_profile")
    assert version == before + 1 and data["symbols"] == ["USDJPY"] and msg.startswith("✅ volume_profile")
    assert [c.type for c in world["sent"]] == [CommandType.RELOAD_CONFIG]
    assert repo.audit_log(action="config_symbols")[0].source == "telegram-chat"
    # gold has no max spread in this risk config: refused, nothing saved
    a.llm.replies += [call("set_strategy_symbol", strategy="order_block", symbol="XAUUSD", enabled=True), say("ok")]
    reply = run(a.reply(7, "order blocks on gold", "telegram:me"))
    assert "Not changed" in run(a.confirm(7, reply.pending.id, "telegram:me"))
    assert repo.active_config("order_block")[1]["symbols"] == []
    a.llm.replies += [call("set_strategy_symbol", strategy="volume_profile", symbol="USDJPY", enabled=True),
                      say("It is already on.")]
    assert run(a.reply(7, "again", "telegram:me")).pending is None  # no-op changes are refused up front


def test_pause_uses_the_switch_not_the_config(world):
    a = world["make"](call("pause_strategy", strategy="session_breakout", symbol="XAUUSD", enabled=False), say("ok"))
    reply = run(a.reply(7, "pause the gold breakout", "telegram:me"))
    run(a.confirm(7, reply.pending.id, "telegram:me"))
    (cmd,) = world["sent"]
    assert cmd.type is CommandType.SET_SWITCH and cmd.args == {"strategy": "session_breakout", "symbol": "XAUUSD",
                                                               "enabled": False}


def test_evidence_reports_saved_tests_or_their_absence(world):
    repo = world["repo"]
    t0 = datetime(2025, 10, 16, tzinfo=UTC)
    repo.save_backtest(name="lab holdout: volume_profile USDJPY", strategy="volume_profile", config_version=1,
                       config={}, symbols=["USDJPY"], start=t0, end=t0 + timedelta(days=365),
                       metrics={"trades": 14, "wins": 8, "avg_r": 0.295}, trades=pd.DataFrame())
    a = world["make"]()
    ev = run(a.tool_get_strategy_evidence("volume_profile", "USDJPY"))
    assert ev["saved_tests"][0]["trades"] == 14 and ev["saved_tests"][0]["win_rate"] == round(8 / 14, 3)
    none = run(a.tool_get_strategy_evidence("supply_demand", "GBPUSD"))
    assert none["saved_tests"] == [] and "no test on record" in none["verdict"]
    # enabled with --from-lab: the lab's verdict travels in the config version's comment
    data = repo.active_config("supply_demand")[1]
    repo.save_config("supply_demand", {**data, "symbols": ["EURUSD"]}, "owner",
                     comment="symbols set to ['EURUSD'] (cli); EURUSD: lab walk-forward 81 trades -10.75R (PF 0.801), "
                             "holdout 17 trades -11.46R -> FAILED the holdout")
    eur = run(a.tool_get_strategy_evidence("supply_demand", "EURUSD"))
    assert eur["enabled_now"] and eur["verdict"].endswith("FAILED the holdout")


def test_no_tools_for_risk_limits_or_credentials():
    from bot.assistant import TOOLS

    names = {t["function"]["name"] for t in TOOLS}
    blob = json.dumps(TOOLS).lower()
    assert not any(w in n for n in names for w in ("risk", "spread", "password", "live", "login"))
    assert "allow_live" not in blob and "max_spread" not in blob


def test_history_keeps_whole_recent_pairs(world, settings):
    s = settings.model_copy(update={"assistant_history_messages": 4})
    replies = [say(f"answer {k}") for k in range(5)]
    a = Assistant(s, world["bus"], world["repo"], ScriptedLLM(*replies))
    for k in range(5):
        run(a.reply(7, f"question {k}", "me"))
    hist = a._history[7]
    assert [m["content"] for m in hist] == ["question 3", "answer 3", "question 4", "answer 4"]
    a.reset(7)
    assert 7 not in a._history


def test_llm_failure_keeps_commands_working(world):
    class Down:
        async def complete(self, messages, tools):
            raise LLMError("all models failed")

    a = Assistant(world["make"]().settings, world["bus"], world["repo"], Down())
    assert "Commands still work" in run(a.reply(7, "hi", "me")).text


def test_openrouter_tries_the_fallback_model():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((body["model"], request.headers.get("authorization"), request.headers.get("x-title")))
        if body["model"] == "bad/model":
            return httpx.Response(500, json={"error": {"message": "overloaded"}})
        return httpx.Response(200, json={"model": body["model"], "choices": [{"message": say("hello")}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 2}})

    chat = OpenRouterChat("sk-test", ["bad/model", "good/model"], transport=httpx.MockTransport(handler))
    msg, model = run(chat.complete([{"role": "user", "content": "hi"}], []))
    assert msg["content"] == "hello" and model == "good/model"
    assert [m for m, *_ in seen] == ["bad/model", "good/model"]
    assert seen[0][1] == "Bearer sk-test" and seen[0][2]
    with pytest.raises(LLMError):
        run(OpenRouterChat("k", ["bad/model"], transport=httpx.MockTransport(handler)).complete([], []))


def test_conversation_mode_is_off_without_a_key(settings, world):
    assert build_assistant(settings, world["bus"], world["repo"]) is None
    from pydantic import SecretStr

    on = settings.model_copy(update={"openrouter_api_key": SecretStr("sk-x"),
                                     "openrouter_fallback_models": "a/b, c/d"})
    a = build_assistant(on, world["bus"], world["repo"])
    assert a is not None and a.llm.models == ["anthropic/claude-sonnet-5.5", "a/b", "c/d"]


def test_help_and_commands_cover_new_and_chunks_split():
    assert "new" in TELEGRAM_COMMANDS and "/new" in HELP
    parts = chunks("line\n" * 2000, size=100)
    assert all(len(p) <= 100 for p in parts) and "".join(parts) == "line\n" * 2000


# --------------------------------------------------------------------------- analysis, AI ideas, calendar (FR-32-34)


@pytest.fixture
def analysed(world):
    """The bot answers ANALYZE with a gold view (price 2650, ATR(H1) 5) and its M15 chart."""
    from bot.reporting.charts import chart_from_bars

    idx = pd.date_range("2026-10-28 06:00", periods=40, freq="15min", tz=UTC)
    bars = pd.DataFrame({"open": 2645.0, "high": 2652.0, "low": 2640.0, "close": 2648.0}, index=idx)
    data = {"symbol": "XAUUSD", "bid": 2650.0, "ask": 2650.4, "atr": {"H1": 5.0, "M15": 2.0}, "bias": "up",
            "trend": {"H1": {"bias": "up"}}, "nearby": {"above": [{"name": "prev day high", "price": 2660.0,
                                                                  "distance_atr": 2.0}], "below": []},
            "strategies": [{"strategy": "order_block", "enabled": False, "decision": "touched",
                            "signal": {"side": "buy", "entry": 2650.4, "sl": 2645.0, "tp": 2661.2, "rr": 2.0,
                                       "tradable": True, "setup_id": "9f3a1c0b7d2e", "expires_in": 300}},
                           {"strategy": "session_breakout", "enabled": True, "decision": "no breakout"}],
            "chart": chart_from_bars(bars, "M15")}

    def send_command(cmd, timeout=5.0):
        world["sent"].append(cmd)
        if cmd.type is CommandType.ANALYZE:
            return Ack(cmd.id, True, "XAUUSD analysed", dict(data))
        return Ack(cmd.id, True, f"did {cmd.type.value}")

    world["bus"].send_command = send_command
    return world


def test_analyze_market_shows_the_model_the_chart_and_sends_it(analysed):
    a = analysed["make"](call("analyze_market", symbol="gold"), say("Gold is in an uptrend on H1."))
    reply = run(a.reply(7, "analyse gold", "telegram:me"))
    (cmd,) = analysed["sent"]
    assert cmd.type is CommandType.ANALYZE and cmd.args == {"symbol": "XAUUSD"}
    second = a.llm.seen[1]
    tool = json.loads(second[-2]["content"])
    assert tool["bias"] == "up" and "chart" not in tool  # numbers as text, the chart as an image
    image = second[-1]
    assert image["role"] == "user" and image["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    (caption, png), = reply.photos
    assert caption == "XAUUSD M15 analysis chart" and png[:4] == b"\x89PNG"
    assert reply.pending is None


def test_ai_trade_needs_a_fresh_analysis_and_sane_levels(analysed):
    a = analysed["make"](call("propose_ai_trade", symbol="XAUUSD", side="buy", stop_loss=2645, take_profit=2665,
                              reasoning="trend up"), say("Analyse first."))
    assert run(a.reply(7, "buy gold", "telegram:me")).pending is None
    assert "call analyze_market for XAUUSD first" in a.llm.seen[1][-1]["content"]
    a.llm.replies += [call("analyze_market", symbol="XAUUSD"),
                      call("propose_ai_trade", symbol="XAUUSD", side="buy", stop_loss=2649.5, take_profit=2660,
                           reasoning="tight"), say("Stop too tight.")]
    assert run(a.reply(7, "buy gold", "telegram:me")).pending is None
    assert "between 0.5 and 4" in a.llm.seen[-1][-1]["content"]
    analysed["clock"].t += 601  # the analysis is now too old
    a.llm.replies += [call("propose_ai_trade", symbol="XAUUSD", side="buy", stop_loss=2645, take_profit=2665,
                           reasoning="x"), say("Old.")]
    assert run(a.reply(7, "buy gold", "telegram:me")).pending is None
    assert not [c for c in analysed["sent"] if c.type is CommandType.AI_TRADE]


def test_ai_trade_is_labelled_untested_and_waits_for_confirm(analysed):
    a = analysed["make"](call("analyze_market", symbol="XAUUSD"),
                         call("propose_ai_trade", symbol="XAUUSD", side="buy", stop_loss=2645, take_profit=2665,
                              reasoning="H1 higher lows, bounce off the Asian low"),
                         say("My read: buy. Untested idea; tap Confirm."))
    reply = run(a.reply(7, "your view on gold?", "telegram:me"))
    p = reply.pending
    assert p.tool == "propose_ai_trade" and "AI idea (UNTESTED): BUY XAUUSD at market (~2650.4)" in p.summary
    assert "(2.7R, stop 1.1 ATR)" in p.summary and "closes within 8 h" in p.summary
    assert [c.type for c in analysed["sent"]] == [CommandType.ANALYZE]
    run(a.confirm(7, p.id, "telegram:me"))
    cmd = analysed["sent"][-1]
    assert cmd.type is CommandType.AI_TRADE and cmd.actor == "telegram:me"
    assert cmd.args == {"symbol": "XAUUSD", "side": "buy", "sl": 2645.0, "tp": 2665.0,
                        "reasoning": "H1 higher lows, bounce off the Asian low"}


def test_take_setup_takes_the_setup_the_analysis_showed_by_its_id(analysed):
    """FR-55: the confirmed command names the exact setup (its id), never "re-run the rules now"."""
    a = analysed["make"](call("analyze_market", symbol="XAUUSD"),
                         call("take_setup", symbol="XAUUSD", strategy="order_block"), say("Confirm to take it."))
    reply = run(a.reply(7, "take the order block", "telegram:me"))
    summary = reply.pending.summary
    assert "order_block BUY setup on XAUUSD that the analysis showed" in summary
    assert "entry ~2650.4, stop 2645, target 2661.2" in summary and "not enabled on XAUUSD" in summary
    run(a.confirm(7, reply.pending.id, "telegram:me"))
    cmd = analysed["sent"][-1]
    assert cmd.type is CommandType.EXECUTE_SETUP and cmd.source == "telegram-chat"
    assert cmd.args == {"setup_id": "9f3a1c0b7d2e", "symbol": "XAUUSD", "strategy": "order_block", "side": "buy"}


def test_take_setup_needs_a_fresh_analysis_that_showed_that_setup(analysed):
    a = analysed["make"](call("take_setup", symbol="XAUUSD", strategy="order_block"), say("Analyse first."))
    assert run(a.reply(7, "take it", "telegram:me")).pending is None  # nothing analysed yet
    assert "call analyze_market for XAUUSD first" in a.llm.seen[1][-1]["content"]
    a.llm.replies += [call("analyze_market", symbol="XAUUSD"),
                      call("take_setup", symbol="XAUUSD", strategy="session_breakout"), say("No such setup.")]
    assert run(a.reply(7, "take the breakout", "telegram:me")).pending is None
    assert "the analysis showed no session_breakout setup on XAUUSD: no breakout" in a.llm.seen[-1][-1]["content"]
    analysed["clock"].t += 601  # the analysis is now too old
    a.llm.replies += [call("take_setup", symbol="XAUUSD", strategy="order_block"), say("Too old.")]
    assert run(a.reply(7, "take it", "telegram:me")).pending is None
    assert not [c for c in analysed["sent"] if c.type is CommandType.EXECUTE_SETUP]


def test_the_next_turn_knows_about_the_proposal_and_what_became_of_it(world):
    a = world["make"](call("set_mode", mode="watch", reason="asked"), say("Tap Confirm for WATCH."),
                      say("It is confirmed."))
    reply = run(a.reply(7, "go watch", "telegram:me"))
    assert a._history[7][-1]["content"].endswith(
        "[proposed, waiting for the administrator's Confirm button: Switch the bot to WATCH]")
    assert a.pending_for(7) is reply.pending
    run(a.confirm(7, reply.pending.id, "telegram:me"))
    assert "the administrator confirmed it; the bot answered: ✅ did set_mode" in a._history[7][-1]["content"]
    run(a.reply(7, "did it work?", "telegram:me"))
    assert "the bot answered: ✅ did set_mode" in a.llm.seen[-1][-2]["content"]  # the model reads it back
    assert a.pending_for(7) is None


def test_a_command_the_bot_has_not_answered_gets_a_late_answer_in_the_chat(world):
    a = world["make"](call("set_mode", mode="watch"), say("Tap Confirm."))
    world["bus"].send_command = lambda cmd, timeout=5.0: None  # no answer in time
    reply = run(a.reply(7, "go watch", "telegram:me"))
    waiting = []
    a.on_timeout = lambda cmd, chat_id: waiting.append((cmd.type, chat_id))
    result = run(a.confirm(7, reply.pending.id, "telegram:me"))
    assert "I will tell you here within 30 seconds" in result and waiting == [(CommandType.SET_MODE, 7)]


def test_without_a_late_answer_the_reply_does_not_promise_one(world):
    a = world["make"](call("set_mode", mode="watch"), say("Tap Confirm."))
    world["bus"].send_command = lambda cmd, timeout=5.0: None
    reply = run(a.reply(7, "go watch", "telegram:me"))
    result = run(a.confirm(7, reply.pending.id, "telegram:me"))
    assert "Check the status before repeating it" in result and "I will tell you" not in result


def test_status_says_why_the_bot_is_off_and_when_the_state_is_old(world):
    bus = world["bus"]
    bus.write_state({**bus.read_state(), "mode": "off", "ts": 1.0, "spread_paused": {"XAUUSD": "x"},
                     "off_reason": {"reason": "daily loss 3.2% >= limit 3%", "forced": True, "by": "system"}})
    a = world["make"](call("get_status"), say("It stopped on the daily loss limit."))
    run(a.reply(7, "why is it off?", "telegram:me"))
    status = json.loads(a.llm.seen[1][-1]["content"])
    assert status["off_reason"]["reason"].startswith("daily loss") and status["spread_paused"] == {"XAUUSD": "x"}
    assert status["state_age_s"] > 1000 and "note" not in status  # the bot still answers: old state, said in seconds


def test_get_calendar_reads_the_bot_state(world):
    soon = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    state = world["bus"].read_state()
    world["bus"].write_state({**state, "calendar": [{"time": soon, "currency": "USD", "impact": "high",
                                                     "title": "Core CPI"}], "enabled_symbols": ["XAUUSD"],
                              "news_guard": {"enabled": True, "minutes_before": 30, "minutes_after": 30,
                                             "impact": ["high"]}})
    a = world["make"](call("get_calendar", hours=24), say("US CPI later today."))
    run(a.reply(7, "any news today?", "telegram:me"))
    cal = json.loads(a.llm.seen[1][-1]["content"])["calendar"]
    assert "USD Core CPI → XAUUSD" in cal and "pause 30 min before" in cal


def test_the_prompt_names_the_ai_scanners_pairs_not_only_the_strategies(world):
    """1 Nov 2026: asked which pairs are enabled, the assistant named only the rule strategies' pairs, though the AI
    scanner reads every watchlist pair (no crypto since FR-42)."""
    prompt = world["make"]().system_prompt()
    assert "every watchlist pair (XAUUSD, EURUSD, GBPUSD, USDJPY)" in prompt
    assert "only on USDJPY, XAUUSD" in prompt and "name both the rule strategies' pairs" in prompt


def test_the_prompt_follows_the_administrators_ai_limits(world):
    """FR-41: the pairs and grades the AI trades by itself are the administrator's, as the bot publishes them."""
    bus = world["bus"]
    bus.write_state({**bus.read_state(), "ai_limits": {"auto_symbols": ["GBPUSD", "XAUUSD"],
                                                       "auto_grades": ["strong", "moderate", "weak"]}})
    prompt = world["make"]().system_prompt()
    assert "trades its strong and moderate and weak ideas by itself only on GBPUSD, XAUUSD" in prompt
    assert "entry plan" in prompt and '"ai_entries"' in prompt
