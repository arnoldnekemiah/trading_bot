# Research report: strategy lab (scalp: scalp_reversion on XAUUSD)

Generated 2026-11-02 20:52 UTC by `python -m research.run_research`. Full report with charts: [docs/research-report-scalp.pdf](research-report-scalp.pdf) (archived as `research_scalp_20261102_1953.pdf` in `reports/research/`).

Data 2023-01-02 -> 2026-10-16; holdout from 2025-10-16; 64 backtests. Not financial advice.

Holdout from 2025-10-16 evaluated 1 time(s): after the first look it is validation, not out-of-sample; the walk-forward table is the estimate, the forward test the proof. Earlier holdouts: 2025-10-16 x1, 2025-10-19 x4.

**Verdict: does NOT meet the PRD success criteria.**

- FAIL: profit factor >= 1.3 (holdout, after costs)
- FAIL: max drawdown <= 15% (holdout)
- FAIL: Monte Carlo 95th pct drawdown <= 15%
- FAIL: every out-of-sample year profitable

| strategy | symbol | OOS trades | OOS PF (R) | OOS sum R | holdout trades | holdout sum R | chosen |
|---|---|---|---|---|---|---|---|
| scalp_reversion | XAUUSD | 438 | 0.64 | -119.26 | 163 | 3.51 | yes |

Holdout portfolio: 0 trades, profit factor None, net None, max drawdown None%.
Symbols that hold up out of sample: none.

Risk used for the holdout portfolio: 6 trades per pair per day (research assumption, --trades-per-day).
- XAUUSD: max spread guard 300 points (p95 spread in the trading hours x 1.5): suggested; not written (run with --write-config)
