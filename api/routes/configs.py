"""Versioned configs (FR-16, FR-22): read, validate, save as a NEW version (never overwrite)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError

from api.auth import Principal, require_admin
from api.deps import CommandPending, audit, bus, repo, send_command
from bot import scalping
from bot.bus import CommandType
from bot.config import CONFIG_MODELS, load_risk_config, load_strategy_config, validate_config
from bot.instruments import crypto_refused, without_crypto
from bot.strategy_admin import ConfigChangeRefused
from db.repo import row_to_dict

router = APIRouter(dependencies=[Depends(require_admin)])  # the owner's strategy and risk settings


class ConfigIn(BaseModel):
    data: dict
    comment: str | None = None
    # the version the editor was opened on (FR-55): a save from a page that is behind answers 409 instead of
    # silently undoing what someone else (or another tab, or a script) saved meanwhile
    base_version: int | None = None


def _check_name(name: str) -> None:
    if name not in CONFIG_MODELS:
        raise HTTPException(404, f"unknown config {name!r}; known: {sorted(CONFIG_MODELS)}")


def _crypto(name: str, data: dict) -> list[dict]:
    """Errors for crypto pairs in a strategy config (never traded, apart from a scalping strategy on BTCUSD,
    FR-52); the risk config's spread caps may name them."""
    if name == "risk":
        return []
    syms = sorted({s for s in [*(data.get("symbols") or []), *(data.get("overrides") or {})]})
    return [{"loc": "symbols", "msg": why} for s in syms if (why := crypto_refused(s, name))]


def reload_bots(request: Request, user: str) -> dict:
    """Ask the administrator's bot to load the configs just saved. Never raises: the new version is saved whatever
    the bot answers, so a save is never reported as failed because of its reload (FR-54). `status`: ok, refused
    (the bot answered no), offline (it loads the new version when it starts) or timeout; `fell_back`: the reload
    switched a trading bot to Off (a limit or spread cap it needs is no longer set)."""
    if not bus(request).bot_online(request.app.state.settings.heartbeat_stale_s):
        return {"status": "offline", "ok": False, "fell_back": False,
                "message": "bot offline: it loads the new version when it starts"}
    try:
        ack = send_command(request, user, CommandType.RELOAD_CONFIG)
    except CommandPending as e:  # sent, not answered yet: GET /commands/{id} has the answer when it comes
        return {"status": "timeout", "ok": False, "fell_back": False, "message": str(e.detail),
                "command_id": e.command_id}
    except HTTPException as e:
        return {"status": "offline" if e.status_code == 503 else "timeout", "ok": False, "fell_back": False,
                "message": str(e.detail)}
    return {"status": "ok" if ack["ok"] else "refused", **ack, "fell_back": "fell back to Off" in ack["message"]}


def _seed(request: Request, name: str) -> tuple[int, dict]:
    settings = request.app.state.settings
    data = (load_risk_config(settings.config_dir) if name == "risk"
            else load_strategy_config(name, settings.config_dir)).model_dump()
    return repo(request).seed_config(name, data)


@router.get("/configs")
def list_configs() -> list[str]:
    return sorted(CONFIG_MODELS)


def _active(request: Request, name: str) -> dict:
    version, data = repo(request).active_config(name) or _seed(request, name)
    if name != "risk":  # crypto in an older version is not shown (never traded), so a save leaves it out
        data = without_crypto(data, name)
    # Postgres JSONB does not keep key order: return the model's canonical order for editing/diffs
    return {"name": name, "version": version, "data": {**validate_config(name, data).model_dump(), "version": version}}


@router.get("/configs/active")
def active_configs(request: Request) -> dict[str, dict]:
    """Every config's active version in one answer: {name: {name, version, data}}, each exactly as
    GET /configs/{name} gives it. The dashboard's pages read all of them (FR-57: it asked for the list and then
    for each config, one request apiece). Declared before /configs/{name}, which would take "active" for a name."""
    return {name: _active(request, name) for name in sorted(CONFIG_MODELS)}


@router.get("/configs/{name}")
def get_config(name: str, request: Request) -> dict:
    _check_name(name)
    return _active(request, name)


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
    if body.base_version is not None:
        now = (repo(request).active_config(name) or _seed(request, name))[0]
        if now != body.base_version:
            raise HTTPException(409, f"The config changed since you opened it (now v{now}): reload the page.")
    version = repo(request).save_config(name, model.model_dump(), user, body.comment)
    audit(request, user, "config_saved", {"name": name, "version": version, "comment": body.comment})
    return {"name": name, "version": version, "reload": reload_bots(request, user)}


# ------------------------------------------------------------------ scalping per pair (FR-43 Gold, FR-52 BTCUSD)


class ScalpingIn(BaseModel):
    enabled: bool
    strategy: str = "scalp_reversion"
    symbol: str = "XAUUSD"


@router.get("/lab")
def get_lab(request: Request) -> list[dict]:
    """The lab's verdict on each strategy and pair it tested, for the Strategies page (FR-45)."""
    return [r for _, r in sorted(scalping.lab_results(request.app.state.settings.config_dir).items())]


@router.get("/scalping")
def get_scalping(request: Request) -> dict:
    """Every scalping option (bot/scalping.py OPTIONS) with its state, settings, today's count and lab result."""
    settings = request.app.state.settings
    return {"options": scalping.status(repo(request), bus(request), settings.config_dir)}


@router.post("/scalping")
def set_scalping(body: ScalpingIn, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """The owner switches one scalping option on or off: a new version of its strategy config with the pair (the
    lab's settings) or without it. Never changes the mode or the switches and places nothing: it trades only in
    Approve / Auto, like every strategy. BTCUSD is the one crypto exception (FR-52)."""
    settings = request.app.state.settings
    try:
        version, note = scalping.set_scalping(repo(request), body.strategy, body.symbol, body.enabled,
                                              config_dir=settings.config_dir, actor=p.name, source="dashboard")
    except ConfigChangeRefused as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:  # not an option
        raise HTTPException(422, str(e)) from e
    reload = reload_bots(request, p.name)
    options = scalping.status(repo(request), bus(request), settings.config_dir)
    this = next(o for o in options if (o["strategy"], o["symbol"]) == (body.strategy, body.symbol.upper()))
    return {**this, "options": options, "reload": reload}
