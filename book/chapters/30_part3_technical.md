# Technical analysis

Technical analysis studies price itself: candles, swings, levels and indicators. Every strategy in this book is technical. None of them forecasts the economy; each reads the structure of the chart and acts only when a precise, testable pattern appears. This part gives you the tools: by its end you will be able to analyse any chart from the top down and mark the levels that matter.

## Candlesticks

> A candle compresses everything that happened in a period into four prices. Learning to read them is learning the alphabet of the chart.

:::objectives
- Read the open, high, low and close of any candle
- Recognise pin bars, engulfing candles, inside bars and dojis, using real examples
- Understand why patterns need context
:::

### Anatomy of a candle

Each candle covers one period of the chosen **timeframe**: one minute (M1), five minutes (M5), fifteen minutes (M15), one hour (H1), four hours (H4), one day (D1) and so on. It shows four prices: where the period opened, the highest and lowest prices traded, and where it closed.

{{figure:candle_anatomy}}

- The **body** spans the open and the close. A large body means one side controlled the period.
- The **wicks** (or shadows) show prices that were reached but rejected before the close.
- A candle is only final when its period ends. Until then it can still change completely, so every rule in this book is decided on **closed** candles only.

### Reading what a candle says

| Candle | What happened | What it can suggest |
|---|---|---|
| Large body, small wicks | One side pushed all period and closed near the extreme | Strong momentum in that direction |
| Small body, long lower wick | Sellers drove price down, buyers drove it back | Rejection of lower prices |
| Small body, long upper wick | Buyers drove price up, sellers drove it back | Rejection of higher prices |
| Tiny body, wicks both sides | Neither side won | Indecision |
| Body much smaller than the previous candles | Activity is drying up | A pause; often before a breakout |

### Patterns worth knowing

- **Pin bar:** a small body with one long wick, at least twice the body. A long lower wick at a low shows that sellers pushed price down but buyers drove it back: a possible bullish rejection. A long upper wick at a high is the bearish version.
- **Engulfing candle:** a candle whose body completely covers the previous candle's body in the opposite direction. After a decline, a bullish engulfing candle shows buyers suddenly taking control.
- **Inside bar:** a candle whose high and low are both inside the previous candle's range. It is a pause; a break of the inside bar's high or low shows which side wins.
- **Doji:** open and close almost equal, so the body is tiny. It shows indecision; after a strong move it can warn that the move is tiring.

The examples below were found in gold's hourly chart by exact rules rather than picked by eye.

{{figure:candle_patterns}}

:::mistake Trading every pattern you see
Pin bars and engulfing candles appear many times a day on every chart. On their own, in the middle of nowhere, they are close to random. They become useful only at meaningful places: at support or resistance, at a zone where a strong move started, or at the end of a pullback in a trend. Context first, pattern second. Every strategy in Part VI uses candles this way: as the **trigger** at a location the rest of the rules have already chosen.
:::

:::practice
On a one-hour chart of EUR/USD, scroll back two weeks. Mark every pin bar and engulfing candle you can find. Then mark which of them formed at a clear swing high, swing low or level. Count how many of each group were followed by a move of at least one ATR in the signalled direction.
:::

:::takeaways
- A candle shows open, high, low and close; wicks show rejected prices.
- Decide on closed candles only.
- Pin bars, engulfing candles, inside bars and dojis mean something only at important locations.
:::

:::exercise
1. A 15-minute candle opens at 4,150, trades up to 4,162, down to 4,141 and closes at 4,158. Is it bullish or bearish, and how long are its body and wicks?
2. Why should you never act on a candle that is still forming?
3. Describe a bearish pin bar and where it would be meaningful.
:::

## Market structure

> Before indicators, before patterns, there is structure: the sequence of swing highs and lows that tells you whether a market is trending or ranging, and when that is changing.

:::objectives
- Identify swing highs and lows with an exact rule
- Recognise uptrends, downtrends and ranges from structure
- Tell a pullback from a reversal
- Understand a break of structure and a change of character
:::

### Swing highs and swing lows

