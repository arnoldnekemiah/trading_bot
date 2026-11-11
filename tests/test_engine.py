from dataclasses import replace
from datetime import timedelta

import fakeredis
import pytest
from loguru import logger

from bot import bus as bus_mod
from bot import retcodes as rc
from bot.adapters.base import AdapterError
from bot.adapters.mock import MockAdapter
from bot.bus import Bus, Command, CommandType, EventType
from bot.domain import Mode, OrderAction, Side, Signal
from bot.engine import Engine
from bot.mt5_client import ConnectionState, MT5Client
from bot.strategies.base import Decision
from db.repo import Repo

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on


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

    def complete_risk(**overrides):
        repo.save_config("risk", {**risk_cfg_complete.model_dump(), **overrides}, "owner")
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


class Counter(OneShot):
    """Never signals; records the candles it is asked about."""

    def __init__(self):
        super().__init__()
        self.seen = []

    def evaluate(self, data, config):
        self.seen.append(data.bars.index[-1])
        return Decision(None, "checked")


def test_two_strategies_on_one_symbol_and_timeframe_each_see_every_candle(env):
    """Gold runs the breakout and order blocks on M15: one must not use up the other's new candle."""
    eng = env.engine
    env.complete_risk()
    assert eng.handle_command(cmd("set_mode", mode="watch")).ok
    first, second = Counter(), Counter()
    eng.strategies.update(quiet_range=first, order_block=second)
    eng.strat_cfgs["order_block"] = eng.strat_cfgs["quiet_range"].model_copy(update={"name": "order_block"})
    env.tick()  # order_block's first look: the candle that just closed is within the catch-up window (FR-46)
    for _ in range(3):
        env.tick()
    assert len(second.seen) == 4 and second.seen == first.seen[-4:]
    assert {"quiet_range:EURUSD", "order_block:EURUSD"} <= set(eng._decisions)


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
    assert t.risk_config_version == 1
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
    assert trade.risk_config_version == 2  # complete_risk() saved risk v2 (NFR-10)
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


def _shift_market(env, monkeypatch, shift: float):
    """Move the mock's quotes by `shift` (both the bot's ticks and the broker's fills see it)."""
    real = env.broker.tick

    def moved(name):
        t = real(name)
        return replace(t, bid=round(t.bid + shift, 5), ask=round(t.ask + shift, 5))

    monkeypatch.setattr(env.broker, "tick", moved)


def _shift_bars(env, monkeypatch, shift: float):
    """Move the mock's M1 bars by `shift` too (stop management reads closed M1 bars, FR-56)."""
    real = env.broker.bars_range

    def moved(name, timeframe, start, end):
        bars = real(name, timeframe, start, end)
        for col in ("open", "high", "low", "close"):
            bars[col] = (bars[col] + shift).round(5)
        return bars

    monkeypatch.setattr(env.broker, "bars_range", moved)


