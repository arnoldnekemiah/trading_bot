# MT5 trading bot (Exness demo, macOS)

A Python bot with plug-in strategy engines (the research lab currently enables one: an Asian-range breakout on
XAUUSD) trading an Exness MT5 **demo** account, controlled from a Streamlit dashboard and Telegram. Spec: [docs/PRD.md](docs/PRD.md) · research results:
[docs/research-report.md](docs/research-report.md) · rules for Claude Code: [CLAUDE.md](CLAUDE.md).

```
MT5 for Mac (Wine) ── Windows Python 3.11 + MetaTrader5 ── rpyc 127.0.0.1:18812 ──┐
                                                                                  │
            bot (macOS .venv, launchd) ── Redis bus ── API (Docker :9000) ── Dashboard (Docker :8501)
                     │                         └─────── Telegram (Docker, when a token is set)
                     └── Postgres (Docker :5433)
```

- The bot **always boots in Off**; only you switch it to Watch / Approve / Auto.
- Every order carries SL and TP at the broker. Non-demo accounts are refused unless `ALLOW_LIVE=true`.
- Only the bot talks to MT5; the API, dashboard and Telegram send commands over Redis, and every change is audited.

## What is already set up on this Mac

| Piece | State |
|---|---|
| Windows Python 3.11.9 + MetaTrader5 5.0.6231 + rpyc 6.0.2 in MT5's Wine (`C:\Python311`) | installed; the bridge helper's calling convention is tested against this MetaTrader5 version (`bridge/install_windows_python.sh` pins it) |
| `.env` | created: bridge `mt5linux`, demo login + server, generated DB password, JWT secret and dashboard password (`OWNER_PASSWORD`) |
| Docker: Postgres 5433, Redis 6380, API 9000, dashboard 8501 | running (`restart: unless-stopped`) |
| Exness history 2023-01 → 2026-10 (M1 + M5, 4 symbols) | exported to `research/data/` |
| Research (4 engines x 4 symbols, walk-forward, holdout, Monte Carlo, stress; 2026-10-20) | done. Superseded by the stricter lab of 2026-11-05 (FR-47, `config/lab/main.json`): **no strategy-pair is rated "holds up"**; three are "not better than chance" (order blocks and session breakout on XAUUSD, supply and demand on BTCUSD), the other 21 failed. You keep the live pairs on demo to measure them |
| Volume profile engine (`bot/strategies/volume_profile.py`; 2026-10-25) | added and tested in the same walk-forward/holdout comparison (`--from-results research/reports/lab_results.parquet --also-results research/reports/lab_results_vp.parquet`): it also holds up on USDJPY (breakout + POC bounce, 3R; 32 out-of-sample and 14 holdout trades, a small sample). **Not enabled**: `config/strategies/volume_profile.yaml` has no symbols until you decide (add `--write-config --save-db` to that command) |
| Risk limits (your choice) | 0.5% per trade, 2% daily loss, 10% max drawdown, 1 trade per symbol, 4 total; max spreads XAUUSD 300, GBPUSD 18, EURUSD 15, USDJPY 17, BTCUSD 7704 points; 60 s connection grace |
| Bridge + bot | running under `ops/supervise.sh` (restarts either if it exits, restarts a hung bot); the bot boots in **Off** |

## What is left for you

