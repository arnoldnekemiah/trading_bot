"""API -> Redis bus -> bot engine, end to end on the mock broker (FR-16, FR-17, FR-18)."""

import threading
import time

import fakeredis
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api.auth import create_token, hash_password
from api.main import create_app
from bot.bus import Bus
from bot.domain import Mode
from bot.engine import Engine
from bot.mt5_client import MT5Client
from db.repo import Repo
from tests.api_helpers import login
from tests.test_engine import OneShot

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on


@pytest.fixture
def stack(settings, broker, tmp_path):
    settings = settings.model_copy(update={"owner_password_hash": hash_password("pw"), "owner_username": "owner"})
    server = fakeredis.FakeServer()
    bus = Bus(fakeredis.FakeRedis(server=server, decode_responses=True))
    repo = Repo(f"sqlite:///{tmp_path / 'api.sqlite'}")
    repo.create_all()
    repo.ensure_account(1)
    eng = Engine(settings, MT5Client(broker, sleep=lambda s: None), repo.for_account(1), bus,
                 strategies={"quiet_range": OneShot()}, order_sleep=lambda s: None)
    eng.boot(connect_attempts=1)
    stop = threading.Event()

    def bot_loop():
        while not stop.is_set():
            eng.process_commands()
            eng.heartbeat()
            time.sleep(0.02)

    th = threading.Thread(target=bot_loop, daemon=True)
    th.start()
    app = create_app(settings, repo, bus,
                     aredis_factory=lambda: fakeredis.aioredis.FakeRedis(server=server, decode_responses=True))
    client = TestClient(app)
    yield client, eng, repo, bus, settings
    stop.set()
    th.join(2)


def auth(client, password="pw"):
    r = client.post("/auth/login", json={"username": "owner", "password": password})
    return r


def headers(client):
    """Owner headers, logging in (password + 2FA) once per test client."""
    if not hasattr(client, "_owner_headers"):
        client._owner_headers = login(client)
    return client._owner_headers


def test_login_required(stack):
    client, *_ = stack
    assert client.get("/status").status_code == 401
    assert auth(client, "wrong").status_code == 401
    first = auth(client)
    assert first.status_code == 200 and "access_token" not in first.json()  # the password alone opens nothing
    mfa = first.json()["mfa_token"]
    assert client.get("/status", headers={"Authorization": f"Bearer {mfa}"}).status_code == 401
    assert client.get("/health").json() == {"ok": True}


def test_wrong_user_token_refused(stack):
    client, _, _, _, settings = stack
    tok = create_token("mallory", settings.jwt_secret.get_secret_value())
    assert client.get("/status", headers={"Authorization": f"Bearer {tok}"}).status_code == 401


def test_status_and_mode_change_audited(stack):
    client, eng, repo, _, _ = stack
    h = headers(client)
    st = client.get("/status", headers=h).json()
    assert st["online"] and st["mode"] == "off"
    r = client.post("/mode", json={"mode": "watch", "reason": "testing"}, headers=h).json()
    assert r["ok"] and eng.modes.mode is Mode.WATCH
    mc = repo.mode_changes()[0]
    assert mc.to_mode == "watch" and mc.actor == "owner" and mc.source == "dashboard"
    actions = {a.action for a in repo.audit_log()}
    assert {"login", "api:set_mode", "cmd:set_mode", "mode_change"} <= actions


def test_approve_mode_refused_without_risk_limits(stack):
    client, eng, *_ = stack
    # FR-55: Auto asks first on every surface, the API included; the confirmed request then reaches the bot
    asked = client.post("/mode", json={"mode": "auto"}, headers=headers(client))
    assert asked.status_code == 428 and asked.json()["detail"].startswith("Switch to AUTO?")
    r = client.post("/mode", json={"mode": "auto", "confirmed": True}, headers=headers(client)).json()
    assert not r["ok"] and "risk settings" in r["message"] and eng.modes.mode is Mode.OFF


