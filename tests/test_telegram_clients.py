"""Clients' Telegram chats (FR-29): linking with a one-time code, commands and buttons only for the chat's own active
accounts, and each client account's events relayed to its user's chat."""

import asyncio
from datetime import UTC, datetime, timedelta

import fakeredis
import pytest

from bot.alerts import TelegramService
from bot.bus import Bus, EventType
from bot.telegram_clients import CLIENT_HELP, NOT_LINKED, client_buttons
from db.repo import Repo

OWNER_CHAT, ANN_CHAT, BOB_CHAT = 999, 101, 202


@pytest.fixture
def svc(settings):
    repo = Repo("sqlite://")
    repo.create_all()
    repo.ensure_account(1)
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    s = TelegramService(settings.model_copy(update={"telegram_chat_id": OWNER_CHAT}), bus, repo)
    s.sent, s.commands = [], []

    async def send_chat(app, chat_id, text, buttons=None):
        s.sent.append((chat_id, text, buttons))

    async def command(cmd, bus=None, follow_up=True):
        s.commands.append((cmd.type.value, cmd.args, cmd.actor, (bus or s.bus).namespace))
        return "✅ done"

    s.send_chat, s._command = send_chat, command
    return s


def user(repo, email, chat=None, code=None, **kw) -> int:
    uid = repo.add_user(email, status="active", password_hash="x", telegram_chat_id=chat, link_code=code,
                        link_expires_at=datetime.now(UTC) + timedelta(minutes=30) if code else None, **kw)
    return uid


def run(coro):
    return asyncio.run(coro)


def test_linking_a_chat_with_a_one_time_code(svc):
    repo = svc.repo
    uid = user(repo, "ann@example.com", code="t_abc")
    assert run(svc.client_reply(ANN_CHAT, "/status")) == (NOT_LINKED, None)
    text, _ = run(svc.client_reply(ANN_CHAT, "/start t_abc"))
    assert text.startswith("✅ Linked to ann@example.com") and repo.get_user(uid).telegram_chat_id == ANN_CHAT
    assert repo.get_user(uid).link_code is None and repo.audit_log(action="telegram_linked")
    assert "invalid or has expired" in run(svc.client_reply(BOB_CHAT, "/start t_abc"))[0]  # once only
    user(repo, "old@example.com", code="t_old")
    repo.update_user(repo.user_by_email("old@example.com").id, link_expires_at=datetime.now(UTC) - timedelta(1))
    assert "invalid or has expired" in run(svc.client_reply(BOB_CHAT, "/start t_old"))[0]
    user(repo, "inv@example.com", code="i_invite")  # an invite code is not a Telegram code
    assert "invalid" in run(svc.client_reply(BOB_CHAT, "/start i_invite"))[0]
    user(repo, "own@example.com", code="t_own")
    assert "owner's chat" in svc.link_chat("t_own", OWNER_CHAT)
    assert run(svc.client_reply(ANN_CHAT, "/help")) == (CLIENT_HELP, None)


def test_commands_go_to_the_clients_own_account_only(svc):
    repo = svc.repo
    uid = user(repo, "ann@example.com", chat=ANN_CHAT)
    assert "No active account yet" in run(svc.client_reply(ANN_CHAT, "/watch"))[0]
    a = repo.add_account("Ann demo", user_id=uid, status="active")
    assert run(svc.client_reply(ANN_CHAT, "/watch"))[0] == "✅ done"
    assert svc.commands[-1] == ("set_mode", {"mode": "watch", "reason": "telegram command"},
                                "telegram:ann@example.com", f"acct:{a}")
    assert run(svc.client_reply(ANN_CHAT, "/closeall"))[0] == "✅ done" and svc.commands[-1][0] == "close_all"
    assert f"#{a} Ann demo" in run(svc.client_reply(ANN_CHAT, "/status"))[0]
    b = repo.add_account("Ann second", user_id=uid, status="active")
    text, buttons = run(svc.client_reply(ANN_CHAT, "/auto"))
    assert "which account" in text and [cb for _, cb in buttons] == [f"cm:auto:{a}", f"cm:auto:{b}"]
    assert run(svc.client_button(ANN_CHAT, f"cm:auto:{b}")) == "✅ done" and svc.commands[-1][3] == f"acct:{b}"
    assert run(svc.client_reply(ANN_CHAT, "/plan")) == (CLIENT_HELP, None)  # owner-only commands are not offered


