"""Strategy profiles (FR-37): named sets of strategy/instrument settings the owner switches between with
scripts/set_profile.py.

- patient: the strategy lab's choice (research/reports/lab_summary.csv) for the strategy/instrument pairs in
  PATIENT_PICKS: few trades (about 2-3 a week), the settings that held up best out of sample.
- active: for every strategy and instrument, the most active setting of the lab grid that lost nothing over the
  whole history (after costs) and nothing in the holdout year, with at least MIN_PER_WEEK trades a week. More
  trades (about 3-4 a weekday with one trade per instrument per day), roughly break-even. It is chosen on the same
  data it is measured on: an in-sample choice, not an independent test.

    .venv/bin/python -m research.profiles      # writes config/profiles/active.yaml and patient.yaml

Research only: nothing here changes the bot. The owner applies a profile with scripts/set_profile.py.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import yaml

from bot.strategy_admin import lab_evidence

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "research" / "reports"
RESULTS = [REPORTS / "lab_results.parquet", REPORTS / "lab_results_vp.parquet", REPORTS / "lab_results_btc.parquet"]
SUMMARY = REPORTS / "lab_summary.csv"
OUT_DIR = ROOT / "config" / "profiles"
MIN_PER_WEEK = 0.5
EXCLUDE = ("quiet_range", "scalp_reversion", "scalp_breakout")  # lost in every test / owner-switched (FR-43, FR-52)
PATIENT_PICKS = [("session_breakout", "XAUUSD"), ("order_block", "XAUUSD"), ("order_block", "GBPUSD"),
                 ("volume_profile", "USDJPY"), ("volume_profile", "EURUSD"), ("supply_demand", "BTCUSD")]


def load_trades(paths: list[Path]) -> pd.DataFrame:
    cols = ["strategy", "symbol", "params", "open_time", "r_multiple"]
    t = pd.concat([pd.read_parquet(p, columns=cols) for p in paths if p.exists()], ignore_index=True)
    t["open_time"] = pd.to_datetime(t["open_time"], utc=True)
    return t.drop_duplicates(["strategy", "symbol", "params", "open_time"])


def fold_shares(t: pd.DataFrame, windows: list[tuple], keys: list[str]) -> pd.Series:
    """Per setting, the share of walk-forward test windows (research.evidence.fold_windows) with a positive summed
    R, among the windows it traded in; NaN with fewer than two such windows (FR-47)."""
    bins = [pd.Timestamp(w[0]) for w in windows] + [pd.Timestamp(windows[-1][1])]
    inside = t[(t["open_time"] >= bins[0]) & (t["open_time"] < bins[-1])].copy()
    inside["fold"] = pd.cut(inside["open_time"], bins=bins, labels=False, right=False)
    per_fold = inside.groupby([*keys, "fold"])["r_multiple"].sum()
    by_key = per_fold.groupby(level=keys)
    share = by_key.apply(lambda s: (s > 0).mean() if len(s) >= 2 else float("nan"))
    return share.rename("fold_share")


def active_profile(trades: pd.DataFrame, start: datetime, holdout: datetime, end: datetime,
                   min_per_week: float = MIN_PER_WEEK, windows: list[tuple] | None = None,
                   min_fold_share: float = 0.5) -> dict[str, dict[str, dict]]:
    """{strategy: {symbol: {"params": {...dotted...}, "evidence": str}}}: per strategy and symbol, the setting
    with the most trades among those with average R >= 0 over [start, end], holdout sum R >= 0 and (FR-47, when
    the walk-forward `windows` are given) a positive summed R in at least `min_fold_share` of the test windows it
    traded in, so a setting carried by one good quarter is not picked."""
    t = trades[~trades["strategy"].isin(EXCLUDE)]
    weeks = (end - start).days / 7
    hold = t[t["open_time"] >= holdout]
    keys = ["strategy", "symbol", "params"]
    g = t.groupby(keys)["r_multiple"].agg(n="size", avg="mean", total="sum")
    g = g.join(hold.groupby(keys)["r_multiple"].agg(hn="size", hsum="sum")).fillna({"hn": 0, "hsum": 0.0})
    stable = g["n"] > -1  # every setting, until the windows say otherwise
    if windows:
        g = g.join(fold_shares(t, windows, keys))
        stable = g["fold_share"] >= min_fold_share
    ok = g[(g["avg"] >= 0) & (g["hsum"] >= 0) & (g["n"] / weeks >= min_per_week) & stable].reset_index()
    best = ok.sort_values(["n", "avg"], ascending=False).groupby(["strategy", "symbol"]).head(1)
    out: dict[str, dict[str, dict]] = {}
    for r in best.sort_values(["strategy", "symbol"]).itertuples():
        folds = (f", positive in {r.fold_share:.0%} of the walk-forward test windows" if windows else "")
        out.setdefault(r.strategy, {})[r.symbol] = {
            "params": json.loads(r.params),
            "evidence": (f"{r.symbol}: active setting, {start:%Y-%m-%d} to {end:%Y-%m-%d} {r.n} trades "
                         f"({r.n / weeks:.1f}/week) avg {r.avg:+.3f}R, sum {r.total:+.1f}R; holdout year "
                         f"{int(r.hn)} trades {r.hsum:+.1f}R{folds} (in-sample choice, not an independent test)")}
    return out


def patient_profile(summary_csv: Path, picks: list[tuple[str, str]] = PATIENT_PICKS) -> dict[str, dict[str, dict]]:
    rows = pd.read_csv(summary_csv)
    out: dict[str, dict[str, dict]] = {}
    for strategy, symbol in picks:
        row = rows[(rows["strategy"] == strategy) & (rows["symbol"] == symbol)]
        if row.empty:
            raise SystemExit(f"{summary_csv} has no {strategy} {symbol} row")
        out.setdefault(strategy, {})[symbol] = {
            "params": json.loads(row.iloc[0]["params"]),
            "evidence": lab_evidence(strategy, [symbol], summary_csv)[symbol]}
    return out


def write_profile(path: Path, name: str, description: str, strategies: dict[str, dict[str, dict]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    head = (f"# Strategy profile '{name}', generated by research/profiles.py on {datetime.now(UTC):%Y-%m-%d %H:%M} "
            "UTC.\n# Apply: .venv/bin/python scripts/set_profile.py " + name + "\n")
    body = yaml.safe_dump({"name": name, "description": description, "strategies": strategies}, sort_keys=False,
                          allow_unicode=True, width=120)
    path.write_text(head + body)


def summary_line(trades: pd.DataFrame, profile: dict[str, dict[str, dict]], holdout: datetime) -> str:
    """Trades a weekday and R with every pair of the profile running and one trade per instrument per day."""
    sel = {(s, sym, json.dumps(v["params"], sort_keys=True)) for s, d in profile.items() for sym, v in d.items()}
    t = trades.assign(p=trades["params"].map(lambda p: json.dumps(json.loads(p), sort_keys=True)))
    t = t[[k in sel for k in zip(t["strategy"], t["symbol"], t["p"], strict=True)]]
    first = t.sort_values("open_time").groupby(["symbol", t["open_time"].dt.date]).head(1)
    days = pd.bdate_range(t["open_time"].min(), t["open_time"].max()).size or 1
    h = first[first["open_time"] >= holdout]
    return (f"{len(first) / days:.1f} trades a weekday, avg {first['r_multiple'].mean():+.3f}R; holdout year "
            f"{len(h)} trades {h['r_multiple'].sum():+.1f}R")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--min-per-week", type=float, default=MIN_PER_WEEK)
    args = ap.parse_args()
    from research.evidence import fold_windows
    from research.run_research import TEST_MONTHS, TRAIN_MONTHS, WARMUP_DAYS

    meta = json.loads((REPORTS / "lab_results.meta.json").read_text())
    start, holdout, end = (pd.Timestamp(meta[k]) for k in ("data_start", "holdout_start", "data_end"))
    trades = load_trades(RESULTS)
    windows = fold_windows(start + pd.Timedelta(days=WARMUP_DAYS), holdout, TRAIN_MONTHS, TEST_MONTHS)
    active = active_profile(trades, start, holdout, end, args.min_per_week, windows=windows)
    patient = patient_profile(SUMMARY)
    write_profile(args.out_dir / "active.yaml", "active",
                  "Most active lab settings that lost nothing over 2023-2026 and in the holdout year: "
                  + summary_line(trades, active, holdout) + ". Roughly break-even; in-sample choice.", active)
    write_profile(args.out_dir / "patient.yaml", "patient",
                  "The lab's choice per instrument: " + summary_line(trades, patient, holdout)
                  + ". Only XAUUSD and USDJPY held up out of sample.", patient)
    for name, prof in (("active", active), ("patient", patient)):
        print(f"{name}: {summary_line(trades, prof, holdout)}")
        for s, d in prof.items():
            for v in d.values():
                print(f"  {s} {v['evidence']}")
    print(f"written to {args.out_dir}")


if __name__ == "__main__":
    main()