def test_approve_revalidates_price(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    _shift_market(env, monkeypatch, -0.0010)  # half the stop distance (20 pips) towards the stop: too far
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and "moved" in ack.message
    assert env.repo.get_signal(pending["signal_id"]).status == "rejected" and env.broker.sent == []


def test_approve_sizes_on_current_price(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    assert pending["volume"] == 0.5  # 1% of 10,000 over a 20-pip stop
    _shift_market(env, monkeypatch, -0.0004)  # 0.2R towards the stop: allowed, but the stop is now 16 pips
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert ack.ok, ack.message
    (req,) = [r for r in env.broker.sent if r.action is OrderAction.OPEN]
    assert req.sl == pending["sl"] and req.tp == pending["tp"]  # the approved levels
    assert req.price == pytest.approx(pending["entry"] - 0.0004)  # requested at the price of now
    assert req.volume == pytest.approx(0.62)  # 100 / (16 pips) rounded down to the step: the approved 1% risk
    (trade,) = env.repo.open_trades("live")
    assert trade.requested_price == pytest.approx(req.price)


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


def _closed_bot_trade(repo, when, profit, symbol="GBPUSD"):
    tid = repo.open_trade(kind="live", strategy="quiet_range", config_version=1, symbol=symbol, side="buy", magic=1,
                          volume=1.0, open_time=when - timedelta(hours=1), open_price=1.27, sl=1.26, tp=1.29,
                          initial_sl=1.26)
    repo.close_trade(tid, close_time=when, close_price=1.26, close_reason="sl", profit=profit, commission=0.0,
                     swap=0.0, r_multiple=-1.0)


def test_daily_loss_limit_counts_only_the_bots_own_losses(env):
    env.complete_risk()  # 3% daily loss limit
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.broker.balance -= 500  # a manual loss or a withdrawal: 5% of the account, but not the bot's
    env.tick()
    assert env.engine.modes.mode is Mode.AUTO
    _closed_bot_trade(env.repo, env.clock.now() - timedelta(minutes=10), -400.0)  # the bot lost 4% today
    env.engine._pnl_cache = None
    env.tick()
    assert env.engine.modes.mode is Mode.OFF
    assert "daily loss" in env.repo.mode_changes()[0].reason


def test_a_smaller_account_does_not_turn_old_bot_losses_into_a_drawdown(env):
    """30 Oct 2026: 118 USD lost on the 10,000 USD demo read as a 54% drawdown on the new ~100 USD demo. Each bot
    trade now counts against the equity it was sized on, so the switch alone never trips the 10% limit."""
    long_ago = env.clock.now() - timedelta(days=3)
    env.repo.add_equity(balance=10_000.0, equity=10_000.0, margin=0.0, free_margin=10_000.0, open_positions=0,
                        mode="auto", time=long_ago)
    _closed_bot_trade(env.repo, long_ago + timedelta(days=1), -118.0)
    env.broker.balance = 99.85
    env.complete_risk()  # 10% max drawdown, no drawdown_peak_since
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    env.tick()
    assert env.engine.modes.mode is Mode.AUTO
    st = env.engine.account_state(env.clock.now())
    assert st.bot_drawdown >= 118.0 and st.drawdown_pct < 2.0
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok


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


def test_spread_guard_ignores_closed_markets_and_pairs_that_are_not_activated(env, monkeypatch):
    """31 Oct 2026: a client account fell back to Off 22 times on the stale spreads of closed EURUSD/GBPUSD."""
    import bot.engine as engine_mod

    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    spec = env.client.spec("EURUSD")
    real_tick = env.client.tick

    def wide(sym):
        t = real_tick(sym)
        return type(t)(t.symbol, t.time, t.bid, round(t.bid + 100 * spec.point, 5)) if sym == "EURUSD" else t

    def breach_window():
        env.tick(minutes=0, wall_s=1)
        env.tick(minutes=0, wall_s=130)

    monkeypatch.setattr(env.client, "tick", wide)
    monkeypatch.setattr(engine_mod, "forex_open", lambda now: False)  # the weekend: forex is closed
    breach_window()
    assert env.engine.modes.mode is Mode.APPROVE
    monkeypatch.setattr(engine_mod, "forex_open", lambda now: True)
    env.engine.offered = {"BTCUSD"}  # a client account: EURUSD is not offered to it
    breach_window()
    assert env.engine.modes.mode is Mode.APPROVE
    env.engine.offered = None
    env.bus.set_switch("quiet_range", "EURUSD", False)  # switched off: not activated
    breach_window()
    assert env.engine.modes.mode is Mode.APPROVE
    env.bus.set_switch("quiet_range", "EURUSD", True)  # activated, market open: the guard still applies
    breach_window()
    assert env.engine.modes.mode is Mode.OFF and "EURUSD spread" in env.repo.mode_changes()[0].reason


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


def test_failed_order_marks_signal_failed_and_keeps_mode(env):
    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    env.broker.fail_next(rc.NO_MONEY)
    env.tick()
    (sig,) = env.repo.signals()
    assert sig.status == "failed" and "NO_MONEY" in sig.status_reason
    assert env.engine.modes.mode is Mode.AUTO  # NO_MONEY is not a "needs owner" code: the mode stays
    assert env.repo.errors()[0].component == "orders"
    assert env.repo.open_trades("live") == []


def test_order_check_refused_by_the_package_marks_signal_failed(env):
    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    env.broker.fail_check_next(rc.LOCAL_NO_RESULT)
    env.tick()
    (sig,) = env.repo.signals()
    assert sig.status == "failed" and "LOCAL_NO_RESULT" in sig.status_reason
    assert env.broker.sent == []


def test_reload_config_with_incomplete_risk_falls_back_to_off(env, risk_cfg_complete):
    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode="approve")).ok
    data = risk_cfg_complete.model_dump()
    data["symbols"]["EURUSD"]["max_spread_points"] = None
    env.repo.save_config("risk", data, "owner")
    ack = env.engine.handle_command(cmd("reload_config"))
    assert ack.ok and "fell back to Off" in ack.message and "max_spread" in ack.message
    assert env.engine.modes.mode is Mode.OFF
    assert "after config reload" in env.repo.mode_changes()[0].reason


def test_switch_enabling_symbol_without_spread_falls_back_to_off(env, risk_cfg_complete):
    data = risk_cfg_complete.model_dump()
    data["symbols"].pop("GBPUSD")
    env.repo.save_config("risk", data, "owner")
    env.engine.load_configs()
    env.engine.handle_command(cmd("set_switch", strategy="quiet_range", symbol="GBPUSD", enabled=False))
    assert env.engine.handle_command(cmd("set_mode", mode="approve")).ok  # GBPUSD is off: no cap needed
    ack = env.engine.handle_command(cmd("set_switch", strategy="quiet_range", symbol="GBPUSD", enabled=True))
    assert ack.ok and "fell back to Off" in ack.message and "GBPUSD" in ack.message
    assert env.engine.modes.mode is Mode.OFF


