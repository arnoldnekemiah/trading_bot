"""Telegram alerts and backup control (FR-24), run as its own process: `python -m bot.alerts`.

- relays bot events: trades opened/closed, approval requests (Yes/No buttons), mode changes, limit breaches,
  errors, start-up/reconnect notices; sends a daily summary;
- accepts /status /off /watch /approve /auto /closeall /help, ONLY from TELEGRAM_CHAT_ID; commands go over the
  same Redis bus as the dashboard, so the bot applies and audits them identically;
- external watchdog: alerts when the bot heartbeat goes stale (a crashed bot cannot report itself).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from datetime import UTC, datetime, timedelta

from loguru import logger

from bot.bus import EVENT_CHANNEL, HEARTBEAT_KEY, STATE_KEY, Bus, Command, CommandType, EventType

MODE_COMMANDS = {"off": "off", "watch": "watch", "approve": "approve", "auto": "auto"}
HELP = ("/status - mode, equity, positions\n/off /watch /approve /auto - change mode\n"
        "/closeall - close every bot position\nApprovals arrive with Yes/No buttons.")


# --------------------------------------------------------------------------- pure helpers (tested)


def parse_command(text: str, actor: str = "owner") -> Command | None:
    word = text.strip().split()[0].lstrip("/").split("@")[0].lower() if text.strip() else ""
    if word in MODE_COMMANDS:
        return Command(CommandType.SET_MODE, {"mode": MODE_COMMANDS[word], "reason": "telegram command"},
                       actor=actor, source="telegram")
    if word == "closeall":
        return Command(CommandType.CLOSE_ALL, {}, actor=actor, source="telegram")
    return None


def _px(v) -> str:
    return f"{v:.5f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def format_event(ev: dict) -> tuple[str, list[tuple[str, str]] | None] | None:
    """Text (+ optional inline buttons [(label, callback_data)]) for a bus event; None = not alerted."""
    t, d = ev.get("type"), ev.get("data", {})
    if t == EventType.APPROVAL_REQUEST:
        text = (f"🟡 APPROVE? {d['side'].upper()} {d.get('volume')} {d['symbol']} @ {_px(d['entry'])}\n"
                f"SL {_px(d['sl'])}  TP {_px(d['tp'])}\n{d.get('reason', '')}\n{d.get('risk', '')}\n"
                f"Expires in {d.get('expires_in', 60)}s")
        return text, [("✅ Yes", f"ap:{d['signal_id']}"), ("❌ No", f"rj:{d['signal_id']}")]
    if t == EventType.APPROVAL_RESOLVED:
        return f"Approval {d['signal_id']}: {d['result']}" + (f" by {d['by']}" if d.get("by") else ""), None
    if t == EventType.TRADE_OPENED:
        return (f"🟢 OPENED {d['side'].upper()} {d['volume']} {d['symbol']} @ {_px(d['price'])} "
                f"SL {_px(d['sl'])} TP {_px(d['tp'])} (ticket {d['ticket']})"), None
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
    if t == EventType.ALERT:
        return f"ℹ️ {d.get('title', '')}\n{d.get('message', '')}", None
    return None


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
    if state.get("pending_approvals"):
        lines.append(f"Pending approvals: {state['pending_approvals']}")
    if state.get("risk_missing"):
        lines.append("Risk settings not set: Approve/Auto disabled")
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

    def _dupe(self, text: str) -> bool:
        now = time.time()
        self._recent = {k: v for k, v in self._recent.items() if now - v < self.dedupe_s}
        if text in self._recent:
            return True
        self._recent[text] = now
        return False

    async def send(self, app, text: str, buttons: list[tuple[str, str]] | None = None) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        if self._dupe(text):
            return
        markup = InlineKeyboardMarkup([[InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in buttons]]) \
            if buttons else None
        try:
            await app.bot.send_message(chat_id=self.chat_id, text=text, reply_markup=markup)
        except Exception as e:
            logger.error("telegram send failed: {}", e)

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
            await update.effective_message.reply_text(HELP)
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

    async def on_button(self, update, context) -> None:
        q = update.callback_query
        if q.message is None or q.message.chat.id != self.chat_id:
            await q.answer()
            return
        kind, _, sid = (q.data or "").partition(":")
        if kind not in ("ap", "rj") or not sid:
            await q.answer()
            return
        cmd = Command(CommandType.APPROVE if kind == "ap" else CommandType.REJECT, {"signal_id": sid},
                      actor=f"telegram:{q.from_user.username or q.from_user.id}", source="telegram")
        result = await self._command(cmd)
        await q.answer(result[:190])
        with contextlib.suppress(Exception):  # message may be too old to edit
            await q.edit_message_text(f"{q.message.text}\n\n{result}")

    # background tasks ------------------------------------------------------------

    async def relay_events(self, app) -> None:
        import redis.asyncio as aioredis

        while True:
            try:
                r = aioredis.from_url(self.settings.redis_url, decode_responses=True)
                ps = r.pubsub()
                await ps.subscribe(EVENT_CHANNEL)
                async for msg in ps.listen():
                    if msg.get("type") != "message":
                        continue
                    out = format_event(json.loads(msg["data"]))
                    if out:
                        await self.send(app, *out)
            except Exception as e:
                logger.error("event relay error, retrying in 5s: {}", e)
                await asyncio.sleep(5)

    async def watchdog(self, app, every_s: float = 10) -> None:
        stale = False
        while True:
            await asyncio.sleep(every_s)
            try:
                age = await asyncio.to_thread(self.bus.heartbeat_age)
            except Exception as e:
                age = None
                logger.error("watchdog cannot read redis: {}", e)
            is_stale = age is None or age > self.settings.heartbeat_stale_s
            if is_stale and not stale:
                await self.send(app, "🚨 Bot heartbeat lost"
                                     f" ({'never seen' if age is None else f'{age:.0f}s'}). Positions keep their "
                                     "broker-side SL/TP; the bot will boot in Off when it restarts.")
            elif stale and not is_stale:
                await self.send(app, "💚 Bot heartbeat is back (mode Off after a restart).")
            stale = is_stale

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
            except Exception as e:
                logger.error("daily summary failed: {}", e)

    def run(self) -> None:
        from telegram import Update
        from telegram.ext import Application, CallbackQueryHandler, CommandHandler, filters

        if not self.settings.telegram_token or not self.chat_id:
            raise SystemExit("TELEGRAM_TOKEN and TELEGRAM_CHAT_ID must be set in .env")

        async def post_init(app) -> None:
            app.create_task(self.relay_events(app))
            app.create_task(self.watchdog(app))
            app.create_task(self.daily_summary(app))
            await self.send(app, "Telegram alerts online. /help for commands.")

        app = (Application.builder().token(self.settings.telegram_token.get_secret_value())
               .post_init(post_init).build())
        only_owner = filters.Chat(chat_id=self.chat_id)
        app.add_handler(CommandHandler(["status", "off", "watch", "approve", "auto", "closeall", "help", "start"],
                                       self.on_command, filters=only_owner))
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


__all__ = ["HEARTBEAT_KEY", "STATE_KEY", "TelegramService", "format_daily_summary", "format_event", "format_status",
           "parse_command"]
