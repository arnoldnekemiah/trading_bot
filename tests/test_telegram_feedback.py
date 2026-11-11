"""FR-55: one way to send a command and to say what happened, in the administrator's chat, the clients' chats and
the conversation; typed "yes / no / stop" handled in code; a new message replaces an open proposal; the command
menus; Resume for clients; and no "owner" in anything a client reads."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from telegram import Bot, Update, User

from bot import commands
from bot.assistant import AssistantReply, PendingAction
from bot.bus import Ack, Command, CommandType
from bot.commands import Outcome
from bot.telegram_clients import CLIENT_HELP, CLIENT_MENU, NOT_LINKED, client_buttons
from bot.telegram_text import HELP, OWNER_MENU, TELEGRAM_COMMANDS, format_event, menu_commands, shortcut
from db.repo import Repo
from tests.telegram_fakes import ADMIN_CHAT, context, message, run, service, set_bot, types

# ------------------------------------------------------------------ the one sender


def _cmd(type_=CommandType.SET_MODE, **args) -> Command:
    return Command(type_, args, actor="telegram:arnold", source="telegram")


def test_every_outcome_has_one_wording():
    svc = service()
    done = commands.send(svc.bus, _cmd(mode="watch"), stale_s=30)
    assert done.outcome is Outcome.DONE and done.ok and commands.text(done) == "✅ done: set_mode"
    svc.answers["set_mode"] = (False, "MT5 is not connected")
    refused = commands.send(svc.bus, _cmd(mode="watch"), stale_s=30)
    assert refused.outcome is Outcome.REFUSED and not refused.ok and commands.text(refused) == "❌ MT5 is not connected"
    svc.answers["set_mode"] = None
    waiting = commands.send(svc.bus, _cmd(mode="watch"), stale_s=30)
    assert waiting.outcome is Outcome.TIMEOUT and not waiting.answered
    assert commands.text(waiting) == commands.TIMEOUT
    assert "I will tell you here within 30 seconds" in commands.text(waiting, follow_up=True)
    assert "Still no answer for \"Switch to WATCH\"" in commands.text(commands.late(svc.bus, waiting.command))
    svc.bus.ack(Ack(waiting.command.id, True, "mode watch"))
    late = commands.late(svc.bus, waiting.command)
    assert late.outcome is Outcome.LATE_DONE
    assert commands.text(late) == 'Late answer for "Switch to WATCH": ✅ mode watch'


def test_a_stopped_bot_is_not_sent_to_and_the_text_says_how_long_ago_it_was_seen(monkeypatch):
    from bot import bus as bus_mod

    svc = service()
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + 300)
    off = commands.send(svc.bus, _cmd(mode="watch"), stale_s=30)
    assert off.outcome is Outcome.OFFLINE and svc.sent_commands == []
    assert commands.text(off) == "Not sent: the bot is offline (last seen 5 min ago). Nothing was changed."
    never = commands.send(service(online=False).bus, _cmd(mode="watch"), stale_s=30)
    assert commands.text(never) == "Not sent: the bot is offline (never seen). Nothing was changed."


def test_an_unreachable_redis_is_said_as_that():
    import redis

    svc = service()

    def down():
        raise redis.ConnectionError("refused")

    svc.bus.heartbeat_age = down
    res = commands.send(svc.bus, _cmd(mode="watch"), stale_s=30)
    assert res.outcome is Outcome.UNREACHABLE and commands.text(res) == commands.UNREACHABLE


def test_a_command_that_never_reached_the_bot_or_got_no_answer_is_audited_on_its_accounts_trail():
    repo = Repo("sqlite://")
    repo.create_all()
    repo.ensure_account(1)
    uid = repo.add_user("ann@example.com", status="active", password_hash="x")
    client = repo.add_account("Ann", user_id=uid, status="active")
    svc = service(repo=repo)
    svc.answers["set_mode"] = None
    svc.app = None  # no late answer in this test
    run(svc._command(_cmd(mode="watch")))
    (row,) = svc.own.audit_log(action="tg:set_mode")
    assert row.details["result"] == "timeout" and row.details["args"] == {"mode": "watch"} and row.account_id == 1
    run(svc._command(_cmd(mode="watch"), bus=svc.bus.for_account(client), account_id=client))  # that bot is offline
    (theirs,) = repo.for_account(client).audit_log(action="tg:set_mode")
    assert theirs.details["result"] == "bot offline" and theirs.account_id == client
    svc.answers.clear()
    run(svc._command(_cmd(mode="off")))  # answered: the bot audits what it receives, the sender adds nothing
    assert len(svc.own.audit_log(action="tg:set_mode")) == 1


def test_longer_waits_reach_the_bus_for_commands_that_send_or_close_orders():
    svc = service()
    waits = []
    real = svc.bus.send_command

    def send_command(cmd, timeout=5.0):
        waits.append((cmd.type.value, timeout))
        return real(cmd, timeout)

    svc.bus.send_command = send_command
    for c in (_cmd(mode="off"), _cmd(CommandType.CLOSE_ALL), _cmd(CommandType.APPROVE, signal_id="x"),
              _cmd(CommandType.STOP, close_positions=True)):
        run(svc._command(c))
    assert waits == [("set_mode", 10.0), ("close_all", 30.0), ("approve", 20.0), ("stop", 30.0)]


# ------------------------------------------------------------------ typed yes / no / stop


@pytest.mark.parametrize(("text", "expected"), [
    ("stop", ("stop", "/stop")), ("Stop.", ("stop", "/stop")), ("  OFF ", ("stop", "/off")),
    ("yes", ("yes", "yes")), ("Yes!", ("yes", "yes")), ("ok", ("yes", "ok")), ("go  ahead", ("yes", "go ahead")),
    ("no", ("no", "no")), ("Cancel", ("no", "cancel")),
    ("stop the gold breakout", None), ("yes please switch", None), ("", None), ("/stop", None),
])
def test_which_plain_messages_are_handled_in_code(text, expected):
    assert shortcut(text) == expected


def _bot() -> Bot:
    bot = Bot("123456:TEST-TOKEN")
    bot._bot_user = User(1, "Neke", True, username="NekeBot")
    return bot


def _routed(svc, text: str) -> list[str]:
    body = {"message_id": 5, "date": int(time.time()), "text": text, "chat": {"id": ADMIN_CHAT, "type": "private"},
            "from": {"id": ADMIN_CHAT, "is_bot": False, "first_name": "A"}}
    update = Update.de_json({"update_id": 1, "message": body}, _bot())
    return [h.callback.__name__ for h in svc.handlers() if h.check_update(update)][:1]


def test_one_word_answers_go_to_the_shortcut_handler_and_sentences_to_the_assistant():
    svc = service()
    assert _routed(svc, "stop") == ["on_shortcut"] and _routed(svc, "Yes!") == ["on_shortcut"]
    assert _routed(svc, "no") == ["on_shortcut"] and _routed(svc, "off") == ["on_shortcut"]
    assert _routed(svc, "stop the gold breakout") == ["on_text"]
    assert _routed(svc, "how did today go?") == ["on_text"]
    blocking = {h.callback.__name__: h.block for h in svc.handlers()}
    assert bool(blocking["on_shortcut"])  # in the chat's lane: a typed stop keeps its place among the commands


def test_a_typed_stop_is_carried_out_without_the_assistant():
    svc = service(mode="auto")
    u = message("stop")
    run(svc.on_shortcut(u, context(svc.tg)))
    assert types(svc) == ["stop"] and svc.sent_commands[0].args["close_positions"] is False
    assert u.effective_message.last == "✅ done: stop"
    u = message("Off.", age_s=900)  # stopping is never refused for being late
    run(svc.on_shortcut(u, context(svc.tg)))
    assert types(svc) == ["stop", "set_mode"] and svc.sent_commands[1].args["mode"] == "off"


class Chat:
    """An assistant that proposes switching to WATCH, with the real Assistant's bookkeeping of what is waiting."""

    def __init__(self):
        self.pending: PendingAction | None = None
        self.asked: list[str] = []
        self.confirmed: list[str] = []
        self.notes: list[str] = []

    async def reply(self, chat_id, text, actor):
        self.asked.append(text)
        self.pending = PendingAction(f"p{len(self.asked)}", chat_id, "set_mode", {"mode": "watch"},
                                     "Switch the bot to WATCH")
        return AssistantReply("I can do that.", self.pending)

    def pending_for(self, chat_id):
        return self.pending

    def drop_pending(self, chat_id):
        self.pending = None

    def _note(self, chat_id, text):
        self.notes.append(text)

    async def confirm(self, chat_id, action_id, actor):
        self.confirmed.append(action_id)
        self.pending = None
        return "✅ mode watch"

    def cancel(self, chat_id, action_id):
        self.pending = None
        return "Cancelled: Switch the bot to WATCH."


