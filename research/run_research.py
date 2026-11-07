"""Strategy lab: compare engines per symbol on exported Exness data, walk-forward, holdout -> PDF + configs.

    .venv/bin/python -u -m research.run_research --symbols XAUUSD,GBPUSD \\
        --strategies order_block,supply_demand,session_breakout,quiet_range [--workers 12]
    .venv/bin/python -m research.run_research --from-results research/reports/lab_results.parquet \\
        --write-config --save-db

1. Every parameter combination of every engine (research/grids.py) is backtested once over the whole history
   with the same strategy/sizing/exit code as the live bot (research sizing: owner risk %, no account limits).
   Every backtest is cached in research/reports/lab_results.parquet: --from-results re-runs steps 2-7 from the
   cache in seconds, so --write-config/--save-db can be decided AFTER reading the PDF.
2. Walk-forward on the in-sample period (train 12 m / test 3 m, rolling): each fold picks the combination with the
   best R profit factor on its train slice and records the following test slice. With research sizing a trade
   never depends on earlier trades (one per symbol per day, no account limits), so slicing a full run by date
   equals separate runs.
3. Per symbol, the engine with the best walk-forward OUT-OF-SAMPLE result is chosen (never the holdout).
   Its final parameters are the STABILITY pick (FR-47, research/evidence.py): the setting positive in most
   walk-forward test windows whose grid neighbours agree, not the in-sample best (which is reported beside it).
   Every pair also gets its evidence: the t-stat and bootstrap interval of the out-of-sample average R, how often
   the best of N settings with no edge would look as good (best-of-N p), the result with the spread 1.5x wider,
   with the historical news blackout (research/news_history.py) and by market regime (trend / range, calm / busy).
   The verdict grades a positive result: too few trades, not better than chance, weak evidence, holds up.
4. The last 12 months (holdout) are evaluated once for every engine's final parameters, as validation. The report
   counts how often this holdout has been looked at (research/holdout_looks.json; every analysis counts, cached
   re-runs included): it is validation, not out-of-sample, after the first look.
5. Max spread per symbol is suggested from the chosen engine's real trading window (p95 spread x 1.5).
6. Portfolio holdout with the OWNER's risk settings (missing spread caps filled with the suggestions; research
   risk only when the owner's limits themselves are unset, and the report says so), Monte Carlo, spread stress,
   NFP-day split, PRD criteria; the chosen engines' walk-forward trades merged under the LIVE rules (daily count,
   open-trade caps, currency cap). Slippage comes from the live bot's measured fills when
   research/data/live_execution.csv (scripts/export_execution.py) has enough trades.
7. Outputs: reports/research/research_<ts>.pdf (also docs/research-report.pdf), docs/research-report.md,
   research/reports/*.csv. --write-config enables ONLY the symbols that pass (every other engine gets
   symbols: []), writes their per-symbol overrides and max spreads into config/ (limits are never written: they
   are the owner's); --save-db saves them as new DB versions (the ACTIVE DB risk version is patched, so dashboard
   edits survive), the portfolio run plus one FR-23 baseline per live engine, and tells the bot to reload.

A separate run (one new engine, e.g. scalping on Gold, FR-43) takes --tag: its CSVs, report and holdout-look count
carry the tag, the main lab's files stay as they are, and config/lab/<tag>.json holds the verdict for the
dashboard. --trades-per-day sets the trades per pair per day as a research assumption (a scalper trades more than
once a day; the counts reset every UTC day, so the walk-forward slices still equal separate runs):

    .venv/bin/python -u -m research.run_research --symbols XAUUSD --strategies scalp_reversion --tag scalp \\
        --trades-per-day 6 --data-end 2026-10-16T20:58:00+00:00 \\
        --results-out research/reports/lab_results_scalp.parquet
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from bot.analytics.metrics import summarize
from bot.config import (
    PROJECT_ROOT,
    RiskConfig,
    StrategyConfig,
    deep_merge,
    load_risk_config,
    load_strategy_config,
    parse_hhmm,
    uses_trade_exit,
)
from bot.news import StaticCalendar
from bot.news import load_csv as load_news_csv
from bot.reporting.pdf import PdfReport, add_performance, line_figure
from bot.strategies import STRATEGIES
from bot.strategies.structure import clock_minutes, in_window
from bot.strategy_admin import lab_verdict as verdict_of
from bot.synthetic import resample
from research import evidence
from research.backtest.costs import CostModel
from research.backtest.engine import TRADE_COLUMNS, Backtester, SymbolData, research_risk_config
from research.data_io import REPORTS_DIR, load_bars, load_spec
from research.grids import TIMEFRAMES, combos
from research.montecarlo import monte_carlo
from research.stress import news_day_split
from research.windows import rank_windows

HOLDOUT_MONTHS = 12
TRAIN_MONTHS, TEST_MONTHS = 12, 3
MIN_TRADES_TRAIN, MIN_TRADES_FULL, MIN_TRADES_OOS = 20, 40, 25
WARMUP_DAYS = 30
# Exness Standard: no commission. Adverse slippage on market fills, in points.
# about 0.15 x the median M1 spread of the 2023-2026 export, as for BTCUSD (300 / 2040) and XAUUSD (30 / 200)
SLIPPAGE_POINTS = {"XAUUSD": 30, "GBPUSD": 3, "EURUSD": 2, "USDJPY": 3, "BTCUSD": 300, "ETHUSD": 27,
                   "LTCUSD": 15, "XRPUSD": 40}
PDF_DIR = PROJECT_ROOT / "reports" / "research"
RESULTS_CACHE = REPORTS_DIR / "lab_results.parquet"
HOLDOUT_LOOKS = PROJECT_ROOT / "research" / "holdout_looks.json"
LAB_RESULTS_DIR = PROJECT_ROOT / "config" / "lab"  # each run's verdicts for the dashboard (FR-43, FR-45)
NEWS_HISTORY = PROJECT_ROOT / "research" / "data" / "news" / "history.csv"  # research/news_history.py (FR-47)
LIVE_EXECUTION = PROJECT_ROOT / "research" / "data" / "live_execution.csv"  # scripts/export_execution.py (FR-46)
LIVE_SLIPPAGE: dict[str, dict] = {}  # per symbol, the broker's measured slippage; costs_for() prefers it (FR-47)
SPREAD_STRESS_X = 1.5  # the verdict's spread stress: every trade's R with the spread this much wider


def lab_result_name(tag: str | None) -> str:
    """config/lab/<tag>.json for a tagged run, main.json for the main lab."""
    return f"{tag or 'main'}.json"
STARTING_EQUITY = 10_000.0

_DATA: dict = {}


# --------------------------------------------------------------------------- helpers


def nested(params: dict) -> dict:
    out: dict = {}
    for dotted, v in params.items():
        cur = out
        *path, leaf = dotted.split(".")
        for k in path:
            cur = cur.setdefault(k, {})
        cur[leaf] = v
    return out


def costs_for(symbol: str, rollover_utc: str, **kw) -> CostModel:
    """Exness Standard costs for `symbol`: the live bot's measured slippage (LIVE_SLIPPAGE, FR-47) when it has
    enough trades, else the lab's assumption; take-profit slippage only when measured."""
    live = LIVE_SLIPPAGE.get(symbol) or {}
    slip = live["entry"] if live.get("entry") is not None else SLIPPAGE_POINTS.get(symbol, 2)
    return CostModel(commission_per_lot_side=0.0, slippage_points=slip, tp_slippage_points=live.get("tp_exit") or 0.0,
                     rollover_utc=rollover_utc, **kw)


