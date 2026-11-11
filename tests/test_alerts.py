import pytest

from bot.alerts import format_daily_summary, format_event, format_status, parse_command
from bot.bus import CommandType

pytestmark = pytest.mark.usefixtures("ai_trading")  # AI trading retired (FR-44): its dormant code switched on


def test_parse_mode_commands():
    c = parse_command("/watch", actor="telegram:arnold")
    assert c.type is CommandType.SET_MODE and c.args["mode"] == "watch" and c.source == "telegram"
    assert parse_command("/auto@MyBot").args["mode"] == "auto"
    assert parse_command("/closeall").type is CommandType.CLOSE_ALL
    assert parse_command("/nonsense") is None and parse_command("") is None


def test_approval_request_has_buttons():
    text, buttons = format_event({"type": "approval_request", "data": {
        "signal_id": "abc123", "symbol": "EURUSD", "side": "buy", "volume": 0.5, "entry": 1.085, "sl": 1.083,
        "tp": 1.087, "reason": "fade", "risk": "0.5 lots", "expires_in": 60}})
    assert "approve?" in text and "EURUSD" in text and "1 min" in text
    assert buttons == [("✅ Yes, trade", "ap:abc123"), ("❌ No", "rj:abc123")]


def test_trade_closed_and_breach_messages():
    text, _ = format_event({"type": "trade_closed", "data": {
        "symbol": "EURUSD", "side": "buy", "close_reason": "tp", "close_price": 1.087, "profit": 100.0,
        "commission": -7.0, "swap": 0.0, "r_multiple": 1.0}})
    assert "+93.00" in text and "+1.00R" in text
    text, _ = format_event({"type": "limit_breach", "data": {"reason": "daily loss 3% >= limit"}})
    assert "OFF" in text
    assert format_event({"type": "state", "data": {}}) is None


def test_status_and_summary():
    s = format_status({"mode": "watch", "connected": True, "account": {
        "login": 1, "trade_mode": "demo", "equity": 10000.0, "currency": "USD"}, "today": {"pnl": 12.5},
        "positions": [], "risk_missing": ["limits.risk_per_trade_pct"]}, 3)
    assert "WATCH" in s and "+12.50" in s and "Approve/Auto disabled" in s
    assert "AI scanner: off" in s and "AI scanner: ON" in format_status({"mode": "auto", "ai_auto": True}, 1)
    lost = format_status({"mode": "auto", "connected": False, "connection_lost_for_s": 12.4,
                          "connection_grace_s": 60}, 3)
    assert "DISCONNECTED" in lost and "link lost 12s ago" in lost and "up to 60s" in lost
    assert format_status(None, None).startswith("No state")
    txt = format_daily_summary({"trades": 2, "win_rate": 0.5, "net_profit": 10.0, "avg_r": 0.2, "units": "money"},
                               {"trades": 0}, "2026-10-18")
    assert "Live: 2 trades" in txt and "Paper: no trades" in txt


def test_find_chat_ids(monkeypatch):
    import io
    import json as _json
    import urllib.request

    from bot.alerts import find_chat_ids

    payload = {"ok": True, "result": [
        {"update_id": 1, "message": {"chat": {"id": 42, "type": "private", "first_name": "Arnold"}}},
        {"update_id": 2, "message": {"chat": {"id": 42, "type": "private", "first_name": "Arnold"}}},
        {"update_id": 3, "message": {"chat": {"id": -100, "type": "group", "title": "Team"}}}]}

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: Resp(_json.dumps(payload).encode()))
    chats = find_chat_ids("TOKEN")
    assert {c["id"] for c in chats} == {42, -100}
    assert next(c for c in chats if c["id"] == 42)["name"] == "Arnold"


def test_stop_and_report_commands():
    from bot.alerts import report_days

    c = parse_command("/stop")
    assert c.type is CommandType.STOP and c.args["close_positions"] is False
    assert parse_command("/stop close").args["close_positions"] is True
    assert parse_command("/stop all").args["close_positions"] is True
    assert report_days("/report") == 7 and report_days("/report 30") == 30 and report_days("/report x") == 7
    assert report_days("/report 9999") == 365


