"""Trade plan for the level-based engines (breakout, volume profile) and the latest decision per strategy/symbol:
what the bot is waiting for, visible in /plan, the state and the Telegram assistant."""

from datetime import timedelta

import fakeredis
import pandas as pd

from bot.alerts import format_levels_item
from bot.bus import Bus
from bot.config import load_strategy_config
from bot.domain import Mode
from bot.engine import Engine
from bot.mt5_client import MT5Client
from bot.reporting.charts import setup_png
from bot.strategies import SessionBreakout, VolumeProfile
from db.repo import Repo
from tests.conftest import FIXTURE_CONFIG
from tests.test_price_action import DAY, br_cfg, breakout_bars
from tests.test_volume_profile import DAY1, breakout_day, cfg, day1, frame, levels


def test_breakout_plan_shows_the_range_triggers_and_window(client):
    bars = breakout_bars(1.2712)  # the 07:00 UTC candle has just closed: the entry window is open
    plan = SessionBreakout().plan_levels(bars, br_cfg(), "GBPUSD", client.spec("GBPUSD"))
    text = "\n".join(plan["lines"])
    rng = bars[(bars.index >= DAY) & (bars.index < DAY + timedelta(hours=7))]
    assert plan["levels"]["range high"] == rng["high"].max() and plan["levels"]["range low"] == rng["low"].min()
    assert plan["levels"]["buy above"] > plan["levels"]["range high"] > plan["levels"]["range low"]
    assert "Asian range" in text and "Buy on a close above" in text and "OPEN NOW" in text
    assert "Stop at the range middle" in text and "1.5R" in text


def test_breakout_plan_after_the_window_and_with_filters(client):
    bars = breakout_bars(1.2712)
    late = pd.concat([bars, bars.iloc[-1:].set_index(bars.index[-1:] + timedelta(hours=5))])  # 12:00 UTC
    plan = SessionBreakout().plan_levels(late, br_cfg(trend_filter="ema", max_range_atr=0.5), "GBPUSD",
                                         client.spec("GBPUSD"))
    text = "\n".join(plan["lines"])
    assert "closed for today" in text and "wider than 0.5 ATR" in text


def test_volume_profile_plan_names_the_levels_and_live_setups(client):
    rows1 = day1(1.1001)  # previous session closed inside its value area
    vah = levels(rows1)["vah"]
    bars = pd.concat([frame(rows1, DAY1), frame(breakout_day(vah, 400)[:30], DAY1 + timedelta(days=1))])
    plan = VolumeProfile().plan_levels(bars, cfg(), "EURUSD", client.spec("EURUSD"))
    text = "\n".join(plan["lines"])
    assert set(plan["levels"]) == {"VAH", "POC", "VAL"}
    assert "closed inside its value area" in text and "VAH has been broken this session" in text
    assert "POC bounce: not this session" in text and "Value-area reversal: after a close" in text


def test_volume_profile_plan_only_lists_configured_setups(client):
    rows1 = day1(1.1025)  # closed above: a POC bounce is possible, a reversal is not
    bars = pd.concat([frame(rows1, DAY1), frame([(1.1025, 1.1027, 1.1023, 1.1025, 100)] * 30,
                                                DAY1 + timedelta(days=1))])
    plan = VolumeProfile().plan_levels(bars, cfg(setups=["breakout", "poc_bounce"]), "EURUSD", client.spec("EURUSD"))
    text = "\n".join(plan["lines"])
    assert "POC bounce: buy the first dip" in text and "Value-area reversal" not in text


def test_engine_records_each_check_and_plans_level_engines(settings, broker, clock, risk_cfg_complete):
    repo = Repo("sqlite://")
    repo.create_all()
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    client = MT5Client(broker, sleep=lambda s: None)
    eng = Engine(settings, client, repo, bus, order_sleep=lambda s: None)
    eng.boot(connect_attempts=1)
    repo.save_config("risk", risk_cfg_complete.model_dump(), "owner")
    sb = load_strategy_config("session_breakout", FIXTURE_CONFIG).model_dump()
    repo.save_config("session_breakout", {**sb, "symbols": ["EURUSD"]}, "owner")
    eng.load_configs()
    eng.modes.request(Mode.WATCH, "owner", "test")
    for _ in range(3):
        clock.advance(15 * 60)
        eng.wall = lambda: 10_000.0 + clock.now().timestamp()
        eng.step()
    eng.publish_state(force=True)
    decisions = bus.read_state()["decisions"]
    assert "session_breakout:EURUSD" in decisions and decisions["session_breakout:EURUSD"]["reason"]
    (item,) = eng.publish_plan("requested")
    assert item["kind"] == "levels" and item["strategy"] == "session_breakout" and item["lines"]
    assert item["last_decision"] == decisions["session_breakout:EURUSD"]
    text = format_levels_item(item, "requested")
    assert text.startswith("📋 TRADE PLAN - EURUSD") and "Last check" in text
    png = setup_png(item["chart"], "levels", lines=item["levels"])
    assert png[:4] == b"\x89PNG"
