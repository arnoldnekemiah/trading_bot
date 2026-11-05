"""User-management workflows (FR-51): the suspended-invitee dead end, separate invite and Telegram codes, role
change and self-protection, withdrawing an invite, clearing a lockout, per-user activity, the invite page's email,
an invite opened after access ended, and the client's alert when an account is activated."""

from datetime import UTC, datetime, timedelta

import pytest

from tests import test_users_api
from tests.api_helpers import login
from tests.test_users_api import PW, client_login, connect, invite

pytestmark = pytest.mark.usefixtures("ai_trading")
api = test_users_api.api  # the API test environment (fixture)


def _code(url: str) -> str:
    return url.split("invite=")[1]


def test_a_suspended_invitee_can_be_restored_with_a_fresh_link(api):
    client, repo, _, _ = api
    uid = invite(client, "cy@example.com")["id"]
    assert client.post(f"/admin/users/{uid}/suspend", headers=client.owner).json()["status"] == "suspended"
    r = client.post(f"/admin/users/{uid}/activate", headers=client.owner)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "invited" and body["invite_url"] and body["accepted"] is False
    assert client.post("/auth/accept-invite", json={"code": _code(body["invite_url"]), "password": PW}).status_code \
        == 200
    assert repo.get_user(uid).status == "active"


def test_invite_and_telegram_codes_no_longer_cancel_each_other(api):
    client, repo, _, _ = api
    h = client_login(client)
    uid = repo.user_by_email("ann@example.com").id
    reset = client.post(f"/admin/users/{uid}/reinvite", headers=client.owner).json()["invite_url"]
    tg = client.post("/me/telegram-code", headers=h).json()["code"]
    u = repo.get_user(uid)
    assert u.link_code == _code(reset) and u.telegram_code == tg  # both waiting
    client.post(f"/admin/users/{uid}/reinvite", headers=client.owner)
    assert repo.get_user(uid).telegram_code == tg  # a new invite link keeps the Telegram code


def test_role_change_and_no_administrator_acts_on_themselves(api):
    client, repo, _, _ = api
    client_login(client)
    ann = repo.user_by_email("ann@example.com").id
    r = client.patch(f"/admin/users/{ann}", json={"role": "admin", "name": "Ann B"}, headers=client.owner)
    assert r.status_code == 200 and r.json()["role"] == "admin" and r.json()["name"] == "Ann B"
    assert repo.audit_log(action="user_role_changed")[0].details["to"] == "admin"
    h = login(client, "ann@example.com", PW)  # now an administrator herself
    assert client.patch(f"/admin/users/{ann}", json={"role": "client"}, headers=h).status_code == 409
    assert client.post(f"/admin/users/{ann}/suspend", headers=h).status_code == 409
    assert client.patch(f"/admin/users/{ann}", json={"name": "Ann C"}, headers=h).status_code == 200  # renaming is fine
    assert client.patch(f"/admin/users/{ann}", json={"role": "client"}, headers=client.owner).json()["role"] == "client"


def test_withdrawing_an_invite_only_before_it_was_accepted(api):
    client, repo, _, _ = api
    cy = invite(client, "cy@example.com")["id"]
    r = client.delete(f"/admin/users/{cy}", headers=client.owner)
    assert r.status_code == 200 and repo.get_user(cy) is None
    assert repo.audit_log(action="user_invite_withdrawn")[0].details["email"] == "cy@example.com"
    h = client_login(client)
    ann = repo.user_by_email("ann@example.com").id
    assert client.delete(f"/admin/users/{ann}", headers=client.owner).status_code == 409  # accepted: suspend instead
    dee = invite(client, "dee@example.com")["id"]
    repo.add_account("Dee demo", user_id=dee, status="pending")
    assert client.delete(f"/admin/users/{dee}", headers=client.owner).status_code == 409  # has an account
    assert h


