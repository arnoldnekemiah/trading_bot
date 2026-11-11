"""FR-55: a setup from an analysis is taken by its id. "Take" trades exactly the setup that was shown, once, and only
while it still stands; it used to re-run the rules at tap time under a symbol and strategy, so a late tap could trade
a different setup and two taps could send two orders."""

from __future__ import annotations

import fakeredis
import pytest

from bot import bus as bus_mod
from bot.bus import Bus
from bot.domain import Mode, OrderAction, Side
from bot.engine import Engine
from bot.mt5_client import MT5Client
from tests import test_engine
from tests.test_analysis import Always
from tests.test_engine import cmd

env = test_engine.env  # the engine test environment (fixture)


@pytest.fixture
def auto(env):
    env.engine.strategies["quiet_range"] = Always()
    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    return env


def analyse(env) -> dict:
    ack = env.engine.handle_command(cmd("analyze", symbol="EURUSD"))
    assert ack.ok, ack.message
    (s,) = ack.data["strategies"]
    return s["signal"]


def take(env, setup_id):
    return env.engine.handle_command(cmd("execute_setup", setup_id=setup_id))


def test_the_bus_keeps_a_setup_until_it_is_taken_or_expires(monkeypatch):
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    bus.put_setup("abc", {"symbol": "EURUSD", "side": "buy"}, 300)
    assert bus.peek_setup("abc")["symbol"] == "EURUSD" and bus.peek_setup("abc") is not None  # a look keeps it
    assert bus.for_account(2).peek_setup("abc") is None  # each account's own
    assert bus.take_setup("abc")["side"] == "buy" and bus.take_setup("abc") is None  # once
    assert bus.take_setup("") is None
    bus.put_setup("late", {"symbol": "EURUSD"}, 300)
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + 301)
    assert bus.take_setup("late") is None
    assert bus.claim_setup_candle("s:EURUSD:t", 60) and not bus.claim_setup_candle("s:EURUSD:t", 60)
    bus.release_setup_candle("s:EURUSD:t")
    assert bus.claim_setup_candle("s:EURUSD:t", 60)


def test_an_analysis_gives_each_setup_an_id_and_says_how_long_it_stands(auto):
    sig = analyse(auto)
    assert sig["tradable"] is True and len(sig["setup_id"]) == 12 and sig["expires_in"] == 300
    kept = auto.bus.peek_setup(sig["setup_id"])
    assert (kept["side"], kept["entry"], kept["sl"], kept["tp"]) == ("buy", sig["entry"], sig["sl"], sig["tp"])
    assert kept["candle_utc"] == sig["candle_utc"] and kept["config_version"] == 1
    assert auto.repo.signals() == [] and auto.broker.sent == []  # an analysis places nothing


def test_take_trades_the_levels_that_were_shown_under_the_setups_id(auto):
    sig = analyse(auto)
    ack = take(auto, sig["setup_id"])
    assert ack.ok and ack.data == {"code": "sent", "setup_id": sig["setup_id"], "signal_id": sig["setup_id"],
                                   "mode": "auto"}
    (req,) = [r for r in auto.broker.sent if r.action is OrderAction.OPEN]
    assert req.sl == sig["sl"] and req.tp == sig["tp"]
    (trade,) = auto.repo.open_trades("live")
    assert trade.signal_id == sig["setup_id"]


def test_a_double_tap_opens_one_position(auto):
    sid = analyse(auto)["setup_id"]
    first, second = take(auto, sid), take(auto, sid)
    assert first.ok and not second.ok and second.data["code"] == "gone"
    assert len([r for r in auto.broker.sent if r.action is OrderAction.OPEN]) == 1


def test_a_second_analysis_of_the_same_candle_cannot_be_taken_twice(auto):
    """Two analyses of one candle are two ids for the same trade."""
    one, two = analyse(auto)["setup_id"], analyse(auto)["setup_id"]
    assert one != two
    assert take(auto, one).ok
    again = take(auto, two)
    assert not again.ok and again.data["code"] == "taken"
    assert len(auto.repo.open_trades("live")) == 1


def test_a_setup_does_not_survive_its_expiry(auto, monkeypatch):
    sid = analyse(auto)["setup_id"]
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + 301)
    ack = take(auto, sid)
    assert not ack.ok and ack.data["code"] == "gone" and "analyse again" in ack.message and auto.broker.sent == []


