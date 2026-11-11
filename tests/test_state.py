"""FR-55: what the bot publishes about itself so every surface can answer "why is it Off?", and configs that reach
every bot by themselves within a minute of being saved."""

from __future__ import annotations

from datetime import datetime, timedelta

import fakeredis

from bot import retcodes as rc
from bot.bus import Bus
from bot.domain import Mode
from bot.engine import Engine
from bot.mt5_client import MT5Client
from db.repo import Repo
from tests import test_engine
from tests.test_engine import OneShot, _closed_bot_trade, cmd

env = test_engine.env  # the engine test environment (fixture)


def state(env) -> dict:
    env.engine.publish_state(force=True)
    return env.bus.read_state()


def test_after_a_start_the_state_says_it_restarted_and_what_was_in_force_before(env, settings):
    s = state(env)
    assert s["mode"] == "off" and s["off_reason"]["source"] == "boot" and s["off_reason"]["forced"] is True
    assert s["off_reason"]["before_restart"] is None  # the very first start
    assert datetime.fromisoformat(s["published_at"]).tzinfo is not None and s["ts"] > 0
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto", reason="trusting it"))
    assert state(env)["off_reason"] is None  # trading: nothing to explain
    eng2 = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), env.repo, env.bus,
                  strategies={"quiet_range": OneShot()}, wall=env.wall, order_sleep=lambda s: None)
    eng2.boot(connect_attempts=1)
    why = env.bus.read_state()["off_reason"]
    assert why["source"] == "boot" and why["from"] == "auto"
    assert why["before_restart"]["to"] == "auto" and why["before_restart"]["by"] == "owner"
    assert why["before_restart"]["reason"] == "trusting it"


def test_a_limit_breach_is_published_as_forced_with_its_reason(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    _closed_bot_trade(env.repo, env.clock.now(), -400.0)  # 4% lost today, the limit is 3%
    env.engine._pnl_cache = None
    env.tick()
    why = state(env)["off_reason"]
    assert env.engine.modes.mode is Mode.OFF
    assert why["forced"] is True and why["by"] == "system" and "daily loss" in why["reason"] and why["from"] == "auto"
    assert why["before_restart"] is None


def test_an_administrators_stop_is_published_as_their_own_choice(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="watch"))
    env.engine.handle_command(cmd("stop", close_positions=False, reason="going to bed"))
    why = state(env)["off_reason"]
    assert why["forced"] is False and why["by"] == "owner" and why["source"] == "test"
    assert why["reason"] == "going to bed"
    rows = env.repo.mode_changes()
    assert [(r.from_mode, r.to_mode) for r in rows[:2]] == [("watch", "off"), ("off", "watch")]  # still one row each


def test_open_trades_managed_in_off_and_a_close_that_keeps_failing_are_published(env):
    env.strat.dist = 0.0500
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    (trade,) = env.repo.open_trades("live")
    assert state(env)["managing_in_off"] is None and state(env)["close_retrying"] == []
    env.engine.handle_command(cmd("stop", close_positions=False))
    env.tick()
    managing = state(env)["managing_in_off"]
    assert managing["positions"] == 1
    assert datetime.fromisoformat(managing["next_time_exit"]) == trade.expires_at
    env.repo.update_trade(trade.id, expires_at=env.clock.now() - timedelta(minutes=1))
    env.broker.fail_next(rc.NO_MONEY, times=10)
    env.wall.t += 1.0
    env.engine.manage_positions(env.clock.now())
    (retry,) = state(env)["close_retrying"]
    assert retry["kind"] == "close" and retry["attempts"] == 1 and "NO_MONEY" in retry["last_error"]
    assert "time exit of EURUSD" in retry["what"] and retry["next_try_in_s"] >= 0


# ------------------------------------------------------------------ configs reach every bot (the reload poll)


def _save_new_version(repo, name: str) -> int:
    data = repo.active_config(name)[1]
    return repo.save_config(name, {k: v for k, v in data.items() if k != "version"}, "owner", "a new version")


def test_active_versions_is_one_row_per_config(env):
    v = env.repo.active_versions()
    assert v["risk"] == env.repo.active_config("risk")[0] and v["quiet_range"] == 1
    _save_new_version(env.repo, "quiet_range")
    assert env.repo.active_versions()["quiet_range"] == 2


def test_a_saved_config_is_loaded_by_itself_within_a_minute_and_only_once(env):
    eng = env.engine
    env.wall.t += 61
    assert eng.refresh_configs() is False  # nothing new
    new = _save_new_version(env.repo, "quiet_range")
    assert eng.refresh_configs() is False  # looked less than a minute ago
    env.wall.t += 61
    assert eng.refresh_configs() is True and eng.strat_cfgs["quiet_range"].version == new
    assert env.repo.audit_log(action="config_reloaded")[0].details == {"versions": {"quiet_range": new}}
    env.wall.t += 61
    assert eng.refresh_configs() is False and len(env.repo.audit_log(action="config_reloaded")) == 1


def test_a_newly_incomplete_risk_config_falls_back_to_off_on_the_next_look(env, risk_cfg_complete):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    data = risk_cfg_complete.model_dump()
    data["symbols"] = {}  # the spread caps are gone
    env.repo.save_config("risk", data, "owner")
    env.wall.t += 61
    env.tick(wall_s=0)
    assert env.engine.modes.mode is Mode.OFF
    assert "risk settings not set" in env.bus.read_state()["off_reason"]["reason"]


def test_the_signal_engine_loads_a_new_version_too(settings, clock, broker):
    from bot.signal_engine import SignalEngine

    repo = Repo("sqlite://")
    repo.create_all()
    wall = test_engine.Wall()
    eng = SignalEngine(settings, MT5Client(broker, sleep=lambda s: None), repo,
                       Bus(fakeredis.FakeRedis(decode_responses=True), "central"),
                       strategies={"quiet_range": OneShot()}, wall=wall, order_sleep=lambda s: None)
    eng.boot(connect_attempts=1)
    assert eng.bus.read_state()["off_reason"]["source"] == "boot"
    new = _save_new_version(repo, "quiet_range")
    wall.t += 61
    eng.step()
    assert eng.strat_cfgs["quiet_range"].version == new
