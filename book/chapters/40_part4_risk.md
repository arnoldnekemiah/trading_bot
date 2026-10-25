# Risk management

A strategy decides which trades to take. Risk management decides whether you are still trading next year. It is the least exciting part of trading and by far the most valuable: a mediocre strategy with excellent risk control survives, while an excellent strategy with poor risk control eventually blows up. This part comes before the strategies on purpose: every strategy in Part VI assumes you size every trade with the method below.

## Position sizing

> The right question is never "how many lots can I afford?" but "how much am I willing to lose if this trade is wrong?". The lot size follows from the answer.

:::objectives
- Size any trade from a fixed percentage of the account
- Do the calculation by hand for any instrument, including rounding down
- Choose your own risk per trade
- Understand the minimum-lot problem on small accounts
:::

### The fixed-percentage method

1. Decide the **risk per trade** as a percentage of equity. Common guidance is 1-2%; this book recommends **0.5-1%** while you learn.
2. Find the **stop loss** from the chart: where the trade idea is proven wrong (Chapter 18).
3. Calculate the **loss per lot** if the stop is hit: stop distance ÷ tick size × tick value (or: stop in pips × pip value per lot).
4. **Lots = risk money ÷ loss per lot**, rounded **down** to the broker's lot step.

:::example Sizing a EUR/USD trade
Equity $10,000, risk 0.5% = **$50**. The stop is 20 pips away. One pip on one lot is $10, so the loss per lot is 20 × $10 = **$200**. Lots = 50 ÷ 200 = **0.25 lot**.

If the stop had to be 32 pips away, the loss per lot would be $320 and the size 50 ÷ 320 = 0.156, rounded down to **0.15 lot**. The wider stop means a smaller position, so the money at risk stays the same.
:::

:::example Sizing a gold trade
Equity $5,000, risk 1% = **$50**. You buy gold at 4,152.40 with the stop at 4,146.10: a distance of $6.30 per ounce. One lot is 100 ounces, so the loss per lot is 6.30 × 100 = **$630**. Lots = 50 ÷ 630 = 0.079, rounded down to **0.07 lot**, which risks $44.10.
:::

The table below applies the same formula to every instrument in the book, with a typical day-trading stop of 1.5 times the median 15-minute ATR.

{{table:sizing}}

:::idea
Rounding **down** means the real risk is always at or below your limit, never above. Rounding to the nearest lot could add up to half a lot step of extra risk on every trade.
:::

### Choosing your risk per trade

| Risk per trade | Suits | Ten losses in a row costs |
|---|---|---|
| 0.25-0.5% | Learning, new strategies, small edge | about 2.5-5% |
| 1% | An experienced trader with a tested strategy | about 10% |
| 2% | The upper limit most professionals accept | about 18% |
| 5% or more | Gambling: ordinary losing streaks become disasters | about 40% or more |

Ten losses in a row sounds rare, but Chapter 38 shows it is normal over a few hundred trades for many strategies. Choose a risk you could sit through ten times in a row without changing your behaviour.

### Why risk a percentage of current equity

Risking a fixed percentage means positions shrink automatically after losses and grow after gains. After a losing streak you are trading smaller, which slows the damage; after a good run you compound. It also means a single trade with a correctly placed stop can never take more than a small slice of the account.

### The minimum-lot problem

The smallest trade is usually 0.01 lot. On a small account, even that can be too big for a sensible stop:

{{table:small_account}}

If the smallest possible trade risks more than your limit, the correct answer is **not to take the trade**. Choose an instrument with a smaller pip value (EUR/USD instead of gold), a setup on a lower timeframe with a tighter stop, or a larger account. Never squeeze the stop to make the size fit: the stop belongs to the chart, not to your wallet.

:::practice
For each of your three instruments, calculate the position size for a $1,000, a $5,000 and a $10,000 account risking 1%, with stops of 10, 25 and 50 pips (gold: 100, 250 and 500 pips). Check your answers with the formula and keep the table next to your screen.
:::

:::takeaways
- Size from the stop: lots = risk money ÷ loss per lot at the stop.
- Risk a small fixed percentage of current equity; 0.5-1% while learning.
- Round down. If even the minimum lot risks too much, skip the trade.
:::

:::exercise
1. Equity $5,000, risk 1%, stop 25 pips on GBP/USD. How many lots?
2. Same account, gold, stop $8.00 per ounce (one lot = 100 ounces). How many lots at 1% risk?
3. Why does sizing from a fixed percentage of equity slow down losses during a losing streak?
:::