def test_a_typed_yes_confirms_the_open_proposal_once_and_no_cancels_it():
    svc = service()

    async def main():
        svc.assistant = Chat()
        ask = message("switch to watch")
        await svc.on_text(ask, context(svc.tg))
        proposal_message = svc._proposals[ADMIN_CHAT]
        yes = message("yes")
        await svc.on_shortcut(yes, context(svc.tg))
        assert yes.effective_message.last == "✅ mode watch" and svc.assistant.confirmed == ["p1"]
        assert svc.tg.edits[-1] == {"chat_id": ADMIN_CHAT, "message_id": proposal_message, "buttons": None}
        assert ADMIN_CHAT not in svc._proposals and len(svc.assistant.asked) == 1  # no model call for the "yes"
        ask = message("switch to watch again")
        await svc.on_text(ask, context(svc.tg))
        no = message("No.")
        await svc.on_shortcut(no, context(svc.tg))
        assert no.effective_message.last.startswith("Cancelled") and svc.assistant.confirmed == ["p1"]

    run(main())


def test_a_yes_with_nothing_waiting_is_ordinary_conversation():
    svc = service()

    async def main():
        svc.assistant = Chat()
        yes = message("yes")
        await svc.on_shortcut(yes, context(svc.tg))
        for _ in range(5):
            await asyncio.sleep(0)
        assert svc.assistant.asked == ["yes"] and svc.assistant.confirmed == []  # the assistant answered it

    run(main())


