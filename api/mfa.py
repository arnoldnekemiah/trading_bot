"""Second factor for every login (FR-28): codes from an authenticator app (Google Authenticator or any TOTP app)
and one-time recovery codes.

The TOTP secret is stored encrypted with AUTH_ENC_KEY (.env), so a database dump alone cannot produce codes; recovery
codes are stored as argon2 hashes and each one works once. Codes are 30 s TOTP steps; the step before and after are
accepted (clock drift), and a step is never accepted twice (repo.use_totp_step)."""

from __future__ import annotations

import base64
import binascii
import hmac
import secrets

import pyotp
import segno
from nacl.exceptions import CryptoError
from nacl.secret import SecretBox

from api.auth import hash_password, verify_password

ISSUER = "Neketrader"
STEP_S = 30
RECOVERY_CODES = 10


def new_key() -> str:
    """A fresh AUTH_ENC_KEY (32 random bytes, urlsafe base64)."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def valid_key(key: str | None) -> bool:
    try:
        return bool(key) and len(base64.urlsafe_b64decode(key)) == SecretBox.KEY_SIZE
    except (binascii.Error, ValueError):
        return False


def _box(key: str) -> SecretBox:
    if not valid_key(key):
        raise ValueError("AUTH_ENC_KEY must be 32 bytes, urlsafe base64 (scripts/init_env.py makes one)")
    return SecretBox(base64.urlsafe_b64decode(key))


def encrypt(secret: str, key: str) -> str:
    return base64.b64encode(_box(key).encrypt(secret.encode())).decode()


def decrypt(token: str, key: str) -> str:
    try:
        return _box(key).decrypt(base64.b64decode(token)).decode()
    except CryptoError as e:
        raise ValueError("cannot decrypt the 2FA secret: AUTH_ENC_KEY changed since it was enrolled") from e


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, label: str) -> str:
    return pyotp.TOTP(secret, interval=STEP_S).provisioning_uri(name=label, issuer_name=ISSUER)


def qr_svg(uri: str) -> str:
    return segno.make(uri, error="m").svg_inline(scale=5, border=2, dark="#111111", light="#ffffff")


def matching_step(secret: str, code: str, now_ts: float) -> int | None:
    """The TOTP step this 6-digit code belongs to (now, one before or one after), or None."""
    code = "".join(code.split())
    if len(code) != 6 or not code.isdigit():
        return None
    totp = pyotp.TOTP(secret, interval=STEP_S)
    step = int(now_ts // STEP_S)
    for s in (step, step - 1, step + 1):
        if hmac.compare_digest(totp.at(s * STEP_S), code):
            return s
    return None


def _normal(code: str) -> str:
    return "".join(ch for ch in code.lower() if ch.isalnum())


def looks_like_recovery(code: str) -> bool:
    return len(_normal(code)) == 10


def new_recovery_codes(n: int = RECOVERY_CODES) -> tuple[list[str], list[str]]:
    """(codes to show once, their argon2 hashes to store)."""
    codes = [f"{h[:5]}-{h[5:]}" for h in (secrets.token_hex(5) for _ in range(n))]
    return codes, [hash_password(_normal(c)) for c in codes]


def use_recovery(hashes: list[str], code: str) -> list[str] | None:
    """The hashes left after using `code`, or None if it matches none (each code works once)."""
    norm = _normal(code)
    for i, h in enumerate(hashes):
        if verify_password(norm, h):
            return hashes[:i] + hashes[i + 1:]
    return None
