"""Telegram texts, buttons and command parsing (FR-24): pure functions, tested without Telegram.

The service (bot/alerts.py) sends what these build; they read only the bot's state and events.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from bot.analysis import AI_RETIRED, ai_trading, forex_open, session_times
from bot.bus import Command, CommandType, EventType
from bot.news import IMPACT_ICON, affected_symbols, format_calendar

MODE_COMMANDS = {"off": "off", "watch": "watch", "approve": "approve", "auto": "auto"}
# Every command HELP advertises must be registered here (tests check it): a missing entry is silently ignored.
TELEGRAM_COMMANDS = ["status", "plan", "analyze", "analyse", "news", "briefing", "ai", "scalp", "trade", "stop",
                     "off", "watch", "approve", "auto", "closeall", "report", "new", "help", "start", "whoami"]
MT5_DOWN_ALERT_S = 120  # bot alive but MT5 disconnected this long -> "is the MT5 app open?"
BLOCKED_ALERT_WINDOW_S = 900  # the same symbol/reason is reported at most once per 15 minutes
EVENT_CONSUMER = "telegram"  # this service's cursor on the bot's event stream
EVENT_MAX_AGE_S = 6 * 3600  # after a long outage, older events are dropped instead of flooding the chat
PLAN_MAX_AGE_S = 900  # a trade plan older than this is stale (its zones and prices have moved on)
LATE_ACK_WAIT_S = 30  # a command that timed out: look for the bot's answer again after this long
RESUME_VALID_S = 12 * 3600  # a "Resume" button from a restart works this long (an old button never resumes)
MAX_SEND_TRIES = 5  # an event whose message fails for a passing reason is tried this many times, then dropped
# The command menu Telegram shows when "/" is typed (set at start, FR-55), and the source of /help: one list.
# each entry: (command, its arguments if any, what it does)
OWNER_MENU = [
    ("status", "", "mode, why it is Off, equity, positions"),
    ("stop", "", "stop trading now (mode Off); /stop close also closes every bot position (asks to Confirm)"),
    ("off", "", "mode Off"), ("watch", "", "mode Watch: paper trades only"),
    ("approve", "", "mode Approve: each trade asks Yes or No"),
    ("auto", "", "mode Auto: orders are sent without asking (asks to Confirm)"),
    ("closeall", "", "close every bot position; the mode stays (asks to Confirm)"),
    ("plan", "", "zones the bot is watching, with entry, SL, TP and size"),
    ("analyze", "SYMBOL", "chart, trend, levels, news and every strategy's verdict; a setup that triggers now comes "
                          "with a Take button (Approve/Auto only; it asks to Confirm)"),
    ("news", "[hours]", "economic calendar for your instruments (default 48 h)"),
    ("briefing", "", "the morning briefing now (sessions, news, each instrument's bias, levels and setups)"),
    ("scalp", "", "scalping options and their lab verdicts; /scalp gold on|off, /scalp btc fade on|off, /scalp btc "
                  "breakout on|off switch one (asks to Confirm; BTCUSD is the one crypto pair, your account only)"),
    ("trade", "SYMBOL buy|sell [stop points]", "one test trade through the bot's own pipeline (asks to Confirm; "
                                               "then Approve: Yes/No, Auto: sent, Off/Watch: refused); 1R target, "
                                               "closes after 30 min"),
    ("report", "[days]", "performance PDF (default 7 days)"),
    ("new", "", "start a new conversation"),
    ("whoami", "", "your Telegram user id (TELEGRAM_ADMIN_IDS limits who may control the bot)"),
    ("help", "", "this list"),
]


def menu_lines(menu: list[tuple[str, str, str]]) -> str:
    return "\n".join(f"/{c}{' ' + a if a else ''} - {d}" for c, a, d in menu)


def menu_commands(menu: list[tuple[str, str, str]]) -> list[tuple[str, str]]:
    """(command, description of at most 256 characters) for Telegram's "/" menu."""
    return [(c, (f"{a}: {d}" if a else d)[:256]) for c, a, d in menu]


