"""Local research data store: research/data/<SYMBOL>/{M1,M5}.parquet, ticks/<YYYY-MM>.parquet, spec.json."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from bot.config import PROJECT_ROOT
from bot.domain import SymbolSpec

DATA_DIR = PROJECT_ROOT / "research" / "data"
REPORTS_DIR = PROJECT_ROOT / "research" / "reports"


def symbol_dir(symbol: str, root: Path = DATA_DIR) -> Path:
    d = root / symbol
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_bars(symbol: str, timeframe: str, bars: pd.DataFrame, root: Path = DATA_DIR) -> Path:
    path = symbol_dir(symbol, root) / f"{timeframe}.parquet"
    if path.exists():
        old = pd.read_parquet(path)
        bars = pd.concat([old, bars])
        bars = bars[~bars.index.duplicated(keep="last")].sort_index()
    bars.to_parquet(path)
    return path


def load_bars(symbol: str, timeframe: str, root: Path = DATA_DIR) -> pd.DataFrame:
    df = pd.read_parquet(root / symbol / f"{timeframe}.parquet")
    df.index = pd.to_datetime(df.index, utc=True)
    return df


def save_spec(spec: SymbolSpec, root: Path = DATA_DIR) -> Path:
    path = symbol_dir(spec.base, root) / "spec.json"
    path.write_text(json.dumps(asdict(spec), indent=2))
    return path


def load_spec(symbol: str, root: Path = DATA_DIR) -> SymbolSpec:
    return SymbolSpec(**json.loads((root / symbol / "spec.json").read_text()))
