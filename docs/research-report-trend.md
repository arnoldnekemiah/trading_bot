# Research report: strategy lab (trend: trend_pullback on XAUUSD, GBPUSD, EURUSD, USDJPY)

Generated 2026-11-05 13:10 UTC by `python -m research.run_research`. Full report with charts: [docs/research-report-trend.pdf](research-report-trend.pdf) (archived as `research_trend_20261105_1305.pdf` in `reports/research/`).

Data 2023-01-02 -> 2026-10-16; holdout from 2025-10-16; 96 backtests. Not financial advice.

Holdout from 2025-10-16 evaluated 2 time(s) (every analysis counts, cached re-runs included): after the first look it is validation, not out-of-sample; the walk-forward table is the estimate, the forward test the proof. Other holdout windows: 2025-10 x6, 2025-10:scalp x1.

**Verdict: does NOT meet the PRD success criteria.**

- FAIL: profit factor >= 1.3 (holdout, after costs)
- FAIL: max drawdown <= 15% (holdout)
- FAIL: Monte Carlo 95th pct drawdown <= 15%
- FAIL: every out-of-sample year profitable

| strategy | symbol | OOS trades | OOS PF (R) | OOS sum R | holdout trades | holdout sum R | verdict | OOS t | p best-of-N | chosen |
|---|---|---|---|---|---|---|---|---|---|---|
| trend_pullback | XAUUSD | 261 | 0.891 | -19.17 | 168 | 31.17 | FAILED out of sample | -0.85 | 1.0 | yes |
| trend_pullback | GBPUSD | 242 | 0.94 | -10.15 | 177 | -40.91 | FAILED out of sample | -0.41 | 1.0 | yes |
| trend_pullback | EURUSD | 250 | 0.838 | -28.04 | 166 | -11.9 | FAILED out of sample | -1.19 | 1.0 | yes |
| trend_pullback | USDJPY | 260 | 0.977 | -4.24 | 175 | -48.05 | FAILED out of sample | -0.16 | 1.0 | yes |

Holdout portfolio: 0 trades, profit factor None, net None, max drawdown None%.
Symbols that hold up out of sample: none.

News blackout in the walk-forward figures: history.csv (144 scheduled high-impact events: NFP, FOMC, ECB, BoE; approximate, a lower bound of the live calendar).

slippage {'XAUUSD': 30, 'GBPUSD': 3, 'EURUSD': 2, 'USDJPY': 3, 'BTCUSD': 300, 'ETHUSD': 27, 'LTCUSD': 15, 'XRPUSD': 40} points (lab assumption; run scripts/export_execution.py after live trades to replace it with the broker's measured fills).

Risk used for the holdout portfolio: the owner's limits from config/risk.yaml.
- XAUUSD: max spread guard 300 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- GBPUSD: max spread guard 60 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- EURUSD: max spread guard 60 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- USDJPY: max spread guard 65 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