A **swing high** is a candle whose high is higher than the candles around it; a **swing low** is the opposite. This book uses a precise definition: a candle is a swing high if its high is the highest of the **three candles on each side** (seven candles in total), and a swing low if its low is the lowest of those seven.

Because three later candles are needed, a swing is only **confirmed three candles after it happened**. This detail matters enormously: a chart drawn after the fact shows every swing at once, but a trader standing at the right edge of the chart only knows about swings that have been confirmed. Any rule that uses unconfirmed swings is cheating with hindsight, and its test results will look far better than reality.

{{figure:swings_bos}}

### Trends and ranges

- **Uptrend:** higher highs (HH) and higher lows (HL). Each pullback stops above the previous low; each rally makes a new high.
- **Downtrend:** lower highs (LH) and lower lows (LL).
- **Range:** highs and lows roughly level; neither side is winning.

### The phases of a trend

A trend moves in waves:

1. **Impulse:** a strong move in the trend direction, usually with large candles. It makes the new high (in an uptrend).
2. **Pullback:** a slower, smaller move against the trend, usually with smaller and overlapping candles. It makes the higher low.
3. **Continuation:** the next impulse breaks the last high, confirming the trend.

Trend traders try to enter at the end of the pullback, before the next impulse (Chapter 27).

### Pullback or reversal?

The hardest question in trading is whether a move against the trend is a pullback (to be bought) or the start of a reversal (to be respected). Structure gives the answer with a lag, but without guessing:

| Clue | Pullback | Reversal |
|---|---|---|
| The last swing low (in an uptrend) | Holds | Is broken by a close |
| Candles of the counter-move | Small, overlapping | Large, one-directional |
| Speed | Slower than the impulse | As fast as or faster than the impulse |
| Next rally | Breaks the last high | Fails below the last high (a lower high) |

### Break of structure

A **break of structure (BOS)** happens when price closes beyond the most recent confirmed swing in the direction of the trend: above the last swing high in an uptrend, below the last swing low in a downtrend. It confirms that the trend is continuing and that one side is in control. A strong candle that breaks structure is the starting point of order-block setups (Chapter 31).

### Change of character

A **change of character (CHoCH)** is the first break *against* the trend: in a downtrend, the first close above the most recent lower high; in an uptrend, the first close below the most recent higher low. It is the earliest structural warning that the trend may be ending. It is not yet a new trend; a new trend needs a new sequence of higher highs and higher lows (or the reverse).

{{figure:choch}}

:::rules Reading structure, step by step
1. Mark the confirmed swing highs and lows on the chart (three candles each side).
2. Label each swing HH, HL, LH or LL compared with the previous swing of the same kind.
3. Two higher highs and two higher lows in a row: uptrend. Two lower highs and two lower lows: downtrend. Otherwise: range.
4. In an uptrend, the last higher low is the line in the sand: a close below it is a change of character.
5. Re-label as each new swing is confirmed.
:::

:::practice
On a four-hour chart of GBP/USD, label the last 20 swings HH, HL, LH or LL. Mark every break of structure and every change of character. Then do the same on the 15-minute chart of the last two days, and compare the two pictures.
:::

:::takeaways
- Swing highs and lows define structure; a swing is only known once enough later candles have closed.
- Uptrend = higher highs and higher lows; downtrend = the reverse; range = neither.
- A break of structure confirms the trend; a change of character is the first warning of a reversal.
:::

:::exercise
1. Why can a swing high only be confirmed three candles after it forms?
2. In an uptrend, price falls with small overlapping candles and stops above the last higher low. Pullback or reversal? Why?
3. What is the difference between a break of structure and a change of character?
:::

## Support, resistance and trendlines

> Prices have memory. Traders remember where the market turned, and their orders cluster there. Marking those places correctly is the most practical skill in technical analysis.

:::objectives
- Draw support and resistance as zones, with an objective method
- Understand role reversal and why levels break
- Draw trendlines and channels correctly
- Use round numbers and session highs and lows
:::

### Why levels work

