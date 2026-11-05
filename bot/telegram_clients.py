"""TelegramService mixin: clients' chats (FR-29). One bot, many chats.

A user links a private chat with a one-time code from the dashboard's My account page (`/start t_...`). From then on
the chat receives their active accounts' events (trades, approval requests with Yes/No, mode changes, limit breaches,
errors) and may switch those accounts' modes, close their bot positions and answer their approvals; every command goes
to that account's own bot over the bus, which applies and audits it. Nothing else: the owner's chat (TELEGRAM_CHAT_ID)
and its features (plans, analysis, AI scanner, assistant, briefing) stay owner-only. A suspended user, or one whose
access ended, gets nothing and can do nothing. Part of bot.alerts.TelegramService.

The AI scanner (FR-36) is the clients' too (owner decision 2026-10-31): /ai on|off switches it for their own account,
and the owner's scan then acts for every client account whose scanner is on (ai_targets).
"""

from __future__ import annotations

import asyncio
import contextlib
import time

from loguru import logger

from bot.ai_scanner import Target, entries_lines
from bot.analysis import AI_RETIRED, ai_trading
from bot.bus import OWNER_ACCOUNT, Command, CommandType, EventType
from bot.domain import utcnow
from bot.instruments import ai_pairs, client_symbols
from bot.telegram_text import EVENT_CONSUMER, MODE_COMMANDS, event_stale, format_event, format_status, parse_command

CLIENT_COMMANDS = ["start", "help", "status", "off", "watch", "approve", "auto", "closeall", "ai"]
CLIENT_HELP = ("/status - your accounts: mode, equity, positions\n"
               "/off /watch /approve /auto - switch your account's mode\n"
               "/ai - AI trading is retired: the bot trades its rule strategies only\n"
               "/closeall - close your account's bot positions (Off stays your choice)\n"
               "/help - this list\n"
               "Trade ideas in Approve come here with Yes/No buttons.")
AI_WORDS = {"ai_on": True, "ai_off": False}  # client buttons cm:ai_on:<account> / cm:ai_off:<account>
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
        user = self.repo.user_by_telegram_code(code) if code.startswith("t_") else None
        if (not _usable(user) or user.telegram_code_expires_at is None
                or user.telegram_code_expires_at <= utcnow()):
            return "That code is invalid or has expired: get a new one on the dashboard's My account page."
        if chat_id == self.chat_id:
            return "This is the administrator's chat: link a client from their own Telegram."
        previous = self.repo.user_by_chat(chat_id)
        if previous is not None and previous.id != user.id:  # one user per chat
            self.repo.update_user(previous.id, telegram_chat_id=None)
        self.repo.update_user(user.id, telegram_chat_id=chat_id, telegram_code=None, telegram_code_expires_at=None)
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

    def ai_client_states(self) -> list[tuple[int, dict, frozenset[str] | None]]:
        """(account id, state, AI pairs) of every active client account whose bot is online with its AI scanner on.
        The AI pairs (FR-39) are read fresh: the client's choice within the administrator's client instruments; None
        for an administrator's own account."""
        out = []
        offered = None
        for a in self.repo.accounts(status="active"):
            b = self.bus.for_account(a.id)
            if a.id == OWNER_ACCOUNT or not b.bot_online(self.settings.heartbeat_stale_s):
                continue
            state = b.read_state()
            if state and state.get("ai_auto"):
                if a.user_id is not None and offered is None:
                    offered = client_symbols(self.repo)
                pairs = frozenset(ai_pairs(a.ai_symbols, offered)) if a.user_id is not None else None
                out.append((a.id, state, pairs))
        return out

    async def ai_targets(self) -> list[Target]:
        """The client accounts the AI scanner acts for, each with a command line to its own bot."""
        def sender(account_id: int):
            b = self.bus.for_account(account_id)
            return lambda cmd: asyncio.to_thread(b.send_command, cmd, 30.0)

        rows = await asyncio.to_thread(self.ai_client_states)
        return [Target(aid, state, sender(aid), pairs) for aid, state, pairs in rows]

    # answers --------------------------------------------------------------------------------------

    async def client_command(self, user, account_id: int, word: str) -> str:
        if word in AI_WORDS:
            cmd = Command(CommandType.AI_AUTO, {"enabled": AI_WORDS[word]}, actor=f"telegram:{user.email}",
                          source="telegram")
        else:
            cmd = parse_command(f"/{word}", actor=f"telegram:{user.email}")
        return await self._command(cmd, bus=self.bus.for_account(account_id), follow_up=False)

    def client_ai_status(self, accounts: list) -> str:
        parts = []
        offered = client_symbols(self.repo)
        for a in accounts:
            b = self.bus.for_account(a.id)
            state, scan = b.read_state() or {}, b.read_ai_scan()
            pairs = ai_pairs(a.ai_symbols, offered)
            lines = [f"#{a.id} {a.label}: AI scanner {'ON' if state.get('ai_auto') else 'off'}, mode "
                     f"{str(state.get('mode', '?')).upper()}. /ai on | /ai off",
                     f"AI pairs: {', '.join(pairs) or 'none (choose them in the dashboard Settings)'}",
                     *entries_lines(state)]
            if scan:
                lines.append(f"Last scan {scan['at'][11:16]} UTC:")
                lines += [f"• {sym}: {what}" for sym, what in (scan.get("results") or {}).items()]
            parts.append("\n".join(lines))
        return "\n\n".join(parts)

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
            return "No active account yet: the administrator activates your MT5 account after you connect it.", None
        if word == "status":
            return await asyncio.to_thread(self.client_status, accounts), None
        if word == "ai":
            arg = parts[1].lower() if len(parts) > 1 else ""
            if not ai_trading() and arg != "off":  # FR-44: /ai off still switches off a scanner left on
                return f"{AI_RETIRED}.", None
            if arg not in ("on", "off"):
                return await asyncio.to_thread(self.client_ai_status, accounts), None
            if arg == "on" and getattr(self, "scanner", None) is None:
                return "The AI scanner is not available right now (the administrator's AI service is off).", None
            word = f"ai_{arg}"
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
        if kind == "cm" and first == "ai_on" and not ai_trading():
            return f"{AI_RETIRED}."
        if kind == "cm" and second.isdigit() and int(second) in mine and (first in MODE_COMMANDS or first in AI_WORDS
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
