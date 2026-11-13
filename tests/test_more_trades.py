"""FR-58: the "more trades" preset (config/profiles/more_trades.yaml). A profile may now keep the strategies it does
not name and carry a guarded `risk:` block; the preset loosens the live pairs' filters and the trade caps, never
the loss limits, the risk amounts or the spread caps."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from bot.config import PROJECT_ROOT, RiskConfig, load_risk_config, load_strategy_config, validate_config
from bot.domain import Side, Signal, Tick
from bot.instruments import is_crypto
from bot.news import NewsEvent, StaticCalendar
from bot.risk import AccountState, check_entry, entry_drift, entry_guards
from bot.strategy_admin import (
    ConfigChangeRefused,
    _flat,
    apply_profile,
    load_profile,
    nest_params,
    profile_changes,
    strategy_names,
)
from db.repo import Repo
from tests.conftest import FIXTURE_CONFIG

PROFILES = PROJECT_ROOT / "config" / "profiles"
MORE = load_profile(PROFILES / "more_trades.yaml")
ACTIVE = load_profile(PROFILES / "active.yaml")
NOW = datetime(2026, 10, 14, 10, 0, tzinfo=UTC)  # a Wednesday, London session

# what the preset changes on purpose: (strategy, symbol) -> the params that differ from active.yaml
CHANGED = {
    ("session_breakout", "EURUSD"): {"htf_trend": "none"},
    ("session_breakout", "USDJPY"): {"htf_trend": "none"},
    ("session_breakout", "XAUUSD"): {"htf_trend": "none"},
    ("order_block", "USDJPY"): {"displacement_atr": 1.2},
    ("order_block", "GBPUSD"): {"session.start_utc": "07:00"},
    ("volume_profile", "GBPUSD"): {"setups": ["breakout", "va_reversal", "poc_bounce"]},
    ("volume_profile", "XAUUSD"): {"setups": ["breakout", "va_reversal", "poc_bounce"]},
}
RISK = {"trades_per_day_scope": "strategy_pair", "max_trades_per_symbol_per_day": 3,
        "limits.max_open_trades_per_symbol": 2, "limits.max_open_trades_total": 8, "max_entry_drift_points": None,
        "infra_grace_seconds": 120, "news.minutes_before": 15, "news.minutes_after": 15}


def _repo(risk_overrides: dict | None = None) -> Repo:
    """Every strategy seeded from the test configs, the scalper on gold switched on, and a complete risk config with
    a spread cap for each pair the preset trades. `risk_overrides`: dotted values of the risk config before."""
    from bot.config import deep_merge

    repo = Repo("sqlite://")
    repo.create_all()
    for name in strategy_names():
        repo.seed_config(name, load_strategy_config(name, FIXTURE_CONFIG).model_dump())
    scalp = repo.active_config("scalp_reversion")[1]
    repo.save_config("scalp_reversion", {**scalp, "symbols": ["XAUUSD"]}, "owner", "scalping on gold")
    risk = load_risk_config(FIXTURE_CONFIG).model_dump()
    risk["limits"] = {"risk_per_trade_pct": 1.0, "max_daily_loss_pct": 3.0, "max_drawdown_pct": 10.0,
                      "max_open_trades_total": 4, "max_open_trades_per_symbol": 1}
    risk["symbols"] = {s: {"max_spread_points": v} for s, v in
                       {"EURUSD": 30, "GBPUSD": 30, "USDJPY": 30, "XAUUSD": 300, "BTCUSD": 5000}.items()}
    risk.update(trades_per_day_scope="pair", max_trades_per_symbol_per_day=1, max_entry_drift_points=20)
    repo.save_config("risk", deep_merge(risk, nest_params(risk_overrides or {})), "owner")
    return repo


def _risk_after(repo: Repo) -> RiskConfig:
    return validate_config("risk", repo.active_config("risk")[1])  # type: ignore[return-value]


# ------------------------------------------------------------------ the preset file


def test_the_preset_is_the_active_profile_with_only_the_listed_changes():
    assert MORE["keep_others"] is True and MORE["risk"] == RISK
    expected = {(n, s) for n, per in ACTIVE["strategies"].items() for s in per if not is_crypto(s)}
    assert {(n, s) for n, per in MORE["strategies"].items() for s in per} == expected
    for (name, sym) in sorted(expected):
        before, after = ACTIVE["strategies"][name][sym]["params"], MORE["strategies"][name][sym]["params"]
        diff = {k: v for k, v in after.items() if before.get(k) != v}
        assert diff == CHANGED.get((name, sym), {}), (name, sym)
        assert set(before) <= set(after)  # nothing of the active setting dropped
        evidence = MORE["strategies"][name][sym]["evidence"]
        assert ("more_trades (FR-58)" in evidence) is ((name, sym) in CHANGED)


def test_the_preset_validates_for_every_strategy_and_applies():
    repo = _repo()
    versions = apply_profile(repo, MORE, config_dir=FIXTURE_CONFIG)
    assert set(versions) == {"order_block", "session_breakout", "supply_demand", "volume_profile", "risk"}
    sb = validate_config("session_breakout", repo.active_config("session_breakout")[1])
    assert sb.params_for("XAUUSD").htf_trend == "none" and sb.symbols == ["EURUSD", "USDJPY", "XAUUSD"]
    ob = validate_config("order_block", repo.active_config("order_block")[1])
    assert ob.params_for("USDJPY").displacement_atr == 1.2 and ob.params_for("GBPUSD").session.start_utc == "07:00"
    vp = validate_config("volume_profile", repo.active_config("volume_profile")[1])
    assert vp.params_for("XAUUSD").setups == ["breakout", "va_reversal", "poc_bounce"]


# ------------------------------------------------------------------ keep_others


def test_strategies_the_preset_does_not_name_keep_their_settings():
    """Without keep_others the profile would switch off the scalper on gold (and every other strategy it names
    not)."""
    repo = _repo()
    before = {n: repo.active_config(n) for n in ("scalp_reversion", "scalp_breakout", "trend_pullback", "quiet_range")}
    apply_profile(repo, MORE, config_dir=FIXTURE_CONFIG)
    assert {n: repo.active_config(n) for n in before} == before
    assert repo.active_config("scalp_reversion")[1]["symbols"] == ["XAUUSD"]


def test_without_keep_others_a_profile_still_switches_the_rest_off():
    repo = _repo()
    plain = {k: v for k, v in MORE.items() if k not in ("keep_others", "risk")}
    apply_profile(repo, plain, config_dir=FIXTURE_CONFIG)
    assert repo.active_config("scalp_reversion")[1]["symbols"] == []  # as before FR-58


# ------------------------------------------------------------------ the risk block


def test_the_risk_block_changes_only_the_values_it_names_in_one_new_version():
    repo = _repo()
    before_version, raw = repo.active_config("risk")
    before = validate_config("risk", raw).model_dump()  # normalised, as the profile saves it
    apply_profile(repo, MORE, config_dir=FIXTURE_CONFIG)
    after_version, after = repo.active_config("risk")
    assert after_version == before_version + 1
    a, b = _flat({k: v for k, v in before.items() if k != "version"}), _flat({k: v for k, v in after.items()
                                                                              if k != "version"})
    changed = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
    assert changed == {k for k, v in RISK.items() if a.get(k) != v}  # the named values, and nothing else
    assert {k: b[k] for k in RISK} == RISK
    for kept in ("limits.risk_per_trade_pct", "limits.max_daily_loss_pct", "limits.max_drawdown_pct"):
        assert b[kept] == a[kept]
    assert after["symbols"] == before["symbols"]  # spread caps untouched
    comment = max(repo.config_versions("risk"), key=lambda v: v.version).comment
    assert comment.startswith("profile more_trades: ") and "trades_per_day_scope" in comment


@pytest.mark.parametrize("key", ["limits.max_daily_loss_pct", "limits.max_drawdown_pct", "limits.risk_per_trade_pct",
                                 "max_weekly_loss_pct", "live_default_risk_pct", "min_lot_max_risk_pct",
                                 "symbols.EURUSD.max_spread_points", "symbols", "drawdown_peak_since"])
def test_a_profile_may_not_touch_loss_limits_risk_amounts_or_spread_caps(tmp_path, key):
    bad = copy.deepcopy(MORE)
    bad["risk"] = {**bad["risk"], key: 50}
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(bad))
    with pytest.raises(ConfigChangeRefused, match="a profile may not change"):
        load_profile(path)


def test_an_invalid_risk_value_refuses_the_whole_profile_and_saves_nothing():
    repo = _repo()
    before = {n: repo.active_config(n)[0] for n in [*strategy_names(), "risk"]}
    bad = {**MORE, "risk": {**MORE["risk"], "max_trades_per_symbol_per_day": 0}}
    with pytest.raises(ConfigChangeRefused, match="invalid risk settings"):
        apply_profile(repo, bad, config_dir=FIXTURE_CONFIG)
    assert {n: repo.active_config(n)[0] for n in before} == before


def test_the_dry_run_shows_current_and_new_values_and_saves_nothing():
    repo = _repo()
    before = {n: repo.active_config(n)[0] for n in [*strategy_names(), "risk"]}
    lines = profile_changes(repo, MORE, config_dir=FIXTURE_CONFIG)
    assert {n: repo.active_config(n)[0] for n in before} == before
    assert "risk trades_per_day_scope: pair -> strategy_pair" in lines
    assert "risk max_trades_per_symbol_per_day: 1 -> 3" in lines
    assert "risk limits.max_open_trades_per_symbol: 1 -> 2" in lines
    assert "risk max_entry_drift_points: 20.0 -> None" in lines
    assert "risk news.minutes_before: 30 -> 15" in lines
    assert "scalp_reversion: kept as it is (XAUUSD)" in lines
    assert any(line.startswith("session_breakout XAUUSD: htf_trend") and line.endswith("-> none") for line in lines)
    applied = _repo()
    apply_profile(applied, MORE, config_dir=FIXTURE_CONFIG)
    again = profile_changes(applied, MORE, config_dir=FIXTURE_CONFIG)
    assert all("->" not in line or line.endswith("(unchanged)") for line in again)  # applied: nothing left to change


# ------------------------------------------------------------------ what the preset's risk values let through


@pytest.fixture
def loose() -> RiskConfig:
    repo = _repo()
    apply_profile(repo, MORE, config_dir=FIXTURE_CONFIG)
    return _risk_after(repo)


@pytest.fixture
def tight() -> RiskConfig:
    return _risk_after(_repo())


def _signal(symbol: str, spec, tick: Tick, strategy: str = "order_block", stop: float = 0.0020) -> Signal:
    entry = tick.price_for(Side.BUY)
    return Signal(strategy, symbol, Side.BUY, spec.round_price(entry), spec.round_price(entry - stop),
                  spec.round_price(entry + 2 * stop), "t", NOW, NOW + timedelta(hours=3), 1)


def _state(**kw) -> AccountState:
    return AccountState(equity=10_000.0, day_start_equity=10_000.0, peak_equity=10_000.0, **kw)


def _tick(client, symbol: str) -> Tick:
    t = client.tick(symbol)
    return Tick(symbol, NOW, t.bid, t.ask)


def test_a_second_strategy_trades_the_same_pair_the_same_day(client, loose, tight):
    spec, tick = client.spec("EURUSD"), _tick(client, "EURUSD")
    sig = _signal("EURUSD", spec, tick, "session_breakout")
    used = _state(trade_counts={("EURUSD", "order_block"): 1})
    assert "already traded EURUSD today" in check_entry(sig, spec, tick, tight, used, NOW).reason
    assert check_entry(sig, spec, tick, loose, used, NOW).allowed
    third = _state(trade_counts={("EURUSD", "session_breakout"): 3})
    assert not check_entry(sig, spec, tick, loose, third, NOW).allowed  # 3 a day per strategy and pair


def test_a_second_open_trade_per_pair_is_allowed_and_a_third_is_not(client, loose, tight):
    spec, tick = client.spec("EURUSD"), _tick(client, "EURUSD")
    sig = _signal("EURUSD", spec, tick)
    one = _state(open_total=1, open_by_symbol={"EURUSD": 1})
    assert not check_entry(sig, spec, tick, tight, one, NOW).allowed
    assert check_entry(sig, spec, tick, loose, one, NOW).allowed
    two = _state(open_total=2, open_by_symbol={"EURUSD": 2})
    assert "open trades on EURUSD >= max 2" in check_entry(sig, spec, tick, loose, two, NOW).reason
    seven = _state(open_total=8, open_by_symbol={})
    assert "open trades 8 >= max 8" in check_entry(sig, spec, tick, loose, seven, NOW).reason


def test_a_bitcoin_scalp_that_moved_191_points_is_sent_and_a_move_past_03r_is_not(client, loose, tight):
    """11 Nov 2026: refused at a 20-point cap (a $0.20 move on BTCUSD). The 0.3R rule stays."""
    spec = client.spec("BTCUSD")
    assert spec.point == pytest.approx(0.01)
    sig = Signal("scalp_reversion", "BTCUSD", Side.SELL, 75_000.0, 75_115.0, 74_885.0, "t", NOW,
                 NOW + timedelta(hours=1), 1)
    moved = Tick("BTCUSD", NOW, 75_001.91, 75_011.91)  # a sell is priced at the bid: 191 points
    assert entry_drift(sig, spec, moved, tight)[0] is not None
    why, pts = entry_drift(sig, spec, moved, loose)
    assert why is None and pts == pytest.approx(191)
    far = Tick("BTCUSD", NOW, 75_040.0, 75_050.0)  # 0.35R
    assert "0.35 of the stop distance" in entry_drift(sig, spec, far, loose)[0]


def test_a_high_impact_event_pauses_entries_15_minutes_before_not_30(client, loose, tight):
    spec, tick = client.spec("EURUSD"), _tick(client, "EURUSD")
    sig = _signal("EURUSD", spec, tick)
    news = StaticCalendar([NewsEvent(NOW + timedelta(minutes=20), "USD", "high", "CPI")])
    assert "news blackout" in (entry_guards(sig, spec, tick, tight, NOW, news, 0, strict=True) or "")
    assert entry_guards(sig, spec, tick, loose, NOW, news, 0, strict=True) is None  # 20 min ahead: still trades
    at_14 = NOW + timedelta(minutes=6)
    assert "news blackout" in (entry_guards(sig, spec, tick, loose, at_14, news, 0, strict=True) or "")


def test_the_preset_leaves_the_seed_risk_config_alone():
    seed = yaml.safe_load(Path(PROJECT_ROOT / "config" / "risk.yaml").read_text())
    assert seed["limits"]["max_open_trades_per_symbol"] == 1 and seed["trades_per_day_scope"] == "pair"
