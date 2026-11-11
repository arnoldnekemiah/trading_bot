"""Settings from .env (host-specific, NFR-3) and the versioned YAML configs (strategy + risk)."""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from bot.instruments import normalise

PROJECT_ROOT = Path(__file__).resolve().parents[1]

_OPTIONAL_ENV = ("mt5_path", "mt5_login", "mt5_password", "mt5_server", "mt5_server_utc_offset_hours", "owner_password",
                 "telegram_token", "telegram_chat_id", "ea_files_dir", "mock_start", "openrouter_api_key")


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

    # multi-account: single = today's one-owner bot (strategies + execution on account 1); signal = the central
    # signal engine (publishes, never trades); executor = one client account trading the published signals
    role: Literal["single", "signal", "executor"] = "single"
    account_id: int = 1
    feed_max_age_s: float = 90.0  # an executor ignores published signals older than this (price has moved on)

    database_url: str = "postgresql+psycopg://bot:change-me@localhost:5433/trading"
    redis_url: str = "redis://localhost:6380/0"

    jwt_secret: SecretStr = SecretStr("")
    owner_username: str = "owner"
    owner_password: SecretStr | None = None  # plain dashboard password in .env (simplest), or:
    owner_password_hash: str = ""  # argon2 hash from `python -m api.auth hash` (takes precedence)
    # users and access (FR-28, FR-29)
    auth_enc_key: SecretStr = SecretStr("")  # encrypts 2FA secrets at rest; never change it once users enrolled
    public_url: str = "http://localhost:8501"  # the dashboard's address, used in invite links
    node_public_key: str = ""  # trading node's public key: client MT5 passwords are sealed to it (bot/sealed.py)
    telegram_bot_username: str = ""  # e.g. NeketraderBot: dashboards then show a t.me link to connect Telegram

    telegram_token: SecretStr | None = None
    telegram_chat_id: int | None = None
    # Telegram user ids that may control the bot from the admin chat ("123,456"); empty = the private chat's owner,
    # or a group's own Telegram admins (FR-54, bot/telegram_auth.py). /whoami shows an id.
    telegram_admin_ids: str = ""

    # Telegram conversation mode (bot/assistant.py) through OpenRouter; off while the key is empty
    openrouter_api_key: SecretStr | None = None
    openrouter_model: str = "anthropic/claude-sonnet-5.5"  # any OpenRouter model id, or "@preset/<name>"
    openrouter_fallback_models: str = "anthropic/claude-haiku-5.5"  # comma-separated, tried in order on errors
    openrouter_app_url: str = "http://localhost:8501"  # sent as HTTP-Referer (OpenRouter app attribution)
    assistant_history_messages: int = 20  # remembered messages per chat (user + assistant)
    # FR-56: what the conversation may cost. 0 = no cap (the owner sets one); the usage is counted either way and
    # shown in the daily summary. Commands never depend on it
    assistant_daily_usd_cap: float = 0.0
    assistant_max_per_minute: int = 10  # plain messages answered per chat per minute

    config_dir: Path = PROJECT_ROOT / "config"
    log_dir: Path = PROJECT_ROOT / "logs"
    reports_dir: Path = PROJECT_ROOT / "reports"  # session PDFs (bot) and research PDFs
    ea_files_dir: Path | None = None

    mock_speed: float = 60.0
    mock_seed: int = 7
    mock_start: str | None = None  # "HH:MM" (UTC, today) or ISO datetime; default: now

    log_file_level: str = "INFO"  # logs/<component>.jsonl level; DEBUG logs every MT5 call (~700 MB/day)
    loop_interval_s: float = 0.5
    # A candle that closed while the bot was down or reconnecting is still evaluated when its close is at most
    # this many seconds ago (FR-46); older ones are counted as missed. 0 = never catch up.
    candle_catch_up_s: int = 120
    heartbeat_interval_s: float = 5.0
    heartbeat_stale_s: float = 20.0
    display_tz: str = "Africa/Kampala"
    # instruments the bot analyses and briefs on (favourites first), whether or not a strategy trades them;
    # crypto pairs listed here are left out (the bot does not trade crypto, bot.instruments)
    watchlist: str = "XAUUSD,EURUSD,GBPUSD,USDJPY"
    briefing_utc: str = "06:00"  # Telegram morning briefing (09:00 Kampala); empty = no briefing
    ai_scan_minutes: int = 60  # AI scanner (FR-36, /ai on): minutes between scans of the watchlist
    # dead-man's switch: the bot GETs this URL every minute while its loop, Redis and Postgres are healthy, so an
    # outside service (e.g. healthchecks.io) warns the owner when the whole host is down. Empty = off.
    healthcheck_url: str = ""

    @property
    def watchlist_symbols(self) -> list[str]:
        return normalise(self.watchlist.split(","))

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


