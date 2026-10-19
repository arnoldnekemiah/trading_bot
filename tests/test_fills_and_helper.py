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


class _FakeBackend:
    def __init__(self, logged_in_as, init_ok=True):
        self.calls, self.logged_in_as, self.init_ok = [], logged_in_as, init_ok

    def call(self, fn, *args, **kwargs):
        self.calls.append((fn, args, kwargs))
        if fn == "initialize":
            return {"result": self.init_ok or bool(kwargs.get("password"))}
        if fn == "account_info":
            return {"result": {"login": self.logged_in_as}}
        if fn == "login":
            self.logged_in_as = args[0]
            return {"result": True}
        if fn == "symbols_get":
            return {"result": []}
        return {"result": None}

    def consts(self, names):
        return dict.fromkeys(names, 0)

    def close(self):
        pass


def _adapter(backend):
    from bot.adapters.mt5_api import MT5ApiAdapter

    return MT5ApiAdapter(lambda: backend, name="fake", path="C:\\mt5\\terminal64.exe", login=111, password="pw",
                         server="Srv", server_utc_offset_hours=0)


def test_connect_attaches_without_sending_password_when_already_logged_in():
    b = _FakeBackend(logged_in_as=111)
    _adapter(b).connect()
    assert all("password" not in kw for _, _, kw in b.calls)
    assert not any(fn == "login" for fn, _, _ in b.calls)


def test_connect_logs_in_when_terminal_is_on_another_account():
    b = _FakeBackend(logged_in_as=999)
    _adapter(b).connect()
    (login,) = [c for c in b.calls if c[0] == "login"]
    assert login[1] == (111,) and login[2] == {"password": "pw", "server": "Srv"}


def test_connect_falls_back_to_full_initialize():
    b = _FakeBackend(logged_in_as=None, init_ok=False)
    _adapter(b).connect()
    assert any(fn == "initialize" and kw.get("password") == "pw" for fn, _, kw in b.calls)
