"""FR-54: buttons and delivery. A tap is answered before the work, its result is never lost, a resolved trade idea
loses its Yes/No buttons wherever it was answered, and an alert that could not be sent is tried again."""

from __future__ import annotations

import asyncio

import pytest
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut

from bot import commands
from bot.alerts import FAILED
from bot.bus import EventType
from bot.telegram_text import EVENT_CONSUMER, MAX_SEND_TRIES, RetryLater, format_event, passing_failure
from tests import test_engine
from tests.telegram_fakes import ADMIN_CHAT, context, message, run, service, tap, types

env = test_engine.env  # the engine test environment (fixture)


def press(svc, data, **kw):
    u = tap(data, **kw)
    run(svc.on_button(u, context(svc.tg)))
    return u.callback_query


def test_the_tap_is_answered_before_the_bot_is_asked():
    svc = service()
    order = []
    real = svc.bus.send_command

    def send_command(cmd, timeout=5.0):
        order.append("command")
        return real(cmd, timeout)

    svc.bus.send_command = send_command
    u = tap("ap:sig1")
    q = u.callback_query
    real_answer = q.answer

    async def answer(text=None, show_alert=False):
        order.append("answer")
        await real_answer(text, show_alert)

    q.answer = answer
    run(svc.on_button(u, context(svc.tg)))
    assert order == ["answer", "command"]  # the spinner stops at once, however long the bot takes
    assert q.answers == [("Working...", False)]


def test_a_tap_telegram_no_longer_accepts_still_shows_its_result():
    svc = service()
    q = press(svc, "ap:sig1", answer_fails=True)  # "query is too old": used to hide the result
    assert types(svc) == ["approve"] and q.result.endswith("✅ done: approve")


def test_a_result_that_cannot_be_written_into_the_message_is_sent_instead():
    svc = service()
    q = press(svc, "ap:sig1", edit_fails=True)
    assert q.edits == [] and svc.tg.sent[-1]["text"] == "✅ done: approve"
    assert svc.tg.sent[-1]["chat_id"] == ADMIN_CHAT


def test_a_photo_messages_caption_gets_the_result():
    svc = service()
    q = press(svc, "ap:sig1", caption="🟡 TRADE IDEA with chart")
    assert q.result == "🟡 TRADE IDEA with chart\n\n✅ done: approve"


def test_an_unknown_button_changes_nothing():
    svc = service()
    q = press(svc, "zz:whatever")
    assert q.edits == [] and svc.sent_commands == []


def test_a_fault_while_handling_a_tap_is_said_not_swallowed():
    svc = service()

    def boom(cmd, timeout=5.0):
        raise RuntimeError("redis went away")

    svc.bus.send_command = boom
    q = press(svc, "ap:sig1")
    assert q.result.endswith(FAILED)


def test_the_error_handler_answers_instead_of_silence():
    svc = service()
    u = message("/status")
    ctx = context(svc.tg)
    ctx.error = KeyError("mode")
    run(svc.on_error(u, ctx))
    assert u.effective_message.last == FAILED
    run(svc.on_error(None, ctx))  # an error with no message to answer: logged only


# ------------------------------------------------------------------ a resolved trade idea


REQUEST = {"signal_id": "s1", "side": "buy", "volume": 0.1, "symbol": "EURUSD", "entry": 1.1, "sl": 1.09,
           "tp": 1.12, "expires_in": 300, "strategy": "order_block"}


def test_the_idea_loses_its_buttons_when_it_is_answered_elsewhere_or_expires():
    svc = service()
    assert run(svc.relay_once(svc.app)) == 0  # the cursor starts at the end
    svc.bus.publish_event(EventType.APPROVAL_REQUEST, REQUEST)
    assert run(svc.relay_once(svc.app)) == 1
    idea = svc.tg.sent[-1]
    assert idea["buttons"] == [("✅ Yes, trade", "ap:s1"), ("❌ No", "rj:s1")]
    # answered on the dashboard: the bot says so, and Telegram takes the buttons off the idea's own message
    svc.bus.publish_event(EventType.APPROVAL_RESOLVED, {"signal_id": "s1", "result": "rejected", "by": "owner",
                                                        "symbol": "EURUSD", "side": "buy"})
    run(svc.relay_once(svc.app))
    assert svc.tg.edits == [{"chat_id": ADMIN_CHAT, "message_id": idea["message_id"], "buttons": None}]
    assert svc.tg.sent[-1]["text"] == "Trade idea BUY EURUSD: No by Administrator. Nothing was sent."


