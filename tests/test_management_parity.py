"""FR-56: one trade manager for the backtester, the paper tracker and the live bot.

The lab's results must not move: tests/fixtures/management_pins.json holds what the backtester's exit simulation
returned BEFORE it was moved onto bot.fills.TradeManager, for 80 combinations of price path, management settings
and side (recorded 2026-11-11 from commit bc879f0). The refactored code must return exactly the same."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from bot.config import Management
from bot.domain import Side, Signal
from bot.fills import TradeManager
from bot.indicators import AtrAsOf, atr
from bot.strategies import QuietRange
from research.backtest.costs import CostModel
from research.backtest.engine import Backtester, SymbolData, research_risk_config
from tests.test_management import T0, _bars
from tests.test_strategy import cfg

PINS = json.loads((Path(__file__).parent / "fixtures" / "management_pins.json").read_text())


def _signal(side: Side) -> Signal:
    if side is Side.BUY:
        return Signal("quiet_range", "EURUSD", side, 1.1000, 1.0990, 1.1050, "t", T0, T0 + timedelta(hours=2), 1)
    return Signal("quiet_range", "EURUSD", side, 1.1000, 1.1010, 1.0950, "t", T0, T0 + timedelta(hours=2), 1)


@pytest.mark.parametrize("key", sorted(PINS["exits"]))
def test_the_backtests_managed_exits_are_exactly_what_they_were(key, client, risk_cfg):
    path, config, side = key.split("|")
    spec = client.spec("EURUSD")
    bt = Backtester(QuietRange(), cfg(management=PINS["configs"][config]),
                    research_risk_config(risk_cfg, 1.0, ["EURUSD"]), {"EURUSD": spec}, CostModel(), 10_000)
    m5, m1 = _bars(PINS["paths"][path])
    when, price, reason, mfe, mae = bt._simulate_exit("EURUSD", SymbolData(m5, m1), _signal(Side(side)), T0, 1.1000)
    assert [(when - T0).total_seconds(), float(price), reason, round(float(mfe), 6), round(float(mae), 6)] == \
        PINS["exits"][key]


def test_the_pins_cover_every_kind_of_managed_exit():
    reasons = {v[2] for v in PINS["exits"].values()}
    assert reasons == {"sl", "time", "trail", "be", "stale"} and len(PINS["exits"]) == 80


# ------------------------------------------------------------------ the manager itself


def _mgr(**management) -> TradeManager:
    return TradeManager(Side.BUY, 1.1000, 1.0990, Management(**management), open_time=T0,
                        tf=timedelta(minutes=5), round_price=lambda p: round(p, 5))


def test_break_even_and_trailing_only_ever_move_the_stop_in_the_trades_favour():
    m = _mgr(breakeven_at_r=1.0, trail_atr_mult=1.0, trail_after_r=1.5)
    at = T0 + timedelta(minutes=1)
    assert m.after_bar(at, 1.1008, 0.0004) is None and m.sl == 1.0990  # +0.8R: nothing yet
    m.after_bar(at, 1.1011, 0.0004)
    assert m.sl == 1.1000  # break-even at +1R
    m.after_bar(at, 1.1020, 0.0004)
    assert m.sl == pytest.approx(1.1016)  # trailing 1 ATR behind, from +1.5R
    m.after_bar(at, 1.1012, 0.0004)
    assert m.sl == pytest.approx(1.1016)  # never loosened
    m.after_bar(at, 1.1030, None)
    assert m.sl == pytest.approx(1.1016)  # no ATR known: no trailing
    m.after_bar(at, 1.1030, float("nan"))
    assert m.sl == pytest.approx(1.1016)


def test_the_stale_check_is_made_once_at_its_time():
    m = _mgr(stale_after_bars=2, stale_min_r=0.3)
    assert m.after_bar(T0 + timedelta(minutes=9), 1.1001, None) is None and not m.stale_checked  # too early
    assert m.after_bar(T0 + timedelta(minutes=10), 1.1005, None) is None and m.stale_checked  # +0.5R: it runs on
    assert m.after_bar(T0 + timedelta(minutes=11), 1.0995, None) is None  # never checked again
    late = _mgr(stale_after_bars=2, stale_min_r=0.3)
    assert late.after_bar(T0 + timedelta(minutes=10), 1.1001, None) == "stale"  # +0.1R at the check


def test_a_minimum_step_holds_back_small_stop_moves():
    """min_step_r (off by default): a trailing stop is not re-sent to the broker for every tiny improvement."""
    free, stepped = _mgr(trail_atr_mult=1.0), _mgr(trail_atr_mult=1.0, min_step_r=0.5)
    at = T0 + timedelta(minutes=1)
    for px in (1.1010, 1.1011, 1.1012, 1.1016):
        free.after_bar(at, px, 0.0004)
        stepped.after_bar(at, px, 0.0004)
    assert free.sl == pytest.approx(1.1012)  # followed every bar
    assert stepped.sl == pytest.approx(1.1012) and stepped.min_step == pytest.approx(0.0005)
    stepped2 = _mgr(trail_atr_mult=1.0, min_step_r=0.5)
    moves = []
    for px in (1.1010, 1.1011, 1.1012, 1.1013):
        stepped2.after_bar(at, px, 0.0004)
        moves.append(stepped2.sl)
    assert moves == [pytest.approx(1.1006), pytest.approx(1.1006), pytest.approx(1.1006), pytest.approx(1.1006)]
    assert Management().min_step_r is None  # off unless the owner sets it


def test_the_atr_as_of_a_moment_is_the_last_closed_bars():
    m5, _ = _bars([1.1])
    a = AtrAsOf(m5, 300, 14)
    series = atr(m5, 14)
    assert a.at(m5.index[-1] + timedelta(minutes=5)) == pytest.approx(float(series.iloc[-1]))  # just closed
    assert a.at(m5.index[-1] + timedelta(minutes=4, seconds=59)) == pytest.approx(float(series.iloc[-2]))
    assert a.at(m5.index[0]) != a.at(m5.index[0])  # NaN: nothing had closed yet
    assert a.at(datetime(2030, 1, 1, tzinfo=UTC)) == pytest.approx(float(series.iloc[-1]))
    other = AtrAsOf(m5.set_axis(m5.index.as_unit("us")), 300, 14)  # the exports mix time units
    assert other.at(pd.Timestamp(m5.index[-1] + timedelta(minutes=5)).as_unit("ms")) == pytest.approx(
        float(series.iloc[-1]))
    assert AtrAsOf(m5.iloc[0:0], 300).at(T0) != AtrAsOf(m5.iloc[0:0], 300).at(T0)  # no bars: NaN, no error


# ------------------------------------------------------------------ paper trades: the same exits as the backtest


def _paper(spec, m5, m1, management: dict, side: Side):
    import fakeredis

    from bot.bus import Bus
    from bot.paper import PaperTracker
    from db.repo import Repo
    from tests.test_management import FakeClient

    repo = Repo("sqlite://")
    repo.create_all()
    tracker = PaperTracker(FakeClient(spec, m1), repo, Bus(fakeredis.FakeRedis(decode_responses=True)))
    m = Management(**management)
    tracker.management = lambda strategy, symbol: (m, AtrAsOf(m5, 300, 14), timedelta(minutes=5)) if m.enabled \
        else None
    return tracker, repo


def _open(tracker, side: Side):
    from bot.domain import Tick

    tracker.open(_signal(side), Tick("EURUSD", T0 - timedelta(seconds=1), 1.1000, 1.1000), 0.0)


MANAGED_EXITS = sorted(k for k, v in PINS["exits"].items() if v[2] != "time")


@pytest.mark.parametrize("key", MANAGED_EXITS)
def test_a_paper_trade_exits_where_the_backtest_does(key, client):
    """Same M1 path, same management, same side: the same exit reason, price and minute (FR-56). Time exits are
    left out: the backtester fills them at a bar's close, a paper trade at the tick."""
    path, config, side = key.split("|")
    m5, m1 = _bars(PINS["paths"][path])
    tracker, repo = _paper(client.spec("EURUSD"), m5, m1, PINS["configs"][config], Side(side))
    _open(tracker, Side(side))
    assert tracker.update(T0 + timedelta(minutes=len(m1))) == 1
    (t,) = repo.trades(kind="paper")
    seconds, price, reason, *_ = PINS["exits"][key]
    assert t.close_reason == reason
    assert t.close_price == pytest.approx(price, abs=1e-9)
    assert (t.close_time.replace(tzinfo=UTC) - T0).total_seconds() == seconds


