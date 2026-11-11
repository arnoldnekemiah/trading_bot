"""FR-54: who may control the bot from Telegram, and which messages are never acted on (edits, channel posts,
other groups, and commands written while the service was down)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from telegram import Bot, Update, User

from bot import commands
from bot.alerts import MEMBERS_MAY
from bot.telegram_auth import LATE_S, Access, late_text, parse_ids, too_late
from tests.telegram_fakes import ADMIN_CHAT, context, message, run, service, tap, types

GROUP = -100123
OWNER, HELPER, GUEST = (SimpleNamespace(id=i, username=n) for i, n in ((11, "arnold"), (22, "helper"), (33, "guest")))


def test_a_private_chat_needs_no_new_setting():
    a = Access(ADMIN_CHAT)
    assert a.role(ADMIN_CHAT, ADMIN_CHAT) == "admin"
    assert a.role(555, 555) == "other"
    assert a.describe() == ""


def test_an_allow_list_decides_in_any_chat():
    a = Access(GROUP, parse_ids("11, 22"))
    assert a.role(GROUP, 11) == "admin" and a.role(GROUP, 22) == "admin"
    assert a.role(GROUP, 33) == "member" and a.role(GROUP, None) == "member"
    private = Access(ADMIN_CHAT, parse_ids("11"))  # a private chat limited to another id: the list still decides
    assert private.role(ADMIN_CHAT, ADMIN_CHAT) == "member"
    assert parse_ids("") == frozenset() and parse_ids("x, 7;8 ,") == {7, 8}


def test_a_group_without_a_list_follows_its_telegram_admins_and_never_locks_out():
    a = Access(GROUP)
    assert a.role(GROUP, 33) == "admin"  # the admins could not be read yet: as before, nobody is locked out
    assert "could not be read" in a.describe()
    a.group_admins = frozenset({11})
    assert a.role(GROUP, 11) == "admin" and a.role(GROUP, 33) == "member"
    assert "1 Telegram admin" in a.describe()


@pytest.mark.parametrize(("word", "closes", "allowed"), [
    ("status", False, True), ("news", False, True), ("off", False, True), ("watch", False, True),
    ("stop", False, True), ("whoami", False, True), ("help", False, True),
    ("stop", True, False), ("auto", False, False), ("approve", False, False), ("trade", False, False),
    ("closeall", False, False), ("scalp", False, False), ("report", False, False), ("analyze", False, False),
])
def test_a_member_may_read_and_reduce_risk_only(word, closes, allowed):
    a = Access(GROUP, parse_ids("11"))
    assert a.may("member", word, closes) is allowed
    assert a.may("admin", word, closes) is True
    assert a.may("other", word, closes) is False


def test_only_stopping_is_carried_out_late():
    assert too_late("auto", LATE_S + 1) and too_late("closeall", 3600) and too_late("", LATE_S + 1)
    assert not too_late("auto", LATE_S - 1)
    assert not too_late("stop", 3600) and not too_late("off", 3600)
    assert "5 min late" in late_text(300)


# ------------------------------------------------------------------ the handlers' filters (real Telegram updates)


def _bot() -> Bot:
    """A Telegram bot object that knows its own name without asking Telegram (a /command may be addressed to it)."""
    bot = Bot("123456:TEST-TOKEN")
    bot._bot_user = User(1, "Neke", True, username="NekeBot")
    return bot


def _update(kind: str, text: str, chat_id: int, chat_type: str = "private", user_id: int = ADMIN_CHAT) -> Update:
    body = {"message_id": 5, "date": int(datetime.now(UTC).timestamp()), "text": text,
            "chat": {"id": chat_id, "type": chat_type}, "from": {"id": user_id, "is_bot": False, "first_name": "A"}}
    if text.startswith("/"):
        body["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
    return Update.de_json({"update_id": 1, kind: body}, _bot())


def _handled_by(svc, update: Update) -> list[str]:
    return [h.callback.__name__ for h in svc.handlers() if h.check_update(update)]


def test_only_new_messages_reach_a_handler():
    svc = service()
    assert _handled_by(svc, _update("message", "/auto", ADMIN_CHAT))[:1] == ["on_command"]
    assert _handled_by(svc, _update("message", "how did today go?", ADMIN_CHAT)) == ["on_text"]
    assert _handled_by(svc, _update("message", "/nonsense", ADMIN_CHAT)) == ["on_unknown"]
    # an edited message never re-runs anything: editing an old "/watch" into "/auto" does nothing
    assert _handled_by(svc, _update("edited_message", "/auto", ADMIN_CHAT)) == []
    assert _handled_by(svc, _update("edited_message", "switch to auto", ADMIN_CHAT)) == []
    assert _handled_by(svc, _update("channel_post", "/auto", ADMIN_CHAT, "channel")) == []


def test_other_chats_get_the_client_handler_in_private_and_nothing_in_groups():
    svc = service()
    assert _handled_by(svc, _update("message", "/status", 4242, "private", 4242))[:1] == ["on_client_command"]
    assert _handled_by(svc, _update("message", "hello", 4242, "private", 4242)) == ["on_client_command"]
    assert _handled_by(svc, _update("message", "/status", -555, "group", 4242)) == []  # another group: silence
    assert _handled_by(svc, _update("message", "hello bot", -555, "supergroup", 4242)) == []


# ------------------------------------------------------------------ the handlers themselves


def group_service(**kw):
    svc = service(chat_id=GROUP, admin_ids="11", **kw)
    return svc


def test_a_member_of_the_admin_group_can_stop_the_bot_but_not_start_it():
    svc = group_service(mode="auto")
    for text in ("/auto", "/approve", "/closeall", "/stop close", "/trade EURUSD buy", "/scalp gold on"):
        u = message(text, GROUP, GUEST, "group")
        run(svc.on_command(u, context(svc.tg)))
        assert u.effective_message.last == MEMBERS_MAY, text
    assert svc.sent_commands == []
    u = message("/stop", GROUP, GUEST, "group")
    run(svc.on_command(u, context(svc.tg)))
    assert types(svc) == ["stop"] and svc.sent_commands[0].args["close_positions"] is False
    assert svc.sent_commands[0].actor == "telegram:guest"
    u = message("/off", GROUP, GUEST, "group")
    run(svc.on_command(u, context(svc.tg)))
    assert types(svc) == ["stop", "set_mode"]
    u = message("switch to auto please", GROUP, GUEST, "group")  # the assistant is the administrators' too
    run(svc.on_text(u, context(svc.tg)))
    assert u.effective_message.last == MEMBERS_MAY


def test_an_administrator_of_the_group_keeps_every_command():
    svc = group_service(mode="auto")
    u = message("/approve", GROUP, OWNER, "group")
    run(svc.on_command(u, context(svc.tg)))
    assert types(svc) == ["set_mode"] and svc.sent_commands[0].args["mode"] == "approve"


def test_a_members_tap_is_refused_and_leaves_the_message_alone():
    svc = group_service()
    for data in ("ap:sig1", "rj:sig1", "ok:1:token", "rs:auto:1", "so:order_block:XAUUSD", "tk:token"):
        u = tap(data, GROUP, GUEST)
        run(svc.on_button(u, context(svc.tg)))
        q = u.callback_query
        assert q.answers == [(commands.NOT_ALLOWED, True)] and q.edits == [], data  # an alert for them only
    assert svc.sent_commands == []


def test_a_command_written_while_the_service_was_down_is_not_carried_out():
    svc = service(mode="watch")
    for text in ("/auto", "/approve", "/closeall", "/trade EURUSD buy", "/report"):
        u = message(text, age_s=600)
        run(svc.on_command(u, context(svc.tg)))
        assert "10 min late" in u.effective_message.last and "not carried out" in u.effective_message.last, text
    u = message("switch to auto", age_s=600)
    run(svc.on_text(u, context(svc.tg)))
    assert "not carried out" in u.effective_message.last
    assert svc.sent_commands == []
    for text, kind in (("/stop", "stop"), ("/off", "set_mode")):  # stopping is never refused for being late
        u = message(text, age_s=600)
        run(svc.on_command(u, context(svc.tg)))
        assert svc.sent_commands[-1].type.value == kind
        assert u.effective_message.last.startswith("(This arrived 10 min late.) ✅")


def test_a_fresh_command_is_not_called_late():
    svc = service(mode="watch")
    u = message("/off", age_s=5)
    run(svc.on_command(u, context(svc.tg)))
    assert u.effective_message.last == "✅ done: set_mode"


def test_whoami_and_the_group_admin_list():
    svc = service(chat_id=GROUP)
    svc.tg.admins = [11, 22]
    run(svc.refresh_admins(svc.tg))
    assert svc.access.group_admins == {11, 22}
    svc.tg.admins = RuntimeError("telegram is down")  # a failed read keeps the last list
    run(svc.refresh_admins(svc.tg))
    assert svc.access.group_admins == {11, 22}
    u = message("/whoami", GROUP, GUEST, "group")
    run(svc.on_command(u, context(svc.tg)))
    assert "user id is 33" in u.effective_message.last and "a member" in u.effective_message.last
    u = message("/whoami", GROUP, OWNER, "group")
    run(svc.on_command(u, context(svc.tg)))
    assert "user id is 11" in u.effective_message.last and "an administrator" in u.effective_message.last


def test_an_unknown_command_gets_an_answer_and_a_bad_trade_its_usage():
    svc = service()
    u = message("/nonsense now")
    run(svc.on_unknown(u, context(svc.tg)))
    assert u.effective_message.last == "I do not know /nonsense. /help lists the commands."
    u = message("/nonsense@OtherBot")  # for another bot in the group: not ours to answer
    run(svc.on_unknown(u, context(svc.tg)))
    assert u.effective_message.replies == []
    u = message("/trade EURUSD")
    run(svc.on_command(u, context(svc.tg)))
    assert u.effective_message.last.startswith("Usage: /trade SYMBOL buy|sell")


def test_a_message_date_far_in_the_past_does_not_break_the_age():
    from bot.telegram_auth import age_s

    now = datetime.now(UTC)
    assert age_s(None, now) == 0.0 and age_s(now + timedelta(seconds=5), now) == 0.0
    assert age_s(now - timedelta(seconds=90), now) == pytest.approx(90)
