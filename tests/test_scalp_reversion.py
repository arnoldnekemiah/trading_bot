"""Scalping on Gold (FR-43): the Bollinger-band fade, its guards, and live == backtest decisions."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from bot.config import StrategyConfig, load_strategy_config, uses_trade_exit
from bot.domain import Side
from bot.strategies import STRATEGIES, MarketData, ScalpReversion
from tests.conftest import FIXTURE_CONFIG
from tests.helpers import push_last, quiet_bars, tick_at

LAST_OPEN = datetime(2026, 10, 14, 10, 0, tzinfo=UTC)  # a Wednesday, inside 07:00-17:00 UTC
BASE = 1.1005
SPIKE_UP = [BASE, 1.1015, 1.1006]  # closes far above the upper band, then back inside
SPIKE_DOWN = [BASE, 1.0995, 1.1004]


def cfg(**defaults) -> StrategyConfig:
    base = {"exit": {"rr": 1.0, "sl_buffer_atr": 0.2, "min_stop_atr": 0.0, "max_stop_atr": None,
                     "max_hold_minutes": 90, "exit_before_rollover": True, "rollover_utc": "21:00"}}
    for k, v in defaults.items():
        if isinstance(v, dict):
            base.setdefault(k, {}).update(v)
        else:
            base[k] = v
    return StrategyConfig(name="scalp_reversion", version=2, magic=260106, timeframe="M5", symbols=["EURUSD"],
                          defaults=base)


@pytest.fixture
def spec(client):
    return client.spec("EURUSD")


def data(spec, closes, last_open=LAST_OPEN, spread=0.0001):
    bars = push_last(quiet_bars(last_open, days=4), closes)
    return MarketData("EURUSD", bars, tick_at(bars, spread=spread), spec)


def test_sells_the_close_back_inside_after_an_upper_band_spike(spec):
    d = ScalpReversion().evaluate(data(spec, SPIKE_UP), cfg())
    s = d.signal
    assert s is not None, d.reason
    assert s.side is Side.SELL and s.tp < s.entry < s.sl
    assert s.sl > 1.1015  # beyond the spike's high, not just the re-entry bar's
    assert s.entry - s.tp == pytest.approx(s.sl - s.entry, abs=2e-5)  # 1R target
    assert s.expires_at == LAST_OPEN + timedelta(minutes=5 + 90)
    assert s.strategy == "scalp_reversion" and s.timeframe == "M5" and "upper band" in s.reason


def test_buys_the_close_back_inside_after_a_lower_band_spike(spec):
    s = ScalpReversion().evaluate(data(spec, SPIKE_DOWN), cfg()).signal
    assert s is not None and s.side is Side.BUY and s.sl < 1.0995 < s.entry < s.tp


def test_close_confirm_enters_on_the_spike_and_reentry_waits_for_it(spec):
    spike = data(spec, SPIKE_UP[:2])
    # entering at the spike's close leaves a stop only just above it: the spread guard decides
    assert ScalpReversion().evaluate(spike, cfg(confirm="close")).reason.startswith("spread")
    assert ScalpReversion().evaluate(spike, cfg(confirm="close", max_spread_stop_frac=0.9)).signal.side is Side.SELL
    assert ScalpReversion().evaluate(spike, cfg(confirm="reentry")).reason == "no band extreme"
    assert ScalpReversion().evaluate(data(spec, [BASE, BASE]), cfg(confirm="close")).reason == "no band extreme"


def test_no_entry_outside_the_session(spec):
    early = data(spec, SPIKE_UP, last_open=LAST_OPEN.replace(hour=5))
    assert ScalpReversion().evaluate(early, cfg()).reason == "outside session"
    assert not ScalpReversion().wants(LAST_OPEN.replace(hour=5), cfg(), "EURUSD")
    assert ScalpReversion().wants(LAST_OPEN, cfg(), "EURUSD")


def test_spread_too_big_for_the_stop_skips(spec):
    d = ScalpReversion().evaluate(data(spec, SPIKE_UP, spread=0.0006), cfg())
    assert d.signal is None and d.reason.startswith("spread") and "of the stop" in d.reason
    ok = ScalpReversion().evaluate(data(spec, SPIKE_UP, spread=0.0006), cfg(max_spread_stop_frac=0.9))
    assert ok.signal is not None


def test_middle_band_target_and_its_minimum(spec):
    spike = data(spec, SPIKE_UP[:2])  # entered at the spike's close: the middle band is far below
    c = {"confirm": "close", "tp": "mid", "max_spread_stop_frac": 0.9}
    s = ScalpReversion().evaluate(spike, cfg(**c, min_target_r=0.5)).signal
    assert s is not None and s.tp < 1.1008 < s.entry and "middle band" in s.reason
    d = ScalpReversion().evaluate(spike, cfg(**c, min_target_r=50.0))
    assert d.signal is None and "middle band nearer" in d.reason
    # after the re-entry the price is already back at the middle band: nothing left to take
    assert "middle band nearer" in ScalpReversion().evaluate(data(spec, SPIKE_UP), cfg(tp="mid")).reason


def test_ema_trend_filter_blocks_a_sell_above_the_ema(spec):
    d = ScalpReversion().evaluate(data(spec, SPIKE_UP), cfg(trend_filter="ema", ema_period=50))
    assert d.signal is None and d.reason == "against the EMA trend"


def test_stop_size_limits(spec):
    d = ScalpReversion().evaluate(data(spec, SPIKE_UP), cfg(exit={"max_stop_atr": 0.5}))
    assert d.signal is None and d.reason.startswith("stop too wide")


def test_time_exit_stays_before_the_rollover(spec):
    late = data(spec, SPIKE_UP, last_open=LAST_OPEN.replace(hour=20, minute=0))
    s = ScalpReversion().evaluate(late, cfg(session={"start_utc": "18:00", "end_utc": "21:00"})).signal
    assert s is not None and s.expires_at == LAST_OPEN.replace(hour=20, minute=55)


def test_backtest_path_decides_like_the_live_path(spec):
    strat, c = ScalpReversion(), cfg()
    md = data(spec, SPIKE_UP)
    f = strat.prepare(md.bars, c, "EURUSD")
    x = strat.context(md.bars, f)
    i = len(md.bars) - 1
    fast = strat.evaluate_at(x, i, "EURUSD", spec, md.tick, c)
    live = strat.evaluate(md, c)
    assert fast.reason == live.reason and fast.signal.sl == live.signal.sl and fast.signal.tp == live.signal.tp
    earlier = MarketData("EURUSD", md.bars.iloc[:i - 1], md.tick, spec)
    assert strat.evaluate_at(x, i - 2, "EURUSD", spec, md.tick, c).reason == strat.evaluate(earlier, c).reason


def test_wanted_mask_matches_wants():
    strat, c = ScalpReversion(), cfg()
    idx = quiet_bars(LAST_OPEN, days=1).index
    mask = strat.wanted_mask(idx, c, "EURUSD")
    assert np.array_equal(mask, [strat.wants(t.to_pydatetime(), c, "EURUSD") for t in idx])
    assert mask.any() and not mask.all()


def test_config_is_off_and_registered():
    c = load_strategy_config("scalp_reversion", FIXTURE_CONFIG)
    assert c.symbols == [] and c.magic == 260106 and c.timeframe == "M5"
    assert isinstance(STRATEGIES["scalp_reversion"], ScalpReversion) and uses_trade_exit("scalp_reversion")
    p = c.params_for("XAUUSD")
    assert (p.confirm, p.tp, p.exit.rr, p.exit.max_hold_minutes, p.max_spread_stop_frac) == ("reentry", "rr", 1.0, 90,
                                                                                            0.25)
    assert len({load_strategy_config(n, FIXTURE_CONFIG).magic for n in STRATEGIES}) == len(STRATEGIES)
