"""Users and access (FR-28, FR-29): invites, per-account scoping, admin-only routes, suspension and access end
dates, login lockout, client MT5 accounts with sealed passwords, risk % caps."""

import threading
import time
from datetime import UTC, datetime, timedelta

import fakeredis
import pytest
from fastapi.testclient import TestClient

from api.auth import hash_password
from api.main import create_app
from bot.bus import Bus
from bot.domain import Mode
from bot.engine import Engine
from bot.mt5_client import MT5Client
from bot.sealed import unseal
from db.repo import Repo
from tests.api_helpers import login
from tests.conftest import NODE_PRIVATE_KEY
from tests.test_engine import OneShot

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on

PW = "client-password-1"


@pytest.fixture
def api(settings, tmp_path):
    settings = settings.model_copy(update={"owner_password_hash": hash_password("pw")})
    server = fakeredis.FakeServer()
    bus = Bus(fakeredis.FakeRedis(server=server, decode_responses=True))
    repo = Repo(f"sqlite:///{tmp_path / 'users.sqlite'}")
    repo.create_all()
    repo.ensure_account(1)
    client = TestClient(create_app(settings, repo, bus,
                                   aredis_factory=lambda: fakeredis.aioredis.FakeRedis(server=server,
                                                                                       decode_responses=True)))
    client.owner = login(client)
    return client, repo, bus, settings


def events(bus) -> str:
    """Every event in the owner's stream, as text."""
    return str([fields["data"] for _, fields in bus.r.xrange(bus.event_stream)])


def invite(client, email="ann@example.com", **extra) -> dict:
    r = client.post("/admin/users", json={"email": email, "name": "Ann", **extra}, headers=client.owner)
    assert r.status_code == 200, r.text
    return r.json()


def client_login(client, email="ann@example.com") -> dict:
    """Invite, accept, enrol 2FA: the new client's headers."""
    code = invite(client, email)["invite_url"].split("invite=")[1]
    assert client.post("/auth/accept-invite", json={"code": code, "password": PW}).status_code == 200
    return login(client, email, PW)


