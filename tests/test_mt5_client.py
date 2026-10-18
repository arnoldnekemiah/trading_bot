import pytest

from bot import retcodes as rc
from bot.adapters.mock import MockAdapter
from bot.domain import AccountTradeMode, OrderAction, OrderRequest, Side
from bot.mt5_client import ConnectionState, LiveAccountRefused, MT5Client, NotConnected, resolve_symbol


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