def slippage_note() -> str:
    if not LIVE_SLIPPAGE:
        return (f"slippage {SLIPPAGE_POINTS} points (lab assumption; run scripts/export_execution.py after live "
                "trades to replace it with the broker's measured fills)")
    measured = ", ".join(f"{s}: {v['entry']} in / {v['tp_exit'] or 0} out ({v['trades']} trades)"
                         for s, v in sorted(LIVE_SLIPPAGE.items()))
    return f"slippage from the live bot's fills (points): {measured}; other symbols {SLIPPAGE_POINTS}"


def pf_r(t: pd.DataFrame) -> float:
    if t.empty:
        return float("nan")
    r = t["r_multiple"].astype(float)
    gl = -r[r < 0].sum()
    return float(r[r > 0].sum() / gl) if gl > 0 else float("inf")


def r_stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"trades": 0}
    r = t["r_multiple"].astype(float)
    return {"trades": int(len(r)), "win_rate": round(float((r > 0).mean()), 3), "pf_r": round(pf_r(t), 3),
            "avg_r": round(float(r.mean()), 3), "sum_r": round(float(r.sum()), 2)}


def nfp_days(start: date, end: date) -> list[date]:
    """US Non-Farm Payrolls: first Friday of each month (approximation)."""
    out, d = [], date(start.year, start.month, 1)
    while d <= end:
        out.append(d + timedelta(days=(4 - d.weekday()) % 7))
        d = date(d.year + (d.month // 12), d.month % 12 + 1, 1)
    return out


def sl(df: pd.DataFrame, a, b) -> pd.DataFrame:
    if df.empty:
        return df
    return df[(df["open_time"] >= pd.Timestamp(a)) & (df["open_time"] < pd.Timestamp(b))]


def final_config(strategy: str, symbol: str, params: dict, rollover_utc: str, config_dir: Path | None = None,
                 timeframe: str | None = None) -> StrategyConfig:
    """The one place that turns a grid point into a config: the YAML defaults + the dotted params; zone engines
    get the risk config's rollover in exit.rollover_utc so the config states what was tested."""
    defaults = deep_merge(load_strategy_config(strategy, config_dir).defaults, nested(params))
    if uses_trade_exit(strategy):
        defaults.setdefault("exit", {})["rollover_utc"] = rollover_utc
    return StrategyConfig(name=strategy, version=0, magic=1, timeframe=timeframe or TIMEFRAMES[strategy],
                          symbols=[symbol], defaults=defaults)


def trading_window(strategy: str, params) -> tuple[str, str, str | None]:
    """(start, end, tz) clock window in which the engine enters, from its validated merged parameters."""
    if strategy == "quiet_range":
        h, m = parse_hhmm(params.window_start_utc)
        end = (h * 60 + m + params.window_minutes) % 1440
        return params.window_start_utc, f"{end // 60:02d}:{end % 60:02d}", None
    if strategy in ("session_breakout", "scalp_breakout"):
        return params.range_end_utc, params.entry_end_utc, getattr(params, "tz", None)
    session = getattr(params, "session", None)
    if session is None:  # an engine that trades every bar the market produces (trend_pullback): the whole day
        return "00:00", "23:59", None
    return session.start_utc, session.end_utc, getattr(session, "tz", None)


def spread_cap(m1: pd.DataFrame, start: str, end: str, tz: str | None = None) -> float | None:
    """Max spread guard: p95 of the M1 spread (points) inside the clock window, x 1.5, rounded up; None when
    the window has no bars. Windows may cross midnight and may be on a local clock (tz)."""
    if m1.empty:
        return None
    minutes = clock_minutes(m1.index, tz)
    inside = np.ones(len(m1), dtype=bool) if start == end else np.asarray(in_window(minutes, start, end))
    spreads = m1["spread"].to_numpy(dtype=float)[inside]
    spreads = spreads[~np.isnan(spreads)]
    if not len(spreads):
        return None
    return float(np.ceil(np.quantile(spreads, 0.95) * 1.5))


def spread_note(value: float | None, written: bool) -> str:
    if value is None:
        return "max spread: no spread data in the trading window, nothing suggested"
    return (f"max spread guard {value:g} points (p95 spread in the trading hours x 1.5): "
            + ("written to config/risk.yaml" if written else "suggested; not written (run with --write-config)"))


def portfolio_risk(owner: RiskConfig, research: RiskConfig, symbols: list[str],
                   suggested: dict[str, float]) -> tuple[RiskConfig, list[str]]:
    """Risk config for the holdout portfolio: the owner's limits, with the lab's spread suggestion filled in
    only where the owner set none. Research risk (no limits) only when the owner's limits themselves are unset,
    and then the notes say so instead of the report claiming owner risk."""
    unset = [f"limits.{k}" for k, v in owner.limits.model_dump().items() if v is None]
    if unset:
        return research, [f"owner limits not set ({', '.join(unset)}): the holdout portfolio uses RESEARCH risk "
                          f"(no account limits, no spread cap)"]
    data = owner.model_dump()
    notes = []
    for s in symbols:
        if owner.symbol(s).max_spread_points is not None:
            continue
        if suggested.get(s) is None:
            notes.append(f"{s}: owner max spread not set and nothing to suggest (its entries are blocked)")
            continue
        data["symbols"][s] = {"max_spread_points": suggested[s]}
        notes.append(f"{s}: owner max spread not set; lab suggestion {suggested[s]:g} pts used for the holdout")
    return RiskConfig.model_validate(data), notes


def save_results(results: dict[tuple[str, str], dict[str, pd.DataFrame]], path: Path,
                 meta: dict | None = None) -> Path:
    """Every backtest's trades in one long frame (empty runs keep a marker row so their keys survive), plus a
    <name>.meta.json sidecar (e.g. quick: true, so a re-analysis of a plumbing run stays harmless)."""
    parts = []
    for (strat, sym), runs in results.items():
        for key, df in runs.items():
            if len(df):
                parts.append(df.assign(strategy=strat, symbol=sym, params=key))
            else:
                parts.append(pd.DataFrame([{"strategy": strat, "symbol": sym, "params": key}]))
    long = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=["strategy", "symbol", "params"])
    path.parent.mkdir(parents=True, exist_ok=True)
    long.to_parquet(path)
    path.with_suffix(".meta.json").write_text(json.dumps(meta or {}, indent=2, sort_keys=True) + "\n")
    return path


def load_meta(path: Path) -> dict:
    side = path.with_suffix(".meta.json")
    return json.loads(side.read_text()) if side.exists() else {}


def load_results(path: Path) -> dict[tuple[str, str], dict[str, pd.DataFrame]]:
    long = pd.read_parquet(path)
    out: dict[tuple[str, str], dict[str, pd.DataFrame]] = {}
    for (strat, sym, key), g in long.groupby(["strategy", "symbol", "params"], sort=False):
        g = g.drop(columns=["strategy", "params"]).reset_index(drop=True)
        if "open_time" not in g or g["open_time"].isna().all():
            g = pd.DataFrame(columns=TRADE_COLUMNS)
        else:
            g = g[TRADE_COLUMNS].copy()
            g["open_time"] = pd.to_datetime(g["open_time"], utc=True)
            g["close_time"] = pd.to_datetime(g["close_time"], utc=True)
        out.setdefault((str(strat), str(sym)), {})[str(key)] = g
    return out


def _look_window(key: str) -> tuple[str, str | None]:
    """A holdout_looks.json key ("2025-10-19", "2025-10:scalp", ...) -> (holdout month, tag)."""
    date_part, _, tag = key.partition(":")
    return date_part[:7], tag or None


def bump_holdout_looks(path: Path, holdout_start: datetime, counted: bool,
                       tag: str | None = None) -> tuple[int, dict[str, int]]:
    """How often the holdout window starting in `holdout_start`'s month has been evaluated. Every analysis of it
    counts (FR-47): a fresh grid run and a --from-results re-analysis alike (only --quick plumbing checks and
    --grid-only runs do not, `counted` False), and a data end moved by a few days is the same window. A tagged
    run (--tag, e.g. one new strategy) counts its own looks under "<month>:<tag>". Older date-keyed entries of
    the same month are counted in. Returns (looks at this window, looks at other windows)."""
    data = json.loads(path.read_text()) if path.exists() else {}
    month = holdout_start.strftime("%Y-%m")
    key = month + (f":{tag}" if tag else "")
    if counted:
        data[key] = int(data.get(key, 0)) + 1
        path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    looks, others = 0, {}
    for k, v in data.items():
        m, t = _look_window(k)
        if (m, t) == (month, tag):
            looks += int(v)
        else:
            label = m + (f":{t}" if t else "")
            others[label] = others.get(label, 0) + int(v)
    return looks, others


def tag_name(v: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,30}", v):
        raise argparse.ArgumentTypeError("a short lower-case name: letters, digits, - and _")
    return v


EVIDENCE_KEYS = ("oos_t_stat", "oos_avg_r_p05", "oos_avg_r_p95", "oos_pf_r_p05", "oos_pf_r_p95",
                 "oos_stressed_sum_r", "pick", "pick_t_stat", "pick_p_best_of_n", "pick_oos", "stability",
                 "insample_best_params", "insample_best_holdout", "oos_by_regime", "oos_news")


def lab_verdict(r: dict) -> str:
    """The verdict of one (strategy, symbol): walk-forward / holdout, graded by the evidence when the row has it
    (bot.strategy_admin.lab_verdict, FR-45 / FR-47)."""
    return verdict_of(r["wf_oos"].get("sum_r", 0), r["holdout"].get("sum_r", 0),
                      oos_trades=r["wf_oos"].get("trades"), t_stat=r.get("oos_t_stat"),
                      p_best_of_n=r.get("pick_p_best_of_n"), stressed_sum_r=r.get("oos_stressed_sum_r"))


def write_lab_result(path: Path, rows: list[dict], criteria: dict[str, bool], verdict: bool, data_end: datetime,
                     holdout_start: datetime, report: str) -> Path:
    """A run's result for the dashboard (config/lab/<tag>.json, main.json for the main lab; read through the API's
    config mount, FR-45): per
    (strategy, symbol) the verdict, walk-forward and holdout R stats, trades per week, the chosen parameters and
    (FR-47) the evidence behind the verdict, plus the holdout portfolio's PRD criteria."""
    weeks = max((data_end - holdout_start).days / 7, 1)
    results = [{"strategy": r["strategy"], "symbol": r["symbol"], "verdict": lab_verdict(r),
                **{f"oos_{k}": v for k, v in r["wf_oos"].items()},
                **{f"holdout_{k}": v for k, v in r["holdout"].items()},
                "trades_per_week": round(r["holdout"].get("trades", 0) / weeks, 1),
                "params": json.loads(r["params"]),
                **{k: r[k] for k in EVIDENCE_KEYS if k in r}} for r in rows]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"generated": datetime.now(UTC).isoformat(timespec="seconds"),
                                "data_end": data_end.isoformat(), "holdout_start": holdout_start.isoformat(),
                                "report": report, "meets_criteria": verdict,
                                "criteria": {k: bool(v) for k, v in criteria.items()}, "results": results},
                               indent=2) + "\n")
    return path


