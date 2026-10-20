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