**Support** is a price area where buying has repeatedly stopped declines; **resistance** is an area where selling has repeatedly stopped rallies. They exist because traders remember prices: those who missed a move place orders where it started, those caught on the wrong side wait to get out at break-even, and stop orders sit just beyond the obvious highs and lows.

### Drawing levels objectively

Draw levels as **zones**, not thin lines. Price rarely turns at exactly the same tick twice.

:::rules Marking support and resistance
1. Use a higher timeframe than the one you trade (H4 or daily for day trading).
2. Mark swing highs and lows where price turned sharply.
3. Where three or more swings cluster within about half an ATR of each other, draw a zone covering them.
4. Prefer recent levels and levels with clean, fast rejections.
5. Keep only the three or four nearest zones above and below the current price; delete the rest.
:::

{{figure:support_resistance}}

### Role reversal

Once broken, support often becomes resistance and resistance becomes support. Traders who bought at the old support and are now losing sell when price returns there to get out at break-even, and traders who missed the breakdown sell the retest. The **break-and-retest** entry (Chapter 28) is built on this.

### Why levels break

A level is a pool of orders, and every test uses some of them up. The more often a level is tested in a short time, the more likely it is to break. A fourth test of resistance in two days is more likely to break than to hold.

### Other natural levels

- **Round numbers:** 1.1000 on EUR/USD, 150.00 on USD/JPY or 4,000 on gold attract orders and often act as support or resistance.
- **Session highs and lows:** the high and low of the Asian session, and of the previous day, are levels many traders watch (Chapter 28 trades the Asian range).
- **The previous week's high and low** for swing traders.

### Trendlines and channels

A **trendline** connects two or more swing lows in an uptrend (or swing highs in a downtrend). It is a moving support or resistance. A **channel** adds a parallel line through the opposite swings.

- Use at least two swings to draw it and a third touch to confirm it.
- Draw through the wicks or the bodies consistently, not a mix.
- Trendlines are subjective (two traders can choose different points), so treat them as guides and prefer horizontal levels when they disagree.

:::practice
On the daily chart of gold, mark the three nearest support and resistance zones using the rules above. Add the previous day's and previous week's high and low, and the nearest round numbers. Keep the chart; you will use these levels in Chapter 16.
:::

:::takeaways
- Support and resistance are zones where orders cluster; draw them from swing clusters on a higher timeframe.
- Broken levels often switch roles; repeated tests weaken a level.
- Round numbers, session highs and lows and the previous day's and week's extremes are natural levels.
- Trendlines are helpful but subjective; horizontal levels are more reliable.
:::

:::exercise
1. Why is it better to draw support as a zone than as a line?
2. Resistance has been tested four times in two days. Is it getting stronger or weaker? Why?
3. Name three levels you can mark without drawing a single swing.
:::

## Chart patterns

> Chart patterns are recurring shapes made by swings. They are popular, easy to see in hindsight, and much less reliable in real time than most books admit.

:::objectives
- Recognise head-and-shoulders, double tops and bottoms, triangles and flags
- Understand how traders measure targets from them
- Know their limits
:::

{{figure:chart_patterns}}

### Reversal patterns

- **Head and shoulders:** three peaks, the middle one highest, with a **neckline** joining the lows between them. A close below the neckline completes the pattern; the traditional target is the height of the head projected down from the neckline. The inverse version at a low is bullish.
- **Double top / double bottom:** two tests of the same level that fail, followed by a break of the low (or high) between them.

### Continuation patterns

- **Triangles:** price contracts between converging lines. An ascending triangle (flat top, rising lows) more often breaks upward; a descending triangle more often breaks down; a symmetrical triangle simply signals a coming expansion.
- **Flags and pennants:** a brief, orderly pause against a strong move, after which the move often resumes. The measured target is the length of the move before the flag (the "pole").

:::idea
A pattern is a description of structure: swings, breaks and levels. A head and shoulders is a failed higher high (the right shoulder is a lower high) followed by a change of character (the neckline break). If you understand structure (Chapter 12), you understand every pattern, and you can define your entries with exact, testable rules instead of shapes.
:::

