"""Multi-account core: account-scoped repo and bus, the published signal feed, the central signal engine and
executors that trade one published signal in their own mode and size."""

from datetime import timedelta

import fakeredis
import pytest

from bot.adapters.mock import MockAdapter
from bot.bus import FEED_STREAM, Bus, Command, CommandType
from bot.domain import Mode, Side, Signal
from bot.engine import Engine
from bot.feed import SignalFeed, signal_from_payload, signal_payload
from bot.main import build_engine, executor_account
from bot.mt5_client import MT5Client
from bot.signal_engine import SignalEngine
from db.repo import Repo

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on


def cmd(type_, **args):
    return Command(CommandType(type_), args, actor="owner", source="test")


def make_signal(client, symbol="EURUSD", side=Side.BUY, dist=0.0020, **kw) -> Signal:
    t = client.tick(symbol)
    entry = round(t.price_for(side), 5)
    return Signal("quiet_range", symbol, side, entry, round(entry - side.sign * dist, 5),
                  round(entry + side.sign * dist, 5), "test signal", t.time, t.time + timedelta(minutes=60), 1,
                  timeframe="M5", created_at=t.time, **kw)


@pytest.fixture
def repo():
    r = Repo("sqlite://")
    r.create_all()
    r.ensure_account(1)
    return r


@pytest.fixture
def redis_():
    return fakeredis.FakeRedis(decode_responses=True)


# ------------------------------------------------------------------ repo isolation


def test_account_views_only_see_their_own_rows(repo, client):
    a2 = repo.add_account("client two", status="active")
    one, two = repo.for_account(1), repo.for_account(a2)
    s1, s2 = make_signal(client), make_signal(client, side=Side.SELL)
    one.add_signal(s1, "auto", "new")
    two.add_signal(s2, "approve", "new")
    t1 = one.open_trade(kind="live", strategy="quiet_range", config_version=1, symbol="EURUSD", side="buy",
                        magic=1, volume=0.1, open_time=s1.created_at, open_price=s1.entry, sl=s1.sl, tp=s1.tp,
                        initial_sl=s1.sl)
    two.add_equity(balance=5000, equity=5100, margin=0, free_margin=5100, open_positions=0, mode="approve")
    one.add_equity(balance=9000, equity=9000, margin=0, free_margin=9000, open_positions=1, mode="auto")
    for r in (one, two):
        r.audit("owner", "test", "ping")
        r.add_error("test", "boom")
        r.add_mode_change("off", "watch", "owner", "test", None)

    assert [s.id for s in one.signals()] == [s1.id] and [s.id for s in two.signals()] == [s2.id]
    assert {s.id for s in repo.signals()} == {s1.id, s2.id}  # the unscoped repo sees every account
    assert two.get_signal(s1.id) is None and two.get_trade(t1) is None
    assert two.trades() == [] and len(one.open_trades("live")) == 1
    assert two.count_trades_since("EURUSD", s1.created_at - timedelta(days=1)) == 0
    assert one.peak_equity() == 9000 and two.peak_equity() == 5100
    assert len(one.audit_log()) == len(two.errors()) == len(one.mode_changes()) == 1
    assert set(two.equity()["account_id"]) == {a2}

    two.set_signal_status(s1.id, "rejected")  # another account's row: silently untouched
    two.update_trade(t1, sl=1.0)
    assert one.get_signal(s1.id).status == "new" and one.get_trade(t1).sl == s1.sl


def test_executor_needs_an_active_account(repo):
    a = repo.add_account("pending client")
    with pytest.raises(SystemExit, match="pending"):
        executor_account(repo, a)
    with pytest.raises(SystemExit, match="does not exist"):
        executor_account(repo, 99)
    repo.update_account(a, status="active")
    assert executor_account(repo, a).id == a


# ------------------------------------------------------------------ bus namespaces + feed


