# How the forex market works

Before you can analyse a chart or follow a strategy you need to know what you are actually buying and selling, what one move in price is worth, what leverage does to your account, when the market is awake and how to operate your trading platform. This part covers the mechanics every other chapter builds on.

## Currencies and pairs

> In forex you never buy "the euro" on its own. You always buy one currency and sell another at the same time, so every price is a ratio between two currencies.

:::objectives
- Read a currency pair and say which currency you buy and which you sell
- Understand bid, ask and spread
- Tell majors, minors and exotics apart, and know where gold and Bitcoin fit
- Recognise the instruments in this book and their broker symbols
:::

### Base and quote currency

A currency pair is written as two three-letter codes, for example **EUR/USD**. The first currency is the **base**; the second is the **quote**. The price tells you how many units of the quote currency one unit of the base currency costs.

If EUR/USD is 1.1250, one euro costs 1.1250 US dollars. When the price rises to 1.1300, the euro has strengthened against the dollar (or the dollar has weakened against the euro, which is the same thing).

- **Buying** EUR/USD (going **long**) means buying euros and selling dollars. You profit if the price rises.
- **Selling** EUR/USD (going **short**) means selling euros and buying dollars. You profit if the price falls.

Because every trade is a pair, a currency is never "up" or "down" in isolation. EUR/USD can rise because Europe's news was good, because America's news was bad, or both. Selling short is as normal as buying in forex: you do not need to own euros to sell EUR/USD.

:::example Reading the direction of USD/JPY
USD/JPY at 150.00 means one US dollar costs 150 Japanese yen. If it moves to 152.00, the dollar now buys more yen: the dollar strengthened and the yen weakened. A trader who bought USD/JPY at 150.00 is in profit; one who sold is losing.
:::

### Bid, ask and spread

Your broker always shows two prices:

- the **bid**, the price at which you can **sell**;
- the **ask** (or offer), the price at which you can **buy**.

The ask is always higher than the bid. The difference is the **spread**, and it is the main cost of trading on a Standard account. If you buy and immediately sell, you lose the spread.

{{figure:quote_ladder|EURUSD}}

:::idea
You buy at the ask and sell at the bid. A new buy trade therefore starts slightly negative by the size of the spread, and price must move at least the spread in your favour before you break even.
:::

Charts in MetaTrader show **bid** prices. That matters for stops: a sell trade is closed by buying, at the ask, so a sell's stop loss can be hit even when the bid line on the chart never touched it. When you place a sell, keep its stop at least a few spreads above the highs you are protecting against, and never so close that the spread alone can reach it.

### Majors, minors and exotics

Currency pairs are grouped by how much they are traded:

- **Majors** pair the US dollar with another of the world's most traded currencies. There are seven, shown in the table below. They have the most liquidity and the lowest spreads.
- **Minors** (or crosses) pair two major currencies without the dollar, such as EUR/GBP, EUR/JPY or GBP/JPY. Spreads are a little wider.
- **Exotics** pair a major currency with the currency of a smaller or emerging economy, such as USD/ZAR (South African rand), USD/KES (Kenyan shilling) or **USD/UGX** (Ugandan shilling). Liquidity is thin, spreads are wide, and prices can jump on local news. Many retail brokers do not offer them at all.

{{table:majors}}

### Gold and Bitcoin in a forex account

MetaTrader brokers also list instruments that are not currencies but are quoted like them:

