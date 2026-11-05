# Exit report: partial take-profit, stale exit, structure targets, volatility band

Generated 2026-11-05 13:04 UTC by `python -m research.exits`. Not financial advice.

Data 2023-01-02 -> 2026-10-16, the profiles' settings (active + patient), the live bot's own code. Rule fixed before the run (research.refine.decide): sum R and PF up, >= 60% of the settings better, every year better, max drawdown at most 20% worse. The holdout year was seen by earlier lab runs, so year-by-year consistency stands in for a fresh test; the forward test is the proof.

## Adopted

| strategy | exit |
|---|---|
| order_block | none |
| session_breakout | none |
| supply_demand | none |
| volume_profile | none |

## Variants against today's exits

| strategy | variant | sum R | PF | max DD R | improved | by year | verdict |
|---|---|---|---|---|---|---|---|
| order_block | partial 50% at 1R | +115.8 -> +42.4 | 1.088 -> 1.04 | 75.24 -> 66.79 | 0% | 2023:+0.3 2024:-32.2 2025:-25.2 2026:-16.3 | no: sum R +42.4 vs +115.8; PF 1.04 vs 1.088; only 0% of settings improve; not better in 2024, 2025, 2026 |
| order_block | partial 50% at 1.5R | +115.8 -> +57.7 | 1.088 -> 1.048 | 75.24 -> 71.74 | 29% | 2023:-8.0 2024:-17.9 2025:-13.6 2026:-18.6 | no: sum R +57.7 vs +115.8; PF 1.048 vs 1.088; only 29% of settings improve; not better in 2023, 2024, 2025, 2026 |
| order_block | stale 8 bars < 0.3R | +115.8 -> +49.7 | 1.088 -> 1.042 | 75.24 -> 84.52 | 0% | 2023:-5.9 2024:-24.6 2025:-26.0 2026:-9.6 | no: sum R +49.7 vs +115.8; PF 1.042 vs 1.088; only 0% of settings improve; not better in 2023, 2024, 2025, 2026 |
| order_block | stale 16 bars < 0.3R | +115.8 -> +92.3 | 1.088 -> 1.072 | 75.24 -> 75.73 | 14% | 2023:-3.6 2024:-4.0 2025:-12.6 2026:-3.2 | no: sum R +92.3 vs +115.8; PF 1.072 vs 1.088; only 14% of settings improve; not better in 2023, 2024, 2025, 2026 |
| order_block | structure target | +115.8 -> +90.5 | 1.088 -> 1.07 | 75.24 -> 92.71 | 43% | 2023:-17.6 2024:+11.7 2025:-8.6 2026:-10.7 | no: sum R +90.5 vs +115.8; PF 1.07 vs 1.088; only 43% of settings improve; not better in 2023, 2025, 2026; max DD 92.71R vs 75.24R |
| order_block | vol band p10-p90 | +115.8 -> +120.7 | 1.088 -> 1.109 | 75.24 -> 52.97 | 43% | 2023:+26.3 2024:-1.8 2025:+0.9 2026:-20.4 | no: only 43% of settings improve; not better in 2024, 2026 |
| session_breakout | partial 50% at 1R | +94.7 -> +56.1 | 1.105 -> 1.072 | 36.65 -> 38.23 | 0% | 2023:-3.0 2024:-23.1 2025:-4.4 2026:-8.2 | no: sum R +56.1 vs +94.7; PF 1.072 vs 1.105; only 0% of settings improve; not better in 2023, 2024, 2025, 2026 |
| session_breakout | partial 50% at 1.5R | +94.7 -> +91.5 | 1.105 -> 1.107 | 36.65 -> 34.1 | 60% | 2023:+0.8 2024:-10.8 2025:+5.0 2026:+1.7 | no: sum R +91.5 vs +94.7; not better in 2024 |
| session_breakout | stale 8 bars < 0.3R | +94.7 -> +17.9 | 1.105 -> 1.025 | 36.65 -> 36.96 | 20% | 2023:-2.6 2024:-39.0 2025:-14.2 2026:-21.0 | no: sum R +17.9 vs +94.7; PF 1.025 vs 1.105; only 20% of settings improve; not better in 2023, 2024, 2025, 2026 |
| session_breakout | stale 16 bars < 0.3R | +94.7 -> +40.4 | 1.105 -> 1.049 | 36.65 -> 45.8 | 0% | 2023:-11.8 2024:-13.1 2025:-8.0 2026:-21.4 | no: sum R +40.4 vs +94.7; PF 1.049 vs 1.105; only 0% of settings improve; not better in 2023, 2024, 2025, 2026; max DD 45.8R vs 36.65R |
| session_breakout | structure target | +94.7 -> +58.6 | 1.105 -> 1.064 | 36.65 -> 48.49 | 20% | 2023:-16.6 2024:-2.0 2025:-7.8 2026:-9.6 | no: sum R +58.6 vs +94.7; PF 1.064 vs 1.105; only 20% of settings improve; not better in 2023, 2024, 2025, 2026; max DD 48.49R vs 36.65R |
| session_breakout | vol band p10-p90 | +94.7 -> +61.1 | 1.105 -> 1.076 | 36.65 -> 41.21 | 0% | 2023:+5.5 2024:-29.9 2025:+7.9 2026:-17.1 | no: sum R +61.1 vs +94.7; PF 1.076 vs 1.105; only 0% of settings improve; not better in 2024, 2026 |
| supply_demand | partial 50% at 1R | +38.9 -> +0.2 | 1.071 -> 1.0 | 28.52 -> 31.4 | 0% | 2023:-18.1 2024:-9.9 2025:-17.0 2026:+6.3 | no: sum R +0.2 vs +38.9; PF 1.0 vs 1.071; only 0% of settings improve; not better in 2023, 2024, 2025 |
| supply_demand | partial 50% at 1.5R | +38.9 -> +6.1 | 1.071 -> 1.013 | 28.52 -> 25.51 | 0% | 2023:-16.2 2024:-1.2 2025:-16.9 2026:+1.5 | no: sum R +6.1 vs +38.9; PF 1.013 vs 1.071; only 0% of settings improve; not better in 2023, 2024, 2025 |
| supply_demand | stale 8 bars < 0.3R | +38.9 -> +13.7 | 1.071 -> 1.028 | 28.52 -> 28.2 | 0% | 2023:-12.8 2024:-10.2 2025:+7.9 2026:-10.0 | no: sum R +13.7 vs +38.9; PF 1.028 vs 1.071; only 0% of settings improve; not better in 2023, 2024, 2026 |
| supply_demand | stale 16 bars < 0.3R | +38.9 -> +39.3 | 1.071 -> 1.075 | 28.52 -> 26.59 | 33% | 2023:-5.1 2024:+3.6 2025:+3.9 2026:-1.9 | no: only 33% of settings improve; not better in 2023, 2026 |
| supply_demand | structure target | +38.9 -> +20.3 | 1.071 -> 1.039 | 28.52 -> 31.29 | 0% | 2023:-4.0 2024:-8.0 2025:-7.8 2026:+1.3 | no: sum R +20.3 vs +38.9; PF 1.039 vs 1.071; only 0% of settings improve; not better in 2023, 2024, 2025 |
| supply_demand | vol band p10-p90 | +38.9 -> +37.1 | 1.071 -> 1.081 | 28.52 -> 23.77 | 33% | 2023:-2.6 2024:-1.3 2025:+8.2 2026:-6.0 | no: sum R +37.1 vs +38.9; only 33% of settings improve; not better in 2023, 2024, 2026 |
| volume_profile | partial 50% at 1R | +64.5 -> +36.8 | 1.243 -> 1.153 | 19.58 -> 17.11 | 0% | 2023:-3.3 2024:-6.5 2025:-7.9 2026:-10.0 | no: sum R +36.8 vs +64.5; PF 1.153 vs 1.243; only 0% of settings improve; not better in 2023, 2024, 2025, 2026 |
| volume_profile | partial 50% at 1.5R | +64.5 -> +53.3 | 1.243 -> 1.205 | 19.58 -> 19.46 | 40% | 2023:-2.0 2024:-3.8 2025:-0.6 2026:-4.8 | no: sum R +53.3 vs +64.5; PF 1.205 vs 1.243; only 40% of settings improve; not better in 2023, 2024, 2025, 2026 |
| volume_profile | stale 8 bars < 0.3R | +64.5 -> +31.8 | 1.243 -> 1.143 | 19.58 -> 17.66 | 20% | 2023:+2.1 2024:-6.4 2025:-15.2 2026:-13.2 | no: sum R +31.8 vs +64.5; PF 1.143 vs 1.243; only 20% of settings improve; not better in 2024, 2025, 2026 |
| volume_profile | stale 16 bars < 0.3R | +64.5 -> +48.9 | 1.243 -> 1.196 | 19.58 -> 18.37 | 20% | 2023:-1.4 2024:-6.6 2025:-6.5 2026:-1.0 | no: sum R +48.9 vs +64.5; PF 1.196 vs 1.243; only 20% of settings improve; not better in 2023, 2024, 2025, 2026 |

