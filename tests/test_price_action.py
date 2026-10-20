"""Order block, supply/demand and session breakout engines on hand-built M15 bars."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from bot.config import StrategyConfig
from bot.domain import Side, Tick
from bot.strategies import MarketData, OrderBlock, SessionBreakout, SupplyDemand
from bot.strategies.structure import confirmed_swings, exit_time, in_window

DAY = datetime(2026, 10, 14, tzinfo=UTC)  # Wednesday
TF = timedelta(minutes=15)


def frame(rows: list[tuple[float, float, float, float]], end_open: datetime) -> pd.DataFrame:
    idx = pd.date_range(end=end_open, periods=len(rows), freq="15min", tz="UTC")
    o, h, lo, c = (list(x) for x in zip(*rows, strict=True))
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "tick_volume": 100, "spread": 10}, index=idx)


def flat(n: int, px: float = 1.2700, wig: float = 0.0004) -> list[tuple]:
    out = []
    for k in range(n):
        o = px + (wig if k % 2 else -wig) / 2
        c = px - (wig if k % 2 else -wig) / 2
        out.append((o, max(o, c) + wig / 2, min(o, c) - wig / 2, c))
    return out


def tick(bars: pd.DataFrame, spread: float = 0.0001) -> Tick:
    bid = float(bars["close"].iat[-1])
    return Tick("GBPUSD", bars.index[-1].to_pydatetime() + TF, round(bid, 5), round(bid + spread, 5))


def zone_cfg(name: str, **defaults) -> StrategyConfig:
    base = {"trend_filter": "none", "session": {"start_utc": "00:00", "end_utc": "23:59"},
            "max_zone_age_bars": 40, "displacement_atr": 2.0}
    base.update(defaults)
    return StrategyConfig(name=name, version=2, magic=9, timeframe="M15", symbols=["GBPUSD"], defaults=base)


@pytest.fixture
def spec(client):
    return client.spec("GBPUSD")


def bullish_ob_bars(touch_low: float, touch_close: float) -> pd.DataFrame:
    rows = flat(60)
    rows += [(1.2700, 1.2712, 1.2698, 1.2710), (1.2710, 1.2714, 1.2704, 1.2706)]  # swing high ~1.2714 forms
    rows += flat(4, 1.2705, 0.0003)
    rows += [(1.2706, 1.2707, 1.2696, 1.2698)]  # last down-close candle = order block [1.2696, 1.2707]
    rows += [(1.2698, 1.2752, 1.2697, 1.2750)]  # impulse: breaks the swing high
    rows += [(1.2750, 1.2760, 1.2738, 1.2745), (1.2745, 1.2748, 1.2725, 1.2730), (1.2730, 1.2735, 1.2715, 1.2720)]
    rows += [(1.2720, 1.2722, touch_low, touch_close)]  # returns to the order block
    return frame(rows, DAY + timedelta(hours=10))


def test_order_block_buy_on_first_touch(spec):
    bars = bullish_ob_bars(1.2704, 1.2709)
    d = OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), zone_cfg("order_block"))
    s = d.signal
    assert s is not None, d.reason
    assert s.side is Side.BUY and s.strategy == "order_block" and s.config_version == 2
    assert s.sl < 1.2696  # beyond the order block's distal line plus buffer
    assert s.tp == pytest.approx(s.entry + 2.0 * (s.entry - s.sl), abs=2e-5)
    assert s.expires_at <= bars.index[-1].to_pydatetime() + TF + timedelta(minutes=480)


def test_order_block_rejection_mode_needs_close_back_above(spec):
    bars = bullish_ob_bars(1.2704, 1.2705)  # touched but closed inside the zone
    cfg = zone_cfg("order_block", confirm="rejection")
    assert OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), cfg).signal is None
    bars = bullish_ob_bars(1.2704, 1.2709)  # closed back above the proximal line (1.2707)
    assert OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), cfg).signal is not None


def test_order_block_needs_break_of_structure(spec):
    bars = bullish_ob_bars(1.2704, 1.2709)
    bars.iloc[-5, bars.columns.get_loc("close")] = 1.2712  # impulse no longer closes above the 1.2714 swing
    bars.iloc[-5, bars.columns.get_loc("high")] = 1.2713
    d = OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), zone_cfg("order_block"))
    assert d.signal is None


def test_order_block_trend_filter(spec):
    bars = bullish_ob_bars(1.2704, 1.2709)
    cfg = zone_cfg("order_block", trend_filter="ema", ema_period=20)
    d = OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), cfg)
    assert d.signal is not None or d.reason == "against the EMA trend"


def test_supply_zone_sell(spec):
    rows = flat(60, 1.2800)
    rows += [(1.2800, 1.2803, 1.2797, 1.2801), (1.2801, 1.2804, 1.2798, 1.2799)]  # base
    rows += [(1.2799, 1.2800, 1.2740, 1.2742)]  # drop: leg-out
    rows += [(1.2742, 1.2760, 1.2738, 1.2755), (1.2755, 1.2780, 1.2750, 1.2775)]
    rows += [(1.2775, 1.2799, 1.2770, 1.2790)]  # back up to the supply's proximal line (1.2799)
    bars = frame(rows, DAY + timedelta(hours=11))
    d = SupplyDemand().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), zone_cfg("supply_demand"))
    s = d.signal
    assert s is not None, d.reason
    assert s.side is Side.SELL and s.sl > 1.2804 and s.tp < s.entry


def test_used_zone_is_not_traded_twice(spec):
    rows = flat(60, 1.2800)
    rows += [(1.2800, 1.2803, 1.2797, 1.2801), (1.2801, 1.2804, 1.2798, 1.2799)]
    rows += [(1.2799, 1.2800, 1.2740, 1.2742)]
    rows += [(1.2742, 1.2800, 1.2738, 1.2790)]  # first touch (consumed)
    rows += [(1.2790, 1.2792, 1.2760, 1.2765), (1.2765, 1.2799, 1.2760, 1.2790)]  # second touch
    bars = frame(rows, DAY + timedelta(hours=11))
    d = SupplyDemand().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), zone_cfg("supply_demand"))
    assert d.signal is None and "no fresh" in d.reason


def breakout_bars(last_close: float) -> pd.DataFrame:
    start = DAY - timedelta(days=1)
    idx = pd.date_range(start, DAY + timedelta(hours=7), freq="15min", tz="UTC")
    n = len(idx)
    rng = np.random.default_rng(1)
    close = 1.2710 + rng.uniform(-0.0008, 0.0008, n)
    open_ = np.concatenate([[1.2710], close[:-1]])
    bars = pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + 0.0002,
                         "low": np.minimum(open_, close) - 0.0002, "close": close, "tick_volume": 1, "spread": 10},
                        index=idx)
    bars.iloc[-1] = [close[-2], last_close + 0.0001, close[-2] - 0.0001, last_close, 1, 10]  # 07:00 bar
    return bars


def br_cfg(**kw) -> StrategyConfig:
    return StrategyConfig(name="session_breakout", version=1, magic=8, timeframe="M15", symbols=["GBPUSD"],
                          defaults=kw)


def test_breakout_buy_after_asian_range(spec):
    bars = breakout_bars(1.2740)
    d = SessionBreakout().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), br_cfg())
    s = d.signal
    assert s is not None, d.reason
    rng = bars[(bars.index >= DAY) & (bars.index < DAY + timedelta(hours=7))]
    mid = (rng["high"].max() + rng["low"].min()) / 2
    assert s.side is Side.BUY and s.sl == pytest.approx(mid, abs=1e-5)
    assert s.tp == pytest.approx(s.entry + 1.5 * (s.entry - s.sl), abs=2e-5)
    assert s.expires_at == DAY + timedelta(hours=16)


def test_breakout_inside_range_and_window_rules(spec):
    bars = breakout_bars(1.2710)
    assert SessionBreakout().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), br_cfg()).reason == "no breakout"
    bars = breakout_bars(1.2740)
    d = SessionBreakout().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), br_cfg(max_range_atr=0.5))
    assert d.signal is None and "too wide" in d.reason
    late = bars.copy()
    late.index = late.index + timedelta(hours=5)  # bar closes at 12:15, after entry_end
    assert SessionBreakout().evaluate(MarketData("GBPUSD", late, tick(late), spec), br_cfg()).signal is None


def test_breakout_wanted_mask_excludes_range_bars():
    idx = pd.date_range(DAY + timedelta(hours=6, minutes=30), periods=4, freq="15min", tz="UTC")
    mask = SessionBreakout().wanted_mask(idx, br_cfg(), "GBPUSD")  # bars closing 06:45, 07:00, 07:15, 07:30
    assert mask.tolist() == [False, False, True, True]


def test_structure_helpers():
    assert in_window(23 * 60, "22:00", "02:00") and not in_window(12 * 60, "22:00", "02:00")
    t = datetime(2026, 10, 14, 19, 0, tzinfo=UTC)
    assert exit_time(t, 480, True, "21:00") == datetime(2026, 10, 14, 20, 55, tzinfo=UTC)
    assert exit_time(t, 60, True, "21:00") == datetime(2026, 10, 14, 20, 0, tzinfo=UTC)
    h = np.array([1, 2, 5, 2, 1, 1, 1], float)
    sh, _ = confirmed_swings(h, h - 1, 2)
    assert np.isnan(sh[3]) and sh[4] == 5  # the swing at index 2 is only known two bars later


def test_new_strategies_in_config_registry(strat_cfg):
    from bot.config import load_strategy_config
    from tests.conftest import FIXTURE_CONFIG

    for name in ("order_block", "supply_demand", "session_breakout"):
        c = load_strategy_config(name, FIXTURE_CONFIG)
        assert c.name == name and c.timeframe == "M15"
    with pytest.raises(ValueError):
        StrategyConfig(name="nope", magic=1, symbols=[])


def test_order_block_plan_lists_the_fresh_zone_until_it_is_touched(spec):
    ob, cfg = OrderBlock(), zone_cfg("order_block")
    bars = bullish_ob_bars(1.2704, 1.2709)  # the last bar touches the zone
    x = ob.context(bars, ob.prepare(bars, cfg, "GBPUSD"))
    before = [z for z in ob.active_zones(x, len(bars) - 2, "GBPUSD", cfg) if z["side"] == "buy"]
    assert len(before) == 1
    z = before[0]
    assert z["low"] == pytest.approx(1.2696) and z["high"] == pytest.approx(1.2707) and z["entry"] == z["high"]
    assert z["sl"] < z["low"] and z["tp"] == pytest.approx(z["entry"] + 2.0 * (z["entry"] - z["sl"]))
    assert z["formed"] < z["valid_until"] and z["trend_ok"]
    sig = ob.evaluate(MarketData("GBPUSD", bars, tick(bars), spec), cfg).signal  # the touch trades that zone
    assert sig is not None and sig.side is Side.BUY and "1.2696-1.2707" in sig.reason
    after = ob.active_zones(x, len(bars) - 1, "GBPUSD", cfg)
    assert not [z for z in after if z["side"] == "buy" and z["low"] == pytest.approx(1.2696)]  # no longer fresh


def test_zone_exit_uses_configured_rollover(spec):
    bars = bullish_ob_bars(1.2704, 1.2709)  # last bar opens 10:00, closes 10:15 UTC
    cfg = zone_cfg("order_block", exit={"max_hold_minutes": 900, "rollover_utc": "22:00"})
    s = OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), cfg).signal
    assert s is not None and s.expires_at == DAY + timedelta(hours=21, minutes=55)  # 5 min before 22:00
    s = OrderBlock().evaluate(MarketData("GBPUSD", bars, tick(bars), spec),
                              zone_cfg("order_block", exit={"max_hold_minutes": 900})).signal
    assert s.expires_at == DAY + timedelta(hours=20, minutes=55)  # default rollover 21:00


def test_stop_size_filter(spec):
    bars = bullish_ob_bars(1.2704, 1.2709)
    data = MarketData("GBPUSD", bars, tick(bars), spec)
    assert OrderBlock().evaluate(data, zone_cfg("order_block")).signal is not None
    d = OrderBlock().evaluate(data, zone_cfg("order_block", exit={"min_stop_atr": 3.0}))
    assert d.signal is None and d.reason.startswith("stop too tight")
    d = OrderBlock().evaluate(data, zone_cfg("order_block", exit={"max_stop_atr": 0.5}))
    assert d.signal is None and d.reason.startswith("stop too wide")
    ob, cfg = OrderBlock(), zone_cfg("order_block", exit={"min_stop_atr": 3.0})
    x = ob.context(bars, ob.prepare(bars, cfg, "GBPUSD"))
    (z,) = [z for z in ob.active_zones(x, len(bars) - 2, "GBPUSD", cfg) if z["side"] == "buy"]
    assert z["stop_atr"] > 0 and z["stop_ok"] is False  # the plan shows why the zone would not trade


def test_breakout_first_close_uses_previous_bars_own_buffer(spec):
    """A close that qualified under its own buffer was the breakout; a later bar with a jumped ATR must not
    re-arm it (the old code compared the previous close with the CURRENT bar's buffer)."""
    base = breakout_bars(1.2723)  # 07:00 bar closes 3 pips above the range high (~1.2720)
    nxt = pd.DataFrame([[1.2723, 1.2745, 1.2720, 1.2740, 1, 10]], columns=base.columns,
                       index=[base.index[-1] + TF])  # 07:15 bar
    bars = pd.concat([base, nxt])
    strat, cfg = SessionBreakout(), br_cfg(buffer_atr=0.2)
    x = strat.context(bars, strat.prepare(bars, cfg, "GBPUSD"))
    a0, a1 = x["index"].searchsorted(pd.Timestamp(DAY)), x["index"].searchsorted(pd.Timestamp(DAY + timedelta(hours=7)))
    rh = float(x["h"][a0:a1].max())
    x["atr"] = x["atr"].copy()
    x["atr"][-2] = (1.2723 - rh) / 0.2 * 0.5  # at 07:00 the buffer was half the overshoot: 07:00 qualified
    x["atr"][-1] = x["atr"][-2] * 10  # at 07:15 the ATR jumps: the current-bar buffer now covers the 07:00 close
    at_0700 = strat.evaluate_at(x, len(bars) - 2, "GBPUSD", spec, tick(base), cfg)
    assert at_0700.signal is not None and at_0700.signal.side is Side.BUY
    at_0715 = strat.evaluate_at(x, len(bars) - 1, "GBPUSD", spec, tick(bars), cfg)
    assert at_0715.signal is None and at_0715.reason == "no breakout"


def test_session_tz_shifts_window_with_dst():
    cfg = zone_cfg("order_block", session={"start_utc": "08:00", "end_utc": "12:00", "tz": "Europe/London"})
    ob = OrderBlock()
    summer = datetime(2026, 7, 15, 7, 0, tzinfo=UTC)  # closes 07:15 UTC = 08:15 BST: inside
    winter = datetime(2026, 1, 15, 7, 0, tzinfo=UTC)  # closes 07:15 UTC = 07:15 GMT: outside
    assert ob.wants(summer, cfg, "GBPUSD") and not ob.wants(winter, cfg, "GBPUSD")
    assert ob.wants(datetime(2026, 1, 15, 8, 0, tzinfo=UTC), cfg, "GBPUSD")
    idx = pd.DatetimeIndex([summer, winter, datetime(2026, 1, 15, 8, 0, tzinfo=UTC)])
    assert ob.wanted_mask(idx, cfg, "GBPUSD").tolist() == [ob.wants(t.to_pydatetime(), cfg, "GBPUSD") for t in idx]
    utc_cfg = zone_cfg("order_block", session={"start_utc": "08:00", "end_utc": "12:00"})
    assert not ob.wants(summer, utc_cfg, "GBPUSD")


def test_breakout_tz_anchors_range_and_exit_to_local_day(spec):
    day = datetime(2026, 7, 15, tzinfo=UTC)  # BST: London = UTC+1
    idx = pd.date_range(day - timedelta(days=1), day + timedelta(hours=7), freq="15min", tz="UTC")
    n = len(idx)
    rng = np.random.default_rng(1)
    close = 1.2710 + rng.uniform(-0.0008, 0.0008, n)
    open_ = np.concatenate([[1.2710], close[:-1]])
    bars = pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + 0.0002,
                         "low": np.minimum(open_, close) - 0.0002, "close": close, "tick_volume": 1, "spread": 10},
                        index=idx)
    bars.iloc[-1] = [close[-2], 1.2741, close[-2] - 0.0001, 1.2740, 1, 10]  # opens 07:00 UTC, closes 08:15 BST
    cfg = br_cfg(tz="Europe/London", range_end_utc="08:00", entry_end_utc="11:00")
    d = SessionBreakout().evaluate(MarketData("GBPUSD", bars, tick(bars), spec), cfg)
    assert d.signal is not None, d.reason
    assert d.signal.expires_at == day + timedelta(hours=15)  # 16:00 BST
    local_day = (bars.index >= day - timedelta(hours=1)) & (bars.index < day + timedelta(hours=7))  # 00:00-08:00 BST
    rng_bars = bars[local_day]
    assert d.signal.sl == pytest.approx((rng_bars["high"].max() + rng_bars["low"].min()) / 2, abs=1e-5)
    assert not SessionBreakout().wants(day + timedelta(hours=7), br_cfg(range_end_utc="08:00"), "GBPUSD")  # UTC: 07:15


