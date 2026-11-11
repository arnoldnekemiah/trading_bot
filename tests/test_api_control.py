"""The control routes over HTTP (FR-16, FR-54): stop, close all, approve / reject and the strategy switches, each
through the API, the Redis bus and a real engine on the mock broker. They pin what the dashboard's buttons rely on."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from bot.domain import Mode, OrderAction, Side, Signal
from tests import test_api
from tests.test_api import headers

pytestmark = pytest.mark.usefixtures("ai_trading")
stack = test_api.stack  # API + bus + engine (fixture)

LIMITS = {"risk_per_trade_pct": 1.0, "max_daily_loss_pct": 3.0, "max_drawdown_pct": 10.0, "max_open_trades_total": 3,
          "max_open_trades_per_symbol": 1}
CAPS = {"EURUSD": 30, "GBPUSD": 30, "USDJPY": 30}


def _complete_risk(client, h, caps: dict | None = None) -> dict:
    cur = client.get("/configs/risk", headers=h).json()
    data = {k: v for k, v in cur["data"].items() if k != "version"}
    data["limits"] = LIMITS
    data["symbols"] = {s: {"max_spread_points": v} for s, v in (caps or CAPS).items()}
    out = client.post("/configs/risk", json={"data": data, "comment": "test limits"}, headers=h)
    assert out.status_code == 200, out.text
    return out.json()


def _position(eng, broker, symbol: str = "EURUSD") -> int:
    """A bot position at the broker (the strategy's magic), far from its stops."""
    name = eng.client.broker_name(symbol)  # the mock broker's own name for the pair
    t = broker.tick(name)
    return broker.inject_position(name, Side.BUY, 0.1, round(t.bid - 0.0500, 5), round(t.bid + 0.0500, 5),
                                  eng.strat_cfgs["quiet_range"].magic)


def _pending(client, eng, h) -> str:
    """Approve mode with one Yes/No request waiting; returns its signal id."""
    _complete_risk(client, h)
    assert client.post("/mode", json={"mode": "approve"}, headers=h).json()["ok"]
    t = eng.client.tick("EURUSD")
    entry = t.price_for(Side.BUY)
    sig = Signal("quiet_range", "EURUSD", Side.BUY, round(entry, 5), round(entry - 0.0020, 5),
                 round(entry + 0.0020, 5), "test signal", t.time, t.time + timedelta(hours=1), 1)
    eng.handle_signal(sig)
    (pending,) = client.get("/approvals", headers=h).json()
    assert pending["signal_id"] == sig.id
    return sig.id


def test_stop_switches_off_and_leaves_the_positions(stack, broker):
    client, eng, repo, _, _ = stack
    h = headers(client)
    assert client.post("/mode", json={"mode": "watch"}, headers=h).json()["ok"]
    _position(eng, broker)
    out = client.post("/stop", json={"close_positions": False, "reason": "stop from dashboard"}, headers=h).json()
    assert out["ok"] and out["message"].startswith("stopped") and out["data"]["mode"] == "off"
    assert eng.modes.mode is Mode.OFF and len(broker.positions()) == 1
    assert repo.mode_changes()[0].reason == "stop from dashboard"
    assert any(a.action == "api:stop" for a in repo.audit_log())


def test_stop_and_close_closes_the_bots_positions(stack, broker):
    client, eng, _, _, _ = stack
    h = headers(client)
    assert client.post("/mode", json={"mode": "watch"}, headers=h).json()["ok"]
    _position(eng, broker)
    eng.publish_state(force=True)  # the bot publishes its state every second: the question counts its trades
    asked = client.post("/stop", json={"close_positions": True}, headers=h)  # closing trades asks first (FR-55)
    assert asked.status_code == 428 and len(broker.positions()) == 1 and eng.modes.mode is Mode.WATCH
    assert asked.json()["detail"] == "Stop trading (mode OFF) and close the 1 bot trade now at market?"
    out = client.post("/stop", json={"close_positions": True, "confirmed": True}, headers=h).json()
    assert out["ok"] and "closed 1/1" in out["message"]
    assert eng.modes.mode is Mode.OFF and broker.positions() == []


def test_close_all_closes_and_keeps_the_mode(stack, broker):
    client, eng, _, _, _ = stack
    h = headers(client)
    assert client.post("/mode", json={"mode": "watch"}, headers=h).json()["ok"]
    _position(eng, broker)
    eng.publish_state(force=True)
    asked = client.post("/close-all", headers=h)  # no body, or one without `confirmed`: the question, nothing sent
    assert asked.status_code == 428 and len(broker.positions()) == 1
    assert asked.json()["detail"] == "Close the 1 bot trade now at market? The mode stays WATCH."
    assert client.post("/close-all", json={"confirmed": False}, headers=h).status_code == 428
    out = client.post("/close-all", json={"confirmed": True}, headers=h).json()
    assert out["ok"] and "closed 1/1" in out["message"] and out["data"]["mode"] == "watch"
    assert eng.modes.mode is Mode.WATCH and broker.positions() == []


def test_a_yes_sends_the_order_and_a_second_yes_is_refused(stack, broker):
    client, eng, repo, _, _ = stack
    h = headers(client)
    sid = _pending(client, eng, h)
    out = client.post(f"/signals/{sid}/approve", headers=h).json()
    assert out["ok"] and out["message"] == "order sent", out
    assert [r.action for r in broker.sent] == [OrderAction.OPEN]
    assert repo.get_signal(sid).status == "filled" and repo.get_signal(sid).decided_by == "owner"
    again = client.post(f"/signals/{sid}/approve", headers=h).json()  # a double click, or Telegram answered first
    assert not again["ok"] and "expired or already handled" in again["message"]
    assert len(broker.sent) == 1


def test_a_no_rejects_and_nothing_is_sent(stack, broker):
    client, eng, repo, _, _ = stack
    h = headers(client)
    sid = _pending(client, eng, h)
    out = client.post(f"/signals/{sid}/reject", headers=h).json()
    assert out["ok"] and out["message"] == "rejected"
    assert broker.sent == [] and repo.get_signal(sid).status == "rejected"
    assert client.get("/approvals", headers=h).json() == []
    again = client.post(f"/signals/{sid}/reject", headers=h).json()
    assert not again["ok"] and "expired or already handled" in again["message"]


def test_an_unknown_signal_is_refused(stack):
    client, _, _, _, _ = stack
    out = client.post("/signals/nope/approve", headers=headers(client)).json()
    assert not out["ok"] and "expired or already handled" in out["message"]


def test_switches_off_and_on(stack):
    client, eng, _, bus, _ = stack
    h = headers(client)
    off = client.post("/switches", json={"strategy": "quiet_range", "symbol": "EURUSD", "enabled": False},
                      headers=h).json()
    assert off["ok"] and off["message"] == "quiet_range:EURUSD off" and not bus.is_enabled("quiet_range", "EURUSD")
    on = client.post("/switches", json={"strategy": "quiet_range", "symbol": "EURUSD", "enabled": True},
                     headers=h).json()
    assert on["ok"] and on["message"] == "quiet_range:EURUSD on" and bus.is_enabled("quiet_range", "EURUSD")
    whole = client.post("/switches", json={"strategy": "quiet_range", "enabled": False}, headers=h).json()
    assert whole["ok"] and whole["message"] == "quiet_range off" and not bus.is_enabled("quiet_range", "GBPUSD")


def test_switching_on_a_pair_without_a_spread_cap_says_the_bot_fell_back_to_off(stack):
    client, eng, _, _, _ = stack
    h = headers(client)
    _complete_risk(client, h, {s: v for s, v in CAPS.items() if s != "GBPUSD"})
    body = {"strategy": "quiet_range", "symbol": "GBPUSD"}
    assert client.post("/switches", json={**body, "enabled": False}, headers=h).json()["ok"]
    assert client.post("/mode", json={"mode": "approve"}, headers=h).json()["ok"]  # GBPUSD is off: no cap needed
    out = client.post("/switches", json={**body, "enabled": True}, headers=h).json()
    assert out["ok"] and "fell back to Off" in out["message"] and "GBPUSD" in out["message"]
    assert out["data"]["mode"] == "off" and eng.modes.mode is Mode.OFF


# ------------------------------------------------------------------ saves and their reload (FR-54)


def test_a_save_is_never_reported_as_failed_because_of_its_reload(stack, monkeypatch):
    """The new version is saved before the bot is asked to reload: a bot that is offline or slow must not turn the
    save into an error (the page would say it failed and the administrator would save it twice)."""
    from fastapi import HTTPException

    from api.routes import configs

    client, eng, repo, bus, _ = stack
    h = headers(client)
    cur = client.get("/configs/risk", headers=h).json()
    data = {k: v for k, v in cur["data"].items() if k != "version"}

    def slow(*args, **kwargs):
        raise HTTPException(504, "bot did not answer in time")

    real = configs.send_command
    monkeypatch.setattr(configs, "send_command", slow)
    out = client.post("/configs/risk", json={"data": data, "comment": "slow bot"}, headers=h)
    assert out.status_code == 200 and out.json()["version"] == cur["version"] + 1
    assert out.json()["reload"] == {"status": "timeout", "ok": False, "fell_back": False,
                                    "message": "bot did not answer in time"}
    monkeypatch.setattr(configs, "send_command", real)

    bus.r.set("bot:heartbeat", '{"ts": 0}')  # the bot looks stopped
    out = client.post("/configs/risk", json={"data": data, "comment": "bot down"}, headers=h)
    assert out.status_code == 200 and out.json()["version"] == cur["version"] + 2
    assert out.json()["reload"]["status"] == "offline" and not out.json()["reload"]["ok"]
    assert [r.version for r in repo.config_versions("risk")][:2] == [cur["version"] + 2, cur["version"] + 1]


def test_a_reload_that_switches_the_bot_off_says_so(stack):
    client, eng, _, _, _ = stack
    h = headers(client)
    saved = _complete_risk(client, h)
    assert saved["reload"]["status"] == "ok" and saved["reload"]["ok"] and not saved["reload"]["fell_back"]
    assert client.post("/mode", json={"mode": "approve"}, headers=h).json()["ok"]
    cur = client.get("/configs/risk", headers=h).json()
    data = {k: v for k, v in cur["data"].items() if k != "version"}
    data["limits"] = {**data["limits"], "max_daily_loss_pct": None}  # a limit the bot needs is no longer set
    out = client.post("/configs/risk", json={"data": data}, headers=h).json()
    assert out["reload"]["ok"] and out["reload"]["fell_back"] and "max_daily_loss_pct" in out["reload"]["message"]
    assert eng.modes.mode is Mode.OFF


def test_status_says_how_old_the_state_is_and_when_not_to_trust_it(stack):
    client, eng, _, bus, _ = stack
    h = headers(client)
    eng.publish_state(force=True)
    s = client.get("/status", headers=h).json()
    assert s["online"] and not s["stale"] and 0 <= s["state_age_s"] < 5 and s["stale_after_s"] == 20
    state = bus.read_state()
    bus.write_state({**state, "ts": state["ts"] - 600})  # the bot stopped ten minutes ago
    bus.r.set("bot:heartbeat", '{"ts": 0}')
    s = client.get("/status", headers=h).json()
    assert not s["online"] and s["stale"] and 595 < s["state_age_s"] < 610
    assert s["state"]["connected"] is True  # the last state is still there: the answer says it is old


# ------------------------------------------------------------------ instruments: one save (FR-54)


def test_instruments_saves_the_list_the_caps_and_the_deviation_together(stack):
    client, eng, repo, _, _ = stack
    h = headers(client)
    table = client.get("/admin/instruments", headers=h).json()
    risk_v = table["risk_version"]
    out = client.put("/admin/instruments", json={
        "symbols": ["EURUSD", "GBPUSD"], "caps": {"EURUSD": 25, "GBPUSD": 30}, "deviations": {"EURUSD": 6},
        "base_risk_version": risk_v}, headers=h)
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["offered"] == ["EURUSD", "GBPUSD"] and body["risk_version"] == risk_v + 1
    assert body["saved"] == {"client_instruments": 1, "risk": risk_v + 1}
    rows = {i["symbol"]: i for i in body["instruments"]}
    assert rows["EURUSD"]["max_spread_points"] == 25 and rows["EURUSD"]["deviation_points"] == 6
    assert rows["GBPUSD"]["max_spread_points"] == 30 and body["warnings"] == []
    assert body["reload"]["status"] == "ok" and eng.risk_cfg.symbol("EURUSD").max_spread_points == 25
    actions = [a.action for a in repo.audit_log(limit=10)]
    assert "instruments_saved" in actions and "config_saved" in actions

    # only what changed is saved: the same list with one cap removed is a new risk version, not a new list
    out = client.put("/admin/instruments", json={"symbols": ["EURUSD", "GBPUSD"], "caps": {"GBPUSD": None},
                                                 "base_risk_version": risk_v + 1}, headers=h).json()
    assert out["saved"] == {"risk": risk_v + 2}
    assert out["warnings"] == ["GBPUSD: no spread cap, so every order on it is blocked"]


def test_instruments_saves_nothing_when_any_part_is_refused(stack):
    client, _, repo, _, _ = stack
    h = headers(client)
    risk_v = client.get("/admin/instruments", headers=h).json()["risk_version"]

    def versions() -> tuple:
        return (len(repo.config_versions("risk")), len(repo.config_versions("client_instruments")))

    before = versions()
    stale = client.put("/admin/instruments", json={"symbols": ["EURUSD"], "caps": {"EURUSD": 25},
                                                   "base_risk_version": risk_v + 5}, headers=h)
    assert stale.status_code == 409 and "changed since you opened this page" in stale.json()["detail"]
    bad = client.put("/admin/instruments", json={"symbols": ["EURUSD"], "caps": {"EURUSD": -5},
                                                 "base_risk_version": risk_v}, headers=h)
    assert bad.status_code == 422
    unknown = client.put("/admin/instruments", json={"symbols": ["EURUSD"], "caps": {"XAGUSD": 250}}, headers=h)
    assert unknown.status_code == 422 and "XAGUSD" in unknown.json()["detail"]
    assert versions() == before  # the offered list was not saved either: both or neither


# ------------------------------------------------------------------ FR-55: one sender, late answers, the confirm rule


def test_every_answer_carries_its_command_id_and_is_audited_on_the_api_trail(stack):
    client, _, repo, _, _ = stack
    h = headers(client)
    out = client.post("/mode", json={"mode": "watch", "reason": "testing"}, headers=h).json()
    assert out["ok"] and len(out["command_id"]) == 32
    row = next(a for a in repo.audit_log() if a.action == "api:set_mode")
    assert row.details == {"args": {"mode": "watch", "reason": "testing"}, "ok": True, "message": "mode watch"}
    assert row.actor == "owner" and row.source == "dashboard"  # `confirmed` is the sender's, never the bot's args


def test_what_only_reduces_risk_needs_no_confirm_over_the_api(stack):
    client, eng, _, _, _ = stack
    h = headers(client)
    for mode in ("watch", "off"):
        assert client.post("/mode", json={"mode": mode}, headers=h).json()["ok"]
    assert client.post("/stop", json={"close_positions": False}, headers=h).json()["ok"]
    assert eng.modes.mode is Mode.OFF


def test_auto_asks_once_and_not_again_when_the_bot_is_already_in_auto(stack):
    client, eng, _, _, _ = stack
    h = headers(client)
    _complete_risk(client, h)
    asked = client.post("/mode", json={"mode": "auto"}, headers=h)
    assert asked.status_code == 428 and eng.modes.mode is Mode.OFF
    assert asked.json()["detail"] == "Switch to AUTO? The bot will then place orders by itself, without asking."
    assert client.post("/mode", json={"mode": "auto", "confirmed": True}, headers=h).json()["ok"]
    assert eng.modes.mode is Mode.AUTO
    again = client.post("/mode", json={"mode": "auto"}, headers=h)  # already there: nothing to confirm
    assert again.status_code == 200 and again.json()["message"] == "already auto"


def test_an_offline_bot_answers_503_in_the_shared_words_and_is_never_asked_to_confirm(stack):
    client, _, repo, bus, _ = stack
    h = headers(client)
    bus.r.set("bot:heartbeat", '{"ts": 0}')
    for path, body in (("/mode", {"mode": "auto"}), ("/close-all", None), ("/stop", {"close_positions": True})):
        r = client.post(path, json=body, headers=h) if body is not None else client.post(path, headers=h)
        assert r.status_code == 503, path
        assert r.json()["detail"].startswith("Not sent: the bot is offline") and "Nothing was changed" in \
            r.json()["detail"]
    assert any(a.action == "api:close_all" and a.details["result"] == "bot offline" for a in repo.audit_log())


def test_a_command_the_bot_has_not_answered_yet_is_504_with_an_id_to_ask_again(stack, monkeypatch):
    from bot import commands

    client, eng, repo, _, _ = stack
    h = headers(client)
    busy, real = [True], eng.process_commands
    monkeypatch.setattr(eng, "process_commands", lambda: None if busy[0] else real())  # the bot is busy
    monkeypatch.setattr(commands, "DEFAULT_TIMEOUT_S", 0.2)
    r = client.post("/mode", json={"mode": "watch"}, headers=h)
    assert r.status_code == 504
    body = r.json()
    assert body["detail"] == commands.TIMEOUT and body["command"] == "set_mode" and len(body["command_id"]) == 32
    row = next(a for a in repo.audit_log() if a.action == "api:set_mode")
    assert row.details["result"] == "timeout" and row.details["command_id"] == body["command_id"]
    waiting = client.get(f"/commands/{body['command_id']}", headers=h).json()
    assert waiting == {"status": "pending", "command_id": body["command_id"], "online": True}
    busy[0] = False  # the bot gets to it: the command was sent, so it is carried out late
    for _ in range(100):
        answer = client.get(f"/commands/{body['command_id']}", headers=h).json()
        if answer["status"] == "done":
            break
        time.sleep(0.02)
    assert answer["status"] == "done" and answer["ok"] and answer["message"] == "mode watch"
    assert answer["data"]["mode"] == "watch" and eng.modes.mode is Mode.WATCH


def test_the_late_answer_route_takes_only_a_command_id(stack):
    client, *_ = stack
    h = headers(client)
    for bad in ("abc", "Z" * 32, "0" * 31, "0" * 33, "bot:mode"):
        assert client.get(f"/commands/{bad}", headers=h).status_code == 422, bad
    unknown = client.get(f"/commands/{'0' * 32}", headers=h).json()
    assert unknown["status"] == "pending"  # never sent, or older than the 10 minutes an answer is kept
    assert client.get(f"/commands/{'0' * 32}").status_code == 401


def test_a_save_from_a_page_that_is_behind_is_refused(stack):
    client, _, repo, _, _ = stack
    h = headers(client)
    cur = client.get("/configs/risk", headers=h).json()
    data = {k: v for k, v in cur["data"].items() if k != "version"}
    first = client.post("/configs/risk", json={"data": data, "base_version": cur["version"]}, headers=h)
    assert first.status_code == 200 and first.json()["version"] == cur["version"] + 1
    stale = client.post("/configs/risk", json={"data": data, "base_version": cur["version"]}, headers=h)
    assert stale.status_code == 409
    assert stale.json()["detail"] == f"The config changed since you opened it (now v{cur['version'] + 1}): " \
                                     "reload the page."
    assert repo.active_config("risk")[0] == cur["version"] + 1  # nothing saved
    assert client.post("/configs/risk", json={"data": data}, headers=h).status_code == 200  # no base: as before