def test_a_locked_login_shows_and_the_administrator_clears_it(api):
    client, repo, _, _ = api
    client_login(client)
    ann = repo.user_by_email("ann@example.com").id
    for _ in range(5):
        client.post("/auth/login", json={"username": "ann@example.com", "password": "wrong"})
    row = next(u for u in client.get("/admin/users", headers=client.owner).json() if u["id"] == ann)
    assert row["locked"] is True and 0 < row["lock_seconds"] <= 900
    assert client.post("/auth/login", json={"username": "ann@example.com", "password": PW}).status_code == 429
    r = client.post(f"/admin/users/{ann}/unlock", headers=client.owner)
    assert r.status_code == 200 and r.json()["locked"] is False
    assert client.post("/auth/login", json={"username": "ann@example.com", "password": PW}).status_code == 200
    assert repo.audit_log(action="user_unlocked")


def test_a_users_activity_and_the_audit_filters(api):
    client, repo, _, _ = api
    h = client_login(client)
    ann = repo.user_by_email("ann@example.com").id
    client.post("/me/telegram-code", headers=h)
    connect(client, h)
    client.post("/auth/login", json={"username": "ann@example.com", "password": "wrong"})
    acts = [r["action"] for r in client.get(f"/admin/users/{ann}/activity", headers=client.owner).json()]
    assert {"user_invited", "invite_accepted", "mfa_enrolled", "login", "telegram_code", "account_connected",
            "login_failed"} <= set(acts)
    assert all(a not in acts for a in ("mode_change",))  # nothing of the administrator's own bot
    rows = client.get("/audit", params={"action": "login,login_failed", "actor": "ann@example.com"},
                      headers=client.owner).json()
    assert {r["action"] for r in rows} == {"login", "login_failed"}
    assert client.get("/audit", params={"limit": 5000}, headers=client.owner).status_code == 422


def test_the_invite_page_shows_who_it_is_for_and_an_ended_access_keeps_the_link(api):
    client, repo, _, _ = api
    body = invite(client, "cy@example.com", access_until=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    code = _code(body["invite_url"])
    info = client.get(f"/auth/invite/{code}")
    assert info.status_code == 403  # access already ended
    r = client.post("/auth/accept-invite", json={"code": code, "password": PW})
    assert r.status_code == 403 and repo.get_user(body["id"]).link_code == code  # the link stays unused
    client.patch(f"/admin/users/{body['id']}", json={"access_until": None}, headers=client.owner)
    info = client.get(f"/auth/invite/{code}").json()
    assert info["email"] == "cy@example.com" and info["first_time"] is True
    assert client.get("/auth/invite/i_nope").status_code == 400
    assert client.post("/auth/accept-invite", json={"code": code, "password": PW}).status_code == 200


def test_activation_alerts_the_client_and_a_user_comes_back_with_their_accounts(api):
    client, repo, bus, _ = api
    h = client_login(client)
    acct = connect(client, h)["id"]
    assert client.post(f"/admin/accounts/{acct}/activate", headers=client.owner).status_code == 200
    b = bus.for_account(acct)
    alerts = [f["data"] for _, f in b.r.xrange(b.event_stream)]
    assert any("is active" in a for a in alerts)
    ann = repo.user_by_email("ann@example.com").id
    client.post(f"/admin/users/{ann}/suspend", headers=client.owner)
    assert repo.get_account(acct).status == "suspended"
    r = client.post(f"/admin/users/{ann}/activate", json={"accounts": True}, headers=client.owner).json()
    assert r["status"] == "active" and r["accounts_activated"] == [acct]
    assert repo.get_account(acct).status == "active"


def test_the_administrator_unlinks_a_users_telegram(api):
    client, repo, _, _ = api
    client_login(client)
    ann = repo.user_by_email("ann@example.com").id
    repo.update_user(ann, telegram_chat_id=4242)
    r = client.post(f"/admin/users/{ann}/telegram-unlink", headers=client.owner)
    assert r.status_code == 200 and r.json()["telegram_linked"] is False
    assert repo.get_user(ann).telegram_chat_id is None
