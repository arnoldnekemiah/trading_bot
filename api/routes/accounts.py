"""A principal's own view (FR-29): who am I, my MT5 accounts, connecting one, its risk % and password, Telegram.

A client connects an Exness MT5 account here; it waits as `pending` until an admin activates it. The MT5 password is
sealed to the trading node's key at once (bot/sealed.py) and never appears in a response, the audit log or a log."""

from __future__ import annotations

import secrets
from datetime import timedelta

import redis
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator

from api import mfa
from api.access import own_account
from api.auth import Principal, current_user
from api.deps import audit, bus, repo
from bot import sealed
from bot.bus import EventType
from bot.config import RiskConfig, load_risk_config
from bot.domain import utcnow

router = APIRouter()

TELEGRAM_CODE_TTL = timedelta(minutes=30)


def telegram_bot_name(request: Request) -> str | None:
    """The bot's Telegram @username: TELEGRAM_BOT_USERNAME, else the one the Telegram service published at its start
    (bus.read_telegram_bot), so nobody has to search Telegram for the bot."""
    name = request.app.state.settings.telegram_bot_username.strip().lstrip("@")
    if name:
        return name
    try:
        return bus(request).read_telegram_bot()
    except redis.RedisError:
        return None


def risk_ceiling(request: Request) -> float | None:
    """The owner's risk per trade (active risk config): no account may risk more."""
    active = repo(request).active_config("risk")
    cfg = RiskConfig.model_validate(active[1]) if active else load_risk_config(request.app.state.settings.config_dir)
    return cfg.limits.risk_per_trade_pct


def check_risk(request: Request, risk_pct: float | None) -> None:
    ceiling = risk_ceiling(request)
    if risk_pct is not None and ceiling is not None and risk_pct > ceiling:
        raise HTTPException(422, f"risk per trade is at most {ceiling:g}%")


def account_dict(request: Request, acct, with_secret: set[int]) -> dict:
    """An account row with its bot's live status; never the password."""
    b = bus(request).for_account(acct.id)
    age = b.heartbeat_age()
    info = (b.read_state() or {}).get("account") or {}
    return {"id": acct.id, "label": acct.label, "user_id": acct.user_id, "broker": acct.broker,
            "mt5_login": acct.mt5_login, "mt5_server": acct.mt5_server, "status": acct.status,
            "risk_pct": acct.risk_pct, "allow_live": acct.allow_live, "close_on_suspend": acct.close_on_suspend,
            "node": acct.node, "created_at": acct.created_at.isoformat(),
            "password_on_file": acct.id in with_secret,
            "online": age is not None and age <= request.app.state.settings.heartbeat_stale_s,
            "heartbeat_age_s": age, "mode": b.read_mode().value, "equity": info.get("equity"),
            "currency": info.get("currency"), "trade_mode": info.get("trade_mode")}


def _node_key(request: Request) -> str:
    key = request.app.state.settings.node_public_key
    if not sealed.valid_public_key(key):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the server cannot store MT5 passwords yet: the "
                            "owner must set NODE_PUBLIC_KEY (scripts/node_keys.py)")
    return key


class ConnectIn(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    mt5_login: int = Field(gt=0)
    mt5_server: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=1, max_length=100)

    @field_validator("mt5_server")
    @classmethod
    def _exness(cls, v: str) -> str:
        v = v.strip()
        if not v.lower().startswith("exness"):
            raise ValueError("only Exness accounts for now: the server name starts with Exness (e.g. Exness-MT5Trial9)")
        return v


class AccountIn(BaseModel):
    label: str | None = Field(None, min_length=1, max_length=80)
    risk_pct: float | None = Field(None, gt=0, le=100)


class PasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=100)


@router.get("/me")
def me(request: Request, p: Principal = Depends(current_user)) -> dict:
    """The principal, its accounts (an admin: every account) and whether Telegram is linked."""
    r, settings = repo(request), request.app.state.settings
    accts = r.accounts() if p.is_admin else r.accounts(user_id=p.user_id)
    with_secret = r.accounts_with_secret()
    user = r.get_user(p.user_id) if p.user_id is not None else None
    return {"name": p.name, "role": p.role, "user_id": p.user_id,
            "accounts": [account_dict(request, a, with_secret) for a in accts],
            "telegram_linked": bool(user.telegram_chat_id) if user else bool(settings.telegram_chat_id),
            "telegram_bot": telegram_bot_name(request),
            "access_until": user.access_until.isoformat() if user and user.access_until else None,
            "risk_ceiling_pct": risk_ceiling(request)}


