"""Database access shared by the bot, API and research. Returns ORM rows (detached, readable) or dicts.

`Repo(url)` sees every account (admin views, research, the central signal engine). `repo.for_account(n)` is a view
on the same connection pool that stamps every per-account write with `account_id = n` and filters every
per-account read to it, so one account's executor or client can never read or change another account's rows.
Strategy/risk configs, published signals and backtests are global."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import pandas as pd
import sqlalchemy as sa
from sqlalchemy.orm import Session, defer, sessionmaker
from sqlalchemy.pool import StaticPool

from bot.domain import Signal, utcnow
from db.models import (
    AccountRow,
    AccountSecretRow,
    AuditRow,
    AuthFactorRow,
    BacktestRunRow,
    BacktestTradeRow,
    Base,
    EquitySnapshotRow,
    ErrorRow,
    ModeChangeRow,
    OrderRow,
    PublishedSignalRow,
    SignalRow,
    StrategyConfigRow,
    TradeRow,
    UserRow,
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
    def __init__(self, url: str, account_id: int | None = None):
        self.account_id = account_id
        if url in ("sqlite://", "sqlite:///:memory:"):  # tests: one shared in-memory connection
            self.engine = sa.create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
        elif url.startswith("sqlite"):
            self.engine = sa.create_engine(url, connect_args={"check_same_thread": False})
        else:
            self.engine = sa.create_engine(url, pool_pre_ping=True)
        self._Session = sessionmaker(self.engine, expire_on_commit=False)

    def for_account(self, account_id: int | None) -> Repo:
        """A view scoped to one account (None = all accounts), sharing this repo's engine and pool."""
        view = copy.copy(self)
        view.account_id = account_id
        return view

    def _scope(self, q, model):
        return q if self.account_id is None else q.where(model.account_id == self.account_id)

    def _mine(self, row):
        """The row if this view may see it, else None."""
        if row is None or self.account_id is None or row.account_id == self.account_id:
            return row
        return None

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
            s.add(SignalRow(id=sig.id, account_id=self.account_id, published_id=sig.published_id,
                            created_at=sig.created_at, strategy=sig.strategy,
                            config_version=sig.config_version, symbol=sig.symbol, timeframe=sig.timeframe,
                            bar_time=sig.bar_time, side=sig.side.value, entry=sig.entry, sl=sig.sl, tp=sig.tp,
                            reason=sig.reason, expires_at=sig.expires_at, mode=mode, status=status,
                            status_reason=reason))

    def set_signal_status(self, signal_id: str, status: str, reason: str | None = None,
                          decided_by: str | None = None) -> None:
        with self.session() as s:
            row = self._mine(s.get(SignalRow, signal_id))
            if row is None:
                return
            row.status = status
            if reason is not None:
                row.status_reason = reason
            if decided_by is not None:
                row.decided_by, row.decided_at = decided_by, utcnow()

    def get_signal(self, signal_id: str) -> SignalRow | None:
        with self.session() as s:
            return self._mine(s.get(SignalRow, signal_id))

    def signal_reasons(self, ids: list[str]) -> dict[str, str]:
        """signal id -> reason, for the given ids (the AI scorecard reads the grade from it)."""
        if not ids:
            return {}
        q = self._scope(sa.select(SignalRow.id, SignalRow.reason).where(SignalRow.id.in_(set(ids))), SignalRow)
        with self.session() as s:
            return {i: r for i, r in s.execute(q).all()}

    def signals(self, limit: int = 200, status: str | None = None, symbol: str | None = None) -> list[SignalRow]:
        q = self._scope(sa.select(SignalRow).order_by(SignalRow.created_at.desc()).limit(limit), SignalRow)
        if status:
            q = q.where(SignalRow.status == status)
        if symbol:
            q = q.where(SignalRow.symbol == symbol)
        with self.session() as s:
            return list(s.scalars(q))

    # ------------------------------------------------------------------ orders / trades

    def add_order(self, **fields: Any) -> int:
        with self.session() as s:
            row = OrderRow(**{"account_id": self.account_id, **fields})
            s.add(row)
            s.flush()
            return row.id

    def orders(self, signal_id: str | None = None, limit: int = 200) -> list[OrderRow]:
        q = self._scope(sa.select(OrderRow).order_by(OrderRow.id.desc()).limit(limit), OrderRow)
        if signal_id:
            q = q.where(OrderRow.signal_id == signal_id)
        with self.session() as s:
            return list(s.scalars(q))

    def open_trade(self, **fields: Any) -> int:
        with self.session() as s:
            row = TradeRow(status="open", **{"account_id": self.account_id, **fields})
            s.add(row)
            s.flush()
            return row.id

    def update_trade(self, trade_id: int, **fields: Any) -> None:
        with self.session() as s:
            row = self._mine(s.get(TradeRow, trade_id))
            if row is None:
                return
            for k, v in fields.items():
                setattr(row, k, v)

    def close_trade(self, trade_id: int, *, close_time: datetime, close_price: float, close_reason: str,
                    profit: float | None, commission: float | None, swap: float | None, r_multiple: float | None,
                    chart: dict | None = None, **execution: Any) -> None:
        """`execution`: exit_slippage_points, mfe_r, mae_r (FR-46) when the closer knows them."""
        self.update_trade(trade_id, status="closed", close_time=close_time, close_price=close_price,
                          close_reason=close_reason, profit=profit, commission=commission, swap=swap,
                          r_multiple=r_multiple, chart=chart, **execution)

    def get_trade(self, trade_id: int) -> TradeRow | None:
        with self.session() as s:
            return self._mine(s.get(TradeRow, trade_id))

    def open_trades(self, kind: str = "live") -> list[TradeRow]:
        q = self._scope(sa.select(TradeRow).where(TradeRow.kind == kind, TradeRow.status == "open"), TradeRow)
        with self.session() as s:
            return list(s.scalars(q))

    def trades(self, kind: str | None = None, symbol: str | None = None, status: str | None = None,
               start: datetime | None = None, end: datetime | None = None, limit: int = 1000,
               strategy: str | None = None, closed_start: datetime | None = None,
               closed_end: datetime | None = None, with_chart: bool = True) -> list[TradeRow]:
        """`start`/`end` bound the OPEN time (inclusive); `closed_start` (inclusive) and `closed_end` (exclusive)
        bound the CLOSE time, so consecutive windows count every closed trade exactly once (FR-54).
        `with_chart=False` leaves each row's `chart` (the journal's bars around the trade, a JSON document per
        trade) in the database: lists, statistics and reports never show it, and it was most of what they loaded
        (FR-57). Such a row must not be asked for `.chart` (it is not loaded); get_trade() has it."""
        q = self._scope(sa.select(TradeRow).order_by(TradeRow.open_time.desc()).limit(limit), TradeRow)
        if not with_chart:
            q = q.options(defer(TradeRow.chart, raiseload=True))
        if closed_start:
            q = q.where(TradeRow.close_time >= closed_start)
        if closed_end:
            q = q.where(TradeRow.close_time < closed_end)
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

    def count_trades_since(self, symbol: str, since: datetime, kinds: tuple[str, ...] = ("live",),
                           exclude_strategy: str | None = None) -> int:
        q = sa.select(sa.func.count(TradeRow.id)).where(
            TradeRow.symbol == symbol, TradeRow.open_time >= since, TradeRow.kind.in_(kinds))
        if exclude_strategy is not None:
            q = q.where(TradeRow.strategy != exclude_strategy)
        q = self._scope(q, TradeRow)
        with self.session() as s:
            return s.scalar(q) or 0

    def count_trades_by_symbol(self, since: datetime, kinds: tuple[str, ...] = ("live",)) -> dict[str, int]:
        """Trades opened since `since` per symbol, in one query (the loop reads this every second)."""
        q = self._scope(sa.select(TradeRow.symbol, sa.func.count(TradeRow.id)).where(
            TradeRow.open_time >= since, TradeRow.kind.in_(kinds)).group_by(TradeRow.symbol), TradeRow)
        with self.session() as s:
            return {sym: n for sym, n in s.execute(q).all()}

    def count_trades_by_strategy(self, since: datetime,
                                 kinds: tuple[str, ...] = ("live",)) -> dict[tuple[str, str], int]:
        """Trades opened since `since` per (symbol, strategy), in one query. bot.risk.split_trade_counts turns it
        into the daily counts of the rule strategies, the AI scanner (FR-41) and the scalping strategy (FR-43)."""
        q = self._scope(sa.select(TradeRow.symbol, TradeRow.strategy, sa.func.count(TradeRow.id)).where(
            TradeRow.open_time >= since, TradeRow.kind.in_(kinds)).group_by(TradeRow.symbol, TradeRow.strategy),
            TradeRow)
        with self.session() as s:
            return {(sym, strategy): n for sym, strategy, n in s.execute(q).all()}

    @staticmethod
    def _equity_at_open():
        """Per trade row: the account's equity at the last snapshot before it opened (the first one after when there
        is none), i.e. the equity it was sized on. Snapshots come every 60 s."""
        snap = EquitySnapshotRow
        mine = snap.account_id.is_not_distinct_from(TradeRow.account_id)
        before = (sa.select(snap.equity).where(mine, snap.time <= TradeRow.open_time).order_by(snap.time.desc())
                  .limit(1).correlate(TradeRow).scalar_subquery())
        after = (sa.select(snap.equity).where(mine, snap.time > TradeRow.open_time).order_by(snap.time)
                 .limit(1).correlate(TradeRow).scalar_subquery())
        return sa.func.coalesce(before, after)

    def bot_closed_pnl(self, since: datetime | None = None) -> list[tuple[datetime, float, float | None]]:
        """(close time, net result, account equity when it opened) of the bot's closed live trades, oldest first:
        the loss limits' input (net = profit + commission + swap; see risk.bot_result)."""
        q = self._scope(sa.select(TradeRow.close_time, TradeRow.profit, TradeRow.commission, TradeRow.swap,
                                  self._equity_at_open()).where(
            TradeRow.kind == "live", TradeRow.status == "closed", TradeRow.close_time.is_not(None)), TradeRow)
        if since is not None:
            q = q.where(TradeRow.close_time >= since)
        with self.session() as s:
            rows = s.execute(q.order_by(TradeRow.close_time)).all()
        return [(t, (p or 0.0) + (c or 0.0) + (w or 0.0), e) for t, p, c, w, e in rows]

    def bot_open_equity(self) -> dict[int, float | None]:
        """{position ticket: account equity when it opened} of the bot's open live trades."""
        q = self._scope(sa.select(TradeRow.position_ticket, self._equity_at_open()).where(
            TradeRow.kind == "live", TradeRow.status == "open"), TradeRow)
        with self.session() as s:
            return {ticket: e for ticket, e in s.execute(q).all()}

    def trades_frame(self, **filters: Any) -> pd.DataFrame:
        """The trades as a frame, without their charts (never read from the database: with_chart=False)."""
        rows = self.trades(**{**filters, "with_chart": False})
        return pd.DataFrame([row_to_dict(r, exclude=("chart",), iso=False) for r in rows])

    # ------------------------------------------------------------------ equity

    def add_equity(self, *, balance: float, equity: float, margin: float, free_margin: float, open_positions: int,
                   mode: str, time: datetime | None = None) -> None:
        with self.session() as s:
            s.add(EquitySnapshotRow(account_id=self.account_id, time=time or utcnow(), balance=balance,
                                    equity=equity, margin=margin, free_margin=free_margin,
                                    open_positions=open_positions, mode=mode))

    def equity(self, start: datetime | None = None, end: datetime | None = None, limit: int = 20000) -> pd.DataFrame:
        q = self._scope(sa.select(EquitySnapshotRow).order_by(EquitySnapshotRow.time.desc()).limit(limit),
                        EquitySnapshotRow)
        if start:
            q = q.where(EquitySnapshotRow.time >= start)
        if end:
            q = q.where(EquitySnapshotRow.time <= end)
        with self.session() as s:
            rows = list(s.scalars(q))
        return pd.DataFrame([row_to_dict(r) for r in reversed(rows)])

    def first_equity_since(self, since: datetime) -> float | None:
        q = self._scope(sa.select(EquitySnapshotRow.equity).where(EquitySnapshotRow.time >= since)
                        .order_by(EquitySnapshotRow.time).limit(1), EquitySnapshotRow)
        with self.session() as s:
            return s.scalar(q)

    def peak_equity(self, since: datetime | None = None) -> float | None:
        """Highest recorded equity, optionally only since `since` (the owner's drawdown_peak_since)."""
        q = self._scope(sa.select(sa.func.max(EquitySnapshotRow.equity)), EquitySnapshotRow)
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

    def active_versions(self) -> dict[str, int]:
        """The active (highest) version of every config, in one query: {name: version}."""
        q = sa.select(StrategyConfigRow.name, sa.func.max(StrategyConfigRow.version)).group_by(StrategyConfigRow.name)
        with self.session() as s:
            return {name: int(version) for name, version in s.execute(q)}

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

    def save_configs(self, items: list[tuple[str, dict, str | None]], actor: str) -> dict[str, int]:
        """Several configs, each (name, data, comment), saved together as their next versions: all of them or none
        (one transaction), so a page that changes two configs can never leave one saved without the other."""
        out: dict[str, int] = {}
        with self.session() as s:
            for name, data, comment in items:
                current = s.scalar(sa.select(sa.func.max(StrategyConfigRow.version))
                                   .where(StrategyConfigRow.name == name))
                version = (current or 0) + 1
                s.add(StrategyConfigRow(name=name, version=version, created_by=actor, comment=comment,
                                        data={**data, "version": version}))
                out[name] = version
        return out

    def seed_config(self, name: str, data: dict) -> tuple[int, dict]:
        existing = self.active_config(name)
        if existing:
            return existing
        v = self.save_config(name, data, actor="system", comment="seeded from repo YAML")
        return v, {**data, "version": v}

    # ------------------------------------------------------------------ mode / audit / errors

    def add_mode_change(self, from_mode: str, to_mode: str, actor: str, source: str, reason: str | None) -> None:
        with self.session() as s:
            s.add(ModeChangeRow(account_id=self.account_id, from_mode=from_mode, to_mode=to_mode, actor=actor,
                                source=source, reason=reason))

    def mode_changes(self, limit: int = 100) -> list[ModeChangeRow]:
        with self.session() as s:
            return list(s.scalars(self._scope(sa.select(ModeChangeRow).order_by(ModeChangeRow.id.desc())
                                              .limit(limit), ModeChangeRow)))

    def audit(self, actor: str, source: str, action: str, details: dict | None = None) -> None:
        with self.session() as s:
            s.add(AuditRow(account_id=self.account_id, actor=actor, source=source, action=action, details=details))

    def audit_log(self, limit: int = 200, action: str | list[str] | None = None,
                  actor: str | None = None) -> list[AuditRow]:
        """Newest first. `action`: one action or a list of them; `actor`: exactly that actor (FR-51 audit page)."""
        q = self._scope(sa.select(AuditRow).order_by(AuditRow.id.desc()).limit(limit), AuditRow)
        if isinstance(action, list | tuple):
            q = q.where(AuditRow.action.in_(list(action)))
        elif action:
            q = q.where(AuditRow.action == action)
        if actor:
            q = q.where(AuditRow.actor == actor)
        with self.session() as s:
            return list(s.scalars(q))

    def add_error(self, component: str, message: str, details: dict | None = None) -> None:
        with self.session() as s:
            s.add(ErrorRow(account_id=self.account_id, component=component, message=message[:4000], details=details))

    def errors(self, limit: int = 100) -> list[ErrorRow]:
        with self.session() as s:
            return list(s.scalars(self._scope(sa.select(ErrorRow).order_by(ErrorRow.id.desc()).limit(limit),
                                              ErrorRow)))

    # ------------------------------------------------------------------ published signals (central feed, global)

    def add_published_signal(self, sig: Signal) -> None:
        with self.session() as s:
            s.add(PublishedSignalRow(id=sig.id, created_at=sig.created_at, strategy=sig.strategy,
                                     config_version=sig.config_version, symbol=sig.symbol, timeframe=sig.timeframe,
                                     bar_time=sig.bar_time, side=sig.side.value, entry=sig.entry, sl=sig.sl,
                                     tp=sig.tp, reason=sig.reason, expires_at=sig.expires_at))

    def published_signals(self, limit: int = 200, since: datetime | None = None) -> list[PublishedSignalRow]:
        q = sa.select(PublishedSignalRow).order_by(PublishedSignalRow.created_at.desc()).limit(limit)
        if since:
            q = q.where(PublishedSignalRow.created_at >= since)
        with self.session() as s:
            return list(s.scalars(q))

    # ------------------------------------------------------------------ accounts (global; admin + node agent)

    def add_account(self, label: str, **fields: Any) -> int:
        with self.session() as s:
            row = AccountRow(label=label, **fields)
            s.add(row)
            s.flush()
            return row.id

    def get_account(self, account_id: int) -> AccountRow | None:
        with self.session() as s:
            return s.get(AccountRow, account_id)

    def accounts(self, status: str | None = None, node: str | None = None,
                 user_id: int | None = None) -> list[AccountRow]:
        q = sa.select(AccountRow).order_by(AccountRow.id)
        if status:
            q = q.where(AccountRow.status == status)
        if node:
            q = q.where(AccountRow.node == node)
        if user_id is not None:
            q = q.where(AccountRow.user_id == user_id)
        with self.session() as s:
            return list(s.scalars(q))

    def update_account(self, account_id: int, **fields: Any) -> None:
        with self.session() as s:
            row = s.get(AccountRow, account_id)
            if row is None:
                raise KeyError(f"account {account_id} not found")
            for k, v in fields.items():
                setattr(row, k, v)

    def ensure_account(self, account_id: int, label: str = "owner") -> AccountRow:
        """The account row, created (active, node local) if missing: the single-owner setup and tests."""
        with self.session() as s:
            row = s.get(AccountRow, account_id)
            if row is None:
                row = AccountRow(id=account_id, label=label, status="active")
                s.add(row)
                s.flush()
                if self.engine.dialect.name == "postgresql":  # an explicit id does not advance the sequence
                    s.execute(sa.text("SELECT setval(pg_get_serial_sequence('accounts', 'id'), "
                                      "(SELECT MAX(id) FROM accounts))"))
            return row

    def access_problem(self, account_id: int, now: datetime | None = None) -> str | None:
        """Why this account may not trade now (missing, not active, its user suspended or past access_until), or
        None. Executors check it at start and every minute (FR-28, FR-30)."""
        now = now or utcnow()
        with self.session() as s:
            acct = s.get(AccountRow, account_id)
            if acct is None:
                return f"account {account_id} does not exist"
            if acct.status != "active":
                return f"account {account_id} is {acct.status}"
            user = s.get(UserRow, acct.user_id) if acct.user_id is not None else None
        if acct.user_id is not None and user is None:
            return f"account {account_id}: user {acct.user_id} does not exist"
        if user is not None and user.status != "active":
            return f"user {user.email} is {user.status}"
        if user is not None and user.access_until is not None and user.access_until <= now:
            return f"access of {user.email} ended {user.access_until:%Y-%m-%d %H:%M} UTC"
        return None

    def set_account_secret(self, account_id: int, key_id: str, sealed: str) -> None:
        """Store (or replace) an account's sealed MT5 password and point accounts.secret_ref at it."""
        with self.session() as s:
            row = s.get(AccountSecretRow, account_id)
            if row is None:
                s.add(AccountSecretRow(account_id=account_id, key_id=key_id, sealed=sealed))
            else:
                row.key_id, row.sealed, row.created_at = key_id, sealed, utcnow()
            acct = s.get(AccountRow, account_id)
            if acct is not None:
                acct.secret_ref = f"sealed:{key_id}"

    def account_secret(self, account_id: int) -> AccountSecretRow | None:
        with self.session() as s:
            return s.get(AccountSecretRow, account_id)

    def accounts_with_secret(self) -> set[int]:
        with self.session() as s:
            return set(s.scalars(sa.select(AccountSecretRow.account_id)))

    # ------------------------------------------------------------------ users and logins (global; API, Telegram)

    def add_user(self, email: str, **fields: Any) -> int:
        with self.session() as s:
            row = UserRow(email=email, **fields)
            s.add(row)
            s.flush()
            return row.id

    def get_user(self, user_id: int) -> UserRow | None:
        with self.session() as s:
            return s.get(UserRow, user_id)

    def user_by_email(self, email: str) -> UserRow | None:
        with self.session() as s:
            return s.scalar(sa.select(UserRow).where(sa.func.lower(UserRow.email) == email.strip().lower()))

    def user_by_link_code(self, code: str) -> UserRow | None:
        with self.session() as s:
            return s.scalar(sa.select(UserRow).where(UserRow.link_code == code))

    def user_by_telegram_code(self, code: str) -> UserRow | None:
        with self.session() as s:
            return s.scalar(sa.select(UserRow).where(UserRow.telegram_code == code))

    def delete_user(self, user_id: int) -> bool:
        """Remove a user row (an invite withdrawn before it was accepted; the API checks that it has no accounts)."""
        with self.session() as s:
            row = s.get(UserRow, user_id)
            if row is None:
                return False
            s.delete(row)
            return True

    def user_by_chat(self, chat_id: int) -> UserRow | None:
        with self.session() as s:
            return s.scalar(sa.select(UserRow).where(UserRow.telegram_chat_id == chat_id))

    def users(self, status: str | None = None) -> list[UserRow]:
        q = sa.select(UserRow).order_by(UserRow.id)
        if status:
            q = q.where(UserRow.status == status)
        with self.session() as s:
            return list(s.scalars(q))

    def update_user(self, user_id: int, **fields: Any) -> None:
        with self.session() as s:
            row = s.get(UserRow, user_id)
            if row is None:
                raise KeyError(f"user {user_id} not found")
            for k, v in fields.items():
                setattr(row, k, v)

    def auth_factor(self, principal: str) -> AuthFactorRow | None:
        with self.session() as s:
            return s.get(AuthFactorRow, principal)

    def auth_factors(self) -> dict[str, AuthFactorRow]:
        with self.session() as s:
            return {r.principal: r for r in s.scalars(sa.select(AuthFactorRow))}

    def save_auth_factor(self, principal: str, **fields: Any) -> None:
        """Create the principal's factor, or update the given fields of the existing one."""
        with self.session() as s:
            row = s.get(AuthFactorRow, principal)
            if row is None:
                s.add(AuthFactorRow(principal=principal, **fields))
                return
            for k, v in fields.items():
                setattr(row, k, v)

    def use_totp_step(self, principal: str, step: int) -> bool:
        """Record `step` as used; False if it (or a later one) was already used: a code works once."""
        with self.session() as s:
            row = s.get(AuthFactorRow, principal, with_for_update=True)
            if row is None or (row.last_step is not None and step <= row.last_step):
                return False
            row.last_step = step
            return True

    def delete_auth_factor(self, principal: str) -> bool:
        with self.session() as s:
            row = s.get(AuthFactorRow, principal)
            if row is None:
                return False
            s.delete(row)
            return True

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
