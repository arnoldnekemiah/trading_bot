"""The refine lab's adoption rule and portfolio rules (FR-38), on synthetic trade lists."""

import pandas as pd

from research.refine import decide, excursions, pick, portfolio, stats


def trades(rs: list[float], years: list[int] | None = None, symbol="EURUSD", side="buy", start="2023-03-01",
           hours=1, mfe: list[float] | None = None) -> pd.DataFrame:
    n = len(rs)
    if years:
        opens = [pd.Timestamp(f"{y}-03-01 10:00", tz="UTC") + pd.Timedelta(days=i) for i, y in enumerate(years)]
    else:
        opens = list(pd.date_range(start, periods=n, freq="D", tz="UTC") + pd.Timedelta(hours=10))
    return pd.DataFrame({"symbol": symbol, "side": side, "open_time": opens,
                         "close_time": [t + pd.Timedelta(hours=hours) for t in opens], "r_multiple": rs,
                         "mfe_r": mfe or [abs(r) for r in rs]})


YEARS = [2023, 2023, 2024, 2024, 2025, 2025, 2026, 2026]


def test_decide_adopts_only_a_broad_consistent_improvement():
    base = {"a": trades([1, -1, 1, -1, 1, -1, 1, -1], YEARS), "b": trades([-1, 1, -1, 1, -1, 1, -1, 1], YEARS)}
    better = {"a": trades([1, -0.2, 1, -0.2, 1, -0.2, 1, -0.2], YEARS),
              "b": trades([-0.2, 1, -0.2, 1, -0.2, 1, -0.2, 1], YEARS)}
    d = decide(base, better, ["a", "b"])
    assert d["passed"] and d["delta_r"] > 0 and d["share"] == 1.0 and all(v > 0 for v in d["years"].values())
    one_year = {"a": trades([5, -1, 1, -1, 1, -1, 1, -1], YEARS), "b": base["b"]}  # all the gain in 2023
    d = decide(base, one_year, ["a", "b"])
    assert not d["passed"] and any("not better in" in r for r in d["reasons"])
    assert any("of settings improve" in r for r in d["reasons"])  # only 1 of 2 settings improved (50% < 60%)


def test_pick_falls_back_per_strategy_and_keeps_the_baseline_when_nothing_passes():
    good = trades([1, -0.2] * 4, YEARS)
    flat = trades([1, -1] * 4, YEARS)
    results = {}
    for k in (("ob", "X", "p"), ("sb", "Y", "q")):
        results[(k, "none", "none")] = flat
        results[(k, "BE", "none")] = good if k[0] == "ob" else trades([1, -1.5] * 4, YEARS)
    groups = {"all": list({k[0] for k in results}), "ob": [("ob", "X", "p")], "sb": [("sb", "Y", "q")]}
    chosen, rows = pick(results, groups, {"all": "none"}, "management", ["none", "BE"], "none")
    assert chosen == {"ob": "BE", "sb": "none"}  # fails together (50% improve), passes for order blocks alone
    assert {r["group"] for r in rows} == {"all", "ob", "sb"}


def test_portfolio_applies_live_rules_and_the_exposure_cap():
    t = pd.concat([trades([1.0], symbol="EURUSD", side="sell", start="2026-03-02", hours=5),
                   trades([1.0], symbol="GBPUSD", side="sell", start="2026-03-02", hours=5),  # long USD again
                   trades([1.0], symbol="EURUSD", side="buy", start="2026-03-02", hours=1)], ignore_index=True)
    t.loc[1, "open_time"] += pd.Timedelta(minutes=30)
    t.loc[2, "open_time"] += pd.Timedelta(hours=6)  # same pair, same day: one trade per instrument per day
    assert stats(portfolio(t, None))["trades"] == 2
    assert stats(portfolio(t, 1))["trades"] == 1  # GBPUSD sell would double the long-USD bet
    many = pd.concat([trades([1.0], symbol=s, start="2026-03-02", hours=5) for s in
                      ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD")], ignore_index=True)
    assert stats(portfolio(many, None, max_total=4))["trades"] == 4


def test_excursions_show_losers_that_were_in_profit_first():
    t = trades([-1, -1, 2, -1], mfe=[1.2, 0.3, 2.5, 0.6])
    e = excursions(t)
    assert e["losers"] == 3 and e["losers_reached_1R"] == 0.33 and e["losers_reached_0.5R"] == 0.67
    assert e["winners_median_mfe_r"] == 2.5
