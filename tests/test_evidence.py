"""FR-47: honest evidence in the strategy lab (research/evidence.py, the graded verdict, the historical news
schedule, the profiles' stability filter and the dashboard's wording)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from bot.news import StaticCalendar
from bot.strategy_admin import lab_verdict
from dashboard.tables import LAB_ICON, VERDICT_TONE, lab_text
from research import evidence
from research.news_history import build_history, nfp_dates, write_history

T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _trades(rs, start=T0, step_hours=36, symbol="XAUUSD", side="buy", spread=200.0, risk_pts=5000.0,
            strategy="order_block") -> pd.DataFrame:
    n = len(rs)
    times = pd.to_datetime([start + timedelta(hours=step_hours * i) for i in range(n)], utc=True)
    return pd.DataFrame({"symbol": symbol, "side": side, "strategy": strategy, "open_time": times,
                         "close_time": times + pd.Timedelta(hours=4), "open_price": 2000.0,
                         "sl": 2000.0 - risk_pts * 0.01, "r_multiple": list(rs), "spread_at_entry": spread})


# --------------------------------------------------------------------------- significance


def test_t_stat_and_bootstrap_interval():
    assert evidence.t_stat([]) is None and evidence.t_stat([1.0]) is None and evidence.t_stat([1.0, 1.0]) is None
    assert evidence.t_stat([1.0, -1.0, 1.0, -1.0, 1.0, -1.0]) == pytest.approx(0.0, abs=0.01)
    strong = evidence.t_stat([0.6] * 50 + [-0.4] * 50)  # mean 0.1, sd 0.5, 100 trades: t = 2
    assert strong is not None and strong > 1.64
    assert evidence.t_stat([0.5] * 50 + [-0.4] * 50) == pytest.approx(1.11, abs=0.02)  # mean 0.05: noise
    ci = evidence.bootstrap_ci([2.0, -1.0] * 40, n_boot=500)
    assert ci["avg_r_p05"] < 0.5 < ci["avg_r_p95"] and ci["sum_r_p05"] < 40 < ci["sum_r_p95"]
    assert ci["pf_r_p05"] < 2.0 < ci["pf_r_p95"]
    assert evidence.bootstrap_ci([]) == {}


def test_best_of_n_p_grows_with_the_number_of_settings_tried():
    rng = np.random.default_rng(0)
    one = {"a": rng.normal(0.0, 1.0, 100)}
    many = {str(k): rng.normal(0.0, 1.0, 100) for k in range(60)}
    observed = 15.0  # +15R over 100 trades of unit dispersion: 1.5 standard errors
    p_one, p_many = evidence.best_of_n_p(one, observed, n_boot=400), evidence.best_of_n_p(many, observed, n_boot=400)
    assert p_one is not None and p_many is not None and p_one < 0.15 < p_many
    assert evidence.best_of_n_p({}, 1.0) is None and evidence.best_of_n_p({"a": np.array([1.0])}, 1.0) is None


# --------------------------------------------------------------------------- windows and the stability pick


def test_fold_windows_never_enter_the_holdout():
    windows = evidence.fold_windows(datetime(2023, 2, 1, tzinfo=UTC), datetime(2025, 10, 16, tzinfo=UTC))
    assert len(windows) == 6
    assert windows[0] == (pd.Timestamp("2024-02-01", tz="UTC"), pd.Timestamp("2024-05-01", tz="UTC"))
    assert windows[-1][1] <= pd.Timestamp("2025-10-16", tz="UTC")
    assert evidence.fold_windows(T0, T0 + timedelta(days=100)) == []


def test_neighbours_differ_in_exactly_one_parameter():
    keys = [json.dumps(p, sort_keys=True) for p in ({"a": 1, "b": 1}, {"a": 2, "b": 1}, {"a": 1, "b": 2},
                                                     {"a": 2, "b": 2}, {"a": 1, "b": 1, "c": 1})]
    nb = evidence.neighbours(keys[0], keys)
    assert sorted(nb) == sorted([keys[1], keys[2], keys[4]])  # a missing key counts as one difference


def test_stability_pick_prefers_consistency_over_the_in_sample_best():
    windows = [(pd.Timestamp(T0) + pd.DateOffset(months=3 * k), pd.Timestamp(T0) + pd.DateOffset(months=3 * k + 3))
               for k in range(4)]
    runs = {}
    # "lucky": one huge quarter, three losing ones; "steady": positive in every quarter; "steady2": a neighbour
    rs_lucky = [8.0] * 10 + [-0.3] * 10 + [-0.3] * 10 + [-0.3] * 10
    rs_steady = [0.3] * 10 + [0.2] * 10 + [0.25] * 10 + [0.3] * 10
    for params, rs in (({"rr": 3.0, "x": 1}, rs_lucky), ({"rr": 2.0, "x": 1}, rs_steady),
                       ({"rr": 2.0, "x": 2}, rs_steady[::-1])):
        runs[json.dumps(params, sort_keys=True)] = _trades(rs, step_hours=24 * 9)
    fstats = evidence.fold_stats(runs, windows)
    key, info = evidence.stability_pick(fstats, min_trades=20)
    assert json.loads(key) == {"rr": 2.0, "x": 1} and info["pick"] == "stability" and info["plateau"]
    assert info["folds_positive"] == 1.0 and info["oos_trades"] == 40 and info["neighbours"] >= 1
    assert sum(evidence.oos_r(runs, windows)[key]) == pytest.approx(10.5)
    # the lucky one alone: positive in a quarter of the windows only -> nothing qualifies
    key, info = evidence.stability_pick({k: v for k, v in fstats.items() if "3.0" in k}, min_trades=20)
    assert key is None and info["pick"] == "in-sample best"
    assert evidence.stability_pick({k: v for k, v in fstats.items()}, min_trades=1000)[0] is None
    # a setting that never traded in some windows (the lab's quiet engines): those windows are neither for nor
    # against it, and no statistic is read from them
    only = json.dumps({"a": 1})
    sparse = {only: [{"trades": 0}, {"trades": 15, "sum_r": 3.0, "avg_r": 0.2}, {"trades": 0},
                     {"trades": 12, "sum_r": 1.0, "avg_r": 0.08}]}
    key, info = evidence.stability_pick(sparse, min_trades=20)
    assert key == only and info["folds_positive"] == 1.0 and info["oos_trades"] == 27 and info["oos_sum_r"] == 4.0


# --------------------------------------------------------------------------- stress, regimes, news, live rules


def test_spread_stress_costs_the_extra_spread_against_the_stop():
    t = _trades([1.0, -1.0], spread=200.0, risk_pts=5000.0)  # gold: 200 points spread, 5000-point stop
    stressed = evidence.spread_stressed_r(t, point=0.01, multiplier=1.5)
    assert list(stressed.round(3)) == [0.98, -1.02]  # +100 points of spread = 0.02R each
    assert evidence.spread_stressed_r(t.iloc[0:0], 0.01).empty


def test_regime_tags_and_the_regime_table():
    idx = pd.date_range("2024-01-01", periods=600, freq="15min", tz="UTC")
    close = np.concatenate([np.linspace(100, 100.5, 300), np.linspace(100.5, 130, 300)])  # flat, then a strong trend
    bars = pd.DataFrame({"open": close, "high": close + 0.3, "low": close - 0.3, "close": close}, index=idx)
    tags = evidence.regime_tags(bars, vol_window=50)
    assert set(tags["trend"]) <= {"up", "down", "range"} and set(tags["vol"]) <= {"low", "mid", "high"}
    assert tags["trend"].iloc[-1] == "up" and tags["trend"].iloc[100] == "range"
    trades = _trades([1.0, -1.0, 2.0], start=idx[400].to_pydatetime(), step_hours=1)
    tagged = evidence.tag_regimes(trades, tags, pd.Timedelta(minutes=15))
    assert list(tagged["trend"]) == ["up", "up", "up"]
    table = evidence.regime_table(tagged)
    assert table["trend"]["up"]["trades"] == 3 and table["trend"]["up"]["sum_r"] == 2.0
    assert evidence.regime_table(trades.iloc[0:0]) == {} and "vol" in table


def test_news_filter_drops_entries_inside_the_blackout():
    events = build_history(date(2024, 1, 1), date(2024, 3, 31))
    nfp = [e for e in events if e.title.startswith("Non-Farm")]
    assert [e.time.date() for e in nfp] == [date(2024, 1, 5), date(2024, 2, 2), date(2024, 3, 1)]
    assert nfp[0].time == datetime(2024, 1, 5, 13, 30, tzinfo=UTC)  # 08:30 New York in winter
    fomc = [e for e in events if e.title.startswith("FOMC")]
    assert [e.time.date() for e in fomc] == [date(2024, 1, 31), date(2024, 3, 20)]
    cal = StaticCalendar(events)
    t = _trades([1.0, 1.0, 1.0], start=datetime(2024, 1, 5, 13, 15, tzinfo=UTC), step_hours=2)  # 13:15, 15:15, 17:15
    kept = evidence.apply_news_filter(t, cal, 30, 30, ["high"])
    assert len(kept) == 2 and kept["open_time"].iloc[0].hour == 15
    eur = _trades([1.0], start=datetime(2024, 1, 5, 13, 15, tzinfo=UTC), symbol="EURUSD")  # USD leg: blocked too
    assert evidence.apply_news_filter(eur, cal, 30, 30, ["high"]).empty
    assert len(evidence.apply_news_filter(t, None, 30, 30, ["high"])) == 3
    assert nfp_dates(date(2024, 1, 10), date(2024, 2, 28)) == [date(2024, 2, 2)]


def test_news_history_writes_the_calendar_csv_format(tmp_path):
    from bot.news import load_csv

    path = write_history(tmp_path / "history.csv", build_history(date(2025, 1, 1), date(2025, 12, 31)))
    back = load_csv(path)
    assert len(back) == 12 + 8 + 8 + 8 and all(e.impact == "high" for e in back)
    assert {e.currency for e in back} == {"USD", "EUR", "GBP"}


def test_live_rules_apply_the_daily_count_scope_and_the_open_caps():
    a = _trades([1.0, 1.0], start=T0 + timedelta(hours=8), step_hours=1, strategy="order_block")
    b = _trades([1.0], start=T0 + timedelta(hours=8, minutes=30), step_hours=1, strategy="session_breakout")
    merged = pd.concat([a, b], ignore_index=True)
    shared = evidence.live_rules(merged, max_total=4, per_symbol=1, scope="pair")
    assert len(shared) == 1  # one trade per pair per day, whoever fires first
    own = evidence.live_rules(merged, max_total=4, per_symbol=1, scope="strategy_pair")
    assert len(own) == 1  # the breakout's trade overlaps the open order-block trade (one open per pair)
    later = merged.copy()
    later.loc[2, "open_time"] = T0 + timedelta(hours=13)  # after the first trade closed
    assert len(evidence.live_rules(later, 4, 1, scope="strategy_pair")) == 2
    assert len(evidence.live_rules(later, 4, 1, scope="pair")) == 1
    assert evidence.live_rules(merged.iloc[0:0], 4, 1).empty


def test_live_slippage_from_the_execution_export(tmp_path):
    path = tmp_path / "live_execution.csv"
    rows = [{"symbol": "XAUUSD", "slippage_points": s, "exit_slippage_points": e, "close_reason": r}
            for s, e, r in [(30, 5, "tp"), (50, -3, "tp"), (20, 40, "sl")] * 7] + \
           [{"symbol": "EURUSD", "slippage_points": 2, "exit_slippage_points": 0, "close_reason": "tp"}] * 5
    pd.DataFrame(rows).to_csv(path, index=False)
    got = evidence.live_slippage(path, min_trades=20)
    assert got == {"XAUUSD": {"trades": 21, "entry": 30.0, "tp_exit": 1.0}}  # EURUSD: too few trades
    assert evidence.live_slippage(tmp_path / "missing.csv") == {}


# --------------------------------------------------------------------------- the graded verdict


def test_lab_verdict_grades_a_positive_result_by_its_evidence():
    assert lab_verdict(-1.0, 5.0) == "FAILED out of sample" and lab_verdict(3.0, -1.0) == "FAILED the holdout"
    assert lab_verdict(5.0, 4.0) == "holds up"  # no evidence columns (older summaries): as before
    assert lab_verdict(5.0, 4.0, oos_trades=12, t_stat=2.0) == "too few trades"
    assert lab_verdict(5.75, 10.4, oos_trades=109, t_stat=0.45) == "not better than chance"
    assert lab_verdict(5.0, 4.0, oos_trades=40, t_stat=1.2) == "weak evidence"
    assert lab_verdict(5.0, 4.0, oos_trades=40, t_stat=2.0, p_best_of_n=0.3) == "weak evidence"
    assert lab_verdict(5.0, 4.0, oos_trades=40, t_stat=2.0, p_best_of_n=0.05, stressed_sum_r=-0.5) == "weak evidence"
    assert lab_verdict(5.0, 4.0, oos_trades=40, t_stat=2.0, p_best_of_n=0.05, stressed_sum_r=3.0) == "holds up"
    for v in ("weak evidence", "not better than chance", "too few trades"):
        assert v in LAB_ICON and v in VERDICT_TONE
    text = lab_text({"verdict": "not better than chance", "oos_trades": 109, "oos_sum_r": 5.75, "oos_t_stat": 0.45})
    assert text == "⚠️ not better than chance · 109 trades +5.8R · t 0.5"
    assert lab_text({"verdict": "holds up", "oos_trades": 10, "oos_sum_r": 1}) == "✅ holds up · 10 trades +1.0R"


def test_summary_csv_evidence_columns_grade_the_dashboards_verdicts(tmp_path):
    from research.lab_verdicts import summary_results

    csv_path = tmp_path / "lab_summary.csv"
    csv_path.write_text(
        "strategy,symbol,oos_trades,oos_win_rate,oos_pf_r,oos_avg_r,oos_sum_r,holdout_trades,holdout_win_rate,"
        "holdout_pf_r,holdout_avg_r,holdout_sum_r,params,oos_t_stat,pick,pick_p_best_of_n,oos_stressed_sum_r\n"
        'session_breakout,XAUUSD,109,0.45,1.095,0.053,5.75,12,0.75,4.47,0.87,10.44,"{}",0.45,stability,0.4,3.1\n'
        'volume_profile,USDJPY,32,0.5,1.3,0.16,5.14,14,0.57,1.77,0.3,4.13,"{}",,,,\n')
    doc = summary_results(csv_path, {"data_end": "2026-10-16T20:58:00+00:00",
                                     "holdout_start": "2025-10-16T20:58:00+00:00"})
    by = {r["symbol"]: r for r in doc["results"]}
    assert by["XAUUSD"]["verdict"] == "not better than chance" and by["XAUUSD"]["oos_t_stat"] == 0.45
    assert by["XAUUSD"]["pick"] == "stability" and by["XAUUSD"]["pick_p_best_of_n"] == 0.4
    assert by["USDJPY"]["verdict"] == "holds up" and "oos_t_stat" not in by["USDJPY"]  # no evidence: the old rule


def test_active_profile_requires_consistency_across_the_test_windows():
    from research.profiles import active_profile

    start, hold, end = (datetime(2024, 1, 1, tzinfo=UTC), datetime(2025, 1, 1, tzinfo=UTC),
                        datetime(2026, 1, 1, tzinfo=UTC))
    windows = evidence.fold_windows(start - timedelta(days=365), hold)  # four quarters of 2024

    def trades(params, rs):
        n = len(rs)
        times = [start + (end - start) * i / n for i in range(n)]
        return pd.DataFrame({"strategy": "order_block", "symbol": "XAUUSD", "params": json.dumps(params),
                             "open_time": pd.to_datetime(times, utc=True), "r_multiple": rs})

    # lucky: one great quarter early in 2024, then losing quarters, a flat holdout; busiest and positive overall
    lucky = trades({"a": 1}, [6.0] * 10 + [-0.2] * 40 + [0.1] * 50)
    steady = trades({"a": 2}, [0.1] * 80)
    t = pd.concat([lucky, steady])
    assert active_profile(t, start, hold, end)["order_block"]["XAUUSD"]["params"] == {"a": 1}  # the old rule
    prof = active_profile(t, start, hold, end, windows=windows)
    assert prof["order_block"]["XAUUSD"]["params"] == {"a": 2}
    assert "positive in 100% of the walk-forward test windows" in prof["order_block"]["XAUUSD"]["evidence"]
