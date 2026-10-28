from bot.alerts import format_daily_summary, format_event, format_status, parse_command
from bot.bus import CommandType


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
