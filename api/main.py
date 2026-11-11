"""FastAPI service (FR-16, FR-17, FR-18, FR-28). Runs in Docker: uvicorn listens on 8000 inside the container,
published on the Mac as 127.0.0.1:9000 (docker-compose.yml); login (password + 2FA) required even locally."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable

import redis.asyncio as aioredis
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from api.access import scope_for
from api.auth import decode_token, principal_for
from api.deps import CommandPending
from api.routes import accounts, admin, analysis, backtests, configs, control, read, session
from bot.bus import Bus
from bot.config import Settings, get_settings
from db.repo import Repo


def create_app(settings: Settings | None = None, repo: Repo | None = None, bus: Bus | None = None,
               aredis_factory: Callable[[], aioredis.Redis] | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="MT5 trading bot API", version="0.1.0")
    app.state.settings = settings
    app.state.repo = repo or Repo(settings.database_url)
    app.state.bus = bus or Bus.from_url(settings.redis_url)
    app.state.aredis_factory = aredis_factory or (lambda: aioredis.from_url(settings.redis_url, decode_responses=True))

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.exception_handler(CommandPending)
    async def command_pending(_request: Request, e: CommandPending) -> JSONResponse:
        """504 for a command the bot has not answered yet: `detail` as for any error, plus the command's id for
        GET /commands/{id} (FR-55)."""
        return JSONResponse({"detail": e.detail, "command_id": e.command_id, "command": e.command},
                            status_code=e.status_code)

    app.include_router(session.router)
    app.include_router(read.router)
    app.include_router(control.router)
    app.include_router(analysis.router)
    app.include_router(configs.router)
    app.include_router(backtests.router)
    app.include_router(admin.router)
    app.include_router(accounts.router)

    @app.websocket("/ws")
    async def ws(websocket: WebSocket, token: str = Query(...), account: int | None = None) -> None:
        """FR-17: relays one account's bot events and pushes its full state (prices, positions, P&L) every 2 s."""
        try:
            p = principal_for(decode_token(token, settings.jwt_secret.get_secret_value()), settings, app.state.repo)
        except HTTPException:
            await websocket.close(code=4401)
            return
        try:
            bus: Bus = scope_for(websocket, p, account).bus
        except HTTPException:
            await websocket.close(code=4404)
            return
        await websocket.accept()
        r = app.state.aredis_factory()
        ps = r.pubsub()
        await ps.subscribe(bus.event_channel)
        last_state = 0.0
        try:
            while True:
                msg = await ps.get_message(ignore_subscribe_messages=True, timeout=0.5)
                if msg and msg.get("type") == "message":
                    await websocket.send_text(msg["data"])
                if time.time() - last_state >= 2:
                    last_state = time.time()
                    raw = await r.get(bus.state_key)
                    payload = {"type": "state_full", "data": json.loads(raw) if raw else None}
                    await websocket.send_text(json.dumps(payload))
                await asyncio.sleep(0)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            await ps.unsubscribe(bus.event_channel)
            await r.aclose()

    return app

