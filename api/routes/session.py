"""Login (FR-18, FR-28): a password, then the second factor (api/mfa.py), for the .env owner and invited users.

1. POST /auth/login {username, password} -> {mfa_token, mfa_required | enroll_required}; no access yet.
2. POST /auth/mfa {mfa_token, code} -> access token. A recovery code works in place of the 6-digit code.
   First time: POST /auth/mfa/enroll/start {mfa_token} -> QR code and secret, then
   POST /auth/mfa/enroll/confirm {mfa_token, code} -> access token and 10 recovery codes, shown once.
POST /auth/accept-invite {code, password} sets an invited user's password and continues at the 2FA set-up.

5 wrong passwords or codes for one login name within 15 minutes lock it until the window ends (429)."""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from api import mfa
from api.auth import (
    MFA_TTL_S,
    OWNER,
    Principal,
    check_owner_password,
    create_token,
    decode_token,
    hash_password,
    owner_login_configured,
    principal_for,
    verify_password,
)
from api.deps import audit, bus, repo
from bot.bus import EventType
from bot.domain import utcnow

router = APIRouter()

LOCK_AFTER = 5
LOCK_WINDOW_S = 900
MIN_PASSWORD = 10


class LoginIn(BaseModel):
    username: str
    password: str


class TokenIn(BaseModel):
    mfa_token: str


class CodeIn(TokenIn):
    code: str = Field(max_length=40)


class InviteIn(BaseModel):
    code: str = Field(max_length=60)
    password: str = Field(min_length=MIN_PASSWORD, max_length=200)


def _jwt_secret(settings) -> str:
    secret = settings.jwt_secret.get_secret_value()
    if len(secret) < 32:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "login not configured: set JWT_SECRET "
                            "(32+ characters) in .env, then restart the API")
    return secret


def _enc_key(settings) -> str:
    key = settings.auth_enc_key.get_secret_value()
    if not mfa.valid_key(key):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "2FA not configured: set AUTH_ENC_KEY in .env "
                            "(scripts/init_env.py makes one), then restart the API")
    return key


def fail_key(name: str) -> str:
    """Redis key counting a login name's failed attempts (the admin's Users page shows and clears it, FR-51)."""
    return f"auth:fail:{name.strip().lower()[:200]}"


_fail_key = fail_key


def _check_lock(request: Request, name: str) -> None:
    n = bus(request).r.get(_fail_key(name))
    if n is not None and int(n) >= LOCK_AFTER:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many failed attempts: try again in 15 minutes")


def _failed(request: Request, name: str, action: str) -> None:
    r, key = bus(request).r, _fail_key(name)
    if r.incr(key) == 1:
        r.expire(key, LOCK_WINDOW_S)
    audit(request, name[:40], action, None)


def _second_step(request: Request, p: Principal, secret: str) -> dict:
    factor = repo(request).auth_factor(p.id)
    enrolled = factor is not None and factor.enabled_at is not None
    return {"mfa_token": create_token(p.id, secret, MFA_TTL_S, typ="mfa"), "mfa_required": enrolled,
            "enroll_required": not enrolled}


def _mfa_principal(request: Request, token: str) -> tuple[Principal, str, str]:
    settings = request.app.state.settings
    secret, key = _jwt_secret(settings), _enc_key(settings)
    sub = decode_token(token, secret, typ="mfa")
    return principal_for(sub, settings, repo(request)), secret, key


def _totp_secret(secret_enc: str, key: str) -> str:
    try:
        return mfa.decrypt(secret_enc, key)
    except ValueError as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from e


def _issue(request: Request, p: Principal, secret: str, action: str = "login") -> dict:
    bus(request).r.delete(_fail_key(p.name))
    if p.user_id is not None:
        repo(request).update_user(p.user_id, last_login_at=utcnow())
    audit(request, p.name, action, None)
    return {"access_token": create_token(p.id, secret), "token_type": "bearer"}


@router.post("/auth/login")
def login(body: LoginIn, request: Request) -> dict:
    settings = request.app.state.settings
    secret = _jwt_secret(settings)
    _enc_key(settings)
    name = body.username.strip()
    _check_lock(request, name)
    sub = None
    if name == settings.owner_username:
        if not owner_login_configured(settings):
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "administrator login not configured: set "
                                "OWNER_PASSWORD in .env, then restart the API")
        if check_owner_password(body.password, settings):
            sub = OWNER
    else:
        user = repo(request).user_by_email(name)
        if user is not None and user.password_hash and verify_password(body.password, user.password_hash):
            sub = f"u:{user.id}"
    if sub is None:
        _failed(request, name, "login_failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong username or password")
    return _second_step(request, principal_for(sub, settings, repo(request)), secret)