DEFAULT_DEVIATION_POINTS = 10


class SymbolRisk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_spread_points: float | None = Field(None, gt=0)
    # Max price deviation (points) a market order accepts (FR-46). Null = half the spread cap, at least 10 points:
    # a fixed 10 points was $0.01 on gold and invited requotes.
    deviation_points: int | None = Field(None, ge=0)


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


AI_GRADES = ("strong", "moderate", "weak")
SCAN_SESSION_NAMES = ("Sydney", "Tokyo", "London", "New York")


class AiLimits(BaseModel):
    """How often the AI scanner trades (FR-36, FR-41): the administrator's choices, saved with the risk config and
    edited on Administration -> Instruments. The defaults are the scanner's rules before 2026-11-01."""

    model_config = ConfigDict(extra="forbid")

    # pairs the scanner trades by itself in Auto; its ideas on other pairs are paper-tracked (Approve: Yes/No)
    auto_symbols: list[str] = ["USDJPY", "XAUUSD"]
    # grades it trades by itself in Auto; the others ask Yes/No (entry plans: paper)
    auto_grades: list[Literal["strong", "moderate", "weak"]] = ["strong", "moderate"]
    max_per_scan: int = Field(1, ge=1, le=10)  # ideas acted on (traded, planned or asked) per scan, per account
    max_open: int = Field(2, ge=1, le=20)  # AI trades open at once; a waiting entry plan holds one too
    max_trades_per_symbol_per_day: int = Field(1, ge=1, le=20)  # the AI's own count, apart from the strategies'
    sessions: list[Literal["Sydney", "Tokyo", "London", "New York"]] = ["London", "New York"]  # forex/gold scans
    # crypto scan hours: unused since the bot stopped trading crypto (2026-11-01); kept so older versions load
    crypto_start_utc: int = Field(7, ge=0, le=23)
    crypto_end_utc: int = Field(21, ge=1, le=24)

    @field_validator("auto_symbols")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return sorted(normalise(v))  # crypto left out: never traded

    @model_validator(mode="after")
    def _hours(self) -> AiLimits:
        if self.crypto_end_utc <= self.crypto_start_utc:
            raise ValueError("ai.crypto_end_utc must be after ai.crypto_start_utc")
        return self


class StrategyPause(BaseModel):
    """Per strategy and pair brakes (FR-49, owner-set, null = off): the pair is switched off (audited, alerted; the
    owner switches it back on) after this many losing live trades in a row, or once its closed trades today sum to
    this many R lost."""

    model_config = ConfigDict(extra="forbid")

    max_consecutive_losses: int | None = Field(None, ge=2)
    max_daily_loss_r: float | None = Field(None, gt=0)


class RiskConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    limits: RiskLimits = RiskLimits()
    # Portfolio brakes (FR-49, owner-set, null = off). Weekly loss: the bot's own trades since Monday's trading day
    # start, in % as the daily limit, hit -> Off. Open risk: no new entry when the open bot positions' risk to their
    # stops plus the new trade's exceeds this % of equity.
    max_weekly_loss_pct: float | None = Field(None, gt=0, le=100)
    max_open_risk_pct: float | None = Field(None, gt=0, le=100)
    strategy_pause: StrategyPause = StrategyPause()
    # FR-49: switch a strategy-pair off by itself when its live results fall significantly below its backtest
    # (bot.analytics.scorecards drift rows with `significant`, checked once a trading day); off = the daily
    # Telegram message with its switch-off buttons only
    drift_auto_pause: bool = False
    symbols: dict[str, SymbolRisk] = {}
    spread_breach_seconds: int = Field(120, ge=1)
    # MT5 link lost while trading: keep the owner's mode (no orders can be sent anyway) for this long, then fall
    # back to Off with an alert. 0 = fall back at the first failed health check.
    connection_grace_seconds: int = Field(60, ge=0, le=3600)
    # Redis or Postgres unreachable while trading: keep the owner's mode this long (no new entries meanwhile; open
    # trades keep their broker-side SL/TP), then fall back to Off. 0 = fall back at the first failure. Trade-off:
    # while Redis is down the dashboard and Telegram cannot send /stop either.
    infra_grace_seconds: int = Field(0, ge=0, le=600)
    approval_timeout_seconds: int = Field(300, ge=5)
    # Approve flow: refuse the order if price moved more than this fraction of the stop distance since the signal
    # (scales with the trade: 20 points is nothing on gold), and optionally more than an absolute number of points.
    max_entry_drift_r: float = Field(0.3, gt=0)
    max_entry_drift_points: float | None = Field(None, ge=0)
    # Broker rollover (swap) time, UTC: "HH:MM", or "auto" = the broker's server midnight, from the terminal's
    # server-time offset (follows the broker's daylight saving; FR-46). The zone/scalp time exits follow it.
    rollover_utc: str = "21:00"
    # The day the daily loss limit and the trades-per-day counts run on (FR-46): "utc" = the UTC calendar day;
    # "broker" = from one rollover to the next (the broker's trading day, as the statement shows it).
    trading_day: Literal["utc", "broker"] = "utc"
    # Whose turn a trades-per-pair-per-day count is (FR-46): "pair" = all rule strategies share one count per pair
    # (the first to fire takes the day); "strategy_pair" = each strategy has its own count per pair, which is what
    # every single-engine backtest assumed. The scalping strategy and the AI keep their own counts either way.
    trades_per_day_scope: Literal["pair", "strategy_pair"] = "pair"
    crypto_block_over_rollover: bool = True
    # The drawdown limit measures from the peak of the bot's own result since this ISO-8601 instant (UTC). Balance
    # changes no longer move it (each trade counts in % of the equity it was sized on); the owner sets this to start
    # the count afresh, e.g. on a new account. Null = all-time peak.
    drawdown_peak_since: str | None = None
    # Small accounts (owner's choice, null = off): when the risk-based size is below the broker's minimum lot, trade
    # the minimum lot anyway if it risks at most this % of equity (100 = always, as long as one stop-out cannot cost
    # more than the whole equity). With null such signals are refused ("size below the minimum").
    min_lot_max_risk_pct: float | None = Field(None, gt=0, le=100)
    # Live client accounts (owner's choice, null = the risk per trade above): the risk per trade of a client account
    # allowed to trade live whose client kept "Default"; never above the risk per trade above. A client's own value
    # always wins. Set on Administration -> Accounts.
    live_default_risk_pct: float | None = Field(None, gt=0, le=100)
    # Currency exposure cap (owner's choice, null = off): no new entry when this many open bot trades already hold
    # the same currency in the same direction (EURUSD sell + GBPUSD sell are both long USD).
    max_same_currency_direction: int | None = Field(None, ge=1)
    # Trades per pair per UTC day of the rule strategies (and manual test trades); the AI scanner has its own count,
    # ai.max_trades_per_symbol_per_day, so one never uses up the other's turn (owner decision 2026-11-01).
    max_trades_per_symbol_per_day: int = Field(1, ge=1, le=20)
    # Trades per pair per UTC day of the scalping strategy (scalp_reversion), its own count apart from the other
    # rule strategies and the AI (owner decision 2026-11-02, FR-43); the owner sets it on Administration -> Instruments.
    scalp_trades_per_symbol_per_day: int = Field(1, ge=1, le=50)
    ai: AiLimits = AiLimits()
    news: NewsGuard = NewsGuard()
    weekend: WeekendGuard = WeekendGuard()
    adaptive: AdaptiveRisk = AdaptiveRisk()
    drift_tolerance: dict[str, float] = {"win_rate": 0.10, "avg_r": 0.25, "profit_factor": 0.4}

    @field_validator("drawdown_peak_since")
    @classmethod
    def _iso(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        try:
            datetime.fromisoformat(v)
        except ValueError as e:
            raise ValueError(f"drawdown_peak_since must be an ISO-8601 date/time, got {v!r}") from e
        return v

    @field_validator("rollover_utc")
    @classmethod
    def _rollover(cls, v: str) -> str:
        if v != "auto":
            parse_hhmm(v)
        return v

    @property
    def drawdown_peak_since_dt(self) -> datetime | None:
        if self.drawdown_peak_since is None:
            return None
        dt = datetime.fromisoformat(self.drawdown_peak_since)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)

    @property
    def rollover_is_auto(self) -> bool:
        return self.rollover_utc == "auto"

    def symbol(self, base: str) -> SymbolRisk:
        return self.symbols.get(base, SymbolRisk())

    def deviation_for(self, base: str) -> int:
        """Max price deviation (points) for a market order on `base`: the owner's value, else half the spread cap
        and at least DEFAULT_DEVIATION_POINTS."""
        s = self.symbol(base)
        if s.deviation_points is not None:
            return s.deviation_points
        cap = s.max_spread_points
        return max(DEFAULT_DEVIATION_POINTS, int(round(cap / 2))) if cap else DEFAULT_DEVIATION_POINTS

    def max_trades_per_day(self, group: str) -> int:
        """Trades per pair per UTC day of a trade group (bot.risk.trade_group): the AI scanner's own count, the
        scalping strategy's own count, or the rule strategies' (and manual trades')."""
        if group == "ai":
            return self.ai.max_trades_per_symbol_per_day
        if group == "scalp":
            return self.scalp_trades_per_symbol_per_day
        return self.max_trades_per_symbol_per_day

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
    # Skip a close that overshot the range edge by more than this many ATR (a stop that small is noise).
    max_edge_overshoot_atr: float | None = Field(None, ge=0)


class ExitRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tp: Literal["mid", "opposite"] = "mid"
    sl_atr_mult: float = Field(1.0, gt=0)


class Management(BaseModel):
    """Open-trade management (FR-13), the same live, in paper trades and in backtests: move the stop to the entry
    once the trade is breakeven_at_r R in profit; trail it trail_atr_mult x ATR (strategy timeframe) behind the
    price, starting once the trade is trail_after_r R in profit (at once when null). The stop only ever moves in
    the trade's favour; R is always measured against the initial stop."""

    model_config = ConfigDict(extra="forbid")

    breakeven_at_r: float | None = Field(None, gt=0)
    trail_atr_mult: float | None = Field(None, gt=0)
    trail_after_r: float | None = Field(None, gt=0)
    # FR-48 exits, lab-tested first (research/exits.py), all off by default:
    # partial take-profit: close partial_fraction of the position once the trade is partial_tp_r R in profit, the
    # rest runs to the target (needs at least two minimum lots live);
    partial_tp_r: float | None = Field(None, gt=0)
    partial_fraction: float = Field(0.5, gt=0, lt=1)
    # stale exit: close a trade that is less than stale_min_r R in profit stale_after_bars strategy bars after entry
    stale_after_bars: int | None = Field(None, ge=1)
    stale_min_r: float = Field(0.3, ge=0)
    # a stop is only moved when the move is at least this many R (the trade's initial risk): without it every small
    # improvement of a trailing stop is one more modify request at the broker. Null = any improvement (FR-56)
    min_step_r: float | None = Field(None, gt=0)

    @property
    def enabled(self) -> bool:
        return any(v is not None for v in (self.breakeven_at_r, self.trail_atr_mult, self.partial_tp_r,
                                           self.stale_after_bars))


