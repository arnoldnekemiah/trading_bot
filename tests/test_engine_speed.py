"""FR-57: less work per loop step without changing what the bot decides: the bot's own closed results are read
again on a trade event (not every 5 s), paper trades read M1 bars only when one can have closed, and the reason of
a close the bot sent survives a restart."""

from __future__ import annotations

from datetime import timedelta

from bot.domain import Mode, OrderAction
from bot.engine import PNL_REFRESH_S, Engine
from bot.mt5_client import MT5Client
from tests import test_engine
from tests.test_engine import OneShot, _closed_bot_trade, cmd

env = test_engine.env  # the engine test environment (fixture)


def _count(monkeypatch, obj, name: str) -> list:
    calls = []
    real = getattr(obj, name)

    def counted(*a, **k):
        calls.append(a)
        return real(*a, **k)

    monkeypatch.setattr(obj, name, counted)
    return calls


def test_the_bots_closed_results_are_read_once_not_every_five_seconds(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="watch"))  # no orders: nothing changes the results
    env.tick()
    reads = _count(monkeypatch, env.repo, "bot_closed_pnl")
    for _ in range(8):  # 48 wall seconds of loop steps: nine reads before, with the 5 s cache
        env.tick(minutes=0, wall_s=6.0)
    assert len(reads) <= 1
    env.wall.t += PNL_REFRESH_S
    env.tick(minutes=0, wall_s=1.0)
    assert len(reads) <= 2  # the slow safety refresh


def test_the_day_and_the_week_no_longer_push_each_other_out_of_the_cache(env, monkeypatch):
    env.complete_risk(max_weekly_loss_pct=6.0, drawdown_peak_since="2026-10-01T00:00:00+00:00")
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.strat.fired = 1  # no signal: only the limit checks run
    env.tick()
    reads = _count(monkeypatch, env.repo, "bot_closed_pnl")
    for _ in range(6):
        env.tick(minutes=0, wall_s=1.0)
    assert len(reads) <= 2  # one per window at most; it used to read both on every step


def test_a_closed_trade_reaches_the_loss_limit_at_once(env):
    """The cache is dropped on a trade event, so a limit is never judged on results a minute old."""
    env.strat.dist = 0.0500
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    assert env.engine.modes.mode is Mode.AUTO and env.client.positions()
    _closed_bot_trade(env.repo, env.clock.now(), -400.0)  # the bot lost 4% elsewhere today (limit 3%)
    assert env.engine.handle_command(cmd("close_all")).ok  # a close is a trade event: the results are read again
    env.tick(minutes=0, wall_s=1.0)
    assert env.engine.modes.mode is Mode.OFF
    assert "daily loss" in env.bus.read_state()["off_reason"]["reason"]


def test_a_paper_trade_reads_m1_bars_only_when_one_can_have_closed(env, monkeypatch):
    env.strat.dist = 0.0500
    env.engine.handle_command(cmd("set_mode", mode="watch"))
    env.tick()
    assert env.repo.open_trades("paper")
    reads = _count(monkeypatch, env.broker, "bars_range")
    for _ in range(20):  # twenty loop steps inside the same minute
        env.clock.advance(1)
        env.wall.t += 0.5
        env.engine.paper.update(env.clock.now())
    assert [a for a in reads if a[1] == "M1"] == []
    env.clock.advance(60)
    env.engine.paper.update(env.clock.now())
    assert len([a for a in reads if a[1] == "M1"]) == 1


def test_the_reason_of_a_close_the_bot_sent_survives_a_restart(env, settings, monkeypatch):
    """The bot sends a time exit and stops before journalling it: the next start still records "time" (it used to
    record the broker's bare reason for a close by a program)."""
    env.strat.dist = 0.0500
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    (trade,) = env.repo.open_trades("live")
    env.repo.update_trade(trade.id, expires_at=env.clock.now() - timedelta(minutes=1))
    env.engine.manage_positions(env.clock.now())  # the close is sent ... and the process dies before reconciling
    assert [r for r in env.broker.sent if r.action is OrderAction.CLOSE] and env.repo.open_trades("live")
    assert env.bus.remembered_closes()[trade.position_ticket]["reason"] == "time"
    eng2 = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), env.repo, env.bus,
                  strategies={"quiet_range": OneShot()}, wall=env.wall, order_sleep=lambda s: None)
    eng2.boot(connect_attempts=1)
    (t,) = env.repo.trades(kind="live")
    assert t.status == "closed" and t.close_reason == "time"
    assert env.bus.remembered_closes() == {}  # journalled: nothing kept


def test_the_state_names_the_trade_limits_and_keeps_the_old_name_for_older_readers(env):
    env.engine.publish_state(force=True)
    state = env.bus.read_state()
    assert state["limits"] == state["ai_limits"] and "rule_trades_per_day" in state["limits"]


def test_a_start_after_a_trade_closed_while_the_bot_was_down_comes_up_and_reports_it(env, settings):
    """It failed on its boot audit row (a timestamp that could not be stored) and only came up on the next
    restart; the close was also never announced."""
    env.strat.dist = 0.0500
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    (pos,) = env.client.positions()
    env.engine.orders.close(pos, None)  # closed at the broker; the bot is down before it notices
    cursor = env.bus.events_cursor("test")
    eng2 = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), env.repo, env.bus,
                  strategies={"quiet_range": OneShot()}, wall=env.wall, order_sleep=lambda s: None)
    eng2.boot(connect_attempts=1)  # no exception
    (t,) = env.repo.trades(kind="live")
    assert t.status == "closed" and cursor
    (row,) = env.repo.audit_log(action="reconcile_boot")[:1]
    assert row.details["closed"][0]["trade_id"] == t.id and isinstance(row.details["closed"][0]["close_time"], str)
    closed = [e for _, e in env.bus.read_events("test") if e["type"] == "trade_closed"]
    assert len(closed) == 1 and closed[0]["data"]["trade_id"] == t.id
