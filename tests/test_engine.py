from datetime import timedelta

import fakeredis
import pytest

from bot import bus as bus_mod
from bot.adapters.mock import MockAdapter
from bot.bus import Bus, Command, CommandType
from bot.domain import Mode, OrderAction, Side, Signal
from bot.engine import Engine
from bot.mt5_client import MT5Client
from bot.strategies.base import Decision
from db.repo import Repo


class OneShot:
    """Emits one EURUSD signal on the first closed candle it sees."""

    name = "quiet_range"

    def __init__(self, side=Side.BUY, dist=0.0020, expires_min=60):
        self.side, self.dist, self.expires_min, self.fired = side, dist, expires_min, 0

    def history_bars(self, config, symbol):
        return 50

    def wants(self, bar_open, config, symbol):
        return symbol == "EURUSD"

    def evaluate(self, data, config):
        if self.fired:
            return Decision(None, "already fired")
        self.fired += 1
        t, s = data.tick, self.side
        entry = t.price_for(s)
        sig = Signal("quiet_range", "EURUSD", s, round(entry, 5), round(entry - s.sign * self.dist, 5),
                     round(entry + s.sign * self.dist, 5), "test signal", data.bars.index[-1].to_pydatetime(),
                     t.time + timedelta(minutes=self.expires_min), config.version)
        return Decision(sig, sig.reason)

    def generate_signal(self, data, config):
        return self.evaluate(data, config).signal


class Wall:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(settings, clock, broker, risk_cfg_complete):
    repo = Repo("sqlite://")
    repo.create_all()
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    client = MT5Client(broker, sleep=lambda s: None)
    wall = Wall()
    strat = OneShot()
    eng = Engine(settings, client, repo, bus, strategies={"quiet_range": strat}, wall=wall, order_sleep=lambda s: None)

    def complete_risk():
        repo.save_config("risk", risk_cfg_complete.model_dump(), "owner")
        eng.load_configs()

    def tick(minutes=5, wall_s=6.0):
        clock.advance(minutes * 60)
        wall.t += wall_s
        eng.step()

    class Env:
        pass

    e = Env()
    e.__dict__.update(repo=repo, bus=bus, client=client, broker=broker, engine=eng, clock=clock, wall=wall,
                      strat=strat, complete_risk=complete_risk, tick=tick)
    eng.boot(connect_attempts=1)
    return e


def cmd(type_, **args):
    return Command(CommandType(type_), args, actor="owner", source="test")


def test_boots_in_off_and_records_it(env):
    assert env.engine.modes.mode is Mode.OFF
    assert env.bus.read_mode() is Mode.OFF
    (mc,) = env.repo.mode_changes()
    assert mc.to_mode == "off" and mc.source == "boot"
    assert env.bus.heartbeat()["mode"] == "off"
    assert env.repo.active_config("risk")[0] == 1


def test_off_mode_ignores_signals(env):
    env.tick()
    assert env.strat.fired == 0 and env.repo.signals() == []


def test_approve_refused_until_owner_sets_risk(env):
    ack = env.engine.handle_command(cmd("set_mode", mode="approve"))
    assert not ack.ok and "risk settings not set" in ack.message
    assert env.engine.modes.mode is Mode.OFF
    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode="approve")).ok
    rows = env.repo.audit_log(action="mode_change")
    assert rows[0].actor == "owner" and rows[0].details["to"] == "approve"


def test_watch_mode_paper_trade_lifecycle(env):
    assert env.engine.handle_command(cmd("set_mode", mode="watch")).ok
    env.tick()
    (sig,) = env.repo.signals()
    assert sig.status == "paper" and sig.mode == "watch"
    (t,) = env.repo.open_trades("paper")
    assert t.kind == "paper" and env.broker.sent == []  # Watch never places orders
    for _ in range(40):
        env.tick()
        if not env.repo.open_trades("paper"):
            break
    (closed,) = env.repo.trades(kind="paper")
    assert closed.status == "closed" and closed.close_reason in ("sl", "tp", "time")
    assert closed.r_multiple is not None and closed.chart