HELP = (menu_lines(OWNER_MENU) + "\n\n"
        "What adds risk or closes trades asks you to Confirm first, with buttons that expire after a few minutes; "
        "what only reduces risk (Off, Watch, Stop) is carried out at once. Trade ideas in Approve arrive with Yes / "
        "No buttons.\n"
        "Or just write, e.g. \"why is it off?\", \"how did this week go?\", \"switch to watch\", \"turn on volume "
        "profile for EURUSD\". Anything the chat proposes waits for your Confirm button (or type yes / no).\n"
        "AI trading is retired: the bot trades its rule strategies only; /analyze and the chat still read the "
        "charts.")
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


# --------------------------------------------------------------------------- sending helpers


class RetryLater(Exception):
    """A message could not be sent for a passing reason (network, flood wait): the same event is tried again."""

    def __init__(self, delay: float = 5.0):
        super().__init__(f"retry in {delay:g} s")
        self.delay = delay


def keyboard(buttons: list[tuple[str, str]] | None):
    """Inline buttons: two short ones side by side (Confirm / Cancel, Yes / No), more than two one per row."""
    if not buttons:
        return None
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    made = [InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in buttons]
    return InlineKeyboardMarkup([made] if len(made) <= 2 else [[b] for b in made])


def passing_failure(e: Exception) -> float | None:
    """Seconds to wait before a failed send is tried again when the failure passes by itself (the network, a flood
    wait); None when repeating cannot help (a bad request, a chat that blocked the bot)."""
    from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut

    if isinstance(e, RetryAfter):
        wait = e.retry_after
        return float(wait.total_seconds() if hasattr(wait, "total_seconds") else wait) + 1.0
    if isinstance(e, BadRequest):
        return None
    return 5.0 if isinstance(e, TimedOut | NetworkError) else None


def actor_for(user) -> str:
    """The audit actor of a Telegram user (the actor columns hold 40 characters)."""
    if user is None:
        return "telegram"
    return f"telegram:{getattr(user, 'username', None) or getattr(user, 'id', '')}"[:40]


YES_WORDS = frozenset({"yes", "y", "ok", "okay", "confirm", "do it", "go ahead"})
NO_WORDS = frozenset({"no", "n", "cancel", "don't", "dont", "stop it"})
STOP_WORDS = {"stop": "/stop", "off": "/off"}  # typed without the slash: carried out, never sent to the assistant


def shortcut(text: str) -> tuple[str, str] | None:
    """("stop"|"yes"|"no", detail) for a plain message that is exactly one of the words handled in code, else None.
    "stop" and "off" are commands however they are typed; "yes" and "no" answer the proposal just shown."""
    word = " ".join(text.strip().lower().rstrip(".!").split())
    if word in STOP_WORDS:
        return "stop", STOP_WORDS[word]
    if word in YES_WORDS:
        return "yes", word
    if word in NO_WORDS:
        return "no", word
    return None


def command_word(text: str) -> str:
    return text.strip().split()[0].lstrip("/").split("@")[0].lower() if text.strip() else ""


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
    return format_calendar(state.get("calendar") or [], now, tz, hours, state.get("news_guard"), syms,
                           status=state.get("news_status"))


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
        lines.append("Forex is closed for the weekend: no trades until it reopens (the bot does not trade crypto).")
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


# audit actors that are the administrator (shown as "Administrator"); the Telegram service adds OWNER_USERNAME
ADMIN_ACTORS = {"owner"}


def who(actor) -> str:
    """An audit actor as people read it: the administrator's login (also via Telegram) becomes "Administrator"."""
    a = str(actor or "")
    base = a.split(":", 1)[1] if a.startswith("telegram:") else a
    return "Administrator" if base in ADMIN_ACTORS else a


