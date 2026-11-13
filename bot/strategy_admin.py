"""Owner changes to which symbols a strategy trades: used by scripts/enable_strategy.py and the Telegram assistant.

Every change is a new config version (never an overwrite) with an audit entry; the running bot picks it up on
RELOAD_CONFIG. Nothing here changes the mode or places orders.
"""

from __future__ import annotations

import copy
from pathlib import Path

from bot.config import CONFIG_MODELS, RiskConfig, load_risk_config, load_strategy_config, validate_config
from bot.instruments import crypto_refused, is_crypto


class ConfigChangeRefused(ValueError):
    """The change was refused and nothing was saved (the message says why)."""


def strategy_names() -> list[str]:
    return sorted(set(CONFIG_MODELS) - {"risk"})


def active_or_seed(repo, name: str, config_dir: Path | None = None) -> tuple[int, dict]:
    """The active version of a strategy config, seeded from its repo YAML when it has none yet (a strategy added
    after the bot last started)."""
    return repo.active_config(name) or repo.seed_config(name, load_strategy_config(name, config_dir).model_dump())


MIN_OOS_TRADES = 25  # fewer walk-forward trades than this: no verdict on the edge, only "too few trades"
T_WEAK, T_HOLDS = 1.0, 1.64  # t-stat of the average R: below 1 noise; 1.64 the usual one-sided 5% bar
P_BEST_OF_N_MAX = 0.10  # best-of-N p-value above this: N settings tried explain the result (FR-47)

VERDICTS = ("holds up", "weak evidence", "not better than chance", "too few trades", "FAILED the holdout",
            "FAILED out of sample")


def lab_verdict(oos_sum_r: float | None, holdout_sum_r: float | None, *, oos_trades: int | None = None,
                t_stat: float | None = None, p_best_of_n: float | None = None,
                stressed_sum_r: float | None = None) -> str:
    """The lab's verdict on one strategy and pair, in the words the reports, the assistant and the dashboard all
    use (FR-45, FR-47). Walk-forward out of sample, then the holdout year decide the FAILED states; with the
    evidence (FR-47) a positive result is graded: "too few trades" (under MIN_OOS_TRADES), "not better than chance"
    (t-stat under T_WEAK), "weak evidence" (t-stat under T_HOLDS, a best-of-N p-value over P_BEST_OF_N_MAX, or a
    loss once the spread is 1.5x wider), else "holds up". Without a t-stat (older summaries) a positive result
    "holds up" as before."""
    oos, hold = float(oos_sum_r or 0), float(holdout_sum_r or 0)
    if oos <= 0:
        return "FAILED out of sample"
    if hold <= 0:
        return "FAILED the holdout"
    if oos_trades is not None and oos_trades < MIN_OOS_TRADES:
        return "too few trades"
    if t_stat is None:
        return "holds up"
    if t_stat < T_WEAK:
        return "not better than chance"
    weak = (t_stat < T_HOLDS or (p_best_of_n is not None and p_best_of_n > P_BEST_OF_N_MAX)
            or (stressed_sum_r is not None and stressed_sum_r <= 0))
    return "weak evidence" if weak else "holds up"


def lab_evidence(name: str, symbols: list[str], summary_csv: Path) -> dict[str, str]:
    """One line per symbol: the lab's walk-forward and holdout result for `name` and whether it holds up."""
    import csv

    with open(summary_csv, newline="") as f:
        rows = {r["symbol"]: r for r in csv.DictReader(f) if r["strategy"] == name}
    out = {}
    for s in symbols:
        r = rows[s]
        oos, hold = float(r["oos_sum_r"] or 0), float(r["holdout_sum_r"] or 0)
        verdict = lab_verdict(oos, hold)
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
    return {s: nest_params(json.loads(rows[s]["params"])) for s in symbols}


def nest_params(dotted: dict) -> dict:
    """{"exit.rr": 3.0, "confirm": "touch"} -> {"exit": {"rr": 3.0}, "confirm": "touch"} (config overrides)."""
    nested: dict = {}
    for key, v in dotted.items():
        cur = nested
        *path, leaf = key.split(".")
        for k in path:
            cur = cur.setdefault(k, {})
        cur[leaf] = v
    return nested


