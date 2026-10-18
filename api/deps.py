"""Shared request helpers: repo/bus access, audit of every write (FR-18), commands to the bot."""

from __future__ import annotations

from fastapi import HTTPException, Request, status

from bot.bus import Bus, Command, CommandType
from db.repo import Repo


def repo(request: Request) -> Repo:
    return request.app.state.repo


def bus(request: Request) -> Bus:
    return request.app.state.bus


def source(request: Request) -> str:
    return (request.headers.get("X-Source") or "api")[:20]


def audit(request: Request, user: str, action: str, details: dict | None = None) -> None:
    repo(request).audit(user, source(request), action, details)


def send_command(request: Request, user: str, type_: CommandType, args: dict | None = None,
                 timeout: float = 10.0) -> dict:
    b = bus(request)
    stale = request.app.state.settings.heartbeat_stale_s
    if not b.bot_online(stale):
        audit(request, user, f"api:{type_.value}", {"args": args, "result": "bot offline"})
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "bot is offline (no heartbeat)")
    ack = b.send_command(Command(type_, args or {}, actor=user, source=source(request)), timeout=timeout)
    if ack is None:
        audit(request, user, f"api:{type_.value}", {"args": args, "result": "timeout"})
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "bot did not answer in time")
    audit(request, user, f"api:{type_.value}", {"args": args, "ok": ack.ok, "message": ack.message})
    return {"ok": ack.ok, "message": ack.message, "data": ack.data}