def holdout_note(holdout_start: datetime, looks: int, others: dict[str, int]) -> str:
    note = (f"Holdout from {holdout_start:%Y-%m-%d} evaluated {looks} time(s) (every analysis counts, cached "
            f"re-runs included): after the first look it is validation, not out-of-sample; the walk-forward table "
            f"is the estimate, the forward test the proof.")
    if others:
        note += " Other holdout windows: " + ", ".join(f"{k} x{v}" for k, v in sorted(others.items())) + "."
    return note


# --------------------------------------------------------------------------- worker


def cut(df: pd.DataFrame, end: str | None) -> pd.DataFrame:
    """Bars up to `end` (ISO time, inclusive); all of them when None."""
    return df if end is None else df[df.index <= pd.Timestamp(end)]


def _load(symbol: str, tf: str, end: str | None = None) -> tuple[SymbolData, object]:
    key = (symbol, tf, end)
    if key not in _DATA:
        m1 = cut(load_bars(symbol, "M1"), end)
        bars = cut(load_bars(symbol, "M5"), end) if tf == "M5" else resample(m1, 900 if tf == "M15" else 3600)
        _DATA[key] = (SymbolData(bars, m1), load_spec(symbol))
    return _DATA[key]


def run_combo(task: tuple) -> tuple[str, str, str, list[dict]]:
    strategy, symbol, params, risk_data, rollover, *rest = task
    tf = TIMEFRAMES[strategy]
    data, spec = _load(symbol, tf, rest[0] if rest else None)
    cfg = final_config(strategy, symbol, params, rollover, timeframe=tf)
    bt = Backtester(STRATEGIES[strategy], cfg, RiskConfig.model_validate(risk_data), {symbol: spec},
                    costs_for(symbol, rollover), STARTING_EQUITY)
    res = bt.run({symbol: data}, start=(data.bars.index[0] + pd.Timedelta(days=WARMUP_DAYS)).to_pydatetime())
    return strategy, symbol, json.dumps(params, sort_keys=True), res.trades.to_dict("records")


