"""FR-56: the live bot manages a position's stop once per closed M1 bar through bot.fills.TradeManager, as the
backtester and the paper tracker do, with the strategy's own ATR period; it sends a modify only when the stop the
broker holds really changes."""

from __future__ import annotations

from datetime import timedelta

import pytest

from bot.domain import OrderAction
from bot.indicators import atr
from bot.market import closed_bars
from tests import test_engine
from tests.test_engine import _safe_tick, _shift_bars, _shift_market, cmd

env = test_engine.env  # the engine test environment (fixture)


def _managed(env, **management):
    eng = env.engine
    env.complete_risk()
    data = eng.strat_cfgs["quiet_range"].model_dump()
    data["defaults"]["management"] = {"breakeven_at_r": None, "trail_atr_mult": None, "trail_after_r": None,
                                      **management}
    env.repo.save_config("quiet_range", data, "owner")
    eng.load_configs()
    eng.handle_command(cmd("set_mode", mode="auto"))
    _safe_tick(env)
    (trade,) = env.repo.open_trades("live")
    return trade


def _modifies(env) -> list:
    return [r for r in env.broker.sent if r.action is OrderAction.MODIFY]


def test_the_stop_moves_on_the_close_of_an_m1_bar_and_one_modify_is_sent(env, monkeypatch):
    trade = _managed(env, breakeven_at_r=0.5)
    _shift_market(env, monkeypatch, 0.0015)  # 15 pips in profit on a 20-pip stop: past 0.5R
    _shift_bars(env, monkeypatch, 0.0015)
    for _ in range(5):  # five loop steps inside the same minute: ticks alone move nothing
        _safe_tick(env, minutes=0, wall_s=1)
    assert _modifies(env) == []
    _safe_tick(env, minutes=1, wall_s=1)  # the M1 bar closes
    assert len(_modifies(env)) == 1
    (pos,) = env.client.positions()
    assert pos.sl == pytest.approx(pos.price_open) and pos.sl > trade.initial_sl
    assert env.engine._managed[pos.ticket].mgr.sl == pytest.approx(pos.price_open)
    for _ in range(5):  # the stop is where the rule wants it: nothing more to send, whatever happens next
        _safe_tick(env, minutes=0, wall_s=1)
    _safe_tick(env, minutes=1, wall_s=1)
    assert len(_modifies(env)) == 1


def test_a_position_that_is_gone_is_forgotten(env, monkeypatch):
    _managed(env, breakeven_at_r=0.5)
    _safe_tick(env, minutes=1, wall_s=1)
    (pos,) = env.client.positions()
    assert pos.ticket in env.engine._managed
    assert env.engine.handle_command(cmd("close_all")).ok
    _safe_tick(env, minutes=1, wall_s=1)
    assert env.engine._managed == {}


def test_the_trailing_distance_uses_the_strategys_own_atr_period(env):
    """The live bot used ATR(14) on 50 bars whatever the strategy said; the lab uses the strategy's atr_period."""
    from types import SimpleNamespace

    eng = env.engine
    now = eng.now()
    seven = SimpleNamespace(timeframe="M5", params_for=lambda sym: SimpleNamespace(atr_period=7))  # a zone engine
    a = eng._strategy_atr("order_block", "EURUSD", seven, now)
    bars = closed_bars(env.client, "EURUSD", "M5", 140, now)
    assert a.at(now) == pytest.approx(float(atr(bars, 7).iloc[-1]))
    assert a.at(now) != pytest.approx(float(atr(bars, 14).iloc[-1]))
    assert eng._strategy_atr("order_block", "EURUSD", seven, now) is a  # read again at most every 30 s
    env.wall.t += 31
    assert eng._strategy_atr("order_block", "EURUSD", seven, now + timedelta(minutes=5)) is not a
    plain = eng._strategy_atr("quiet_range", "EURUSD", eng.strat_cfgs["quiet_range"], now)  # no period of its own
    wide = closed_bars(env.client, "EURUSD", "M5", 280, now)
    assert plain.at(now) == pytest.approx(float(atr(wide, 14).iloc[-1]))


def test_a_stop_tightened_by_hand_is_where_management_continues_from(env, monkeypatch):
    trade = _managed(env, breakeven_at_r=5.0)  # break-even far away: the rule itself moves nothing here
    (pos,) = env.client.positions()
    tighter = round(trade.initial_sl + 0.0005, 5)
    env.engine.orders.modify(pos, tighter, pos.tp, trade.signal_id)  # as if moved in the terminal
    before = len(_modifies(env))
    _safe_tick(env, minutes=1, wall_s=1)
    (pos,) = env.client.positions()
    assert pos.sl == pytest.approx(tighter)  # never moved back to the bot's own, looser stop
    assert env.engine._managed[pos.ticket].mgr.sl == pytest.approx(tighter) and len(_modifies(env)) == before
