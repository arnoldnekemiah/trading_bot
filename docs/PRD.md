# MT5 trading bot — product requirements

Oct 18, 2026 · @Arnold · (Markdown copy of "MT5 trading bot - MacoS.pdf")

A Python trading bot that trades forex majors and crypto on an Exness MT5 demo account, controlled and monitored from a
web dashboard, all running directly on the MacBook during development.

## Goals and scope

The MVP must prove one thing: a strategy that survives realistic backtesting also behaves the same way on a live Exness
demo account, under the owner's control.

**MVP goals**

1. Connect a Python bot to MT5 (Exness demo) and place, modify and close orders reliably.
2. Run one strategy (the quiet-range engine) on 2–3 forex majors plus BTCUSD.
3. Start every session in Off; the owner switches the bot between Off, Watch, Approve and Auto.
4. Record every signal, order, fill, mode change and error in a database.
5. Show live status, open positions, P&L and performance analytics on a dashboard, and let the owner change settings
   there.
6. Compare live demo results against the backtest and flag drift.

**Out of scope for the MVP**

- Real-money trading and VPS hosting (Phase 7).
- A sellable MQL5 Expert Advisor, licensing and a sales website (Phase 8, only if we decide to sell).
- More than one strategy engine running live.
- Machine learning models.
- Mobile app (Telegram alerts cover mobile).

**Success criteria (to confirm — see Open decisions)**

| Metric | Target |
|---|---|
| Profit factor (after spread, commission, swap) | ≥ 1.3 |
| Maximum drawdown | ≤ 15% |
| Out-of-sample years | Profitable in each |
| Live demo vs backtest | Win rate and average R within agreed tolerance |
| Bot uptime during trading windows | No missed sessions due to crashes |

## Architecture

During development everything runs directly on the MacBook, with no virtual machine: MT5 for Mac, the Python bot and
Docker Desktop.

- **MT5 for Mac (built-in Wine):** MetaTrader 5 terminal logged in to Exness demo; Bridge = Windows Python + MetaTrader5
  (fallback: EA file bridge).
- **Python bot engine:** runs natively on macOS, boots in Off; modes, strategy, risk, orders.
- **Docker Desktop on macOS:** PostgreSQL (trades, configs), Redis (live state, mode), FastAPI (REST + WebSocket),
  Streamlit (owner dashboard).
- **External:** Exness demo servers (prices and order fills); Telegram (alerts, approvals, /off).

MT5 for Mac is the Windows terminal running inside its own built-in Wine. The official `MetaTrader5` Python package only
runs on Windows, so a bridge sits inside that Wine: Windows Python with the package, which the bot on macOS calls over a
local port (`mt5linux`). If that proves unstable, the fallback is a small MQL5 EA that exchanges order and position
messages with the bot through files in a shared folder. The database, API and dashboard run in Docker Desktop on the Mac.

The bot talks to MT5 only through `mt5_client.py`, which has three interchangeable adapters chosen by `MT5_BRIDGE` in
`.env`: `mt5linux` (Mac, primary), `ea_files` (Mac, fallback) and `native` (Windows VPS later). Moving to a VPS changes
that one setting, not the bot code.

## Bot control

The bot never trades on its own initiative: it boots in Off every time, and only the owner moves it to a mode that
places orders.

| Mode | Analyses market | Places orders | Use it for |
|---|---|---|---|
| Off | No | No new ones (open trades are still managed: time exits, stop moves) | Default on start. Still connected; shows prices and account. |
| Watch | Yes | No | Logs "paper" signals with entry, SL and TP to compare against what the market did. |
| Approve | Yes | Only after the owner taps Yes | Each signal goes to the dashboard and Telegram with Yes / No and an expiry (`approval_timeout_seconds`, 300 s in the shipped risk config). |
| Auto | Yes | Yes, within risk limits | Only after Watch and Approve results are trusted. |

**Controls available in every mode**

- **Stop:** switch to Off immediately, choosing to leave open trades or close all of them.
- **Close all:** flatten every position the bot opened (identified by magic number).
- **Confirm steps (FR-54):** what adds risk or closes trades asks first (switching to Auto, a manual trade, taking
  a setup, Close all, Stop-and-close); what only reduces risk is carried out at once (Off, Watch, plain Stop).
- **Per-strategy and per-symbol switches:** e.g. range engine on EURUSD only.
- **Mode changes from:** the dashboard (primary) and Telegram commands (`/status`, `/off`, `/watch`, `/approve`,
  `/auto`, `/closeall`) as backup.

**Automatic fall back to Off** (with an alert) when:

- daily loss limit or max drawdown is hit,
- the MT5 connection or account login is lost,
- spread exceeds the per-symbol maximum for longer than a set time,
- the bot's heartbeat to the database stops, or the reconciler finds positions it cannot explain.

Every mode change is written to the audit log with who changed it, from where, when and why.

## Strategy

The MVP runs one engine: a quiet-hours range strategy, the same public concept Forex Fury describes (range-based, low
volatility, one hour a day, one pair per account), rebuilt from scratch with our own code and validated on Exness data.

**Baseline quiet-range engine**

1. **Window:** a low-volatility hour per symbol, found from Exness data (not assumed).
2. **Volatility filter:** trade only when ATR or Bollinger width is below its N-day percentile.
3. **Range:** high and low of the last N bars before the window.
4. **Entry:** fade price at the range edge, confirmed by RSI or Bollinger extreme.
5. **Exit:** TP at range midpoint or opposite edge; SL a fixed ATR multiple beyond the range; time exit when the window
   closes.
6. **Guards:** max spread, news blackout, one trade per symbol per day, daily loss kill switch.

All parameters live in a versioned config (YAML in the repo, editable copy in the database) and are tuned per symbol.

**How we beat Forex Fury**

| Forex Fury | Ours |
|---|---|
| One strategy, one hour | Engine plug-in design; a trend/breakout engine follows after the MVP |
| Fixed downloadable set files | Per-broker, per-pair parameters from walk-forward testing |
| Volatility filter | Plus regime detection and spread-aware entries at rollover |
| Forex only | Forex plus crypto |
| Myfxbook widgets | Own dashboard with expectancy, drawdown, slippage, spread cost, drift alerts |
| Static risk presets | Risk that scales down after drawdown or high volatility |

**Validation before any demo trading**

- Backtest on real ticks with Exness spreads, commission and swap.
- Walk-forward optimisation; hold out the last 12 months as untouched out-of-sample data.
- Monte Carlo reshuffle of trades to estimate worst-case drawdown.
- Stress test on high-impact news days and rollover spread spikes.
- Benchmark against Forex Fury's public Myfxbook profit factor and drawdown.

## Functional requirements

Seven components, each a separate module with its own tests; IDs (FR-x) are for referencing in Claude Code tasks.

**Bot engine (Python on macOS, reaching MT5 through the bridge)**

- FR-1 Connect to MT5 through the adapter set by MT5_BRIDGE and log in with credentials from `.env`; retry with backoff;
  expose connection state.
- FR-2 Discover symbols with `symbols_get()`; read contract specs (`symbol_info`) every session — never hardcode
  suffixes, lot sizes or tick values.
- FR-3 Pull candles and ticks per symbol and timeframe; run strategies on each closed candle.
- FR-4 Strategy plug-in interface: `generate_signal(data, config) -> Signal | None` with side, entry, SL, TP and reason
  text.
- FR-5 Mode controller (Off / Watch / Approve / Auto) read from Redis; boots in Off.
- FR-6 Reconciler: every loop, compare MT5 positions with the database and fix or flag drift. A bot position whose
  order result was lost (bridge timeout after the fill, journal write failed) is adopted from the signal named in its
  order comment (status `unknown` until then); only positions it cannot match are "unexplained" and force Off.
- FR-7 Heartbeat to Redis every 5 s. Optional dead-man's switch: `HEALTHCHECK_URL` is pinged every minute while the
  loop, Redis and Postgres are healthy, so an outside service warns when the whole host is down.

**Risk manager**

- FR-8 Position size from % risk per trade and SL distance, using symbol tick value. Small accounts: with
  `min_lot_max_risk_pct` set, a size below the minimum lot trades the minimum lot when one stop-out costs at most that
  % of equity (owner choice 2026-10-30 on the ~100 USD demo: 100).
