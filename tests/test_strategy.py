from datetime import datetime, timedelta

import pytest

from bot.config import StrategyConfig
from bot.domain import Side
from bot.strategies import MarketData, QuietRange
from bot.strategies.quiet_range import window_bounds
from tests.helpers import WINDOW_DAY, push_last, quiet_bars, tick_at

LAST_OPEN = WINDOW_DAY + timedelta(hours=22, minutes=25)  # 6th bar of the 22:00 window


def cfg(**defaults) -> StrategyConfig:
    base = {"window_start_utc": "22:00", "window_minutes": 60, "range_bars": 12,
            "vol_filter": {"max_percentile": 100}, "entry": {"confirm": "rsi"}, "exit": {"sl_atr_mult": 2.0}}
    for k, v in defaults.items():
        if isinstance(v, dict):
            base.setdefault(k, {}).update(v)
        else:
            base[k] = v
    return StrategyConfig(name="quiet_range", version=3, magic=1, symbols=["EURUSD"], defaults=base)


@pytest.fixture
def spec(client):
    return client.spec("EURUSD")


def rising(spec):
    bars = push_last(quiet_bars(LAST_OPEN), [1.1005, 1.1006, 1.1007, 1.1008, 1.1009, 1.1010])
    return MarketData("EURUSD", bars, tick_at(bars), spec)


def falling(spec):
    bars = push_last(quiet_bars(LAST_OPEN), [1.1005, 1.1004, 1.1003, 1.1002, 1.1001, 1.1000])
    return MarketData("EURUSD", bars, tick_at(bars), spec)


def test_window_bounds_cross_midnight():
    c = cfg(window_start_utc="23:30")
    p = c.params_for("EURUSD")
    start, end = window_bounds(datetime(2026, 10, 15, 0, 10, tzinfo=WINDOW_DAY.tzinfo), p)
    assert start.hour == 23 and end.hour == 0 and end.minute == 30
    assert window_bounds(datetime(2026, 10, 15, 1, 0, tzinfo=WINDOW_DAY.tzinfo), p) is None


def test_sell_at_range_high_with_rsi(spec):
    d = QuietRange().evaluate(rising(spec), cfg())
    s = d.signal
    assert s is not None, d.reason
    assert s.side is Side.SELL
    assert s.tp < s.entry < s.sl
    assert s.tp == pytest.approx(1.1005, abs=2e-5)  # range midpoint
    assert s.expires_at == WINDOW_DAY + timedelta(hours=23)
    assert s.config_version == 3
    assert "range high" in s.reason


def test_buy_at_range_low_with_opposite_tp(spec):
    s = QuietRange().generate_signal(falling(spec), cfg(exit={"tp": "opposite"}))
    assert s is not None and s.side is Side.BUY
    assert s.sl < s.entry < s.tp
    assert s.tp == pytest.approx(1.10068, abs=2e-5)  # range high (base + wiggle + half range)


def test_no_signal_outside_window(spec):
    d = QuietRange().evaluate(rising(spec), cfg(window_start_utc="10:00"))
    assert d.signal is None and d.reason == "outside window"


def test_no_signal_without_confirmation(spec):
    d = QuietRange().evaluate(rising(spec), cfg(entry={"rsi_sell_above": 99.9}))
    assert d.signal is None and "no confirmed edge" in d.reason


def test_bollinger_confirmation(spec):
    assert QuietRange().generate_signal(rising(spec), cfg(entry={"confirm": "bollinger"})).side is Side.SELL


def test_volatility_filter_blocks(spec):
    d = QuietRange().evaluate(rising(spec), cfg(vol_filter={"max_percentile": 1}))
    assert d.signal is None and "volatility too high" in d.reason


def test_needs_history(spec):
    data = rising(spec)
    short = MarketData("EURUSD", data.bars.iloc[-10:], data.tick, spec)
    assert QuietRange().evaluate(short, cfg()).reason == "not enough history"


def test_history_bars(strat_cfg):
    assert QuietRange().history_bars(strat_cfg, "EURUSD") == 22 * 288 + 12


def test_sl_inside_spread_rejected(spec):
    d = QuietRange().evaluate(rising(spec), cfg(exit={"sl_atr_mult": 1.0}))
    assert d.signal is None and d.reason == "SL inside the spread"


def test_edge_overshoot_cap(spec):
    data = rising(spec)  # the close ran ~0.8 ATR beyond the range high
    d = QuietRange().evaluate(data, cfg(entry={"max_edge_overshoot_atr": 0.5}))
    assert d.signal is None and d.reason.startswith("overshot the range high")
    assert QuietRange().evaluate(data, cfg(entry={"max_edge_overshoot_atr": 2.0})).signal is not None
    assert QuietRange().evaluate(data, cfg()).signal is not None  # default: no cap


def test_closer_edge_wins_in_narrow_range(spec):
    # a huge tolerance makes both edges qualify and both confirmations pass: the nearer edge must decide
    wide = cfg(entry={"edge_tolerance_atr": 10, "rsi_sell_above": 0, "rsi_buy_below": 100})
    d = QuietRange().evaluate(falling(spec), wide)
    assert d.signal is not None, d.reason
    assert d.signal.side is Side.BUY and "range low" in d.signal.reason
    d = QuietRange().evaluate(rising(spec), wide)
    assert d.signal is not None and d.signal.side is Side.SELL