class VolBand(BaseModel):
    """Volatility filter (FR-48): trade only while the ATR's percentile rank over the last lookback_bars bars lies
    inside [min_percentile, max_percentile] (the quiet-range engine's idea, for the gold strategies)."""

    model_config = ConfigDict(extra="forbid")

    lookback_bars: int = Field(1920, ge=50)  # 20 days of M15
    min_percentile: float = Field(0, ge=0, le=100)
    max_percentile: float = Field(100, ge=0, le=100)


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


def validate_tz(v: str | None) -> str | None:
    if v is None:
        return None
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"unknown time zone {v!r}") from e
    return v


class SessionWindow(BaseModel):
    """Entries only when the closed bar ends inside [start_utc, end_utc) (may cross midnight). The times are read
    on the clock of `tz` (e.g. "Europe/London", so the window follows daylight saving); UTC when tz is null."""

    model_config = ConfigDict(extra="forbid")

    start_utc: str = "07:00"
    end_utc: str = "17:00"
    tz: str | None = None

    @field_validator("start_utc", "end_utc")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        parse_hhmm(v)
        return v

    @field_validator("tz")
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        return validate_tz(v)


# Bigger-trend filter: trade only in the direction of the last CLOSED H1 / H4 bar against its EMA(50).
HtfTrend = Literal["none", "h1", "h4"]


class TradeExit(BaseModel):
    """Exits shared by the price-action engines: TP as an R multiple, time stop, no swap by default."""

    model_config = ConfigDict(extra="forbid")

    rr: float = Field(2.0, gt=0)  # take profit at rr x the initial risk
    # FR-48: "structure" targets the next opposing level (zones: the nearest opposite zone or confirmed swing) when
    # it is at least min_target_r R away, else rr x the risk as before
    tp: Literal["rr", "structure"] = "rr"
    min_target_r: float = Field(1.0, gt=0)
    sl_buffer_atr: float = Field(0.2, ge=0)  # SL beyond the zone/level by this many ATR
    min_stop_atr: float = Field(0.0, ge=0)  # skip signals whose stop is smaller than this many ATR (0 = off)
    max_stop_atr: float | None = Field(None, gt=0)  # ... or larger than this many ATR (null = off)
    max_hold_minutes: int = Field(480, ge=15)
    exit_before_rollover: bool = True  # close before the daily rollover (no swap)
    # Broker rollover (swap) time the time exit stays ahead of. The lab copies risk.yaml's rollover_utc here so the
    # strategy stays pure and the config states what was tested; the engine warns when the two differ.
    rollover_utc: str = "21:00"

    @field_validator("rollover_utc")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        parse_hhmm(v)
        return v