def test_bus_namespaces_keep_accounts_apart(redis_):
    owner, seven, central = Bus(redis_).for_account(1), Bus(redis_).for_account(7), Bus(redis_).central()
    assert owner.mode_key == "bot:mode" and seven.mode_key == "acct:7:mode" and central.mode_key == "central:mode"
    seven.write_mode(Mode.AUTO)
    seven.set_switch("quiet_range", "EURUSD", False)
    seven.put_approval("abc", {"symbol": "EURUSD"}, 60)
    assert owner.read_mode() is Mode.OFF and seven.read_mode() is Mode.AUTO
    assert owner.is_enabled("quiet_range", "EURUSD") and not seven.is_enabled("quiet_range", "EURUSD")
    assert owner.pending_approvals() == [] and len(seven.pending_approvals()) == 1


def test_feed_gives_each_account_its_own_copy_once(redis_, client):
    central = Bus(redis_).central()
    a, b = SignalFeed(Bus(redis_).for_account(2)), SignalFeed(Bus(redis_).for_account(3))
    now = client.server_time()
    assert a.poll(now) == [] and b.poll(now) == []  # cursors start at the end of the stream
    sig = make_signal(client)
    central.publish_signal(signal_payload(sig))
    (ga,), (gb,) = a.poll(now), b.poll(now)
    assert ga.published_id == gb.published_id == sig.id
    assert len({ga.id, gb.id, sig.id}) == 3  # each account gets its own signal id
    assert (ga.entry, ga.sl, ga.tp, ga.side, ga.expires_at) == (sig.entry, sig.sl, sig.tp, sig.side, sig.expires_at)
    assert a.poll(now) == [] and SignalFeed(Bus(redis_).for_account(2)).poll(now) == []  # cursor persisted
    late = SignalFeed(Bus(redis_).for_account(4))
    assert late.poll(now) == []  # an executor created later never replays old signals


def test_feed_skips_stale_signals(redis_, client):
    feed = SignalFeed(Bus(redis_).for_account(2), max_age_s=90)
    now = client.server_time()
    feed.poll(now)
    Bus(redis_).central().publish_signal(signal_payload(make_signal(client)))
    assert feed.poll(now + timedelta(seconds=120)) == []


def test_payload_round_trip(client):
    sig = make_signal(client)
    back = signal_from_payload(signal_payload(sig))
    assert back.published_id == sig.id and back.created_at == sig.created_at and back.bar_time == sig.bar_time


# ------------------------------------------------------------------ account risk ceiling


@pytest.mark.parametrize(("client_pct", "expected"), [(0.25, 0.25), (5.0, 1.0), (None, 1.0)])
def test_account_risk_is_capped_by_the_owner_ceiling(repo, redis_, settings, client, risk_cfg_complete,
                                                     client_pct, expected):
    a = repo.add_account("client", status="active", risk_pct=client_pct)
    repo.save_config("risk", risk_cfg_complete.model_dump(), "owner")  # ceiling 1.0 % per trade
    eng = Engine(settings.model_copy(update={"account_id": a}), client, repo.for_account(a),
                 Bus(redis_).for_account(a))
    eng.load_configs()
    assert eng.risk_cfg.limits.risk_per_trade_pct == expected


# ------------------------------------------------------------------ central engine + executors, end to end


class Fixed:
    """A strategy that emits one EURUSD buy on the first closed candle it is asked about."""

    name = "quiet_range"

    def __init__(self):
        self.fired = 0

    def history_bars(self, config, symbol):
        return 50

    def wants(self, bar_open, config, symbol):
        return symbol == "EURUSD"

    def evaluate(self, data, config):
        from bot.strategies.base import Decision

        if self.fired:
            return Decision(None, "already fired")
        self.fired += 1
        t = data.tick
        sig = Signal("quiet_range", "EURUSD", Side.BUY, round(t.ask, 5), round(t.ask - 0.002, 5),
                     round(t.ask + 0.002, 5), "test", data.bars.index[-1].to_pydatetime(),
                     t.time + timedelta(minutes=60), config.version, created_at=t.time)
        return Decision(sig, sig.reason)