def test_buttons_only_reach_the_chats_own_active_accounts(svc):
    repo = svc.repo
    ann = user(repo, "ann@example.com", chat=ANN_CHAT)
    bob = user(repo, "bob@example.com", chat=BOB_CHAT)
    a = repo.add_account("Ann demo", user_id=ann, status="active")
    b = repo.add_account("Bob demo", user_id=bob, status="active")
    assert run(svc.client_button(ANN_CHAT, f"cap:{a}:sig1")) == "✅ done"
    assert svc.commands[-1][:2] == ("approve", {"signal_id": "sig1"}) and svc.commands[-1][3] == f"acct:{a}"
    n = len(svc.commands)
    for data in (f"cap:{b}:sig2", f"crj:{b}:sig2", "cap:1:sig3", f"cm:auto:{b}", f"cm:plan:{a}", "ap:sig4"):
        assert "not yours" in run(svc.client_button(ANN_CHAT, data)), data
    assert len(svc.commands) == n
    repo.update_user(ann, status="suspended")
    assert run(svc.client_button(ANN_CHAT, f"crj:{a}:sig1")) == NOT_LINKED
    repo.update_user(ann, status="active", access_until=datetime.now(UTC) - timedelta(minutes=1))
    assert run(svc.client_reply(ANN_CHAT, "/status")) == (NOT_LINKED, None)


def test_client_accounts_events_go_to_their_users_chat(svc):
    repo, bus = svc.repo, svc.bus
    ann = user(repo, "ann@example.com", chat=ANN_CHAT)
    bob = user(repo, "bob@example.com", chat=BOB_CHAT)
    a = repo.add_account("Ann demo", user_id=ann, status="active")
    b = repo.add_account("Bob demo", user_id=bob, status="pending")
    assert run(svc.relay_clients_once(None)) == 0  # first look: cursors start at the end
    bus.for_account(a).publish_event(EventType.APPROVAL_REQUEST, {
        "signal_id": "s1", "side": "buy", "volume": 0.1, "symbol": "EURUSD", "entry": 1.1, "sl": 1.09, "tp": 1.12,
        "expires_in": 300})
    bus.for_account(a).publish_event(EventType.PLAN, {"items": []})  # owner material: not relayed
    bus.for_account(a).publish_event(EventType.ALERT, {"title": "Bot restarted in Off", "message": "x",
                                                       "resume": {"mode": "auto", "at": 1.0}})
    bus.for_account(b).publish_event(EventType.TRADE_OPENED, {"symbol": "X"})  # pending account: no route
    bus.publish_event(EventType.TRADE_OPENED, {"symbol": "OWNER"})  # account 1: the owner's own relay
    assert run(svc.relay_clients_once(None)) == 3
    (approval, alert) = svc.sent
    assert approval[0] == ANN_CHAT and "TRADE IDEA" in approval[1]
    assert approval[2] == [("✅ Yes, trade", f"cap:{a}:s1"), ("❌ No", f"crj:{a}:s1")]
    assert alert[0] == ANN_CHAT and alert[2] is None  # resume buttons are the owner's
    assert run(svc.relay_clients_once(None)) == 0


def test_client_buttons_mapping():
    assert client_buttons(("t", [("Yes", "ap:s1"), ("No", "rj:s1")]), 7) == ("t", [("Yes", "cap:7:s1"),
                                                                                   ("No", "crj:7:s1")])
    assert client_buttons(("t", [("Resume", "rs:auto:1")]), 7) == ("t", None)
    assert client_buttons(("t", None), 7) == ("t", None)
