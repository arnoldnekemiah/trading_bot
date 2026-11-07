"""Parameter grids for the strategy lab. Each grid is a list of dimensions; each dimension is a list of parameter
fragments (dotted keys); a combination merges one fragment per dimension."""

from __future__ import annotations

import itertools

SESSIONS = {
    "london+ny": {"session.start_utc": "07:00", "session.end_utc": "17:00"},
    "london": {"session.start_utc": "07:00", "session.end_utc": "12:00"},
    "ny": {"session.start_utc": "12:00", "session.end_utc": "17:00"},
}
# FR-52 (BTCUSD scalping): the US hours that carry about half of BTC's daily variance, or every hour (apart from
# SESSIONS so the zone engines' grids stay as they were)
SCALP_SESSIONS = {**SESSIONS,
                  "us": {"session.start_utc": "13:00", "session.end_utc": "21:00"},
                  "all": {"session.start_utc": "00:00", "session.end_utc": "23:59"}}

# Every new dimension is a hypothesis the lab must confirm; an empty fragment {} keeps today's behaviour.
STOP_FILTER = [{}, {"exit.min_stop_atr": 1.0}]  # zones: skip stops below 1 ATR (tiny stops = noise, huge lots)
# Asian range end: fixed UTC (the old DST proxy pair) or the London clock (08:00 local = the London open all year)
BREAKOUT_CLOCK = [{"range_end_utc": "06:00"}, {"range_end_utc": "07:00"},
                  {"tz": "Europe/London", "range_end_utc": "08:00"}]

GRIDS: dict[str, list[list[dict]]] = {
    "order_block": [
        [{"displacement_atr": v} for v in (1.2, 1.5, 2.0)],
        [{"confirm": "touch"}, {"confirm": "rejection"}],
        [{"trend_filter": "none"}, {"trend_filter": "ema"}],
        [{"exit.rr": v} for v in (1.5, 2.0, 3.0)],
        list(SESSIONS.values()),
        [{"max_zone_age_bars": 48}, {"max_zone_age_bars": 96}],
        STOP_FILTER,
    ],
    "supply_demand": [
        [{"displacement_atr": v} for v in (1.2, 1.5, 2.0)],
        [{"base_max_range_atr": 0.6}, {"base_max_range_atr": 1.0}],
        [{"confirm": "touch"}, {"confirm": "rejection"}],
        [{"trend_filter": "none"}, {"trend_filter": "ema"}],
        [{"exit.rr": v} for v in (1.5, 2.0, 3.0)],
        [SESSIONS["london+ny"], SESSIONS["ny"]],
        STOP_FILTER,
    ],
    "session_breakout": [
        [{"buffer_atr": 0.0}, {"buffer_atr": 0.2}],
        [{"sl": "range_mid"}, {"sl": "atr"}],  # range_opposite = 5-ATR stops with 1-2R targets inside a session
        [{"rr": v} for v in (1.0, 1.5, 2.0)],
        [{"entry_end_utc": "09:00"}, {"entry_end_utc": "11:00"}],
        [{"trend_filter": "none"}, {"trend_filter": "ema"}],
        BREAKOUT_CLOCK,
        [{"max_range_atr": None}, {"max_range_atr": 5.0}],  # median Asian range is 4.6-5.5 ATR(14, M15)
    ],
    # volume_profile: which setups (the "80% rule" value-area reversal alone, breakout alone, ...), which session
    # the profile describes (the UTC day or London+New York), whether the POC sequence and the tick-volume filter
    # add anything, target size and entry hours
    "volume_profile": [
        [{"setups": ["breakout", "va_reversal", "poc_bounce"]}, {"setups": ["breakout", "poc_bounce"]},
         {"setups": ["breakout"]}, {"setups": ["va_reversal"]}],
        [{"profile_start_utc": "00:00", "profile_end_utc": "00:00"},
         {"profile_start_utc": "07:00", "profile_end_utc": "21:00"}],
        [{"poc_trend": "none"}, {"poc_trend": "sequence"}],
        [{"breakout_volume_mult": 0.0}, {"breakout_volume_mult": 1.5}],
        [{"exit.rr": v} for v in (1.5, 2.0, 3.0)],
        [SESSIONS["london+ny"], SESSIONS["london"]],
    ],
    # quiet_range: the window starts come from research/windows.py per symbol (added by the lab)
    "quiet_range": [
        [{"entry.confirm": "rsi"}, {"entry.confirm": "bollinger", "entry.bb_std": 1.5}],
        [{"exit.sl_atr_mult": 1.0}, {"exit.sl_atr_mult": 2.0}],
        [{"exit.tp": "mid"}, {"exit.tp": "opposite"}],
        [{"vol_filter.max_percentile": 80}],
        [{}, {"entry.max_edge_overshoot_atr": 0.5}],
    ],
    # scalp_reversion (FR-43): how wide the band, whether to wait for the close back inside, how small the target,
    # whether the EMA trend must agree, and the busiest hours only (London + New York), New York alone, the US
    # hours or every hour (FR-52: BTCUSD trades all day)
    "scalp_reversion": [
        [{"bb_std": 2.0}, {"bb_std": 2.5}],
        [{"confirm": "close"}, {"confirm": "reentry"}],
        [{"tp": "rr", "exit.rr": 0.8}, {"tp": "rr", "exit.rr": 1.0}, {"tp": "rr", "exit.rr": 1.5}, {"tp": "mid"}],
        [{"trend_filter": "none"}, {"trend_filter": "ema"}],
        [SCALP_SESSIONS[k] for k in ("london+ny", "ny", "us", "all")],
    ],
    # scalp_breakout (FR-52): how long the US-open range, how far the close must clear it, how narrow a range is
    # too narrow, where the stop goes and how far the target
    "scalp_breakout": [
        [{"range_end_utc": "14:00"}, {"range_end_utc": "14:30"}],
        [{"buffer_atr": 0.0}, {"buffer_atr": 0.1}],
        [{"min_range_atr": 0.5}, {"min_range_atr": 1.0}],
        [{"sl": "range_mid"}, {"sl": "range_opposite"}, {"sl": "atr", "sl_atr_mult": 1.0}],
        [{"rr": 1.0}, {"rr": 1.5}, {"rr": 2.0}],
    ],
}

GRIDS["trend_pullback"] = [  # FR-48: how long a pullback, how close a touch, the target, the fast EMA
    [{"pullback_bars": 2}, {"pullback_bars": 3}],
    [{"buffer_atr": 0.1}, {"buffer_atr": 0.3}],
    [{"exit.rr": v} for v in (1.5, 2.0, 3.0)],
    [{"ema_fast": 20}, {"ema_fast": 34}],
]

TIMEFRAMES = {"order_block": "M15", "supply_demand": "M15", "session_breakout": "M15", "quiet_range": "M5",
              "volume_profile": "M15", "scalp_reversion": "M5", "trend_pullback": "H1", "scalp_breakout": "M5"}


def combos(strategy: str, extra: list[list[dict]] | None = None) -> list[dict]:
    dims = GRIDS[strategy] + (extra or [])
    out = []
    for parts in itertools.product(*dims):
        params: dict = {}
        for frag in parts:
            params.update(frag)
        out.append(params)
    return out
