"""Control endpoints (FR-16): mode, stop, close all, approve/reject, per-strategy/symbol switches.
All go to the bot as bus commands; the bot validates, applies and audits them.

Mode, stop, close all, approvals and the AI scanner go to one account's bot (`?account=<id>`, api/access.py): a
client's own, or any for an admin. Strategy switches are the owner's bot only (admins)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from api.access import Scope, scoped
from api.auth import Principal, require_admin
from api.deps import send_command
from bot.analysis import AI_RETIRED, ai_trading
from bot.bus import CommandType

router = APIRouter()


class ModeIn(BaseModel):
    mode: Literal["off", "watch", "approve", "auto"]
    reason: str | None = None


class StopIn(BaseModel):
    close_positions: bool = False
    reason: str | None = None


class SwitchIn(BaseModel):
    strategy: str
    symbol: str | None = None
    enabled: bool


class AiScannerIn(BaseModel):
    enabled: bool


@router.post("/mode")
def set_mode(body: ModeIn, request: Request, sc: Scope = Depends(scoped)) -> dict:
    return send_command(request, sc.principal.name, CommandType.SET_MODE, body.model_dump(), scope=sc)


@router.post("/stop")
def stop(body: StopIn, request: Request, sc: Scope = Depends(scoped)) -> dict:
    return send_command(request, sc.principal.name, CommandType.STOP, body.model_dump(), timeout=30, scope=sc)


@router.post("/close-all")
def close_all(request: Request, sc: Scope = Depends(scoped)) -> dict:
    return send_command(request, sc.principal.name, CommandType.CLOSE_ALL, timeout=30, scope=sc)


@router.post("/signals/{signal_id}/approve")
def approve(signal_id: str, request: Request, sc: Scope = Depends(scoped)) -> dict:
    return send_command(request, sc.principal.name, CommandType.APPROVE, {"signal_id": signal_id}, timeout=20,
                        scope=sc)


@router.post("/signals/{signal_id}/reject")
def reject(signal_id: str, request: Request, sc: Scope = Depends(scoped)) -> dict:
    return send_command(request, sc.principal.name, CommandType.REJECT, {"signal_id": signal_id}, scope=sc)


@router.post("/switches")
def set_switch(body: SwitchIn, request: Request, user: Principal = Depends(require_admin)) -> dict:
    return send_command(request, user.name, CommandType.SET_SWITCH, body.model_dump())


@router.post("/ai-scanner")
def set_ai_scanner(body: AiScannerIn, request: Request, sc: Scope = Depends(scoped)) -> dict:
    """AI scanner on/off (FR-36) for one account, demo or live (clients too since 2026-10-31): its bot audits every
    change and switches it off again at every start. Retired (FR-44): switching it on answers 410 and sends nothing;
    off still reaches a bot that had it on."""
    if body.enabled and not ai_trading():
        raise HTTPException(410, AI_RETIRED)
    return send_command(request, sc.principal.name, CommandType.AI_AUTO, body.model_dump(), scope=sc)
