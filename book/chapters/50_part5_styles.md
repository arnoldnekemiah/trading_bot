# Trading styles

A trading style is defined by one thing: how long you hold a trade. That single choice decides your chart timeframe, the size of your stops, how much the spread costs you, how much screen time you need, how much capital you need and how much stress you will feel. Choose the style first, then the strategy. This part shows each style in depth, with real numbers.

## Choosing your trading style

> The best style is the one you can execute consistently for years, around your job, your family and your temperament. A brilliant style you cannot follow is worth nothing.

:::objectives
- Understand how holding time drives every other decision
- See from real data what each style means for stops, costs and position sizes
- Assess which style fits your schedule, capital and temperament
:::

### Holding time decides everything

| Style | Holding time | Entry chart | Analysis charts | Trades | Screen time |
|---|---|---|---|---|---|
| Scalping | Seconds to minutes | M1-M5 | M15, H1 | Many per day | Constant during the session |
| Day trading | Minutes to hours, flat by evening | M15-H1 | H1, H4 | 0-3 per day | 2-4 hours in one session |
| Swing trading | Days to a few weeks | H1-H4 | H4, D1 | 1-5 per week | 30-60 minutes a day |
| Position trading | Weeks to months | H4-D1 | D1, W1 | 1-4 per month | A few hours a week |

### What the timeframe means in numbers

The size of a typical candle grows with the timeframe. Your stop must sit beyond normal noise, so it grows too:

{{table:atr_by_tf}}

The spread, on the other hand, is the same whether you hold for one minute or one month. So the shorter your timeframe, the larger the share of every trade the spread takes:

{{figure:spread_vs_atr}}

Putting it together for EUR/USD and gold, with a typical stop of 1.5 times the ATR of each style's chart:

{{table:style_profile|EURUSD}}

{{table:style_profile|XAUUSD}}

Three lessons stand out from these tables:

1. **Scalping is a war against costs.** On EUR/USD the typical spread is close to half of a typical one-minute stop. A scalper must win far more often than the reward-to-risk alone would require just to break even.
2. **Longer styles need more capital.** A small account cannot swing-trade gold at 1% risk, because even the smallest position risks too much with a swing-sized stop. A swing trader with $1,000 must trade EUR/USD-sized instruments.
3. **Longer holds pay swaps.** For most of the instruments in this book, holding a buy position for a week costs a noticeable fraction of the risk. Swing and position traders must include swaps in their plan; day traders avoid them by closing before rollover.

### Which style fits you?

:::checklist Self-assessment
- **When are you free?** If you work 08:00 to 17:00 in Kampala, the London morning is mostly unavailable, but the London-New York overlap (15:00 to 19:00) is partly in the evening. Swing trading needs only a fixed half hour a day.
- **How do you handle an open trade?** If you check your phone every five minutes when a trade is open, avoid holding overnight: day trading. If you can set a stop and forget it, swing trading suits you.
- **How fast do you decide?** Scalping needs instant decisions; swing trading allows you to think for an hour.
- **How much capital?** Under about $2,000, prefer day trading on EUR/USD and similar pairs; swing trading gold needs more.
- **How much patience?** Swing and position traders may wait days for a setup and days for the outcome.
:::

:::idea
For most beginners, the best starting point is **day trading on the 15-minute or one-hour chart during one fixed session**, or **swing trading on the four-hour chart** if a job makes that impossible. Both are slow enough to think, fast enough to collect experience, and cheap enough that costs do not dominate. Scalping and position trading are better learned later.
:::

:::takeaways
- Holding time decides the timeframe, stop size, costs, screen time, capital and stress.
- Short timeframes make the spread a large part of every trade; long ones need more capital and pay swaps.
- Choose a style you can follow every day for years; start with day trading or swing trading.
:::

:::exercise
1. From the table, how large is a typical one-hour ATR on GBP/USD in pips?
2. Why can a $1,000 account not swing-trade gold at 1% risk?
3. You work 08:00 to 17:00 and are free after 18:00 Kampala time. Which style and which session suit you?
:::

## Scalping

> Scalpers take many small trades, holding for seconds to minutes, aiming for a few pips each. It looks exciting and easy on video. It is the hardest style to make profitable.

