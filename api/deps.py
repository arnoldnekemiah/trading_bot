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


def audit(request: Request, user: str, action: str, details: dict | None = None, to: Repo | None = None) -> None:
    """Audit row for `user`'s action; `to` = an account's repo view (the row then belongs to that account)."""
    (to or repo(request)).audit(user, source(request), action, details)


def send_command(request: Request, user: str, type_: CommandType, args: dict | None = None,
                 timeout: float = 10.0, scope=None) -> dict:
    """A command to the bot of `scope`'s account (api.access.Scope), or to the owner's bot without a scope."""
    b = scope.bus if scope is not None else bus(request)
    to = scope.repo if scope is not None else None
    stale = request.app.state.settings.heartbeat_stale_s
    if not b.bot_online(stale):
        audit(request, user, f"api:{type_.value}", {"args": args, "result": "bot offline"}, to)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "bot is offline (no heartbeat)")
    ack = b.send_command(Command(type_, args or {}, actor=user, source=source(request)), timeout=timeout)
    if ack is None:
        audit(request, user, f"api:{type_.value}", {"args": args, "result": "timeout"}, to)
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "bot did not answer in time")
    audit(request, user, f"api:{type_.value}", {"args": args, "ok": ack.ok, "message": ack.message}, to)
    return {"ok": ack.ok, "message": ack.message, "data": ack.data}