def test_blocked_signal_in_auto_is_logged_and_published(env, monkeypatch):
    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    monkeypatch.setattr(env.repo, "count_trades_by_strategy",  # "already traded today"
                        lambda *a, **k: {("EURUSD", "quiet_range"): 1})
    events = []
    monkeypatch.setattr(env.bus, "publish_event", lambda t, d=None: events.append((t, d)))
    messages = []
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING", format="{message}")
    try:
        env.tick()
    finally:
        logger.remove(sink)
    (sig,) = env.repo.signals()
    assert sig.status == "blocked" and "already traded" in sig.status_reason
    assert any(t is EventType.SIGNAL_BLOCKED and d["signal_id"] == sig.id and "already traded" in d["reason"]
               for t, d in events)
    assert any("blocked in auto" in m and sig.id in m for m in messages)
    assert env.broker.sent == [] and env.engine.modes.mode is Mode.AUTO


def test_expired_approval_is_marked_even_when_polled_first(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + 400)
    assert env.bus.pending_approvals() == []  # the dashboard/API poll after the window
    env.engine.expire_approvals()
    assert env.repo.get_signal(pending["signal_id"]).status == "expired"
    assert not env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"])).ok


def test_connection_grace_keeps_mode_through_short_outage(env, monkeypatch):
    env.complete_risk(connection_grace_seconds=60)
    assert env.engine.handle_command(cmd("set_mode", mode="watch")).ok
    events = []
    publish = env.bus.publish_event
    monkeypatch.setattr(env.bus, "publish_event", lambda t, d=None: (events.append((t, d)), publish(t, d)))
    env.broker.set_connected(False)
    env.tick(wall_s=10)
    assert env.engine.modes.mode is Mode.WATCH and not env.client.connected
    assert env.bus.read_state()["connection_lost_for_s"] is not None
    env.broker.set_connected(True)
    env.tick(wall_s=10)
    assert env.client.connected and env.engine.modes.mode is Mode.WATCH
    assert any(t is EventType.ALERT and d["title"] == "MT5 reconnected (mode watch)" for t, d in events)
    assert env.bus.read_state()["connection_lost_for_s"] is None


def test_connection_grace_expires(env):
    env.complete_risk(connection_grace_seconds=60)
    assert env.engine.handle_command(cmd("set_mode", mode="watch")).ok
    env.broker.set_connected(False)
    env.tick(wall_s=10)
    assert env.engine.modes.mode is Mode.WATCH
    env.tick(wall_s=61)
    assert env.engine.modes.mode is Mode.OFF
    assert "more than 60 s" in env.repo.mode_changes()[0].reason


def test_adapter_error_mid_step_respects_grace(env, monkeypatch):
    env.complete_risk(connection_grace_seconds=60)
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    real = env.client.account_info
    state = {"failed": False}

    def flaky():
        if not state["failed"]:
            state["failed"] = True
            env.client._set_state(ConnectionState.DISCONNECTED)  # what MT5Client._call does on an adapter error
            raise AdapterError("bridge call account_info failed: socket closed")
        return real()

    monkeypatch.setattr(env.client, "account_info", flaky)
    env.wall.t += 6
    env.engine._safe_step()
    assert env.engine.modes.mode is Mode.AUTO and env.repo.errors()[0].component == "mt5"
    env.wall.t += 10
    env.engine._safe_step()
    assert env.client.connected and env.engine.modes.mode is Mode.AUTO


def test_approve_while_disconnected_keeps_the_approval_pending(env):
    env.complete_risk(connection_grace_seconds=60)
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    env.tick()
    (pending,) = env.bus.pending_approvals()
    env.broker.set_connected(False)
    env.tick(wall_s=6)
    assert env.engine.modes.mode is Mode.APPROVE and not env.client.connected
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and "not connected" in ack.message
    assert [a["signal_id"] for a in env.bus.pending_approvals()] == [pending["signal_id"]]


def test_zone_rollover_mismatch_is_reported(zone_env):
    eng, events = zone_env
    data = eng.strat_cfgs["order_block"].model_dump()
    data["defaults"]["exit"]["rollover_utc"] = "22:00"  # the risk config says 21:00
    eng.repo.save_config("order_block", data, "research")
    eng.load_configs()
    (err,) = [e for e in eng.repo.errors() if e.component == "config"]
    assert "rollover_utc 22:00" in err.message and "21:00" in err.message


def test_drawdown_measures_the_bots_trades_and_restarts_at_peak_since(env):
    now = env.clock.now()
    env.repo.add_equity(balance=12000.0, equity=12000.0, margin=0.0, free_margin=12000.0, open_positions=0,
                        mode="off", time=now - timedelta(days=4))  # an old, higher balance: irrelevant now
    _closed_bot_trade(env.repo, now - timedelta(days=3), 300.0)
    _closed_bot_trade(env.repo, now - timedelta(days=2), -1500.0)  # 1,500 below the bot's own peak
    env.complete_risk()  # 10% max drawdown
    env.engine.refresh_account(now)
    st = env.engine.account_state(now)
    assert st.bot_drawdown == 1500.0 and st.drawdown_pct > 10
    env.complete_risk(drawdown_peak_since=(now - timedelta(days=1)).isoformat())  # the owner restarts the count
    env.engine.refresh_account(now)
    assert env.engine.account_state(now).drawdown_pct == 0.0