class ZoneParams(BaseModel):
    """Order-block and supply/demand engines (smart-money style zones on one timeframe)."""

    model_config = ConfigDict(extra="forbid")

    atr_period: int = Field(14, ge=2)
    lookback_bars: int = Field(300, ge=50)  # zones are searched in this many recent bars
    max_zone_age_bars: int = Field(96, ge=4)
    displacement_atr: float = Field(1.5, gt=0)  # impulse candle body >= this many ATR
    swing_len: int = Field(3, ge=1)  # fractal half-width for swing highs/lows (order blocks: break of structure)
    require_bos: bool = True  # order block: the impulse must close beyond the last swing (break of structure)
    base_max_candles: int = Field(3, ge=1)  # supply/demand: candles in the base before the leg-out
    base_max_range_atr: float = Field(0.8, gt=0)  # supply/demand: each base candle range <= this many ATR
    confirm: Literal["touch", "rejection"] = "touch"  # enter on the touch, or only when price closes back out
    trend_filter: Literal["none", "ema"] = "ema"
    ema_period: int = Field(200, ge=5)
    htf_trend: HtfTrend = "none"
    session: SessionWindow = SessionWindow()
    vol_band: VolBand | None = None  # FR-48, null = off
    exit: TradeExit = TradeExit()
    management: Management = Management()


class TrendPullbackParams(BaseModel):
    """Trend-following on H1 (FR-48): with the mid EMA above the slow EMA and price above the mid EMA (an uptrend;
    mirrored for a downtrend), buy the candle that closes back above the fast EMA after a pullback touched it within
    the last pullback_bars bars. SL below the pullback's low minus sl_buffer_atr x ATR, TP at exit.rr x risk, time
    exit after exit.max_hold_minutes (days, not hours: swaps are paid, the trade runs over the rollover)."""

    model_config = ConfigDict(extra="forbid")

    atr_period: int = Field(14, ge=2)
    ema_fast: int = Field(20, ge=3)
    ema_mid: int = Field(50, ge=5)
    ema_slow: int = Field(200, ge=10)
    pullback_bars: int = Field(3, ge=1, le=20)  # the touch of the fast EMA must be within this many bars
    buffer_atr: float = Field(0.2, ge=0)  # how close to the fast EMA counts as a touch, in ATR
    htf_trend: HtfTrend = "none"
    vol_band: VolBand | None = None
    exit: TradeExit = TradeExit(rr=2.0, sl_buffer_atr=0.3, max_hold_minutes=3 * 24 * 60, exit_before_rollover=False)
    management: Management = Management()

    @model_validator(mode="after")
    def _emas(self) -> TrendPullbackParams:
        if not self.ema_fast < self.ema_mid < self.ema_slow:
            raise ValueError("need ema_fast < ema_mid < ema_slow")
        return self


class SessionBreakoutParams(BaseModel):
    """Asian-range breakout at the London open. All times are read on the clock of `tz` (UTC when null)."""

    model_config = ConfigDict(extra="forbid")

    atr_period: int = Field(14, ge=2)
    tz: str | None = None
    range_start_utc: str = "00:00"
    range_end_utc: str = "07:00"
    entry_end_utc: str = "11:00"  # breakouts after this are ignored
    exit_utc: str = "16:00"  # time exit
    buffer_atr: float = Field(0.1, ge=0)  # close must clear the range by this many ATR
    max_range_atr: float | None = Field(None, gt=0)  # skip days whose range is wider than this many ATR
    # FR-52 (scalp_breakout; null = off, so session_breakout is unchanged): skip days whose range is narrower than
    # this many ATR, no entry while the spread is more than this fraction of the stop, and a time exit this many
    # minutes after the entry when that comes before exit_utc
    min_range_atr: float | None = Field(None, gt=0)
    max_spread_stop_frac: float | None = Field(None, gt=0, le=1)
    max_hold_minutes: int | None = Field(None, ge=1)
    sl: Literal["range_mid", "range_opposite", "atr"] = "range_mid"
    sl_atr_mult: float = Field(1.5, gt=0)
    rr: float = Field(1.5, gt=0)
    # FR-48: "prev_day" targets the previous day's high (buy) / low (sell) when at least min_target_r R away
    tp: Literal["rr", "prev_day"] = "rr"
    min_target_r: float = Field(1.0, gt=0)
    trend_filter: Literal["none", "ema"] = "none"
    ema_period: int = Field(200, ge=5)
    htf_trend: HtfTrend = "none"
    vol_band: VolBand | None = None  # FR-48, null = off
    management: Management = Management()

    @field_validator("range_start_utc", "range_end_utc", "entry_end_utc", "exit_utc")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        parse_hhmm(v)
        return v

    @field_validator("tz")
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        return validate_tz(v)

    @model_validator(mode="after")
    def _order(self) -> SessionBreakoutParams:
        t = [parse_hhmm(x) for x in (self.range_start_utc, self.range_end_utc, self.entry_end_utc, self.exit_utc)]
        if not t[0] < t[1] < t[2] <= t[3]:
            raise ValueError("need range_start < range_end < entry_end <= exit (same UTC day)")
        return self


