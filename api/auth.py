"""Logins with JWT (FR-18, FR-28, NFR-5): the .env owner (the bootstrap admin) and invited users.

A token's subject is its principal: `owner` for the .env owner login, `u:<id>` for a user. Every request re-reads
the user, so a suspension or an ended `access_until` takes effect at once. Access tokens are only issued after the
second factor (api/mfa.py, api/routes/session.py); the short-lived `mfa` token of the first step opens nothing else.

Set or change the dashboard password (stores the hash in .env, restarts the API):
    .venv/bin/python -m api.auth set-password
Remove the owner's 2FA (lost phone, no recovery code left; the next login enrols again):
    .venv/bin/python -m api.auth reset-2fa
"""

from __future__ import annotations

import getpass
import hmac
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ALGO = "HS256"
TOKEN_TTL_S = 12 * 3600
MFA_TTL_S = 300  # the password step's token: enough to type a code or scan the QR code
OWNER = "owner"  # principal id (JWT subject) of the .env owner login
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
    """The plain OWNER_PASSWORD from .env if set (what the owner typed there wins), else OWNER_PASSWORD_HASH."""
    plain = _plain(settings.owner_password)
    if plain:
        return hmac.compare_digest(password.encode(), plain.encode())
    return verify_password(password, settings.owner_password_hash or "")


def owner_login_configured(settings) -> bool:
    return bool(settings.owner_password_hash or _plain(settings.owner_password))


def create_token(sub: str, secret: str, ttl_s: int = TOKEN_TTL_S, typ: str = "access") -> str:
    now = int(time.time())
    return jwt.encode({"sub": sub, "typ": typ, "iat": now, "exp": now + ttl_s}, secret, algorithm=ALGO)


def decode_token(token: str, secret: str, typ: str = "access") -> str:
    """The token's subject. A token of another type (an `mfa` token where an access token is needed) is refused."""
    try:
        claims = jwt.decode(token, secret, algorithms=[ALGO])
    except jwt.PyJWTError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token") from e
    if claims.get("typ") != typ:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token")
    return claims["sub"]


@dataclass(frozen=True)
class Principal:
    id: str  # "owner" or "u:<user id>": the JWT subject and the auth_factors key
    name: str  # the owner's username or the user's email: the audit actor
    role: str  # admin | client
    user_id: int | None = None

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def user_problem(user, now: datetime | None = None) -> str | None:
    """Why this user may not use the bot now, or None."""
    if user is None:
        return "unknown user"
    if user.status == "suspended":
        return "your access is suspended"
    if user.status != "active" or not user.password_hash:
        return "invite not accepted yet"
    if user.access_until is not None and user.access_until <= (now or datetime.now(UTC)):
        return f"your access ended on {user.access_until:%Y-%m-%d}"
    return None


def principal_for(sub: str, settings, repo) -> Principal:
    """The principal of a token subject, re-read now (401 if it may not log in any more)."""
    if sub == OWNER:
        return Principal(OWNER, settings.owner_username, "admin")
    if sub.startswith("u:") and sub[2:].isdigit():
        user = repo.get_user(int(sub[2:]))
        problem = user_problem(user)
        if problem:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, problem)
        return Principal(sub, user.email, user.role, user.id)
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown user")


def current_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "login required")
    settings = request.app.state.settings
    sub = decode_token(creds.credentials, settings.jwt_secret.get_secret_value())
    return principal_for(sub, settings, request.app.state.repo)


def require_admin(p: Principal = Depends(current_user)) -> Principal:
    if not p.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admins only")
    return p


def set_password(env_path: str = ".env") -> None:
    """Ask for the dashboard password, store only its hash in .env (OWNER_PASSWORD blanked) and restart the API."""
    import re
    import subprocess
    from pathlib import Path

    pw = getpass.getpass("New dashboard password: ")
    if not pw or pw != getpass.getpass("Repeat: "):
        raise SystemExit("passwords empty or different: nothing changed")
    path = Path(env_path)
    text = path.read_text() if path.exists() else ""
    for key, value in (("OWNER_PASSWORD_HASH", f"'{hash_password(pw)}'"), ("OWNER_PASSWORD", "")):
        line = f"{key}={value}"
        text, n = re.subn(rf"(?m)^{key}=.*$", lambda m, line=line: line, text)
        if not n:
            text = text.rstrip("\n") + f"\n{line}\n"
    path.write_text(text)
    print("Saved (hash only). Restarting the API so it uses the new password...")
    subprocess.run(["docker", "compose", "up", "-d", "api"], check=False)
    print("Done: log in at http://localhost:8501 with your new password.")


def reset_owner_2fa() -> None:
    """Remove the owner's second factor (lost phone and no recovery code): the next login enrols a new one."""
    from bot.config import get_settings
    from db.repo import Repo

    repo = Repo(get_settings().database_url)
    removed = repo.delete_auth_factor(OWNER)
    repo.audit("system", "cli", "mfa_reset", {"principal": OWNER, "removed": removed})
    print("owner 2FA removed: the next dashboard login sets up a new authenticator" if removed
          else "the owner had no 2FA set up: nothing changed")


if __name__ == "__main__" and sys.argv[1:] == ["hash"]:
    pw = getpass.getpass("Owner password: ")
    if pw != getpass.getpass("Repeat: "):
        raise SystemExit("passwords differ")
    # single quotes keep the $ signs literal for both docker compose and python-dotenv
    print(f"OWNER_PASSWORD_HASH='{hash_password(pw)}'")
elif __name__ == "__main__" and sys.argv[1:] == ["set-password"]:
    set_password()
elif __name__ == "__main__" and sys.argv[1:] == ["reset-2fa"]:
    reset_owner_2fa()