:::objectives
- Understand how scalping works and what it requires
- See why costs dominate, with real numbers
- Know a structured scalping method and its risk rules
- Decide whether scalping is for you
:::

### How scalping works

A scalper trades the one- and five-minute charts during the busiest hours, aiming for moves of 3 to 10 pips on EUR/USD (or 30 to 100 on gold), with stops of similar size. Because each trade makes little, the scalper needs many trades and a high win rate, and costs matter enormously.

### What scalping requires

- **The lowest possible costs:** a raw-spread account with low commission, and only the most liquid instruments (EUR/USD, gold during London and New York).
- **Fast, reliable execution:** a stable connection, one-click trading, and a broker that does not reject or requote short-term trades.
- **The right hours:** only the London open and the London-New York overlap; spreads outside those hours make scalping impossible.
- **Total focus:** decisions in seconds, for hours.

### A structured scalping method

If you want to try scalping, do it with rules, not instinct:

:::rules M5 trend scalp (for practice on demo)
- **Hours:** 07:00-10:00 and 12:30-15:30 UTC only; not within 15 minutes of high-impact news.
- **Direction:** trade only in the direction of the 15-minute 50 EMA (price above it: buys only).
- **Setup:** on the 5-minute chart, price pulls back to the 20 EMA after making a new short-term high.
- **Trigger:** a 5-minute candle closes back in the trend direction, above the previous candle's high (for a buy).
- **Stop:** beyond the pullback's swing low, plus 1 pip. Skip the trade if the stop is more than 1.5 times the 5-minute ATR.
- **Target:** 1.5R. No moving the target.
- **Limits:** at most 4 trades per session; stop after 2 losses in a row; risk 0.25-0.5% per trade.
:::

This method is offered as a structured way to practise scalping. It is not one of the strategies tested in this book, and with typical Standard-account spreads its costs are high. Test it yourself (Chapter 34) before trusting it with money.

### Execution tips

- Use one-click trading and prepare the volume in advance; there is no time to calculate during a scalp.
- Watch the spread before every entry; if it is wider than usual, skip.
- Expect slippage on stops in fast markets and count it in your results.
- Record every trade; scalpers who do not keep statistics never find out that costs ate their edge.

:::mistake Scalping to get rich quickly
Many beginners choose scalping because it promises fast results. In reality it multiplies every weakness: costs are a large share of each trade, mistakes happen in seconds, and dozens of trades a day make it easy to overtrade and revenge-trade. Learn to be consistent on slower timeframes first.
:::

:::takeaways
- Scalping targets a few pips per trade on M1-M5 during the busiest hours.
- Costs can take close to half of a typical one-minute stop on EUR/USD, so scalpers need a raw-spread account and a high win rate.
- If you scalp, do it with strict rules, low risk and full statistics.
:::

:::exercise
1. Why are only the London open and the overlap suitable for scalping?
2. A scalp targets 5 pips with a 5-pip stop and the spread is 1 pip. What win rate is needed to break even?
3. Name three things a scalper needs that a swing trader does not.
:::

## Day trading

> Day traders open and close their trades within the same session, so they never pay swap and never hold through a weekend gap. For most people learning to trade, this is the best place to start.

:::objectives
- Set up a day-trading schedule from Kampala
- Run a complete day-trading routine, from preparation to review
- Know which strategies suit day trading and how to manage day trades
:::

### The day trader's timeframes

- **H4:** direction and major levels.
- **H1:** structure, the current phase (impulse, pullback, range) and the if-then plan.
- **M15:** entries, stops and management.

Day trades in this book typically risk 1.5 times the 15-minute ATR (about 8 pips on EUR/USD, 135 pips on gold, from the table in Chapter 21), aim for 2-3R, and last from 30 minutes to a few hours.

### Choosing your session

You cannot trade every session. Choose one window and trade it every day:

| Session | UTC | Kampala | Character |
|---|---|---|---|
| London open | 07:00-11:00 | 10:00-14:00 | Strong first moves; Asian-range breakouts; order blocks on gold |
| London-New York overlap | 12:00-16:00 | 15:00-19:00 | The most volume; US data releases; trend continuation |

