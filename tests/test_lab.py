"""Strategy lab helpers (research/run_research.py, research/grids.py)."""

from datetime import date

import pandas as pd

from research.grids import GRIDS, TIMEFRAMES, combos
from research.run_research import nested, nfp_days, pf_r, r_stats, sl


def test_grids_cover_every_engine_and_build_valid_configs():
    from bot.config import StrategyConfig, deep_merge, load_strategy_config
    from tests.conftest import FIXTURE_CONFIG

    for name in GRIDS:
        assert name in TIMEFRAMES
        base = load_strategy_config(name, FIXTURE_CONFIG)
        extra = [[{"window_start_utc": "22:00"}]] if name == "quiet_range" else None
        for params in combos(name, extra)[:5]:
            StrategyConfig(name=name, magic=1, timeframe=TIMEFRAMES[name], symbols=["XAUUSD"],
                           defaults=deep_merge(base.defaults, nested(params)))


def test_r_helpers():
    t = pd.DataFrame({"r_multiple": [2.0, -1.0, -1.0, 1.0],
                      "open_time": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"], utc=True)})
    assert pf_r(t) == 1.5
    assert r_stats(t)["sum_r"] == 1.0 and r_stats(t)["win_rate"] == 0.5
    assert len(sl(t, pd.Timestamp("2024-02-01", tz="UTC"), pd.Timestamp("2024-04-01", tz="UTC"))) == 2
    assert nested({"exit.rr": 2, "confirm": "touch"}) == {"exit": {"rr": 2}, "confirm": "touch"}


def test_nfp_first_fridays():
    days = nfp_days(date(2025, 1, 1), date(2025, 3, 31))
    assert days == [date(2025, 1, 3), date(2025, 2, 7), date(2025, 3, 7)]
