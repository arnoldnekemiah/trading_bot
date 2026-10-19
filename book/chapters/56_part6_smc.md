## Smart money concepts: liquidity and structure

> "Smart money concepts" describe the market from the point of view of the large participants who need a lot of orders on the other side of their trades. Once you see where those orders sit, many price moves stop looking random.

:::objectives
- Understand liquidity: where orders rest and why price is drawn to them
- Recognise liquidity sweeps, displacement and fair value gaps
- Use premium and discount to choose where to trade
- Combine the concepts into a complete entry model
:::

### Liquidity

A bank that wants to buy a very large amount cannot just click Buy: it needs enough sellers at once. Sellers are found where many sell orders rest:

- **above obvious highs**, where traders who sold short have their stop losses (a stop on a short position is a buy order) and breakout traders have buy stops;
- **below obvious lows**, where the stops of buyers (sell orders) cluster.

These clusters are **liquidity**. Areas above highs are **buy-side liquidity**; areas below lows are **sell-side liquidity**. The most obvious places are:

- **equal highs or equal lows:** two or more swings at almost the same price, where many traders place their stops;
- the **previous day's and week's highs and lows**, and the **Asian session's high and low**;
- **round numbers**.

### Liquidity sweeps

A **sweep** (or stop hunt) happens when price trades just beyond a liquidity level, triggers the orders resting there, and then reverses. The candle that sweeps typically has a long wick beyond the level and closes back inside. For a large seller, a sweep of the highs provides exactly the buy orders it needed to sell into.

{{figure:liquidity_sweep}}

:::idea
A sweep is not the trade by itself. It tells you that liquidity has been taken and that the move beyond the level was not accepted. The trade comes when structure confirms the reversal: a change of character on the lower timeframe (Chapter 12).
:::

### Displacement and fair value gaps

When a large participant acts, price moves fast in one direction: a **displacement**, made of one or more large-bodied candles. Displacement often leaves a **fair value gap (FVG)**: a three-candle pattern where the high of the first candle and the low of the third do not overlap (for an up-move). Price traded only one way through that gap, so it is "unbalanced", and price often returns to it later.

{{figure:fvg}}

### Premium and discount

Measure the most recent swing (from the lowest low to the highest high of an up-move). The lower half is **discount**; the upper half is **premium**; the middle is **equilibrium**. In an up-trend, buy in discount, not in premium. In a down-trend, sell in premium.

{{figure:premium_discount}}

### Putting it together: an entry model

