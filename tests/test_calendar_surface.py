"""The economic calendar in front of the owner (FR-34): the bot's state, /news, pre-news warnings, the API, the
dashboard panel; the morning briefing (FR-35) and the MT5-disconnected alert."""

from datetime import UTC, datetime, timedelta

import fakeredis

from bot.alerts import Mt5Watch, briefing_text, calendar_text, news_hours
from bot.bus import Bus
from bot.engine import Engine
from bot.mt5_client import MT5Client
from bot.news import NewsEvent, StaticCalendar, event_dict, format_calendar, guard_text, pre_news_warnings
from db.repo import Repo
from tests.test_engine import OneShot

NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)  # Wednesday 12:00 Kampala
GUARD = {"enabled": True, "feed": True, "minutes_before": 30, "minutes_after": 30, "impact": ["high"]}


def ev(minutes: float, currency="USD", impact="high", title="CPI m/m") -> NewsEvent:
    return NewsEvent(NOW + timedelta(minutes=minutes), currency, impact, title)


def test_upcoming_filters_window_currency_and_impact():
    cal = StaticCalendar([ev(-60), ev(-10, title="just out"), ev(60), ev(120, "JPY"), ev(180, impact="low"),
                          ev(60 * 50, title="too far")])
    got = cal.upcoming(NOW, 48, {"USD", "EUR"})
    assert [e.title for e in got] == ["just out", "CPI m/m"]
    assert len(cal.upcoming(NOW, 48)) == 3  # all currencies: + JPY


def test_engine_publishes_the_calendar_even_with_the_guard_off(settings, broker, risk_cfg_complete):
    now = datetime.now(UTC)
    cal = StaticCalendar([NewsEvent(now + timedelta(hours=2), "USD", "high", "NFP"),
                          NewsEvent(now + timedelta(hours=3), "AUD", "high", "RBA"),
                          NewsEvent(now + timedelta(hours=4), "BTC", "medium", "ETF flows")])
    repo = Repo("sqlite://")
    repo.create_all()
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    eng = Engine(settings.model_copy(update={"watchlist": "XAUUSD,BTCUSD"}), MT5Client(broker, sleep=lambda s: None),
                 repo, bus, news=cal, strategies={"quiet_range": OneShot()}, order_sleep=lambda s: None)
    eng.boot(connect_attempts=1)
    risk = risk_cfg_complete.model_dump()
    risk["news"]["enabled"] = False
    repo.save_config("risk", risk, "owner")
    eng.load_configs()
    assert eng.news is None  # the guard is off ...
    eng.publish_state(force=True)
    state = bus.read_state()
    assert [e["title"] for e in state["calendar"]] == ["NFP", "ETF flows"]  # ... the calendar is still shown
    assert state["news_guard"]["enabled"] is False and state["watchlist"] == ["XAUUSD", "BTCUSD"]
    assert "EURUSD" in state["enabled_symbols"]


def test_format_calendar_groups_days_and_names_the_affected_pairs():
    events = [event_dict(e) for e in (ev(-5, title="GDP"), ev(330, "EUR", "medium", "ECB speech"),
                                      ev(60 * 20, title="NFP"), ev(60 * 30, "JPY", "low", "minor"))]
    text = format_calendar(events, NOW, "Africa/Kampala", 48, GUARD, ["XAUUSD", "EURUSD", "USDJPY"])
    assert "Today (Wed 28 Oct):" in text and "Tomorrow (Thu 29 Oct):" in text
    assert "🔴 11:55 (08:55 UTC) USD GDP (just released) → XAUUSD, EURUSD, USDJPY" in text
    assert "🟠 17:30 (14:30 UTC) EUR ECB speech → EURUSD" in text and "minor" not in text
    assert "pause 30 min before to 30 min after 🔴" in text
    empty = format_calendar([], NOW, "Africa/Kampala", 24, {**GUARD, "enabled": False})
    assert "No high or medium-impact events" in empty and "news guard is OFF" in empty
    assert calendar_text(None, NOW, "Africa/Kampala").startswith("No state")
    assert news_hours("/news 12") == 12 and news_hours("/news x") == 48 and news_hours("/news") == 48


def test_pre_news_warning_only_for_high_impact_on_enabled_pairs_inside_the_lead():
    state = {"enabled_symbols": ["XAUUSD", "EURUSD"], "news_guard": GUARD,
             "calendar": [event_dict(e) for e in (ev(20), ev(20, "EUR", "medium"), ev(25, "JPY"), ev(45, "EUR"),
                                                  ev(-5))]}
    (warn,) = pre_news_warnings(state, NOW, "Africa/Kampala")
    key, text = warn
    assert key == f"news:{(NOW + timedelta(minutes=20)).isoformat()}:USD:CPI m/m"
    assert "in 20 min: USD CPI m/m at 12:20 Kampala (09:20 UTC)" in text and "Affects XAUUSD, EURUSD" in text
    assert "No new entries on them 11:50-12:50" in text
    later = pre_news_warnings(state, NOW + timedelta(minutes=5), "Africa/Kampala")
    assert [k for k, _ in later] == [key]  # same key: the Telegram dedupe sends it once
    off = pre_news_warnings({**state, "news_guard": {**GUARD, "enabled": False}}, NOW, "Africa/Kampala")
    assert "guard is OFF" in off[0][1]
    assert pre_news_warnings(None, NOW, "Africa/Kampala") == []


