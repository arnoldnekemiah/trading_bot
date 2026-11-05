"""Exit study (FR-48): do the new exits and filters improve the live settings? Research only: nothing here changes
the bot; the owner applies a result through the profiles (scripts/set_profile.py) or the Settings page.

    .venv/bin/python -u -m research.exits [--workers 8] [--write]

1. The strategy/instrument settings of config/profiles/active.yaml and patient.yaml are backtested with every exit
   variant (VARIANTS: partial take-profit, stale exit, structure / previous-day target, volatility band) on the lab's
   data and period, with the same strategy, sizing and exit code as the live bot.
2. A variant is adopted only by the refine lab's rule fixed BEFORE the run (research.refine.decide): against the
   baseline, the summed R and the R profit factor improve, at least 60% of the settings improve, every calendar year
   improves, and the max drawdown (in R) is at most 20% worse. One variant per strategy; the baseline wins ties.
3. Outputs: docs/exit-report.md, research/reports/exit_summary.csv and exit_results.parquet. --write rewrites the
   profiles with the adopted exits (previous files kept as *_pre_exits.yaml). The holdout year was looked at by
   earlier lab runs, so year-by-year consistency stands in for a fresh out-of-sample test (the report says so).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime

import pandas as pd
import yaml

from bot.config import PROJECT_ROOT, load_risk_config
from research.backtest.engine import research_risk_config
from research.profiles import write_profile
from research.refine import PROFILES, REPORTS, _md_table, decide, load_settings, merged, stats

DOCS_MD = PROJECT_ROOT / "docs" / "exit-report.md"

# every variant is a hypothesis; {} is the baseline (today's exits). Zone engines take exit.*, the breakout its own.
VARIANTS: dict[str, dict[str, dict]] = {
    "none": {},
    "partial 50% at 1R": {"*": {"management.partial_tp_r": 1.0}},
    "partial 50% at 1.5R": {"*": {"management.partial_tp_r": 1.5}},
    "stale 8 bars < 0.3R": {"*": {"management.stale_after_bars": 8}},
    "stale 16 bars < 0.3R": {"*": {"management.stale_after_bars": 16}},
    "structure target": {"order_block": {"exit.tp": "structure"}, "supply_demand": {"exit.tp": "structure"},
                         "session_breakout": {"tp": "prev_day"}},
    "vol band p10-p90": {"order_block": {"vol_band": {"min_percentile": 10, "max_percentile": 90}},
                         "supply_demand": {"vol_band": {"min_percentile": 10, "max_percentile": 90}},
                         "session_breakout": {"vol_band": {"min_percentile": 10, "max_percentile": 90}}},
}


def variant_params(variant: str, strategy: str) -> dict | None:
    """The parameter fragment of `variant` for `strategy`, None when the variant does not apply to it."""
    spec = VARIANTS[variant]
    if not spec:
        return {}
    if "*" in spec:
        return spec["*"]
    return spec.get(strategy)


def run_all(settings: dict[tuple, dict], workers: int, data_end: str | None) -> dict[tuple, pd.DataFrame]:
    from research.run_research import run_combo

    owner = load_risk_config()
    symbols = sorted({v["symbol"] for v in settings.values()})
    risk = research_risk_config(owner, owner.limits.risk_per_trade_pct or 0.5, symbols)
    tasks, index = [], {}
    for key, s in settings.items():
        for name in VARIANTS:
            frag = variant_params(name, s["strategy"])
            if frag is None:
                continue
            params = {**s["params"], **frag}
            tasks.append((s["strategy"], s["symbol"], params, risk.model_dump(), risk.rollover_utc, data_end))
            index[(s["strategy"], s["symbol"], json.dumps(params, sort_keys=True))] = (key, name)
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ.setdefault(var, "1")
    print(f"running {len(tasks)} backtests ({len(settings)} settings x up to {len(VARIANTS)} exits) on {workers} "
          "workers...", flush=True)
    out, done = {}, 0
    for sym in symbols:
        with ProcessPoolExecutor(workers) as ex:
            for strat, s, pkey, recs in ex.map(run_combo, [t for t in tasks if t[1] == sym], chunksize=2):
                df = pd.DataFrame(recs)
                if len(df):
                    df["open_time"] = pd.to_datetime(df["open_time"], utc=True)
                    df["close_time"] = pd.to_datetime(df["close_time"], utc=True)
                    df["strategy"] = strat
                out[index[(strat, s, pkey)]] = df
                done += 1
                if done % 10 == 0:
                    print(f"  {done}/{len(tasks)}", flush=True)
    return out


def load_results(settings: dict[tuple, dict]) -> dict[tuple, pd.DataFrame]:
    """{(setting key, variant): trades} from the study's cached exit_results.parquet (settings without trades in a
    variant come back empty)."""
    cached = pd.read_parquet(REPORTS / "exit_results.parquet")
    out: dict[tuple, pd.DataFrame] = {}
    for key, s in settings.items():
        for name in VARIANTS:
            if variant_params(name, s["strategy"]) is None:
                continue
            mask = ((cached["setting"] == f"{key[0]} {key[1]}") & (cached["params"] == key[2])
                    & (cached["variant"] == name))
            out[(key, name)] = cached[mask].drop(columns=["setting", "params", "variant"]).reset_index(drop=True)
    return out


def choose(results: dict[tuple, pd.DataFrame], settings: dict[tuple, dict]) -> tuple[dict[str, str], list[dict]]:
    """Per strategy, the passing variant with the largest R gain against today's exits, else "none"."""
    rows, chosen = [], {}
    for strat in sorted({k[0] for k in settings}):
        keys = [k for k in settings if k[0] == strat]
        best, best_gain = "none", 0.0
        for name in VARIANTS:
            if name == "none" or variant_params(name, strat) is None:
                continue
            if any((k, name) not in results for k in keys):
                continue
            d = decide({k: results[(k, "none")] for k in keys}, {k: results[(k, name)] for k in keys}, keys)
            rows.append({"strategy": strat, "exit": name, **d})  # d["variant"] holds the variant's statistics
            if d["passed"] and d["delta_r"] > best_gain:
                best, best_gain = name, d["delta_r"]
        chosen[strat] = best
    return chosen, rows


