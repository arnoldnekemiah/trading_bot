"""A principal's own view (FR-29): who am I, my MT5 accounts, connecting one, its risk % and password, Telegram.

A client connects an Exness MT5 account here; it waits as `pending` until an admin activates it. The MT5 password is
sealed to the trading node's key at once (bot/sealed.py) and never appears in a response, the audit log or a log."""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass, field
from datetime import timedelta

import redis
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator

from api import mfa
from api.access import own_account
from api.auth import Principal, current_user
from api.deps import audit, bus, repo
from api.routes.read import shown_off_reason
from bot import sealed
from bot.bus import EventType
from bot.config import RiskConfig, load_risk_config
from bot.domain import utcnow
from bot.instruments import ai_pairs, client_symbols, normalise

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


def _risk_cfg(request: Request) -> RiskConfig:
    active = repo(request).active_config("risk")
    return RiskConfig.model_validate(active[1]) if active else load_risk_config(request.app.state.settings.config_dir)


def risk_ceiling(request: Request) -> float | None:
    """The administrator's risk per trade (active risk config): no account may risk more."""
    return _risk_cfg(request).limits.risk_per_trade_pct


def default_risk(request: Request, acct, cfg: RiskConfig | None = None) -> float | None:
    """The risk per trade an account uses while its client keeps "Default" (Engine._account_risk): the
    administrator's live default for a client account allowed to trade live, else the risk config's value.
    `cfg`: the active risk config when the caller already read it."""
    cfg = cfg or _risk_cfg(request)
    ceiling = cfg.limits.risk_per_trade_pct
    live = cfg.live_default_risk_pct if acct.user_id is not None and acct.allow_live else None
    return ceiling if live is None or ceiling is None else min(live, ceiling)


def check_risk(request: Request, risk_pct: float | None) -> None:
    ceiling = risk_ceiling(request)
    if risk_pct is not None and ceiling is not None and risk_pct > ceiling:
        raise HTTPException(422, f"risk per trade is at most {ceiling:g}%")


def check_ai_symbols(request: Request, symbols: list[str] | None) -> list[str] | None:
    """A client's AI pairs (FR-39): None (every offered pair) or a choice within the administrator's client list."""
    if symbols is None:
        return None
    chosen, offered = normalise(symbols), client_symbols(repo(request))
    extra = [s for s in chosen if s not in offered]
    if extra:
        raise HTTPException(422, f"not offered to client accounts: {', '.join(extra)} (offered: "
                                 f"{', '.join(offered) or 'none yet'})")
    return chosen


@dataclass
class AccountsContext:
    """What every account row of one answer shares, read ONCE (FR-57): the active risk config, the client
    instruments, and each account's bot as Redis has it (heartbeat age, state, mode) from one Redis round trip.
    account_dict used to read all of these again for every account: three Redis reads and two database reads
    (one of them validating the whole risk config) per row, on every page click."""

    risk: RiskConfig
    offered: list[str]
    live: dict[int, tuple[float | None, dict, str]] = field(default_factory=dict)  # id -> (age, state, mode)


def bots_live(request: Request, account_ids: list[int]) -> dict[int, tuple[float | None, dict, str]]:
    """{account id: (heartbeat age in seconds or None, the bot's published state, its mode)} for every account, in
    one pipeline (what Bus.heartbeat_age / read_state / read_mode give, one account and one read at a time)."""
    b = bus(request)
    views = [b.for_account(i) for i in account_ids]
    pipe = b.r.pipeline()
    for v in views:
        pipe.get(v.heartbeat_key)
        pipe.get(v.state_key)
        pipe.get(v.mode_key)
    raw, now, out = pipe.execute(), time.time(), {}
    for n, account_id in enumerate(account_ids):
        hb, state, mode = raw[3 * n:3 * n + 3]
        age = now - json.loads(hb)["ts"] if hb else None
        out[account_id] = (age, json.loads(state) if state else {}, mode or "off")
    return out


def accounts_context(request: Request, accts: list) -> AccountsContext:
    return AccountsContext(_risk_cfg(request), client_symbols(repo(request)),
                           bots_live(request, [a.id for a in accts]))


