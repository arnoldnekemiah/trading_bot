#* Appendices

Reference material to keep next to the chart: a glossary, the essential formulas, a cheat-sheet for every instrument, a checklist for every strategy, templates for your plan and journal, and the answers to the exercises.

##* Appendix A: Glossary

| Term | Meaning |
|---|---|
| Acceptance / reaction | Candles closing beyond a level / a wick that touches a level and turns away |
| Ask | The price at which you can buy |
| ATR | Average True Range: the average size of recent candles; a ruler for stops, buffers and impulses |
| Base | A pause of 1-3 small candles before a strong move (supply and demand) |
| Base currency | The first currency in a pair; the one you buy when you buy the pair |
| Bid | The price at which you can sell |
| Break of structure (BOS) | A close beyond the last confirmed swing in the direction of the trend |
| Breakout | Price leaving a range or crossing a level |
| Candle | One period's open, high, low and close |
| Carry trade | Holding a high-interest currency against a low-interest one to earn the swap |
| CFD | Contract for difference: you trade the price change without owning the asset |
| Change of character (CHoCH) | The first close against the trend beyond the last swing; an early reversal warning |
| Discount / premium | The lower / upper half of the last swing; buy in discount, sell in premium |
| Displacement | A fast, one-directional move with large candles, showing large orders at work |
| Distal / proximal | The far (stop-side) and near (entry-side) edges of a zone |
| Drawdown | The fall in equity from its highest point |
| EMA | Exponential moving average |
| Equal highs / lows | Two or more swings at almost the same price; a pool of resting stop orders |
| Equity | Balance plus floating profit or loss |
| Expectancy | Average result per trade, usually in R |
| Fair value gap (FVG) | A three-candle gap where price traded only one way; price often returns to it |
| Fresh zone | A zone price has not returned to since it formed |
| High-volume cluster | The busy price rows next to the point of control, traded as one zone |
| Holdout | Data kept aside and tested only once, at the end |
| Impulse | A large candle showing strong one-sided pressure; at least 1.5 ATR in this book |
| Leg-out | The strong move away from a base |
| Leverage | Ratio of position size to the margin deposited |
| Liquidity | Clusters of resting orders, usually above highs and below lows; also how easily large amounts trade |
| Liquidity sweep | A move just beyond a liquidity level that triggers the orders there and reverses |
| Lot | Trade size unit: 1 lot = 100,000 units of a currency pair |
| Margin / margin level | Deposit locked by open positions / equity ÷ margin × 100% |
| NFP | US Non-Farm Payrolls, the monthly jobs report |
| Order block | The last opposite-colour candle before an impulse that broke structure |
| Out-of-sample | Data the strategy's settings were not chosen on |
| Overfitting | Settings that fit past noise rather than a real edge |
| Pending order | An order that waits for a price: buy/sell limit, buy/sell stop, stop-limit |
| Pip / point | Traditional unit of movement (0.0001; 0.01 for yen pairs) / smallest quoted step |
| Point of control (POC) | The price with the most traded volume in a session's volume profile |
| Position / swing / day trading, scalping | Styles holding for weeks-months / days-weeks / hours / minutes |
| Profit factor | Total won ÷ total lost |
| Pullback | A move against the trend that does not break its structure |
| Quote currency | The second currency in a pair; prices are in this currency |
| R | The amount risked on a trade; results are measured in multiples of it |
| Range | A market whose highs and lows are roughly level |
| Retest | A return to a broken level, which often holds from the other side |
| Rollover | The daily settlement time (21:00 UTC at Exness), when swaps are charged |
| Slippage | The difference between the expected and the actual fill price |
| Spread | Ask minus bid; the main trading cost on a Standard account |
| Stop loss / take profit | Orders that close a trade at a set loss / profit |
| Stop-out | Automatic closure of positions when the margin level falls too low |
| Support / resistance | Price zones where buying / selling has repeatedly appeared |
| Swap | Overnight financing charged or paid at rollover |
| Swing high / low | A local peak / trough; 3 candles on each side in this book |
| Tick volume | The number of price changes at the broker; forex's stand-in for traded volume |
| Value area (VAH / VAL) | The prices holding 70% of a session's volume; its high and its low |
| Volume profile | Traded volume shown at each price instead of over time |
| Walk-forward | Repeatedly choosing settings on one period and testing them on the next |

##* Appendix B: Formula sheet