class ScalpBreakoutParams(SessionBreakoutParams):
    """Scalping the US open on BTCUSD (FR-52): the same range-breakout rules as session_breakout with a US-open
    range (13:30-14:00 UTC by default), a floor on the range width, the scalper's spread rule and a short hold.
    Trades count with the scalping strategies (bot.instruments.SCALP_STRATEGIES)."""

    range_start_utc: str = "13:30"
    range_end_utc: str = "14:00"
    entry_end_utc: str = "17:00"
    exit_utc: str = "20:00"
    min_range_atr: float | None = Field(0.5, gt=0)
    max_spread_stop_frac: float | None = Field(0.25, gt=0, le=1)
    max_hold_minutes: int | None = Field(180, ge=1)
    sl: Literal["range_mid", "range_opposite", "atr"] = "range_opposite"


class ScalpParams(BaseModel):
    """Scalping (FR-43): fade a Bollinger-band extreme on a short timeframe for a small target and a short hold.
    `confirm`: "close" enters on the close beyond the band, "reentry" only when the bar after one closes back
    inside it. SL beyond the signal bar's extreme + exit.sl_buffer_atr x ATR; TP at exit.rr x risk ("rr") or the
    middle band ("mid", skipped when nearer than min_target_r R); time exit after exit.max_hold_minutes. No entry
    when the spread is more than max_spread_stop_frac of the stop (the cost of a small target)."""

    model_config = ConfigDict(extra="forbid")

    atr_period: int = Field(14, ge=2)
    bb_period: int = Field(20, ge=5)
    bb_std: float = Field(2.0, gt=0)
    confirm: Literal["close", "reentry"] = "reentry"
    tp: Literal["rr", "mid"] = "rr"
    min_target_r: float = Field(0.5, gt=0)
    max_spread_stop_frac: float = Field(0.25, gt=0, le=1)
    trend_filter: Literal["none", "ema"] = "none"
    ema_period: int = Field(200, ge=5)
    htf_trend: HtfTrend = "none"
    session: SessionWindow = SessionWindow()
    exit: TradeExit = TradeExit(rr=1.0, sl_buffer_atr=0.2, min_stop_atr=0.3, max_stop_atr=2.0, max_hold_minutes=90)
    management: Management = Management()


VP_SETUPS = ("breakout", "va_reversal", "poc_bounce")


