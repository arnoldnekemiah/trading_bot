"""Owner tool: choose which symbols a strategy trades, without the dashboard.

    .venv/bin/python scripts/enable_strategy.py order_block XAUUSD          # trade order blocks on gold only
    .venv/bin/python scripts/enable_strategy.py order_block XAUUSD GBPUSD
    .venv/bin/python scripts/enable_strategy.py order_block --off           # no symbols (engine off)

Saves the strategy config as a new version (never overwrites; audited as the owner via "cli") and asks the
running bot to reload it. It does not change the mode: the bot only trades in Approve/Auto, which you set.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.bus import Bus, Command, CommandType  # noqa: E402
from bot.config import CONFIG_MODELS, get_settings, validate_config  # noqa: E402
from db.repo import Repo  # noqa: E402


def set_symbols(repo: Repo, name: str, symbols: list[str], actor: str = "owner") -> int:
    """Save `name` with exactly `symbols` as a new version; overrides for removed symbols are dropped."""
    if name == "risk" or name not in CONFIG_MODELS:
        raise SystemExit(f"unknown strategy {name!r}; choose from {sorted(set(CONFIG_MODELS) - {'risk'})}")
    _, data = repo.active_config(name)
    symbols = [s.upper() for s in symbols]
    data = {**data, "symbols": symbols,
            "overrides": {k: v for k, v in (data.get("overrides") or {}).items() if k in symbols}}
    validate_config(name, data)  # raises on an invalid config: nothing is saved
    version = repo.save_config(name, data, actor=actor, comment=f"symbols set to {symbols or 'none'} (cli)")
    repo.audit(actor, "cli", "config_symbols", {"strategy": name, "symbols": symbols, "version": version})
    return version


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("strategy")
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--off", action="store_true", help="remove every symbol (engine off)")
    args = ap.parse_args()
    if not args.symbols and not args.off:
        ap.error("give symbols (e.g. XAUUSD) or --off")
    settings = get_settings()
    repo = Repo(settings.database_url)
    version = set_symbols(repo, args.strategy, [] if args.off else args.symbols)
    print(f"{args.strategy}: saved v{version} with symbols {[] if args.off else [s.upper() for s in args.symbols]}")
    bus = Bus.from_url(settings.redis_url)
    if not bus.bot_online(settings.heartbeat_stale_s):
        print("bot is offline: it loads the new version when it starts")
        return
    ack = bus.send_command(Command(CommandType.RELOAD_CONFIG, {}, actor="owner", source="cli"), 15)
    print("bot:", ack.message if ack else "no answer (check scripts/status.sh)")
    print("Send /plan in Telegram to see the zones it is watching.")


if __name__ == "__main__":
    main()