| Quantity | Formula |
|---|---|
| Pip value (USD-quoted pair, 1 lot) | 100,000 × 0.0001 = $10 |
| Pip value (any instrument) | pip size ÷ tick size × tick value × lots |
| Profit or loss | (exit − entry) × direction ÷ tick size × tick value × lots |
| Margin | position value ÷ leverage |
| Margin level | equity ÷ margin × 100% |
| Risk money | equity × risk % |
| Position size | risk money ÷ (stop distance ÷ tick size × tick value), rounded down to the lot step |
| R multiple of a trade | profit ÷ money risked |
| Break-even win rate | 1 ÷ (1 + reward:risk) |
| Expectancy (R) | win rate × average win − loss rate × average loss |
| Profit factor | gross profit ÷ gross loss |
| Recovery needed after a drawdown D | D ÷ (1 − D) |
| Stop beyond a zone or swing (buy) | zone or swing low − 0.2 × ATR |
| Fixed target | entry ± reward:risk × (entry − stop) |
| Premium / discount | equilibrium = (swing high + swing low) ÷ 2 |

##* Appendix C: Instrument cheat-sheet

{{table:cheat_sheet}}

{{table:pip_values}}

{{table:atr_by_tf}}

##* Appendix D: Strategy checklists

:::checklist Every trade
1. Is the setup exactly the one in my plan?
2. Is the entry candle closed and inside my trading hours?
3. Does the higher timeframe agree, or at least not contradict the trade?
4. Is there high-impact news within 30 minutes for either currency?
5. Is the spread normal for this hour?
6. Is the stop beyond the structure with an ATR buffer, and the target set?
7. Is the size calculated from the stop at my fixed risk, rounded down?
8. Am I within my daily loss limit and open-trade limits?
9. Am I calm, and not trying to win back a loss?
10. Will I record this trade in my journal?
:::

:::checklist Trend pullback (H1)
- 50 EMA above a rising 200 EMA (below a falling one for sells); close beyond the 50 EMA.
- A trend leg of at least 1 ATR beyond the 50 EMA in the 10 candles before the pullback.
- Pullback low within 0.3 ATR of the 50 EMA (current or previous candle).
- Trigger: candle closes in the trend direction and beyond the previous candle's high (low).
- Stop: 0.2 ATR beyond the last 5 candles' extreme; between 0.5 and 3 ATR away.
- Target 2R; time exit 72 hours; trigger closes 07:00-19:00 UTC.
:::

:::checklist Asian-range breakout (M15)
- Range: high and low of 00:00-07:00 UTC, complete.
- Trigger: first close beyond the range ± 0.1 ATR between 07:00 and 11:00 UTC.
- Stop: the range middle. Target 1.5R. Exit at 16:00 UTC.
- Optional filters: trade with the H4 trend; skip very wide ranges; retest version.
:::

:::checklist Range reversal (H1)
- 200 EMA flat: moved less than 1.5 ATR over 50 candles.
- Candle reaches the outer Bollinger Band with RSI ≥ 70 (≤ 30 for buys).
- Candle closes back inside the band, in the reversal direction.
- Stop: 0.3 ATR beyond the last 3 candles' extreme. Target: the middle band, at least 1R away.
- Time exit 24 hours; trigger closes 07:00-19:00 UTC.
:::

:::checklist Order block (M15)
- Impulse: body ≥ 1.5 ATR, closing beyond the last confirmed swing.
- Zone: the last opposite candle within 5 candles before the impulse.
- First return, within 24 hours; entry candle on the right side of the 200 EMA.
- Trigger: touch (or rejection close back out of the zone).
- Stop: 0.2 ATR beyond the zone. Target 2R (or 3R). Time exit 8 hours / before rollover.
- Trigger closes 07:00-17:00 UTC (the walk-forward choice for gold: 07:00-12:00, rejection, 3R).
:::

:::checklist Supply and demand (M15)
- Base: 1-3 candles, each with a range ≤ 0.8 ATR; leg-out body ≥ 1.5 ATR, closing beyond the base.
- Demand zone: lowest wick (distal) to highest body (proximal) of the base; supply mirrors it.
- First return within 24 hours; entry candle on the right side of the 200 EMA.
- Stop 0.2 ATR beyond the distal line; target 2R; time exit as for order blocks.
- Remember: this version lost money in testing; use it only after testing your own stricter rules.
:::