# --------------------------------------------------------------------------- main


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default="XAUUSD,GBPUSD")
    ap.add_argument("--strategies", default="order_block,supply_demand,session_breakout,quiet_range")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2 - 1))
    ap.add_argument("--write-config", action="store_true")
    ap.add_argument("--save-db", action="store_true")
    ap.add_argument("--quick", action="store_true",
                    help="2 combinations per engine: a plumbing check (not counted as a holdout look; the PDF is "
                         "written as research_quick_<ts>.pdf and docs/ is left alone)")
    ap.add_argument("--from-results", metavar="PARQUET", help="skip the grid: analyse this cached lab_results")
    ap.add_argument("--results-out", default=str(RESULTS_CACHE), help="where a fresh grid run caches its trades")
    ap.add_argument("--data-end", metavar="ISO",
                    help="use data up to this time only (default: all; with --from-results: the cache's data_end), "
                         "so a new engine can be tested on exactly the period of an earlier lab run")
    ap.add_argument("--grid-only", action="store_true",
                    help="run and cache the backtests, then stop: no analysis, no holdout look, no reports")
    ap.add_argument("--tag", metavar="NAME", type=tag_name,
                    help="a separate run (e.g. one new strategy): outputs named *_<tag>, docs/research-report-<tag>.*"
                         " and config/lab/<tag>.json; the main lab's files are left alone")
    ap.add_argument("--trades-per-day", type=int, metavar="N",
                    help="research assumption: trades per pair per day (rule and scalp counts; default: risk.yaml)")
    ap.add_argument("--also-results", metavar="PARQUET", action="append", default=[],
                    help="with --from-results: merge more cached backtests (e.g. a new engine's grid-only run)")
    args = ap.parse_args()
    owner_risk = load_risk_config()
    risk_pct = owner_risk.limits.risk_per_trade_pct or 0.5
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M")
    LIVE_SLIPPAGE.update(evidence.live_slippage(LIVE_EXECUTION))
    print(slippage_note(), flush=True)

    results: dict[tuple[str, str], dict[str, pd.DataFrame]] = {}
    if args.from_results:
        results = load_results(Path(args.from_results))
        meta_in = load_meta(Path(args.from_results))
        if meta_in.get("quick"):
            args.quick = True  # a plumbing cache: no holdout look, no docs/ overwrite
        for extra_path in args.also_results:
            extra_meta = load_meta(Path(extra_path))
            if extra_meta.get("data_end") and meta_in.get("data_end"):
                gap = abs(pd.Timestamp(extra_meta["data_end"]) - pd.Timestamp(meta_in["data_end"]))
                if gap > pd.Timedelta(hours=1):  # minutes apart = the last bar of a re-export; days = another period
                    raise SystemExit(f"{extra_path} covers data to {extra_meta['data_end']}, {args.from_results} to "
                                     f"{meta_in['data_end']}: re-run it with --data-end {meta_in['data_end']}")
                if gap:
                    print(f"note: {extra_path} ends {gap} from {args.from_results} (last bar of the export)")
            results.update(load_results(Path(extra_path)))
        args.data_end = args.data_end or meta_in.get("data_end")
        symbols = sorted({sym for _, sym in results})
        strategies = sorted({strat for strat, _ in results})
        n_tasks = sum(len(r) for r in results.values())
        print(f"loaded {n_tasks} cached backtests ({', '.join(strategies)} on {', '.join(symbols)}) from "
              f"{args.from_results}", flush=True)
    else:
        symbols = [s.strip() for s in args.symbols.split(",")]
        strategies = [s.strip() for s in args.strategies.split(",")]
    research_risk = research_risk_config(owner_risk, risk_pct, symbols, args.trades_per_day)
    suffix = f"_{args.tag}" if args.tag else ""

    m1 = {s: cut(load_bars(s, "M1"), args.data_end) for s in symbols}
    specs = {s: load_spec(s) for s in symbols}
    data_end = min(df.index[-1] for df in m1.values()).to_pydatetime()
    data_start = max(df.index[0] for df in m1.values()).to_pydatetime()
    holdout_start = (pd.Timestamp(data_end) - pd.DateOffset(months=HOLDOUT_MONTHS)).to_pydatetime()
    is_start = data_start + timedelta(days=WARMUP_DAYS)
    print(f"data {data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d}; holdout from {holdout_start:%Y-%m-%d}", flush=True)

    if not args.from_results:
        # 1. tasks
        tasks = []
        for s in symbols:
            extra = None
            if "quiet_range" in strategies:
                ranked = rank_windows(m1[s][m1[s].index < holdout_start], specs[s].point, 60)
                ranked.to_csv(REPORTS_DIR / f"windows_{s}.csv", index=False)
                extra = [[{"window_start_utc": w} for w in ranked["window_start_utc"].head(2)]]
            for strat in strategies:
                grid = combos(strat, extra if strat == "quiet_range" else None)
                for params in grid[:2] if args.quick else grid:
                    tasks.append((strat, s, params, research_risk.model_dump(), research_risk.rollover_utc,
                                  args.data_end))
        n_tasks = len(tasks)
        print(f"running {n_tasks} backtests on {args.workers} workers...", flush=True)
        for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
            os.environ.setdefault(var, "1")
        done = 0
        meta = {"quick": bool(args.quick), "symbols": symbols, "strategies": strategies,
                "data_start": data_start.isoformat(), "data_end": data_end.isoformat(),
                "holdout_start": holdout_start.isoformat(), "generated": datetime.now(UTC).isoformat()}
        for s in symbols:  # one pool per symbol keeps worker memory to one symbol's history
            with ProcessPoolExecutor(args.workers) as ex:
                for strat, sym, key, recs in ex.map(run_combo, [t for t in tasks if t[1] == s], chunksize=4):
                    df = pd.DataFrame(recs, columns=TRADE_COLUMNS if not recs else None)
                    if len(df):
                        df["open_time"] = pd.to_datetime(df["open_time"], utc=True)
                        df["close_time"] = pd.to_datetime(df["close_time"], utc=True)
                    results.setdefault((strat, sym), {})[key] = df
                    done += 1
                    if done % 50 == 0:
                        print(f"  {done}/{n_tasks}", flush=True)
            # cache after every symbol: an interrupted run keeps the finished symbols (--from-results)
            print(f"  {s} done ({done}/{n_tasks}); cached in {save_results(results, Path(args.results_out), meta)}",
                  flush=True)
        if args.grid_only:
            print(f"grid only: {n_tasks} backtests cached in {args.results_out}; analyse with --from-results "
                  f"<cache> --also-results {args.results_out}", flush=True)
            return
    looks, other_looks = bump_holdout_looks(HOLDOUT_LOOKS, holdout_start, counted=not args.quick, tag=args.tag)

    # 2-4. walk-forward, final params (the stability pick), evidence and holdout per (strategy, symbol)
    windows = evidence.fold_windows(is_start, holdout_start, TRAIN_MONTHS, TEST_MONTHS)
    news_cal = StaticCalendar(load_news_csv(NEWS_HISTORY)) if NEWS_HISTORY.exists() else None
    news_guard = owner_risk.news
    tags = {s: evidence.regime_tags(resample(m1[s], 900)) for s in symbols}
    end_incl = data_end + timedelta(days=1)
    rows, folds, oos_curves, oos_frames, chosen_params = [], [], {}, {}, {}
    for (strat, s), runs in results.items():
        oos = []
        for tr_end, te_end in windows:
            fold_start = tr_end - pd.DateOffset(months=TRAIN_MONTHS)
            score, key = max((pf_r(t) if len(t) >= MIN_TRADES_TRAIN else -1.0, k)
                             for k, df in runs.items() for t in [sl(df, fold_start, tr_end)])
            test = sl(runs[key], tr_end, te_end)
            oos.append(test)
            folds.append({"strategy": strat, "symbol": s, "test": f"{tr_end:%Y-%m}..{te_end:%Y-%m}",
                          "train_pf_r": round(score, 2), **{f"oos_{k}": v for k, v in r_stats(test).items()},
                          "params": key})
        oos_df = pd.concat(oos) if oos else pd.DataFrame()
        insample = {k: sl(df, is_start, holdout_start) for k, df in runs.items()}
        is_best = max(insample, key=lambda k: (pf_r(insample[k]) if len(insample[k]) >= MIN_TRADES_FULL else -1.0,
                                               float(insample[k]["r_multiple"].mean()) if len(insample[k]) else -9))
        # FR-47: deploy the setting that held up across the test windows, not the in-sample best
        fstats = evidence.fold_stats(runs, windows)
        stable, stability = evidence.stability_pick(fstats, MIN_TRADES_OOS)
        final = stable or is_best
        chosen_params[(strat, s)] = json.loads(final)
        hold = sl(runs[final], holdout_start, end_incl)
        by_year = ({str(y): r_stats(g) for y, g in oos_df.groupby(oos_df["open_time"].dt.year)}
                   if len(oos_df) else {})
        point = specs[s].point
        r = oos_df["r_multiple"].astype(float) if len(oos_df) else pd.Series(dtype=float)
        pick_oos = pd.concat([sl(runs[final], a, b) for a, b in windows]) if windows else pd.DataFrame()
        pick_r = pick_oos["r_multiple"].astype(float) if len(pick_oos) else pd.Series(dtype=float)
        ev = {"oos_t_stat": evidence.t_stat(r), **{f"oos_{k}": v for k, v in evidence.bootstrap_ci(r).items()},
              "oos_stressed_sum_r": (round(float(evidence.spread_stressed_r(oos_df, point, SPREAD_STRESS_X).sum()), 2)
                                     if len(oos_df) else None),
              "pick": stability.get("pick"), "stability": stability, "pick_oos": r_stats(pick_oos),
              "pick_t_stat": evidence.t_stat(pick_r),
              "pick_p_best_of_n": (evidence.best_of_n_p(evidence.oos_r(runs, windows), float(pick_r.sum()))
                                   if len(pick_r) else None),
              "insample_best_params": is_best,
              "insample_best_holdout": r_stats(sl(runs[is_best], holdout_start, end_incl)),
              "oos_by_regime": (evidence.regime_table(evidence.tag_regimes(oos_df, tags[s], pd.Timedelta(minutes=15)))
                                if len(oos_df) else {}),
              "oos_news": (r_stats(evidence.apply_news_filter(oos_df, news_cal, news_guard.minutes_before,
                                                               news_guard.minutes_after, news_guard.impact))
                           if news_cal is not None and len(oos_df) else None)}
        rows.append({"strategy": strat, "symbol": s, "combos": len(runs), "params": final,
                     "in_sample": r_stats(insample[final]), "wf_oos": r_stats(oos_df), "holdout": r_stats(hold),
                     "oos_by_year": by_year, **ev})
        if len(oos_df):
            o = oos_df.sort_values("close_time")
            oos_curves[(strat, s)] = pd.Series(o["r_multiple"].astype(float).cumsum().to_numpy(),
                                               index=o["close_time"])
            oos_frames[(strat, s)] = oos_df.assign(strategy=strat)
    pd.DataFrame(folds).to_csv(REPORTS_DIR / f"walkforward_folds{suffix}.csv", index=False)

    def oos_score(r: dict) -> tuple:
        w = r["wf_oos"]
        ok = w.get("trades", 0) >= MIN_TRADES_OOS
        return (ok and w.get("sum_r", 0) > 0, w.get("pf_r", 0) if ok else -1, w.get("sum_r", -1e9))

    chosen = {}
    for s in symbols:
        cands = [r for r in rows if r["symbol"] == s]
        best = max(cands, key=oos_score)
        chosen[s] = best
    passing = [s for s, r in chosen.items() if oos_score(r)[0] and r["holdout"].get("sum_r", 0) > 0]

    # 5. max spread guards from each chosen engine's real trading window: p95 spread x 1.5 (before the holdout)
    max_spread: dict[str, float | None] = {}
    for s in symbols:
        strat = chosen[s]["strategy"]
        params = final_config(strat, s, chosen_params[(strat, s)], owner_risk.rollover_utc).params_for(s)
        start, end, tz = trading_window(strat, params)
        max_spread[s] = spread_cap(m1[s][m1[s].index < holdout_start], start, end, tz)

    # 6. portfolio holdout with the owner's settings (per-engine runs merged by time); nothing that failed trades
    live_risk, risk_notes = portfolio_risk(owner_risk, research_risk, symbols,
                                           {s: v for s, v in max_spread.items() if v is not None})
    if args.trades_per_day is not None:
        live_risk = RiskConfig.model_validate({**live_risk.model_dump(),
                                               "max_trades_per_symbol_per_day": args.trades_per_day,
                                               "scalp_trades_per_symbol_per_day": args.trades_per_day})
        risk_notes = [*risk_notes, f"{args.trades_per_day} trades per pair per day (research assumption, "
                                   "--trades-per-day)"]
    trade_syms = passing

    def run_final(s: str, start, end, **cost_kw) -> pd.DataFrame:
        strat = chosen[s]["strategy"]
        data, spec = _load(s, TIMEFRAMES[strat])
        cfg = final_config(strat, s, chosen_params[(strat, s)], live_risk.rollover_utc)
        bt = Backtester(STRATEGIES[strat], cfg, live_risk, {s: spec},
                        costs_for(s, live_risk.rollover_utc, **cost_kw), STARTING_EQUITY)
        return bt.run({s: data}, start, end).trades.assign(strategy=strat)

    def portfolio(start, end, **cost_kw) -> pd.DataFrame:
        frames = [run_final(s, start, end, **cost_kw) for s in trade_syms]
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=[*TRADE_COLUMNS, "strategy"])

    hold_trades = portfolio(holdout_start, end_incl)
    hold_m = summarize(hold_trades, STARTING_EQUITY)
    net = (hold_trades["profit"] + hold_trades["commission"] + hold_trades["swap"]).to_numpy() \
        if len(hold_trades) else np.array([])
    mc = monte_carlo(net, STARTING_EQUITY) if len(net) else {"trades": 0}
    stress = []
    for label, kw in (("spread x1.5", {"spread_multiplier": 1.5}), ("spread x2", {"spread_multiplier": 2.0})):
        m = summarize(portfolio(holdout_start, end_incl, **kw), STARTING_EQUITY)
        stress.append({"scenario": label, **{k: m.get(k) for k in ("trades", "net_profit", "profit_factor",
                                                                    "max_drawdown_pct")}})
    news = news_day_split(hold_trades, nfp_days(holdout_start.date(), data_end.date()), STARTING_EQUITY)
    # FR-47: the chosen engines' walk-forward trades merged, then under the live rules (daily count scope, open
    # caps, currency cap) and with the historical news blackout
    merged = [oos_frames[(chosen[s]["strategy"], s)] for s in trade_syms if (chosen[s]["strategy"], s) in oos_frames]
    oos_all = pd.concat(merged, ignore_index=True) if merged else pd.DataFrame()
    live_sim: dict[str, dict] = {}
    if len(oos_all):
        lim = live_risk.limits
        kept = evidence.live_rules(oos_all, lim.max_open_trades_total or 4, lim.max_open_trades_per_symbol or 1,
                                   live_risk.max_same_currency_direction, live_risk.trades_per_day_scope)
        live_sim = {"merged": r_stats(oos_all), f"live rules ({live_risk.trades_per_day_scope})": r_stats(kept)}
        if news_cal is not None:
            live_sim["live rules + news blackout"] = r_stats(evidence.apply_news_filter(
                kept, news_cal, news_guard.minutes_before, news_guard.minutes_after, news_guard.impact))
    oos_years: dict[str, float] = {}
    for s in trade_syms:
        for y, st in chosen[s]["oos_by_year"].items():
            oos_years[y] = oos_years.get(y, 0) + st.get("sum_r", 0)
    criteria = {
        "profit factor >= 1.3 (holdout, after costs)": (hold_m.get("profit_factor") or 0) >= 1.3,
        "max drawdown <= 15% (holdout)": (hold_m.get("max_drawdown_pct") or 100) <= 15,
        "Monte Carlo 95th pct drawdown <= 15%": (mc.get("max_dd_pct_p95") or 100) <= 15,
        "every out-of-sample year profitable": bool(oos_years) and all(v > 0 for v in oos_years.values())
                                                and (hold_m.get("net_profit") or 0) > 0,
    }
    verdict = all(criteria.values())

    # 7. outputs
    summary = pd.DataFrame([{"strategy": r["strategy"], "symbol": r["symbol"], "combos": r["combos"],
                             **{f"oos_{k}": v for k, v in r["wf_oos"].items()},
                             **{f"holdout_{k}": v for k, v in r["holdout"].items()},
                             "chosen": chosen[r["symbol"]] is r, "params": r["params"],
                             "verdict": lab_verdict(r), "oos_t_stat": r.get("oos_t_stat"),
                             "oos_stressed_sum_r": r.get("oos_stressed_sum_r"), "pick": r.get("pick"),
                             "pick_t_stat": r.get("pick_t_stat"), "pick_p_best_of_n": r.get("pick_p_best_of_n"),
                             "folds_positive": (r.get("stability") or {}).get("folds_positive"),
                             "plateau_share": (r.get("stability") or {}).get("plateau_share"),
                             "insample_best_params": r.get("insample_best_params"),
                             "oos_news_sum_r": (r.get("oos_news") or {}).get("sum_r")} for r in rows])
    summary.to_csv(REPORTS_DIR / f"lab_summary{suffix}.csv", index=False)
    hold_trades.to_csv(REPORTS_DIR / f"holdout_trades{suffix}.csv", index=False)
    written = {s: bool(args.write_config and s in trade_syms) for s in symbols}
    looks_text = holdout_note(holdout_start, looks, other_looks)
    news_note = (f"News blackout in the walk-forward figures: {NEWS_HISTORY.name} ({len(news_cal.events)} scheduled "
                 "high-impact events: NFP, FOMC, ECB, BoE; approximate, a lower bound of the live calendar)"
                 if news_cal is not None else "No historical news filter (run research/news_history.py to add the "
                                             "scheduled releases; the live bot pauses +-30 min around them)")
    pdf = build_pdf(symbols, strategies, data_start, data_end, holdout_start, rows, chosen, chosen_params,
                    passing, trade_syms, hold_trades, hold_m, mc, stress, news, criteria, verdict, folds,
                    oos_curves, max_spread, risk_pct, live_risk, n_tasks, risk_notes, written, looks_text,
                    live_sim=live_sim, news_note=news_note)
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    pdf_path = PDF_DIR / f"research_{'quick_' if args.quick else ''}{args.tag + '_' if args.tag else ''}{stamp}.pdf"
    pdf_path.write_bytes(pdf)
    doc = f"research-report{'-' + args.tag if args.tag else ''}"
    md = render_markdown(data_start, data_end, holdout_start, rows, chosen, passing, hold_m, criteria, verdict,
                         pdf_path, n_tasks, risk_notes, max_spread, written, looks_text,
                         title=f"{args.tag}: {', '.join(strategies)} on {', '.join(symbols)}" if args.tag else "",
                         doc=doc, live_sim=live_sim, notes=[news_note, slippage_note()])
    if not args.quick:  # a quick run must not replace the real report
        shutil.copy(pdf_path, PROJECT_ROOT / "docs" / f"{doc}.pdf")
        (PROJECT_ROOT / "docs" / f"{doc}.md").write_text(md)
        path = write_lab_result(LAB_RESULTS_DIR / lab_result_name(args.tag), rows, criteria, verdict, data_end,
                                holdout_start, f"docs/{doc}.md")
        print("lab result for the dashboard:", path, flush=True)
    print(md, flush=True)
    print("PDF:", pdf_path, flush=True)

    versions: dict[str, int | None] = {}
    if args.write_config:
        versions = write_configs(strategies, chosen, chosen_params, trade_syms, max_spread, verdict, data_start,
                                 data_end, holdout_start, args.save_db, rollover_utc=owner_risk.rollover_utc)
    if args.save_db:
        from bot.config import get_settings
        from db.repo import Repo

        repo = Repo(get_settings().database_url)
        label = "+".join(sorted({chosen[s]["strategy"] for s in trade_syms})) or "none"
        rid = repo.save_backtest(name=f"lab holdout {stamp}", strategy=label, config_version=None,
                                 config={"chosen": {s: {"strategy": chosen[s]["strategy"],
                                                        "params": chosen[s]["params"]} for s in trade_syms}},
                                 symbols=trade_syms, start=holdout_start, end=data_end, metrics=hold_m,
                                 trades=hold_trades, notes="; ".join(["strategy lab portfolio", *risk_notes]))
        print("saved backtest run", rid, flush=True)
        for bid in save_baselines(repo, stamp, chosen, chosen_params, trade_syms, versions, holdout_start, is_start,
                                 end_incl, live_risk, risk_notes):
            print("saved FR-23 baseline run", bid, flush=True)


