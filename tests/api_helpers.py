"""Logging in to the API in tests: the password, then the second factor, with codes from pyotp (what an
authenticator app shows)."""

from __future__ import annotations

import pyotp

TOTP_SECRETS: dict[str, str] = {}  # login name -> TOTP secret enrolled in this test session


def login(client, username: str = "owner", password: str = "pw") -> dict:
    """Authorization headers for `username`, enrolling 2FA on its first login. Later logins type the current code;
    the replay guard (one use per 30 s step) is reset first, as only a test logs in twice within one step."""
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    first = r.json()
    tok = first["mfa_token"]
    if first["enroll_required"]:
        secret = client.post("/auth/mfa/enroll/start", json={"mfa_token": tok}).json()["secret"]
        TOTP_SECRETS[username] = secret
        out = client.post("/auth/mfa/enroll/confirm", json={"mfa_token": tok, "code": pyotp.TOTP(secret).now()})
    else:
        repo = client.app.state.repo
        principal = "owner" if username == client.app.state.settings.owner_username else \
            f"u:{repo.user_by_email(username).id}"
        repo.save_auth_factor(principal, last_step=None)
        out = client.post("/auth/mfa", json={"mfa_token": tok, "code": pyotp.TOTP(TOTP_SECRETS[username]).now()})
    assert out.status_code == 200, out.text
    return {"Authorization": f"Bearer {out.json()['access_token']}", "X-Source": "dashboard"}
