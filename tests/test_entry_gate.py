"""FR-54: one entry decision (Engine._entry) for a strategy signal, the Yes on an approval request, a confirmed
setup and a manual trade, so the three paths can no longer disagree."""

from __future__ import annotations

from datetime import timedelta

import pytest

import bot.engine as engine_mod
from bot.domain import Mode, OrderAction, Side, Signal
from tests import test_engine
from tests.test_engine import _shift_market, cmd

env = test_engine.env  # the engine test environment (fixture)


def _pending(env) -> dict:
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    return pending


def test_a_yes_sends_the_size_its_request_showed_when_the_volatility_ratio_is_set(env, monkeypatch):
    """The request was sized with the high-volatility multiplier; the Yes used to re-size without it."""
    monkeypatch.setattr(engine_mod, "vol_ratio", lambda bars: 3.0)  # a volatile market
    env.complete_risk(adaptive={"drawdown_steps": [], "high_vol_atr_ratio": 1.5, "high_vol_multiplier": 0.5})
    pending = _pending(env)
    assert pending["volume"] == 0.25  # half of the usual 0.5 lots
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert ack.ok, ack.message
    (req,) = [r for r in env.broker.sent if r.action is OrderAction.OPEN]
    assert req.volume == pytest.approx(pending["volume"])


def test_without_the_ratio_the_sizes_are_as_before(env):
    env.complete_risk()
    pending = _pending(env)
    assert pending["volume"] == 0.5
    assert env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"])).ok
    (req,) = [r for r in env.broker.sent if r.action is OrderAction.OPEN]
    assert req.volume == pytest.approx(0.5)


def test_a_yes_on_a_pair_switched_off_since_the_request_is_refused(env):
    """A brake (or the administrator) switched the pair off while the request waited: the Yes sends nothing."""
    env.complete_risk()
    pending = _pending(env)
    env.engine._pause_strategy("quiet_range", "EURUSD", "3 losing trades in a row", "strategy_paused_losses")
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and "switched off since the request" in ack.message
    assert env.broker.sent == [] and env.engine.modes.mode is Mode.APPROVE
    assert env.repo.get_signal(pending["signal_id"]).status == "rejected"
    assert env.bus.pending_approvals() == []  # the request is used up


def test_a_spread_pause_is_named_before_a_price_drift_on_every_path(env, monkeypatch):
    env.complete_risk()
    pending = _pending(env)
    env.engine._spread_paused["EURUSD"] = env.clock.now()
    _shift_market(env, monkeypatch, -0.0010)  # also drifted too far
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and "entries paused" in ack.message and env.broker.sent == []


def _setup(env) -> Signal:
    t = env.client.tick("EURUSD")
    entry = t.price_for(Side.BUY)
    return Signal("quiet_range", "EURUSD", Side.BUY, round(entry, 5), round(entry - 0.0020, 5),
                  round(entry + 0.0020, 5), "confirmed setup", env.clock.now(), env.clock.now() + timedelta(hours=1), 1)


def test_a_confirmed_setup_and_a_manual_trade_respect_a_client_accounts_instruments(env):
    """Take setup and /trade used to skip the offered-pairs check that the Yes and the signal feed have."""
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.engine.offered = {"GBPUSD"}  # a client account whose administrator offers GBPUSD only
    ok, msg = env.engine.take_signal(_setup(env), "client")
    assert not ok and "not offered" in msg
    ack = env.engine.handle_command(cmd("manual_trade", symbol="EURUSD", side="buy"))
    assert not ack.ok and "not offered" in ack.message
    assert env.broker.sent == [] and env.engine.modes.mode is Mode.AUTO


def test_a_confirmed_setup_still_trades_on_the_owners_account(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    sig = _setup(env)
    ok, msg = env.engine.take_signal(sig, "owner")
    assert ok and "sent" in msg, msg
    (req,) = [r for r in env.broker.sent if r.action is OrderAction.OPEN]
    assert req.sl == sig.sl and req.tp == sig.tp and req.volume == pytest.approx(0.5)


def test_a_failed_order_says_why_instead_of_pointing_at_the_errors_page(env):
    from bot import retcodes as rc

    env.complete_risk()
    pending = _pending(env)
    env.broker.fail_next(rc.NO_MONEY)
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and ack.message.startswith("order failed: ") and "NO_MONEY" in ack.message
    assert "see errors" not in ack.message
