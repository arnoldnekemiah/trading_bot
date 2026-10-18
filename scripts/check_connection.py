"""Phase 2 connection test. READ-ONLY: connects, prints account, terminal and symbol info, sends nothing.

    .venv/bin/python scripts/check_connection.py [--symbols EURUSD,GBPUSD,USDJPY,BTCUSD]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.adapters import make_adapter  # noqa: E402
from bot.config import get_settings  # noqa: E402
from bot.logging_setup import setup_logging  # noqa: E402
from bot.mt5_client import MT5Client  # noqa: E402
from bot.risk import spread_points  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="EURUSD,GBPUSD,USDJPY,BTCUSD")
    args = ap.parse_args()
    settings = get_settings()
    setup_logging("check_connection", settings.log_dir, level="WARNING")
    client = MT5Client(make_adapter(settings), allow_live=True)  # read-only check: report, don't refuse
    print(f"bridge: {settings.mt5_bridge} ({settings.mt5_bridge_host}:{settings.mt5_bridge_port})")
    if not client.connect(attempts=3):
        print("Connection failed:", client.adapter.last_error())
        return 1
    try:
        acc, term = client.account, client.terminal_info()
        print(f"Connected: {acc.login} on {acc.server} ({acc.trade_mode.value.upper()})")
        print(f"Balance: {acc.balance} {acc.currency}, equity {acc.equity}, leverage 1:{acc.leverage}")
        print(f"Algo Trading enabled in terminal: {term.trade_allowed}")
        if acc.trade_mode.value != "demo":
            print("WARNING: this is NOT a demo account. The bot will refuse to trade it unless ALLOW_LIVE=true.")
        offset = getattr(client.adapter, "offset_s", 0)
        print(f"Broker server time offset: {offset / 3600:+.1f} h from UTC")
        print("\nSymbols:")
        for base in args.symbols.split(","):
            base = base.strip()
            try:
                spec = client.spec(base)
                t = client.tick(base)
            except Exception as e:
                print(f"  {base:8s} NOT FOUND ({e})")
                continue
            print(f"  {base:8s} -> {spec.name:10s} {spec.category:6s} digits={spec.digits} "
                  f"vol {spec.volume_min}-{spec.volume_max} step {spec.volume_step} "
                  f"tick value {spec.tick_value:.4f} stops_level {spec.stops_level} filling {spec.filling_flags} "
                  f"bid {t.bid} ask {t.ask} spread {spread_points(t, spec):g} pts @ {t.time:%Y-%m-%d %H:%M:%S} UTC")
    finally:
        client.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