def test_plan_command_and_caption():
    from bot.alerts import format_plan_item

    assert parse_command("/plan").type is CommandType.PLAN
    item = {"symbol": "XAUUSD", "strategy": "order_block", "timeframe": "M15", "bid": 4100.5, "ask": 4100.7,
            "atr": 4.0, "session": "07:00-17:00 UTC", "confirm": "touch", "rr": 2.0, "trend_filter": "ema",
            "zones": [{"side": "buy", "low": 4010.0, "high": 4014.0, "entry": 4014.0, "sl": 4009.2, "tp": 4023.6,
                       "lots": 0.1, "risk": 50.0, "distance_atr": 21.6, "trend_ok": False,
                       "formed": "2026-10-19T10:15:00+00:00", "valid_until": "2026-10-20T10:15:00+00:00"}]}
    text = format_plan_item(item, "requested")
    assert text.startswith("📋 TRADE PLAN - XAUUSD (order block, M15)")
    assert "BUY zone 4010 - 4014 (21.6 ATR below price)" in text and "SL 4009.2 | TP 4023.6 (2R)" in text
    assert "valid to Tue 10:15 UTC" in text and "trend filter blocks it now" in text
    assert format_plan_item({**item, "zones": []}, "new zone").startswith("🆕 NEW ZONE")
    assert "No fresh zone" in format_plan_item({**item, "zones": []}, "mode")


def test_every_help_command_is_registered():
    import re

    from bot.alerts import HELP, TELEGRAM_COMMANDS

    advertised = set(re.findall(r"(?:^|\s)/(\w+)", HELP))
    assert advertised and advertised <= set(TELEGRAM_COMMANDS), advertised - set(TELEGRAM_COMMANDS)
    assert {"plan", "report", "help", "start", "status", "stop"} <= set(TELEGRAM_COMMANDS)


def test_blocked_signal_alert_only_in_approve_auto_and_throttled():
    from types import SimpleNamespace

    from bot.alerts import TelegramService

    ev = {"type": "signal_blocked", "data": {"signal_id": "s1", "symbol": "XAUUSD", "side": "buy", "entry": 4100.5,
                                             "sl": 4090.0, "tp": 4120.0, "mode": "auto", "strategy": "order_block",
                                             "reason": "spread 350 pts > max 300"}}
    text, buttons = format_event(ev)
    assert "not traded (AUTO)" in text and "BUY XAUUSD" in text and "spread 350" in text and buttons is None
    assert format_event({**ev, "data": {**ev["data"], "mode": "watch"}}) is None
    svc = TelegramService(SimpleNamespace(telegram_chat_id=1), bus=None, repo=None)
    assert svc._dupe("text one", key="blocked:XAUUSD:spread", window_s=900) is False
    assert svc._dupe("text two", key="blocked:XAUUSD:spread", window_s=900) is True  # same key inside the window
    assert svc._dupe("text one", key="blocked:GBPUSD:spread", window_s=900) is False
    assert svc._dupe("plain") is False and svc._dupe("plain") is True  # exact-text dedupe still works


def test_trade_command_parsing():
    c = parse_command("/trade eurusd BUY", actor="telegram:arnold")
    assert c.type is CommandType.MANUAL_TRADE and c.source == "telegram"
    assert c.args == {"symbol": "EURUSD", "side": "buy", "stop_points": None}
    assert parse_command("/trade BTCJPY sell 50000").args["stop_points"] == 50000.0
    assert parse_command("/trade EURUSD") is None  # usage -> HELP
    assert parse_command("/trade EURUSD long") is None
    assert parse_command("/trade EURUSD buy abc") is None and parse_command("/trade EURUSD buy -5") is None
    from bot.alerts import HELP, TELEGRAM_COMMANDS

    assert "trade" in TELEGRAM_COMMANDS and "/trade SYMBOL buy|sell" in HELP


def test_events_published_while_telegram_was_down_are_relayed_later():
    import asyncio
    import time
    from types import SimpleNamespace

    import fakeredis

    from bot.alerts import TelegramService, event_stale
    from bot.bus import Bus, EventType

    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    svc = TelegramService(SimpleNamespace(telegram_chat_id=1), bus=bus, repo=None)
    handled = []

    async def handle(app, ev):
        handled.append(ev["type"])

    svc.handle_event = handle
    assert asyncio.run(svc.relay_once(None)) == 0  # first run: cursor at the end
    bus.publish_event(EventType.TRADE_OPENED, {"symbol": "XAUUSD"})  # Telegram is "down" now
    bus.publish_event(EventType.APPROVAL_REQUEST, {"signal_id": "s1", "expires_in": 300})
    assert asyncio.run(svc.relay_once(None)) == 2 and handled == ["trade_opened", "approval_request"]
    assert asyncio.run(svc.relay_once(None)) == 0  # each event once

    now = time.time()
    assert event_stale({"type": "approval_request", "ts": now - 400, "data": {"expires_in": 300}}, now)
    assert event_stale({"type": "plan", "ts": now - 1000, "data": {}}, now)
    assert event_stale({"type": "trade_closed", "ts": now - 7 * 3600, "data": {}}, now)
    assert event_stale({"type": "trade_closed", "ts": now - 3600, "data": {}}, now) is None


