"""Volume profile engine: the profile maths, previous-session mapping, the three setups, the POC-sequence filter,
and live == backtest decisions."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from bot.config import StrategyConfig
from bot.domain import Side, Tick
from bot.strategies import STRATEGIES
from bot.strategies.base import MarketData
from bot.strategies.volume_profile import profile_windows, volume_profile

VP = STRATEGIES["volume_profile"]
DAY1 = datetime(2026, 10, 14, tzinfo=UTC)  # a Wednesday
M15 = timedelta(minutes=15)


def cfg(**defaults) -> StrategyConfig:
    base = {"session": {"start_utc": "07:00", "end_utc": "17:00"}, "exit": {"rr": 2.0, "sl_buffer_atr": 0.2}}
    return StrategyConfig(name="volume_profile", version=1, magic=9, timeframe="M15", symbols=["EURUSD"],
                          defaults={**base, **defaults})


def frame(rows: list[tuple], start: datetime) -> pd.DataFrame:
    """rows of (open, high, low, close, tick_volume) on consecutive 15-minute candles from `start`."""
    idx = pd.DatetimeIndex([start + k * M15 for k in range(len(rows))], name="time")
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close", "tick_volume"], index=idx)
    df["spread"] = 10
    return df


def day1(last_close: float) -> list[tuple]:
    """A balanced day around 1.1000: a busy core 1.0995-1.1005 and wider, quieter swings to 1.0985-1.1015."""
    rows = []
    for k in range(95):
        if k % 3 == 2:
            rows.append((1.1000, 1.1015, 1.0985, 1.1001, 60))
        else:
            rows.append((1.0999, 1.1005, 1.0995, 1.1001, 100))
    rows.append((1.1000, max(1.1005, last_close + 0.0001), min(1.0995, last_close - 0.0001), last_close, 100))
    return rows


def levels(rows1: list[tuple]) -> dict:
    df = frame(rows1, DAY1)
    prof = volume_profile(df["high"].to_numpy(), df["low"].to_numpy(), df["tick_volume"].to_numpy(), 400, 0.7, 0.5)
    return prof


def quiet(price: float, n: int, vol: int = 100) -> list[tuple]:
    return [(price, price + 0.0002, price - 0.0002, price, vol) for _ in range(n)]


def decide(rows1, rows2, client, **params):
    c = cfg(**params)
    bars = pd.concat([frame(rows1, DAY1), frame(rows2, DAY1 + timedelta(days=1))])
    f = VP.prepare(bars, c, "EURUSD")
    x = VP.context(bars, f)
    i = len(bars) - 1
    spec = client.spec("EURUSD")
    close = float(bars["close"].iat[i])
    tick = Tick("EURUSD", (bars.index[i] + M15).to_pydatetime(), close, close + 0.00008)
    return VP.evaluate_at(x, i, "EURUSD", spec, tick, c), x, i, bars, c, tick


# ------------------------------------------------------------------ profile maths


def test_profile_finds_the_busy_core_and_a_70_percent_value_area():
    prof = levels(day1(1.1001))
    assert 1.0995 <= prof["poc"] <= 1.1005
    assert prof["val"] <= prof["zlo"] <= prof["poc"] <= prof["zhi"] <= prof["vah"]
    inside = prof["profile"][int(round((prof["val"] - prof["bottom"]) / prof["step"])):
                             int(round((prof["vah"] - prof["bottom"]) / prof["step"]))]
    assert inside.sum() >= 0.7 * prof["profile"].sum()


def test_profile_needs_range_and_volume():
    assert volume_profile(np.array([1.0, 1.0]), np.array([1.0, 1.0]), np.array([5, 5]), 400, 0.7, 0.5) is None
    assert volume_profile(np.array([1.1, 1.2]), np.array([1.0, 1.0]), np.array([0, 0]), 400, 0.7, 0.5) is None


def test_profile_windows_follow_the_local_clock():
    idx = pd.DatetimeIndex([datetime(2026, 7, 1, 12, tzinfo=UTC)])
    p = cfg(tz="Europe/London", profile_start_utc="07:00", profile_end_utc="21:00").params_for("EURUSD")
    starts = {(s.hour, e.hour) for s, e in profile_windows(idx, p)}
    assert starts == {(6, 20)}  # 07:00-21:00 London = 06:00-20:00 UTC in summer
    whole = cfg().params_for("EURUSD")
    (s, e), *_ = profile_windows(idx, whole)
    assert e - s == timedelta(days=1)


def test_each_candle_uses_the_previous_complete_session_and_weekends_are_skipped(client):
    friday = datetime(2026, 10, 16, tzinfo=UTC)
    bars = pd.concat([frame(day1(1.1001), friday),
                      frame(quiet(1.1000, 8), datetime(2026, 10, 18, 22, tzinfo=UTC)),  # Sunday evening only
                      frame(quiet(1.1000, 96), datetime(2026, 10, 19, tzinfo=UTC))])  # Monday
    c = cfg()
    f = VP.prepare(bars, c, "EURUSD")
    prof = VP.profiles(bars, c, "EURUSD")
    assert len(prof) == 2  # Friday and Monday; Sunday's 2 hours are not a session
    sunday, monday = f.loc["2026-10-18 22:00"], f.loc["2026-10-19 10:00"]
    assert sunday["pid"] == monday["pid"] == 0 and np.isclose(monday["poc"], prof["poc"].iloc[0])
    assert monday["seg"] == 96  # the session began with the first candle after Friday's window
    assert f["pid"].iloc[:96].max() == -1  # no profile before Friday's closed


# ------------------------------------------------------------------ setups


def test_va_reversal_buys_the_close_back_inside_and_targets_vah(client):
    rows1 = day1(1.1001)
    lv = levels(rows1)
    val = lv["val"]
    rows2 = quiet(1.1000, 28) + [
        (1.1000, 1.1000, val - 0.0006, val - 0.0005, 100),
        (val - 0.0005, val - 0.0004, val - 0.0012, val - 0.0008, 100),
        (val - 0.0008, val + 0.0004, val - 0.0009, val + 0.0003, 100),
    ]
    d, x, i, *_ = decide(rows1, rows2, client)
    assert d.signal is None and "target too close" in d.reason  # this value area is narrow for the stop
    d, x, i, *_ = decide(rows1, rows2, client, min_target_r=0.2)
    assert d.signal is not None, d.reason
    s = d.signal
    assert s.side is Side.BUY and "va_reversal" in s.reason
    assert s.tp == pytest.approx(lv["vah"], abs=1e-5) and s.sl < val - 0.0012


def test_va_reversal_needs_an_overextended_move(client):
    rows1 = day1(1.1001)
    val = levels(rows1)["val"]
    rows2 = quiet(1.1000, 28) + [
        (1.1000, 1.1000, val - 0.0001, val - 0.00005, 100),
        (val - 0.00005, val + 0.0004, val - 0.0001, val + 0.0003, 100),
    ]
    d, *_ = decide(rows1, rows2, client)
    assert d.signal is None


def test_poc_bounce_buys_a_rejection_wick_on_the_first_return(client):
    rows1 = day1(1.1025)  # the previous session closed above its value area
    lv = levels(rows1)
    zhi, zlo = lv["zhi"], lv["zlo"]
    rows2 = quiet(1.1025, 28) + [(zhi + 0.0004, zhi + 0.0006, zhi - 0.0002, zhi + 0.0005, 100)]
    d, *_ = decide(rows1, rows2, client)
    assert d.signal is not None, d.reason
    s = d.signal
    assert s.side is Side.BUY and "poc_bounce" in s.reason and s.sl < min(zlo, zhi - 0.0002)
    assert s.tp - s.entry == pytest.approx(2.0 * (s.entry - s.sl), abs=2e-5)  # prices rounded to 5 digits
    no_wick = quiet(1.1025, 28) + [(zhi + 0.0004, zhi + 0.0006, zhi - 0.0002, zhi - 0.0001 + 0.00011, 100)]
    no_wick[-1] = (zhi + 0.0006, zhi + 0.0006, zhi - 0.0002, zhi + 0.00001, 100)  # closes just above: tiny wick
    assert decide(rows1, no_wick, client)[0].signal is None


def breakout_day(vah: float, vol: int) -> list[tuple]:
    return quiet(1.1000, 28) + [
        (1.1000, vah + 0.0006, 1.0999, vah + 0.0004, vol),  # the break: first close above VAH
        (vah + 0.0004, vah + 0.0012, vah + 0.0003, vah + 0.0010, 100),
        (vah + 0.0010, vah + 0.0008, vah + 0.0001, vah + 0.0004, 100),  # pullback to the edge (holds)
        (vah + 0.0004, vah + 0.0010, vah + 0.0003, vah + 0.0008, 100),
        (vah + 0.0008, vah + 0.0016, vah + 0.0007, vah + 0.0015, 100),  # new higher high
    ]


def test_breakout_waits_for_the_retest_and_a_new_high(client):
    rows1 = day1(1.1001)
    vah = levels(rows1)["vah"]
    d, *_ = decide(rows1, breakout_day(vah, 400), client)
    assert d.signal is not None, d.reason
    s = d.signal
    assert s.side is Side.BUY and "breakout" in s.reason and s.sl < vah + 0.0001


def test_breakout_needs_volume_unless_the_filter_is_off(client):
    rows1 = day1(1.1001)
    vah = levels(rows1)["vah"]
    assert decide(rows1, breakout_day(vah, 100), client)[0].signal is None
    assert decide(rows1, breakout_day(vah, 100), client, breakout_volume_mult=0.0)[0].signal is not None


def test_poc_sequence_blocks_trades_against_the_auction_trend(client):
    rows1 = day1(1.1001)
    vah = levels(rows1)["vah"]
    c = cfg(poc_trend="sequence")
    bars = pd.concat([frame(rows1, DAY1), frame(breakout_day(vah, 400), DAY1 + timedelta(days=1))])
    x = VP.context(bars, VP.prepare(bars, c, "EURUSD"))
    i = len(bars) - 1
    x["poc1"], x["poc2"] = x["poc1"].copy(), x["poc2"].copy()
    x["poc1"][i], x["poc2"][i] = x["poc"][i] + 0.001, x["poc"][i] + 0.002  # falling POCs: a down auction
    close = float(bars["close"].iat[i])
    tick = Tick("EURUSD", (bars.index[i] + M15).to_pydatetime(), close, close + 0.00008)
    d = VP.evaluate_at(x, i, "EURUSD", client.spec("EURUSD"), tick, c)
    assert d.signal is None and "against the POC sequence" in d.reason
    x["poc1"][i], x["poc2"][i] = x["poc"][i] - 0.001, x["poc"][i] - 0.002  # rising: allowed
    assert VP.evaluate_at(x, i, "EURUSD", client.spec("EURUSD"), tick, c).signal is not None


def test_live_and_backtest_decide_alike(client):
    rows1 = day1(1.1001)
    vah = levels(rows1)["vah"]
    d, x, i, bars, c, tick = decide(rows1, breakout_day(vah, 400), client)
    live = VP.evaluate(MarketData("EURUSD", bars, tick, client.spec("EURUSD")), c)
    assert live.signal is not None and d.signal is not None
    assert (live.signal.side, live.signal.sl, live.signal.tp) == (d.signal.side, d.signal.sl, d.signal.tp)


def test_signals_only_inside_the_entry_session(client):
    rows1 = day1(1.1001)
    vah = levels(rows1)["vah"]
    early = quiet(1.1000, 4) + breakout_day(vah, 400)[28:]  # the setup completes at 02:15 UTC
    d, *_ = decide(rows1, early, client)
    assert d.signal is None and d.reason == "outside session"