## Stops, targets and reward-to-risk

> A stop loss is where your idea is proven wrong. A target is where you are paid for being right. The ratio between them, combined with how often you win, decides whether a strategy can make money at all.

:::objectives
- Place stops by structure and volatility, not by money
- Measure results in R and set targets as multiples of R or at structure
- Calculate break-even win rates, expectancy and profit factor
:::

### Placing the stop

A good stop sits where the trade idea is clearly invalid, plus a buffer for normal noise:

- **Beyond structure:** below the swing low for a buy, above the swing high for a sell; beyond the zone you are trading from.
- **Plus a volatility buffer:** a fraction of the ATR (for example 0.2 ATR), so ordinary wiggles do not knock you out.
- **Beyond the spread:** for sells, remember that the stop is triggered by the ask (Chapter 1).

Never place a stop based on how much money you want to lose; place it from the chart and adjust the **size** instead (Chapter 17).

### Thinking in R

**R** is the amount you risk on a trade: the distance from entry to stop, or the money you lose if the stop is hit. Measuring results in R makes trades comparable regardless of size:

- a trade that loses its full stop is **−1R**;
- a trade that makes twice its risk is **+2R**;
- if you risk $50 per trade, +3R is $150.

### Placing the target

Two methods, both used in Part VI:

- **Fixed multiple of R:** the target is 2R or 3R from the entry. Simple, objective and easy to test.
- **Structure:** the target is the next opposing level: the last swing high for a buy, the opposite side of a range, the middle Bollinger Band. Check that it is at least 1.5R away; if not, the trade is not worth taking.

### How often must you win?

{{table:breakeven}}

With a 1:1 reward-to-risk you must win more than half your trades just to break even; with 3:1 you break even winning only a quarter of the time. Costs push the required win rate up.

**Expectancy** is the average result per trade:

**Expectancy (R) = win rate × average win (R) − loss rate × average loss (R)**

**Profit factor** = total won ÷ total lost. Above 1.0 the strategy made money; a robust strategy shows about 1.3 or more on data it was not tuned on.

:::example Expectancy of a 3R strategy
A strategy wins 35% of trades at +3R and loses 65% at −1R. Expectancy = 0.35 × 3 − 0.65 × 1 = 1.05 − 0.65 = **+0.40R** per trade. Risking $50, that is about $20 per trade on average. Over 100 trades, about +40R, or $2,000. But in any short run anything can happen, as the next chapters show.
:::

### Moving the stop

- **Break-even stop:** moving the stop to the entry price once the trade has gained, for example, 1R. It removes the risk of a loss but also turns some eventual winners into scratch trades.
- **Trailing stop:** moving the stop behind price by a fixed ATR distance, or behind each new swing, as the trade progresses.

Both change a strategy's statistics, so they must be tested, not added on impulse (Chapter 34 shows the effect of different exits on real trades).

:::takeaways
- Stops come from the chart (structure plus an ATR buffer); position size absorbs the distance.
- Measure everything in R; set targets as multiples of R or at the next opposing structure.
- Break-even win rate = 1 ÷ (1 + reward:risk). Expectancy and profit factor summarise a strategy.
- Break-even and trailing stops must be tested before use.
:::

:::exercise
1. A strategy targets 2R. What win rate does it need to break even before costs?
2. Calculate the expectancy of a strategy that wins 45% at +1.5R and loses 55% at −1R.
3. Why is "I'll put my stop 20 pips away because I can afford to lose $200" the wrong way round?
:::

## Why most beginners lose

> Most new traders lose money. It is rarely because they cannot read a chart; it is because they risk too much, trade too often and abandon their rules at the worst moment.

:::objectives
- See, with simulations of real test results, what over-leverage does
- Understand the cost of overtrading
- Recognise the common behavioural mistakes
:::

### Over-leverage: the same strategy, different outcomes

The simulation below draws 200-trade sequences from the real test results of one of the strategies in Part VI (order blocks on gold), with their average set to its honest out-of-sample level. Every line uses exactly the same trades; only the risk per trade changes.

{{figure:risk_paths}}

{{table:mc_risk}}

With an edge this small, 0.5% risk barely grows the account in 200 trades, but its drawdowns stay survivable. At 2% the median account already ends below where it started, and at 5% or 10% the edge is overwhelmed: ordinary losing streaks cut the account so deeply that the later winners cannot repair it. A strategy with a positive edge can still destroy an account if each trade risks too much.

