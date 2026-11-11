"""SL/TP exit resolution and open-trade management shared by the backtester, the paper tracker, the mock broker and
the live bot (managed_sl).

Bars carry bid prices (MT5 convention). Buys exit at bid, sells at ask = bid + spread.
When SL and TP are both inside one bar we assume SL first (conservative).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from bot.domain import Side


@dataclass(frozen=True)
class ExitHit:
    reason: Literal["sl", "tp"]
    price: float


def resolve_bar_exit(
    side: Side,
    sl: float | None,
    tp: float | None,
    high_bid: float,
    low_bid: float,
    spread: float,
    open_bid: float | None = None,
) -> ExitHit | None:
    """Exit inside one bar. `spread` is in price units. `open_bid` enables gap fills past the SL."""
    if side is Side.BUY:
        hi, lo, op = high_bid, low_bid, open_bid
        hit_sl = sl is not None and lo <= sl
        hit_tp = tp is not None and hi >= tp
        gapped_sl = sl is not None and op is not None and op <= sl
    else:
        hi, lo = high_bid + spread, low_bid + spread
        op = None if open_bid is None else open_bid + spread
        hit_sl = sl is not None and hi >= sl
        hit_tp = tp is not None and lo <= tp
        gapped_sl = sl is not None and op is not None and op >= sl
    if hit_sl:
        return ExitHit("sl", op if gapped_sl else sl)
    if hit_tp:
        return ExitHit("tp", tp)
    return None


def resolve_tick_exit(side: Side, sl: float | None, tp: float | None, bid: float, ask: float) -> ExitHit | None:
    price = bid if side is Side.BUY else ask
    if side is Side.BUY:
        if sl is not None and price <= sl:
            return ExitHit("sl", price)
        if tp is not None and price >= tp:
            return ExitHit("tp", tp)
    else:
        if sl is not None and price >= sl:
            return ExitHit("sl", price)
        if tp is not None and price <= tp:
            return ExitHit("tp", tp)
    return None


def r_multiple(side: Side, entry: float, exit_price: float, initial_sl: float) -> float:
    risk = abs(entry - initial_sl)
    if risk == 0:
        return 0.0
    return (exit_price - entry) * side.sign / risk


def managed_sl(side: Side, entry: float, initial_sl: float, current_sl: float, price: float,
               breakeven_at_r: float | None, trail_distance: float | None,
               trail_after_r: float | None = None) -> float | None:
    """New SL for break-even / trailing rules (FR-13), only ever moving in the trade's favour; else None.
    `price` is the closing price (bid for a buy, ask for a sell); trailing starts once the trade is trail_after_r R
    in profit (at once when None). Shared by the live bot, the paper tracker and the backtester."""
    risk = abs(entry - initial_sl)
    if risk <= 0:
        return None
    profit_r = (price - entry) * side.sign / risk
    candidates = []
    if breakeven_at_r is not None and profit_r >= breakeven_at_r:
        candidates.append(entry)
    if trail_distance is not None and (trail_after_r is None or profit_r >= trail_after_r):
        candidates.append(price - side.sign * trail_distance)
    if not candidates:
        return None
    best = max(candidates) if side is Side.BUY else min(candidates)
    improves = best > current_sl if side is Side.BUY else best < current_sl
    return best if improves else None


def profit_r(side: Side, entry: float, initial_sl: float, price: float) -> float:
    """Where the trade stands in R at `price` (the closing price: bid for a buy, ask for a sell)."""
    risk = abs(entry - initial_sl)
    return (price - entry) * side.sign / risk if risk > 0 else 0.0


def partial_level(side: Side, entry: float, initial_sl: float, partial_tp_r: float) -> float:
    """The price at which partial_tp_r R of profit is reached (FR-48 partial take-profit)."""
    return entry + side.sign * partial_tp_r * abs(entry - initial_sl)


def partial_hit(side: Side, level: float, high_bid: float, low_bid: float, spread: float) -> bool:
    """Did the bar reach the partial take-profit level (a buy on the bid high, a sell on the ask low)."""
    return high_bid >= level if side is Side.BUY else low_bid + spread <= level


def blended_exit(partial_price: float | None, fraction: float, exit_price: float) -> float:
    """One exit price for a trade closed in two parts: `fraction` at `partial_price`, the rest at `exit_price`
    (None = no partial). Profit, R and the journal then stay single-leg (FR-48)."""
    return exit_price if partial_price is None else fraction * partial_price + (1 - fraction) * exit_price


def stale(side: Side, entry: float, initial_sl: float, price: float, min_r: float) -> bool:
    """FR-48 stale exit: after the waiting time, a trade still under `min_r` R in profit is closed."""
    return profit_r(side, entry, initial_sl, price) < min_r


def exit_label(side: Side, entry: float, initial_sl: float, sl: float) -> str:
    """Why a stop-out happened: the original stop ("sl"), the stop moved to the entry ("be") or a trailed stop."""
    if sl == initial_sl:
        return "sl"
    return "be" if sl == entry else "trail"


def stop_label(side: Side, entry: float, initial_sl: float | None, sl: float | None, reason: str) -> str:
    """The exit reason of a live trade the broker closed at its stop: "be" or "trail" when the bot had moved the
    stop in the trade's favour (as the paper tracker and the backtester call it, FR-56), else `reason` unchanged.
    A stop widened by hand (moved against the trade) stays "sl"."""
    if reason != "sl" or sl is None or initial_sl is None or (sl - initial_sl) * side.sign <= 0:
        return reason
    return exit_label(side, entry, initial_sl, sl)


@dataclass
class TradeManager:
    """The management of one open trade after each closed fine (M1) bar: the stale check, once, then break-even and
    trailing. The one implementation of the backtester, the paper tracker and the live bot (FR-56), so the stop
    moves at the same moments, by the same rule, in all three. The live bot used to check on every tick, 0.5 s
    apart, which moved stops earlier than anything the lab had tested.

    `m`: the strategy's Management settings; `tf`: the strategy's bar length (the stale wait is counted in those
    bars); `sl`: the stop in force, moved in place; `round_price`: the symbol's price rounding. Partial
    take-profits and the exits at SL / TP / time stay with the caller: they are fills, not stop moves."""

    side: Side
    entry: float
    initial_sl: float
    m: object
    open_time: datetime
    tf: timedelta
    round_price: Callable[[float], float]
    sl: float | None = None
    stale_checked: bool = False

    def __post_init__(self) -> None:
        if self.sl is None:
            self.sl = self.initial_sl
        step_r = getattr(self.m, "min_step_r", None)
        self.min_step = (step_r or 0.0) * abs(self.entry - self.initial_sl)

    def after_bar(self, bar_end: datetime, close_px: float, atr_now: float | None) -> str | None:
        """After a closed fine bar that hit neither SL nor TP. `close_px`: the bar's closing price on the closing
        side (bid for a buy, ask for a sell); `atr_now`: the ATR of the strategy timeframe known at `bar_end`
        (None or NaN: no trailing yet). Returns "stale" when the trade is to be closed at `close_px` now;
        otherwise None, with `self.sl` moved if the rules moved it."""
        m = self.m
        if m.stale_after_bars and not self.stale_checked and bar_end >= self.open_time + m.stale_after_bars * self.tf:
            self.stale_checked = True  # once: a trade in profit at the check runs on
            if stale(self.side, self.entry, self.initial_sl, close_px, m.stale_min_r):
                return "stale"
        if m.breakeven_at_r is None and m.trail_atr_mult is None:
            return None
        ok = atr_now is not None and atr_now == atr_now
        trail = atr_now * m.trail_atr_mult if m.trail_atr_mult is not None and ok else None
        new = managed_sl(self.side, self.entry, self.initial_sl, self.sl, close_px, m.breakeven_at_r, trail,
                         m.trail_after_r)
        if new is not None:
            new = self.round_price(new)
            if abs(new - self.sl) >= self.min_step:
                self.sl = new
        return None
