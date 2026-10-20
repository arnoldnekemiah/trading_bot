"""Phase 2 gate. OWNER-RUN ONLY: opens and closes ONE minimum-size trade on the Exness DEMO account, then
watches the connection so you can quit/reopen MT5 and see the client reconnect.

    .venv/bin/python scripts/smoke_trade.py --symbol EURUSD            # asks for confirmation
    .venv/bin/python scripts/smoke_trade.py --reconnect-test           # no trading, connection watch only

Refuses any account that is not DEMO, regardless of ALLOW_LIVE.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.adapters import make_adapter  # noqa: E402
from bot.bus import Bus  # noqa: E402
from bot.config import get_settings  # noqa: E402
from bot.domain import AccountTradeMode, Side, Signal  # noqa: E402
from bot.logging_setup import setup_logging  # noqa: E402
from bot.mt5_client import MT5Client  # noqa: E402
from bot.orders import OrderManager, probe_levels  # noqa: E402

SMOKE_MAGIC = 999001


def running_bot_notice(settings) -> str | None:
    """The bot shares the bridge's single terminal session: say so when it is running."""
    try:
        bus = Bus.from_url(settings.redis_url)
        if not bus.bot_online(settings.heartbeat_stale_s):
            return None
        mode = (bus.read_state() or {}).get("mode", "?")
    except Exception:
        return None
    return (f"Note: the bot is running (mode {mode}) on the same bridge session. It will report the smoke position "
            f"as 'manual' (not its magic). Do the quit/reopen reconnect watch with the bot in Off.")


def reconnect_watch(client: MT5Client, seconds: int) -> None:
    print(f"\nWatching the connection for {seconds}s: quit and reopen MT5 now to test reconnects.")
    end = time.time() + seconds
    while time.time() < end:
        if not client.healthy():
            print(f"{datetime.now():%H:%M:%S} connection lost -> reconnecting with backoff...")
            client.connect(attempts=None)
            print(f"{datetime.now():%H:%M:%S} reconnected: balance {client.account_info().balance}")
        time.sleep(2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="EURUSD")
    ap.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    ap.add_argument("--reconnect-test", action="store_true")
    ap.add_argument("--watch-seconds", type=int, default=180)
    args = ap.parse_args()

    settings = get_settings()
    setup_logging("smoke_trade", settings.log_dir)
    client = MT5Client(make_adapter(settings), allow_live=False)
    if not client.connect(attempts=3):
        print("Connection failed:", client.adapter.last_error())
        return 1
    acc = client.account
    if acc.trade_mode is not AccountTradeMode.DEMO:
        print("Refusing: not a demo account.")
        return 2
    print(f"Demo account {acc.login} on {acc.server}: balance {acc.balance} {acc.currency}")
    notice = running_bot_notice(settings)
    if notice:
        print(notice)

    if not args.reconnect_test:
        spec, tick = client.spec(args.symbol), client.tick(args.symbol)
        entry, sl, tp = probe_levels(spec, tick, Side.BUY)
        sig = Signal("smoke", args.symbol, Side.BUY, entry, sl, tp, "phase 2 smoke test", tick.time,
                     tick.time + timedelta(minutes=5), 0)
        print(f"About to BUY {spec.volume_min} {spec.name} @ ~{entry} SL {sig.sl} TP {sig.tp}, then close it.")
        if not args.yes and input("Type 'yes' to place this DEMO trade: ").strip().lower() != "yes":
            print("Cancelled.")
            return 0
        om = OrderManager(client)
        out = om.open(sig, spec.volume_min, SMOKE_MAGIC)
        print("open:", out)
        print(f"helper fallbacks (named-field retries): {getattr(client.adapter, 'fallbacks', 'n/a')}")
        if not out.ok:
            return 3
        time.sleep(3)
        (pos,) = [p for p in client.positions({SMOKE_MAGIC})]
        print(f"position {pos.ticket}: {pos.volume} @ {pos.price_open} sl {pos.sl} tp {pos.tp} profit {pos.profit}")
        out = om.close(pos)
        print("close:", out)
        deals = client.deals(datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC), position=pos.ticket)
        for d in deals:
            print(f"  deal {d.ticket} {d.entry.value} {d.side.value} {d.volume} @ {d.price} profit {d.profit} "
                  f"commission {d.commission} swap {d.swap}")
        if client.positions({SMOKE_MAGIC}):
            print("WARNING: position still open - close it in MT5")
            return 4
        print("Smoke trade OK.")
    reconnect_watch(client, args.watch_seconds)
    client.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
