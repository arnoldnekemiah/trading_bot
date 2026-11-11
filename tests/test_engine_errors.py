"""FR-54: faults in the order path. A refused account forces Off, a failed link is a clear "not sent", a command that
fails is recorded, and a signal is never left looking undecided."""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy import exc as sa_exc

from bot import retcodes as rc
from bot.adapters.base import AdapterError
from bot.domain import AccountTradeMode, Mode
from tests import test_engine
from tests.test_engine import cmd

env = test_engine.env  # the engine test environment (fixture)


def _pending(env) -> dict:
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    return pending


def test_a_yes_on_the_wrong_mt5_login_falls_back_to_off_and_sends_nothing(env):
    pending = _pending(env)
    env.client.expect_login = 99999  # the terminal is on another account than this bot's
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and "order failed" in ack.message and "99999" in ack.message
    assert env.broker.sent == []  # nothing reached the terminal
    assert env.engine.modes.mode is Mode.OFF
    sig = env.repo.get_signal(pending["signal_id"])
    assert sig.status == "failed" and "99999" in sig.status_reason
    (attempt,) = [o for o in env.repo.orders() if o.signal_id == pending["signal_id"]]
    assert attempt.retcode == rc.LOCAL_ACCOUNT_REFUSED


def test_a_yes_on_a_live_account_that_is_not_allowed_falls_back_to_off(env):
    pending = _pending(env)
    env.client.account = replace(env.client.account, trade_mode=AccountTradeMode.REAL)
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and env.broker.sent == []
    assert env.engine.modes.mode is Mode.OFF
    assert env.repo.get_signal(pending["signal_id"]).status == "failed"


def test_a_link_failure_before_the_send_marks_the_signal_failed_not_new(env, monkeypatch):
    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok

    def broken(request):
        raise AdapterError("bridge call order_check failed: timeout")

    monkeypatch.setattr(env.client, "order_check", broken)
    env.tick()
    (sig,) = env.repo.signals()
    assert sig.status == "failed" and "not sent" in sig.status_reason
    assert env.broker.sent == [] and env.repo.open_trades("live") == []


def test_a_fault_in_an_order_command_is_recorded_once_and_falls_back_to_off(env, monkeypatch):
    pending = _pending(env)

    def boom(signal_id, actor):
        raise RuntimeError("boom")

    monkeypatch.setattr(env.engine, "approve", boom)
    before = len(env.repo.errors())
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and "boom" in ack.message
    errors = env.repo.errors()
    assert len(errors) == before + 1 and errors[0].component == "commands" and "approve" in errors[0].message
    assert env.engine.modes.mode is Mode.OFF


def test_a_fault_in_a_command_that_places_no_order_keeps_the_mode(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))

    def boom(reason):
        raise RuntimeError("no plan today")

    monkeypatch.setattr(env.engine, "publish_plan", boom)
    ack = env.engine.handle_command(cmd("plan"))
    assert not ack.ok and "no plan today" in ack.message
    assert env.repo.errors()[0].component == "commands"
    assert env.engine.modes.mode is Mode.APPROVE


def test_a_malformed_approve_is_refused_without_a_fault(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    ack = env.engine.handle_command(cmd("approve"))  # no signal_id
    assert not ack.ok and "expired or already handled" in ack.message
    assert env.engine.modes.mode is Mode.APPROVE and env.repo.errors() == []


def test_a_database_error_inside_a_command_uses_the_infra_grace(env, monkeypatch):
    pending = _pending(env)

    def down(signal_id, actor):
        raise sa_exc.OperationalError("select 1", {}, Exception("connection refused"))

    monkeypatch.setattr(env.engine, "reject", down)
    ack = env.engine.handle_command(cmd("reject", signal_id=pending["signal_id"]))
    assert not ack.ok and "did not answer" in ack.message
    assert env.engine.infra_down
    assert env.engine.modes.mode is Mode.OFF  # infra_grace_seconds is 0 by default: at once


def test_an_mt5_error_inside_a_command_leaves_the_mode_to_the_connection_grace(env, monkeypatch):
    pending = _pending(env)

    def lost(signal_id, actor):
        raise AdapterError("bridge call symbol_info_tick failed")

    monkeypatch.setattr(env.engine, "approve", lost)
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and "MT5 call failed" in ack.message
    assert env.repo.errors()[0].component == "mt5"
    assert env.engine.modes.mode is Mode.APPROVE
