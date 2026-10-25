"""Data for the book's figures and tables: the exported Exness demo history (research/data), the lab's CSVs
(research/reports) and the bot's own code. With synthetic=True (tests, machines without the export) every
series comes from bot.synthetic and every caption says so."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

import numpy as np
import pandas as pd

from bot.config import PROJECT_ROOT, deep_merge, load_risk_config, load_strategy_config
from bot.domain import SymbolSpec
from bot.synthetic import DEFAULT_PROFILES, SymbolProfile, generate_m1, resample
from research.data_io import DATA_DIR, REPORTS_DIR

SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD"]
LABEL = {"EURUSD": "EUR/USD", "GBPUSD": "GBP/USD", "USDJPY": "USD/JPY", "XAUUSD": "XAU/USD (gold)",
         "BTCUSD": "BTC/USD", "USDCHF": "USD/CHF", "AUDUSD": "AUD/USD", "USDCAD": "USD/CAD", "NZDUSD": "NZD/USD"}
SHORT = {"XAUUSD": "Gold", "BTCUSD": "BTC/USD"}
TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14_400, "D1": 86_400}
PIP = {"EURUSD": 0.0001, "GBPUSD": 0.0001, "USDJPY": 0.01, "XAUUSD": 0.1, "BTCUSD": 1.0}  # book convention

_SYN_PROFILES: dict[str, SymbolProfile] = {
    **DEFAULT_PROFILES,
    "XAUUSD": SymbolProfile("XAUUSD", "XAUUSDm", 2400.0, 3, 1e-3, 100, 0.009, 240, currency_base="XAU"),
}
_SYN_SWAPS = {"EURUSD": (-5.5, 0.0), "GBPUSD": (-2.0, -0.7), "USDJPY": (0.0, -13.9), "XAUUSD": (-516.5, 0.0),
              "BTCUSD": (-1910.2, 0.0)}


def short(sym: str) -> str:
    return SHORT.get(sym, LABEL.get(sym, sym))


@cache
def code_fingerprint(strategy: str) -> str:
    """Short hash of the strategy's source module and the backtester: a cached test is only reused for the same
    code."""
    import inspect

    from book.strategies import TEACHING
    from bot.strategies import STRATEGIES
    from research.backtest import engine as backtest_engine

    obj = TEACHING.get(strategy) or STRATEGIES[strategy]
    src = inspect.getsource(inspect.getmodule(type(obj))) + inspect.getsource(backtest_engine)
    return hashlib.md5(src.encode()).hexdigest()[:6]


class BookData:
    def __init__(self, synthetic: bool = False, data_dir: Path = DATA_DIR, reports_dir: Path = REPORTS_DIR,
                 config_dir: Path | None = None, cache_dir: Path | None = None, synthetic_days: int = 150):
        self.data_dir, self.reports_dir, self.config_dir = data_dir, reports_dir, config_dir
        have = all((data_dir / s / "M1.parquet").exists() and (data_dir / s / "spec.json").exists()
                   for s in SYMBOLS)
        self.synthetic = synthetic or not have
        self.cache_dir = cache_dir or (PROJECT_ROOT / "book" / ".cache")
        self._syn_end = datetime(2026, 10, 16, tzinfo=UTC)
        self._syn_days = synthetic_days

    # ---------------------------------------------------------------- prices

    @cache  # noqa: B019 - one BookData per build
    def m1(self, sym: str) -> pd.DataFrame:
        if self.synthetic:
            seed = 11 + SYMBOLS.index(sym) if sym in SYMBOLS else 99
            return generate_m1(_SYN_PROFILES[sym], self._syn_end - timedelta(days=self._syn_days), self._syn_end,
                               seed=seed)
        from research.data_io import load_bars

        return load_bars(sym, "M1", self.data_dir)

    @cache  # noqa: B019
    def bars(self, sym: str, tf: str) -> pd.DataFrame:
        if tf == "M1":
            return self.m1(sym)
        if tf == "M5" and not self.synthetic and (self.data_dir / sym / "M5.parquet").exists():
            from research.data_io import load_bars

            return load_bars(sym, "M5", self.data_dir)
        return resample(self.m1(sym), TF_SECONDS[tf])

    def last(self, sym: str, tf: str, days: float) -> pd.DataFrame:
        b = self.bars(sym, tf)
        return b[b.index >= b.index[-1] - pd.Timedelta(days=days)]

    def between(self, sym: str, tf: str, start, end) -> pd.DataFrame:
        b = self.bars(sym, tf)
        return b[(b.index >= pd.Timestamp(start)) & (b.index < pd.Timestamp(end))]

    @cache  # noqa: B019
    def spec(self, sym: str) -> SymbolSpec:
        if not self.synthetic:
            return SymbolSpec(**json.loads((self.data_dir / sym / "spec.json").read_text()))
        p = _SYN_PROFILES[sym]
        tick_value = p.point * p.contract_size / (p.price if p.currency_profit != "USD" else 1.0)
        sl, ss = _SYN_SWAPS[sym]
        return SymbolSpec(name=p.broker_name, base=sym, digits=p.digits, point=p.point, tick_size=p.point,
                          tick_value=tick_value, contract_size=p.contract_size, volume_min=p.volume_min,
                          volume_max=p.volume_max, volume_step=p.volume_step, stops_level=0, freeze_level=0,
                          filling_flags=3, swap_long=sl, swap_short=ss, swap_mode=1, swap_rollover3days=3,
                          currency_profit=p.currency_profit, currency_margin=p.currency_base, category=p.category)

    def price(self, sym: str) -> float:
        return float(self.m1(sym)["close"].iat[-1])

    # ---------------------------------------------------------------- captions

    def period(self, sym: str = "XAUUSD") -> tuple[datetime, datetime]:
        b = self.m1(sym)
        return b.index[0].to_pydatetime(), b.index[-1].to_pydatetime()

    def source(self, sym: str | None = None, start=None, end=None) -> str:
        if self.synthetic:
            return "Synthetic data generated for illustration (not market data)."
        a, b = self.period(sym or "XAUUSD")
        a, b = (pd.Timestamp(start) if start is not None else a), (pd.Timestamp(end) if end is not None else b)
        name = f"{self.spec(sym).name} " if sym else ""
        return f"Source: Exness demo price data, {name}{a:%d %b %Y} to {b:%d %b %Y} (UTC)."

    # ---------------------------------------------------------------- research results

    def _csv(self, name: str) -> pd.DataFrame:
        path = self.reports_dir / name
        return pd.read_csv(path) if path.exists() else pd.DataFrame()

    def lab_summary(self) -> pd.DataFrame:
        return pd.DataFrame() if self.synthetic else self._csv("lab_summary.csv")

    def folds(self) -> pd.DataFrame:
        return pd.DataFrame() if self.synthetic else self._csv("walkforward_folds.csv")

    def holdout_trades(self) -> pd.DataFrame:
        t = pd.DataFrame() if self.synthetic else self._csv("holdout_trades.csv")
        if len(t):
            for c in ("open_time", "close_time"):
                t[c] = pd.to_datetime(t[c], utc=True)
        return t

    def chosen_params(self, strategy: str, sym: str) -> dict:
        lab = self.lab_summary()
        row = lab[(lab["strategy"] == strategy) & (lab["symbol"] == sym)] if len(lab) else lab
        return json.loads(row["params"].iat[0]) if len(row) else {}

    def strategy_config(self, strategy: str, sym: str, params: dict | None = None, timeframe: str | None = None):
        from bot.config import StrategyConfig
        from research.run_research import nested

        base = load_strategy_config(strategy, self.config_dir) if self.config_dir else load_strategy_config(strategy)
        # the YAML defaults are the textbook settings; per-symbol overrides (settings chosen by a walk-forward test)
        # are never mixed in: a chosen setting is always passed explicitly as `params`
        defaults = deep_merge(base.defaults, nested(params or {}))
        return StrategyConfig(name=strategy, version=0, magic=1, timeframe=timeframe or base.timeframe,
                              symbols=[sym], defaults=defaults)

    def backtest(self, strategy: str, sym: str, params: dict | None = None, risk_pct: float = 0.5) -> pd.DataFrame:
        """Trades of one strategy/symbol over the whole history (same engine and costs as the lab). Cached."""
        from book.strategies import TEACHING

        # the key covers the settings actually tested and the code: a changed YAML default or engine never
        # reuses an old result
        settings = params or {} if strategy in TEACHING else self.strategy_config(strategy, sym, params).model_dump()
        digest = hashlib.md5(json.dumps(settings, sort_keys=True, default=str).encode()).hexdigest()[:8]
        key = f"{strategy}_{sym}_{digest}_{code_fingerprint(strategy)}"
        end = self.m1(sym).index[-1]
        path = self.cache_dir / f"{'syn_' if self.synthetic else ''}{key}_{end:%Y%m%d}.csv"
        if path.exists():
            t = pd.read_csv(path)
            for c in ("open_time", "close_time"):
                if c in t:
                    t[c] = pd.to_datetime(t[c], utc=True)
            return t
        from book.strategies import TeachingConfig
        from bot.strategies import STRATEGIES
        from research.backtest.engine import Backtester, SymbolData, research_risk_config
        from research.run_research import WARMUP_DAYS, costs_for

        if strategy in TEACHING:
            engine, cfg = TEACHING[strategy], TeachingConfig(strategy, "H1", [sym], params or {})
        else:
            engine, cfg = STRATEGIES[strategy], self.strategy_config(strategy, sym, params)
        owner = load_risk_config(self.config_dir) if self.config_dir else load_risk_config()
        risk = research_risk_config(owner, risk_pct, [sym])
        bars = self.bars(sym, cfg.timeframe)
        bt = Backtester(engine, cfg, risk, {sym: self.spec(sym)}, costs_for(sym, risk.rollover_utc), 10_000.0)
        start = (bars.index[0] + pd.Timedelta(days=min(WARMUP_DAYS, 10 if self.synthetic else WARMUP_DAYS)))
        t = bt.run({sym: SymbolData(bars, self.m1(sym))}, start=start.to_pydatetime()).trades
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        t.to_csv(path, index=False)
        if len(t):
            for c in ("open_time", "close_time"):
                t[c] = pd.to_datetime(t[c], utc=True)
        return t


def r_values(trades: pd.DataFrame) -> np.ndarray:
    return trades["r_multiple"].astype(float).to_numpy() if len(trades) else np.array([])


def with_spec(spec: SymbolSpec, **kw) -> SymbolSpec:
    return replace(spec, **kw)
