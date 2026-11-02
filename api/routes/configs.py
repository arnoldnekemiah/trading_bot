"""Versioned configs (FR-16, FR-22): read, validate, save as a NEW version (never overwrite)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError

from api.auth import Principal, require_admin
from api.deps import audit, bus, repo, send_command
from bot.bus import CommandType
from bot.config import CONFIG_MODELS, load_risk_config, load_strategy_config, validate_config
from bot.instruments import NO_CRYPTO, is_crypto, without_crypto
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
