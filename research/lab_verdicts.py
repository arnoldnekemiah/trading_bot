"""The main lab's verdicts for the dashboard (FR-45), from its existing summary, without re-running the lab.

    .venv/bin/python -m research.lab_verdicts [--summary research/reports/lab_summary.csv] \\
        [--meta research/reports/lab_results.meta.json] [--out config/lab/main.json]

Writes config/lab/main.json in the same format as a lab run's own result (research/run_research.py
write_lab_result): per strategy and pair the verdict (bot.strategy_admin.lab_verdict), the walk-forward and holdout
R stats, trades per week in the holdout year and the lab's chosen parameters. The API reads it through its config
mount and the Strategies page shows it beside each live strategy and pair. A new main lab run writes the file itself.
"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import UTC, datetime
from pathlib import Path

from bot.config import PROJECT_ROOT
from bot.strategy_admin import lab_verdict
from research.data_io import REPORTS_DIR

STATS = ("trades", "win_rate", "pf_r", "avg_r", "sum_r")
EVIDENCE = ("oos_t_stat", "oos_stressed_sum_r", "pick_t_stat", "pick_p_best_of_n", "oos_news_sum_r")  # FR-47


def _num(v: str | None) -> float | int | None:
    if v in (None, ""):
        return None
    f = float(v)
    return int(f) if f.is_integer() and "." not in v else f


def summary_results(summary_csv: Path, meta: dict, report: str = "docs/research-report.md") -> dict:
    """The lab summary CSV and its cache's meta (data_end, holdout_start) as a config/lab/<name>.json document."""
    data_end = datetime.fromisoformat(meta["data_end"])
    holdout_start = datetime.fromisoformat(meta["holdout_start"])
    weeks = max((data_end - holdout_start).days / 7, 1)
    results = []
    with open(summary_csv, newline="") as f:
        for r in csv.DictReader(f):
            stats = {f"{part}_{k}": _num(r.get(f"{part}_{k}")) for part in ("oos", "holdout") for k in STATS}
            ev = {k: _num(r.get(k)) for k in EVIDENCE if r.get(k) not in (None, "")}
            if r.get("pick"):
                ev["pick"] = r["pick"]
            results.append({"strategy": r["strategy"], "symbol": r["symbol"],
                            "verdict": lab_verdict(stats["oos_sum_r"], stats["holdout_sum_r"],
                                                   oos_trades=stats["oos_trades"], t_stat=ev.get("oos_t_stat"),
                                                   p_best_of_n=ev.get("pick_p_best_of_n"),
                                                   stressed_sum_r=ev.get("oos_stressed_sum_r")),
                            **stats, **ev,
                            "trades_per_week": round((stats["holdout_trades"] or 0) / weeks, 1),
                            "params": json.loads(r["params"]) if r.get("params") else {}})
    return {"generated": datetime.now(UTC).isoformat(timespec="seconds"), "data_end": data_end.isoformat(),
            "holdout_start": holdout_start.isoformat(), "report": report, "results": results}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summary", type=Path, default=REPORTS_DIR / "lab_summary.csv")
    ap.add_argument("--meta", type=Path, default=REPORTS_DIR / "lab_results.meta.json")
    ap.add_argument("--out", type=Path, default=PROJECT_ROOT / "config" / "lab" / "main.json")
    args = ap.parse_args()
    doc = summary_results(args.summary, json.loads(args.meta.read_text()))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, indent=2) + "\n")
    print(f"{len(doc['results'])} lab verdicts written to {args.out}")


if __name__ == "__main__":
    main()