def test_a_new_message_replaces_a_proposal_left_unanswered():
    """The old Confirm button used to stay and could confirm something the conversation had left behind."""
    svc = service()

    async def main():
        svc.assistant = Chat()
        await svc.on_text(message("switch to watch"), context(svc.tg))
        first = svc._proposals[ADMIN_CHAT]
        await svc.on_text(message("actually, how did today go?"), context(svc.tg))
        assert {"chat_id": ADMIN_CHAT, "message_id": first, "buttons": None} in svc.tg.edits  # its buttons are gone
        assert svc.assistant.notes == ["not confirmed: the administrator wrote something else instead"]
        assert svc._proposals[ADMIN_CHAT] != first  # the new answer's own proposal

    run(main())


# ------------------------------------------------------------------ menus, Resume for clients, wording


def test_the_command_menus_are_set_for_the_administrator_and_for_clients():
    svc = service()
    run(svc.set_menus(svc.tg))
    scopes = dict(svc.tg.menus)
    assert [c for c, _ in scopes["BotCommandScopeChat"]] == [c for c, _, _ in OWNER_MENU]
    assert [c for c, _ in scopes["BotCommandScopeAllPrivateChats"]] == [c for c, _, _ in CLIENT_MENU]
    assert all(1 <= len(d) <= 256 for _, d in menu_commands(OWNER_MENU) + menu_commands(CLIENT_MENU))
    assert dict(menu_commands(OWNER_MENU))["trade"].startswith("SYMBOL buy|sell [stop points]: one test trade")


def test_the_help_lists_exactly_the_menu_and_every_listed_command_is_registered():
    listed = [c for c, _, _ in OWNER_MENU]
    assert set(listed) <= set(TELEGRAM_COMMANDS) and "ai" not in listed  # /ai still answers, but is not offered
    for c in listed:
        assert f"/{c}" in HELP
    assert "/trade SYMBOL buy|sell" in HELP and "AI trading is retired" in HELP
    assert "/ai" not in CLIENT_HELP and "AI trading is retired" in CLIENT_HELP
    assert "type yes / no" in HELP


def test_a_client_gets_the_resume_button_the_restart_message_promises():
    restart = ("ℹ️ Bot restarted in Off\nNothing resumes by itself: tap to resume.",
               [("▶️ Resume AUTO", "rs:auto:1000"), ("🤖 AI scanner on", "rs:ai:1000")])
    text, buttons = client_buttons(restart, 7)
    assert buttons == [("▶️ Resume AUTO", "crs:7:auto:1000")]  # their own mode; never the AI scanner's


def test_a_clients_resume_is_instant_for_watch_and_asks_for_auto():
    repo = Repo("sqlite://")
    repo.create_all()
    repo.ensure_account(1)
    uid = repo.add_user("ann@example.com", status="active", password_hash="x", telegram_chat_id=101)
    acct = repo.add_account("Ann", user_id=uid, status="active")
    svc = service(repo=repo)
    ann = SimpleNamespace(id=101, username="ann")
    set_bot(svc, mode="off", account_id=acct)
    at = int(time.time())
    text, buttons = run(svc.client_button(101, f"crs:{acct}:watch:{at}", ann))
    assert text == "✅ done: set_mode" and buttons is None
    text, buttons = run(svc.client_button(101, f"crs:{acct}:auto:{at}", ann))
    assert text.startswith("👉 Switch to AUTO?") and len(svc.sent_commands) == 1  # asks first
    text, _ = run(svc.client_button(101, f"crs:{acct}:auto:{at - 13 * 3600}", ann))
    assert "expired" in text
    text, _ = run(svc.client_button(101, f"crs:{acct + 5}:watch:{at}", ann))
    assert "not yours" in text


def test_nothing_a_client_reads_says_owner():
    from bot.analysis import AI_RETIRED

    events = [{"type": "approval_resolved", "data": {"signal_id": "s", "result": r, "by": "owner", "symbol": "EURUSD",
                                                     "side": "buy"}} for r in ("sent", "rejected", "failed")]
    events += [{"type": "mode_changed", "data": {"from": "off", "to": "watch", "actor": "owner", "source": "dashboard",
                                                 "reason": "x"}},
               {"type": "trade_opened", "data": {"side": "buy", "volume": 0.1, "symbol": "EURUSD", "price": 1.1,
                                                 "sl": 1.09, "tp": 1.12, "ticket": 1, "by": "telegram:owner"}}]
    texts = [format_event(e)[0] for e in events] + [CLIENT_HELP, NOT_LINKED, AI_RETIRED, commands.OFFLINE,
                                                    commands.TIMEOUT, commands.EXPIRED, commands.CANCELLED]
    for t in texts:
        assert "owner" not in t.lower(), t
    assert "Administrator" in texts[0]
