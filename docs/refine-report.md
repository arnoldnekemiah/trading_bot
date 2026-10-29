# Refine report: trade management and the bigger-trend filter

Generated 2026-10-28T19:27 UTC by `python -m research.refine`. Not financial advice.

Data 2023-01-02 -> 2026-10-16, the profiles' settings (active + patient), same code as the live bot. Rule fixed before the run: sum R and PF up, >= 60% of settings better, every year better, max drawdown at most 20% worse. The holdout year was seen by earlier lab runs, so year-by-year consistency stands in for a fresh test; the forward test (paper and live) is the proof.

## Adopted

| strategy | management | trend filter |
|---|---|---|
| order_block | none | none |
| session_breakout | none | H1 |
| supply_demand | none | none |
| volume_profile | none | none |

## How far trades went (baseline): the case for break-even / trailing

| strategy | trades | losers | losers_reached_0.5R | losers_reached_1R | winners_median_mfe_r | all_median_mfe_r |
|---|---|---|---|---|---|---|
| order_block | 2134 | 1358 | 0.4 | 0.22 | 1.89 | 0.87 |
| session_breakout | 2317 | 1372 | 0.38 | 0.16 | 1.97 | 0.85 |
| supply_demand | 799 | 553 | 0.47 | 0.25 | 3.02 | 0.89 |
| volume_profile | 556 | 299 | 0.32 | 0.1 | 1.51 | 0.73 |

## Trade management (against no management)

