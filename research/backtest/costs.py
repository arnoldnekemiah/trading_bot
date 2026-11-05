"""Trading costs for backtests: spread (from bars), commission, swap and slippage (PRD "Validation")."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from bot.config import parse_hhmm
from bot.domain import Side, SymbolSpec


@dataclass(frozen=True)
class CostModel:
    commission_per_lot_side: float = 0.0  # account currency per lot per side (Raw/Zero accounts)
    slippage_points: float = 0.0  # adverse slippage on market fills (entry, SL, time exit)
    # adverse slippage on take-profit fills: 0 by default (a TP is a limit at the broker); the lab sets it from the
    # live bot's measured exit slippage when it has enough trades (FR-47)
    tp_slippage_points: float = 0.0
    spread_multiplier: float = 1.0  # stress: scale every spread
    rollover_spread_multiplier: float = 1.0  # stress: extra scale during the rollover hour
    rollover_utc: str = "21:00"
    triple_swap_weekday: int = 2  # python weekday (Wednesday) for forex triple swap
    swap_in_points: bool = True  # Exness quotes swaps in points (swap_mode 1)

    def spread_price(self, spread_points: float, spec: SymbolSpec, at: datetime) -> float:
        mult = self.spread_multiplier
        h, _ = parse_hhmm(self.rollover_utc)
        if at.hour == h:
            mult *= self.rollover_spread_multiplier
        return spread_points * spec.point * mult

    def commission(self, volume: float) -> float:
        return -2 * self.commission_per_lot_side * volume

    def rollovers(self, open_time: datetime, close_time: datetime) -> list[datetime]:
        h, m = parse_hhmm(self.rollover_utc)
        t = open_time.replace(hour=h, minute=m, second=0, microsecond=0)
        if t <= open_time:
            t += timedelta(days=1)
        out = []
        while t <= close_time:
            out.append(t)
            t += timedelta(days=1)
        return out

    def swap(self, spec: SymbolSpec, side: Side, volume: float, open_time: datetime, close_time: datetime) -> float:
        rate = spec.swap_long if side is Side.BUY else spec.swap_short
        nights = 0
        for t in self.rollovers(open_time, close_time):
            if spec.is_crypto:
                nights += 1
            elif t.weekday() < 5:
                nights += 3 if t.weekday() == self.triple_swap_weekday else 1
        if not nights or not rate:
            return 0.0
        if self.swap_in_points:
            return rate * spec.point / spec.tick_size * spec.tick_value * volume * nights
        return rate * volume * nights
