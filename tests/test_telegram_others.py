"""FR-56: the administrator hears about the other bots (the signal engine and each client's executor) when they stop
or come back and when they report an error or fall back to Off; and what the conversation costs is counted, shown,
and can be capped."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from bot import bus as bus_mod
from bot.assistant import AssistantReply
from bot.bus import EventType
from db.repo import Repo
from tests.telegram_fakes import ADMIN_CHAT, context, message, run, service


@pytest.fixture
def world():
    repo = Repo("sqlite://")
    repo.create_all()
    repo.ensure_account(1)
    uid = repo.add_user("ann@example.com", status="active", password_hash="x")
    ann = repo.add_account("Ann demo", user_id=uid, status="active")
    repo.add_account("Bob pending", user_id=uid, status="pending")
    svc = service(repo=repo)
    return svc, ann


def test_a_clients_bot_that_stops_and_returns_is_reported_once_each(world, monkeypatch):
    svc, ann = world
    run(svc.watch_others_once(svc.app))
    assert svc.tg.sent == []  # never seen (the signal engine and Ann's bot have not run): nothing to report
    svc.bus.for_account(ann).beat(mode="watch")
    run(svc.watch_others_once(svc.app))
    assert svc.tg.sent == []  # running: nothing to say
    real = bus_mod.time.time
    monkeypatch.setattr(time, "time", lambda: real() + 120)  # two minutes without a heartbeat
    run(svc.watch_others_once(svc.app))
    run(svc.watch_others_once(svc.app))
    assert len(svc.tg.sent) == 1
    assert svc.tg.sent[0]["text"].startswith(f"🚨 Account #{ann} Ann demo: its bot stopped answering 120 s ago")
    assert svc.tg.sent[0]["chat_id"] == ADMIN_CHAT
    monkeypatch.setattr(time, "time", real)
    svc.bus.for_account(ann).beat(mode="off")
    run(svc.watch_others_once(svc.app))
    assert svc.tg.sent[-1]["text"] == f"💚 Account #{ann} Ann demo: its bot is back (mode OFF)."
    assert len(svc.tg.sent) == 2


def test_the_signal_engine_is_watched_and_pending_accounts_are_not(world):
    svc, ann = world
    names = [name for _, name, _ in svc.other_bots()]
    assert names == ["Signal engine", f"Account #{ann} Ann demo"]  # not the administrator's own, not the pending one


def test_the_administrator_gets_a_copy_of_other_bots_errors_and_fall_backs(world):
    svc, ann = world
    b = svc.bus.for_account(ann)
    assert run(svc.relay_admin_copies_once(svc.app)) == 0  # the cursors start at the end
    b.publish_event(EventType.ERROR, {"component": "orders", "message": "open EURUSD failed: NO_MONEY"})
    b.publish_event(EventType.LIMIT_BREACH, {"reason": "daily loss 3.1% >= limit 3%", "mode": "off"})
    b.publish_event(EventType.TRADE_OPENED, {"symbol": "EURUSD"})  # the client's own news: not copied
    svc.bus.central().publish_event(EventType.ERROR, {"component": "mt5", "message": "bridge down"})
    assert run(svc.relay_admin_copies_once(svc.app)) == 3
    texts = svc.tg.texts(ADMIN_CHAT)
    assert f"[Account #{ann} Ann demo] ⚠️ orders: open EURUSD failed: NO_MONEY" in texts
    assert f"[Account #{ann} Ann demo] 🛑 Fell back to OFF: daily loss 3.1% >= limit 3%" in texts
    assert "[Signal engine] ⚠️ mt5: bridge down" in texts
    assert run(svc.relay_admin_copies_once(svc.app)) == 0  # each once
    # the client's own chat reads the same stream with its own cursor: the copy took nothing from it
    assert [e["type"] for _, e in b.read_events("telegram")] == []  # (its cursor starts at the end too)


# ------------------------------------------------------------------ what the conversation costs


class Chatty:
    def __init__(self):
        self.asked = 0

    async def reply(self, chat_id, text, actor):
        self.asked += 1
        return AssistantReply("ok")

    def pending_for(self, chat_id):
        return None

    def drop_pending(self, chat_id):
        return None

    def _note(self, chat_id, text):
        return None


def _ask(svc, text="how did today go?"):
    u = message(text)
    run(svc.on_text(u, context(svc.tg)))
    return u.effective_message.last


def test_every_model_answer_is_counted_for_the_day():
    svc = service()
    day = f"{datetime.now(UTC):%Y%m%d}"
    assert svc.bus.usage(day) == {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0}
    svc.note_usage({"prompt_tokens": 1200, "completion_tokens": 300, "cost": 0.012})
    svc.note_usage({"prompt_tokens": 800, "completion_tokens": 200})  # a provider that gives no cost
    assert svc.bus.usage(day) == {"calls": 2, "prompt_tokens": 2000, "completion_tokens": 500,
                                  "cost": pytest.approx(0.012)}


def test_the_model_client_reports_its_usage_and_keeps_only_the_last_answers():
    import httpx

    from bot.assistant import OpenRouterChat

    def answer(request):
        return httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": "hi"}}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.001}})

    llm = OpenRouterChat("key", ["m"], transport=httpx.MockTransport(answer))
    seen = []
    llm.on_usage = seen.append
    llm.usage = [{} for _ in range(250)]
    run(llm.complete([{"role": "user", "content": "x"}], []))
    assert seen == [{"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.001}] and len(llm.usage) == 200
    llm.on_usage = lambda u: 1 / 0  # counting must never cost an answer
    msg, _ = run(llm.complete([{"role": "user", "content": "x"}], []))
    assert msg == {"content": "hi"}


def test_no_cap_by_default_and_a_cap_stops_the_conversation_but_not_the_commands():
    svc = service()
    svc.assistant = Chatty()
    svc.note_usage({"cost": 5.0})
    assert _ask(svc) == "ok"  # ASSISTANT_DAILY_USD_CAP is 0: counted, never refused
    capped = service(assistant_daily_usd_cap=2.0)
    capped.assistant = Chatty()
    assert _ask(capped) == "ok"
    capped.note_usage({"cost": 2.5})
    answer = _ask(capped)
    assert "budget for today is used up ($2.50 of $2.00)" in answer and capped.assistant.asked == 1
    u = message("/watch")  # commands never depend on the budget
    run(capped.on_command(u, context(capped.tg)))
    assert u.effective_message.last == "✅ done: set_mode"


def test_a_chat_is_answered_a_limited_number_of_times_a_minute():
    svc = service(assistant_max_per_minute=3)
    svc.assistant = Chatty()
    answers = [_ask(svc, f"question {i}") for i in range(5)]
    assert answers[:3] == ["ok", "ok", "ok"] and all("Too many messages" in a for a in answers[3:])
    assert svc.assistant.asked == 3


def test_the_daily_summary_says_what_the_conversation_cost():
    repo = Repo("sqlite://")
    repo.create_all()
    repo.ensure_account(1)
    svc = service(repo=repo)
    at = datetime(2026, 11, 10, 21, 30, tzinfo=UTC)

    async def no_report(*a, **k):
        return None

    svc.send_report = no_report
    run(svc.send_daily_summary(svc.app, at))
    assert "Assistant today" not in svc.tg.sent[-1]["text"]  # nothing asked: nothing to say
    svc.bus.add_usage("20261110", 12_000, 3_000, 0.42)
    svc._recent.clear()
    run(svc.send_daily_summary(svc.app, at))
    assert svc.tg.sent[-1]["text"].endswith("Assistant today: 1 model answers, 15,000 tokens, $0.42")
