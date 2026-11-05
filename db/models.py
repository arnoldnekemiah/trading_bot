"""PostgreSQL schema (FR-14). All timestamps are timezone-aware UTC (NFR-8).

Multi-account: every per-account row carries `account_id` (account 1 = the owner's own account, also used by the
single-owner setup). Strategy/risk configs, published signals and backtests are global."""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from bot.domain import utcnow

JSONType = sa.JSON().with_variant(JSONB(), "postgresql")


class UTCDateTime(sa.TypeDecorator):
    """timestamptz on Postgres; on SQLite (tests) stores naive UTC. Always returns aware UTC datetimes."""

    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime: all timestamps must be timezone-aware UTC")
        value = value.astimezone(UTC)
        return value if dialect.name == "postgresql" else value.replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime(), dict: JSONType}


class UserRow(Base):
    """A dashboard/Telegram user. The .env owner login is the bootstrap admin and needs no row."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    email: Mapped[str] = mapped_column(sa.String(200), unique=True)
    name: Mapped[str | None] = mapped_column(sa.String(80))
    password_hash: Mapped[str | None] = mapped_column(sa.Text)  # argon2; None until the invite is accepted
    role: Mapped[str] = mapped_column(sa.String(10), default="client")  # admin | client
    status: Mapped[str] = mapped_column(sa.String(10), default="invited", index=True)  # invited | active | suspended
    access_until: Mapped[datetime | None]  # access ends at this time (None = no end date)
    telegram_chat_id: Mapped[int | None] = mapped_column(sa.BigInteger, unique=True)
    link_code: Mapped[str | None] = mapped_column(sa.String(40), unique=True)  # one-time invite link code (i_)
    link_expires_at: Mapped[datetime | None]  # the link_code is refused after this time
    # one-time Telegram link code (t_, 30 min), apart from the invite so neither cancels the other (FR-51)
    telegram_code: Mapped[str | None] = mapped_column(sa.String(40), unique=True)
    telegram_code_expires_at: Mapped[datetime | None]
    last_login_at: Mapped[datetime | None]


class AccountRow(Base):
    """One MT5 trading account, executed by its own terminal + executor process on a trading node."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    user_id: Mapped[int | None] = mapped_column(sa.ForeignKey("users.id"), index=True)  # None = the owner
    label: Mapped[str] = mapped_column(sa.String(80))
    broker: Mapped[str] = mapped_column(sa.String(20), default="exness")
    mt5_login: Mapped[int | None] = mapped_column(sa.BigInteger)
    mt5_server: Mapped[str | None] = mapped_column(sa.String(80))
    secret_ref: Mapped[str | None] = mapped_column(sa.String(200))  # where the MT5 password lives (never the value)
    node: Mapped[str] = mapped_column(sa.String(40), default="local")
    status: Mapped[str] = mapped_column(sa.String(10), default="pending", index=True)  # pending | active | suspended
    risk_pct: Mapped[float | None]  # client's risk per trade; capped by the active risk config (None = that value)
    allow_live: Mapped[bool] = mapped_column(default=False)  # non-demo accounts refused unless set by the admin
    close_on_suspend: Mapped[bool] = mapped_column(default=False)
    # the client's AI pairs (FR-39), a subset of the administrator's client instruments; None = every offered pair
    ai_symbols: Mapped[list[str] | None] = mapped_column(JSONType)


