"""Versioned configs (FR-16, FR-22): read, validate, save as a NEW version (never overwrite)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError

from api.auth import Principal, require_admin
from api.deps import audit, bus, repo, send_command
from bot.bus import CommandType
from bot.config import CONFIG_MODELS, load_risk_config, load_strategy_config, validate_config
from bot.instruments import NO_CRYPTO, is_crypto, without_crypto
from bot.strategy_admin import ConfigChangeRefused, set_symbols
from db.repo import row_to_dict

router = APIRouter(dependencies=[Depends(require_admin)])  # the owner's strategy and risk settings


class ConfigIn(BaseModel):
    data: dict
    comment: str | None = None


def _check_name(name: str) -> None:
    if name not in CONFIG_MODELS:
        raise HTTPException(404, f"unknown config {name!r}; known: {sorted(CONFIG_MODELS)}")


def _crypto(name: str, data: dict) -> list[dict]:
    """Errors for crypto pairs in a strategy config (never traded); the risk config's spread caps may name them."""
    if name == "risk":
        return []
    syms = sorted({s for s in [*(data.get("symbols") or []), *(data.get("overrides") or {})] if is_crypto(s)})
    return [{"loc": "symbols", "msg": f"{s}: {NO_CRYPTO}"} for s in syms]


def _seed(request: Request, name: str) -> tuple[int, dict]:
    settings = request.app.state.settings
    data = (load_risk_config(settings.config_dir) if name == "risk"
            else load_strategy_config(name, settings.config_dir)).model_dump()
    return repo(request).seed_config(name, data)


@router.get("/configs")
def list_configs() -> list[str]:
    return sorted(CONFIG_MODELS)


@router.get("/configs/{name}")
def get_config(name: str, request: Request) -> dict:
    _check_name(name)
    version, data = repo(request).active_config(name) or _seed(request, name)
    if name != "risk":  # crypto in an older version is not shown (never traded), so a save leaves it out
        data = without_crypto(data)
    # Postgres JSONB does not keep key order: return the model's canonical order for editing/diffs
    return {"name": name, "version": version, "data": {**validate_config(name, data).model_dump(), "version": version}}


@router.get("/configs/{name}/versions")
def get_versions(name: str, request: Request) -> list[dict]:
    _check_name(name)
    return [row_to_dict(r) for r in repo(request).config_versions(name)]


@router.post("/configs/{name}/validate")
def validate(name: str, body: ConfigIn) -> dict:
    _check_name(name)
    if errors := _crypto(name, body.data):
        return {"ok": False, "errors": errors}
    try:
        model = validate_config(name, body.data)
    except ValidationError as e:
        return {"ok": False, "errors": [{"loc": ".".join(map(str, err["loc"])), "msg": err["msg"]}
                                        for err in e.errors()]}
    return {"ok": True, "normalized": model.model_dump()}


@router.post("/configs/{name}")
def save(name: str, body: ConfigIn, request: Request, p: Principal = Depends(require_admin)) -> dict:
    user = p.name
    _check_name(name)
    if errors := _crypto(name, body.data):
        raise HTTPException(422, errors)
    try:
        model = validate_config(name, body.data)
    except ValidationError as e:
        raise HTTPException(422, [{"loc": ".".join(map(str, err["loc"])), "msg": err["msg"]}
                                  for err in e.errors()]) from e
    version = repo(request).save_config(name, model.model_dump(), user, body.comment)
    audit(request, user, "config_saved", {"name": name, "version": version, "comment": body.comment})
    reload = None
    if bus(request).bot_online(request.app.state.settings.heartbeat_stale_s):
        reload = send_command(request, user, CommandType.RELOAD_CONFIG)
    return {"name": name, "version": version, "reload": reload}


# ------------------------------------------------------------------ scalping on Gold (FR-43)

SCALP, SCALP_SYMBOL = "scalp_reversion", "XAUUSD"


class ScalpingIn(BaseModel):
    enabled: bool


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


def scalp_lab(config_dir) -> dict | None:
    """The lab's result for the scalping strategy on Gold (research/run_research.py --tag scalp), or None when the
    lab has not run."""
    return lab_results(config_dir).get((SCALP, SCALP_SYMBOL))


@router.get("/lab")
def get_lab(request: Request) -> list[dict]:
    """The lab's verdict on each strategy and pair it tested, for the Strategies page (FR-45)."""
    return [r for _, r in sorted(lab_results(request.app.state.settings.config_dir).items())]


def _scalp_status(request: Request) -> dict:
    r, b, settings = repo(request), bus(request), request.app.state.settings
    version, data = r.active_config(SCALP) or _seed(request, SCALP)
    cfg = validate_config(SCALP, data)
    p = cfg.params_for(SCALP_SYMBOL)
    active = r.active_config("risk")
    risk = validate_config("risk", active[1]) if active else load_risk_config(settings.config_dir)
    state = b.read_state() or {}
    return {"strategy": SCALP, "symbol": SCALP_SYMBOL, "enabled": SCALP_SYMBOL in cfg.symbols, "version": version,
            "switch": b.is_enabled(SCALP, SCALP_SYMBOL), "timeframe": cfg.timeframe,
            "params": {"confirm": p.confirm, "tp": p.tp, "rr": p.exit.rr, "bb_period": p.bb_period,
                       "bb_std": p.bb_std, "max_hold_minutes": p.exit.max_hold_minutes,
                       "max_spread_stop_frac": p.max_spread_stop_frac, "trend_filter": p.trend_filter,
                       "session": f"{p.session.start_utc}-{p.session.end_utc}" + (f" {p.session.tz}" if p.session.tz
                                                                                  else " UTC")},
            "today": ((state.get("today") or {}).get("scalp_trades_today") or {}).get(SCALP_SYMBOL, 0),
            "per_day": risk.scalp_trades_per_symbol_per_day,
            "decision": (state.get("decisions") or {}).get(f"{SCALP}:{SCALP_SYMBOL}"),
            "lab": scalp_lab(settings.config_dir)}


@router.get("/scalping")
def get_scalping(request: Request) -> dict:
    return _scalp_status(request)


@router.post("/scalping")
def set_scalping(body: ScalpingIn, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """The owner switches scalping on Gold on or off: a new scalp_reversion version with XAUUSD (the lab's settings
    from the repo YAML) or with no pairs. Never changes the mode or the switches and places nothing: it trades only
    in Approve / Auto, like every strategy."""
    lab = scalp_lab(request.app.state.settings.config_dir)
    note = (f"lab {lab.get('verdict')}" if lab else "lab not run") if body.enabled else None
    try:
        version, _ = set_symbols(repo(request), SCALP, [SCALP_SYMBOL] if body.enabled else [], from_yaml=True,
                                 config_dir=request.app.state.settings.config_dir, actor=p.name,
                                 source="dashboard", note=note)
    except ConfigChangeRefused as e:
        raise HTTPException(409, str(e)) from e
    audit(request, p.name, "scalping", {"enabled": body.enabled, "version": version, "lab": note})
    reload = None
    if bus(request).bot_online(request.app.state.settings.heartbeat_stale_s):
        reload = send_command(request, p.name, CommandType.RELOAD_CONFIG)
    return {**_scalp_status(request), "reload": reload}
