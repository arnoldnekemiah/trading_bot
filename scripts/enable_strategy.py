"""Owner tool: choose which symbols a strategy trades, without the dashboard.

    .venv/bin/python scripts/enable_strategy.py order_block XAUUSD --max-spread XAUUSD=300 --from-yaml
    .venv/bin/python scripts/enable_strategy.py order_block XAUUSD GBPUSD
    .venv/bin/python scripts/enable_strategy.py order_block --off           # no symbols (engine off)
    .venv/bin/python scripts/enable_strategy.py order_block XAUUSD --add --from-lab   # keep the others, add gold

Saves the strategy config as a new version (never overwrites; audited as the owner via "cli") and asks the
running bot to reload it. It does not change the mode: the bot only trades in Approve/Auto, which you set.

A newly enabled symbol needs a max spread in the risk config, or the bot refuses Approve/Auto ("risk settings
not set"): give yours with --max-spread SYMBOL=POINTS (saved as a new risk config version; the research report
suggests a value per symbol). --from-yaml copies the per-symbol overrides that research/run_research.py wrote to
config/strategies/<strategy>.yaml for every listed symbol that has none in the database yet (overrides already
in the database win). --from-lab sets each listed symbol's settings to the ones the strategy lab chose for it
(research/reports/lab_summary.csv), replacing what the database has, and prints the lab's evidence. --add keeps the
strategy's current symbols and adds the listed ones.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.bus import Bus, Command, CommandType  # noqa: E402
from bot.config import get_settings, validate_config  # noqa: E402
from bot.strategy_admin import ConfigChangeRefused, lab_evidence, lab_overrides  # noqa: E402
from bot.strategy_admin import set_symbols as _set_symbols  # noqa: E402
from db.repo import Repo  # noqa: E402


def parse_spreads(items: list[str]) -> dict[str, float]:
    out: dict[str, float] = {}
    for item in items:
        sym, _, pts = item.partition("=")
        try:
            value = float(pts)
        except ValueError:
            raise SystemExit(f"--max-spread expects SYMBOL=POINTS, got {item!r}") from None
        if not sym.strip() or value <= 0:
            raise SystemExit(f"--max-spread expects SYMBOL=POINTS with POINTS > 0, got {item!r}")
        out[sym.strip().upper()] = value
    return out


LAB_SUMMARY = Path(__file__).resolve().parents[1] / "research" / "reports" / "lab_summary.csv"


def print_evidence(name: str, symbols: list[str], summary_csv: Path) -> str:
    """Print the lab's evidence and settings per symbol; returns the evidence for the config version's comment."""
    import csv

    with open(summary_csv, newline="") as f:
        params = {r["symbol"]: r["params"] for r in csv.DictReader(f) if r["strategy"] == name}
    lines = lab_evidence(name, symbols, summary_csv)
    for s in symbols:
        print(f"{name} {lines[s]}")
        print(f"  settings: {params[s]}")
    return "; ".join(lines[s] for s in symbols)


def set_symbols(repo: Repo, name: str, symbols: list[str], **kw) -> tuple[int, int | None]:
    """bot.strategy_admin.set_symbols for the command line: a refused change exits with its reason."""
    try:
        return _set_symbols(repo, name, symbols, **kw)
    except ConfigChangeRefused as e:
        raise SystemExit(str(e)) from None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("strategy")
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--off", action="store_true", help="remove every symbol (engine off)")
    ap.add_argument("--max-spread", action="append", default=[], metavar="SYMBOL=POINTS",
                    help="max spread for a symbol (your value), saved as a new risk config version")
    ap.add_argument("--from-yaml", action="store_true",
                    help="symbols without overrides in the DB take them from config/strategies/<strategy>.yaml")
    ap.add_argument("--from-lab", nargs="?", const=str(LAB_SUMMARY), default=None, metavar="LAB_SUMMARY_CSV",
                    help=f"the listed symbols get the lab's chosen settings (default {LAB_SUMMARY.name})")
    ap.add_argument("--add", action="store_true", help="keep the strategy's current symbols and add these")
    args = ap.parse_args()
    if not args.symbols and not args.off:
        ap.error("give symbols (e.g. XAUUSD) or --off")
    settings = get_settings()
    repo = Repo(settings.database_url)
    listed = [] if args.off else [s.upper() for s in args.symbols]
    current = list((repo.active_config(args.strategy) or (0, {}))[1].get("symbols") or [])
    symbols = list(dict.fromkeys([*current, *listed])) if args.add else listed
    caps = parse_spreads(args.max_spread)
    overrides, note = None, None
    if args.from_lab:
        try:
            overrides = lab_overrides(args.strategy, listed, Path(args.from_lab))
        except ConfigChangeRefused as e:
            raise SystemExit(str(e)) from None
        note = print_evidence(args.strategy, listed, Path(args.from_lab))
    version, risk_version = set_symbols(repo, args.strategy, symbols, max_spread=caps, from_yaml=args.from_yaml,
                                        overrides=overrides, config_dir=settings.config_dir, note=note)
    print(f"{args.strategy}: saved v{version} with symbols {symbols}")
    if risk_version is not None:
        print(f"risk: saved v{risk_version} with max spreads {caps}")
    risk = validate_config("risk", repo.active_config("risk")[1])
    unset = risk.missing(symbols)  # type: ignore[attr-defined]
    if unset:
        print("still unset in the risk config (the bot refuses Approve/Auto until you set them): " + ", ".join(unset))
    bus = Bus.from_url(settings.redis_url)
    if not bus.bot_online(settings.heartbeat_stale_s):
        print("bot is offline: it loads the new version when it starts")
        return
    ack = bus.send_command(Command(CommandType.RELOAD_CONFIG, {}, actor="owner", source="cli"), 15)
    print("bot:", ack.message if ack else "no answer (check scripts/status.sh)")
    print("Send /plan in Telegram to see the zones it is watching.")


if __name__ == "__main__":
    main()
