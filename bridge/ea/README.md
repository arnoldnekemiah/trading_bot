# EA file bridge (fallback, not built yet)

Only needed if the rpyc bridge (`bridge/start_bridge.sh`) is unstable. Design:

- `FileBridge.mq5` runs on a chart in MT5 and polls `MQL5/Files/tradingbot/requests/*.json` every 100 ms.
- Each request (`{"id", "fn", "args"}`) is executed with the MQL5 equivalents of the calls in
  `bot/adapters/base.py` and answered in `responses/<id>.json`.
- `bot/adapters/ea_files.py` writes requests and waits for responses with a timeout.
- The adapter returns the same `bot.domain` types, so nothing else in the bot changes.
