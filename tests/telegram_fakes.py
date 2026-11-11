"""Stand-ins for Telegram, so the service's handlers run in tests without a network (FR-54).

FakeBot records what is sent and edited; message() and tap() build the updates a handler receives; service() is a
TelegramService on a fakeredis bus whose "bot" answers every command at once (the engine itself is tested elsewhere).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import fakeredis

from bot.alerts import TelegramService
from bot.bus import Ack, Bus

ADMIN_CHAT = 999
_REPLY_IDS = iter(range(5000, 10_000_000))  # every reply in a test run gets its own message id
ADMIN = SimpleNamespace(id=ADMIN_CHAT, username="arnold")  # a private chat: the user id is the chat id


class FakeBot:
    username = "NekeBot"

    def __init__(self):
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self.fail: list[Exception] = []  # the next send_message / send_photo calls raise these, in order
        self.admins: list[int] | Exception = []
        self.menus: list[tuple[str, list]] = []
        self._ids = iter(range(1000, 100000))

    def _send(self, kind: str, chat_id, text, reply_markup):
        if self.fail:
            raise self.fail.pop(0)
        row = {"kind": kind, "chat_id": chat_id, "text": text, "buttons": buttons_of(reply_markup),
               "message_id": next(self._ids)}
        self.sent.append(row)
        return SimpleNamespace(message_id=row["message_id"])

    async def send_message(self, chat_id, text, reply_markup=None):
        return self._send("text", chat_id, text, reply_markup)

    async def send_photo(self, chat_id, photo, caption=None, reply_markup=None):
        return self._send("photo", chat_id, caption, reply_markup)

    async def send_document(self, chat_id, document, caption=None, filename=None):
        return self._send("document", chat_id, caption, None)

    async def edit_message_reply_markup(self, chat_id, message_id, reply_markup=None):
        self.edits.append({"chat_id": chat_id, "message_id": message_id, "buttons": buttons_of(reply_markup)})

    async def send_chat_action(self, chat_id, action):
        return None

    async def set_my_commands(self, commands, scope=None):
        self.menus.append((type(scope).__name__, [(c.command, c.description) for c in commands]))

    async def get_chat_administrators(self, chat_id):
        if isinstance(self.admins, Exception):
            raise self.admins
        return [SimpleNamespace(user=SimpleNamespace(id=i)) for i in self.admins]

    def texts(self, chat_id=None) -> list[str]:
        return [m["text"] for m in self.sent if chat_id is None or m["chat_id"] == chat_id]


def buttons_of(markup) -> list[tuple[str, str]] | None:
    if markup is None:
        return None
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


class FakeMessage:
    def __init__(self, text, chat_id, chat_type="private", age_s=0.0, message_id=1, caption=None):
        self.text, self.caption, self.message_id = text, caption, message_id
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.date = datetime.now(UTC) - timedelta(seconds=age_s)
        self.replies: list[tuple[str, list | None]] = []

    async def reply_text(self, text, reply_markup=None):
        self.replies.append((text, buttons_of(reply_markup)))
        return SimpleNamespace(message_id=next(_REPLY_IDS))

    async def reply_photo(self, photo, caption=None):
        self.replies.append((caption or "", None))

    @property
    def last(self) -> str:
        return self.replies[-1][0]

    @property
    def last_buttons(self):
        return self.replies[-1][1]


def message(text, chat_id=ADMIN_CHAT, user=ADMIN, chat_type="private", age_s=0.0):
    """An update carrying a new message, as a handler gets it."""
    msg = FakeMessage(text, chat_id, chat_type, age_s)
    return SimpleNamespace(effective_message=msg, effective_user=user, effective_chat=msg.chat, callback_query=None)


class FakeQuery:
    def __init__(self, data, chat_id=ADMIN_CHAT, user=ADMIN, text="the message", caption=None, message_id=7,
                 answer_fails=False, edit_fails=False):
        self.data, self.from_user = data, user
        self.message = FakeMessage(text if caption is None else None, chat_id, message_id=message_id, caption=caption)
        self.answers: list[tuple[str, bool]] = []
        self.edits: list[tuple[str, list | None]] = []
        self.answer_fails, self.edit_fails = answer_fails, edit_fails
        self.log: list[str] = []  # the order things happened in: "answer", "edit"

    async def answer(self, text=None, show_alert=False):
        self.log.append("answer")
        if self.answer_fails:
            raise RuntimeError("query is too old")
        self.answers.append((text or "", bool(show_alert)))

    async def _edit(self, text, reply_markup=None):
        self.log.append("edit")
        if self.edit_fails:
            raise RuntimeError("message can't be edited")
        self.edits.append((text, buttons_of(reply_markup)))

    edit_message_text = _edit
    edit_message_caption = _edit

    @property
    def result(self) -> str:
        return self.edits[-1][0]


def tap(data, chat_id=ADMIN_CHAT, user=ADMIN, **kw):
    """An update carrying a button tap."""
    q = FakeQuery(data, chat_id, user, **kw)
    return SimpleNamespace(callback_query=q, effective_message=q.message, effective_user=user,
                           effective_chat=q.message.chat)


def context(bot: FakeBot):
    return SimpleNamespace(bot=bot, application=SimpleNamespace(bot=bot), error=None)


def service(chat_id=ADMIN_CHAT, repo=None, admin_ids="", mode="approve", positions=2, online=True, **settings):
    """A TelegramService with a recording bot and a stubbed trading bot: every command it is sent is kept in
    `svc.sent_commands` and answered at once with "done: <type>". `mode`: the mode the trading bot publishes."""
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    s = SimpleNamespace(telegram_chat_id=chat_id, heartbeat_stale_s=30, telegram_admin_ids=admin_ids,
                        display_tz="Africa/Kampala", watchlist_symbols=["EURUSD"], **settings)
    svc = TelegramService(s, bus, repo)
    svc.tg = FakeBot()
    svc.app = SimpleNamespace(bot=svc.tg)
    svc.sent_commands = []
    svc.answers = {}  # command type -> Ack fields, to script a refusal or a timeout (None)

    def send_command(cmd, timeout=5.0, _bus=bus):
        svc.sent_commands.append(cmd)
        scripted = svc.answers.get(cmd.type.value, (True, f"done: {cmd.type.value}"))
        return None if scripted is None else Ack(cmd.id, *scripted)

    bus.send_command = send_command
    real_for_account = bus.for_account

    def for_account(account_id):  # a client account's bot answers the same way
        b = real_for_account(account_id)
        b.send_command, b.for_account = send_command, for_account
        return b

    bus.for_account = for_account
    if online:
        set_bot(svc, mode, positions)

    async def no_sleep(_s):
        return None

    svc.sleep = no_sleep
    return svc


def set_bot(svc, mode="approve", positions=2, account_id=None) -> None:
    """The trading bot is running: a fresh heartbeat and a published state."""
    b = svc.bus if account_id is None else svc.bus.for_account(account_id)
    b.beat(mode=mode)
    b.write_state({"mode": mode, "connected": True, "account": {"trade_mode": "demo"},
                   "positions": [{"ours": True, "side": "buy", "volume": 0.1, "symbol": "EURUSD", "price_open": 1.1,
                                  "profit": 0.0} for _ in range(positions)]})


def run(coro):
    return asyncio.run(coro)


def types(svc) -> list[str]:
    return [c.type.value for c in svc.sent_commands]