def test_news_calendar_follows_the_active_risk_config(env, risk_cfg_complete):
    class FakeNews:
        refreshed = 0

        def refresh(self):
            self.refreshed += 1

        def blackout(self, *a, **k):
            return None

    fake = FakeNews()
    env.engine._news_source = fake
    env.complete_risk()  # fixture news.enabled: true
    assert env.engine.news is fake
    env.tick()
    assert fake.refreshed >= 1  # fetched between candles, not at signal time
    env.complete_risk(news={**risk_cfg_complete.news.model_dump(), "enabled": False})
    assert env.engine.news is None


def test_manual_trade_in_auto_goes_through_the_whole_pipeline(env):
    from bot.engine import MANUAL_MAGIC, MANUAL_STRATEGY

    env.complete_risk()
    assert not env.engine.handle_command(cmd("manual_trade", symbol="EURUSD", side="buy")).ok  # Off refuses
    assert env.engine.handle_command(cmd("set_mode", mode="watch")).ok
    ack = env.engine.handle_command(cmd("manual_trade", symbol="EURUSD", side="buy"))
    assert not ack.ok and "mode is watch" in ack.message and env.broker.sent == []
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    ack = env.engine.handle_command(cmd("manual_trade", symbol="eurusd", side="buy", stop_points=200))
    assert ack.ok and "filled" in ack.message, ack.message
    (req,) = [r for r in env.broker.sent if r.action is OrderAction.OPEN]
    assert req.magic == MANUAL_MAGIC and req.sl and req.tp
    assert req.sl == pytest.approx(req.price - 200 * 0.00001, abs=1e-5)  # the owner's stop distance
    assert req.tp == pytest.approx(req.price + 200 * 0.00001, abs=1e-5)  # 1R target
    (trade,) = env.repo.open_trades("live")
    assert trade.strategy == MANUAL_STRATEGY and trade.volume == req.volume and trade.risk_config_version == 2
    (sig,) = [s for s in env.repo.signals() if s.strategy == MANUAL_STRATEGY]
    assert sig.status == "filled" and "manual test trade" in sig.reason
    for _ in range(8):  # time exit after 30 minutes (5-minute ticks); the reconciler must accept the manual magic
        env.tick()
        if not env.repo.open_trades("live"):
            break
    assert env.repo.open_trades("live") == [] and env.engine.modes.mode is Mode.AUTO
    t = env.repo.get_trade(trade.id)
    assert t.status == "closed" and t.close_reason in ("time", "sl", "tp")


def test_manual_trade_in_approve_waits_for_yes(env):
    from bot.engine import MANUAL_MAGIC

    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode="approve")).ok
    ack = env.engine.handle_command(cmd("manual_trade", symbol="EURUSD", side="sell"))
    assert ack.ok and "pending" in ack.message
    (pending,) = env.bus.pending_approvals()
    assert pending["strategy"] == "manual" and pending["side"] == "sell" and env.broker.sent == []
    assert env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"])).ok
    (req,) = [r for r in env.broker.sent if r.action is OrderAction.OPEN]
    assert req.magic == MANUAL_MAGIC and req.side is Side.SELL and req.sl > req.price > req.tp


def test_manual_trade_obeys_the_risk_guards(env, risk_cfg_complete):
    data = risk_cfg_complete.model_dump()
    data["symbols"]["GBPUSD"]["max_spread_points"] = None  # no cap for GBPUSD
    env.repo.save_config("risk", data, "owner")
    env.engine.load_configs()
    env.engine.handle_command(cmd("set_switch", strategy="quiet_range", symbol="GBPUSD", enabled=False))
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    ack = env.engine.handle_command(cmd("manual_trade", symbol="GBPUSD", side="buy"))
    assert not ack.ok and "max_spread_points" in ack.message and env.broker.sent == []
    ack = env.engine.handle_command(cmd("manual_trade", symbol="NOPE", side="buy"))
    assert not ack.ok and "NOPE" in ack.message


def _safe_tick(env, minutes=5, wall_s=6.0):
    """One loop step as run_forever runs it (errors caught, as in production)."""
    env.clock.advance(minutes * 60)
    env.wall.t += wall_s
    env.engine._safe_step()


def _fill_then_fail(env, monkeypatch):
    """order_send reaches the broker and fills, then the bridge call fails (an rpyc 'result expired')."""
    real = env.broker.order_send

    def send(req):
        res = real(req)
        if req.action is OrderAction.OPEN:
            raise AdapterError("bridge call order_send failed: result expired")
        return res

    monkeypatch.setattr(env.broker, "order_send", send)