def test_mt5_watch_alerts_once_after_two_minutes_and_when_back():
    w = Mt5Watch(after_s=120)
    down, up = {"connected": False}, {"connected": True}
    assert w.check(down, True, 0) is None and w.check(down, True, 100) is None
    msg = w.check(down, True, 130)
    assert msg and "Is the MT5 app open" in msg
    assert w.check(down, True, 500) is None
    assert "connected again" in w.check(up, True, 510)
    assert w.check(up, True, 520) is None
    assert w.check(down, False, 600) is None and w.check(down, False, 900) is None  # bot dead: heartbeat alert


def _analysis(symbol, bias="up", signal=None, market_open=True):
    strategies = [{"strategy": "session_breakout", "enabled": True, "decision": "no breakout",
                   "plan": ["Asian range 1-2", "Buy on a close above 2.1; sell on a close below 0.9"]}]
    if signal:
        strategies.append({"strategy": "order_block", "enabled": False, "decision": "touched", "signal": signal})
    return {"symbol": symbol, "bid": 2650.5, "bias": bias, "market_open": market_open,
            "trend": {"H4": {"bias": "up"}, "H1": {"bias": bias}, "M15": {"bias": "sideways"}},
            "nearby": {"above": [{"name": "prev day high", "price": 2660.0, "distance_atr": 0.8}],
                       "below": [{"name": "Asian low", "price": 2641.0, "distance_atr": 0.7}]},
            "strategies": strategies}


def test_briefing_has_sessions_news_bias_levels_and_setups():
    state = {"mode": "auto", "connected": True, "account": {"equity": 10_000.0, "currency": "USD"},
             "enabled_symbols": ["XAUUSD"], "watchlist": ["XAUUSD", "BTCUSD"],
             "calendar": [event_dict(e) for e in (ev(330), ev(400, "EUR", "medium"), ev(60 * 30, title="NFP"))]}
    sig = {"side": "buy", "entry": 2650.6, "sl": 2640.0, "tp": 2671.0}
    text = briefing_text(state, [_analysis("XAUUSD", signal=sig), {"symbol": "BTCUSD", "error": "timeout"}], NOW,
                         "Africa/Kampala")
    assert text.startswith("☀️ Morning briefing Wed 28 Oct, 12:00 Kampala")
    assert "Mode AUTO | MT5 connected | equity 10000.00 USD" in text
    assert "London 11:00-20:00" in text and "New York 15:00-00:00" in text
    assert "🔴 17:30 (14:30 UTC) USD CPI m/m → BTCUSD, XAUUSD" in text and "NFP" not in text  # today, high only
    assert "XAUUSD 2650.5: bias UP (H4 up, H1 up, M15 sideways)" in text
    assert "above: prev day high 2660 (0.8 ATR) | below: Asian low 2641 (0.7 ATR)" in text
    assert "• session_breakout: Buy on a close above 2.1" in text
    assert "✅ order_block setup NOW: BUY @ 2650.6 SL 2640 TP 2671 (not enabled on this pair)" in text
    assert "BTCUSD: timeout" in text


def test_weekend_briefing_says_forex_is_closed_and_skips_closed_markets():
    saturday = datetime(2026, 10, 31, 6, 0, tzinfo=UTC)
    text = briefing_text({}, [_analysis("XAUUSD", market_open=False), _analysis("BTCUSD")], saturday,
                         "Africa/Kampala")
    assert "Forex is closed for the weekend" in text and "Sessions" not in text
    assert "BTCUSD 2650.5" in text and "XAUUSD 2650.5" not in text


def test_api_calendar_reads_the_state(settings):
    from fastapi.testclient import TestClient

    from api.auth import hash_password
    from api.main import create_app

    s = settings.model_copy(update={"owner_password_hash": hash_password("pw"), "owner_username": "owner"})
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    repo = Repo("sqlite://")
    repo.create_all()
    soon, late = datetime.now(UTC) + timedelta(hours=2), datetime.now(UTC) + timedelta(hours=30)
    bus.write_state({"calendar": [event_dict(NewsEvent(soon, "USD", "high", "CPI")),
                                  event_dict(NewsEvent(late, "EUR", "high", "ECB"))],
                     "news_guard": GUARD, "enabled_symbols": ["EURUSD"], "watchlist": ["XAUUSD"]})
    client = TestClient(create_app(s, repo, bus))
    token = client.post("/auth/login", json={"username": "owner", "password": "pw"}).json()["access_token"]
    r = client.get("/calendar", params={"hours": 24}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    body = r.json()
    assert [e["title"] for e in body["events"]] == ["CPI"] and body["symbols"] == ["EURUSD", "XAUUSD"]
    assert body["news_guard"]["minutes_before"] == 30


def test_guard_text_lists_the_impacts():
    assert "🔴 🟠" in guard_text({**GUARD, "impact": ["high", "medium"]})
