# Research report: quiet-range engine on Exness demo data

Generated 2026-10-18 15:51 UTC by `python -m research.run_research`. Data 2023-01-01 → 2026-10-16 (M1 + M5, Exness-MT5Trial9, Standard account: no commission; slippage {'EURUSD': 2, 'GBPUSD': 3, 'USDJPY': 3, 'BTCUSD': 300} points; swaps from symbol specs). Holdout (never used for choices): 2025-10-16 → 2026-10-16.

Not investment advice: these are backtest statistics on past data, with the limits of any backtest (M1-bar exit resolution, modelled slippage, no requotes).

## Success criteria (PRD)

- ❌ profit factor >= 1.3 (holdout, after costs)
- ✅ max drawdown <= 15% (holdout)
- ✅ Monte Carlo 95th pct drawdown <= 15%
- ❌ every out-of-sample year profitable

**Verdict: does NOT meet the PRD success criteria.** Run Watch mode only (paper signals) and keep researching before Approve/Auto.

## Holdout portfolio (owner risk settings)

Symbols traded: EURUSD, GBPUSD, USDJPY, BTCUSD · risk 0.5% per trade · daily loss limit 2.0% · max drawdown 10.0%

| trades | win_rate | profit_factor | expectancy | avg_r | net_profit | return_pct | max_drawdown_pct | swap |
|---|---|---|---|---|---|---|---|---|
| 40 | 0.225 | 0.378123 | -25.39575 | -0.4816 | -1015.83 | -10.1583 | 10.1583 | 0.0 |

Full period (in-sample + holdout) for reference:

| trades | win_rate | profit_factor | avg_r | net_profit | return_pct | max_drawdown_pct |
|---|---|---|---|---|---|---|
| 55 | 0.290909 | 0.585695 | -0.278473 | -847.06 | -8.4706 | 10.029253 |

### Monte Carlo (holdout trades, 5000 reshuffles / bootstraps)

| trades | runs | max_dd_pct_p50 | max_dd_pct_p95 | max_dd_pct_p99 | return_pct_p05 | return_pct_p50 | profit_factor_p05 | profit_factor_p50 | prob_loss |
|---|---|---|---|---|---|---|---|---|---|
| 40 | 5000 | 10.722 | 12.578 | 13.321 | -16.068 | -10.371 | 0.142 | 0.365 | 0.9962 |

### Stress (holdout)

| scenario | trades | net_profit | profit_factor | max_drawdown_pct |
|---|---|---|---|---|
| spread x1.5 | 26 | -1000.12 | 0.151959 | 10.0012 |
| spread x2 | 28 | -1008.39 | 0.135394 | 10.0839 |
| rollover spread x3 | 40 | -1015.83 | 0.378123 | 10.1583 |

### NFP days vs other days (holdout)

| days | trades | win_rate | net_profit | profit_factor |
|---|---|---|---|---|
| news_days | 3 | 0.333333 | -52.98 | 0.355004 |
| other_days | 37 | 0.216216 | -962.85 | 0.379347 |

## Per symbol (R multiples; sizing-independent)

### EURUSD (kept: no)

Params: `{"entry.bb_std": 1.5, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "03:30"}`

| period | trades | win_rate | pf_r | avg_r | sum_r |
|---|---|---|---|---|---|
| in-sample | 64 | 0.312 | 0.59 | -0.278 | -17.77 |
| walk-forward OOS | 15 | 0.333 | 0.309 | -0.454 | -6.81 |
| holdout | 0 |  |  |  |  |

Walk-forward OOS by year:

| year | trades | win_rate | pf_r | avg_r | sum_r |
|---|---|---|---|---|---|
| 2024 | 7 | 0.286 | 0.482 | -0.339 | -2.37 |
| 2025 | 8 | 0.375 | 0.158 | -0.555 | -4.44 |

### GBPUSD (kept: no)

Params: `{"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "22:30"}`

| period | trades | win_rate | pf_r | avg_r | sum_r |
|---|---|---|---|---|---|
| in-sample | 70 | 0.4 | 0.633 | -0.179 | -12.54 |
| walk-forward OOS | 58 | 0.397 | 0.536 | -0.188 | -10.92 |
| holdout | 9 | 0.111 | 0.142 | -0.582 | -5.24 |