def test_lost_order_result_is_adopted_after_reconnect(env, monkeypatch):
    env.complete_risk(connection_grace_seconds=60)
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    _fill_then_fail(env, monkeypatch)
    _safe_tick(env)
    (sig,) = env.repo.signals()
    assert sig.status == "unknown" and not env.repo.open_trades("live")
    assert len(env.broker.positions()) == 1 and not env.client.connected
    for _ in range(3):  # the bot reconnects and reconciles; the position is adopted, not "unexplained"
        _safe_tick(env, minutes=0, wall_s=6)
    assert env.client.connected and env.engine.modes.mode is Mode.AUTO
    (trade,) = env.repo.open_trades("live")
    assert trade.signal_id == sig.id and trade.position_ticket == env.broker.positions()[0].ticket
    assert trade.initial_sl == pytest.approx(sig.sl) and trade.risk_config_version is not None
    assert env.repo.get_signal(sig.id).status == "filled"
    assert any("adopted" in e.message for e in env.repo.errors())


def test_order_send_bridge_failure_is_never_retried(env, monkeypatch):
    env.complete_risk(connection_grace_seconds=60)
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    _fill_then_fail(env, monkeypatch)
    _safe_tick(env)
    assert len([r for r in env.broker.sent if r.action is OrderAction.OPEN]) == 1
    (row,) = [o for o in env.repo.orders() if o.retcode == rc.LOCAL_UNKNOWN]
    assert "result unknown" in row.result_comment


def test_failed_journal_write_after_fill_is_adopted(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    real = env.repo.open_trade
    state = {"calls": 0}

    def flaky(**fields):
        state["calls"] += 1
        if state["calls"] == 1:
            raise RuntimeError("database write failed")
        return real(**fields)

    monkeypatch.setattr(env.repo, "open_trade", flaky)
    _safe_tick(env)
    assert env.engine.modes.mode is Mode.OFF  # an engine error still falls back to Off
    assert not env.repo.open_trades("live") and len(env.broker.positions()) == 1
    _safe_tick(env, minutes=0)
    (trade,) = env.repo.open_trades("live")
    assert trade.position_ticket == env.broker.positions()[0].ticket
    assert not env.engine.last_report.unexplained and env.engine.last_report.matched == 1


class Broken(Counter):
    """A strategy whose code raises on every candle."""

    def evaluate(self, data, config):
        raise ZeroDivisionError("division by zero in the strategy")


def test_a_failing_strategy_is_isolated_and_switched_off(env):
    eng = env.engine
    env.complete_risk()
    assert eng.handle_command(cmd("set_mode", mode="watch")).ok
    healthy = Counter()
    eng.strategies.update(quiet_range=healthy, order_block=Broken())
    eng.strat_cfgs["order_block"] = eng.strat_cfgs["quiet_range"].model_copy(update={"name": "order_block"})
    _safe_tick(env)  # order_block's baseline candle
    for _ in range(3):
        _safe_tick(env)
    assert eng.modes.mode is Mode.WATCH  # the bot keeps running
    assert len(healthy.seen) == 4  # the other strategy saw every candle
    assert not env.bus.is_enabled("order_block", "EURUSD") and env.bus.is_enabled("quiet_range", "EURUSD")
    assert len([e for e in env.repo.errors() if e.component == "strategy"]) == 3
    assert eng._decisions["order_block:EURUSD"]["reason"].startswith("error: division by zero")
    assert env.repo.audit_log(action="strategy_switched_off")


def test_a_strategy_that_recovers_resets_its_fault_count(env):
    eng = env.engine
    env.complete_risk()
    eng.handle_command(cmd("set_mode", mode="watch"))
    flaky = Counter()
    calls = {"n": 0}
    real = flaky.evaluate

    def sometimes(data, config):
        calls["n"] += 1
        if calls["n"] % 2:
            raise ValueError("bad bar")
        return real(data, config)

    flaky.evaluate = sometimes
    eng.strategies["quiet_range"] = flaky
    for _ in range(6):
        _safe_tick(env)
    assert env.bus.is_enabled("quiet_range", "EURUSD") and eng.modes.mode is Mode.WATCH


def test_restart_offers_the_owners_last_choice_but_stays_off(env, settings):
    env.complete_risk()
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    env.engine.ai_auto = False
    env.bus.remember_owner_choice(ai_auto=True)
    env.engine.modes.force_off("bot shutting down")  # an automatic fall-back is not the owner's choice
    assert env.bus.owner_choice() == {"mode": "auto", "ai_auto": True}
    cursor = env.bus.read_events("watch")
    eng2 = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), env.repo, env.bus,
                  strategies={"quiet_range": OneShot()}, wall=env.wall, order_sleep=lambda s: None)
    eng2.boot(connect_attempts=1)
    assert eng2.modes.mode is Mode.OFF and not eng2.ai_auto  # nothing resumes by itself
    (offer,) = [e["data"] for _, e in env.bus.read_events("watch")[len(cursor):] if e["data"].get("resume")]
    assert offer["resume"]["mode"] == "auto" and offer["resume"]["ai_auto"] is True