@pytest.fixture
def world(repo, redis_, settings, clock, risk_cfg_complete):
    repo.save_config("risk", risk_cfg_complete.model_dump(), "owner")
    a2 = repo.add_account("client", status="active")
    data_broker = MockAdapter(clock, history_days=25, forward_days=5)
    central = SignalEngine(settings.model_copy(update={"role": "signal"}), MT5Client(data_broker, sleep=lambda s: 0),
                           repo, Bus(redis_).central(), strategies={"quiet_range": Fixed()}, order_sleep=lambda s: 0)
    brokers, execs = {}, {}
    for acct, balance in ((1, 10_000.0), (a2, 40_000.0)):
        brokers[acct] = MockAdapter(clock, history_days=25, forward_days=5, balance=balance)
        execs[acct] = Engine(settings.model_copy(update={"role": "executor", "account_id": acct}),
                             MT5Client(brokers[acct], sleep=lambda s: 0), repo.for_account(acct),
                             Bus(redis_).for_account(acct), feed=SignalFeed(Bus(redis_).for_account(acct)),
                             order_sleep=lambda s: 0)
    for e in (central, *execs.values()):
        e.boot(connect_attempts=1)

    def step(minutes=5):
        clock.advance(minutes * 60)
        for e in (central, *execs.values()):
            e.t.state = 0.0
            e.step()

    return {"repo": repo, "central": central, "execs": execs, "brokers": brokers, "data": data_broker, "a2": a2,
            "step": step}


def test_signal_engine_publishes_but_never_trades(world, redis_):
    central = world["central"]
    assert not central.handle_command(cmd("set_mode", mode="auto")).ok  # it has no trading modes
    assert not central.handle_command(cmd("close_all")).ok
    assert central.handle_command(cmd("set_mode", mode="watch")).ok
    world["step"]()
    (pub,) = world["repo"].published_signals()
    assert pub.symbol == "EURUSD" and redis_.xlen(FEED_STREAM) == 1
    assert world["data"].sent == []  # nothing sent from the data terminal, ever
    assert world["repo"].signals() == []  # no per-account rows: those belong to executors


def test_one_published_signal_is_traded_per_account(world):
    execs, repo, a2 = world["execs"], world["repo"], world["a2"]
    world["central"].handle_command(cmd("set_mode", mode="watch"))
    assert execs[1].handle_command(cmd("set_mode", mode="auto")).ok
    assert execs[a2].handle_command(cmd("set_mode", mode="approve")).ok
    world["step"]()  # the central engine publishes on this candle ...
    world["step"](0)  # ... and the executors pick it up on their next loop

    (pub,) = repo.published_signals()
    (auto_sig,) = repo.for_account(1).signals()
    (appr_sig,) = repo.for_account(a2).signals()
    assert auto_sig.published_id == appr_sig.published_id == pub.id
    assert auto_sig.status == "filled" and appr_sig.status == "pending"
    assert len(world["brokers"][1].sent) == 1 and world["brokers"][a2].sent == []

    ok, msg = execs[a2].approve(appr_sig.id, actor="client")
    assert ok, msg
    (t1,) = repo.for_account(1).trades(kind="live")
    (t2,) = repo.for_account(a2).trades(kind="live")
    assert t2.volume == pytest.approx(4 * t1.volume, rel=0.15)  # sized by each account's own equity
    for b in world["brokers"].values():
        (req,) = b.sent
        assert req.sl and req.tp  # every order carries SL and TP


def test_executor_in_off_drops_signals_for_good(world):
    execs, a2 = world["execs"], world["a2"]
    world["central"].handle_command(cmd("set_mode", mode="watch"))
    world["step"]()
    world["step"](0)
    assert world["repo"].for_account(a2).signals() == []
    execs[a2].handle_command(cmd("set_mode", mode="auto"))
    world["step"](0)
    assert world["repo"].for_account(a2).signals() == [] and world["brokers"][a2].sent == []


def test_executor_respects_its_own_switches(world):
    execs, a2 = world["execs"], world["a2"]
    execs[a2].bus.set_switch("quiet_range", "EURUSD", False)
    world["central"].handle_command(cmd("set_mode", mode="watch"))
    execs[a2].handle_command(cmd("set_mode", mode="auto"))
    world["step"]()
    world["step"](0)
    assert world["repo"].for_account(a2).signals() == [] and world["brokers"][a2].sent == []