Walk-forward OOS by year:

| year | trades | win_rate | pf_r | avg_r | sum_r |
|---|---|---|---|---|---|
| 2024 | 36 | 0.444 | 0.689 | -0.105 | -3.79 |
| 2025 | 22 | 0.318 | 0.372 | -0.324 | -7.13 |

### USDJPY (kept: no)

Params: `{"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.5, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 50, "window_start_utc": "19:00"}`

| period | trades | win_rate | pf_r | avg_r | sum_r |
|---|---|---|---|---|---|
| in-sample | 106 | 0.33 | 0.816 | -0.119 | -12.64 |
| walk-forward OOS | 45 | 0.244 | 0.623 | -0.281 | -12.64 |
| holdout | 3 | 0.0 | 0.0 | -1.118 | -3.35 |

Walk-forward OOS by year:

| year | trades | win_rate | pf_r | avg_r | sum_r |
|---|---|---|---|---|---|
| 2024 | 17 | 0.235 | 0.45 | -0.455 | -7.74 |
| 2025 | 28 | 0.25 | 0.748 | -0.175 | -4.91 |

### BTCUSD (kept: no)

Params: `{"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.5, "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70, "exit.sl_atr_mult": 2.0, "exit.tp": "mid", "vol_filter.max_percentile": 80, "window_start_utc": "04:00"}`

| period | trades | win_rate | pf_r | avg_r | sum_r |
|---|---|---|---|---|---|
| in-sample | 75 | 0.373 | 0.559 | -0.26 | -19.52 |
| walk-forward OOS | 40 | 0.425 | 0.813 | -0.101 | -4.02 |
| holdout | 0 |  |  |  |  |

Walk-forward OOS by year:

| year | trades | win_rate | pf_r | avg_r | sum_r |
|---|---|---|---|---|---|
| 2024 | 11 | 0.455 | 1.125 | 0.062 | 0.69 |
| 2025 | 29 | 0.414 | 0.705 | -0.162 | -4.71 |

## Candidate windows (in-sample, top 5)

**EURUSD**

| window_start_utc | minutes | days | median_m5_range_pts | median_spread_pts | p95_spread_pts | cost_ratio | score |
|---|---|---|---|---|---|---|---|
| 23:00 | 60 | 725 | 15.0 | 10.0 | 40.0 | 0.667 | 25.005 |
| 03:30 | 60 | 725 | 17.0 | 9.0 | 10.0 | 0.529 | 25.993 |
| 04:00 | 60 | 725 | 17.0 | 9.0 | 10.0 | 0.529 | 25.993 |
| 22:30 | 60 | 725 | 14.0 | 12.0 | 59.0 | 0.857 | 25.998 |
| 20:30 | 60 | 825 | 17.0 | 10.0 | 70.0 | 0.588 | 26.996000000000002 |

**GBPUSD**

| window_start_utc | minutes | days | median_m5_range_pts | median_spread_pts | p95_spread_pts | cost_ratio | score |
|---|---|---|---|---|---|---|---|
| 23:00 | 60 | 725 | 19.0 | 12.0 | 40.0 | 0.632 | 31.008000000000003 |
| 22:30 | 60 | 725 | 19.0 | 12.0 | 119.0 | 0.632 | 31.008000000000003 |
| 04:00 | 60 | 725 | 22.0 | 10.0 | 12.0 | 0.455 | 32.010000000000005 |
| 03:30 | 60 | 725 | 23.0 | 10.0 | 12.0 | 0.435 | 33.005 |
| 04:30 | 60 | 725 | 24.0 | 10.0 | 12.0 | 0.417 | 34.008 |

**USDJPY**

| window_start_utc | minutes | days | median_m5_range_pts | median_spread_pts | p95_spread_pts | cost_ratio | score |
|---|---|---|---|---|---|---|---|
| 20:00 | 60 | 725 | 35.0 | 11.0 | 69.0 | 0.314 | 45.99 |
| 19:30 | 60 | 725 | 35.0 | 11.0 | 43.0 | 0.314 | 45.99 |
| 19:00 | 60 | 725 | 36.0 | 10.0 | 11.0 | 0.278 | 46.008 |
| 18:30 | 60 | 725 | 38.0 | 10.0 | 11.0 | 0.263 | 47.994 |
| 18:00 | 60 | 725 | 41.0 | 10.0 | 11.0 | 0.244 | 51.004 |

