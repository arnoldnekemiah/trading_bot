# Research report: strategy lab

Generated 2026-11-05 11:54 UTC by `python -m research.run_research`. Full report with charts: [docs/research-report.pdf](research-report.pdf) (archived as `research_20261105_1151.pdf` in `reports/research/`).

Data 2023-01-02 -> 2026-10-16; holdout from 2025-10-16; 6128 backtests. Not financial advice.

Holdout from 2025-10-16 evaluated 6 time(s) (every analysis counts, cached re-runs included): after the first look it is validation, not out-of-sample; the walk-forward table is the estimate, the forward test the proof. Other holdout windows: 2025-10:scalp x1.

**Verdict: does NOT meet the PRD success criteria.**

- FAIL: profit factor >= 1.3 (holdout, after costs)
- PASS: max drawdown <= 15% (holdout)
- PASS: Monte Carlo 95th pct drawdown <= 15%
- PASS: every out-of-sample year profitable

| strategy | symbol | OOS trades | OOS PF (R) | OOS sum R | holdout trades | holdout sum R | verdict | OOS t | p best-of-N | chosen |
|---|---|---|---|---|---|---|---|---|---|---|
| order_block | XAUUSD | 56 | 1.038 | 1.2 | 21 | 10.71 | not better than chance | 0.12 | 1.0 |  |
| supply_demand | XAUUSD | 28 | 0.631 | -7.45 | 19 | 1.76 | FAILED out of sample | -1.04 | 1.0 |  |
| session_breakout | XAUUSD | 109 | 1.095 | 5.75 | 12 | 5.94 | not better than chance | 0.45 | 1.0 | yes |
| quiet_range | XAUUSD | 77 | 0.352 | -15.14 | 18 | -3.87 | FAILED out of sample | -3.4 | 1.0 |  |
| order_block | GBPUSD | 38 | 0.898 | -2.29 | 35 | -5.1 | FAILED out of sample | -0.3 | 1.0 | yes |
| supply_demand | GBPUSD | 62 | 0.681 | -12.75 | 15 | 1.02 | FAILED out of sample | -1.41 | 1.0 |  |
| session_breakout | GBPUSD | 174 | 0.894 | -10.11 | 75 | -13.14 | FAILED out of sample | -0.71 | 1.0 |  |
| quiet_range | GBPUSD | 132 | 0.455 | -30.42 | 66 | -27.35 | FAILED out of sample | -3.72 | 1.0 |  |
| order_block | EURUSD | 35 | 0.866 | -3.02 | 25 | -6.63 | FAILED out of sample | -0.39 | 1.0 |  |
| supply_demand | EURUSD | 81 | 0.801 | -10.75 | 17 | -11.46 | FAILED out of sample | -0.88 | 1.0 |  |
| session_breakout | EURUSD | 181 | 0.894 | -11.54 | 69 | 7.04 | FAILED out of sample | -0.69 | 1.0 |  |
| quiet_range | EURUSD | 182 | 0.342 | -55.03 | 107 | -26.35 | FAILED out of sample | -5.83 | 1.0 |  |
| order_block | USDJPY | 34 | 0.835 | -3.35 | 26 | -1.1 | FAILED out of sample | -0.41 | 1.0 |  |
| supply_demand | USDJPY | 53 | 0.924 | -2.86 | 23 | -12.61 | FAILED out of sample | -0.25 | 1.0 |  |
| session_breakout | USDJPY | 71 | 0.932 | -2.64 | 64 | 0.93 | FAILED out of sample | -0.28 | 1.0 |  |
| quiet_range | USDJPY | 121 | 0.371 | -49.53 | 15 | 1.99 | FAILED out of sample | -4.81 | 1.0 |  |
| volume_profile | XAUUSD | 39 | 0.812 | -4.24 | 11 | 8.68 | FAILED out of sample | -0.6 | 1.0 |  |
| volume_profile | GBPUSD | 27 | 0.887 | -1.65 | 13 | 0.53 | FAILED out of sample | -0.28 | 1.0 |  |
| volume_profile | EURUSD | 37 | 1.226 | 4.58 | 16 | -9.64 | FAILED the holdout | 0.54 | 1.0 | yes |
| volume_profile | USDJPY | 32 | 1.316 | 5.14 | 11 | -1.13 | FAILED the holdout | 0.64 | 1.0 | yes |
| order_block | BTCUSD | 62 | 0.715 | -12.5 | 26 | 7.1 | FAILED out of sample | -1.2 | 1.0 |  |
| supply_demand | BTCUSD | 43 | 1.087 | 2.57 | 59 | 3.66 | not better than chance | 0.24 | 1.0 | yes |
| session_breakout | BTCUSD | 82 | 0.9 | -4.62 | 35 | -6.03 | FAILED out of sample | -0.46 | 1.0 |  |
| volume_profile | BTCUSD | 50 | 1.065 | 1.88 | 29 | -17.12 | FAILED the holdout | 0.2 | 1.0 |  |

Holdout portfolio: 71 trades, profit factor 1.16883, net 356.03, max drawdown 6.619061%.
Symbols that hold up out of sample: BTCUSD, XAUUSD.

Chosen engines' walk-forward trades merged under the live rules: merged: 152 trades +8.3R; live rules (pair): 152 trades +8.3R; live rules + news blackout: 152 trades +8.3R.

News blackout in the walk-forward figures: history.csv (144 scheduled high-impact events: NFP, FOMC, ECB, BoE; approximate, a lower bound of the live calendar).

slippage {'XAUUSD': 30, 'GBPUSD': 3, 'EURUSD': 2, 'USDJPY': 3, 'BTCUSD': 300, 'ETHUSD': 27, 'LTCUSD': 15, 'XRPUSD': 40} points (lab assumption; run scripts/export_execution.py after live trades to replace it with the broker's measured fills).

Risk used for the holdout portfolio: the owner's limits from config/risk.yaml.
- BTCUSD: max spread guard 7611 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- EURUSD: max spread guard 15 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- GBPUSD: max spread guard 18 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- USDJPY: max spread guard 17 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- XAUUSD: max spread guard 300 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
