import json
import types
from collections import namedtuple
from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest
from loguru import logger

from bot import retcodes as rc
from bot.adapters import _mt5_helper as helper
from bot.adapters.base import BAR_COLUMNS, AdapterError
from bot.domain import OrderAction, OrderRequest, Side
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


# --------------------------------------------------------------------------- helper (runs next to MetaTrader5)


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
            return (-10001, "IPC send failed")

    monkeypatch.setattr(helper, "mt5", FakeMT5)
    out = json.loads(helper._tb_call("order_send", json.dumps([{"symbol": "EURUSD"}])))
    assert out == {"result": None, "last_error": [-10001, "IPC send failed"]}


Result = namedtuple("Result", "retcode comment")


def fake_mt5(responses: dict, err=(-2, "Unnamed arguments not allowed")):
    """A MetaTrader5 stand-in: each function answers from its queue (None = refused, last_error -> `err`) and
    records (name, args, kwargs) in FakeMT5.calls."""

    class FakeMT5:
        calls: list = []
        last = (1, "Success")

        @staticmethod
        def last_error():
            return FakeMT5.last

    for name, answers in responses.items():
        queue = list(answers)

        def fn(*args, _name=name, _queue=queue, **kwargs):
            FakeMT5.calls.append((_name, args, kwargs))
            res = _queue.pop(0) if _queue else None
            FakeMT5.last = err if res is None else (1, "Success")
            return res

        setattr(FakeMT5, name, staticmethod(fn))
    return FakeMT5


def test_helper_passes_keyword_arguments_only_when_given(monkeypatch):
    m = fake_mt5({"history_deals_get": [[]], "initialize": [True], "symbol_info_tick": [Result(1, "x")]})
    monkeypatch.setattr(helper, "mt5", m)
    helper._tb_call("history_deals_get", "[]", json.dumps({"position": 5}))
    helper._tb_call("initialize", json.dumps(["C:\\mt5\\terminal64.exe"]))
    helper._tb_call("symbol_info_tick", json.dumps(["EURUSDm"]), "{}")
    assert m.calls == [("history_deals_get", (), {"position": 5}), ("initialize", ("C:\\mt5\\terminal64.exe",), {}),
                       ("symbol_info_tick", ("EURUSDm",), {})]


def test_helper_retries_order_check_with_named_fields_on_minus_2(monkeypatch):
    m = fake_mt5({"order_check": [None, Result(0, "Done")]})
    monkeypatch.setattr(helper, "mt5", m)
    req = {"action": 1, "symbol": "EURUSDm", "volume": 0.01}
    out = json.loads(helper._tb_call("order_check", json.dumps([req])))
    assert m.calls == [("order_check", (req,), {}), ("order_check", (), req)]
    assert out == {"result": {"retcode": 0, "comment": "Done"}, "fallback": "named_fields"}


def test_helper_never_retries_after_a_non_minus_2_failure(monkeypatch):
    m = fake_mt5({"order_send": [None]}, err=(-10001, "IPC send failed"))
    monkeypatch.setattr(helper, "mt5", m)
    out = json.loads(helper._tb_call("order_send", json.dumps([{"symbol": "EURUSDm"}])))
    assert len(m.calls) == 1
    assert out == {"result": None, "last_error": [-10001, "IPC send failed"]}


def test_helper_reports_refusal_when_named_fields_are_refused_too(monkeypatch):
    m = fake_mt5({"order_send": [None, None]})
    monkeypatch.setattr(helper, "mt5", m)
    out = json.loads(helper._tb_call("order_send", json.dumps([{"symbol": "EURUSDm"}])))
    assert len(m.calls) == 2
    assert out == {"result": None, "fallback": "named_fields", "last_error": [-2, "Unnamed arguments not allowed"]}


def test_helper_fallback_only_for_order_functions(monkeypatch):
    m = fake_mt5({"copy_rates_from_pos": [None]})
    monkeypatch.setattr(helper, "mt5", m)
    out = json.loads(helper._tb_call("copy_rates_from_pos", json.dumps(["EURUSDm", 5, 0, 10])))
    assert len(m.calls) == 1 and out["result"] is None and out["last_error"][0] == -2


def test_helper_lock_is_shared_through_the_mt5_module_and_held_during_calls(monkeypatch):
    seen = {}

    class FakeMT5:
        @staticmethod
        def terminal_info():
            seen["held"] = not FakeMT5._tb_lock.acquire(blocking=False)
            return Result(1, "ok")

        @staticmethod
        def last_error():
            return (1, "Success")

    monkeypatch.setattr(helper, "mt5", FakeMT5)
    helper._tb_call("terminal_info")
    assert seen["held"] is True
    assert helper._tb_shared_lock() is FakeMT5._tb_lock
    mod = types.ModuleType("FakeMetaTrader5")  # the real package is a module: the lock lives in its __dict__
    monkeypatch.setattr(helper, "mt5", mod)
    assert helper._tb_shared_lock() is helper._tb_shared_lock() is mod._tb_lock