def connect(client, h, login_no=111222, label="Ann demo", password="mt5-secret-Pa55") -> dict:
    r = client.post("/accounts", json={"label": label, "mt5_login": login_no, "mt5_server": "Exness-MT5Trial9",
                                       "password": password}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_invite_accept_and_first_login(api):
    client, repo, bus, _ = api
    out = invite(client, "Ann@Example.com", access_until="2027-01-31T00:00:00Z")
    assert out["invite_url"].startswith("https://bot.example.test/?invite=i_")
    assert out["email"] == "ann@example.com" and out["status"] == "invited" and out["invite_pending"]
    code = out["invite_url"].split("invite=")[1]
    assert client.post("/auth/login", json={"username": "ann@example.com", "password": PW}).status_code == 401
    assert client.post("/auth/accept-invite", json={"code": code, "password": "short"}).status_code == 422
    r = client.post("/auth/accept-invite", json={"code": code, "password": PW})
    assert r.status_code == 200 and r.json()["enroll_required"] and "access_token" not in r.json()
    assert client.post("/auth/accept-invite", json={"code": code, "password": PW}).status_code == 400  # once only
    h = login(client, "ann@example.com", PW)
    me = client.get("/me", headers=h).json()
    assert me["role"] == "client" and me["accounts"] == [] and me["access_until"].startswith("2027-01-31")
    (user,) = client.get("/admin/users", headers=client.owner).json()
    assert user["status"] == "active" and user["mfa"] and not user["invite_pending"] and user["last_login_at"]
    assert "Invite accepted" in events(bus)
    assert client.post("/admin/users", json={"email": "ann@example.com"}, headers=client.owner).status_code == 409


def test_expired_or_unknown_invite_is_refused(api):
    client, repo, _, _ = api
    out = invite(client)
    repo.update_user(out["id"], link_expires_at=datetime.now(UTC) - timedelta(minutes=1))
    code = out["invite_url"].split("invite=")[1]
    assert client.post("/auth/accept-invite", json={"code": code, "password": PW}).status_code == 400
    assert client.post("/auth/accept-invite", json={"code": "i_nope", "password": PW}).status_code == 400
    again = client.post(f"/admin/users/{out['id']}/reinvite", headers=client.owner).json()
    assert again["invite_url"] != out["invite_url"]
    code = again["invite_url"].split("invite=")[1]
    assert client.post("/auth/accept-invite", json={"code": code, "password": PW}).status_code == 200


def test_clients_cannot_use_admin_routes(api):
    client, *_ = api
    h = client_login(client)
    for method, path in (("get", "/admin/users"), ("get", "/admin/accounts"), ("get", "/audit"), ("get", "/errors"),
                         ("get", "/configs/risk"), ("get", "/backtests"), ("get", "/scorecards/drift"),
                         ("get", "/configs/active"),
                         ("post", "/switches"), ("post", "/admin/users/1/suspend"), ("get", "/scalping"),
                         ("post", "/scalping"), ("get", "/lab")):
        kw = {"json": {"strategy": "x", "enabled": True}} if method == "post" and path in ("/switches",
                                                                                          "/scalping") else {}
        assert getattr(client, method)(path, headers=h, **kw).status_code == 403, path
    # FR-56: the analysis and taking a setup are the administrator's (as in Telegram)
    assert client.post("/analyze", json={"symbol": "EURUSD"}, headers=h).status_code == 403
    assert client.post("/setups/9f3a1c0b7d2e/take", json={"confirmed": True}, headers=h).status_code == 403


def test_clients_see_only_their_own_accounts(api):
    client, repo, _, _ = api
    ann, bob = client_login(client, "ann@example.com"), client_login(client, "bob@example.com")
    assert client.get("/trades", headers=ann).status_code == 404  # no account yet
    a = connect(client, ann, 111)["id"]
    b = connect(client, bob, 222, label="Bob demo")["id"]
    now = datetime.now(UTC)
    for acct in (1, a, b):
        repo.for_account(acct).add_equity(balance=1000 * acct, equity=1000 * acct, margin=0, free_margin=0,
                                          open_positions=0, mode="off", time=now)
    assert [e["balance"] for e in client.get("/equity", headers=ann).json()] == [1000 * a]
    assert client.get(f"/equity?account={a}", headers=ann).status_code == 200
    for other in (1, b, 999):
        assert client.get(f"/equity?account={other}", headers=ann).status_code == 404
        assert client.get(f"/status?account={other}", headers=ann).status_code == 404
        assert client.post(f"/mode?account={other}", json={"mode": "off"}, headers=ann).status_code == 404
        assert client.patch(f"/accounts/{other}", json={"label": "x"}, headers=ann).status_code == 404
    assert [x["id"] for x in client.get("/me", headers=ann).json()["accounts"]] == [a]
    assert client.get(f"/equity?account={b}", headers=client.owner).json()[0]["balance"] == 1000 * b
    assert client.get("/equity", headers=client.owner).json()[0]["balance"] == 1000  # admin default: account 1
    assert {x["id"] for x in client.get("/me", headers=client.owner).json()["accounts"]} == {1, a, b}


def test_connecting_an_account_seals_the_password(api, caplog):
    client, repo, bus, settings = api
    h = client_login(client)
    secret = "mt5-secret-Pa55"
    out = connect(client, h, password=secret)
    assert out["status"] == "pending" and out["password_on_file"] and secret not in str(out)
    row = repo.account_secret(out["id"])
    assert secret not in row.sealed and unseal(row.sealed, NODE_PRIVATE_KEY) == secret
    assert repo.get_account(out["id"]).secret_ref.startswith("sealed:")
    assert secret not in str([(a.action, a.details) for a in repo.audit_log()])
    assert secret not in caplog.text
    assert "waiting for activation" in events(bus)
    r = client.post(f"/accounts/{out['id']}/password", json={"password": "new-secret-9"}, headers=h)
    assert r.status_code == 200 and "new-secret" not in r.text
    assert unseal(repo.account_secret(out["id"]).sealed, NODE_PRIVATE_KEY) == "new-secret-9"
    bad = {"label": "x", "mt5_login": 5, "mt5_server": "OtherBroker-Live", "password": "p"}
    assert client.post("/accounts", json=bad, headers=h).status_code == 422
    dup = {"label": "again", "mt5_login": 111222, "mt5_server": "Exness-MT5Trial9", "password": "p"}
    assert client.post("/accounts", json=dup, headers=h).status_code == 409
    client.app.state.settings = settings.model_copy(update={"node_public_key": ""})
    assert client.post("/accounts", json={**dup, "mt5_login": 5}, headers=h).status_code == 503


def test_risk_pct_is_capped_by_the_owner_ceiling(api, risk_cfg_complete):
    client, repo, _, _ = api
    repo.save_config("risk", risk_cfg_complete.model_dump(), actor="owner")  # risk_per_trade_pct 1.0
    h = client_login(client)
    acct = connect(client, h)["id"]
    assert client.get("/me", headers=h).json()["risk_ceiling_pct"] == 1.0
    assert client.patch(f"/accounts/{acct}", json={"risk_pct": 2.0}, headers=h).status_code == 422
    assert client.patch(f"/accounts/{acct}", json={"risk_pct": 0.5}, headers=h).json()["risk_pct"] == 0.5
    assert client.patch(f"/admin/accounts/{acct}", json={"risk_pct": 1.5}, headers=client.owner).status_code == 422


def test_only_the_admin_allows_live_trading_and_it_is_audited(api):
    client, repo, _, _ = api
    h = client_login(client)
    acct = connect(client, h)["id"]
    assert repo.get_account(acct).allow_live is False  # demo only by default
    client.patch(f"/accounts/{acct}", json={"allow_live": True, "label": "mine"}, headers=h)  # a client cannot
    assert repo.get_account(acct).allow_live is False and repo.get_account(acct).label == "mine"
    out = client.patch(f"/admin/accounts/{acct}", json={"allow_live": True}, headers=client.owner).json()
    assert out["allow_live"] is True and repo.get_account(acct).allow_live is True
    assert repo.for_account(acct).audit_log(action="account_updated")[0].details == {"allow_live": True}
    client.patch(f"/admin/accounts/{acct}", json={"allow_live": False}, headers=client.owner)
    assert repo.get_account(acct).allow_live is False


def test_the_administrator_offers_instruments_and_clients_pick_their_ai_pairs(api):
    """FR-39: the administrator's versioned client list; each client's AI pairs inside it."""
    client, repo, _, _ = api
    h = client_login(client)
    acct = connect(client, h)["id"]
    me = client.get("/me", headers=h).json()
    assert me["client_instruments"] == [] and me["mfa"] is True
    assert client.put("/admin/instruments", json={"symbols": ["GBPUSD"]}, headers=h).status_code == 403
    assert client.put("/admin/instruments", json={"symbols": ["XAGUSD"]}, headers=client.owner).status_code == 422
    r = client.put("/admin/instruments", json={"symbols": ["DOGEUSD"]}, headers=client.owner)  # FR-42
    assert r.status_code == 422 and "does not trade crypto" in r.text
    out = client.put("/admin/instruments", json={"symbols": ["gbpusd", "XAUUSD"]}, headers=client.owner).json()
    assert out["offered"] == ["GBPUSD", "XAUUSD"] and isinstance(out["warnings"], list)
    assert {i["symbol"]: i["offered"] for i in out["instruments"]}["EURUSD"] is False
    assert repo.audit_log(action="instruments_saved")[0].details["symbols"] == ["GBPUSD", "XAUUSD"]
    assert client.get("/me", headers=h).json()["client_instruments"] == ["GBPUSD", "XAUUSD"]
    r = client.patch(f"/accounts/{acct}", json={"ai_symbols": ["EURUSD"]}, headers=h)
    assert r.status_code == 422 and "not offered" in r.text
    out = client.patch(f"/accounts/{acct}", json={"ai_symbols": ["xauusd"]}, headers=h).json()
    assert out["ai_symbols"] == ["XAUUSD"] and out["ai_pairs"] == ["XAUUSD"] and out["offered"] == ["GBPUSD", "XAUUSD"]
    out = client.patch(f"/accounts/{acct}", json={"ai_symbols": None}, headers=h).json()
    assert out["ai_symbols"] is None and out["ai_pairs"] == ["GBPUSD", "XAUUSD"]
    out = client.patch(f"/admin/accounts/{acct}", json={"ai_symbols": ["GBPUSD"]}, headers=client.owner).json()
    assert out["ai_pairs"] == ["GBPUSD"]
    table = client.get("/admin/instruments", headers=client.owner).json()
    assert table["version"] == 1
    # FR-41: the AI's own pairs and the trade limits come from the risk config (the dashboard's trade limits card)
    assert {i["symbol"]: i["ai_auto"] for i in table["instruments"]}["XAUUSD"] is True
    assert table["ai"]["max_per_scan"] == 1 and table["rule_trades_per_day"] == 1
    assert "max_open_trades_per_symbol" in table["limits"]


def test_account_dict_shows_the_default_risk_the_account_uses(api, risk_cfg_complete):
    client, repo, _, _ = api
    repo.save_config("risk", {**risk_cfg_complete.model_dump(), "live_default_risk_pct": 0.1}, "owner")  # ceiling 1
    h = client_login(client)
    acct = connect(client, h)["id"]
    assert client.get("/me", headers=h).json()["accounts"][0]["default_risk_pct"] == 1.0  # demo: the ceiling
    out = client.patch(f"/admin/accounts/{acct}", json={"allow_live": True}, headers=client.owner).json()
    assert out["default_risk_pct"] == 0.1  # live allowed: the administrator's live default


def test_login_lockout_after_five_failures(api):
    client, repo, _, _ = api
    for _ in range(5):
        assert client.post("/auth/login", json={"username": "owner", "password": "bad"}).status_code == 401
    assert client.post("/auth/login", json={"username": "owner", "password": "pw"}).status_code == 429
    assert len(repo.audit_log(action="login_failed")) == 5
    client.app.state.bus.r.delete("auth:fail:owner")
    assert client.post("/auth/login", json={"username": "owner", "password": "pw"}).status_code == 200


def test_suspension_and_access_end_take_effect_at_once(api):
    client, repo, _, _ = api
    h = client_login(client)
    uid = repo.user_by_email("ann@example.com").id
    assert client.get("/me", headers=h).status_code == 200
    client.patch(f"/admin/users/{uid}", json={"access_until": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()},
                 headers=client.owner)
    r = client.get("/me", headers=h)
    assert r.status_code == 401 and "ended" in r.json()["detail"]
    client.patch(f"/admin/users/{uid}", json={"access_until": None}, headers=client.owner)
    assert client.get("/me", headers=h).status_code == 200
    client.post(f"/admin/users/{uid}/suspend", headers=client.owner)
    assert client.get("/me", headers=h).status_code == 401
    r = client.post("/auth/login", json={"username": "ann@example.com", "password": PW})
    assert r.status_code == 401 and "suspended" in r.json()["detail"]
    assert client.post(f"/admin/users/{uid}/activate", headers=client.owner).json()["status"] == "active"
    assert client.get("/me", headers=h).status_code == 200


@pytest.fixture
def executor(api, settings, broker):
    """A running bot for account 2 (as an executor would be), answering its own bus commands."""
    client, repo, bus, _ = api
    s = settings.model_copy(update={"account_id": 2})
    eng = Engine(s, MT5Client(broker, sleep=lambda x: None), repo.for_account(2), bus.for_account(2),
                 strategies={"quiet_range": OneShot()}, order_sleep=lambda x: None)
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            eng.process_commands()
            eng.heartbeat()
            time.sleep(0.02)

    yield eng, (lambda: (eng.boot(connect_attempts=1), threading.Thread(target=loop, daemon=True).start()))
    stop.set()


def test_a_client_switches_the_ai_scanner_of_their_own_account_only(api, executor):
    """Owner decision 2026-10-31: clients have the AI scanner too, for their own account (audited by its bot)."""
    client, repo, _, _ = api
    eng, start = executor
    h = client_login(client)
    acct = connect(client, h)["id"]
    assert acct == 2
    client.post(f"/admin/accounts/{acct}/activate", headers=client.owner)
    start()
    r = client.post("/ai-scanner", json={"enabled": True}, headers=h).json()  # default: the client's account
    assert r["ok"] and eng.ai_auto and "AI scanner on" in r["message"]
    assert repo.for_account(acct).audit_log(action="ai_auto")[0].actor == "ann@example.com"
    assert client.post("/ai-scanner?account=1", json={"enabled": True}, headers=h).status_code in (403, 404)
    assert client.post("/ai-scanner", json={"enabled": False}, headers=h).json()["ok"] and not eng.ai_auto


def test_admin_activates_and_suspension_switches_the_bot_off(api, executor):
    client, repo, _, _ = api
    eng, start = executor
    h = client_login(client)
    acct = connect(client, h)
    assert acct["id"] == 2
    uid = repo.user_by_email("ann@example.com").id
    rows = client.get("/admin/accounts", headers=client.owner).json()
    assert [(a["id"], a["status"], a["user_email"]) for a in rows] == [(1, "active", None),
                                                                        (2, "pending", "ann@example.com")]
    assert client.post("/admin/accounts/1/suspend", headers=client.owner).status_code == 409
    assert client.post("/admin/accounts/2/activate", headers=client.owner).json()["status"] == "active"
    start()
    assert client.get("/status?account=2", headers=h).json()["online"]
    assert client.post("/mode?account=2", json={"mode": "watch"}, headers=h).json()["ok"]
    assert eng.modes.mode is Mode.WATCH
    assert repo.for_account(2).mode_changes()[0].actor == "ann@example.com"
    out = client.post(f"/admin/users/{uid}/suspend", headers=client.owner).json()
    assert out["status"] == "suspended" and out["accounts_stopped"] == {"2": "mode off"}
    assert eng.modes.mode is Mode.OFF and repo.get_account(2).status == "suspended"
    assert repo.access_problem(2) == "account 2 is suspended"


def test_reset_2fa_and_telegram_code(api):
    client, repo, bus, _ = api
    h = client_login(client)
    uid = repo.user_by_email("ann@example.com").id
    code = client.post("/me/telegram-code", headers=h).json()
    assert code["code"].startswith("t_") and code["link"] is None and code["qr_svg"] is None
    assert repo.get_user(uid).telegram_code == code["code"]
    # the Telegram service published its name at start (no TELEGRAM_BOT_USERNAME): a t.me link and its QR code
    bus.write_telegram_bot("neketrader_bot")
    code = client.post("/me/telegram-code", headers=h).json()
    assert code["link"] == f"https://t.me/neketrader_bot?start={code['code']}" and code["bot"] == "neketrader_bot"
    assert code["qr_svg"].startswith("<svg") and repo.get_user(uid).telegram_code == code["code"]
    assert client.get("/me", headers=h).json()["telegram_bot"] == "neketrader_bot"
    assert client.post("/me/telegram-code", headers=client.owner).status_code == 400
    assert client.post(f"/admin/users/{uid}/reset-2fa", headers=client.owner).json()["mfa"] is False
    r = client.post("/auth/login", json={"username": "ann@example.com", "password": PW})
    assert r.json()["enroll_required"]


def test_access_problem_covers_users_and_accounts(api):
    _, repo, _, _ = api
    uid = repo.add_user("c@example.com", status="active", password_hash="x")
    acct = repo.add_account("c", user_id=uid, status="active")
    assert repo.access_problem(acct) is None and repo.access_problem(999) == "account 999 does not exist"
    repo.update_user(uid, access_until=datetime.now(UTC) - timedelta(seconds=1))
    assert "access of c@example.com ended" in repo.access_problem(acct)
    repo.update_user(uid, access_until=None, status="suspended")
    assert repo.access_problem(acct) == "user c@example.com is suspended"


def test_unlinking_telegram_is_the_users_own_and_not_the_env_administrators(api):
    client, repo, _, _ = api
    h = client_login(client)
    uid = repo.user_by_email("ann@example.com").id
    repo.update_user(uid, telegram_chat_id=4242)
    assert client.get("/me", headers=h).json()["telegram_linked"]
    assert client.post("/me/telegram-unlink", headers=h).json() == {"ok": True}
    assert repo.get_user(uid).telegram_chat_id is None and not client.get("/me", headers=h).json()["telegram_linked"]
    assert repo.audit_log(action="telegram_unlinked")[0].actor == "ann@example.com"
    r = client.post("/me/telegram-unlink", headers=client.owner)  # the .env administrator: TELEGRAM_CHAT_ID
    assert r.status_code == 400 and "TELEGRAM_CHAT_ID" in r.json()["detail"]


def test_suspending_an_account_switches_its_bot_off(api, executor):
    client, repo, _, _ = api
    eng, start = executor
    h = client_login(client)
    assert connect(client, h)["id"] == 2
    assert client.post("/admin/accounts/2/activate", headers=client.owner).json()["status"] == "active"
    start()
    assert client.post("/mode?account=2", json={"mode": "watch"}, headers=h).json()["ok"]
    assert eng.modes.mode is Mode.WATCH
    out = client.post("/admin/accounts/2/suspend", headers=client.owner).json()
    assert out["status"] == "suspended" and out["bot"] == "mode off"
    assert eng.modes.mode is Mode.OFF and repo.get_account(2).status == "suspended"
    assert repo.for_account(2).mode_changes()[0].reason == "account suspended by an admin"
    assert repo.for_account(2).audit_log(action="account_suspended")[0].details["bot"] == "mode off"
    assert client.post("/admin/accounts/2/suspend", headers=h).status_code == 403  # a client cannot


def test_a_client_cannot_read_another_accounts_command_answer(api):
    """FR-55: GET /commands/{id} reads only the asker's own account's answers."""
    from bot.bus import Ack

    client, _, bus, _ = api
    h = client_login(client)
    acct = connect(client, h)["id"]
    client.post(f"/admin/accounts/{acct}/activate", headers=client.owner)
    owners = "ab" * 16  # a command the administrator's bot (account 1) answered
    bus.ack(Ack(owners, True, "mode auto"))
    assert client.get(f"/commands/{owners}", headers=client.owner).json()["status"] == "done"
    mine = client.get(f"/commands/{owners}", headers=h).json()
    assert mine["status"] == "pending" and "message" not in mine  # the client's own account has no such answer
    assert client.get(f"/commands/{owners}", params={"account": 1}, headers=h).status_code == 404
    bus.for_account(acct).ack(Ack(owners, False, "risk settings not set"))
    theirs = client.get(f"/commands/{owners}", headers=h).json()
    assert theirs["status"] == "done" and theirs["ok"] is False and theirs["message"] == "risk settings not set"