**BTCUSD**

| window_start_utc | minutes | days | median_m5_range_pts | median_spread_pts | p95_spread_pts | cost_ratio | score |
|---|---|---|---|---|---|---|---|
| 04:30 | 60 | 1020 | 6731.0 | 2380.0 | 5099.0 | 0.354 | 9113.774000000001 |
| 04:00 | 60 | 1020 | 6814.0 | 2385.0 | 5135.3 | 0.35 | 9198.900000000001 |
| 05:00 | 60 | 1020 | 6833.5 | 2374.0 | 5060.1 | 0.347 | 9204.7245 |
| 05:30 | 60 | 1020 | 7012.5 | 2374.0 | 5044.0 | 0.339 | 9389.7375 |
| 03:30 | 60 | 1020 | 7028.0 | 2388.0 | 5136.6 | 0.34 | 9417.52 |

## Max spread guards written to risk.yaml

p95 spread inside the chosen window (in-sample) × 1.5, in points:

| symbol | max_spread_points |
|---|---|
| EURUSD | 15.0 |
| GBPUSD | 179.0 |
| USDJPY | 17.0 |
| BTCUSD | 7704.0 |

## Walk-forward folds

Train 12 months / test 3 months, rolling; full table in `research/reports/walkforward_folds.csv`.

