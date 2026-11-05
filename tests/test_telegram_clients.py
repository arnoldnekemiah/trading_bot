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

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on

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
    """A user with a waiting code: a Telegram code (t_) in its own column, an invite code (i_) in link_code."""
    expires = datetime.now(UTC) + timedelta(minutes=30) if code else None
    codes = ({"telegram_code": code, "telegram_code_expires_at": expires} if code and code.startswith("t_")
             else {"link_code": code, "link_expires_at": expires})
    return repo.add_user(email, status="active", password_hash="x", telegram_chat_id=chat, **codes, **kw)


def run(coro):
    return asyncio.run(coro)


def test_linking_a_chat_with_a_one_time_code(svc):
    repo = svc.repo
    uid = user(repo, "ann@example.com", code="t_abc")
    assert run(svc.client_reply(ANN_CHAT, "/status")) == (NOT_LINKED, None)
    text, _ = run(svc.client_reply(ANN_CHAT, "/start t_abc"))
    assert text.startswith("✅ Linked to ann@example.com") and repo.get_user(uid).telegram_chat_id == ANN_CHAT
    assert repo.get_user(uid).telegram_code is None and repo.audit_log(action="telegram_linked")
    assert "invalid or has expired" in run(svc.client_reply(BOB_CHAT, "/start t_abc"))[0]  # once only
    user(repo, "old@example.com", code="t_old")
    repo.update_user(repo.user_by_email("old@example.com").id,
                     telegram_code_expires_at=datetime.now(UTC) - timedelta(1))
    assert "invalid or has expired" in run(svc.client_reply(BOB_CHAT, "/start t_old"))[0]
    user(repo, "inv@example.com", code="i_invite")  # an invite code is not a Telegram code
    assert "invalid" in run(svc.client_reply(BOB_CHAT, "/start i_invite"))[0]
    user(repo, "own@example.com", code="t_own")
    assert "administrator's chat" in svc.link_chat("t_own", OWNER_CHAT)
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


def test_a_client_switches_the_ai_scanner_for_their_own_account(svc):
    """Owner decision 2026-10-31: /ai on|off in the client's chat, for their own account only."""
    repo = svc.repo
    uid = user(repo, "ann@example.com", chat=ANN_CHAT)
    a = repo.add_account("Ann live", user_id=uid, status="active")
    assert "AI scanner is not available" in run(svc.client_reply(ANN_CHAT, "/ai on"))[0]  # no OpenRouter key
    svc.scanner = object()
    assert run(svc.client_reply(ANN_CHAT, "/ai on"))[0] == "✅ done"
    assert svc.commands[-1] == ("ai_auto", {"enabled": True}, "telegram:ann@example.com", f"acct:{a}")
    assert run(svc.client_reply(ANN_CHAT, "/ai off"))[0] == "✅ done" and svc.commands[-1][1] == {"enabled": False}
    svc.bus.for_account(a).write_ai_scan(datetime(2026, 10, 31, 9, 2, tzinfo=UTC), {"XAUUSD": "sent for Yes/No"})
    text, _ = run(svc.client_reply(ANN_CHAT, "/ai"))
    assert f"#{a} Ann live: AI scanner off" in text and "XAUUSD: sent for Yes/No" in text
    b = repo.add_account("Ann second", user_id=uid, status="active")
    text, buttons = run(svc.client_reply(ANN_CHAT, "/ai on"))
    assert [cb for _, cb in buttons] == [f"cm:ai_on:{a}", f"cm:ai_on:{b}"]
    assert run(svc.client_button(ANN_CHAT, f"cm:ai_on:{b}")) == "✅ done" and svc.commands[-1][3] == f"acct:{b}"
    bob = user(repo, "bob@example.com", chat=BOB_CHAT)
    repo.add_account("Bob", user_id=bob, status="active")
    assert run(svc.client_button(BOB_CHAT, f"cm:ai_on:{a}")) == "That account is not yours or not active."


def test_the_scan_acts_for_client_accounts_whose_scanner_is_on(svc):
    repo = svc.repo
    uid = user(repo, "ann@example.com", chat=ANN_CHAT)
    on = repo.add_account("on", user_id=uid, status="active")
    off = repo.add_account("off", user_id=uid, status="active")
    gone = repo.add_account("offline", user_id=uid, status="active")
    for acct, ai, beat in ((on, True, True), (off, False, True), (gone, True, False)):
        b = svc.bus.for_account(acct)
        b.write_state({"mode": "auto", "ai_auto": ai})
        if beat:
            b.beat()
    rows = run(svc.ai_targets())
    assert [(t.account_id, t.owner) for t in rows] == [(on, False)]  # scanner on and its bot online


def test_the_scan_runs_for_a_client_alone_and_files_each_accounts_results(svc):
    from bot.ai_scanner import Target

    class Stub:
        def __init__(self, working):
            self.working, self.scans, self.last = working, 0, {}

        async def targets(self):
            return [Target(1, {"mode": "off", "ai_auto": False}, None),
                    Target(2, {"mode": "approve", "ai_auto": self.working}, None)]

        async def scan(self, at, targets):
            self.scans += 1
            self.last = {1: {"XAUUSD": "skipped: AI scanner off"}, 2: {"XAUUSD": "sent for Yes/No"}}
            return self.last[1]

    at = datetime(2026, 10, 31, 10, 2, tzinfo=UTC)
    svc.scanner = Stub(working=False)
    assert run(svc.ai_scan_once(at)) is False and svc.scanner.scans == 0  # no account's scanner is on
    svc.scanner = Stub(working=True)
    assert run(svc.ai_scan_once(at)) is True and svc.scanner.scans == 1
    assert svc.bus.for_account(2).read_ai_scan()["results"] == {"XAUUSD": "sent for Yes/No"}
    assert svc.bus.read_ai_scan() is None  # the owner's scanner is off: its own last scan is left alone


def test_analysis_falls_back_to_the_signal_engine_while_the_owners_bot_is_stopped(svc, monkeypatch):
    from bot.bus import Ack, Bus

    asked = []

    def send(self, cmd, timeout=5.0):
        asked.append(self.namespace)
        return Ack(cmd.id, True, "analysed", {"symbol": cmd.args["symbol"], "bid": 1.0})

    monkeypatch.setattr(Bus, "send_command", send)
    assert "no bot is online" in run(svc.analyze("XAUUSD"))["error"] and asked == []
    uid = user(svc.repo, "ann@example.com", chat=ANN_CHAT)
    a = svc.repo.add_account("Ann live", user_id=uid, status="active")
    svc.bus.for_account(a).beat()  # only a client's bot is online (the Mac, 1 Nov 2026)
    assert run(svc.analyze("XAUUSD"))["bid"] == 1.0 and asked == [f"acct:{a}"]
    asked.clear()
    svc.bus.central().beat()
    assert run(svc.analyze("XAUUSD"))["bid"] == 1.0 and asked == ["central"]
    svc.bus.beat()
    run(svc.analyze("XAUUSD"))
    assert asked[-1] == "bot"  # the owner's bot first when it runs


def test_the_administrator_is_shown_as_administrator():
    from bot.bus import EventType as E
    from bot.telegram_text import ADMIN_ACTORS, format_event, who

    ADMIN_ACTORS.add("boss@example.com")
    assert who("owner") == who("boss@example.com") == who("telegram:owner") == "Administrator"
    assert who("ann@example.com") == "ann@example.com"
    text, _ = format_event({"type": E.MODE_CHANGED, "data": {"from": "off", "to": "auto", "actor": "boss@example.com",
                                                              "source": "dashboard", "reason": None}})
    assert "by Administrator via dashboard" in text