:::checklist Volume profile (M15)
- Profile of the previous UTC day (fixed range): POC, high-volume cluster, VAH and VAL at 70%.
- POC bounce: previous close outside the value area; first return into the cluster; close back out with a wick ≥ 40% of the candle; stop 0.2 ATR beyond the cluster; 2R.
- Value-area reversal: previous close inside; first close outside and ≥ 0.5 ATR beyond the edge; first close back inside; stop beyond the extreme; target the other edge (≥ 1R).
- Breakout: first close beyond the edge on ≥ 1.5× average tick volume; no close back inside; retest within 0.3 ATR; first close beyond the post-break extreme; stop beyond the retest; 2R.
- Trigger closes 07:00-17:00 UTC; one trade per day; time exit 8 hours / before rollover.
:::

##* Appendix E: Trading plan template

| Section | Your rule |
|---|---|
| Goals for the next 90 days (process) |  |
| Style, session, days and hours (UTC and Kampala) |  |
| Instruments, and why (tested fit) |  |
| Analysis routine before each session |  |
| Strategy: setup and trigger |  |
| Strategy: entry, stop and target |  |
| Strategy: time exit and filters |  |
| Risk per trade (%) |  |
| Daily / weekly loss limits (%) |  |
| Maximum drawdown before review (%) |  |
| Maximum open trades (total / per currency) |  |
| Management: partials, stop moves, news, weekends |  |
| Record keeping |  |
| Review schedule and change rules |  |
| Version and date |  |

##* Appendix F: Trading journal template

| Field | Trade 1 | Trade 2 | Trade 3 |
|---|---|---|---|
| Date and time (UTC) |  |  |  |
| Instrument and direction |  |  |  |
| Strategy and setup |  |  |  |
| Higher-timeframe bias |  |  |  |
| Entry / stop / target |  |  |  |
| Lots and money risked |  |  |  |
| Exit price and reason |  |  |  |
| Result (money and R) |  |  |  |
| Spread and slippage |  |  |  |
| All rules followed? Which not? |  |  |  |
| Emotions before / during |  |  |  |
| Lesson |  |  |  |

##* Appendix G: Answers to the exercises

### Chapter 1. Currencies and pairs

1. The pound weakened (fewer dollars per pound). A seller is in profit.
2. 8 points, which is 0.8 pips.
3. A sell is closed by buying at the ask, which is above the bid shown on the chart; if the spread widens, the ask can reach the stop while the bid does not.
4. EUR/USD (ECB), GBP/USD (BoE), USD/JPY (BoJ), USD/CHF (SNB), AUD/USD (RBA), USD/CAD (BoC), NZD/USD (RBNZ); the Fed is behind the dollar in all of them.

### Chapter 2. Pips, lots, spreads and profit

1. 1.27630 − 1.27150 = 0.00480 = 48 pips; 48 × $10 × 0.2 = **$96** profit.
2. $10 × 0.05 = **$0.50** per pip.
3. A loss of 12.00 per ounce × 100 ounces × 0.1 lot = **$120**.
4. On EUR/USD the profit is already in dollars; on USD/JPY it is in yen and must be converted at the current rate, which changes.

### Chapter 3. Leverage and margin

1. 0.5 × 100,000 × 1.1200 = $56,000 of position; ÷ 100 = **$560** margin.
2. 2,000 ÷ 400 × 100% = **500%**.
3. They lose the same amount (40 pips × $10 = $400); leverage only changed the margin.
4. Margin used measures the deposit, not the distance to the stop or the money at risk.

### Chapter 4. Market sessions

1. About 15:00 to 19:00 Kampala time (16:00 to 20:00 in the northern winter).
2. Around 21:00 UTC (midnight in Kampala), the daily rollover, when banks settle positions and liquidity is thinnest.
3. The market is closed, so the stop can only fill at Monday's first price, which can be beyond it.
4. 19:00-21:00 Kampala (16:00-18:00 UTC) is the New York afternoon, still reasonably active; activity fades after that, and from about 23:30 Kampala the rollover begins. Trade the first part; avoid the end.

### Chapter 5. Who moves the market

1. Trading happens directly between participants, not on one exchange, so prices differ slightly between brokers; test on your own broker's data.
2. A central bank, through a surprise rate decision, guidance or intervention.
3. For example: paying a foreign supplier for imports, and converting export earnings or hedging future foreign-currency revenue.

### Chapter 6. MetaTrader 5

1. The Trade tab shows open positions; the History tab shows closed trades.
2. Right-click the symbol in Market Watch → Specification.
3. A Buy Limit at 1.1180 (below the current price).
4. Alerts free you from watching the screen, which reduces impulsive trades and lets you live your life while waiting.