def test_executor_plan_command_points_to_the_signal_engine(world):
    ack = world["execs"][world["a2"]].handle_command(cmd("plan"))
    assert not ack.ok and "signal engine" in ack.message


def test_build_engine_by_role(repo, redis_, settings, monkeypatch):
    import bot.main as main_mod

    monkeypatch.setattr(main_mod, "make_adapter", lambda s: MockAdapter(_clock()))
    bus = Bus(redis_)
    single = build_engine(settings, repo, bus, None)
    assert type(single) is Engine and single.feed is None and single.repo.account_id == 1
    assert single.bus.namespace == "bot"
    a = repo.add_account("c", status="active")
    ex = build_engine(settings.model_copy(update={"role": "executor", "account_id": a}), repo, bus, None)
    assert ex.feed is not None and ex.repo.account_id == a and ex.bus.namespace == f"acct:{a}"
    assert ex.client.allow_live is False
    sig = build_engine(settings.model_copy(update={"role": "signal"}), repo, bus, None)
    assert isinstance(sig, SignalEngine) and sig.bus.namespace == "central"


def _clock():
    from bot.adapters.mock import ManualClock
    from tests.conftest import T0

    return ManualClock(T0)


# ------------------------------------------------------------------ access checks (FR-28, FR-30)


def test_executor_stops_when_its_user_is_suspended(world):
    execs, repo, a2 = world["execs"], world["repo"], world["a2"]
    uid = repo.add_user("c@example.com", status="active", password_hash="x")
    repo.update_account(a2, user_id=uid)
    ex = execs[a2]
    assert ex.handle_command(cmd("set_mode", mode="watch")).ok
    world["step"](0)
    assert ex.modes.mode is Mode.WATCH and not ex._stop  # access fine
    repo.update_user(uid, status="suspended")
    world["step"](0)
    assert ex.modes.mode is Mode.WATCH  # re-read once a minute, not on every loop
    ex.t.access = 0.0
    world["step"](0)
    assert ex.modes.mode is Mode.OFF and ex._stop
    (row,) = repo.for_account(a2).audit_log(action="access_ended")
    assert row.details == {"why": "user c@example.com is suspended", "closed": None}
    assert repo.for_account(a2).mode_changes()[0].source == "access"
    assert not execs[1]._stop  # the owner's account is not affected


def test_executor_closes_positions_on_suspend_only_when_chosen(world):
    execs, repo, a2, brokers = world["execs"], world["repo"], world["a2"], world["brokers"]
    ex = execs[a2]
    assert ex.handle_command(cmd("set_mode", mode="auto")).ok
    ok, msg = ex.take_signal(make_signal(ex.client), actor="client")
    assert ok, msg
    assert len(brokers[a2].positions()) == 1
    repo.update_account(a2, status="suspended")
    ex.t.access = 0.0
    world["step"](0)
    assert ex._stop and len(brokers[a2].positions()) == 1  # kept, with its broker SL/TP

    ex._stop = False
    repo.update_account(a2, close_on_suspend=True)
    ex.t.access = 0.0
    world["step"](0)
    assert ex._stop and brokers[a2].positions() == []


def test_executor_will_not_start_after_access_ended(repo):
    from datetime import UTC, datetime

    uid = repo.add_user("c@example.com", status="active", password_hash="x",
                        access_until=datetime(2026, 1, 1, tzinfo=UTC))
    a = repo.add_account("c", user_id=uid, status="active")
    with pytest.raises(SystemExit, match="access of c@example.com ended"):
        executor_account(repo, a)


