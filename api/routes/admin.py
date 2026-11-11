"""Users and accounts, for admins (FR-28): invite, activate, suspend, access end dates and 2FA reset; account
activation, suspension and risk %. Every write is audited.

Invites are one-time links (`{PUBLIC_URL}/?invite=i_...`, 7 days) that the admin sends however they like; the user
sets a password and an authenticator there. Suspending a user suspends their accounts and switches their bots Off;
each executor also checks its own access every minute (bot/engine.py), so nothing depends on this call reaching it."""

from __future__ import annotations

import contextlib
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, ValidationError, field_validator

from api.access import scope_for
from api.auth import Principal, require_admin
from api.deps import audit, bus, repo, send_command
from api.routes.accounts import account_dict, accounts_context, check_ai_symbols, check_risk
from api.routes.configs import reload_bots
from api.routes.session import LOCK_AFTER, fail_key
from bot.bus import OWNER_ACCOUNT, CommandType, EventType
from bot.config import RiskConfig, load_risk_config
from bot.domain import utcnow
from bot.instruments import CLIENT_INSTRUMENTS, NO_CRYPTO, client_symbols, is_crypto, normalise
from bot.strategy_admin import strategy_names

router = APIRouter(prefix="/admin")

INVITE_TTL = timedelta(days=7)
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _aware(dt: datetime | None) -> datetime | None:
    """Timestamps are UTC: a date without a zone is read as UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


class InviteIn(BaseModel):
    email: str = Field(max_length=200)
    name: str | None = Field(None, max_length=80)
    access_until: datetime | None = None
    role: Literal["client", "admin"] = "client"

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip().lower()
        if not EMAIL.match(v):
            raise ValueError("not an email address")
        return v


class UserIn(BaseModel):
    name: str | None = Field(None, max_length=80)
    access_until: datetime | None = None  # sent as null: no end date
    role: Literal["client", "admin"] | None = None  # FR-51: never your own


class ActivateIn(BaseModel):
    accounts: bool = False  # also re-activate the user's suspended accounts that can run (FR-51)


class AccountAdminIn(BaseModel):
    label: str | None = Field(None, min_length=1, max_length=80)
    risk_pct: float | None = Field(None, gt=0, le=100)
    close_on_suspend: bool | None = None
    # live (real-money) trading for this account: its executor also needs ALLOW_LIVE=true in its own environment;
    # allowing takes effect at its next start, withdrawing within a minute (Engine.recheck_live)
    allow_live: bool | None = None
    ai_symbols: list[str] | None = Field(None, max_length=50)  # the account's AI pairs; null = every offered pair


class InstrumentsIn(BaseModel):
    symbols: list[str] = Field(max_length=50)  # the pairs client accounts may trade (FR-39)
    comment: str | None = Field(None, max_length=200)
    # FR-54: the page's other changes, saved in the same transaction as the list. Only the pairs named change;
    # None (or 0) removes a pair's spread cap (every order on it is then blocked) or its own deviation
    caps: dict[str, float | None] | None = None
    deviations: dict[str, int | None] | None = None
    base_risk_version: int | None = None  # the risk version the page was drawn from (409 when it moved on)


def _user(request: Request, user_id: int):
    u = repo(request).get_user(user_id)
    if u is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    return u


def _account(request: Request, account_id: int):
    a = repo(request).get_account(account_id)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "account not found")
    return a


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def user_dict(u, factors: dict, n_accounts: int, lock: dict | None = None) -> dict:
    f = factors.get(f"u:{u.id}")
    invite = bool(u.link_code and u.link_code.startswith("i_"))
    iso = _iso
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "status": u.status,
            "access_until": iso(u.access_until), "created_at": iso(u.created_at), "last_login_at": iso(u.last_login_at),
            "telegram_linked": u.telegram_chat_id is not None, "mfa": f is not None and f.enabled_at is not None,
            "invite_pending": invite, "invite_expires_at": iso(u.link_expires_at) if invite else None,
            "accepted": u.password_hash is not None, "accounts": n_accounts,
            "locked": bool((lock or {}).get("locked")), "lock_seconds": (lock or {}).get("seconds")}


def _locks(request: Request, emails: list[str]) -> dict[str, dict]:
    """{email: is this login locked by failed attempts (FR-28 lockout), and for how many more seconds}, for all
    of them in one Redis round trip (FR-57: the Users page asked once or twice per user on every rerun)."""
    pipe = bus(request).r.pipeline()
    for email in emails:
        key = fail_key(email)
        pipe.get(key)
        pipe.ttl(key)
    raw, out = pipe.execute(), {}
    for n, email in enumerate(emails):
        count, ttl = raw[2 * n], raw[2 * n + 1]
        locked = count is not None and int(count) >= LOCK_AFTER
        out[email] = {"locked": locked, "seconds": ttl if locked and ttl and ttl > 0 else None}
    return out


def _lock(request: Request, email: str) -> dict:
    return _locks(request, [email])[email]


def _one_user(request: Request, user_id: int) -> dict:
    r = repo(request)
    u = r.get_user(user_id)
    return user_dict(u, r.auth_factors(), len(r.accounts(user_id=user_id)), _lock(request, u.email))


def _not_yourself(p: Principal, user_id: int, what: str) -> None:
    if p.user_id is not None and p.user_id == user_id:
        raise HTTPException(status.HTTP_409_CONFLICT, f"you cannot {what} yourself: ask another administrator")


def _invite(request: Request, user_id: int) -> dict:
    code, expires = "i_" + secrets.token_urlsafe(24), utcnow() + INVITE_TTL
    repo(request).update_user(user_id, link_code=code, link_expires_at=expires)
    url = f"{request.app.state.settings.public_url.rstrip('/')}/?invite={code}"
    return {**_one_user(request, user_id), "invite_url": url}


def _switch_off(request: Request, p: Principal, account_id: int, reason: str) -> str:
    """Ask the account's bot to go Off now (if it runs); its own access check stops it anyway within a minute."""
    sc = scope_for(request, p, account_id)
    if not sc.bus.bot_online(request.app.state.settings.heartbeat_stale_s):
        return "bot not running"
    try:
        ack = send_command(request, p.name, CommandType.SET_MODE, {"mode": "off", "reason": reason}, scope=sc)
    except HTTPException as e:
        return str(e.detail)
    return ack["message"]


