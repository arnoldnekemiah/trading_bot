"""Scalping as an option the owner switches per pair (FR-43 Gold, FR-52 BTCUSD), from the dashboard
(Strategies -> Scalping cards) or Telegram (/scalp): the one module both go through.

Each OPTION is one (strategy, symbol): switching it on saves a new version of that strategy's config with the pair
added (its parameters from the repo YAML, overlaid for BTCUSD with the lab's chosen settings in config/lab/*.json);
off removes the pair. Nothing here changes the mode or the switches, and nothing trades: a scalping pair trades
like every strategy, only in Approve / Auto. BTCUSD is the one crypto exception (bot.instruments.crypto_allowed):
the owner's account only, never a client's.
"""

from __future__ import annotations

import json
from pathlib import Path

from bot.config import PARAMS_BY_STRATEGY, deep_merge, load_risk_config, validate_config
from bot.strategy_admin import ConfigChangeRefused, active_or_seed, nest_params, set_symbols

OPTIONS: tuple[dict, ...] = (
    {"strategy": "scalp_reversion", "symbol": "XAUUSD", "key": "gold", "title": "Scalping on Gold",
     "engine": "band fade", "params": {}, "from_lab": False},
    # the lab's settings for BTCUSD (config/lab/scalp_btc.json) replace these; until it ran: all hours, no EMA gate
    {"strategy": "scalp_reversion", "symbol": "BTCUSD", "key": "btc fade", "title": "Scalping on BTCUSD: band fade",
     "engine": "band fade", "params": {"session": {"start_utc": "00:00", "end_utc": "23:59"}, "trend_filter": "none"},
     "from_lab": True},
    {"strategy": "scalp_breakout", "symbol": "BTCUSD", "key": "btc breakout",
     "title": "Scalping on BTCUSD: US-open breakout", "engine": "US-open breakout", "params": {}, "from_lab": True},
)
LAB_TAG = {"XAUUSD": "scalp", "BTCUSD": "scalp_btc"}  # research/run_research.py --tag per pair


def option(strategy: str, symbol: str) -> dict:
    """The option for (strategy, symbol); ValueError when scalping is not offered on it."""
    for o in OPTIONS:
        if o["strategy"] == strategy and o["symbol"] == str(symbol or "").upper():
            return o
    raise ValueError(f"scalping is not an option for {strategy} on {symbol}; choose from "
                     + ", ".join(f"{o['strategy']} {o['symbol']}" for o in OPTIONS))


def lab_results(config_dir) -> dict[tuple[str, str], dict]:
    """Every lab run's verdicts per (strategy, symbol) (FR-45): config/lab/main.json for the main lab and
    <tag>.json for a separate run, each result with its run's data end and report. A later run wins."""
    runs = []
    for path in (Path(config_dir) / "lab").glob("*.json"):
        try:
            runs.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    out: dict[tuple[str, str], dict] = {}
    for lab in sorted(runs, key=lambda lab: str(lab.get("generated") or "")):
        run = {k: lab.get(k) for k in ("generated", "data_end", "holdout_start", "report")}
        for r in lab.get("results") or []:
            out[(r.get("strategy"), r.get("symbol"))] = {**r, **run}
    return out


def pair_params(opt: dict, lab: dict | None) -> dict:
    """The per-pair overrides an option is switched on with: its own defaults, then the lab's chosen settings
    (dotted grid keys) when the option takes them and the lab ran."""
    params = dict(opt["params"])
    if opt["from_lab"] and lab and isinstance(lab.get("params"), dict):
        params = deep_merge(params, nest_params(lab["params"]))
    return params


def _view(strategy: str, p) -> dict:
    """The parameters a card shows, per engine."""
    if strategy == "scalp_breakout":
        return {"range": f"{p.range_start_utc}-{p.range_end_utc}" + (f" {p.tz}" if p.tz else " UTC"),
                "entry_end": p.entry_end_utc, "exit": p.exit_utc, "buffer_atr": p.buffer_atr,
                "min_range_atr": p.min_range_atr, "max_range_atr": p.max_range_atr, "sl": p.sl, "rr": p.rr,
                "max_hold_minutes": p.max_hold_minutes, "max_spread_stop_frac": p.max_spread_stop_frac,
                "trend_filter": p.trend_filter}
    return {"confirm": p.confirm, "tp": p.tp, "rr": p.exit.rr, "bb_period": p.bb_period, "bb_std": p.bb_std,
            "max_hold_minutes": p.exit.max_hold_minutes, "max_spread_stop_frac": p.max_spread_stop_frac,
            "trend_filter": p.trend_filter,
            "session": f"{p.session.start_utc}-{p.session.end_utc}" + (f" {p.session.tz}" if p.session.tz else " UTC")}


