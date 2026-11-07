"""Scalping the US open on BTCUSD (FR-52): the first M5 close beyond the 13:30-14:00 UTC opening range.

The same rules as session_breakout (bot/strategies/session_breakout.py) with the US-open range, a floor on the
range width (min_range_atr), the scalper's spread rule (max_spread_stop_frac) and a short hold (max_hold_minutes),
all from ScalpBreakoutParams. Its trades count with the scalping strategies (own daily cap, FR-43) and it is the
second engine the owner can switch on for BTCUSD (bot/scalping.py). Research: docs/research-report-scalp_btc.md.
"""

from __future__ import annotations

from bot.strategies.session_breakout import SessionBreakout


class ScalpBreakout(SessionBreakout):
    name = "scalp_breakout"
    range_name = "US-open"