def test_config_versioning_and_validation(stack):
    client, eng, repo, _, _ = stack
    h = headers(client)
    cur = client.get("/configs/risk", headers=h).json()
    assert cur["version"] == 1 and cur["data"]["limits"]["risk_per_trade_pct"] is None
    bad = dict(cur["data"], limits={**cur["data"]["limits"], "risk_per_trade_pct": -5})
    v = client.post("/configs/risk/validate", json={"data": bad}, headers=h).json()
    assert not v["ok"] and "risk_per_trade_pct" in v["errors"][0]["loc"]
    assert client.post("/configs/risk", json={"data": bad}, headers=h).status_code == 422
    good = dict(cur["data"], limits={"risk_per_trade_pct": 0.5, "max_daily_loss_pct": 2, "max_drawdown_pct": 8,
                                     "max_open_trades_total": 2, "max_open_trades_per_symbol": 1})
    good["symbols"] = {s: {"max_spread_points": 50} for s in ("EURUSD", "GBPUSD", "USDJPY")} | \
        {"BTCUSD": {"max_spread_points": 3000}}
    saved = client.post("/configs/risk", json={"data": good, "comment": "owner limits"}, headers=h).json()
    assert saved["version"] == 2 and saved["reload"]["ok"]
    assert eng.risk_cfg.limits.risk_per_trade_pct == 0.5
    assert [r.version for r in repo.config_versions("risk")] == [2, 1]  # never overwritten
    assert client.post("/mode", json={"mode": "approve"}, headers=h).json()["ok"]


def test_offline_bot_returns_503(stack):
    client, _, _, bus, _ = stack
    h = headers(client)
    bus.r.delete("bot:heartbeat")
    time.sleep(0.01)
    bus.r.set("bot:heartbeat", '{"ts": 0}')
    # the bot thread re-beats only every heartbeat_interval_s, so the stale value is visible now
    assert client.post("/close-all", headers=h).status_code == 503


def test_reads(stack):
    client, *_ = stack
    h = headers(client)
    for path in ("/signals", "/trades", "/stats", "/equity", "/approvals", "/positions", "/mode-changes", "/audit",
                 "/errors", "/backtests", "/configs/quiet_range", "/configs/quiet_range/versions"):
        assert client.get(path, headers=h).status_code == 200, path
    assert client.get("/configs/nope", headers=h).status_code == 404


def test_backtest_compare(stack):
    import pandas as pd

    client, _, repo, _, _ = stack
    run_id = repo.save_backtest(name="bt", strategy="quiet_range", config_version=1, config={}, symbols=["EURUSD"],
                                start=pd.Timestamp("2025-01-01", tz="UTC").to_pydatetime(),
                                end=pd.Timestamp("2026-01-01", tz="UTC").to_pydatetime(),
                                metrics={"trades": 100, "win_rate": 0.55, "avg_r": 0.2, "profit_factor": 1.4},
                                trades=pd.DataFrame())
    out = client.get(f"/backtests/{run_id}/compare", headers=headers(client)).json()
    assert out["backtest"]["win_rate"] == 0.55
    assert {d["metric"] for d in out["drift"]} == {"win_rate", "avg_r", "profit_factor"}


def test_websocket(stack):
    client, _, _, _, settings = stack
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws?token=bad") as ws:
        ws.receive_text()
    tok = create_token("owner", settings.jwt_secret.get_secret_value())
    with client.websocket_connect(f"/ws?token={tok}") as ws:
        msg = ws.receive_json()
        assert msg["type"] in ("state_full", "state", "mode_changed")


def test_plain_owner_password_from_env(stack):
    client, _, _, _, settings = stack
    app = client.app
    app.state.settings = settings.model_copy(update={"owner_password_hash": "", "owner_password": "plain-pw"})
    # the login route reads the settings captured at create_app time; rebuild to exercise the plain path
    from api.main import create_app as _create

    c2 = TestClient(_create(app.state.settings, app.state.repo, app.state.bus))
    assert c2.post("/auth/login", json={"username": "owner", "password": "plain-pw"}).status_code == 200
    assert c2.post("/auth/login", json={"username": "owner", "password": "nope"}).status_code == 401
    c3 = TestClient(_create(settings.model_copy(update={"owner_password_hash": "", "owner_password": None}),
                            app.state.repo, app.state.bus))
    assert c3.post("/auth/login", json={"username": "owner", "password": "x"}).status_code == 503