# A profile's `risk:` block may change how often the bot trades (FR-58), never how much it may lose or risk: these
# stay with the dashboard's Risk & limits (the owner's values). A key is refused when it is one of these or under one.
PROFILE_RISK_REFUSED = ("limits.risk_per_trade_pct", "limits.max_daily_loss_pct", "limits.max_drawdown_pct",
                        "max_weekly_loss_pct", "live_default_risk_pct", "min_lot_max_risk_pct", "drawdown_peak_since",
                        "max_open_risk_pct", "symbols", "version")


def load_profile(path: Path) -> dict:
    """A strategy profile (FR-37, written by research/profiles.py, or by hand): {name, description, strategies:
    {strategy: {symbol: {params, evidence}}}}, optionally `keep_others: true` (strategies it does not name keep
    their settings) and a `risk:` block of dotted risk-config keys (FR-58). Refuses unknown strategies and any
    `risk:` key that is a loss limit, a risk amount or a spread cap (PROFILE_RISK_REFUSED)."""
    import yaml

    if not path.exists():
        raise ConfigChangeRefused(f"{path} not found: run research/profiles.py first")
    data = yaml.safe_load(path.read_text()) or {}
    unknown = sorted(set(data.get("strategies") or {}) - set(strategy_names()))
    if unknown:
        raise ConfigChangeRefused(f"{path}: unknown strategies {unknown}")
    refused = [k for k in (data.get("risk") or {})
               if any(k == r or k.startswith(r + ".") for r in PROFILE_RISK_REFUSED)]
    if refused:
        raise ConfigChangeRefused(f"{path}: a profile may not change {', '.join(sorted(refused))}: loss limits, risk "
                                  "amounts and spread caps are set on the dashboard's Risk & limits page")
    return data


def profile_risk(repo, profile: dict) -> tuple[dict, dict] | None:
    """(the active risk config, the risk config with the profile's `risk:` block applied), both as plain data, or
    None when the profile has no `risk:` block. The result is validated: an invalid value refuses the profile."""
    block = profile.get("risk") or {}
    if not block:
        return None
    from bot.config import deep_merge

    active = repo.active_config("risk")
    # normalised as every save does (defaults filled in), so the comparison shows only real differences
    current = validate_config("risk", active[1]).model_dump() if active else load_risk_config().model_dump()
    current.pop("version", None)
    try:
        new = validate_config("risk", deep_merge(current, nest_params(block))).model_dump()
    except ValueError as e:
        raise ConfigChangeRefused(f"invalid risk settings in profile {profile.get('name')}: {e}") from None
    new.pop("version", None)
    return current, new


def _plan(profile: dict) -> dict[str, dict]:
    """strategy -> {symbol: {params, evidence}} that the profile sets. With `keep_others` only the strategies it
    names; without, every strategy (those it does not name get no instruments, as before). Crypto left out."""
    wanted = profile.get("strategies") or {}
    names = [n for n in strategy_names() if n in wanted] if profile.get("keep_others") else strategy_names()
    return {name: {s: v for s, v in (wanted.get(name) or {}).items() if not is_crypto(s)} for name in names}


def _flat(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in (d or {}).items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, key + "."))
        else:
            out[key] = v
    return out


def profile_changes(repo, profile: dict, config_dir: Path | None = None) -> list[str]:
    """What applying the profile would change, in plain lines, read from the active versions (the dry run's diff,
    FR-58): pairs added or removed, each changed setting per pair (current -> new; "default" when a pair has no
    value of its own), strategies left as they are or switched off, and each risk value. Saves nothing."""
    lines = []
    plan = _plan(profile)
    for name in strategy_names():
        _, data = active_or_seed(repo, name, config_dir)
        now = sorted(str(s).upper() for s in data.get("symbols") or [])
        if name not in plan:
            lines.append(f"{name}: kept as it is ({', '.join(now) or 'no pairs'})")
            continue
        per_sym = plan[name]
        new = sorted(per_sym)
        if not new and not now:
            continue
        if not new:
            lines.append(f"{name}: switched off (was {', '.join(now)})")
            continue
        added, removed = sorted(set(new) - set(now)), sorted(set(now) - set(new))
        if added:
            lines.append(f"{name}: adds {', '.join(added)}")
        if removed:
            lines.append(f"{name}: removes {', '.join(removed)}")
        for s in new:
            cur = _flat((data.get("overrides") or {}).get(s) or {})
            want = _flat(nest_params(per_sym[s].get("params") or {}))
            for k in sorted(set(cur) | set(want)):
                a, b = cur.get(k, "default"), want.get(k, "default")
                if a != b:
                    lines.append(f"{name} {s}: {k} {a} -> {b}")
    risk = profile_risk(repo, profile)
    if risk is not None:
        cur, new = (_flat(x) for x in risk)
        for k in sorted(_flat(nest_params(profile.get("risk") or {}))):
            a, b = cur.get(k, "default"), new.get(k)
            lines.append(f"risk {k}: {a} -> {b}" + ("" if a != b else " (unchanged)"))
    return lines


