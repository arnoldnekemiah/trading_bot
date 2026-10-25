# Trading on your own

Everything in this book comes together here: a complete trading day on real charts, from the first look at the calendar to the journal entry after the trade, and a 90-day path that takes you from your first demo trade to trading your own tested plan with confidence.

## A complete trading day

> This chapter follows one real trading day, step by step, exactly as you would live it: preparation, top-down analysis, waiting, the trigger, sizing, placing the order, the outcome and the review.

:::objectives
- Prepare for a session in a fixed order
- Turn a top-down analysis into a concrete plan
- Execute a trade from trigger to order entry without hesitation
- Review the day in your journal
:::

### The trade

The day is a real one from the test data: a sell trade on gold, taken by the order-block rules of Chapter 31 (standard settings: touch trigger, 2R target), on a day when the four-hour, one-hour and 15-minute trends all pointed down. The table gives the facts; the rest of the chapter walks through how a trader would have lived it.

{{table:day_trade_table}}

### Step 1: Preparation, before the session

About 30 minutes before the London session (06:30 UTC, 09:30 in Kampala), with a cup of tea and no open trades:

1. **Calendar.** List the high-impact events of the day for the US dollar (gold's other side). Write their times in Kampala time and block 30 minutes either side of each.
2. **Account check.** Equity, open positions (none), the daily loss limit for today in money (2% of equity).
3. **Top-down analysis** of gold (and your other instruments), using the routine from Chapter 16.

### Step 2: Top-down analysis

{{figure:day_context}}

- **H4:** price is below the 200 EMA, which is falling; the recent structure is lower highs and lower lows after a sharp drop. **Bias: bearish.** Only sell setups are of interest today.
- **H1:** price is consolidating below the 200 EMA after the drop: a pullback within the down-trend. The area where sellers are likely to return is the top of that consolidation, below the 200 EMA.
- **Plan (written down):** "If a bearish impulse on M15 breaks the last swing low during the session, mark its order block and sell the first return to it, below the M15 200 EMA, with the stop 0.2 ATR above the zone and a 2R target. No trades 30 minutes either side of high-impact USD news. Maximum two trades today."

### Step 3: Waiting

Most of a trading day is waiting. Set alerts, close the charts you do not need and do something else. Nothing in the rules requires you to act until the market produces the setup.

### Step 4: The setup forms

During the session, a large bearish 15-minute candle closes below the last confirmed swing low, with a body of more than 1.5 ATR: a **break of structure** with displacement. The last bullish candle before it becomes the **order block**: its high is the zone's top (the stop side for a sell) and its low is the zone's bottom (the entry side). You draw a rectangle over it and set an alert at the zone's bottom edge.

### Step 5: The trigger and the order

Price rallies back into the zone for the first time. The 15-minute candle touches the bottom of the zone and closes below its top, still below the 200 EMA: the **touch trigger**.

:::checklist Before pressing Sell
- First return to a fresh zone, within 24 hours of the impulse? Yes.
- Below the 200 EMA, inside trading hours? Yes.
- High-impact news within 30 minutes? Check the calendar; if yes, skip.
- Stop = zone top + 0.2 ATR; risk per ounce measured with the crosshair.
- Size = risk money ÷ (risk per ounce × 100), rounded down.
- Target = entry − 2 × risk.
:::

In MetaTrader 5: press F9, choose *Market Execution*, enter the volume, the stop loss and the take profit, and click **Sell by Market**. Check the Trade tab: the position, its stop and its target are there.

### Step 6: The trade

{{figure:day_trade}}

Once the order is in, there is nothing to do but follow the plan: no moving the stop, no early exit. Set alerts at the target and the stop if you want to be told the result, and close the chart. In this case price fell to the target and the trade closed at about +2R.

Had price risen to the stop instead, the correct response would have been exactly the same: record it, check that the rules were followed, and wait for the next setup. With a 2R target, roughly three losses in every five trades were normal for this strategy in testing.

### Step 7: The review

:::example The journal entry
**Trade:** gold sell, order block, M15. **Entry** 4,156.94, **stop** 4,168.42, **target** 4,134.07, 0.04 lot ($45.92 at risk on $10,000).

**Context:** H4 and H1 bearish below the 200 EMA; M15 impulse broke the last swing low.

**Rules followed:** yes, all. **Result:** target hit, +1.99R.

**Emotions:** a little impatient while waiting for the return; no interference after entry.

**Lesson:** the setup came after more than four hours of nothing; waiting was the hardest part. Next time, set the alert and leave the screen.
:::

### What made this a good trade

Not the result. A good trade is one taken exactly by a tested plan, at the right location, with the right size and a stop at the broker. The same trade could have lost, and it would still have been a good trade. Your job is to take good trades; the results take care of themselves over a large number of them.

:::takeaways
- Prepare before the session: calendar, account, top-down analysis, written if-then plan, alerts.
- Wait for the market to produce your setup; most of trading is waiting.
- At the trigger, run the checklist, size the trade, and enter with the stop and target attached.
- Do not interfere; review in the journal; judge the decision, not the outcome.
:::

:::exercise
1. List the steps of a trading day in order.
2. In the table, why could a $1,000 account not take this trade at 1% risk?
3. The trade had lost 1R instead. What would you write in the review, and what would you change?
:::

## The 90-day path to trading on your own

> Skill in trading is built like any other skill: study, deliberate practice, honest feedback and enough repetitions for the results to mean something. This plan turns the book into twelve weeks of practice.

:::objectives
- Follow a structured 90-day programme on a demo account
- Know the targets to meet before considering real money
- Move to a live account safely, if and when you are ready
:::

### Weeks 1-4: foundations

- Read Parts I to IV and do every exercise and drill.
- Set up MetaTrader 5 with your template and profile (Chapter 6).
- Every trading day, run the top-down routine on two instruments and write the bias, levels and an if-then plan in your journal. Afterwards, note what actually happened.
- Practise position sizing until you can do it in under a minute.
- **Target:** you can analyse a chart from the top down, mark its levels and structure, and size any trade correctly without help.

### Weeks 5-8: one style, one strategy, tested

- Read Parts V and VI.
- Choose **one style** (Chapter 21) and **one strategy** with a tested fit for your instrument (Chapters 27-33), for example order blocks on gold or the trend pullback on EUR/USD.
- **Backtest it by hand** (Chapter 35) for at least 50 trades. Calculate expectancy, win rate, drawdown and the longest losing streak.
- Write version 1 of your trading plan (Chapter 36 and Appendix E).
- Start trading the plan on your **demo account**, at the risk you would use live.
- **Target:** a written plan, a manual backtest of 50 or more trades, and your first 10-15 demo trades taken exactly by the plan.

### Weeks 9-12: consistency

- Read Parts VII and VIII.
- Trade the plan on demo every session. Journal every trade with screenshots.
- Review every weekend: rule compliance, expectancy, drawdown, missed setups.
- At day 90, write a full review: number of trades, expectancy in R, maximum drawdown, rule compliance, and your three most important lessons.
- **Target:** at least 30-40 demo trades; 100% rule compliance; results within the range your backtest suggested; no breach of the daily loss limit.

:::note Before considering real money
Only consider a live account if, after at least 90 days and a meaningful number of demo trades, your results are consistent with your tests, your rule compliance is complete, and the money you would deposit is money you can afford to lose entirely.
:::

### Going live

1. **Start small:** a live account you can afford to lose, risking 0.25-0.5% per trade.
2. **Same plan, same rules:** nothing changes except the money. Expect your emotions to be stronger; that is what the checklist and journal are for.
3. **Compare live with demo** after 20-30 trades: the same number of setups, similar results, similar costs?
4. **Increase risk slowly**, and only after a full review: for example from 0.5% to 0.75% after 50 good live trades. Never increase risk to recover a loss.
5. **Keep testing:** markets change. Re-test your strategy every few months on recent data, and stop trading it if it no longer holds up.

:::idea
Trading independently does not mean trading alone with your instincts. It means following a tested plan you understand completely, measuring your results honestly and improving them with evidence. If you have worked through this book, you have everything you need to do that.
:::

:::takeaways
- Month 1: foundations. Month 2: one style, one strategy, tested and written as a plan. Month 3: consistency on demo.
- Judge yourself on compliance and process first, results second.
- Real money comes last, small, with the same plan, and only when the evidence supports it.
:::

:::exercise
1. Write your personal 90-day calendar: which days and hours will you study and trade?
2. What numbers will you report in your day-90 review?
3. What conditions must be true before you consider a live account?
:::