def test_helper_reports_busy_when_lock_times_out(monkeypatch):
    class FakeMT5:
        @staticmethod
        def terminal_info():
            raise AssertionError("must not run while another client holds the lock")

        @staticmethod
        def last_error():
            return (1, "Success")

    monkeypatch.setattr(helper, "mt5", FakeMT5)
    monkeypatch.setattr(helper, "_TB_LOCK_TIMEOUT_S", 0.01)
    lock = helper._tb_shared_lock()
    assert lock.acquire(blocking=False)
    try:
        out = json.loads(helper._tb_call("terminal_info"))
    finally:
        lock.release()
    assert out == {"result": None, "last_error": [-10005, "mt5 busy: another bridge client holds the lock"]}


# --------------------------------------------------------------------------- MT5ApiAdapter over a fake backend


class _FakeBackend:
    """Scriptable backend: `responses[fn]` is a queue of raw JSON dicts; everything else answers sensibly."""

    def __init__(self, logged_in_as, init_ok=True, responses=None):
        self.calls, self.logged_in_as, self.init_ok = [], logged_in_as, init_ok
        self.responses = {k: list(v) for k, v in (responses or {}).items()}
        self.closed = False

    def call(self, fn, *args, **kwargs):
        self.calls.append((fn, args, kwargs))
        if self.responses.get(fn):
            return self.responses[fn].pop(0)
        if fn == "initialize":
            return {"result": self.init_ok or bool(kwargs.get("password"))}
        if fn == "account_info":
            return {"result": {"login": self.logged_in_as}}
        if fn == "login":
            self.logged_in_as = args[0]
            return {"result": True}
        if fn == "symbols_get":
            return {"result": []}
        if fn == "terminal_info":
            return {"result": {"connected": True, "trade_allowed": True}}
        return {"result": None}

    def consts(self, names):
        return dict.fromkeys(names, 0)

    def close(self):
        self.closed = True


def _adapter(backend):
    from bot.adapters.mt5_api import MT5ApiAdapter

    return MT5ApiAdapter(lambda: backend, name="fake", path="C:\\mt5\\terminal64.exe", login=111, password="pw",
                         server="Srv", server_utc_offset_hours=0)


def _names(b):
    return [fn for fn, _, _ in b.calls]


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


def test_shutdown_closes_bridge_without_mt5_shutdown():
    b = _FakeBackend(logged_in_as=111)
    a = _adapter(b)
    a.connect()
    assert _names(b)[0] == "initialize"  # a healthy shared session is never reset on connect
    a.shutdown()
    assert "shutdown" not in _names(b) and b.closed


def test_reconnect_resets_session_only_after_ipc_error():
    b = _FakeBackend(logged_in_as=111)
    a = _adapter(b)
    a.connect()
    b.responses["account_info"] = [{"result": None, "last_error": [-10001, "IPC send failed"]}]
    with pytest.raises(AdapterError):
        a.account_info()
    assert a.session_suspect and a.last_error() == (-10001, "IPC send failed")
    n = len(b.calls)
    a.connect()
    assert _names(b)[n:n + 2] == ["shutdown", "initialize"] and not a.session_suspect


def test_ping_records_reason():
    class Raising(_FakeBackend):
        def call(self, fn, *args, **kwargs):
            if fn == "terminal_info":
                raise AdapterError("bridge call terminal_info failed: socket closed")
            return super().call(fn, *args, **kwargs)

    a = _adapter(Raising(111))
    a.connect()
    assert a.ping() is False and a.last_error() == (-1, "bridge: bridge call terminal_info failed: socket closed")

    b = _FakeBackend(111, responses={"terminal_info": [{"result": None, "last_error": [-10004, "No IPC connection"]},
                                                       {"result": {"connected": False, "trade_allowed": True}}]})
    a = _adapter(b)
    a.connect()
    assert a.ping() is False and a.last_error() == (-10004, "No IPC connection") and a.session_suspect
    assert a.ping() is False and a.last_error() == (0, "terminal is not connected to the trade server")


def _req(**kw):
    base = dict(action=OrderAction.OPEN, symbol="EURUSDm", side=Side.BUY, volume=0.01, price=1.1, sl=1.09, tp=1.11,
                magic=7, comment="probe:check")
    base.update(kw)
    return OrderRequest(**base)


