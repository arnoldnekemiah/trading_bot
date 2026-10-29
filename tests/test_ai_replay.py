"""AI replay (FR-38): moments, the hidden dates, the live exits, the mirror baseline and the spending cap; a fake
model stands in for OpenRouter."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from research.ai_replay import SHIFT, eligible, mirror, moments, replay, simulate, summary, view


def m1_frame(start: datetime, closes: list[float], spread: float = 0.0) -> pd.DataFrame:
    rows, prev = [], closes[0]
    for c in closes:
        rows.append({"open": prev, "high": max(prev, c) + 0.00005, "low": min(prev, c) - 0.00005, "close": c,
                     "tick_volume": 10, "spread": spread})
        prev = c
    return pd.DataFrame(rows, index=pd.date_range(start, periods=len(closes), freq="1min", tz=UTC))


def test_moments_follow_the_scanner_hours_and_are_repeatable():
    mon = datetime(2026, 3, 2, 10, 2, tzinfo=UTC)
    assert eligible(mon, False) and not eligible(mon.replace(hour=3), False)
    assert not eligible(datetime(2026, 3, 7, 10, 2, tzinfo=UTC), False)  # Saturday: forex closed
    assert eligible(datetime(2026, 3, 7, 10, 2, tzinfo=UTC), True)  # crypto trades
    assert not eligible(datetime(2026, 3, 6, 12, 2, tzinfo=UTC), False)  # NFP Friday window
    start, end = datetime(2026, 1, 5, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)
    a = moments(start, end, ["EURUSD", "BTCUSD"], 20, {"BTCUSD"})
    assert a == moments(start, end, ["EURUSD", "BTCUSD"], 20, {"BTCUSD"}) and len(a) == 20
    assert sum(1 for s, _ in a if s == "EURUSD") == 10 and all(t.minute == 2 for _, t in a)


def test_the_model_never_sees_the_real_dates(client):
    spec = client.spec("EURUSD")
    now = datetime(2026, 3, 4, 10, 2, tzinfo=UTC)
    m1 = m1_frame(now - timedelta(days=12), list(1.10 + 0.002 * np.sin(np.arange(12 * 1440) / 300)), spread=10)
    frames = {"m1": m1, "M15": m1.resample("15min").agg({"open": "first", "high": "max", "low": "min",
                                                          "close": "last", "tick_volume": "sum"}).dropna(),
              "H1": m1.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                           "tick_volume": "sum"}).dropna(),
              "H4": m1.resample("4h").agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                           "tick_volume": "sum"}).dropna()}
    a = view("EURUSD", frames, m1, spec, now, 15.0, False)
    assert a["time"].startswith(str((now + SHIFT).year)) and datetime.fromisoformat(a["time"]).weekday() == 2
    assert all(t.startswith(str((now + SHIFT).year)) for t in a["chart"]["t"])
    assert "2026-" not in json.dumps({k: v for k, v in a.items() if k != "symbol"})  # no real date anywhere
    assert a["ask"] > a["bid"]  # 10 points of spread


def test_trades_use_the_live_exits_and_the_mirror_keeps_the_distances(client):
    spec = client.spec("EURUSD")
    now = datetime(2026, 3, 4, 10, 2, tzinfo=UTC)
    up = m1_frame(now, [1.1000, 1.1010, 1.1025, 1.1031])
    assert simulate(up, spec, "buy", 1.1000, 1.0990, 1.1030, now, "21:00", 0) == (3.0, "tp")
    down = m1_frame(now, [1.1000, 1.0995, 1.0985])
    r, why = simulate(down, spec, "buy", 1.1000, 1.0990, 1.1030, now, "21:00", 2)
    assert why == "sl" and r == pytest.approx(-1.02, abs=0.001)  # 2 points of slippage on a 10-pip stop
    flat = m1_frame(now, [1.1000] * 600)
    assert simulate(flat, spec, "buy", 1.1000, 1.0990, 1.1030, now, "21:00", 0)[1] == "time"  # 8 h exit
    assert mirror("buy", 1.1000, 1.1002, 1.1002, 1.0992, 1.1022) == ("sell", 1.1000, pytest.approx(1.1010),
                                                                     pytest.approx(1.0980))


def test_summary_compares_with_the_mirror():
    df = pd.DataFrame({"traded": [True, True, False], "r": [2.0, -1.0, None], "mirror_r": [-1.0, -1.0, None]})
    s = summary(df)
    assert s["ideas"] == 2 and s["no_trade"] == 1 and s["sum_r"] == 1.0 and s["edge_vs_mirror_r"] == 1.5


class CostlyLLM:
    """Answers 'no trade' and costs $1 per answer."""

    def __init__(self):
        self.usage, self.calls = [], 0

    async def complete(self, messages, tools):
        self.calls += 1
        self.usage.append({"cost": 1.0})
        return {"content": '{"trade": false, "reasoning": "mid-range"}'}, "m"


def test_the_spending_cap_stops_the_replay(client, tmp_path):
    spec = client.spec("EURUSD")
    start = datetime(2026, 3, 1, tzinfo=UTC)
    m1 = m1_frame(start, list(1.10 + 0.002 * np.sin(np.arange(6 * 1440) / 300)), spread=10)
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "tick_volume": "sum"}
    data = {"EURUSD": {"m1": m1, **{tf: m1.resample(f, label="left").agg(agg).dropna()
                                    for tf, f in (("M15", "15min"), ("H1", "1h"), ("H4", "4h"))}}}
    todo = [("EURUSD", datetime(2026, 3, 5, h, 2, tzinfo=UTC)) for h in range(8, 16)]
    llm = CostlyLLM()
    out = tmp_path / "replay.csv"
    asyncio.run(replay(llm, todo, data, {"EURUSD": spec}, {"EURUSD": 100.0}, "21:00", 3.0, 3.0, 15.0, out, 1))
    assert llm.calls == 3  # $3 cap, $1 an answer
    rows = pd.read_csv(out)
    assert len(rows) == 3 and rows["note"].str.startswith("no trade").all()
