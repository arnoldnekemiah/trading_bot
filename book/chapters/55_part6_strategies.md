# Strategies step by step

This is the heart of the book. Each strategy is taught as a complete playbook: why it works, when to use it and when not to, the exact rules, how to find it on your charts, real winning and losing trades, how it performed when tested on nearly four years of data with real costs, and how it fails. The part ends with trade management, how to test any strategy yourself and how to write your trading plan.

## The anatomy of a strategy

> A strategy is a complete set of rules that a stranger could follow and take exactly the same trades as you. Anything less is an opinion.

:::objectives
- Know the eight parts every strategy must define
- Understand edge, expectancy and why most strategies do not have one
- Read the test results shown for every strategy in this part
:::

### The eight parts of a strategy

| Part | Question it answers | Example (trend pullback) |
|---|---|---|
| Market condition | When does this strategy apply? | A trending market |
| Instruments and timeframe | Where and on which chart? | EUR/USD, one-hour chart |
| Setup | What must the chart show? | A pullback to the 50 EMA in an uptrend |
| Trigger | What exact event says "now"? | A candle closes above the previous candle's high |
| Entry | At what price? | Market order at the trigger candle's close |
| Stop loss | Where is the idea wrong? | Below the pullback's low, plus a buffer |
| Exits | Where do you take profit or give up? | 2R target; time exit after 3 days |
| Filters | When do you not trade, even with a setup? | Outside trading hours; around high-impact news |

If any of the eight is left to judgement ("enter when it looks strong"), you cannot test the strategy, you cannot follow it consistently, and you cannot tell after a losing month whether the strategy or your judgement failed.

### Location, trigger, risk

Every good trade combines three things:

1. **Location:** the trade happens at a place where large orders are likely: a trend's pullback area, a range edge, a zone where a strong move started, a broken level being retested.
2. **Trigger:** an exact, closed-candle event that shows the market reacting at that location.
3. **Defined risk:** a stop where the idea is clearly wrong, and a size that risks a fixed fraction of the account.

### Edge

An **edge** is a positive expectancy after all costs: over many trades, the average result (in R) is above zero. Most simple trading ideas have no edge once spreads, swaps and slippage are counted, or have one only on some instruments and in some periods. That is not a reason for despair; it is the reason to test.

### How the strategies in this part were tested

Every strategy was tested exactly as written, with these conditions:

- **Data:** Exness one-minute and higher-timeframe prices for EUR/USD, GBP/USD, USD/JPY and gold, from January 2023 to October 2026.
- **Costs:** entries at the real bid and ask of the moment, adverse slippage on market fills and stops, real overnight swaps.
- **Exits:** every stop and target checked against one-minute candles; when one minute touched both, the stop was assumed to come first.
- **Risk:** 0.5% of equity per trade; at most one trade per instrument per day.
- **No optimisation:** the settings in each chapter were fixed before testing and never tuned to the results.

The results tables show, for each instrument: the number of trades, the win rate, the average result per trade (expectancy) in R, the profit factor, the worst drawdown in R, and the total R for each year.

:::idea
No strategy in this part works on every instrument in every year. That is the most important lesson of this book: a strategy is only as good as its tested fit with a particular market. Some combinations held up well; others lost money. You will see both, so that you learn to judge, not to believe.
:::

:::takeaways
- A strategy defines market condition, instruments and timeframe, setup, trigger, entry, stop, exits and filters.
- Good trades combine location, trigger and defined risk.
- An edge is positive expectancy after costs; it must be measured, not assumed.
:::

:::exercise
1. Name the eight parts of a strategy.
2. "Buy when the trend looks strong and the RSI is low." Which parts are missing?
3. Why were the strategies in this part tested without optimising their settings?
:::

## Strategy 1: Trend pullback

> The trend is your friend, but only if you enter at the right moment. The trend pullback buys the dip in an uptrend (or sells the rally in a downtrend) at the point where the dip shows signs of ending.

