"""Parameter grids for the strategy lab. Each grid is a list of dimensions; each dimension is a list of parameter
fragments (dotted keys); a combination merges one fragment per dimension."""

from __future__ import annotations

import itertools

SESSIONS = {
    "london+ny": {"session.start_utc": "07:00", "session.end_utc": "17:00"},
    "london": {"session.start_utc": "07:00", "session.end_utc": "12:00"},
    "ny": {"session.start_utc": "12:00", "session.end_utc": "17:00"},
}

GRIDS: dict[str, list[list[dict]]] = {
    "order_block": [
        [{"displacement_atr": v} for v in (1.2, 1.5, 2.0)],
        [{"confirm": "touch"}, {"confirm": "rejection"}],
        [{"trend_filter": "none"}, {"trend_filter": "ema"}],
        [{"exit.rr": v} for v in (1.5, 2.0, 3.0)],
        list(SESSIONS.values()),
        [{"max_zone_age_bars": 48}, {"max_zone_age_bars": 96}],
    ],
    "supply_demand": [
        [{"displacement_atr": v} for v in (1.2, 1.5, 2.0)],
        [{"base_max_range_atr": 0.6}, {"base_max_range_atr": 1.0}],
        [{"confirm": "touch"}, {"confirm": "rejection"}],
        [{"trend_filter": "none"}, {"trend_filter": "ema"}],
        [{"exit.rr": v} for v in (1.5, 2.0, 3.0)],
        [SESSIONS["london+ny"], SESSIONS["ny"]],
    ],
    "session_breakout": [
        [{"buffer_atr": 0.0}, {"buffer_atr": 0.2}],
        [{"sl": "range_mid"}, {"sl": "range_opposite"}, {"sl": "atr"}],
        [{"rr": v} for v in (1.0, 1.5, 2.0)],
        [{"entry_end_utc": "09:00"}, {"entry_end_utc": "11:00"}],
        [{"trend_filter": "none"}, {"trend_filter": "ema"}],
        [{"range_end_utc": "06:00"}, {"range_end_utc": "07:00"}],
    ],
    # quiet_range: the window starts come from research/windows.py per symbol (added by the lab)
    "quiet_range": [
        [{"entry.confirm": "rsi"}, {"entry.confirm": "bollinger", "entry.bb_std": 1.5}],
        [{"exit.sl_atr_mult": 1.0}, {"exit.sl_atr_mult": 2.0}],
        [{"exit.tp": "mid"}, {"exit.tp": "opposite"}],
        [{"vol_filter.max_percentile": 80}],
    ],
}

TIMEFRAMES = {"order_block": "M15", "supply_demand": "M15", "session_breakout": "M15", "quiet_range": "M5"}


def combos(strategy: str, extra: list[list[dict]] | None = None) -> list[dict]:
    dims = GRIDS[strategy] + (extra or [])
    out = []
    for parts in itertools.product(*dims):
        params: dict = {}
        for frag in parts:
            params.update(frag)
        out.append(params)
    return out
