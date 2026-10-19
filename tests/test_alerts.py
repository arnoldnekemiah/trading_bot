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
    assert "APPROVE?" in text and "EURUSD" in text
    assert buttons == [("✅ Yes", "ap:abc123"), ("❌ No", "rj:abc123")]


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