def _px(v) -> str:
    return f"{v:.5f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def approval_resolved_text(d: dict) -> str:
    """What became of a trade idea, naming the trade: "Trade idea BUY EURUSD expired: nobody answered in time."."""
    name = (f"{str(d.get('side', '')).upper()} {d['symbol']}".strip() if d.get("symbol")
            else f"#{d.get('signal_id', '?')}")
    by = f" by {who(d['by'])}" if d.get("by") else ""
    result = d.get("result")
    if result == "expired":
        return f"⌛ Trade idea {name} expired: nobody answered in time. Nothing was sent."
    if result == "failed":
        return f"❌ Trade idea {name}: Yes{by}, but the order failed (the reason follows)."
    if result == "sent":
        return f"Trade idea {name}: Yes{by}, order sent."
    if result == "rejected":
        return f"Trade idea {name}: No{by}. Nothing was sent."
    return f"Trade idea {name}: {result}{by}"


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
        return approval_resolved_text(d), None
    if t == EventType.TRADE_OPENED:
        return (f"🟢 TRADE OPENED: {d['side'].upper()} {d['volume']} lots {d['symbol']} @ {_px(d['price'])}\n"
                f"SL {_px(d['sl'])} | TP {_px(d['tp'])} | ticket {d['ticket']}\n"
                f"Engine: {d.get('strategy', '?')}" + (f" | approved by {who(d['by'])}" if d.get("by") else "")), None
    if t == EventType.TRADE_CLOSED:
        net = (d.get("profit") or 0) + (d.get("commission") or 0) + (d.get("swap") or 0)
        return (f"{'✅' if net >= 0 else '🔴'} CLOSED {d['symbol']} {d['side']} by {d['close_reason']} @ "
                f"{_px(d['close_price'])}: {net:+.2f} ({d.get('r_multiple', 0):+.2f}R)"), None
    if t == EventType.MODE_CHANGED:
        return (f"⚙️ Mode {d['from']} → {d['to'].upper()} by {who(d['actor'])} via {d['source']}: "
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
        return f"ℹ️ {d.get('title', '')}\n{d.get('message', '')}", resume_buttons(d.get("resume"))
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


def _hhmm(iso: str | None) -> str:
    try:
        return f"{datetime.fromisoformat(str(iso)).astimezone(UTC):%H:%M} UTC"
    except (TypeError, ValueError):
        return "?"


def off_reason_lines(state: dict) -> list[str]:
    """Why the bot is Off, from its published state (FR-55): since when, the reason, and who or what switched it.
    After a restart also what was in force before it; and what the bot still does while Off."""
    why = state.get("off_reason")
    if state.get("mode") != "off" or not why:
        return []
    reason = str(why.get("reason") or "").strip()
    if why.get("source") == "boot":
        line = f"Off since {_hhmm(why.get('at'))}: the bot restarted (it always starts in Off)"
        before = why.get("before_restart")
        if before:
            line += (f". Before that: {str(before.get('to', '?')).upper()}"
                     + (f", {before['reason']}" if before.get("reason") else ""))
    elif why.get("forced"):
        line = f"Off since {_hhmm(why.get('at'))}: the bot switched itself off: {reason or 'no reason recorded'}"
    else:
        line = (f"Off since {_hhmm(why.get('at'))}: switched off by {who(why.get('by'))} via "
                f"{why.get('source', '?')}" + (f" ({reason})" if reason else ""))
    out = [line]
    managing = state.get("managing_in_off")
    if managing:
        nxt = f"; next time exit {_hhmm(managing['next_time_exit'])}" if managing.get("next_time_exit") else ""
        out.append(f"Still managing {managing.get('positions', 0)} open bot trade(s): time exits and stop moves"
                   f"{nxt}. Nothing new is opened.")
    return out


def format_status(state: dict | None, heartbeat_age: float | None, stale_s: float = 20.0,
                  now: float | None = None) -> str:
    """/status. A stopped bot's last state stays in Redis: when the bot is not running the text says so first,
    with how old the numbers are, instead of showing them as the present (FR-55)."""
    if not state:
        return "No state from the bot yet."
    seen = "never" if heartbeat_age is None else f"{heartbeat_age:.0f}s ago"
    lines = [f"Mode: {state['mode'].upper()}   MT5: {'connected' if state.get('connected') else 'DISCONNECTED'}",
             f"Bot last seen: {seen}"]
    if heartbeat_age is None or heartbeat_age > stale_s:
        age = None
        if state.get("ts"):
            age = max(0.0, (now if now is not None else datetime.now(UTC).timestamp()) - float(state["ts"]))
        old = "" if age is None else (f" These numbers are {age / 60:.0f} min old." if age >= 90
                                      else f" These numbers are {age:.0f} s old.")
        lines.insert(0, f"⚠️ The bot is NOT running.{old} A restarted bot starts in Off; open trades keep their "
                        "SL/TP at the broker.")
    lines += off_reason_lines(state)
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
    for r in state.get("close_retrying") or []:
        lines.append(f"Still trying: {r.get('what')} ({r.get('attempts', 0)} failed attempt(s): "
                     f"{r.get('last_error')})")
    if state.get("spread_paused"):
        lines.append("Entries paused for a wide spread: " + ", ".join(sorted(state["spread_paused"])))
    lines.append(f"AI scanner: {'ON' if state.get('ai_auto') else 'off'} (/ai on|off)" if ai_trading() else
                 "AI trading: retired (rule strategies only)")
    return "\n".join(lines)


def format_daily_summary(metrics_live: dict, metrics_paper: dict, day: str) -> str:
    def line(name: str, m: dict) -> str:
        if not m.get("trades"):
            return f"{name}: no trades"
        unit = "" if m.get("units") == "money" else "R"
        return (f"{name}: {m['trades']} trades, win rate {m['win_rate'] * 100:.0f}%, "
                f"net {m['net_profit']:+.2f}{unit}, avg R {m.get('avg_r') or 0:+.2f}")

    return f"📊 Daily summary {day}\n{line('Live', metrics_live)}\n{line('Paper', metrics_paper)}"


def resume_buttons(resume: dict | None) -> list[tuple[str, str]] | None:
    """Buttons that restore the owner's last choice after a restart (rs:<what>:<boot time>)."""
    if not resume or not resume.get("mode"):
        return None
    at = int(float(resume.get("at") or 0))
    out = [(f"▶️ Resume {resume['mode'].upper()}", f"rs:{resume['mode']}:{at}")]
    if resume.get("ai_auto") and ai_trading():
        out.append(("🤖 AI scanner on", f"rs:ai:{at}"))
    return out


def resume_command(data: str, actor: str, now: float) -> tuple[Command | None, str]:
    """(command, '') for a Resume tap, or (None, why not). The tap is the owner's own mode change."""
    what, _, at = data.partition(":")
    try:
        age = now - float(at)
    except ValueError:
        return None, "Unreadable button."
    if age > RESUME_VALID_S:
        return None, "This resume button has expired: use /status, then /watch, /approve or /auto."
    if what == "ai":
        if not ai_trading():
            return None, f"{AI_RETIRED}."
        return Command(CommandType.AI_AUTO, {"enabled": True}, actor=actor, source="telegram"), ""
    if what in ("watch", "approve", "auto"):
        return Command(CommandType.SET_MODE, {"mode": what, "reason": "resumed after a restart"}, actor=actor,
                       source="telegram"), ""
    return None, "Unknown button."


def event_stale(ev: dict, now: float) -> str | None:
    """Why a stream event read after an outage is no longer worth sending, else None."""
    age = now - float(ev.get("ts") or now)
    if age > EVENT_MAX_AGE_S:
        return f"{age / 3600:.1f} h old"
    if ev.get("type") == EventType.APPROVAL_REQUEST and age > float((ev.get("data") or {}).get("expires_in") or 0):
        return "its approval window has passed"
    if ev.get("type") == EventType.PLAN and age > PLAN_MAX_AGE_S:
        return f"plan {age / 60:.0f} min old"
    return None
