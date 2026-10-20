"""Owner tool: choose which symbols a strategy trades, without the dashboard.

    .venv/bin/python scripts/enable_strategy.py order_block XAUUSD --max-spread XAUUSD=300 --from-yaml
    .venv/bin/python scripts/enable_strategy.py order_block XAUUSD GBPUSD
    .venv/bin/python scripts/enable_strategy.py order_block --off           # no symbols (engine off)

Saves the strategy config as a new version (never overwrites; audited as the owner via "cli") and asks the
running bot to reload it. It does not change the mode: the bot only trades in Approve/Auto, which you set.

A newly enabled symbol needs a max spread in the risk config, or the bot refuses Approve/Auto ("risk settings
not set"): give yours with --max-spread SYMBOL=POINTS (saved as a new risk config version; the research report
suggests a value per symbol). --from-yaml copies the per-symbol overrides that research/run_research.py wrote to
config/strategies/<strategy>.yaml for every listed symbol that has none in the database yet (overrides already
in the database win).
"""

from __future__ import annotations

import argparse
import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.bus import Bus, Command, CommandType  # noqa: E402
from bot.config import (  # noqa: E402
    CONFIG_MODELS,
    RiskConfig,
    get_settings,
    load_risk_config,
    load_strategy_config,
    validate_config,
)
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


def set_symbols(repo: Repo, name: str, symbols: list[str], *, max_spread: dict[str, float] | None = None,
                from_yaml: bool = False, config_dir: Path | None = None,
                actor: str = "owner") -> tuple[int, int | None]:
    """Save `name` with exactly `symbols` as a new version; overrides for removed symbols are dropped.

    Returns (strategy version, risk version or None). Refuses, saving nothing, when a newly enabled symbol has no
    max spread in the active risk config and none is given in `max_spread`: that value is the owner's decision.
    """
    if name == "risk" or name not in CONFIG_MODELS:
        raise SystemExit(f"unknown strategy {name!r}; choose from {sorted(set(CONFIG_MODELS) - {'risk'})}")
    _, data = repo.active_config(name)
    symbols = [s.upper() for s in symbols]
    new = [s for s in symbols if s not in set(data.get("symbols") or [])]
    overrides = {k: v for k, v in (data.get("overrides") or {}).items() if k in symbols}
    if from_yaml and symbols:
        yaml_overrides = load_strategy_config(name, config_dir).overrides
        for s in symbols:  # the lab's overrides for any listed symbol that has none in the DB yet
            if s not in overrides and s in yaml_overrides:
                overrides[s] = copy.deepcopy(yaml_overrides[s])
    data = {**data, "symbols": symbols, "overrides": overrides}
    validate_config(name, data)  # raises on an invalid config: nothing is saved

    active = repo.active_config("risk")
    risk_data = copy.deepcopy(active[1]) if active else load_risk_config(config_dir).model_dump()
    risk: RiskConfig = validate_config("risk", risk_data)  # type: ignore[assignment]
    max_spread = {k.upper(): v for k, v in (max_spread or {}).items()}
    missing = [s for s in new if risk.symbol(s).max_spread_points is None and s not in max_spread]
    if missing:
        raise SystemExit("no max spread for " + ", ".join(f"symbols.{s}.max_spread_points" for s in missing)
                         + ": the bot refuses Approve/Auto without one. The value is the owner's decision (the "
                         "research report suggests one per symbol): pass --max-spread SYMBOL=POINTS.")
    risk_version = None
    if max_spread:
        risk_data.setdefault("symbols", {})
        for s, v in max_spread.items():
            risk_data["symbols"][s] = {**(risk_data["symbols"].get(s) or {}), "max_spread_points": v}
        validate_config("risk", risk_data)
        caps = ", ".join(f"{s}={v:g}" for s, v in max_spread.items())
        risk_version = repo.save_config("risk", risk_data, actor=actor, comment=f"max spread {caps} set by owner (cli)")
        repo.audit(actor, "cli", "config_max_spread", {"symbols": max_spread, "version": risk_version})
    version = repo.save_config(name, data, actor=actor, comment=f"symbols set to {symbols or 'none'} (cli)")
    repo.audit(actor, "cli", "config_symbols", {"strategy": name, "symbols": symbols, "version": version,
                                                "overrides": sorted(overrides)})
    return version, risk_version


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("strategy")
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--off", action="store_true", help="remove every symbol (engine off)")
    ap.add_argument("--max-spread", action="append", default=[], metavar="SYMBOL=POINTS",
                    help="max spread for a symbol (your value), saved as a new risk config version")
    ap.add_argument("--from-yaml", action="store_true",
                    help="symbols without overrides in the DB take them from config/strategies/<strategy>.yaml")
    args = ap.parse_args()
    if not args.symbols and not args.off:
        ap.error("give symbols (e.g. XAUUSD) or --off")
    settings = get_settings()
    repo = Repo(settings.database_url)
    symbols = [] if args.off else [s.upper() for s in args.symbols]
    caps = parse_spreads(args.max_spread)
    version, risk_version = set_symbols(repo, args.strategy, symbols, max_spread=caps, from_yaml=args.from_yaml,
                                        config_dir=settings.config_dir)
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