def test_performance_pdf_download(stack):
    client, *_ = stack
    r = client.get("/reports/performance.pdf?days=3", headers=headers(client))
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF" and "attachment" in r.headers["content-disposition"]


def test_plain_password_wins_over_a_stale_hash():
    from types import SimpleNamespace

    from api.auth import check_owner_password, hash_password

    s = SimpleNamespace(owner_password="typed-in-env", owner_password_hash=hash_password("old-password"))
    assert check_owner_password("typed-in-env", s) and not check_owner_password("old-password", s)
    s = SimpleNamespace(owner_password=None, owner_password_hash=hash_password("only-hash"))
    assert check_owner_password("only-hash", s) and not check_owner_password("x", s)


def test_set_password_writes_only_the_hash(tmp_path, monkeypatch):
    import subprocess

    from dotenv import dotenv_values

    from api import auth

    env = tmp_path / ".env"
    env.write_text("OWNER_USERNAME=owner\nOWNER_PASSWORD_HASH='$argon2id$old'\nOWNER_PASSWORD=old-plain\n")
    answers = iter(["new-pw", "new-pw"])
    monkeypatch.setattr(auth.getpass, "getpass", lambda prompt: next(answers))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: None)
    auth.set_password(str(env))
    v = dotenv_values(env)
    assert v["OWNER_PASSWORD"] == "" and v["OWNER_USERNAME"] == "owner"
    assert auth.verify_password("new-pw", v["OWNER_PASSWORD_HASH"])


def test_backtest_compare_filters_by_strategy_and_symbol(stack):
    from datetime import UTC, datetime, timedelta

    import pandas as pd

    from research.backtest.engine import TRADE_COLUMNS

    client, _, repo, _, _ = stack
    now = datetime.now(UTC)
    repo = repo.for_account(1)  # the owner's bot: the comparison's live side

    def closed_trade(strategy, symbol, profit):
        tid = repo.open_trade(kind="live", signal_id=None, strategy=strategy, config_version=1, symbol=symbol,
                              side="buy", magic=1, position_ticket=None, volume=0.1, open_time=now - timedelta(hours=2),
                              open_price=1.1, requested_price=1.1, sl=1.09, tp=1.12, initial_sl=1.09, expires_at=None,
                              spread_at_entry=1.0, slippage_points=0.0)
        repo.update_trade(tid, status="closed", close_time=now - timedelta(hours=1), close_price=1.11,
                          close_reason="tp", profit=profit, commission=0.0, swap=0.0, r_multiple=1.0)

    closed_trade("order_block", "XAUUSD", 10.0)
    closed_trade("order_block", "GBPUSD", 3.0)
    closed_trade("quiet_range", "EURUSD", -5.0)
    rid = repo.save_backtest(name="lab holdout: order_block XAUUSD", strategy="order_block", config_version=1,
                             config={}, symbols=["XAUUSD"], start=now - timedelta(days=30), end=now,
                             metrics={"trades": 13, "win_rate": 0.5, "profit_factor": 1.6},
                             trades=pd.DataFrame(columns=TRADE_COLUMNS))
    r = client.get(f"/backtests/{rid}/compare", headers=headers(client))
    assert r.status_code == 200, r.text
    assert r.json()["live"]["trades"] == 1  # only the engine's own symbol counts
    assert r.json()["backtest"]["trades"] == 13


