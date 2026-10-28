"""Telegram alerts and backup control (FR-24), run as its own process: `python -m bot.alerts`.

- relays bot events: trades opened/closed, approval requests (Yes/No buttons), mode changes, limit breaches,
  errors, start-up/reconnect notices; sends a daily summary;
- sends the trade plan (fresh zones with entry/SL/TP/size) on /plan, on a mode change and when a zone forms;
- accepts /status /plan /off /watch /approve /auto /closeall /help, ONLY from TELEGRAM_CHAT_ID; commands go over the
  same Redis bus as the dashboard, so the bot applies and audits them identically;
- conversation mode (OPENROUTER_API_KEY set): plain messages go to the assistant (bot/assistant.py); any action it
  proposes waits for the owner's Confirm button, then goes over the same bus;
- external watchdog: alerts when the bot heartbeat goes stale (a crashed bot cannot report itself) and when the bot
  is up but MT5 has been disconnected for minutes (the MT5 app was closed);
- economic calendar (FR-34): /news, a warning before each high-impact event on an enabled instrument;
- morning briefing (FR-35) at BRIEFING_UTC: sessions, today's news, each watched instrument's bias, levels and
  setups (weekends: markets that are open, i.e. crypto), with the charts of the two favourites;
- AI scanner (FR-36, /ai on|off, demo only): every AI_SCAN_MINUTES the AI reads each open market's chart; in Auto
  the bot trades its idea by itself, in Approve the idea comes with Yes/No (bot/ai_scanner.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from datetime import UTC, datetime, timedelta

from loguru import logger

from bot.analysis import chart_lines, forex_open, format_analysis, session_times
from bot.bus import HEARTBEAT_KEY, STATE_KEY, Bus, Command, CommandType, EventType
from bot.news import IMPACT_ICON, affected_symbols, format_calendar, pre_news_warnings

MODE_COMMANDS = {"off": "off", "watch": "watch", "approve": "approve", "auto": "auto"}
# Every command HELP advertises must be registered here (tests check it): a missing entry is silently ignored.
TELEGRAM_COMMANDS = ["status", "plan", "analyze", "analyse", "news", "briefing", "ai", "trade", "stop", "off",
                     "watch", "approve", "auto", "closeall", "report", "new", "help", "start"]
MT5_DOWN_ALERT_S = 120  # bot alive but MT5 disconnected this long -> "is the MT5 app open?"
BLOCKED_ALERT_WINDOW_S = 900  # the same symbol/reason is reported at most once per 15 minutes
HELP = ("/status - mode, equity, positions\n"
        "/plan - zones the bot is watching, with entry, SL, TP and size\n"
        "/analyze SYMBOL - chart, trend, levels, news and every strategy's verdict; a setup that triggers now "
        "comes with a Take-it button (Approve/Auto only)\n"
        "/news [hours] - economic calendar for your instruments (default 48 h)\n"
        "/briefing - the morning briefing now (sessions, news, each instrument's bias, levels and setups)\n"
        "/ai on|off - AI scanner (demo only): every hour it reads each open market; in Auto it trades its best idea "
        "itself, in Approve it asks Yes/No. Off after every restart. /ai alone shows the last scan\n"
        "/trade SYMBOL buy|sell [stop points] - one test trade through the bot's own pipeline (Approve: Yes/No "
        "first; Auto: sent at once; Off/Watch: refused); 1R target, closes after 30 min\n"
        "/stop - stop trading now (mode Off; open trades keep their SL/TP)\n"
        "/stop close - stop and close every bot position\n"
        "/off /watch /approve /auto - change mode\n"
        "/closeall - close every bot position (mode unchanged)\n"
        "/report [days] - performance PDF (default 7 days)\n"
        "/new - start a new conversation\n"
        "Approvals arrive with Yes/No buttons.\n"
        "Or just write, e.g. \"why no trade today?\", \"how did this week go?\", \"switch to watch\", "
        "\"turn on volume profile for EURUSD\". Anything that changes the bot waits for your Confirm button.")
TELEGRAM_TEXT_LIMIT = 4000


def chunks(text: str, size: int = TELEGRAM_TEXT_LIMIT) -> list[str]:
    """Split a long reply on line breaks into Telegram-sized messages."""
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > size:
            out.append(line[:size])
            line = line[size:]
        if len(cur) + len(line) > size:
            out.append(cur)
            cur = ""
        cur += line
    return [c for c in [*out, cur] if c.strip()] or [""]


# --------------------------------------------------------------------------- pure helpers (tested)


def parse_command(text: str, actor: str = "owner") -> Command | None:
    word = text.strip().split()[0].lstrip("/").split("@")[0].lower() if text.strip() else ""
    if word in MODE_COMMANDS:
        return Command(CommandType.SET_MODE, {"mode": MODE_COMMANDS[word], "reason": "telegram command"},
                       actor=actor, source="telegram")
    if word == "closeall":
        return Command(CommandType.CLOSE_ALL, {}, actor=actor, source="telegram")
    if word == "plan":
        return Command(CommandType.PLAN, {}, actor=actor, source="telegram")
    if word == "trade":
        args = text.strip().split()[1:]
        if len(args) < 2 or args[1].lower() not in ("buy", "sell"):
            return None  # usage is in HELP
        points = None
        if len(args) > 2:
            try:
                points = float(args[2])
            except ValueError:
                return None
            if points <= 0:
                return None
        return Command(CommandType.MANUAL_TRADE, {"symbol": args[0].upper(), "side": args[1].lower(),
                                                  "stop_points": points}, actor=actor, source="telegram")
    if word == "stop":
        args = [a.lower() for a in text.strip().split()[1:]]
        close = any(a in ("close", "all", "closeall") for a in args)
        return Command(CommandType.STOP, {"close_positions": close, "reason": "telegram /stop"}, actor=actor,
                       source="telegram")
    return None


def news_hours(text: str, default: float = 48) -> float:
    parts = text.strip().split()
    try:
        return max(1.0, min(168.0, float(parts[1]))) if len(parts) > 1 else default
    except ValueError:
        return default


def calendar_text(state: dict | None, now: datetime, tz: str, hours: float = 48) -> str:
    if not state:
        return "No state from the bot yet: the calendar comes from the bot (is it running?)."
    syms = sorted(set(state.get("enabled_symbols") or []) | set(state.get("watchlist") or []))
    return format_calendar(state.get("calendar") or [], now, tz, hours, state.get("news_guard"), syms)


class Mt5Watch:
    """Bot alive but MT5 disconnected for `after_s`: one alert, then one when it is back."""

    def __init__(self, after_s: float = MT5_DOWN_ALERT_S):
        self.after_s = after_s
        self.down_since: float | None = None
        self.alerted = False

    def check(self, state: dict | None, bot_alive: bool, now: float) -> str | None:
        if not bot_alive or not state:
            self.down_since, self.alerted = None, False  # the heartbeat alert covers a dead bot
            return None
        if state.get("connected"):
            back = self.alerted
            self.down_since, self.alerted = None, False
            return "💚 MT5 is connected again. The mode is unchanged if it was back within the grace period." \
                if back else None
        if self.down_since is None:
            self.down_since = now
        if not self.alerted and now - self.down_since >= self.after_s:
            self.alerted = True
            return (f"⚠️ MT5 has been disconnected for {(now - self.down_since) / 60:.0f} min while the bot runs. "
                    "Is the MT5 app open and logged in? The bot cannot trade or analyse until it is back.")
        return None


def briefing_text(state: dict | None, analyses: list[dict], now: datetime, tz: str) -> str:
    """The morning briefing: sessions, today's news, then one block per instrument (bias, levels, enabled plans,
    setups now)."""
    from zoneinfo import ZoneInfo

    local = ZoneInfo(tz)
    place = tz.split("/")[-1]
    st = state or {}
    lines = [f"☀️ Morning briefing {now.astimezone(local):%a %d %b, %H:%M} {place}"]
    if st:
        acc = st.get("account") or {}
        lines.append(f"Mode {str(st.get('mode', '?')).upper()} | MT5 "
                     f"{'connected' if st.get('connected') else 'DISCONNECTED'}"
                     + (f" | equity {acc['equity']:.2f} {acc.get('currency', '')}" if acc.get("equity") else ""))
    if forex_open(now):
        sess = [f"{x['name']} {datetime.fromisoformat(x['open_utc']).astimezone(local):%H:%M}-"
                f"{datetime.fromisoformat(x['close_utc']).astimezone(local):%H:%M}" for x in session_times(now)]
        lines.append(f"Sessions ({place}): " + ", ".join(sess))
    else:
        lines.append("Forex is closed for the weekend: only crypto trades.")
    syms = sorted(set(st.get("enabled_symbols") or []) | set(st.get("watchlist") or []))
    end = (now.astimezone(local) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    today = [e for e in st.get("calendar") or [] if e.get("impact") == "high"
             and now - timedelta(minutes=30) <= datetime.fromisoformat(e["time"]) < end]
    if today:
        lines.append("High-impact news today:")
        for e in today:
            t = datetime.fromisoformat(e["time"])
            pairs = affected_symbols(e["currency"], syms)
            lines.append(f"{IMPACT_ICON['high']} {t.astimezone(local):%H:%M} ({t.astimezone(UTC):%H:%M} UTC) "
                         f"{e['currency']} {e['title']}" + (f" → {', '.join(pairs)}" if pairs else ""))
    else:
        lines.append("No high-impact news today for your instruments.")
    for a in analyses:
        if a.get("error"):
            lines.append(f"\n{a.get('symbol')}: {a['error']}")
            continue
        if not a.get("market_open", True):
            continue
        tr = a.get("trend") or {}
        lines.append(f"\n{a['symbol']} {a['bid']:g}: bias {a['bias'].upper()} ("
                     + ", ".join(f"{tf} {t.get('bias')}" for tf, t in tr.items()) + ")")
        near = a.get("nearby") or {}
        up, dn = (near.get("above") or [None])[0], (near.get("below") or [None])[0]
        if up or dn:
            lines.append("  " + " | ".join(f"{lbl} {r['name']} {r['price']:g} ({r['distance_atr']:g} ATR)"
                                            for lbl, r in (("above:", up), ("below:", dn)) if r))
        for x in a.get("strategies") or []:
            if x.get("signal"):
                g = x["signal"]
                lines.append(f"  ✅ {x['strategy']} setup NOW: {g['side'].upper()} @ {g['entry']:g} SL {g['sl']:g} "
                             f"TP {g['tp']:g}" + ("" if x["enabled"] else " (not enabled on this pair)"))
            elif x.get("enabled"):
                plan = (x.get("plan") or [x.get("decision", "")])
                lines.append(f"  • {x['strategy']}: {plan[1] if len(plan) > 1 else plan[0]}")
    lines.append("\nAsk \"analyse gold\" (or /analyze XAUUSD) for the chart and an idea; /news for the calendar.")
    return "\n".join(lines)


def report_days(text: str, default: int = 7) -> int:
    parts = text.strip().split()
    try:
        return max(1, min(365, int(parts[1]))) if len(parts) > 1 else default
    except ValueError:
        return default


def _px(v) -> str:
    return f"{v:.5f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def format_event(ev: dict) -> tuple[str, list[tuple[str, str]] | None] | None:
    """Text (+ optional inline buttons [(label, callback_data)]) for a bus event; None = not alerted."""
    t, d = ev.get("type"), ev.get("data", {})
    if t == EventType.APPROVAL_REQUEST:
        mins = max(1, round((d.get("expires_in") or 60) / 60))
        text = (f"🟡 TRADE IDEA - approve?\n{d['side'].upper()} {d.get('volume')} lots {d['symbol']} "
                f"@ ~{_px(d['entry'])}\nSL {_px(d['sl'])} | TP {_px(d['tp'])}\n"
                f"Engine: {d.get('strategy', '?')}\nWhy: {d.get('reason', '')}\nRisk: {d.get('risk', '')}\n"
                f"Tap Yes within {mins} min (price is re-checked before sending).")
        return text, [("✅ Yes, trade", f"ap:{d['signal_id']}"), ("❌ No", f"rj:{d['signal_id']}")]
    if t == EventType.APPROVAL_RESOLVED:
        return f"Approval {d['signal_id']}: {d['result']}" + (f" by {d['by']}" if d.get("by") else ""), None
    if t == EventType.TRADE_OPENED:
        return (f"🟢 TRADE OPENED: {d['side'].upper()} {d['volume']} lots {d['symbol']} @ {_px(d['price'])}\n"
                f"SL {_px(d['sl'])} | TP {_px(d['tp'])} | ticket {d['ticket']}\n"
                f"Engine: {d.get('strategy', '?')}" + (f" | approved by {d['by']}" if d.get("by") else "")), None
    if t == EventType.TRADE_CLOSED:
        net = (d.get("profit") or 0) + (d.get("commission") or 0) + (d.get("swap") or 0)
        return (f"{'✅' if net >= 0 else '🔴'} CLOSED {d['symbol']} {d['side']} by {d['close_reason']} @ "
                f"{_px(d['close_price'])}: {net:+.2f} ({d.get('r_multiple', 0):+.2f}R)"), None
    if t == EventType.MODE_CHANGED:
        return (f"⚙️ Mode {d['from']} → {d['to'].upper()} by {d['actor']} via {d['source']}: "
                f"{d.get('reason') or ''}"), None
    if t == EventType.LIMIT_BREACH:
        return f"🛑 Fell back to OFF: {d['reason']}", None
    if t == EventType.ERROR:
        return f"⚠️ {d.get('component', 'bot')}: {d.get('message')}", None
    if t == EventType.SIGNAL_BLOCKED:
        if d.get("mode") not in ("approve", "auto"):
            return None  # Watch-mode guards are journal material, not alerts
        return (f"⛔ Signal not traded ({str(d.get('mode')).upper()}): {str(d.get('side', '')).upper()} "
                f"{d.get('symbol')} @ {_px(d.get('entry'))} ({d.get('strategy', '?')})\n{d.get('reason', '')}"), None
    if t == EventType.SESSION_ENDED:
        span = f"{d.get('start', '?')[:16]} -> {d.get('end', '?')[:16]} UTC"
        return f"⏹ Bot session ended ({span}). Report follows.", None
    if t == EventType.ALERT:
        return f"ℹ️ {d.get('title', '')}\n{d.get('message', '')}", None
    return None


def format_plan_item(item: dict, reason: str) -> str:  # zone engines
    """Caption for one symbol of a PLAN event: the fresh zones nearest to price with their planned levels."""
    head = "🆕 NEW ZONE" if reason == "new zone" else "📋 TRADE PLAN"
    lines = [f"{head} - {item['symbol']} ({item['strategy'].replace('_', ' ')}, {item['timeframe']})",
             f"Price {_px(item['bid'])} / {_px(item['ask'])} | ATR {_px(item['atr'])}"]
    zones = item.get("zones") or []
    if not zones:
        lines.append("No fresh zone right now: waiting for a new impulse candle.")
    for n, z in enumerate(zones[:3], 1):
        where = "below" if z["side"] == "buy" else "above"
        dist = f" ({z['distance_atr']:g} ATR {where} price)" if z.get("distance_atr") is not None else ""
        until = datetime.fromisoformat(z["valid_until"]).strftime("%a %H:%M")
        lines += [f"{n}) {z['side'].upper()} zone {_px(z['low'])} - {_px(z['high'])}{dist}",
                  f"   Entry ~{_px(z['entry'])} | SL {_px(z['sl'])} | TP {_px(z['tp'])} ({item['rr']:g}R)",
                  f"   ~{z['lots']:g} lots, risk {z['risk']:.2f} | valid to {until} UTC"
                  + ("" if z.get("trend_ok", True) else " | trend filter blocks it now")]
    if len(zones) > 3:
        lines.append(f"+{len(zones) - 3} more further away")
    how = "the first touch" if item.get("confirm") == "touch" else "a close back out of the zone"
    lines.append(f"Trades {item['session']} on {how}; in Approve mode you get Yes/No first.")
    return "\n".join(lines)


def format_levels_item(item: dict, reason: str) -> str:
    """Text for a level-based engine's plan (breakout, volume profile): what it is waiting for and its last check."""
    head = "📋 TRADE PLAN" if reason != "mode" else "📋 NOW WATCHING"
    lines = [f"{head} - {item['symbol']} ({item['strategy'].replace('_', ' ')}, {item['timeframe']})",
             f"Price {_px(item['bid'])} / {_px(item['ask'])}", *item.get("lines", [])]
    d = item.get("last_decision")
    if d:
        lines.append(f"Last check ({d['candle_utc']} UTC candle): {d['reason']}")
    lines.append("In Approve mode you get Yes/No before any order; in Auto it is sent.")
    return "\n".join(lines)


