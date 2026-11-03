"""Engine mixin: AI chart ideas (FR-33), the AI scanner switch (FR-36) and its entry plans (FR-41).

An AI idea trades only after a Yes (the owner's Confirm, or a Yes/No approval: AI_TRADE ask=true), or by itself in
Auto when the account's AI scanner is on (/ai on, AI_AUTO, off at every boot), on a demo account or a live one
(owner decisions 2026-10-31: live accounts, and client accounts with their own switch; the bot connects to a live
account only with ALLOW_LIVE=true). Ideas it does not trade become paper trades (AI_PAPER). Every trade goes through
the engine's normal risk check, sizing and SL/TP. Part of bot.engine.Engine (the owner's bot and client executors).

Entry plans (AI_ENTRY, owner decision 2026-11-01): the scanner's idea may be an entry at a level instead of at the
market (limit: a pull-back to it, stop: a break through it), valid for a few hours. The bot watches the price every
loop; when it gets there the idea is traded like any AI idea the scanner trades by itself (still Auto with the
scanner on, re-checked at the price of that moment) or, for a paper plan, tracked as a paper trade. One AI call can
so trade later without another call. Plans live in memory only: a restart (Off, scanner off) drops them.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from loguru import logger

from bot.adapters.base import AdapterError
from bot.analysis import (
    AI_ENTRY_MAX_HOURS,
    AI_MAGIC,
    AI_MAX_HOLD_MINUTES,
    AI_RETIRED,
    AI_STRATEGY,
    ai_trading,
    check_ai_entry,
    check_ai_trade,
)
from bot.bus import EventType
from bot.domain import AccountTradeMode, Mode, Side, Signal, Tick
from bot.indicators import atr
from bot.market import closed_bars
from bot.risk import spread_points
from bot.strategies.structure import exit_time


@dataclass
class AiEntry:
    """An AI entry plan waiting for its price (FR-41)."""

    id: str
    symbol: str
    side: Side
    kind: str  # "limit" (a pull-back to the price) or "stop" (a break through it)
    price: float
    sl: float
    tp: float
    until: datetime
    reasoning: str
    paper: bool  # True: tracked as a paper trade when reached, never traded
    why: str = ""  # a paper plan: why it is not traded

    def reached(self, tick: Tick) -> bool:
        px = tick.price_for(self.side)  # a buy fills at the ask, a sell at the bid
        up = px >= self.price
        if self.side is Side.BUY:
            return up if self.kind == "stop" else px <= self.price
        return up if self.kind == "limit" else px <= self.price

    def label(self) -> str:
        return f"{self.side.value.upper()} {self.symbol} {self.kind} at {self.price:g}"


class AiMixin:
    def _account_kind(self) -> str | None:
        """'demo' or 'LIVE' (real money: contest and real accounts), None while the account is unknown."""
        acc = self.client.account
        if acc is None:
            return None
        return "demo" if acc.trade_mode is AccountTradeMode.DEMO else "LIVE"

    def set_ai_auto(self, enabled: bool, actor: str, source: str) -> tuple[bool, str]:
        """AI_AUTO: the owner switches the AI scanner on or off (FR-36). In Auto its ideas trade by themselves, on a
        demo or a live account; in Approve they come as Yes/No. Off drops its waiting entry plans."""
        kind = self._account_kind()
        if enabled and not ai_trading():  # FR-44: switching it off stays possible (it drops waiting plans)
            return False, AI_RETIRED
        if enabled and kind is None:
            return False, "the AI scanner needs the MT5 account: MT5 is not connected"
        was, self.ai_auto = self.ai_auto, enabled
        if not enabled:
            self._drop_entries("the AI scanner was switched off", paper=False)
        self.repo.audit(actor, source, "ai_auto", {"from": was, "to": enabled, "mode": self.modes.mode.value,
                                                   "account": kind})
        try:
            self.bus.remember_owner_choice(ai_auto=enabled)
        except Exception as e:
            logger.error("could not remember the AI scanner choice: {}", e)
        money = " - LIVE account: real money" if kind == "LIVE" else ""
        what = (f"on: every hour it reads each open market's chart; in Auto it trades its best idea itself ({kind} "
                f"account), in Approve it asks Yes/No{money}") if enabled else \
            "off: AI ideas only when you ask, and only with Confirm"
        self.bus.publish_event(EventType.ALERT, {"title": f"AI scanner {'ON' if enabled else 'OFF'}",
                                                 "message": f"{what} (by {actor})"})
        return True, f"AI scanner {what}"

    def _ai_held(self) -> int:
        """AI trades open plus the entry plans waiting to trade: each holds one of the AI's slots (ai.max_open)."""
        open_ = sum(1 for p in self.client.positions({AI_MAGIC}) if p.magic == AI_MAGIC)
        return open_ + sum(1 for e in self.ai_entries.values() if not e.paper)

    def _ai_signal(self, a: dict, how: str) -> tuple[Signal | None, str]:
        """The AI idea in `a` as a signal at the current price, checked (sides, 0.5-4 ATR stop, RR, time to the
        rollover), or None with the reason. Closes after AI_MAX_HOLD_MINUTES and before the daily rollover."""
        symbol = str(a.get("symbol", "")).upper().replace("/", "").strip()
        try:
            side = Side(str(a.get("side", "")).lower())
            sl, tp = float(a["sl"]), float(a["tp"])
            spec, tick = self.client.spec(symbol), self.client.tick(symbol)
        except (KeyError, TypeError, ValueError, AdapterError) as e:
            return None, f"bad AI trade request: {e}"
        now = self.now()
        entry = tick.price_for(side)
        problem = check_ai_trade(side.value, entry, sl, tp, self._atr_h1(symbol, now))
        if problem:
            return None, f"AI idea refused: {problem}"
        until = exit_time(now, AI_MAX_HOLD_MINUTES, True, self.risk_cfg.rollover_utc)
        if until - now < timedelta(minutes=60):
            return None, ("AI idea refused: less than an hour before the daily rollover "
                          f"({self.risk_cfg.rollover_utc} UTC)")
        why = f"AI chart idea (untested), {how}: {str(a.get('reasoning', ''))[:300]}"
        sig = Signal(AI_STRATEGY, symbol, side, spec.round_price(entry), spec.round_price(sl), spec.round_price(tp),
                     why, now, until, 0, timeframe="H1", created_at=tick.time)
        try:
            sig.validate()
        except ValueError as e:
            return None, f"AI idea refused: {e}"
        return sig, ""

    def _atr_h1(self, symbol: str, now: datetime) -> float | None:
        h1 = closed_bars(self.client, symbol, "H1", 60, now)
        return float(atr(h1).iloc[-1]) if len(h1) > 20 else None

    def ai_trade(self, a: dict, actor: str) -> tuple[bool, str]:
        """AI_TRADE: an AI chart idea the owner confirmed; (auto=true) one the AI scanner trades by itself, which
        needs the account's scanner on and mode Auto; or (ask=true) one the scanner offers as a Yes/No approval (a
        client account: in the dashboard and the client's Telegram), which needs the scanner on. Checked again here
        (sides, 0.5-4 ATR stop, RR), then the normal risk check and sizing."""
        symbol = str(a.get("symbol", "")).upper().replace("/", "").strip()
        if not ai_trading():  # FR-44: no AI trade, by itself, after a Yes or after a Confirm
            return False, AI_RETIRED
        if not self.client.connected:
            return False, "MT5 not connected"
        if not self.modes.places_orders:
            return False, f"mode is {self.modes.mode.value}: switch to Approve or Auto first"
        auto, ask = bool(a.get("auto")), bool(a.get("ask"))
        if why := self.not_offered(symbol, ai=auto or ask):
            return False, f"AI idea refused: {why}"
        if ask and not self.ai_auto:
            return False, "AI idea not offered: the AI scanner is off for this account"
        if auto and not (self.ai_auto and self.modes.mode is Mode.AUTO):
            return False, ("AI idea not traded by itself: that needs the AI scanner on (/ai on) and mode Auto; it "
                           "needs your Yes otherwise")
        if auto and (held := self._ai_held()) >= self.risk_cfg.ai.max_open:
            return False, (f"AI idea not traded: {held} AI trades open or waiting as entry plans "
                           f"(max {self.risk_cfg.ai.max_open})")
        how = (f"traded by the AI scanner ({self._account_kind()}, Auto)" if auto else
               f"offered by the AI scanner ({self._account_kind()}): Yes/No" if ask else f"confirmed by {actor}")
        sig, why = self._ai_signal({**a, "symbol": symbol}, how)
        if sig is None:
            return False, why
        now = self.now()
        m15 = closed_bars(self.client, symbol, "M15", 120, now)
        if ask:  # the normal approval: risk check now, the order only after a Yes (re-checked at that price)
            self.handle_signal(sig, bars=m15 if len(m15) else None, ask=True)
            row = self.repo.get_signal(sig.id)
            status, why = (row.status, row.status_reason or "") if row else ("?", "")
            head = f"{sig.side.value.upper()} {symbol} @ {sig.entry} sl {sig.sl} tp {sig.tp}"
            return (True, f"{head}: waiting for a Yes/No") if status == "pending" else \
                (False, f"{head}: not offered ({why or status})")
        return self.take_signal(sig, actor, None, m15 if len(m15) else None)

    def ai_paper(self, a: dict) -> tuple[bool, str]:
        """AI_PAPER: an AI scanner idea that was not traded (lower-ranked, weak, against the trend, ...) becomes a
        paper trade of strategy ai_chart, so the AI's ideas are measured without risk (FR-36). Any mode."""
        symbol = str(a.get("symbol", "")).upper().replace("/", "").strip()
        if not self.client.connected:
            return False, "MT5 not connected"
        if why := self.not_offered(symbol, ai=True):
            return False, f"AI paper idea refused: {why}"
        try:
            side = Side(str(a.get("side", "")).lower())
            sl, tp = float(a["sl"]), float(a["tp"])
            spec, tick = self.client.spec(symbol), self.client.tick(symbol)
        except (KeyError, TypeError, ValueError, AdapterError) as e:
            return False, f"bad AI paper request: {e}"
        now = self.now()
        entry = tick.price_for(side)
        if (entry - sl) * side.sign <= 0 or (tp - entry) * side.sign <= 0:
            return False, "AI paper idea: price already beyond its stop or target"
        why = (f"AI chart idea (untested), paper ({str(a.get('why', 'not traded'))[:80]}): "
               f"{str(a.get('reasoning', ''))[:240]}")
        until = exit_time(now, AI_MAX_HOLD_MINUTES, True, self.risk_cfg.rollover_utc)
        sig = Signal(AI_STRATEGY, symbol, side, spec.round_price(entry), spec.round_price(sl), spec.round_price(tp),
                     why, now, until, 0, timeframe="H1", created_at=tick.time)
        self.repo.add_signal(sig, self.modes.mode.value, "paper")
        self.paper.open(sig, tick, spread_points(tick, spec), risk_version=self.risk_cfg.version)
        return True, f"AI idea on {symbol} tracked as a paper trade"

    # ------------------------------------------------------------------ entry plans (FR-41)

    def ai_entry(self, a: dict) -> tuple[bool, str]:
        """AI_ENTRY: an AI entry plan to watch. A trading plan (paper=false) needs what the scanner's own trades
        need (scanner on, mode Auto) and holds one of the AI's slots while it waits; a paper plan works in any mode.
        One plan per pair; it waits at most AI_ENTRY_MAX_HOURS."""
        symbol = str(a.get("symbol", "")).upper().replace("/", "").strip()
        if not self.client.connected:
            return False, "MT5 not connected"
        paper = bool(a.get("paper"))
        if not paper and not ai_trading():  # FR-44
            return False, AI_RETIRED
        if why := self.not_offered(symbol, ai=True):
            return False, f"AI entry plan refused: {why}"
        if not paper and not (self.ai_auto and self.modes.mode is Mode.AUTO):
            return False, "AI entry plan not watched: trading it by itself needs the AI scanner on (/ai on) and Auto"
        if not paper and (held := self._ai_held()) >= self.risk_cfg.ai.max_open:
            return False, (f"AI entry plan not watched: {held} AI trades open or waiting "
                           f"(max {self.risk_cfg.ai.max_open})")
        if any(e.symbol == symbol for e in self.ai_entries.values()):
            return False, f"AI entry plan refused: one on {symbol} is already waiting"
        try:
            side = Side(str(a.get("side", "")).lower())
            kind = str(a.get("kind", "")).lower()
            price, sl, tp = float(a["price"]), float(a["sl"]), float(a["tp"])
            until = datetime.fromisoformat(str(a["until"]))
            spec, tick = self.client.spec(symbol), self.client.tick(symbol)
        except (KeyError, TypeError, ValueError, AdapterError) as e:
            return False, f"bad AI entry plan: {e}"
        now = self.now()
        until = min(until if until.tzinfo else until.replace(tzinfo=UTC), now + timedelta(hours=AI_ENTRY_MAX_HOURS))
        if until <= now:
            return False, "AI entry plan refused: it has already expired"
        problem = check_ai_entry(side.value, kind, price, tick.price_for(side), sl, tp, self._atr_h1(symbol, now))
        if problem:
            return False, f"AI entry plan refused: {problem}"
        e = AiEntry(uuid.uuid4().hex[:10], symbol, side, kind, spec.round_price(price), spec.round_price(sl),
                    spec.round_price(tp), until, str(a.get("reasoning", ""))[:300], paper, str(a.get("why", ""))[:80])
        self.ai_entries[e.id] = e
        logger.info("AI entry plan {} waiting: {} until {:%H:%M} UTC (sl {:g} tp {:g}){}", e.id, e.label(), until,
                    e.sl, e.tp, " - paper" if paper else "")
        return True, (f"{'paper ' if paper else ''}entry plan waiting: {e.label()} until {until:%H:%M} UTC, "
                      f"SL {e.sl:g} TP {e.tp:g}")

    def entries_state(self) -> list[dict]:
        return [{"id": e.id, "symbol": e.symbol, "side": e.side.value, "kind": e.kind, "price": e.price, "sl": e.sl,
                 "tp": e.tp, "until": e.until.isoformat(), "paper": e.paper} for e in self.ai_entries.values()]

    def _drop_entries(self, why: str, paper: bool | None = None) -> None:
        """Drop the waiting plans (paper=False: the trading ones only; None: all)."""
        for e in list(self.ai_entries.values()):
            if paper is None or e.paper == paper:
                self.ai_entries.pop(e.id)
                logger.info("AI entry plan {} dropped ({}): {}", e.id, e.label(), why)

    def check_ai_entries(self, now: datetime) -> None:
        """Every loop: expire plans, drop trading plans whose account no longer lets the scanner trade (not Auto,
        scanner off), and act on the plans whose price is reached."""
        if not self.ai_entries:
            return
        if not ai_trading():
            self._drop_entries(AI_RETIRED, paper=False)
        if not (self.ai_auto and self.modes.mode is Mode.AUTO):
            self._drop_entries(f"mode {self.modes.mode.value}, AI scanner {'on' if self.ai_auto else 'off'}",
                               paper=False)
        for e in list(self.ai_entries.values()):
            if now >= e.until:
                self.ai_entries.pop(e.id)
                logger.info("AI entry plan {} expired: {} was not reached by {:%H:%M} UTC", e.id, e.label(), e.until)
                continue
            try:
                tick = self.client.tick(e.symbol)
            except AdapterError:
                continue
            if not e.reached(tick):
                continue
            self.ai_entries.pop(e.id)
            ok, msg = self._enter(e, tick)
            logger.info("AI entry plan {} reached ({}): {}", e.id, e.label(), msg)

    def _enter(self, e: AiEntry, tick: Tick) -> tuple[bool, str]:
        """A plan whose price is reached: a paper trade, or the scanner's own trade at the price of now. A price
        that jumped past the level by more than max_entry_drift_r of the stop distance is a miss."""
        price = tick.price_for(e.side)
        args = {"symbol": e.symbol, "side": e.side.value, "sl": e.sl, "tp": e.tp,
                "reasoning": f"entry plan ({e.kind} at {e.price:g}) reached: {e.reasoning}"}
        drift = abs(price - e.price) / abs(e.price - e.sl) if e.price != e.sl else 0.0
        why = ""
        if drift > self.risk_cfg.max_entry_drift_r:
            why = (f"AI entry plan missed: price {price:g} jumped past {e.price:g} ({drift:.2f} of the stop distance, "
                   f"max {self.risk_cfg.max_entry_drift_r:g})")
        elif e.paper:
            return self.ai_paper({**args, "why": e.why or "entry plan"})
        elif (held := self._ai_held()) >= self.risk_cfg.ai.max_open:
            why = f"AI entry plan not traded: {held} AI trades open (max {self.risk_cfg.ai.max_open})"
        if not why:
            sig, why = self._ai_signal(args, f"entry plan traded by the AI scanner ({self._account_kind()}, Auto)")
            if sig is not None:
                m15 = closed_bars(self.client, e.symbol, "M15", 120, self.now())
                return self.take_signal(sig, "ai-scanner", None, m15 if len(m15) else None)
        if not e.paper:  # the account's chats hear why a plan they were told about did not trade
            self.bus.publish_event(EventType.SIGNAL_BLOCKED, {
                "symbol": e.symbol, "side": e.side.value, "entry": price, "sl": e.sl, "tp": e.tp,
                "strategy": AI_STRATEGY, "mode": self.modes.mode.value, "reason": why})
        return False, why