def test_executor_expects_its_accounts_mt5_login_and_never_logs_in(repo, redis_, settings, monkeypatch):
    import bot.main as bm

    a = repo.add_account("client", status="active", mt5_login=5550001, mt5_server="Exness-MT5Trial9")
    made, adapters = {}, []

    monkeypatch.setattr(bm, "MT5Client", lambda adapter, **kw: made.update(kw))
    monkeypatch.setattr(bm, "make_adapter", adapters.append)  # the settings each adapter is made from
    monkeypatch.setattr(bm, "Engine", lambda *a, **k: None)
    owner_creds = settings.model_copy(update={"mt5_login": 1111, "mt5_password": "pw", "mt5_server": "Exness-X"})
    bm.build_engine(owner_creds.model_copy(update={"role": "executor", "account_id": a}), repo, Bus(redis_),
                    news=None)
    assert made["expect_login"] == 5550001
    assert (adapters[-1].mt5_login, adapters[-1].mt5_password, adapters[-1].mt5_server) == (None, None, None)
    assert "ALLOW_LIVE is not true" in made["live_refusal"]
    # 2026-10-31: ALLOW_LIVE=true on the command line, the account's switch still off: the refusal names the switch
    bm.build_engine(owner_creds.model_copy(update={"role": "executor", "account_id": a, "allow_live": True}), repo,
                    Bus(redis_), news=None)
    assert made["allow_live"] is False and f"not allowed for account {a}: Admin" in made["live_refusal"]
    repo.update_account(a, allow_live=True)
    bm.build_engine(owner_creds.model_copy(update={"role": "executor", "account_id": a, "allow_live": True}), repo,
                    Bus(redis_), news=None)
    assert made["allow_live"] is True
    bm.build_engine(owner_creds, repo, Bus(redis_), news=None)  # the owner's bot (ROLE=single): logs in, pinned
    assert made["expect_login"] == 1111 and adapters[-1].mt5_login == 1111
    bm.build_engine(settings, repo, Bus(redis_), news=None)  # no MT5_LOGIN (attach only): nothing to pin
    assert made["expect_login"] is None


def test_withdrawn_live_trading_stops_a_running_executor(world):
    """Owner decision 2026-10-31: live client accounts. The admin's withdrawal reaches a running executor within a
    minute: Off, and no live order passes the client any more."""
    from bot.domain import AccountTradeMode

    repo, a2 = world["repo"], world["a2"]
    ex = world["execs"][a2]
    repo.update_account(a2, allow_live=True)
    ex.settings = ex.settings.model_copy(update={"allow_live": True})  # ALLOW_LIVE=true in its environment
    ex.client.allow_live = True
    world["brokers"][a2].trade_mode = AccountTradeMode.REAL
    ex.client.account_info()
    assert ex.handle_command(cmd("set_mode", mode="auto")).ok
    ex.t.access = -1e9
    assert ex.check_access() is False and ex.client.allow_live and ex.modes.mode is Mode.AUTO  # still allowed
    repo.update_account(a2, allow_live=False)
    ex.t.access = -1e9
    assert ex.check_access() is False  # the account may still run (in Off), just not live
    assert ex.client.allow_live is False and ex.modes.mode is Mode.OFF
    assert "live trading withdrawn" in repo.for_account(a2).mode_changes()[0].reason
    assert repo.for_account(a2).audit_log(action="live_withdrawn")


# ------------------------------------------------------------------ client instruments (FR-39)


def _client_account(world, offered, ai=None):
    from bot.instruments import CLIENT_INSTRUMENTS

    repo, a2 = world["repo"], world["a2"]
    uid = repo.add_user("ann@example.com", status="active", password_hash="x")
    repo.update_account(a2, user_id=uid, ai_symbols=ai)
    repo.save_config(CLIENT_INSTRUMENTS, {"symbols": offered}, "admin")
    ex = world["execs"][a2]
    ex.apply_client_limits()
    return ex


def test_a_client_account_trades_only_the_offered_instruments(world):
    execs, repo, a2 = world["execs"], world["repo"], world["a2"]
    ex = _client_account(world, ["GBPUSD"])  # EURUSD not offered to clients
    world["central"].handle_command(cmd("set_mode", mode="watch"))
    assert ex.handle_command(cmd("set_mode", mode="auto")).ok
    assert execs[1].handle_command(cmd("set_mode", mode="auto")).ok
    world["step"]()
    world["step"](0)
    assert repo.for_account(a2).signals() == [] and world["brokers"][a2].sent == []
    assert len(world["brokers"][1].sent) == 1  # the administrator's own account is not limited
    assert ex.publish_state(force=True) is None and ex.bus.read_state()["instruments"]["offered"] == ["GBPUSD"]