class AccountSecretRow(Base):
    """An account's MT5 password, sealed to the trading node's public key (FR-29): the API can seal, never unseal."""

    __tablename__ = "account_secrets"

    account_id: Mapped[int] = mapped_column(sa.ForeignKey("accounts.id"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    key_id: Mapped[str] = mapped_column(sa.String(16))  # which node key sealed it (bot/sealed.py key_id)
    sealed: Mapped[str] = mapped_column(sa.Text)  # base64 SealedBox


class AuthFactorRow(Base):
    """A login's second factor (FR-28): TOTP secret encrypted with AUTH_ENC_KEY, recovery codes as argon2 hashes.
    One row per principal: `owner` (the .env owner login) or `u:<user id>`."""

    __tablename__ = "auth_factors"

    principal: Mapped[str] = mapped_column(sa.String(40), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    secret_enc: Mapped[str] = mapped_column(sa.Text)
    enabled_at: Mapped[datetime | None]  # None while enrolment waits for the first code
    last_step: Mapped[int | None] = mapped_column(sa.BigInteger)  # TOTP time step last accepted (no replays)
    recovery: Mapped[dict] = mapped_column(default=dict)  # {"hashes": [argon2 hash of each unused code]}


class PublishedSignalRow(Base):
    """A signal from the central signal engine; each account's executor turns it into its own SignalRow."""

    __tablename__ = "published_signals"

    id: Mapped[str] = mapped_column(sa.String(16), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    strategy: Mapped[str] = mapped_column(sa.String(40))
    config_version: Mapped[int]
    symbol: Mapped[str] = mapped_column(sa.String(20), index=True)
    timeframe: Mapped[str] = mapped_column(sa.String(4))
    bar_time: Mapped[datetime]
    side: Mapped[str] = mapped_column(sa.String(4))
    entry: Mapped[float]
    sl: Mapped[float]
    tp: Mapped[float]
    reason: Mapped[str] = mapped_column(sa.Text)
    expires_at: Mapped[datetime | None]


class SignalRow(Base):
    __tablename__ = "signals"

    id: Mapped[str] = mapped_column(sa.String(16), primary_key=True)
    account_id: Mapped[int | None] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    published_id: Mapped[str | None] = mapped_column(sa.String(16), index=True)  # central signal it came from
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    strategy: Mapped[str] = mapped_column(sa.String(40))
    config_version: Mapped[int]
    symbol: Mapped[str] = mapped_column(sa.String(20), index=True)
    timeframe: Mapped[str] = mapped_column(sa.String(4))
    bar_time: Mapped[datetime]
    side: Mapped[str] = mapped_column(sa.String(4))
    entry: Mapped[float]
    sl: Mapped[float]
    tp: Mapped[float]
    reason: Mapped[str] = mapped_column(sa.Text)
    expires_at: Mapped[datetime | None]
    mode: Mapped[str] = mapped_column(sa.String(10))
    # paper | blocked | pending | approved | rejected | expired | sent | filled | failed
    status: Mapped[str] = mapped_column(sa.String(10), index=True)
    status_reason: Mapped[str | None] = mapped_column(sa.Text)
    decided_by: Mapped[str | None] = mapped_column(sa.String(40))
    decided_at: Mapped[datetime | None]


class OrderRow(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    signal_id: Mapped[str | None] = mapped_column(sa.ForeignKey("signals.id"), index=True)
    action: Mapped[str] = mapped_column(sa.String(8))  # open | close | modify
    symbol: Mapped[str] = mapped_column(sa.String(20))
    side: Mapped[str] = mapped_column(sa.String(4))
    volume: Mapped[float]
    requested_price: Mapped[float]
    sl: Mapped[float]
    tp: Mapped[float]
    magic: Mapped[int]
    comment: Mapped[str] = mapped_column(sa.String(32))
    attempt: Mapped[int]
    retcode: Mapped[int]
    retcode_name: Mapped[str] = mapped_column(sa.String(32))
    result_comment: Mapped[str | None] = mapped_column(sa.Text)
    position_ticket: Mapped[int | None] = mapped_column(sa.BigInteger)
    deal_ticket: Mapped[int | None] = mapped_column(sa.BigInteger)
    fill_price: Mapped[float | None]


class TradeRow(Base):
    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    kind: Mapped[str] = mapped_column(sa.String(5), index=True)  # live | paper
    signal_id: Mapped[str | None] = mapped_column(sa.ForeignKey("signals.id"), index=True)
    strategy: Mapped[str] = mapped_column(sa.String(40))
    config_version: Mapped[int]  # NFR-10
    risk_config_version: Mapped[int | None]  # NFR-10: the risk config version that sized it
    symbol: Mapped[str] = mapped_column(sa.String(20), index=True)
    side: Mapped[str] = mapped_column(sa.String(4))
    magic: Mapped[int]
    position_ticket: Mapped[int | None] = mapped_column(sa.BigInteger, index=True)
    volume: Mapped[float]
    open_time: Mapped[datetime] = mapped_column(index=True)
    open_price: Mapped[float]
    requested_price: Mapped[float | None]
    sl: Mapped[float]
    tp: Mapped[float]
    initial_sl: Mapped[float]
    expires_at: Mapped[datetime | None]
    spread_at_entry: Mapped[float | None]  # points, read just before the order was sent
    slippage_points: Mapped[float | None]  # entry: fill minus requested, in points (positive = worse)
    # execution quality (FR-46): exit fill vs the price asked (or the SL/TP level), send-to-fill time, order
    # attempts, and how far the trade went for (MFE) and against (MAE) the entry in R, from M1 bars
    exit_slippage_points: Mapped[float | None]
    latency_ms: Mapped[int | None]
    attempts: Mapped[int | None]
    mfe_r: Mapped[float | None]
    mae_r: Mapped[float | None]
    status: Mapped[str] = mapped_column(sa.String(6), index=True, default="open")  # open | closed
    close_time: Mapped[datetime | None]
    close_price: Mapped[float | None]
    close_reason: Mapped[str | None] = mapped_column(sa.String(12))  # tp | sl | time | manual | close_all | stop_out
    profit: Mapped[float | None]
    commission: Mapped[float | None]
    swap: Mapped[float | None]
    r_multiple: Mapped[float | None]
    chart: Mapped[dict | None]  # M5 bars around the trade for the journal (FR-21)


class EquitySnapshotRow(Base):
    __tablename__ = "equity_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    time: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    balance: Mapped[float]
    equity: Mapped[float]
    margin: Mapped[float]
    free_margin: Mapped[float]
    open_positions: Mapped[int]
    mode: Mapped[str] = mapped_column(sa.String(10))


class StrategyConfigRow(Base):
    __tablename__ = "strategy_configs"
    __table_args__ = (sa.UniqueConstraint("name", "version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(40), index=True)  # quiet_range | risk
    version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(sa.String(40))
    comment: Mapped[str | None] = mapped_column(sa.Text)
    data: Mapped[dict]


class ModeChangeRow(Base):
    __tablename__ = "mode_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    time: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    from_mode: Mapped[str] = mapped_column(sa.String(10))
    to_mode: Mapped[str] = mapped_column(sa.String(10))
    actor: Mapped[str] = mapped_column(sa.String(40))  # owner username | system
    source: Mapped[str] = mapped_column(sa.String(20))  # dashboard | telegram | api | bot | boot
    reason: Mapped[str | None] = mapped_column(sa.Text)


class AuditRow(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    time: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(sa.String(40))
    source: Mapped[str] = mapped_column(sa.String(20))
    action: Mapped[str] = mapped_column(sa.String(40), index=True)
    details: Mapped[dict | None]


class ErrorRow(Base):
    __tablename__ = "errors"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(sa.ForeignKey("accounts.id"), index=True)
    time: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    component: Mapped[str] = mapped_column(sa.String(40))
    message: Mapped[str] = mapped_column(sa.Text)
    details: Mapped[dict | None]


class BacktestRunRow(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    name: Mapped[str] = mapped_column(sa.String(80))
    strategy: Mapped[str] = mapped_column(sa.String(40))
    config_version: Mapped[int | None]
    config: Mapped[dict]
    symbols: Mapped[dict]  # {"symbols": [...]}
    start: Mapped[datetime]
    end: Mapped[datetime]
    metrics: Mapped[dict]
    notes: Mapped[str | None] = mapped_column(sa.Text)

    trades: Mapped[list[BacktestTradeRow]] = relationship(back_populates="run", cascade="all, delete-orphan")


class BacktestTradeRow(Base):
    __tablename__ = "backtest_trades"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(sa.ForeignKey("backtest_runs.id", ondelete="CASCADE"), index=True)
    symbol: Mapped[str] = mapped_column(sa.String(20))
    side: Mapped[str] = mapped_column(sa.String(4))
    open_time: Mapped[datetime]
    close_time: Mapped[datetime]
    open_price: Mapped[float]
    close_price: Mapped[float]
    sl: Mapped[float]
    tp: Mapped[float]
    volume: Mapped[float]
    profit: Mapped[float]
    commission: Mapped[float]
    swap: Mapped[float]
    r_multiple: Mapped[float]
    close_reason: Mapped[str] = mapped_column(sa.String(12))
    spread_at_entry: Mapped[float | None]

    run: Mapped[BacktestRunRow] = relationship(back_populates="trades")
