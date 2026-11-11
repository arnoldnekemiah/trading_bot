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
from bot.config import parse_hhmm
from bot.news import pre_news_warnings
from bot.telegram_text import briefing_text, chunks, format_daily_summary


class ScheduleMixin:
    async def watchdog(self, app, every_s: float = 10) -> None:
        while True:
            await asyncio.sleep(every_s)
            await self.watchdog_once(app)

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
            await self.send(app, format_daily_summary(summarize(live), summarize(paper), f"{at:%Y-%m-%d}"))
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