:::mistake Seeing patterns everywhere
The human eye finds shapes in noise. In real time, half-formed patterns fail often, and the same chart can be read as a triangle by one trader and a flag by another. If you cannot write a pattern down as exact rules and test it, treat it as background context only.
:::

:::takeaways
- Reversal patterns: head and shoulders, double tops and bottoms. Continuation: triangles, flags.
- Patterns are built from swings and breaks; the break confirms them, not the shape.
- Be sceptical of patterns that cannot be defined precisely.
:::

:::exercise
1. What completes a head-and-shoulders pattern, and how is its traditional target measured?
2. How does an ascending triangle differ from a descending one?
3. Describe a head and shoulders using only the language of market structure (HH, LH, CHoCH).
:::

## Indicators

> Indicators are formulas applied to price. They do not see anything price does not already show, but they measure it consistently, which is exactly what a rule-based trader needs.

:::objectives
- Understand moving averages, RSI, MACD, Bollinger Bands, ATR and Fibonacci retracements
- Know what each measures and how it is commonly used
- Choose a small set with clear jobs
:::

### Moving averages

A **moving average** smooths price over a number of periods. The **simple moving average (SMA)** weights every period equally; the **exponential moving average (EMA)** gives more weight to recent prices, so it reacts faster.

Common uses:

- **Trend filter:** price above a long average (such as the 200-period) suggests an uptrend; below, a downtrend.
- **Dynamic support or resistance:** in a healthy trend, pullbacks often stop near a medium average such as the 50-period.
- **Momentum shifts:** a shorter average crossing a longer one.

{{figure:ema_trend}}

### RSI

The **Relative Strength Index** compares the size of recent up-moves with recent down-moves on a scale of 0 to 100. Above 70 is called overbought and below 30 oversold. In strong trends RSI can stay overbought or oversold for a long time, so it is best read as a momentum gauge rather than a "reversal now" signal. It is most useful in ranges, where extremes do tend to reverse (Chapter 29).

{{figure:rsi_panel}}

### MACD

The **Moving Average Convergence Divergence** indicator is the difference between a 12- and a 26-period EMA, with a 9-period EMA of that difference as a signal line. Crossings and the histogram show changes in momentum. When price makes a new high but MACD makes a lower high (**divergence**), momentum is fading.

{{figure:macd_panel}}

### Bollinger Bands

**Bollinger Bands** draw lines two standard deviations above and below a 20-period average. They widen when the market is volatile and squeeze when it is quiet. A squeeze often precedes a breakout; touches of the outer bands in a range are often reversed.

{{figure:bollinger_panel}}

### ATR: the trader's ruler

The **Average True Range** is the average size of recent candles, including any gaps. It has no direction; it simply measures how much the market is moving. It is the most useful indicator for a rule-based trader because it lets every rule scale to current conditions:

- a stop placed **0.2 ATR beyond a zone** is wide on a wild day and tight on a quiet one;
- an **impulse** can be defined as a candle with a body of at least 1.5 ATR;
- targets and position sizes adapt automatically.

{{figure:atr_panel}}

### Fibonacci retracements

After a strong move, traders measure how far price pulls back as a percentage of the move, using ratios taken from the Fibonacci sequence: 23.6%, 38.2%, 50% (not a Fibonacci number, but widely watched), 61.8% and 78.6%. Pullbacks to the 38.2-61.8% area are common places to look for continuation entries.

{{figure:fibonacci}}

:::mistake Indicator overload
Adding a fifth indicator to a chart rarely adds information; most of them measure the same thing (recent price movement) in slightly different ways. Pick a small set with clear jobs, for example a trend filter, a volatility ruler and structure, and write down exactly how each is used.
:::

| Indicator | Measures | Used in this book's strategies |
|---|---|---|
| EMA 50 / 200 | Trend direction, dynamic support | Trend pullback (both); order blocks (EMA 200 filter) |
| ATR(14) | Volatility | Every strategy: impulses, stops, buffers |
| RSI(14) | Momentum | Range reversal (confirmation) |
| Bollinger Bands(20, 2) | Volatility and extremes | Range reversal (entry and target) |
| MACD | Momentum | Optional confirmation only |
| Fibonacci | Pullback depth | Optional: where pullbacks tend to end |

