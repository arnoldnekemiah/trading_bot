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
import secrets
import time
from datetime import UTC, datetime

from loguru import logger

from bot import commands
from bot.ai_scanner import Target, entries_lines
from bot.analysis import AI_RETIRED, ai_trading
from bot.bus import OWNER_ACCOUNT, Command, CommandType, EventType
from bot.domain import utcnow
from bot.instruments import ai_pairs, client_symbols
from bot.telegram_auth import age_s, late_text, too_late
from bot.telegram_text import (
    EVENT_CONSUMER,
    MAX_SEND_TRIES,
    MODE_COMMANDS,
    RetryLater,
    command_word,
    event_stale,
    format_event,
    format_status,
    keyboard,
    menu_lines,
    parse_command,
    passing_failure,
    resume_command,
)

CLIENT_COMMANDS = ["start", "help", "status", "off", "watch", "approve", "auto", "closeall", "ai"]
CLIENT_MENU = [
    ("status", "", "your accounts: mode, why it is Off, equity, positions"),
    ("off", "", "mode Off"), ("watch", "", "mode Watch: paper trades only"),
    ("approve", "", "mode Approve: each trade asks Yes or No"),
    ("auto", "", "mode Auto: orders are sent without asking (asks to Confirm)"),
    ("closeall", "", "close your account's bot positions; the mode stays (asks to Confirm)"),
    ("help", "", "this list"),
]
CLIENT_HELP = (menu_lines(CLIENT_MENU) + "\n\n"
               "Trade ideas in Approve come here with Yes / No buttons. What adds risk or closes trades asks you to "
               "Confirm first.\n"
               "AI trading is retired: the bot trades its rule strategies only.")
AI_WORDS = {"ai_on": True, "ai_off": False}  # client buttons cm:ai_on:<account> / cm:ai_off:<account>
NOT_LINKED = ("This chat is not linked to a Neketrader account. On the dashboard's My account page, tap 'Get a link "
              "code', then send /start <code> here.")
CLIENT_EVENTS = {EventType.APPROVAL_REQUEST, EventType.APPROVAL_RESOLVED, EventType.TRADE_OPENED,
                 EventType.TRADE_CLOSED, EventType.MODE_CHANGED, EventType.LIMIT_BREACH, EventType.ERROR,
                 EventType.SIGNAL_BLOCKED, EventType.ALERT}


def client_buttons(out: tuple[str, list[tuple[str, str]] | None], account_id: int):
    """An event's text with its buttons for a client chat: approvals and the Resume of their own last mode name
    the account (FR-55: the restart message told a client to "tap to resume" and showed no button); anything
    else (the AI scanner's resume) is dropped."""
    text, buttons = out
    mapped = []
    for label, data in buttons or []:
        if data[:3] in ("ap:", "rj:"):
            mapped.append((label, f"c{data[:2]}:{account_id}:{data[3:]}"))
        elif data[:3] == "rs:" and not data.startswith("rs:ai:"):
            mapped.append((label, f"crs:{account_id}:{data[3:]}"))
    return text, mapped or None


NOT_YOURS = "That account is not yours or not active."
ROUTES_TTL_S = 15.0  # how long the relay keeps its account -> chat map before reading it again