def apply_profile(repo, profile: dict, *, actor: str = "owner", source: str = "cli",
                  config_dir: Path | None = None) -> dict[str, int]:
    """Every strategy gets exactly the profile's instruments and settings (a new config version each, with the
    evidence in the comment); strategies the profile does not name are switched off (no instruments), unless the
    profile says `keep_others: true` (they keep their settings, FR-58). A `risk:` block becomes one new risk
    version with only those values changed (FR-58). Crypto pairs in a profile are left out (never traded). All
    changes are checked first, so a refused one saves nothing. Nothing here changes the mode or places orders."""
    plan = _plan(profile)
    for name, per_sym in plan.items():  # validate everything before saving anything
        _, data = active_or_seed(repo, name, config_dir)
        trial = {**data, "symbols": sorted(per_sym), "overrides": {s: nest_params(v.get("params") or {})
                                                                    for s, v in per_sym.items()}}
        try:
            validate_config(name, trial)
        except ValueError as e:
            raise ConfigChangeRefused(f"invalid {name} settings in profile {profile.get('name')}: {e}") from None
    risk_change = profile_risk(repo, profile)  # validated here too, before anything is saved
    active = repo.active_config("risk")
    risk: RiskConfig = validate_config("risk", active[1] if active else load_risk_config().model_dump())  # type: ignore[assignment]
    missing = sorted({s for per_sym in plan.values() for s in per_sym if risk.symbol(s).max_spread_points is None})
    if missing:
        raise ConfigChangeRefused("no max spread for " + ", ".join(missing) + ": set it first (your value), e.g. "
                                  "scripts/enable_strategy.py ... --max-spread SYMBOL=POINTS")
    versions = {}
    for name, per_sym in plan.items():
        note = f"profile {profile.get('name', '?')}" + "".join(f"; {v.get('evidence', '')}" for v in per_sym.values())
        versions[name], _ = set_symbols(repo, name, sorted(per_sym), actor=actor, source=source, note=note,
                                        overrides={s: nest_params(v.get("params") or {}) for s, v in per_sym.items()})
    if risk_change is not None:
        keys = sorted(_flat(nest_params(profile.get("risk") or {})))
        versions["risk"] = repo.save_config("risk", risk_change[1], actor,
                                            f"profile {profile.get('name', '?')}: {', '.join(keys)}")
    repo.audit(actor, source, "config_profile", {"profile": profile.get("name"), "versions": versions})
    return versions


def set_symbols(repo, name: str, symbols: list[str], *, max_spread: dict[str, float] | None = None,
                from_yaml: bool = False, overrides: dict[str, dict] | None = None, config_dir: Path | None = None,
                actor: str = "owner", source: str = "cli", note: str | None = None) -> tuple[int, int | None]:
    """Save `name` with exactly `symbols` as a new version; overrides for removed symbols are dropped.
    `overrides` (e.g. from lab_overrides) replace the per-symbol settings of the symbols they name; `note` (e.g. the
    lab evidence) is kept in the version's comment, where the Telegram assistant reads it.

    Returns (strategy version, risk version or None). Refuses (ConfigChangeRefused), saving nothing, when a newly
    enabled symbol has no max spread in the active risk config and none is given in `max_spread`: that value is
    the owner's decision. Refuses a crypto pair that is newly asked for (never traded, apart from a scalping
    strategy on BTCUSD, FR-52); one still in the active version is dropped.
    """
    if name == "risk" or name not in CONFIG_MODELS:
        raise ConfigChangeRefused(f"unknown strategy {name!r}; choose from {strategy_names()}")
    _, data = active_or_seed(repo, name, config_dir)
    given = {k.upper(): v for k, v in (overrides or {}).items()}
    symbols = [s.upper() for s in symbols]
    if asked := [why for s in symbols if s not in set(data.get("symbols") or []) and (why := crypto_refused(s, name))]:
        raise ConfigChangeRefused("; ".join(asked))
    symbols = [s for s in symbols if not crypto_refused(s, name)]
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