def test_an_owner_stop_is_not_offered_again(env, settings):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="watch"))
    env.engine.handle_command(cmd("stop"))
    assert env.bus.owner_choice()["mode"] == "off"
    eng2 = Engine(settings, MT5Client(env.broker, sleep=lambda s: None), env.repo, env.bus,
                  strategies={"quiet_range": OneShot()}, wall=env.wall, order_sleep=lambda s: None)
    before = len(env.bus.read_events("w2"))
    eng2.boot(connect_attempts=1)
    assert not [e for _, e in env.bus.read_events("w2")[before:] if e["data"].get("resume")]


def _redis_down(env, monkeypatch):
    import redis as redis_lib

    def boom(*a, **k):
        raise redis_lib.exceptions.ConnectionError("Error 61 connecting to localhost:6380. Connection refused.")

    monkeypatch.setattr(env.bus, "poll_commands", boom)
    monkeypatch.setattr(env.bus, "beat", boom)


def test_redis_blip_inside_the_infra_grace_keeps_the_mode_and_places_no_entries(env, monkeypatch):
    env.complete_risk(infra_grace_seconds=30)
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    with monkeypatch.context() as m:
        _redis_down(env, m)
        _safe_tick(env, wall_s=6)
        assert env.engine.modes.mode is Mode.AUTO and env.engine.infra_down
        assert env.repo.signals() == [] and env.strat.fired == 0  # no new entries during the blip
        _safe_tick(env, minutes=0, wall_s=6)
        assert env.engine.modes.mode is Mode.AUTO
    _safe_tick(env, minutes=0, wall_s=6)  # Redis answers again
    assert not env.engine.infra_down and env.engine.modes.mode is Mode.AUTO
    _safe_tick(env)
    assert env.strat.fired == 1  # entries resume


def test_redis_outage_beyond_the_infra_grace_falls_back_to_off(env, monkeypatch):
    env.complete_risk(infra_grace_seconds=30)
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    _redis_down(env, monkeypatch)
    _safe_tick(env, wall_s=6)
    _safe_tick(env, minutes=0, wall_s=31)
    assert env.engine.modes.mode is Mode.OFF
    assert "redis" in env.repo.mode_changes()[0].reason and "more than 30 s" in env.repo.mode_changes()[0].reason


def test_without_infra_grace_a_redis_failure_falls_back_at_once(env, monkeypatch):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="watch"))
    _redis_down(env, monkeypatch)
    _safe_tick(env)
    assert env.engine.modes.mode is Mode.OFF and "redis" in env.repo.mode_changes()[0].reason


def test_database_error_mid_step_uses_the_infra_grace(env, monkeypatch):
    from sqlalchemy import exc as sa_exc

    env.complete_risk(infra_grace_seconds=30)
    env.engine.handle_command(cmd("set_mode", mode="auto"))

    def down(*a, **k):
        raise sa_exc.OperationalError("SELECT 1", {}, Exception("connection to server at 127.0.0.1 failed"))

    monkeypatch.setattr(env.repo, "open_trades", down)
    _safe_tick(env, wall_s=6)
    assert env.engine.modes.mode is Mode.AUTO and env.engine.infra_down
    _safe_tick(env, minutes=0, wall_s=31)
    assert env.engine.modes.mode is Mode.OFF and "database" in env.repo.mode_changes()[0].reason


def test_healthcheck_ping_runs_off_the_loop_and_only_when_configured(env, monkeypatch):
    import threading

    pinged = []
    done = threading.Event()

    def pinger(url):
        pinged.append((url, threading.current_thread().name))
        done.set()

    env.engine.pinger = pinger
    env.engine.heartbeat(force=True)
    assert pinged == []  # HEALTHCHECK_URL empty: nothing is sent
    env.engine.settings = env.engine.settings.model_copy(update={"healthcheck_url": "https://hc.example/ping/x"})
    env.wall.t += 61
    env.engine.heartbeat(force=True)
    assert done.wait(2)
    assert pinged == [("https://hc.example/ping/x", "healthcheck")]
    env.wall.t += 5
    env.engine.heartbeat(force=True)  # at most once a minute
    assert len(pinged) == 1
    monkeypatch.setattr(env.repo, "ping", lambda: False)
    env.wall.t += 61
    env.engine.heartbeat(force=True)  # unhealthy: no ping, so the outside service raises the alarm
    assert len(pinged) == 1


def test_idle_step_mt5_call_budget(env):
    """Between candle closes a step reads the terminal only for what changes every step (Phase 2 budget: the
    bridge answers every call over Wine/rpyc). Before: 15.5 calls per idle Auto step on these 4 symbols."""
    env.complete_risk()
    eng = env.engine
    eng.handle_command(cmd("set_mode", mode="auto"))
    for _ in range(3):
        _safe_tick(env, minutes=0.01, wall_s=0.5)
    before = dict(env.client.calls)
    n = 20
    for _ in range(n):
        _safe_tick(env, minutes=0.01, wall_s=0.5)
    used = {k: v - before.get(k, 0) for k, v in env.client.calls.items() if v - before.get(k, 0)}
    assert used.get("copy_rates_from_pos", 0) == 0  # no bar can have closed: no bar reads
    assert used["positions_get"] == n and used["server_time"] == n  # one snapshot per step
    assert sum(used.values()) <= 6 * n