def client_actor(user) -> str:
    """A client's audit actor (the actor columns hold 40 characters; a long email is cut, never an error that
    would use up an approval without sending its order)."""
    return f"telegram:{user.email}"[:40]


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
        self._routes = None  # this chat gets its account's events from the next relay round on
        self.repo.audit(user.email, "telegram", "telegram_linked", {"chat_id": chat_id})
        return (f"✅ Linked to {user.email}. /status shows your accounts; trade ideas in Approve arrive here with "
                f"Yes/No buttons.")

    def client_status(self, accounts: list) -> str:
        parts = []
        for a in accounts:
            b = self.bus.for_account(a.id)
            parts.append(f"#{a.id} {a.label}\n" + format_status(b.read_state(), b.heartbeat_age(),
                                                                 self.settings.heartbeat_stale_s))
        return "\n\n".join(parts)

    def client_routes(self) -> dict[int, int]:
        """account id -> chat id, for every active account of an active, linked user. Read in two queries and
        kept for ROUTES_TTL_S (FR-57): the relay asks every 2 s, and it used to run one query per user each time.
        Linking a chat drops the copy at once; what a client may DO is always checked live (client_user)."""
        kept = self.__dict__.get("_routes")
        if kept is not None and time.time() - kept[0] < ROUTES_TTL_S:
            return kept[1]
        chats = {u.id: u.telegram_chat_id for u in self.repo.users(status="active")
                 if u.telegram_chat_id is not None and _usable(u)}
        out = {a.id: chats[a.user_id] for a in self.repo.accounts(status="active") if a.user_id in chats}
        self._routes = (time.time(), out)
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

    async def client_command(self, user, account_id: int, word: str, chat_id: int,
                             tg_user_id: int | None = None) -> tuple[str, list[tuple[str, str]] | None]:
        """One command for one of the client's accounts: (answer, buttons). The same confirm rule as everywhere
        (bot/commands.py): /auto and /closeall come back as a question with Confirm / Cancel."""
        actor = client_actor(user)
        if word in AI_WORDS:
            cmd = Command(CommandType.AI_AUTO, {"enabled": AI_WORDS[word]}, actor=actor, source="telegram")
        else:
            cmd = parse_command(f"/{word}", actor=actor)
        return await self.request(cmd, chat_id=chat_id, user_id=tg_user_id, account_id=account_id)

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

    async def client_reply(self, chat_id: int, text: str,
                           tg_user_id: int | None = None) -> tuple[str, list[tuple[str, str]] | None]:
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
            return await self.client_command(user, accounts[0].id, word, chat_id, tg_user_id)
        # which account? The choice is parked on the bus: its buttons expire and work once (FR-54)
        token = secrets.token_urlsafe(8)
        await asyncio.to_thread(self.bus.put_confirm, token, {
            "kind": "pick", "chat_id": chat_id, "user_id": tg_user_id, "word": word,
            "accounts": [a.id for a in accounts]}, commands.CONFIRM_TTL_S)
        return f"/{word}: which account?", [(f"#{a.id} {a.label}", f"pk:{a.id}:{token}") for a in accounts]

    async def client_refusal(self, chat_id: int, tg_user, kind: str, rest: str) -> str | None:
        """Why this tap in a client chat is refused without touching the message, else None."""
        if kind in ("ok", "no"):
            acct, _, token = rest.partition(":")
            if acct.isdigit():
                return await self.confirm_refusal(int(acct), token, chat_id, getattr(tg_user, "id", None))
        return None

    async def client_button(self, chat_id: int, data: str,
                            tg_user=None) -> tuple[str, list[tuple[str, str]] | None]:
        """A button tapped in a non-owner chat: only for that chat's own active accounts. (text, next buttons)."""
        user = await asyncio.to_thread(self.client_user, chat_id)
        if user is None:
            return NOT_LINKED, None
        kind, _, rest = data.partition(":")
        first, _, second = rest.partition(":")
        mine = {a.id for a in await asyncio.to_thread(self.client_accounts, user)}
        uid = getattr(tg_user, "id", None)
        if kind in ("ok", "no") and first.isdigit() and second:  # Confirm / Cancel: ok:<account>:<token>
            if int(first) not in mine:
                return NOT_YOURS, None
            return await self.confirm_tap(kind == "ok", int(first), second, chat_id, tg_user)
        if kind == "pk" and first.isdigit() and second:  # the account chosen for a command: pk:<account>:<token>
            p = await asyncio.to_thread(self.bus.take_confirm, second)
            if p is None or p.get("chat_id") != chat_id or p.get("kind") != "pick":
                return commands.EXPIRED, None
            word = str(p.get("word", ""))
            if int(first) not in mine or int(first) not in (p.get("accounts") or []):
                return NOT_YOURS, None
            if word == "ai_on" and not ai_trading():
                return f"{AI_RETIRED}.", None
            if not (word in MODE_COMMANDS or word in AI_WORDS or word == "closeall"):
                return commands.EXPIRED, None
            return await self.client_command(user, int(first), word, chat_id, uid)
        if kind in ("cap", "crj") and first.isdigit() and second:
            if int(first) not in mine:
                return NOT_YOURS, None
            cmd = Command(CommandType.APPROVE if kind == "cap" else CommandType.REJECT, {"signal_id": second},
                          actor=client_actor(user), source="telegram")
            self._approval_msgs.pop((int(first), second), None)  # answered here: its buttons go with this edit
            return await self._command(cmd, bus=self.bus.for_account(int(first)), chat_id=chat_id,
                                       account_id=int(first)), None
        if kind == "crs" and first.isdigit() and second:  # Resume the client's own last mode: crs:<acct>:<mode>:<at>
            if int(first) not in mine:
                return NOT_YOURS, None
            cmd, why = resume_command(second, client_actor(user), time.time())
            if cmd is None:
                return why, None
            return await self.request(cmd, chat_id=chat_id, user_id=uid, account_id=int(first))  # Auto asks first
        if kind == "cm":  # the account buttons used before FR-54: they never expired
            return commands.OLD_BUTTON, None
        return NOT_YOURS, None

    # relay ----------------------------------------------------------------------------------------

    async def send_chat(self, app, chat_id: int, text: str, buttons: list[tuple[str, str]] | None = None,
                        strict: bool = False):
        """Send to a client's chat and return the message (None when it could not be sent). A blocked bot or a
        deleted chat never stops the relay; with `strict` a passing failure raises RetryLater for a retry."""
        try:
            return await app.bot.send_message(chat_id=chat_id, text=text, reply_markup=keyboard(buttons))
        except Exception as e:
            logger.error("telegram send to client chat {} failed: {}", chat_id, e)
            if strict and (delay := passing_failure(e)) is not None:
                raise RetryLater(delay) from e
            return None

    async def relay_clients_once(self, app) -> int:
        """Each client account's new events to its user's chat, read with the account's own cursor. An event that
        could not be sent for a passing reason stays unread (the cursor waits) and is tried again, a few times."""
        n = 0
        wait = self.__dict__.setdefault("_relay_after", {})  # account -> not before this time (a flood wait)
        for acct, chat in (await asyncio.to_thread(self.client_routes)).items():
            if time.time() < wait.get(acct, 0.0):
                continue
            b = self.bus.for_account(acct)
            for entry_id, ev in await asyncio.to_thread(b.read_events, EVENT_CONSUMER, 50, None):
                if ev.get("type") in CLIENT_EVENTS and not event_stale(ev, time.time()):
                    try:
                        await self.relay_client_event(app, acct, chat, ev)
                    except RetryLater as r:
                        if self.note_retry((acct, entry_id)):
                            logger.warning("event {} for account {} not sent yet ({}): trying again", entry_id,
                                           acct, r)
                            wait[acct] = time.time() + min(r.delay, 30.0)
                            break  # this account's cursor stays here; a later round reads the event again
                        logger.error("event {} for account {} dropped after {} tries", entry_id, acct,
                                     MAX_SEND_TRIES)
                self.forget_retry((acct, entry_id))
                await asyncio.to_thread(b.set_events_cursor, EVENT_CONSUMER, entry_id)
                n += 1
        return n

    async def relay_client_event(self, app, acct: int, chat: int, ev: dict) -> None:
        d = ev.get("data") or {}
        if ev.get("type") == EventType.APPROVAL_RESOLVED:  # the idea's own message loses its Yes/No buttons
            await self.strip_approval(app, acct, str(d.get("signal_id", "")))
        out = format_event(ev)
        if not out:
            return
        msg = await self.send_chat(app, chat, *client_buttons(out, acct), strict=True)
        if ev.get("type") == EventType.APPROVAL_REQUEST and msg is not None:
            self._approval_msgs[(acct, str(d.get("signal_id", "")))] = (chat, msg.message_id)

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
        """A message in a private chat that is not the administrator's (other groups are never answered: the
        handlers' filter). One written while the service was down is not carried out when it comes back."""
        msg, chat = update.effective_message, update.effective_chat
        if chat.type != "private":
            return
        age = age_s(getattr(msg, "date", None), datetime.now(UTC))
        if too_late(command_word(msg.text or ""), age):
            await msg.reply_text(late_text(age))
            return
        user = update.effective_user
        text, buttons = await self.client_reply(chat.id, msg.text or "", getattr(user, "id", None))
        await msg.reply_text(text, reply_markup=keyboard(buttons))
