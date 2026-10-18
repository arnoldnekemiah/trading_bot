"""Run a backtest on exported data (or synthetic data for a smoke run).

    .venv/bin/python -m research.run_backtest --risk-pct 1.0 --start 2024-01-01 --end 2026-10-01 \
        [--commission 3.5] [--slippage 2] [--montecarlo] [--save "baseline v1"]
    .venv/bin/python -m research.run_backtest --synthetic --risk-pct 1.0    # plumbing check only

--risk-pct is required: it is a research sizing assumption, not the owner's live setting.
--save stores the run in Postgres for the dashboard's Backtest vs Live page (FR-23).
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta

from bot.adapters.mock import ManualClock, MockAdapter
from bot.config import get_settings, load_risk_config, load_strategy_config
from bot.strategies import STRATEGIES
from bot.synthetic import resample
from research.backtest.costs import CostModel
from research.backtest.engine import Backtester, SymbolData, research_risk_config
from research.data_io import load_bars, load_spec
from research.montecarlo import monte_carlo


def synthetic_data(symbols: list[str], days: int = 120) -> tuple[dict, dict]:
    end = datetime(2026, 10, 1, tzinfo=UTC)
    broker = MockAdapter(ManualClock(end), history_days=days, forward_days=0)
    broker.connect()
    data, specs = {}, {}
    for sym in symbols:
        name = f"{sym}m"
        m1 = broker.m1_bars(name)
        data[sym] = SymbolData(bars=resample(m1, 300), m1=m1)
        specs[sym] = broker.symbol_spec(name, sym)
    return data, specs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--strategy", default="quiet_range")
    ap.add_argument("--risk-pct", type=float, required=True)
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--equity", type=float, default=10_000)
    ap.add_argument("--commission", type=float, default=0.0, help="per lot per side, account currency")
    ap.add_argument("--slippage", type=float, default=0.0, help="points")
    ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--montecarlo", action="store_true")
    ap.add_argument("--save", metavar="NAME")
    args = ap.parse_args()

    cfg = load_strategy_config(args.strategy)
    risk = research_risk_config(load_risk_config(), args.risk_pct, cfg.symbols)
    if args.synthetic:
        data, specs = synthetic_data(cfg.symbols)
    else:
        data = {s: SymbolData(load_bars(s, "M5"), load_bars(s, "M1")) for s in cfg.symbols}
        specs = {s: load_spec(s) for s in cfg.symbols}
    start = datetime.fromisoformat(args.start).replace(tzinfo=UTC) if args.start else None
    end = datetime.fromisoformat(args.end).replace(tzinfo=UTC) if args.end else None
    if args.synthetic and start is None:
        start = min(d.bars.index[0] for d in data.values()).to_pydatetime() + timedelta(days=25)

    bt = Backtester(STRATEGIES[args.strategy], cfg, risk, specs,
                    CostModel(commission_per_lot_side=args.commission, slippage_points=args.slippage,
                              rollover_utc=risk.rollover_utc), starting_equity=args.equity)
    res = bt.run(data, start, end)
    m = {k: v for k, v in res.metrics.items() if not k.startswith("by_")}
    print(json.dumps(m, indent=2, default=str))
    print("skips:", dict(res.skips.most_common(8)))
    print("blocks:", dict(res.blocks.most_common(8)))
    if args.montecarlo and not res.trades.empty:
        net = res.trades["profit"] + res.trades["commission"] + res.trades["swap"]
        print("monte carlo:", json.dumps(monte_carlo(net.to_numpy(), args.equity), indent=2))
    if args.save:
        from db.repo import Repo

        repo = Repo(get_settings().database_url)
        run_id = repo.save_backtest(name=args.save, strategy=args.strategy, config_version=cfg.version,
                                    config=cfg.model_dump(), symbols=cfg.symbols,
                                    start=start or res.trades["open_time"].min(),
                                    end=end or res.trades["close_time"].max(), metrics=res.metrics,
                                    trades=res.trades, notes="synthetic data" if args.synthetic else None)
        print("saved backtest run", run_id)


if __name__ == "__main__":
    main()
