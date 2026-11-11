"""Shared request helpers: repo/bus access, audit of every write (FR-18), commands to the bot."""

from __future__ import annotations

from fastapi import HTTPException, Request, status

from bot import commands
from bot.bus import Bus, Command, CommandType
from bot.commands import Outcome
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


class CommandPending(HTTPException):
    """The bot did not answer in time: 504 whose body also carries the command's id, so the sender can ask for the
    answer later (GET /commands/{id}); the command may still be carried out (FR-55). api/main.py renders it."""

    def __init__(self, detail: str, command_id: str, command: str):
        super().__init__(status.HTTP_504_GATEWAY_TIMEOUT, detail)
        self.command_id, self.command = command_id, command


def send_command(request: Request, user: str, type_: CommandType, args: dict | None = None,
                 timeout: float | None = None, scope=None) -> dict:
    """A command to the bot of `scope`'s account (api.access.Scope), or to the owner's bot without a scope, sent
    through the one sender every surface uses (bot.commands.send, FR-55): the same check that the bot runs, the
    same time to wait per command (`timeout` only overrides it) and the same words for each outcome. Every result
    is audited as `api:<command>` on the account's own trail. 503: not sent (bot offline, or Redis unreachable);
    504 (CommandPending): sent, not answered yet."""
    b = scope.bus if scope is not None else bus(request)
    to = scope.repo if scope is not None else repo(request)
    cmd = Command(type_, args or {}, actor=user, source=source(request))
    res = commands.send(b, cmd, stale_s=request.app.state.settings.heartbeat_stale_s, timeout=timeout,
                        audit=to.audit, surface="api", audit_success=True)
    if res.outcome in (Outcome.OFFLINE, Outcome.UNREACHABLE):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, commands.text(res))
    if res.outcome is Outcome.TIMEOUT:
        raise CommandPending(commands.text(res), cmd.id, type_.value)
    return {"ok": res.ok, "message": res.message, "data": res.data, "command_id": cmd.id}


def bot_state(b: Bus, stale_s: float) -> dict | None:
    """The bot's published state while it is running, else None (a stopped bot's last state is not current)."""
    return b.read_state() if b.bot_online(stale_s) else None
