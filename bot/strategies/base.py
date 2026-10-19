"""Strategy plug-in interface (FR-4). Strategies are pure: same inputs -> same signal, live or backtest."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import pandas as pd

from bot.config import StrategyConfig
from bot.domain import Signal, SymbolSpec, Tick


@dataclass(frozen=True)
class MarketData:
    symbol: str  # our base name
    bars: pd.DataFrame  # CLOSED bars only, ascending UTC open-time index, bid OHLC
    tick: Tick  # current bid/ask (entry prices)
    spec: SymbolSpec
    features: pd.DataFrame | None = None  # precomputed indicators aligned with `bars` (backtester); else computed


@dataclass(frozen=True)
class Decision:
    signal: Signal | None
    reason: str  # why there is / isn't a signal (journal + research diagnostics)


class Strategy(Protocol):
    name: str

    def history_bars(self, config: StrategyConfig, symbol: str) -> int:
        """How many closed bars evaluate() needs."""

    def wants(self, bar_open: datetime, config: StrategyConfig, symbol: str) -> bool:
        """Cheap pre-check before history is fetched (e.g. outside the trading window -> False)."""

    def evaluate(self, data: MarketData, config: StrategyConfig) -> Decision: ...

    def generate_signal(self, data: MarketData, config: StrategyConfig) -> Signal | None: ...
