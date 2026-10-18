"""SL/TP exit resolution shared by the backtester, the paper tracker and the mock broker.

Bars carry bid prices (MT5 convention). Buys exit at bid, sells at ask = bid + spread.
When SL and TP are both inside one bar we assume SL first (conservative).
"""

from __future__ import annotations

from dataclasses import dataclass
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
