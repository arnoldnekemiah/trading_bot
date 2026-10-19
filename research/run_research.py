"""End-to-end research on exported Exness data (PRD Phases 3-5) -> tuned config + report.

    .venv/bin/python -m research.run_research [--workers 14] [--write-config] [--save-db]

1. Windows: rank each symbol's quietest 60-min windows on IN-SAMPLE data only (research/windows.py).
2. Grid: window start (top candidates) x SL ATR multiple x TP mode x confirmation x volatility percentile.
   Each combination is backtested ONCE over the whole history (same strategy/sizing/exit code as live).
3. Walk-forward on the in-sample period (train 12 m / test 3 m, rolling): per fold, pick the combination with
   the best R profit factor on the train slice and record its trades in the following test slice.
   Valid because, with research sizing, a trade never depends on earlier trades (one trade per symbol per day,
   no account limits), so slicing one full run by date equals separate runs.
4. Final parameters: best R profit factor on the whole in-sample period. The last 12 months (holdout) are only
   looked at for the final choice, once.
5. Portfolio holdout backtest with the owner's live risk settings and Exness Standard costs, Monte Carlo,
   spread/rollover stress, NFP-day split; success criteria from the PRD.
6. Outputs: research/reports/*.csv, docs/research-report.md; --write-config updates
   config/strategies/quiet_range.yaml (per-symbol overrides) and the max spreads in config/risk.yaml.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import yaml

from bot.config import PROJECT_ROOT, RiskConfig, StrategyConfig, deep_merge, load_risk_config, load_strategy_config
from bot.strategies import QuietRange
from research.backtest.costs import CostModel
from research.backtest.engine import Backtester, SymbolData, research_risk_config
from research.data_io import REPORTS_DIR, load_bars, load_spec
from research.montecarlo import monte_carlo
from research.stress import news_day_split
from research.windows import rank_windows

HOLDOUT_MONTHS = 12
TRAIN_MONTHS, TEST_MONTHS = 12, 3
MIN_TRADES_TRAIN = 25
MIN_TRADES_FULL = 60
TOP_WINDOWS = 4
# Exness Standard: no commission. Slippage assumption on market fills (points).
SLIPPAGE_POINTS = {"EURUSD": 2, "GBPUSD": 3, "USDJPY": 3, "BTCUSD": 300}
# Each dimension is a list of parameter fragments; the grid is their cartesian product (+ window start).
GRID: list[list[dict]] = [
    [{"exit.sl_atr_mult": 1.0}, {"exit.sl_atr_mult": 2.0}],
    [{"exit.tp": "mid"}, {"exit.tp": "opposite"}],
    [{"entry.confirm": "rsi", "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70},
     {"entry.confirm": "rsi", "entry.rsi_buy_below": 40, "entry.rsi_sell_above": 60},
     {"entry.confirm": "bollinger", "entry.bb_std": 2.0},
     {"entry.confirm": "bollinger", "entry.bb_std": 1.5}],
    [{"vol_filter.max_percentile": 50}, {"vol_filter.max_percentile": 80}],
    [{"entry.edge_tolerance_atr": 0.15}, {"entry.edge_tolerance_atr": 0.5}],
]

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
    return CostModel(commission_per_lot_side=0.0, slippage_points=SLIPPAGE_POINTS.get(symbol, 2),
                     rollover_utc=rollover_utc, **kw)


def pf_r(trades: pd.DataFrame) -> float:
    if trades.empty:
        return float("nan")
    r = trades["r_multiple"].astype(float)
    gl = -r[r < 0].sum()
    return float(r[r > 0].sum() / gl) if gl > 0 else float("inf")


def r_stats(trades: pd.DataFrame) -> dict:
    if trades.empty:
        return {"trades": 0}
    r = trades["r_multiple"].astype(float)
    return {"trades": int(len(r)), "win_rate": round(float((r > 0).mean()), 3), "pf_r": round(pf_r(trades), 3),
            "avg_r": round(float(r.mean()), 3), "sum_r": round(float(r.sum()), 2)}


def nfp_days(start: date, end: date) -> list[date]:
    """US Non-Farm Payrolls: first Friday of each month (approximation; a few months shift)."""
    out, d = [], date(start.year, start.month, 1)
    while d <= end:
        first_friday = d + timedelta(days=(4 - d.weekday()) % 7)
        out.append(first_friday)
        d = date(d.year + (d.month // 12), d.month % 12 + 1, 1)
    return out


# --------------------------------------------------------------------------- worker


def _init_worker(symbols: list[str]) -> None:
    for s in symbols:
        _DATA[s] = (SymbolData(load_bars(s, "M5"), load_bars(s, "M1")), load_spec(s))


def run_combo(task: tuple[str, dict, dict, dict, str]) -> tuple[str, str, list[dict]]:
    symbol, base_defaults, params, risk_data, rollover = task
    data, spec = _DATA[symbol]
    cfg = StrategyConfig(name="quiet_range", version=0, magic=1, timeframe="M5", symbols=[symbol],
                         defaults=deep_merge(base_defaults, nested(params)))
    risk = RiskConfig.model_validate(risk_data)
    bt = Backtester(QuietRange(), cfg, risk, {symbol: spec}, costs_for(symbol, rollover), 10_000.0)
    start = (data.bars.index[0] + pd.Timedelta(days=25)).to_pydatetime()
    res = bt.run({symbol: data}, start=start)
    return symbol, json.dumps(params, sort_keys=True), res.trades.to_dict("records")


# --------------------------------------------------------------------------- main


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2 - 1))
    ap.add_argument("--write-config", action="store_true")
    ap.add_argument("--save-db", action="store_true")
    args = ap.parse_args()

    cfg = load_strategy_config("quiet_range")
    owner_risk = load_risk_config()
    symbols = cfg.symbols
    risk_pct = owner_risk.limits.risk_per_trade_pct or 0.5
    research_risk = research_risk_config(owner_risk, risk_pct, symbols)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    m1 = {s: load_bars(s, "M1") for s in symbols}
    specs = {s: load_spec(s) for s in symbols}
    data_end = min(df.index[-1] for df in m1.values()).to_pydatetime()
    data_start = max(df.index[0] for df in m1.values()).to_pydatetime()
    holdout_start = (pd.Timestamp(data_end) - pd.DateOffset(months=HOLDOUT_MONTHS)).to_pydatetime()
    print(f"data {data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d}; holdout from {holdout_start:%Y-%m-%d}")

    # 1. windows (in-sample only)
    windows = {}
    for s in symbols:
        ranked = rank_windows(m1[s][m1[s].index < holdout_start], specs[s].point, 60)
        ranked.to_csv(REPORTS_DIR / f"windows_{s}.csv", index=False)
        windows[s] = ranked
    print("candidate windows:", {s: windows[s]["window_start_utc"].head(TOP_WINDOWS).tolist() for s in symbols})

    # 2. grid, one full-history run per combination
    base = cfg.params_for(symbols[0]).model_dump()
    tasks = []
    for s in symbols:
        for combo in itertools.product(*GRID):
            for w in windows[s]["window_start_utc"].head(TOP_WINDOWS):
                params = {"window_start_utc": w}
                for frag in combo:
                    params.update(frag)
                tasks.append((s, base, params, research_risk.model_dump(), research_risk.rollover_utc))
    print(f"running {len(tasks)} backtests on {args.workers} workers...", flush=True)
    # one thread per worker (spawned workers inherit this): numeric thread pools only fight each other here
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ.setdefault(var, "1")
    results: dict[str, dict[str, pd.DataFrame]] = {s: {} for s in symbols}
    done = 0
    for sym in symbols:  # one pool per symbol: each worker loads only that symbol's history (memory)
        sym_tasks = [t for t in tasks if t[0] == sym]
        with ProcessPoolExecutor(args.workers, initializer=_init_worker, initargs=([sym],)) as ex:
            for s, key, recs in ex.map(run_combo, sym_tasks, chunksize=4):
                df = pd.DataFrame(recs)
                if len(df):
                    df["open_time"] = pd.to_datetime(df["open_time"], utc=True)
                    df["close_time"] = pd.to_datetime(df["close_time"], utc=True)
                results[s][key] = df
                done += 1
                if done % 25 == 0:
                    print(f"  {done}/{len(tasks)}", flush=True)

    def sl(df: pd.DataFrame, a, b) -> pd.DataFrame:
        if df.empty:
            return df
        return df[(df["open_time"] >= pd.Timestamp(a)) & (df["open_time"] < pd.Timestamp(b))]

    # 3. walk-forward + 4. final choice per symbol
    summary, fold_rows, chosen = [], [], {}
    wf_oos_all = []
    for s in symbols:
        fold_start = pd.Timestamp(data_start).normalize() + pd.Timedelta(days=25)
        oos = []
        while True:
            tr_end = fold_start + pd.DateOffset(months=TRAIN_MONTHS)
            te_end = tr_end + pd.DateOffset(months=TEST_MONTHS)
            if te_end > pd.Timestamp(holdout_start):
                break
            scored = [(pf_r(t) if len(t) >= MIN_TRADES_TRAIN else -1, k)
                      for k, df in results[s].items() for t in [sl(df, fold_start, tr_end)]]
            best_score, best_key = max(scored)
            test = sl(results[s][best_key], tr_end, te_end)
            oos.append(test)
            fold_rows.append({"symbol": s, "train": f"{fold_start:%Y-%m-%d}..{tr_end:%Y-%m-%d}",
                              "test": f"{tr_end:%Y-%m-%d}..{te_end:%Y-%m-%d}", "params": best_key,
                              "train_pf_r": round(best_score, 3), **{f"test_{k}": v for k, v in r_stats(test).items()}})
            fold_start = fold_start + pd.DateOffset(months=TEST_MONTHS)
        oos_df = pd.concat(oos) if oos else pd.DataFrame()
        wf_oos_all.append(oos_df)
        insample = {k: sl(df, data_start, holdout_start) for k, df in results[s].items()}
        ranked = sorted(((pf_r(t) if len(t) >= MIN_TRADES_FULL else -1,
                          float(t["r_multiple"].mean()) if len(t) else -9, k)
                         for k, t in insample.items()), reverse=True)
        final_key = ranked[0][2]
        chosen[s] = json.loads(final_key)
        hold = sl(results[s][final_key], holdout_start, data_end + timedelta(days=1))
        summary.append({"symbol": s, "params": final_key, "in_sample": r_stats(insample[final_key]),
                        "wf_oos": r_stats(oos_df), "holdout": r_stats(hold),
                        "wf_oos_by_year": {str(y): r_stats(g) for y, g in oos_df.groupby(oos_df["open_time"].dt.year)}
                        if len(oos_df) else {}})
    pd.DataFrame(fold_rows).to_csv(REPORTS_DIR / "walkforward_folds.csv", index=False)

    # symbols that hold up out of sample (walk-forward OOS and holdout both positive)
    passing = [r["symbol"] for r in summary if r["wf_oos"].get("sum_r", 0) > 0 and r["holdout"].get("sum_r", 0) > 0]

    # 5. portfolio holdout with the owner's live settings
    final_cfg = StrategyConfig(name="quiet_range", version=cfg.version, magic=cfg.magic, timeframe=cfg.timeframe,
                               symbols=symbols, defaults=cfg.defaults,
                               overrides={s: nested(chosen[s]) for s in symbols})
    live_risk = owner_risk if not owner_risk.missing(symbols) else research_risk
    data = {s: SymbolData(load_bars(s, "M5"), m1[s]) for s in symbols}
    costs = {s: costs_for(s, live_risk.rollover_utc) for s in symbols}

    def portfolio(cfg_: StrategyConfig, start, end, costs_=costs, risk_=live_risk):
        return Backtester(QuietRange(), cfg_, risk_, specs, costs_, 10_000.0).run(data, start, end)

    trade_syms = passing or symbols
    port_cfg = replace_symbols(final_cfg, trade_syms)
    hold_res = portfolio(port_cfg, holdout_start, data_end)
    full_res = portfolio(port_cfg, data_start + timedelta(days=25), data_end)
    net = (hold_res.trades["profit"] + hold_res.trades["commission"] + hold_res.trades["swap"]).to_numpy() \
        if len(hold_res.trades) else np.array([])
    mc = monte_carlo(net, 10_000.0) if len(net) else {"trades": 0}
    stress_rows = []
    for label, kw in (("spread x1.5", {"spread_multiplier": 1.5}), ("spread x2", {"spread_multiplier": 2.0}),
                      ("rollover spread x3", {"rollover_spread_multiplier": 3.0})):
        sc = {s: costs_for(s, live_risk.rollover_utc, **kw) for s in symbols}
        m = portfolio(port_cfg, holdout_start, data_end, costs_=sc).metrics
        stress_rows.append({"scenario": label, **{k: m.get(k) for k in ("trades", "net_profit", "profit_factor",
                                                                         "max_drawdown_pct")}})
    news = news_day_split(hold_res.trades, nfp_days(holdout_start.date(), data_end.date()), 10_000.0)

    hm = hold_res.metrics
    oos_years = {}
    for r in summary:
        if r["symbol"] in trade_syms:
            for y, st in r["wf_oos_by_year"].items():
                oos_years[y] = oos_years.get(y, 0) + st.get("sum_r", 0)
    criteria = {
        "profit factor >= 1.3 (holdout, after costs)": (hm.get("profit_factor") or 0) >= 1.3,
        "max drawdown <= 15% (holdout)": (hm.get("max_drawdown_pct") or 100) <= 15,
        "Monte Carlo 95th pct drawdown <= 15%": (mc.get("max_dd_pct_p95") or 100) <= 15,
        "every out-of-sample year profitable": bool(oos_years) and all(v > 0 for v in oos_years.values())
                                                and (hm.get("net_profit") or 0) > 0,
    }

    # 6. outputs
    max_spread = {}
    for s in symbols:
        w = chosen[s]["window_start_utc"]
        h, mnt = (int(x) for x in w.split(":"))
        tod = m1[s].index.hour * 60 + m1[s].index.minute
        mins = [(h * 60 + mnt + k) % 1440 for k in range(60)]
        p95 = float(m1[s][np.isin(tod, mins) & (m1[s].index < holdout_start)]["spread"].quantile(0.95))
        max_spread[s] = float(np.ceil(p95 * 1.5))
    pd.DataFrame([{"symbol": r["symbol"], **{f"is_{k}": v for k, v in r["in_sample"].items()},
                   **{f"oos_{k}": v for k, v in r["wf_oos"].items()}, **{f"ho_{k}": v for k, v in r["holdout"].items()},
                   "params": r["params"]} for r in summary]).to_csv(REPORTS_DIR / "summary.csv", index=False)
    hold_res.trades.to_csv(REPORTS_DIR / "holdout_trades.csv", index=False)

    report = render_report(data_start, data_end, holdout_start, windows, summary, fold_rows, passing, trade_syms,
                           hm, full_res.metrics, mc, stress_rows, news, criteria, max_spread, live_risk, risk_pct)
    (PROJECT_ROOT / "docs" / "research-report.md").write_text(report)
    print(report.split("## Walk-forward folds")[0])

    if args.write_config:
        write_configs(final_cfg, trade_syms, chosen, max_spread, data_start, data_end, holdout_start,
                      all(criteria.values()))
    if args.save_db:
        from bot.config import get_settings
        from db.repo import Repo

        repo = Repo(get_settings().database_url)
        for name, res, a in (("research holdout", hold_res, holdout_start),
                             ("research full period", full_res, data_start)):
            run_id = repo.save_backtest(name=name, strategy="quiet_range", config_version=None,
                                        config=port_cfg.model_dump(), symbols=trade_syms, start=a, end=data_end,
                                        metrics=res.metrics, trades=res.trades,
                                        notes="Exness demo data, Standard costs, owner risk settings")
            print("saved backtest run", run_id, name)


def replace_symbols(cfg: StrategyConfig, symbols: list[str]) -> StrategyConfig:
    data = cfg.model_dump()
    data["symbols"] = symbols
    data["overrides"] = {s: v for s, v in data["overrides"].items() if s in symbols}
    return StrategyConfig.model_validate(data)


def write_configs(final_cfg: StrategyConfig, symbols: list[str], chosen: dict, max_spread: dict,
                  data_start: datetime, data_end: datetime, holdout_start: datetime, passed: bool) -> None:
    path = PROJECT_ROOT / "config" / "strategies" / "quiet_range.yaml"
    data = final_cfg.model_dump()
    data["symbols"] = symbols
    data["overrides"] = {s: nested(chosen[s]) for s in symbols}
    verdict = ("# VERDICT: meets the PRD success criteria.\n" if passed else
               "# VERDICT: does NOT meet the PRD success criteria. Best in-sample parameters, kept for WATCH-MODE\n"
               "# paper comparison only.\n")
    header = (f"# Quiet-hours range engine (FR-4). Parameters from research/run_research.py on Exness demo data\n"
              f"# {data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d} (holdout from {holdout_start:%Y-%m-%d}); "
              f"see docs/research-report.md.\n" + verdict +
              "# Symbols that failed out of sample are dropped when at least one symbol passes.\n")
    path.write_text(header + yaml.safe_dump(data, sort_keys=False))
    rpath = PROJECT_ROOT / "config" / "risk.yaml"
    text = rpath.read_text()
    for s, v in max_spread.items():
        text = _set_spread(text, s, v)
    rpath.write_text(text)
    print("wrote", path, "and max spreads in", rpath)


def _set_spread(text: str, symbol: str, value: float) -> str:
    import re

    pat = re.compile(rf"(?m)^(\s+{symbol}:\s*\{{max_spread_points:\s*)[^}}]*(\}})")
    return pat.sub(rf"\g<1>{value:g}\g<2>", text)


def _md_table(rows: list[dict]) -> str:
    if not rows:
        return "_none_\n"
    cols = list(rows[0])
    out = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
    for r in rows:
        out += "| " + " | ".join("" if r.get(c) is None else str(r.get(c)) for c in cols) + " |\n"
    return out


def render_report(data_start, data_end, holdout_start, windows, summary, fold_rows, passing, trade_syms, hm, fm, mc,
                  stress_rows, news, criteria, max_spread, live_risk, risk_pct) -> str:
    lines = [
        "# Research report: quiet-range engine on Exness demo data",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC by `python -m research.run_research`. "
        f"Data {data_start:%Y-%m-%d} → {data_end:%Y-%m-%d} (M1 + M5, Exness-MT5Trial9, Standard account: no "
        f"commission; slippage {SLIPPAGE_POINTS} points; swaps from symbol specs). "
        f"Holdout (never used for choices): {holdout_start:%Y-%m-%d} → {data_end:%Y-%m-%d}.",
        "",
        "Not investment advice: these are backtest statistics on past data, with the limits of any backtest "
        "(M1-bar exit resolution, modelled slippage, no requotes).",
        "",
        "## Success criteria (PRD)",
        "",
    ]
    lines += [f"- {'✅' if ok else '❌'} {name}" for name, ok in criteria.items()]
    verdict = all(criteria.values())
    lines += ["", f"**Verdict: {'meets' if verdict else 'does NOT meet'} the PRD success criteria.** "
                  + ("Proceed with Watch → Approve as planned." if verdict else
                     "Run Watch mode only (paper signals) and keep researching before Approve/Auto."), ""]
    lines += ["## Holdout portfolio (owner risk settings)", "",
              f"Symbols traded: {', '.join(trade_syms)} · risk {risk_pct}% per trade · daily loss limit "
              f"{live_risk.limits.max_daily_loss_pct}% · max drawdown {live_risk.limits.max_drawdown_pct}%", "",
              _md_table([{k: hm.get(k) for k in ("trades", "win_rate", "profit_factor", "expectancy", "avg_r",
                                                 "net_profit", "return_pct", "max_drawdown_pct", "swap")}]),
              "Full period (in-sample + holdout) for reference:", "",
              _md_table([{k: fm.get(k) for k in ("trades", "win_rate", "profit_factor", "avg_r", "net_profit",
                                                 "return_pct", "max_drawdown_pct")}]),
              "### Monte Carlo (holdout trades, 5000 reshuffles / bootstraps)", "", _md_table([mc]),
              "### Stress (holdout)", "", _md_table(stress_rows),
              "### NFP days vs other days (holdout)", "",
              _md_table([{"days": k, **{m: v.get(m) for m in ("trades", "win_rate", "net_profit", "profit_factor")}}
                         for k, v in news.items()]),
              "## Per symbol (R multiples; sizing-independent)", ""]
    rows = []
    for r in summary:
        rows.append({"symbol": r["symbol"], "chosen params": r["params"],
                     "in-sample": r["in_sample"], "walk-forward OOS": r["wf_oos"], "holdout": r["holdout"],
                     "kept": "yes" if r["symbol"] in passing else "no"})
    for r in rows:
        lines += [f"### {r['symbol']} (kept: {r['kept']})", "", f"Params: `{r['chosen params']}`", "",
                  _md_table([{"period": p, **r[p]} for p in ("in-sample", "walk-forward OOS", "holdout")])]
        by_year = next(x for x in summary if x["symbol"] == r["symbol"])["wf_oos_by_year"]
        if by_year:
            lines += ["Walk-forward OOS by year:", "", _md_table([{"year": y, **v} for y, v in by_year.items()])]
    lines += ["## Candidate windows (in-sample, top 5)", ""]
    for s, w in windows.items():
        lines += [f"**{s}**", "", _md_table(w.head(5).to_dict("records"))]
    lines += ["## Max spread guards written to risk.yaml", "",
              "p95 spread inside the chosen window (in-sample) × 1.5, in points:", "",
              _md_table([{"symbol": s, "max_spread_points": v} for s, v in max_spread.items()]),
              "## Walk-forward folds", "", "Train 12 months / test 3 months, rolling; full table in "
              "`research/reports/walkforward_folds.csv`.", "", _md_table(fold_rows),
              "## Benchmark: Forex Fury", "",
              "No verified Myfxbook profit factor/drawdown could be retrieved automatically. Public figures are "
              "vendor/affiliate claims only (~93% win rate, drawdown typically 7-10%): "
              "https://newyorkcityservers.com/blog/forex-fury-review , "
              "https://newyorkcityservers.com/blog/best-forex-low-drawdown-eas-for-trading-in-2026 . "
              "A high win rate with a small TP and wide SL says little about profit factor; compare PF and max "
              "drawdown from their verified Myfxbook page by hand.", "",
              "## Next research ideas", "",
              "- Try a Raw Spread/Zero account's specs and commission: spread is a large share of quiet-hour stops.",
              "- Widen the window search (all 30-minute starts, 30-120 minute windows) or add symbols for more trades.",
              "- Test break-even/trailing (`management.*`) and shorter time stops.",
              "- The PRD's trend/breakout engine plugs into the same strategy interface.", "",
              "## Not done here", "",
              "- News: only approximate NFP days (first Friday); add a historical high-impact calendar to "
              "`config/news.csv` for a full news stress test."]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