@pytest.mark.parametrize("key", ["ZIG|all|buy", "RUN|trail|buy", "DOWN|be+trail|sell", "UP|be|buy", "ZIG|partial|buy"])
def test_a_paper_trade_rebuilt_after_a_restart_ends_like_an_uninterrupted_one(key, client):
    """The tracker's memory is lost on a restart. It used to replay the M1 bars from the open with the stop the
    trade had ALREADY reached, which could close a trade early as "be"; now it replays from the initial stop."""
    from bot.domain import Tick
    from bot.paper import PaperTracker

    path, config, side = key.split("|")
    m5, m1 = _bars(PINS["paths"][path])
    tracker, repo = _paper(client.spec("EURUSD"), m5, m1, PINS["configs"][config], Side(side))

    def tick_at(now):  # the price at the moment of each look (the plain fake always answers the path's last price)
        seen = m1[m1.index + timedelta(minutes=1) <= now]
        px = float(seen["close"].iloc[-1]) if len(seen) else 1.1000
        tracker.client.tick = lambda symbol: Tick(symbol, now, px, px)

    _open(tracker, Side(side))
    for minutes in (2, 3):  # two looks while the trade runs: the stop has moved in the journal
        tick_at(T0 + timedelta(minutes=minutes))
        tracker.update(T0 + timedelta(minutes=minutes))
    restarted = PaperTracker(tracker.client, repo, tracker.bus)  # a new process: nothing remembered
    restarted.management = tracker.management
    tick_at(T0 + timedelta(minutes=len(m1)))
    restarted.update(T0 + timedelta(minutes=len(m1)))
    (t,) = repo.trades(kind="paper")
    seconds, price, reason, *_ = PINS["exits"][key]
    assert t.status == "closed" and t.close_reason == reason and t.close_price == pytest.approx(price, abs=1e-9)
    assert (t.close_time.replace(tzinfo=UTC) - T0).total_seconds() == seconds


