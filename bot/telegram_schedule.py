"""TelegramService mixin: the timed jobs. Heartbeat/MT5 watchdog and pre-news warnings, the morning briefing
(FR-35), the hourly AI scanner (FR-36), the daily summary with its PDF and the drift check (FR-23).
Part of bot.alerts.TelegramService.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

from loguru import logger

from bot.analysis import ai_trading, forex_open
from bot.bus import OWNER_ACCOUNT, EventType
from bot.config import parse_hhmm
from bot.news import pre_news_warnings
from bot.telegram_text import briefing_text, chunks, event_stale, format_daily_summary, format_event

ADMIN_COPY_CONSUMER = "telegram_admin"  # this service's cursor on the other bots' event streams


class ScheduleMixin:
    async def watchdog(self, app, every_s: float = 10) -> None:
        n = 0
        while True:
            await asyncio.sleep(every_s)
            await self.watchdog_once(app)
            n += 1
            if n % 3 == 0:  # the other bots: twice a minute is plenty
                try:
                    await self.watch_others_once(app)
                    await self.relay_admin_copies_once(app)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error("watching the other bots failed: {}", e)

    def other_bots(self) -> list[tuple[str, str, object]]:
        """(key, name, bus) of every bot other than the administrator's own: the signal engine and each active
        client account's executor."""
        out = [("central", "Signal engine", self.bus.central())]
        for a in (self.repo.accounts(status="active") if self.repo is not None else []):
            if a.id != OWNER_ACCOUNT:
                out.append((f"acct:{a.id}", f"Account #{a.id} {a.label}", self.bus.for_account(a.id)))
        return out

    async def watch_others_once(self, app) -> None:
        """FR-56: tell the administrator when a client's bot or the signal engine stops answering, and when it is
        back. Only on a change, and never for a bot that was never seen (an account whose executor never ran):
        the administrator's own bot has watchdog_once."""
        seen = self.__dict__.setdefault("_others_alive", {})
        for key, name, bus in await asyncio.to_thread(self.other_bots):
            hb = await asyncio.to_thread(bus.heartbeat)
            age = None if hb is None else time.time() - hb["ts"]
            alive = age is not None and age <= self.settings.heartbeat_stale_s
            was = seen.get(key)
            if was is True and not alive:
                await self.send(app, f"🚨 {name}: its bot stopped answering {age:.0f} s ago. Its open trades keep "
                                     "their SL/TP at the broker; it will start in Off.", key=f"other-down:{key}")
            elif was is False and alive:
                mode = str((hb or {}).get("mode") or "?").upper()
                await self.send(app, f"💚 {name}: its bot is back (mode {mode}).", key=f"other-up:{key}")
            if age is not None:  # never seen: nothing to compare with yet
                seen[key] = alive

    async def relay_admin_copies_once(self, app) -> int:
        """FR-56: the administrator also reads what goes wrong on the other bots: their errors and their
        fall-backs to Off, named by account. Read with this service's own cursor on each bot's event stream (the
        client's chat has another cursor), so nothing depends on the client having linked Telegram."""
        n = 0
        for key, name, bus in await asyncio.to_thread(self.other_bots):
            for entry_id, ev in await asyncio.to_thread(bus.read_events, ADMIN_COPY_CONSUMER, 50, None):
                if ev.get("type") in (EventType.ERROR, EventType.LIMIT_BREACH) and not event_stale(ev, time.time()):
                    out = format_event(ev)
                    if out:
                        # the bot is part of the key: two bots' streams can hold the same entry id (same
                        # millisecond), and one bot's event must never pass for a repeat of another's
                        await self.send(app, f"[{name}] {out[0]}", key=f"copy:{key}:{entry_id}")
                        n += 1
                await asyncio.to_thread(bus.set_events_cursor, ADMIN_COPY_CONSUMER, entry_id)
        return n

    async def watchdog_once(self, app) -> None:
        """One look at the bot from outside. Three different things, each said as what it is: Redis cannot be
        read (the bot's state is unknown, not "heartbeat lost"), the bot stopped answering, MT5 is disconnected."""
        state = None
        try:
            hb = await asyncio.to_thread(self.bus.heartbeat)
            state = await asyncio.to_thread(self.bus.read_state)
        except Exception as e:
            logger.error("watchdog cannot read redis: {}", e)
            if not getattr(self, "_redis_down", False):
                self._redis_down = True
                await self.send(app, "🚨 Cannot reach Redis: the bot's state is unknown and commands cannot reach "
                                     "it. Positions keep their broker-side SL/TP.")
            return
        if getattr(self, "_redis_down", False):
            self._redis_down = False
            await self.send(app, "💚 Redis is reachable again.")
        age = None if hb is None else time.time() - hb["ts"]
        alive = age is not None and age <= self.settings.heartbeat_stale_s
        mt5 = self.mt5_watch.check(state, alive, time.time())
        if mt5:
            await self.send(app, mt5)
        for key, text in pre_news_warnings(state, datetime.now(UTC), self.tz):
            await self.send(app, text, key=key, window_s=3 * 3600)
        was_stale = getattr(self, "_bot_stale", False)
        if not alive and not was_stale:
            await self.send(app, "🚨 Bot heartbeat lost"
                                 f" ({'never seen' if age is None else f'{age:.0f}s'}). Positions keep their "
                                 "broker-side SL/TP; the bot will boot in Off when it restarts.")
        elif was_stale and alive:
            mode = str((hb or {}).get("mode") or "?").upper()
            await self.send(app, f"💚 Bot heartbeat is back (mode {mode}).")
        self._bot_stale = not alive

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
        try:
            h, m = parse_hhmm(hhmm)
        except ValueError:  # a mistyped time used to end this job without a word
            await self.send(app, f"⚠️ BRIEFING_UTC is \"{hhmm}\", which is not a time (HH:MM): no morning "
                                 "briefing until it is corrected in .env. /briefing still works.")
            return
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

    async def ai_scan(self, app) -> None:
        from bot.ai_scanner import next_scan

        every = max(15, int(self.settings.ai_scan_minutes))
        while True:
            now = datetime.now(UTC)
            await asyncio.sleep((next_scan(now, every) - now).total_seconds())
            try:
                await self.ai_scan_once(datetime.now(UTC))
            except Exception as e:
                logger.error("ai scan failed: {}", e)

    async def ai_scan_once(self, at: datetime) -> bool:
        """One scan when any account's scanner is working (the owner's or a client's); each such account's results
        go to its own bus (its dashboard and /ai). True when it scanned. Never while AI trading is retired (FR-44):
        no AI call, no credits."""
        from bot.ai_scanner import scanning

        if not ai_trading():
            return False

        targets = await self.scanner.targets()
        working = [t for t in targets if scanning(t.state)]
        if not working:
            return False
        await self.scanner.scan(at, targets)
        for t in working:
            b = self.bus if t.owner else self.bus.for_account(t.account_id)
            await asyncio.to_thread(b.write_ai_scan, at, self.scanner.last.get(t.account_id, {}))
        return True

    async def daily_summary(self, app) -> None:
        h, m = (int(x) for x in self.summary_utc.split(":"))
        while True:
            now = datetime.now(UTC)
            nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            await asyncio.sleep((nxt - now).total_seconds())
            await self.send_daily_summary(app, nxt)
            await self.send_drift(app)

    async def send_daily_summary(self, app, at: datetime) -> None:
        """The summary for the 24 hours that end at `at`: the administrator's own trades CLOSED in that window, so
        every closed trade is in exactly one daily summary (it used to count trades opened since midnight, which
        left out a trade opened yesterday and closed today, and any trade closed after the summary time)."""
        from bot.analytics.metrics import summarize

        start = at - timedelta(days=1)
        try:
            window = {"status": "closed", "closed_start": start, "closed_end": at, "limit": 100_000}
            live = await asyncio.to_thread(lambda: self.own.trades_frame(kind="live", **window))
            paper = await asyncio.to_thread(lambda: self.own.trades_frame(kind="paper", **window))
            text = format_daily_summary(summarize(live), summarize(paper), f"{at:%Y-%m-%d}")
            usage = await asyncio.to_thread(self.bus.usage, f"{at:%Y%m%d}")
            if usage["calls"]:  # what the conversation cost today (FR-56)
                tokens = usage["prompt_tokens"] + usage["completion_tokens"]
                text += (f"\nAssistant today: {usage['calls']} model answers, {tokens:,} tokens"
                         + (f", ${usage['cost']:.2f}" if usage["cost"] else ""))
            await self.send(app, text)
            await self.send_report(app, start, at, "Daily report", f"Daily report {at:%Y-%m-%d}", by="close")
        except Exception as e:
            logger.error("daily summary failed: {}", e)

    def drift_tolerance(self) -> dict[str, float]:
        from bot.config import RiskConfig, load_risk_config

        active = self.repo.active_config("risk")
        cfg = RiskConfig.model_validate(active[1]) if active else load_risk_config(self.settings.config_dir)
        return cfg.drift_tolerance

    async def send_drift(self, app) -> None:
        """FR-23: the strategy/pairs whose results drift from their backtest, with a switch-off button each."""
        from bot.analytics.scorecards import drift_check, format_drift

        try:
            rows = await asyncio.to_thread(drift_check, self.own, self.drift_tolerance(), datetime.now(UTC))
            out = format_drift(rows)
            if out:
                await self.send(app, out[0], buttons=out[1] or None)
        except Exception as e:
            logger.error("drift check failed: {}", e)