### Chapter 7. Economic drivers

1. USD/JPY would likely rise: higher inflation raises expected US rates, which makes the dollar more attractive.
2. The message was more dovish than expected, or the market had expected an even larger move; the hike was priced in.
3. Gold pays no interest; lower real rates reduce the cost of holding it compared with interest-bearing assets.

### Chapter 8. Central banks

1. Hawkish leans towards higher rates and usually strengthens the currency; dovish leans towards lower rates and usually weakens it.
2. Inflows: coffee and gold exports, remittances, tourism, investment and donor flows. Outflows: imports such as fuel and machinery, and foreign debt payments.
3. It pairs a major currency with a small, less-traded one: wide spreads, thin liquidity, sudden jumps, and few retail brokers offer it.

### Chapter 9. The economic calendar and trading the news

1. Actual, forecast and previous; the market reacts to actual compared with forecast.
2. Many times larger; read the exact ratio from the chart for the period shown.
3. The release is at 12:30 UTC, which is 15:30 in Kampala; open no new gold trades from 15:00 to 16:00 Kampala time.

### Chapter 10. Sentiment, geopolitics and commodities

1. A risk-off shock: gold would likely rise; AUD/USD would likely fall; USD/JPY often falls because the yen is a safe haven (although the dollar is one too, so the effect can be mixed).
2. USD/CAD tends to fall as the Canadian dollar strengthens with oil.
3. Read from the chart: typically EUR/USD and GBP/USD.

### Chapter 11. Candlesticks

1. Bullish (close above open). Body 8.00; upper wick 4.00 (162 − 158); lower wick 9.00 (150 − 141).
2. A forming candle can still change completely; a rule applied to it uses information that is not yet final.
3. A small body with a long upper wick at least twice the body, meaningful at resistance, at the top of a rally into a supply zone, or at the end of a pullback in a downtrend.

### Chapter 12. Market structure

1. It must be higher than the three candles after it, which only exist once they have closed.
2. A pullback: small overlapping candles and the last higher low holds.
3. A break of structure is a close beyond the last swing in the direction of the trend (continuation); a change of character is the first close beyond the last swing against the trend (an early reversal warning).

### Chapter 13. Support, resistance and trendlines

1. Price rarely turns at exactly the same price; a zone captures the area where orders cluster.
2. Weaker: each test uses up some of the orders that defended it.
3. Round numbers, the previous day's (or week's) high and low, and the Asian session's high and low.

### Chapter 14. Chart patterns

1. A close below the neckline; the target is the height from the head to the neckline, projected down from the neckline.
2. Ascending: flat top and rising lows (more often breaks up). Descending: flat bottom and falling highs (more often breaks down).
3. The head is a higher high; the right shoulder is a lower high (a failed new high); the neckline break is a change of character (a close below the last higher low).

### Chapter 15. Indicators

1. It weights recent prices more heavily.
2. No. In a strong trend RSI can stay above 70 for a long time; it measures momentum, not a reversal.
3. Impulse body ≥ 1.5 × 6 = **$9**; stop 0.2 × 6 = **$1.20** beyond the zone.
4. Volatility is low and a larger move (often a breakout) may follow.

### Chapter 16. Multiple timeframes and top-down analysis

1. H4: direction and major levels. H1: the phase (impulse, pullback, range) and the if-then plan. M15: the exact trigger, entry and stop.
2. 200 × 15 minutes = 50 hours, about two trading days.
3. It may point against a strong higher-timeframe trend or straight into a major zone.
4. Example: "If EUR/USD rallies into the 1.1250-1.1265 resistance zone, below a falling H4 200 EMA, and an M15 candle closes bearish below the previous candle's low, sell; stop 0.2 ATR above the zone; target 2R."

### Chapter 17. Position sizing

1. $50 ÷ (25 × $10) = **0.20 lot**.
2. $50 ÷ (8.00 × 100) = 0.0625, rounded down to **0.06 lot**.
3. Each loss reduces equity, so the next position is smaller.

### Chapter 18. Stops, targets and reward-to-risk

1. 1 ÷ (1 + 2) = **33%**.
2. 0.45 × 1.5 − 0.55 × 1 = **+0.125R**.
3. The stop must come from where the idea is wrong; the money at risk is controlled by the position size.

### Chapter 19. Why most beginners lose

1. Read from the simulation table.
2. 4,000 ÷ 6,000 = **+66.7%**.
3. Your own answer.

### Chapter 20. Protecting capital