:::objectives
- Identify a tradeable trend with moving averages and structure
- Recognise a pullback and its end
- Apply the exact rules: setup, trigger, entry, stop, target and exits
- Know where and when this strategy held up in testing
:::

### The idea

Trends move in waves: an impulse, a pullback, another impulse (Chapter 12). Buying during an impulse means buying after the move; buying at the end of a pullback means buying at a better price, with a stop just below the pullback's low. The 50-period EMA acts as a moving "value area": in a healthy trend, pullbacks often stop near it. The 200-period EMA defines the trend itself.

### When to use it, and when not

- **Use it** when the market is clearly trending: the 50 EMA above a rising 200 EMA, with higher highs and higher lows (for buys).
- **Do not use it** in ranges (the EMAs are flat and tangled), after a trend has made a very extended run far from the averages, or just before high-impact news.

### The rules

:::rules Trend pullback (buy; sells are the mirror image)
- **Chart:** one-hour (H1). Higher-timeframe check on H4.
- **Trend:** the 50 EMA is above the 200 EMA; the 200 EMA is higher than it was 20 candles ago; the candle closes above the 50 EMA.
- **A real trend leg first:** within the 10 candles before the pullback, price reached at least 1 ATR above the 50 EMA.
- **Pullback:** the low of the current or the previous candle comes within 0.3 ATR of the 50 EMA (or below it).
- **Trigger:** the current candle closes **bullish** (close above open) **and above the previous candle's high**.
- **Entry:** buy at market when the trigger candle closes.
- **Stop:** 0.2 ATR below the lowest low of the last 5 candles. Skip the trade if the stop is closer than 0.5 ATR or further than 3 ATR.
- **Target:** 2R.
- **Time exit:** close the trade after 72 hours if neither stop nor target was hit.
- **Hours:** only trigger candles that close between 07:00 and 19:00 UTC; at most one trade per instrument per day.
- **Filters (recommended):** no new trades 30 minutes before or after high-impact news; no new trades after 20:00 UTC on Friday.
:::

### Finding it in MetaTrader 5

1. Open an H1 chart with your template (50 and 200 EMAs, ATR(14)).
2. Check the trend: is the 50 EMA above the 200, and is the 200 rising? Is price above the 50?
3. Wait for price to pull back towards the 50 EMA. Set a price alert at the 50 EMA's level plus 0.3 ATR so you do not have to watch.
4. When the alert fires, watch for a candle that closes green and above the previous candle's high.
5. At its close, measure the lowest low of the last five candles, subtract 0.2 ATR (read the ATR value in the Data Window): that is your stop.
6. Calculate the size from the stop distance (Chapter 17), set the target at 2R, and place the order with both.

:::example Sizing a trend pullback on EUR/USD
The trigger candle closes with the ask at 1.12460. The lowest low of the last five candles is 1.12290 and the ATR is 0.00110 (11 pips). Stop = 1.12290 − 0.2 × 0.00110 = **1.12268** (19.2 pips below the entry). Target = 1.12460 + 2 × 0.00192 = **1.12844**. With $10,000 at 0.5% risk ($50): 50 ÷ (19.2 × $10) = 0.26 lot.
:::

### Real trades

{{figure:strategy_trade|trend_pullback:EURUSD:win}}

{{figure:strategy_trade|trend_pullback:EURUSD:loss}}

### How it performed in testing

{{table:strategy_stats|trend_pullback}}

What the results show:

- On **EUR/USD**, the strategy made money with the standard settings, with a positive result in three of the four years.
- On **GBP/USD, USD/JPY and gold**, the same rules were roughly break-even or slightly negative after costs. Gold's large, fast swings and GBP/USD's choppier behaviour did not suit this particular definition of a pullback.
- Even on EUR/USD, a whole year (2025) was negative. A trader who started that year might have abandoned a strategy that was fine over four years.

### Variations to test

These are common improvements. Test any of them before using it (Chapter 35):

