"""Database access shared by the bot, API and research. Returns ORM rows (detached, readable) or dicts."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from bot.domain import Signal, utcnow
from db.models import (
    AuditRow,
    BacktestRunRow,
    BacktestTradeRow,
    Base,
    EquitySnapshotRow,
    ErrorRow,
    ModeChangeRow,
    OrderRow,
    SignalRow,
    StrategyConfigRow,
    TradeRow,
)


def row_to_dict(row: Any, exclude: tuple[str, ...] = (), iso: bool = True) -> dict:
    out = {}
    for col in row.__table__.columns:
        if col.key in exclude:
            continue
        v = getattr(row, col.key)
        out[col.key] = v.isoformat() if iso and isinstance(v, datetime) else v
    return out


class Repo:
    def __init__(self, url: str):
        if url in ("sqlite://", "sqlite:///:memory:"):  # tests: one shared in-memory connection
            self.engine = sa.create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
        elif url.startswith("sqlite"):
            self.engine = sa.create_engine(url, connect_args={"check_same_thread": False})
        else:
            self.engine = sa.create_engine(url, pool_pre_ping=True)
        self._Session = sessionmaker(self.engine, expire_on_commit=False)

    def create_all(self) -> None:
        """Tests/dev only; production uses Alembic (alembic upgrade head)."""
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._Session() as s, s.begin():
            yield s

    def ping(self) -> bool:
        try:
            with self.engine.connect() as c:
                c.execute(sa.text("SELECT 1"))
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------ signals

    def add_signal(self, sig: Signal, mode: str, status: str, reason: str | None = None) -> None:
        with self.session() as s:
            s.add(SignalRow(id=sig.id, created_at=sig.created_at, strategy=sig.strategy,
                            config_version=sig.config_version, symbol=sig.symbol, timeframe=sig.timeframe,
                            bar_time=sig.bar_time, side=sig.side.value, entry=sig.entry, sl=sig.sl, tp=sig.tp,
                            reason=sig.reason, expires_at=sig.expires_at, mode=mode, status=status,
                            status_reason=reason))

    def set_signal_status(self, signal_id: str, status: str, reason: str | None = None,
                          decided_by: str | None = None) -> None:
        with self.session() as s:
            row = s.get(SignalRow, signal_id)
            if row is None:
                return
            row.status = status
            if reason is not None:
                row.status_reason = reason
            if decided_by is not None:
                row.decided_by, row.decided_at = decided_by, utcnow()

    def get_signal(self, signal_id: str) -> SignalRow | None:
        with self.session() as s:
            return s.get(SignalRow, signal_id)

    def signals(self, limit: int = 200, status: str | None = None, symbol: str | None = None) -> list[SignalRow]:
        q = sa.select(SignalRow).order_by(SignalRow.created_at.desc()).limit(limit)
        if status:
            q = q.where(SignalRow.status == status)
        if symbol:
            q = q.where(SignalRow.symbol == symbol)
        with self.session() as s:
            return list(s.scalars(q))

    # ------------------------------------------------------------------ orders / trades

    def add_order(self, **fields: Any) -> int:
        with self.session() as s:
            row = OrderRow(**fields)
            s.add(row)
            s.flush()
            return row.id

    def orders(self, signal_id: str | None = None, limit: int = 200) -> list[OrderRow]:
        q = sa.select(OrderRow).order_by(OrderRow.id.desc()).limit(limit)
        if signal_id:
            q = q.where(OrderRow.signal_id == signal_id)
        with self.session() as s:
            return list(s.scalars(q))

    def open_trade(self, **fields: Any) -> int:
        with self.session() as s:
            row = TradeRow(status="open", **fields)
            s.add(row)
            s.flush()
            return row.id

    def update_trade(self, trade_id: int, **fields: Any) -> None:
        with self.session() as s:
            row = s.get(TradeRow, trade_id)
            for k, v in fields.items():
                setattr(row, k, v)

    def close_trade(self, trade_id: int, *, close_time: datetime, close_price: float, close_reason: str,
                    profit: float | None, commission: float | None, swap: float | None, r_multiple: float | None,
                    chart: dict | None = None) -> None:
        self.update_trade(trade_id, status="closed", close_time=close_time, close_price=close_price,
                          close_reason=close_reason, profit=profit, commission=commission, swap=swap,
                          r_multiple=r_multiple, chart=chart)

    def get_trade(self, trade_id: int) -> TradeRow | None:
        with self.session() as s:
            return s.get(TradeRow, trade_id)

    def open_trades(self, kind: str = "live") -> list[TradeRow]:
        q = sa.select(TradeRow).where(TradeRow.kind == kind, TradeRow.status == "open")
        with self.session() as s:
            return list(s.scalars(q))

    def trades(self, kind: str | None = None, symbol: str | None = None, status: str | None = None,
               start: datetime | None = None, end: datetime | None = None, limit: int = 1000,
               strategy: str | None = None) -> list[TradeRow]:
        q = sa.select(TradeRow).order_by(TradeRow.open_time.desc()).limit(limit)
        if kind:
            q = q.where(TradeRow.kind == kind)
        if strategy:
            q = q.where(TradeRow.strategy == strategy)
        if symbol:
            q = q.where(TradeRow.symbol == symbol)
        if status:
            q = q.where(TradeRow.status == status)
        if start:
            q = q.where(TradeRow.open_time >= start)
        if end:
            q = q.where(TradeRow.open_time <= end)
        with self.session() as s:
            return list(s.scalars(q))

    def count_trades_since(self, symbol: str, since: datetime, kinds: tuple[str, ...] = ("live",)) -> int:
        q = sa.select(sa.func.count(TradeRow.id)).where(TradeRow.symbol == symbol, TradeRow.open_time >= since,
                                                         TradeRow.kind.in_(kinds))
        with self.session() as s:
            return s.scalar(q) or 0

    def trades_frame(self, **filters: Any) -> pd.DataFrame:
        rows = self.trades(**filters)
        return pd.DataFrame([row_to_dict(r, exclude=("chart",), iso=False) for r in rows])

    # ------------------------------------------------------------------ equity

    def add_equity(self, *, balance: float, equity: float, margin: float, free_margin: float, open_positions: int,
                   mode: str, time: datetime | None = None) -> None:
        with self.session() as s:
            s.add(EquitySnapshotRow(time=time or utcnow(), balance=balance, equity=equity, margin=margin,
                                    free_margin=free_margin, open_positions=open_positions, mode=mode))

    def equity(self, start: datetime | None = None, end: datetime | None = None, limit: int = 20000) -> pd.DataFrame:
        q = sa.select(EquitySnapshotRow).order_by(EquitySnapshotRow.time.desc()).limit(limit)
        if start:
            q = q.where(EquitySnapshotRow.time >= start)
        if end:
            q = q.where(EquitySnapshotRow.time <= end)
        with self.session() as s:
            rows = list(s.scalars(q))
        return pd.DataFrame([row_to_dict(r) for r in reversed(rows)])

    def first_equity_since(self, since: datetime) -> float | None:
        q = (sa.select(EquitySnapshotRow.equity).where(EquitySnapshotRow.time >= since)
             .order_by(EquitySnapshotRow.time).limit(1))
        with self.session() as s:
            return s.scalar(q)

    def peak_equity(self, since: datetime | None = None) -> float | None:
        """Highest recorded equity, optionally only since `since` (the owner's drawdown_peak_since)."""
        q = sa.select(sa.func.max(EquitySnapshotRow.equity))
        if since is not None:
            q = q.where(EquitySnapshotRow.time >= since)
        with self.session() as s:
            return s.scalar(q)

    # ------------------------------------------------------------------ configs (versioned, never overwritten)

    def active_config(self, name: str) -> tuple[int, dict] | None:
        q = (sa.select(StrategyConfigRow).where(StrategyConfigRow.name == name)
             .order_by(StrategyConfigRow.version.desc()).limit(1))
        with self.session() as s:
            row = s.scalar(q)
            return (row.version, row.data) if row else None

    def config_version(self, name: str, version: int) -> dict | None:
        q = sa.select(StrategyConfigRow.data).where(StrategyConfigRow.name == name,
                                                     StrategyConfigRow.version == version)
        with self.session() as s:
            return s.scalar(q)

    def config_versions(self, name: str) -> list[StrategyConfigRow]:
        q = (sa.select(StrategyConfigRow).where(StrategyConfigRow.name == name)
             .order_by(StrategyConfigRow.version.desc()))
        with self.session() as s:
            return list(s.scalars(q))

    def save_config(self, name: str, data: dict, actor: str, comment: str | None = None) -> int:
        with self.session() as s:
            current = s.scalar(sa.select(sa.func.max(StrategyConfigRow.version)).where(StrategyConfigRow.name == name))
            version = (current or 0) + 1
            data = {**data, "version": version}
            s.add(StrategyConfigRow(name=name, version=version, created_by=actor, comment=comment, data=data))
            return version

    def seed_config(self, name: str, data: dict) -> tuple[int, dict]:
        existing = self.active_config(name)
        if existing:
            return existing
        v = self.save_config(name, data, actor="system", comment="seeded from repo YAML")
        return v, {**data, "version": v}

    # ------------------------------------------------------------------ mode / audit / errors

    def add_mode_change(self, from_mode: str, to_mode: str, actor: str, source: str, reason: str | None) -> None:
        with self.session() as s:
            s.add(ModeChangeRow(from_mode=from_mode, to_mode=to_mode, actor=actor, source=source, reason=reason))

    def mode_changes(self, limit: int = 100) -> list[ModeChangeRow]:
        with self.session() as s:
            return list(s.scalars(sa.select(ModeChangeRow).order_by(ModeChangeRow.id.desc()).limit(limit)))

    def audit(self, actor: str, source: str, action: str, details: dict | None = None) -> None:
        with self.session() as s:
            s.add(AuditRow(actor=actor, source=source, action=action, details=details))

    def audit_log(self, limit: int = 200, action: str | None = None) -> list[AuditRow]:
        q = sa.select(AuditRow).order_by(AuditRow.id.desc()).limit(limit)
        if action:
            q = q.where(AuditRow.action == action)
        with self.session() as s:
            return list(s.scalars(q))

    def add_error(self, component: str, message: str, details: dict | None = None) -> None:
        with self.session() as s:
            s.add(ErrorRow(component=component, message=message[:4000], details=details))

    def errors(self, limit: int = 100) -> list[ErrorRow]:
        with self.session() as s:
            return list(s.scalars(sa.select(ErrorRow).order_by(ErrorRow.id.desc()).limit(limit)))

    # ------------------------------------------------------------------ backtests (FR-23)

    def save_backtest(self, *, name: str, strategy: str, config_version: int | None, config: dict,
                      symbols: list[str], start: datetime, end: datetime, metrics: dict, trades: pd.DataFrame,
                      notes: str | None = None) -> int:
        with self.session() as s:
            run = BacktestRunRow(name=name, strategy=strategy, config_version=config_version, config=config,
                                 symbols={"symbols": symbols}, start=start, end=end, metrics=metrics, notes=notes)
            cols = [c.key for c in BacktestTradeRow.__table__.columns if c.key not in ("id", "run_id")]
            for rec in trades.to_dict("records"):
                run.trades.append(BacktestTradeRow(**{k: rec.get(k) for k in cols}))
            s.add(run)
            s.flush()
            return run.id

    def backtest_runs(self, limit: int = 50) -> list[BacktestRunRow]:
        with self.session() as s:
            return list(s.scalars(sa.select(BacktestRunRow).order_by(BacktestRunRow.id.desc()).limit(limit)))

    def get_backtest(self, run_id: int) -> BacktestRunRow | None:
        with self.session() as s:
            return s.get(BacktestRunRow, run_id)

    def backtest_trades(self, run_id: int) -> pd.DataFrame:
        q = sa.select(BacktestTradeRow).where(BacktestTradeRow.run_id == run_id).order_by(BacktestTradeRow.open_time)
        with self.session() as s:
            return pd.DataFrame([row_to_dict(r) for r in s.scalars(q)])