# --------------------------------------------------------------------------- config output


def write_configs(strategies, chosen, chosen_params, trade_syms, max_spread, verdict, data_start, data_end,
                  holdout_start, save_db: bool, *, rollover_utc: str = "21:00", config_dir: Path | None = None,
                  repo=None, notify: bool = True) -> dict[str, int | None]:
    """Write the chosen configs: ONLY passing symbols are enabled (every other engine gets symbols: []), with the
    per-symbol overrides the lab chose; risk.yaml gets the max spread of the enabled symbols only (never the
    owner's limits). With save_db, new DB versions are saved (the ACTIVE DB risk version is patched, so limits
    edited on the dashboard survive) and the running bot is told to reload. Returns the DB version per strategy."""
    config_dir = config_dir or PROJECT_ROOT / "config"
    written: dict[str, dict] = {}
    versions: dict[str, int | None] = {}
    for strat in strategies:
        path = config_dir / "strategies" / f"{strat}.yaml"
        cfg = load_strategy_config(strat, config_dir)
        mine = [s for s in trade_syms if chosen[s]["strategy"] == strat]
        failed = [s for s, r in chosen.items() if r["strategy"] == strat and s not in trade_syms]
        data = cfg.model_dump()
        data["symbols"] = mine
        data["overrides"] = {s: nested(chosen_params[(strat, s)]) for s in mine}
        if uses_trade_exit(strat):
            data.setdefault("defaults", {}).setdefault("exit", {})["rollover_utc"] = rollover_utc
        head = [f"# {strat}: written by research/run_research.py ({datetime.now(UTC):%Y-%m-%d}), data "
                f"{data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d}, holdout from {holdout_start:%Y-%m-%d}.",
                f"# {'Enabled for ' + ', '.join(mine) if mine else 'Not chosen for any symbol (off).'} "
                f"Verdict: {'meets' if verdict else 'does NOT meet'} the PRD criteria - see docs/research-report.pdf"]
        for s in failed:
            w, h = chosen[s]["wf_oos"], chosen[s]["holdout"]
            head.append(f"# {s} not enabled: walk-forward OOS PF(R) {w.get('pf_r', '-')} ({w.get('sum_r', '-')}R), "
                        f"holdout {h.get('sum_r', '-')}R")
        path.write_text("\n".join(head) + "\n" + yaml.safe_dump(data, sort_keys=False))
        written[strat] = data
        versions[strat] = None
    rpath = config_dir / "risk.yaml"
    text = rpath.read_text()
    caps = {s: v for s, v in max_spread.items() if s in trade_syms and v is not None}
    for s, v in caps.items():
        pat = re.compile(rf"(?m)^(\s+{s}:\s*\{{max_spread_points:\s*)[^}}]*(\}})")
        if pat.search(text):
            text = pat.sub(rf"\g<1>{v:g}\g<2>", text)
        else:
            text = re.sub(r"(?m)^(symbols:.*\n)", rf"\g<1>  {s}: {{max_spread_points: {v:g}}}\n", text, count=1)
    rpath.write_text(text)
    print(f"wrote strategy configs ({', '.join(trade_syms) or 'nothing enabled'}) and max spreads "
          f"{caps or '{}'} to {config_dir}", flush=True)
    if not save_db:
        return versions
    if repo is None:
        from bot.config import get_settings
        from db.repo import Repo

        repo = Repo(get_settings().database_url)
    for strat, data in written.items():
        versions[strat] = repo.save_config(strat, data, actor="research", comment="strategy lab")
    active = repo.active_config("risk")
    risk_data = dict(active[1]) if active else load_risk_config(config_dir).model_dump()
    risk_data["symbols"] = dict(risk_data.get("symbols") or {})
    for s, v in caps.items():
        risk_data["symbols"][s] = {**(risk_data["symbols"].get(s) or {}), "max_spread_points": v}
    RiskConfig.model_validate(risk_data)
    repo.save_config("risk", risk_data, actor="research",
                     comment=f"strategy lab: max spreads for {', '.join(caps) or 'no symbol'}")
    if notify:
        from bot.bus import Bus, Command, CommandType
        from bot.config import get_settings

        settings = get_settings()
        bus = Bus.from_url(settings.redis_url)
        if bus.bot_online(settings.heartbeat_stale_s):
            ack = bus.send_command(Command(CommandType.RELOAD_CONFIG, {}, actor="research", source="research"), 15)
            print("bot reload:", ack.message if ack else "no answer", flush=True)
    return versions


