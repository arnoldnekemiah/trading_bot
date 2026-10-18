import pytest
from pydantic import ValidationError

from bot.config import RiskConfig, Settings, StrategyConfig, deep_merge, validate_config


def test_shipped_risk_config_is_incomplete_by_design(risk_cfg):
    missing = risk_cfg.missing(["EURUSD", "BTCUSD"])
    assert "limits.risk_per_trade_pct" in missing
    assert "limits.max_daily_loss_pct" in missing
    assert "symbols.BTCUSD.max_spread_points" in missing


def test_complete_risk_config_has_nothing_missing(risk_cfg_complete):
    assert risk_cfg_complete.missing(["EURUSD", "GBPUSD", "USDJPY", "BTCUSD"]) == []


def test_risk_config_rejects_bad_values():
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"limits": {"risk_per_trade_pct": -1}})
    with pytest.raises(ValidationError):
        RiskConfig.model_validate({"limits": {"unknown": 1}})


def test_strategy_overrides_merge_per_symbol(strat_cfg):
    assert strat_cfg.params_for("BTCUSD").window_start_utc == "03:00"
    assert strat_cfg.params_for("EURUSD").window_start_utc == "22:00"
    assert strat_cfg.params_for("EURUSD").vol_filter.period == 14


def test_strategy_config_validates_overrides(strat_cfg):
    data = strat_cfg.model_dump()
    data["overrides"]["EURUSD"] = {"window_start_utc": "25:00"}
    with pytest.raises(ValidationError):
        StrategyConfig.model_validate(data)
    data["overrides"] = {"XAUUSD": {}}
    with pytest.raises(ValidationError):
        StrategyConfig.model_validate(data)


def test_validate_config_by_name(strat_cfg):
    assert validate_config("quiet_range", strat_cfg.model_dump()).name == "quiet_range"
    with pytest.raises(KeyError):
        validate_config("nope", {})


def test_deep_merge_does_not_mutate():
    base = {"a": {"b": 1, "c": 2}}
    out = deep_merge(base, {"a": {"b": 9}})
    assert out == {"a": {"b": 9, "c": 2}} and base == {"a": {"b": 1, "c": 2}}


def test_empty_env_values_become_none(monkeypatch):
    monkeypatch.setenv("MT5_LOGIN", "")
    monkeypatch.setenv("MT5_PASSWORD", "")
    s = Settings(_env_file=None)
    assert s.mt5_login is None and s.mt5_password is None