def test_client_settings_reach_a_running_executor_within_a_minute(world):
    from bot.instruments import CLIENT_INSTRUMENTS

    repo, a2 = world["repo"], world["a2"]
    ex = _client_account(world, ["GBPUSD", "EURUSD"], ai=["GBPUSD"])
    assert ex.not_offered("EURUSD") is None and "not one of this account's AI pairs" in ex.not_offered("EURUSD", True)
    ex.t.access = -1e9
    ex.check_access()  # the first re-read only records the settings
    repo.update_account(a2, ai_symbols=None, risk_pct=0.25)
    repo.save_config(CLIENT_INSTRUMENTS, {"symbols": ["EURUSD"]}, "admin")
    ex.t.access = -1e9
    ex.check_access()
    assert ex.offered == {"EURUSD"} and ex.ai_symbols == {"EURUSD"}
    assert ex.risk_cfg.limits.risk_per_trade_pct == 0.25  # a new risk % without a restart
    assert "not offered" in ex.not_offered("GBPUSD")


def test_ai_ideas_and_approvals_outside_the_clients_pairs_are_refused(world):
    ex = _client_account(world, ["EURUSD", "GBPUSD"], ai=["GBPUSD"])
    ex.handle_command(cmd("ai_auto", enabled=True))
    ex.handle_command(cmd("set_mode", mode="auto"))
    t = ex.client.tick("EURUSD")
    idea = dict(symbol="EURUSD", side="buy", sl=round(t.bid - 0.003, 5), tp=round(t.ask + 0.006, 5), reasoning="x",
                auto=True)
    ack = ex.handle_command(cmd("ai_trade", **idea))
    assert not ack.ok and "not one of this account's AI pairs" in ack.message
    assert not ex.handle_command(cmd("ai_paper", **idea, why="x")).ok
    assert world["brokers"][world["a2"]].sent == []


# ------------------------------------------------------------------ client bots keep running (2026-11-01)


@pytest.mark.parametrize(("client_pct", "allow_live", "user", "expected"), [
    (None, True, True, 0.25),  # a live client account that kept "Default": the administrator's live default
    (0.5, True, True, 0.5),  # the client's own value wins
    (None, False, True, 1.0),  # not live: the risk config's value, as before
    (None, True, False, 1.0),  # the administrator's own account: never the client default
])
def test_live_client_accounts_default_to_the_administrators_live_risk(repo, redis_, settings, client,
                                                                      risk_cfg_complete, client_pct, allow_live,
                                                                      user, expected):
    uid = repo.add_user("ann@example.com", status="active", password_hash="x") if user else None
    a = repo.add_account("client", status="active", risk_pct=client_pct, allow_live=allow_live, user_id=uid)
    repo.save_config("risk", {**risk_cfg_complete.model_dump(), "live_default_risk_pct": 0.25}, "owner")
    eng = Engine(settings.model_copy(update={"account_id": a}), client, repo.for_account(a),
                 Bus(redis_).for_account(a))
    eng.load_configs()
    assert eng.risk_cfg.limits.risk_per_trade_pct == expected


def test_a_signal_on_a_pair_this_broker_lacks_fails_alone(world):
    """One published signal the account cannot trade must not switch the account Off or stop the next one."""
    ex, a2 = world["execs"][world["a2"]], world["a2"]
    assert ex.handle_command(cmd("set_mode", mode="auto")).ok
    good = make_signal(ex.client)
    bad = Signal("quiet_range", "XAUUSD", Side.BUY, 2650.0, 2640.0, 2670.0, "test", good.bar_time,
                 good.expires_at, 1, timeframe="M5", created_at=good.created_at)  # not on the mock broker
    ex._handle_one(bad)
    assert ex.modes.mode is Mode.AUTO
    (row,) = [s for s in world["repo"].for_account(a2).signals() if s.symbol == "XAUUSD"]
    assert row.status == "failed" and "not available on this account" in row.status_reason
    ex._handle_one(good)
    assert len(world["brokers"][a2].sent) == 1 and ex.modes.mode is Mode.AUTO