class VolumeProfileParams(BaseModel):
    """Previous-session volume profile (POC, value area) traded on the next session: POC bounce, value-area
    reversal, value-area breakout. Volume is the broker's tick volume (spot FX / CFDs have no exchange volume).
    The profile window and the entry session are read on the clock of `tz` (UTC when null)."""

    model_config = ConfigDict(extra="forbid")

    atr_period: int = Field(14, ge=2)
    tz: str | None = None
    # the profile is built over [profile_start, profile_end) of each day; equal times = the whole 24 hours
    profile_start_utc: str = "00:00"
    profile_end_utc: str = "00:00"
    min_profile_fill: float = Field(0.6, gt=0, le=1)  # a window with fewer bars than this share is skipped
    rows: int = Field(400, ge=20)  # price rows of the profile
    value_area_pct: float = Field(0.70, gt=0.3, lt=1)
    hvn_pct: float = Field(0.5, gt=0, lt=1)  # POC zone: neighbouring rows with >= this share of the POC row volume
    setups: list[Literal["breakout", "va_reversal", "poc_bounce"]] = list(VP_SETUPS)  # checked in this order
    wick_frac: float = Field(0.4, ge=0, lt=1)  # POC bounce: rejection wick >= this share of the candle range
    min_excursion_atr: float = Field(0.5, ge=0)  # VA reversal: price went this far beyond the edge before re-entry
    min_target_r: float = Field(1.0, gt=0)  # VA reversal: skip when the opposite edge is closer than this many R
    breakout_volume_mult: float = Field(1.5, ge=0)  # breakout candle tick volume >= this x the recent average
    volume_lookback: int = Field(20, ge=2)
    retest_atr: float = Field(0.3, ge=0)  # breakout: the pullback comes within this many ATR of the broken edge
    max_setup_bars: int = Field(32, ge=3)  # breakout: break -> retest -> new high within this many candles
    poc_trend: Literal["none", "sequence"] = "none"  # sequence: rising POCs longs only, falling shorts only
    htf_trend: HtfTrend = "none"
    session: SessionWindow = SessionWindow()
    exit: TradeExit = TradeExit()
    management: Management = Management()

    @field_validator("profile_start_utc", "profile_end_utc")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        parse_hhmm(v)
        return v

    @field_validator("tz")
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        return validate_tz(v)

    @field_validator("setups")
    @classmethod
    def _setups(cls, v: list[str]) -> list[str]:
        if not v or len(set(v)) != len(v):
            raise ValueError("setups: at least one, no repeats")
        return v


# Strategy name -> its parameter model. Order blocks and supply/demand share ZoneParams.
PARAMS_BY_STRATEGY: dict[str, type[BaseModel]] = {
    "quiet_range": QuietRangeParams,
    "order_block": ZoneParams,
    "supply_demand": ZoneParams,
    "session_breakout": SessionBreakoutParams,
    "volume_profile": VolumeProfileParams,
    "scalp_reversion": ScalpParams,
    "trend_pullback": TrendPullbackParams,
    "scalp_breakout": ScalpBreakoutParams,
}


def uses_trade_exit(strategy: str) -> bool:
    """Engines whose exits are a TradeExit (`exit.rollover_utc` must follow the risk config's rollover)."""
    return PARAMS_BY_STRATEGY.get(strategy) in (ZoneParams, VolumeProfileParams, ScalpParams, TrendPullbackParams)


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
        if self.name not in PARAMS_BY_STRATEGY:
            raise ValueError(f"unknown strategy {self.name!r}; known: {sorted(PARAMS_BY_STRATEGY)}")
        for s in self.symbols:
            self.params_for(s)  # raises if any symbol's merged params are invalid
        unknown = set(self.overrides) - set(self.symbols)
        if unknown:
            raise ValueError(f"overrides for symbols not in `symbols`: {sorted(unknown)}")
        return self

    def params_for(self, symbol: str) -> Any:
        """Merged defaults + per-symbol overrides, validated by the strategy's own parameter model."""
        merged = deep_merge(self.defaults, self.overrides.get(symbol, {}))
        return PARAMS_BY_STRATEGY[self.name].model_validate(merged)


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


CONFIG_MODELS: dict[str, type[BaseModel]] = {"risk": RiskConfig, **dict.fromkeys(PARAMS_BY_STRATEGY, StrategyConfig)}


def validate_config(name: str, data: dict) -> BaseModel:
    """Validate a config payload by name (used by the API/dashboard Settings page)."""
    if name not in CONFIG_MODELS:
        raise KeyError(f"unknown config {name!r}")
    model = CONFIG_MODELS[name].model_validate(data)
    if isinstance(model, StrategyConfig) and model.name != name:
        raise ValueError(f"config {name!r} has name {model.name!r}")
    return model