:::rules A smart-money entry model (sell; buys are the mirror image)
1. **Higher timeframe (H4):** bias is bearish (lower highs and lower lows, or price below the 200 EMA).
2. **Location:** price rallies into premium of the last H4 swing, towards an H4 supply zone or order block.
3. **Liquidity:** price sweeps a clear high (equal highs, the Asian high or the previous day's high).
4. **Confirmation (M15):** a change of character: a close below the most recent higher low, with displacement.
5. **Entry:** at the order block or fair value gap left by the displacement (Chapter 31), on the first return.
6. **Stop:** above the sweep's high, plus a buffer.
7. **Target:** the opposing liquidity: the nearest clear low, or 2-3R.
:::

This model combines all the concepts. Its full version is too discretionary to test exactly, but its core (an impulse that breaks structure, followed by a first return to the last opposing candle) is exactly the order-block strategy of the next chapter, which was tested.

:::mistake Calling every wick a sweep
After the fact, every reversal looks like a sweep of something. Define the levels before price reaches them (equal highs, the Asian high, the previous day's high), and require structural confirmation before acting.
:::

:::takeaways
- Liquidity is clusters of resting orders above highs and below lows.
- A sweep takes liquidity and reverses; displacement and fair value gaps show the footprint of large orders.
- Trade in discount in up-trends and premium in down-trends.
- The entry model: higher-timeframe bias, location, sweep, change of character, entry at the order block or gap, stop beyond the sweep, target at opposing liquidity.
:::

:::exercise
1. Why do stop orders cluster above equal highs?
2. What is a fair value gap, and why does price often return to it?
3. In an uptrend, the last swing runs from 1.1000 to 1.1200. Where is the discount area?
:::

## Strategy 4: Order blocks

> An order block is the last opposite-colour candle before a strong move that broke structure. When price returns to that candle's range for the first time, the orders left there can push it away again.

:::objectives
- Mark an order block exactly, step by step
- Apply the complete rules for buys and sells
- Read real winning and losing trades
- Know where the strategy held up in testing, and the settings a walk-forward test chose for gold
:::

### The idea

Large institutions cannot fill big orders at one price without moving the market. When a burst of buying is strong enough to break the last swing high, it suggests a large participant was active; the last selling candle before that burst marks where they started buying. If price later comes back to that area, unfilled orders may defend it again, and price may turn in the original direction.

### When to use it, and when not

- **Use it** during the London and New York sessions, on instruments that move strongly and cleanly, such as gold, in the direction of the trend.
- **Do not use it** in quiet, choppy markets (impulses are rare and weak), against a strong higher-timeframe trend, or around high-impact news.

### Marking an order block, step by step

1. **Find structure.** Note the last confirmed swing high (three candles on each side).
2. **Wait for an impulse.** A bullish candle with a body of **at least 1.5 ATR** that **closes above** that swing high: a break of structure.
3. **Mark the zone.** Look back at most 5 candles before the impulse for the **last bearish candle**. Its **low** is the bottom of the zone (the **distal** line, where the stop goes) and its **high** is the top (the **proximal** line, where the entry is).
4. **Wait for the first return.** The zone is valid for 24 hours (96 fifteen-minute candles). It is **fresh** until price comes back to it; only the first return is traded.

### The rules

:::rules Order block (buy; sells are the mirror image)
- **Chart:** 15-minute (M15), with the 200 EMA and ATR(14).
- **Setup:** a fresh bullish order block, marked as above.
- **Trend filter:** the entry candle closes above the 200 EMA.
- **Trigger:** a 15-minute candle touches the top of the zone and closes above the zone's bottom. (Stricter "rejection" version: it must also close back above the top of the zone.)
- **Entry:** at market when the trigger candle closes.
- **Stop:** 0.2 ATR below the bottom of the zone.
- **Target:** 2R (standard) or 3R.
- **Time exit:** after 8 hours, or 5 minutes before the 21:00 UTC rollover, whichever comes first.
- **Hours:** trigger candles closing between 07:00 and 17:00 UTC.
- **Skip:** if a buy zone and a sell zone are both touched at once, or if the stop would sit inside the spread.
:::

Sell setups are the mirror image: a bearish impulse closes below the last swing low; the zone is the last bullish candle before it; you sell when price rallies back to the zone's bottom edge, below the 200 EMA, with the stop 0.2 ATR above the zone's top.

### Finding it in MetaTrader 5

1. On an M15 chart, keep the swing highs and lows of the last day marked (or use your eye with the three-candle rule).
2. When a large candle closes beyond the last swing, check its body against 1.5 times the ATR (Data Window).
3. Find the last opposite candle before it and draw a rectangle over its range, extending it to the right. Set an alert at its proximal edge.
4. When price returns, wait for the trigger candle to close, then place the trade with its stop and target.

:::example Sizing an order-block trade
Gold's 15-minute ATR is $4.00 and the zone is 4,010.00 to 4,014.00 (a buy). Price touches the zone and the candle closes with the ask at 4,013.20.
- Stop = 4,010.00 − 0.2 × 4.00 = **4,009.20**. Risk per ounce = 4,013.20 − 4,009.20 = **$4.00**.
- Target at 2R = 4,013.20 + 2 × 4.00 = **4,021.20**.
- Size: risking 0.5% of $10,000 = $50. One lot of gold moves $100 for each $1, so a $4.00 stop costs $400 per lot. 50 ÷ 400 = 0.125 lot, rounded **down** to **0.12 lot**.
:::

### Real trades

{{figure:strategy_trade|order_block:XAUUSD:win}}

{{figure:strategy_trade|order_block:XAUUSD:loss}}

### How it performed in testing

{{table:strategy_stats|order_block}}

The standard rules held up on **gold**, with a positive result in every year tested, and lost money on the three currency pairs. Gold's strong, clean impulses during London and New York suit the idea; the currency pairs produced many weaker impulses and failed zones.

To check that gold's result was not luck, the rules were also put through a **walk-forward test** (Chapter 34): the settings were chosen on 12 months of data, traded unchanged on the next 3 months, and the process repeated, with the last 12 months kept aside and checked once. Supply and demand (next chapter) was tested the same way:

{{table:lab_results}}

The walk-forward test chose stricter settings for gold, compared with the standard rules in the table below: entries only in the London morning, the rejection trigger and a 3R target.

{{table:ob_rules}}

:::idea
Order blocks held up on gold, in every year and in a walk-forward test, while losing on the currency pairs with the same rules. If you trade order blocks, trade them where they have been shown to work, and keep testing.
:::

### Common failures

- **Zones that are not fresh:** the second and third returns fail far more often. Only the first return counts.
- **Weak impulses:** a candle that barely breaks a swing is not displacement. Respect the 1.5-ATR minimum.
- **Fighting the trend:** an order block against the 200 EMA, or against the H4 trend, is a lower-quality trade.
- **Old zones:** after 24 hours the orders that created the zone have usually been filled or cancelled.

:::checklist Order block: before you enter
- Impulse body at least 1.5 ATR, closing beyond the last confirmed swing?
- Zone = last opposite candle within 5 candles before the impulse?
- First return, within 24 hours?
- Entry candle on the right side of the 200 EMA, inside trading hours?
- Stop 0.2 ATR beyond the zone; size calculated; target 2R or 3R?
- No high-impact news within 30 minutes?
:::

:::practice
On gold's M15 chart, go back four weeks and move forward candle by candle. Mark every impulse that breaks structure, draw its order block, and record whether the first return produced a trade by the rules and how it ended. Compare your win rate and average R with the test.
:::

:::takeaways
- An order block is the last opposite candle before an impulse of at least 1.5 ATR that breaks structure.
- Trade only the first return, within 24 hours, with the trend, during active hours; stop beyond the zone; target 2R or 3R.
- In testing, order blocks held up on gold, including in a walk-forward test, and lost on the currency pairs.
:::

:::exercise
1. List the conditions for a bullish order block, in order.
2. Gold's ATR is $5. The bearish zone is 4,200.0 to 4,205.0. Where does the stop go, and where is a 2R target if the entry is 4,200.4?
3. Why trade only the first return to a zone?
4. What is the difference between the "touch" and "rejection" triggers?
:::

## Strategy 5: Supply and demand zones

> Supply and demand trading marks the pause (the base) from which price exploded, and waits for price to return to it. It is a close cousin of order blocks, with a different way of drawing the zone.

:::objectives
- Identify the four base formations
- Mark a demand or supply zone exactly
- Judge zone quality
- Know how the strategy performed in testing
:::

### The idea

Before a strong move, price often pauses for a few small candles while a large participant builds a position: the **base**. Then price leaves the base explosively: the **leg-out**. If the participant could not fill all its orders, some remain at the base, and the first return to it can be met by those orders.

{{figure:sd_types}}

### Marking the zone

1. **Base:** 1 to 3 small candles in a row, each with a range of no more than 0.8 ATR.
2. **Leg-out:** a large candle (body of at least 1.5 ATR) that leaves the base and closes beyond it. A rally creates a **demand** zone; a drop creates a **supply** zone.
3. **Zone edges:** for demand, the **distal** line is the lowest wick in the base and the **proximal** line is the highest candle body in the base. Supply mirrors this (highest wick, lowest body).

### Judging zone quality

| Quality factor | Stronger zone | Weaker zone |
|---|---|---|
| Freshness | Never returned to | Already tested |
| Leg-out | Large, fast, several candles | One modest candle |
| Time in the base | 1-3 candles | Many candles |
| Higher timeframe | In line with the H4 trend | Against it |
| Location | In discount (demand) or premium (supply) | In the middle of a range |

### The rules

:::rules Supply and demand (demand buy; supply sells are the mirror image)
- **Chart:** 15-minute (M15), with the 200 EMA and ATR(14).
- **Setup:** a fresh demand zone, marked as above, formed within the last 24 hours.
- **Trend filter:** the entry candle closes above the 200 EMA.
- **Trigger:** a candle touches the proximal line and closes above the distal line (stricter: closes back above the proximal line).
- **Entry:** at market at the trigger candle's close.
- **Stop:** 0.2 ATR below the distal line.
- **Target:** 2R.
- **Time exit and hours:** as for order blocks (8 hours or before rollover; 07:00-17:00 UTC).
:::

### Real trades

{{figure:strategy_trade|supply_demand:XAUUSD:win}}

{{figure:strategy_trade|supply_demand:XAUUSD:loss}}

### How it performed in testing

{{table:strategy_stats|supply_demand}}

With these rules, supply and demand **lost money on all four instruments**, and the walk-forward test in Chapter 31 confirmed it. The strict definition (small base, big leg-out) produced relatively few trades, and the zones were often broken on the first return.

:::idea
Two strategies built on the same idea, institutional orders resting at a zone, gave opposite results on gold. The difference is in the details: which zones qualify, how many there are and where the stop sits. That is why intuition is not enough and why every rule must be tested. If you like supply and demand, use the quality factors above to design a stricter version, and test it before trading it.
:::

:::takeaways
- A demand (supply) zone is a base of small candles followed by an explosive move up (down).
- Distal = stop side, proximal = entry side; only fresh zones are traded.
- Judge zones by freshness, leg-out strength, time in base, higher-timeframe agreement and location.
- In testing, this version lost money on every instrument: a reminder to test every idea.
:::

:::exercise
1. Define the distal and proximal lines of a demand zone.
2. How does a supply and demand zone differ from an order block?
3. Name three quality factors you would add to improve the strategy, and how you would test them.
:::

## Trade management

> Entries get all the attention, but exits decide most of the result. Managing a trade means deciding in advance how you will take profit, when you will accept a loss, and what you will do while you wait.

:::objectives
- Choose between market, limit and confirmation entries
- Compare fixed targets with real data
- Use partial profits, break-even and trailing stops correctly
- Handle news, weekends and the urge to interfere
:::

### Entry methods

| Method | How | Advantage | Disadvantage |
|---|---|---|---|
| Market at the trigger close | Enter when the trigger candle closes | Simple, objective, never misses a valid signal | Entry price is wherever the candle closed |
| Limit at the zone | A pending limit order at the zone's edge, stop and target attached | Better price, no need to watch | Fills on moves that slice straight through the zone |
| Confirmation on a lower timeframe | Wait for a change of character on M5 inside the zone | Tighter stop, larger R | Misses fast reversals; more decisions |

All strategies in this book use the first method, which is the easiest to test and follow.

### Targets: what the data says

The tables below take the same entries of two tested strategies and change only the target:

{{table:exit_rr|order_block:XAUUSD}}

{{table:exit_rr|trend_pullback:EURUSD}}

A larger target wins less often but, for both strategies, the average result improved as the target grew from 1R to 3R. Two cautions: first, choosing the best target after seeing these results is itself a form of optimisation, so expect less in the future; second, a 3R strategy has longer losing streaks, which you must be able to sit through (Chapter 37).

### Partial profits and break-even

- **Partial profit:** close part of the position (for example half) at 1R or 1.5R, and leave the rest for the full target.
- **Break-even stop:** after a partial profit, move the stop to the entry price, so the rest of the trade cannot lose.

These feel good, because you bank something on more trades, but they cut the size of your best winners. Whether they improve a strategy must be tested; for strategies whose edge comes from a minority of large wins, they often reduce it.

### Trailing stops

- **Structure trail:** after the trade reaches 2R, move the stop behind each new swing low (for a buy).
- **ATR trail:** keep the stop at a fixed number of ATRs (for example 2) behind the highest close.
- **Moving-average trail:** exit when a candle closes beyond the 50 EMA.

Trailing stops let winners run in strong trends but give back part of every move. They suit swing and position trading more than short day trades.

### Time exits

Every strategy in this book has a time exit. A trade that has not reached its target or stop after the expected time is usually a trade whose idea did not play out. Closing it frees your risk for the next opportunity and, for day trades, avoids the swap and overnight risk.

### While the trade is open

- **News:** decide in the plan whether open trades stay through high-impact news. Most short-term traders close or reduce them; swing traders with wide stops usually hold.
- **Weekends:** day trades are closed by Friday evening; swing trades follow the plan's weekend rule.
- **Do not interfere:** the most common management mistake is closing a trade early because it moved against you a little, or because it is "enough" profit. If your rules say hold, hold.

:::rules Writing your management rules
1. Entry method (market at close, limit, or confirmation).
2. Target (fixed R or structure) and whether you take a partial profit.
3. When the stop moves (never, at break-even after X, trailing by Y) and how.
4. Time exit.
5. What happens at news, at the end of the session and at the weekend.
:::

:::takeaways
- Choose an entry method you can follow and test; market at the trigger close is the simplest.
- In testing, larger fixed targets (up to 3R) improved the average result of both strategies, but beware of choosing settings after seeing the results.
- Partial profits, break-even and trailing stops change a strategy's statistics; test them before using them.
- Write the management rules in advance and do not interfere.
:::

:::exercise
1. What are the advantages and disadvantages of a limit order at the zone?
2. Why might taking partial profits reduce a strategy's expectancy?
3. Write management rules for a day-trading strategy with a 2R target.
:::

## Testing a strategy yourself

> A strategy you have not tested is a hope. Testing is how you find out, cheaply and quickly, whether a set of rules has an edge on the market you want to trade, and what its losing streaks look like before you live through them.

:::objectives
- Backtest a strategy by hand on MetaTrader 5 charts
- Record the results and calculate the key statistics
- Understand overfitting, out-of-sample testing and walk-forward testing
- Forward-test on a demo account before risking money
:::

### Manual backtesting, step by step

1. **Write the rules first**, completely (Chapter 26). No changes during the test.
2. **Choose the market and period:** one instrument, at least 6-12 months, enough for 50-100 trades.
3. **Hide the future:** open the chart, turn off Auto Scroll, scroll back to the start date, and move forward **one candle at a time** with the arrow key. Never look ahead.
4. **At each candle, apply the rules.** When a setup and trigger appear, record the trade: date, direction, entry, stop, target.
5. **Move forward to the outcome** (stop, target or time exit) and record the exit and the result in R.
6. **Include costs:** subtract the typical spread for that hour (in R) from every trade.
7. **Calculate the statistics** at the end, not during the test.

### The record sheet

| Column | Example |
|---|---|
| Date and time (UTC) | 2026-10-05 12:15 |
| Instrument, direction | XAU/USD, sell |
| Setup notes | Bearish OB 4,159.0-4,167.0 |
| Entry, stop, target | 4,156.9 / 4,168.4 / 4,134.1 |
| Exit reason | Target |
| Result (R), after costs | +1.99R |
| Rules fully followed? | Yes |

### The statistics to calculate

- **Number of trades:** fewer than 30 tells you little; 100 or more is better.
- **Win rate** and **average win / average loss** in R.
- **Expectancy:** the average R per trade. This is the number that matters most.
- **Profit factor:** total won ÷ total lost.
- **Maximum drawdown** in R and the **longest losing streak.**
- **Results by year or quarter:** a strategy that made all its money in one month is fragile.

### Overfitting

If you try enough variations of a strategy on the same data, some will look excellent purely by chance. They fit the noise of the past, not a real edge, and they fail on new data. This is **overfitting**, and it is the main reason backtests promise more than live trading delivers. The table and charts below show it on a real example: the order-block settings that a walk-forward test chose for gold, run over the whole history, including the period they were chosen on.

{{table:ob_stats}}

{{figure:r_hist}}

{{figure:ob_equity}}

Compare these whole-history figures with the walk-forward results in Chapter 31: the honest out-of-sample result was much more modest. Expect your live results to resemble the out-of-sample numbers, not the flattering ones.

### Out-of-sample and walk-forward testing

The cure for overfitting is to judge a strategy only on data it was **not** tuned on:

1. **Split** your data: develop and adjust the rules on the first part (in-sample), then test them once, unchanged, on the second part (out-of-sample).
2. **Walk forward:** choose settings on 12 months, trade them unchanged on the next 3, move forward 3 months and repeat. Only the combined test slices count.
3. **Keep a holdout:** the most recent months, untouched until the very end, and looked at once.

{{figure:walkforward_scheme}}

{{figure:wf_folds}}

### Forward testing on demo

After a successful backtest, trade the exact rules on a demo account in real time for at least 30 trades (often two to three months). Compare:

- the number of setups per month;
- the win rate and expectancy;
- the actual spread and slippage you got.

If the demo results are within a reasonable range of the backtest, the strategy is ready for a small live account. If not, find out why before going further.

:::mistake Changing the rules during the test
"That trade does not count, the stop was obviously in a bad place." Every change you make during the test, after seeing the outcome, makes the results look better than they are. Finish the test with the rules as written; change them only afterwards, and then test the new version on new data.
:::

:::takeaways
- Backtest by hand: written rules, hidden future, one candle at a time, every trade recorded with costs.
- Judge by expectancy, profit factor, drawdown, streaks and consistency over time, on at least 50-100 trades.
- Overfitting makes the best backtest look much better than reality; trust out-of-sample and walk-forward results.
- Forward-test on demo before risking money.
:::

:::exercise
1. Why must you hide the future when backtesting by hand?
2. What is overfitting, and how does walk-forward testing protect against it?
3. A backtest shows +0.5R per trade over 20 trades. What would you do next?
4. Why must the holdout be looked at only once?
:::

## Your trading plan

> A trading plan is your strategy, your risk rules and your routine, written down so completely that you could hand it to someone else. It is the document you trade from every day.

:::objectives
- Know every section of a complete trading plan
- Read a fully worked example plan
- Write, version and review your own plan
:::

### The sections of a plan

| Section | What it must say |
|---|---|
| Goals | Process goals for the next three months (not money targets) |
| Style and schedule | Style, session, days and hours (UTC and Kampala) |
| Instruments | Which instruments, and why (tested fit) |
| Analysis routine | Top-down steps before each session |
| Strategies | The exact rules of each strategy: setup, trigger, entry, stop, exits, filters |
| Risk rules | Risk per trade, daily, weekly and drawdown limits, maximum open trades |
| Trade management | Partials, stop moves, time exits, news and weekend rules |
| Record keeping | What goes into the journal, and when |
| Review | Weekly and monthly review steps; when the plan may be changed |
| Version | Version number and date |

### A worked example plan

:::example Trading plan, version 1 (example)
**Goals (next 90 days):** follow the plan on 100% of trades; journal every trade; 40 or more demo trades; no breach of the daily loss limit.

**Style and schedule:** day trading, Monday to Friday. London session 07:00-12:00 UTC (10:00-15:00 Kampala) on days off work; otherwise the overlap 12:00-16:00 UTC (15:00-19:00 Kampala).

**Instruments:** gold (order blocks, which held up in testing) and EUR/USD (trend pullback, which held up in testing).

**Routine:** 30 minutes before the session: calendar, top-down analysis on H4 and H1, levels, if-then plans, alerts.

**Strategy A: order blocks on gold (M15):** rules as in Chapter 31, rejection trigger, 3R target, entries 07:00-12:00 UTC only.

**Strategy B: trend pullback on EUR/USD (H1):** rules as in Chapter 27, 2R target, 72-hour time exit.

**Risk:** 0.5% per trade; stop for the day at −2% or after two losses in a row; stop for the week at −4%; maximum two open trades; at most one per instrument.

**Management:** no partial profits, no stop moves; time exits as in the strategies; no new trades 30 minutes either side of high-impact USD news; close day trades before 20:30 UTC on Fridays.

**Records:** every trade in the journal with screenshots at entry and exit; rule compliance yes/no.

**Review:** every Saturday: compliance, expectancy, drawdown, setups missed. Monthly: compare with the tested results. The plan may change only at the monthly review, and every change is tested first and saved as a new version.
:::

### Living with your plan

- **Print it** and keep it next to your screen.
- **Trade only what is in it.** A setup that is not in the plan is not a trade, however good it looks.
- **Version it.** Every change gets a new version number and date, so you always know which rules produced which results.
- **Review on schedule, not in the moment.** The worst time to change a plan is during a losing streak; the best time is at a planned review, with data.

:::takeaways
- A plan covers goals, schedule, instruments, routine, strategies, risk, management, records, review and version.
- Trade only what the plan contains; change it only at planned reviews, after testing.
- Appendix E has a blank template.
:::

:::exercise
1. Write version 1 of your own trading plan using the template in Appendix E.
2. Why are process goals better than money targets for the first 90 days?
3. Which sections of the example plan protect the account rather than find trades?
:::