:::idea
Risk is not linear. Losing 10% needs an 11% gain to recover; losing 50% needs 100%. High risk per trade makes deep drawdowns likely, and deep drawdowns are very hard to climb out of.
:::

{{table:recovery}}

### Overtrading

Every trade pays the spread and carries risk. Taking trades that do not meet the plan, out of boredom, to "make back" a loss or because someone in a chat group said so, adds cost without adding edge. A strategy that makes +0.1R per trade before costs can easily become negative if half its trades are impulsive extras.

### The usual mistakes

| Mistake | What it looks like | The fix |
|---|---|---|
| Over-leverage | Positions sized by margin, not by stop | Fixed 0.5-1% risk per trade |
| No stop loss | "It will come back" | A stop on every trade, at the broker |
| Moving the stop further away | Turning a small loss into a large one | Stops only move in your favour, by rule |
| Revenge trading | Doubling up after a loss | Daily loss limit, then stop for the day |
| Overtrading | Trades outside the plan | Trade only the written setup |
| Quitting a good strategy too early | Switching after a few losses | Judge on dozens of trades, not a handful |
| Trading untested ideas | A new strategy every week | Test before trading (Chapter 35) |

:::takeaways
- Over-leverage turns a winning strategy into a losing account.
- Losses are asymmetric: big drawdowns need huge gains to recover.
- Overtrading adds costs without edge.
- Most beginner losses come from behaviour, not from analysis.
:::

:::exercise
1. From the simulation table, what is the chance of a 50% drawdown at 2% risk, and at 10% risk?
2. An account falls from $10,000 to $6,000. What percentage gain is needed to return to $10,000?
3. Which mistake in the table do you think you are most likely to make, and what rule will you use to prevent it?
:::

## Protecting capital

> Your first job as a trader is not to make money. It is to stay in the game long enough for your edge to work.

:::objectives
- Set account-level limits: daily loss, drawdown and exposure
- Account for correlation, gaps and news
- Write your own risk rules
:::

### Account-level limits

Per-trade risk is not enough on its own. Add limits for the account as a whole:

| Limit | Suggested value while learning | What you do when it is hit |
|---|---|---|
| Risk per trade | 0.5-1% of equity | Size every trade so the stop loses this much |
| Daily loss | 2% of the day's starting equity | Stop trading for the rest of the day |
| Weekly loss | 4-5% | Stop until next week and review every trade |
| Drawdown from the peak | 10% | Stop trading live; return to demo and review the strategy |
| Open trades in total | 3-4 | No new trades until one closes |
| Open trades per instrument | 1 | One idea per market at a time |
| Trades on the same currency | 2 | Count EUR/USD and GBP/USD longs as one dollar bet |

Write these numbers into your trading plan (Chapter 36), and follow them mechanically. The moment you most want to break them is exactly the moment they protect you.

### Correlation

Two trades on strongly correlated instruments are close to one trade at double size. The correlation chart in Chapter 10 shows, for example, how closely EUR/USD and GBP/USD move together. Limit the number of open trades that depend on the same currency.

### Gaps, news and the weekend

Stops are not guaranteed: weekend gaps and fast news can fill them at worse prices.

- Open no new short-term trades in the 30 minutes before and after high-impact news.
- Do not open new day trades after about 20:00 UTC on Friday.
- Swing and position traders should hold over weekends only positions sized for the possibility of a gap.

### Technology risk

- Always place the stop and target **with** the order, so they sit at the broker and work even if your computer, power or internet fails.
- Keep the broker's mobile app logged in, so you can close a trade from your phone.
- Know your broker's support contact for emergencies.

:::idea
Survive first, then compound. A trader who loses 5% in a bad month and is still trading next month has a future; one who loses 50% chasing a target usually does not.
:::

:::takeaways
- Use daily, weekly and drawdown limits in addition to per-trade risk, and follow them mechanically.
- Correlated positions are one bigger bet.
- Stops can slip in gaps and news; reduce exposure around them.
- Keep stops at the broker and a phone ready for emergencies.
:::

:::exercise
1. Your daily loss limit is 2% and you have lost 1.8% today. A perfect setup appears with 0.5% risk. What should you do?
2. Why is having trades on EUR/USD and GBP/USD at the same time riskier than it looks?
3. Write your own limits for risk per trade, daily loss, weekly loss and drawdown.
:::