def _fmt(r: dict) -> dict:
    return {"strategy": r["strategy"], "variant": r["exit"],
            "sum R": f"{r['base']['sum_r']:+.1f} -> {r['variant']['sum_r']:+.1f}",
            "PF": f"{r['base']['pf_r']} -> {r['variant']['pf_r']}",
            "max DD R": f"{r['base']['max_dd_r']} -> {r['variant']['max_dd_r']}", "improved": f"{r['share']:.0%}",
            "by year": " ".join(f"{y}:{d:+.1f}" for y, d in r["years"].items()),
            "verdict": "PASS" if r["passed"] else "no: " + "; ".join(r["reasons"])}


def write_report(meta: dict, chosen: dict[str, str], rows: list[dict], per_setting: list[dict]) -> None:
    md = ["# Exit report: partial take-profit, stale exit, structure targets, volatility band", "",
          f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC by `python -m research.exits`. Not financial advice.", "",
          f"Data {meta['data_start'][:10]} -> {meta['data_end'][:10]}, the profiles' settings (active + patient), the "
          "live bot's own code. Rule fixed before the run (research.refine.decide): sum R and PF up, >= 60% of the "
          "settings better, every year better, max drawdown at most 20% worse. The holdout year was seen by earlier "
          "lab runs, so year-by-year consistency stands in for a fresh test; the forward test is the proof.", "",
          "## Adopted", "", _md_table([{"strategy": s, "exit": v} for s, v in chosen.items()]),
          "## Variants against today's exits", "", _md_table([_fmt(r) for r in rows]),
          "## Per setting", "", _md_table(per_setting)]
    DOCS_MD.write_text("\n".join(md))


def write_profiles(chosen: dict[str, str], settings: dict[tuple, dict]) -> None:
    for name in ("active", "patient"):
        src = PROFILES / f"{name}.yaml"
        if not src.exists():
            continue
        shutil.copy(src, PROFILES / f"{name}_pre_exits.yaml")
        prof = yaml.safe_load(src.read_text())
        for strat, per in (prof.get("strategies") or {}).items():
            frag = variant_params(chosen.get(strat, "none"), strat) or {}
            for v in per.values():
                if frag:
                    v["params"] = {**v["params"], **frag}
                    v["evidence"] += f"; exits: {chosen[strat]} (docs/exit-report.md)"
        write_profile(src, name, prof.get("description", "") + " Exits: see docs/exit-report.md.", prof["strategies"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2 - 1))
    ap.add_argument("--write", action="store_true", help="rewrite config/profiles with the adopted exits")
    ap.add_argument("--from-results", action="store_true",
                    help="rebuild the report from research/reports/exit_results.parquet without backtesting")
    args = ap.parse_args()
    meta = json.loads((REPORTS / "lab_results.meta.json").read_text())
    settings = load_settings([p for p in (PROFILES / "active.yaml", PROFILES / "patient.yaml") if p.exists()])
    results = load_results(settings) if args.from_results else run_all(settings, args.workers, meta.get("data_end"))
    pd.DataFrame([{"strategy": k[0][0], "symbol": k[0][1], "params": k[0][2], "variant": k[1], **stats(df)}
                  for k, df in results.items()]).to_csv(REPORTS / "exit_summary.csv", index=False)
    frames = [df.assign(setting=f"{k[0][0]} {k[0][1]}", params=k[0][2], variant=k[1])
              for k, df in results.items() if len(df)]
    if frames:
        pd.concat(frames, ignore_index=True).to_parquet(REPORTS / "exit_results.parquet")
    chosen, rows = choose(results, settings)
    per_setting = [{"setting": f"{k[0]} {k[1]}", "profiles": "+".join(settings[k]["profiles"]),
                    "adopted": chosen[k[0]], "before_sum_r": stats(results[(k, "none")])["sum_r"],
                    "after_sum_r": stats(results[(k, chosen[k[0]])])["sum_r"],
                    "before_pf": stats(results[(k, "none")])["pf_r"],
                    "after_pf": stats(results[(k, chosen[k[0]])])["pf_r"]} for k in settings]
    write_report(meta, chosen, rows, per_setting)
    _ = merged  # the refine helpers stay the single source of the statistics
    if args.write:
        write_profiles(chosen, settings)
    print(json.dumps(chosen, indent=2))
    print(f"report: {DOCS_MD}")


if __name__ == "__main__":
    main()
