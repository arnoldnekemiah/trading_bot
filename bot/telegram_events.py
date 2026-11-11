"""TelegramService mixin: relays the bot's events (FR-24) from its event stream, with charts and trade reports.

Read with this service's own cursor, so events published while Telegram restarts are sent when it is back (stale
ones are dropped, see event_stale). Part of bot.alerts.TelegramService.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import UTC, datetime

from loguru import logger

from bot.bus import OWNER_ACCOUNT, EventType
from bot.telegram_text import (
    BLOCKED_ALERT_WINDOW_S,
    EVENT_CONSUMER,
    MAX_SEND_TRIES,
    RetryLater,
    event_stale,
    format_event,
    format_levels_item,
    format_plan_item,
)


class EventsMixin:
    async def send_trade_report(self, app, trade_id: int) -> None:
        from bot.reporting.live import trade_report

        try:
            pdf = await asyncio.to_thread(trade_report, self.own, trade_id)
            await app.bot.send_document(chat_id=self.chat_id, document=pdf, filename=f"trade_{trade_id}.pdf",
                                        caption=f"Trade report #{trade_id} with your progress to date")
        except Exception as e:
            logger.error("trade report failed: {}", e)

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

    # an event that could not be sent for a passing reason (network, flood wait) is tried again -----------------

    def note_retry(self, key) -> bool:
        """Count one failed try of an event; True while it should be tried again (MAX_SEND_TRIES in all)."""
        tries = getattr(self, "_send_tries", None)
        if tries is None:
            tries = self._send_tries = {}
        tries[key] = tries.get(key, 0) + 1
        return tries[key] < MAX_SEND_TRIES

    def forget_retry(self, key) -> None:
        getattr(self, "_send_tries", {}).pop(key, None)

    async def strip_approval(self, app, account_id: int, signal_id: str) -> None:
        """A trade idea was answered, expired or failed: take the Yes/No buttons off its message, wherever it was
        answered (here, on the dashboard, or by the clock). Its message may be too old to edit: then they stay."""
        sent = self._approval_msgs.pop((account_id, signal_id), None)
        if sent is None:
            return
        chat_id, message_id = sent
        with contextlib.suppress(Exception):
            await app.bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=None)

    async def handle_event(self, app, ev: dict) -> None:
        d = ev.get("data", {})
        if ev.get("type") == EventType.PLAN:
            await self.send_plan(app, d)
            return
        if ev.get("type") == EventType.APPROVAL_RESOLVED:
            await self.strip_approval(app, OWNER_ACCOUNT, str(d.get("signal_id", "")))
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
            msg = await self.send(app, *out, photo=photo, strict=True)
            if ev.get("type") == EventType.APPROVAL_REQUEST and msg is not None:
                self._approval_msgs[(OWNER_ACCOUNT, str(d.get("signal_id", "")))] = (self.chat_id, msg.message_id)
        if ev.get("type") == EventType.TRADE_CLOSED and d.get("trade_id"):
            await self.send_trade_report(app, int(d["trade_id"]))
        if ev.get("type") == EventType.SESSION_ENDED:
            start = datetime.fromisoformat(d["start"]) if d.get("start") else datetime.now(UTC)
            end = datetime.fromisoformat(d["end"]) if d.get("end") else datetime.now(UTC)
            await self.send_report(app, start, end, "Bot session report", "Bot session report")

    async def relay_events(self, app, block_ms: int = 1000) -> None:
        """Bot events from the bot's event stream, read with this service's own cursor: events published while
        Telegram restarts are sent when it is back (stale ones are dropped, see event_stale)."""
        while True:
            try:
                logger.info("relaying bot events to Telegram")
                while True:
                    await self.relay_once(app, block_ms)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("event relay error, retrying in 5s: {}", e)
                await asyncio.sleep(5)

    async def relay_once(self, app, block_ms: int | None = None) -> int:
        """Relay the new events; returns how many were handled. An event whose message could not be sent for a
        passing reason is NOT marked as read: the cursor waits and the same event is tried again (up to
        MAX_SEND_TRIES, or until it is stale), so a network blip no longer loses an alert (FR-54)."""
        events = await asyncio.to_thread(self.bus.read_events, EVENT_CONSUMER, 50, block_ms)
        done = 0
        for entry_id, ev in events:
            why = event_stale(ev, time.time())
            if why:
                logger.info("event {} {} not relayed: {}", entry_id, ev.get("type"), why)
            else:
                try:
                    await self.handle_event(app, ev)
                except RetryLater as r:
                    if self.note_retry(entry_id):
                        logger.warning("event {} {} not sent yet ({}): trying again", entry_id, ev.get("type"), r)
                        await self.sleep(min(r.delay, 30.0))
                        return done
                    logger.error("event {} {} dropped after {} tries", entry_id, ev.get("type"), MAX_SEND_TRIES)
                except Exception as e:
                    logger.error("event handling failed: {}", e)
            self.forget_retry(entry_id)
            await asyncio.to_thread(self.bus.set_events_cursor, EVENT_CONSUMER, entry_id)
            done += 1
        return done