def test_candles_are_still_detected_once_per_close(env):
    env.complete_risk()
    eng = env.engine
    eng.handle_command(cmd("set_mode", mode="watch"))
    counter = Counter()
    eng.strategies["quiet_range"] = counter
    for _ in range(int(3 * 5 * 60 / 30)):  # 3 M5 candles in 30 s steps (+ the one just closed: catch-up, FR-46)
        _safe_tick(env, minutes=0.5, wall_s=1)
    assert len(counter.seen) in (3, 4) and len(set(counter.seen)) == len(counter.seen)


def test_trades_today_are_counted_per_symbol_in_one_query(env):
    now = env.clock.now()
    _closed_bot_trade(env.repo, now, 5.0, symbol="GBPUSD")
    _closed_bot_trade(env.repo, now, 5.0, symbol="GBPUSD")
    _closed_bot_trade(env.repo, now - timedelta(days=2), 5.0, symbol="EURUSD")
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    assert env.repo.count_trades_by_symbol(day) == {"GBPUSD": 2}
    st = env.engine.account_state(now, "GBPUSD")
    assert st.trades_today["GBPUSD"] == 2 and st.trades_today["EURUSD"] == 0


def test_live_break_even_moves_the_stop_at_the_broker(env, monkeypatch):
    eng = env.engine
    env.complete_risk()
    data = eng.strat_cfgs["quiet_range"].model_dump()
    data["defaults"]["management"] = {"breakeven_at_r": 0.5, "trail_atr_mult": None, "trail_after_r": None}
    env.repo.save_config("quiet_range", data, "owner")
    eng.load_configs()
    eng.handle_command(cmd("set_mode", mode="auto"))
    _safe_tick(env)
    (trade,) = env.repo.open_trades("live")
    (pos,) = env.client.positions()
    assert pos.sl == pytest.approx(trade.initial_sl)
    _shift_market(env, monkeypatch, 0.0015)  # the stop is 20 pips: 15 pips in profit is past 0.5R
    _shift_bars(env, monkeypatch, 0.0015)
    _safe_tick(env, minutes=0, wall_s=1)
    (pos,) = env.client.positions()
    assert pos.sl == pytest.approx(trade.initial_sl)  # FR-56: not on a tick; on the close of an M1 bar, as the lab
    _safe_tick(env, minutes=1, wall_s=1)
    (pos,) = env.client.positions()
    assert pos.sl == pytest.approx(pos.price_open) and pos.sl > trade.initial_sl
    (trade,) = env.repo.open_trades("live")
    assert trade.sl == pytest.approx(pos.price_open) and trade.initial_sl < trade.sl  # R stays on the initial stop
    assert [o.action for o in env.repo.orders()][0] == "modify"


def test_stops_changed_by_hand_at_the_broker_are_synced(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    _safe_tick(env)
    (pos,) = env.client.positions()
    env.broker._positions[pos.ticket].sl = round(pos.sl - 0.0005, 5)  # the owner widened it in MT5
    _safe_tick(env, minutes=0, wall_s=1)
    (trade,) = env.repo.open_trades("live")
    assert trade.sl == pytest.approx(pos.sl - 0.0005)
    assert env.engine.last_report.stops_changed and env.engine.modes.mode is Mode.AUTO


def test_approval_refused_when_price_crossed_the_target_meanwhile(env, monkeypatch):
    env.complete_risk(max_entry_drift_r=5.0)
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    _safe_tick(env)
    (pending,) = env.bus.pending_approvals()
    _shift_market(env, monkeypatch, 0.0025)  # past the 20-pip target
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and "crossed the stop or target" in ack.message
    assert env.repo.get_signal(pending["signal_id"]).status == "rejected" and env.client.positions() == []


def test_approval_blocked_by_a_limit_reached_meanwhile(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    _safe_tick(env)
    (pending,) = env.bus.pending_approvals()
    _closed_bot_trade(env.repo, env.clock.now(), -400.0)  # the bot lost 4% today meanwhile (limit 3%)
    env.engine._pnl_cache = None
    ack = env.engine.handle_command(cmd("approve", signal_id=pending["signal_id"]))
    assert not ack.ok and "daily loss" in ack.message
    assert env.engine.modes.mode is Mode.OFF and env.repo.get_signal(pending["signal_id"]).status == "blocked"


def test_owner_rejects_an_approval(env):
    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="approve"))
    _safe_tick(env)
    (pending,) = env.bus.pending_approvals()
    assert env.engine.handle_command(cmd("reject", signal_id=pending["signal_id"])).ok
    assert env.repo.get_signal(pending["signal_id"]).status == "rejected" and env.bus.pending_approvals() == []
    assert not env.engine.handle_command(cmd("reject", signal_id=pending["signal_id"])).ok  # answered once only


