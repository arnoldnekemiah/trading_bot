"""Owner changes to which symbols a strategy trades: used by scripts/enable_strategy.py and the Telegram assistant.

Every change is a new config version (never an overwrite) with an audit entry; the running bot picks it up on
RELOAD_CONFIG. Nothing here changes the mode or places orders.
"""

from __future__ import annotations

import copy
from pathlib import Path

from bot.config import CONFIG_MODELS, RiskConfig, load_risk_config, load_strategy_config, validate_config


class ConfigChangeRefused(ValueError):
    """The change was refused and nothing was saved (the message says why)."""


def strategy_names() -> list[str]:
    return sorted(set(CONFIG_MODELS) - {"risk"})


def lab_evidence(name: str, symbols: list[str], summary_csv: Path) -> dict[str, str]:
    """One line per symbol: the lab's walk-forward and holdout result for `name` and whether it holds up."""
    import csv

    with open(summary_csv, newline="") as f:
        rows = {r["symbol"]: r for r in csv.DictReader(f) if r["strategy"] == name}
    out = {}
    for s in symbols:
        r = rows[s]
        oos, hold = float(r["oos_sum_r"] or 0), float(r["holdout_sum_r"] or 0)
        verdict = "holds up" if oos > 0 and hold > 0 else \
            "FAILED the holdout" if oos > 0 else "FAILED out of sample"
        out[s] = (f"{s}: lab walk-forward {r['oos_trades']} trades {oos:+g}R (PF {r['oos_pf_r']}), holdout "
                  f"{r['holdout_trades']} trades {hold:+g}R -> {verdict}")
    return out


def lab_overrides(name: str, symbols: list[str], summary_csv: Path) -> dict[str, dict]:
    """Per-symbol parameters the strategy lab chose (research/reports/lab_summary.csv `params`, the in-sample best
    of the walk-forward run), as config overrides. Refuses symbols the lab did not test with this strategy."""
    import csv
    import json

    if not summary_csv.exists():
        raise ConfigChangeRefused(f"{summary_csv} not found: run research/run_research.py first")
    with open(summary_csv, newline="") as f:
        rows = {r["symbol"]: r for r in csv.DictReader(f) if r["strategy"] == name}
    missing = [s for s in symbols if s not in rows]
    if missing:
        raise ConfigChangeRefused(f"the lab has no {name} result for {', '.join(missing)} in {summary_csv}")
    out = {}
    for s in symbols:
        nested: dict = {}
        for dotted, v in json.loads(rows[s]["params"]).items():
            cur = nested
            *path, leaf = dotted.split(".")
            for k in path:
                cur = cur.setdefault(k, {})
            cur[leaf] = v
        out[s] = nested
    return out


def set_symbols(repo, name: str, symbols: list[str], *, max_spread: dict[str, float] | None = None,
                from_yaml: bool = False, overrides: dict[str, dict] | None = None, config_dir: Path | None = None,
                actor: str = "owner", source: str = "cli", note: str | None = None) -> tuple[int, int | None]:
    """Save `name` with exactly `symbols` as a new version; overrides for removed symbols are dropped.
    `overrides` (e.g. from lab_overrides) replace the per-symbol settings of the symbols they name; `note` (e.g. the
    lab evidence) is kept in the version's comment, where the Telegram assistant reads it.

    Returns (strategy version, risk version or None). Refuses (ConfigChangeRefused), saving nothing, when a newly
    enabled symbol has no max spread in the active risk config and none is given in `max_spread`: that value is
    the owner's decision.
    """
    if name == "risk" or name not in CONFIG_MODELS:
        raise ConfigChangeRefused(f"unknown strategy {name!r}; choose from {strategy_names()}")
    _, data = repo.active_config(name)
    given = {k.upper(): v for k, v in (overrides or {}).items()}
    symbols = [s.upper() for s in symbols]
    new = [s for s in symbols if s not in set(data.get("symbols") or [])]
    overrides = {k: v for k, v in (data.get("overrides") or {}).items() if k in symbols}
    if from_yaml and symbols:
        yaml_overrides = load_strategy_config(name, config_dir).overrides
        for s in symbols:  # the lab's overrides for any listed symbol that has none in the DB yet
            if s not in overrides and s in yaml_overrides:
                overrides[s] = copy.deepcopy(yaml_overrides[s])
    for s, o in given.items():
        if s not in symbols:
            raise ConfigChangeRefused(f"overrides given for {s}, which is not in the symbols {symbols}")
        overrides[s] = copy.deepcopy(o)
    data = {**data, "symbols": symbols, "overrides": overrides}
    try:
        validate_config(name, data)
    except ValueError as e:
        raise ConfigChangeRefused(f"invalid {name} config: {e}") from None

    active = repo.active_config("risk")
    risk_data = copy.deepcopy(active[1]) if active else load_risk_config(config_dir).model_dump()
    risk: RiskConfig = validate_config("risk", risk_data)  # type: ignore[assignment]
    max_spread = {k.upper(): v for k, v in (max_spread or {}).items()}
    missing = [s for s in new if risk.symbol(s).max_spread_points is None and s not in max_spread]
    if missing:
        raise ConfigChangeRefused(
            "no max spread for " + ", ".join(f"symbols.{s}.max_spread_points" for s in missing)
            + ": the bot refuses Approve/Auto without one. The value is the owner's decision (the research report "
              "suggests one per symbol): pass --max-spread SYMBOL=POINTS, or set it on the dashboard.")
    risk_version = None
    if max_spread:
        risk_data.setdefault("symbols", {})
        for s, v in max_spread.items():
            risk_data["symbols"][s] = {**(risk_data["symbols"].get(s) or {}), "max_spread_points": v}
        validate_config("risk", risk_data)
        caps = ", ".join(f"{s}={v:g}" for s, v in max_spread.items())
        risk_version = repo.save_config("risk", risk_data, actor=actor,
                                        comment=f"max spread {caps} set by owner ({source})")
        repo.audit(actor, source, "config_max_spread", {"symbols": max_spread, "version": risk_version})
    comment = f"symbols set to {symbols or 'none'} ({source})" + (f"; {note}" if note else "")
    version = repo.save_config(name, data, actor=actor, comment=comment)
    repo.audit(actor, source, "config_symbols", {"strategy": name, "symbols": symbols, "version": version,
                                                 "overrides": sorted(overrides), "new_settings": sorted(given)})
    return version, risk_version
