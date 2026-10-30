from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from bot.config import AdaptiveRisk, WeekendGuard
from bot.domain import Side, Signal, Tick
from bot.risk import (
    AccountState,
    Verdict,
    check_entry,
    crosses_rollover,
    effective_risk_pct,
    size_position,
    weekend_blocked,
)

NOW = datetime(2026, 10, 14, 22, 30, tzinfo=UTC)  # Wednesday


@pytest.fixture
def eur(client):
    return client.spec("EURUSD")


@pytest.fixture
def btc(client):
    return client.spec("BTCUSD")


def sig(symbol="EURUSD", entry=1.1000, sl=1.0980, tp=1.1020, expires=NOW + timedelta(minutes=30)):
    return Signal("quiet_range", symbol, Side.BUY, entry, sl, tp, "t", NOW, expires, 1)


def tick(bid=1.1000, ask=1.1001, symbol="EURUSD"):
    return Tick(symbol, NOW, bid, ask)


def state(**kw):
    return AccountState(**{"equity": 10_000, "day_start_equity": 10_000, "peak_equity": 10_000, **kw})


def test_size_basic(eur):
    # 200 points SL, $1 per point per lot -> $200/lot; 1% of 10k = $100 -> 0.5 lots
    assert size_position(10_000, 1.0, 1.1000, 1.0980, eur).volume == 0.5


def test_size_rounds_down_never_up(eur):
    r = size_position(10_000, 1.0, 1.1000, 1.09667, eur)  # 333 points -> 0.3003 lots
    assert r.volume == 0.30


def test_size_below_minimum_is_skipped(eur):
    r = size_position(100, 0.5, 1.1000, 1.0900, eur)
    assert r.volume == 0 and "below the minimum" in r.reason


def test_size_prefers_broker_loss_per_lot(eur):
    assert size_position(10_000, 1.0, 1.1000, 1.0980, eur, loss_per_lot=400).volume == 0.25


def test_size_usdjpy_uses_tick_value(client):
    jpy = client.spec("USDJPY")
    r = size_position(10_000, 1.0, 150.00, 149.80, jpy)  # 200 points * ~$0.667
    assert 0.7 <= r.volume <= 0.76


def test_incomplete_config_blocks(eur, risk_cfg):
    d = check_entry(sig(), eur, tick(), risk_cfg, state(), NOW)
    assert d.verdict is Verdict.BLOCK and "incomplete" in d.reason


def test_allow_and_size(eur, risk_cfg_complete):
    d = check_entry(sig(), eur, tick(), risk_cfg_complete, state(), NOW)
    assert d.allowed and d.volume == 0.5


def test_daily_loss_forces_off(eur, risk_cfg_complete):
    d = check_entry(sig(), eur, tick(), risk_cfg_complete, state(equity=9_650), NOW)
    assert d.verdict is Verdict.FORCE_OFF and "daily loss" in d.reason


def test_drawdown_forces_off(eur, risk_cfg_complete):
    d = check_entry(sig(), eur, tick(), risk_cfg_complete, state(equity=9_800, day_start_equity=9_800,
                                                                  peak_equity=11_000), NOW)
    assert d.verdict is Verdict.FORCE_OFF and "drawdown" in d.reason


def test_open_trade_caps(eur, risk_cfg_complete):
    assert check_entry(sig(), eur, tick(), risk_cfg_complete, state(open_total=3), NOW).verdict is Verdict.BLOCK
    d = check_entry(sig(), eur, tick(), risk_cfg_complete, state(open_total=1, open_by_symbol={"EURUSD": 1}), NOW)
    assert d.verdict is Verdict.BLOCK and "EURUSD" in d.reason


def test_spread_guard(eur, risk_cfg_complete):
    d = check_entry(sig(), eur, tick(ask=1.1004), risk_cfg_complete, state(), NOW)  # 40 pts > 30
    assert d.verdict is Verdict.BLOCK and "spread" in d.reason


def test_one_trade_per_day(eur, risk_cfg_complete):
    d = check_entry(sig(), eur, tick(), risk_cfg_complete, state(trades_today={"EURUSD": 1}), NOW)
    assert "already traded" in d.reason


def test_window_closed(eur, risk_cfg_complete):
    d = check_entry(sig(expires=NOW - timedelta(seconds=1)), eur, tick(), risk_cfg_complete, state(), NOW)
    assert d.reason == "window already closed"


def test_weekend_rule_forex_only(eur, btc, risk_cfg_complete):
    fri = datetime(2026, 10, 16, 20, 30, tzinfo=UTC)
    s = replace(sig(expires=fri + timedelta(minutes=30)), created_at=fri)
    d = check_entry(s, eur, replace(tick(), time=fri), risk_cfg_complete, state(), fri)
    assert d.reason == "forex weekend rule"
    b = Signal("quiet_range", "BTCUSD", Side.BUY, 65000, 64800, 65200, "t", fri, fri + timedelta(minutes=10), 1)
    d = check_entry(b, btc, Tick("BTCUSD", fri, 65000, 65010), risk_cfg_complete, state(), fri)
    assert d.allowed