def account_dict(request: Request, acct, with_secret: set[int], ctx: AccountsContext | None = None) -> dict:
    """An account row with its bot's live status (Overview) and its instruments; never the password. `ctx`: the
    shared reads of a list of accounts (accounts_context); without it they are made for this one account."""
    ctx = ctx or accounts_context(request, [acct])
    age, state, mode = ctx.live.get(acct.id) or bots_live(request, [acct.id])[acct.id]
    info, today = state.get("account") or {}, state.get("today") or {}
    client = acct.user_id is not None  # the administrator's own accounts are not limited to the client list
    offered = ctx.offered if client else None
    return {"id": acct.id, "label": acct.label, "user_id": acct.user_id, "broker": acct.broker,
            "mt5_login": acct.mt5_login, "mt5_server": acct.mt5_server, "status": acct.status,
            "risk_pct": acct.risk_pct, "allow_live": acct.allow_live, "close_on_suspend": acct.close_on_suspend,
            "node": acct.node, "created_at": acct.created_at.isoformat(),
            "password_on_file": acct.id in with_secret,
            "online": age is not None and age <= request.app.state.settings.heartbeat_stale_s,
            "heartbeat_age_s": age, "mode": mode, "equity": info.get("equity"),
            # why it is Off (FR-56): the Overview lists an account that fell back by itself. Only while it IS Off
            "off_reason": shown_off_reason(request, state.get("off_reason")) if mode == "off" else None,
            "currency": info.get("currency"), "trade_mode": info.get("trade_mode"),
            "ai_auto": bool(state.get("ai_auto")), "pnl_today": today.get("pnl"), "pnl_pct": today.get("pnl_pct"),
            "open_trades": (state.get("risk_budget") or {}).get("open_trades"),
            "pending_approvals": state.get("pending_approvals") or 0,
            # execution fidelity and limits (FR-46, FR-51): the Overview's "Needs attention" list reads these
            "spread_paused": sorted(state.get("spread_paused") or {}), "missed_candles": state.get("missed_candles"),
            "disconnects_today": state.get("disconnects_today"), "risk_missing": state.get("risk_missing") or [],
            "risk_budget": state.get("risk_budget") or {},
            "ai_symbols": acct.ai_symbols, "offered": offered,
            "default_risk_pct": default_risk(request, acct, ctx.risk),
            "ai_pairs": ai_pairs(acct.ai_symbols, offered) if client else None}


def _node_key(request: Request) -> str:
    key = request.app.state.settings.node_public_key
    if not sealed.valid_public_key(key):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the server cannot store MT5 passwords yet: the "
                            "administrator must set NODE_PUBLIC_KEY (scripts/node_keys.py)")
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
    ai_symbols: list[str] | None = Field(None, max_length=50)  # the AI scanner's pairs; null = every offered pair


class PasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=100)


def _mfa_on(r, principal: str) -> bool:
    factor = r.auth_factor(principal)
    return factor is not None and factor.enabled_at is not None


@router.get("/me")
def me(request: Request, p: Principal = Depends(current_user)) -> dict:
    """The principal, its accounts (an admin: every account) and whether Telegram is linked."""
    r, settings = repo(request), request.app.state.settings
    accts = r.accounts() if p.is_admin else r.accounts(user_id=p.user_id)
    with_secret = r.accounts_with_secret()
    user = r.get_user(p.user_id) if p.user_id is not None else None
    ctx = accounts_context(request, accts)
    return {"name": p.name, "role": p.role, "user_id": p.user_id,
            "accounts": [account_dict(request, a, with_secret, ctx) for a in accts],
            "telegram_linked": bool(user.telegram_chat_id) if user else bool(settings.telegram_chat_id),
            "telegram_bot": telegram_bot_name(request),
            "access_until": user.access_until.isoformat() if user and user.access_until else None,
            "risk_ceiling_pct": ctx.risk.limits.risk_per_trade_pct, "client_instruments": ctx.offered,
            "mfa": _mfa_on(r, p.id)}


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
    if "ai_symbols" in fields:
        fields["ai_symbols"] = check_ai_symbols(request, fields["ai_symbols"])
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
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "the administrator's chat is TELEGRAM_CHAT_ID in .env")
    code, expires = "t_" + secrets.token_urlsafe(12), utcnow() + TELEGRAM_CODE_TTL
    repo(request).update_user(p.user_id, telegram_code=code, telegram_code_expires_at=expires)  # invite link kept
    audit(request, p.name, "telegram_code", None)
    bot = telegram_bot_name(request)
    link = f"https://t.me/{bot}?start={code}" if bot else None
    return {"code": code, "expires_at": expires.isoformat(), "bot": bot, "link": link,
            "qr_svg": mfa.qr_svg(link) if link else None}


@router.post("/me/telegram-unlink")
def telegram_unlink(request: Request, p: Principal = Depends(current_user)) -> dict:
    if p.user_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "the administrator's chat is TELEGRAM_CHAT_ID in .env")
    repo(request).update_user(p.user_id, telegram_chat_id=None)
    audit(request, p.name, "telegram_unlinked", None)
    return {"ok": True}
