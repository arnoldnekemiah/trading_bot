"""FR-56 over HTTP, through the API, the Redis bus and a real engine on the mock broker: the analysis and taking a
setup by its id (what Telegram's /analyze and Take do), and what /status and the account list say about a bot that
is Off (the reason, and the one Resume rule)."""

from __future__ import annotations

import pytest

from bot import commands
from bot.domain import Mode, OrderAction
from tests import test_api
from tests.test_analysis import Always
from tests.test_api import headers
from tests.test_api_control import _complete_risk

pytestmark = pytest.mark.usefixtures("ai_trading")
stack = test_api.stack  # API + bus + engine (fixture)


def _auto(client, eng, h) -> None:
    eng.strategies["quiet_range"] = Always()  # a setup on every look, so it still stands when it is taken
    _complete_risk(client, h)
    assert client.post("/mode", json={"mode": "auto", "confirmed": True}, headers=h).json()["ok"]


def _setup(client, h) -> dict:
    out = client.post("/analyze", json={"symbol": "eur/usd"}, headers=h)
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["ok"] and body["data"]["symbol"] == "EURUSD" and body["command_id"]
    (s,) = body["data"]["strategies"]
    return s["signal"]


def test_analyze_answers_with_the_reading_and_a_setup_that_can_be_taken(stack):
    client, eng, repo, _, _ = stack
    h = headers(client)
    _auto(client, eng, h)
    g = _setup(client, h)
    assert g["tradable"] is True and len(g["setup_id"]) == 12 and g["side"] == "buy" and g["expires_in"] == 300
    data = client.post("/analyze", json={"symbol": "EURUSD"}, headers=h).json()["data"]
    assert len(data["chart"]["t"]) == 120 and set(data["trend"]) == {"H4", "H1", "M15"}
    assert repo.for_account(1).signals() == []  # an analysis places nothing
    bad = client.post("/analyze", json={"symbol": "XAUUSD"}, headers=h).json()  # the mock broker has no gold
    assert bad["ok"] is False and "not available" in bad["message"]
    assert client.post("/analyze", json={"symbol": "x"}, headers=h).status_code == 422


def test_take_asks_to_confirm_then_trades_that_setup_once(stack, broker):
    client, eng, repo, _, _ = stack
    h = headers(client)
    _auto(client, eng, h)
    g = _setup(client, h)
    path = f"/setups/{g['setup_id']}/take"
    asked = client.post(path, json={"symbol": "EURUSD", "strategy": "quiet_range", "side": "buy"}, headers=h)
    assert asked.status_code == 428 and broker.sent == []  # the question, nothing sent
    assert asked.json()["detail"].startswith("Take quiet range BUY EURUSD?")
    assert client.post(path, headers=h).status_code == 428  # no body at all: the same rule
    out = client.post(path, json={"confirmed": True}, headers=h).json()
    assert out["ok"] and out["data"]["code"] == "sent" and out["data"]["signal_id"] == g["setup_id"]
    (req,) = [r for r in broker.sent if r.action is OrderAction.OPEN]
    assert req.sl == g["sl"] and req.tp == g["tp"]  # the levels that were shown
    again = client.post(path, json={"confirmed": True}, headers=h).json()  # a second click
    assert again["ok"] is False and again["data"]["code"] == "gone"
    assert len([r for r in broker.sent if r.action is OrderAction.OPEN]) == 1
    rows = repo.for_account(1).audit_log(action="api:execute_setup")
    assert len(rows) == 2 and rows[-1].details["args"] == {"setup_id": g["setup_id"]}


def test_take_in_off_is_refused_by_the_bot_and_keeps_the_setup(stack, broker):
    client, eng, _, _, _ = stack
    h = headers(client)
    eng.strategies["quiet_range"] = Always()
    _complete_risk(client, h)
    g = _setup(client, h)
    path = f"/setups/{g['setup_id']}/take"
    out = client.post(path, json={"confirmed": True}, headers=h).json()
    assert out["ok"] is False and out["data"]["code"] == "mode" and "switch to Approve or Auto" in out["message"]
    assert client.post("/mode", json={"mode": "auto", "confirmed": True}, headers=h).json()["ok"]
    assert client.post(path, json={"confirmed": True}, headers=h).json()["data"]["code"] == "sent"  # still standing
    assert len(broker.sent) == 1


