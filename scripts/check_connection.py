"""Phase 2 connection test. READ-ONLY: connects, prints account, terminal and symbol info, sends nothing.

    .venv/bin/python scripts/check_connection.py [--symbols EURUSD,GBPUSD,USDJPY,BTCUSD]
    .venv/bin/python scripts/check_connection.py --attach-only --order-check EURUSD

--order-check SYMBOL builds a minimum-size BUY request and asks the terminal to CHECK it (MetaTrader5
order_check: margin and validity). That never places, modifies or closes anything; it is the one trade-family
call a Claude session may run (CLAUDE.md). The owner-run scripts/smoke_trade.py remains the real Phase 2 gate.
--attach-only blanks MT5_LOGIN/MT5_PASSWORD/MT5_SERVER, so the script only attaches to the logged-in terminal.

Exit codes with --order-check: 0 = the check passed, 2 = the terminal/server rejected the request (retcode
printed), 3 = the package returned no result (last_error printed), 4 = not a demo account.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import retcodes as rc  # noqa: E402
from bot.adapters import make_adapter  # noqa: E402
from bot.config import get_settings  # noqa: E402
from bot.domain import AccountTradeMode, OrderAction, OrderRequest, Side  # noqa: E402
from bot.logging_setup import setup_logging  # noqa: E402
from bot.mt5_client import MT5Client  # noqa: E402
from bot.orders import filling_order, probe_levels  # noqa: E402
from bot.risk import size_position, spread_points  # noqa: E402

PROBE_MAGIC = 999002


def order_check_probe(client: MT5Client, symbol: str) -> int:
    """order_check only (never order_send): validity, margin, order_calc_profit and helper fallbacks."""
    acc = client.account
    if acc is None or acc.trade_mode is not AccountTradeMode.DEMO:
        print("Refusing --order-check: not a demo account.")
        return 4
    spec, tick = client.spec(symbol), client.tick(symbol)
    entry, sl, tp = probe_levels(spec, tick, Side.BUY)
    print(f"\norder_check (nothing is sent): BUY {spec.volume_min} {spec.name} @ {entry} sl {sl} tp {tp}")
    res = None
    for filling in filling_order(spec):
        req = OrderRequest(OrderAction.OPEN, symbol, Side.BUY, spec.volume_min, entry, sl, tp, PROBE_MAGIC,
                           "probe:check", 10, filling)
        res = client.order_check(req)
        if res.retcode != rc.INVALID_FILL:
            break
        print(f"  filling {filling.value} not supported, trying the next")
    assert res is not None
    print(f"  retcode {res.retcode} {rc.name(res.retcode)}: {res.comment or '-'}")
    for key in ("balance", "equity", "margin", "margin_free", "margin_level"):
        if key in res.raw:
            print(f"  {key}: {res.raw[key]}")
    lpl = client.loss_per_lot(symbol, Side.BUY.value, entry, sl)
    estimate = size_position(acc.equity, 1.0, entry, sl, spec).loss_per_lot
    print(f"  order_calc_profit loss per lot: {lpl} (tick-value estimate {estimate:.2f})")
    print(f"  helper fallbacks (named-field retries): {getattr(client.adapter, 'fallbacks', 'n/a')}")
    if res.retcode in (0, rc.DONE):
        print("order_check OK")
        return 0
    if res.retcode == rc.LOCAL_NO_RESULT:
        print(f"order_check returned no result: last_error={client.adapter.last_error()}")
        return 3
    print("order_check rejected by the terminal/server")
    return 2


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", default="EURUSD,GBPUSD,USDJPY,BTCUSD")
    ap.add_argument("--order-check", metavar="SYMBOL", help="also run a read-only order_check for this symbol")
    ap.add_argument("--attach-only", action="store_true", help="never log in: attach to the logged-in terminal")
    args = ap.parse_args()
    settings = get_settings()
    if args.attach_only:
        settings = settings.model_copy(update={"mt5_login": None, "mt5_password": None, "mt5_server": None})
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
        if args.order_check:
            return order_check_probe(client, args.order_check.strip().upper())
    finally:
        client.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
