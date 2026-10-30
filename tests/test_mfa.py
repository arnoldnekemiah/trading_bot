"""Second factor (FR-28): enrolment, codes used once, recovery codes, lockout, admin and CLI reset, secrets at rest."""

import fakeredis
import pyotp
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from api import mfa
from api.auth import hash_password
from api.main import create_app
from bot.bus import Bus
from db.repo import Repo
from tests.api_helpers import login


@pytest.fixture
def api(settings, tmp_path):
    settings = settings.model_copy(update={"owner_password_hash": hash_password("pw")})
    repo = Repo(f"sqlite:///{tmp_path / 'mfa.sqlite'}")
    repo.create_all()
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    return TestClient(create_app(settings, repo, bus)), repo, settings


def password_step(client, username="owner", password="pw") -> dict:
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def enrol(client) -> tuple[str, list[str]]:
    tok = password_step(client)["mfa_token"]
    start = client.post("/auth/mfa/enroll/start", json={"mfa_token": tok}).json()
    assert start["uri"].startswith("otpauth://totp/Neketrader:owner?") and start["qr_svg"].startswith("<svg")
    done = client.post("/auth/mfa/enroll/confirm", json={"mfa_token": tok, "code": pyotp.TOTP(start["secret"]).now()})
    assert done.status_code == 200, done.text
    return start["secret"], done.json()["recovery_codes"]


def test_enrolment_needs_a_right_code_and_returns_recovery_codes(api):
    client, repo, _ = api
    first = password_step(client)
    assert first["enroll_required"] and not first["mfa_required"]
    tok = first["mfa_token"]
    assert client.post("/auth/mfa", json={"mfa_token": tok, "code": "123456"}).status_code == 409  # not set up
    secret = client.post("/auth/mfa/enroll/start", json={"mfa_token": tok}).json()["secret"]
    wrong = str((int(pyotp.TOTP(secret).now()) + 1) % 1_000_000).zfill(6)
    assert client.post("/auth/mfa/enroll/confirm", json={"mfa_token": tok, "code": wrong}).status_code == 401
    done = client.post("/auth/mfa/enroll/confirm", json={"mfa_token": tok, "code": pyotp.TOTP(secret).now()}).json()
    assert done["access_token"] and len(done["recovery_codes"]) == 10
    assert client.get("/me", headers={"Authorization": f"Bearer {done['access_token']}"}).json()["role"] == "admin"
    assert client.post("/auth/mfa/enroll/start", json={"mfa_token": tok}).status_code == 409  # cannot re-enrol
    assert password_step(client)["mfa_required"]
    assert {"mfa_enrolled", "login"} <= {a.action for a in repo.audit_log()}


def test_a_code_works_once(api):
    client, repo, _ = api
    secret, _ = enrol(client)
    used = repo.auth_factor("owner").last_step
    tok = password_step(client)["mfa_token"]
    replay = pyotp.TOTP(secret).at(used * mfa.STEP_S)
    assert client.post("/auth/mfa", json={"mfa_token": tok, "code": replay}).status_code == 401
    nxt = pyotp.TOTP(secret).at((used + 1) * mfa.STEP_S)  # the next step: accepted (clock drift window)
    assert client.post("/auth/mfa", json={"mfa_token": tok, "code": nxt}).status_code == 200


def test_recovery_codes_work_once(api):
    client, repo, _ = api
    _, codes = enrol(client)
    tok = password_step(client)["mfa_token"]
    r = client.post("/auth/mfa", json={"mfa_token": tok, "code": codes[3].upper()})
    assert r.status_code == 200 and r.json()["recovery_codes_left"] == 9
    assert client.post("/auth/mfa", json={"mfa_token": tok, "code": codes[3]}).status_code == 401
    assert repo.audit_log(action="login_recovery_code")


def test_wrong_codes_count_toward_the_lockout(api):
    client, _, _ = api
    secret, _ = enrol(client)
    tok = password_step(client)["mfa_token"]
    for _ in range(5):
        assert client.post("/auth/mfa", json={"mfa_token": tok, "code": "000000"}).status_code in (401, 200)
    r = client.post("/auth/mfa", json={"mfa_token": tok, "code": pyotp.TOTP(secret).now()})
    assert r.status_code == 429
    assert client.post("/auth/login", json={"username": "owner", "password": "pw"}).status_code == 429


def test_secrets_are_not_stored_in_plain_text(api, settings):
    client, repo, _ = api
    secret, codes = enrol(client)
    f = repo.auth_factor("owner")
    assert secret not in f.secret_enc and mfa.decrypt(f.secret_enc, settings.auth_enc_key.get_secret_value()) == secret
    assert not any(c in str(f.recovery) for c in codes)
    with pytest.raises(ValueError, match="AUTH_ENC_KEY changed"):
        mfa.decrypt(f.secret_enc, mfa.new_key())


def test_admin_reset_and_cli_reset_force_a_new_enrolment(api, monkeypatch, tmp_path):
    client, repo, settings = api
    owner = login(client)
    uid = repo.add_user("c@example.com", status="active", password_hash=hash_password("client-pw-12"))
    login(client, "c@example.com", "client-pw-12")
    assert client.post(f"/admin/users/{uid}/reset-2fa", headers=owner).status_code == 200
    assert password_step(client, "c@example.com", "client-pw-12")["enroll_required"]

    from api import auth
    from bot import config

    monkeypatch.setattr(config, "get_settings", lambda: settings.model_copy(
        update={"database_url": str(repo.engine.url)}))
    auth.reset_owner_2fa()
    assert repo.auth_factor("owner") is None and repo.audit_log(action="mfa_reset")
    assert password_step(client)["enroll_required"]


def test_login_refused_without_auth_enc_key(api):
    client, _, settings = api
    client.app.state.settings = settings.model_copy(update={"auth_enc_key": SecretStr("")})
    r = client.post("/auth/login", json={"username": "owner", "password": "pw"})
    assert r.status_code == 503 and "AUTH_ENC_KEY" in r.json()["detail"]


def test_matching_step_tolerates_one_step_of_drift():
    secret = pyotp.random_base32()
    totp = pyotp.TOTP(secret)
    t = 1_800_000_000
    step = t // 30
    assert mfa.matching_step(secret, totp.at(t), t) == step
    assert mfa.matching_step(secret, " ".join([totp.at(t - 30)[:3], totp.at(t - 30)[3:]]), t) == step - 1
    assert mfa.matching_step(secret, totp.at(t + 30), t) == step + 1
    assert mfa.matching_step(secret, totp.at(t + 90), t) is None
    assert mfa.matching_step(secret, "abcdef", t) is None