def test_the_setup_routes_are_for_the_administrators_own_bot_only(stack):
    client, _, repo, _, _ = stack
    h = headers(client)
    uid = repo.add_user("ann@example.com", status="active", password_hash="x")
    acct = repo.add_account("Ann demo", user_id=uid, status="active")
    assert client.post(f"/analyze?account={acct}", json={"symbol": "EURUSD"}, headers=h).status_code == 409
    assert client.post(f"/setups/9f3a1c0b7d2e/take?account={acct}", json={"confirmed": True},
                       headers=h).status_code == 409
    assert client.post("/setups/not-an-id/take", json={"confirmed": True}, headers=h).status_code == 422
    assert client.post("/analyze", json={"symbol": "EURUSD"}).status_code == 401


def test_with_the_bot_offline_nothing_is_asked_and_nothing_is_sent(stack, monkeypatch):
    from bot import bus as bus_mod

    client, _, _, _, _ = stack
    h = headers(client)
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + 300)  # the heartbeat is five minutes old
    for path, body in (("/analyze", {"symbol": "EURUSD"}), ("/setups/9f3a1c0b7d2e/take", {})):
        out = client.post(path, json=body, headers=h)
        assert out.status_code == 503 and out.json()["detail"].startswith("Not sent: the bot is offline")


# ------------------------------------------------------------------ why the bot is Off, and Resume


def test_status_offers_resume_after_a_restart_for_the_last_chosen_mode_only(stack, monkeypatch):
    client, eng, _, bus, _ = stack
    h = headers(client)
    eng.publish_state(force=True)
    s = client.get("/status", headers=h).json()
    assert s["mode"] == "off" and s["state"]["off_reason"]["source"] == "boot"
    assert s["resume"] is None  # nobody had chosen a mode before this start
    bus.remember_owner_choice(mode="approve")  # what the bot remembers of a person's own choice
    s = client.get("/status", headers=h).json()
    assert s["resume"]["mode"] == "approve" and s["resume"]["since"] == s["state"]["off_reason"]["at"]
    bus.remember_owner_choice(mode="off")  # they had stopped it themselves
    assert client.get("/status", headers=h).json()["resume"] is None
    bus.remember_owner_choice(mode="auto")
    real = commands.resume_offer
    monkeypatch.setattr(commands, "resume_offer",
                        lambda state, choice, now: real(state, choice, now + commands.RESUME_VALID_S + 1))
    assert client.get("/status", headers=h).json()["resume"] is None  # twelve hours on: no offer


def test_a_limit_gives_its_reason_and_never_a_resume_and_the_actor_is_shown_as_administrator(stack):
    client, eng, _, bus, _ = stack
    h = headers(client)
    _complete_risk(client, h)
    assert client.post("/mode", json={"mode": "watch", "reason": "testing"}, headers=h).json()["ok"]
    eng.modes.force_off("daily loss 3.20% >= limit 3.0%")
    eng.publish_state(force=True)
    s = client.get("/status", headers=h).json()
    why = s["state"]["off_reason"]
    assert eng.modes.mode is Mode.OFF and why["forced"] is True and why["reason"].startswith("daily loss")
    assert s["resume"] is None  # the last choice was Watch, but a limit is never resumed with one click
    (row,) = [a for a in client.get("/admin/accounts", headers=h).json() if a["id"] == 1]
    assert row["mode"] == "off" and row["off_reason"]["reason"].startswith("daily loss")
    assert client.post("/mode", json={"mode": "watch"}, headers=h).json()["ok"]
    assert client.post("/stop", json={"close_positions": False, "reason": "going to bed"}, headers=h).json()["ok"]
    eng.publish_state(force=True)
    why = client.get("/status", headers=h).json()["state"]["off_reason"]
    assert why["forced"] is False and why["by"] == "Administrator" and why["reason"] == "going to bed"
    assert bus.read_state()["off_reason"]["by"] == "owner"  # the bot's own record keeps the login
    assert client.post("/mode", json={"mode": "watch"}, headers=h).json()["ok"]
    eng.publish_state(force=True)
    (row,) = [a for a in client.get("/admin/accounts", headers=h).json() if a["id"] == 1]
    assert row["off_reason"] is None and client.get("/status", headers=h).json()["state"]["off_reason"] is None