## Per setting

| setting | profiles | adopted | before_sum_r | after_sum_r | before_pf | after_pf |
|---|---|---|---|---|---|---|
| order_block BTCUSD | active | none | 13.4 | 13.4 | 1.062 | 1.062 |
| order_block EURUSD | active | none | 10.86 | 10.86 | 1.036 | 1.036 |
| order_block GBPUSD | active | none | 11.19 | 11.19 | 1.085 | 1.085 |
| order_block USDJPY | active | none | 12.37 | 12.37 | 1.207 | 1.207 |
| order_block XAUUSD | active | none | 9.23 | 9.23 | 1.019 | 1.019 |
| session_breakout BTCUSD | active | none | 9.91 | 9.91 | 1.142 | 1.142 |
| session_breakout EURUSD | active | none | 18.8 | 18.8 | 1.071 | 1.071 |
| session_breakout USDJPY | active | none | 11.83 | 11.83 | 1.056 | 1.056 |
| session_breakout XAUUSD | active | none | 33.3 | 33.3 | 1.103 | 1.103 |
| supply_demand BTCUSD | active | none | 18.84 | 18.84 | 1.094 | 1.094 |
| supply_demand XAUUSD | active | none | 6.14 | 6.14 | 1.021 | 1.021 |
| volume_profile BTCUSD | active | none | 12.41 | 12.41 | 1.191 | 1.191 |
| volume_profile GBPUSD | active | none | 11.18 | 11.18 | 1.145 | 1.145 |
| volume_profile XAUUSD | active | none | 21.68 | 21.68 | 1.39 | 1.39 |
| session_breakout XAUUSD | patient | none | 20.9 | 20.9 | 1.544 | 1.544 |
| order_block XAUUSD | patient | none | 42.98 | 42.98 | 1.902 | 1.902 |
| order_block GBPUSD | patient | none | 15.76 | 15.76 | 1.22 | 1.22 |
| volume_profile USDJPY | patient | none | 10.78 | 10.78 | 1.358 | 1.358 |
| volume_profile EURUSD | patient | none | 8.4 | 8.4 | 1.225 | 1.225 |
| supply_demand BTCUSD | patient | none | 13.87 | 13.87 | 1.268 | 1.268 |
