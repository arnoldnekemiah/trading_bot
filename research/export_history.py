"""Export Exness history through the bridge (PRD Phase 3). READ-ONLY: never sends orders.

    .venv/bin/python -m research.export_history --symbols EURUSD,GBPUSD,USDJPY,BTCUSD \
        --start 2023-01-01 --end 2026-10-01 --timeframes M1,M5 [--ticks]

Writes research/data/<SYMBOL>/{M1,M5}.parquet, ticks/<YYYY-MM>.parquet and spec.json (contract size,
tick value, swaps, filling modes, stops level) for the backtester. Requests are chunked by month because the
terminal caps bars per request ("Max bars in chart"). If tick history is too short in the terminal, add
Exness's public tick-history downloads to research/data/<SYMBOL>/ticks/ in the same format (bid, ask).
"""

from __future__ import annotations

import argparse
import time
from datetime import UTC, datetime

import pandas as pd
from loguru import logger

from bot.adapters import AdapterError, make_adapter
from bot.config import get_settings
from bot.logging_setup import setup_logging
from bot.mt5_client import MT5Client
from research.data_io import save_bars, save_spec, symbol_dir


def months(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    edges = pd.date_range(pd.Timestamp(start).replace(day=1), end, freq="MS", tz="UTC").to_pydatetime().tolist()
    edges = [max(e, start) for e in edges] + [end]
    return [(a, b) for a, b in zip(edges[:-1], edges[1:], strict=True) if a < b]


def fetch_month(client: MT5Client, symbol: str, tf: str, a: datetime, b: datetime, typical: int | None,
                retries: int = 6, wait_s: float = 3.0) -> pd.DataFrame:
    """The terminal downloads old history from the server on first request (MT5 error -1 "Call failed"),
    so short or empty months are retried a few times before being accepted."""
    def get() -> pd.DataFrame:
        for _ in range(3):
            try:
                return client.bars_range(symbol, tf, a, b)
            except AdapterError as e:  # long server download: reconnect and ask again
                logger.warning("{} {} {:%Y-%m}: {} - reconnecting", symbol, tf, a, e)
                client.connect(attempts=5)
        return client.bars_range(symbol, tf, a, b)

    bars = get()
    for _ in range(retries):
        if len(bars) and (typical is None or len(bars) >= 0.3 * typical):
            break
        time.sleep(wait_s)
        bars = get()
    return bars


def export(client: MT5Client, symbol: str, start: datetime, end: datetime, timeframes: list[str], ticks: bool) -> None:
    spec = client.spec(symbol)
    save_spec(spec)
    logger.info("{} -> {} ({} digits, tick value {}, swaps {}/{})", symbol, spec.name, spec.digits, spec.tick_value,
                spec.swap_long, spec.swap_short)
    for tf in timeframes:
        frames, sizes = [], []
        for a, b in months(start, end):
            full_month = (b - a).days >= 27
            typical = int(pd.Series(sizes).median()) if sizes and full_month else None
            bars = fetch_month(client, symbol, tf, a, b, typical)
            if len(bars):
                frames.append(bars)
                if full_month:
                    sizes.append(len(bars))
            logger.info("{} {} {:%Y-%m}: {} bars", symbol, tf, a, len(bars))
        if frames:
            save_bars(symbol, tf, pd.concat(frames))
        logger.info("{} {}: {} bars total", symbol, tf, sum(len(f) for f in frames))
    if ticks:
        tdir = symbol_dir(symbol) / "ticks"
        tdir.mkdir(exist_ok=True)
        for a, b in months(start, end):
            df = client.ticks_range(symbol, a, b)
            if len(df):
                df.to_parquet(tdir / f"{a:%Y-%m}.parquet")
                logger.info("{} ticks {:%Y-%m}: {}", symbol, a, len(df))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default="EURUSD,GBPUSD,USDJPY,BTCUSD")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", default=datetime.now(UTC).strftime("%Y-%m-%d"))
    ap.add_argument("--timeframes", default="M1,M5")
    ap.add_argument("--ticks", action="store_true")
    args = ap.parse_args()

    settings = get_settings().model_copy(update={"mt5_bridge_timeout_s": 180.0})
    setup_logging("export", settings.log_dir)
    client = MT5Client(make_adapter(settings), allow_live=True)  # read-only: account type does not matter
    if not client.connect(attempts=3):
        raise SystemExit("could not connect to MT5")
    start = datetime.fromisoformat(args.start).replace(tzinfo=UTC)
    end = datetime.fromisoformat(args.end).replace(tzinfo=UTC)
    try:
        for sym in args.symbols.split(","):
            export(client, sym.strip(), start, end, args.timeframes.split(","), args.ticks)
    finally:
        client.shutdown()


if __name__ == "__main__":
    main()
