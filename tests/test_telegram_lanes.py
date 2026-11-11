"""FR-54: one lane per chat, slow work on the side. A /stop never waits behind an assistant answer, a report or
another chat, and two commands from the same chat never overtake each other. Also the scheduled jobs' fixes and the
administrator's-own-data rule of the Telegram service."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import bot.alerts as alerts
from bot.assistant import AssistantReply, PendingAction
from bot.telegram_lanes import ChatLanes
from db.repo import Repo
from tests.telegram_fakes import ADMIN_CHAT, context, message, run, service, types


def _upd(chat_id):
    return SimpleNamespace(effective_chat=SimpleNamespace(id=chat_id))


def test_updates_of_one_chat_keep_their_order_and_other_chats_do_not_wait():
    async def main():
        lanes = ChatLanes()
        done, gate = [], asyncio.Event()

        async def slow(name):
            await gate.wait()
            done.append(name)

        async def quick(name):
            done.append(name)

        a1 = asyncio.create_task(lanes.process_update(_upd(1), slow("chat1: confirm auto")))
        await asyncio.sleep(0)
        a2 = asyncio.create_task(lanes.process_update(_upd(1), quick("chat1: stop")))
        b1 = asyncio.create_task(lanes.process_update(_upd(2), quick("chat2: status")))
        for _ in range(5):
            await asyncio.sleep(0)
        assert done == ["chat2: status"]  # another chat is not held up; chat 1's stop waits its turn
        gate.set()
        await asyncio.gather(a1, a2, b1)
        assert done == ["chat2: status", "chat1: confirm auto", "chat1: stop"]  # never stop before the confirm
        await lanes.process_update(SimpleNamespace(), quick("no chat"))  # an update without a chat just runs
        assert done[-1] == "no chat"

    run(main())


class SlowAssistant:
    """An assistant whose answer waits until the test lets it through."""

    def __init__(self, pending=False):
        self.gate = asyncio.Event()
        self.pending_dropped = 0
        self.pending = pending

    async def reply(self, chat_id, text, actor):
        await self.gate.wait()
        action = PendingAction("p1", chat_id, "set_mode", {"mode": "auto"}, "Switch the bot to AUTO") \
            if self.pending else None
        return AssistantReply("Here is the answer.", action)

    def drop_pending(self, chat_id):
        self.pending_dropped += 1

    def pending_for(self, chat_id):
        return None

    def _note(self, chat_id, text):
        return None


def test_stop_runs_while_the_assistant_is_still_answering():
    """The assistant handler is registered non-blocking, so the chat's lane is free: /stop goes out at once."""
    svc = service(mode="auto")

    async def main():
        svc.assistant = SlowAssistant()
        talk = message("how did the week go?")
        answering = asyncio.create_task(svc.on_text(talk, context(svc.tg)))
        await asyncio.sleep(0.01)
        stop = message("/stop")
        await svc.on_command(stop, context(svc.tg))  # not waiting for the answer
        assert types(svc) == ["stop"] and not answering.done()
        again = message("and today?")
        await svc.on_text(again, context(svc.tg))  # one answer at a time: said, not queued silently
        assert again.effective_message.last.startswith("Still answering your last message.")
        svc.assistant.gate.set()
        await answering
        assert talk.effective_message.last == "Here is the answer."
        after = message("thanks")
        task = asyncio.create_task(svc.on_text(after, context(svc.tg)))  # free again
        await task
        assert after.effective_message.last == "Here is the answer."

    run(main())
    blocking = {h.callback.__name__: h.block for h in svc.handlers()}
    assert blocking["on_text"] is False and bool(blocking["on_command"])  # commands keep their order


def test_an_answer_that_takes_too_long_is_stopped_and_leaves_no_proposal(monkeypatch):
    svc = service()
    monkeypatch.setattr(alerts, "ASSISTANT_DEADLINE_S", 0.01)

    async def main():
        svc.assistant = SlowAssistant(pending=True)  # never lets the answer through
        talk = message("switch to auto")
        await svc.on_text(talk, context(svc.tg))
        assert "took too long" in talk.effective_message.last and "Nothing was changed" in talk.effective_message.last
        assert svc.assistant.pending_dropped == 1 and talk.effective_message.last_buttons is None
        assert ADMIN_CHAT not in svc._assistant_busy  # the chat can ask again

    run(main())


def test_a_proposal_comes_with_confirm_and_cancel():
    svc = service()

    async def main():
        svc.assistant = SlowAssistant(pending=True)
        svc.assistant.gate.set()
        talk = message("switch to auto")
        await svc.on_text(talk, context(svc.tg))
        assert talk.effective_message.last.endswith("👉 Switch the bot to AUTO?")
        assert talk.effective_message.last_buttons == [("✅ Confirm", "cf:p1"), ("❌ Cancel", "cx:p1")]

    run(main())