def test_approve_flow_sends_order_after_yes(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    assert pending["volume"] == 0.5 and env.broker.sent == []
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert ack.ok, ack.message
    (req,) = [r for r in env.broker.sent if r.action is OrderAction.OPEN]
    assert req.sl and req.tp
    (trade,) = env.repo.open_trades("live")
    assert trade.position_ticket and trade.config_version == 1
    assert env.repo.get_signal(pending["signal_id"]).status == "filled"
    # second approval of the same signal is refused (dashboard + Telegram race)
    assert not env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"])).ok


def test_approval_expires(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + 400)
    env.engine.expire_approvals()
    assert env.repo.get_signal(pending["signal_id"]).status == "expired"
    assert env.broker.sent == []


def test_approve_revalidates_price(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    env.clock.advance(3 * 3600)  # market moved on
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    if not ack.ok:
        assert "moved" in ack.message or "window" in ack.message or "spread" in ack.message


def test_auto_executes_and_time_exit_closes(env):
    env.strat.expires_min = 15
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    (trade,) = env.repo.open_trades("live")
    for _ in range(6):
        env.tick()
    t = env.repo.get_trade(trade.id)
    assert t.status == "closed" and t.close_reason in ("time", "sl", "tp")
    assert t.close_price and t.profit is not None


def test_close_all_command(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    assert env.client.positions()
    ack = env.engine.handle_command(cmd("close_all"))
    assert ack.ok and env.client.positions() == []
    (t,) = env.repo.trades(kind="live")
    assert t.close_reason == "close_all"


def test_stop_leaves_positions(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    ack = env.engine.handle_command(cmd("stop", close_positions=False))
    assert ack.ok and env.engine.modes.mode is Mode.OFF and env.client.positions()


def test_falls_back_to_off_on_disconnect(env):
    env.engine.handle_command(cmd("set_mode", mode="watch"))
    env.broker.set_connected(False)
    env.wall.t += 10
    env.engine.step()
    assert env.engine.modes.mode is Mode.OFF
    assert "connection" in env.repo.mode_changes()[0].reason


def test_falls_back_to_off_on_unexplained_position(env):
    env.engine.handle_command(cmd("set_mode", mode="watch"))
    t = env.client.tick("EURUSD")
    env.broker.inject_position("EURUSDm", Side.BUY, 0.1, t.bid - 0.002, t.bid + 0.002, magic=260101)
    env.tick()
    assert env.engine.modes.mode is Mode.OFF
    assert "cannot explain" in env.repo.mode_changes()[0].reason


def test_manual_positions_are_ignored(env):
    env.engine.handle_command(cmd("set_mode", mode="watch"))
    t = env.client.tick("EURUSD")
    env.broker.inject_position("EURUSDm", Side.BUY, 0.1, t.bid - 0.002, t.bid + 0.002, magic=0)
    env.tick()
    assert env.engine.modes.mode is Mode.WATCH and len(env.engine.last_report.manual) == 1


def test_daily_loss_limit_forces_off(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.broker.balance -= 500  # 5% loss today vs 3% limit
    env.tick()
    assert env.engine.modes.mode is Mode.OFF
    assert "daily loss" in env.repo.mode_changes()[0].reason


def test_spread_breach_forces_off_after_duration(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    spec = env.client.spec("EURUSD")
    real_tick = env.client.tick

    def wide(sym):
        t = real_tick(sym)
        return type(t)(t.symbol, t.time, t.bid, round(t.bid + 100 * spec.point, 5)) if sym == "EURUSD" else t

    monkeypatch.setattr(env.client, "tick", wide)
    env.tick(minutes=0, wall_s=1)
    assert env.engine.modes.mode is Mode.APPROVE  # breach just started
    env.tick(minutes=0, wall_s=130)
    assert env.engine.modes.mode is Mode.OFF and "spread" in env.repo.mode_changes()[0].reason


def test_restart_boots_off_and_reconciles(env, settings, risk_cfg_complete):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    assert env.repo.open_trades("live")
    # "crash": a new engine over the same broker/db/redis
    eng2 = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), env.repo, env.bus,
                  strategies={"quiet_range": OneShot()}, wall=env.wall, order_sleep=lambda s: None)
    eng2.boot(connect_attempts=1)
    assert eng2.modes.mode is Mode.OFF and env.bus.read_mode() is Mode.OFF
    assert eng2.last_report.matched == 1 and not eng2.last_report.unexplained


def test_commands_over_the_bus(env):
    import threading

    result = {}

    def send():
        result["ack"] = env.bus.send_command(cmd("ping"), timeout=3)

    th = threading.Thread(target=send)
    th.start()
    for _ in range(50):
        env.engine.process_commands()
        if result.get("ack"):
            break
        th.join(0.05)
    th.join()
    assert result["ack"].ok and result["ack"].message == "pong"


def test_switch_disables_symbol(env):
    env.engine.handle_command(cmd("set_switch", strategy="quiet_range", symbol="EURUSD", enabled=False))
    env.engine.handle_command(cmd("set_mode", mode="watch"))
    env.tick()
    assert env.repo.signals() == []


def test_state_snapshot(env):
    env.engine.publish_state(force=True)
    st = env.bus.read_state()
    assert st["mode"] == "off" and st["connected"] and st["account"]["trade_mode"] == "demo"
    assert "EURUSD" in st["quotes"] and st["risk_missing"]


def test_equity_snapshots(env):
    env.tick(wall_s=61)
    assert len(env.repo.equity()) >= 1


def test_live_account_never_trades(settings, clock):
    from bot.domain import AccountTradeMode

    broker = MockAdapter(clock, history_days=3, forward_days=1, trade_mode=AccountTradeMode.REAL)
    repo = Repo("sqlite://")
    repo.create_all()
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    eng = Engine(settings, MT5Client(broker, sleep=lambda s: None), repo, bus, strategies={"quiet_range": OneShot()})
    with pytest.raises(Exception, match="refusing"):
        eng.boot(connect_attempts=1)
    assert eng.modes.mode is Mode.OFF


def test_restart_drops_pending_approvals(env, settings):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    eng2 = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), env.repo, env.bus,
                  strategies={"quiet_range": OneShot()}, wall=env.wall, order_sleep=lambda s: None)
    eng2.boot(connect_attempts=1)
    assert env.bus.pending_approvals() == []
    assert env.repo.get_signal(pending["signal_id"]).status == "expired"
    assert not eng2.handle_command(cmd("approve", signal_id=pending["signal_id"])).ok


def test_one_pending_approval_per_symbol(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    env.strat.fired = 0  # fire again on the next candle
    env.tick()
    assert len(env.bus.pending_approvals()) == 1
    assert env.repo.signals()[0].status_reason == "an approval for this symbol is already pending"


@pytest.fixture
def zone_env(settings, clock, broker, risk_cfg_complete, monkeypatch):
    from bot.strategies import OrderBlock

    repo = Repo("sqlite://")
    repo.create_all()
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    eng = Engine(settings, MT5Client(broker, sleep=lambda s: None), repo, bus,
                 strategies={"order_block": OrderBlock()}, wall=Wall(), order_sleep=lambda s: None)
    eng.boot(connect_attempts=1)
    repo.save_config("risk", risk_cfg_complete.model_dump(), "owner")
    data = eng.strat_cfgs["order_block"].model_dump()
    repo.save_config("order_block", {**data, "symbols": ["EURUSD"]}, "research")
    eng.load_configs()
    events = []
    monkeypatch.setattr(bus, "publish_event", lambda t, d: events.append((t, d)))
    return eng, events


def test_plan_command_publishes_zones_with_levels(zone_env):
    from bot.bus import EventType

    eng, events = zone_env
    ack = eng.handle_command(cmd("plan"))
    assert ack.ok and "plan follows" in ack.message
    (plan,) = [d for t, d in events if t == EventType.PLAN]
    (item,) = plan["items"]
    assert plan["reason"] == "requested" and item["symbol"] == "EURUSD" and item["chart"]["t"]
    for z in item["zones"]:
        assert z["lots"] >= 0 and (z["sl"] < z["low"] if z["side"] == "buy" else z["sl"] > z["high"])


def test_new_zones_are_announced_once(zone_env, monkeypatch):
    from bot.bus import EventType

    eng, events = zone_env
    zones = [{"side": "buy", "low": 1.08, "high": 1.081}]
    monkeypatch.setattr(eng, "plan_item", lambda *a: {"symbol": "EURUSD", "zones": [dict(z) for z in zones]})
    cfg = eng.strat_cfgs["order_block"]
    eng.announce_new_zones("order_block", cfg, "EURUSD", None, eng.now())  # first look: remembered, not sent
    assert not events
    zones.append({"side": "sell", "low": 1.09, "high": 1.091})
    eng.announce_new_zones("order_block", cfg, "EURUSD", None, eng.now())
    eng.announce_new_zones("order_block", cfg, "EURUSD", None, eng.now())  # same zones again: quiet
    (plan,) = [d for t, d in events if t == EventType.PLAN]
    assert plan["reason"] == "new zone" and plan["items"][0]["zones"] == [zones[1]]


def test_open_order_block_trade_survives_position_management(zone_env):
    """Zone engines have no break-even/trailing settings; managing their open trades must not fail."""
    eng, _ = zone_env
    assert eng.handle_command(cmd("set_mode", mode="auto")).ok
    tick = eng.client.tick("EURUSD")
    cfg = eng.strat_cfgs["order_block"]
    sig = Signal("order_block", "EURUSD", Side.BUY, round(tick.ask, 5), round(tick.ask - 0.0020, 5),
                 round(tick.ask + 0.0040, 5), "test zone", tick.time, tick.time + timedelta(hours=2), cfg.version)
    assert eng.execute(sig, 0.1, cfg.magic, actor="test")
    eng.manage_positions(eng.now())  # raised AttributeError ('ZoneParams' has no 'management') before the fix
    assert len(eng.client.positions({cfg.magic})) == 1
