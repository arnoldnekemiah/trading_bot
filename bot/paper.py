"""Watch-mode paper trades: log the signal's entry, SL and TP and record what the market then did.

Outcomes use bot.fills (same rules as the backtester): closed M1 bars since the last check, then the live tick;
time exit at the window close. Break-even, trailing and the stale exit (the strategy's `management`) run after each
M1 bar in bot.fills.TradeManager, the same object the backtester and the live bot use (FR-56), with the ATR of the
strategy's own timeframe as it was known at that bar. After a restart a trade is rebuilt from its open (the M1 bars
replayed from the initial stop), so the result is the one an uninterrupted run would have given. Paper trades have
no size: results are in R (profit stays empty).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

import pandas as pd
from loguru import logger

from bot.bus import Bus, EventType
from bot.domain import Side, Signal, Tick
from bot.fills import (
    TradeManager,
    blended_exit,
    exit_label,
    partial_hit,
    partial_level,
    r_multiple,
    resolve_bar_exit,
    resolve_tick_exit,
)
from bot.market import chart_payload
from bot.mt5_client import MT5Client

NO_BARS = pd.DataFrame(columns=["open", "high", "low", "close", "spread"])


class PaperTracker:
    def __init__(self, client: MT5Client, repo, bus: Bus):
        self.client, self.repo, self.bus = client, repo, bus
        self._checked: dict[int, datetime] = {}
        self._partial: dict[int, float] = {}  # trade id -> price of the partial take-profit taken (FR-48)
        self._stale_checked: set[int] = set()  # trades whose one stale check was made (and passed)
        # (strategy, symbol) -> (Management, the ATR of the strategy timeframe[, the timeframe]); set by the engine.
        # The ATR is an AtrAsOf (its value as known at each M1 bar), a plain number, or None
        self.management: Callable[[str, str], tuple | None] | None = None

    def open(self, signal: Signal, tick: Tick, spread_pts: float, risk_version: int | None = None) -> int:
        trade_id = self.repo.open_trade(
            kind="paper", signal_id=signal.id, strategy=signal.strategy, config_version=signal.config_version,
            risk_config_version=risk_version,
            symbol=signal.symbol, side=signal.side.value, magic=0, position_ticket=None, volume=0.0,
            open_time=tick.time, open_price=signal.entry, requested_price=signal.entry, sl=signal.sl, tp=signal.tp,
            initial_sl=signal.sl, expires_at=signal.expires_at, spread_at_entry=spread_pts, slippage_points=0.0)
        self._checked[trade_id] = tick.time
        return trade_id

    def update(self, now: datetime) -> int:
        closed = 0
        for t in self.repo.open_trades("paper"):
            try:
                if self._update_one(t, now):
                    closed += 1
            except Exception as e:
                logger.error("paper trade {} update failed: {}", t.id, e)
        return closed

    def _update_one(self, t, now: datetime) -> bool:
        side = Side(t.side)
        spec = self.client.spec(t.symbol)
        rebuilt = t.id not in self._checked  # first look after a (re)start: replay the trade from its open
        since = t.open_time if rebuilt else self._checked[t.id]
        if rebuilt:
            self._partial.pop(t.id, None)
            self._stale_checked.discard(t.id)
        hit, when = None, now
        sl = t.initial_sl if rebuilt and t.initial_sl is not None else t.sl
        mg = self.management(t.strategy, t.symbol) if self.management else None
        m, a = (mg[0], mg[1]) if mg is not None else (None, None)
        tf = mg[2] if mg is not None and len(mg) > 2 else timedelta(minutes=5)
        p_level = partial_level(side, t.open_price, t.initial_sl, m.partial_tp_r) if m is not None and m.partial_tp_r \
            else None
        mgr = TradeManager(side, t.open_price, t.initial_sl, m, open_time=t.open_time, tf=tf,
                           round_price=spec.round_price, sl=sl,
                           stale_checked=t.id in self._stale_checked) if m is not None else None
        reason = price = None
        # FR-57: the M1 bars cross the MT5 bridge; they are read only when a bar can have closed since the last
        # look (the loop runs every 0.5 s: 119 of 120 reads per trade per minute found nothing new)
        if now - since >= timedelta(minutes=1):
            m1 = self.client.bars_range(t.symbol, "M1", since, now)
            m1 = m1[(m1.index > pd.Timestamp(t.open_time)) & (m1.index + timedelta(minutes=1) <= pd.Timestamp(now))]
        else:
            m1 = NO_BARS
        for ts, r in m1.iterrows():
            spread = float(r["spread"]) * spec.point
            hit = resolve_bar_exit(side, sl, t.tp, float(r["high"]), float(r["low"]), spread, open_bid=float(r["open"]))
            if p_level is not None and t.id not in self._partial and not (hit and hit.reason != "tp") \
                    and partial_hit(side, p_level, float(r["high"]), float(r["low"]), spread):
                self._partial[t.id] = p_level  # FR-48: part of the trade banked at this price
            if hit:
                when = ts.to_pydatetime() + timedelta(seconds=59)
                break
            if mgr is None:
                continue
            close_px = float(r["close"]) + (spread if side is Side.SELL else 0.0)
            bar_end = ts.to_pydatetime() + timedelta(minutes=1)
            atr_now = a.at(bar_end) if hasattr(a, "at") else a
            if mgr.after_bar(bar_end, close_px, atr_now) == "stale":
                reason, price, when = "stale", close_px, ts.to_pydatetime() + timedelta(seconds=59)
                break
            sl = mgr.sl
        if mgr is not None and mgr.stale_checked:
            self._stale_checked.add(t.id)
        if len(m1):
            self._checked[t.id] = m1.index[-1].to_pydatetime() + timedelta(minutes=1)
        elif rebuilt:
            self._checked[t.id] = since
        if sl != t.sl and hit is None and reason is None:
            self.repo.update_trade(t.id, sl=sl)
        tick = None
        if hit is None and reason is None:
            tick = self.client.tick(t.symbol)
            hit = resolve_tick_exit(side, sl, t.tp, tick.bid, tick.ask)
        if hit:
            reason = hit.reason
            if reason == "sl":
                reason = exit_label(side, t.open_price, t.initial_sl, sl)
            price = hit.price
        if hit is None and reason is None and t.expires_at is not None and now >= t.expires_at:
            reason, price = "time", tick.price_for(side, closing=True)
        if reason is None:
            return False
        partial_px = self._partial.pop(t.id, None)
        price = blended_exit(partial_px, m.partial_fraction if m is not None else 0.5, price)
        r = round(r_multiple(side, t.open_price, price, t.initial_sl), 3)
        self.repo.close_trade(t.id, close_time=when, close_price=spec.round_price(price), close_reason=reason,
                              profit=None, commission=None, swap=None, r_multiple=r,
                              chart=chart_payload(self.client, t.symbol, t.open_time, when))
        self._checked.pop(t.id, None)
        self._stale_checked.discard(t.id)
        self.bus.publish_event(EventType.PAPER_CLOSED, {"trade_id": t.id, "signal_id": t.signal_id, "symbol": t.symbol,
                                                         "side": t.side, "reason": reason, "r": r})
        return True