- **Higher-timeframe agreement:** take H1 trades only when the H4 chart is also trending in the same direction.
- **Fibonacci depth:** require the pullback to reach the 38.2-61.8% retracement of the last impulse.
- **Larger target:** a 3R target (Chapter 34 shows its effect on this strategy).
- **Swing version:** the same rules on the four-hour chart, with wider stops and fewer trades.

:::mistake Buying every dip
In a strong downtrend that is just starting, the first "pullbacks" in the old uptrend are actually the beginning of the reversal. The rules protect you by demanding a rising 200 EMA and the 50 above the 200; never skip those conditions because a dip "looks cheap".
:::

:::checklist Trend pullback: before you enter
- 50 EMA above a rising 200 EMA (or below a falling one for sells)?
- A real trend leg of at least 1 ATR beyond the 50 EMA before the pullback?
- Pullback reached within 0.3 ATR of the 50 EMA?
- Trigger candle closed in the trend direction and beyond the previous candle's extreme?
- Stop between 0.5 and 3 ATR away?
- No high-impact news within 30 minutes; inside trading hours?
:::

:::practice
Scroll back six months on the H1 chart of EUR/USD with the Auto Scroll button turned off. Move forward one candle at a time (so you never see the future) and record every setup that meets the rules, with its entry, stop, target and outcome. Compare your count with the test above.
:::

:::takeaways
- Trend pullbacks buy the end of a dip in an uptrend: trend filter, pullback to the 50 EMA, trigger candle, stop below the pullback low, 2R target.
- In testing, the standard rules held up on EUR/USD but not on the other instruments.
- Every rule is there for a reason; do not drop the trend conditions because a dip looks attractive.
:::

:::exercise
1. List the trend conditions for a buy.
2. A sell trigger closes at 1.27350; the highest high of the last 5 candles is 1.27540 and ATR is 0.00150. Where are the stop and the 2R target?
3. Why does the strategy require price to have moved at least 1 ATR beyond the 50 EMA before the pullback?
:::

## Strategy 2: Breakouts

> A breakout trader waits for price to escape a range and joins the move. The challenge is the false breakout: price pokes out, traps the breakout traders, and snaps back.

:::objectives
- Understand why breakouts happen and why many fail
- Trade the Asian-range breakout with exact rules
- Use the break-and-retest variant
- Know how the breakout performed in testing
:::

### The idea

During quiet periods, orders build up above and below the range: stop orders of traders on the wrong side, and breakout orders of traders waiting to join. When the range breaks, those orders fill at once and can push price far. The **Asian session**, when Europe and America sleep, often forms a quiet range; the **London open** brings the volume that breaks it.

### When to use it, and when not