| symbol | train | test | params | train_pf_r | test_trades |
|---|---|---|---|---|---|
| EURUSD | 2023-01-26..2024-01-26 | 2024-01-26..2024-04-26 | {"entry.bb_std": 1.5, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 50, "window_start_utc": "03:30"} | 0.59 | 0 |
| EURUSD | 2023-04-26..2024-04-26 | 2024-04-26..2024-07-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.5, "entry.rsi_buy_below": 40, "entry.rsi_sell_above": 60, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "04:00"} | 0.885 | 0 |
| EURUSD | 2023-07-26..2024-07-26 | 2024-07-26..2024-10-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 2.0, "exit.tp": "mid", "vol_filter.max_percentile": 80, "window_start_utc": "03:30"} | 0.576 | 0 |
| EURUSD | 2023-10-26..2024-10-26 | 2024-10-26..2025-01-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.5, "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "03:30"} | 0.24 | 9 |
| EURUSD | 2024-01-26..2025-01-26 | 2025-01-26..2025-04-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.15, "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "03:30"} | 0.371 | 6 |
| EURUSD | 2024-04-26..2025-04-26 | 2025-04-26..2025-07-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.5, "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "03:30"} | 0.34 | 0 |
| GBPUSD | 2023-01-26..2024-01-26 | 2024-01-26..2024-04-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.15, "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "04:00"} | 0.599 | 4 |
| GBPUSD | 2023-04-26..2024-04-26 | 2024-04-26..2024-07-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 50, "window_start_utc": "22:30"} | 0.724 | 5 |
| GBPUSD | 2023-07-26..2024-07-26 | 2024-07-26..2024-10-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 50, "window_start_utc": "22:30"} | 0.939 | 10 |
| GBPUSD | 2023-10-26..2024-10-26 | 2024-10-26..2025-01-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "22:30"} | 0.723 | 20 |
| GBPUSD | 2024-01-26..2025-01-26 | 2025-01-26..2025-04-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "22:30"} | 0.797 | 11 |
| GBPUSD | 2024-04-26..2025-04-26 | 2025-04-26..2025-07-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "22:30"} | 0.641 | 8 |
| USDJPY | 2023-01-26..2024-01-26 | 2024-01-26..2024-04-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "19:00"} | 1.084 | 11 |
| USDJPY | 2023-04-26..2024-04-26 | 2024-04-26..2024-07-26 | {"entry.bb_std": 1.5, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.5, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "19:00"} | 0.712 | 0 |
| USDJPY | 2023-07-26..2024-07-26 | 2024-07-26..2024-10-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.5, "entry.rsi_buy_below": 40, "entry.rsi_sell_above": 60, "exit.sl_atr_mult": 1.0, "exit.tp": "mid", "vol_filter.max_percentile": 50, "window_start_utc": "19:00"} | 0.873 | 0 |
| USDJPY | 2023-10-26..2024-10-26 | 2024-10-26..2025-01-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.5, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 50, "window_start_utc": "19:00"} | 0.856 | 8 |
| USDJPY | 2024-01-26..2025-01-26 | 2025-01-26..2025-04-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.5, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 50, "window_start_utc": "19:00"} | 0.896 | 10 |
| USDJPY | 2024-04-26..2025-04-26 | 2025-04-26..2025-07-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 50, "window_start_utc": "19:00"} | 1.475 | 16 |
| BTCUSD | 2023-01-26..2024-01-26 | 2024-01-26..2024-04-26 | {"entry.bb_std": 2.0, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.15, "exit.sl_atr_mult": 1.0, "exit.tp": "opposite", "vol_filter.max_percentile": 80, "window_start_utc": "04:30"} | 0.368 | 0 |
| BTCUSD | 2023-04-26..2024-04-26 | 2024-04-26..2024-07-26 | {"entry.bb_std": 1.5, "entry.confirm": "bollinger", "entry.edge_tolerance_atr": 0.5, "exit.sl_atr_mult": 2.0, "exit.tp": "opposite", "vol_filter.max_percentile": 50, "window_start_utc": "04:00"} | 0.408 | 0 |
| BTCUSD | 2023-07-26..2024-07-26 | 2024-07-26..2024-10-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.5, "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70, "exit.sl_atr_mult": 2.0, "exit.tp": "mid", "vol_filter.max_percentile": 80, "window_start_utc": "04:00"} | 0.25 | 5 |
| BTCUSD | 2023-10-26..2024-10-26 | 2024-10-26..2025-01-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.5, "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70, "exit.sl_atr_mult": 2.0, "exit.tp": "mid", "vol_filter.max_percentile": 80, "window_start_utc": "04:00"} | 0.286 | 9 |
| BTCUSD | 2024-01-26..2025-01-26 | 2025-01-26..2025-04-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.5, "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70, "exit.sl_atr_mult": 2.0, "exit.tp": "mid", "vol_filter.max_percentile": 80, "window_start_utc": "04:00"} | 0.644 | 20 |
| BTCUSD | 2024-04-26..2025-04-26 | 2025-04-26..2025-07-26 | {"entry.confirm": "rsi", "entry.edge_tolerance_atr": 0.5, "entry.rsi_buy_below": 30, "entry.rsi_sell_above": 70, "exit.sl_atr_mult": 2.0, "exit.tp": "mid", "vol_filter.max_percentile": 80, "window_start_utc": "04:00"} | 0.907 | 6 |

## Benchmark: Forex Fury

No verified Myfxbook profit factor/drawdown could be retrieved automatically. Public figures are vendor/affiliate claims only (~93% win rate, drawdown typically 7-10%): https://newyorkcityservers.com/blog/forex-fury-review , https://newyorkcityservers.com/blog/best-forex-low-drawdown-eas-for-trading-in-2026 . A high win rate with a small TP and wide SL says little about profit factor; compare PF and max drawdown from their verified Myfxbook page by hand.

## Next research ideas

- Costs: GBPUSD's best window (22:30 UTC) needs a 179-point spread guard; tight quiet-hour ranges make spread a large share of the stop. Re-run with a Raw Spread/Zero account's specs and commission (`--commission`).
- Trade count: 55 trades in 3.8 years across 4 symbols is too few to tune 7 parameters reliably; widen the window search (all 30-minute starts, 30-120 minute windows) or add symbols.
- Exits: SL at 1 ATR beyond the range was chosen almost everywhere; test break-even/trailing (already supported: `management.*`) and a time stop shorter than the window.
- Engine: the PRD's follow-up trend/breakout engine plugs into the same interface (`bot/strategies/base.py`).

## Not done here

- News: only approximate NFP days (first Friday); add a historical high-impact calendar to `config/news.csv` for a full news stress test.