def test_a_timed_out_command_gets_its_late_answer():
    import asyncio
    from types import SimpleNamespace

    import fakeredis

    from bot.alerts import TelegramService
    from bot.bus import Ack, Bus, Command

    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    svc = TelegramService(SimpleNamespace(telegram_chat_id=1), bus=bus, repo=None)
    sent = []

    async def send(app, text, **kw):
        sent.append(text)

    svc.send = send
    cmd = Command(CommandType.SET_MODE, {"mode": "auto"})
    bus.ack(Ack(cmd.id, True, "mode auto"))
    asyncio.run(svc.late_answer(None, cmd, wait_s=0))
    other = Command(CommandType.CLOSE_ALL)
    asyncio.run(svc.late_answer(None, other, wait_s=0))
    assert sent == ['Late answer for "Switch to AUTO": ✅ mode auto',
                    '⚠️ Still no answer for "Close all trades". It may or may not have been carried out: check '
                    "the status before repeating it."]


def test_resume_buttons_send_the_owners_mode_change():
    from bot.alerts import RESUME_VALID_S, resume_buttons, resume_command

    text, buttons = format_event({"type": "alert", "data": {
        "title": "Bot restarted in Off", "message": "tap to resume",
        "resume": {"mode": "auto", "ai_auto": True, "at": 1000.0}}})
    assert buttons == [("▶️ Resume AUTO", "rs:auto:1000"), ("🤖 AI scanner on", "rs:ai:1000")]
    assert resume_buttons(None) is None and format_event({"type": "alert", "data": {"title": "x"}})[1] is None
    c, why = resume_command("auto:1000", "telegram:arnold", 1060.0)
    assert why == "" and c.type is CommandType.SET_MODE and c.args["mode"] == "auto" and c.actor == "telegram:arnold"
    c, _ = resume_command("ai:1000", "telegram:arnold", 1060.0)
    assert c.type is CommandType.AI_AUTO and c.args == {"enabled": True}
    c, why = resume_command("auto:1000", "telegram:arnold", 1000.0 + RESUME_VALID_S + 1)
    assert c is None and "expired" in why
    assert resume_command("off:1000", "x", 1001.0)[0] is None