def test_crypto_rollover_guard(btc, risk_cfg_complete):
    t = datetime(2026, 10, 14, 20, 30, tzinfo=UTC)
    b = Signal("quiet_range", "BTCUSD", Side.BUY, 65000, 64800, 65200, "t", t, t + timedelta(hours=1), 1)
    d = check_entry(b, btc, Tick("BTCUSD", t, 65000, 65010), risk_cfg_complete, state(), t)
    assert "rollover" in d.reason


def test_news_blackout(eur, risk_cfg_complete):
    class Cal:
        def blackout(self, symbol, at, before, after, impacts):
            return "USD Non-Farm Payrolls 12:30" if symbol == "EURUSD" else None

    d = check_entry(sig(), eur, tick(), risk_cfg_complete, state(), NOW, news=Cal())
    assert d.reason.startswith("news blackout")


def test_adaptive_risk():
    a = AdaptiveRisk(drawdown_steps=[(5, 0.5), (10, 0.25)], high_vol_atr_ratio=1.5, high_vol_multiplier=0.5)
    assert effective_risk_pct(1.0, 2, None, a) == 1.0
    assert effective_risk_pct(1.0, 6, None, a) == 0.5
    assert effective_risk_pct(1.0, 12, 2.0, a) == 0.125


def test_time_helpers():
    g = WeekendGuard()
    assert weekend_blocked(datetime(2026, 10, 17, 12, tzinfo=UTC), g)  # Saturday
    assert not weekend_blocked(datetime(2026, 10, 18, 22, 5, tzinfo=UTC), g)  # Sunday after open
    assert crosses_rollover(datetime(2026, 10, 14, 20, 50, tzinfo=UTC), datetime(2026, 10, 14, 21, 0, tzinfo=UTC),
                            "21:00")
    assert not crosses_rollover(datetime(2026, 10, 14, 21, 5, tzinfo=UTC),
                                datetime(2026, 10, 14, 23, 0, tzinfo=UTC), "21:00")


def test_forex_factory_feed_parse_and_archive(tmp_path):
    from bot.news import StaticCalendar, archive_events, load_csv, parse_weekly_feed

    raw = ('[{"title":"CPI y/y","country":"GBP","date":"2026-10-21T02:00:00-04:00","impact":"High"},'
           '{"title":"Retail Sales","country":"USD","date":"2026-10-22T08:30:00-04:00","impact":"Medium"}]')
    ev = parse_weekly_feed(raw)
    assert ev[0].time == datetime(2026, 10, 21, 6, 0, tzinfo=UTC) and ev[0].impact == "high"
    path = tmp_path / "ff.csv"
    assert archive_events(path, ev) == 2 and archive_events(path, ev) == 0  # deduplicated
    cal = StaticCalendar(load_csv(path))
    assert "CPI" in cal.blackout("GBPUSD", datetime(2026, 10, 21, 6, 20, tzinfo=UTC), 30, 30, ["high"])
    assert cal.blackout("XAUUSD", datetime(2026, 10, 21, 6, 20, tzinfo=UTC), 30, 30, ["high"]) is None


def test_small_account_trades_the_minimum_lot_only_when_the_owner_allows_it(eur):
    # 99.85 USD, 0.5% = 0.50 USD; a 200-point stop costs 2 USD at 0.01 lot (2% of equity)
    assert size_position(99.85, 0.5, 1.1000, 1.0980, eur).volume == 0  # default: refused
    r = size_position(99.85, 0.5, 1.1000, 1.0980, eur, min_lot_max_risk_pct=100)
    assert r.volume == eur.volume_min and r.risk_amount == pytest.approx(2.0) and "minimum lot: 2.0%" in r.reason
    r = size_position(99.85, 0.5, 1.1000, 1.0980, eur, min_lot_max_risk_pct=1.5)
    assert r.volume == 0 and "would risk 2.0% (cap 1.5%)" in r.reason
    r = size_position(1.5, 0.5, 1.1000, 1.0980, eur, min_lot_max_risk_pct=100)
    assert r.volume == 0  # one stop-out would cost more than the whole equity
    assert size_position(10_000, 1.0, 1.1000, 1.0980, eur, min_lot_max_risk_pct=100).reason is None  # normal size


def test_check_entry_reports_the_real_risk_of_a_minimum_lot(eur, risk_cfg_complete):
    cfg = risk_cfg_complete.model_copy(update={"min_lot_max_risk_pct": 100.0})
    small = state(equity=99.85, day_start_equity=99.85, peak_equity=99.85)
    d = check_entry(sig(), eur, tick(), cfg, small, NOW - timedelta(hours=10))
    assert d.allowed and d.volume == eur.volume_min and "minimum lot" in d.reason
    assert d.risk_pct == pytest.approx(2.0 / 99.85 * 100)
    d = check_entry(sig(), eur, tick(), risk_cfg_complete, small, NOW - timedelta(hours=10))
    assert not d.allowed and "below the minimum" in d.reason
