from dataclasses import replace
from datetime import timedelta

import pytest

from bot import retcodes as rc
from bot.domain import Filling, OrderAction, Side, Signal
from bot.orders import (
    OrderManager,
    comment_for,
    filling_order,
    managed_sl,
    probe_levels,
    signal_id_from_comment,
    stops_problem,
)


def make_signal(client, side=Side.BUY, dist=0.0020):
    t = client.tick("EURUSD")
    entry = t.price_for(side)
    return Signal("quiet_range", "EURUSD", side, round(entry, 5), round(entry - side.sign * dist, 5),
                  round(entry + side.sign * dist, 5), "test", t.time, t.time + timedelta(hours=1), 1)


@pytest.fixture
def om(client):
    rows = []
    return OrderManager(client, record=lambda **kw: rows.append(kw), sleep=lambda s: None), rows


def test_open_with_sl_tp_magic_and_comment(om, broker, client):
    mgr, rows = om
    sig = make_signal(client)
    out = mgr.open(sig, 0.1, magic=260101)
    assert out.ok and out.ticket
    req = broker.sent[-1]
    assert req.sl and req.tp and req.magic == 260101
    assert req.comment == f"qr:{sig.id}" and len(req.comment) <= 31
    assert rows[-1]["retcode"] == rc.DONE and rows[-1]["signal_id"] == sig.id


def test_refuses_without_sl_tp(om, client):
    mgr, _ = om
    sig = make_signal(client)
    bad = Signal(sig.strategy, sig.symbol, sig.side, sig.entry, 0.0, sig.tp, "x", sig.bar_time, None, 1)
    out = mgr.open(bad, 0.1, 1)
    assert not out.ok and out.retcode == rc.LOCAL_REFUSED


def test_retries_requote_then_succeeds(om, broker, client):
    mgr, rows = om
    broker.fail_next(rc.REQUOTE, times=2)
    out = mgr.open(make_signal(client), 0.1, 1)
    assert out.ok and out.attempts == 3
    assert [r["retcode"] for r in rows] == [rc.REQUOTE, rc.REQUOTE, rc.DONE]


def test_bounded_retries(om, broker, client):
    mgr, _ = om
    broker.fail_next(rc.PRICE_CHANGED, times=5)
    out = mgr.open(make_signal(client), 0.1, 1)
    assert not out.ok and out.attempts == 3 and out.retcode == rc.PRICE_CHANGED


def test_no_retry_on_fatal(om, broker, client):
    mgr, rows = om
    broker.fail_next(rc.NO_MONEY)
    out = mgr.open(make_signal(client), 0.1, 1)
    assert not out.ok and out.attempts == 1 and len(rows) == 1


def test_autotrading_disabled_needs_owner(om, broker, client):
    mgr, _ = om
    broker.algo_trading = False
    out = mgr.open(make_signal(client), 0.1, 1)
    assert not out.ok and out.needs_owner


def test_filling_fallback(om, broker, client):
    mgr, _ = om
    spec = client.spec("EURUSD")
    object.__setattr__(spec, "filling_flags", 3)  # FOK + IOC advertised; the mock rejects FOK -> falls back
    assert filling_order(spec) == [Filling.FOK, Filling.IOC, Filling.RETURN]
    out = mgr.open(make_signal(client), 0.1, 1)
    assert out.ok and broker.sent[-1].filling is Filling.IOC


def test_close_and_close_all(om, broker, client):
    mgr, _ = om
    mgr.open(make_signal(client), 0.1, 7)
    mgr.open(make_signal(client, Side.SELL), 0.1, 7)
    results = mgr.close_all(client.positions({7}))
    assert all(o.ok for _, o in results) and client.positions({7}) == []
    assert broker.sent[-1].action is OrderAction.CLOSE


def test_close_already_closed_is_ok(om, client):
    mgr, _ = om
    mgr.open(make_signal(client), 0.1, 7)
    (p,) = client.positions({7})
    mgr.close(p)
    assert mgr.close(p).ok


def test_stops_problem(client):
    spec, t = client.spec("EURUSD"), client.tick("EURUSD")
    assert stops_problem(spec, Side.BUY, t, t.bid - 0.001, t.bid + 0.001) is None
    assert stops_problem(spec, Side.SELL, t, t.ask - 0.0001, t.ask - 0.001)


def test_managed_sl():
    # buy 1.1000, SL 1.0980 (20 pips). Price 1.1020 = +1R
    assert managed_sl(Side.BUY, 1.1000, 1.0980, 1.0980, 1.1020, breakeven_at_r=1.0, trail_distance=None) == 1.1000
    assert managed_sl(Side.BUY, 1.1000, 1.0980, 1.1000, 1.1010, 1.0, None) is None
    assert managed_sl(Side.SELL, 1.1000, 1.1020, 1.1020, 1.0950, None, 0.0010) == pytest.approx(1.0960)


def test_comment_roundtrip(client):
    sig = make_signal(client)
    assert signal_id_from_comment(comment_for(sig)) == sig.id


def test_order_check_without_result_sends_nothing(om, broker, client):
    """The package answering None to order_check (e.g. a refused request) must never reach order_send."""
    mgr, rows = om
    broker.fail_check_next(rc.LOCAL_NO_RESULT)
    out = mgr.open(make_signal(client), 0.1, 1)
    assert not out.ok and out.attempts == 1 and out.retcode == rc.LOCAL_NO_RESULT
    assert broker.sent == []
    assert rows[-1]["retcode"] == rc.LOCAL_NO_RESULT and rows[-1]["retcode_name"] == "LOCAL_NO_RESULT"


def test_probe_levels_respect_stops_level(client):
    spec, t = client.spec("EURUSD"), client.tick("EURUSD")
    entry, sl, tp = probe_levels(spec, t, Side.BUY)
    assert entry == t.ask
    assert sl == pytest.approx(t.ask - 300 * spec.point) and tp == pytest.approx(t.ask + 300 * spec.point)
    wide = replace(spec, stops_level=400)  # 2 x 400 + 50 = 850 points beats the 300-point floor
    entry, sl, tp = probe_levels(wide, t, Side.SELL)
    assert entry == t.bid
    assert sl == pytest.approx(t.bid + 850 * spec.point) and tp == pytest.approx(t.bid - 850 * spec.point)
    assert stops_problem(wide, Side.SELL, t, sl, tp) is None