@router.post("/accounts")
def connect(body: ConnectIn, request: Request, p: Principal = Depends(current_user)) -> dict:
    """Connect an MT5 account: pending until an admin activates it."""
    key = _node_key(request)
    r = repo(request)
    if any(a.mt5_login == body.mt5_login and a.mt5_server == body.mt5_server and a.status != "suspended"
           for a in r.accounts()):
        raise HTTPException(status.HTTP_409_CONFLICT, "this MT5 account is already connected")
    acct_id = r.add_account(body.label.strip(), user_id=p.user_id, broker="exness", mt5_login=body.mt5_login,
                            mt5_server=body.mt5_server, node="local", status="pending", allow_live=False,
                            close_on_suspend=False)
    r.set_account_secret(acct_id, sealed.key_id(key), sealed.seal(body.password, key))
    audit(request, p.name, "account_connected", {"label": body.label, "mt5_login": body.mt5_login,
                                                  "mt5_server": body.mt5_server}, r.for_account(acct_id))
    bus(request).publish_event(EventType.ALERT, {
        "title": "MT5 account waiting for activation",
        "message": f"{p.name} connected {body.label} ({body.mt5_login} on {body.mt5_server}). Activate it on the "
                   f"dashboard's Accounts page."})
    return account_dict(request, r.get_account(acct_id), {acct_id})


@router.patch("/accounts/{account_id}")
def update(account_id: int, body: AccountIn, request: Request, p: Principal = Depends(current_user)) -> dict:
    r = repo(request)
    own_account(r, p, account_id)
    fields = body.model_dump(include=body.model_fields_set)
    if "risk_pct" in fields:
        check_risk(request, fields["risk_pct"])
    if "label" in fields and fields["label"] is None:
        del fields["label"]
    if fields:
        r.update_account(account_id, **fields)
        audit(request, p.name, "account_updated", fields, r.for_account(account_id))
    return account_dict(request, r.get_account(account_id), r.accounts_with_secret())


@router.post("/accounts/{account_id}/password")
def set_password(account_id: int, body: PasswordIn, request: Request, p: Principal = Depends(current_user)) -> dict:
    """Replace the account's stored MT5 password (e.g. after changing it at Exness)."""
    key = _node_key(request)
    r = repo(request)
    own_account(r, p, account_id)
    r.set_account_secret(account_id, sealed.key_id(key), sealed.seal(body.password, key))
    audit(request, p.name, "account_password_replaced", None, r.for_account(account_id))
    return {"ok": True}


@router.post("/me/telegram-code")
def telegram_code(request: Request, p: Principal = Depends(current_user)) -> dict:
    """A one-time code (30 min) that links a Telegram chat to this user: send `/start <code>` to the bot, or open
    the t.me link (scan its QR code with a phone) and tap Start."""
    if p.user_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "the owner's chat is TELEGRAM_CHAT_ID in .env")
    code, expires = "t_" + secrets.token_urlsafe(12), utcnow() + TELEGRAM_CODE_TTL
    repo(request).update_user(p.user_id, link_code=code, link_expires_at=expires)
    audit(request, p.name, "telegram_code", None)
    bot = telegram_bot_name(request)
    link = f"https://t.me/{bot}?start={code}" if bot else None
    return {"code": code, "expires_at": expires.isoformat(), "bot": bot, "link": link,
            "qr_svg": mfa.qr_svg(link) if link else None}


@router.post("/me/telegram-unlink")
def telegram_unlink(request: Request, p: Principal = Depends(current_user)) -> dict:
    if p.user_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "the owner's chat is TELEGRAM_CHAT_ID in .env")
    repo(request).update_user(p.user_id, telegram_chat_id=None)
    audit(request, p.name, "telegram_unlinked", None)
    return {"ok": True}
