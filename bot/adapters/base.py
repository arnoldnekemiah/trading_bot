"""The adapter protocol every MT5 bridge implements (FR-1). Methods return bot.domain types only."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

import pandas as pd

from bot.domain import AccountInfo, Deal, OrderRequest, OrderResult, Position, SymbolSpec, TerminalInfo, Tick

BAR_COLUMNS = ["open", "high", "low", "close", "tick_volume", "spread"]  # index: UTC open time
TICK_COLUMNS = ["bid", "ask"]  # index: UTC time


class AdapterError(RuntimeError):
    """The bridge/terminal failed (not a trade rejection). mt5_client treats it as a lost connection."""


class SymbolUnavailable(AdapterError):
    """One instrument cannot be read (not in this account's Market Watch, unknown to the broker): the link itself is
    fine, so mt5_client does not mark it down. Only that instrument's step fails."""


@runtime_checkable
class MT5Adapter(Protocol):
    name: str

    def connect(self) -> None:
        """Connect and initialize; raise AdapterError on failure."""

    def shutdown(self) -> None: ...

    def ping(self) -> bool:
        """Cheap liveness check of bridge + terminal."""

    def last_error(self) -> tuple[int, str]: ...

    def account_info(self) -> AccountInfo: ...

    def terminal_info(self) -> TerminalInfo: ...

    def symbol_names(self) -> list[str]: ...

    def symbol_spec(self, name: str, base: str) -> SymbolSpec: ...

    def tick(self, name: str) -> Tick: ...

    def bars(self, name: str, timeframe: str, start_pos: int, count: int) -> pd.DataFrame:
        """Most recent bars: start_pos 0 is the forming bar. Ascending UTC index."""

    def bars_range(self, name: str, timeframe: str, start: datetime, end: datetime) -> pd.DataFrame: ...

    def ticks_range(self, name: str, start: datetime, end: datetime) -> pd.DataFrame: ...

    def positions(self) -> list[Position]: ...

    def history_deals(self, start: datetime, end: datetime, position: int | None = None) -> list[Deal]: ...

    def order_check(self, request: OrderRequest) -> OrderResult: ...

    def order_send(self, request: OrderRequest) -> OrderResult: ...

    def loss_per_lot(self, name: str, side: str, price_open: float, price_sl: float) -> float | None:
        """Account-currency loss of 1 lot from open to SL (order_calc_profit), or None if unavailable."""

    def server_time(self) -> datetime:
        """Current broker time expressed in UTC (latest tick time)."""
