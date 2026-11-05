"""Export the bot's live execution quality (FR-46) for the lab. READ-ONLY: reads the journal, sends nothing.

    .venv/bin/python scripts/export_execution.py [--out research/data/live_execution.csv] [--days 365]

One row per closed live trade: symbol, strategy, UTC hour of entry, spread at entry, entry and exit slippage
(points), send-to-fill latency (ms), order attempts, close reason, R, MFE/MAE (R). research/run_research.py reads
the file (when present) to set each symbol's slippage assumption from what the broker actually did.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.config import PROJECT_ROOT, get_settings  # noqa: E402
from db.repo import Repo  # noqa: E402

DEFAULT_OUT = PROJECT_ROOT / "research" / "data" / "live_execution.csv"
COLUMNS = ["open_time", "symbol", "strategy", "side", "hour_utc", "spread_at_entry", "slippage_points",
           "exit_slippage_points", "latency_ms", "attempts", "close_reason", "r_multiple", "mfe_r", "mae_r",
           "account_id"]


def execution_frame(trades: pd.DataFrame) -> pd.DataFrame:
    """The export's columns from a trades frame (missing telemetry columns come out empty)."""
    if trades is None or trades.empty:
        return pd.DataFrame(columns=COLUMNS)
    t = trades.copy()
    t["open_time"] = pd.to_datetime(t["open_time"], utc=True, format="ISO8601")
    t["hour_utc"] = t["open_time"].dt.hour
    for c in COLUMNS:
        if c not in t:
            t[c] = None
    return t[COLUMNS].sort_values("open_time").reset_index(drop=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--all-accounts", action="store_true", help="every account's trades (default: account 1)")
    args = ap.parse_args()
    settings = get_settings()
    repo = Repo(settings.database_url) if not args.all_accounts else Repo(settings.database_url).for_account(None)
    since = datetime.now(UTC) - timedelta(days=args.days)
    frame = execution_frame(repo.trades_frame(kind="live", status="closed", start=since, limit=100_000))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(args.out, index=False)
    print(f"{len(frame)} closed live trade(s) since {since:%Y-%m-%d} -> {args.out}")
    if len(frame):
        by = frame.groupby("symbol")[["slippage_points", "exit_slippage_points", "latency_ms"]].median()
        print(by.round(1).to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