def test_daily_drift_message_lists_drifting_pairs(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from bot.alerts import TelegramService
    from bot.analytics import scorecards

    svc = TelegramService(SimpleNamespace(telegram_chat_id=1), bus=None, repo=None)
    svc.drift_tolerance = lambda: {"win_rate": 0.1}
    sent = []

    async def send(app, text, buttons=None, **kw):
        sent.append((text, buttons))

    svc.send = send
    row = {"kind": "live", "strategy": "order_block", "symbol": "GBPUSD", "trades": 25, "enough": True,
           "drift": [{"metric": "win_rate", "live": 0.3, "backtest": 0.55}]}
    monkeypatch.setattr(scorecards, "drift_check", lambda repo, tol, now: [row])
    asyncio.run(svc.send_drift(None))
    (text, buttons), = sent
    assert "win_rate 0.30 vs 0.55" in text and buttons == [("⏸ Switch off order block GBPUSD",
                                                             "so:order_block:GBPUSD")]
    monkeypatch.setattr(scorecards, "drift_check", lambda repo, tol, now: [{**row, "drift": []}])
    asyncio.run(svc.send_drift(None))
    assert len(sent) == 1  # nothing drifting: no message


def test_event_relay_sends_approvals_with_buttons_and_trade_reports():
    import asyncio
    from types import SimpleNamespace

    from bot.alerts import TelegramService

    svc = TelegramService(SimpleNamespace(telegram_chat_id=1), bus=None, repo=None)
    sent, reports, plans = [], [], []

    async def send(app, text, buttons=None, photo=None, **kw):
        sent.append((text, buttons, photo))

    async def trade_report(app, trade_id):
        reports.append(trade_id)

    async def plan(app, d):
        plans.append(d["reason"])

    svc.send, svc.send_trade_report, svc.send_plan = send, trade_report, plan
    approval = {"type": "approval_request", "data": {
        "signal_id": "abc", "symbol": "EURUSD", "side": "buy", "volume": 0.5, "entry": 1.085, "sl": 1.083,
        "tp": 1.087, "reason": "fade", "risk": "0.5 lots", "expires_in": 60}}
    asyncio.run(svc.handle_event(None, approval))
    assert sent[-1][1] == [("✅ Yes, trade", "ap:abc"), ("❌ No", "rj:abc")]
    asyncio.run(svc.handle_event(None, {"type": "trade_closed", "data": {
        "trade_id": 7, "symbol": "EURUSD", "side": "buy", "close_reason": "tp", "close_price": 1.087,
        "profit": 10.0, "commission": 0.0, "swap": 0.0, "r_multiple": 1.0}}))
    assert reports == [7]
    asyncio.run(svc.handle_event(None, {"type": "plan", "data": {"reason": "mode", "items": []}}))
    assert plans == ["mode"]
    blocked = {"type": "signal_blocked", "data": {"signal_id": "s1", "symbol": "XAUUSD", "side": "buy",
                                                  "entry": 1.0, "sl": 0.9, "tp": 1.2, "mode": "auto",
                                                  "strategy": "order_block", "reason": "spread"}}
    n = len(sent)
    asyncio.run(svc.handle_event(None, blocked))
    asyncio.run(svc.handle_event(None, blocked))
    assert len(sent) == n + 2  # send() itself dedupes by key; both calls reach it with the same key


def test_status_says_why_the_bot_is_off_and_that_a_stopped_bots_numbers_are_old():
    """FR-55: /status answers "why is it Off?", and never shows a stopped bot's last state as the present."""
    base = {"mode": "off", "connected": True, "ts": 1_000.0}
    forced = format_status({**base, "off_reason": {"reason": "daily loss 3.2% >= limit 3%", "forced": True,
                                                   "by": "system", "source": "bot",
                                                   "at": "2026-11-11T14:02:00+00:00"}}, 3, now=1_002.0)
    assert "Off since 14:02 UTC: the bot switched itself off: daily loss 3.2% >= limit 3%" in forced
    assert "Bot last seen: 3s ago" in forced and "NOT running" not in forced
    chosen = format_status({**base, "off_reason": {"reason": "going to bed", "forced": False, "by": "owner",
                                                   "source": "telegram", "at": "2026-11-11T21:00:00+00:00"},
                            "managing_in_off": {"positions": 1, "next_time_exit": "2026-11-11T22:30:00+00:00"}}, 3,
                           now=1_002.0)
    assert "switched off by Administrator via telegram (going to bed)" in chosen
    assert "Still managing 1 open bot trade(s)" in chosen and "next time exit 22:30 UTC" in chosen
    restarted = format_status({**base, "off_reason": {
        "source": "boot", "forced": True, "at": "2026-11-11T06:00:00+00:00",
        "before_restart": {"to": "auto", "reason": "trusting it"}}}, 3, now=1_002.0)
    assert "the bot restarted (it always starts in Off). Before that: AUTO, trusting it" in restarted
    assert "Off since" not in format_status({"mode": "auto", "connected": True, "off_reason": None}, 3)
    stopped = format_status({**base, "mode": "auto"}, 400.0, now=1_400.0)  # last heartbeat 400 s ago
    assert stopped.startswith("⚠️ The bot is NOT running. These numbers are 7 min old.")
    assert format_status({**base, "mode": "auto"}, None, now=1_030.0).startswith(
        "⚠️ The bot is NOT running. These numbers are 30 s old.")
    busy = format_status({"mode": "auto", "connected": True, "spread_paused": {"XAUUSD": "x"}, "close_retrying": [
        {"what": "time exit of EURUSD 1001", "attempts": 3, "last_error": "NO_MONEY: x"}]}, 2)
    assert "Still trying: time exit of EURUSD 1001 (3 failed attempt(s): NO_MONEY: x)" in busy
    assert "Entries paused for a wide spread: XAUUSD" in busy