If you work office hours, the overlap from about 15:00 to 19:00 Kampala time is often the most practical window, starting with the US data releases at 15:30 or 16:30.

### The daily routine

:::rules The day trader's day
1. **30 minutes before the session: prepare.**
   - Check the economic calendar; write down the high-impact events in your window.
   - Run the top-down routine (Chapter 16) on each of your two or three instruments.
   - Mark the levels and write one or two if-then plans per instrument.
   - Set price alerts at the levels.
2. **During the session: wait, then act.**
   - Do nothing until price reaches a planned area.
   - When it does, check for your strategy's exact trigger, size the trade and place it with its stop and target.
   - Take at most 2-3 trades per session.
   - Stop for the day at the daily loss limit (for example 2%) or after two losses in a row.
3. **At the end of the session: close and review.**
   - Close any trade still open before the rollover, unless your plan allows otherwise.
   - Record every trade in the journal, with screenshots.
   - Note whether the market did what your plan expected.
:::

### Strategies that suit day trading

| Strategy (Part VI) | Chart | Typical frequency | Best window |
|---|---|---|---|
| Order blocks | M15 | A few per week per instrument | London and overlap |
| Trend pullback | H1 | A few per week per instrument | London and overlap |
| Asian-range breakout | M15 | Up to one per day | London open |
| Range reversal | H1 | A few per month | Quiet trends |

### Managing day trades

- Use a **time exit**: close any trade still open at the end of your window or before rollover. A day trade that turns into an overnight trade is a different trade with different risks.
- Do not watch every tick. Once the stop and target are set, check the trade every 15 minutes at most; acting on every wiggle is how traders cut winners early.
- Do not add to losing positions.

:::example A day-trading plan, written before the session
"EUR/USD. H4: uptrend above the 200 EMA, last higher low at 1.1150. H1: pulling back towards the 50 EMA around 1.1185. Plan: if price reaches 1.1180-1.1190 and an H1 candle closes above the previous candle's high, buy; stop below the pullback low; target 2R. US CPI at 12:30 UTC: no new trades from 12:00 to 13:00. Maximum two trades today."
:::

:::mistake Trading out of boredom
The most common day-trading mistake is forcing trades because you sat down to trade. Some days your setups do not appear. A day with no trades, when the plan said wait, is a successful day.
:::

:::takeaways
- Day traders analyse on H4 and H1, enter on M15, and are flat by the end of the session.
- Choose one session window and trade it every day; from Kampala the overlap is often the most practical.
- Prepare before the session, wait for planned areas, cap the number of trades, close before rollover and review daily.
:::

:::exercise
1. Which two timeframes do you use for analysis and which one for entries as a day trader?
2. Write your own daily routine with times in Kampala time.
3. Why is a time exit important for a day trader?
:::

## Swing trading

> Swing traders hold for days to weeks, aiming to catch one swing of a larger move. It needs the least screen time of any active style, which makes it ideal for people with full-time jobs.

:::objectives
- Use the daily and four-hour charts to find swing trades
- Run a 30-minute daily routine with pending orders and alerts
- Handle overnight risk, weekends and swaps
- Manage a trade that lasts several days
:::

### The swing trader's timeframes

- **D1:** direction, major levels, the previous week's high and low.
- **H4:** structure and setups.
- **H1:** fine-tuning the entry (optional).

Swing stops are wide: about 30 pips on EUR/USD and over 500 pips on gold on the four-hour chart. Position sizes are therefore small, and the spread is a tiny share of each trade.

### The 30-minute routine

:::rules The swing trader's day
1. **Once a day at a fixed time,** ideally after the New York close (about 21:30 UTC, 00:30 in Kampala) or before London (about 06:00 UTC, 09:00 in Kampala), when the daily candle is complete:
   - Update the daily and four-hour structure and levels for each instrument.
   - Check open trades: has anything changed the idea? Move stops only by your written rule.
   - For each planned setup, place a **pending order** with its stop and target, or set an **alert** at the level.
2. **Once a week, at the weekend:**
   - Review the week's trades.
   - Read the coming week's economic calendar.
   - Mark the new weekly levels.
:::

### Strategies that suit swing trading

