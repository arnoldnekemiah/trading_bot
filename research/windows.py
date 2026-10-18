"""Find each symbol's quietest trading windows from exported M1 data (PRD Phase 3 gate).

    .venv/bin/python -m research.windows --symbols EURUSD,GBPUSD,USDJPY,BTCUSD [--minutes 60]

For every candidate window start (every 30 min, UTC) it measures, across days: median M5 bar range, median
and p95 spread, and the spread-to-range cost ratio. Windows are ranked by range x (1 + cost ratio): quiet but
not eaten by spread. Output: research/reports/windows_<SYMBOL>.csv plus the top candidates printed.
"""

from __future__ import annotations

import argparse

import pandas as pd

from bot.synthetic import resample
from research.data_io import REPORTS_DIR, load_bars, load_spec


def rank_windows(m1: pd.DataFrame, point: float, minutes: int = 60, step: int = 30) -> pd.DataFrame:
    m5 = resample(m1, 300)
    m5 = m5.assign(range_pts=(m5["high"] - m5["low"]) / point, tod=m5.index.hour * 60 + m5.index.minute)
    m1 = m1.assign(tod=m1.index.hour * 60 + m1.index.minute)
    rows = []
    for start in range(0, 24 * 60, step):
        mins = [(start + k) % (24 * 60) for k in range(minutes)]
        bars = m5[m5["tod"].isin(mins)]
        spreads = m1[m1["tod"].isin(mins)]["spread"]
        if bars.empty:
            continue
        med_range = float(bars["range_pts"].median())
        med_spread = float(spreads.median())
        rows.append({
            "window_start_utc": f"{start // 60:02d}:{start % 60:02d}",
            "minutes": minutes,
            "days": int(bars.index.normalize().nunique()),
            "median_m5_range_pts": round(med_range, 1),
            "median_spread_pts": round(med_spread, 1),
            "p95_spread_pts": round(float(spreads.quantile(0.95)), 1),
            "cost_ratio": round(med_spread / med_range, 3) if med_range else None,
        })
    out = pd.DataFrame(rows)
    out["score"] = out["median_m5_range_pts"] * (1 + out["cost_ratio"].fillna(10))
    return out.sort_values("score").reset_index(drop=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default="EURUSD,GBPUSD,USDJPY,BTCUSD")
    ap.add_argument("--minutes", type=int, default=60)
    ap.add_argument("--top", type=int, default=5)
    args = ap.parse_args()
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    for sym in args.symbols.split(","):
        sym = sym.strip()
        ranked = rank_windows(load_bars(sym, "M1"), load_spec(sym).point, args.minutes)
        path = REPORTS_DIR / f"windows_{sym}.csv"
        ranked.to_csv(path, index=False)
        print(f"\n{sym} (full table: {path})")
        print(ranked.head(args.top).to_string(index=False))


if __name__ == "__main__":
    main()
