"""Single owner login with JWT (FR-18, NFR-5).

Create the password hash for .env with:  .venv/bin/python -m api.auth hash
"""

from __future__ import annotations

import getpass
import hmac
import sys
import time

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ALGO = "HS256"
TOKEN_TTL_S = 12 * 3600
_hasher = PasswordHasher()
_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    if not password_hash:
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def _plain(value) -> str:
    """SecretStr or str -> str ('' if unset)."""
    if value is None:
        return ""
    return value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)


def check_owner_password(password: str, settings) -> bool:
    """OWNER_PASSWORD_HASH (argon2) if set, else the plain OWNER_PASSWORD from .env (constant-time compare)."""
    if settings.owner_password_hash:
        return verify_password(password, settings.owner_password_hash)
    plain = _plain(settings.owner_password)
    return bool(plain) and hmac.compare_digest(password.encode(), plain.encode())


def owner_login_configured(settings) -> bool:
    return bool(settings.owner_password_hash or _plain(settings.owner_password))


def create_token(username: str, secret: str, ttl_s: int = TOKEN_TTL_S) -> str:
    now = int(time.time())
    return jwt.encode({"sub": username, "iat": now, "exp": now + ttl_s}, secret, algorithm=ALGO)


def decode_token(token: str, secret: str) -> str:
    try:
        return jwt.decode(token, secret, algorithms=[ALGO])["sub"]
    except jwt.PyJWTError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token") from e


def current_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> str:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "login required")
    settings = request.app.state.settings
    user = decode_token(creds.credentials, settings.jwt_secret.get_secret_value())
    if user != settings.owner_username:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not the owner")
    return user


if __name__ == "__main__" and sys.argv[1:] == ["hash"]:
    pw = getpass.getpass("Owner password: ")
    if pw != getpass.getpass("Repeat: "):
        raise SystemExit("passwords differ")
    # single quotes keep the $ signs literal for both docker compose and python-dotenv
    print(f"OWNER_PASSWORD_HASH='{hash_password(pw)}'")