| group | management | sum R | PF | max DD R | improved | by year | verdict |
|---|---|---|---|---|---|---|---|
| all | BE 1R | +275.7 -> +82.9 | 1.081 -> 1.028 | 108.45 -> 139.74 | 10% | 2023:-46.2 2024:-59.7 2025:-57.2 2026:-29.6 | no: sum R +82.9 vs +275.7; PF 1.028 vs 1.081; only 10% of settings improve; not better in 2023, 2024, 2025, 2026; max DD 139.74R vs 108.45R |
| all | BE 0.75R | +275.7 -> +15.9 | 1.081 -> 1.006 | 108.45 -> 144.63 | 0% | 2023:-49.2 2024:-93.8 2025:-74.0 2026:-42.7 | no: sum R +15.9 vs +275.7; PF 1.006 vs 1.081; only 0% of settings improve; not better in 2023, 2024, 2025, 2026; max DD 144.63R vs 108.45R |
| all | trail 1.5 ATR after 1R | +275.7 -> +56.9 | 1.081 -> 1.019 | 108.45 -> 126.04 | 5% | 2023:-26.6 2024:-69.1 2025:-75.6 2026:-47.6 | no: sum R +56.9 vs +275.7; PF 1.019 vs 1.081; only 5% of settings improve; not better in 2023, 2024, 2025, 2026 |
| all | trail 2.5 ATR after 1R | +275.7 -> +139.2 | 1.081 -> 1.044 | 108.45 -> 124.01 | 20% | 2023:-26.9 2024:-31.9 2025:-28.6 2026:-49.1 | no: sum R +139.2 vs +275.7; PF 1.044 vs 1.081; only 20% of settings improve; not better in 2023, 2024, 2025, 2026 |
| all | BE 1R + trail 2 ATR after 1.5R | +275.7 -> +82.4 | 1.081 -> 1.028 | 108.45 -> 128.68 | 15% | 2023:-30.6 2024:-63.8 2025:-55.2 2026:-43.7 | no: sum R +82.4 vs +275.7; PF 1.028 vs 1.081; only 15% of settings improve; not better in 2023, 2024, 2025, 2026 |
| order_block | BE 1R | +115.8 -> +44.1 | 1.088 -> 1.04 | 75.24 -> 82.3 | 14% | 2023:-9.1 2024:-29.2 2025:-28.2 2026:-5.2 | no: sum R +44.1 vs +115.8; PF 1.04 vs 1.088; only 14% of settings improve; not better in 2023, 2024, 2025, 2026 |
| order_block | BE 0.75R | +115.8 -> +13.0 | 1.088 -> 1.013 | 75.24 -> 78.88 | 0% | 2023:-10.3 2024:-36.1 2025:-39.1 2026:-17.2 | no: sum R +13.0 vs +115.8; PF 1.013 vs 1.088; only 0% of settings improve; not better in 2023, 2024, 2025, 2026 |
| order_block | trail 1.5 ATR after 1R | +115.8 -> +30.7 | 1.088 -> 1.027 | 75.24 -> 72.92 | 14% | 2023:-12.4 2024:-31.1 2025:-24.6 2026:-17.1 | no: sum R +30.7 vs +115.8; PF 1.027 vs 1.088; only 14% of settings improve; not better in 2023, 2024, 2025, 2026 |
| order_block | trail 2.5 ATR after 1R | +115.8 -> +80.9 | 1.088 -> 1.066 | 75.24 -> 71.59 | 43% | 2023:-9.5 2024:-24.1 2025:+3.9 2026:-5.1 | no: sum R +80.9 vs +115.8; PF 1.066 vs 1.088; only 43% of settings improve; not better in 2023, 2024, 2026 |
| order_block | BE 1R + trail 2 ATR after 1.5R | +115.8 -> +59.9 | 1.088 -> 1.054 | 75.24 -> 73.91 | 29% | 2023:-1.4 2024:-31.9 2025:-11.5 2026:-11.2 | no: sum R +59.9 vs +115.8; PF 1.054 vs 1.088; only 29% of settings improve; not better in 2023, 2024, 2025, 2026 |
| session_breakout | BE 1R | +56.6 -> -11.4 | 1.044 -> 0.99 | 60.83 -> 55.43 | 0% | 2023:+1.0 2024:-19.0 2025:-18.8 2026:-31.2 | no: sum R -11.4 vs +56.6; PF 0.99 vs 1.044; only 0% of settings improve; not better in 2024, 2025, 2026 |
| session_breakout | BE 0.75R | +56.6 -> -39.0 | 1.044 -> 0.962 | 60.83 -> 73.3 | 0% | 2023:-0.5 2024:-27.9 2025:-29.8 2026:-37.4 | no: sum R -39.0 vs +56.6; PF 0.962 vs 1.044; only 0% of settings improve; not better in 2023, 2024, 2025, 2026; max DD 73.3R vs 60.83R |
| session_breakout | trail 1.5 ATR after 1R | +56.6 -> -10.5 | 1.044 -> 0.991 | 60.83 -> 55.69 | 0% | 2023:+14.6 2024:-31.0 2025:-19.1 2026:-31.5 | no: sum R -10.5 vs +56.6; PF 0.991 vs 1.044; only 0% of settings improve; not better in 2024, 2025, 2026 |
| session_breakout | trail 2.5 ATR after 1R | +56.6 -> -9.4 | 1.044 -> 0.992 | 60.83 -> 55.23 | 0% | 2023:+1.4 2024:-13.2 2025:-20.4 2026:-33.8 | no: sum R -9.4 vs +56.6; PF 0.992 vs 1.044; only 0% of settings improve; not better in 2024, 2025, 2026 |
| session_breakout | BE 1R + trail 2 ATR after 1.5R | +56.6 -> -10.9 | 1.044 -> 0.99 | 60.83 -> 52.75 | 0% | 2023:+5.9 2024:-20.8 2025:-18.8 2026:-33.9 | no: sum R -10.9 vs +56.6; PF 0.99 vs 1.044; only 0% of settings improve; not better in 2024, 2025, 2026 |
| supply_demand | BE 1R | +38.9 -> -3.8 | 1.071 -> 0.991 | 28.52 -> 37.13 | 0% | 2023:-24.6 2024:-10.4 2025:-13.8 2026:+6.1 | no: sum R -3.8 vs +38.9; PF 0.991 vs 1.071; only 0% of settings improve; not better in 2023, 2024, 2025; max DD 37.13R vs 28.52R |
| supply_demand | BE 0.75R | +38.9 -> +6.8 | 1.071 -> 1.017 | 28.52 -> 34.63 | 0% | 2023:-22.2 2024:-18.1 2025:-4.0 2026:+12.3 | no: sum R +6.8 vs +38.9; PF 1.017 vs 1.071; only 0% of settings improve; not better in 2023, 2024, 2025; max DD 34.63R vs 28.52R |
| supply_demand | trail 1.5 ATR after 1R | +38.9 -> -7.8 | 1.071 -> 0.983 | 28.52 -> 42.46 | 0% | 2023:-19.2 2024:-5.5 2025:-25.4 2026:+3.5 | no: sum R -7.8 vs +38.9; PF 0.983 vs 1.071; only 0% of settings improve; not better in 2023, 2024, 2025; max DD 42.46R vs 28.52R |
| supply_demand | trail 2.5 ATR after 1R | +38.9 -> +22.1 | 1.071 -> 1.045 | 28.52 -> 29.37 | 0% | 2023:-8.4 2024:+7.2 2025:-10.6 2026:-4.9 | no: sum R +22.1 vs +38.9; PF 1.045 vs 1.071; only 0% of settings improve; not better in 2023, 2025, 2026 |
| supply_demand | BE 1R + trail 2 ATR after 1.5R | +38.9 -> -18.3 | 1.071 -> 0.958 | 28.52 -> 51.39 | 0% | 2023:-24.9 2024:-12.0 2025:-23.9 2026:+3.8 | no: sum R -18.3 vs +38.9; PF 0.958 vs 1.071; only 0% of settings improve; not better in 2023, 2024, 2025; max DD 51.39R vs 28.52R |
| volume_profile | BE 1R | +64.5 -> +54.0 | 1.243 -> 1.22 | 19.58 -> 20.3 | 20% | 2023:-13.6 2024:-1.2 2025:+3.6 2026:+0.7 | no: sum R +54.0 vs +64.5; PF 1.22 vs 1.243; only 20% of settings improve; not better in 2023, 2024 |
| volume_profile | BE 0.75R | +64.5 -> +35.1 | 1.243 -> 1.15 | 19.58 -> 19.48 | 0% | 2023:-16.2 2024:-11.7 2025:-1.1 2026:-0.3 | no: sum R +35.1 vs +64.5; PF 1.15 vs 1.243; only 0% of settings improve; not better in 2023, 2024, 2025, 2026 |
| volume_profile | trail 1.5 ATR after 1R | +64.5 -> +44.5 | 1.243 -> 1.182 | 19.58 -> 19.28 | 0% | 2023:-9.6 2024:-1.4 2025:-6.4 2026:-2.5 | no: sum R +44.5 vs +64.5; PF 1.182 vs 1.243; only 0% of settings improve; not better in 2023, 2024, 2025, 2026 |
| volume_profile | trail 2.5 ATR after 1R | +64.5 -> +45.6 | 1.243 -> 1.184 | 19.58 -> 19.02 | 20% | 2023:-10.3 2024:-1.8 2025:-1.5 2026:-5.2 | no: sum R +45.6 vs +64.5; PF 1.184 vs 1.243; only 20% of settings improve; not better in 2023, 2024, 2025, 2026 |
| volume_profile | BE 1R + trail 2 ATR after 1.5R | +64.5 -> +51.8 | 1.243 -> 1.211 | 19.58 -> 18.99 | 20% | 2023:-10.2 2024:+0.9 2025:-1.0 2026:-2.4 | no: sum R +51.8 vs +64.5; PF 1.211 vs 1.243; only 20% of settings improve; not better in 2023, 2025, 2026 |

