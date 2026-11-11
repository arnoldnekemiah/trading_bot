"""FR-54: the confirm rule in the administrator's Telegram chat. What adds risk or closes trades waits for a
Confirm button that expires, works once and only for the person who asked; what reduces risk is sent at once."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bot import bus as bus_mod
from bot import commands
from tests.telegram_fakes import ADMIN, ADMIN_CHAT, context, message, run, service, set_bot, tap, types


def ask(svc, text, user=ADMIN, chat_id=ADMIN_CHAT, chat_type="private"):
    """Send a command; returns the reply text and its buttons."""
    u = message(text, chat_id, user, chat_type)
    run(svc.on_command(u, context(svc.tg)))
    return u.effective_message.last, u.effective_message.last_buttons


def press(svc, data, user=ADMIN, chat_id=ADMIN_CHAT, **kw):
    u = tap(data, chat_id, user, **kw)
    run(svc.on_button(u, context(svc.tg)))
    return u.callback_query


def confirm_data(buttons) -> tuple[str, str]:
    (yes, ok), (no, cancel) = buttons
    assert yes == f"✅ {commands.CONFIRM}" and no == f"❌ {commands.CANCEL}"
    return ok, cancel


@pytest.mark.parametrize(("text", "kind"), [
    ("/off", "set_mode"), ("/watch", "set_mode"), ("/approve", "set_mode"), ("/stop", "stop"), ("/plan", "plan"),
])
def test_what_reduces_risk_is_sent_at_once(text, kind):
    svc = service(mode="auto")
    answer, buttons = ask(svc, text)
    assert types(svc) == [kind] and buttons is None and answer == f"✅ done: {kind}"


@pytest.mark.parametrize(("text", "kind", "question"), [
    ("/auto", "set_mode", "Switch to AUTO? The bot will then place orders by itself, without asking."),
    ("/closeall", "close_all", "Close all 2 bot trades now at market? The mode stays APPROVE."),
    ("/stop close", "stop", "Stop trading (mode OFF) and close all 2 bot trades now at market?"),
    ("/trade EURUSD buy", "manual_trade", "Place a test trade now? BUY EURUSD at market, an automatic stop, 1R "
                                          "target, closes after 30 min. In Approve the bot then asks Yes or No."),
])
def test_what_adds_risk_or_closes_trades_waits_for_confirm(text, kind, question):
    svc = service(mode="approve")
    answer, buttons = ask(svc, text)
    assert answer.startswith(f"👉 {question}") and svc.sent_commands == []  # asked, nothing sent
    ok, _ = confirm_data(buttons)
    q = press(svc, ok)
    assert types(svc) == [kind] and svc.sent_commands[0].actor == "telegram:arnold"
    assert q.result.endswith(f"✅ done: {kind}") and q.edits[-1][1] is None  # the result replaces the buttons
    q = press(svc, ok)  # a second tap
    assert types(svc) == [kind] and q.result.endswith(commands.EXPIRED)


def test_stop_close_really_closes_and_plain_stop_does_not():
    svc = service(mode="auto")
    _, buttons = ask(svc, "/stop close")
    press(svc, confirm_data(buttons)[0])
    assert svc.sent_commands[0].args["close_positions"] is True
    ask(svc, "/stop")
    assert svc.sent_commands[1].args["close_positions"] is False


def test_auto_while_already_in_auto_needs_no_confirm():
    svc = service(mode="auto")
    answer, buttons = ask(svc, "/auto")
    assert buttons is None and types(svc) == ["set_mode"]


def test_cancel_changes_nothing_and_uses_the_button_up():
    svc = service()
    _, buttons = ask(svc, "/auto")
    ok, cancel = confirm_data(buttons)
    q = press(svc, cancel)
    assert q.result.endswith(commands.CANCELLED) and svc.sent_commands == []
    assert press(svc, ok).result.endswith(commands.EXPIRED) and svc.sent_commands == []


def test_a_confirm_button_expires(monkeypatch):
    svc = service()
    _, buttons = ask(svc, "/closeall")
    ok, _ = confirm_data(buttons)
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + commands.CONFIRM_TTL_S + 1)
    assert press(svc, ok).result.endswith(commands.EXPIRED) and svc.sent_commands == []


def test_a_trade_confirm_expires_sooner(monkeypatch):
    svc = service(mode="auto")
    answer, buttons = ask(svc, "/trade EURUSD sell 300")
    assert "a 300-point stop" in answer and "work for 2 min" in answer
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + commands.CONFIRM_TRADE_TTL_S + 1)
    assert press(svc, confirm_data(buttons)[0]).result.endswith(commands.EXPIRED) and svc.sent_commands == []


def test_only_the_person_who_asked_can_confirm_in_a_group():
    group = -100777
    one, two = SimpleNamespace(id=11, username="arnold"), SimpleNamespace(id=22, username="helper")
    svc = service(chat_id=group, admin_ids="11,22")
    _, buttons = ask(svc, "/auto", one, group, "group")
    ok, _ = confirm_data(buttons)
    q = press(svc, ok, two, group)  # another administrator: told so, and the button stays for the one who asked
    assert q.answers == [(commands.NOT_REQUESTER, True)] and q.edits == [] and svc.sent_commands == []
    q = press(svc, ok, one, group)
    assert types(svc) == ["set_mode"] and svc.sent_commands[0].actor == "telegram:arnold"


def test_with_the_bot_offline_a_risky_command_is_not_even_asked():
    svc = service(online=False)
    answer, buttons = ask(svc, "/auto")
    assert "offline" in answer and buttons is None and svc.sent_commands == []


def test_the_bots_refusal_is_shown_as_not_done():
    svc = service()
    svc.answers["set_mode"] = (False, "risk settings not set by the administrator: EURUSD max spread")
    _, buttons = ask(svc, "/auto")
    q = press(svc, confirm_data(buttons)[0])
    assert q.result.endswith("❌ risk settings not set by the administrator: EURUSD max spread")


# ------------------------------------------------------------------ Resume, Take, and the buttons used before


def test_resume_auto_asks_and_resume_watch_does_not():
    import time

    svc = service(mode="off")
    at = int(time.time())
    q = press(svc, f"rs:watch:{at}")
    assert types(svc) == ["set_mode"] and svc.sent_commands[0].args["mode"] == "watch"
    q = press(svc, f"rs:auto:{at}")
    assert types(svc) == ["set_mode"]  # Auto: a question first
    assert "Switch to AUTO?" in q.result
    press(svc, confirm_data(q.edits[-1][1])[0])
    assert [c.args["mode"] for c in svc.sent_commands] == ["watch", "auto"]
    q = press(svc, f"rs:auto:{at - 13 * 3600}")  # an old resume button never resumes
    assert "expired" in q.result and len(svc.sent_commands) == 2


ANALYSIS = {"symbol": "XAUUSD", "bias": "up", "strategies": [
    {"strategy": "order_block", "enabled": True, "signal": {"side": "sell", "entry": 2650.0, "sl": 2655.0,
                                                           "tp": 2640.0, "tradable": True, "expires_in": 300,
                                                           "setup_id": "9f3a1c0b7d2e"}},
    {"strategy": "session_breakout", "enabled": True, "decision": "no breakout"}]}


def _analysis(svc, monkeypatch, data=ANALYSIS):
    import bot.alerts as alerts

    async def analyze(symbol, timeout=30.0):
        return data

    async def no_chart(a):
        return None

    svc.analyze, svc.analysis_png = analyze, no_chart
    monkeypatch.setattr(alerts, "format_analysis", lambda a: f"{a['symbol']} analysed")
    run(svc.send_analysis(svc.app, "XAUUSD", user_id=ADMIN.id))
    return svc.tg.sent[-1]


def test_take_asks_for_confirm_and_sends_one_order_command(monkeypatch):
    svc = service(mode="auto")
    sent = _analysis(svc, monkeypatch)
    ((label, data),) = sent["buttons"]
    assert label == "✅ Take order block SELL XAUUSD" and data.startswith("tk:")
    q = press(svc, data)
    assert svc.sent_commands == [] and "Take order block SELL XAUUSD?" in q.result  # a question, not an order
    assert "only if the rules still signal" in q.result
    ok, _ = confirm_data(q.edits[-1][1])
    press(svc, ok)
    press(svc, ok)  # a double tap
    assert types(svc) == ["execute_setup"]
    assert svc.sent_commands[0].args == {"setup_id": "9f3a1c0b7d2e", "symbol": "XAUUSD",
                                         "strategy": "order_block", "side": "sell"}  # FR-55: the setup's own id
    assert "expired" in press(svc, data).result  # the Take button itself works once
    assert types(svc) == ["execute_setup"]


def test_take_is_not_offered_when_another_bot_read_the_market(monkeypatch):
    """The administrator's own bot is stopped and the signal engine answers: its setups cannot be taken here."""
    import bot.alerts as alerts
    from bot.bus import Ack

    svc = service(online=False)
    central = svc.bus.central()
    central.beat(mode="watch")
    data = {"symbol": "XAUUSD", "bias": "up", "strategies": [
        {"strategy": "order_block", "enabled": True, "signal": {"side": "sell", "entry": 2650.0, "sl": 2655.0,
                                                               "tp": 2640.0, "tradable": True,
                                                               "setup_id": "aaaabbbbcccc", "expires_in": 300}}]}
    monkeypatch.setattr(alerts.Bus, "send_command", lambda self, cmd, timeout=5.0: Ack(cmd.id, True, "ok", data))
    monkeypatch.setattr(alerts, "format_analysis", lambda a: f"{a['symbol']} analysed")

    async def no_chart(a):
        return None

    svc.analysis_png = no_chart
    run(svc.send_analysis(svc.app, "XAUUSD", user_id=ADMIN.id))
    sent = svc.tg.sent[-1]
    assert sent["buttons"] is None
    assert "Take is not offered: your own bot is not running (another bot read the market)." in sent["text"]


