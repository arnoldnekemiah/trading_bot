"""News calendar refresh behaviour (FR-9)."""

import io
import json
import types

from bot import news as news_mod
from bot.news import LiveCalendar


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_feed_failure_is_retried_after_retry_window(tmp_path, monkeypatch):
    calls = {"n": 0}
    feed = [{"date": "2026-10-21T08:30:00-04:00", "country": "USD", "impact": "High", "title": "CPI"}]

    def urlopen(req, timeout):
        calls["n"] += 1
        assert isinstance(req, news_mod.urllib.request.Request) and "Mozilla" in req.get_header("User-agent")
        if calls["n"] == 1:
            raise OSError("feed down")
        return _Resp(json.dumps(feed).encode())

    monkeypatch.setattr(news_mod.urllib.request, "urlopen", urlopen)
    now = {"t": 1_000_000.0}
    monkeypatch.setattr(news_mod, "time", types.SimpleNamespace(time=lambda: now["t"]))
    assert LiveCalendar(tmp_path / "news.csv").retry_s == 900  # gentle with a rate-limited source
    cal = LiveCalendar(tmp_path / "news.csv", use_feed=True, refresh_s=6 * 3600, retry_s=300)
    cal.refresh()
    assert calls["n"] == 1 and cal.events == []
    now["t"] += 100
    cal.refresh()
    assert calls["n"] == 1  # inside the retry window: no hammering
    now["t"] += 300
    cal.refresh()
    assert calls["n"] == 2 and len(cal.events) == 1  # retried after retry_s, not after 6 hours
    now["t"] += 1000
    cal.refresh()
    assert calls["n"] == 2  # after a success the next fetch waits for refresh_s
    now["t"] += 6 * 3600
    cal.refresh()
    assert calls["n"] == 3


def test_restart_while_the_feed_fails_uses_the_archived_week_and_reports_stale(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from bot.news import NewsEvent, archive_events, format_calendar

    archive = tmp_path / "forexfactory.csv"
    soon = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(hours=2)
    archive_events(archive, [NewsEvent(soon, "USD", "high", "Non-Farm Payrolls"),
                             NewsEvent(soon - timedelta(days=40), "USD", "high", "an old event")])

    def urlopen(req, timeout):
        raise OSError("HTTP Error 403: Forbidden")

    monkeypatch.setattr(news_mod.urllib.request, "urlopen", urlopen)
    now = {"t": 1_000_000.0}
    monkeypatch.setattr(news_mod, "time", types.SimpleNamespace(time=lambda: now["t"]))
    cal = LiveCalendar(tmp_path / "news.csv", use_feed=True, archive_path=archive)
    cal.refresh()
    assert [e.title for e in cal.events] == ["Non-Farm Payrolls"]  # this week's archive, not the old one
    assert cal.blackout("EURUSD", soon, 30, 30, ["high"])  # the guard still works without the feed
    st = cal.status(now["t"])
    assert st["source"] == "archived" and not st["stale"] and st["last_ok"] is None
    st = cal.status(now["t"] + 13 * 3600)
    assert st["stale"]
    text = format_calendar([], datetime.now(UTC), "Africa/Kampala", status=st)
    assert text.startswith("⚠️ The calendar feed has not answered since the bot started")
    assert not LiveCalendar(tmp_path / "news.csv", use_feed=False).status(now["t"] + 99 * 3600)["stale"]


def test_the_engine_warns_once_when_the_feed_goes_stale(tmp_path):
    import fakeredis

    from bot.bus import Bus
    from bot.engine import Engine

    class Cal:
        stale = False

        def refresh(self):
            pass

        def status(self):
            return {"feed": True, "source": "archived", "events": 3, "last_ok": None, "stale": self.stale}

    class Repo:
        errors = []

        def add_error(self, component, message, details=None):
            self.errors.append(component)

    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    eng = Engine.__new__(Engine)
    eng._news_source, eng._news_stale, eng.bus, eng.repo = Cal(), False, bus, Repo()
    seen = bus.read_events("t")
    eng.refresh_news()
    assert bus.read_events("t") == seen == []
    eng._news_source.stale = True
    eng.refresh_news()
    eng.refresh_news()
    def alerts():
        return [e["data"]["title"] for _, e in bus.read_events("t") if e["type"] == "alert"]

    assert alerts() == ["News calendar feed is stale"] and eng.repo.errors == ["news"]
    eng._news_source.stale = False
    eng.refresh_news()
    assert alerts()[-1] == "News calendar feed is back"