def test_ai_scanner_switch_and_last_scan_in_status(stack):
    """FR-36 from the dashboard: POST /ai-scanner goes to the bot as AI_AUTO (audited); /status carries the scan."""
    from datetime import UTC, datetime

    client, eng, repo, bus, _ = stack
    h = headers(client)
    assert client.get("/status", headers=h).json()["ai_scan"] is None
    r = client.post("/ai-scanner", json={"enabled": True}, headers=h).json()
    assert r["ok"] and eng.ai_auto
    (row,) = repo.audit_log(action="ai_auto")
    assert row.actor == "owner" and row.source == "dashboard" and row.details["to"] is True
    assert client.post("/ai-scanner", json={"enabled": False}, headers=h).json()["ok"] and not eng.ai_auto
    bus.write_ai_scan(datetime(2026, 10, 28, 13, 2, tzinfo=UTC), {"XAUUSD": "traded: order sent"})
    scan = client.get("/status", headers=h).json()["ai_scan"]
    assert scan == {"at": "2026-10-28T13:02:00+00:00", "results": {"XAUUSD": "traded: order sent"}}
    assert client.post("/ai-scanner", json={}, headers=h).status_code == 422


def test_scorecard_routes(stack):
    from datetime import UTC, datetime, timedelta

    client, _, repo, _, _ = stack
    now = datetime.now(UTC)
    repo = repo.for_account(1)
    for i in range(3):
        tid = repo.open_trade(kind="paper", signal_id=None, strategy="ai_chart", config_version=0, symbol="XAUUSD",
                              side="buy", magic=0, position_ticket=None, volume=0.0,
                              open_time=now - timedelta(hours=5 + i), open_price=1.1, requested_price=1.1, sl=1.09,
                              tp=1.12, initial_sl=1.09, expires_at=None, spread_at_entry=1.0, slippage_points=0.0)
        repo.update_trade(tid, status="closed", close_time=now - timedelta(hours=1), close_price=1.11,
                          close_reason="tp", profit=0.0, commission=0.0, swap=0.0, r_multiple=1.0)
    h = headers(client)
    drift = client.get("/scorecards/drift", headers=h)
    assert drift.status_code == 200 and drift.json()[0]["kind"] == "paper" and drift.json()[0]["run_id"] is None
    assert client.get("/scorecards/drift").status_code == 401
    # FR-57: the AI scorecard routes went with AI trading (FR-44); nothing called them
    assert client.get("/scorecards/ai", headers=h).status_code == 404
    assert client.get("/ai-scorecard", headers=h).status_code == 404


def test_crypto_is_not_an_option_in_the_config_editor_or_the_instruments(stack):
    """FR-42: the editor never shows crypto (the fixture's quiet_range lists BTCUSD), refuses a save that names it,
    and the administrator's instruments neither list nor offer it."""
    client, eng, repo, bus, settings = stack
    h = headers(client)
    data = client.get("/configs/quiet_range", headers=h).json()["data"]
    assert "BTCUSD" not in data["symbols"] and "BTCUSD" not in data["overrides"] and "EURUSD" in data["symbols"]
    bad = {**data, "symbols": [*data["symbols"], "ETHUSD"]}
    r = client.post("/configs/quiet_range", json={"data": bad}, headers=h)
    assert r.status_code == 422 and "ETHUSD: the bot does not trade crypto" in r.text
    assert client.post("/configs/quiet_range/validate", json={"data": bad}, headers=h).json()["ok"] is False
    assert client.post("/configs/quiet_range", json={"data": data}, headers=h).status_code == 200
    assert "BTCUSD" not in repo.active_config("quiet_range")[1]["symbols"]
    # FR-52: the scalping strategies may list BTCUSD (and only BTCUSD)
    scalp = client.get("/configs/scalp_reversion", headers=h).json()["data"]
    ok = {**scalp, "symbols": ["BTCUSD"]}
    assert client.post("/configs/scalp_reversion/validate", json={"data": ok}, headers=h).json()["ok"] is True
    r = client.post("/configs/scalp_reversion/validate", json={"data": {**scalp, "symbols": ["ETHUSD"]}}, headers=h)
    assert r.json()["ok"] is False and "ETHUSD: the bot does not trade crypto" in r.text
    inst = client.get("/admin/instruments", headers=h).json()
    assert [i["symbol"] for i in inst["instruments"]] and not [i for i in inst["instruments"] if "BTC" in i["symbol"]]
    r = client.put("/admin/instruments", json={"symbols": ["EURUSD", "BTCUSD"]}, headers=h)
    assert r.status_code == 422 and "BTCUSD: the bot does not trade crypto" in r.text