def test_no_take_button_without_a_setup(monkeypatch):
    svc = service(mode="auto")
    quiet = {**ANALYSIS, "strategies": [{"strategy": "order_block", "enabled": True, "decision": "no zone"}]}
    assert _analysis(svc, monkeypatch, quiet)["buttons"] is None


@pytest.mark.parametrize("data", ["ts:XAUUSD:order_block", "sc:scalp_reversion:XAUUSD:1", "sx:0", "cm:auto:2"])
def test_buttons_from_before_the_change_are_never_carried_out(data):
    svc = service(mode="auto")
    q = press(svc, data)
    assert q.result.endswith(commands.OLD_BUTTON) and svc.sent_commands == []


def test_a_yes_and_a_no_on_a_trade_idea_still_go_straight_through():
    svc = service()
    q = press(svc, "ap:abc123", text="🟡 TRADE IDEA")
    assert types(svc) == ["approve"] and svc.sent_commands[0].args == {"signal_id": "abc123"}
    assert q.result == "🟡 TRADE IDEA\n\n✅ done: approve"
    press(svc, "rj:abc124")
    assert types(svc) == ["approve", "reject"]


def test_a_timeout_only_promises_a_late_answer_when_one_is_coming():
    svc = service()
    svc.answers["set_mode"] = None  # the bot does not answer in time
    answer, _ = ask(svc, "/watch")
    assert "I will tell you here within 30 seconds" in answer
    svc.app = None  # nothing to send a late answer with
    answer, _ = ask(svc, "/watch")
    assert "Check the status before repeating it" in answer and "I will tell you" not in answer


def test_a_late_answer_reaches_the_chat_that_asked_from_the_right_account():
    from bot.bus import Ack, Command, CommandType

    svc = service()
    set_bot(svc, account_id=2)
    cmd = Command(CommandType.SET_MODE, {"mode": "watch"})
    svc.bus.for_account(2).ack(Ack(cmd.id, True, "mode watch"))  # the client's bot answered late, on ITS bus
    run(svc.late_answer(svc.app, cmd, wait_s=0, bus=svc.bus.for_account(2), chat_id=4242))
    assert svc.tg.sent[-1]["chat_id"] == 4242
    assert svc.tg.sent[-1]["text"] == 'Late answer for "Switch to WATCH": ✅ mode watch'