def format_status(state: dict | None, heartbeat_age: float | None) -> str:
    if not state:
        return "No state from the bot yet."
    lines = [f"Mode: {state['mode'].upper()}   MT5: {'connected' if state.get('connected') else 'DISCONNECTED'}",
             f"Heartbeat: {'none' if heartbeat_age is None else f'{heartbeat_age:.0f}s ago'}"]
    acc = state.get("account")
    if acc:
        today = state.get("today", {})
        lines.append(f"{acc['login']} ({acc['trade_mode']}): equity {acc['equity']:.2f} {acc['currency']}, "
                     f"today {today.get('pnl', 0):+.2f}")
    for p in state.get("positions", []):
        if p.get("ours"):
            lines.append(f"• {p['side']} {p['volume']} {p['symbol']} @ {p['price_open']} P&L {p['profit']:+.2f}")
    if state.get("connection_lost_for_s") is not None:
        lines.append(f"MT5 link lost {state['connection_lost_for_s']:.0f}s ago "
                     f"(mode kept for up to {state.get('connection_grace_s', 0)}s)")
    if state.get("pending_approvals"):
        lines.append(f"Pending approvals: {state['pending_approvals']}")
    if state.get("risk_missing"):
        lines.append("Risk settings not set: Approve/Auto disabled")
    lines.append(f"AI scanner: {'ON' if state.get('ai_auto') else 'off'} (/ai on|off)")
    return "\n".join(lines)


