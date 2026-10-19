"""Single owner login with JWT (FR-18, NFR-5).

Set or change the dashboard password (stores the hash in .env, restarts the API):
    .venv/bin/python -m api.auth set-password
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
    """The plain OWNER_PASSWORD from .env if set (what the owner typed there wins), else OWNER_PASSWORD_HASH."""
    plain = _plain(settings.owner_password)
    if plain:
        return hmac.compare_digest(password.encode(), plain.encode())
    return verify_password(password, settings.owner_password_hash or "")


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


if __name__ == "__main__" and sys.argv[1:] == ["hash"]:
    pw = getpass.getpass("Owner password: ")
    if pw != getpass.getpass("Repeat: "):
        raise SystemExit("passwords differ")
    # single quotes keep the $ signs literal for both docker compose and python-dotenv
    print(f"OWNER_PASSWORD_HASH='{hash_password(pw)}'")
elif __name__ == "__main__" and sys.argv[1:] == ["set-password"]:
    set_password()
