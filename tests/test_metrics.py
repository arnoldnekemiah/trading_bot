import pandas as pd
import pytest

from bot.analytics.metrics import compare, max_drawdown, summarize


def trades():
    return pd.DataFrame({
        "symbol": ["EURUSD", "EURUSD", "GBPUSD", "GBPUSD"],
        "open_time": pd.to_datetime(["2026-10-12 22:05", "2026-10-13 22:10", "2026-10-14 08:00", "2026-10-15 22:00"],
                                    utc=True),
        "close_time": pd.to_datetime(["2026-10-12 22:40", "2026-10-13 22:50", "2026-10-14 09:00", "2026-10-15 22:30"],
                                     utc=True),
        "profit": [100.0, -50.0, 80.0, -40.0],
        "commission": [-5.0, -5.0, -5.0, -5.0],
        "swap": [0.0, 0.0, 0.0, 0.0],
        "r_multiple": [1.0, -0.5, 0.8, -0.4],
    })


def test_summary():
    m = summarize(trades(), starting_equity=10_000)
    assert m["trades"] == 4 and m["wins"] == 2
    assert m["net_profit"] == pytest.approx(70.0)
    assert m["profit_factor"] == pytest.approx(170 / 100)
    assert m["win_rate"] == 0.5
    assert m["avg_r"] == pytest.approx(0.225)
    assert m["max_drawdown"] == pytest.approx(55.0)
    assert set(m["by_symbol"]) == {"EURUSD", "GBPUSD"}
    assert m["by_session"]["London"]["trades"] == 1
    assert m["by_weekday"]["Mon"]["trades"] == 1


def test_no_losses_profit_factor_none():
    m = summarize(trades().iloc[[0]], starting_equity=1000)
    assert m["profit_factor"] is None


def test_empty():
    assert summarize(pd.DataFrame()) == {"trades": 0}


def test_max_drawdown_pct():
    abs_, pct = max_drawdown(pd.Series([100.0, 120.0, 90.0, 130.0]))
    assert abs_ == 30.0 and pct == pytest.approx(25.0)


def test_compare_flags_drift_only_with_enough_trades():
    rows = compare({"trades": 30, "win_rate": 0.40}, {"win_rate": 0.55}, {"win_rate": 0.10})
    assert rows[0]["drift"] is True
    rows = compare({"trades": 5, "win_rate": 0.40}, {"win_rate": 0.55}, {"win_rate": 0.10})
    assert rows[0]["drift"] is False and rows[0]["note"]


def test_mixed_iso_timestamps_from_the_api():
    t = trades()
    t["open_time"] = ["2026-10-12T22:05:00+00:00", "2026-10-13T22:10:00.123456+00:00", "2026-10-14T08:00:00+00:00",
                      "2026-10-15T22:00:00.5+00:00"]
    t["close_time"] = t["open_time"]
    assert summarize(t, starting_equity=10_000)["trades"] == 4