def test_truncated_history_matches_full_history_decision(spec):
    rows = flat(400)
    rows += [(1.2700, 1.2712, 1.2698, 1.2710), (1.2710, 1.2714, 1.2704, 1.2706)]
    rows += flat(4, 1.2705, 0.0003)
    rows += [(1.2706, 1.2707, 1.2696, 1.2698), (1.2698, 1.2752, 1.2697, 1.2750)]
    rows += [(1.2750, 1.2760, 1.2738, 1.2745), (1.2745, 1.2748, 1.2725, 1.2730), (1.2730, 1.2735, 1.2715, 1.2720)]
    rows += [(1.2720, 1.2722, 1.2704, 1.2709)]
    bars = frame(rows, DAY + timedelta(hours=10))
    ob, cfg, t = OrderBlock(), zone_cfg("order_block"), tick(bars)
    full = ob.evaluate_at(ob.context(bars, ob.prepare(bars, cfg, "GBPUSD")), len(bars) - 1, "GBPUSD", spec, t, cfg)
    n = ob.history_bars(cfg, "GBPUSD")
    assert n < len(bars)
    live = ob.evaluate(MarketData("GBPUSD", bars.iloc[-n:], t, spec), cfg)
    assert full.signal is not None and live.signal is not None
    for k in ("side", "entry", "sl", "tp", "expires_at", "reason"):
        assert getattr(full.signal, k) == getattr(live.signal, k), k
