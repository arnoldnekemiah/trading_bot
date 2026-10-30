"""TelegramService mixin: clients' chats (FR-29). One bot, many chats.

A user links a private chat with a one-time code from the dashboard's My account page (`/start t_...`). From then on
the chat receives their active accounts' events (trades, approval requests with Yes/No, mode changes, limit breaches,
errors) and may switch those accounts' modes, close their bot positions and answer their approvals; every command goes
to that account's own bot over the bus, which applies and audits it. Nothing else: the owner's chat (TELEGRAM_CHAT_ID)
and its features (plans, analysis, AI scanner, assistant, briefing) stay owner-only. A suspended user, or one whose
access ended, gets nothing and can do nothing. Part of bot.alerts.TelegramService.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

from loguru import logger

from bot.bus import Command, CommandType, EventType
from bot.domain import utcnow
from bot.telegram_text import EVENT_CONSUMER, MODE_COMMANDS, event_stale, format_event, format_status, parse_command

CLIENT_COMMANDS = ["start", "help", "status", "off", "watch", "approve", "auto", "closeall"]
CLIENT_HELP = ("/status - your accounts: mode, equity, positions\n"
               "/off /watch /approve /auto - switch your account's mode\n"
               "/closeall - close your account's bot positions (Off stays your choice)\n"
               "/help - this list\n"
               "Trade ideas in Approve come here with Yes/No buttons.")
NOT_LINKED = ("This chat is not linked to a Neketrader account. On the dashboard's My account page, tap 'Get a link "
              "code', then send /start <code> here.")
CLIENT_EVENTS = {EventType.APPROVAL_REQUEST, EventType.APPROVAL_RESOLVED, EventType.TRADE_OPENED,
                 EventType.TRADE_CLOSED, EventType.MODE_CHANGED, EventType.LIMIT_BREACH, EventType.ERROR,
                 EventType.SIGNAL_BLOCKED, EventType.ALERT}


def client_buttons(out: tuple[str, list[tuple[str, str]] | None], account_id: int):
    """An event's text with its buttons for a client chat: approvals name the account; others (resume) are dropped."""
    text, buttons = out
    mapped = [(label, f"c{data[:2]}:{account_id}:{data[3:]}") for label, data in buttons or []
              if data[:3] in ("ap:", "rj:")]
    return text, mapped or None


def _usable(user) -> bool:
    return (user is not None and user.status == "active"
            and (user.access_until is None or user.access_until > utcnow()))


