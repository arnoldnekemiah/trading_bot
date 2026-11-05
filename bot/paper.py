"""Watch-mode paper trades: log the signal's entry, SL and TP and record what the market then did.

Outcomes use bot.fills (same rules as the backtester): closed M1 bars since the last check, then the live tick;
time exit at the window close. Break-even / trailing (the strategy's `management`) moves the stop after each M1
bar with the same bot.fills.managed_sl as the backtester and the live bot. Paper trades have no size: results are
in R (profit stays empty).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

import pandas as pd
from loguru import logger

from bot.bus import Bus, EventType
from bot.domain import Side, Signal, Tick
from bot.fills import (
    blended_exit,
    exit_label,
    managed_sl,
    partial_hit,
    partial_level,
    r_multiple,
    resolve_bar_exit,
    resolve_tick_exit,
    stale,
)
from bot.market import chart_payload
from bot.mt5_client import MT5Client


class PaperTracker:
    def __init__(self, client: MT5Client, repo, bus: Bus):
        self.client, self.repo, self.bus = client, repo, bus
        self._checked: dict[int, datetime] = {}
        self._partial: dict[int, float] = {}  # trade id -> price of the partial take-profit taken (FR-48)
        # (strategy, symbol) -> (Management, ATR of the strategy timeframe or None[, the timeframe]); set by the
        # engine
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
        since = self._checked.get(t.id, t.open_time)
        hit, when, sl = None, now, t.sl
        mg = self.management(t.strategy, t.symbol) if self.management else None
        m, a = (mg[0], mg[1]) if mg is not None else (None, None)
        tf = mg[2] if mg is not None and len(mg) > 2 else timedelta(minutes=5)
        p_level = partial_level(side, t.open_price, t.initial_sl, m.partial_tp_r) if m is not None and m.partial_tp_r \
            else None
        stale_at = t.open_time + m.stale_after_bars * tf if m is not None and m.stale_after_bars else None
        reason = price = None
        m1 = self.client.bars_range(t.symbol, "M1", since, now)
        m1 = m1[(m1.index > pd.Timestamp(t.open_time)) & (m1.index + timedelta(minutes=1) <= pd.Timestamp(now))]
        for ts, r in m1.iterrows():
            spread = float(r["spread"]) * spec.point
            hit = resolve_bar_exit(side, sl, t.tp, float(r["high"]), float(r["low"]), spread, open_bid=float(r["open"]))
            if p_level is not None and t.id not in self._partial and not (hit and hit.reason != "tp") \
                    and partial_hit(side, p_level, float(r["high"]), float(r["low"]), spread):
                self._partial[t.id] = p_level  # FR-48: part of the trade banked at this price
            if hit:
                when = ts.to_pydatetime() + timedelta(seconds=59)
                break
            close_px = float(r["close"]) + (spread if side is Side.SELL else 0.0)
            if stale_at is not None and ts.to_pydatetime() + timedelta(minutes=1) >= stale_at:
                if stale(side, t.open_price, t.initial_sl, close_px, m.stale_min_r):
                    reason, price, when = "stale", close_px, ts.to_pydatetime() + timedelta(seconds=59)
                    break
                stale_at = None
            if m is not None and (m.breakeven_at_r is not None or m.trail_atr_mult is not None):
                trail = a * m.trail_atr_mult if m.trail_atr_mult is not None and a else None
                new = managed_sl(side, t.open_price, t.initial_sl, sl, close_px, m.breakeven_at_r, trail,
                                 m.trail_after_r)
                if new is not None:
                    sl = spec.round_price(new)
        if len(m1):
            self._checked[t.id] = m1.index[-1].to_pydatetime() + timedelta(minutes=1)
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
        self.bus.publish_event(EventType.PAPER_CLOSED, {"trade_id": t.id, "signal_id": t.signal_id, "symbol": t.symbol,
                                                         "side": t.side, "reason": reason, "r": r})
        return True