def test_the_follow_up_names_the_trade_not_an_internal_id():
    def text(**d):
        return format_event({"type": "approval_resolved", "data": {"signal_id": "9f3a1c", **d}})[0]

    assert text(result="expired", symbol="XAUUSD", side="sell") == \
        "⌛ Trade idea SELL XAUUSD expired: nobody answered in time. Nothing was sent."
    assert text(result="sent", symbol="XAUUSD", side="sell", by="telegram:arnold") == \
        "Trade idea SELL XAUUSD: Yes by telegram:arnold, order sent."
    assert "the order failed" in text(result="failed", symbol="XAUUSD", side="sell")
    assert "9f3a1c" not in text(result="expired", symbol="XAUUSD", side="sell")
    assert text(result="expired") == "⌛ Trade idea #9f3a1c expired: nobody answered in time. Nothing was sent."


def test_the_engine_names_the_trade_in_its_resolved_events(env):
    from tests.test_engine import cmd

    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    cursor = env.bus.events_cursor("test")
    env.engine.handle_command(cmd("reject", signal_id=pending["signal_id"]))
    resolved = [e["data"] for _, e in env.bus.read_events("test") if e["type"] == "approval_resolved"]
    assert cursor and resolved == [{"signal_id": pending["signal_id"], "result": "rejected", "by": "owner",
                                    "symbol": "EURUSD", "side": "buy", "strategy": "quiet_range"}]


# ------------------------------------------------------------------ an alert that could not be sent


def test_which_send_failures_pass_by_themselves():
    assert passing_failure(TimedOut()) == 5.0 and passing_failure(NetworkError("reset")) == 5.0
    assert passing_failure(RetryAfter(7)) == 8.0
    assert passing_failure(BadRequest("chat not found")) is None  # repeating cannot help
    assert passing_failure(RuntimeError("bug")) is None


def test_an_event_that_could_not_be_sent_stays_unread_and_is_tried_again():
    svc = service()
    run(svc.relay_once(svc.app))
    svc.bus.publish_event(EventType.TRADE_CLOSED, {"symbol": "EURUSD", "side": "buy", "close_reason": "tp",
                                                   "close_price": 1.12, "profit": 20.0, "r_multiple": 2.0})
    before = svc.bus.events_cursor(EVENT_CONSUMER)
    svc.tg.fail = [NetworkError("connection reset")]
    assert run(svc.relay_once(svc.app)) == 0 and svc.tg.sent == []
    assert svc.bus.events_cursor(EVENT_CONSUMER) == before  # not marked as read
    assert run(svc.relay_once(svc.app)) == 1  # the network is back: the same alert goes out (not "a repeat")
    assert "CLOSED EURUSD" in svc.tg.sent[-1]["text"]
    assert svc.bus.events_cursor(EVENT_CONSUMER) != before


def test_an_event_is_dropped_after_a_few_tries_and_a_bad_request_at_once():
    svc = service()
    run(svc.relay_once(svc.app))
    svc.bus.publish_event(EventType.ERROR, {"component": "orders", "message": "first"})
    svc.bus.publish_event(EventType.ERROR, {"component": "orders", "message": "second"})
    svc.tg.fail = [TimedOut() for _ in range(MAX_SEND_TRIES)]
    rounds = 0
    while svc.tg.fail:
        run(svc.relay_once(svc.app))
        rounds += 1
    assert rounds == MAX_SEND_TRIES  # the last failed try gives up on the first event and moves on
    assert svc.tg.texts()[-1].endswith("second")
    svc.bus.publish_event(EventType.ERROR, {"component": "orders", "message": "third"})
    svc.tg.fail = [BadRequest("message is too long")]
    assert run(svc.relay_once(svc.app)) == 1  # not retried: it would fail the same way


def test_send_raises_retry_later_only_when_asked_and_only_for_passing_failures():
    svc = service()
    svc.tg.fail = [TimedOut()]
    assert run(svc.send(svc.app, "hello")) is None  # not strict: logged, nothing raised
    svc.tg.fail = [TimedOut()]
    with pytest.raises(RetryLater):
        run(svc.send(svc.app, "hello", strict=True))
    msg = run(svc.send(svc.app, "hello", strict=True))  # the failed tries were not remembered as "sent"
    assert msg is not None and svc.tg.texts() == ["hello"]
    assert run(svc.send(svc.app, "hello")) is None and svc.tg.texts() == ["hello"]  # now it IS a repeat


def test_slow_work_started_on_the_side_is_kept_and_its_failure_logged():
    svc = service()

    async def main():
        async def boom():
            raise RuntimeError("report failed")

        task = svc.spawn(boom(), "report")
        assert task in svc._follow_ups
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert task.done() and task not in svc._follow_ups

    run(main())


def test_a_confirm_question_shows_two_buttons_side_by_side_and_more_one_per_row():
    from bot.telegram_text import keyboard

    assert keyboard(None) is None
    two = keyboard([(f"✅ {commands.CONFIRM}", "ok:1:t"), (f"❌ {commands.CANCEL}", "no:1:t")])
    assert [len(row) for row in two.inline_keyboard] == [2]
    three = keyboard([("a", "1"), ("b", "2"), ("c", "3")])
    assert [len(row) for row in three.inline_keyboard] == [1, 1, 1]
