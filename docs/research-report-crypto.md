# Research report: strategy lab (ETHUSD, LTCUSD, XRPUSD)

Generated 2026-11-01 19:46 UTC by `python -m research.run_research`. Full report with charts: [docs/research-report-crypto.pdf](research-report-crypto.pdf) (archived as `research_20261101_1700.pdf` in `reports/research/`).

Data 2023-01-01 -> 2026-10-16; holdout from 2025-10-16; 3600 backtests. Not financial advice.

Holdout from 2025-10-16 evaluated 2 time(s): after the first look it is validation, not out-of-sample; the walk-forward table is the estimate, the forward test the proof. Earlier holdouts: 2025-10-19 x4.

**Verdict: does NOT meet the PRD success criteria.**

- FAIL: profit factor >= 1.3 (holdout, after costs)
- FAIL: max drawdown <= 15% (holdout)
- FAIL: Monte Carlo 95th pct drawdown <= 15%
- FAIL: every out-of-sample year profitable

| strategy | symbol | OOS trades | OOS PF (R) | OOS sum R | holdout trades | holdout sum R | chosen |
|---|---|---|---|---|---|---|---|
| order_block | ETHUSD | 52 | 0.752 | -8.95 | 17 | -7.65 |  |
| supply_demand | ETHUSD | 33 | 0.439 | -14.01 | 23 | -2.1 |  |
| session_breakout | ETHUSD | 50 | 0.991 | -0.24 | 24 | -10.28 | yes |
| volume_profile | ETHUSD | 57 | 0.893 | -3.55 | 25 | -2.95 |  |
| order_block | LTCUSD | 36 | 0.038 | -33.12 | 8 | -6.2 |  |
| supply_demand | LTCUSD | 34 | 0.118 | -27.56 | 27 | -26.53 |  |
| session_breakout | LTCUSD | 73 | 0.119 | -46.14 | 0 | - |  |
| volume_profile | LTCUSD | 34 | 0.259 | -20.13 | 3 | -2.65 | yes |
| order_block | XRPUSD | 55 | 0.713 | -11.02 | 16 | -12.15 |  |
| supply_demand | XRPUSD | 39 | 1.237 | 5.25 | 26 | -20.14 | yes |
| session_breakout | XRPUSD | 71 | 0.672 | -13.4 | 17 | -5.65 |  |
| volume_profile | XRPUSD | 33 | 0.458 | -11.57 | 5 | -4.12 |  |

Holdout portfolio: 0 trades, profit factor None, net None, max drawdown None%.
Symbols that hold up out of sample: none.

Risk used for the holdout portfolio: ETHUSD: owner max spread not set; lab suggestion 902 pts used for the holdout; LTCUSD: owner max spread not set; lab suggestion 225 pts used for the holdout; XRPUSD: owner max spread not set; lab suggestion 1001 pts used for the holdout.
- ETHUSD: max spread guard 902 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- LTCUSD: max spread guard 225 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- XRPUSD: max spread guard 1001 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