def test_a_paper_trades_stale_check_is_made_once_across_updates(client):
    """In profit at the check, back under the bar later: the trade runs on. The tracker used to check again on
    every later M1 bar of every later update and close it as stale."""
    path = [1.1005] * 5 + [1.1001, 1.1001, 1.1001]  # +0.5R at the 5-minute check, +0.1R afterwards
    m5, m1 = _bars(path)
    tracker, repo = _paper(client.spec("EURUSD"), m5, m1, {"stale_after_bars": 1, "stale_min_r": 0.3}, Side.BUY)
    _open(tracker, Side.BUY)
    assert tracker.update(T0 + timedelta(minutes=6)) == 0
    assert tracker.update(T0 + timedelta(minutes=8)) == 0
    (t,) = repo.trades(kind="paper")
    assert t.status == "open"


# ------------------------------------------------------------------ live: cadence, ATR, labels, the day


def test_a_stop_out_after_break_even_or_trailing_is_labelled_as_in_the_lab():
    from bot.fills import stop_label

    buy = (Side.BUY, 1.1000, 1.0990)
    assert stop_label(*buy, 1.0990, "sl") == "sl"  # the original stop
    assert stop_label(*buy, 1.1000, "sl") == "be" and stop_label(*buy, 1.1008, "sl") == "trail"
    assert stop_label(*buy, 1.0980, "sl") == "sl"  # widened by hand: still a stop-out
    assert stop_label(*buy, 1.1008, "tp") == "tp" and stop_label(*buy, 1.1008, "time") == "time"
    assert stop_label(*buy, None, "sl") == "sl" and stop_label(Side.BUY, 1.1, None, 1.1, "sl") == "sl"
    sell = (Side.SELL, 1.1000, 1.1010)
    assert stop_label(*sell, 1.1000, "sl") == "be" and stop_label(*sell, 1.0992, "sl") == "trail"
    assert stop_label(*sell, 1.1020, "sl") == "sl"


def test_the_backtests_trading_day_follows_the_live_rule(risk_cfg):
    from research.backtest.engine import trading_day

    late = datetime(2026, 10, 14, 22, 0, tzinfo=UTC)
    utc = research_risk_config(risk_cfg, 1.0, ["EURUSD"])
    assert trading_day(late, utc) == late.date()  # as before
    broker = type(utc).model_validate({**utc.model_dump(), "trading_day": "broker", "rollover_utc": "21:00"})
    assert trading_day(late, broker) == datetime(2026, 10, 14, 21, 0, tzinfo=UTC)  # the day that began at 21:00
    assert trading_day(late - timedelta(hours=2), broker) == datetime(2026, 10, 13, 21, 0, tzinfo=UTC)
    auto = type(utc).model_validate({**utc.model_dump(), "trading_day": "broker", "rollover_utc": "auto"})
    assert trading_day(late, auto) == late.date()  # no terminal to ask in a backtest
