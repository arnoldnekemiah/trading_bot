from datetime import timedelta

import pandas as pd

from bot import retcodes as rc
from bot.domain import DealEntry, DealReason, Filling, OrderAction, OrderRequest, Side


def _open(client, side=Side.BUY, sl_pts=200, tp_pts=200, **kw):
    t = client.tick("EURUSD")
    p = client.spec("EURUSD").point
    price = t.price_for(side)
    sl = round(price - side.sign * sl_pts * p, 5)
    tp = round(price + side.sign * tp_pts * p, 5)
    req = OrderRequest(OrderAction.OPEN, "EURUSD", side, kw.pop("volume", 0.1), price, sl, tp, magic=1, comment="x",
                       **kw)
    return client.order_send(req)


def test_bars_exclude_future_and_last_is_forming(client, clock):
    clock.advance(150)  # 10:02:30
    bars = client.bars("EURUSD", "M5", 0, 3)
    assert len(bars) == 3
    assert bars.index[-1] == pd.Timestamp("2026-10-14 10:00", tz="UTC")  # forming
    closed = client.bars("EURUSD", "M5", 1, 2)
    assert closed.index[-1] == pd.Timestamp("2026-10-14 09:55", tz="UTC")


def test_tick_follows_clock(client, clock):
    a = client.tick("EURUSD")
    clock.advance(600)
    b = client.tick("EURUSD")
    assert b.time - a.time == timedelta(seconds=600)
    assert b.ask > b.bid


def test_open_and_close_creates_deals(client, broker):
    res = _open(client)
    assert res.retcode == rc.DONE
    (pos,) = client.positions()
    close = OrderRequest(OrderAction.CLOSE, "EURUSD", Side.SELL, pos.volume, 0, 0, 0, magic=1, comment="c",
                         position=pos.ticket)
    assert client.order_send(close).retcode == rc.DONE
    assert client.positions() == []
    deals = client.deals(pos.time - timedelta(hours=1), pos.time + timedelta(hours=1), position=pos.ticket)
    assert [d.entry for d in deals] == [DealEntry.IN, DealEntry.OUT]


def test_sl_tp_fill_as_time_passes(client, clock):
    _open(client, sl_pts=30, tp_pts=30)
    (pos,) = client.positions()
    for _ in range(240):
        clock.advance(60)
        if not client.positions():
            break
    assert client.positions() == []
    out = [d for d in client.deals(clock.now() - timedelta(days=1), clock.now()) if d.entry is DealEntry.OUT]
    assert out and out[0].reason in (DealReason.SL, DealReason.TP)


def test_injected_failures_and_validation(client, broker):
    broker.fail_next(rc.REQUOTE)
    assert _open(client).retcode == rc.REQUOTE
    assert _open(client, filling=Filling.FOK).retcode == rc.INVALID_FILL
    assert _open(client, volume=0.015).retcode == rc.INVALID_VOLUME
    assert _open(client, sl_pts=-10).retcode == rc.INVALID_STOPS
    broker.algo_trading = False
    assert _open(client).retcode == rc.CLIENT_DISABLES_AT


def test_market_closed_on_weekend(client, clock):
    clock.set(clock.now() + timedelta(days=3))  # Saturday
    assert _open(client).retcode == rc.MARKET_CLOSED