# ------------------------------------------------------------------ users


@router.get("/users")
def list_users(request: Request, p: Principal = Depends(require_admin)) -> list[dict]:
    r = repo(request)
    factors, counts = r.auth_factors(), {}
    for a in r.accounts():
        counts[a.user_id] = counts.get(a.user_id, 0) + 1
    users = r.users()
    locks = _locks(request, [u.email for u in users])
    return [user_dict(u, factors, counts.get(u.id, 0), locks[u.email]) for u in users]


@router.post("/users")
def invite(body: InviteIn, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Create an invited user; the answer holds the one-time invite link to send them."""
    r = repo(request)
    if r.user_by_email(body.email) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "a user with this email already exists")
    if body.email == request.app.state.settings.owner_username.lower():
        raise HTTPException(status.HTTP_409_CONFLICT, "that is the administrator's login name")
    user_id = r.add_user(body.email, name=body.name, role=body.role, status="invited",
                         access_until=_aware(body.access_until))
    audit(request, p.name, "user_invited", {"user_id": user_id, "email": body.email, "role": body.role,
                                            "access_until": str(body.access_until) if body.access_until else None})
    return _invite(request, user_id)


@router.post("/users/{user_id}/reinvite")
def reinvite(user_id: int, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """A fresh invite link (also the way to reset a forgotten password: the link sets a new one)."""
    u = _user(request, user_id)
    if u.status == "suspended":
        raise HTTPException(status.HTTP_409_CONFLICT, "activate the user first")
    audit(request, p.name, "user_reinvited", {"user_id": user_id, "email": u.email})
    return _invite(request, user_id)


@router.post("/users/{user_id}/activate")
def activate_user(user_id: int, request: Request, body: ActivateIn | None = None,
                  p: Principal = Depends(require_admin)) -> dict:
    """Lift a suspension. A user who never accepted their invite goes back to "invited" with a fresh invite link (a
    suspended invitee could otherwise never be restored, FR-51). With `accounts`, their suspended accounts that can
    run (MT5 login, server and password on file) are activated too; otherwise they stay suspended."""
    u = _user(request, user_id)
    r = repo(request)
    if not u.password_hash:
        r.update_user(user_id, status="invited")
        audit(request, p.name, "user_activated", {"user_id": user_id, "email": u.email, "invite": "new link"})
        return _invite(request, user_id)
    r.update_user(user_id, status="active")
    restarted = []
    if body is not None and body.accounts:
        with_secret = r.accounts_with_secret()
        for a in r.accounts(user_id=user_id):
            if a.status == "suspended" and a.mt5_login and a.mt5_server and a.id in with_secret:
                r.update_account(a.id, status="active")
                audit(request, p.name, "account_activated", {"label": a.label, "with_user": True}, r.for_account(a.id))
                _account_alert(request, a.id, a.label)
                restarted.append(a.id)
    audit(request, p.name, "user_activated", {"user_id": user_id, "email": u.email, "accounts": restarted})
    return {**_one_user(request, user_id), "accounts_activated": restarted}


@router.post("/users/{user_id}/suspend")
def suspend_user(user_id: int, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Suspend: no login, no Telegram, every account suspended and its bot switched Off (positions keep SL/TP)."""
    u = _user(request, user_id)
    _not_yourself(p, user_id, "suspend")
    r = repo(request)
    r.update_user(user_id, status="suspended", link_code=None, link_expires_at=None)
    stopped = {}
    for a in r.accounts(user_id=user_id):
        if a.status != "suspended":
            r.update_account(a.id, status="suspended")
            stopped[a.id] = _switch_off(request, p, a.id, f"user {u.email} suspended")
    audit(request, p.name, "user_suspended", {"user_id": user_id, "email": u.email, "accounts": stopped})
    return {**_one_user(request, user_id), "accounts_stopped": stopped}


@router.post("/users/{user_id}/reset-2fa")
def reset_2fa(user_id: int, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Remove the user's authenticator (lost phone): they set up a new one at their next login."""
    u = _user(request, user_id)
    removed = repo(request).delete_auth_factor(f"u:{user_id}")
    audit(request, p.name, "mfa_reset", {"user_id": user_id, "email": u.email, "removed": removed})
    return _one_user(request, user_id)


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserIn, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Rename, change the access end date or (never on yourself) the role."""
    u = _user(request, user_id)
    fields = body.model_dump(include=body.model_fields_set)
    if "access_until" in fields:
        fields["access_until"] = _aware(fields["access_until"])
    if fields.get("role") is None:
        fields.pop("role", None)
    elif fields["role"] != u.role:
        _not_yourself(p, user_id, "change the role of")
        audit(request, p.name, "user_role_changed", {"user_id": user_id, "email": u.email, "from": u.role,
                                                     "to": fields["role"]})
    else:
        fields.pop("role")
    if fields:
        repo(request).update_user(user_id, **fields)
        audit(request, p.name, "user_updated", {"user_id": user_id, "email": u.email,
                                                **{k: str(v) if v is not None else None for k, v in fields.items()}})
    return _one_user(request, user_id)


@router.delete("/users/{user_id}")
def withdraw_invite(user_id: int, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Withdraw an invite: only for a user who never set a password and has no account (FR-51). Anyone who has
    logged in is suspended instead, so their history stays."""
    u = _user(request, user_id)
    r = repo(request)
    if u.password_hash:
        raise HTTPException(status.HTTP_409_CONFLICT, "they accepted the invite: suspend them instead")
    if r.accounts(user_id=user_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "they have an MT5 account: suspend them instead")
    r.delete_auth_factor(f"u:{user_id}")
    r.delete_user(user_id)
    audit(request, p.name, "user_invite_withdrawn", {"user_id": user_id, "email": u.email})
    return {"ok": True, "id": user_id, "email": u.email}


@router.post("/users/{user_id}/unlock")
def unlock(user_id: int, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Clear the failed-login lock (5 failures in 15 minutes) of this user's login."""
    u = _user(request, user_id)
    cleared = bool(bus(request).r.delete(fail_key(u.email)))
    audit(request, p.name, "user_unlocked", {"user_id": user_id, "email": u.email, "was_locked": cleared})
    return _one_user(request, user_id)


@router.post("/users/{user_id}/telegram-unlink")
def admin_telegram_unlink(user_id: int, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Unlink the user's Telegram chat (a lost phone, a shared chat): they link again from My account."""
    u = _user(request, user_id)
    repo(request).update_user(user_id, telegram_chat_id=None, telegram_code=None, telegram_code_expires_at=None)
    audit(request, p.name, "telegram_unlinked", {"user_id": user_id, "email": u.email, "by": "administrator"})
    return _one_user(request, user_id)


ACTIVITY_SCAN = 3000  # newest audit rows searched for one user's activity


@router.get("/users/{user_id}/activity")
def user_activity(user_id: int, request: Request, limit: int = 100, p: Principal = Depends(require_admin)) -> list:
    """What this user did and what was done to them (FR-51): logins and failed logins, 2FA, invites, Telegram,
    their accounts, newest first. Rows where they are the actor, or whose details name them."""
    u = _user(request, user_id)
    r = repo(request)
    accounts = {a.id for a in r.accounts(user_id=user_id)}
    out = []
    for row in r.for_account(None).audit_log(ACTIVITY_SCAN):
        d = row.details if isinstance(row.details, dict) else {}
        if (row.actor == u.email or d.get("user_id") == user_id or d.get("email") == u.email
                or (row.account_id in accounts)):
            out.append({"id": row.id, "time": _iso(row.time), "account_id": row.account_id, "actor": row.actor,
                        "source": row.source, "action": row.action, "details": d})
            if len(out) >= limit:
                break
    return out


# ------------------------------------------------------------------ accounts


@router.get("/accounts")
def list_accounts(request: Request, p: Principal = Depends(require_admin)) -> list[dict]:
    r = repo(request)
    emails = {u.id: u.email for u in r.users()}
    with_secret = r.accounts_with_secret()
    accts = r.accounts()
    ctx = accounts_context(request, accts)
    return [{**account_dict(request, a, with_secret, ctx), "user_email": emails.get(a.user_id)} for a in accts]


@router.post("/accounts/{account_id}/activate")
def activate_account(account_id: int, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Allow the account to run: its executor may start (it boots in Off; the client chooses the mode)."""
    a = _account(request, account_id)
    r = repo(request)
    if a.user_id is not None:
        if not (a.mt5_login and a.mt5_server) or account_id not in r.accounts_with_secret():
            raise HTTPException(status.HTTP_409_CONFLICT, "the account has no MT5 login, server or password yet")
        u = r.get_user(a.user_id)
        if u is None or u.status != "active":
            raise HTTPException(status.HTTP_409_CONFLICT, "its user is not active")
    r.update_account(account_id, status="active")
    audit(request, p.name, "account_activated", {"label": a.label}, r.for_account(account_id))
    if a.user_id is not None:
        _account_alert(request, account_id, a.label)
    return {**account_dict(request, r.get_account(account_id), r.accounts_with_secret())}


def _account_alert(request: Request, account_id: int, label: str) -> None:
    """Tell the account's client (their Telegram follows the account's events) that it may run now."""
    with contextlib.suppress(Exception):  # an alert must never undo the activation
        bus(request).for_account(account_id).publish_event(EventType.ALERT, {
            "title": f"Account #{account_id} {label} is active",
            "message": "Your bot may start now. It starts in Off: choose Watch, Approve or Auto on the Live page."})


@router.post("/accounts/{account_id}/suspend")
def suspend_account(account_id: int, request: Request, p: Principal = Depends(require_admin)) -> dict:
    a = _account(request, account_id)
    if account_id == OWNER_ACCOUNT:
        raise HTTPException(status.HTTP_409_CONFLICT, "account 1 is the administrator's own bot: switch it Off instead")
    r = repo(request)
    r.update_account(account_id, status="suspended")
    result = _switch_off(request, p, account_id, "account suspended by an admin")
    audit(request, p.name, "account_suspended", {"label": a.label, "bot": result}, r.for_account(account_id))
    return {**account_dict(request, r.get_account(account_id), r.accounts_with_secret()), "bot": result}


@router.patch("/accounts/{account_id}")
def update_account(account_id: int, body: AccountAdminIn, request: Request,
                   p: Principal = Depends(require_admin)) -> dict:
    _account(request, account_id)
    fields = {k: v for k, v in body.model_dump(include=body.model_fields_set).items()
              if v is not None or k in ("risk_pct", "ai_symbols")}
    if "risk_pct" in fields:
        check_risk(request, fields["risk_pct"])
    if "ai_symbols" in fields:
        fields["ai_symbols"] = check_ai_symbols(request, fields["ai_symbols"])
    r = repo(request)
    if fields:
        r.update_account(account_id, **fields)
        audit(request, p.name, "account_updated", fields, r.for_account(account_id))
    return account_dict(request, r.get_account(account_id), r.accounts_with_secret())


# ------------------------------------------------------------------ instruments (FR-39)


def _instrument_table(request: Request) -> dict:
    """Every pair the bot knows (watchlist + strategy configs; never crypto), with its spread cap, strategies,
    whether the AI trades it by itself in Auto and whether client accounts may trade it; plus the risk config's
    trade-frequency limits."""
    r, settings = repo(request), request.app.state.settings
    active = r.active_config("risk")
    risk = RiskConfig.model_validate(active[1]) if active else load_risk_config(settings.config_dir)
    strategies: dict[str, list[str]] = {}
    for name in strategy_names():
        cfg = r.active_config(name)
        for sym in normalise((cfg[1] or {}).get("symbols") if cfg else []):
            strategies.setdefault(sym, []).append(name)
    watch = normalise(settings.watchlist_symbols)
    offered = client_symbols(r)
    known = normalise([*watch, *strategies, *offered])
    version = r.active_config(CLIENT_INSTRUMENTS)
    return {"version": version[0] if version else None, "risk_version": risk.version, "offered": offered,
            "ai": risk.ai.model_dump(), "rule_trades_per_day": risk.max_trades_per_symbol_per_day,
            "rule_trades_scope": risk.trades_per_day_scope,
            "scalp_trades_per_day": risk.scalp_trades_per_symbol_per_day, "limits": risk.limits.model_dump(),
            "brakes": {"max_weekly_loss_pct": risk.max_weekly_loss_pct, "max_open_risk_pct": risk.max_open_risk_pct,
                       "max_same_currency_direction": risk.max_same_currency_direction,
                       "strategy_pause": risk.strategy_pause.model_dump(), "drift_auto_pause": risk.drift_auto_pause},
            "instruments": [{"symbol": s, "watched": s in watch, "max_spread_points": risk.symbol(s).max_spread_points,
                             "deviation_points": risk.symbol(s).deviation_points,
                             "strategies": sorted(strategies.get(s, [])), "ai_auto": s in risk.ai.auto_symbols,
                             "offered": s in offered} for s in known]}


@router.get("/instruments")
def get_instruments(request: Request, p: Principal = Depends(require_admin)) -> dict:
    return _instrument_table(request)


@router.put("/instruments")
def put_instruments(body: InstrumentsIn, request: Request, p: Principal = Depends(require_admin)) -> dict:
    """Save the client list as a new version: client executors pick it up within a minute; every trade on a client
    account must be on it. With `caps` / `deviations` the risk config's per-pair values are saved as a new risk
    version in the same transaction (both or neither, FR-54), after everything was validated, and the
    administrator's bot is asked to reload once (`reload`, api/routes/configs.py reload_bots)."""
    table = _instrument_table(request)
    known = {i["symbol"]: i for i in table["instruments"]}
    if crypto := [str(s).upper() for s in body.symbols if is_crypto(s)]:
        raise HTTPException(422, f"{', '.join(crypto)}: {NO_CRYPTO}")
    symbols = normalise(body.symbols)
    caps = {str(k).upper(): (v or None) for k, v in (body.caps or {}).items()}
    devs = {str(k).upper(): (v or None) for k, v in (body.deviations or {}).items()}
    unknown = [s for s in [*symbols, *caps, *devs] if s not in known]
    if unknown:
        raise HTTPException(422, f"unknown to the bot: {', '.join(sorted(set(unknown)))} (add them to WATCHLIST or "
                                 f"a strategy first)")
    r = repo(request)
    items: list[tuple[str, dict, str | None]] = []
    risk_changes: list[str] = []
    if caps or devs:
        if body.base_risk_version is not None and body.base_risk_version != table["risk_version"]:
            raise HTTPException(status.HTTP_409_CONFLICT, "the risk config changed since you opened this page (now "
                                                          f"version {table['risk_version']}): reload the page")
        active = r.active_config("risk")
        data = dict(active[1]) if active else load_risk_config(request.app.state.settings.config_dir).model_dump()
        data.pop("version", None)
        syms = {k: dict(v or {}) for k, v in (data.get("symbols") or {}).items()}
        for sym, cap in caps.items():
            syms.setdefault(sym, {})["max_spread_points"] = cap
        for sym, dev in devs.items():
            syms.setdefault(sym, {})["deviation_points"] = dev
        try:
            model = RiskConfig.model_validate({**data, "symbols": syms})
        except ValidationError as e:
            raise HTTPException(422, [{"loc": ".".join(map(str, err["loc"])), "msg": err["msg"]}
                                      for err in e.errors()]) from e
        risk_changes = ([f"spread caps: {', '.join(sorted(caps))}"] if caps else []) + \
            ([f"deviation: {', '.join(sorted(devs))}"] if devs else [])
        items.append(("risk", model.model_dump(), body.comment or "Instruments: " + "; ".join(risk_changes)))
    if symbols != table["offered"] or not items:  # the list alone is always a new version, as before
        items.insert(0, (CLIENT_INSTRUMENTS, {"symbols": symbols}, body.comment))
    versions = r.save_configs(items, p.name)
    if CLIENT_INSTRUMENTS in versions:
        audit(request, p.name, "instruments_saved", {"version": versions[CLIENT_INSTRUMENTS], "symbols": symbols})
    reload = None
    if "risk" in versions:
        audit(request, p.name, "config_saved", {"name": "risk", "version": versions["risk"],
                                                "comment": "Instruments: " + "; ".join(risk_changes)})
        reload = reload_bots(request, p.name)
    table = _instrument_table(request)
    capped = {i["symbol"]: i["max_spread_points"] for i in table["instruments"]}
    warnings = [f"{s}: no spread cap, so every order on it is blocked" for s in symbols if capped.get(s) is None]
    return {**table, "warnings": warnings, "reload": reload, "saved": versions}
