# Research report: strategy lab (scalp_btc: scalp_reversion, scalp_breakout on BTCUSD)

Generated 2026-11-07 12:32 UTC by `python -m research.run_research`. Full report with charts: [docs/research-report-scalp_btc.pdf](research-report-scalp_btc.pdf) (archived as `research_scalp_btc_20261107_1211.pdf` in `reports/research/`).

Data 2023-01-01 -> 2026-10-16; holdout from 2025-10-16; 200 backtests. Not financial advice.

Holdout from 2025-10-16 evaluated 1 time(s) (every analysis counts, cached re-runs included): after the first look it is validation, not out-of-sample; the walk-forward table is the estimate, the forward test the proof. Other holdout windows: 2025-10 x6, 2025-10:scalp x1, 2025-10:trend x2.

**Verdict: does NOT meet the PRD success criteria.**

- FAIL: profit factor >= 1.3 (holdout, after costs)
- FAIL: max drawdown <= 15% (holdout)
- FAIL: Monte Carlo 95th pct drawdown <= 15%
- FAIL: every out-of-sample year profitable

| strategy | symbol | OOS trades | OOS PF (R) | OOS sum R | holdout trades | holdout sum R | verdict | OOS t | p best-of-N | chosen |
|---|---|---|---|---|---|---|---|---|---|---|
| scalp_reversion | BTCUSD | 191 | 0.795 | -28.7 | 81 | -1.88 | FAILED out of sample | -1.33 | 1.0 |  |
| scalp_breakout | BTCUSD | 777 | 0.846 | -60.53 | 548 | 6.45 | FAILED out of sample | -2.13 | 1.0 | yes |

Holdout portfolio: 0 trades, profit factor None, net None, max drawdown None%.
Symbols that hold up out of sample: none.

News blackout in the walk-forward figures: history.csv (144 scheduled high-impact events: NFP, FOMC, ECB, BoE; approximate, a lower bound of the live calendar).

slippage {'XAUUSD': 30, 'GBPUSD': 3, 'EURUSD': 2, 'USDJPY': 3, 'BTCUSD': 300, 'ETHUSD': 27, 'LTCUSD': 15, 'XRPUSD': 40} points (lab assumption; run scripts/export_execution.py after live trades to replace it with the broker's measured fills).

Risk used for the holdout portfolio: 6 trades per pair per day (research assumption, --trades-per-day).
- BTCUSD: max spread guard 7650 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
