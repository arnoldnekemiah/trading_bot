# Research report: strategy lab

Generated 2026-10-19 12:50 UTC by `python -m research.run_research`. Full report with charts: [docs/research-report.pdf](research-report.pdf) (archived as `research_20261019_1153.pdf` in `reports/research/`).

Data 2023-01-02 -> 2026-10-19; holdout from 2025-10-19; 720 backtests. Not financial advice.

**Verdict: does NOT meet the PRD success criteria.**

- PASS: profit factor >= 1.3 (holdout, after costs)
- PASS: max drawdown <= 15% (holdout)
- PASS: Monte Carlo 95th pct drawdown <= 15%
- FAIL: every out-of-sample year profitable

| strategy | symbol | OOS trades | OOS PF (R) | OOS sum R | holdout trades | holdout sum R | chosen |
|---|---|---|---|---|---|---|---|
| order_block | XAUUSD | 57 | 1.123 | 4.11 | 13 | 6.1 | yes |
| supply_demand | XAUUSD | 42 | 0.587 | -12.38 | 24 | -6.33 |  |
| order_block | GBPUSD | 35 | 0.965 | -0.71 | 26 | -4.15 | yes |
| supply_demand | GBPUSD | 72 | 0.59 | -19.77 | 11 | -0.09 |  |

Holdout portfolio: 13 trades, profit factor 1.649174, net 202.75, max drawdown 2.464031%.
Symbols that hold up out of sample: XAUUSD.
