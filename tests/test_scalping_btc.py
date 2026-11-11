"""Scalping on BTCUSD as an owner-switched option (FR-52): the US-open breakout engine, the shared daily count, the
rollover guard with "auto", the shared switch module behind the API and Telegram, and the /scalp command texts."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from bot.config import StrategyConfig, load_strategy_config
from bot.domain import Side, Tick
from bot.risk import AccountState, check_entry, entry_guards, trade_group
from bot.strategies import MarketData, ScalpBreakout, SessionBreakout
from tests.conftest import FIXTURE_CONFIG

DAY = datetime(2026, 10, 14, tzinfo=UTC)  # Wednesday
TF = timedelta(minutes=5)


@pytest.fixture
def spec(client):
    return client.spec("BTCUSD")


def us_open_bars(last_close: float, range_width: float = 60.0, start_px: float = 100_000.0) -> pd.DataFrame:
    """M5 bars from the day before up to the 14:00 UTC bar (closing 14:05); the 13:30-14:00 range is about
    `range_width` wide; the last bar closes at `last_close`."""
    idx = pd.date_range(DAY - timedelta(days=1), DAY + timedelta(hours=14), freq="5min", tz="UTC")
    n = len(idx)
    rng = np.random.default_rng(3)
    close = start_px + rng.uniform(-range_width / 2, range_width / 2, n)
    open_ = np.concatenate([[start_px], close[:-1]])
    bars = pd.DataFrame({"open": open_, "high": np.maximum(open_, close) + 5, "low": np.minimum(open_, close) - 5,
                         "close": close, "tick_volume": 1, "spread": 2000}, index=idx)
    bars.iloc[-1] = [close[-2], max(close[-2], last_close) + 5, min(close[-2], last_close) - 5, last_close, 1, 2000]
    return bars


def tick(bars: pd.DataFrame, spread: float = 20.0) -> Tick:
    bid = float(bars["close"].iat[-1])
    return Tick("BTCUSD", bars.index[-1].to_pydatetime() + TF, round(bid, 2), round(bid + spread, 2))


def cfg(name: str = "scalp_breakout", **kw) -> StrategyConfig:
    base = load_strategy_config(name, FIXTURE_CONFIG)
    return StrategyConfig(name=name, version=1, magic=8, timeframe="M5", symbols=["BTCUSD"],
                          defaults={**base.defaults, **kw})


def test_us_open_breakout_buys_the_first_close_above_the_range(spec):
    bars = us_open_bars(100_120.0)
    d = ScalpBreakout().evaluate(MarketData("BTCUSD", bars, tick(bars), spec), cfg())
    s = d.signal
    assert s is not None, d.reason
    rng = bars[(bars.index >= DAY + timedelta(hours=13, minutes=30)) & (bars.index < DAY + timedelta(hours=14))]
    assert s.strategy == "scalp_breakout" and s.side is Side.BUY and "US-open range" in s.reason
    assert s.sl == pytest.approx(rng["low"].min(), abs=0.01)  # the other side of the range
    assert s.tp == pytest.approx(s.entry + 1.5 * (s.entry - s.sl), abs=0.02)
    assert s.expires_at == DAY + timedelta(hours=14, minutes=5) + timedelta(minutes=180)  # the hold, before 20:00
    late = cfg(max_hold_minutes=None)
    assert ScalpBreakout().evaluate(MarketData("BTCUSD", bars, tick(bars), spec), late).signal.expires_at == \
        DAY + timedelta(hours=20)


def test_us_open_breakout_skips_narrow_ranges_wide_spreads_and_is_off_for_session_breakout(spec):
    bars = us_open_bars(100_120.0, range_width=60.0)
    d = ScalpBreakout().evaluate(MarketData("BTCUSD", bars, tick(bars), spec), cfg(min_range_atr=5.0))
    assert d.signal is None and "too narrow" in d.reason
    d = ScalpBreakout().evaluate(MarketData("BTCUSD", bars, tick(bars, spread=60.0), spec), cfg())
    assert d.signal is None and "spread" in d.reason and "of the stop" in d.reason
    assert ScalpBreakout().evaluate(MarketData("BTCUSD", bars, tick(bars), spec), cfg()).signal is not None
    # the same rules on the Asian-range engine: the new fields are off, so nothing changes
    gb = StrategyConfig(name="session_breakout", version=1, magic=8, timeframe="M5", symbols=["BTCUSD"],
                        defaults={"range_start_utc": "13:30", "range_end_utc": "14:00", "entry_end_utc": "17:00",
                                  "exit_utc": "20:00"})
    p = gb.params_for("BTCUSD")
    assert (p.min_range_atr, p.max_spread_stop_frac, p.max_hold_minutes) == (None, None, None)
    d = SessionBreakout().evaluate(MarketData("BTCUSD", bars, tick(bars, spread=60.0), spec), gb)
    assert d.signal is not None and "Asian range" in d.reason and d.signal.expires_at == DAY + timedelta(hours=20)


def test_scalp_breakout_plan_reads_the_us_open_range(spec):
    bars = us_open_bars(100_020.0)
    plan = ScalpBreakout().plan_levels(bars, cfg(), "BTCUSD", spec)
    assert any("US-open range" in line for line in plan["lines"])
    assert any("180 min after the entry" in line for line in plan["lines"])
    assert {"buy above", "sell below", "range high", "range low"} <= set(plan["levels"])


def test_scalp_breakout_counts_with_the_scalping_trades():
    assert trade_group("scalp_breakout") == "scalp" and trade_group("scalp_reversion") == "scalp"
    assert trade_group("session_breakout") == "rule"


def test_crypto_rollover_guard_takes_the_resolved_rollover_and_never_crashes_on_auto(risk_cfg_complete, client):
    """bot/risk.py: `rollover_utc: auto` used to reach parse_hhmm; the engine now passes the rollover in force and a
    bare config value of "auto" skips the guard."""
    spec = client.spec("BTCUSD")
    now = datetime(2026, 10, 14, 20, 50, tzinfo=UTC)
    from bot.domain import Signal

    sig = Signal("scalp_reversion", "BTCUSD", Side.BUY, 100_000.0, 99_500.0, 100_500.0, "t", now,
                 now + timedelta(minutes=90), 1)
    t = Tick("BTCUSD", now, 100_000.0, 100_020.0)
    fixed = risk_cfg_complete.model_copy(update={"rollover_utc": "21:00"})
    assert entry_guards(sig, spec, t, fixed, now, None, 0, strict=True) == \
        "crypto trade would be held over rollover (swap)"
    auto = risk_cfg_complete.model_copy(update={"rollover_utc": "auto"})
    assert entry_guards(sig, spec, t, auto, now, None, 0, strict=True) is None  # unknown rollover: no guard
    assert entry_guards(sig, spec, t, auto, now, None, 0, strict=True, rollover_utc="21:00") == \
        "crypto trade would be held over rollover (swap)"
    assert entry_guards(sig, spec, t, auto, now, None, 0, strict=True, rollover_utc="23:00") is None
    st = AccountState(10_000, 10_000, 10_000)
    assert check_entry(sig, spec, t, auto, st, now, rollover_utc="23:00").allowed
    assert not check_entry(sig, spec, t, auto, st, now, rollover_utc="21:00").allowed


# --------------------------------------------------------------------------- the shared switch and /scalp


def _repo():
    from bot.config import load_risk_config
    from bot.strategy_admin import strategy_names
    from db.repo import Repo

    repo = Repo("sqlite://")
    repo.create_all()
    for name in strategy_names():
        repo.seed_config(name, load_strategy_config(name, FIXTURE_CONFIG).model_dump())
    risk = load_risk_config(FIXTURE_CONFIG).model_dump()
    risk["symbols"] = {"XAUUSD": {"max_spread_points": 300}, "BTCUSD": {"max_spread_points": 7704}}
    repo.seed_config("risk", risk)
    return repo


class _Bus:
    def read_state(self):
        return {"today": {"scalp_trades_today": {"BTCUSD": 1}}, "decisions": {}}

    def is_enabled(self, strategy, symbol):
        return True


def test_set_scalping_adds_and_removes_one_pair_and_audits(tmp_path):
    from bot import scalping
    from bot.strategy_admin import ConfigChangeRefused

    repo = _repo()
    with pytest.raises(ValueError, match="not an option"):
        scalping.set_scalping(repo, "order_block", "BTCUSD", True, config_dir=tmp_path, actor="o", source="test")
    with pytest.raises(ValueError, match="not an option"):
        scalping.set_scalping(repo, "scalp_reversion", "ETHUSD", True, config_dir=tmp_path, actor="o", source="test")
    v, note = scalping.set_scalping(repo, "scalp_reversion", "btcusd", True, config_dir=FIXTURE_CONFIG, actor="o",
                                    source="telegram")
    assert note == "lab not run"
    data = repo.active_config("scalp_reversion")[1]
    assert data["symbols"] == ["BTCUSD"] and data["overrides"]["BTCUSD"]["session"]["end_utc"] == "23:59"
    v2, _ = scalping.set_scalping(repo, "scalp_reversion", "XAUUSD", True, config_dir=FIXTURE_CONFIG, actor="o",
                                  source="dashboard")
    assert v2 == v + 1 and repo.active_config("scalp_reversion")[1]["symbols"] == ["BTCUSD", "XAUUSD"]
    scalping.set_scalping(repo, "scalp_reversion", "BTCUSD", False, config_dir=FIXTURE_CONFIG, actor="o",
                          source="telegram")
    data = repo.active_config("scalp_reversion")[1]
    assert data["symbols"] == ["XAUUSD"] and "BTCUSD" not in data["overrides"]
    rows = repo.audit_log(action="scalping")
    assert [(r.details["symbol"], r.details["enabled"], r.source) for r in rows[::-1]] == \
        [("BTCUSD", True, "telegram"), ("XAUUSD", True, "dashboard"), ("BTCUSD", False, "telegram")]
    rows = scalping.status(repo, _Bus(), FIXTURE_CONFIG)
    assert [(r["key"], r["enabled"]) for r in rows] == [("gold", True), ("btc fade", False), ("btc breakout", False)]
    assert rows[1]["today"] == 1 and rows[1]["crypto"] and rows[0]["title"] == "Scalping on Gold"
    # no spread cap for the pair: refused, nothing saved
    risk = repo.active_config("risk")[1]
    repo.save_config("risk", {**risk, "symbols": {"XAUUSD": {"max_spread_points": 300}}}, "owner")
    with pytest.raises(ConfigChangeRefused, match="no max spread"):
        scalping.set_scalping(repo, "scalp_breakout", "BTCUSD", True, config_dir=FIXTURE_CONFIG, actor="o",
                              source="telegram")
    assert repo.active_config("scalp_breakout")[1]["symbols"] == []


def test_scalp_command_parsing_and_texts():
    from bot import scalping

    assert scalping.parse_request("/scalp") == ([], None, None)
    targets, enabled, err = scalping.parse_request("/scalp gold on")
    assert [t["key"] for t in targets] == ["gold"] and enabled is True and err is None
    targets, enabled, err = scalping.parse_request("/scalp btc breakout OFF")
    assert [t["key"] for t in targets] == ["btc breakout"] and enabled is False and err is None
    targets, enabled, err = scalping.parse_request("/scalp btc on")  # both BTC engines, a button each
    assert [t["strategy"] for t in targets] == ["scalp_reversion", "scalp_breakout"] and enabled is True
    assert scalping.parse_request("/scalp on")[2].startswith("Say which")
    assert "Unknown scalping option" in scalping.parse_request("/scalp eth on")[2]
    assert "Say on or off" in scalping.parse_request("/scalp gold")[2]
    rows = [{"key": "gold", "title": "Scalping on Gold", "enabled": True, "switch": True, "crypto": False,
             "today": 2, "per_day": 10, "lab": {"verdict": "FAILED the holdout"}},
            {"key": "btc fade", "title": "Scalping on BTCUSD: band fade", "enabled": False, "switch": True,
             "crypto": True, "today": 0, "per_day": 10, "lab": None}]
    text = scalping.format_status(rows)
    assert "Scalping on Gold: ON · lab: FAILED the holdout · 2/10 today" in text
    assert "band fade: off · lab: not run" in text and "/scalp btc breakout on|off" in text
    confirm = scalping.confirm_text(rows[1:], True)
    assert "turn ON (lab: not run)" in confirm and "weekends" in confirm and "Up to 10 scalps" in confirm
    assert "weekends" not in scalping.confirm_text(rows[:1], False)


def test_scalp_help_is_registered_and_the_confirm_button_saves_then_reloads(monkeypatch):
    import asyncio

    from bot import alerts, scalping
    from bot.alerts import TelegramService
    from bot.bus import CommandType

    assert "scalp" in alerts.TELEGRAM_COMMANDS and "/scalp" in alerts.HELP
    repo = _repo()
    sent = []

    import fakeredis

    from bot import bus as bus_mod
    from bot import commands

    class Bus(bus_mod.Bus):  # a real bus (the Confirm buttons are parked on it) with the bot's answers stubbed
        def read_state(self):
            return _Bus().read_state()

        def is_enabled(self, strategy, symbol):
            return True

        def bot_online(self, stale):
            return True

        def send_command(self, cmd, timeout):
            sent.append(cmd)
            return SimpleNamespace(ok=True, message="configs reloaded")

    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    bus.beat(mode="off")  # the bot is running
    svc = TelegramService(SimpleNamespace(telegram_chat_id=1, heartbeat_stale_s=30, config_dir=FIXTURE_CONFIG),
                          bus=bus, repo=repo)
    arnold = SimpleNamespace(username="arnold", id=1)
    answer, buttons = asyncio.run(svc.scalp_command("/scalp btc fade on", 1, arnold))
    assert "turn ON" in answer and "weekends" in answer and not sent
    (yes, ok), (no, cancel) = buttons
    assert yes == f"✅ {commands.CONFIRM}: btc fade on" and ok.startswith("ok:1:")
    assert no == f"❌ {commands.CANCEL}" and cancel.startswith("no:1:")
    answer, none = asyncio.run(svc.scalp_command("/scalp"))
    assert "Scalping on BTCUSD: band fade: off" in answer and none is None
    # the Confirm button: saved once, then the bot reloads
    result, _ = asyncio.run(svc.owner_button(1, arnold, "ok", ok.split(":", 1)[1]))
    assert result.startswith("✅ scalp_reversion v2 saved: BTCUSD on (lab not run). ✅ configs reloaded")
    assert repo.active_config("scalp_reversion")[1]["symbols"] == ["BTCUSD"]
    assert [c.type for c in sent] == [CommandType.RELOAD_CONFIG] and sent[0].actor == "telegram:arnold"
    (row,) = repo.audit_log(action="scalping")
    assert row.actor == "telegram:arnold" and row.source == "telegram"
    # FR-54: a second tap does nothing, and neither does a new Confirm for what is already so (no duplicate version)
    assert asyncio.run(svc.owner_button(1, arnold, "ok", ok.split(":", 1)[1])) == (commands.EXPIRED, None)
    _, again = asyncio.run(svc.scalp_command("/scalp btc fade on", 1, arnold))
    result, _ = asyncio.run(svc.owner_button(1, arnold, "ok", again[0][1].split(":", 1)[1]))
    assert result.startswith("❌ Not changed") and "already on" in result
    assert repo.active_config("scalp_reversion")[0] == 2 and len(sent) == 1
    # the buttons used before FR-54 carried the change itself and never expired: refused
    assert asyncio.run(svc.owner_button(1, arnold, "sc", "scalp_reversion:BTCUSD:0")) == (commands.OLD_BUTTON, None)
    assert repo.active_config("scalp_reversion")[1]["symbols"] == ["BTCUSD"]
    result = asyncio.run(svc.scalp_confirm("order_block", "BTCUSD", True, "telegram:arnold"))
    assert result.startswith("❌ Not changed")
    assert len(scalping.status(repo, bus, FIXTURE_CONFIG)) == 3