1. Do not take it if the loss could breach the daily limit (1.8% + 0.5% = 2.3% > 2%); stop for the day.
2. They are strongly correlated, so they behave like one larger dollar position.
3. Your own limits, for example 0.5% per trade, 2% per day, 4% per week, 10% drawdown.

### Chapter 21. Choosing your trading style

1. Read from the table (about 14-15 pips over the last year).
2. With a swing-sized stop of several hundred pips, even 0.01 lot risks far more than $10 (1% of $1,000).
3. The New York afternoon from about 18:00-21:00 Kampala time for day trading, or swing trading on H4 with a fixed evening routine.

### Chapter 22. Scalping

1. They have the most volume and the tightest spreads; outside them, the spread is too large relative to small targets.
2. Net of the spread you win 4 pips and lose 6, so the break-even win rate is 6 ÷ (4 + 6) = **60%**.
3. A raw-spread account with very low costs, fast and reliable execution (one-click trading), and total focus throughout the session.

### Chapter 23. Day trading

1. H4 and H1 for analysis; M15 for entries.
2. Your own routine.
3. It avoids swaps and overnight gaps and stops a day trade from silently becoming an unplanned swing trade.

### Chapter 24. Swing trading

1. The daily candle is complete, the market is quiet, and you can make calm decisions once a day.
2. 0.5 × 10 = 5 pips of swap against a 40-pip risk = **0.125R**.
3. Your own rule, for example: close day trades and hold swing trades only if the stop is beyond the weekly structure and the size allows for a gap.

### Chapter 25. Position trading

1. Holding a high-interest currency against a low-interest one to earn the swap; it works best in calm, risk-on markets.
2. Their stops are very wide, so only small positions keep the risk at a small fraction of the account.
3. Example: "US rates will stay well above Japanese rates, so USD/JPY will stay supported." It is proven wrong if the Bank of Japan raises rates sharply or the Fed cuts quickly, narrowing the gap.

### Chapter 26. The anatomy of a strategy

1. Market condition, instruments and timeframe, setup, trigger, entry, stop loss, exits and filters.
2. Instruments and timeframe; an exact definition of "strong" trend and "low" RSI; the trigger; the entry price; the stop; the exits; the filters.
3. So that the results are not overfitted to the past and give an honest picture of what to expect.

### Chapter 27. Strategy 1: Trend pullback

1. The 50 EMA above the 200 EMA, the 200 EMA higher than 20 candles ago, and the candle closing above the 50 EMA.
2. Stop = 1.27540 + 0.2 × 0.00150 = **1.27570**. Risk = 22 pips. Target = 1.27350 − 2 × 0.00220 = **1.26910**.
3. It ensures there was a real trend leg, not price drifting around a flat EMA.

### Chapter 28. Strategy 2: Breakouts

1. The London open brings the volume that the quiet Asian session lacked, filling the orders resting above and below the range.
2. Stop at the range middle, **1.2730**. Risk = 28 pips. Target = 1.2758 + 1.5 × 0.0028 = **1.2800**.
3. False breakouts usually fall straight back without a retest, so waiting for the retest filters them out; the cost is missing strong breakouts that never retest.

### Chapter 29. Strategy 3: Range trading

1. The 200 EMA is flat (it moved less than 1.5 ATR over 50 candles) and swing highs and lows form at similar levels.
2. In a range, price tends to return to its average; skipping targets closer than 1R keeps the reward at least equal to the risk.
3. The range breaking into a trend; the flat-EMA condition, a fixed stop and not fading repeated tests of the same level.

### Chapter 30. Smart money concepts

1. Traders who sold short put their stop losses (buy orders) above the obvious highs, and breakout traders put buy stops there.
2. The gap between the high of the first candle and the low of the third in a fast move; price traded only one way through it, so it often returns to fill the imbalance.
3. Below the 50% level, 1.1100: the lower half of the swing, between 1.1000 and 1.1100.

### Chapter 31. Strategy 4: Order blocks

1. Confirmed swing high; bullish impulse body ≥ 1.5 ATR closing above it; last bearish candle within 5 candles before it marks the zone; first return within 24 hours; inside the session and above the 200 EMA; touch (or rejection close).
2. Stop = 4,205.0 + 0.2 × 5 = **4,206.0**. Risk = 4,206.0 − 4,200.4 = 5.6. 2R target = 4,200.4 − 11.2 = **4,189.2**.
3. The first return is when unfilled orders are most likely to remain; each later visit uses them up.
4. Touch enters on contact; rejection waits for the candle to close back out of the zone.

