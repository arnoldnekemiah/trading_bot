# Research report: strategy lab

Generated 2026-10-20 18:49 UTC by `python -m research.run_research`. Full report with charts: [docs/research-report.pdf](research-report.pdf) (archived as `research_20261020_1848.pdf` in `reports/research/`).

Data 2023-01-02 -> 2026-10-16; holdout from 2025-10-16; 4160 backtests. Not financial advice.

Holdout from 2025-10-16 evaluated 1 time(s): after the first look it is validation, not out-of-sample; the walk-forward table is the estimate, the forward test the proof. Earlier holdouts: 2025-10-19 x4.

**Verdict: meets the PRD success criteria.**

- PASS: profit factor >= 1.3 (holdout, after costs)
- PASS: max drawdown <= 15% (holdout)
- PASS: Monte Carlo 95th pct drawdown <= 15%
- PASS: every out-of-sample year profitable

| strategy | symbol | OOS trades | OOS PF (R) | OOS sum R | holdout trades | holdout sum R | chosen |
|---|---|---|---|---|---|---|---|
| order_block | XAUUSD | 56 | 1.038 | 1.2 | 13 | 6.1 |  |
| supply_demand | XAUUSD | 28 | 0.631 | -7.45 | 10 | 4.1 |  |
| session_breakout | XAUUSD | 109 | 1.095 | 5.75 | 12 | 10.44 | yes |
| quiet_range | XAUUSD | 77 | 0.352 | -15.14 | 18 | -3.87 |  |
| order_block | GBPUSD | 38 | 0.898 | -2.29 | 35 | 3.74 | yes |
| supply_demand | GBPUSD | 62 | 0.681 | -12.75 | 34 | -7.84 |  |
| session_breakout | GBPUSD | 174 | 0.894 | -10.11 | 84 | -8.44 |  |
| quiet_range | GBPUSD | 132 | 0.455 | -30.42 | 66 | -27.35 |  |
| order_block | EURUSD | 35 | 0.866 | -3.02 | 17 | -4.82 |  |
| supply_demand | EURUSD | 81 | 0.801 | -10.75 | 17 | -11.46 |  |
| session_breakout | EURUSD | 181 | 0.894 | -11.54 | 76 | 4.95 | yes |
| quiet_range | EURUSD | 182 | 0.342 | -55.03 | 107 | -26.35 |  |
| order_block | USDJPY | 34 | 0.835 | -3.35 | 15 | -4.1 |  |
| supply_demand | USDJPY | 53 | 0.924 | -2.86 | 23 | -12.61 |  |
| session_breakout | USDJPY | 71 | 0.932 | -2.64 | 81 | -3.9 | yes |
| quiet_range | USDJPY | 121 | 0.371 | -49.53 | 15 | 1.99 |  |

Holdout portfolio: 12 trades, profit factor 4.357242, net 483.51, max drawdown 0.489075%.
Symbols that hold up out of sample: XAUUSD.

Risk used for the holdout portfolio: the owner's limits from config/risk.yaml.
- EURUSD: max spread guard 15 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- GBPUSD: max spread guard 18 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- USDJPY: max spread guard 17 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
- XAUUSD: max spread guard 300 points (p95 spread in the trading hours x 1.5): written to config/risk.yaml