- **Trend pullback on H4:** the same rules as Chapter 27 applied to the four-hour chart.
- **Break and retest of daily levels** (Chapter 28): buy the retest of broken daily resistance.
- **Supply and demand zones on H4 or D1** (Chapter 32).

Because setups on higher timeframes are rarer, a swing trader usually watches more instruments: all seven majors plus gold, for example.

### Overnight, weekends and swaps

- **Swaps:** check the swap for your direction before entering (Chapter 2). A trade that pays swap every night needs a larger target to be worth it; a trade that receives swap (positive carry) gets a small bonus.
- **Weekends:** decide in your plan whether you hold over weekends. If you do, size so that a gap beyond your stop is survivable.
- **News:** high-impact news will happen while your trade is open. Swing stops are wide enough that most releases are just noise, but central-bank decisions can move price through any stop.

### Managing a multi-day trade

- **Partial profits:** close half at 1.5-2R and move the stop to break-even on the rest; let the rest run to the next major level. Test this against a fixed target (Chapter 33).
- **Trailing behind structure:** once the trade has moved 2R, move the stop below each new higher low on the four-hour chart.
- **Time stop:** if a swing trade has gone nowhere after 7-10 trading days, close it; the idea did not work.

:::idea
Swing trading's great advantage is that it removes you from the noise. Your decisions are made once a day, calmly, with the daily candle complete. Its great danger is boredom: traders who check their positions every hour start meddling with trades that need days to work.
:::

:::takeaways
- Swing traders analyse D1 and H4, enter on H4 or H1, and hold for days.
- A 30-minute daily routine with pending orders and alerts is enough.
- Wide stops mean small positions and negligible spread costs, but swaps and weekend gaps matter.
- Manage with partial profits, structure trailing and time stops, all written in advance.
:::

:::exercise
1. Why is the end of the New York session a good time for the swing trader's routine?
2. A swing trade risks 40 pips and pays 0.5 pip of swap per night. What does holding it for 10 nights cost, in R?
3. What will you do with open swing trades on Friday evening? Write your rule.
:::

## Position trading

> Position traders hold for weeks or months, riding major trends driven by economics and central-bank policy. It needs the least time, the most patience and the most capital.

:::objectives
- Combine a fundamental view with technical timing
- Understand the carry trade and the role of swaps
- Know the risks of long holding periods
:::

### How position trading works

A position trader starts from a **fundamental thesis**, for example: "The Bank of Japan will keep rates far below US rates for the next year, so the dollar should stay strong against the yen." The weekly and daily charts then decide whether the market agrees (a trend in that direction) and where to enter (a pullback to a major level on the daily chart).

- **Charts:** W1 for direction, D1 for structure and entries.
- **Stops:** beyond major weekly or daily structure: often 100-300 pips on major pairs.
- **Targets:** major levels or a trailing stop; the aim is to stay in for the whole trend.
- **Size:** very small, because the stops are wide.

### The carry trade

When you hold a position overnight, you receive or pay the interest difference between the two currencies (minus the broker's fee). Buying a high-interest currency against a low-interest one can **earn** swap every night. This is the **carry trade**. It works best in calm, risk-on markets and suffers when fear makes investors unwind it quickly. Check the actual swap in your platform: a broker's fee can turn a theoretical carry into a cost.

### Risks of long holding

- **Regime changes:** a central bank changes direction, and months of trend reverse in days.
- **Large drawdowns** on open positions; you must sit through them without moving the stop.
- **Swaps** accumulate in the wrong direction if you are on the paying side.

:::rules Position-trading checklist
- A written fundamental thesis, with what would prove it wrong.
- A weekly trend that agrees with the thesis.
- An entry on a daily pullback to a major level, with the stop beyond major structure.
- A position small enough to hold through normal swings and a weekend gap (0.5% risk or less).
- A review date every two weeks.
:::

:::takeaways
- Position trading combines a fundamental thesis with weekly and daily technical timing.
- Stops are wide, positions small, and holding periods long; swaps matter in both directions.
- It suits patient traders with larger accounts; learn shorter styles first.
:::

:::exercise
1. What is a carry trade, and when does it work best?
2. Why must position traders use very small position sizes?
3. Write a fundamental thesis for a position trade on USD/JPY and the event that would prove it wrong.
:::