def save_baselines(repo, stamp, chosen, chosen_params, trade_syms, versions, holdout_start, is_start, end,
                   live_risk: RiskConfig, risk_notes: list[str]) -> list[int]:
    """FR-23: one backtest run per live engine with exactly the config the bot runs (holdout, plus the full
    history as an optimistic in-sample estimate), so the dashboard compares like with like."""
    by_strat: dict[str, list[str]] = {}
    for s in trade_syms:
        by_strat.setdefault(chosen[s]["strategy"], []).append(s)
    ids = []
    for strat, syms in by_strat.items():
        base = load_strategy_config(strat)
        defaults = dict(base.defaults)
        if uses_trade_exit(strat):
            defaults = deep_merge(defaults, {"exit": {"rollover_utc": live_risk.rollover_utc}})
        cfg = StrategyConfig(name=strat, version=versions.get(strat) or 0, magic=base.magic, timeframe=base.timeframe,
                             symbols=syms, defaults=defaults,
                             overrides={s: nested(chosen_params[(strat, s)]) for s in syms})
        data = {s: _load(s, TIMEFRAMES[strat])[0] for s in syms}
        specs = {s: _load(s, TIMEFRAMES[strat])[1] for s in syms}
        costs = {s: costs_for(s, live_risk.rollover_utc) for s in syms}
        for label, start in (("holdout", holdout_start), ("full history, in-sample optimistic", is_start)):
            trades = Backtester(STRATEGIES[strat], cfg, live_risk, specs, costs, STARTING_EQUITY) \
                .run(data, start, end).trades.assign(strategy=strat)
            ids.append(repo.save_backtest(
                name=f"lab {stamp} {label}: {strat} {' '.join(syms)}", strategy=strat,
                config_version=versions.get(strat), config=cfg.model_dump(), symbols=syms, start=start,
                end=end - timedelta(days=1), metrics=summarize(trades, STARTING_EQUITY), trades=trades,
                notes="; ".join([f"FR-23 baseline ({label})", *risk_notes])))
    return ids