- FR-9 Limits: max daily loss, max drawdown, max open trades (per symbol and total), max spread, news blackout, weekend
  rule for forex, crypto swap check. The news calendar survives a failing feed (the archived week is read back at
  start-up) and reports itself stale after 12 h without an answer: a warning to the owner, entries are not blocked
  (owner decision 2026-10-30). A strategy that raises on 3 candles in a row is switched off for that pair; the other
  pairs keep trading. The spread guard (a spread above the cap for `spread_breach_seconds` -> Off) looks only at
  activated pairs (enabled in a strategy and switched on; on a client account also offered to it) or pairs holding a
  bot position, and only while their market is open: a closed market's stale quote is never a breach (owner decision
  2026-11-01, after a client account fell back to Off 22 times on closed EURUSD/GBPUSD). An instrument the broker
  cannot read (not in Market Watch, unknown name) fails only that instrument's call and that signal, never the MT5
  link or the account's mode; one published signal that fails never stops the next one. Live client accounts whose
  client kept "Default" use the owner's `live_default_risk_pct` (risk config, null = the risk per trade), capped by
  the risk per trade; a client's own value always wins.
- FR-10 Any breached limit blocks new orders and can force Off. The daily-loss and drawdown limits measure only the
  bot's own trades (closed live trades plus the floating result of its open positions; drawdown from the peak of
  their result since `drawdown_peak_since`): manual trades, deposits, withdrawals and demo resets never lock the bot
  (owner decision 2026-10-28). Each trade counts in % of the account equity when it opened (the last 60 s equity
  snapshot before its entry) and the %s compound, so a later change of balance or a switch to a smaller account does
  not inflate them either (owner decision 2026-10-31, after 118 USD lost on the 10,000 USD demo read as a 54%
  drawdown on the ~100 USD demo). Equity still sizes every trade. The dashboard's live result curve and the
  performance PDF show the bot's own net result, not the account equity.

**Order manager**

- FR-11 Send market orders with SL and TP; magic number per strategy; comment carries signal ID.
- FR-12 Handle requotes and rejections with bounded retries; log every MT5 return code.
- FR-13 Break-even and trailing stop rules per strategy (`management`: `breakeven_at_r`, `trail_atr_mult`,
  `trail_after_r`) on every engine, applied identically live, in paper trades and in backtests
  (`bot/fills.managed_sl`: the stop is checked first, then moved after each M1 bar; it only moves in the trade's
  favour; R is measured against the initial stop; exits `be` / `trail`); Close all.

**Data layer (PostgreSQL + Redis)**

- FR-14 Tables: `signals`, `orders`, `trades`, `equity_snapshots` (every minute), `strategy_configs` (versioned),
  `mode_changes`, `audit_log`, `errors`.
- FR-15 Redis keys for live state (mode, positions, heartbeat) and a pub/sub channel for dashboard updates and approval
  requests.

**API (FastAPI)**

- FR-16 REST: status, positions, trades (filterable), stats, configs (read, validate, save as new version), mode change,
  close all, approve/reject signal.
- FR-17 WebSocket: live prices, positions, P&L, signals, alerts.
- FR-18 Login with a single owner account (JWT); every write is audited.

**Dashboard (Streamlit for MVP)**

- FR-19 Live page: mode switch, Stop and Close all buttons, heartbeat, open positions, today's P&L, risk budget used,
  pending approvals.
- FR-20 Analytics page: equity curve, win rate, profit factor, expectancy, max drawdown, average R, P&L by symbol,
  session and weekday, spread and slippage cost.
- FR-21 Journal page: each trade on a price chart with entry, exit and the signal's reason.
- FR-22 Settings page: edit strategy and risk parameters with validation; show diff against the current version before
  saving.
- FR-23 Backtest vs live page: same metrics side by side, with drift flagged. Daily drift check per strategy/pair
  (live and paper, last 90 days, against that pair's newest single-engine backtest, at least 20 trades): Telegram
  lists the pairs outside `drift_tolerance` with a switch-off button; nothing is switched off automatically.

**Alerts (Telegram)**

- FR-24 Trade opened/closed, approval requests, mode changes, limit breaches, errors, daily summary; accepts the control
  commands listed under Bot control. Events are also kept in a capped Redis stream read with Telegram's own cursor
  (nothing is lost while it restarts; stale ones are dropped); a command answered after its timeout is reported late.

**Multi-account product (hosted for clients; plan approved 2026-10-24)**

- FR-25 Per-account data: every signal, order, trade, equity snapshot, mode change, audit and error row carries
  `account_id`; `Repo.for_account(n)` and `Bus.for_account(n)` scope reads, writes, keys and channels to one account.
  Account 1 is the owner's and keeps the original `bot:` Redis names, so the single-owner setup (`ROLE=single`) is
  unchanged.
- FR-26 Central signal engine (`ROLE=signal`): runs the enabled strategies on the owner's data terminal and publishes
  each signal once (Redis stream `signals:published` + `published_signals` table). Off publishes nothing, Watch
  publishes; it has no trading modes, places no orders and never touches per-account data.
- FR-27 Executors (`ROLE=executor`, one process and one MT5 terminal per account): read the feed with their own cursor
  (no replays; signals older than `FEED_MAX_AGE_S` skipped), trade each signal in the account's own mode (Approve asks
  Yes/No, Auto sends), sized by the account's equity at the client's risk % capped by the owner's risk config. Only
  `active` accounts run; non-demo accounts need both `ALLOW_LIVE` on the node and `allow_live` on the account.
- FR-28 Access control (built 2026-10-30): users (admin, client) with invite-only sign-up (one-time link, 7 days),
  activate, suspend and `access_until`; every request re-reads the user, so a suspension or an ended access applies
  at once. Every login needs a password **and** a TOTP code from an authenticator app (Google Authenticator), with 10
  one-time recovery codes; the admin can reset a user's 2FA, the owner's via `python -m api.auth reset-2fa`. 5 wrong
  passwords or codes lock a login name for 15 minutes. A client's token reaches only its own accounts (others answer
  404); strategy/risk settings, backtests, the AI scanner, switches, audit and errors are admin-only. The `.env` owner
  login is the bootstrap admin.