def test_order_check_request_and_result_mapping():
    raw = {"retcode": 0, "comment": "Done", "margin": 12.5, "margin_free": 9000.0, "request": {"symbol": "EURUSDm"}}
    b = _FakeBackend(111, responses={"order_check": [{"result": raw}]})
    a = _adapter(b)
    a.connect()
    res = a.order_check(_req())
    fn, args, kwargs = b.calls[-1]
    assert fn == "order_check" and kwargs == {} and len(args) == 1
    sent = args[0]
    assert set(sent) == {"action", "symbol", "volume", "type", "price", "sl", "tp", "deviation", "magic", "comment",
                         "type_time", "type_filling"}
    assert (sent["symbol"], sent["volume"], sent["price"], sent["sl"], sent["tp"], sent["magic"], sent["comment"],
            sent["deviation"]) == ("EURUSDm", 0.01, 1.1, 1.09, 1.11, 7, "probe:check", 10)
    assert res.retcode == 0 and res.comment == "Done" and res.raw["margin"] == 12.5 and "request" not in res.raw


def test_order_send_none_maps_to_local_no_result():
    b = _FakeBackend(111, responses={"order_send": [{"result": None,
                                                     "last_error": [-2, "Unnamed arguments not allowed"]}]})
    a = _adapter(b)
    a.connect()
    res = a.order_send(_req())
    assert res.retcode == rc.LOCAL_NO_RESULT and "Unnamed arguments not allowed" in res.comment
    assert a.fallbacks == 0 and not a.session_suspect


def test_adapter_counts_helper_fallbacks():
    b = _FakeBackend(111, responses={"order_check": [{"result": {"retcode": 0, "comment": "Done"},
                                                      "fallback": "named_fields"}]})
    a = _adapter(b)
    a.connect()
    assert a.order_check(_req()).retcode == 0 and a.fallbacks == 1


def test_no_bars_or_ticks_still_come_with_a_utc_time_index():
    """No new M1 bar yet: an empty frame that can still be filtered by time (the paper tracker raised on it)."""
    b = _FakeBackend(111, responses={"copy_rates_range": [{"result": None}], "copy_rates_from_pos": [{"result": None}],
                                     "copy_ticks_range": [{"result": {"rows": [], "__records__": []}}]})
    a = _adapter(b)
    a.connect()
    t = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
    for df in (a.bars_range("EURUSDm", "M1", t, t), a.bars("EURUSDm", "M15", 0, 10), a.ticks_range("EURUSDm", t, t)):
        assert df.empty and isinstance(df.index, pd.DatetimeIndex) and str(df.index.tz) == "UTC"
        assert df[df.index > pd.Timestamp(t)].empty
    assert list(a.bars_range("EURUSDm", "M1", t, t).columns) == BAR_COLUMNS


def test_native_backend_close_calls_shutdown(monkeypatch):
    class FakeMT5:
        calls: list = []

        @staticmethod
        def shutdown():
            FakeMT5.calls.append("shutdown")

        @staticmethod
        def last_error():
            return (1, "Success")

    monkeypatch.setattr(helper, "mt5", FakeMT5)
    from bot.adapters.mt5_api import NativeBackend

    NativeBackend().close()
    assert FakeMT5.calls == ["shutdown"]


def test_native_backend_needs_metatrader5(monkeypatch):
    monkeypatch.setattr(helper, "mt5", None)
    from bot.adapters.mt5_api import NativeBackend

    with pytest.raises(AdapterError, match="MetaTrader5 package is not installed"):
        NativeBackend()


def test_client_logs_why_the_health_check_failed(client, broker):
    messages = []
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING", format="{message}")
    try:
        broker.set_connected(False)
        assert client.healthy() is False
    finally:
        logger.remove(sink)
    assert any("health check failed" in m and "No IPC connection" in m for m in messages)


def test_native_backend_roundtrip(monkeypatch):
    m = fake_mt5({"order_check": [Result(0, "Done")], "history_deals_get": [[]]})
    m.TIMEFRAME_M5 = 5
    monkeypatch.setattr(helper, "mt5", m)
    from bot.adapters.mt5_api import NativeBackend

    b = NativeBackend()
    assert b.call("order_check", {"symbol": "EURUSDm", "volume": 0.01}) == {"result": {"retcode": 0, "comment": "Done"}}
    assert b.call("history_deals_get", position=5) == {"result": []}
    assert m.calls == [("order_check", ({"symbol": "EURUSDm", "volume": 0.01},), {}),
                       ("history_deals_get", (), {"position": 5})]
    assert b.consts(["TIMEFRAME_M5", "NOPE"]) == {"TIMEFRAME_M5": 5, "NOPE": None}