### Chapter 32. Strategy 5: Supply and demand

1. Demand: distal = lowest wick of the base (stop side); proximal = highest body of the base (entry side).
2. It uses the whole base of small candles before the move instead of the single last opposite candle, and does not require a break of structure.
3. For example: higher-timeframe trend agreement, a leg-out of at least 2 ATR, and the zone in discount (premium for supply). Test them by hand on at least 50 trades, then forward-test on demo.

### Chapter 33. Strategy 6: Volume profile

1. The price with the most traded volume in the previous session. Price rarely turns at an exact price; the busy rows around the POC act together as the barrier, so the whole cluster is traded as a zone.
2. Yes: the previous close was inside, price closed below VAL, got 0.0025 below it (more than 0.5 × 0.0012 = 0.0006), then closed back inside. Stop = 1.0975 − 0.2 × 0.0012 = **1.09726**; target = VAH **1.1060**. Risk 1.1004 − 1.09726 = 0.00314, reward 0.0056 = 1.8R, more than 1R: allowed.
3. Many first breaks fall straight back into the value area. A pullback that holds the edge, followed by a new high, shows the market accepted the higher prices; it also gives a nearby stop.
4. The count of price changes at one broker, because forex has no central exchange reporting traded contracts. It follows real activity only approximately, so a filter such as "1.5 times the average volume" is less reliable than on an exchange.

### Chapter 34. Trade management

1. Better entry price and no need to watch; but it fills on moves that slice straight through the zone.
2. Many strategies earn their edge from a minority of large winners; taking profit early shrinks them.
3. Your own rules, for example: market entry at the trigger close, fixed 2R target, no stop moves, close before 20:30 UTC.

### Chapter 35. Testing a strategy yourself

1. Seeing the future makes you take the trades that worked and skip the ones that failed, so the test flatters the strategy.
2. Settings that fit past noise; walk-forward testing judges settings only on data they were not chosen on.
3. 20 trades is too few to judge. Continue the test to 50-100 trades, check the results over time, then forward-test on demo.
4. Looking more than once lets it influence your choices, so it stops being unseen data.

### Chapter 36. Your trading plan

1. Your own plan.
2. You control your process completely; results over a few weeks are mostly luck.
3. The risk rules, the management rules, the news and weekend rules and the trading hours.

### Chapters 37 to 39. Psychology, consistency and the journal

Mostly your own answers. Chapter 37, question 3: writing the checklist and numbers forces a calm decision and makes impulsive, oversized trades obvious. Chapter 38, question 1: for example "take every valid setup and only valid setups" and "risk exactly 0.5% per trade"; question 2: read from the streak table; question 3: variance and normal losing streaks. Chapter 39, question 1: date and time, instrument and direction, entry, stop and target, result in R, rules followed; question 2: a win outside the rules rewards a habit that will lose money over time.

### Chapter 40. Brokers and platforms

1. On the regulator's own register, because a broker's website can claim licences it does not hold or for a different entity.
2. When the commission plus the raw spread is less than the standard spread on the instruments and hours you trade.
3. Less slippage on demo, and weaker emotions without real money.

### Chapter 41. Orders and trading costs

1. A buy stop at 4,170.
2. So it still works if your computer, power or internet fails.
3. Swap, because the trade is closed before the rollover; it still pays the spread.

### Chapter 42. Avoiding scams

1. For example: guaranteed returns, fixed monthly percentages, winners-only screenshots, pressure to act or recruit, requests for passwords.
2. Are you licensed (and where can I check)? Can I see every trade for a year, including losses? Why sell signals if they make 30% a month?
3. They target people who are already desperate and charge upfront fees for recoveries that never happen.

### Chapter 43. A complete trading day

1. Prepare (calendar, account, top-down analysis, written plan, alerts); wait; mark the setup when it forms; at the trigger, run the checklist, size and place the order with stop and target; do not interfere; review in the journal.
2. The smallest position, 0.01 lot, would risk the stop distance × 100 ounces × 0.01, which is more than $10 (1% of $1,000).
3. Record it exactly the same way and check that every rule was followed. If it was, change nothing: losses are a normal part of the strategy's results.

### Chapter 44. The 90-day path

Your own plan. The day-90 review should report at least: number of trades, expectancy in R, maximum drawdown and rule compliance. Before going live: at least 90 days and 30-40 demo trades, complete rule compliance, results consistent with your tests, and money you can afford to lose.
