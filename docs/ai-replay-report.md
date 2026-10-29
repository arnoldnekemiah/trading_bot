# AI replay: the scanner's ideas on past charts

Data 2025-10-16 -> 2026-10-16 (the lab's holdout year), 400 moments, OpenRouter spend about $2.89. Same model, prompt, chart and checks as the live scanner; dates shown to the model moved 5 x 364 days ahead; each idea traded on M1 bars with the live exits. edge_vs_mirror_r: average R minus the R of the opposite trade with the same distances (above 0 = the side choice adds something). No historical news filter except NFP. The scanner's rules: with the H1 trend, not against the H4 trend, grade strong or moderate. Not financial advice. Models: 306 answers from anthropic/claude-sonnet-5.5 (the scanner's model) and 89 from the fallback anthropic/claude-haiku-5.5, used when OpenRouter refused a request for lack of credit (87 times). Samples per pair are small (14-62 ideas): read the per-pair numbers as hints, not proof.

| group | moments | ideas | no_trade | win_rate | avg_r | sum_r | pf_r | mirror_avg_r | edge_vs_mirror_r |
|---|---|---|---|---|---|---|---|---|---|
| all | 400 | 206 | 194 | 0.408 | 0.009 | 1.83 | 1.02 | -0.149 | 0.158 |
| grade strong | 0 | 0 |  |  |  |  |  |  |  |
| grade moderate | 143 | 143 | 0 | 0.42 | 0.027 | 3.83 | 1.06 | -0.169 | 0.196 |
| grade weak | 63 | 63 | 0 | 0.381 | -0.032 | -2.0 | 0.94 | -0.103 | 0.071 |
| XAUUSD | 80 | 52 | 28 | 0.481 | 0.09 | 4.67 | 1.21 | 0.02 | 0.069 |
| BTCUSD | 80 | 62 | 18 | 0.484 | 0.199 | 12.31 | 1.45 | -0.416 | 0.615 |
| EURUSD | 80 | 40 | 40 | 0.275 | -0.191 | -7.62 | 0.68 | -0.011 | -0.18 |
| GBPUSD | 80 | 32 | 48 | 0.25 | -0.372 | -11.91 | 0.39 | -0.009 | -0.363 |
| USDJPY | 80 | 20 | 60 | 0.5 | 0.219 | 4.38 | 1.57 | -0.26 | 0.479 |
| with the H1 trend | 160 | 160 | 0 | 0.438 | 0.078 | 12.53 | 1.17 | -0.247 | 0.326 |
| not with the H1 trend | 46 | 46 | 0 | 0.304 | -0.233 | -10.7 | 0.6 | 0.193 | -0.426 |
| passes the scanner's rules | 118 | 118 | 0 | 0.458 | 0.076 | 8.98 | 1.16 | -0.235 | 0.312 |
| fails the scanner's rules | 88 | 88 | 0 | 0.341 | -0.081 | -7.15 | 0.85 | -0.033 | -0.048 |
| passes the rules: XAUUSD | 33 | 33 | 0 | 0.606 | 0.284 | 9.37 | 1.75 | -0.213 | 0.497 |
| passes the rules: BTCUSD | 30 | 30 | 0 | 0.533 | 0.256 | 7.68 | 1.6 | -0.484 | 0.74 |
| passes the rules: EURUSD | 18 | 18 | 0 | 0.167 | -0.317 | -5.7 | 0.48 | 0.039 | -0.356 |
| passes the rules: GBPUSD | 23 | 23 | 0 | 0.304 | -0.367 | -8.43 | 0.42 | -0.037 | -0.33 |
| passes the rules: USDJPY | 14 | 14 | 0 | 0.571 | 0.433 | 6.06 | 2.38 | -0.435 | 0.869 |
