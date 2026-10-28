"""Control endpoints (FR-16): mode, stop, close all, approve/reject, per-strategy/symbol switches.
All go to the bot as bus commands; the bot validates, applies and audits them."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from api.auth import current_user
from api.deps import send_command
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
def set_mode(body: ModeIn, request: Request, user: str = Depends(current_user)) -> dict:
    return send_command(request, user, CommandType.SET_MODE, body.model_dump())


@router.post("/stop")
def stop(body: StopIn, request: Request, user: str = Depends(current_user)) -> dict:
    return send_command(request, user, CommandType.STOP, body.model_dump(), timeout=30)


@router.post("/close-all")
def close_all(request: Request, user: str = Depends(current_user)) -> dict:
    return send_command(request, user, CommandType.CLOSE_ALL, timeout=30)


@router.post("/signals/{signal_id}/approve")
def approve(signal_id: str, request: Request, user: str = Depends(current_user)) -> dict:
    return send_command(request, user, CommandType.APPROVE, {"signal_id": signal_id}, timeout=20)


@router.post("/signals/{signal_id}/reject")
def reject(signal_id: str, request: Request, user: str = Depends(current_user)) -> dict:
    return send_command(request, user, CommandType.REJECT, {"signal_id": signal_id})


@router.post("/switches")
def set_switch(body: SwitchIn, request: Request, user: str = Depends(current_user)) -> dict:
    return send_command(request, user, CommandType.SET_SWITCH, body.model_dump())


@router.post("/ai-scanner")
def set_ai_scanner(body: AiScannerIn, request: Request, user: str = Depends(current_user)) -> dict:
    """AI scanner on/off (FR-36): the bot refuses it outside a demo account and audits every change."""
    return send_command(request, user, CommandType.AI_AUTO, body.model_dump())