def test_small_account_trades_minimum_lots_with_the_owners_settings(env):
    """Owner choice 2026-10-30: a ~100 USD demo trades 0.01 lot (no cap) with the loss limits at 100%, and old
    bot losses before drawdown_peak_since no longer count."""
    _closed_bot_trade(env.repo, env.clock.now() - timedelta(days=2), -118.0)  # an old loss on the big balance
    env.broker.balance = 99.85
    env.complete_risk(min_lot_max_risk_pct=100.0, drawdown_peak_since=(env.clock.now() - timedelta(hours=1))
                      .isoformat(), limits={"risk_per_trade_pct": 0.5, "max_daily_loss_pct": 100.0,
                                            "max_drawdown_pct": 100.0, "max_open_trades_total": 4,
                                            "max_open_trades_per_symbol": 1})
    assert env.engine.handle_command(cmd("set_mode", mode="auto")).ok
    _safe_tick(env)
    assert env.engine.modes.mode is Mode.AUTO
    (trade,) = env.repo.open_trades("live")
    assert trade.volume == env.client.spec("EURUSD").volume_min
    # only the new position's spread counts: the old 118 USD loss is before the new start
    assert env.engine.account_state(env.clock.now()).bot_drawdown < 1


def test_the_bot_never_trades_crypto(env):
    """FR-42 (owner, 2026-11-01): crypto is refused on every order path, even when a config or command asks."""
    from bot.instruments import NO_CRYPTO

    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    eng = env.engine
    assert eng.not_offered("BTCUSD") == f"BTCUSD: {NO_CRYPTO}" and eng.not_offered("EURUSD") is None
    assert eng.manual_trade("BTCUSD", "buy", None, "owner") == (False, f"BTCUSD: {NO_CRYPTO}")
    t = env.client.tick("BTCUSD")
    sig = Signal("quiet_range", "BTCUSD", Side.BUY, t.ask, round(t.ask - 500, 2), round(t.ask + 500, 2), "test",
                 t.time, t.time + timedelta(minutes=30), 1)
    assert eng.take_signal(sig, "owner") == (False, f"BTCUSD: {NO_CRYPTO}")
    env.repo.add_signal(sig, "auto", "new")
    assert eng.execute(sig, 0.01, 1, "owner") is False  # the last stop before MT5
    row = env.repo.get_signal(sig.id)
    assert (row.status, row.status_reason) == ("blocked", NO_CRYPTO)
    assert not env.broker.positions()


def test_scalping_on_btcusd_passes_the_crypto_stops_on_the_owners_account_only(env):
    """FR-52: a scalp_reversion signal on BTCUSD is offered to the owner's bot and reaches the broker; the same
    pair on any other strategy, ETHUSD on the scalper, and a client account (its instruments never hold crypto) are
    still refused."""
    from bot.instruments import NO_CRYPTO

    env.complete_risk()
    env.engine.handle_command(cmd("set_mode", mode="auto"))
    eng = env.engine
    assert eng.not_offered("BTCUSD", strategy="scalp_reversion") is None
    assert eng.not_offered("BTCUSD", strategy="scalp_breakout") is None
    assert eng.not_offered("BTCUSD", strategy="quiet_range") == f"BTCUSD: {NO_CRYPTO}"
    assert eng.not_offered("ETHUSD", strategy="scalp_reversion") == f"ETHUSD: {NO_CRYPTO}"
    t = env.client.tick("BTCUSD")
    sig = Signal("scalp_reversion", "BTCUSD", Side.BUY, t.ask, round(t.ask - 500, 2), round(t.ask + 500, 2), "scalp",
                 t.time, t.time + timedelta(minutes=90), 1)
    env.repo.add_signal(sig, "auto", "new")
    assert eng.execute(sig, 0.01, 1, "owner") is True
    assert [p.symbol.rstrip("m") for p in env.broker.positions()] == ["BTCUSD"]  # the broker's BTCUSDm
    eng.offered = {"XAUUSD", "EURUSD"}  # a client account: BTCUSD is never on the administrator's list
    assert "not offered" in eng.not_offered("BTCUSD", strategy="scalp_reversion")


def test_crypto_pairs_of_a_strategy_config_are_left_out_at_load(env):
    """The fixture's quiet_range lists BTCUSD (with overrides): the bot neither checks nor quotes it."""
    cfg = env.engine.strat_cfgs["quiet_range"]
    assert "BTCUSD" not in cfg.symbols and "EURUSD" in cfg.symbols and "BTCUSD" not in cfg.overrides
    assert "BTCUSD" not in env.engine.enabled_symbols()
    env.complete_risk()
    env.tick()
    state = env.bus.read_state()
    assert "BTCUSD" not in state["quotes"] and "BTCUSD" not in state["watchlist"]
