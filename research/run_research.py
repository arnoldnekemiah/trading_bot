"""Strategy lab: compare engines per symbol on exported Exness data, walk-forward, holdout -> PDF + configs.

    .venv/bin/python -u -m research.run_research --symbols XAUUSD,GBPUSD \
        --strategies order_block,supply_demand,session_breakout,quiet_range --write-config --save-db

1. Every parameter combination of every engine (research/grids.py) is backtested once over the whole history
   with the same strategy/sizing/exit code as the live bot (research sizing: owner risk %, no account limits).
2. Walk-forward on the in-sample period (train 12 m / test 3 m, rolling): each fold picks the combination with the
   best R profit factor on its train slice and records the following test slice. With research sizing a trade
   never depends on earlier trades (one per symbol per day, no account limits), so slicing a full run by date
   equals separate runs.
3. Per symbol, the engine with the best walk-forward OUT-OF-SAMPLE result is chosen (never the holdout).
   Its final parameters are the best on the whole in-sample period.
4. The last 12 months (holdout) are evaluated once for every engine's final parameters, as validation.
5. Portfolio holdout with the owner's risk settings, Monte Carlo, spread stress, NFP-day split, PRD criteria.
6. Outputs: reports/research/research_<ts>.pdf (also docs/research-report.pdf), docs/research-report.md,
   research/reports/*.csv; --write-config enables the chosen engine per symbol in config/strategies/*.yaml and
   sets per-symbol max spreads in config/risk.yaml; --save-db stores the backtests and saves the configs as new
   versions (the running bot reloads them).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import yaml

from bot.analytics.metrics import summarize
from bot.config import PROJECT_ROOT, StrategyConfig, deep_merge, load_risk_config, load_strategy_config
from bot.reporting.pdf import PdfReport, add_performance, line_figure
from bot.strategies import STRATEGIES
from bot.synthetic import resample
from research.backtest.costs import CostModel
from research.backtest.engine import Backtester, SymbolData, research_risk_config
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
SLIPPAGE_POINTS = {"XAUUSD": 30, "GBPUSD": 3, "EURUSD": 2, "USDJPY": 3, "BTCUSD": 300}
PDF_DIR = PROJECT_ROOT / "reports" / "research"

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


# --------------------------------------------------------------------------- worker


def _load(symbol: str, tf: str) -> tuple[SymbolData, object]:
    key = (symbol, tf)
    if key not in _DATA:
        m1 = load_bars(symbol, "M1")
        bars = load_bars(symbol, "M5") if tf == "M5" else resample(m1, 900 if tf == "M15" else 3600)
        _DATA[key] = (SymbolData(bars, m1), load_spec(symbol))
    return _DATA[key]


def run_combo(task: tuple) -> tuple[str, str, str, list[dict]]:
    strategy, symbol, params, risk_data, rollover = task
    tf = TIMEFRAMES[strategy]
    data, spec = _load(symbol, tf)
    base = load_strategy_config(strategy)
    cfg = StrategyConfig(name=strategy, version=0, magic=1, timeframe=tf, symbols=[symbol],
                         defaults=deep_merge(base.defaults, nested(params)))
    from bot.config import RiskConfig

    bt = Backtester(STRATEGIES[strategy], cfg, RiskConfig.model_validate(risk_data), {symbol: spec},
                    costs_for(symbol, rollover), 10_000.0)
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
    ap.add_argument("--quick", action="store_true", help="2 combinations per engine (plumbing check)")
    args = ap.parse_args()
    symbols = [s.strip() for s in args.symbols.split(",")]
    strategies = [s.strip() for s in args.strategies.split(",")]
    owner_risk = load_risk_config()
    risk_pct = owner_risk.limits.risk_per_trade_pct or 0.5
    research_risk = research_risk_config(owner_risk, risk_pct, symbols)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M")

    m1 = {s: load_bars(s, "M1") for s in symbols}
    specs = {s: load_spec(s) for s in symbols}
    data_end = min(df.index[-1] for df in m1.values()).to_pydatetime()
    data_start = max(df.index[0] for df in m1.values()).to_pydatetime()
    holdout_start = (pd.Timestamp(data_end) - pd.DateOffset(months=HOLDOUT_MONTHS)).to_pydatetime()
    is_start = data_start + timedelta(days=WARMUP_DAYS)
    print(f"data {data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d}; holdout from {holdout_start:%Y-%m-%d}", flush=True)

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
                tasks.append((strat, s, params, research_risk.model_dump(), research_risk.rollover_utc))
    print(f"running {len(tasks)} backtests on {args.workers} workers...", flush=True)
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ.setdefault(var, "1")
    results: dict[tuple[str, str], dict[str, pd.DataFrame]] = {}
    done = 0
    for s in symbols:  # one pool per symbol keeps worker memory to one symbol's history
        with ProcessPoolExecutor(args.workers) as ex:
            for strat, sym, key, recs in ex.map(run_combo, [t for t in tasks if t[1] == s], chunksize=4):
                df = pd.DataFrame(recs)
                if len(df):
                    df["open_time"] = pd.to_datetime(df["open_time"], utc=True)
                    df["close_time"] = pd.to_datetime(df["close_time"], utc=True)
                results.setdefault((strat, sym), {})[key] = df
                done += 1
                if done % 50 == 0:
                    print(f"  {done}/{len(tasks)}", flush=True)

    # 2-4. walk-forward, final params, holdout per (strategy, symbol)
    rows, folds, oos_curves, chosen_params = [], [], {}, {}
    for (strat, s), runs in results.items():
        fold_start, oos = pd.Timestamp(is_start).normalize(), []
        while True:
            tr_end = fold_start + pd.DateOffset(months=TRAIN_MONTHS)
            te_end = tr_end + pd.DateOffset(months=TEST_MONTHS)
            if te_end > pd.Timestamp(holdout_start):
                break
            score, key = max((pf_r(t) if len(t) >= MIN_TRADES_TRAIN else -1.0, k)
                             for k, df in runs.items() for t in [sl(df, fold_start, tr_end)])
            test = sl(runs[key], tr_end, te_end)
            oos.append(test)
            folds.append({"strategy": strat, "symbol": s, "test": f"{tr_end:%Y-%m}..{te_end:%Y-%m}",
                          "train_pf_r": round(score, 2), **{f"oos_{k}": v for k, v in r_stats(test).items()},
                          "params": key})
            fold_start += pd.DateOffset(months=TEST_MONTHS)
        oos_df = pd.concat(oos) if oos else pd.DataFrame()
        insample = {k: sl(df, is_start, holdout_start) for k, df in runs.items()}
        final = max(insample, key=lambda k: (pf_r(insample[k]) if len(insample[k]) >= MIN_TRADES_FULL else -1.0,
                                             float(insample[k]["r_multiple"].mean()) if len(insample[k]) else -9))
        chosen_params[(strat, s)] = json.loads(final)
        hold = sl(runs[final], holdout_start, data_end + timedelta(days=1))
        by_year = ({str(y): r_stats(g) for y, g in oos_df.groupby(oos_df["open_time"].dt.year)}
                   if len(oos_df) else {})
        rows.append({"strategy": strat, "symbol": s, "combos": len(runs), "params": final,
                     "in_sample": r_stats(insample[final]), "wf_oos": r_stats(oos_df), "holdout": r_stats(hold),
                     "oos_by_year": by_year})
        if len(oos_df):
            o = oos_df.sort_values("close_time")
            oos_curves[(strat, s)] = pd.Series(o["r_multiple"].astype(float).cumsum().to_numpy(),
                                               index=o["close_time"])
    pd.DataFrame(folds).to_csv(REPORTS_DIR / "walkforward_folds.csv", index=False)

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

    # 5. portfolio holdout with the owner's settings (per-engine runs merged by time)
    live_risk = owner_risk if not owner_risk.missing(symbols) else research_risk
    trade_syms = passing or symbols

    def run_final(s: str, start, end, **cost_kw) -> pd.DataFrame:
        strat = chosen[s]["strategy"]
        tf = TIMEFRAMES[strat]
        data, spec = _load(s, tf)
        cfg = StrategyConfig(name=strat, version=0, magic=1, timeframe=tf, symbols=[s],
                             defaults=deep_merge(load_strategy_config(strat).defaults,
                                                 nested(chosen_params[(strat, s)])))
        bt = Backtester(STRATEGIES[strat], cfg, live_risk, {s: spec},
                        costs_for(s, live_risk.rollover_utc, **cost_kw), 10_000.0)
        t = bt.run({s: data}, start, end).trades
        return t.assign(strategy=strat)

    hold_trades = pd.concat([run_final(s, holdout_start, data_end) for s in trade_syms], ignore_index=True)
    hold_m = summarize(hold_trades, 10_000.0)
    net = (hold_trades["profit"] + hold_trades["commission"] + hold_trades["swap"]).to_numpy() \
        if len(hold_trades) else np.array([])
    mc = monte_carlo(net, 10_000.0) if len(net) else {"trades": 0}
    stress = []
    for label, kw in (("spread x1.5", {"spread_multiplier": 1.5}), ("spread x2", {"spread_multiplier": 2.0})):
        st = pd.concat([run_final(s, holdout_start, data_end, **kw) for s in trade_syms], ignore_index=True)
        m = summarize(st, 10_000.0)
        stress.append({"scenario": label, **{k: m.get(k) for k in ("trades", "net_profit", "profit_factor",
                                                                    "max_drawdown_pct")}})
    news = news_day_split(hold_trades, nfp_days(holdout_start.date(), data_end.date()), 10_000.0)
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

    # max spread guards: p95 spread during the chosen engine's trading hours x 1.5
    max_spread = {}
    for s in symbols:
        t = load_bars(s, "M1")
        t = t[t.index < holdout_start]
        p = chosen_params[(chosen[s]["strategy"], s)]
        start = p.get("session.start_utc", p.get("range_end_utc", "07:00"))
        end = p.get("session.end_utc", p.get("entry_end_utc", "17:00"))
        mod = t.index.hour * 60 + t.index.minute
        h0, m0 = (int(x) for x in start.split(":"))
        h1, m1_ = (int(x) for x in end.split(":"))
        inside = (mod >= h0 * 60 + m0) & (mod < h1 * 60 + m1_)
        max_spread[s] = float(np.ceil(t[inside]["spread"].quantile(0.95) * 1.5))

    # 6. outputs
    summary = pd.DataFrame([{"strategy": r["strategy"], "symbol": r["symbol"], "combos": r["combos"],
                             **{f"oos_{k}": v for k, v in r["wf_oos"].items()},
                             **{f"holdout_{k}": v for k, v in r["holdout"].items()},
                             "chosen": chosen[r["symbol"]] is r, "params": r["params"]} for r in rows])
    summary.to_csv(REPORTS_DIR / "lab_summary.csv", index=False)
    hold_trades.to_csv(REPORTS_DIR / "holdout_trades.csv", index=False)
    pdf = build_pdf(symbols, strategies, data_start, data_end, holdout_start, rows, chosen, chosen_params,
                    passing, trade_syms, hold_trades, hold_m, mc, stress, news, criteria, verdict, folds,
                    oos_curves, max_spread, risk_pct, live_risk, len(tasks))
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    pdf_path = PDF_DIR / f"research_{stamp}.pdf"
    pdf_path.write_bytes(pdf)
    shutil.copy(pdf_path, PROJECT_ROOT / "docs" / "research-report.pdf")
    md = render_markdown(data_start, data_end, holdout_start, rows, chosen, passing, hold_m, criteria, verdict,
                         pdf_path, len(tasks))
    (PROJECT_ROOT / "docs" / "research-report.md").write_text(md)
    print(md, flush=True)
    print("PDF:", pdf_path, flush=True)

    if args.write_config:
        write_configs(strategies, chosen, chosen_params, trade_syms, max_spread, verdict, data_start, data_end,
                      holdout_start, args.save_db)
    if args.save_db:
        from bot.config import get_settings
        from db.repo import Repo

        repo = Repo(get_settings().database_url)
        rid = repo.save_backtest(name=f"lab holdout {stamp}", strategy="+".join(sorted({chosen[s]['strategy']
                                                                                     for s in trade_syms})),
                                 config_version=None, config={"chosen": {s: {"strategy": chosen[s]["strategy"],
                                                                            "params": chosen[s]["params"]}
                                                                        for s in trade_syms}},
                                 symbols=trade_syms, start=holdout_start, end=data_end, metrics=hold_m,
                                 trades=hold_trades, notes="strategy lab; Exness demo data; Standard costs")
        print("saved backtest run", rid, flush=True)


# --------------------------------------------------------------------------- config output


def write_configs(strategies, chosen, chosen_params, trade_syms, max_spread, verdict, data_start, data_end,
                  holdout_start, save_db: bool) -> None:
    written = {}
    for strat in strategies:
        path = PROJECT_ROOT / "config" / "strategies" / f"{strat}.yaml"
        cfg = load_strategy_config(strat)
        mine = [s for s in trade_syms if chosen[s]["strategy"] == strat]
        data = cfg.model_dump()
        data["symbols"] = mine
        data["overrides"] = {s: nested(chosen_params[(strat, s)]) for s in mine}
        head = (f"# {strat}: written by research/run_research.py ({datetime.now(UTC):%Y-%m-%d}), data "
                f"{data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d}, holdout from {holdout_start:%Y-%m-%d}.\n"
                f"# {'Enabled for ' + ', '.join(mine) if mine else 'Not chosen for any symbol (off).'} "
                f"Verdict: {'meets' if verdict else 'does NOT meet'} the PRD criteria - see docs/research-report.pdf\n")
        path.write_text(head + yaml.safe_dump(data, sort_keys=False))
        written[strat] = data
    rpath = PROJECT_ROOT / "config" / "risk.yaml"
    text = rpath.read_text()
    for s, v in max_spread.items():
        pat = re.compile(rf"(?m)^(\s+{s}:\s*\{{max_spread_points:\s*)[^}}]*(\}})")
        if pat.search(text):
            text = pat.sub(rf"\g<1>{v:g}\g<2>", text)
        else:
            text = re.sub(r"(?m)^(symbols:.*\n)", rf"\g<1>  {s}: {{max_spread_points: {v:g}}}\n", text, count=1)
    rpath.write_text(text)
    print("wrote strategy configs and max spreads", flush=True)
    if save_db:
        from bot.bus import Bus, Command, CommandType
        from bot.config import get_settings
        from db.repo import Repo

        settings = get_settings()
        repo = Repo(settings.database_url)
        for strat, data in written.items():
            repo.save_config(strat, data, actor="research", comment="strategy lab")
        risk = load_risk_config()
        repo.save_config("risk", risk.model_dump(), actor="research", comment="strategy lab: max spreads")
        bus = Bus.from_url(settings.redis_url)
        if bus.bot_online(settings.heartbeat_stale_s):
            ack = bus.send_command(Command(CommandType.RELOAD_CONFIG, {}, actor="research", source="research"), 15)
            print("bot reload:", ack.message if ack else "no answer", flush=True)


# --------------------------------------------------------------------------- reports


def _flat(r: dict, key: str) -> dict:
    return {f"{key} {k}": v for k, v in r[key].items() if k in ("trades", "win_rate", "pf_r", "avg_r", "sum_r")}


def build_pdf(symbols, strategies, data_start, data_end, holdout_start, rows, chosen, chosen_params, passing,
              trade_syms, hold_trades, hold_m, mc, stress, news, criteria, verdict, folds, oos_curves, max_spread,
              risk_pct, live_risk, n_tasks) -> bytes:
    rep = PdfReport("Strategy research report",
                    f"{', '.join(symbols)} - Exness demo data {data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d}")
    rep.heading("Verdict")
    rep.para(f"{'MEETS' if verdict else 'Does NOT meet'} the PRD success criteria.", bold=True)
    rep.table([{"criterion": k, "result": "PASS" if v else "FAIL"} for k, v in criteria.items()])
    rep.para("Chosen engine per symbol (selected on walk-forward out-of-sample results only; the holdout was "
             "looked at once, for validation): " +
             "; ".join(f"{s}: {chosen[s]['strategy']}" + (" (holds up)" if s in passing else " (does not hold up)")
                       for s in symbols))
    rep.bullets([
        f"{n_tasks} backtests ({', '.join(strategies)}). Walk-forward: train {TRAIN_MONTHS} months / test "
        f"{TEST_MONTHS} months, rolling; holdout from {holdout_start:%Y-%m-%d} (last {HOLDOUT_MONTHS} months).",
        f"Costs: Exness Standard spreads from the data (no commission), slippage {SLIPPAGE_POINTS} points, swaps from "
        f"symbol specs; positions close before rollover by default.",
        f"Sizing {risk_pct}% risk per trade; holdout portfolio also applies the owner's daily loss and drawdown "
        f"limits ({live_risk.limits.max_daily_loss_pct}% / {live_risk.limits.max_drawdown_pct}%).",
        "Many combinations were tested; walk-forward results are the honest estimate, the in-sample best is "
        "optimistic. Backtests are not a guarantee of future results and this is not financial advice.",
        "News: the live bot uses the Forex Factory weekly calendar; backtests have no historical news filter yet "
        "(an NFP-day split is shown).",
    ])
    rep.heading("Engines compared (R multiples, sizing independent)")
    rep.table([{"strategy": r["strategy"], "symbol": r["symbol"], "combos": r["combos"], **_flat(r, "wf_oos"),
                **{k: v for k, v in _flat(r, "holdout").items() if k in ("holdout trades", "holdout pf_r",
                                                                        "holdout sum_r")},
                "chosen": "yes" if chosen[r["symbol"]] is r else ""} for r in rows])
    for s in symbols:
        curves = {strat: c for (strat, sym), c in oos_curves.items() if sym == s}
        if curves:
            rep.chart(line_figure(curves, f"{s}: walk-forward out-of-sample cumulative R by engine", "R"))
    rep.page_break()
    rep.heading("Holdout portfolio (owner risk settings)")
    rep.para(f"Symbols traded: {', '.join(trade_syms)}. Each engine runs separately and the trades are merged by "
             f"time (equity approximate).")
    add_performance(rep, hold_trades, 10_000.0, None)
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
        by_year = chosen[s]["oos_by_year"]
        if by_year:
            rep.table([{"OOS year": y, **v} for y, v in by_year.items()])
        rep.para(f"Max spread guard written to risk.yaml: {max_spread.get(s):g} points "
                 f"(p95 spread in the trading hours x 1.5).")
    rep.page_break()
    rep.heading("Walk-forward folds")
    rep.table(pd.DataFrame(folds).drop(columns=["params"]), max_rows=80)
    return rep.build()


def render_markdown(data_start, data_end, holdout_start, rows, chosen, passing, hold_m, criteria, verdict, pdf_path,
                    n_tasks) -> str:
    lines = ["# Research report: strategy lab", "",
             f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC by `python -m research.run_research`. Full report "
             f"with charts: [docs/research-report.pdf](research-report.pdf) (archived as `{pdf_path.name}` in "
             "`reports/research/`).", "",
             f"Data {data_start:%Y-%m-%d} -> {data_end:%Y-%m-%d}; holdout from {holdout_start:%Y-%m-%d}; "
             f"{n_tasks} backtests. Not financial advice.", "",
             f"**Verdict: {'meets' if verdict else 'does NOT meet'} the PRD success criteria.**", ""]
    lines += [f"- {'PASS' if v else 'FAIL'}: {k}" for k, v in criteria.items()]
    lines += ["", "| strategy | symbol | OOS trades | OOS PF (R) | OOS sum R | holdout trades | holdout sum R "
                  "| chosen |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        w, h = r["wf_oos"], r["holdout"]
        lines.append(f"| {r['strategy']} | {r['symbol']} | {w.get('trades', 0)} | {w.get('pf_r', '-')} | "
                     f"{w.get('sum_r', '-')} | {h.get('trades', 0)} | {h.get('sum_r', '-')} | "
                     f"{'yes' if chosen[r['symbol']] is r else ''} |")
    lines += ["", f"Holdout portfolio: {hold_m.get('trades', 0)} trades, profit factor {hold_m.get('profit_factor')}, "
                  f"net {hold_m.get('net_profit')}, max drawdown {hold_m.get('max_drawdown_pct')}%.",
              f"Symbols that hold up out of sample: {', '.join(passing) or 'none'}."]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