def test_reports_briefings_and_analyses_are_built_on_the_side():
    svc = service()
    started = []

    async def never(*a, **kw):
        started.append(a[1:] or "briefing")
        await asyncio.Event().wait()

    svc.send_report = svc.send_briefing = svc.send_analysis = never

    async def main():
        for text in ("/report 30", "/briefing", "/analyze xauusd"):
            u = message(text)
            await asyncio.wait_for(svc.on_command(u, context(svc.tg)), 1.0)  # returns at once
            assert u.effective_message.replies
        await asyncio.sleep(0)
        assert len(started) == 3 and len(svc._follow_ups) == 3
        u = message("/analyze")
        await svc.on_command(u, context(svc.tg))
        assert u.effective_message.last.startswith("Usage: /analyze SYMBOL")
        for t in list(svc._follow_ups):
            t.cancel()

    run(main())


# ------------------------------------------------------------------ the assistant: nothing half-proposed


def test_a_failed_or_endless_assistant_turn_leaves_no_proposal_to_confirm():
    import fakeredis

    from bot.assistant import Assistant, LLMError
    from bot.bus import Bus

    class Model:
        def __init__(self, fail_after: int | None):
            self.calls, self.fail_after = 0, fail_after

        async def complete(self, messages, tools):
            self.calls += 1
            if self.fail_after is not None and self.calls > self.fail_after:
                raise LLMError("no model answered")
            return {"content": "", "tool_calls": [{"id": f"c{self.calls}", "function": {
                "name": "set_mode", "arguments": '{"mode": "auto"}'}}]}, "model"

    settings = SimpleNamespace(heartbeat_stale_s=30, display_tz="Africa/Kampala", watchlist_symbols=["EURUSD"])
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    a = Assistant(settings, bus, None, Model(fail_after=1))  # proposes, then the model stops answering
    reply = run(a.reply(1, "go auto", "telegram:arnold"))
    assert reply.pending is None and "Nothing was changed" in reply.text and a._pending == {}
    a = Assistant(settings, bus, None, Model(fail_after=None))  # proposes on every step and never answers
    reply = run(a.reply(1, "go auto", "telegram:arnold"))
    assert reply.pending is None and "too many steps" in reply.text and a._pending == {}


def test_the_assistant_cannot_switch_scalping():
    import fakeredis

    from bot.assistant import Assistant, ToolInputError
    from bot.bus import Bus

    repo = Repo("sqlite://")
    repo.create_all()
    a = Assistant(SimpleNamespace(heartbeat_stale_s=30), Bus(fakeredis.FakeRedis(decode_responses=True)), repo, None)
    for name in ("scalp_reversion", "scalp_breakout"):
        with pytest.raises(ToolInputError, match="/scalp"):
            a.propose(1, "set_strategy_symbol", {"strategy": name, "symbol": "XAUUSD", "enabled": True})
    assert a._pending == {}


# ------------------------------------------------------------------ scheduled jobs


def test_a_redis_outage_is_reported_as_that_not_as_a_lost_heartbeat():
    svc = service(mode="auto")
    run(svc.watchdog_once(svc.app))
    assert svc.tg.sent == []  # all well
    real = svc.bus.heartbeat

    def down():
        raise ConnectionError("redis refused")

    svc.bus.heartbeat = down
    run(svc.watchdog_once(svc.app))
    run(svc.watchdog_once(svc.app))
    assert len(svc.tg.sent) == 1 and svc.tg.sent[0]["text"].startswith("🚨 Cannot reach Redis")
    assert "heartbeat lost" not in svc.tg.sent[0]["text"]
    svc.bus.heartbeat = real
    run(svc.watchdog_once(svc.app))
    assert svc.tg.sent[-1]["text"] == "💚 Redis is reachable again." and len(svc.tg.sent) == 2


def test_a_stopped_bot_and_its_return_name_the_real_mode(monkeypatch):
    import bot.telegram_schedule as schedule

    svc = service(mode="watch")
    run(svc.watchdog_once(svc.app))
    real = schedule.time.time
    monkeypatch.setattr(schedule.time, "time", lambda: real() + 120)  # the heartbeat is two minutes old
    run(svc.watchdog_once(svc.app))
    run(svc.watchdog_once(svc.app))
    assert [m["text"][:22] for m in svc.tg.sent] == ["🚨 Bot heartbeat lost ("]
    monkeypatch.setattr(schedule.time, "time", real)
    svc.bus.beat(mode="off")
    run(svc.watchdog_once(svc.app))
    assert svc.tg.sent[-1]["text"] == "💚 Bot heartbeat is back (mode OFF)."


def test_a_mistyped_briefing_time_is_said_once_instead_of_killing_the_job():
    svc = service(briefing_utc="9am")
    run(asyncio.wait_for(svc.briefing(svc.app), 1.0))  # returns: the job ends with a message, not an exception
    assert "BRIEFING_UTC" in svc.tg.sent[-1]["text"] and "not a time" in svc.tg.sent[-1]["text"]
    quiet = service(briefing_utc="")
    run(asyncio.wait_for(quiet.briefing(quiet.app), 1.0))
    assert quiet.tg.sent == []