:::takeaways
- Indicators are formulas on price; their value is consistency, not prediction.
- Moving averages show trend; RSI and MACD show momentum; Bollinger Bands and ATR show volatility.
- ATR lets rules adapt to quiet and wild markets.
- Use few indicators, each with a defined job.
:::

:::exercise
1. Why does an EMA react faster than an SMA of the same length?
2. RSI on GBP/USD has been above 70 for two days. Is that a reason to sell? Explain.
3. Gold's 15-minute ATR is $6. What is the minimum body of a 1.5-ATR impulse candle, and how far is a stop placed 0.2 ATR beyond a zone?
4. What does a Bollinger Band squeeze tell you?
:::

## Multiple timeframes and top-down analysis

> The same market can be in an uptrend on the daily chart, a range on the hourly chart and a sharp decline on the 15-minute chart. Analysing from the top down keeps you on the right side of the bigger picture and tells you exactly where to look for a trade.

:::objectives
- Choose a set of timeframes that fits your style
- Run a complete top-down analysis in a fixed order
- Turn the analysis into a written bias and a list of levels
:::

### Choosing your timeframes

Use three timeframes, each about four to six times the next:

| Style | Direction (higher) | Structure (middle) | Entry (lower) |
|---|---|---|---|
| Day trading | H4 | H1 | M15 |
| Swing trading | D1 | H4 | H1 |
| Position trading | W1 | D1 | H4 |

{{figure:mtf_gold}}

### The top-down routine

:::rules Top-down analysis, every session
1. **Higher timeframe: direction.** Is price above or below the 200 EMA? Is structure making higher highs and higher lows, lower highs and lower lows, or neither? Write the bias: bullish, bearish or neutral.
2. **Higher timeframe: levels.** Mark the nearest two support and resistance zones above and below the price, the previous day's high and low, and round numbers.
3. **Middle timeframe: phase.** Is the market in an impulse, a pullback or a range? Where would a pullback end (a level, the 50 EMA, the 38.2-61.8% retracement)?
4. **Middle timeframe: the plan.** Write one or two "if-then" statements, for example: "If price pulls back to the 1.1180-1.1195 zone and a bullish trigger appears on M15, buy."
5. **Lower timeframe: the trigger.** Only when price reaches your area, look at the entry chart for the exact trigger your strategy requires.
6. **Calendar:** note any high-impact news that falls inside your trading window.
:::

:::example A top-down read of gold
The four-hour chart shows the trend and the nearest major zones. The hourly chart shows whether the latest move is a pullback within that trend. The 15-minute chart is where the setup appears: an impulse, a zone, a return. If the 15-minute setup points against a strong four-hour trend that is about to hit major resistance, the odds are worse than the setup alone suggests, and you pass. Chapter 42 walks through a complete real example.
:::

:::idea
The higher timeframe decides **whether** and **where** to trade; the lower timeframe decides **when**. Never let a lower-timeframe signal overrule the higher-timeframe picture. A long moving average on a low timeframe carries some of the higher timeframe's information: a 200-period EMA on the 15-minute chart covers about two trading days.
:::

:::practice
Every day for one week, before your session, run the top-down routine on EUR/USD and gold and write your bias, levels and if-then plan in your journal. After the session, note whether price did what your plan expected. This is the single most valuable habit in this book.
:::

:::takeaways
- Use three timeframes about 4 to 6 times apart.
- Higher timeframe: direction and levels. Middle: phase and plan. Lower: the trigger.
- Write the bias and the if-then plan before the session, not during it.
:::

:::exercise
1. List the three questions you would answer on H4, H1 and M15 before taking a day trade.
2. About how many hours of price does a 200-period EMA on the 15-minute chart cover?
3. Why can a valid 15-minute setup still be a poor trade?
4. Write an if-then plan for a sell trade on EUR/USD.
:::