- **XAU/USD** is gold priced in US dollars per troy ounce (XAU is gold's ISO code). Gold moves a great deal during the London and New York sessions and reacts strongly to US data and to fear in the markets.
- **BTC/USD** is Bitcoin priced in dollars. At most forex brokers it is a contract for difference (CFD): you trade the price, you do not own coins. Crypto trades seven days a week.

The table below lists every instrument in the book. On an Exness Standard account, symbol names end in a lower-case `m` (for example `XAUUSDm`); other brokers use other suffixes, so always check the exact name in your platform.

{{table:instruments}}

### How much each market moves

Instruments move by very different amounts. Gold and Bitcoin move several times more, in percentage terms, than the euro or the pound. That is why professional traders rarely use fixed distances like "a 20-pip stop" on every market: they measure stops and targets in multiples of each market's own recent movement, the ATR (Chapter 15).

{{figure:daily_range}}

:::practice
Open a demo account (Chapter 6 shows how), then find each instrument from the table in your platform's Market Watch window. Write down its bid, ask and spread at three different times of day: 06:00, 14:00 and 21:30 UTC (09:00, 17:00 and 00:30 in Kampala). Which hour has the widest spreads?
:::

:::takeaways
- A pair's price is the cost of one unit of the base currency in the quote currency. Buy if you expect it to rise, sell if you expect it to fall.
- You buy at the ask and sell at the bid; the spread is your cost.
- Majors always include the US dollar and are the cheapest to trade. Exotics such as USD/UGX are expensive and jumpy.
- Gold and Bitcoin trade like pairs on MetaTrader but move far more.
:::

:::exercise
1. GBP/USD moves from 1.2650 to 1.2600. Did the pound strengthen or weaken? Would a buyer or a seller be in profit?
2. The bid on EUR/USD is 1.12305 and the ask is 1.12313. What is the spread in points and in pips?
3. Why might a sell trade's stop loss be triggered even though the bid price on the chart never reached it?
4. Name the seven major pairs and the central bank behind each non-dollar currency.
:::

## Pips, lots, spreads and profit

> A trade's result is simple arithmetic: how far price moved, times how much you traded, times what each unit of movement is worth. This chapter makes that arithmetic automatic.

:::objectives
- Define a pip and a point, and convert between them
- Know the standard, mini and micro lot and the smallest trade size
- Calculate the value of a pip and the profit or loss of any trade
- Measure the cost of the spread and overnight swaps
:::

### Pips and points

A **pip** ("percentage in point") is the traditional unit of price movement:

- For most pairs it is the fourth decimal place: 0.0001. EUR/USD moving from 1.1250 to 1.1275 is a 25-pip move.
- For pairs quoted in Japanese yen it is the second decimal place: 0.01. USD/JPY moving from 150.00 to 150.40 is 40 pips.

Modern brokers quote one extra digit, a **fractional pip**. In MetaTrader this smallest step is called a **point**. On a five-digit EUR/USD quote, 1 pip = 10 points. MetaTrader reports spreads and stop distances in points, so always check which unit you are reading.

Gold and Bitcoin have no official pip. In this book, as in many trading communities, one pip of gold is $0.10 and one pip of BTC/USD is $1.

### Lots

You choose your trade size in **lots**:

| Name | Lots | Units of a currency pair | Value of 1 pip on EUR/USD |
|---|---|---|---|
| Standard lot | 1.00 | 100,000 | $10.00 |
| Mini lot | 0.10 | 10,000 | $1.00 |
| Micro lot | 0.01 | 1,000 | $0.10 |

On MetaTrader 5 the smallest trade is usually 0.01 lot, in steps of 0.01. For gold, one lot is usually 100 troy ounces; for BTC/USD at Exness, one lot is 1 bitcoin. Contract sizes differ between brokers and instruments, so check the specification (Chapter 6 shows where).

### What one pip is worth

For a pair quoted in US dollars (EUR/USD, GBP/USD, AUD/USD, NZD/USD), one pip on one standard lot is always $10: 100,000 × 0.0001 = 10 dollars.

When the dollar is the base currency (USD/JPY, USD/CHF, USD/CAD), profit arrives in the quote currency and must be converted. One pip on one lot of USD/JPY is 100,000 × 0.01 = 1,000 yen, which at 150 yen per dollar is about $6.67. That value changes slightly as the exchange rate moves.

MetaTrader does this conversion through two numbers in every symbol's specification: the **tick size** (the smallest price step) and the **tick value** (what one tick is worth for one lot in your account currency). Every pip value and position size in this book is computed from these two numbers, exactly as in the table below.

{{table:pip_values}}

### Calculating profit and loss

The general formula is:

**Profit = (exit price − entry price) × direction ÷ tick size × tick value × lots**

where direction is +1 for a buy and −1 for a sell. In pips it becomes simpler: **profit = pips gained × pip value per lot × lots**.

:::example A buy and a sell
You buy 0.5 lot of EUR/USD and it rises 25 pips. Profit = 25 pips × $10 per pip per lot × 0.5 lots = **$125**.

You sell 0.3 lot of USD/JPY and it rises 40 pips against you. Each pip on one lot is worth about $6.33 at the rate in the table, so the loss is 40 × 6.33 × 0.3 ≈ **$76**.
:::

{{table:pnl_examples}}

### The spread as a cost

Every round trip costs the spread once: you buy at the ask and later sell at the bid (or the reverse). On a Standard account there is no separate commission, so the spread is the main cost. It is small on one trade but large over hundreds of trades, and much larger at certain hours, as Chapter 4 shows.

{{table:spread_costs}}

:::idea
Express costs relative to what you are trying to make. A 0.8-pip spread is trivial on a 100-pip target and enormous on a 3-pip scalp. This single fact decides which trading styles can work for a retail trader (Part V).
:::

### Overnight swaps

If a position is still open at the daily rollover (21:00 UTC at Exness, midnight in Kampala), the broker charges or pays a **swap**. It reflects the interest-rate difference between the two currencies plus the broker's fee. Forex swaps are charged three times on Wednesday night to cover the weekend. Gold and crypto swaps can be large.

{{table:swaps}}

A day trader who closes every position before rollover never pays swap. A swing trader who holds for a week pays it every night, so it must be part of the plan (Chapter 24).

:::takeaways
- 1 pip = 0.0001 for most pairs and 0.01 for yen pairs; 1 pip = 10 points on five-digit quotes.
- 1 lot = 100,000 units; 0.01 lot is the usual minimum. One pip on one lot of a dollar-quoted pair is $10.
- Profit = pips × pip value × lots. MetaTrader's tick size and tick value make the conversion exact.
- The spread is paid on every trade and swaps on every night held, so both belong in every plan and every test.
:::

:::exercise
1. You buy 0.2 lot of GBP/USD at 1.27150 and close at 1.27630. How many pips did you make, and how much money?
2. What is one pip worth on 0.05 lot of EUR/USD?
3. You sell 0.1 lot of gold at 4,150.00 and buy it back at 4,162.00. Using gold's contract of 100 ounces per lot, what is the result?
4. Why does the value of a pip on USD/JPY change over time, but not on EUR/USD?
:::

## Leverage and margin

> Leverage lets a small deposit control a large position. It is not free money: it multiplies losses exactly as much as gains, and it is the most common way beginners destroy an account.

:::objectives
- Calculate the margin a trade requires
- Understand equity, free margin, margin level and stop-out
- See why leverage amplifies both gains and losses
- Size positions from risk, never from available leverage
:::

### What leverage is

One standard lot of EUR/USD is 100,000 euros, worth over $110,000. Few retail traders have that much. With **leverage**, the broker asks you to deposit only a fraction of the position's value, the **margin**, and in effect lends you the rest.

**Margin = position value ÷ leverage**

With leverage of 1:100, one lot of EUR/USD needs about 1% of its value as margin.

{{table:leverage}}

The last column of the table is the key point: **the profit or loss on the position does not depend on the leverage**. One lot of EUR/USD gains or loses about $1,100 for every 1% move whether your leverage is 1:10 or 1:500. Leverage only changes how much of your money is locked as a deposit, and therefore how large a position you are *able* to open.

### Equity, free margin and margin level

MetaTrader shows these numbers at the bottom of the Trade tab:

- **Balance:** your deposits plus closed profits and losses.
- **Equity:** balance plus the floating profit or loss of open positions. This is what your account is worth right now.
- **Margin:** the deposit locked by open positions.
- **Free margin:** equity minus margin, the money available for new positions.

**Margin level = equity ÷ margin × 100%.** If losses push the margin level down to the broker's **margin call** level you receive a warning; at the **stop-out** level the broker starts closing your positions, largest loss first, to protect itself. Each broker publishes its own levels; check yours before trading.

:::example How over-leverage ends an account
An account of $1,000 opens 1 lot of EUR/USD with 1:500 leverage. The margin is only about $225, so the platform allows it. But one pip is now worth $10, so a normal 50-pip move against the trade costs $500, half the account, and a move of less than 100 pips can trigger a stop-out. Nothing about the market was unusual; the position was simply about forty times too big.
:::

### Leverage regulations

Regulators in many countries cap retail leverage. In the European Union and the United Kingdom, for example, retail clients are limited to 1:30 on major pairs, 1:20 on gold and 1:2 on crypto. Offshore brokers often offer 1:500 or more. High maximum leverage is not a feature to use; it is simply a ceiling.

:::idea
Decide the money you are willing to lose if the trade is wrong (for example 1% of equity), find where the trade is wrong on the chart (the stop), and let those two numbers set the position size (Chapter 17). Leverage is then only a check that the broker will accept the position. Trading this way, a 1:500 account and a 1:30 account take exactly the same trades.
:::

:::takeaways
- Margin = position value ÷ leverage. Leverage changes the deposit, not the profit or loss per pip.
- Equity is what your account is worth now; margin level = equity ÷ margin.
- Stop-out closes positions automatically when equity falls too far.
- Size positions from the risk you accept at your stop, never from the maximum leverage available.
:::

:::exercise
1. At 1:100 leverage, what margin does 0.5 lot of EUR/USD need when the price is 1.1200?
2. Your equity is $2,000 and used margin is $400. What is the margin level?
3. Two traders buy 1 lot of EUR/USD, one with 1:30 leverage and one with 1:500. Price falls 40 pips. Who loses more?
4. Explain in one sentence why "I only used 5% of my margin" says nothing about how risky a trade is.
:::

## Market sessions

> Forex trades 24 hours a day on weekdays, but not evenly. Activity, spreads and opportunity follow the sun around the world's financial centres.

:::objectives
- Know the four sessions in UTC and Kampala time
- See from real data when each instrument is busiest and when spreads widen
- Understand rollover and weekend gaps
- Choose the hours you will trade
:::

### The four sessions

The forex week opens on Sunday evening (UTC) when Sydney starts trading, and closes on Friday evening when New York stops. Between those times trading passes through four main centres.

{{figure:session_map}}

{{table:sessions}}

The **London session** is the largest: more currency changes hands in London than anywhere else. The **London-New York overlap** (roughly 12:00 to 16:00 UTC, 15:00 to 19:00 in Kampala) is usually the most active part of the day, because both markets are open and most US economic data is released at its start.

### What the data shows

The chart below uses a year of real one-minute data. For each hour of the day it shows the average size of a 15-minute candle, relative to each instrument's own average.

{{figure:hourly_activity}}

Three patterns stand out:

1. Activity rises sharply when London opens (around 07:00 UTC) and peaks during the overlap with New York.
2. The late New York and early Asian hours (about 20:00 to 23:00 UTC) are the quietest.
3. USD/JPY is relatively more active in Asian hours, because Tokyo is its home market.

Spreads follow the opposite pattern. They are tightest when activity is high and widest when liquidity is thin, especially around the **daily rollover** at 21:00 UTC, when banks settle positions and many liquidity providers step back.

{{figure:hourly_spread}}

:::mistake Trading the rollover hour
A trader in Kampala finishes work, opens the platform at midnight local time (21:00 UTC) and places a trade on GBP/USD. In the worst minutes of that hour the spread is several times its daytime value, so the trade can start deep in the red and a nearby stop can be hit by the spread alone. Avoid opening trades in the hour around rollover.
:::

### Weekends and gaps

Forex closes from Friday evening to Sunday evening (UTC). News can still happen over the weekend, so Monday's first price can be far from Friday's close: a **gap**. A stop loss does not protect you inside a gap; it is filled at the first available price, which can be much worse. For that reason many traders do not open new short-term trades after about 20:00 UTC on Friday, and reduce positions they would not want to hold through a surprise.

Bitcoin never closes, but it is calmer at weekends, when banks and institutions are away.

{{figure:btc_week}}

### Choosing your hours

From Kampala, the most useful windows are:

| Window | UTC | Kampala | Good for |
|---|---|---|---|
| London open | 07:00-10:00 | 10:00-13:00 | Breakouts of the Asian range, the first moves of the day, gold |
| London-New York overlap | 12:00-16:00 | 15:00-19:00 | The most active hours; US data at 12:30 or 13:30 UTC |
| Asian session | 00:00-06:00 | 03:00-09:00 | USD/JPY; quiet ranges for other pairs |
| Rollover | about 20:30-22:00 | 23:30-01:00 | Avoid new trades |

:::practice
For one week, open a 15-minute chart of EUR/USD and gold at the same three times each day (10:00, 15:00 and 23:00 Kampala time) and note how large the last few candles are. Compare your notes with the hourly activity chart above.
:::

:::takeaways
- London (about 07:00 to 16:00 UTC) is the busiest centre and the London-New York overlap the most active window.
- Activity is lowest and spreads widest in the late New York and rollover hours.
- Weekend gaps can jump over stop losses.
- Kampala is UTC + 3, so London opens at about 10:00 or 11:00 your time and the overlap runs into the early evening.
:::

:::exercise
1. In Kampala time, roughly when does the London-New York overlap take place?
2. Using the hourly spread chart, around what UTC hour do spreads jump, and why?
3. Why is a stop loss not a guarantee over a weekend?
4. You can trade only between 19:00 and 23:00 Kampala time. Which part of that window is useful, and which should you avoid?
:::

## Who moves the market

> The forex market is the largest financial market in the world, but it has no central exchange. Knowing who trades it, and why, explains much of how prices behave.

:::objectives
- Describe the structure of the over-the-counter forex market
- Know the main participants and what drives each of them
- Understand where a retail trader's orders actually go
:::

### A market without an exchange

Shares trade on exchanges with one central order book. Forex is **over the counter (OTC)**: banks, institutions and brokers trade directly with each other through electronic networks. According to the Bank for International Settlements, which surveys the market every three years, turnover is several trillion US dollars a day, the large majority of it involving the US dollar.

Because there is no single exchange, there is no single "true" price. Each broker streams its own quotes, built from prices offered by its liquidity providers. Prices at large brokers are very close to each other, but not identical, which is one reason to test strategies on data from the broker you actually trade with.

### The participants

| Participant | Why they trade | Typical influence |
|---|---|---|
| Central banks | Monetary policy, sometimes direct intervention to steady their currency | The biggest movers: a surprise rate decision can move a currency for weeks |
| Commercial and investment banks | Dealing for clients and for their own books; they make the market | Provide most of the liquidity; their activity defines the sessions |
| Hedge funds and asset managers | Speculation, hedging international portfolios, carry trades | Large directional flows, especially around macro themes |
| Corporations | Paying for imports, converting export earnings, hedging | Steady flows; month-end and quarter-end can be busy |
| Retail traders | Speculation through brokers | A small share of volume; they rarely move major pairs |

### Where your order goes

When you click Buy in MetaTrader, your broker either takes the other side of your trade itself (a **market maker**) or passes it to banks and liquidity providers (**STP** or **ECN** models), or a mix of both depending on the account. In all cases the broker earns from the spread and/or a commission. What matters to you is that orders are filled fairly, at the quoted price or close to it, and that the broker is properly regulated (Chapter 40).

:::idea
Retail traders cannot move EUR/USD; they follow flows created by central banks, banks, funds and corporations. Strategies that work tend to align with how those large players behave: they trade when the large players are active, and they respect the price levels where large orders were filled before. The liquidity and order-block ideas in Chapters 30 and 31 are built on exactly that.
:::

:::takeaways
- Forex is over the counter: there is no central exchange and no single official price.
- Central banks are the most powerful participants; banks provide most liquidity; funds and corporations create large flows.
- Retail traders are price takers. Trade when liquidity is high and test on your own broker's data.
:::

:::exercise
1. What does "over the counter" mean, and why does it matter for testing a strategy?
2. Which participant can cause the largest single move in a currency, and how?
3. Give two reasons a corporation might buy or sell a currency that have nothing to do with speculation.
:::

## Your trading platform: MetaTrader 5

> Every technique in this book is useless if you cannot execute it quickly and correctly. This chapter walks you through MetaTrader 5, step by step, until placing a trade with a stop and a target is routine.

:::objectives
- Open a demo account and log in to MetaTrader 5
- Set up charts, timeframes, indicators and drawing tools, and save them as a template
- Read a symbol's specification
- Place, modify and close market and pending orders with a stop loss and take profit
- Use the Trade, History and Journal tabs, alerts and the mobile app
:::

### Getting started

1. **Choose a regulated broker** that offers MetaTrader 5 (Chapter 40 explains how to check regulation).
2. **Open a demo account** on the broker's website, or in MetaTrader 5 through *File → Open an Account*: search for the broker, choose a demo server and fill in the form. Note the login number, password and server name.
3. **Download MetaTrader 5** from the broker's website (desktop), and the mobile app from your phone's app store.
4. **Log in** with *File → Login to Trade Account*: enter the login, password and server.

When you are connected, the bottom-right corner of the window shows the connection speed instead of "No connection".

### The main windows

| Window | Open it with | What it is for |
|---|---|---|
| Market Watch | View → Market Watch (Ctrl+M) | The list of instruments with bid and ask. Right-click → Symbols to add instruments |
| Navigator | View → Navigator (Ctrl+N) | Your accounts, indicators and scripts |
| Toolbox | View → Toolbox (Ctrl+T) | Tabs for open trades (Trade), closed trades (History), alerts, the economic calendar and the Journal |
| Data Window | View → Data Window (Ctrl+D) | Exact open, high, low, close and indicator values under the cursor |
| Charts | File → New Chart, or drag a symbol from Market Watch | Where you analyse and trade |

### Setting up a chart

1. **Choose the chart type:** right-click the chart → Properties (F8) and set candlesticks. In the Show tab, tick *Show Ask line* so you can see the price you buy at.
2. **Choose the timeframe** with the toolbar buttons (M1, M5, M15, M30, H1, H4, D1, W1, MN) or by right-clicking the chart → Timeframes.
3. **Add indicators** with *Insert → Indicators*: under *Trend*, a Moving Average with period 50, method Exponential, applied to Close, and a second one with period 200; Bollinger Bands with period 20 and deviation 2; under *Oscillators*, Average True Range with period 14, and the Relative Strength Index with period 14 and levels at 30 and 70.
4. **Draw** with *Insert → Objects*: horizontal lines for levels, trendlines, rectangles for zones, and *Fibonacci → Fibonacci Retracement*.
5. **Measure distances** with the crosshair (press the middle mouse button or Ctrl+F, then drag): it shows the distance in points and the number of bars.
6. **Save a template:** right-click the chart → Templates → Save Template. Load it on any other chart the same way, so every chart looks identical.
7. **Save a profile** (*File → Profiles → Save As*) to keep your whole set of charts.

:::practice
Build a template called "analysis" with the 50 and 200 EMAs, ATR(14) and the ask line. Open EUR/USD, GBP/USD and gold on H4, H1 and M15 (nine charts) and apply the template to all of them. Save the set as a profile. You will use it for the rest of the book.
:::

### Reading a symbol's specification

Right-click a symbol in Market Watch → *Specification*. The important fields:

| Field | Meaning |
|---|---|
| Digits | How many decimals the price has |
| Contract size | Units per 1 lot (100,000 for a forex pair, usually 100 ounces for gold) |
| Tick size / tick value | Smallest price step and its value per lot in your account currency |
| Volume min / step | Smallest trade and lot increment (usually 0.01) |
| Stops level | Minimum distance, in points, between the price and a new stop or target (often 0) |
| Swap long / short | Overnight financing per lot, and the day the triple swap is charged |
| Sessions | The hours the instrument trades |

### Placing a market order

1. Press **F9** (or *Tools → New Order*, or double-click the symbol in Market Watch).
2. Check the **Symbol**.
3. Set **Type** to *Market Execution*.
4. Enter the **Volume** in lots, calculated from your risk (Chapter 17), never guessed.
5. Enter the **Stop Loss** and **Take Profit** prices.
6. Click **Buy by Market** or **Sell by Market**.

The trade appears in the Toolbox's Trade tab, and dotted lines for the stop and target appear on the chart.

:::mistake Opening first, adding the stop later
Some traders open the trade and plan to "add the stop in a second". Prices can move fast, the internet can drop, and the phone can freeze. Enter the stop loss and take profit in the order window before you click Buy or Sell, every time.
:::

### Placing a pending order

1. Press F9 and set **Type** to *Pending Order*.
2. Choose the order type (Chapter 41 explains each): Buy Limit (buy below the current price), Sell Limit (sell above it), Buy Stop (buy above it), Sell Stop (sell below it), or the stop-limit versions.
3. Enter the **Price**, the volume, the stop loss and the take profit.
4. Set an **Expiration** if the order should cancel itself, for example at the end of the session.
5. Click **Place**.

### Managing open trades

- **Modify:** in the Trade tab, right-click the position → *Modify or Delete*, or drag the stop and target lines on the chart (enable *Tools → Options → Charts → Show trade levels*).
- **Close:** click the small cross at the end of the position's row in the Trade tab, or right-click → *Close Position*. You can close part of a position by entering a smaller volume in the close window.
- **History:** the History tab lists every closed trade; right-click → *Report* exports a statement for your journal.
- **Journal:** the Journal tab logs every request and the broker's answer. If an order is rejected, the reason is here.

### Alerts and the calendar

- **Price alerts:** in the Toolbox's Alerts tab, right-click → *Create*, then choose the symbol, the condition (for example Bid > 1.1300) and the action (a sound, or a notification to your phone). Alerts let you wait for a level without staring at the screen.
- **Economic calendar:** the Calendar tab in the Toolbox lists scheduled releases with their impact. Chapter 9 explains how to use it.

### The mobile app

Log in to the same account in the MetaTrader 5 app. You can view charts, place and modify orders and receive notifications from the alerts you set on the desktop (link them with the MetaQuotes ID shown in the app's settings). Use the phone for monitoring and emergencies; do your analysis on the larger screen.

:::checklist Before every trade in MetaTrader 5
- The right symbol and the right account (demo or live)?
- Volume calculated from the stop distance and your risk percentage?
- Stop loss and take profit entered in the order window?
- Spread normal for this hour?
- No high-impact news in the next 30 minutes?
:::

:::takeaways
- Practise everything on a demo account first; it uses real prices and virtual money.
- Save one chart template with your indicators and use it everywhere.
- Read each symbol's specification: contract size, tick value, minimum volume and swaps.
- Enter the stop loss and take profit before sending every order; use pending orders and alerts so you do not have to watch the screen.
:::

:::exercise
1. Which tab shows your open positions, and which shows closed trades?
2. Where do you find the contract size and the swap of gold in MetaTrader 5?
3. You want to buy EUR/USD only if it falls to 1.1180. Which pending order type do you use?
4. Why should you set a price alert rather than watch a chart for hours?
:::
