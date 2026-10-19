# Practical matters

Good analysis and good risk control still need a sound broker, the right orders and a clear view of costs, and they need protection from the people who make money selling dreams to traders. This part covers the practical side.

## Brokers and platforms

> Your broker holds your money and fills your orders. Choosing one is a risk decision, not a marketing one.

:::objectives
- Check whether a broker is properly regulated
- Understand account types and what they cost
- Know the differences between MetaTrader 4 and 5
:::

### Regulation first

A regulated broker must keep client money separate from its own, meet capital requirements, follow conduct rules and give you a route to complain. Before opening an account:

1. Find the exact **legal entity** you would contract with (large brokers have several, in different countries, with different protections). It is named in the account agreement and at the bottom of the website.
2. Look that entity up on the **regulator's own register**, not on the broker's website. Examples of regulators: the FCA (United Kingdom), ASIC (Australia), CySEC (Cyprus, for the EU), the FSCA (South Africa), the CMA (Kenya) and, in Uganda, the **Capital Markets Authority (CMA Uganda)**.
3. Check that the licence covers the services offered to clients in your country.
4. Read the client agreement: negative balance protection, how withdrawals work, fees for deposits and withdrawals.

:::mistake Choosing a broker for its bonus
Deposit bonuses, very high leverage and "VIP managers" are marketing, not protection. Some unregulated firms use them to attract deposits they never return. Regulation, segregation of client funds and a clean withdrawal record matter far more.
:::

### Account types

Most brokers offer a choice between:

- **Standard accounts:** no commission; the cost is in a wider spread. Simple to understand. All the tests in this book use Exness Standard-account prices and spreads.
- **Raw-spread or zero accounts:** very tight spreads plus a commission per lot. Often cheaper for frequent traders, but compare the total cost (spread plus commission) on the instruments you trade.

### MetaTrader 4 and 5

| Feature | MetaTrader 4 | MetaTrader 5 |
|---|---|---|
| Built for | Forex | Forex, metals, CFDs, multiple asset classes |
| Timeframes | 9 | 21 |
| Pending order types | 4 | 6 (adds buy stop limit and sell stop limit) |
| Position accounting | Hedging | Hedging or netting |
| Economic calendar | No | Built in |
| Automation | MQL4 | MQL5, plus an official Python package |

MetaTrader 5 is the platform used throughout this book: it offers more order types and timeframes than MetaTrader 4, a built-in economic calendar, and the tools to test strategies.

### Demo versus live

A demo account uses virtual money with real prices. It is the right place to learn the platform, test rules and build a track record. It differs from live trading in two ways: execution can be slightly kinder (less slippage), and there is no real money at stake, so emotions are weaker. That is why the step from demo to live should be small (Chapter 34).

:::takeaways
- Check the exact entity and its licence on the regulator's own register.
- Compare total costs: spread plus commission plus swaps.
- MetaTrader 5 adds more timeframes, order types, an economic calendar and Python automation.
- Demo results are a necessary first step, not proof of live results.
:::

:::exercise
1. Where should you verify a broker's licence, and why not on the broker's own website?
2. When can a raw-spread account with commission be cheaper than a standard account?
3. Name two reasons demo results can be better than live results.
:::

## Orders and trading costs

> An order is an instruction with exact conditions. Using the right type, with a stop and a target attached, is part of risk management.

:::objectives
- Use market, limit, stop and stop-limit orders correctly
- Understand stop losses, take profits, expiry and filling modes
- Know every cost a trade can carry
:::

### Order types

- **Market order:** buy or sell now, at the best available price. Fast, but the fill can differ slightly from the price you saw (slippage).
- **Limit order:** buy below the current price or sell above it; it waits for a better price. A **buy limit** expects a bounce; a **sell limit** expects a turn down.
- **Stop order:** buy above the current price or sell below it; it waits for confirmation that price is moving. A **buy stop** is used for breakouts; a **sell stop** for breakdowns.
- **Stop-limit order (MT5):** when the stop price is reached, a limit order is placed instead of a market order, which avoids bad fills but may not fill at all.

{{figure:order_types}}

### Stop loss and take profit

Every position should carry a **stop loss** and a **take profit** held at the broker, so they work even if your computer, power or internet fails. A stop loss becomes a market order when triggered, so in fast markets or gaps it can be filled at a worse price.

