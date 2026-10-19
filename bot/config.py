"""Settings from .env (host-specific, NFR-3) and the versioned YAML configs (strategy + risk)."""

from __future__ import annotations

import copy
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[1]

_OPTIONAL_ENV = ("mt5_path", "mt5_login", "mt5_password", "mt5_server", "mt5_server_utc_offset_hours", "owner_password",
                 "telegram_token", "telegram_chat_id", "ea_files_dir", "mock_start")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    mt5_bridge: Literal["mock", "mt5linux", "native", "ea_files"] = "mock"
    mt5_bridge_host: str = "127.0.0.1"
    mt5_bridge_port: int = 18812
    mt5_bridge_timeout_s: float = 30.0  # per call; history downloads can take longer (export uses 180)
    mt5_path: str | None = None
    mt5_login: int | None = None
    mt5_password: SecretStr | None = None
    mt5_server: str | None = None
    mt5_server_utc_offset_hours: float | None = None  # None = detect from tick times
    allow_live: bool = False

    database_url: str = "postgresql+psycopg://bot:change-me@localhost:5433/trading"
    redis_url: str = "redis://localhost:6380/0"

    jwt_secret: SecretStr = SecretStr("")
    owner_username: str = "owner"
    owner_password: SecretStr | None = None  # plain dashboard password in .env (simplest), or:
    owner_password_hash: str = ""  # argon2 hash from `python -m api.auth hash` (takes precedence)

    telegram_token: SecretStr | None = None
    telegram_chat_id: int | None = None

    config_dir: Path = PROJECT_ROOT / "config"
    log_dir: Path = PROJECT_ROOT / "logs"
    ea_files_dir: Path | None = None

    mock_speed: float = 60.0
    mock_seed: int = 7
    mock_start: str | None = None  # "HH:MM" (UTC, today) or ISO datetime; default: now

    loop_interval_s: float = 0.5
    heartbeat_interval_s: float = 5.0
    heartbeat_stale_s: float = 20.0
    display_tz: str = "Africa/Kampala"

    @field_validator(*_OPTIONAL_ENV, mode="before")
    @classmethod
    def _empty_is_none(cls, v: Any) -> Any:
        return None if v == "" else v


@lru_cache
def get_settings() -> Settings:
    return Settings()


# --------------------------------------------------------------------------- risk config


class RiskLimits(BaseModel):
    """Owner-set limits. None means "not set": the bot then refuses Approve/Auto."""

    model_config = ConfigDict(extra="forbid")

    risk_per_trade_pct: float | None = Field(None, gt=0, le=100)
    max_daily_loss_pct: float | None = Field(None, gt=0, le=100)
    max_drawdown_pct: float | None = Field(None, gt=0, le=100)
    max_open_trades_total: int | None = Field(None, ge=1)
    max_open_trades_per_symbol: int | None = Field(None, ge=1)


class SymbolRisk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_spread_points: float | None = Field(None, gt=0)


class NewsGuard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    feed: bool = True  # also use the free weekly calendar feed (config/news.csv is always used)
    minutes_before: int = Field(30, ge=0)
    minutes_after: int = Field(30, ge=0)
    impact: list[str] = ["high"]


class WeekendGuard(BaseModel):
    """Forex only: no new entries from Friday `friday_cutoff_utc` until Sunday `sunday_open_utc`."""

    model_config = ConfigDict(extra="forbid")

    friday_cutoff_utc: str = "20:00"
    sunday_open_utc: str = "22:00"


class AdaptiveRisk(BaseModel):
    """Scale risk down after drawdown or in high volatility. Empty/None = no scaling."""

    model_config = ConfigDict(extra="forbid")

    # [[drawdown_pct, multiplier], ...] e.g. [[5, 0.5]] -> half risk once drawdown >= 5%
    drawdown_steps: list[tuple[float, float]] = []
    high_vol_atr_ratio: float | None = Field(None, gt=0)
    high_vol_multiplier: float = Field(1.0, gt=0, le=1)


class RiskConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    limits: RiskLimits = RiskLimits()
    symbols: dict[str, SymbolRisk] = {}
    spread_breach_seconds: int = Field(120, ge=1)
    approval_timeout_seconds: int = Field(60, ge=5)
    max_entry_drift_points: float = Field(20, ge=0)  # approve flow: refuse if price moved more than this
    rollover_utc: str = "21:00"
    crypto_block_over_rollover: bool = True
    news: NewsGuard = NewsGuard()
    weekend: WeekendGuard = WeekendGuard()
    adaptive: AdaptiveRisk = AdaptiveRisk()
    drift_tolerance: dict[str, float] = {"win_rate": 0.10, "avg_r": 0.25, "profit_factor": 0.4}

    def symbol(self, base: str) -> SymbolRisk:
        return self.symbols.get(base, SymbolRisk())

    def missing(self, symbols: list[str]) -> list[str]:
        """Settings the owner still has to fill before orders can be placed."""
        out = [f"limits.{k}" for k, v in self.limits.model_dump().items() if v is None]
        out += [f"symbols.{s}.max_spread_points" for s in symbols if self.symbol(s).max_spread_points is None]
        return out


# --------------------------------------------------------------------------- strategy config


class VolFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal["atr", "bbwidth"] = "atr"
    period: int = Field(14, ge=2)
    lookback_days: int = Field(20, ge=2)
    max_percentile: float = Field(40, gt=0, le=100)


class EntryRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: Literal["rsi", "bollinger"] = "rsi"
    rsi_period: int = Field(14, ge=2)
    rsi_buy_below: float = Field(30, ge=0, le=100)
    rsi_sell_above: float = Field(70, ge=0, le=100)
    bb_period: int = Field(20, ge=2)
    bb_std: float = Field(2.0, gt=0)
    edge_tolerance_atr: float = Field(0.15, ge=0)


class ExitRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tp: Literal["mid", "opposite"] = "mid"
    sl_atr_mult: float = Field(1.0, gt=0)


class Management(BaseModel):
    model_config = ConfigDict(extra="forbid")

    breakeven_at_r: float | None = Field(None, gt=0)
    trail_atr_mult: float | None = Field(None, gt=0)


class QuietRangeParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window_start_utc: str = "22:00"
    window_minutes: int = Field(60, ge=5, le=24 * 60)
    range_bars: int = Field(12, ge=2)
    vol_filter: VolFilter = VolFilter()
    entry: EntryRules = EntryRules()
    exit: ExitRules = ExitRules()
    management: Management = Management()

    @field_validator("window_start_utc")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        parse_hhmm(v)
        return v


class StrategyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    version: int = 1
    magic: int = Field(ge=1)
    timeframe: str = "M5"
    symbols: list[str]
    defaults: dict[str, Any] = {}
    overrides: dict[str, dict[str, Any]] = {}

    @model_validator(mode="after")
    def _validate_params(self) -> StrategyConfig:
        for s in self.symbols:
            self.params_for(s)  # raises if any symbol's merged params are invalid
        unknown = set(self.overrides) - set(self.symbols)
        if unknown:
            raise ValueError(f"overrides for symbols not in `symbols`: {sorted(unknown)}")
        return self

    def params_for(self, symbol: str) -> QuietRangeParams:
        merged = deep_merge(self.defaults, self.overrides.get(symbol, {}))
        return QuietRangeParams.model_validate(merged)


# --------------------------------------------------------------------------- helpers


def parse_hhmm(v: str) -> tuple[int, int]:
    try:
        h, m = (int(x) for x in v.split(":"))
    except ValueError as e:
        raise ValueError(f"expected HH:MM, got {v!r}") from e
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"expected HH:MM, got {v!r}")
    return h, m


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_yaml(path: Path) -> dict:
    with open(path) as f:
        return yaml.safe_load(f) or {}


def load_risk_config(config_dir: Path | None = None) -> RiskConfig:
    config_dir = config_dir or get_settings().config_dir
    return RiskConfig.model_validate(load_yaml(config_dir / "risk.yaml"))


def load_strategy_config(name: str, config_dir: Path | None = None) -> StrategyConfig:
    config_dir = config_dir or get_settings().config_dir
    return StrategyConfig.model_validate(load_yaml(config_dir / "strategies" / f"{name}.yaml"))


CONFIG_MODELS: dict[str, type[BaseModel]] = {"risk": RiskConfig, "quiet_range": StrategyConfig}


def validate_config(name: str, data: dict) -> BaseModel:
    """Validate a config payload by name (used by the API/dashboard Settings page)."""
    if name not in CONFIG_MODELS:
        raise KeyError(f"unknown config {name!r}")
    return CONFIG_MODELS[name].model_validate(data)