def test_scalping_is_switched_per_pair_by_the_administrator_with_the_lab_result_shown(stack, tmp_path):
    """FR-43 / FR-52: GET /scalping lists every option off with no lab result; the On button saves a version of
    that strategy with the pair (the lab's settings from the YAML, or the lab's chosen BTC settings) and audits
    it, never touching the mode or the switches; Off removes only that pair; a pair that is no option is 422."""
    import json
    import shutil

    from tests.conftest import FIXTURE_CONFIG

    client, eng, repo, bus, settings = stack
    cfg_dir = tmp_path / "config"
    shutil.copytree(FIXTURE_CONFIG, cfg_dir)
    client.app.state.settings = settings.model_copy(update={"config_dir": cfg_dir})
    h = headers(client)
    options = client.get("/scalping", headers=h).json()["options"]
    assert [(o["strategy"], o["symbol"]) for o in options] == [("scalp_reversion", "XAUUSD"),
                                                                ("scalp_reversion", "BTCUSD"),
                                                                ("scalp_breakout", "BTCUSD")]
    gold, fade, brk = options
    assert not gold["enabled"] and gold["lab"] is None and gold["timeframe"] == "M5" and not gold["crypto"]
    assert gold["params"]["rr"] == 1.0 and gold["params"]["confirm"] == "reentry" and gold["per_day"] == 1
    assert fade["crypto"] and fade["params"]["session"] == "00:00-23:59 UTC"  # what it would be switched on with
    assert brk["params"]["range"] == "13:30-14:00 UTC" and brk["params"]["max_hold_minutes"] == 180
    r = client.post("/scalping", json={"enabled": True}, headers=h)
    assert r.status_code == 409 and "no max spread for" in r.text  # the cap is the owner's value: nothing saved
    assert repo.active_config("scalp_reversion")[1]["symbols"] == []
    r = client.post("/scalping", json={"enabled": True, "strategy": "scalp_reversion", "symbol": "ETHUSD"}, headers=h)
    assert r.status_code == 422 and "not an option" in r.text
    r = client.post("/scalping", json={"enabled": True, "strategy": "order_block", "symbol": "BTCUSD"}, headers=h)
    assert r.status_code == 422
    risk = client.get("/configs/risk", headers=h).json()["data"]
    risk["symbols"]["XAUUSD"] = {"max_spread_points": 300}
    risk["symbols"]["BTCUSD"] = {"max_spread_points": 7704}
    assert client.post("/configs/risk", json={"data": risk}, headers=h).status_code == 200
    (cfg_dir / "lab").mkdir()
    (cfg_dir / "lab" / "scalp.json").write_text(json.dumps({
        "data_end": "2026-10-16T20:58:00+00:00", "report": "docs/research-report-scalp.md",
        "results": [{"strategy": "scalp_reversion", "symbol": "XAUUSD", "verdict": "FAILED the holdout",
                     "oos_trades": 900, "holdout_trades": 300, "trades_per_week": 5.8}]}))
    (cfg_dir / "lab" / "scalp_btc.json").write_text(json.dumps({
        "data_end": "2026-10-16T20:58:00+00:00", "report": "docs/research-report-scalp_btc.md",
        "results": [{"strategy": "scalp_reversion", "symbol": "BTCUSD", "verdict": "not better than chance",
                     "oos_trades": 600, "holdout_trades": 190, "trades_per_week": 3.7,
                     "params": {"bb_std": 2.5, "session.start_utc": "13:00", "session.end_utc": "21:00"}}]}))
    mode, switches = eng.modes.mode, bus.switches()
    on = client.post("/scalping", json={"enabled": True}, headers=h).json()
    assert on["enabled"] is True and on["lab"]["verdict"] == "FAILED the holdout" and on["lab"]["report"]
    version, data = repo.active_config("scalp_reversion")
    assert data["symbols"] == ["XAUUSD"] and on["version"] == version
    assert "lab FAILED the holdout" in max(repo.config_versions("scalp_reversion"), key=lambda v: v.version).comment
    (row,) = repo.audit_log(action="scalping")
    assert row.details["enabled"] is True and row.details["symbol"] == "XAUUSD"
    assert eng.modes.mode is mode and bus.switches() == switches  # never the mode or the switches
    btc = client.post("/scalping", json={"enabled": True, "strategy": "scalp_reversion", "symbol": "BTCUSD"},
                      headers=h).json()
    assert btc["enabled"] and btc["crypto"] and btc["params"]["bb_std"] == 2.5  # the lab's BTC settings
    assert btc["params"]["session"] == "13:00-21:00 UTC" and btc["lab"]["verdict"] == "not better than chance"
    data = repo.active_config("scalp_reversion")[1]
    assert data["symbols"] == ["XAUUSD", "BTCUSD"] and data["overrides"]["BTCUSD"]["bb_std"] == 2.5
    assert "XAUUSD" not in data["overrides"]  # gold keeps the YAML settings
    assert [o["enabled"] for o in btc["options"]] == [True, True, False]
    off = client.post("/scalping", json={"enabled": False, "strategy": "scalp_reversion", "symbol": "BTCUSD"},
                      headers=h).json()
    assert off["enabled"] is False and repo.active_config("scalp_reversion")[1]["symbols"] == ["XAUUSD"]
    brk = client.post("/scalping", json={"enabled": True, "strategy": "scalp_breakout", "symbol": "BTCUSD"},
                      headers=h).json()
    assert brk["enabled"] and repo.active_config("scalp_breakout")[1]["symbols"] == ["BTCUSD"]
    assert brk["lab"] is None and "lab not run" in max(repo.config_versions("scalp_breakout"),
                                                         key=lambda v: v.version).comment


