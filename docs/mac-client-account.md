# Running one client account on this Mac (owner-run)

The Mac has ONE MT5 terminal. While it is logged in to a client's account, that account's bot runs here and yours
does not. The Linux node agent (`docs/deploy-linux-node.md` on branch `claude/inspiring-goldberg-2310f6`) is the way to
run several accounts at once; this page is for testing one client account by hand. You run every step: Claude
sessions start no trading processes.

What protects the accounts:

- `ALLOW_LIVE=true` in `.env` (owner decision 2026-10-31) lets bots reach real accounts. Your own bot trades only
  the MT5 login in `.env` (`MT5_LOGIN`): on another login it refuses every order and falls back to Off.
- A client executor only attaches to the terminal: it never logs it in (it ignores `MT5_LOGIN` in `.env`), refuses a
  terminal on another MT5 login at connect, and refuses every order if the terminal is switched to another login
  while it runs.
- A live account also needs **Allow live trading** on that account (Administration -> Accounts). Withdrawing it puts the
  running executor Off within a minute and refuses every live order.
- The executor boots in Off; the client (or you) chooses the mode on the Live page.

## 1. Once: the new code and the account's live switch

`ALLOW_LIVE=true` in `.env` (without it, start each command below with `ALLOW_LIVE=true`), then:

```bash
docker compose up -d --build api dashboard telegram
```

Dashboard -> Administration -> Accounts -> Change an account -> pick the client's account -> Live trading -> tick
"I understand: real money on the client's account" -> **Allow live trading**.

Dashboard -> Administration -> Instruments: choose the pairs **offered to client accounts** and save (and a spread
cap for every pair you offer). A client account trades nothing until this list exists; the client then picks their AI
pairs among them in Settings -> Trading.

## 2. Stop your own bot and start the bridge alone

MT5 stays logged in to the client's account (File -> Login to Trade Account).

```bash
scripts/stop.sh
```

In a Terminal tab of its own (it stays in the foreground):

```bash
ops/run_bridge.sh
```

## 3. The signal engine (publishes signals, never trades)

In a second tab:

```bash
ROLE=signal MT5_LOGIN= MT5_PASSWORD= MT5_SERVER= .venv/bin/python -m bot.main
```

The blank `MT5_*` keep it from logging the terminal back in to your account. It boots in Off (publishes nothing);
switch it to Watch (publishing) once:

```bash
.venv/bin/python -c "from bot.bus import Bus, Command, CommandType; from bot.config import get_settings; print(Bus.from_url(get_settings().redis_url, namespace='central').send_command(Command(CommandType.SET_MODE, {'mode': 'watch', 'reason': 'publish for client executors'}, actor='owner', source='cli')))"
```

## 4. The client's executor

In a third tab (account 2 here; use the account's number from Administration -> Accounts):

```bash
ROLE=executor ACCOUNT_ID=2 .venv/bin/python -m bot.main
```

Its log should say `connected via mt5linux to <client login> ... (real)`. It refuses to start while the terminal is on
another login ("terminal is logged in to ..., not ...") and when live trading is not allowed for the account
("refusing (live trading is not allowed for account 2: Administration -> Accounts -> Allow live trading ...)"): click it,
then restart the executor. The client's Live page then shows the bot online, in Off: choose Approve first
(Yes/No in the dashboard and the client's Telegram), Auto once you trust it.

Spread caps in `config/risk.yaml` were set on the demo account: a real account's spreads can differ, so signals may be
skipped for spread.

## 5. Back to your own bot

Ctrl+C the executor, the signal engine and the bridge (each goes Off; open positions keep their SL/TP at the
broker), log MT5 back in to your own account, then:

```bash
scripts/start.sh
```

While your bot is stopped the Telegram watchdog reports its heartbeat as stale: expected.