## Bigger-trend filter (on top of the adopted management)

| group | htf | sum R | PF | max DD R | improved | by year | verdict |
|---|---|---|---|---|---|---|---|
| all | H1 | +275.7 -> +285.8 | 1.081 -> 1.105 | 108.45 -> 93.2 | 50% | 2023:+30.9 2024:-35.9 2025:+4.2 2026:+10.9 | no: only 50% of settings improve; not better in 2024 |
| all | H4 | +275.7 -> +205.8 | 1.081 -> 1.09 | 108.45 -> 107.22 | 15% | 2023:+45.3 2024:-59.4 2025:-35.5 2026:-20.3 | no: sum R +205.8 vs +275.7; only 15% of settings improve; not better in 2024, 2025, 2026 |
| order_block | H1 | +115.8 -> +105.8 | 1.088 -> 1.09 | 75.24 -> 51.98 | 43% | 2023:+30.1 2024:-31.6 2025:-18.8 2026:+10.3 | no: sum R +105.8 vs +115.8; only 43% of settings improve; not better in 2024, 2025 |
| order_block | H4 | +115.8 -> +91.6 | 1.088 -> 1.093 | 75.24 -> 59.18 | 14% | 2023:+32.8 2024:-33.1 2025:-29.6 2026:+5.6 | no: sum R +91.6 vs +115.8; only 14% of settings improve; not better in 2024, 2025 |
| session_breakout | H1 | +56.6 -> +94.7 | 1.044 -> 1.105 | 60.83 -> 36.65 | 80% | 2023:+21.4 2024:+7.9 2025:+6.2 2026:+2.7 | PASS |
| session_breakout | H4 | +56.6 -> +48.3 | 1.044 -> 1.064 | 60.83 -> 58.0 | 20% | 2023:+26.8 2024:-1.0 2025:-31.1 2026:-3.0 | no: sum R +48.3 vs +56.6; only 20% of settings improve; not better in 2024, 2025, 2026 |
| supply_demand | H1 | +38.9 -> +23.5 | 1.071 -> 1.053 | 28.52 -> 31.76 | 33% | 2023:-17.1 2024:-8.4 2025:+9.6 2026:+0.5 | no: sum R +23.5 vs +38.9; PF 1.053 vs 1.071; only 33% of settings improve; not better in 2023, 2024 |
| supply_demand | H4 | +38.9 -> +11.3 | 1.071 -> 1.03 | 28.52 -> 35.2 | 0% | 2023:-6.9 2024:-23.9 2025:+19.1 2026:-15.9 | no: sum R +11.3 vs +38.9; PF 1.03 vs 1.071; only 0% of settings improve; not better in 2023, 2024, 2026; max DD 35.2R vs 28.52R |
| volume_profile | H1 | +64.5 -> +61.7 | 1.243 -> 1.315 | 19.58 -> 14.92 | 40% | 2023:-3.6 2024:-3.7 2025:+7.2 2026:-2.6 | no: sum R +61.7 vs +64.5; only 40% of settings improve; not better in 2023, 2024, 2026 |
| volume_profile | H4 | +64.5 -> +54.7 | 1.243 -> 1.349 | 19.58 -> 12.17 | 20% | 2023:-7.5 2024:-1.4 2025:+6.0 2026:-7.0 | no: sum R +54.7 vs +64.5; only 20% of settings improve; not better in 2023, 2024, 2026 |

