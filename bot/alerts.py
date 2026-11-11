"""Telegram alerts and backup control (FR-24), run as its own process: `python -m bot.alerts`.

Files: bot/telegram_text.py (texts, buttons, parsing), bot/telegram_events.py (event relay),
bot/telegram_schedule.py (watchdog, briefing, AI scanner, daily summary, drift check); this module has the
service, its handlers and main().

- relays bot events: trades opened/closed, approval requests (Yes/No buttons), mode changes, limit breaches,
  errors, start-up/reconnect notices; sends a daily summary;
- sends the trade plan (fresh zones with entry/SL/TP/size) on /plan, on a mode change and when a zone forms;
- accepts /status /plan /off /watch /approve /auto /closeall /help, from TELEGRAM_CHAT_ID; commands go over the
  same Redis bus as the dashboard, so the bot applies and audits them identically;
- FR-54: who may control it (bot/telegram_auth.py), a Confirm step for what adds risk or closes trades
  (bot/commands.py; the buttons are parked on the bus, expire and work once), one lane per chat with slow work on
  the side (bot/telegram_lanes.py), only new messages handled, and the administrator's own data only (self.own);
- clients' chats (FR-29, bot/telegram_clients.py): a user links a private chat with a code from the dashboard and then
  gets their own accounts' events and Yes/No approvals, and a few commands for those accounts only;
- conversation mode (OPENROUTER_API_KEY set): plain messages go to the assistant (bot/assistant.py); any action it
  proposes waits for the owner's Confirm button, then goes over the same bus;
- external watchdog: alerts when the bot heartbeat goes stale (a crashed bot cannot report itself) and when the bot
  is up but MT5 has been disconnected for minutes (the MT5 app was closed);
- economic calendar (FR-34): /news, a warning before each high-impact event on an enabled instrument;
- morning briefing (FR-35) at BRIEFING_UTC: sessions, today's news, each watched instrument's bias, levels and
  setups (weekends: open markets only, so none: the bot does not trade crypto), with the charts of the two favourites;
- AI scanner (FR-36, /ai on|off, demo or live account): every AI_SCAN_MINUTES the AI reads each open market's
  chart; in Auto the bot trades its idea by itself, in Approve the idea comes with Yes/No (bot/ai_scanner.py). The
  same scan serves client accounts whose holders switched it on (bot/telegram_clients.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
import time
from datetime import UTC, datetime, timedelta

from loguru import logger

from bot import commands
from bot.ai_scanner import entries_lines, limits_text
from bot.analysis import AI_RETIRED, ai_trading, chart_lines, format_analysis
from bot.bus import HEARTBEAT_KEY, OWNER_ACCOUNT, STATE_KEY, Bus, Command, CommandType
from bot.telegram_auth import LATE_S, Access, age_s, late_text, parse_ids, too_late
from bot.telegram_clients import CLIENT_COMMANDS, CLIENT_MENU, ClientsMixin
from bot.telegram_events import EventsMixin
from bot.telegram_schedule import ScheduleMixin
from bot.telegram_text import (  # noqa: F401  (re-exported: tests and the assistant import them from here)
    ADMIN_ACTORS,
    BLOCKED_ALERT_WINDOW_S,
    EVENT_CONSUMER,
    EVENT_MAX_AGE_S,
    HELP,
    LATE_ACK_WAIT_S,
    MODE_COMMANDS,
    MT5_DOWN_ALERT_S,
    NO_WORDS,
    OWNER_MENU,
    PLAN_MAX_AGE_S,
    RESUME_VALID_S,
    STOP_WORDS,
    TELEGRAM_COMMANDS,
    TELEGRAM_TEXT_LIMIT,
    YES_WORDS,
    Mt5Watch,
    RetryLater,
    actor_for,
    briefing_text,
    calendar_text,
    chunks,
    command_word,
    event_stale,
    format_daily_summary,
    format_event,
    format_levels_item,
    format_plan_item,
    format_status,
    keyboard,
    menu_commands,
    news_hours,
    parse_command,
    passing_failure,
    report_days,
    resume_buttons,
    resume_command,
    shortcut,
)

# --------------------------------------------------------------------------- service


ASSISTANT_DEADLINE_S = 90  # one assistant answer may take this long; then it is stopped and nothing is changed
ADMINS_REFRESH_S = 600  # a group admin chat: its Telegram admins are re-read this often
FAILED = "That failed on my side (logged). Check /status before repeating it."
# buttons of the kinds used before FR-54 (they carried the action itself and never expired): never carried out
OLD_BUTTONS = frozenset({"sc", "sx", "ts", "cm"})
MEMBERS_MAY = "Only an administrator of this bot can use that here. /status, /off, /watch and /stop work for everyone."


class TelegramService(EventsMixin, ScheduleMixin, ClientsMixin):
    def __init__(self, settings, bus: Bus, repo, summary_utc: str = "21:30", dedupe_s: float = 60):
        self.settings, self.bus, self.repo = settings, bus, repo
        self.chat_id = settings.telegram_chat_id
        # the administrator's own data (account 1): reports, summaries, the drift check and the assistant read this
        # view, never every account's rows (FR-54); users, accounts and configs stay on the unscoped repo
        self.own = repo.for_account(OWNER_ACCOUNT) if hasattr(repo, "for_account") else repo
        self.access = Access(self.chat_id, parse_ids(getattr(settings, "telegram_admin_ids", "")))
        self._approval_msgs: dict[tuple[int, str], tuple[int, int]] = {}  # (account, signal) -> (chat, message)
        self._assistant_busy: set[int] = set()  # chats whose assistant answer is being written
        self.sleep = asyncio.sleep
        if getattr(settings, "owner_username", None):  # shown as "Administrator" in every chat
            ADMIN_ACTORS.add(settings.owner_username)
        self.summary_utc = summary_utc
        self.dedupe_s = dedupe_s
        self._recent: dict[str, float] = {}
        self.tz = getattr(settings, "display_tz", "Africa/Kampala")
        self.mt5_watch = Mt5Watch()
        from bot.assistant import build_assistant

        self.assistant = build_assistant(settings, bus, self.own)  # None while OPENROUTER_API_KEY is empty
        self._proposals: dict[int, int] = {}  # chat -> the message that carries its open proposal's buttons
        self._asked: dict[int, list[float]] = {}  # chat -> when its last plain messages were answered (rate)
        if self.assistant is not None:
            self.wire_assistant()
        self.scanner = None  # AI scanner (FR-36), built in run() once there is an app to send with
        self.app = None  # the Telegram application, once running (late answers are sent with it)
        self._follow_ups: set[asyncio.Task] = set()

    def wire_assistant(self) -> None:
        """Give the assistant this service's market reader (this bot, else another one that runs) and its late
        answers: a command the bot has not answered yet is reported in the chat when the answer comes (FR-55)."""
        self.assistant.analyze = self.analyze

        def on_timeout(cmd: Command, chat_id: int) -> None:
            if self.app is not None:
                self.spawn(self.late_answer(self.app, cmd, chat_id=chat_id), "late answer")

        self.assistant.on_timeout = on_timeout
        llm = getattr(self.assistant, "llm", None)
        if llm is not None and hasattr(llm, "on_usage"):
            llm.on_usage = self.note_usage

    def note_usage(self, usage: dict) -> None:
        """Count one model answer of today (UTC) on the bus: calls, tokens and cost (FR-56)."""
        self.bus.add_usage(f"{datetime.now(UTC):%Y%m%d}", usage.get("prompt_tokens") or 0,
                           usage.get("completion_tokens") or 0, usage.get("cost") or 0.0)

    def assistant_refusal(self, chat_id: int) -> str | None:
        """Why the assistant does not answer this message, else None: the administrator's daily cost cap is used
        up (ASSISTANT_DAILY_USD_CAP, 0 = none) or the chat writes faster than ASSISTANT_MAX_PER_MINUTE. Commands
        are never affected."""
        cap = float(getattr(self.settings, "assistant_daily_usd_cap", 0) or 0)
        if cap > 0:
            try:
                spent = self.bus.usage(f"{datetime.now(UTC):%Y%m%d}")["cost"]
            except Exception as e:
                logger.error("assistant usage unreadable: {}", e)
                spent = 0.0
            if spent >= cap:
                return (f"The assistant's budget for today is used up (${spent:.2f} of ${cap:.2f}). Commands still "
                        "work: /help. It resets at 00:00 UTC.")
        per_minute = int(getattr(self.settings, "assistant_max_per_minute", 10) or 0)
        now = time.time()
        recent = [t for t in self._asked.get(chat_id, []) if now - t < 60]
        if per_minute and len(recent) >= per_minute:
            self._asked[chat_id] = recent
            return "Too many messages in a minute: wait a moment. Commands still work: /help."
        self._asked[chat_id] = [*recent, now]
        return None

    def _dupe(self, text: str, key: str | None = None, window_s: float | None = None) -> bool:
        """True when the same message (or the same `key`) was sent inside its window: no repeats."""
        now = time.time()
        k = key or text
        self._recent = {kk: v for kk, v in self._recent.items() if now - v[0] < v[1]}
        if k in self._recent:
            return True
        self._recent[k] = (now, window_s or self.dedupe_s)
        return False

    async def send(self, app, text: str, buttons: list[tuple[str, str]] | None = None,
                   photo: bytes | None = None, key: str | None = None, window_s: float | None = None,
                   strict: bool = False, chat_id: int | None = None):
        """Send to the administrator's chat (or `chat_id`) and return the sent message, None when it was a repeat
        or could not be sent. `strict`: a passing failure (network, flood wait) raises RetryLater instead, so the
        caller can try the same event again; a failed send is never remembered as "already sent"."""
        if self._dupe(text, key, window_s):
            return None
        markup = keyboard(buttons)
        chat = chat_id if chat_id is not None else self.chat_id
        try:
            if photo is not None:
                return await app.bot.send_photo(chat_id=chat, photo=photo, caption=text[:1024], reply_markup=markup)
            return await app.bot.send_message(chat_id=chat, text=text, reply_markup=markup)
        except Exception as e:
            logger.error("telegram send failed: {}", e)
            if photo is not None:  # never lose an approval request because of the picture
                with contextlib.suppress(Exception):
                    return await app.bot.send_message(chat_id=chat, text=text, reply_markup=markup)
            self._recent.pop(key or text, None)  # not sent: the next try is not a repeat
            if strict and (delay := passing_failure(e)) is not None:
                raise RetryLater(delay) from e
            return None

    def spawn(self, coro, name: str = "job") -> asyncio.Task:
        """Start slow work on the side (a report, an analysis, a late answer) with a reference kept and its
        failure logged, so the chat's lane moves on and /stop never waits behind it."""
        task = asyncio.create_task(coro)
        self._follow_ups.add(task)

        def done(t: asyncio.Task) -> None:
            self._follow_ups.discard(t)
            if not t.cancelled() and t.exception() is not None:
                logger.opt(exception=t.exception()).error("telegram {} failed", name)

        task.add_done_callback(done)
        return task

    async def send_report(self, app, start: datetime, end: datetime, title: str, caption: str,
                          by: str = "open") -> None:
        """Build the performance PDF for [start, end] from the administrator's own account and send it."""
        from bot.reporting.live import period_report

        try:
            pdf = await asyncio.to_thread(period_report, self.own, start, end, title, by=by)
            await app.bot.send_document(chat_id=self.chat_id, document=pdf, caption=caption[:1000],
                                        filename=f"{title.lower().replace(' ', '_')}_{end:%Y%m%d_%H%M}.pdf")
        except Exception as e:
            logger.error("report failed: {}", e)
            await self.send(app, f"⚠️ report failed: {e}")

    def account_bus(self, account_id: int | None) -> Bus:
        return self.bus if account_id in (None, OWNER_ACCOUNT) else self.bus.for_account(account_id)

    def audit_for(self, account_id: int | None):
        """The audit writer of an account (a command that never reached its bot, or got no answer, is recorded
        there): the administrator's own view, or the client account's."""
        repo = self.own if account_id in (None, OWNER_ACCOUNT) else (
            self.repo.for_account(account_id) if hasattr(self.repo, "for_account") else None)
        return getattr(repo, "audit", None)

    async def _command(self, cmd: Command, bus: Bus | None = None, follow_up: bool = True,
                       chat_id: int | None = None, account_id: int | None = None) -> str:
        """Send a command to the administrator's bot (or to `bus`: a client account's bot) and return its answer,
        through the one sender every surface uses (bot/commands.py, FR-55): the same check that the bot runs, the
        same wait per command, the same words. A command that times out gets a late answer in `chat_id` (the
        administrator's chat by default), and the reply only promises one when it is scheduled."""
        bus = bus or self.bus
        result = await asyncio.to_thread(commands.send, bus, cmd, stale_s=self.settings.heartbeat_stale_s,
                                         audit=self.audit_for(account_id), surface="tg")
        coming = result.outcome is commands.Outcome.TIMEOUT and self.app is not None and follow_up
        if coming:
            self.spawn(self.late_answer(self.app, cmd, bus=bus, chat_id=chat_id), "late answer")
        return commands.text(result, follow_up=coming)

    async def late_answer(self, app, cmd: Command, wait_s: float = commands.LATE_WAIT_S, bus: Bus | None = None,
                          chat_id: int | None = None) -> None:
        """A command that timed out may still have been carried out: report the bot's answer when it comes, read
        from the bus it was sent on and sent to the chat that asked."""
        await self.sleep(wait_s)
        result = await asyncio.to_thread(commands.late, bus or self.bus, cmd)
        await self.send(app, commands.text(result), chat_id=chat_id, key=f"late:{cmd.id}")

    # confirm steps (FR-54) -------------------------------------------------------------

    async def ask_confirm(self, cmd: Command, account_id: int, chat_id: int, user_id: int | None,
                          state: dict | None) -> tuple[str, list[tuple[str, str]]]:
        """Park `cmd` behind Confirm / Cancel buttons: (question, buttons). The buttons expire, work once and only
        for the person who asked."""
        orders = cmd.type in (CommandType.MANUAL_TRADE, CommandType.EXECUTE_SETUP)
        ttl = commands.CONFIRM_TRADE_TTL_S if orders else commands.CONFIRM_TTL_S
        token = secrets.token_urlsafe(8)
        payload = {"kind": "command", "chat_id": chat_id, "user_id": user_id, "actor": cmd.actor,
                   "command": {"type": cmd.type.value, "args": cmd.args, "source": cmd.source}}
        await asyncio.to_thread(self.account_bus(account_id).put_confirm, token, payload, ttl)
        question = commands.confirm_question(cmd.type, cmd.args, state)
        return (f"👉 {question}\n(the buttons work for {ttl // 60} min)",
                [(f"✅ {commands.CONFIRM}", f"ok:{account_id}:{token}"),
                 (f"❌ {commands.CANCEL}", f"no:{account_id}:{token}")])

    async def request(self, cmd: Command, *, chat_id: int, user_id: int | None,
                      account_id: int = OWNER_ACCOUNT, follow_up: bool = True
                      ) -> tuple[str, list[tuple[str, str]] | None]:
        """The answer to a command someone asked for: carried out at once, or, when the confirm rule asks
        (bot/commands.py: it adds risk or closes trades), a question with Confirm / Cancel buttons."""
        bus = self.account_bus(account_id)
        online = await asyncio.to_thread(bus.bot_online, self.settings.heartbeat_stale_s)
        state = await asyncio.to_thread(bus.read_state) if online else None
        if commands.needs_confirm(cmd.type, cmd.args, (state or {}).get("mode")):
            if not online:  # nothing to confirm: say why, in the sender's own words
                age = await asyncio.to_thread(bus.heartbeat_age)
                return commands.text(commands.Result(commands.Outcome.OFFLINE, cmd, last_seen_s=age)), None
            return await self.ask_confirm(cmd, account_id, chat_id, user_id, state)
        return await self._command(cmd, bus=bus, follow_up=follow_up, chat_id=chat_id,
                                   account_id=account_id), None

    async def confirm_refusal(self, account_id: int, token: str, chat_id: int, user_id: int | None) -> str | None:
        """Why this person may not use this Confirm / Cancel button (shown to them alone), else None."""
        p = await asyncio.to_thread(self.account_bus(account_id).peek_confirm, token)
        if p is not None and p.get("chat_id") == chat_id and p.get("user_id") not in (None, user_id):
            return commands.NOT_REQUESTER
        return None

    async def confirm_tap(self, yes: bool, account_id: int, token: str, chat_id: int,
                          user) -> tuple[str, list[tuple[str, str]] | None]:
        """A tap on Confirm or Cancel: the parked action is claimed (once), then carried out or dropped."""
        bus = self.account_bus(account_id)
        p = await asyncio.to_thread(bus.take_confirm, token)
        if p is None or p.get("chat_id") != chat_id:
            return commands.EXPIRED, None
        if not yes:
            return commands.CANCELLED, None
        actor = p.get("actor") or actor_for(user)
        if p.get("kind") == "scalp":
            return await self.scalp_confirm(p["strategy"], p["symbol"], bool(p["enabled"]), actor), None
        c = p["command"]
        cmd = Command(CommandType(c["type"]), c.get("args") or {}, actor=actor, source=c.get("source", "telegram"))
        return await self._command(cmd, bus=bus, chat_id=chat_id, account_id=account_id), None

    # handlers ------------------------------------------------------------------

    async def on_command(self, update, context) -> None:
        msg, user = update.effective_message, update.effective_user
        chat_id = update.effective_chat.id
        text = msg.text or ""
        word = command_word(text)
        closes = word == "stop" and any(a.lower() in ("close", "all", "closeall") for a in text.split()[1:])
        role = self.access.role(chat_id, getattr(user, "id", None))
        if not self.access.may(role, word, closes):
            await msg.reply_text(MEMBERS_MAY)
            return
        age = age_s(getattr(msg, "date", None), datetime.now(UTC))
        if too_late(word, age):  # written while the service was down: an old /auto must never run now
            await msg.reply_text(late_text(age))
            return
        if word in ("help", "start"):
            off = "" if self.assistant else "\n(Conversation mode is off: OPENROUTER_API_KEY not set.)"
            await msg.reply_text(HELP + off)
            return
        if word == "whoami":
            uid = getattr(user, "id", None)
            what = "an administrator" if role == "admin" else "a member"
            await msg.reply_text(f"Your Telegram user id is {uid}. For this bot you are {what} of this chat. To "
                                 "choose who may control it, put the ids in TELEGRAM_ADMIN_IDS (.env), separated "
                                 "by commas.")
            return
        if word == "new":
            if self.assistant:
                self.assistant.reset(chat_id)
            await msg.reply_text("New conversation started.")
            return
        if word == "report":  # slow: built on the side, the chat stays free for /stop
            days = report_days(text)
            end = datetime.now(UTC)
            await msg.reply_text(f"Building the {days}-day report...")
            self.spawn(self.send_report(context.application, end - timedelta(days=days), end, "Performance report",
                                        f"Performance report, last {days} day(s)"), "report")
            return
        if word in ("analyze", "analyse"):
            parts = text.strip().split()
            if len(parts) < 2:
                await msg.reply_text("Usage: /analyze SYMBOL, for example /analyze XAUUSD")
                return
            symbol = parts[1].upper().replace("/", "")
            await msg.reply_text(f"Reading {symbol}... (up to 30 s)")
            self.spawn(self.send_analysis(context.application, symbol, user_id=getattr(user, "id", None)), "analysis")
            return
        if word == "briefing":
            await msg.reply_text("Preparing the briefing...")
            self.spawn(self.send_briefing(context.application), "briefing")
            return
        if word == "news":
            state = await asyncio.to_thread(self.bus.read_state)
            for part in chunks(calendar_text(state, datetime.now(UTC), self.tz, news_hours(text))):
                await msg.reply_text(part)
            return
        if word == "ai":
            await msg.reply_text(await self.ai_command(text, user))
            return
        if word == "scalp":
            answer, buttons = await self.scalp_command(text, chat_id, user)
            await msg.reply_text(answer, reply_markup=keyboard(buttons))
            return
        if word == "status":
            state = await asyncio.to_thread(self.bus.read_state)
            hb = await asyncio.to_thread(self.bus.heartbeat_age)
            await msg.reply_text(format_status(state, hb, self.settings.heartbeat_stale_s))
            return
        cmd = parse_command(text, actor=actor_for(user))
        if cmd is None:
            await msg.reply_text("Usage: /trade SYMBOL buy|sell [stop points], for example /trade EURUSD buy"
                                 if word == "trade" else HELP)
            return
        answer, buttons = await self.request(cmd, chat_id=chat_id, user_id=getattr(user, "id", None))
        if age > LATE_S:
            answer = f"(This arrived {max(1, round(age / 60))} min late.) {answer}"
        await msg.reply_text(answer, reply_markup=keyboard(buttons))

    async def on_unknown(self, update, context) -> None:
        """A /command this bot does not have: say so instead of staying silent."""
        text = (update.effective_message.text or "").strip()
        first = text.split()[0] if text else ""
        mine = getattr(getattr(context, "bot", None), "username", None)
        if "@" in first and mine and not first.lower().endswith(f"@{mine.lower()}"):
            return  # addressed to another bot in the group
        await update.effective_message.reply_text(f"I do not know {first.split('@')[0]}. /help lists the commands.")

    async def on_shortcut(self, update, context) -> None:
        """A plain message that is exactly "stop" / "off", or "yes" / "no" (FR-55). Handled in code, in the chat's
        lane, with no model call: "stop" is a command however it is typed, and "yes" / "no" answer the proposal
        the chat is waiting on. With nothing waiting, "yes" / "no" is ordinary conversation."""
        msg, user = update.effective_message, update.effective_user
        chat_id = update.effective_chat.id
        kind, detail = shortcut(msg.text or "") or ("", "")
        role = self.access.role(chat_id, getattr(user, "id", None))
        if kind == "stop":  # as /stop or /off: members may, and it is never refused for being late
            if not self.access.may(role, detail.lstrip("/")):
                await msg.reply_text(MEMBERS_MAY)
                return
            cmd = parse_command(detail, actor=actor_for(user))
            answer, buttons = await self.request(cmd, chat_id=chat_id, user_id=getattr(user, "id", None))
            await msg.reply_text(answer, reply_markup=keyboard(buttons))
            return
        pending = self.assistant.pending_for(chat_id) if self.assistant is not None and role == "admin" else None
        if pending is None or chat_id in self._assistant_busy:
            self.spawn(self.on_text(update, context), "assistant")  # nothing to answer: plain conversation
            return
        if too_late("", age_s(getattr(msg, "date", None), datetime.now(UTC))):
            await msg.reply_text(late_text(age_s(msg.date, datetime.now(UTC))))
            return
        result = (await self.assistant.confirm(chat_id, pending.id, actor_for(user)) if kind == "yes"
                  else self.assistant.cancel(chat_id, pending.id))
        await self.close_proposal(context.bot, chat_id, drop=False)
        await msg.reply_text(result)

    async def close_proposal(self, bot, chat_id: int, drop: bool = True) -> None:
        """Take the Confirm / Cancel buttons off the chat's open proposal: it was answered, or (`drop`) a new
        message replaced it, so an old button can no longer confirm something the conversation has left behind."""
        message_id = self._proposals.pop(chat_id, None)
        if drop and self.assistant is not None and self.assistant.pending_for(chat_id) is not None:
            self.assistant.drop_pending(chat_id)
            self.assistant._note(chat_id, "not confirmed: the administrator wrote something else instead")
        if message_id is not None:
            with contextlib.suppress(Exception):
                await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=None)

    async def on_text(self, update, context) -> None:
        """A plain message: the assistant answers; a proposed action gets Confirm / Cancel buttons. Registered
        non-blocking: the chat's lane does not wait for the answer, so a /stop sent meanwhile runs at once."""
        msg, user = update.effective_message, update.effective_user
        chat_id = update.effective_chat.id
        if self.access.role(chat_id, getattr(user, "id", None)) != "admin":
            await msg.reply_text(MEMBERS_MAY)
            return
        age = age_s(getattr(msg, "date", None), datetime.now(UTC))
        if too_late("", age):
            await msg.reply_text(late_text(age))
            return
        if self.assistant is None:
            await msg.reply_text("Conversation mode is off (OPENROUTER_API_KEY is not set). Commands work: /help")
            return
        if chat_id in self._assistant_busy:
            await msg.reply_text("Still answering your last message. Send this again when I have answered; "
                                 "commands like /stop work meanwhile.")
            return
        if refusal := self.assistant_refusal(chat_id):
            await msg.reply_text(refusal)
            return
        from telegram.constants import ChatAction

        self._assistant_busy.add(chat_id)
        await self.close_proposal(context.bot, chat_id)  # a new message replaces a proposal left unanswered
        typing = asyncio.create_task(self._typing(context.bot, chat_id, ChatAction.TYPING))
        try:
            reply = await asyncio.wait_for(self.assistant.reply(chat_id, msg.text or "", actor_for(user)),
                                           ASSISTANT_DEADLINE_S)
        except TimeoutError:
            self.assistant.drop_pending(chat_id)  # nothing half-proposed stays behind
            await msg.reply_text("That took too long and I stopped it. Nothing was changed. Commands still work: "
                                 "/help")
            return
        finally:
            typing.cancel()
            self._assistant_busy.discard(chat_id)
        for caption, png in reply.photos:
            with contextlib.suppress(Exception):
                await msg.reply_photo(photo=png, caption=caption[:1024])
        parts = chunks(reply.text)
        for part in parts[:-1]:
            await msg.reply_text(part)
        buttons = None
        if reply.pending is not None:
            parts[-1] = f"{parts[-1]}\n\n👉 {reply.pending.summary}?".strip()
            buttons = [(f"✅ {commands.CONFIRM}", f"cf:{reply.pending.id}"),
                       (f"❌ {commands.CANCEL}", f"cx:{reply.pending.id}")]
        sent = await msg.reply_text(parts[-1], reply_markup=keyboard(buttons))
        if reply.pending is not None and getattr(sent, "message_id", None) is not None:
            self._proposals[chat_id] = sent.message_id

    @staticmethod
    async def _typing(bot, chat_id: int, action) -> None:
        with contextlib.suppress(Exception):
            while True:
                await bot.send_chat_action(chat_id=chat_id, action=action)
                await asyncio.sleep(4)

    async def on_error(self, update, context) -> None:
        """Any handler that raised: log it, record it, and tell the person instead of leaving silence."""
        err = getattr(context, "error", None)
        logger.opt(exception=err).error("telegram handler failed: {}", err)
        with contextlib.suppress(Exception):
            await asyncio.to_thread(self.own.add_error, "telegram", f"handler failed: {err}"[:500])
        msg = getattr(update, "effective_message", None)
        if msg is not None:
            with contextlib.suppress(Exception):
                await msg.reply_text(FAILED)

    # buttons ---------------------------------------------------------------------

    @staticmethod
    async def _answer(q, text: str = "", alert: bool = False) -> None:
        """Answer a tap (stops its spinner). Telegram refuses an answer that comes too late: never let that hide
        the result, which is written into the message afterwards."""
        with contextlib.suppress(Exception):
            await q.answer(text[:190], show_alert=alert) if text else await q.answer()

    async def _finish(self, q, context, result: str, buttons: list[tuple[str, str]] | None = None) -> None:
        """Write a tap's result under its message, replacing the buttons (with the next ones, or none). When the
        message cannot be edited any more, the result is sent as a new message instead of being lost."""
        markup = keyboard(buttons)
        try:
            if q.message.caption is not None:
                await q.edit_message_caption(f"{q.message.caption}\n\n{result}"[:1024], reply_markup=markup)
            else:
                await q.edit_message_text(f"{q.message.text or ''}\n\n{result}"[:TELEGRAM_TEXT_LIMIT],
                                          reply_markup=markup)
        except Exception as e:
            logger.info("could not edit the tapped message ({}): sending the result", e)
            with contextlib.suppress(Exception):
                await context.bot.send_message(chat_id=q.message.chat.id, text=result, reply_markup=markup)

    async def on_button(self, update, context) -> None:
        q = update.callback_query
        if q.message is None:
            await self._answer(q)
            return
        chat_id, user = q.message.chat.id, q.from_user
        kind, _, rest = (q.data or "").partition(":")
        try:
            if chat_id != self.chat_id:  # a client's chat: only its own accounts (bot/telegram_clients.py)
                refusal = await self.client_refusal(chat_id, user, kind, rest)
            else:
                refusal = await self.owner_refusal(chat_id, user, kind, rest)
            if refusal:  # shown to the person who tapped only; the message and its buttons stay as they are
                await self._answer(q, refusal, alert=True)
                return
            await self._answer(q, "Working...")
            if chat_id != self.chat_id:
                result, buttons = await self.client_button(chat_id, q.data or "", user)
            else:
                result, buttons = await self.owner_button(chat_id, user, kind, rest)
        except Exception as e:
            logger.exception("button {} failed", kind)
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self.own.add_error, "telegram", f"button {kind} failed: {e}"[:500])
            result, buttons = FAILED, None
        if result is not None:
            await self._finish(q, context, result, buttons)

    async def owner_refusal(self, chat_id: int, user, kind: str, rest: str) -> str | None:
        """Why this person may not use this button in the administrator's chat, else None."""
        if self.access.role(chat_id, getattr(user, "id", None)) != "admin":
            return commands.NOT_ALLOWED
        if kind in ("ok", "no"):
            acct, _, token = rest.partition(":")
            if acct.isdigit():
                return await self.confirm_refusal(int(acct), token, chat_id, getattr(user, "id", None))
        return None

    async def owner_button(self, chat_id: int, user, kind: str,
                           rest: str) -> tuple[str | None, list[tuple[str, str]] | None]:
        """(text to write under the message, the next buttons) for a tap in the administrator's chat; (None, None)
        for a button this bot does not know."""
        actor, uid = actor_for(user), getattr(user, "id", None)
        if kind in ("ok", "no"):  # Confirm / Cancel of a parked action: ok:<account>:<token>
            acct, _, token = rest.partition(":")
            if not acct.isdigit() or int(acct) != OWNER_ACCOUNT:
                return commands.EXPIRED, None
            return await self.confirm_tap(kind == "ok", OWNER_ACCOUNT, token, chat_id, user)
        if kind == "tk" and rest:  # take a rule setup from /analyze: the Confirm question follows
            p = await asyncio.to_thread(self.bus.take_confirm, rest)
            if p is None or p.get("chat_id") != chat_id or p.get("kind") != "setup":
                return "This setup has expired: run /analyze again.", None
            cmd = Command(CommandType.EXECUTE_SETUP, p["args"], actor=actor, source="telegram")
            return await self.request(cmd, chat_id=chat_id, user_id=uid)
        if kind in ("cf", "cx") and rest and self.assistant is not None:  # the assistant's proposal
            self._proposals.pop(chat_id, None)  # answered by its own button, which this edit replaces
            if kind == "cf":
                return await self.assistant.confirm(chat_id, rest, actor), None
            return self.assistant.cancel(chat_id, rest), None
        if kind in ("ai", "ax") and rest and self.scanner is not None:  # Yes/No on an AI scanner idea (dormant)
            return await self.scanner.resolve(rest, kind == "ai", actor), None
        if kind == "rs" and rest:  # resume the last choice after a restart: rs:<mode|ai>:<boot time>
            cmd, why = resume_command(rest, actor, time.time())
            if cmd is None:
                return why, None
            return await self.request(cmd, chat_id=chat_id, user_id=uid)  # Resume AUTO asks for Confirm
        if kind == "so" and rest:  # switch off a drifting strategy/pair (daily drift check): so:strategy:SYMBOL
            strategy, _, symbol = rest.partition(":")
            return await self._command(Command(CommandType.SET_SWITCH, {"strategy": strategy, "symbol": symbol,
                                                                         "enabled": False}, actor=actor,
                                               source="telegram"), chat_id=chat_id), None
        if kind in ("ap", "rj") and rest:  # Yes / No on a trade idea
            cmd = Command(CommandType.APPROVE if kind == "ap" else CommandType.REJECT, {"signal_id": rest},
                          actor=actor, source="telegram")
            self._approval_msgs.pop((OWNER_ACCOUNT, rest), None)  # answered here: its buttons go with this edit
            return await self._command(cmd, chat_id=chat_id), None
        if kind in OLD_BUTTONS:
            return commands.OLD_BUTTON, None
        return None, None

    def analysis_bus(self) -> Bus | None:
        """The bot that reads the market for ANALYZE: the owner's, else the central signal engine, else any active
        client account's online bot (2026-11-01: with only a client's bot on the Mac's terminal every AI scan was
        "the bot is offline"). A read only: ANALYZE places nothing; the market is the same for every account."""
        stale = self.settings.heartbeat_stale_s
        for bus in (self.bus, self.bus.central()):
            if bus.bot_online(stale):
                return bus
        for a in self.repo.accounts(status="active") if self.repo is not None else []:
            bus = self.bus.for_account(a.id)
            if a.id != OWNER_ACCOUNT and bus.bot_online(stale):
                return bus
        return None

    async def analyze(self, symbol: str, timeout: float = 30.0) -> dict:
        """ANALYZE through the bot analysis_bus picks (they all use MT5): the data, or {"error": ...}."""
        bus = await asyncio.to_thread(self.analysis_bus)
        if bus is None:
            return {"symbol": symbol, "error": "no bot is online to read the market (start your bot, the signal "
                                               "engine or a client account's bot)"}
        ack = await asyncio.to_thread(bus.send_command, Command(CommandType.ANALYZE, {"symbol": symbol},
                                                                actor="telegram", source="telegram"), timeout)
        if ack is None:
            return {"symbol": symbol, "error": "no answer from the bot (timeout)"}
        if not ack.ok:
            return {"symbol": symbol, "error": ack.message}
        data = ack.data
        if bus.namespace != self.bus.namespace:
            # another bot read the market (the administrator's own is stopped). A setup is taken on the bot that
            # analysed it, and a Take from this chat goes to the administrator's bot: these cannot be taken (FR-55)
            for s in data.get("strategies") or []:
                if s.get("signal"):
                    s["signal"] = {**{k: v for k, v in s["signal"].items() if k not in ("setup_id", "expires_in")},
                                   "tradable": False,
                                   "not_tradable": "your own bot is not running (another bot read the market)"}
        return data

    def live_state(self) -> dict | None:
        """The owner's bot state, None while it is offline (a stopped bot's last state stays in Redis)."""
        return self.bus.read_state() if self.bus.bot_online(self.settings.heartbeat_stale_s) else None

    async def analysis_png(self, a: dict) -> bytes | None:
        if not a.get("chart"):
            return None
        from bot.reporting.charts import setup_png

        try:
            return await asyncio.to_thread(setup_png, a["chart"], f"{a['symbol']} M15: bias {a['bias']}",
                                           lines=chart_lines(a))
        except Exception as e:
            logger.error("analysis chart failed: {}", e)
            return None

    async def take_buttons(self, a: dict, user_id: int | None) -> list[tuple[str, str]]:
        """One "Take" button per setup that triggers now (two at most). Each is parked on the bus: it expires,
        works once, and its tap asks for Confirm before anything is sent (FR-54)."""
        out = []
        for s in [s for s in a.get("strategies") or [] if (s.get("signal") or {}).get("setup_id")][:2]:
            g = s["signal"]
            token = secrets.token_urlsafe(8)
            # the setup's own id (FR-55): the bot trades exactly what this analysis showed, or says it is gone
            args = {"setup_id": g["setup_id"], "symbol": a["symbol"], "strategy": s["strategy"], "side": g["side"]}
            ttl = min(commands.CONFIRM_TTL_S, int(g.get("expires_in") or commands.CONFIRM_TTL_S))
            await asyncio.to_thread(self.bus.put_confirm, token, {"kind": "setup", "chat_id": self.chat_id,
                                                                  "user_id": user_id, "args": args}, max(1, ttl))
            out.append((f"✅ {commands.label(CommandType.EXECUTE_SETUP, args)}", f"tk:{token}"))
        return out

    async def send_analysis(self, app, symbol: str, user_id: int | None = None) -> None:
        a = await self.analyze(symbol)
        text = format_analysis(a)
        photo = await self.analysis_png(a)
        if photo is not None:
            await self.send(app, text.splitlines()[0], photo=photo, key=f"analysis-chart:{symbol}:{time.time()}")
        buttons = await self.take_buttons(a, user_id)
        blocked = sorted({str(s["signal"].get("not_tradable")) for s in a.get("strategies") or []
                          if s.get("signal") and not s["signal"].get("setup_id")})
        if blocked:  # a setup is shown but cannot be taken from here: say why instead of a missing button
            text += "\n\nTake is not offered: " + "; ".join(blocked) + "."
        parts = chunks(text)
        for part in parts[:-1]:
            await self.send(app, part, key=f"analysis:{symbol}:{time.time()}:{part[:20]}")
        await self.send(app, parts[-1], buttons=buttons or None, key=f"analysis:{symbol}:{time.time()}")

    # background tasks ------------------------------------------------------------

    async def scalp_command(self, text: str, chat_id: int | None = None,
                            user=None) -> tuple[str, list[tuple[str, str]] | None]:
        """/scalp: every option's state and lab verdict; /scalp gold|btc fade|btc breakout on|off: what the switch
        will do, with Confirm/Cancel buttons (the change is saved only from the button, which expires and works
        once: FR-54)."""
        from bot import scalping

        targets, enabled, err = scalping.parse_request(text)
        if err:
            return err, None
        rows = await asyncio.to_thread(scalping.status, self.repo, self.bus, self.settings.config_dir)
        if enabled is None:
            return scalping.format_status(rows), None
        wanted = {(o["strategy"], o["symbol"]) for o in targets}
        rows = [r for r in rows if (r["strategy"], r["symbol"]) in wanted]
        buttons, first = [], ""
        for r in rows:
            token = secrets.token_urlsafe(8)
            first = first or token
            await asyncio.to_thread(self.bus.put_confirm, token, {
                "kind": "scalp", "chat_id": chat_id if chat_id is not None else self.chat_id,
                "user_id": getattr(user, "id", None), "actor": actor_for(user), "strategy": r["strategy"],
                "symbol": r["symbol"], "enabled": bool(enabled)}, commands.CONFIRM_TTL_S)
            buttons.append((f"✅ {commands.CONFIRM}: {r['key']} {'on' if enabled else 'off'}",
                            f"ok:{OWNER_ACCOUNT}:{token}"))
        buttons.append((f"❌ {commands.CANCEL}", f"no:{OWNER_ACCOUNT}:{first}"))
        return scalping.confirm_text(rows, enabled), buttons

    async def scalp_confirm(self, strategy: str, symbol: str, enabled: bool, actor: str) -> str:
        """The Confirm button: save the new config version, then ask the bot to reload it."""
        from bot import scalping
        from bot.strategy_admin import ConfigChangeRefused

        try:
            version, note = await asyncio.to_thread(scalping.set_scalping, self.repo, strategy, symbol, enabled,
                                                    config_dir=self.settings.config_dir, actor=actor,
                                                    source="telegram")
        except (ValueError, ConfigChangeRefused) as e:
            return f"❌ Not changed: {e}"
        saved = (f"✅ {strategy} v{version} saved: {symbol} {'on' if enabled else 'off'}"
                 + (f" ({note})." if note else "."))
        reload = Command(CommandType.RELOAD_CONFIG, {}, actor=actor, source="telegram")
        result = await asyncio.to_thread(commands.send, self.bus, reload, stale_s=self.settings.heartbeat_stale_s,
                                         audit=self.audit_for(None), surface="tg")
        if result.outcome is commands.Outcome.OFFLINE:  # saved all the same: not "nothing was changed"
            return saved + " The bot is offline: it loads the new version when it starts."
        return saved + " " + commands.text(result)

    async def ai_command(self, text: str, user) -> str:
        """/ai on|off: switch the AI scanner in the bot (demo or live account); /ai: status."""
        arg = (text.strip().split()[1:] or [""])[0].lower()
        if not ai_trading() and arg != "off":  # FR-44: /ai off still switches a scanner left on before off
            return f"{AI_RETIRED}. /analyze and the chat still read the charts."
        if arg in ("on", "off"):
            if arg == "on" and self.scanner is None:
                return "The AI scanner needs OPENROUTER_API_KEY in .env (conversation mode)."
            actor = f"telegram:{user.username or user.id}" if user else "telegram"
            return await self._command(Command(CommandType.AI_AUTO, {"enabled": arg == "on"}, actor=actor,
                                               source="telegram"))
        state = await asyncio.to_thread(self.bus.read_state) or {}
        lines = [f"AI scanner: {'ON' if state.get('ai_auto') else 'off'}, mode {str(state.get('mode', '?')).upper()}, "
                 f"every {self.settings.ai_scan_minutes} min. /ai on | /ai off", limits_text(state),
                 *entries_lines(state)]
        scan = await asyncio.to_thread(self.bus.read_ai_scan)
        if scan:
            lines.append(f"Last scan {datetime.fromisoformat(scan['at']):%H:%M} UTC:")
            lines += [f"• {sym}: {what}" for sym, what in (scan.get("results") or {}).items()]
        try:
            from bot.analytics.scorecards import ai_scorecard_from_repo, format_ai_scorecard

            rows = await asyncio.to_thread(ai_scorecard_from_repo, self.own, datetime.now(UTC))
            lines += ["", format_ai_scorecard(rows)]
        except Exception as e:
            logger.error("ai scorecard failed: {}", e)
        return "\n".join(lines)

    async def refresh_admins(self, bot) -> None:
        """A group admin chat without TELEGRAM_ADMIN_IDS: read the group's Telegram admins, who control the bot.
        A failed read keeps the last list (never a lock-out)."""
        if not self.access.is_group or self.access.admin_ids:
            return
        try:
            admins = await bot.get_chat_administrators(self.chat_id)
            self.access.group_admins = frozenset(a.user.id for a in admins)
        except Exception as e:
            logger.error("could not read the admin chat's Telegram admins: {}", e)

    async def set_menus(self, bot) -> None:
        """The command list Telegram shows when "/" is typed: the administrator's in the admin chat, the clients'
        in every other private chat. No BotFather work; a failure only leaves the old menu."""
        from telegram import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat

        try:
            await bot.set_my_commands([BotCommand(c, d) for c, d in menu_commands(CLIENT_MENU)],
                                      scope=BotCommandScopeAllPrivateChats())
            await bot.set_my_commands([BotCommand(c, d) for c, d in menu_commands(OWNER_MENU)],
                                      scope=BotCommandScopeChat(self.chat_id))
        except Exception as e:
            logger.error("could not set the Telegram command menus: {}", e)

    async def admins_loop(self, app) -> None:
        while True:
            await asyncio.sleep(ADMINS_REFRESH_S)
            await self.refresh_admins(app.bot)

    def background(self, app, coro, name: str) -> asyncio.Task:
        """A long-running job of the service. If it ever stops with an error, that is logged and the administrator
        is told, instead of a job dying silently (a mistyped BRIEFING_UTC used to do that)."""
        task = asyncio.create_task(coro)

        def done(t: asyncio.Task) -> None:
            if t.cancelled() or t.exception() is None:
                return
            logger.opt(exception=t.exception()).error("telegram background job {} stopped", name)
            self.spawn(self.send(app, f"⚠️ Telegram job \"{name}\" stopped: {t.exception()}. Restart the Telegram "
                                      "service."), "job alert")

        task.add_done_callback(done)
        return task

    def handlers(self) -> list:
        """The update handlers. Only NEW messages are handled (an edited message never re-runs a command, a
        channel post is nothing), the administrator's chat and private client chats only (other groups get no
        answer), and the assistant runs on the side so its chat's lane stays free."""
        from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler, filters

        new = filters.UpdateType.MESSAGE
        admin_chat = filters.Chat(chat_id=self.chat_id) & new
        elsewhere = ~filters.Chat(chat_id=self.chat_id) & new & filters.ChatType.PRIVATE
        words = "|".join(sorted(map(re.escape, YES_WORDS | NO_WORDS | set(STOP_WORDS)), key=len, reverse=True))
        one_word = filters.Regex(re.compile(rf"^\s*(?:{words})\s*[.!]?\s*$", re.IGNORECASE))
        return [CommandHandler(TELEGRAM_COMMANDS, self.on_command, filters=admin_chat),
                MessageHandler(filters.COMMAND & admin_chat, self.on_unknown),
                MessageHandler(filters.TEXT & ~filters.COMMAND & admin_chat & one_word, self.on_shortcut),
                MessageHandler(filters.TEXT & ~filters.COMMAND & admin_chat, self.on_text, block=False),
                CommandHandler(CLIENT_COMMANDS, self.on_client_command, filters=elsewhere),
                MessageHandler(filters.TEXT & elsewhere, self.on_client_command),  # anything else: help
                CallbackQueryHandler(self.on_button)]

    def build_app(self, token: str, post_init=None):
        """The Telegram application: one lane per chat (bot/telegram_lanes.py), the handlers, the error handler."""
        from telegram.ext import Application

        from bot.telegram_lanes import ChatLanes

        builder = Application.builder().token(token).concurrent_updates(ChatLanes())
        if post_init is not None:
            builder = builder.post_init(post_init)
        app = builder.build()
        for h in self.handlers():
            app.add_handler(h)
        app.add_error_handler(self.on_error)
        return app

    def run(self) -> None:
        if not self.settings.telegram_token or not self.chat_id:
            raise SystemExit("TELEGRAM_TOKEN and TELEGRAM_CHAT_ID must be set in .env")

        async def post_init(app) -> None:
            self.app = app
            # every command waiting for the bot's answer holds a worker thread; the default pool is small
            from concurrent.futures import ThreadPoolExecutor

            asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=40))
            try:  # Telegram gave the bot's name at initialize (getMe): the dashboards' link and QR code use it
                await asyncio.to_thread(self.bus.write_telegram_bot, app.bot.username)
            except Exception as e:
                logger.error("could not publish the bot's Telegram name: {}", e)
            await self.refresh_admins(app.bot)
            await self.set_menus(app.bot)
            # keep strong references: unreferenced asyncio tasks can be garbage-collected mid-flight
            self._tasks = [self.background(app, c, n) for c, n in (
                (self.relay_events(app), "event relay"), (self.watchdog(app), "watchdog"),
                (self.daily_summary(app), "daily summary"), (self.briefing(app), "briefing"),
                (self.relay_clients(app), "client relay"), (self.admins_loop(app), "admin list"))]
            if self.assistant is not None:
                async def report(days: int) -> None:
                    end = datetime.now(UTC)
                    await self.send_report(app, end - timedelta(days=days), end, "Performance report",
                                           f"Performance report, last {days} day(s)")

                self.assistant.on_report = report
                from bot.ai_scanner import AiScanner

                async def notify(text, photo=None, buttons=None, key=None, window_s=None) -> None:
                    await self.send(app, text, buttons=buttons, photo=photo, key=key, window_s=window_s)

                self.scanner = AiScanner(
                    self.assistant.llm, symbols=list(self.settings.watchlist_symbols),
                    read_state=lambda: asyncio.to_thread(self.live_state), analyze=self.analyze,
                    chart=self.analysis_png, notify=notify,
                    command=lambda cmd: asyncio.to_thread(self.bus.send_command, cmd, 30.0),
                    late_ack=lambda cid: asyncio.to_thread(self.bus.late_ack, cid), clients=self.ai_targets)
                if ai_trading():  # retired (FR-44): no hourly scan
                    self._tasks.append(self.background(app, self.ai_scan(app), "AI scan"))
            who = self.access.describe()
            await self.send(app, "Telegram alerts online. /help for commands."
                            + (" Conversation mode on: just write." if self.assistant else "")
                            + (f"\n{who}" if who else ""))

        app = self.build_app(self.settings.telegram_token.get_secret_value(), post_init)
        logger.info("telegram service starting for chat {}", self.chat_id)
        # edited messages and channel posts are not even fetched; a message written while the service was down
        # still arrives (a /stop then must not be lost) and its age decides whether it runs (bot/telegram_auth.py)
        app.run_polling(allowed_updates=["message", "callback_query"])


