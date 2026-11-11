"""Control endpoints (FR-16): mode, stop, close all, approve/reject, per-strategy/symbol switches.
All go to the bot as bus commands; the bot validates, applies and audits them.

Mode, stop, close all, approvals and the AI scanner go to one account's bot (`?account=<id>`, api/access.py): a
client's own, or any for an admin. Strategy switches are the owner's bot only (admins).

FR-55: every command goes through the one sender (api.deps.send_command over bot.commands.send). A command the
bot has not answered in time answers 504 with its `command_id`; GET /commands/{id} gives the answer when it comes.
The confirm rule (bot.commands.needs_confirm) is enforced here too, for every client of the API: what adds risk
or closes trades (Auto, Stop-and-close, Close all) answers 428 with the question unless the request says
`confirmed: true`, and sends nothing."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from pydantic import BaseModel

from api.access import Scope, scoped
from api.auth import Principal, require_admin
from api.deps import bot_state, send_command
from bot import commands
from bot.analysis import AI_RETIRED, ai_trading
from bot.bus import CommandType

router = APIRouter()


class ModeIn(BaseModel):
    mode: Literal["off", "watch", "approve", "auto"]
    reason: str | None = None
    confirmed: bool = False  # the sender's own Confirm step was answered (needed for Auto)


class StopIn(BaseModel):
    close_positions: bool = False
    reason: str | None = None
    confirmed: bool = False  # needed when close_positions is true


class CloseAllIn(BaseModel):
    confirmed: bool = False


class SwitchIn(BaseModel):
    strategy: str
    symbol: str | None = None
    enabled: bool


class AiScannerIn(BaseModel):
    enabled: bool


def _confirm_first(request: Request, sc: Scope, type_: CommandType, args: dict, confirmed: bool) -> None:
    """428 with the question when the confirm rule asks and the request did not say `confirmed`. Only while the
    bot runs (its published mode and open trades are what the rule and the question read); with the bot offline
    the send itself answers 503."""
    if confirmed:
        return
    state = bot_state(sc.bus, request.app.state.settings.heartbeat_stale_s)
    if state is not None and commands.needs_confirm(type_, args, state.get("mode")):
        raise HTTPException(status.HTTP_428_PRECONDITION_REQUIRED, commands.confirm_question(type_, args, state))


@router.post("/mode")
def set_mode(body: ModeIn, request: Request, sc: Scope = Depends(scoped)) -> dict:
    args = body.model_dump(exclude={"confirmed"})
    _confirm_first(request, sc, CommandType.SET_MODE, args, body.confirmed)
    return send_command(request, sc.principal.name, CommandType.SET_MODE, args, scope=sc)


@router.post("/stop")
def stop(body: StopIn, request: Request, sc: Scope = Depends(scoped)) -> dict:
    args = body.model_dump(exclude={"confirmed"})
    _confirm_first(request, sc, CommandType.STOP, args, body.confirmed)
    return send_command(request, sc.principal.name, CommandType.STOP, args, scope=sc)


@router.post("/close-all")
def close_all(request: Request, body: CloseAllIn | None = None, sc: Scope = Depends(scoped)) -> dict:
    _confirm_first(request, sc, CommandType.CLOSE_ALL, {}, bool(body and body.confirmed))
    return send_command(request, sc.principal.name, CommandType.CLOSE_ALL, scope=sc)


@router.get("/commands/{command_id}")
def command_answer(request: Request, command_id: str = Path(pattern=r"^[0-9a-f]{32}$"),
                   sc: Scope = Depends(scoped)) -> dict:
    """The bot's answer to a command that timed out (504 with this id). The bot keeps every answer for 10 minutes
    on its own account's bus, which is the only place read here: an id of another account's command is simply
    "pending". `pending` cannot tell "not answered yet" from "never answered": the asker decides when to stop."""
    ack = sc.bus.late_ack(command_id)
    if ack is None:
        return {"status": "pending", "command_id": command_id,
                "online": sc.bus.bot_online(request.app.state.settings.heartbeat_stale_s)}
    return {"status": "done", "ok": ack.ok, "message": ack.message, "data": ack.data, "command_id": command_id}


@router.post("/signals/{signal_id}/approve")
def approve(signal_id: str, request: Request, sc: Scope = Depends(scoped)) -> dict:
    return send_command(request, sc.principal.name, CommandType.APPROVE, {"signal_id": signal_id}, scope=sc)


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
