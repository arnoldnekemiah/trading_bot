"""FR-54: exits the bot decides by itself. A due time exit waits for a closed market instead of sending an order
every 0.5 s, a failing close backs off with one error row and one alert, and open trades are still managed in Off."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import fakeredis
import pytest

import bot.analytics.scorecards as scorecards
from bot import retcodes as rc
from bot.bus import Bus, EventType
from bot.domain import Mode, OrderAction
from bot.engine import Engine
from bot.mt5_client import MT5Client
from bot.risk import week_start
from db.repo import Repo
from tests import test_engine
from tests.test_engine import OneShot, cmd

env = test_engine.env  # the engine test environment (fixture)

SATURDAY = datetime(2026, 10, 17, 12, 0, tzinfo=UTC)
MONDAY = datetime(2026, 10, 19, 8, 0, tzinfo=UTC)
FRIDAY_LATE = datetime(2026, 10, 16, 20, 30, tzinfo=UTC)  # 16:30 in New York: forex still open


def _open_trade(env):
    """One live EURUSD trade with stops too far to be hit, and a time exit that is already due."""
    env.strat.dist = 0.0500
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    (trade,) = env.repo.open_trades("live")
    env.repo.update_trade(trade.id, expires_at=env.clock.now() - timedelta(minutes=1))
    return trade


def _closes(env) -> list:
    return [r for r in env.broker.sent if r.action is OrderAction.CLOSE]


def test_a_failing_time_exit_backs_off_with_one_error_and_one_alert(env, monkeypatch):
    _open_trade(env)
    events = []
    real = env.bus.publish_event
    monkeypatch.setattr(env.bus, "publish_event", lambda t, d=None: (events.append((t, d)), real(t, d))[1])
    env.broker.fail_next(rc.NO_MONEY, times=100)
    errors_before = len(env.repo.errors())
    for _ in range(20):  # 20 loop steps, one wall second apart
        env.wall.t += 1.0
        env.engine.manage_positions(env.clock.now())
    assert 1 <= len(_closes(env)) <= 5  # waits of 1, 2, 5, 15 s: not one order per step
    new = env.repo.errors()[:len(env.repo.errors()) - errors_before]
    assert len(new) == 1 and "time exit of EURUSD" in new[0].message
    alerts = [d for t, d in events if t is EventType.ALERT and "Could not close" in d["title"]]
    assert len(alerts) == 1 and "keeps its SL/TP" in alerts[0]["message"]
    assert env.client.positions()  # still open, still protected by its stops

    env.broker._fail.clear()  # the broker accepts again
    env.wall.t += 61.0
    env.engine.manage_positions(env.clock.now())
    env.engine.reconcile(env.clock.now())
    (t,) = env.repo.trades(kind="live")
    assert t.status == "closed" and t.close_reason == "time"
    assert any(a.action == "retry_resolved" for a in env.repo.audit_log())


def test_a_time_exit_due_on_the_weekend_waits_for_the_market(env):
    _open_trade(env)
    errors_before = len(env.repo.errors())
    for _ in range(10):
        env.wall.t += 1.0
        env.engine.manage_positions(SATURDAY)
    assert _closes(env) == [] and len(env.repo.errors()) == errors_before  # nothing sent, nothing to report
    env.wall.t += 61.0
    env.engine.manage_positions(MONDAY)
    assert len(_closes(env)) == 1


def test_a_time_exit_late_on_friday_still_goes_out_while_the_market_is_open(env):
    """The weekend rule stops entries before the market closes; an exit must not wait for Monday because of it."""
    _open_trade(env)
    env.engine.manage_positions(FRIDAY_LATE)
    assert len(_closes(env)) == 1


def test_close_all_does_not_wait_for_a_back_off(env):
    _open_trade(env)
    env.broker.fail_next(rc.NO_MONEY)
    env.engine.manage_positions(env.clock.now())  # fails: the bot waits before its next try
    assert len(_closes(env)) == 1 and not env.engine._retry_due((env.client.positions()[0].ticket, "close"))
    ack = env.engine.handle_command(cmd("close_all"))
    assert ack.ok and env.client.positions() == []


def test_open_trades_are_still_managed_in_off(env):
    """Stop leaves the positions with their SL/TP, and their time exit still closes them (deliberate, FR-54)."""
    _open_trade(env)
    ack = env.engine.handle_command(cmd("stop", close_positions=False))
    assert ack.ok and "still manages them" in ack.message and env.engine.modes.mode is Mode.OFF
    env.tick()
    (t,) = env.repo.trades(kind="live")
    assert t.status == "closed" and t.close_reason == "time"


# ------------------------------------------------------------------ weekly loss window (latent bug)


@pytest.mark.parametrize(("now", "trading_day", "expected"), [
    # UTC days: the week starts Monday 00:00, as before
    (datetime(2026, 10, 14, 10, tzinfo=UTC), "utc", datetime(2026, 10, 12, 0, tzinfo=UTC)),
    (datetime(2026, 10, 12, 0, tzinfo=UTC), "utc", datetime(2026, 10, 12, 0, tzinfo=UTC)),
    # broker days rolling over at 21:00 UTC: the week starts with Monday's day, at Sunday 21:00
    (datetime(2026, 10, 12, 10, tzinfo=UTC), "broker", datetime(2026, 10, 11, 21, tzinfo=UTC)),  # Monday
    (datetime(2026, 10, 11, 22, tzinfo=UTC), "broker", datetime(2026, 10, 11, 21, tzinfo=UTC)),  # Sunday evening
    (datetime(2026, 10, 14, 10, tzinfo=UTC), "broker", datetime(2026, 10, 11, 21, tzinfo=UTC)),  # Wednesday
    (datetime(2026, 10, 16, 20, tzinfo=UTC), "broker", datetime(2026, 10, 11, 21, tzinfo=UTC)),  # Friday
    (datetime(2026, 10, 11, 20, tzinfo=UTC), "broker", datetime(2026, 10, 4, 21, tzinfo=UTC)),  # before the roll
])
def test_the_week_starts_with_mondays_trading_day(now, trading_day, expected):
    assert week_start(now, trading_day, "21:00") == expected


def test_the_engines_weekly_window_follows_the_broker_day(env):
    env.complete_risk(trading_day="broker", rollover_utc="21:00")
    monday = datetime(2026, 10, 12, 10, tzinfo=UTC)
    assert env.engine.week_start(monday) == datetime(2026, 10, 11, 21, tzinfo=UTC)  # not last week's Monday


# ------------------------------------------------------------------ drift check on the first day after a start


def test_the_drift_check_runs_on_the_first_day_after_a_start_and_once_a_day(env, settings, monkeypatch):
    calls = []
    monkeypatch.setattr(scorecards, "drift_check", lambda repo, tol, now: calls.append(now) or [])
    env.complete_risk(drift_auto_pause=True)

    def restart() -> Engine:
        eng = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), env.repo, env.bus,
                     strategies={"quiet_range": OneShot()}, wall=env.wall, order_sleep=lambda s: None)
        eng.boot(connect_attempts=1)
        return eng

    restart()
    assert len(calls) == 1  # a bot restarted every day used to never run it
    eng = restart()
    assert len(calls) == 1  # the same trading day: not again
    env.clock.advance(24 * 3600)
    env.wall.t += 6.0
    eng.step()
    assert len(calls) == 2


def test_the_drift_check_stays_off_by_default(env, settings, monkeypatch):
    calls = []
    monkeypatch.setattr(scorecards, "drift_check", lambda repo, tol, now: calls.append(now) or [])
    env.complete_risk()
    eng = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), Repo("sqlite://"),
                 Bus(fakeredis.FakeRedis(decode_responses=True)), strategies={"quiet_range": OneShot()},
                 wall=env.wall, order_sleep=lambda s: None)
    eng.repo.create_all()
    eng.boot(connect_attempts=1)
    assert calls == []