def test_a_setup_does_not_survive_a_restart(auto, settings):
    sid = analyse(auto)["setup_id"]
    eng2 = Engine(settings, MT5Client(auto.broker, sleep=lambda s: None), auto.repo, auto.bus,
                  strategies={"quiet_range": Always()}, wall=auto.wall, order_sleep=lambda s: None)
    eng2.boot(connect_attempts=1)
    eng2.handle_command(cmd("set_mode", mode="auto"))
    ack = eng2.handle_command(cmd("execute_setup", setup_id=sid))
    assert not ack.ok and ack.data["code"] == "gone" and auto.broker.sent == []


def test_a_setup_does_not_survive_a_change_of_the_strategys_settings(auto):
    sid = analyse(auto)["setup_id"]
    data = auto.repo.active_config("quiet_range")[1]
    auto.repo.save_config("quiet_range", {k: v for k, v in data.items() if k != "version"}, "owner")
    auto.engine.load_configs()
    ack = take(auto, sid)
    assert not ack.ok and ack.data["code"] == "config_changed" and auto.broker.sent == []


def test_a_new_candle_ends_the_setup_even_when_the_rules_now_signal_the_other_side(auto):
    """The old command would have sold here: the opposite of what was shown."""
    sid = analyse(auto)["setup_id"]
    auto.engine.strategies["quiet_range"] = Always(side=Side.SELL)
    auto.clock.advance(5 * 60)  # the next M5 candle closes
    ack = take(auto, sid)
    assert not ack.ok and ack.data["code"] == "stale_candle" and "new M5 candle" in ack.message
    assert auto.broker.sent == []


def test_the_rules_signalling_the_other_side_on_the_same_candle_end_it_too(auto):
    sid = analyse(auto)["setup_id"]
    auto.engine.strategies["quiet_range"] = Always(side=Side.SELL)
    ack = take(auto, sid)
    assert not ack.ok and ack.data["code"] == "no_signal" and auto.broker.sent == []


def test_off_refuses_without_using_the_setup_up(env):
    env.engine.strategies["quiet_range"] = Always()
    env.complete_risk()
    sid = analyse(env)["setup_id"]
    ack = take(env, sid)
    assert not ack.ok and ack.data["code"] == "mode" and env.engine.modes.mode is Mode.OFF
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    assert take(env, sid).ok  # the same setup, still standing


def test_a_setup_the_risk_check_blocks_can_be_tried_again_from_a_fresh_analysis(auto, monkeypatch):
    sid = analyse(auto)["setup_id"]
    auto.engine._spread_paused["EURUSD"] = auto.clock.now()
    ack = take(auto, sid)
    assert not ack.ok and ack.data["code"] == "blocked" and "entries paused" in ack.message
    auto.engine._spread_paused.clear()
    assert take(auto, analyse(auto)["setup_id"]).ok  # the candle was released: nothing had been sent


def test_the_signal_engine_and_crypto_get_no_setup_id(auto):
    from dataclasses import replace

    from bot.instruments import NO_CRYPTO
    from bot.signal_engine import SignalEngine

    assert SignalEngine._store_setup(auto.engine, None, None, None, True) == {
        "tradable": False, "not_tradable": "the signal engine places no orders"}
    # a crypto pair is never traded from a confirmed setup (FR-42, FR-52): shown, with no id to take
    ack = auto.engine.handle_command(cmd("analyze", symbol="EURUSD"))
    kept = auto.bus.peek_setup(ack.data["strategies"][0]["signal"]["setup_id"])
    eurusd = auto.engine._strategy_view("quiet_range", auto.engine.strat_cfgs["quiet_range"], "EURUSD",
                                        auto.client.spec("EURUSD"), auto.client.tick("EURUSD"),
                                        auto.engine.now())
    _, signal, bars = eurusd
    btc = replace(signal, symbol="BTCUSD")
    out = auto.engine._store_setup(btc, auto.engine.strat_cfgs["quiet_range"], bars, True)
    assert out == {"tradable": False, "not_tradable": NO_CRYPTO} and auto.bus.peek_setup(btc.id) is None
    assert kept is not None