# --------------------------------------------------------------------------- reports


def _flat(r: dict, key: str) -> dict:
    return {f"{key} {k}": v for k, v in r[key].items() if k in ("trades", "win_rate", "pf_r", "avg_r", "sum_r")}


def risk_line(risk_pct: float, live_risk: RiskConfig, risk_notes: list[str]) -> str:
    line = (f"Sizing {risk_pct}% risk per trade; holdout portfolio limits: daily loss "
            f"{live_risk.limits.max_daily_loss_pct}% / drawdown {live_risk.limits.max_drawdown_pct}%")
    return line + ("; " + "; ".join(risk_notes) if risk_notes else " (the owner's)") + "."


def evidence_rows(rows: list[dict], chosen: dict) -> list[dict]:
    """One line per (strategy, symbol): the verdict and the numbers behind it (FR-47)."""
    out = []
    for r in rows:
        st, news = r.get("stability") or {}, r.get("oos_news") or {}
        out.append({"strategy": r["strategy"], "symbol": r["symbol"], "verdict": lab_verdict(r),
                    "OOS t": r.get("oos_t_stat"),
                    "avg R 5-95%": (f"{r.get('oos_avg_r_p05')} .. {r.get('oos_avg_r_p95')}"
                                    if r.get("oos_avg_r_p05") is not None else "-"),
                    f"sum R spread x{SPREAD_STRESS_X:g}": r.get("oos_stressed_sum_r"),
                    "sum R w/ news": news.get("sum_r", "-") if news else "-",
                    "deployed": r.get("pick") or "-",
                    "folds +": st.get("folds_positive", "-"), "plateau": st.get("plateau_share", "-"),
                    "p best-of-N": r.get("pick_p_best_of_n", "-"),
                    "chosen": "yes" if chosen[r["symbol"]] is r else ""})
    return out


def regime_rows(table: dict[str, dict[str, dict]]) -> list[dict]:
    return [{"regime": f"{kind} {name}", **stats} for kind, by in table.items() for name, stats in by.items()]