def test_a_background_job_that_dies_is_reported():
    svc = service()

    async def main():
        async def dies():
            raise ValueError("bad config")

        svc.background(svc.app, dies(), "briefing")
        for _ in range(5):
            await asyncio.sleep(0)
        assert 'Telegram job "briefing" stopped: bad config' in svc.tg.sent[-1]["text"]

    run(main())


# ------------------------------------------------------------------ the administrator's own data only


def _trade(repo, opened, closed, profit, symbol="EURUSD"):
    tid = repo.open_trade(kind="live", signal_id=None, strategy="quiet_range", config_version=1, symbol=symbol,
                          side="buy", magic=260101, position_ticket=None, volume=0.1, open_time=opened,
                          open_price=1.1, requested_price=1.1, sl=1.09, tp=1.12, initial_sl=1.09)
    repo.close_trade(tid, close_time=closed, close_price=1.11, close_reason="tp", profit=profit, commission=0.0,
                     swap=0.0, r_multiple=profit / 10)
    return tid


@pytest.fixture
def repos():
    repo = Repo("sqlite://")
    repo.create_all()
    repo.ensure_account(1)
    uid = repo.add_user("ann@example.com", status="active", password_hash="x")
    client = repo.add_account("Ann", user_id=uid, status="active")
    return repo, client


def test_the_daily_summary_counts_each_closed_trade_once_by_its_close_time(repos, monkeypatch):
    repo, client = repos
    at = datetime(2026, 11, 10, 21, 30, tzinfo=UTC)  # today's summary
    own = repo.for_account(1)
    _trade(own, at - timedelta(hours=30), at - timedelta(hours=3), 20.0)   # opened yesterday, closed today: IN
    _trade(own, at - timedelta(hours=2), at - timedelta(hours=1), -10.0)   # opened and closed today: IN
    _trade(own, at - timedelta(hours=40), at - timedelta(hours=25), 99.0)  # closed before the window: yesterday's
    _trade(own, at - timedelta(hours=1), at + timedelta(hours=1), 77.0)    # closes after 21:30: tomorrow's summary
    _trade(repo.for_account(client), at - timedelta(hours=2), at - timedelta(hours=1), 5000.0)  # a client's trade
    svc = service(repo=repo)
    reports = []

    async def report(app, start, end, title, caption, by="open"):
        reports.append((start, end, by))

    svc.send_report = report
    run(svc.send_daily_summary(svc.app, at))
    text = svc.tg.sent[-1]["text"]
    assert "Live: 2 trades" in text and "net +10.00" in text  # 20 - 10: not the client's 5000, not 99, not 77
    assert reports == [(at - timedelta(days=1), at, "close")]
    run(svc.send_daily_summary(svc.app, at + timedelta(days=1)))  # tomorrow: the late close, once
    assert "Live: 1 trades" in svc.tg.sent[-1]["text"] and "net +77.00" in svc.tg.sent[-1]["text"]


def test_reports_and_the_assistant_read_account_1_only(repos):
    from bot.reporting.live import period_report

    repo, client = repos
    now = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    _trade(repo.for_account(1), now - timedelta(hours=3), now - timedelta(hours=2), 20.0)
    _trade(repo.for_account(client), now - timedelta(hours=3), now - timedelta(hours=2), 5000.0, "GBPUSD")
    svc = service(repo=repo)
    assert svc.own.account_id == 1 and svc.repo.account_id is None
    assert [t.symbol for t in svc.own.trades(kind="live")] == ["EURUSD"]
    assert len(svc.repo.trades(kind="live")) == 2  # the unscoped repo is for users, accounts and configs only
    window = {"closed_start": now - timedelta(days=1), "closed_end": now}
    assert len(svc.own.trades_frame(kind="live", status="closed", **window)) == 1
    pdf = period_report(svc.own, now - timedelta(days=1), now, "Daily report", by="close")
    assert pdf[:4] == b"%PDF"


def test_the_application_is_built_with_chat_lanes_the_handlers_and_an_error_handler():
    svc = service()
    app = svc.build_app("123456:TEST-TOKEN")  # built, never started: no network
    assert isinstance(app.update_processor, ChatLanes)
    assert svc.on_error in app.error_handlers
    assert [h.callback.__name__ for h in app.handlers[0]] == [
        "on_command", "on_unknown", "on_shortcut", "on_text", "on_client_command", "on_client_command",
        "on_button"]


def test_every_command_in_the_help_is_registered_and_whoami_is_listed():
    from bot.telegram_text import HELP, TELEGRAM_COMMANDS

    listed = {line.split()[0].lstrip("/") for line in HELP.splitlines() if line.startswith("/")}
    assert listed <= set(TELEGRAM_COMMANDS) and "whoami" in listed