class ClientsMixin:
    # data (blocking: called in a thread) ------------------------------------------------------------

    def client_user(self, chat_id: int):
        """The active user linked to this chat, or None."""
        user = self.repo.user_by_chat(chat_id)
        return user if _usable(user) else None

    def client_accounts(self, user) -> list:
        return self.repo.accounts(user_id=user.id, status="active")

    def link_chat(self, code: str, chat_id: int) -> str:
        user = self.repo.user_by_link_code(code) if code.startswith("t_") else None
        if not _usable(user) or user.link_expires_at is None or user.link_expires_at <= utcnow():
            return "That code is invalid or has expired: get a new one on the dashboard's My account page."
        if chat_id == self.chat_id:
            return "This is the owner's chat: link a client from their own Telegram."
        previous = self.repo.user_by_chat(chat_id)
        if previous is not None and previous.id != user.id:  # one user per chat
            self.repo.update_user(previous.id, telegram_chat_id=None)
        self.repo.update_user(user.id, telegram_chat_id=chat_id, link_code=None, link_expires_at=None)
        self.repo.audit(user.email, "telegram", "telegram_linked", {"chat_id": chat_id})
        return (f"✅ Linked to {user.email}. /status shows your accounts; trade ideas in Approve arrive here with "
                f"Yes/No buttons.")

    def client_status(self, accounts: list) -> str:
        parts = []
        for a in accounts:
            b = self.bus.for_account(a.id)
            parts.append(f"#{a.id} {a.label}\n" + format_status(b.read_state(), b.heartbeat_age()))
        return "\n\n".join(parts)

    def client_routes(self) -> dict[int, int]:
        """account id -> chat id, for every active account of an active, linked user."""
        out = {}
        for u in self.repo.users(status="active"):
            if u.telegram_chat_id is not None and _usable(u):
                for a in self.client_accounts(u):
                    out[a.id] = u.telegram_chat_id
        return out

    # answers --------------------------------------------------------------------------------------

    async def client_command(self, user, account_id: int, word: str) -> str:
        cmd = parse_command(f"/{word}", actor=f"telegram:{user.email}")
        return await self._command(cmd, bus=self.bus.for_account(account_id), follow_up=False)

    async def client_reply(self, chat_id: int, text: str) -> tuple[str, list[tuple[str, str]] | None]:
        """The answer to a command from a non-owner chat: (text, buttons)."""
        parts = text.strip().split()
        word = parts[0].lstrip("/").split("@")[0].lower() if parts else ""
        if word == "start" and len(parts) > 1:
            return await asyncio.to_thread(self.link_chat, parts[1], chat_id), None
        user = await asyncio.to_thread(self.client_user, chat_id)
        if user is None:
            return NOT_LINKED, None
        if word not in CLIENT_COMMANDS or word in ("start", "help"):
            return CLIENT_HELP, None
        accounts = await asyncio.to_thread(self.client_accounts, user)
        if not accounts:
            return "No active account yet: the owner activates your MT5 account after you connect it.", None
        if word == "status":
            return await asyncio.to_thread(self.client_status, accounts), None
        if len(accounts) == 1:
            return await self.client_command(user, accounts[0].id, word), None
        return f"/{word}: which account?", [(f"#{a.id} {a.label}", f"cm:{word}:{a.id}") for a in accounts]

    async def client_button(self, chat_id: int, data: str) -> str:
        """A button tapped in a non-owner chat: only for that chat's own active accounts."""
        user = await asyncio.to_thread(self.client_user, chat_id)
        if user is None:
            return NOT_LINKED
        kind, _, rest = data.partition(":")
        first, _, second = rest.partition(":")
        mine = {a.id for a in await asyncio.to_thread(self.client_accounts, user)}
        if kind == "cm" and second.isdigit() and int(second) in mine and (first in MODE_COMMANDS
                                                                          or first == "closeall"):
            return await self.client_command(user, int(second), first)
        if kind in ("cap", "crj") and first.isdigit() and int(first) in mine and second:
            cmd = Command(CommandType.APPROVE if kind == "cap" else CommandType.REJECT, {"signal_id": second},
                          actor=f"telegram:{user.email}", source="telegram")
            return await self._command(cmd, bus=self.bus.for_account(int(first)), follow_up=False)
        return "That account is not yours or not active."

    # relay ----------------------------------------------------------------------------------------

    async def send_chat(self, app, chat_id: int, text: str, buttons: list[tuple[str, str]] | None = None) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        markup = InlineKeyboardMarkup([[InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in buttons]]) \
            if buttons else None
        try:
            await app.bot.send_message(chat_id=chat_id, text=text, reply_markup=markup)
        except Exception as e:  # blocked bot, deleted chat: never stop the relay
            logger.error("telegram send to client chat {} failed: {}", chat_id, e)

    async def relay_clients_once(self, app) -> int:
        """Each client account's new events to its user's chat, read with the account's own cursor."""
        n = 0
        for acct, chat in (await asyncio.to_thread(self.client_routes)).items():
            b = self.bus.for_account(acct)
            for entry_id, ev in await asyncio.to_thread(b.read_events, EVENT_CONSUMER, 50, None):
                if ev.get("type") in CLIENT_EVENTS and not event_stale(ev, time.time()):
                    out = format_event(ev)
                    if out:
                        await self.send_chat(app, chat, *client_buttons(out, acct))
                await asyncio.to_thread(b.set_events_cursor, EVENT_CONSUMER, entry_id)
                n += 1
        return n

    async def relay_clients(self, app, every_s: float = 2.0) -> None:
        logger.info("relaying client accounts' events to their chats")
        while True:
            try:
                await self.relay_clients_once(app)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("client relay error: {}", e)
            await asyncio.sleep(every_s)

    # telegram handlers ----------------------------------------------------------------------------

    async def on_client_command(self, update, context) -> None:
        msg, chat = update.effective_message, update.effective_chat
        if chat.type != "private":
            await msg.reply_text("Talk to the bot in a private chat.")
            return
        text, buttons = await self.client_reply(chat.id, msg.text or "")
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        markup = InlineKeyboardMarkup([[InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in buttons]]) \
            if buttons else None
        await msg.reply_text(text, reply_markup=markup)

    async def on_client_button(self, update, context) -> None:
        q = update.callback_query
        result = await self.client_button(q.message.chat.id, q.data or "")
        await q.answer(result[:190])
        with contextlib.suppress(Exception):  # the message may be too old to edit
            await q.edit_message_text(f"{q.message.text}\n\n{result}")
