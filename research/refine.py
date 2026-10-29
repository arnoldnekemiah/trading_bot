"""Refine lab (FR-38): do trade management (break-even / trailing) and a bigger-trend filter improve the profiles'
settings? Research only: nothing here changes the bot; the owner applies the result with scripts/set_profile.py.

    .venv/bin/python -u -m research.refine [--workers 12]

1. The strategy/instrument settings of config/profiles/active.yaml and patient.yaml (kept as *_v1.yaml, the
   baseline and the rollback) are backtested with every variant: management MANAGEMENT x trend filter HTF, on the
   lab's data and period (research/reports/lab_results.meta.json), with the same strategy, sizing and exit code
   as the live bot.
2. A variant is adopted only by the rule fixed BEFORE the run (decide()): against the baseline, the summed R and
   the R profit factor improve, at least MIN_SHARE of the settings improve, every calendar year improves, and the
   max drawdown (in R) is at most MAX_DD_WORSE worse. Management first (all settings together, else per
   strategy), then the trend filter on top of the adopted management. The holdout year was looked at by earlier
   lab runs, so year-by-year consistency stands in for a fresh out-of-sample test (the report says so).
3. The portfolio of the active profile (one trade per instrument per day, one open per instrument, at most 4
   open, as live) is compared before/after, and with the currency exposure cap off / 1 / 2.
4. Outputs: docs/refine-report.md + PDF, research/reports/refine_results.parquet, and the profiles rewritten with
   the adopted settings (previous files kept as *_v1.yaml).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from bot.config import PROJECT_ROOT, load_risk_config
from bot.reporting.pdf import PdfReport
from bot.risk import exposure_block
from research.backtest.engine import research_risk_config
from research.profiles import write_profile

REPORTS = PROJECT_ROOT / "research" / "reports"
PROFILES = PROJECT_ROOT / "config" / "profiles"
DOCS_MD = PROJECT_ROOT / "docs" / "refine-report.md"
DOCS_PDF = PROJECT_ROOT / "docs" / "refine-report.pdf"

MANAGEMENT = {
    "none": {},
    "BE 1R": {"management.breakeven_at_r": 1.0},
    "BE 0.75R": {"management.breakeven_at_r": 0.75},
    "trail 1.5 ATR after 1R": {"management.trail_atr_mult": 1.5, "management.trail_after_r": 1.0},
    "trail 2.5 ATR after 1R": {"management.trail_atr_mult": 2.5, "management.trail_after_r": 1.0},
    "BE 1R + trail 2 ATR after 1.5R": {"management.breakeven_at_r": 1.0, "management.trail_atr_mult": 2.0,
                                       "management.trail_after_r": 1.5},
}
HTF = {"none": {}, "H1": {"htf_trend": "h1"}, "H4": {"htf_trend": "h4"}}
MIN_SHARE = 0.6
MAX_DD_WORSE = 0.2
MAX_OPEN_TOTAL = 4  # the owner's limit, applied in the portfolio check


# --------------------------------------------------------------------------- statistics (pure, tested)


def max_dd_r(t: pd.DataFrame) -> float:
    if t.empty:
        return 0.0
    r = t.sort_values("close_time")["r_multiple"].astype(float).cumsum()
    return float((r.cummax() - r).max())


def stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"trades": 0, "sum_r": 0.0, "pf_r": float("nan"), "win_rate": float("nan"), "max_dd_r": 0.0}
    r = t["r_multiple"].astype(float)
    loss = -r[r < 0].sum()
    return {"trades": int(len(r)), "sum_r": round(float(r.sum()), 2),
            "pf_r": round(float(r[r > 0].sum() / loss), 3) if loss > 0 else float("inf"),
            "win_rate": round(float((r > 0).mean()), 3), "max_dd_r": round(max_dd_r(t), 2)}


def by_year(t: pd.DataFrame) -> dict[int, float]:
    if t.empty:
        return {}
    return {int(y): round(float(v), 2) for y, v in
            t.groupby(pd.to_datetime(t["open_time"], utc=True).dt.year)["r_multiple"].sum().items()}


def merged(frames: list[pd.DataFrame]) -> pd.DataFrame:
    frames = [f for f in frames if len(f)]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["open_time", "close_time",
                                                                                    "r_multiple"])


def decide(base: dict, var: dict, keys: list) -> dict:
    """The adoption rule (fixed before the run): {passed, reasons, ...} for one variant against the baseline over
    the settings `keys` ({key: trades} dicts)."""
    b, v = merged([base[k] for k in keys]), merged([var[k] for k in keys])
    sb, sv = stats(b), stats(v)
    improved = [k for k in keys if stats(var[k])["sum_r"] > stats(base[k])["sum_r"]]
    share = len(improved) / len(keys) if keys else 0.0
    yb, yv = by_year(b), by_year(v)
    years = sorted(set(yb) | set(yv))
    worse_years = [y for y in years if yv.get(y, 0.0) <= yb.get(y, 0.0)]
    reasons = []
    if not sv["sum_r"] > sb["sum_r"]:
        reasons.append(f"sum R {sv['sum_r']:+.1f} vs {sb['sum_r']:+.1f}")
    if not sv["pf_r"] > sb["pf_r"]:
        reasons.append(f"PF {sv['pf_r']} vs {sb['pf_r']}")
    if share < MIN_SHARE:
        reasons.append(f"only {share:.0%} of settings improve")
    if worse_years:
        reasons.append("not better in " + ", ".join(map(str, worse_years)))
    if sb["max_dd_r"] > 0 and sv["max_dd_r"] > sb["max_dd_r"] * (1 + MAX_DD_WORSE):
        reasons.append(f"max DD {sv['max_dd_r']}R vs {sb['max_dd_r']}R")
    return {"passed": not reasons, "reasons": reasons, "base": sb, "variant": sv, "share": round(share, 2),
            "delta_r": round(sv["sum_r"] - sb["sum_r"], 2),
            "years": {y: round(yv.get(y, 0.0) - yb.get(y, 0.0), 2) for y in years}}


def pick(results: dict, keys_by_group: dict[str, list], fixed: dict[str, str], dimension: str,
         options: list[str], baseline: str) -> tuple[dict[str, str], list[dict]]:
    """Choose one option of `dimension` per group: the passing option with the largest R gain, else the baseline.
    `results[(key, mgmt, htf)]` are trades; `fixed` gives each group's value of the other dimension. Tries all
    settings together first: when an option passes there, every group takes it."""
    rows, chosen = [], {}

    def other(k) -> str:  # the other dimension's value for a setting (its strategy's, else the common one)
        return fixed.get(k[0], fixed.get("all", "none"))

    def at(k, value: str) -> tuple:
        return (k, value, other(k)) if dimension == "management" else (k, other(k), value)

    def run(group: str, keys: list) -> str:
        best, best_gain = baseline, 0.0
        for opt in options:
            if opt == baseline:
                continue
            d = decide({k: results[at(k, baseline)] for k in keys}, {k: results[at(k, opt)] for k in keys}, keys)
            rows.append({"group": group, dimension: opt, **d})
            if d["passed"] and d["delta_r"] > best_gain:
                best, best_gain = opt, d["delta_r"]
        return best

    overall = run("all", keys_by_group["all"])
    for group, keys in keys_by_group.items():
        if group != "all":
            chosen[group] = overall if overall != baseline else run(group, keys)
    return chosen, rows


def portfolio(trades: pd.DataFrame, cap: int | None, max_total: int = MAX_OPEN_TOTAL) -> pd.DataFrame:
    """The live rules on merged trades: one per instrument per day, one open per instrument, at most `max_total`
    open, and the currency exposure cap (`cap`, None = off). Earlier trades win."""
    kept, open_ = [], []
    day_count: dict[tuple, int] = {}
    for t in trades.sort_values("open_time").itertuples():
        open_ = [o for o in open_ if o.close_time > t.open_time]
        day = (t.symbol, pd.Timestamp(t.open_time).date())
        if day_count.get(day) or any(o.symbol == t.symbol for o in open_) or len(open_) >= max_total:
            continue
        if exposure_block(t.symbol, t.side, [(o.symbol, o.side) for o in open_], cap):
            continue
        kept.append(t)
        open_.append(t)
        day_count[day] = 1
    return pd.DataFrame(kept).drop(columns=["Index"], errors="ignore") if kept else trades.iloc[0:0]


def excursions(t: pd.DataFrame) -> dict:
    """How often losers were in profit first, how far winners ran (the case for break-even / trailing)."""
    if t.empty or "mfe_r" not in t:
        return {}
    r, mfe = t["r_multiple"].astype(float), t["mfe_r"].astype(float)
    losers, winners = t[r < 0], t[r > 0]
    lm = losers["mfe_r"].astype(float) if len(losers) else pd.Series(dtype=float)
    return {"trades": len(t), "losers": len(losers),
            "losers_reached_0.5R": round(float((lm >= 0.5).mean()), 2) if len(lm) else None,
            "losers_reached_1R": round(float((lm >= 1.0).mean()), 2) if len(lm) else None,
            "winners_median_mfe_r": round(float(winners["mfe_r"].median()), 2) if len(winners) else None,
            "all_median_mfe_r": round(float(mfe.median()), 2)}


# --------------------------------------------------------------------------- runs


def load_settings(paths: list[Path]) -> dict[tuple, dict]:
    """{(strategy, symbol, params json): {"strategy", "symbol", "params", "profiles": [...]}} from profile files."""
    out: dict[tuple, dict] = {}
    for path in paths:
        prof = yaml.safe_load(path.read_text())
        for strat, per in (prof.get("strategies") or {}).items():
            for sym, v in per.items():
                key = (strat, sym, json.dumps(v["params"], sort_keys=True))
                out.setdefault(key, {"strategy": strat, "symbol": sym, "params": v["params"], "profiles": []})
                out[key]["profiles"].append(prof["name"])
    return out


def run_all(settings: dict[tuple, dict], workers: int, data_end: str | None) -> dict[tuple, pd.DataFrame]:
    from research.run_research import run_combo

    owner = load_risk_config()
    symbols = sorted({v["symbol"] for v in settings.values()})
    risk = research_risk_config(owner, owner.limits.risk_per_trade_pct or 0.5, symbols)
    tasks, index = [], {}
    for key, s in settings.items():
        for m, mp in MANAGEMENT.items():
            for h, hp in HTF.items():
                params = {**s["params"], **mp, **hp}
                tasks.append((s["strategy"], s["symbol"], params, risk.model_dump(), risk.rollover_utc, data_end))
                index[(s["strategy"], s["symbol"], json.dumps(params, sort_keys=True))] = (key, m, h)
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ.setdefault(var, "1")
    print(f"running {len(tasks)} backtests ({len(settings)} settings x {len(MANAGEMENT)} management x "
          f"{len(HTF)} trend) on {workers} workers...", flush=True)
    out, done = {}, 0
    for sym in symbols:  # one pool per symbol keeps worker memory to one symbol's history
        with ProcessPoolExecutor(workers) as ex:
            for strat, s, pkey, recs in ex.map(run_combo, [t for t in tasks if t[1] == sym], chunksize=2):
                df = pd.DataFrame(recs)
                if len(df):
                    df["open_time"] = pd.to_datetime(df["open_time"], utc=True)
                    df["close_time"] = pd.to_datetime(df["close_time"], utc=True)
                    df["strategy"] = strat
                out[index[(strat, s, pkey)]] = df
                done += 1
                if done % 20 == 0:
                    print(f"  {done}/{len(tasks)}", flush=True)
    return out


def label(key: tuple) -> str:
    return f"{key[0]} {key[1]}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2 - 1))
    ap.add_argument("--no-write", action="store_true", help="report only: leave config/profiles alone")
    args = ap.parse_args()
    meta = json.loads((REPORTS / "lab_results.meta.json").read_text())
    for name in ("active", "patient"):  # the baseline (and the rollback) is the profile before any refine
        v1 = PROFILES / f"{name}_v1.yaml"
        if not v1.exists():
            shutil.copy(PROFILES / f"{name}.yaml", v1)
    settings = load_settings([PROFILES / "active_v1.yaml", PROFILES / "patient_v1.yaml"])
    results = run_all(settings, args.workers, meta.get("data_end"))
    rows = [{"strategy": k[0][0], "symbol": k[0][1], "params": k[0][2], "management": k[1], "htf": k[2],
             **stats(df)} for k, df in results.items()]
    pd.DataFrame(rows).to_csv(REPORTS / "refine_summary.csv", index=False)
    pd.concat([df.assign(setting=label(k[0]), params=k[0][2], management=k[1], htf=k[2])
               for k, df in results.items() if len(df)], ignore_index=True).to_parquet(
        REPORTS / "refine_results.parquet")

    keys = list(settings)
    groups = {"all": keys, **{s: [k for k in keys if k[0] == s] for s in sorted({k[0] for k in keys})}}
    mgmt, mgmt_rows = pick(results, groups, {"all": "none"}, "management", list(MANAGEMENT), "none")
    htf, htf_rows = pick(results, groups, mgmt, "htf", list(HTF), "none")
    final = {k: (mgmt[k[0]], htf[k[0]]) for k in keys}

    active = [k for k in keys if "active" in settings[k]["profiles"]]
    before = merged([results[(k, "none", "none")] for k in active])
    after = merged([results[(k, *final[k])] for k in active])
    port = [{"portfolio": name, "cap": "off" if cap is None else cap, **stats(portfolio(t, cap))}
            for name, t in (("before", before), ("after", after)) for cap in (None, 1, 2)]
    diag = [{"strategy": s, **excursions(merged([results[(k, "none", "none")] for k in groups[s]]))}
            for s in groups if s != "all"]
    per_setting = [{"setting": label(k), "profiles": "+".join(settings[k]["profiles"]),
                    "adopted": f"{final[k][0]} / trend {final[k][1]}",
                    "before_sum_r": stats(results[(k, "none", "none")])["sum_r"],
                    "after_sum_r": stats(results[(k, *final[k])])["sum_r"],
                    "before_pf": stats(results[(k, "none", "none")])["pf_r"],
                    "after_pf": stats(results[(k, *final[k])])["pf_r"],
                    "trades": stats(results[(k, *final[k])])["trades"]} for k in keys]
    decision = {"generated": datetime.now(UTC).isoformat(), "data_start": meta["data_start"],
                "data_end": meta["data_end"], "management": mgmt, "htf": htf}
    (REPORTS / "refine_decision.json").write_text(json.dumps(decision, indent=2))
    write_report(meta, decision, mgmt_rows, htf_rows, diag, per_setting, port)
    if not args.no_write:
        write_profiles(mgmt, htf, settings, results, final)
    print(json.dumps({"management": mgmt, "htf": htf}, indent=2))


def write_profiles(mgmt: dict, htf: dict, settings: dict, results: dict, final: dict) -> None:
    for name in ("active", "patient"):
        prof = yaml.safe_load((PROFILES / f"{name}_v1.yaml").read_text())
        for strat, per in prof["strategies"].items():
            extra = {**MANAGEMENT[mgmt[strat]], **HTF[htf[strat]]}
            for v in per.values():
                key = next(k for k in settings if k[0] == strat and json.loads(k[2]) == v["params"])
                b, a = stats(results[(key, "none", "none")]), stats(results[(key, *final[key])])
                v["params"] = {**v["params"], **extra}
                if extra:
                    v["evidence"] += (f"; refine: {mgmt[strat]}, trend {htf[strat]} (whole history sum R "
                                      f"{b['sum_r']:+.1f} -> {a['sum_r']:+.1f}, PF {b['pf_r']} -> {a['pf_r']})")
        desc = prof.get("description", "")
        write_profile(PROFILES / f"{name}.yaml", name, desc + " Refined: see docs/refine-report.md.",
                      prof["strategies"])


def _fmt_dec(r: dict, dim: str) -> dict:
    return {"group": r["group"], dim: r[dim], "sum R": f"{r['base']['sum_r']:+.1f} -> {r['variant']['sum_r']:+.1f}",
            "PF": f"{r['base']['pf_r']} -> {r['variant']['pf_r']}",
            "max DD R": f"{r['base']['max_dd_r']} -> {r['variant']['max_dd_r']}", "improved": f"{r['share']:.0%}",
            "by year": " ".join(f"{y}:{d:+.1f}" for y, d in r["years"].items()),
            "verdict": "PASS" if r["passed"] else "no: " + "; ".join(r["reasons"])}


def _md_table(rows: list[dict]) -> str:
    if not rows:
        return "(none)\n"
    cols = list(rows[0])
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(str(r.get(c, "")) for c in cols) + " |" for r in rows]
    return "\n".join(out) + "\n"


def write_report(meta, decision, mgmt_rows, htf_rows, diag, per_setting, port) -> None:
    head = (f"Data {meta['data_start'][:10]} -> {meta['data_end'][:10]}, the profiles' settings (active + patient), "
            f"same code as the live bot. Rule fixed before the run: sum R and PF up, >= {MIN_SHARE:.0%} of settings "
            f"better, every year better, max drawdown at most {MAX_DD_WORSE:.0%} worse. The holdout year was seen "
            "by earlier lab runs, so year-by-year consistency stands in for a fresh test; the forward test (paper "
            "and live) is the proof.")
    adopted = [{"strategy": s, "management": decision["management"][s], "trend filter": decision["htf"][s]}
               for s in decision["management"]]
    md = ["# Refine report: trade management and the bigger-trend filter", "",
          f"Generated {decision['generated'][:16]} UTC by `python -m research.refine`. Not financial advice.", "",
          head, "", "## Adopted", "", _md_table(adopted),
          "## How far trades went (baseline): the case for break-even / trailing", "", _md_table(diag),
          "## Trade management (against no management)", "",
          _md_table([_fmt_dec(r, "management") for r in mgmt_rows]),
          "## Bigger-trend filter (on top of the adopted management)", "",
          _md_table([_fmt_dec(r, "htf") for r in htf_rows]),
          "## Per setting", "", _md_table(per_setting),
          "## Active profile as a portfolio (live rules; currency exposure cap off / 1 / 2)", "", _md_table(port)]
    DOCS_MD.write_text("\n".join(md))
    pdf = PdfReport("Refine report", f"Trade management and the bigger-trend filter, {decision['generated'][:10]}")
    pdf.para(head)
    for title, rows in (("Adopted", adopted), ("How far trades went (baseline)", diag),
                        ("Trade management", [_fmt_dec(r, "management") for r in mgmt_rows]),
                        ("Bigger-trend filter", [_fmt_dec(r, "htf") for r in htf_rows]),
                        ("Per setting", per_setting), ("Active profile as a portfolio", port)):
        pdf.heading(title)
        if rows:
            pdf.table(rows)
    DOCS_PDF.write_bytes(pdf.build())
    print(f"report: {DOCS_MD} and {DOCS_PDF}", flush=True)


if __name__ == "__main__":
    np.seterr(all="ignore")
    main()
