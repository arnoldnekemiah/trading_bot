"""FastAPI service (FR-16, FR-17, FR-18). Runs in Docker on 127.0.0.1:8000; login required even locally."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable

import redis.asyncio as aioredis
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel

from api.auth import check_owner_password, create_token, decode_token, owner_login_configured
from api.deps import audit
from api.routes import backtests, configs, control, read
from bot.bus import Bus
from bot.config import Settings, get_settings
from db.repo import Repo


class LoginIn(BaseModel):
    username: str
    password: str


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

    @app.post("/auth/login")
    def login(body: LoginIn, request: Request) -> dict:
        secret = settings.jwt_secret.get_secret_value()
        if len(secret) < 32 or not owner_login_configured(settings):
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "owner login not configured: set "
                                "OWNER_PASSWORD (and JWT_SECRET, 32+ characters) in .env, then restart the API")
        if body.username != settings.owner_username or not check_owner_password(body.password, settings):
            app.state.repo.audit(body.username[:40], request.headers.get("X-Source", "api")[:20], "login_failed", None)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong username or password")
        audit(request, body.username, "login", None)
        return {"access_token": create_token(body.username, secret), "token_type": "bearer"}

    app.include_router(read.router)
    app.include_router(control.router)
    app.include_router(configs.router)
    app.include_router(backtests.router)

    @app.websocket("/ws")
    async def ws(websocket: WebSocket, token: str = Query(...)) -> None:
        """FR-17: relays bot events and pushes the full state (prices, positions, P&L) every 2 s."""
        try:
            user = decode_token(token, settings.jwt_secret.get_secret_value())
        except HTTPException:
            await websocket.close(code=4401)
            return
        if user != settings.owner_username:
            await websocket.close(code=4403)
            return
        await websocket.accept()
        r = app.state.aredis_factory()
        ps = r.pubsub()
        bus: Bus = app.state.bus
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