def status(repo, bus, config_dir) -> list[dict]:
    """One dict per option: on/off, the version, the switch, the settings it runs (or would run) with, today's
    count, the last decision and the lab's result."""
    labs = lab_results(config_dir)
    active = repo.active_config("risk")
    risk = validate_config("risk", active[1]) if active else load_risk_config(config_dir)
    state = bus.read_state() or {}
    out = []
    for o in OPTIONS:
        name, sym = o["strategy"], o["symbol"]
        version, data = active_or_seed(repo, name, config_dir)
        cfg = validate_config(name, data)
        enabled = sym in cfg.symbols
        lab = labs.get((name, sym))
        if enabled:
            p = cfg.params_for(sym)
        else:  # what it would be switched on with
            p = PARAMS_BY_STRATEGY[name].model_validate(deep_merge(cfg.defaults, pair_params(o, lab)))
        out.append({"strategy": name, "symbol": sym, "key": o["key"], "title": o["title"], "engine": o["engine"],
                    "crypto": sym == "BTCUSD", "enabled": enabled, "version": version,
                    "switch": bus.is_enabled(name, sym), "timeframe": cfg.timeframe, "params": _view(name, p),
                    "today": ((state.get("today") or {}).get("scalp_trades_today") or {}).get(sym, 0),
                    "per_day": risk.scalp_trades_per_symbol_per_day,
                    "decision": (state.get("decisions") or {}).get(f"{name}:{sym}"), "lab": lab,
                    "lab_tag": LAB_TAG.get(sym, "scalp")})
    return out


def set_scalping(repo, strategy: str, symbol: str, enabled: bool, *, config_dir, actor: str,
                 source: str) -> tuple[int, str | None]:
    """Switch one option on or off: a new version of its strategy config with the pair added (YAML settings, the
    lab's for BTCUSD) or removed; audited. Returns (version, lab note). ValueError for a pair that is not an
    option; ConfigChangeRefused (nothing saved) when the pair has no spread cap in the risk config."""
    o = option(strategy, symbol)
    sym = o["symbol"]
    lab = lab_results(config_dir).get((strategy, sym))
    note = (f"lab {lab.get('verdict')}" if lab else "lab not run") if enabled else None
    _, data = active_or_seed(repo, strategy, config_dir)
    current = [str(s).upper() for s in data.get("symbols") or []]
    if enabled == (sym in current):  # a second tap, or an old button: no duplicate config version (FR-54)
        raise ConfigChangeRefused(f"{sym} scalping ({strategy.replace('_', ' ')}) is already "
                                  f"{'on' if enabled else 'off'}")
    symbols = [*current, sym] if enabled and sym not in current else [s for s in current if enabled or s != sym]
    params = pair_params(o, lab) if enabled and sym not in current else {}
    version, _ = set_symbols(repo, strategy, symbols, from_yaml=True, overrides={sym: params} if params else None,
                             config_dir=config_dir, actor=actor, source=source, note=note)
    repo.audit(actor, source, "scalping", {"strategy": strategy, "symbol": sym, "enabled": enabled,
                                           "version": version, "lab": note})
    return version, note


# --------------------------------------------------------------------------- Telegram (/scalp)


def parse_request(text: str) -> tuple[list[dict], bool | None, str | None]:
    """/scalp -> status; /scalp gold on|off, /scalp btc fade on, /scalp btc breakout off; /scalp btc on asks for
    both BTC engines. Returns (options, enabled or None for status, usage error)."""
    words = [w.lower() for w in text.strip().split()[1:]]
    enabled = None
    if words and words[-1] in ("on", "off"):
        enabled = words.pop() == "on"
    if not words:
        if enabled is None:
            return [], None, None
        return [], enabled, "Say which: /scalp gold on|off, /scalp btc fade on|off, /scalp btc breakout on|off"
    key = " ".join(words)
    targets = [o for o in OPTIONS if o["key"] == key or (key == "btc" and o["symbol"] == "BTCUSD")]
    if not targets:
        return [], enabled, f"Unknown scalping option {key!r}: gold, btc fade, btc breakout"
    if enabled is None:
        return targets, None, "Say on or off, e.g. /scalp gold on"
    return targets, enabled, None


def format_status(rows: list[dict]) -> str:
    lines = ["Scalping (switched on by you only; trades in Approve/Auto like every strategy):"]
    for r in rows:
        lab = r["lab"]
        lines.append(f"• {r['title']}: {'ON' if r['enabled'] else 'off'}"
                     + ("" if not r["enabled"] or r["switch"] else " (paused by its switch)")
                     + f" · lab: {lab.get('verdict') if lab else 'not run'}"
                     + (f" · {r['today']}/{r['per_day']} today" if r["enabled"] else ""))
    lines.append("/scalp gold on|off · /scalp btc fade on|off · /scalp btc breakout on|off")
    return "\n".join(lines)


def confirm_text(rows: list[dict], enabled: bool) -> str:
    """What a Confirm button will do, with the lab's verdict and the BTC warnings (FR-52)."""
    lines = []
    for r in rows:
        verdict = r["lab"].get("verdict") if r["lab"] else "not run"
        lines.append(f"{r['title']}: turn {'ON' if enabled else 'off'} (lab: {verdict})")
    if enabled and any(r["crypto"] for r in rows):
        lines.append("BTCUSD is the one crypto exception to the no-crypto rule: it trades any hour, weekends "
                     "included, on your account only; long positions pay swap every night; spread about $20.")
    if enabled:
        lines.append(f"Up to {rows[0]['per_day']} scalps per pair a day (Risk & limits -> Trade frequency). "
                     "Trades only in Approve (asks Yes/No) or Auto.")
    return "\n".join(lines)