- FR-29 Client experience (built 2026-10-30): client dashboard (connect an Exness MT5 account, mode, risk % capped by
  the owner's, approvals, trades, reports, Telegram link) and Telegram per user (one bot, many chats, linked with a
  one-time code; the chat gets its own accounts' events and Yes/No approvals and may switch their modes). MT5
  passwords are sealed to the trading node's public key (`NODE_PUBLIC_KEY`, PyNaCl sealed box) when entered: the
  database holds only the sealed copy, which only the node can open; never in logs or API responses.
- FR-30 Trading node: a node agent starts, stops and restarts one MT5 terminal + executor per active account and stops
  suspended or expired ones (Off first; positions keep broker SL/TP). Executors already check their own access every
  minute and stop themselves (built 2026-10-30). Decided 2026-10-30: the node is Linux; each account gets its own Wine
  prefix, terminal (under Xvfb), rpyc bridge port and executor (`MT5_BRIDGE=mt5linux`), as on the Mac.
- FR-31 Deployment (decided 2026-10-30, replaces AWS + Windows): one Linux server (Contabo) runs the services
  (Postgres, Redis, API, dashboard, Telegram, Caddy TLS) and the trading node; a second node is added when the
  number of clients needs it. Backups and heartbeat monitoring.

**Analysis, suggestions and the calendar (owner decisions 2026-10-28)**

- FR-32 Market analysis on demand: bus command `ANALYZE {symbol}` (the bot is the only MT5 user) returns trend per
  timeframe (H4/H1/M15: EMA, slope, swings, break of structure), ATR, key levels (previous day high/low/close and
  volume profile, today's range, Asian range) with distances in ATR, open sessions, spread vs cap, news in the next
  24 h, and every strategy's verdict on the last closed candle with its plan and, where the rules trigger now, the
  exact entry/SL/TP; plus the M15 chart. Telegram `/analyze SYMBOL` and the assistant's `analyze_market` show it
  with the chart; a triggering rule setup gets a Take-it button. `EXECUTE_SETUP {symbol, strategy}` re-checks the
  strategy and trades only if it still signals: the owner's tap is the approval, so Approve and Auto send it after
  the full risk check; Off and Watch refuse.
- FR-33 (trading retired by FR-44) AI chart reading: the assistant sees the chart image with the numbers and may propose an UNTESTED trade idea
  (market entry, its own SL/TP). Checked in the assistant and again in the bot: SL/TP on the correct sides, stop
  0.5-4 x ATR(H1), reward:risk >= 1.2, a fresh analysis (10 min). Confirm sends `AI_TRADE`: strategy `ai_chart`,
  magic 260198, risk-sized, time exit after 8 h and before the rollover, Approve/Auto only. AI ideas trade by
  themselves only through the AI scanner (FR-36); they are tracked as their own strategy.
- FR-34 Economic calendar for the owner: the bot publishes the next 48 h of high/medium events for its instruments
  and watchlist in its state (also with the news guard off); Telegram `/news [hours]`, a warning ~30 min before each
  high-impact event touching an enabled instrument (once per event), the assistant's `get_calendar`, API
  `GET /calendar` and a dashboard "Upcoming events" panel.
- FR-35 Proactive Telegram: a morning briefing at `BRIEFING_UTC` (sessions, today's high-impact news, each watchlist
  instrument's bias, nearest levels, enabled plans and setups, the two favourites' charts; weekends: open markets
  only); "setup forming" alerts when price is within 0.3 ATR of an enabled strategy's trigger inside its entry hours
  (once per level per day); an alert when the bot is up but MT5 has been disconnected for 2 minutes.

**More trades on the demo (owner decision 2026-10-28: "the perfect trade may never come")**

- FR-36 (retired by FR-44) AI scanner: the owner switches it on with Telegram `/ai on` (`AI_AUTO`; off at every boot, audited; a demo
  or a live account since 2026-10-31, owner decision: the bot reaches a live account only with `ALLOW_LIVE=true`).
  Since 2026-10-31 (owner decision) client accounts have it too: the client switches it for their own account
  (`/ai on|off` in their chat, the dashboard's AI scanner tab; `POST /ai-scanner?account=n`), off at every start of
  their bot. One scan serves every account whose scanner is on: each pair is analysed and asked once (through the
  owner's bot, or the central signal engine while it is stopped), then each account acts on its own state (mode,
  positions, trades today, slots) with the discipline below. A client's Yes/No is a normal approval request from
  its own bot (`AI_TRADE ask=true`: dashboard and the client's Telegram; Yes trades it in Approve or Auto), its
  trades and paper trades are its own, and its last scan is on its own bus. Every `AI_SCAN_MINUTES` (default 60,
  2 min after the hour) the Telegram service analyses
  each watchlist instrument whose market is open in London/New York hours (crypto 07:00-21:00 UTC) and asks the
  model (chart image + numbers) for its single best trade, graded strong/moderate/weak; the idea is checked like
  FR-33 (one retry with the failed check). Auto: `AI_TRADE auto=true`, which the bot accepts only with the scanner
  on and mode Auto, then trades with the normal risk check, sizing, SL/TP and the
  8 h time exit. Approve: the idea comes with Yes/No (expires after 15 min); Yes sends `AI_TRADE` as the owner.
  Skipped without a model call: a bot position open on it, a trade on it today, all open-trade slots used, a
  high-impact event on its currencies within 2 h ahead (or just released), spread above its cap, an idea on it
  waiting for Yes/No, or a tested strategy signalling on it now. Discipline (after 28 Oct 2026, when one scan opened
  three correlated trades): all ideas are collected first and at most one is acted on per scan, the best by grade;
  in Auto only strong/moderate ideas on the pairs where the AI replay found its rule-passing ideas profitable
  (`AUTO_SYMBOLS`: XAUUSD, BTCUSD, USDJPY) trade by themselves (weak ones ask Yes/No; other pairs are paper-tracked)
  and never beyond 2 open AI trades (also refused by the bot); an idea against the H1 trend or the H4 trend, or betting a currency direction an open
  bot trade already holds, is not traded. Every idea not acted on becomes a paper trade (`AI_PAPER`, strategy
  `ai_chart`, kind paper) so the AI's ideas are measured without risk. `/ai` and the dashboard show the last scan
  per instrument (stored on the bus).
- FR-37 Strategy profiles: named sets of strategy/instrument settings in `config/profiles/<name>.yaml`, written by
  `research/profiles.py` from the lab results and applied with `scripts/set_profile.py NAME` (a new config version
  per strategy with the evidence in the comment; strategies not named get no instruments; all checked before any is
  saved). `patient`: the lab's choice per instrument (about 2-3 trades a week). `active`: per strategy and
  instrument, the most active grid setting that lost nothing over the whole history and nothing in the holdout year
  with at least 0.5 trades a week (about 3.6 trades a weekday with one trade per instrument per day, roughly
  break-even; an in-sample choice, not an independent test).
- FR-38 Result improvements, decided by evidence: (a) `research/refine.py` backtests the profiles' settings with
  trade management (FR-13) and a bigger-trend filter (`htf_trend: none | h1 | h4`: trade only in the direction of
  the last closed H1/H4 bar against its EMA(50), no look-ahead) and adopts a variant only by a rule fixed before the
  run (sum R and PF up, >= 60% of settings better, every calendar year better, max drawdown at most 20% worse), then
  rewrites the profiles (previous kept as `*_v1.yaml`); report `docs/refine-report.md`. (b) `research/ai_replay.py`
  replays the AI scanner (same model, prompt, chart, checks) on past moments with the dates hidden from the model,
  trades each idea with the live exits and compares it with its mirror trade; capped spend; report
  `docs/ai-replay-report.md`. (c) Currency exposure cap `max_same_currency_direction` in the risk config (owner's
  value, null = off): no new entry while that many open bot trades hold the same currency in the same direction.
- FR-39 Instruments for clients (owner decisions 2026-10-31). More crypto: ETHUSD, LTCUSD and XRPUSD join the watchlist
  (crypto trades every day; the forex weekend rule skips it; superseded by FR-42: no crypto is traded). Untested,
  they are AI Yes/No only: not in `AUTO_SYMBOLS`, no rule strategy until an AI replay or a lab run proves them;
  every order on a pair still needs its spread cap. The administrator keeps one versioned list of the pairs client accounts may trade
  (`client_instruments`, Administration → Instruments, `GET/PUT /admin/instruments`; nothing is offered until it is
  saved). Every trade on a client account, a published rule signal, an AI idea or a Yes on an approval, must be on
  it; the client picks their AI pairs within it (`accounts.ai_symbols`, null = every offered pair; Settings →
  Trading, `PATCH /accounts/{id}`). Client executors re-read the list, their AI pairs, a new risk version and their
  risk % every minute (no restart); the AI scan skips a client's other pairs before any model call. The
  administrator's own account is not limited. The one-trade-a-day count covers every pair traded today.
- FR-40 Administrator and client areas (owner decision 2026-10-31, "Administrator", never "owner", in what users read;
  pages regrouped by FR-51). Administrator: Overview of every account with what needs attention; Trading pages per
  account (the only place with the account picker; a banner while viewing a client's account); Strategies; Risk;
  People; System; My account. Client: Live (approvals first, Positions, Market watch from their bot's own state,
  Calendar), Signals, Journal, Analytics, and My account (Trading: risk %; MT5 account; Telegram with QR; Security).
  The administrator's login shows as "Administrator" in chats and lists.
- FR-41 Trade frequency and AI entry plans (the AI parts retired by FR-44) (owner decisions 2026-11-01: "the bot should trade more often, several
  trades on one pair or on different pairs, with less AI usage"). (a) The fixed limits become the administrator's
  settings in the risk config, edited on Administration → Instruments ("How often the bot trades"; one risk config
  version per save; defaults = the rules before that day): trades per pair per day of the rule strategies and manual
  trades (`max_trades_per_symbol_per_day`) and, counted apart, of the AI (`ai.max_trades_per_symbol_per_day`), so an
  AI trade never uses up a strategy's turn on the pair; open trades per pair and in total (the existing limits);
  the AI's ideas acted on per scan (`ai.max_per_scan`), AI trades open or waiting at once (`ai.max_open`), the pairs
  (`ai.auto_symbols`, a "By itself" tick per pair) and grades (`ai.auto_grades`) it trades by itself in Auto, and its
  scan hours (`ai.sessions`; `ai.crypto_start_utc`-`ai.crypto_end_utc`, unused since FR-42). Shared with the
  backtester. Each bot publishes them in its state (`ai_limits`); the scanner reads them per account. The scanner looks at a pair with a
  bot position open as long as the per-pair open limit allows another; the currency exposure guard of the scanner
  counts only other pairs. (b) Entry plans: the AI's idea may be an entry at a level instead of at the market
  (`entry` limit = a pull-back, stop = a break; `entry_price` at most 2 x ATR(H1) away; `valid_hours` 1-4). The bot
  holds it in memory (`AI_ENTRY`, dropped at a restart, by `/ai off` or a mode other than Auto) and checks the price
  every loop; when it is reached the idea trades like the scanner's own market ideas (Auto, scanner on, re-checked at
  the price of that moment, the full risk check and sizing; a price that jumped past the level by more than
  `max_entry_drift_r` of the stop is a miss). A waiting plan holds one AI slot, and no AI call is made on a pair
  while a plan waits on it, so one call can trade later without another. A plan never asks Yes/No: where a market
  idea would ask (Approve, a grade not traded by itself) or be paper-tracked, the plan becomes a paper plan (a paper
  trade when its price comes). `/ai`, the Live page and the assistant show the limits and the waiting plans; the AI
  replay simulates plans on M1 bars.
- FR-42 No crypto trading (owner decision 2026-11-01, after the ETHUSD/LTCUSD/XRPUSD lab found nothing that holds
  up, `docs/research-report-crypto.md`). Crypto pairs (`bot/instruments.py` `is_crypto`: BTC, ETH, LTC, XRP, ...)
  are not an option anywhere: left out of the watchlist (also when `WATCHLIST` lists them), of every strategy's
  pairs and their overrides at load, of the client instruments, the AI
  pairs and `ai.auto_symbols`, of the config editor (a save naming one is refused, 422), `set_symbols`, profiles,
  the assistant's instruments and the dashboard's pair lists. Every order path refuses one on every account
  (published signals, approvals, AI ideas, entry plans and paper ideas, confirmed setups, `/trade`, and
  `Engine.execute` last). Spread caps already saved for them stay in the risk config (the owner's values); the
  backtester and the lab still run on crypto data. One exception since FR-52 (owner decision 2026-11-07): a
  scalping strategy may trade BTCUSD on the owner's account once the owner switches it on.
- FR-43 Scalping on Gold (owner decision 2026-11-02: "small wins incrementally"). A rule strategy `scalp_reversion`
  (M5, `bot/strategies/scalp_reversion.py`, magic 260106): it fades a Bollinger-band extreme (on the close beyond the
  band, or on the next close back inside it), with an optional EMA / H1-H4 trend filter. The stop is beyond the
  extreme plus a buffer, the target is a small R multiple or the middle band, and the time exit comes after
  `exit.max_hold_minutes` (90) and before the rollover. No entry while the spread is more than
  `max_spread_stop_frac` of the stop. Its trades have their own count per pair per day
  (`scalp_trades_per_symbol_per_day`, the owner's value on Administration -> Instruments), apart from the other rule
  strategies' and the AI's (`bot.risk.trade_group`). It ships off (`symbols: []`) and is never in a generated
  profile. The administrator switches it on or off on Strategies -> Scalping on Gold. That button confirms first, then
  saves a new version with XAUUSD (the lab's settings from the repo YAML) or none, audits it and reloads the bot. It
  never changes the mode or the switches: it trades only in Approve / Auto, through the normal risk check, sizing and
  SL/TP. Before any live use it is tested in the lab
  (`research/run_research.py --symbols XAUUSD --strategies scalp_reversion --tag scalp --trades-per-day 6`). That run
  writes `docs/research-report-scalp.md` and `config/lab/scalp.json`, which the card shows. The Live page shows a
  read-only "Scalping ON" badge and the pair's scalp count; Analytics groups results by strategy. Since FR-52 the
  switch is per pair and engine (`bot/scalping.py`), also from Telegram (`/scalp`).
- FR-44 AI trading retired (owner decision 2026-11-03, after the first demo trading day lost $39, $23 of it on two AI
  gold trades: "retire ai option for trading, so that we have the bot trading with the strategies available"). No AI
  idea trades on any account, by itself, after a Yes or after a Confirm, and the hourly AI scanner does not run (no AI
  credits). The trading parts of FR-33, FR-36 and FR-41 are retired; the rule strategies trade as before.
  - One switch in the code: `bot/analysis.py` `AI_TRADING = False`, read through `ai_trading()`. Switching it back on
    is a code change, never a setting; the code and its tests stay dormant.
  - The engine refuses `AI_AUTO` on, every `AI_TRADE` (Confirm, the scanner by itself, Yes/No) and a trading
    `AI_ENTRY`. It drops waiting trading plans, rejects a pending AI approval and refuses `ai_chart` in `execute` (the
    last stop). A restart no longer offers "AI scanner on". `/ai off` still works.
  - An AI trade still open keeps its SL, TP and time exit (the reconciler knows `AI_MAGIC`).
  - `/ai` (owner and clients) says it is retired. The assistant has no `propose_ai_trade` and says the bot trades its
    rule strategies only. `POST /ai-scanner` with enabled=true answers 410.
  - The dashboard hides the AI switch, tab, badges, By-itself ticks, AI limits and AI pairs, and shows "AI trading
    retired". Past AI trades stay in the Journal and Analytics.
  - /analyze, chart reading and rule setups (FR-32) stay.
- FR-45 Lab verdict per strategy and pair (owner decision 2026-11-05: keep all 11 live strategy-pairs trading on
  the demo and measure them, seeing which ones the lab rejected). Every lab run writes its verdicts to
  `config/lab/<tag>.json`: `main.json` for the main lab (`research/run_research.py`), or `research/lab_verdicts.py` from
  an existing `lab_summary.csv`. Each entry holds the verdict (holds up / FAILED out of sample / FAILED the holdout,
  `bot.strategy_admin.lab_verdict`), the walk-forward and holdout R stats, trades per week and the lab's own parameters.
  `GET /lab` (admin) merges the files, and the Strategies page monitor shows the verdict beside each live strategy and
  pair ("not tested" when the lab has none). The verdict is for the lab's own best settings for the pair; the live
  settings may differ (the profile).
- FR-46 Execution fidelity: live trades the way the lab tested them (2026-11-05; every control defaults to the
  behaviour before it, the owner switches the rest on in the risk config).
  (a) Entry drift: Approve, Auto and owner-confirmed trades all refuse a signal whose price moved more than
  `max_entry_drift_r` of the stop distance (or `max_entry_drift_points`) since the signal, and re-anchor the entry to
  the price of now with the signal's SL/TP before sizing (`Engine._at_market`); an order retry after a requote never
  fills further away than that (`OrderManager.open(max_drift=)`).
  (b) `trades_per_day_scope`: "pair" (one count per pair shared by the rule strategies, the first to fire takes the
  day) or "strategy_pair" (each rule strategy its own count per pair, what every single-engine backtest assumed);
  the block reason names the strategy that used the turn. Scalping and the AI keep their own counts either way.
  (c) A spread above the cap for `spread_breach_seconds` pauses that pair's entries (audit `spread_pause`, alert,
  state `spread_paused`) until the spread is back under the cap; the account falls back to Off only when every
  traded pair is paused.
  (d) `symbols.<PAIR>.deviation_points`: the market order's max deviation per pair; null = half the spread cap,
  at least 10 points (the former fixed 10 points was $0.01 on gold).
  (e) `rollover_utc: auto` = the broker's server midnight from the terminal's time offset (daylight saving
  included), re-read each trading day; the zone/scalp time exits follow it. `trading_day: broker` runs the daily
  loss limit and the trades-per-day counts from rollover to rollover instead of the UTC day.
  (f) Execution telemetry per trade: spread read before the send, send-to-fill `latency_ms`, order `attempts`,
  `exit_slippage_points` (fill vs the SL/TP level or the close price asked), `mfe_r` / `mae_r` from the M1 bars of
  the trade (how far it went for and against the entry). Analytics shows them (avg exit slippage, send-to-fill,
  losers' best point, winners' worst point); `scripts/export_execution.py` writes `research/data/live_execution.csv`
  for the lab's slippage model.
  (g) A candle that closed while the bot was down or reconnecting is still evaluated when its close is at most
  `CANDLE_CATCH_UP_S` (120 s) ago; older ones are counted as missed (state `missed_candles`), never traded.
- FR-47 Honest lab evidence (2026-11-05, `research/evidence.py`; the lab's numbers were optimistic: the deployed
  settings were the in-sample best, every "holds up" pair had a per-trade t-stat below 1, and the holdout had been
  looked at five or more times while the counter skipped cached re-runs).
  (a) Deployed parameters are the **stability pick**: the setting positive in at least half the walk-forward test
  windows it traded in (two or more, at least 25 test trades), ranked by the median window average R, whose grid
  neighbours (one parameter away) are mostly positive too (a plateau). The in-sample best is reported beside it
  with its holdout; when nothing qualifies the in-sample best is deployed and the report says so.
  (b) Per strategy and pair the report, `lab_summary.csv` and `config/lab/*.json` carry the evidence: the t-stat
  and the bootstrap 5-95% interval of the walk-forward average R, the summed R with the spread 1.5x wider, how often
  the best of the grid's settings with NO edge would reach the deployed setting's out-of-sample sum (best-of-N p),
  the result with the historical news blackout, and the walk-forward trades by regime at entry (trend / range from
  the EMA(50) slope in ATR units; calm / mid / busy from ATR against its 60-day median).
  (c) The verdict (`bot.strategy_admin.lab_verdict`) grades a positive result: "too few trades" (under 25),
  "not better than chance" (t below 1), "weak evidence" (t below 1.64, best-of-N p above 0.10, or a loss under the
  spread stress), else "holds up"; the FAILED states are unchanged. The Strategies page shows the state and the
  t-stat.
  (d) `research/holdout_looks.json` counts every analysis of a holdout window (cached `--from-results` re-runs
  included; only `--quick` and `--grid-only` do not), keyed by the holdout month so a data end moved by days is the
  same window; older date-keyed entries are counted in.
  (e) `research/news_history.py` writes `research/data/news/history.csv`: NFP (first Friday, 08:30 New York) and
  the FOMC, ECB and BoE decisions 2023-2026 from the banks' schedules, in the `config/news.csv` format. It is
  approximate and a lower bound of the live calendar (no CPI, PMIs, GDP); the lab shows results with and without.
  (f) The chosen engines' walk-forward trades are merged under the live rules (`trades_per_day_scope`, open-trade
  caps, currency cap) and with the news blackout, so the portfolio figure is not a sum of independent engines.
  (g) Slippage: `research/data/live_execution.csv` (FR-46) replaces the lab's per-symbol assumption with the broker's
  measured median entry slippage, and sets a take-profit slippage (`CostModel.tp_slippage_points`, 0 by default)
  from the measured exit fills, once a symbol has 20 closed live trades.
  (h) `research/profiles.py`'s active profile also requires a positive summed R in at least half the walk-forward
  test windows, so a setting carried by one good quarter is not picked. `tests/test_lookahead.py` checks every
  engine's decision at many bars on random data against the whole-series features and `evaluate_at`.
- FR-48 Exits and a trend family, lab first (2026-11-05). Every option is off until a config sets it; the same code
  runs live, in paper trades and in backtests (FR-13).
  (a) `management.partial_tp_r` / `partial_fraction`: once the trade is that many R in profit, that share of the
  position is closed (live: `OrderManager.close(volume=)`, needs two minimum lots; the journal keeps one blended
  exit price, `bot.fills.blended_exit`). (b) `management.stale_after_bars` / `stale_min_r`: a trade still under
  `stale_min_r` R that many strategy bars after entry is closed (reason `stale`). (c) `exit.tp: structure` (zones:
  the nearest opposite zone or confirmed swing) and `tp: prev_day` (breakout: the previous day's extreme), each
  only when at least `min_target_r` R away, else the rr target. (d) `vol_band` on the zone and breakout engines:
  trade only while the ATR's percentile rank over `lookback_bars` lies inside the band (`bot.indicators.atr_percentile`).
  (e) `trend_pullback` (H1, magic 260107): with EMA(50) above EMA(200) and the close above EMA(50), buy the candle
  closing back above EMA(20) after a pullback touched it; SL under the pullback, TP at rr, three-day time exit,
  swaps paid. Off (`symbols: []`) until the lab passes a symbol (`--strategies trend_pullback --tag trend`).
  (f) `research/exits.py`: the exit study. The profiles' settings x VARIANTS (partial 1R / 1.5R, stale 8 / 16 bars,
  structure target, volatility band p10-p90) on the lab's data, adopted only by `research.refine.decide`'s rule
  fixed before the run; `docs/exit-report.md`, `--write` rewrites the profiles (owner-run). Limit entries at the
  zone edge (pending orders) were left out: a new order type touching the reconciler and the executors.
- FR-49 Portfolio brakes (2026-11-05, all off by default; Administration -> Instruments -> Brakes or the risk
  config). `max_weekly_loss_pct` (the bot's own trades since Monday's trading day; hit -> Off, like the daily
  limit); `max_open_risk_pct` (the open positions' risk to their current stops plus the new trade's, % of equity);
  `strategy_pause.max_consecutive_losses` and `.max_daily_loss_r` (the strategy-pair switches itself off, audited
  `strategy_paused_*`, alerted; the administrator switches it back on on the Strategies page); `drift_auto_pause` (once a
  trading day, a live pair whose average R is at least two standard errors below its backtest's over 20+ trades is
  switched off, `bot.analytics.scorecards.significance`); the currency cap is now set on the same card. The adaptive
  risk's `high_vol_atr_ratio` is applied: the strategy's ATR over the median ATR of its history bars
  (`bot.indicators.vol_ratio`), the same live and in backtests.
- FR-50 Uptime (2026-11-05): the Live page's "Fidelity" line shows missed candles, MT5 disconnects today, pairs
  paused for spread and the rollover the time exits follow (`disconnects_today` in the state). Auto-start stays
  `ops/launchd/install.sh` (owner-run, README).

- FR-52 Scalping on BTCUSD as an owner-switched option (owner request 2026-11-07: "scalping strategies on crypto,
  specifically BTCUSD, as an option I can turn on via the web or Telegram"; owner choices: one exception only,
  test the ported gold scalper and a US-open breakout, allowed any hour and at weekends). This is an explicit
  exception to FR-42: `bot/instruments.py` `crypto_allowed(symbol, strategy)` is true only for a scalping strategy
  (`SCALP_STRATEGIES`: `scalp_reversion`, `scalp_breakout`) on BTCUSD, and `crypto_refused` is the one check the
  strategy-aware paths consult (configs at load, the config editor and `set_symbols` per strategy, published
  signals, approvals and `Engine.execute`). Every path without a strategy still refuses crypto: the watchlist,
  client instruments (so client executors never trade it: BTCUSD is never on the administrator's list), manual
  trades, confirmed setups, the assistant, profiles. (a) Engines: `scalp_reversion` ported to BTCUSD (all hours by
  default, the lab's chosen settings as the pair's overrides), and a second scalp engine `scalp_breakout`
  (`bot/strategies/scalp_breakout.py`, magic 260108, M5): the first close beyond the 13:30-14:00 UTC US-open
  range, entries until 17:00, stop at the other side of the range, 1.5R target, exit at 20:00 UTC or 180 minutes
  after the entry; it skips a range narrower than `min_range_atr` and an entry whose spread exceeds
  `max_spread_stop_frac` of the stop (the three fields are optional on `SessionBreakoutParams`, off for
  `session_breakout`). Both count with the scalping trades (`scalp_trades_per_symbol_per_day`, per pair: the two
  BTC engines share BTCUSD's count). (b) The switch per option (`bot/scalping.py` OPTIONS: Gold band fade, BTCUSD
  band fade, BTCUSD US-open breakout): `GET /scalping` lists them with their settings, today's count and lab
  verdict; `POST /scalping {strategy, symbol, enabled}` adds or removes that one pair as a new config version
  (refused without a spread cap for the pair, 409; a pair that is no option, 422), audited (`scalping`), then the
  bot reloads. Strategies shows one card per option with a confirm step; the BTC cards carry the crypto note (24/7,
  weekends, nightly swap on longs, ~$20 spread). Telegram: `/scalp` (status), `/scalp gold|btc fade|btc breakout
  on|off` answers with Confirm/Cancel buttons; Confirm saves through the same function and reloads the bot (the
  Telegram service mounts `config/` for the YAML and lab files). Never the mode or the switches; trades only in
  Approve / Auto on the owner's account. (c) Lab: `research/run_research.py --symbols BTCUSD --strategies
  scalp_reversion,scalp_breakout --tag scalp_btc` (the scalp grid gained the US hours and all-day sessions; a
  breakout grid of 72); the verdicts in `config/lab/scalp_btc.json` are shown on the cards and in `/scalp` before
  the owner switches anything on. (d) `bot/risk.py`: the crypto rollover guard takes the rollover in force from the
  engine (a config `rollover_utc: auto` no longer reaches `parse_hhmm`).
- FR-51 Dashboard organisation and user workflows (owner request 2026-11-05: "more organised", the FR-46 to FR-50
  changes surfaced, "proper workflows and user management"; owner choices: pages grouped by job, the retired AI
  controls removed from the dashboard, strategy parameters read-only with a link into the config editor).
  (a) Navigation (`dashboard/nav.py`): Overview · Trading (Live, Signals, Journal, Analytics) · Strategies
  (Strategies, Lab & drift) · Risk (Risk & limits, Instruments) · People (Users, Accounts) · System (Audit log,
  Config editor) · Account (My account); clients Trading and My account. Shared helpers in `dashboard/common.py`
  (one feedback pattern, account badges, page jumps by key), cached reads in `dashboard/reads.py`.
  (b) Risk & limits: every risk setting in tabs (Limits, Trade frequency, Brakes, Execution, News & weekend) on one
  copy of the active config, a field-by-field review (`tables.risk_diff`), validation, then one save as one new
  version; before, five places on four pages each saved their own version. Instruments keeps the per-pair settings
  (spread cap, deviation, offered to clients).
  (c) The FR-46 to FR-49 state is shown: Overview "Needs attention" (`tables.attention_items`), Live's fidelity strip
  and the weekly-loss and open-risk bars (the engine publishes `weekly_loss_used` / `open_risk_used`), paused pairs
  on Market watch, the daily-count scope, the six verdict tones and t-stats on Strategies, the lab evidence, drift
  with its significance and Backtest vs live on Lab & drift, every strategy's exits in plain words, the exit-reason
  breakdown and the excursions on Analytics.
  (d) Users: an invite form (an administrator invite is confirmed), a person's panel with their accounts and tabs
  Access (name; ending access today is confirmed), Login & security (new invite link, reset 2FA, clear a login
  lock, unlink Telegram), Role (client or administrator, confirmed), Activity, Suspend / withdraw. API:
  `PATCH /admin/users/{id}` takes `role` (never on yourself), suspending yourself is refused, `activate` restores a
  never-accepted invitee with a fresh link (the old dead end) and optionally re-activates their accounts,
  `DELETE /admin/users/{id}` withdraws an invite nobody accepted (no account), `/unlock`, `/telegram-unlink`,
  `GET /admin/users/{id}/activity`; `GET /audit` takes several actions and an actor; `GET /auth/invite/{code}`
  names the login an invite sets up, and an invite whose access already ended is refused before it is used.
  (e) Invite and Telegram codes have their own columns (migration 0007): one no longer cancels the other.
  Accounts: rename, replace a client's MT5 password, open its user; activation tells the client on Telegram.
  Audit log: every audit row by group (logins & security, users, accounts, config, mode, brakes & pauses,
  commands), account and person. My account for administrators too (Telegram, Security).
  (f) Logging out, or a refused session, clears the whole browser-tab session, so the next person in the tab sees
  none of the previous one's codes or links. No page sends anything on a rerun (a test reruns every page).
- FR-53 is not used (it was the sweep + fair-value-gap engine, which failed the lab on every pair and was removed
  on the owner's request, 2026-11-08).
- FR-54 Safety and correctness across the engine, Telegram and the dashboard (owner request 2026-11-11: "improve
  the algorithm and workflows throughout"; owner choices: fix engine gaps only, with no new strategy and no claim of
  a better edge, since the lab of 2026-11-05 rates no strategy-pair "holds up"; a Confirm step for what adds risk or
  closes trades and none for what reduces risk; four phases, FR-54 to FR-57).
  (a) The confirm rule, in one place (`bot/commands.py` `needs_confirm`, `confirm_question`, the button labels and
  outcome texts every surface uses): switching to Auto, a manual trade, taking a setup, Close all and
  Stop-and-close ask first; Off, Watch, plain Stop and Approve (where each trade still waits for its Yes) are
  carried out at once. A parked action lives on the bus (`Bus.put_confirm` / `take_confirm`, like the approvals):
  it expires (5 minutes; 2 for an order at the price of now), works once, and only for the person who asked.
  (b) Engine. One entry decision (`Engine._entry`) for a strategy signal, the Yes on a request, a confirmed setup and
  a manual trade: the pair's switch (a Yes on a pair a brake switched off meanwhile is refused), the account's
  instruments (Take and `/trade` on a client account too), spread pause, price drift, then the risk check, sized with
  the volatility ratio on every path so a Yes sends the size its request showed. An order refused for the account
  (wrong MT5 login, a live account that is not allowed: `LOCAL_ACCOUNT_REFUSED`) falls back to Off; a link failure
  before the send is a recorded "not sent" and never a signal left as new; a fault in an order command is
  recorded and falls back to Off, a database or Redis fault inside a command uses the infra grace. "order failed:
  <why>" replaces "see errors" (clients cannot open that page). A close the bot decides by itself waits for a closed
  market (`can_close_now`) and backs off after a failure (1, 2, 5, 15, 30, then 60 s; one error row and one alert
  per episode; partial closes and stop moves too); Stop-and-close and Close all are always sent. Open trades stay
  managed in Off (time exits, stop moves): deliberate, and the Stop answer says so. Latent bugs: the weekly loss
  window with `trading_day: broker` now starts with Monday's trading day (`risk.week_start`), and the drift
  auto-pause also runs on the first day after a start (an audit row keeps it to once a day).
  (c) Telegram (`bot/telegram_auth.py`, `bot/telegram_lanes.py`). Who controls the bot: the private chat's owner as
  before; `TELEGRAM_ADMIN_IDS` when set; in a group without it, the group's Telegram admins, while other members
  may read the status and reduce risk (`/off`, `/watch`, `/stop`); `/whoami`. Only new messages are handled (an
  edited message re-ran its command), other groups get no answer, and a command written while the service was
  down is not carried out (except `/stop` and `/off`). Buttons: the tap is answered first, the result is written
  under the message or sent when it cannot be edited, a resolved trade idea loses its Yes/No wherever it was
  answered and its follow-up names the trade; the scalp switch, the Take button and a client's account picker are
  parked actions (the old never-expiring ones are refused). One lane per chat keeps a chat's commands in order
  while the assistant (90 s limit), reports, briefings and analyses run on the side, so `/stop` never waits; no
  fast lane for `/stop`, which could overtake a Confirm for Auto. A handler fault is answered, not silent. The
  administrator's chat reads account 1 only (`repo.for_account`: reports, summaries, drift, the assistant); the
  daily summary counts trades by close time, each in exactly one summary. The assistant cannot switch scalping and
  a failed or stopped answer leaves no proposal behind. An alert that could not be sent is tried again (the cursor
  waits); a Redis outage is reported as that; a mistyped `BRIEFING_UTC` is said once.
  (d) Dashboard and API. Live: Off, Watch and Approve apply at once, Auto asks (and says so on a live account);
  Stop is instant, Stop-and-close and Close all ask, and Close all says the mode stays. Strategy switches are one
  form with an Apply button. A save shows what the bot did with it (reloaded, offline, or fell back to Off) and is
  no longer reported as failed when only the reload failed; the config editor saves only the text it validated;
  Instruments is one save and warns before a spread cap is removed. A stopped bot's last state is marked as old
  and its controls are disabled; an API outage no longer logs everyone out; a pending account says it waits for the
  administrator.
- FR-55 One command and feedback path (phase 2 of the owner's request of 2026-11-11).
  (a) One sender (`bot/commands.py` `send`, `late`, `Outcome`, `text`, `timeout_for`) for the API, Telegram
  (administrator and client chats) and the assistant: the same check that the bot runs, the same wait per command
  (10 s; 20 s for a Yes; 30 s for what sends or closes orders), the same words for done, refused, offline ("Not
  sent: the bot is offline (last seen 5 min ago). Nothing was changed."), Redis unreachable, timeout, late answer
  and no answer. A timeout promises a late answer only where one is scheduled; late answers reach the chat that
  asked (client chats and assistant-confirmed actions too). A command that never reached the bot, or got no
  answer, is audited on its account's trail (`tg:<command>`, `api:<command>`).
  (b) API: 504 carries the `command_id` and `GET /commands/{id}` (account-scoped) gives the answer when it comes;
  the confirm rule is enforced for every client of the API (428 with the question unless `confirmed`).
  (c) A setup is taken by its id. ANALYZE keeps each tradable setup it shows (side, entry, SL, TP, candle, config
  version) on the bus under its signal id (`Bus.put_setup`, expiry `approval_timeout_seconds`); `EXECUTE_SETUP
  {setup_id}` claims it once and trades the shown levels only while it still stands: the same bot session, the
  same config version, the same newest candle, the rules still signalling the same side, and no other setup of
  that candle taken (`data.code`: sent, blocked, failed, mode, gone, config_changed, stale_candle, no_signal,
  taken). It used to name a symbol and a strategy and re-run the rules at tap time, so a late tap could trade a
  different or the opposite setup and two taps could send two orders; that form is refused. Off or Watch refuse
  without using the setup up. The signal engine and crypto pairs give no id; Telegram offers Take, and the
  assistant `take_setup`, only for a setup with an id from the administrator's own bot.
  (d) The bot publishes why it is Off: `off_reason` (reason, when, by whom or what, `forced`, and after a start
  what was in force before it), `managing_in_off` (open trades it still manages and the next time exit),
  `close_retrying`, `published_at`. `/status` in Telegram and the assistant's `get_status` show them, and say
  first when the bot is not running and how old its numbers are.
  (e) Configs reach every bot: each bot looks for newer active versions once a minute (`Engine.refresh_configs`,
  `Repo.active_versions`) and reloads, re-checking its mode's preconditions; `RELOAD_CONFIG` stays the instant
  path. A save used to reach the administrator's bot only; the signal engine never reloaded.
  (f) Telegram wording and conversation: one command list is the "/" menu (set at start for the administrator's
  chat and for client chats) and `/help`; `/ai` is no longer offered (it still answers); nothing a client reads
  says "owner". A typed "stop" or "off" is carried out without the assistant; "yes" or "no" answers the proposal
  the chat is waiting on, in code; a new message takes the buttons off a proposal left unanswered; the next turn
  knows what was proposed and what became of it; a chat-confirmed action is audited as source `telegram-chat`.
  Clients get the Resume button their restart message promises (Resume Auto asks to Confirm).
  (g) Dashboard: one status read and one config writer; a config saved from a page that is out of date answers
  "the config changed since you opened it".
- FR-56 Missing workflows, and live management that matches the lab (phase 3 of the owner's request of
  2026-11-11).
  (a) Live management matches the lab. One `bot.fills.TradeManager` runs the stale check (once), break-even and
  trailing after each closed M1 bar in the backtester, the paper tracker and the live bot; the ATR behind a
  trailing stop is the strategy's own timeframe and `atr_period` as known at that bar (`bot.indicators.AtrAsOf`).
  The live bot used to check on every tick, 0.5 s apart, with ATR(14) on 50 bars: stops moved earlier than
  anything the lab had tested. It now sends one modify per move, and only when the stop the broker holds really
  differs after rounding; `management.min_step_r` (null by default) can hold back small moves; a stop tightened by
  hand is where it continues from. A live stop-out after break-even or trailing is recorded as `be` or `trail`
  (`fills.stop_label`), as in paper trades and backtests; a stop widened by hand stays `sl`. A paper trade is
  rebuilt from its open after a restart (it replayed the M1 bars with the stop it had already reached, which
  could close it early) and its stale check is made once. The backtester's day for the daily count follows
  `bot.risk.day_start`. Partial take-profits and time exits stay on the tick. Lab results are unchanged: 80
  recorded managed exits (`tests/fixtures/management_pins.json`, taken before the change) are reproduced exactly,
  and the paper tracker reproduces the same exits. Every management setting is still off: no strategy trades
  differently until the owner switches one on.
  (b) Dashboard. Live says why the bot is Off (the reason, since when, who or what switched it, what was in force
  before a restart, that open trades are still managed, closes it keeps trying), for administrators and clients.
  Resume is one rule for the dashboard and Telegram (`bot.commands.resume_offer`): offered only after a restart,
  for the last mode a person chose, for 12 hours; never after their own Stop, never after a limit or a fault;
  Resume Auto asks to Confirm. Overview lists accounts that fell back to Off. An Analyze page (administrator,
  account 1) shows the chart, the levels, each strategy's verdict and a Take button with Confirm
  (`POST /analyze`, `POST /setups/{id}/take`). A late answer to a command that timed out appears by itself;
  waiting approvals are visible from every page; a drifting pair has a Switch off button.
  (c) Telegram. The administrator is told when a client's bot or the signal engine stops answering and when it is
  back (never for a bot that was never seen), and gets a copy of their errors and fall-backs to Off, named by
  account. The assistant's usage is counted per day (answers, tokens, cost) and shown in the daily summary;
  `ASSISTANT_DAILY_USD_CAP` (0 = none, the owner's choice) and `ASSISTANT_MAX_PER_MINUTE` limit the conversation
  only: commands never depend on them.
  Left out on purpose: applying a profile, `/plan` and manual trades on the dashboard; Analyze for clients;
  staying logged in across a browser reload.
- FR-57 Speed and cleanup (phase 4 of the owner's request of 2026-11-11). Nothing here changes what the bot decides
  or what a page shows.
  (a) Engine. The bot's own closed results (the loss limits' input) are read again when a trade opens, closes or is
  adopted, with a 60 s safety refresh, and kept per window (day, week): they were re-read every 5 s, a scan of the
  whole history when no `drawdown_peak_since` is set. A paper trade reads M1 bars only when one can have closed.
  The reason of a close the bot sent (time, stale, stop, close all) is kept on the bus until it is journalled, so a
  restart in between no longer records the broker's bare reason. A start after a trade had closed at the broker
  while the bot was down no longer fails on its boot audit row (found by a new test), and that close is announced.
  The state publishes the trade limits as `limits` (`ai_limits` stays for older readers).
  (b) Telegram. The client relay's account-to-chat map is read in two queries and kept 15 s (it ran one query
  per user every 2 s); linking a chat drops the copy at once and what a client may do is still checked live. No
  outbound rate-limiter package was added: an alert refused for flooding is already retried after the wait
  Telegram names (FR-54).
  (c) Dashboard and API. Trade lists no longer load every trade's chart; Analytics reads one summarised curve
  instead of 20,000 rows; an account list is one Redis round-trip; the strategy configs come in one call; tabs load
  when opened; one HTTP connection is reused; the rename, password, risk-% and symbol-filter widgets are shared.
  Each is checked by a test that counts the queries, requests or connections. The two retired AI scorecard routes
  (`/ai-scorecard`, `/scorecards/ai`) are removed; Analytics may be up to 60 s behind a trade that just closed.
  (d) Docs. The README's research verdicts and the header comments of five strategy YAML files say that the lab
  of 2026-11-05 supersedes them (no pair "holds up"); brake pauses are switched back on on the Strategies page.
- FR-58 More trades (owner request 2026-11-13: "the bot is too uptight ... I need as many trades as possible").
  (a) What the bot's own logs showed for 28 Oct to 11 Nov: it was in Approve or Auto only 15% of the time (about 52
  hours; about 3 of the 55 weekday trading hours from 5 to 11 Nov), so most missed trades were missed because it was
  not trading at all. When it ran, few signals were refused: one trade per pair per day shared by every strategy on
  the pair, one open trade per pair, and an absolute entry-drift cap of about 20 points (a BTCUSD scalp refused after
  a $1.91 move). In the lab trade lists, the caps chosen below take today's 645 trades a year to about 962 (+49%),
  with the bot in Auto all day.
  (b) Owner choices: the bot still boots in Off after every restart (asked and kept); the needless fall-backs to Off
  stop; the caps are loosened a lot; the live pairs' filters are loosened; one set of settings for every account,
  so a client's live account trades the same looser settings whenever its bot runs (its own risk % and the client
  pair list still apply).
  (c) A terminal that cannot be READ right after an MT5 reconnect (a passing IPC error) no longer switches the bot
  to Off: the mode is kept, no new entries are taken, the terminal is read again every 5 s, and the bot falls back
  to Off only after `connection_grace_seconds` without an answer. A terminal that answers "Algo Trading off" still
  switches it Off at once, and your own switch to Approve or Auto is still refused while the terminal cannot be read.
  (d) The preset `config/profiles/more_trades.yaml`, applied with `scripts/set_profile.py more_trades` (`--dry-run`
  first prints each current value next to the new one, read from the database). Strategies: the active profile with
  seven strategy-pairs loosened: session breakout on EURUSD, USDJPY and XAUUSD without the H1 trend filter, order
  blocks on USDJPY at a 1.2 ATR impulse instead of 2.0 and on GBPUSD from 07:00 instead of 12:00, volume profile on
  GBPUSD and XAUUSD with the value-area reversal setup. In the lab (2023-2026, in-sample) these pairs trade about
  970 times a year instead of about 570, at a lower average R, four of them below zero. Risk: each strategy its own
  daily count per pair (`trades_per_day_scope: strategy_pair`), 3 a day, 2 open trades per pair, 8 in total, no
  absolute drift cap in points (the 0.3R rule stays), a 120 s grace for a database or Redis blip, news pause 15
  minutes before and after instead of 30. Loss limits, the risk per trade, spread caps, SL/TP and the demo/live
  guard are unchanged.
  (e) Profiles gained two keys. `keep_others: true` leaves the strategies a profile does not name as they are
  (without it they are switched off, as before, which would have switched off the scalpers). A `risk:` block of
  dotted keys becomes one new risk version with only those values changed; a block naming a loss limit, the risk
  per trade, the live default risk, the minimum-lot risk, the open-risk cap, the drawdown start or a spread cap is
  refused and nothing is saved: those stay on the dashboard's Risk & limits page.

## Non-functional requirements

The bot must fail safe: any failure leaves it in Off with positions protected by their broker-side SL and TP.

- **NFR-1 Fail safe:** every order carries SL and TP at the broker, so a crashed bot or sleeping Mac never leaves a
  position unprotected.
- **NFR-2 Recovery:** on restart the bot boots in Off, reconciles with MT5 and reports what it found. When the owner's
  last own choice was a trading mode (or the AI scanner on), Telegram offers a "Resume" button (valid 12 h); the tap is
  the owner's mode change. Redis/Postgres outages: `infra_grace_seconds` in the risk config (default 0 = Off at once)
  keeps the mode that long without new entries.
- **NFR-3 Portability:** all host-specific values (MT5 path, DB URL, credentials) live in `.env`; moving to a Windows VPS
  requires no code change.
- **NFR-4 Secrets:** MT5 password, Telegram token and JWT secret never committed; `.env` in `.gitignore`.
- **NFR-5 Access:** dashboard and API bind to the VM only during development; login required even locally.
- **NFR-6 Logging:** structured logs (`loguru`, JSON) rotated daily and at 200 MB; every MT5 call and return code
  logged at DEBUG, with a per-minute INFO summary (calls and p95 latency per MT5 call).
- **NFR-7 Testing:** unit tests for risk sizing, signal logic and order handling; a mock MT5 client so tests run without
  a terminal.
- **NFR-8 Time:** all timestamps stored in UTC; dashboard shows Kampala time (UTC+3) and broker server time.
- **NFR-9 Performance:** strategy evaluation and order send within 2 s of candle close on M5 and higher. The loop reads
  positions and server time once per step and bars only when a candle can have closed (an idle step: 5-6 MT5 calls,
  guarded by a test).
- **NFR-10 Reproducibility:** each trade records the strategy config version that produced it.

## Workplan

Mac-only plan: everything up to Phase 8 runs directly on the MacBook (MT5 for Mac, Docker Desktop, Python) with no
virtual machine and no hosting cost; a Windows VPS arrives only with real money in Phase 9.

1. **Decisions and Mac setup** — answer the Open decisions; open the Exness demo MT5 account and log in with MT5 for
   Mac; enable Algo Trading; install Python 3.11 on the Mac; start PostgreSQL and Redis in Docker Desktop.
   Gate: demo account logged in on the Mac and `docker compose ps` shows the database running.
2. **Bridge test (Mac to MT5)** — install Windows Python 3.11, `MetaTrader5` and `mt5linux` inside MT5's built-in Wine;
   run the bridge server and the connection test from Mac Python. If it is unstable, build the fallback: a small MQL5 EA
   that exchanges order and position messages with Python through files in a shared folder.
   Gate: from the Mac, the bot reads the demo balance, opens and closes one 0.01-lot demo trade, and reconnects after
   MT5 restarts.
3. **Data and research lab** — export Exness history for the chosen symbols from MT5 for Mac (or pull it through the
   bridge); find each symbol's quietest hours and rollover spread behaviour.
   Gate: a ranked list of candidate trading windows per symbol.
4. **Backtester and baseline** — backtester with real spread, commission and swap; baseline quiet-range engine;
   benchmark against Forex Fury's public stats. Gate: baseline results on Exness data.
5. **Make it better** — regime, spread and news filters; adaptive risk; crypto; walk-forward, out-of-sample and Monte
   Carlo testing. Gate: the strategy meets the success criteria.
6. **Execution bot** — engine, risk manager, order manager, reconciler, mode controller and Telegram alerts, running on
   the Mac through the bridge chosen in Phase 2; the bridge server auto-restarts if it dies.
   Gate: runs a full week in Watch, then Approve, without manual fixes.
7. **API and dashboard** — FastAPI and Streamlit added to Docker Desktop on the Mac, beside PostgreSQL and Redis.
   Gate: the owner can monitor and control the bot only from the dashboard.
8. **Demo forward test** — run in Auto on demo during trading windows; Mac on power and kept awake (`caffeinate -dis`,
   sleep disabled); compare against backtest. Gate: live demo results within tolerance of the backtest.
9. **VPS and small live account** — move to a Windows VPS (or Exness's free VPS if eligible); the bot switches from the
   Mac bridge to the native `MetaTrader5` package by changing one setting in `.env`; go live at minimum size.
   Gate: live results consistent with demo.
10. **Product track (multi-client, hosted)** — chosen 2026-10-24: one central signal engine, one hosted MT5
    terminal + executor per client account, admin and client dashboards, Telegram per user, Exness only (FR-25 to
    FR-31). Phases: A multi-account core (done), B users, 2FA, admin and client dashboards, Telegram per user (done
    2026-10-30), C Linux node agent (Wine terminal per account), D one-server deployment, E rollout gates. Testers
    on demo first; paying or live clients only after legal review (licensing, client terms, broker terms) and a live
    track record.
11. **Scale** — Next.js dashboard, more engines and symbols, portfolio-level risk.

Fallback if neither bridge works reliably: the Parallels Windows VM setup (Pro edition for Docker), with no change to
the bot code. Phases 3–5 (research) and 6–7 (building) can overlap: the bot and dashboard can be built in Watch mode
while the strategy is still being tuned.

## Setup guide (summary)

Setup is done when Python on the Mac prints the Exness demo balance through the bridge and the database is running in
Docker. See README.md for the commands as implemented in this repo (they differ in two places: Docker ports 5433/6380,
and the bridge uses plain rpyc because mt5linux 1.x became a container runtime).

## Rules for Claude Code

- Never place orders on a live account; refuse if `account_info().trade_mode` is not demo unless `ALLOW_LIVE=true` is
  set by the owner.
- Only `mt5_client.py` imports `MetaTrader5`; everything else uses its interface so tests can mock it.
- Every order must have SL and TP; risk sizing goes through `risk.py` only.
- The bot boots in Off; never add code that starts trading without a mode change.
- Never read, print or commit `.env` values.
- Each feature ships with pytest tests; run `pytest` before declaring a task done.
- Timestamps in UTC; config changes create a new version, never overwrite.

## Open decisions

Decided (kept here with the date, details in README):

- [x] Goal (2026-10-24): trade it ourselves first, then a hosted multi-client product (Phase 10, demo testers first).
- [x] Symbols (2026-10-28): XAUUSD, GBPUSD, EURUSD, USDJPY and BTCUSD; the research lab decides each pair's engine.
- [x] Exness account type: Standard (the research data and spread caps are Standard).
- [x] Risk limits (2026-10-18): 0.5% per trade, 2% daily loss, 10% max drawdown (bot trades only), 1 trade per
  symbol, 4 in total.
- [x] Bridge: plain rpyc to Windows Python inside MT5's Wine on the Mac; `MT5_BRIDGE=native` on a Windows VPS.
- [x] News calendar: Forex Factory weekly feed (unofficial, archived) plus `config/news.csv`; a stale feed warns, it
  does not block (2026-10-30).
- [x] Telegram alerts go to the owner's chat; with the Mac off the bot is down and positions keep their broker-side
  SL/TP; the optional `HEALTHCHECK_URL` dead-man's switch warns from outside (2026-10-30); always-on hosting:
  `docs/deploy-contabo.md`.
- [x] Hosting the product (2026-10-30): one Linux server, MT5 terminals under Wine (no Windows server); clients by
  invite only; 2FA (authenticator app) for every login.
- [x] Code: the owner with Claude Code.

Still open:

- [ ] Success criteria: confirm or change the targets under Goals and scope.
