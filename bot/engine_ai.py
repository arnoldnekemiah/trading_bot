"""Engine mixin: AI chart ideas (FR-33) and the AI scanner switch (FR-36).

An AI idea trades only after a Yes (the owner's Confirm, or a Yes/No approval: AI_TRADE ask=true), or by itself in
Auto when the account's AI scanner is on (/ai on, AI_AUTO, off at every boot), on a demo account or a live one
(owner decisions 2026-10-31: live accounts, and client accounts with their own switch; the bot connects to a live
account only with ALLOW_LIVE=true). Ideas it does not trade become paper trades (AI_PAPER). Every trade goes through
the engine's normal risk check, sizing and SL/TP. Part of bot.engine.Engine (the owner's bot and client executors).
"""

from __future__ import annotations

from datetime import timedelta

from loguru import logger

from bot.adapters.base import AdapterError
from bot.analysis import AI_MAGIC, AI_MAX_HOLD_MINUTES, AI_MAX_OPEN, AI_STRATEGY, check_ai_trade
from bot.bus import EventType
from bot.domain import AccountTradeMode, Mode, Side, Signal
from bot.indicators import atr
from bot.market import closed_bars
from bot.risk import spread_points
from bot.strategies.structure import exit_time


class AiMixin:
    def _account_kind(self) -> str | None:
        """'demo' or 'LIVE' (real money: contest and real accounts), None while the account is unknown."""
        acc = self.client.account
        if acc is None:
            return None
        return "demo" if acc.trade_mode is AccountTradeMode.DEMO else "LIVE"

    def set_ai_auto(self, enabled: bool, actor: str, source: str) -> tuple[bool, str]:
        """AI_AUTO: the owner switches the AI scanner on or off (FR-36). In Auto its ideas trade by themselves, on a
        demo or a live account; in Approve they come as Yes/No."""
        kind = self._account_kind()
        if enabled and kind is None:
            return False, "the AI scanner needs the MT5 account: MT5 is not connected"
        was, self.ai_auto = self.ai_auto, enabled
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

    def ai_trade(self, a: dict, actor: str) -> tuple[bool, str]:
        """AI_TRADE: an AI chart idea the owner confirmed; (auto=true) one the AI scanner trades by itself, which
        needs the account's scanner on and mode Auto; or (ask=true) one the scanner offers as a Yes/No approval (a
        client account: in the dashboard and the client's Telegram), which needs the scanner on. Checked again here
        (sides, 0.5-4 ATR stop, RR), then the normal risk check and sizing; closes after AI_MAX_HOLD_MINUTES and
        before the daily rollover."""
        symbol = str(a.get("symbol", "")).upper().replace("/", "").strip()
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
        if auto:
            n_ai = sum(1 for p in self.client.positions({AI_MAGIC}) if p.magic == AI_MAGIC)
            if n_ai >= AI_MAX_OPEN:
                return False, f"AI idea not traded: {n_ai} AI trades already open (max {AI_MAX_OPEN})"
        try:
            side = Side(str(a.get("side", "")).lower())
            sl, tp = float(a["sl"]), float(a["tp"])
            spec, tick = self.client.spec(symbol), self.client.tick(symbol)
        except (KeyError, TypeError, ValueError, AdapterError) as e:
            return False, f"bad AI trade request: {e}"
        now = self.now()
        h1 = closed_bars(self.client, symbol, "H1", 60, now)
        a_h1 = float(atr(h1).iloc[-1]) if len(h1) > 20 else None
        entry = tick.price_for(side)
        problem = check_ai_trade(side.value, entry, sl, tp, a_h1)
        if problem:
            return False, f"AI idea refused: {problem}"
        until = exit_time(now, AI_MAX_HOLD_MINUTES, True, self.risk_cfg.rollover_utc)
        if until - now < timedelta(minutes=60):
            return False, ("AI idea refused: less than an hour before the daily rollover "
                           f"({self.risk_cfg.rollover_utc} UTC)")
        how = (f"traded by the AI scanner ({self._account_kind()}, Auto)" if auto else
               f"offered by the AI scanner ({self._account_kind()}): Yes/No" if ask else f"confirmed by {actor}")
        why = f"AI chart idea (untested), {how}: {str(a.get('reasoning', ''))[:300]}"
        sig = Signal(AI_STRATEGY, symbol, side, spec.round_price(entry), spec.round_price(sl), spec.round_price(tp),
                     why, now, until, 0, timeframe="H1", created_at=tick.time)
        try:
            sig.validate()
        except ValueError as e:
            return False, f"AI idea refused: {e}"
        m15 = closed_bars(self.client, symbol, "M15", 120, now)
        if ask:  # the normal approval: risk check now, the order only after a Yes (re-checked at that price)
            self.handle_signal(sig, bars=m15 if len(m15) else None, ask=True)
            row = self.repo.get_signal(sig.id)
            status, why = (row.status, row.status_reason or "") if row else ("?", "")
            head = f"{side.value.upper()} {symbol} @ {sig.entry} sl {sig.sl} tp {sig.tp}"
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
