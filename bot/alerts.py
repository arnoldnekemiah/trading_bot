"""Telegram alerts and backup control (FR-24), run as its own process: `python -m bot.alerts`.

Files: bot/telegram_text.py (texts, buttons, parsing), bot/telegram_events.py (event relay),
bot/telegram_schedule.py (watchdog, briefing, AI scanner, daily summary, drift check); this module has the
service, its handlers and main().

- relays bot events: trades opened/closed, approval requests (Yes/No buttons), mode changes, limit breaches,
  errors, start-up/reconnect notices; sends a daily summary;
- sends the trade plan (fresh zones with entry/SL/TP/size) on /plan, on a mode change and when a zone forms;
- accepts /status /plan /off /watch /approve /auto /closeall /help, from TELEGRAM_CHAT_ID; commands go over the
  same Redis bus as the dashboard, so the bot applies and audits them identically;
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
import time
from datetime import UTC, datetime, timedelta

from loguru import logger

from bot.ai_scanner import entries_lines, limits_text
from bot.analysis import AI_RETIRED, ai_trading, chart_lines, format_analysis
from bot.bus import HEARTBEAT_KEY, OWNER_ACCOUNT, STATE_KEY, Bus, Command, CommandType
from bot.telegram_clients import CLIENT_COMMANDS, ClientsMixin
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
    PLAN_MAX_AGE_S,
    RESUME_VALID_S,
    TELEGRAM_COMMANDS,
    TELEGRAM_TEXT_LIMIT,
    Mt5Watch,
    briefing_text,
    calendar_text,
    chunks,
    event_stale,
    format_daily_summary,
    format_event,
    format_levels_item,
    format_plan_item,
    format_status,
    news_hours,
    parse_command,
    report_days,
    resume_buttons,
    resume_command,
)

# --------------------------------------------------------------------------- service


class TelegramService(EventsMixin, ScheduleMixin, ClientsMixin):
    def __init__(self, settings, bus: Bus, repo, summary_utc: str = "21:30", dedupe_s: float = 60):
        self.settings, self.bus, self.repo = settings, bus, repo
        self.chat_id = settings.telegram_chat_id
        if getattr(settings, "owner_username", None):  # shown as "Administrator" in every chat
            ADMIN_ACTORS.add(settings.owner_username)
        self.summary_utc = summary_utc
        self.dedupe_s = dedupe_s
        self._recent: dict[str, float] = {}
        self.tz = getattr(settings, "display_tz", "Africa/Kampala")
        self.mt5_watch = Mt5Watch()
        from bot.assistant import build_assistant

        self.assistant = build_assistant(settings, bus, repo)  # None while OPENROUTER_API_KEY is empty
        self.scanner = None  # AI scanner (FR-36), built in run() once there is an app to send with
        self.app = None  # the Telegram application, once running (late answers are sent with it)
        self._follow_ups: set[asyncio.Task] = set()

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
                   photo: bytes | None = None, key: str | None = None, window_s: float | None = None) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        if self._dupe(text, key, window_s):
            return
        markup = InlineKeyboardMarkup([[InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in buttons]]) \
            if buttons else None
        try:
            if photo is not None:
                await app.bot.send_photo(chat_id=self.chat_id, photo=photo, caption=text[:1024], reply_markup=markup)
            else:
                await app.bot.send_message(chat_id=self.chat_id, text=text, reply_markup=markup)
        except Exception as e:
            logger.error("telegram send failed: {}", e)
            if photo is not None:  # never lose an approval request because of the picture
                with contextlib.suppress(Exception):
                    await app.bot.send_message(chat_id=self.chat_id, text=text, reply_markup=markup)

    async def send_report(self, app, start: datetime, end: datetime, title: str, caption: str) -> None:
        """Build the performance PDF for [start, end] from the database and send it as a document."""
        from bot.reporting.live import period_report

        try:
            pdf = await asyncio.to_thread(period_report, self.repo, start, end, title)
            await app.bot.send_document(chat_id=self.chat_id, document=pdf, caption=caption[:1000],
                                        filename=f"{title.lower().replace(' ', '_')}_{end:%Y%m%d_%H%M}.pdf")
        except Exception as e:
            logger.error("report failed: {}", e)
            await self.send(app, f"⚠️ report failed: {e}")

    async def _command(self, cmd: Command, bus: Bus | None = None, follow_up: bool = True) -> str:
        """Send a command to the owner's bot (or to `bus`: a client account's bot) and return its answer."""
        bus = bus or self.bus
        if not await asyncio.to_thread(bus.bot_online, self.settings.heartbeat_stale_s):
            return "Bot is offline (no heartbeat): command not sent."
        ack = await asyncio.to_thread(bus.send_command, cmd, 10.0)
        if ack is None:
            if self.app is not None and follow_up:
                task = asyncio.create_task(self.late_answer(self.app, cmd))
                self._follow_ups.add(task)
                task.add_done_callback(self._follow_ups.discard)
            return f"No answer from the bot yet (timeout); its answer follows if it comes within {LATE_ACK_WAIT_S} s."
        return ("✅ " if ack.ok else "❌ ") + ack.message

    async def late_answer(self, app, cmd: Command, wait_s: float = LATE_ACK_WAIT_S) -> None:
        """A command that timed out may still have been carried out: report the bot's answer when it comes."""
        await asyncio.sleep(wait_s)
        ack = await asyncio.to_thread(self.bus.late_ack, cmd.id)
        what = cmd.type.value.replace("_", " ")
        if ack is None:
            await self.send(app, f"⚠️ Still no answer to {what}: check /status before repeating it.")
        else:
            await self.send(app, f"Late answer to {what}: " + ("✅ " if ack.ok else "❌ ") + ack.message)

    # handlers ------------------------------------------------------------------

    async def on_command(self, update, context) -> None:
        text = update.effective_message.text or ""
        word = text.strip().split()[0].lstrip("/").split("@")[0].lower()
        if word in ("help", "start"):
            off = "" if self.assistant else "\n(Conversation mode is off: OPENROUTER_API_KEY not set.)"
            await update.effective_message.reply_text(HELP + off)
            return
        if word == "new":
            if self.assistant:
                self.assistant.reset(update.effective_chat.id)
            await update.effective_message.reply_text("New conversation started.")
            return
        if word == "report":
            days = report_days(text)
            end = datetime.now(UTC)
            await update.effective_message.reply_text(f"Building the {days}-day report...")
            await self.send_report(context.application, end - timedelta(days=days), end, "Performance report",
                                   f"Performance report, last {days} day(s)")
            return
        if word in ("analyze", "analyse"):
            parts = text.strip().split()
            if len(parts) < 2:
                await update.effective_message.reply_text("Usage: /analyze XAUUSD")
                return
            await self.send_analysis(context.application, parts[1].upper().replace("/", ""))
            return
        if word == "briefing":
            await update.effective_message.reply_text("Preparing the briefing...")
            await self.send_briefing(context.application)
            return
        if word == "news":
            state = await asyncio.to_thread(self.bus.read_state)
            for part in chunks(calendar_text(state, datetime.now(UTC), self.tz, news_hours(text))):
                await update.effective_message.reply_text(part)
            return
        if word == "ai":
            await update.effective_message.reply_text(await self.ai_command(text, update.effective_user))
            return
        if word == "scalp":
            answer, buttons = await self.scalp_command(text)
            await self.send(context.application, answer, buttons=buttons, key=f"scalp:{time.time()}")
            return
        if word == "status":
            state = await asyncio.to_thread(self.bus.read_state)
            age = await asyncio.to_thread(self.bus.heartbeat_age)
            await update.effective_message.reply_text(format_status(state, age))
            return
        cmd = parse_command(text, actor=f"telegram:{update.effective_user.username or update.effective_user.id}")
        if cmd is None:
            await update.effective_message.reply_text(HELP)
            return
        await update.effective_message.reply_text(await self._command(cmd))

    async def on_text(self, update, context) -> None:
        """A plain message: the assistant answers; a proposed action gets Confirm / Cancel buttons."""
        msg = update.effective_message
        if self.assistant is None:
            await msg.reply_text("Conversation mode is off (OPENROUTER_API_KEY is not set). Commands work: /help")
            return
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        from telegram.constants import ChatAction

        user = update.effective_user
        actor = f"telegram:{user.username or user.id}" if user else "telegram"
        typing = asyncio.create_task(self._typing(context.bot, update.effective_chat.id, ChatAction.TYPING))
        try:
            reply = await self.assistant.reply(update.effective_chat.id, msg.text or "", actor)
        finally:
            typing.cancel()
        for caption, png in reply.photos:
            with contextlib.suppress(Exception):
                await msg.reply_photo(photo=png, caption=caption[:1024])
        parts = chunks(reply.text)
        for part in parts[:-1]:
            await msg.reply_text(part)
        markup = None
        if reply.pending is not None:
            parts[-1] = f"{parts[-1]}\n\n👉 {reply.pending.summary}?".strip()
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Confirm", callback_data=f"cf:{reply.pending.id}"),
                                            InlineKeyboardButton("❌ Cancel", callback_data=f"cx:{reply.pending.id}")]])
        await msg.reply_text(parts[-1], reply_markup=markup)

    @staticmethod
    async def _typing(bot, chat_id: int, action) -> None:
        with contextlib.suppress(Exception):
            while True:
                await bot.send_chat_action(chat_id=chat_id, action=action)
                await asyncio.sleep(4)

    async def on_button(self, update, context) -> None:
        q = update.callback_query
        if q.message is None:
            await q.answer()
            return
        if q.message.chat.id != self.chat_id:  # a client's chat: only its own accounts (bot/telegram_clients.py)
            await self.on_client_button(update, context)
            return
        kind, _, sid = (q.data or "").partition(":")
        if kind in ("cf", "cx") and sid and self.assistant is not None:
            actor = f"telegram:{q.from_user.username or q.from_user.id}"
            result = (await self.assistant.confirm(q.message.chat.id, sid, actor) if kind == "cf"
                      else self.assistant.cancel(q.message.chat.id, sid))
            await q.answer(result[:190])
            with contextlib.suppress(Exception):
                await q.edit_message_text(f"{q.message.text}\n\n{result}"[:TELEGRAM_TEXT_LIMIT])
            return
        if kind in ("ai", "ax") and sid and self.scanner is not None:  # Yes/No on an AI scanner idea
            actor = f"telegram:{q.from_user.username or q.from_user.id}"
            result = await self.scanner.resolve(sid, kind == "ai", actor)
            await q.answer(result[:190])
            with contextlib.suppress(Exception):
                if q.message.caption is not None:
                    await q.edit_message_caption(f"{q.message.caption}\n\n{result}"[:1024])
                else:
                    await q.edit_message_text(f"{q.message.text}\n\n{result}"[:TELEGRAM_TEXT_LIMIT])
            return
        if kind in ("sc", "sx"):  # Confirm/Cancel a scalping switch (FR-43/52): sc:strategy:SYMBOL:1|0
            result = await self.scalp_confirm(sid, q.from_user) if kind == "sc" else "Cancelled: nothing changed."
            await q.answer(result[:190])
            with contextlib.suppress(Exception):
                await q.edit_message_text(f"{q.message.text}\n\n{result}"[:TELEGRAM_TEXT_LIMIT])
            return
        if kind == "rs" and sid:  # resume the owner's last choice after a restart: rs:<mode|ai>:<boot time>
            cmd, why = resume_command(sid, f"telegram:{q.from_user.username or q.from_user.id}", time.time())
            result = why if cmd is None else await self._command(cmd)
            await q.answer(result[:190])
            with contextlib.suppress(Exception):
                await q.edit_message_text(f"{q.message.text}\n\n{result}"[:TELEGRAM_TEXT_LIMIT])
            return
        if kind == "so" and sid:  # switch off a drifting strategy/pair (daily drift check): so:strategy:SYMBOL
            strategy, _, symbol = sid.partition(":")
            actor = f"telegram:{q.from_user.username or q.from_user.id}"
            result = await self._command(Command(CommandType.SET_SWITCH, {"strategy": strategy, "symbol": symbol,
                                                                          "enabled": False}, actor=actor,
                                                 source="telegram"))
            await q.answer(result[:190])
            with contextlib.suppress(Exception):
                await q.edit_message_text(f"{q.message.text}\n\n{result}"[:TELEGRAM_TEXT_LIMIT])
            return
        if kind == "ts" and sid:  # take a rule setup from /analyze: ts:SYMBOL:strategy
            symbol, _, strategy = sid.partition(":")
            actor = f"telegram:{q.from_user.username or q.from_user.id}"
            result = await self._command(Command(CommandType.EXECUTE_SETUP, {"symbol": symbol, "strategy": strategy},
                                                 actor=actor, source="telegram"))
            await q.answer(result[:190])
            with contextlib.suppress(Exception):
                if q.message.caption is not None:
                    await q.edit_message_caption(f"{q.message.caption}\n\n{result}"[:1024])
                else:
                    await q.edit_message_text(f"{q.message.text}\n\n{result}"[:TELEGRAM_TEXT_LIMIT])
            return
        if kind not in ("ap", "rj") or not sid:
            await q.answer()
            return
        cmd = Command(CommandType.APPROVE if kind == "ap" else CommandType.REJECT, {"signal_id": sid},
                      actor=f"telegram:{q.from_user.username or q.from_user.id}", source="telegram")
        result = await self._command(cmd)
        await q.answer(result[:190])
        with contextlib.suppress(Exception):  # message may be too old to edit
            if q.message.caption is not None:
                await q.edit_message_caption(f"{q.message.caption}\n\n{result}"[:1024])
            else:
                await q.edit_message_text(f"{q.message.text}\n\n{result}")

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
        return ack.data if ack.ok else {"symbol": symbol, "error": ack.message}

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

    async def send_analysis(self, app, symbol: str) -> None:
        a = await self.analyze(symbol)
        text = format_analysis(a)
        photo = await self.analysis_png(a)
        if photo is not None:
            await self.send(app, text.splitlines()[0], photo=photo, key=f"analysis-chart:{symbol}:{time.time()}")
        buttons = [(f"✅ Take {s['strategy'].replace('_', ' ')} {s['signal']['side']}",
                    f"ts:{a['symbol']}:{s['strategy']}") for s in a.get("strategies") or [] if s.get("signal")]
        parts = chunks(text)
        for part in parts[:-1]:
            await self.send(app, part, key=f"analysis:{symbol}:{time.time()}:{part[:20]}")
        await self.send(app, parts[-1], buttons=buttons[:2] or None, key=f"analysis:{symbol}:{time.time()}")

    # background tasks ------------------------------------------------------------

    async def scalp_command(self, text: str) -> tuple[str, list[tuple[str, str]] | None]:
        """/scalp: every option's state and lab verdict; /scalp gold|btc fade|btc breakout on|off: what the switch
        will do, with Confirm/Cancel buttons (the change is saved only from the button)."""
        from bot import scalping

        targets, enabled, err = scalping.parse_request(text)
        if err:
            return err, None
        rows = await asyncio.to_thread(scalping.status, self.repo, self.bus, self.settings.config_dir)
        if enabled is None:
            return scalping.format_status(rows), None
        wanted = {(o["strategy"], o["symbol"]) for o in targets}
        rows = [r for r in rows if (r["strategy"], r["symbol"]) in wanted]
        buttons = [(f"Confirm: {r['key']} {'on' if enabled else 'off'}",
                    f"sc:{r['strategy']}:{r['symbol']}:{int(enabled)}") for r in rows] + [("Cancel", "sx:0")]
        return scalping.confirm_text(rows, enabled), buttons

    async def scalp_confirm(self, sid: str, user) -> str:
        """The Confirm button: save the new config version, then ask the bot to reload it."""
        from bot import scalping
        from bot.strategy_admin import ConfigChangeRefused

        strategy, symbol, flag = (sid.split(":") + ["", ""])[:3]
        actor = f"telegram:{user.username or user.id}" if user else "telegram"
        try:
            version, note = await asyncio.to_thread(scalping.set_scalping, self.repo, strategy, symbol, flag == "1",
                                                    config_dir=self.settings.config_dir, actor=actor,
                                                    source="telegram")
        except (ValueError, ConfigChangeRefused) as e:
            return f"❌ Not changed: {e}"
        saved = (f"✅ {strategy} v{version} saved: {symbol} {'on' if flag == '1' else 'off'}"
                 + (f" ({note})." if note else "."))
        reload = Command(CommandType.RELOAD_CONFIG, {}, actor=actor, source="telegram")
        return saved + " " + await self._command(reload, follow_up=False)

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

            rows = await asyncio.to_thread(ai_scorecard_from_repo, self.repo, datetime.now(UTC))
            lines += ["", format_ai_scorecard(rows)]
        except Exception as e:
            logger.error("ai scorecard failed: {}", e)
        return "\n".join(lines)

    def run(self) -> None:
        from telegram import Update
        from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

        if not self.settings.telegram_token or not self.chat_id:
            raise SystemExit("TELEGRAM_TOKEN and TELEGRAM_CHAT_ID must be set in .env")

        async def post_init(app) -> None:
            self.app = app
            try:  # Telegram gave the bot's name at initialize (getMe): the dashboards' link and QR code use it
                await asyncio.to_thread(self.bus.write_telegram_bot, app.bot.username)
            except Exception as e:
                logger.error("could not publish the bot's Telegram name: {}", e)
            # keep strong references: unreferenced asyncio tasks can be garbage-collected mid-flight
            self._tasks = [asyncio.create_task(c) for c in (self.relay_events(app), self.watchdog(app),
                                                           self.daily_summary(app), self.briefing(app),
                                                           self.relay_clients(app))]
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
                    self._tasks.append(asyncio.create_task(self.ai_scan(app)))
            await self.send(app, "Telegram alerts online. /help for commands."
                            + (" Conversation mode on: just write." if self.assistant else ""))

        app = (Application.builder().token(self.settings.telegram_token.get_secret_value())
               .post_init(post_init).build())
        only_owner = filters.Chat(chat_id=self.chat_id)
        app.add_handler(CommandHandler(TELEGRAM_COMMANDS, self.on_command, filters=only_owner))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & only_owner, self.on_text))
        app.add_handler(CommandHandler(CLIENT_COMMANDS, self.on_client_command, filters=~only_owner))
        app.add_handler(MessageHandler(filters.TEXT & ~only_owner, self.on_client_command))  # anything else: help
        app.add_handler(CallbackQueryHandler(self.on_button))
        logger.info("telegram service starting for chat {}", self.chat_id)
        app.run_polling(allowed_updates=Update.ALL_TYPES)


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
