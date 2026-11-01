import pytest

from bot import retcodes as rc
from bot.adapters.mock import MockAdapter
from bot.domain import AccountTradeMode, OrderAction, OrderRequest, Side
from bot.mt5_client import (
    ConnectionState,
    LiveAccountRefused,
    MT5Client,
    NotConnected,
    WrongLogin,
    resolve_symbol,
)


@pytest.mark.parametrize(
    ("base", "names", "expected"),
    [
        ("EURUSD", ["EURUSDm", "GBPUSDm"], "EURUSDm"),
        ("EURUSD", ["EURUSD", "EURUSDm"], "EURUSD"),
        ("EURUSD", ["EURUSD.r"], "EURUSD.r"),
        ("BTCUSD", ["BTCUSDT", "BTCUSDz"], "BTCUSDz"),
    ],
)
def test_resolve_symbol(base, names, expected):
    assert resolve_symbol(base, names) == expected


def test_resolve_symbol_missing():
    with pytest.raises(KeyError):
        resolve_symbol("BTCUSD", ["BTCUSDT", "ETHUSDm"])


def test_connect_maps_symbols_and_specs(client):
    assert client.state is ConnectionState.CONNECTED
    assert client.broker_name("EURUSD") == "EURUSDm"
    spec = client.spec("USDJPY")
    assert spec.name == "USDJPYm" and spec.base == "USDJPY" and spec.digits == 3
    assert client.tick("EURUSD").symbol == "EURUSD"


def test_backoff_until_terminal_returns(clock):
    broker = MockAdapter(clock, history_days=2, forward_days=1)
    broker.set_connected(False)
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 3:
            broker.set_connected(True)

    client = MT5Client(broker, sleep=sleep, backoff_base=1, backoff_max=3)
    assert client.connect()
    assert sleeps == [1, 2, 3]
    assert client.connected


def test_connect_gives_up_after_attempts(clock):
    broker = MockAdapter(clock, history_days=2, forward_days=1)
    broker.set_connected(False)
    client = MT5Client(broker, sleep=lambda s: None)
    assert client.connect(attempts=2) is False
    assert client.state is ConnectionState.DISCONNECTED


def test_live_account_refused_unless_allowed(clock):
    broker = MockAdapter(clock, history_days=2, forward_days=1, trade_mode=AccountTradeMode.REAL)
    with pytest.raises(LiveAccountRefused):
        MT5Client(broker, sleep=lambda s: None).connect(attempts=1)
    assert MT5Client(broker, allow_live=True, sleep=lambda s: None).connect(attempts=1)


def test_lost_connection_flips_state(client, broker):
    broker.set_connected(False)
    assert client.healthy() is False
    assert client.state is ConnectionState.DISCONNECTED
    with pytest.raises(NotConnected):
        client.tick("EURUSD")


def test_order_send_maps_symbols_both_ways(client, broker):
    t = client.tick("EURUSD")
    req = OrderRequest(OrderAction.OPEN, "EURUSD", Side.BUY, 0.01, t.ask, round(t.bid - 0.002, 5),
                       round(t.bid + 0.002, 5), magic=7, comment="t")
    res = client.order_send(req)
    assert res.retcode == rc.DONE
    assert broker.sent[-1].symbol == "EURUSDm"
    (pos,) = client.positions({7})
    assert pos.symbol == "EURUSD"
    assert client.positions({8}) == []


def test_positions_and_time_are_read_once_per_step_and_after_each_order(client, broker):
    from bot.orders import OrderManager

    t = client.tick("EURUSD")
    broker.inject_position("EURUSDm", Side.BUY, 0.1, t.bid - 0.002, t.bid + 0.002, magic=7)
    client.positions()
    client.positions()
    assert client.calls["positions_get"] == 2  # outside a step nothing is cached
    client.begin_step()
    (p,) = client.positions()
    client.positions({7})
    client.server_time()
    client.server_time()
    assert client.calls["positions_get"] == 3 and client.calls["server_time"] == 1
    assert OrderManager(client, sleep=lambda s: None).close(p).ok
    assert client.positions() == []  # an order_send clears the step's snapshot
    assert client.calls["positions_get"] == 4
    client.end_step()


def test_call_summary_is_logged_each_minute(client, monkeypatch):
    from loguru import logger

    from bot import mt5_client as mod

    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO", format="{message}")
    try:
        monkeypatch.setattr(mod, "CALL_SUMMARY_S", 0.0)
        client.server_time()
    finally:
        logger.remove(sink)
    assert any(line.startswith("mt5 calls in the last") and "server_time 1 (p95" in line for line in lines)


def test_executor_refuses_a_terminal_on_another_mt5_login(broker):
    """An executor only attaches: the terminal must be on its account's own MT5 login, never another (2026-10-31:
    the owner's Mac terminal is switched between the owner's account and a client's)."""
    wrong = MT5Client(broker, sleep=lambda s: None, expect_login=99999999)
    assert wrong.connect(attempts=2) is False and wrong.state is ConnectionState.DISCONNECTED
    assert wrong.account is None
    right = MT5Client(broker, sleep=lambda s: None, expect_login=12345678)
    assert right.connect(attempts=1) and right.account.login == 12345678


def test_no_order_reaches_a_terminal_switched_to_another_login(broker):
    from dataclasses import replace

    client = MT5Client(broker, sleep=lambda s: None, expect_login=12345678)
    assert client.connect(attempts=1)
    client.account = replace(client.account, login=87654321)  # someone logged the terminal in to another account
    t = client.tick("EURUSD")
    req = OrderRequest(OrderAction.OPEN, "EURUSD", Side.BUY, 0.01, t.ask, round(t.bid - 0.002, 5),
                       round(t.bid + 0.002, 5), magic=7, comment="t")
    with pytest.raises(WrongLogin, match="not 12345678"):
        client.order_send(req)
    assert broker.sent == []


def test_one_unreadable_instrument_keeps_the_link_up(client):
    """XAUUSDm is listed by the mock broker but has no data: like a pair missing from a real account's Market
    Watch. Only that call fails; the connection stays up (31 Oct 2026: 'Terminal: Not found')."""
    from bot.adapters.base import SymbolUnavailable

    with pytest.raises(SymbolUnavailable):
        client.tick("XAUUSD")
    assert client.connected and client.state is ConnectionState.CONNECTED
    assert client.tick("EURUSD").bid > 0