def test_lab_verdicts_merge_every_lab_run_for_the_strategies_page(stack, tmp_path):
    """FR-45: GET /lab lists each strategy and pair the lab tested, from config/lab/*.json (main.json and a tagged
    run's file), with its run's data end and report; /scalping still finds the scalping result."""
    import json
    import shutil

    from tests.conftest import FIXTURE_CONFIG

    client, eng, repo, bus, settings = stack
    cfg_dir = tmp_path / "config"
    shutil.copytree(FIXTURE_CONFIG, cfg_dir)
    client.app.state.settings = settings.model_copy(update={"config_dir": cfg_dir})
    h = headers(client)
    assert client.get("/lab", headers=h).json() == []
    (cfg_dir / "lab").mkdir()
    (cfg_dir / "lab" / "main.json").write_text(json.dumps({
        "generated": "2026-11-05T07:00:00+00:00", "data_end": "2026-10-16T20:58:00+00:00",
        "report": "docs/research-report.md",
        "results": [{"strategy": "session_breakout", "symbol": "XAUUSD", "verdict": "holds up", "oos_trades": 109},
                    {"strategy": "order_block", "symbol": "USDJPY", "verdict": "FAILED out of sample"}]}))
    (cfg_dir / "lab" / "scalp.json").write_text(json.dumps({
        "generated": "2026-11-02T20:52:09+00:00", "data_end": "2026-10-16T20:57:00+00:00",
        "report": "docs/research-report-scalp.md",
        "results": [{"strategy": "scalp_reversion", "symbol": "XAUUSD", "verdict": "FAILED out of sample"}]}))
    (cfg_dir / "lab" / "broken.json").write_text("{not json")
    lab = client.get("/lab", headers=h).json()
    assert [(r["strategy"], r["symbol"], r["verdict"]) for r in lab] == [
        ("order_block", "USDJPY", "FAILED out of sample"), ("scalp_reversion", "XAUUSD", "FAILED out of sample"),
        ("session_breakout", "XAUUSD", "holds up")]
    assert lab[2]["report"] == "docs/research-report.md" and lab[1]["report"] == "docs/research-report-scalp.md"
    assert client.get("/scalping", headers=h).json()["options"][0]["lab"]["verdict"] == "FAILED out of sample"