- **Use it** at the London open, when the Asian range is narrow compared with the usual daily movement, ideally in the direction of the higher-timeframe trend.
- **Do not use it** when the Asian range is already very wide (much of the day's movement is used up), on days with high-impact news early in London, or on Mondays after a weekend gap.

### The rules

:::rules Asian-range breakout
- **Chart:** 15-minute (M15).
- **The range:** the highest high and lowest low of the candles from 00:00 to 07:00 UTC (03:00 to 10:00 in Kampala).
- **Trigger:** between 07:00 and 11:00 UTC, the first 15-minute candle that **closes above the range high plus 0.1 ATR** (buy) or **below the range low minus 0.1 ATR** (sell), where the previous candle closed inside.
- **Entry:** at market when the trigger candle closes.
- **Stop:** the middle of the Asian range.
- **Target:** 1.5R.
- **Time exit:** close at 16:00 UTC if neither stop nor target was hit.
- **Limit:** one breakout trade per instrument per day; skip days when the range is incomplete (holidays).
:::

### Finding it in MetaTrader 5

1. On an M15 chart, draw a rectangle (*Insert → Objects → Shapes → Rectangle*) from the 00:00 UTC candle to the 06:45 UTC candle, covering its high and low. Check your broker's server time: Exness shows UTC; many brokers show UTC + 2 or + 3.
2. Read the ATR and set two alerts: range high + 0.1 ATR and range low − 0.1 ATR.
3. When a candle closes beyond a line, enter at market with the stop at the range's middle and the target at 1.5R.

{{figure:breakout_example}}

### Real trades

{{figure:strategy_trade|session_breakout:XAUUSD:win}}

{{figure:strategy_trade|session_breakout:XAUUSD:loss}}

### How it performed in testing

{{table:strategy_stats|session_breakout}}

The plain breakout did **not** hold up: it lost money on EUR/USD and GBP/USD and was roughly break-even on USD/JPY and gold, with big swings from year to year. False breakouts and the cost of entering at the moment of fastest movement ate the edge. This is typical of simple breakout rules, which is why most professional breakout traders add filters or wait for a retest.

A stricter version did better on gold. In the walk-forward test (Chapter 35), which compared five strategies on four instruments, the settings chosen for gold read every time on the **London clock**, so the range always ends at the London open whatever the daylight-saving season: the range from 00:00 to 08:00 London time, a 0.2 ATR buffer, breakouts only until 09:00 London time and only in the direction of the 200 EMA, days with a range wider than 5 ATR skipped, a stop 1.5 ATR from the entry, a 1.5R target and the exit at 16:00 London time. Out of sample it had the best result of the five strategies on gold, and it stayed positive in the final 12 months kept aside. On the currency pairs it lost:

{{table:lab_results|session_breakout}}

### The break-and-retest variant

Instead of buying the first close beyond the range, wait for price to **come back to the broken level** and show that it now acts as support (role reversal, Chapter 13):

:::rules Break and retest (buy; sells are the mirror image)
- A candle closes above a clear level: the Asian high, the previous day's high or an H4 resistance zone.
- Wait for price to return to the broken level within the next few hours.
- **Trigger:** a bullish candle (pin bar or engulfing) closes back above the level at the retest.
- **Stop:** below the retest's low, plus 0.2 ATR.
- **Target:** 2R, or the next resistance zone if it is at least 2R away.
- **Cancel** the idea if price closes back inside the range by more than a quarter of its height.
:::

The retest gives a better entry price and a tighter stop, and filters out many false breakouts (they never retest; they simply fall back). The cost is that strong breakouts often run without a retest, so you miss them. This variant was not tested in this book; test it yourself before trading it.

### Filters worth testing

- Trade breakouts only in the direction of the H4 200 EMA.
- Skip days when the Asian range is larger than a set fraction of the average daily range (the move is used up).
- Skip the first 15 minutes after a high-impact release.

:::checklist Breakout: before you enter
- Range marked correctly from 00:00 to 07:00 UTC in your platform's time?
- First close beyond the range plus buffer, between 07:00 and 11:00 UTC?
- No high-impact news in the next 30 minutes?
- Stop at the range middle; size calculated; target 1.5R; exit at 16:00 UTC?
:::

:::takeaways
- Breakouts join the move out of a quiet range; their enemy is the false breakout.
- The plain Asian-range breakout did not hold up in testing after costs; a stricter version on the London clock held up on gold in a walk-forward test, and lost on the currency pairs.
- The break-and-retest variant trades the role reversal of the broken level; it must be tested before use.
:::

:::exercise
1. Why does the London open often break the Asian range?
2. The Asian range is 1.2710-1.2750. Where is the stop for a breakout buy, and where is the 1.5R target if you enter at 1.2758?
3. How does the break-and-retest variant reduce false breakouts, and what is its cost?
:::

## Strategy 3: Range trading

> When the market goes sideways, trend strategies bleed. Range traders do the opposite: they sell near the top of the range and buy near the bottom, betting on a return to the middle.

:::objectives
- Recognise a range objectively
- Trade the range reversal with Bollinger Bands and RSI
- Manage the risk of the range breaking
- Know how the range reversal performed in testing
:::

### The idea

In a range, buyers and sellers are balanced. Every move to the edge meets the other side's orders and returns towards the middle, where the "fair" price is. Bollinger Bands measure how far price has stretched from its average; RSI measures how exhausted the move is. A rejection candle at the outer band, with RSI at an extreme, signals that the stretch is over.

### When to use it, and when not

- **Use it** when the 200 EMA is flat and price oscillates around it, with clear swing highs and lows at similar levels.
- **Do not use it** when a trend is starting (the EMA slopes, bands widen sharply, candles become large and one-directional), or before high-impact news that could break the range.

### The rules

:::rules Range reversal (sell; buys are the mirror image)
- **Chart:** one-hour (H1), with Bollinger Bands (20, 2), RSI(14) and the 200 EMA.
- **Range condition:** the 200 EMA has moved less than 1.5 ATR over the last 50 candles (it is flat).
- **Setup:** the candle's high reaches the **upper Bollinger Band** and RSI is **70 or higher**.
- **Trigger:** the candle closes **bearish** (close below open) and **back inside** the upper band.
- **Entry:** sell at market at the candle's close.
- **Stop:** 0.3 ATR above the highest high of the last 3 candles.
- **Target:** the middle band (the 20-period average) at the time of entry. **Skip** the trade if the middle band is less than 1R away.
- **Time exit:** close after 24 hours.
- **Hours:** trigger candles closing between 07:00 and 19:00 UTC.
:::

### Finding it in MetaTrader 5

1. Add Bollinger Bands (20, 2), RSI(14) with levels 30 and 70, and the 200 EMA to an H1 chart.
2. Check that the 200 EMA is flat: measure its change over the last 50 candles with the crosshair and compare with the ATR.
3. Set alerts at the upper and lower bands (update them each session, since the bands move).
4. When price reaches a band with RSI beyond 70 or 30, wait for the candle to close back inside with the right colour.
5. Measure the stop, check that the middle band is at least 1R away, size and place the trade.

### Real trades

{{figure:strategy_trade|range_reversal:XAUUSD:win}}

{{figure:strategy_trade|range_reversal:XAUUSD:loss}}

### How it performed in testing

{{table:strategy_stats|range_reversal}}

The strict range condition means few trades: a few dozen per instrument over nearly four years. The results were mixed: slightly positive on GBP/USD and gold, negative on EUR/USD and USD/JPY, and with so few trades none of them is statistically convincing. Range trading is often described as a high-win-rate style; in this test the win rate was no higher than the trend pullback's, because the middle band was often well beyond 1R away, and every range break produced a full loss. The losing trade above shows the danger: a sell into a rally that turned into a trend.

:::idea
Range trading works best on higher timeframes, where the range is wide compared with the spread. On short timeframes in quiet hours, the spread can be as large as the distance to the middle of the range, which destroys the edge. A one-hour range during the London session is a far better candidate than a five-minute range at midnight.
:::

:::mistake Fading a breakout
The worst range trade is selling the top of a range just as it breaks into a new trend. Protect yourself with the flat-EMA condition, by never moving the stop, and by not selling the third or fourth test of the same high in a short time (Chapter 13: repeated tests weaken a level).
:::

:::checklist Range reversal: before you enter
- 200 EMA flat (moved less than 1.5 ATR in 50 candles)?
- Candle reached the outer band, with RSI at or beyond 70 (30 for buys)?
- Candle closed back inside the band, in the reversal direction?
- Middle band at least 1R away?
- No high-impact news coming; inside trading hours?
:::

:::takeaways
- Range trading fades the edges of a balanced market back to the middle.
- Require a flat 200 EMA, a band touch with an RSI extreme, and a rejection candle back inside.
- In testing, trades were few and the results mixed; range trading needs wide ranges relative to the spread.
:::

:::exercise
1. How do you check, objectively, that a market is ranging?
2. Why is the target the middle band, and why skip trades where it is less than 1R away?
3. What is the main risk of range trading, and which rule limits it?
:::