- **Credentials in `.env`** (lines marked `<-- FILL IN`): `MT5_PASSWORD` (optional while MT5 stays logged in: the bot
  attaches to the terminal's session), `OWNER_PASSWORD` (dashboard login, user `owner`), and Telegram
  (`TELEGRAM_TOKEN` from @BotFather, then `.venv/bin/python -m bot.alerts --find-chat-id` writes `TELEGRAM_CHAT_ID`).
- The steps below: prove the order path once, run Watch, then Approve, then Auto.

## Run the bot and let it trade

On its own the bot trades only signals from an engine that is enabled for a symbol, inside that engine's session,
and only in Approve or Auto: you choose the mode, the engines choose the trades, and every order carries SL and TP
at the broker. On demand it analyses any instrument (`/analyze XAUUSD`, or "analyse gold" in the chat) and lets you
take a rule setup that triggers now with one Confirm tap; it also needs Approve or Auto and passes the same risk
checks. **AI trading is retired** (FR-44, 2026-11-03): no AI idea trades on any account and the hourly AI scanner
does not run; the bot trades its rule strategies only. /analyze and the chat still read the charts.

1. **Start everything** (Docker services, MT5, bridge, bot) and check it:

```bash
scripts/start.sh
scripts/status.sh
```

   `status.sh` must show MT5 running, the bridge listening, the bot online with MT5 connected, `postgres: ok` and no
   `risk settings missing`. The bot always boots in **Off**.

2. **In MT5**: logged in to the demo account, **Algo Trading** button green. Without it the bot refuses Approve/Auto.

3. **Prove the order path once** (and again after any bridge or MetaTrader5 change): the read-only order check, then
   the smoke trade that opens and closes 0.01 lots on the demo account. Run it with the bot in Off (the bot reports
   the smoke position as "manual"), on a symbol whose market is open (forex: Sunday 22:00 to Friday 21:00 UTC):

```bash
.venv/bin/python scripts/check_connection.py --attach-only --order-check EURUSD
.venv/bin/python scripts/smoke_trade.py --symbol EURUSD
```

   Expect `order_check OK`, then `open: OrderOutcome(ok=True, retcode=10009 ...)`, `close: ...ok=True` and
   `Smoke trade OK`.

4. **Choose how often it trades: a profile.** One command sets every strategy and pair at once (a new config
   version each, the evidence in the comment; the bot reloads at once; `--dry-run` only prints):

```bash
.venv/bin/python scripts/set_profile.py active
```

   - `active` (owner choice 2026-10-28 for the demo): the most active lab settings that lost nothing over 2023-2026
     and nothing in the holdout year, 14 strategy/pair settings on all five pairs. About 3-4 trades a weekday (one
     per pair per day), roughly break-even (+0.03R a trade): chosen on the same data it is measured on, so an
     estimate, not a test.
   - `patient`: the lab's choice per pair below, about 2-3 trades a week.

   - `more_trades` (owner choice 2026-11-13, FR-58): as many trades as possible. The `active` settings with seven
     strategy-pairs loosened (session breakout without the H1 trend filter; order blocks on USDJPY at a 1.2 ATR
     impulse and on GBPUSD from 07:00; volume profile with its value-area reversal setup), plus looser trade caps:
     each strategy its own count per pair, 3 a day, 2 open trades per pair, 8 in total, no absolute drift cap in
     points, a 2-minute grace for a database or Redis blip, the news pause 15 minutes before and after. Your scalpers
     and every other strategy it does not name stay as they are. In the lab the changed pairs trade about 970 times
     a year instead of 570, at a lower average R (four of the seven below zero): this buys measurements on demo, not
     an edge. It applies to every account, a client's live account too.

```bash
.venv/bin/python scripts/set_profile.py more_trades --dry-run   # every value that would change: now -> new
.venv/bin/python scripts/set_profile.py more_trades             # apply (new versions; the bot reloads)
```

     Back: `scripts/set_profile.py active`, then on Risk & limits set trades per pair per day 1 (shared per pair),
     1 open trade per pair, 4 in total, news pause 30 / 30 minutes, infra grace 0 s, and your earlier drift cap.
     The biggest limit on trade count stays the hours the bot spends in Auto: a restart always comes back in Off and
     waits for your Resume tap in Telegram.

   `research/profiles.py` rebuilds `active` and `patient` in `config/profiles/` after a new lab run. The per-pair
   commands below still work for single changes.

   **The patient set, pair by pair.** Was active before 2026-10-28: `session_breakout` on **XAUUSD** (Asian range until
   08:00 London, entry on the first close beyond it until 09:00 London) and `volume_profile` on **USDJPY**. To trade
   every instrument in its active hours (owner decision 2026-10-28), run these with the bot running. Each saves a
   new config version with the settings the lab chose for that pair (`--from-lab` prints the lab's evidence first),
   `--max-spread` adds the lab-suggested cap where the database has none, and the bot reloads at once:

```bash
.venv/bin/python scripts/enable_strategy.py order_block XAUUSD GBPUSD --from-lab
```

```bash
.venv/bin/python scripts/enable_strategy.py volume_profile USDJPY EURUSD --from-lab --max-spread EURUSD=15
```

   **Read this first:** the table below is the 2026-10-28 lab. The stricter lab of 2026-11-05 (FR-47: stability
   pick instead of the in-sample best, a t-test, a best-of-N correction; `config/lab/main.json`, shown on
   Strategies and Lab & drift) no longer rates any of these "holds up": order blocks and session breakout on
   XAUUSD are "not better than chance", everything else in the table failed. Treat every live pair as a demo
   measurement, not as a tested edge.

   What the 2026-10-28 five-instrument lab said (walk-forward out of sample / 12-month holdout, in R):

   | Pair | Strategy | Entry hours (UTC) | Out of sample | Holdout | Verdict |
   |---|---|---|---|---|---|
   | XAUUSD | session breakout | 08:00-09:00 London clock | +5.8 | +10.4 | holds up |
   | XAUUSD | order blocks | 07:00-12:00 | +1.2 | +6.1 | holds up, thin |
   | USDJPY | volume profile | 07:00-17:00 | +5.1 | +4.1 | holds up |
   | EURUSD | volume profile | 07:00-17:00 | +4.6 | -1.8 | fails the holdout |
   | GBPUSD | order blocks | 12:00-17:00 | -2.3 | +3.7 | fails out of sample |
   | BTCUSD | supply and demand | 12:00-17:00 | +2.6 | -0.8 | fails the holdout |

   Only gold and USD/JPY passed both tests. EURUSD and GBPUSD are the best each pair had, enabled because
   you want every pair traded: expect them to be roughly break-even or negative, and judge them on the Analytics page
   by strategy after a few weeks. No BTC engine passed both tests (volume profile: +1.9 then -17.1), nor any on
   ETH, LTC or XRP (`docs/research-report-crypto.md`), so the bot no longer trades crypto at all (FR-42). With one
   trade per pair per day and at most 4 open, expect several trades a week across the five strategy/pair
   combinations. To switch one off again:

```bash
.venv/bin/python scripts/enable_strategy.py supply_demand --off
```

   `--add` keeps a strategy's current pairs and adds the listed ones; `--from-yaml` copies settings from
   `config/strategies/<engine>.yaml` instead. A newly enabled pair needs a max spread (points) in the risk config or
   the bot refuses Approve/Auto. The dashboard **Settings** page shows the active config versions.

5. **Choose the mode** on the dashboard Live page (http://127.0.0.1:8501, user `owner`) or in Telegram. (The **AI
   scanner** below is retired since 2026-11-03, FR-44: `/ai on` answers that, and nothing of it trades.) Before that
   you could switch the AI scanner on with `/ai on` (demo or live account: on a live account, which the bot
   only reaches with `ALLOW_LIVE=true`, its trades use real money; off again after every restart).
   Every hour, 2 minutes past, it reads each open market's chart (London/New York hours) and
   picks its best trade (graded strong/moderate/weak, stop 0.5-4 x ATR(H1), reward:risk >= 1.2). Its discipline
   (since 28 Oct, when one scan opened three correlated trades):
   - at most one idea is acted on per scan, the best by grade, and never more than 2 AI trades open;
   - in Auto it trades by itself only moderate/strong ideas on XAUUSD and USDJPY: in the AI replay
     (`docs/ai-replay-report.md`) its rule-passing ideas won there and lost on EURUSD/GBPUSD; weak ideas ask Yes/No;
   - the idea must go with the H1 trend and not against the H4 trend, and must not double a currency bet an open
     bot trade already holds;
   - no AI entries from 2 h before high-impact news on the pair's currencies;
   - every idea it does not take is tracked as a paper trade (Analytics: paper, `ai_chart`), so you can see whether
     its ideas really have an edge.

   In Approve every acted-on idea comes with Yes/No. It skips a pair that has a position or a trade today, has a
   wide spread, or where a tested strategy signals now. `/ai` and the dashboard show the last scan. These trades are
   the strategy `ai_chart` on the Analytics page. Modes:
   - `/watch`: analyses every closed candle and records paper trades, sends no orders. Run this first for a few
     sessions and compare on the **Backtest vs live** page.
   - `/approve`: every signal arrives on Telegram and the Live page with Yes/No buttons and a 5-minute window
     (`approval_timeout_seconds`). On Yes the bot re-checks the price (`max_entry_drift_r`), sizes the order at the
     price of now with the signal's SL/TP, and sends it.
   - `/auto`: signals are sent without asking, within the risk limits. The same price check applies (FR-46): a
     signal whose price has drifted more than `max_entry_drift_r` of its stop distance (an executor's late feed
     signal, a slow loop) is blocked, and a retry after a requote never fills further away than that either.
   On every switch, config reload and reconnect the bot re-checks Algo Trading and the risk settings and falls back
   to Off, with the reason, when they lapse.

6. **Sizing and limits** live in `config/risk.yaml`; the active version is the one in the database (edit it on
   Settings, every save is a new version). Lots come from 0.5% of the current equity over the SL distance, so the
   bot works with whatever balance the account has. The 2% daily loss and 10% drawdown limits count **only the
   bot's own trades** (closed bot trades plus the floating result of its open positions), each in % of the equity
   it was sized on: your manual trades, deposits, withdrawals, demo resets and a switch to a smaller account never
   lock it. Max 1 open trade per symbol and 4 in total, one trade per
   symbol per day (strategy, test, setup and AI trades together); per-symbol max spread; news blackout 30 minutes
   around high-impact events; forex weekend rule; no crypto entries held over rollover.

   **Small balance (owner choice 2026-10-30, risk v11):** on the ~100 USD demo even 0.01 lot risks more than 0.5%,
   so `min_lot_max_risk_pct: 100` lets the bot trade the minimum lot anyway (the decision then says "minimum lot: x%
   of equity at risk"); one gold trade at 0.01 lot loses about 1 USD per 1 USD the price moves (roughly 8-15 USD on
   a strategy stop, more on an AI idea). The daily loss and drawdown limits are set to 100% (only `/stop` stops it),
   and `drawdown_peak_since` counts the bot's losses from the balance change on. Set them back on Risk & limits.

7. **When "nothing trades"**, read the dashboard **Signals** page (every signal with its status and reason: paper,
   blocked, pending, expired, failed, unknown, filled), **Audit log → Mode changes** (every fall-back to Off with its reason) or
   `scripts/status.sh` (last signal, last error, last mode change). The usual reasons: outside the engine's session,
   no signal yet (the XAUUSD engine produced about one trade a month in the holdout), spread above the cap, already
   traded that symbol today, news blackout, weekend rule, Algo Trading off, a risk setting missing.

8. **Test the whole path on demand** with one owner-triggered trade through the bot's own pipeline (risk checks,
   sizing, SL/TP, journal, Telegram messages, reconciliation, a 30-minute time exit), on a symbol whose market is
   open and that has a max spread in the risk config:

```
/trade EURUSD buy
/trade USDJPY sell 150
```

   Telegram first asks you to Confirm (the button works for 2 minutes). Then in Approve the request arrives with
   Yes/No like any signal; in Auto it is sent; Off and Watch refuse it.
   The stop is the given number of points, else 0.25% of the price (at least 300 points and 3 spreads); the target
   is 1R. The journal records it under the strategy `manual`.

9. **Stop or pause**: `/stop` (mode Off at once; open trades keep their broker-side SL/TP, and the bot still
   manages them: a time exit or a stop move still happens in Off, it only opens nothing new), `/stop close` (also
   closes every bot position) and `/closeall` (both ask you to Confirm first), or `scripts/stop.sh`. A restart
   always comes back in Off.

Keep the Mac on, on power and awake during the trading window (the bot holds a `caffeinate -dis` assertion while it
runs) and MT5 open and logged in. A lost MT5 link keeps your mode for 60 s (`connection_grace_seconds`), then the bot
falls back to Off and tells you.

**Research verdict.** Current (lab of 2026-11-05, `config/lab/main.json`): no strategy-pair holds up; the best
three are "not better than chance". The older verdict that follows is kept for the record and is superseded.
**2026-10-28 lab, five instruments, Exness Standard data 2023-01 → 2026-10-16:** XAUUSD
(session breakout: walk-forward 109 trades, PF 1.10, +5.8R; holdout 12 trades, +10.4R) and USDJPY (volume profile:
+5.1R, holdout +4.1R) hold up out of sample; the holdout portfolio of the chosen engines had 26 trades, PF 2.6, max
drawdown 1.4%. The evidence is thin (few holdout trades): treat it as a forward test and compare on the Backtest vs
live page. Full details: [docs/research-report.md](docs/research-report.md).

## Everyday commands

```bash
scripts/status.sh
```

```bash
scripts/stop.sh
```

```bash
scripts/start.sh
```

- `start.sh`: Docker services, opens MT5, starts the bridge + bot under `ops/supervise.sh` (auto-restart).
- `status.sh`: Docker, MT5, bridge, bot heartbeat/mode/equity and MT5 link state, database (schema, last mode
  change, last signal, last error), supervisor and launchd agents.
- `stop.sh`: switches the bot to Off and stops it and the bridge (`--all` also stops Docker). Open positions keep their
  broker-side SL/TP.
- Logs: `logs/bot.jsonl` (structured, INFO, rotated daily or at 200 MB, gzipped; a line per minute sums up the MT5
  calls and their p95 latency; `LOG_FILE_LEVEL=DEBUG` in `.env` logs every MT5 call), `logs/bot.err.log`,
  `logs/bridge.out.log`, `logs/supervise.log` (restarts and liveness checks).
- A lost MT5 link keeps your mode for `connection_grace_seconds` (risk config, 60 s) before falling back to Off;
  the supervisor restarts a bot whose heartbeat is older than 3 minutes (`bot/liveness.py`).
- Dashboard (**Neketrader**, http://127.0.0.1:8501): light and dark themes that follow your computer (menu ⋮ >
  Settings > Theme switches by hand). The administrator's pages, grouped by job (FR-51, `dashboard/nav.py`):
  - **Overview:** every account at a glance and a **Needs attention** list (accounts to activate, bots offline,
    Yes/No waiting, pairs paused for spread, missed candles, pairs a brake switched off, risk settings missing,
    invites running out, locked logins), each with an Open button to the page that fixes it.
  - **Trading** (per account, with the sidebar's account picker): Live (approvals first, KPIs, a fidelity strip,
    the risk budget with every limit and brake that is set, next news; tabs Positions, Market watch, Calendar; Mode
    and Emergency stop below), Signals, Journal (pick a trade for its chart, execution and excursions), Analytics
    (KPIs, equity, result by pair, strategy, exit, session, weekday and year; costs and execution; PDF).
  - **Strategies:** Strategies (Monitor: each strategy's last decision, the lab verdict and the switches, with the
    pairs a brake paused; Strategies & pairs: every strategy, on or off, with its lab verdicts, its exits in plain
    words and an *Edit in the config editor* button; the scalping cards, Gold and BTCUSD) and Lab & drift (the lab's evidence behind
    each verdict, live against the backtest with significance, Backtest vs live).
  - **Risk:** Risk & limits (every risk setting in tabs: Limits, Trade frequency, Brakes, Execution, News &
    weekend; one review of the changes, then one save as a new version) and Instruments (per pair: spread cap,
    order deviation, offered to clients).
  - **People:** Users and Accounts (below). **System:** Audit log (every action by group, account and person;
    mode changes, refusals, errors) and the Config editor (any config as YAML, validate, diff, save).
  - **Account → My account:** your Telegram and security.

  The look lives in `.streamlit/config.toml` (theme) and `dashboard/ui.py`. To look at it without the bot or a login:
  `.venv/bin/streamlit run dashboard/demo_app.py --server.port 8502` (canned data; add `?login=1` for the login
  page, `?role=client` for a client's view).
- Telegram (@neketrader_bot, only your chat is obeyed):
  - **who may control it** (FR-54): in a private chat, you, with nothing to set. If `TELEGRAM_CHAT_ID` is a group,
    only that group's Telegram admins get the controls; every other member can read `/status` and reduce risk
    (`/off`, `/watch`, `/stop`), so anyone there can stop the bot but not start it. To choose the people yourself,
    put their Telegram user ids in `TELEGRAM_ADMIN_IDS` (`/whoami` shows an id). Edited messages are ignored, and
    a command written while the Telegram service was down is not carried out when it comes back (except `/stop`
    and `/off`);
  - **Confirm steps** (FR-54): what adds risk or closes trades asks first with Confirm / Cancel buttons: `/auto`,
    `/trade`, `/closeall`, `/stop close`, Resume AUTO and a Take button. The buttons expire (5 minutes; 2 for a
    trade), work once, and only for the person who asked. What only reduces risk is carried out at once: `/off`,
    `/watch`, plain `/stop`; so is `/approve`, where every trade still waits for its own Yes;
  - `/stop` - stop trading now (mode Off; open trades keep their broker-side SL/TP); `/stop close` - stop and close
    every bot position;
  - typing "/" shows the command menu, and `/help` lists the same commands. Plain "stop" or "off" works like the
    command; "yes" or "no" answers a proposal the chat is waiting on (FR-55);
  - `/status` says why the bot is Off (a limit, a fault, a restart and what was in force before it, or who
    switched it), that open trades are still managed, and, when the bot is not running, that its numbers are old;
  - every outcome is worded the same on the dashboard, in Telegram and in the chat: done, refused, "Not sent: the
    bot is offline (last seen 5 min ago)", and for a command the bot has not answered yet a late answer within
    30 seconds in the chat that asked (FR-55);
  - `/status`, `/off /watch /approve /auto`, `/closeall`, `/report [days]` (performance PDF, default 7 days);
    reports, briefings and analyses are built on the side, so `/stop` never waits behind them or behind an
    assistant answer;
  - `/plan` - the trade plan: fresh order-block / supply-demand zones with planned entry, SL, TP and lots (chart
    attached). It is also sent on every switch to Watch/Approve/Auto, and a "new zone" message when one forms;
  - `/trade SYMBOL buy|sell [stop points]` - one test trade through the bot's pipeline, after Confirm (Approve:
    then Yes/No; Auto: sent; Off/Watch: refused);
  - `/analyze SYMBOL` - the M15 chart with key levels, trend on H4/H1/M15, levels with distances in ATR, open
    sessions, spread, news in the next 24 h, and every strategy's verdict and plan. A rule setup that triggers now
    comes with a **Take** button (only when your own bot is the one running): it asks you to Confirm, then the bot
    trades exactly the setup that was shown, by its id, and only while it still stands (same candle, same
    settings, the rules still signalling that side); otherwise it says the setup is gone (FR-55);
  - `/news [hours]` - the economic calendar for your instruments (Kampala and UTC times, affected pairs, whether
    entries pause); a warning arrives ~30 minutes before each high-impact event on an enabled instrument;
  - `/ai` - says AI trading is retired (FR-44); `/ai off` still switches off a scanner left on by a bot that has not
    restarted since;
  - `/scalp` - the scalping options (Gold band fade, BTCUSD band fade, BTCUSD US-open breakout) with on/off, lab
    verdict and today's count; `/scalp gold on|off`, `/scalp btc fade on|off`, `/scalp btc breakout on|off` answer
    with Confirm/Cancel buttons; Confirm saves a new config version and the bot reloads it (FR-43, FR-52). The
    Telegram container mounts `config/` for that;
  - **how often the bot trades** is yours to set on Risk & limits → Trade frequency (FR-41, FR-46): trades per pair
    per day, whose turn that count is (shared per pair, or each rule strategy its own), scalps per day; open trades
    per pair and in total are under Limits. More trades also put more at risk at once: your daily loss and
    drawdown limits and the brakes are what stop a losing run;
  - after a restart (the bot always boots in Off) a **Resume** button offers your last own choice of mode (and the
    AI scanner, if it was on); it works for 12 hours, and nothing resumes without your tap;
  - the daily summary also lists strategy/pairs whose results drift from their backtest (20+ trades, last 90 days)
    with a switch-off button each;
  - `/briefing` - the morning briefing now; it also arrives daily at `BRIEFING_UTC` (06:00 UTC = 09:00 Kampala):
    sessions, today's high-impact news, each watchlist instrument's bias, nearest levels, plans and setups, with
    the charts of the first two watchlist pairs (`WATCHLIST` in `.env`; weekends: nothing, as no crypto is traded);
  - "Setup forming" alerts when price is within 0.3 ATR of an enabled strategy's trigger in its entry hours;
  - approvals arrive with Yes/No buttons, which are taken off the message once the idea is answered (here or on
    the dashboard) or expires; the follow-up names the trade ("Trade idea BUY EURUSD expired"). Alerts when the bot
    heartbeat goes stale, when Redis cannot be reached (said as that, not as a lost heartbeat), and when the bot
    runs but MT5 has been disconnected for 2 minutes (is the MT5 app open?).
- **Conversation mode** (optional, `bot/assistant.py`): put your OpenRouter key in `.env` (`OPENROUTER_API_KEY`;
  `OPENROUTER_MODEL` / `OPENROUTER_FALLBACK_MODELS` choose the models, an `@preset/<name>` works too) and restart
  (`scripts/start.sh` rebuilds the Telegram container). Then just write to the bot: "why no trade today?", "how did
  this week go?", "show me the plan", "switch to watch", "pause the gold breakout", "turn on volume profile for
  EURUSD", "buy gold now", "analyse gold", "what's on the calendar today?".
  - "Analyse ..." runs the bot's analysis; the model reads the chart image together with the numbers and sends
    you the chart. If a tested rule setup triggers it offers to take it; otherwise, when you ask for a trade, it
    gives its best **AI idea (untested)**, graded strong/moderate/weak (it declines only when the market is closed,
    the spread is too wide or high-impact news is under an hour away): market entry with its stop and target, checked by code (stop 0.5-4 x
    ATR(H1) on the correct side, reward:risk at least 1.2) and again by the bot, closed after 8 h or before the
    rollover, journalled as strategy `ai_chart`. Judge it on the Analytics page before trusting it.
  - Questions are answered from the bot's own data (state, signals, trades, saved test results); nothing is guessed.
  - Anything that changes the bot (mode, a test trade, stop/close all, pausing a strategy, adding or removing a
    symbol) is only proposed: it runs when you tap **Confirm** under the reply (proposals expire after 5 minutes),
    then goes over the same bus as `/approve`, so the bot's own checks and audit apply. Strategy changes are new
    config versions; enabling one first shows whether it passed testing on that symbol.
  - It cannot change risk limits, max spreads, credentials or live trading (dashboard and `.env` only).
  - `/new` starts a fresh conversation; without a key the bot answers commands only.

## Reliability and monitoring

- **Lost order results.** If the MT5 bridge fails while an order is sent (an rpyc timeout after the broker filled
  it) or the journal write after a fill fails, the signal shows `unknown`; when the link is back the reconciler finds
  the position by the signal id in its order comment and **adopts** it into the journal (Telegram: "Trade adopted").
  Only positions it cannot match still switch the bot to Off. A failed `order_send` is never retried blindly.
- **One faulty strategy** raising an error on a candle costs only that strategy/pair: after 3 in a row it is
  switched off (Telegram tells you; switch it back on on Strategies → Monitor), the other pairs keep trading.
- **Redis or Postgres outages** switch the bot to Off at once, as before, unless you set `infra_grace_seconds` in
  the risk config (Risk & limits → Execution; 0 by default, at most 600): then the mode is kept that long with no new entries,
  then Off. Trade-off: while Redis is down neither the dashboard nor Telegram can send `/stop` (open trades keep their
  broker-side SL/TP).
- **News calendar.** A failing feed no longer empties the calendar after a restart (the archived week is read
  back). After 12 h without a feed answer the bot warns once (Telegram, dashboard, `/news`); it keeps trading.
- **Telegram never misses an event** while its container restarts: events are kept in a Redis stream and sent when it
  is back (approval requests whose window has passed and old plans are dropped). An alert that could not be sent
  for a passing reason (the network, a flood wait) stays unread and is tried again, up to five times (FR-54). A
  command answered after its timeout gets a "Late answer" message in the chat that asked, instead of a silent "no
  answer".
- **Open-trade management matches the lab** (FR-56). When you switch a `management` rule on (break-even, trailing,
  stale exit: all off by default), the live bot applies it once per closed M1 bar, with the strategy's own ATR
  period, through the same code the backtester and the paper trades use. A stop-out after the stop was moved is
  recorded as `be` or `trail`, as in the lab, so the Analytics exit breakdown compares live with backtest.
  `management.min_step_r` (optional) keeps a trailing stop from being re-sent to the broker for every small step.
- **The other bots are watched too** (FR-56): the administrator's chat is told when a client's bot or the signal
  engine stops answering and when it is back, and gets a copy of their errors and fall-backs to Off.
- **What the conversation costs** (FR-56): the daily summary shows the assistant's answers, tokens and cost for the
  day. `ASSISTANT_DAILY_USD_CAP` (0 = no cap) and `ASSISTANT_MAX_PER_MINUTE` in `.env` limit it; commands never
  depend on them.
- **A close that fails is not hammered** (FR-54): a time exit that is due while the market is closed waits for the
  open; a close the broker refuses is tried again after 1, 2, 5, 15, 30 and then every 60 seconds, with one error
  row and one Telegram alert per episode. Stop-and-close and Close all are always sent at once.
- **Dead-man's switch** (optional): `HEALTHCHECK_URL` in `.env` (see `.env.example`); an outside service warns you
  when the Mac or VPS is down entirely.
- **Less bridge load.** The loop reads positions and server time once per step and bars only when a candle can have
  closed: an idle step costs 5-6 MT5 calls instead of 11-16 (a test keeps it that way).
- **Live trades the way the lab tested them (FR-46).** A pair whose spread stays above its cap for
  `spread_breach_seconds` is **paused on its own** (Telegram tells you; it resumes by itself when the spread is back)
  instead of switching the whole bot to Off; only when every traded pair is paused does the bot fall back to Off.
  A candle that closed while the bot was restarting is still evaluated when its close is at most
  `CANDLE_CATCH_UP_S` (120 s) old; older ones count as **missed candles** on the Live state. Each trade records its
  send-to-fill time, order attempts, exit slippage and how far it went for and against the entry (MFE/MAE, in R):
  Analytics → "Costs and execution", and `scripts/export_execution.py` writes them to
  `research/data/live_execution.csv` for the lab's slippage model. Settings you may change (Risk & limits and
  Instruments, all default to today's behaviour): `symbols.<PAIR>.deviation_points` (null = half the spread cap,
  at least 10), `rollover_utc: auto` (the time exits follow the broker's server midnight, daylight saving included),
  `trading_day: broker` (the daily loss limit and the trades-per-day counts run from rollover to rollover), and
  `trades_per_day_scope: strategy_pair` (every rule strategy gets its own trades per pair per day, as its backtest
  assumed).

## Performance reports (PDF)

- **After every bot run**: when the bot stops, it writes `reports/sessions/session_<start>_<end>.pdf` and Telegram
  sends the same report.
- **Daily**: Telegram sends the daily summary with a PDF of the day.
- **On demand**: `/report 30` in Telegram, or Analytics → "PDF report" on the dashboard.
- **After every research run**: `reports/research/research_<timestamp>.pdf`, the latest also at
  `docs/research-report.pdf`.

Each report has the summary metrics, equity and drawdown, the R distribution, breakdowns by strategy, symbol,
session and weekday, the trade list, and (for live reports) the paper trades from Watch mode and the signal log.

Keep in mind (macOS):

- MT5 must be open and logged in, and the Mac on and on power, during the trading window (XAUUSD: 08:00-16:00
  London time). The bot holds a `caffeinate -dis` assertion while it runs.
- Quitting MT5 kills every Wine process, including the bridge; the supervisor restarts the bridge once MT5 is back.
- Docker Desktop should start at login (Docker Desktop → Settings → General) so the database is there for the bot.

### Auto-start at login (optional)

`scripts/start.sh` runs everything until you log out or restart the Mac. To have macOS start it at login with
launchd (`ops/launchd/`), macOS must let background jobs read this folder: the project is in `~/Documents`, which
privacy protection hides from launchd jobs ("Operation not permitted" in `logs/bot.err.log`). Either:

- System Settings → Privacy & Security → Full Disk Access → `+` → add `/bin/bash` (press Cmd+Shift+G and type the
  path), then run `ops/launchd/install.sh install all`; or
- move the project out of `~/Documents` (e.g. `~/trading-bot`), recreate `.venv` there, and install the agents.

Only one of the supervisor and the launchd agents should run; `scripts/stop.sh` stops both.

Moving the project folder keeps the database because `COMPOSE_PROJECT_NAME=trading_bot` in `.env` fixes the volume
name (`trading_bot_pgdata`): run `scripts/stop.sh --all`, make sure `.env` has that key (`scripts/start.sh` adds it),
move the folder, recreate `.venv` (`pip install -e '.[bridge,api,dashboard,telegram,research,dev]'`), then
`scripts/start.sh` (and `ops/launchd/install.sh install all` if you want launchd).

## Deploy to Contabo (always-on hosting)

[docs/deploy-contabo.md](docs/deploy-contabo.md) is the step-by-step guide: a Linux services server (Postgres,
Redis, API, dashboard over HTTPS, Telegram, nightly backups) and a Windows trading node (MT5 + the bot), joined by a
WireGuard tunnel. The files are in `deploy/contabo/` (`linux/setup.sh`, `linux/services.sh`, `windows/setup-node.ps1`,
`mac/export-db.sh` to move this Mac's database). Never run the Mac bot and the Contabo bot on the same MT5 account.

## Windows VPS (PRD Phase 9 preparation)

The same code runs on a Windows VPS with `MT5_BRIDGE=native` (in-process MetaTrader5, no Wine bridge):
[docs/vps-windows.md](docs/vps-windows.md) is the runbook and `scripts/windows/*.ps1` the start/stop/status
scripts. They were written on this Mac and not yet run on Windows; the Phase 2 checks (connection, read-only order
check, owner-run smoke trade) must be repeated there before any trading mode.

## Multi-client product (in progress, PRD FR-25 to FR-31)

The bot is being turned into a hosted product: one central **signal engine** publishes signals, and each client's
MT5 account runs its own **executor** (own terminal, mode, size and limits); the owner manages users and accounts
from the dashboard. Decided 2026-10-30: everything on one Linux server, terminals under Wine (PRD Phase 10).

Done (phase A, tested on the mock adapter): per-account database rows and Redis names, the published signal feed,
the signal engine (`bot/signal_engine.py`) and feed-driven executors (`bot/feed.py`), chosen by `ROLE` in `.env`:

| `ROLE` | Process | Account |
|---|---|---|
| `single` (default) | today's bot: strategies + execution | 1 (the owner; unchanged `bot:` Redis names) |
| `signal` | central signal engine: Watch publishes, Off stops; never trades | none |
| `executor` | trades published signals in its own mode | `ACCOUNT_ID` (must be `active`, its user too) |

Done (phase B, 2026-10-30, tested on the mock adapter):

- **Logins with 2FA** (`api/routes/session.py`, `api/mfa.py`): password, then a code from an authenticator app;
  the first login sets it up (QR code) and shows 10 one-time recovery codes. 5 wrong tries lock a login for 15 min.
  Lost phone: a recovery code, the admin's "Reset 2FA", or for the owner `.venv/bin/python -m api.auth reset-2fa`.
- **Users** (People → Users, FR-51): KPIs, an invite form (an administrator invite needs a confirmation; the link
  is one-time, 7 days, to send yourself), the users table, and one person's panel: their badges and accounts (each
  with Manage), then tabs *Access* (name, access end date: ending it today asks first), *Login & security* (new
  invite link, which also resets a forgotten password; reset 2FA; clear a login locked by 5 wrong attempts; unlink
  Telegram), *Role* (client or administrator, confirmed, never your own), *Activity* (their logins, failed logins,
  2FA, invites, Telegram and account changes) and *Suspend / withdraw* (suspend, never yourself; activate, with
  their accounts if you want; restore a never-accepted invitee with a fresh link; withdraw an invite nobody
  accepted). The invite page shows the login it sets up; a link whose access already ended stays unused.
- **Accounts** (People → Accounts): clients connect their Exness MT5 account on **My account → MT5 account**; it
  waits as pending until you activate it (the client hears it on Telegram). Edit opens an account: *Status & risk*
  (activate, suspend, risk % never above yours), *Live trading* (off by default, confirmed each way; its executor
  also needs `ALLOW_LIVE=true` in its own environment) and *MT5* (rename, replace a client's MT5 password, open
  its user). The sidebar's account picker shows any account's Live, Signals, Journal and Analytics. To run one
  client account on this Mac's single terminal by hand: [docs/mac-client-account.md](docs/mac-client-account.md).
- **MT5 passwords** are sealed to the trading node's key (`bot/sealed.py`); the API can seal, never read them back.
- **Telegram per user** (`bot/telegram_clients.py`): a client links their chat with a code from My account → Telegram and
  gets their accounts' events and Yes/No approvals; your chat is unchanged.
- **Dashboard areas (FR-40, FR-51)**: you are the **Administrator** (never "owner" in what users read): Overview,
  Trading, Strategies, Risk, People, System and My account (above). Clients get Live, Signals, Journal, Analytics and
  My account (Trading, MT5 account, Telegram, Security); a new client sees only My account until they connect an
  account. Logging out forgets everything the browser tab held.
- **Instruments for clients (FR-39)**: Risk → Instruments lists every pair with its spread cap and order deviation
  (saved as a new risk version), its strategies, and the pairs offered to client accounts (a versioned list; nothing
  until you save one). A client account trades only offered pairs. Set a pair's spread cap there first, or every
  order on it is blocked.
- **No crypto (FR-42)**: the bot does not trade BTCUSD, ETHUSD, LTCUSD, XRPUSD or any other crypto pair, on any
  account. They are left out of every pair list (even when `WATCHLIST` or an older strategy version names them) and
  every order path refuses them. A crypto trade still open closes at its SL, TP or time exit. The one exception
  (FR-52, your decision of 2026-11-07): a scalping strategy on BTCUSD, on your account, when you switch it on.
- **Lab verdicts (FR-45)**: Strategies shows, beside each live strategy and pair, whether it held up in the lab (✅) or
  not (❌), with its walk-forward trades and R. Refresh it after a lab run with
  `.venv/bin/python -m research.lab_verdicts` (a new main lab run writes `config/lab/main.json` itself).
- **Scalping on Gold (FR-43)**: a separate M5 strategy (`scalp_reversion`) that fades Bollinger-band extremes on
  XAUUSD for a small target and closes within about 90 minutes. It is off until you press *Turn scalping on* on
  Strategies -> Scalping on Gold (a confirm step, a new config version). It then trades like every strategy, only in
  Approve or Auto. Its trades per pair per day are your own setting (Administration -> Instruments, "Scalping"),
  counted apart from the other strategies and the AI. At the minimum lot a gold stop of about $5 risks about $5, so
  on a small account each scalp can risk far more than the risk per trade (`min_lot_max_risk_pct` decides). The lab
  test and its verdict, also shown on the card:

  ```
  .venv/bin/python -u -m research.run_research --symbols XAUUSD --strategies scalp_reversion --tag scalp \
      --trades-per-day 6 --data-end 2026-10-16T20:58:00+00:00 --results-out research/reports/lab_results_scalp.parquet
  ```
- **Scalping on BTCUSD (FR-52)**: the one crypto exception, off until you switch it on. Two engines, each its own
  card on Strategies and its own `/scalp` option: the band fade ported to BTCUSD (`scalp_reversion`, all hours by
  default, the lab's chosen settings) and a US-open range breakout (`scalp_breakout`: the first M5 close beyond the
  13:30-14:00 UTC range, stop at the other side, 1.5R, out by 20:00 UTC or after 3 hours; it skips narrow ranges
  and wide spreads). BTCUSD trades any hour, weekends included; long positions pay swap every night; the spread is
  about $20, so stops stay wide (no entry while the spread is over a quarter of the stop). Both count with the
  scalps per pair per day. Switch from Strategies (a confirm step) or Telegram: `/scalp` shows every option with its
  lab verdict, `/scalp btc fade on`, `/scalp btc breakout on`, `/scalp gold off` ask for a Confirm button. Only
  your account trades it: client accounts never get a crypto pair. The pair needs a spread cap in the risk config
  (yours: `BTCUSD max_spread_points`). The lab test, whose verdicts the cards and `/scalp` show:

  ```
  .venv/bin/python -u -m research.run_research --symbols BTCUSD --strategies scalp_reversion,scalp_breakout \
      --tag scalp_btc --trades-per-day 6 --data-end 2026-10-16T20:58:00+00:00 \
      --results-out research/reports/lab_results_scalp_btc.parquet
  ```
- **AI scanner for clients** (owner decision 2026-10-31; retired with all AI trading on 2026-11-03, FR-44): a client switches it for their own account with `/ai on|off`
  in their chat or the Live page's AI scanner tab (off after every restart of their bot). Your hourly scan serves
  every account whose scanner is on (one AI read per pair for all): in Auto their ideas on the pairs and grades you
  let the AI trade by itself (Administration → Instruments) trade by themselves within their own limits, other
  ideas ask Yes/No as a normal approval
  (dashboard and their Telegram) or are paper-tracked. The scan needs your Telegram service with `OPENROUTER_API_KEY`
  and, while your own bot is stopped, the central signal engine for the analysis.
- **Executors stop themselves** within a minute when their account or user is suspended or access ended.

New `.env` keys (`.venv/bin/python scripts/init_env.py` adds them; it generates `AUTH_ENC_KEY`):

| Key | What |
|---|---|
| `AUTH_ENC_KEY` | encrypts 2FA secrets; **never change it** once anyone set up 2FA. Without it, login answers 503 |
| `PUBLIC_URL` | the dashboard's address, used in invite links |
| `NODE_PUBLIC_KEY` | from `.venv/bin/python scripts/node_keys.py` (keeps the private key in `~/.trading_bot/`) |
| `TELEGRAM_BOT_USERNAME` | optional: the Telegram service publishes the bot's name at its start; client dashboards show a t.me link and a QR code to scan |
| `TELEGRAM_ADMIN_IDS` | optional: the Telegram user ids that may control the bot from the admin chat, comma-separated (`/whoami` shows an id). Empty: you in a private chat; in a group, that group's Telegram admins |
| `ASSISTANT_DAILY_USD_CAP`, `ASSISTANT_MAX_PER_MINUTE` | optional: a daily cost cap for the Telegram conversation (0 = none) and how many plain messages a chat gets answered per minute (10). Commands never depend on them |

The schema moved to migration 0004 (users' link codes, sealed passwords, 2FA). The API container applies it on start;
on this Mac you can also run `.venv/bin/alembic upgrade head`. Next: the Linux node agent that starts one Wine
terminal + executor per active account (phase C), then the one-server deployment (D).

## Study book: Neketrader guide to Forex

`docs/Neketrader-guide-to-Forex.pdf` (about 175 pages, 43 chapters) is a self-contained course for an independent
trader: market basics, MetaTrader 5, fundamentals, technicals, risk, four trading styles, five strategies with exact
rules, real trades and per-year test results, trade management, testing, a trading plan, psychology and a complete
trading day. By design it never mentions this bot (`tests/test_book.py` enforces that). The text lives in
`book/chapters/*.md`; figures and tables are generated by `book/figures.py` and `book/tables.py`, and the teaching-only
strategies (trend pullback, range reversal) in `book/strategies.py` are not used for trading. Rebuild it after new
data or a new research run (a few minutes on first run, backtests are cached in `book/.cache`; it reads only
`research/data` and `research/reports`, never MT5):

    .venv/bin/python -m book.build

## Optional checks

Read-only connection check (balance, symbol names, specs):

```bash
.venv/bin/python scripts/check_connection.py
```

Read-only order check (the terminal validates a minimum-size request and reports margin; nothing is sent). This is
the only trade-family call a Claude session may run; `--attach-only` never logs in, it attaches to the terminal:

```bash
.venv/bin/python scripts/check_connection.py --attach-only --order-check EURUSD
```

PRD Phase 2 gate, run by you: opens and closes one minimum-size **demo** trade, then watches reconnects while you quit
and reopen MT5:

```bash
.venv/bin/python scripts/smoke_trade.py --symbol EURUSD
```

## Research again (new data or new ideas)

```bash
.venv/bin/python -m research.export_history --symbols XAUUSD,GBPUSD --start 2023-01-01 --timeframes M1,M5
```

```bash
.venv/bin/python -u -m research.run_research --symbols XAUUSD,GBPUSD --write-config --save-db
```

Engines compared by the lab (all share the live bot's sizing, risk guards and exit code):

| Engine | Idea | Timeframe |
|---|---|---|
| `order_block` | last opposite candle before an impulse that breaks structure; first return to it | M15 |
| `supply_demand` | base of small candles + explosive leg-out; first return to the fresh zone | M15 |
| `session_breakout` | close beyond the Asian range (00:00-07:00 UTC) in the London morning | M15 |
| `quiet_range` | fade the edges of the quietest hour's range (the PRD baseline) | M5 |

- The export is read-only. MT5's "Max bars in chart" (100,000 by default) caps how far back the terminal serves
  history; raise it in Tools → Options → Charts for multi-year exports.
- `run_research` backtests every grid combination (`research/grids.py`), walk-forward tests each engine (12 m train /
  3 m test), chooses the engine per symbol on out-of-sample results only, checks the last 12 months (holdout) as
  validation, runs Monte Carlo and spread stress, and writes the PDF. Every backtest is cached in
  `research/reports/lab_results.parquet`; `--from-results <file>` re-runs the analysis from the cache in seconds, so
  decide on writing after reading the PDF. `--write-config` enables ONLY the symbols that pass (the other engines get
  `symbols: []`), writes their per-symbol overrides and max spreads (never the limits, which are yours); `--save-db`
  saves them as new config versions (your dashboard-edited limits survive), one FR-23 baseline run per live engine,
  and tells the running bot to reload. `--quick` is a plumbing check (2 combinations) that touches nothing.
  `research/holdout_looks.json` counts how often each holdout has been evaluated (every analysis, cached re-runs
  included): after the first look it is validation, not out-of-sample.
- **How much is luck (FR-47).** The deployed setting is the *stability pick*: positive in most walk-forward test
  windows, with its grid neighbours agreeing, not the in-sample best (shown beside it). Each strategy-pair gets a
  t-stat and a bootstrap interval of its out-of-sample average R, the result with the spread 1.5x wider, with the
  historical news blackout, by market regime, and a "best-of-N" p: how often the best of all the settings tried
  with no edge would look as good. The verdict grades a positive result (too few trades / not better than chance /
  weak evidence / holds up) and the Strategies page shows it with the t-stat. Run
  `.venv/bin/python -m research.news_history` once to write the scheduled high-impact releases (NFP, FOMC, ECB,
  BoE; approximate) the lab filters with, and `scripts/export_execution.py` after live trading so the lab uses the
  broker's measured slippage.
- **Exit study (FR-48)**: `.venv/bin/python -u -m research.exits --workers 8` backtests the profiles' settings with
  a partial take-profit (`management.partial_tp_r`), a stale exit (`management.stale_after_bars`), structure /
  previous-day targets (`exit.tp: structure`, `tp: prev_day`) and a volatility band (`vol_band`), adopting a
  variant only by the refine lab's rule; `docs/exit-report.md`, `--write` applies the adopted exits to the
  profiles. A new H1 trend family, `trend_pullback`, is off until its lab run passes a symbol:
  `--strategies trend_pullback --tag trend`.
- **Brakes (FR-49)**, Risk & limits → Brakes, all off until you set them: a weekly loss limit, a cap
  on the risk open at once, the currency cap, pauses per strategy and pair (N losses in a row, R lost today) and
  the drift auto-pause (a live pair significantly below its backtest switches itself off). The Live page's
  "Fidelity" line (FR-50) shows missed candles, MT5 disconnects today and pairs paused for spread.
- Enabling symbols by hand: `scripts/enable_strategy.py order_block XAUUSD --from-yaml --max-spread XAUUSD=300`
  (a newly enabled symbol needs a max spread, your value; `--from-yaml` copies the lab's overrides).
- News: the live bot uses Forex Factory's weekly calendar and archives every week it fetches to
  `research/data/news/forexfactory.csv`, which future backtests can use.
- Refine lab (`.venv/bin/python -u -m research.refine --workers 12`, about an hour): tests trade management
  (break-even / trailing, `management.*` on every engine, simulated identically in backtests, paper trades and
  live) and the bigger-trend filter (`htf_trend: h1 | h4`) on the profiles' settings, adopts a variant only by its
  fixed rule (sum R and PF up, >= 60% of settings better, every year better, drawdown at most 20% worse), measures
  the currency exposure cap on the portfolio and rewrites `config/profiles/*.yaml` (previous kept as `*_v1.yaml`).
  Report: `docs/refine-report.md`. Apply with `scripts/set_profile.py active`.
- AI replay (`.venv/bin/python -u -m research.ai_replay --n 400 --max-usd 10`): the scanner's model, prompt and
  chart on 400 past moments (dates hidden from the model), each idea traded with the live exits and compared with
  its mirror trade; stops at the spending cap; continues where it stopped when run again. Report:
  `docs/ai-replay-report.md`.
- Currency exposure cap: `max_same_currency_direction` in the risk config (Settings; null = off). EURUSD sell +
  GBPUSD sell are both long USD: with 1, the second is refused.
- `research.run_backtest --synthetic --risk-pct 1.0` is a plumbing check on synthetic data (numbers mean nothing).

## Try everything without MT5

```bash
MT5_BRIDGE=mock MOCK_SPEED=60 MOCK_START=21:45 .venv/bin/python -m bot.main
```

`MT5_BRIDGE=mock` replays a synthetic market at 60x speed; use a separate database if you do this next to the real
setup.

## Development

```bash
.venv/bin/pytest
```

```bash
.venv/bin/ruff check .
```

GitHub Actions (`.github/workflows/ci.yml`) runs both on every push, installing the versions pinned in
`constraints.txt` (the Docker image uses them too). After upgrading packages and passing the tests, regenerate it:

```bash
(grep '^#' constraints.txt; .venv/bin/pip freeze --exclude-editable | grep -v '^trading-bot') > constraints.new && mv constraints.new constraints.txt
```

| Path | What |
|---|---|
| `bot/adapters/` | `mock` (replay broker), `mt5_api` (rpyc bridge + native), `ea_files` stub. Only place MT5 is imported |
| `bot/mt5_client.py` | Connection + backoff, demo guard, symbol suffix resolver, serialized and logged calls (FR-1 to FR-3) |
| `bot/strategies/` | Plug-in interface + `quiet_range` (FR-4) |
| `bot/risk.py` | Sizing (rounds down) and limits (FR-8 to FR-10); shared with the backtester |
| `bot/orders.py` | SL/TP mandatory, filling fallback, bounded retries, break-even/trailing (FR-11 to FR-13) |
| `bot/modes.py` | Off/Watch/Approve/Auto, boots Off, audited (FR-5) |
| `bot/reconciler.py`, `bot/paper.py` | Broker vs DB reconciliation (FR-6); Watch-mode paper trades |
| `bot/engine.py`, `bot/main.py` | The loop: commands, heartbeat (FR-7), fallbacks, strategies, management; `engine_analysis.py` (analysis, plans) and `engine_ai.py` (AI ideas) are its mixins |
| `bot/bus.py` | Redis keys, commands, acks, events (FR-15) |
| `bot/alerts.py` | Telegram process (FR-24); `telegram_text.py` (texts, buttons), `telegram_events.py` (event relay), `telegram_schedule.py` (watchdog, briefing, AI scan, daily summary, drift) |
| `bot/analytics/` | Metrics shared with backtests; `scorecards.py`: drift per strategy/pair (FR-23), AI scorecard (FR-36) |
| `bot/liveness.py` | Heartbeat check used by `ops/supervise.sh` to restart a hung bot |
| `db/` | SQLAlchemy models, Alembic migrations, repository (FR-14) |
| `api/` | FastAPI: JWT login, REST, WebSocket, audit (FR-16 to FR-18) |
| `dashboard/` | Streamlit: Live, Analytics, Journal, Signals, Errors & modes, Settings, Backtest vs live (FR-19 to FR-23) |
| `research/` | Export, window ranking, event-driven backtester, walk-forward, Monte Carlo, stress, `run_research` |
| `scripts/` | `start/stop/status.sh`, `init_env.py`, `check_connection.py` (`--order-check`), `smoke_trade.py`, `enable_strategy.py`, `windows/*.ps1` |
| `bridge/`, `ops/` | Wine bridge install/start; `supervise.sh`; launchd agents and their wrappers |

The EA file bridge (`bridge/ea/README.md`) is a documented fallback only; the rpyc bridge works on this Mac.
