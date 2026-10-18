import json
from collections import namedtuple

import numpy as np
import pytest

from bot.adapters import _mt5_helper as helper
from bot.domain import Side
from bot.fills import r_multiple, resolve_bar_exit, resolve_tick_exit


def test_buy_bar_exit_sl_first_when_both_hit():
    hit = resolve_bar_exit(Side.BUY, sl=1.0990, tp=1.1010, high_bid=1.1020, low_bid=1.0980, spread=0.0001)
    assert hit.reason == "sl" and hit.price == 1.0990


def test_sell_bar_exit_uses_ask():
    # bid high 1.1009 + spread 0.0002 = ask 1.1011 >= SL 1.1010
    hit = resolve_bar_exit(Side.SELL, sl=1.1010, tp=1.0950, high_bid=1.1009, low_bid=1.1000, spread=0.0002)
    assert hit.reason == "sl"
    assert resolve_bar_exit(Side.SELL, sl=1.1010, tp=1.0950, high_bid=1.1007, low_bid=1.1000, spread=0.0002) is None


def test_gap_through_sl_fills_at_open():
    hit = resolve_bar_exit(Side.BUY, sl=1.0990, tp=1.1010, high_bid=1.0985, low_bid=1.0970, spread=0.0001,
                           open_bid=1.0980)
    assert hit.reason == "sl" and hit.price == 1.0980


def test_tick_exit():
    assert resolve_tick_exit(Side.BUY, 1.0990, 1.1010, bid=1.1011, ask=1.1012).reason == "tp"
    assert resolve_tick_exit(Side.SELL, 1.1010, 1.0990, bid=1.1009, ask=1.1011).reason == "sl"
    assert resolve_tick_exit(Side.SELL, 1.1010, 1.0990, bid=1.1000, ask=1.1001) is None


def test_r_multiple():
    assert r_multiple(Side.BUY, 1.1000, 1.1020, 1.0990) == pytest.approx(2.0)
    assert r_multiple(Side.SELL, 1.1000, 1.1010, 1.1010) == pytest.approx(-1.0)


def test_helper_plain_converts_mt5_shapes():
    Info = namedtuple("Info", "login balance nested")
    Req = namedtuple("Req", "symbol")
    rates = np.array([(1, 1.1, 5), (2, 1.2, 6)], dtype=[("time", "i8"), ("close", "f8"), ("spread", "i4")])
    out = helper._tb_plain({"info": Info(1, 2.5, Req("EURUSD")), "rates": rates, "scalar": np.float64(1.5)})
    assert out["info"] == {"login": 1, "balance": 2.5, "nested": {"symbol": "EURUSD"}}
    assert out["rates"]["__records__"] == ["time", "close", "spread"]
    assert [list(r) for r in out["rates"]["rows"]] == [[1, 1.1, 5], [2, 1.2, 6]]
    assert out["scalar"] == 1.5
    json.dumps(out)


def test_helper_call_reports_last_error(monkeypatch):
    class FakeMT5:
        @staticmethod
        def order_send(req):
            assert isinstance(req, dict)
            return None

        @staticmethod
        def last_error():
            return (-2, "Invalid arguments")

    monkeypatch.setattr(helper, "mt5", FakeMT5)
    out = json.loads(helper._tb_call("order_send", json.dumps([{"symbol": "EURUSD"}])))
    assert out == {"result": None, "last_error": [-2, "Invalid arguments"]}