def format_daily_summary(metrics_live: dict, metrics_paper: dict, day: str) -> str:
    def line(name: str, m: dict) -> str:
        if not m.get("trades"):
            return f"{name}: no trades"
        unit = "" if m.get("units") == "money" else "R"
        return (f"{name}: {m['trades']} trades, win rate {m['win_rate'] * 100:.0f}%, "
                f"net {m['net_profit']:+.2f}{unit}, avg R {m.get('avg_r') or 0:+.2f}")

    return f"📊 Daily summary {day}\n{line('Live', metrics_live)}\n{line('Paper', metrics_paper)}"


# --------------------------------------------------------------------------- service


class TelegramService:
    def __init__(self, settings, bus: Bus, repo, summary_utc: str = "21:30", dedupe_s: float = 60):
        self.settings, self.bus, self.repo = settings, bus, repo
        self.chat_id = settings.telegram_chat_id
        self.summary_utc = summary_utc
        self.dedupe_s = dedupe_s
        self._recent: dict[str, float] = {}
        self.tz = getattr(settings, "display_tz", "Africa/Kampala")
        self.mt5_watch = Mt5Watch()
        from bot.assistant import build_assistant

        self.assistant = build_assistant(settings, bus, repo)  # None while OPENROUTER_API_KEY is empty
        self.scanner = None  # AI scanner (FR-36), built in run() once there is an app to send with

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

    async def send_trade_report(self, app, trade_id: int) -> None:
        from bot.reporting.live import trade_report

        try:
            pdf = await asyncio.to_thread(trade_report, self.repo, trade_id)
            await app.bot.send_document(chat_id=self.chat_id, document=pdf, filename=f"trade_{trade_id}.pdf",
                                        caption=f"Trade report #{trade_id} with your progress to date")
        except Exception as e:
            logger.error("trade report failed: {}", e)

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

    async def _command(self, cmd: Command) -> str:
        if not await asyncio.to_thread(self.bus.bot_online, self.settings.heartbeat_stale_s):
            return "Bot is offline (no heartbeat): command not sent."
        ack = await asyncio.to_thread(self.bus.send_command, cmd, 10.0)
        if ack is None:
            return "No answer from the bot (timeout)."
        return ("✅ " if ack.ok else "❌ ") + ack.message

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
        if q.message is None or q.message.chat.id != self.chat_id:
            await q.answer()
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

    async def analyze(self, symbol: str, timeout: float = 30.0) -> dict:
        """ANALYZE through the bot (the only MT5 user): the data, or {"error": ...}."""
        if not await asyncio.to_thread(self.bus.bot_online, self.settings.heartbeat_stale_s):
            return {"symbol": symbol, "error": "the bot is offline (no heartbeat)"}
        ack = await asyncio.to_thread(self.bus.send_command, Command(CommandType.ANALYZE, {"symbol": symbol},
                                                                     actor="telegram", source="telegram"), timeout)
        if ack is None:
            return {"symbol": symbol, "error": "no answer from the bot (timeout)"}
        return ack.data if ack.ok else {"symbol": symbol, "error": ack.message}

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

    async def send_plan(self, app, d: dict) -> None:
        items = d.get("items") or []
        if not items and d.get("reason") == "requested":
            await self.send(app, "📋 No strategy is enabled for any symbol.")
        for item in items:
            if item.get("kind") == "levels":
                await self.send_levels_plan(app, item, d.get("reason", "requested"))
                continue
            photo = None
            if item.get("chart"):
                from bot.reporting.charts import setup_png

                try:
                    photo = await asyncio.to_thread(
                        setup_png, item["chart"], f"{item['symbol']} {item['timeframe']} {item['strategy']}: "
                        f"fresh zones", zones=item["zones"][:3])
                except Exception as e:
                    logger.error("plan chart failed: {}", e)
            await self.send(app, format_plan_item(item, d.get("reason", "requested")), photo=photo)

    async def send_levels_plan(self, app, item: dict, reason: str) -> None:
        photo = None
        if item.get("chart"):
            from bot.reporting.charts import setup_png

            try:
                photo = await asyncio.to_thread(setup_png, item["chart"], f"{item['symbol']} {item['timeframe']} "
                                                f"{item['strategy']}: levels", lines=item.get("levels") or {})
            except Exception as e:
                logger.error("plan chart failed: {}", e)
        text = format_levels_item(item, reason)
        head = text.splitlines()[0]
        if photo is not None:  # the caption limit (1024) is too small for the plan: chart first, then the text
            await self.send(app, head, photo=photo, key=f"plan-chart:{item['symbol']}:{item['strategy']}:{time.time()}")
        await self.send(app, text)

    async def handle_event(self, app, ev: dict) -> None:
        d = ev.get("data", {})
        if ev.get("type") == EventType.PLAN:
            await self.send_plan(app, d)
            return
        out = format_event(ev)
        if out and ev.get("type") == EventType.SIGNAL_BLOCKED:
            await self.send(app, *out, key=f"blocked:{d.get('symbol')}:{d.get('reason')}",
                            window_s=BLOCKED_ALERT_WINDOW_S)
            return
        if out:
            photo = None
            if d.get("chart") and ev.get("type") in (EventType.APPROVAL_REQUEST, EventType.TRADE_OPENED):
                from bot.reporting.charts import setup_png

                try:
                    photo = await asyncio.to_thread(
                        setup_png, d["chart"], f"{d.get('symbol')} {d['chart'].get('timeframe', '')} "
                        f"{d.get('strategy', '')}", side=d.get("side"), entry=d.get("entry") or d.get("price"),
                        sl=d.get("sl"), tp=d.get("tp"))
                except Exception as e:
                    logger.error("chart failed: {}", e)
            await self.send(app, *out, photo=photo)
        if ev.get("type") == EventType.TRADE_CLOSED and d.get("trade_id"):
            await self.send_trade_report(app, int(d["trade_id"]))
        if ev.get("type") == EventType.SESSION_ENDED:
            start = datetime.fromisoformat(d["start"]) if d.get("start") else datetime.now(UTC)
            end = datetime.fromisoformat(d["end"]) if d.get("end") else datetime.now(UTC)
            await self.send_report(app, start, end, "Bot session report", "Bot session report")

    async def relay_events(self, app) -> None:
        import redis.asyncio as aioredis

        while True:
            r = None
            try:
                r = aioredis.from_url(self.settings.redis_url, decode_responses=True)
                ps = r.pubsub(ignore_subscribe_messages=True)
                await ps.subscribe(self.bus.event_channel)
                logger.info("relaying bot events to Telegram")
                while True:
                    msg = await ps.get_message(timeout=1.0)
                    if msg and msg.get("type") == "message":
                        try:
                            await self.handle_event(app, json.loads(msg["data"]))
                        except Exception as e:
                            logger.error("event handling failed: {}", e)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("event relay error, retrying in 5s: {}", e)
                await asyncio.sleep(5)
            finally:
                if r is not None:
                    with contextlib.suppress(Exception):
                        await r.aclose()

    async def watchdog(self, app, every_s: float = 10) -> None:
        stale = False
        while True:
            await asyncio.sleep(every_s)
            state = None
            try:
                age = await asyncio.to_thread(self.bus.heartbeat_age)
                state = await asyncio.to_thread(self.bus.read_state)
            except Exception as e:
                age = None
                logger.error("watchdog cannot read redis: {}", e)
            alive = age is not None and age <= self.settings.heartbeat_stale_s
            mt5 = self.mt5_watch.check(state, alive, time.time())
            if mt5:
                await self.send(app, mt5)
            for key, text in pre_news_warnings(state, datetime.now(UTC), self.tz):
                await self.send(app, text, key=key, window_s=3 * 3600)
            is_stale = age is None or age > self.settings.heartbeat_stale_s
            if is_stale and not stale:
                await self.send(app, "🚨 Bot heartbeat lost"
                                     f" ({'never seen' if age is None else f'{age:.0f}s'}). Positions keep their "
                                     "broker-side SL/TP; the bot will boot in Off when it restarts.")
            elif stale and not is_stale:
                await self.send(app, "💚 Bot heartbeat is back (mode Off after a restart).")
            stale = is_stale

    async def send_briefing(self, app) -> None:
        now = datetime.now(UTC)
        state = await asyncio.to_thread(self.bus.read_state)
        watch = list(getattr(self.settings, "watchlist_symbols", []))
        analyses = [await self.analyze(sym) for sym in watch]
        if not forex_open(now):
            analyses = [a for a in analyses if a.get("market_open")]
        for a in [a for a in analyses if not a.get("error")][:2]:  # the favourites' charts first
            photo = await self.analysis_png(a)
            if photo is not None:
                await self.send(app, f"{a['symbol']} M15 this morning: bias {a['bias']}", photo=photo,
                                key=f"briefing-chart:{a['symbol']}:{now:%Y%m%d}", window_s=3600)
        for part in chunks(briefing_text(state, analyses, now, self.tz)):
            await self.send(app, part, key=f"briefing:{now:%Y%m%d}:{part[:30]}", window_s=3600)

    async def briefing(self, app) -> None:
        hhmm = (getattr(self.settings, "briefing_utc", "") or "").strip()
        if not hhmm:
            return
        h, m = (int(x) for x in hhmm.split(":"))
        while True:
            now = datetime.now(UTC)
            nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            await asyncio.sleep((nxt - now).total_seconds())
            try:
                await self.send_briefing(app)
            except Exception as e:
                logger.error("briefing failed: {}", e)

    async def ai_command(self, text: str, user) -> str:
        """/ai on|off: switch the AI scanner in the bot (it refuses outside a demo account); /ai: status."""
        arg = (text.strip().split()[1:] or [""])[0].lower()
        if arg in ("on", "off"):
            if arg == "on" and self.scanner is None:
                return "The AI scanner needs OPENROUTER_API_KEY in .env (conversation mode)."
            actor = f"telegram:{user.username or user.id}" if user else "telegram"
            return await self._command(Command(CommandType.AI_AUTO, {"enabled": arg == "on"}, actor=actor,
                                               source="telegram"))
        state = await asyncio.to_thread(self.bus.read_state) or {}
        lines = [f"AI scanner: {'ON' if state.get('ai_auto') else 'off'}, mode {str(state.get('mode', '?')).upper()}, "
                 f"every {self.settings.ai_scan_minutes} min. /ai on | /ai off"]
        scan = await asyncio.to_thread(self.bus.read_ai_scan)
        if scan:
            lines.append(f"Last scan {datetime.fromisoformat(scan['at']):%H:%M} UTC:")
            lines += [f"• {sym}: {what}" for sym, what in (scan.get("results") or {}).items()]
        return "\n".join(lines)

    async def ai_scan(self, app) -> None:
        from bot.ai_scanner import next_scan

        every = max(15, int(self.settings.ai_scan_minutes))
        while True:
            now = datetime.now(UTC)
            await asyncio.sleep((next_scan(now, every) - now).total_seconds())
            try:
                state = await asyncio.to_thread(self.bus.read_state)
                if state and state.get("ai_auto") and state.get("mode") in ("approve", "auto"):
                    at = datetime.now(UTC)
                    results = await self.scanner.scan(at)
                    await asyncio.to_thread(self.bus.write_ai_scan, at, results)
            except Exception as e:
                logger.error("ai scan failed: {}", e)

    async def daily_summary(self, app) -> None:
        from bot.analytics.metrics import summarize

        h, m = (int(x) for x in self.summary_utc.split(":"))
        while True:
            now = datetime.now(UTC)
            nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            await asyncio.sleep((nxt - now).total_seconds())
            start = nxt.replace(hour=0, minute=0)
            try:
                live = await asyncio.to_thread(self.repo.trades_frame, kind="live", status="closed", start=start)
                paper = await asyncio.to_thread(self.repo.trades_frame, kind="paper", status="closed", start=start)
                await self.send(app, format_daily_summary(summarize(live), summarize(paper), f"{start:%Y-%m-%d}"))
                await self.send_report(app, start, nxt, "Daily report", f"Daily report {start:%Y-%m-%d}")
            except Exception as e:
                logger.error("daily summary failed: {}", e)

    def run(self) -> None:
        from telegram import Update
        from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

        if not self.settings.telegram_token or not self.chat_id:
            raise SystemExit("TELEGRAM_TOKEN and TELEGRAM_CHAT_ID must be set in .env")

        async def post_init(app) -> None:
            # keep strong references: unreferenced asyncio tasks can be garbage-collected mid-flight
            self._tasks = [asyncio.create_task(c) for c in (self.relay_events(app), self.watchdog(app),
                                                           self.daily_summary(app), self.briefing(app))]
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
                    read_state=lambda: asyncio.to_thread(self.bus.read_state), analyze=self.analyze,
                    chart=self.analysis_png, notify=notify,
                    command=lambda cmd: asyncio.to_thread(self.bus.send_command, cmd, 30.0))
                self._tasks.append(asyncio.create_task(self.ai_scan(app)))
            await self.send(app, "Telegram alerts online. /help for commands."
                            + (" Conversation mode on: just write." if self.assistant else ""))

        app = (Application.builder().token(self.settings.telegram_token.get_secret_value())
               .post_init(post_init).build())
        only_owner = filters.Chat(chat_id=self.chat_id)
        app.add_handler(CommandHandler(TELEGRAM_COMMANDS, self.on_command, filters=only_owner))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & only_owner, self.on_text))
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