def find_chat_ids(token: str) -> list[dict]:
    """Chats that have messaged the bot (Telegram getUpdates). Send your bot any message first."""
    import urllib.request

    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates", timeout=15) as r:  # noqa: S310
        data = json.loads(r.read().decode())
    chats = {}
    for upd in data.get("result", []):
        msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post") or {}
        chat = msg.get("chat")
        if chat:
            chats[chat["id"]] = {"id": chat["id"], "type": chat.get("type"),
                                 "name": chat.get("title") or chat.get("username") or chat.get("first_name")}
    return list(chats.values())


def main() -> None:
    import argparse
    import re
    from pathlib import Path

    from bot.config import PROJECT_ROOT, get_settings
    from bot.logging_setup import setup_logging
    from db.repo import Repo

    ap = argparse.ArgumentParser(description="Telegram alerts service")
    ap.add_argument("--find-chat-id", action="store_true",
                    help="list chats that messaged the bot and write a single private chat id into .env")
    args = ap.parse_args()
    settings = get_settings()
    if args.find_chat_id:
        if not settings.telegram_token:
            raise SystemExit("set TELEGRAM_TOKEN in .env first (from @BotFather)")
        chats = find_chat_ids(settings.telegram_token.get_secret_value())
        if not chats:
            raise SystemExit("no messages yet: open your bot in Telegram, send it 'hi', then run this again")
        for c in chats:
            print(f"chat id {c['id']}  ({c['type']}: {c['name']})")
        private = [c for c in chats if c["type"] == "private"]
        if len(private) == 1:
            env = Path(PROJECT_ROOT / ".env")
            text = env.read_text()
            line = f"TELEGRAM_CHAT_ID={private[0]['id']}"
            text = re.sub(r"(?m)^TELEGRAM_CHAT_ID=[^#\n]*", line + "   ", text) if "TELEGRAM_CHAT_ID=" in text \
                else text + line + "\n"
            env.write_text(text)
            print(f"wrote {line} to .env")
        return
    setup_logging("telegram", settings.log_dir)
    TelegramService(settings, Bus.from_url(settings.redis_url), Repo(settings.database_url)).run()


if __name__ == "__main__":
    main()


__all__ = ["HEARTBEAT_KEY", "STATE_KEY", "TELEGRAM_COMMANDS", "TelegramService", "format_daily_summary",
           "format_event", "format_levels_item", "format_status", "parse_command"]
