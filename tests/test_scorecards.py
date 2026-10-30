"""Is each strategy working? Drift per strategy/pair against its backtest (FR-23) and the AI scorecard (FR-36)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd

from bot.analytics.scorecards import (
    ai_scorecard,
    baselines,
    drift_rows,
    format_ai_scorecard,
    format_drift,
    grade_of,
)

TOL = {"win_rate": 0.10, "avg_r": 0.25, "profit_factor": 0.4}
NOW = datetime(2026, 10, 30, 12, tzinfo=UTC)


def trades(strategy, symbol, rs, kind="live", signal_ids=None):
    rows = []
    for i, r in enumerate(rs):
        rows.append({"kind": kind, "strategy": strategy, "symbol": symbol, "signal_id": (signal_ids or {}).get(i),
                     "open_time": NOW - timedelta(days=10, hours=i), "close_time": NOW - timedelta(days=9, hours=i),
                     "profit": 10.0 * r, "commission": 0.0, "swap": 0.0, "r_multiple": r})
    return pd.DataFrame(rows)


def run(id_, strategy, by_symbol):
    return SimpleNamespace(id=id_, strategy=strategy, metrics={"by_symbol": by_symbol})


def test_newest_single_engine_run_is_the_baseline_per_pair():
    runs = [run(3, "order_block+session_breakout", {"XAUUSD": {}}), run(2, "order_block", {"XAUUSD": {"a": 1}}),
            run(1, "order_block", {"XAUUSD": {}, "GBPUSD": {}})]
    b = baselines(runs)
    assert b[("order_block", "XAUUSD")].id == 2 and b[("order_block", "GBPUSD")].id == 1
    assert ("order_block+session_breakout", "XAUUSD") not in b


def test_drift_is_flagged_only_with_enough_trades_and_a_switch_off_button():
    bt = {"trades": 100, "win_rate": 0.55, "avg_r": 0.30, "profit_factor": 1.6}
    losing = trades("order_block", "GBPUSD", [-1.0] * 15 + [1.0] * 7)  # 22 trades, win rate 32%
    few = trades("session_breakout", "XAUUSD", [-1.0] * 5)
    t = pd.concat([losing, few], ignore_index=True)
    rows = drift_rows(t, [run(7, "order_block", {"GBPUSD": bt}), run(6, "session_breakout", {"XAUUSD": bt})], TOL)
    gbp = next(r for r in rows if r["symbol"] == "GBPUSD")
    assert gbp["run_id"] == 7 and gbp["enough"] and {c["metric"] for c in gbp["drift"]} >= {"win_rate", "avg_r"}
    xau = next(r for r in rows if r["symbol"] == "XAUUSD")
    assert not xau["enough"] and xau["drift"] == []  # 5 trades: too few to judge
    text, buttons = format_drift(rows)
    assert "order block GBPUSD (live, 22 trades)" in text and "1 other pair(s) have fewer than 20" in text
    assert buttons == [("⏸ Switch off order block GBPUSD", "so:order_block:GBPUSD")]
    assert format_drift([xau]) is None
    assert drift_rows(None, [], TOL) == []


def test_ai_scorecard_by_symbol_and_grade():
    ids = {0: "s0", 1: "s1", 2: "s2"}
    t = pd.concat([trades("ai_chart", "XAUUSD", [1.5, -1.0, 2.0], signal_ids=ids),
                   trades("ai_chart", "EURUSD", [-1.0], kind="paper", signal_ids={0: "p0"}),
                   trades("order_block", "XAUUSD", [1.0])], ignore_index=True)
    reasons = {"s0": "AI chart idea (untested), traded: [moderate] H1 up", "s1": "x [moderate] y",
               "s2": "AI chart idea: [strong] breakout",
               "p0": "AI chart idea (untested), paper (lower-ranked): [weak] z"}
    rows = ai_scorecard(t, reasons)
    assert [(r["kind"], r["symbol"], r["grade"], r["trades"]) for r in rows] == [
        ("live", "XAUUSD", "moderate", 2), ("live", "XAUUSD", "strong", 1), ("paper", "EURUSD", "weak", 1)]
    mod = rows[0]
    assert mod["win_rate"] == 0.5 and mod["avg_r"] == 0.25 and mod["total_r"] == 0.5
    text = format_ai_scorecard(rows)
    assert "live XAUUSD moderate: 2 trades, win 50%, avg +0.25R, total +0.50R" in text
    assert "no closed AI trade" in format_ai_scorecard([])
    assert grade_of(None) == "?" and grade_of("[weak] x") == "weak"
