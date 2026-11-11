"""FR-54: the shared confirm rule and its wording (bot/commands.py), and the pending-confirm store on the bus."""

from __future__ import annotations

import fakeredis
import pytest

from bot import bus as bus_mod
from bot import commands
from bot.bus import Bus, CommandType


@pytest.mark.parametrize(("command", "args", "mode", "expected"), [
    # adds risk or closes trades: Confirm
    ("set_mode", {"mode": "auto"}, "approve", True),
    ("set_mode", {"mode": "auto"}, "off", True),
    ("set_mode", {"mode": "auto"}, None, True),  # mode unknown: ask
    ("set_mode", {"mode": "AUTO"}, "watch", True),
    ("stop", {"close_positions": True}, "auto", True),
    ("close_all", {}, "auto", True),
    ("manual_trade", {"symbol": "EURUSD", "side": "buy"}, "approve", True),
    ("execute_setup", {"setup_id": "abc"}, "auto", True),
    # only reduces risk, or every trade still asks: instant
    ("set_mode", {"mode": "auto"}, "auto", False),  # already there
    ("set_mode", {"mode": "off"}, "auto", False),
    ("set_mode", {"mode": "watch"}, "auto", False),
    ("set_mode", {"mode": "approve"}, "off", False),
    ("stop", {"close_positions": False}, "auto", False),
    ("stop", {}, "auto", False),
    ("approve", {"signal_id": "x"}, "approve", False),
    ("reject", {"signal_id": "x"}, "approve", False),
    ("set_switch", {"strategy": "s", "symbol": "EURUSD", "enabled": True}, "auto", False),
    ("reload_config", {}, "auto", False),
    ("nonsense", {}, "auto", False),
])
def test_the_confirm_rule(command, args, mode, expected):
    assert commands.needs_confirm(command, args, mode) is expected
    if command != "nonsense":
        assert commands.needs_confirm(CommandType(command), args, mode) is expected


def test_the_questions_say_what_will_happen():
    state = {"mode": "auto", "account": {"trade_mode": "demo"},
             "positions": [{"ours": True}, {"ours": True}, {"ours": False}]}
    assert commands.confirm_question("set_mode", {"mode": "auto"}, state).startswith("Switch to AUTO?")
    assert "LIVE" not in commands.confirm_question("set_mode", {"mode": "auto"}, state)
    live = {**state, "account": {"trade_mode": "real"}}
    assert "LIVE: real money" in commands.confirm_question("set_mode", {"mode": "auto"}, live)
    q = commands.confirm_question("close_all", {}, state)
    assert "all 2 bot trades" in q and "The mode stays AUTO." in q  # the manual position is not counted
    assert commands.confirm_question("stop", {"close_positions": True}, state) == \
        "Stop trading (mode OFF) and close all 2 bot trades now at market?"
    one = {**state, "positions": [{"ours": True}]}
    assert "the 1 bot trade" in commands.confirm_question("close_all", {}, one)
    assert "all bot trades" in commands.confirm_question("close_all", {}, None)  # state unknown
    q = commands.confirm_question("manual_trade", {"symbol": "eurusd", "side": "buy"}, {"mode": "approve"})
    assert "BUY EURUSD at market" in q and "asks Yes or No" in q
    q = commands.confirm_question("execute_setup", {"strategy": "order_block", "side": "sell", "symbol": "XAUUSD"},
                                  state)
    assert q.startswith("Take order block SELL XAUUSD?") and "only if the rules still signal" in q


def test_labels():
    assert commands.label("set_mode", {"mode": "auto"}) == "Switch to AUTO"
    assert commands.label("close_all") == "Close all trades"
    assert commands.label("stop", {"close_positions": True}) == "Stop and close all trades"
    assert commands.label(CommandType.STOP, {}) == "Stop"


def test_a_parked_confirm_is_claimed_once_and_expires(monkeypatch):
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    bus.put_confirm("tok1", {"kind": "command", "user_id": 7}, 300)
    first = bus.take_confirm("tok1")
    assert first["kind"] == "command" and first["user_id"] == 7
    assert bus.take_confirm("tok1") is None  # a double tap

    bus.put_confirm("tok2", {"kind": "command"}, 300)
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + 301)
    assert bus.take_confirm("tok2") is None  # too late


def test_parked_confirms_are_per_account():
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    bus.for_account(2).put_confirm("tok", {"kind": "command"}, 300)
    assert bus.take_confirm("tok") is None  # the owner's namespace does not see account 2's
    assert bus.for_account(2).take_confirm("tok") is not None


def test_commands_that_send_or_close_orders_get_longer_to_answer():
    assert commands.timeout_for("set_mode", {"mode": "auto"}) == 10.0
    assert commands.timeout_for("stop", {"close_positions": False}) == 10.0
    assert commands.timeout_for("stop", {"close_positions": True}) == 30.0
    assert commands.timeout_for(CommandType.CLOSE_ALL) == 30.0 and commands.timeout_for("approve") == 20.0
    assert commands.timeout_for("manual_trade") == 30.0 and commands.timeout_for("execute_setup") == 30.0
    assert commands.timeout_for("nonsense") == 10.0


def test_resume_is_offered_only_after_a_restart_for_the_last_chosen_mode_and_for_twelve_hours():
    from datetime import UTC, datetime

    at = datetime(2026, 11, 11, 6, 0, tzinfo=UTC)
    boot = {"mode": "off", "off_reason": {"source": "boot", "forced": True, "at": at.isoformat()}}
    now = at.timestamp() + 600
    offer = commands.resume_offer(boot, {"mode": "auto"}, now)
    assert offer == {"mode": "auto", "since": at.isoformat(), "valid_until": "2026-11-11T18:00:00+00:00"}
    assert commands.resume_offer(boot, {"mode": "watch"}, now)["mode"] == "watch"
    assert commands.resume_offer(boot, {"mode": "off"}, now) is None  # they had stopped it themselves
    assert commands.resume_offer(boot, None, now) is None and commands.resume_offer(None, {"mode": "auto"}, now) is None
    assert commands.resume_offer(boot, {"mode": "auto"}, at.timestamp() + commands.RESUME_VALID_S + 1) is None
    limit = {"mode": "off", "off_reason": {"source": "bot", "forced": True, "at": at.isoformat(),
                                           "reason": "daily loss 3.2% >= limit 3%"}}
    assert commands.resume_offer(limit, {"mode": "auto"}, now) is None  # a limit: the reason, never a Resume
    assert commands.resume_offer({**boot, "mode": "watch"}, {"mode": "auto"}, now) is None  # already trading again