def build_pdf(symbols, strategies, data_start, data_end, holdout_start, rows, chosen, chosen_params, passing,
              trade_syms, hold_trades, hold_m, mc, stress, news, criteria, verdict, folds, oos_curves, max_spread,
              risk_pct, live_risk, n_tasks, risk_notes, written, looks_text, live_sim=None, news_note="") -> bytes:
    rep = PdfReport("Strategy research report",
                    f"{', '.join(symbols)} - Exness demo data {data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d}")
    rep.heading("Verdict")
    rep.para(f"{'MEETS' if verdict else 'Does NOT meet'} the PRD success criteria.", bold=True)
    rep.table([{"criterion": k, "result": "PASS" if v else "FAIL"} for k, v in criteria.items()])
    rep.para("Chosen engine per symbol (selected on walk-forward out-of-sample results only; the holdout is "
             "validation): " +
             "; ".join(f"{s}: {chosen[s]['strategy']}" + (" (holds up)" if s in passing else " (does not hold up)")
                       for s in symbols))
    rep.para(looks_text)
    rep.bullets([
        f"{n_tasks} backtests ({', '.join(strategies)}). Walk-forward: train {TRAIN_MONTHS} months / test "
        f"{TEST_MONTHS} months, rolling; holdout from {holdout_start:%Y-%m-%d} (last {HOLDOUT_MONTHS} months).",
        f"Costs: Exness Standard spreads from the data (no commission), {slippage_note()}, swaps from "
        f"symbol specs; positions close before rollover by default.",
        risk_line(risk_pct, live_risk, risk_notes),
        "Many combinations were tested; walk-forward results are the honest estimate, the in-sample best is "
        "optimistic. The deployed setting is the stability pick (positive in most test windows, neighbours "
        "agree) when one exists; its own numbers are still a best-of-N choice, hence the p best-of-N column. "
        "Backtests are not a guarantee of future results and this is not financial advice.",
        news_note or "News: the live bot uses the Forex Factory weekly calendar; an NFP-day split is shown.",
    ])
    rep.heading("Engines compared (R multiples, sizing independent)")
    rep.table([{"strategy": r["strategy"], "symbol": r["symbol"], "combos": r["combos"], **_flat(r, "wf_oos"),
                **{k: v for k, v in _flat(r, "holdout").items() if k in ("holdout trades", "holdout pf_r",
                                                                        "holdout sum_r")},
                "chosen": "yes" if chosen[r["symbol"]] is r else ""} for r in rows])
    rep.heading("Evidence behind each verdict (FR-47)", 2)
    rep.para("OOS t: the walk-forward average R over its standard error (below 1: noise; 1.64: the usual 5% bar). "
             "avg R 5-95%: bootstrap interval. sum R spread x1.5: the same trades with a wider spread. sum R w/ "
             "news: entries inside the historical news blackout dropped. folds +: share of test windows the "
             "deployed setting was positive in; plateau: share of its grid neighbours positive out of sample; "
             "p best-of-N: how often the best of the grid's settings with NO edge would reach the deployed "
             "setting's out-of-sample sum (large = the grid search alone explains it).")
    rep.table(evidence_rows(rows, chosen), max_rows=60)
    if live_sim:
        rep.heading("Chosen engines merged under the live rules (walk-forward trades)", 2)
        rep.table([{"portfolio": k, **v} for k, v in live_sim.items()])
    for s in symbols:
        curves = {strat: c for (strat, sym), c in oos_curves.items() if sym == s}
        if curves:
            rep.chart(line_figure(curves, f"{s}: walk-forward out-of-sample cumulative R by engine", "R"))
    rep.page_break()
    rep.heading("Holdout portfolio (owner risk settings)")
    rep.para(f"Symbols traded: {', '.join(trade_syms) or 'none (no symbol passed)'}. Each engine runs separately "
             f"and the trades are merged by time (equity approximate).")
    add_performance(rep, hold_trades, STARTING_EQUITY, None)
    rep.heading("Monte Carlo (holdout trades)", 2)
    rep.table([mc])
    rep.heading("Spread stress (holdout)", 2)
    rep.table(stress)
    rep.heading("NFP days vs other days (holdout)", 2)
    rep.table([{"days": k, **{m: v.get(m) for m in ("trades", "win_rate", "net_profit", "profit_factor")}}
               for k, v in news.items()])
    rep.page_break()
    rep.heading("Chosen parameters")
    for s in symbols:
        strat = chosen[s]["strategy"]
        rep.heading(f"{s}: {strat}", 2)
        rep.kv(chosen_params[(strat, s)])
        st = chosen[s].get("stability") or {}
        if st:
            rep.para(f"Deployed: the {st.get('pick', 'in-sample best')} pick"
                     + (f" (positive in {st['folds_positive']:.0%} of the test windows, median window avg "
                        f"{st['median_fold_avg_r']:+.3f}R, {st['oos_trades']} test trades"
                        + (f", {st['plateau_share']:.0%} of {st['neighbours']} neighbours positive"
                           if st.get("plateau_share") is not None else "") + ")"
                        if st.get("pick") == "stability" else f": {st.get('why', '')}")
                     + (f". In-sample best {chosen[s].get('insample_best_params')}: holdout "
                        f"{chosen[s].get('insample_best_holdout', {}).get('sum_r', '-')}R."
                        if chosen[s].get("insample_best_params") not in (None, chosen[s]["params"]) else ""))
        by_year = chosen[s]["oos_by_year"]
        if by_year:
            rep.table([{"OOS year": y, **v} for y, v in by_year.items()])
        regimes = regime_rows(chosen[s].get("oos_by_regime") or {})
        if regimes:
            rep.para("Walk-forward trades by market regime at entry (trend from the EMA(50) slope in ATR, "
                     "volatility from ATR against its 60-day median):")
            rep.table(regimes)
        rep.para(spread_note(max_spread.get(s), written.get(s, False)))
    rep.page_break()
    rep.heading("Walk-forward folds")
    rep.table(pd.DataFrame(folds).drop(columns=["params"]), max_rows=80)
    return rep.build()


def render_markdown(data_start, data_end, holdout_start, rows, chosen, passing, hold_m, criteria, verdict, pdf_path,
                    n_tasks, risk_notes=(), max_spread=None, written=None, looks_text: str = "", title: str = "",
                    doc: str = "research-report", live_sim: dict | None = None, notes: list[str] = ()) -> str:
    lines = ["# Research report: strategy lab" + (f" ({title})" if title else ""), "",
             f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC by `python -m research.run_research`. Full report "
             f"with charts: [docs/{doc}.pdf]({doc}.pdf) (archived as `{pdf_path.name}` in "
             "`reports/research/`).", "",
             f"Data {data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d}; holdout from {holdout_start:%Y-%m-%d}; "
             f"{n_tasks} backtests. Not financial advice.", ""]
    if looks_text:
        lines += [looks_text, ""]
    lines += [f"**Verdict: {'meets' if verdict else 'does NOT meet'} the PRD success criteria.**", ""]
    lines += [f"- {'PASS' if v else 'FAIL'}: {k}" for k, v in criteria.items()]
    lines += ["", "| strategy | symbol | OOS trades | OOS PF (R) | OOS sum R | holdout trades | holdout sum R "
                  "| verdict | OOS t | p best-of-N | chosen |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        w, h = r["wf_oos"], r["holdout"]
        t_val, p_val = r.get("oos_t_stat"), r.get("pick_p_best_of_n")
        lines.append(f"| {r['strategy']} | {r['symbol']} | {w.get('trades', 0)} | {w.get('pf_r', '-')} | "
                     f"{w.get('sum_r', '-')} | {h.get('trades', 0)} | {h.get('sum_r', '-')} | {lab_verdict(r)} | "
                     f"{'-' if t_val is None else t_val} | {'-' if p_val is None else p_val} | "
                     f"{'yes' if chosen[r['symbol']] is r else ''} |")
    lines += ["", f"Holdout portfolio: {hold_m.get('trades', 0)} trades, profit factor {hold_m.get('profit_factor')}, "
                  f"net {hold_m.get('net_profit')}, max drawdown {hold_m.get('max_drawdown_pct')}%.",
              f"Symbols that hold up out of sample: {', '.join(passing) or 'none'}."]
    if live_sim:
        parts = [f"{k}: {v.get('trades', 0)} trades {v.get('sum_r', 0):+.1f}R" for k, v in live_sim.items()]
        lines += ["", "Chosen engines' walk-forward trades merged under the live rules: " + "; ".join(parts) + "."]
    for note in notes or ():
        lines += ["", f"{note}."]
    if risk_notes:
        lines += ["", "Risk used for the holdout portfolio: " + "; ".join(risk_notes) + "."]
    else:
        lines += ["", "Risk used for the holdout portfolio: the owner's limits from config/risk.yaml."]
    for s, v in (max_spread or {}).items():
        lines.append(f"- {s}: {spread_note(v, (written or {}).get(s, False))}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