### Expiry and filling

Pending orders can have an **expiry time**, after which they are cancelled automatically. Brokers also apply a **filling policy** to each symbol: *fill or kill* (all or nothing), *immediate or cancel* (fill what is available now) or *return* (fill partially, keep the rest). MetaTrader 5 shows the allowed modes in each symbol's specification and normally picks a valid one for you; if an order is rejected for its filling mode, choose another in the order window.

:::idea
Send the stop loss and take profit **with the order**, so the broker holds them from the first second. If an order is rejected, read the reason in the Journal tab before trying again: a requote or "price changed" means the market moved and you can retry at the new price; "invalid stops" means your stop or target is too close to the price or on the wrong side; "not enough money" means the position is too large for your margin. Never retry blindly.
:::

### Every cost of a trade

{{table:costs}}

:::idea
Costs are certain; profits are not. A strategy's edge has to be larger than its costs after spread, commission, swaps and slippage, measured at the hours it actually trades. That is why every test in this book uses the broker's real spread at every minute rather than an average.
:::

:::takeaways
- Market orders fill now; limit orders wait for a better price; stop orders wait for movement.
- Attach the stop and target at the broker on every trade.
- Pending orders can expire; filling modes vary by symbol.
- Count every cost: spread, commission, swap and slippage.
:::

:::exercise
1. Gold is at 4,150. You want to buy only if it breaks above 4,170. Which order type do you use?
2. Why should the stop loss be held at the broker rather than in your head or on your computer?
3. Which costs does a trade opened at 10:00 UTC and closed at 14:00 UTC the same day avoid?
:::

## Avoiding scams

> Wherever people hope to get rich quickly, there are people selling the hope. In forex they are everywhere, especially on social media and messaging apps.

:::objectives
- Recognise the common forex and crypto scams
- Know the warning signs
- Use a checklist before giving anyone money or account access
:::

### Common scams

- **Guaranteed-profit signal sellers:** groups that charge for "90% accurate" signals, show only winning screenshots and never publish a complete, verifiable track record.
- **Account managers:** someone offers to trade your account for a share of profits, asks for your login or for you to deposit with a broker they choose. Losses, or disappearing funds, follow.
- **Unregulated brokers:** high bonuses, extreme leverage and easy deposits, then excuses, extra "fees" or silence when you try to withdraw.
- **Ponzi and "investment club" schemes:** fixed weekly or monthly returns paid from new members' deposits, often with rewards for recruiting friends.
- **Recovery scams:** after a loss, someone offers to recover your money for an upfront fee. They are frequently the same people.
- **Fake robots:** "expert advisors" sold with perfect backtests and no live, independently verified results.

### Warning signs

| Claim | Reality |
|---|---|
| "Guaranteed" or "risk-free" returns | No trading return is guaranteed |
| Fixed daily, weekly or monthly percentages | Real trading results vary, including losing months |
| Screenshots of winning trades only | Anyone can screenshot winners; ask for every trade |
| Pressure to act fast or to recruit others | A hallmark of fraud |
| Requests for your password, or to deposit with "their" broker | Never share login credentials |
| A perfect backtest with no live record | Overfitting at best (Chapter 34), fraud at worst |

:::note A checklist before you pay or share anything
- Is the firm or person licensed? Check the regulator's own register (in Uganda, the Capital Markets Authority).
- Is there a full, verifiable track record of every trade, including losses, over at least a year?
- Can you withdraw your money at any time without new conditions?
- Are they asking for your password, your PIN or remote access? If yes, stop.
- Does it sound too good to be true? Then it is.
:::

:::idea
The standard to demand from anyone selling a strategy, a signal service or a robot is the standard of this book: written rules, tests that include the losing years and the instruments where it failed, every trade recorded, and an honest out-of-sample result. If they cannot show that, do not pay.
:::

:::takeaways
- No legitimate trader or firm guarantees returns.
- Never share passwords or give remote access to your trading account.
- Demand complete, verifiable records, including losses.
- Check licences on the regulator's own register.
:::

:::exercise
1. List four warning signs of a forex scam.
2. A WhatsApp group shows ten winning trades and promises 30% a month. What questions should you ask?
3. Why are "recovery" services especially dangerous for someone who has just lost money?
:::