## Per setting

| setting | profiles | adopted | before_sum_r | after_sum_r | before_pf | after_pf | trades |
|---|---|---|---|---|---|---|---|
| order_block BTCUSD | active | none / trend none | 13.4 | 13.4 | 1.062 | 1.062 | 400 |
| order_block EURUSD | active | none / trend none | 10.86 | 10.86 | 1.036 | 1.036 | 417 |
| order_block GBPUSD | active | none / trend none | 11.19 | 11.19 | 1.085 | 1.085 | 262 |
| order_block USDJPY | active | none / trend none | 12.37 | 12.37 | 1.207 | 1.207 | 112 |
| order_block XAUUSD | active | none / trend none | 9.23 | 9.23 | 1.019 | 1.019 | 720 |
| session_breakout BTCUSD | active | none / trend H1 | 5.67 | 9.91 | 1.053 | 1.142 | 155 |
| session_breakout EURUSD | active | none / trend H1 | 2.41 | 18.8 | 1.006 | 1.071 | 491 |
| session_breakout USDJPY | active | none / trend H1 | 11.44 | 11.83 | 1.04 | 1.056 | 446 |
| session_breakout XAUUSD | active | none / trend H1 | 14.42 | 33.3 | 1.031 | 1.103 | 504 |
| supply_demand BTCUSD | active | none / trend none | 18.84 | 18.84 | 1.094 | 1.094 | 299 |
| supply_demand XAUUSD | active | none / trend none | 6.14 | 6.14 | 1.021 | 1.021 | 415 |
| volume_profile BTCUSD | active | none / trend none | 12.41 | 12.41 | 1.191 | 1.191 | 121 |
| volume_profile GBPUSD | active | none / trend none | 11.18 | 11.18 | 1.145 | 1.145 | 165 |
| volume_profile XAUUSD | active | none / trend none | 21.68 | 21.68 | 1.39 | 1.39 | 127 |
| session_breakout XAUUSD | patient | none / trend H1 | 22.65 | 20.9 | 1.467 | 1.544 | 78 |
| order_block XAUUSD | patient | none / trend none | 42.98 | 42.98 | 1.902 | 1.902 | 81 |
| order_block GBPUSD | patient | none / trend none | 15.76 | 15.76 | 1.22 | 1.22 | 142 |
| volume_profile USDJPY | patient | none / trend none | 10.78 | 10.78 | 1.358 | 1.358 | 70 |
| volume_profile EURUSD | patient | none / trend none | 8.4 | 8.4 | 1.225 | 1.225 | 73 |
| supply_demand BTCUSD | patient | none / trend none | 13.87 | 13.87 | 1.268 | 1.268 | 85 |

## Active profile as a portfolio (live rules; currency exposure cap off / 1 / 2)

| portfolio | cap | trades | sum_r | pf_r | win_rate | max_dd_r |
|---|---|---|---|---|---|---|
| before | off | 3461 | 109.11 | 1.055 | 0.395 | 71.99 |
| before | 1 | 2591 | 64.17 | 1.042 | 0.386 | 55.18 |
| before | 2 | 3271 | 59.81 | 1.031 | 0.388 | 76.4 |
| after | off | 3138 | 176.18 | 1.098 | 0.395 | 48.09 |
| after | 1 | 2406 | 66.4 | 1.047 | 0.381 | 43.55 |
| after | 2 | 2991 | 134.77 | 1.078 | 0.391 | 58.56 |