@router.post("/auth/mfa")
def verify_code(body: CodeIn, request: Request) -> dict:
    p, secret, key = _mfa_principal(request, body.mfa_token)
    _check_lock(request, p.name)
    r = repo(request)
    factor = r.auth_factor(p.id)
    if factor is None or factor.enabled_at is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "2FA is not set up yet: set it up first")
    if mfa.looks_like_recovery(body.code):
        left = mfa.use_recovery((factor.recovery or {}).get("hashes", []), body.code)
        if left is not None:
            r.save_auth_factor(p.id, recovery={"hashes": left})
            return {**_issue(request, p, secret, "login_recovery_code"), "recovery_codes_left": len(left)}
    else:
        step = mfa.matching_step(_totp_secret(factor.secret_enc, key), body.code, time.time())
        if step is not None and r.use_totp_step(p.id, step):
            return _issue(request, p, secret)
    _failed(request, p.name, "mfa_failed")
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong or already used code")


@router.post("/auth/mfa/enroll/start")
def enroll_start(body: TokenIn, request: Request) -> dict:
    p, _, key = _mfa_principal(request, body.mfa_token)
    factor = repo(request).auth_factor(p.id)
    if factor is not None and factor.enabled_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "2FA is already set up")
    totp = mfa.new_secret()
    repo(request).save_auth_factor(p.id, secret_enc=mfa.encrypt(totp, key), enabled_at=None, last_step=None,
                                   recovery={})
    uri = mfa.provisioning_uri(totp, p.name)
    return {"secret": totp, "uri": uri, "qr_svg": mfa.qr_svg(uri)}


@router.post("/auth/mfa/enroll/confirm")
def enroll_confirm(body: CodeIn, request: Request) -> dict:
    p, secret, key = _mfa_principal(request, body.mfa_token)
    _check_lock(request, p.name)
    r = repo(request)
    factor = r.auth_factor(p.id)
    if factor is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "start the 2FA set-up first")
    if factor.enabled_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "2FA is already set up")
    step = mfa.matching_step(_totp_secret(factor.secret_enc, key), body.code, time.time())
    if step is None or not r.use_totp_step(p.id, step):
        _failed(request, p.name, "mfa_enroll_failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong code: check the phone's clock and type the newest "
                            "code")
    codes, hashes = mfa.new_recovery_codes()
    r.save_auth_factor(p.id, enabled_at=utcnow(), recovery={"hashes": hashes})
    audit(request, p.name, "mfa_enrolled", None)
    return {**_issue(request, p, secret), "recovery_codes": codes}


INVITE_INVALID = "this invite link is invalid or has expired: ask for a new one"


def _invited(request: Request, code: str):
    """The user a live invite link belongs to; 400 when it is unknown, used, expired or suspended, 403 when their
    access already ended (the link is then left unused, FR-51)."""
    code = code.strip()
    user = repo(request).user_by_link_code(code) if code.startswith("i_") else None
    if (user is None or user.status == "suspended" or user.link_expires_at is None
            or user.link_expires_at <= utcnow()):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, INVITE_INVALID)
    if user.access_until is not None and user.access_until <= utcnow():
        raise HTTPException(status.HTTP_403_FORBIDDEN, "your access has ended: ask the administrator to extend it")
    return user


@router.get("/auth/invite/{code}")
def invite_info(code: str, request: Request) -> dict:
    """Who an invite link is for, so its page shows the login being set up (no password needed: the link itself
    is the secret)."""
    user = _invited(request, code)
    return {"email": user.email, "name": user.name, "expires_at": user.link_expires_at.isoformat(),
            "first_time": user.password_hash is None}


@router.post("/auth/accept-invite")
def accept_invite(body: InviteIn, request: Request) -> dict:
    settings = request.app.state.settings
    secret = _jwt_secret(settings)
    _enc_key(settings)
    r = repo(request)
    user = _invited(request, body.code)
    r.update_user(user.id, password_hash=hash_password(body.password), status="active", link_code=None,
                  link_expires_at=None)
    audit(request, user.email, "invite_accepted", None)
    bus(request).publish_event(EventType.ALERT, {"title": "Invite accepted",
                                                 "message": f"{user.email} set a password and is setting up 2FA."})
    return {**_second_step(request, principal_for(f"u:{user.id}", settings, r), secret), "email": user.email}
