"""Strategy lab helpers (research/run_research.py, research/grids.py)."""

import json
import shutil
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
import yaml

from bot.config import RiskConfig, load_risk_config, load_strategy_config
from research.backtest.engine import TRADE_COLUMNS, research_risk_config
from research.grids import GRIDS, TIMEFRAMES, combos
from research.run_research import (
    bump_holdout_looks,
    final_config,
    lab_result_name,
    load_meta,
    load_results,
    nested,
    nfp_days,
    pf_r,
    portfolio_risk,
    r_stats,
    render_markdown,
    save_results,
    sl,
    spread_cap,
    spread_note,
    tag_name,
    trading_window,
    write_configs,
    write_lab_result,
)
from tests.conftest import FIXTURE_CONFIG

D0, D1, DH = datetime(2023, 1, 2, tzinfo=UTC), datetime(2026, 10, 19, tzinfo=UTC), datetime(2025, 10, 19, tzinfo=UTC)
CHOSEN = {"XAUUSD": {"strategy": "order_block", "symbol": "XAUUSD",
                     "wf_oos": {"trades": 57, "pf_r": 1.123, "sum_r": 4.11}, "holdout": {"trades": 13, "sum_r": 6.1}},
          "GBPUSD": {"strategy": "order_block", "symbol": "GBPUSD",
                     "wf_oos": {"trades": 35, "pf_r": 0.965, "sum_r": -0.71},
                     "holdout": {"trades": 26, "sum_r": -4.15}}}
PARAMS = {("order_block", "XAUUSD"): {"confirm": "rejection", "exit.rr": 3.0, "session.start_utc": "07:00",
                                      "session.end_utc": "12:00"},
          ("order_block", "GBPUSD"): {"confirm": "touch", "exit.rr": 2.0}}


def test_grids_cover_every_engine_and_build_valid_configs():
    for name in GRIDS:
        assert name in TIMEFRAMES
        extra = [[{"window_start_utc": "22:00"}]] if name == "quiet_range" else None
        for params in combos(name, extra):  # every combination must validate, not only the first few
            final_config(name, "XAUUSD", params, "21:00", config_dir=FIXTURE_CONFIG).params_for("XAUUSD")


def test_r_helpers():
    t = pd.DataFrame({"r_multiple": [2.0, -1.0, -1.0, 1.0],
                      "open_time": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"], utc=True)})
    assert pf_r(t) == 1.5
    assert r_stats(t)["sum_r"] == 1.0 and r_stats(t)["win_rate"] == 0.5
    assert len(sl(t, pd.Timestamp("2024-02-01", tz="UTC"), pd.Timestamp("2024-04-01", tz="UTC"))) == 2
    assert nested({"exit.rr": 2, "confirm": "touch"}) == {"exit": {"rr": 2}, "confirm": "touch"}


def test_nfp_first_fridays():
    days = nfp_days(date(2025, 1, 1), date(2025, 3, 31))
    assert days == [date(2025, 1, 3), date(2025, 2, 7), date(2025, 3, 7)]


def test_final_config_carries_risk_rollover():
    cfg = final_config("order_block", "XAUUSD", PARAMS[("order_block", "XAUUSD")], "22:00", config_dir=FIXTURE_CONFIG)
    p = cfg.params_for("XAUUSD")
    assert p.exit.rollover_utc == "22:00" and p.exit.rr == 3.0 and p.confirm == "rejection"
    qr = final_config("quiet_range", "EURUSD", {"exit.tp": "mid"}, "22:00", config_dir=FIXTURE_CONFIG)
    assert "rollover_utc" not in qr.defaults.get("exit", {})  # only zone engines carry it


def test_trading_window_per_engine():
    ob = final_config("order_block", "XAUUSD", PARAMS[("order_block", "XAUUSD")], "21:00", config_dir=FIXTURE_CONFIG)
    assert trading_window("order_block", ob.params_for("XAUUSD")) == ("07:00", "12:00", None)
    qr = final_config("quiet_range", "EURUSD", {"window_start_utc": "22:30"}, "21:00", config_dir=FIXTURE_CONFIG)
    assert trading_window("quiet_range", qr.params_for("EURUSD")) == ("22:30", "23:30", None)
    qr = final_config("quiet_range", "EURUSD", {"window_start_utc": "23:30"}, "21:00", config_dir=FIXTURE_CONFIG)
    assert trading_window("quiet_range", qr.params_for("EURUSD")) == ("23:30", "00:30", None)
    sb = final_config("session_breakout", "XAUUSD", {"entry_end_utc": "09:00"}, "21:00", config_dir=FIXTURE_CONFIG)
    assert trading_window("session_breakout", sb.params_for("XAUUSD")) == ("07:00", "09:00", None)
    tp = final_config("trend_pullback", "XAUUSD", {"exit.rr": 2.0}, "21:00", config_dir=FIXTURE_CONFIG)
    assert trading_window("trend_pullback", tp.params_for("XAUUSD")) == ("00:00", "23:59", None)  # no session
    assert tp.params_for("XAUUSD").exit.rollover_utc == "21:00" and tp.timeframe == "H1"


def _m1_with_night_spread(start="2026-07-13", days=3) -> pd.DataFrame:
    idx = pd.date_range(start, periods=days * 1440, freq="min", tz="UTC")
    spread = np.where((idx.hour >= 23) | (idx.hour < 1), 50.0, 10.0)
    return pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "tick_volume": 1, "spread": spread},
                        index=idx)


def test_spread_cap_handles_midnight_crossing():
    m1 = _m1_with_night_spread()
    assert spread_cap(m1, "23:30", "00:30") == 75.0  # p95 of 50 x 1.5, window crossing midnight
    assert spread_cap(m1, "07:00", "12:00") == 15.0
    # July: 00:00 London = 23:00 UTC, so a local 00:00-01:00 window sees the night spread
    assert spread_cap(m1, "00:00", "01:00", tz="Europe/London") == 75.0
    assert spread_cap(m1, "02:00", "03:00", tz="Europe/London") == 15.0
    assert spread_cap(m1.iloc[0:0], "07:00", "12:00") is None


def test_spread_note_states_whether_written():
    assert "suggested; not written" in spread_note(300.0, False) and "--write-config" in spread_note(300.0, False)
    assert "written to config/risk.yaml" in spread_note(300.0, True)
    assert "nothing suggested" in spread_note(None, True)


def test_portfolio_risk_uses_owner_limits_and_fills_missing_spread_caps(risk_cfg_complete):
    research = research_risk_config(risk_cfg_complete, 1.0, ["XAUUSD", "GBPUSD"])
    risk, notes = portfolio_risk(risk_cfg_complete, research, ["XAUUSD", "GBPUSD"], {"XAUUSD": 300.0, "GBPUSD": 18.0})
    assert risk.limits == risk_cfg_complete.limits  # the owner's limits, not the research ones
    assert risk.symbol("XAUUSD").max_spread_points == 300.0
    assert risk.symbol("GBPUSD").max_spread_points == 30  # the owner's own value wins over the suggestion
    assert len(notes) == 1 and "XAUUSD" in notes[0] and "300" in notes[0]


def test_portfolio_risk_falls_back_to_research_when_limits_unset(risk_cfg):
    research = research_risk_config(risk_cfg, 1.0, ["XAUUSD"])
    risk, notes = portfolio_risk(risk_cfg, research, ["XAUUSD"], {"XAUUSD": 300.0})
    assert risk is research and len(notes) == 1 and "limits" in notes[0] and "RESEARCH" in notes[0]


def _config_copy(tmp_path):
    cfg_dir = tmp_path / "config"
    shutil.copytree(FIXTURE_CONFIG, cfg_dir)
    return cfg_dir


def test_nothing_passes_enables_nothing(tmp_path):
    cfg_dir = _config_copy(tmp_path)
    risk_before = (cfg_dir / "risk.yaml").read_text()
    versions = write_configs(["order_block", "supply_demand"], CHOSEN, PARAMS, [], {"XAUUSD": 300.0, "GBPUSD": 18.0},
                             False, D0, D1, DH, False, config_dir=cfg_dir)
    assert versions == {"order_block": None, "supply_demand": None}
    text = (cfg_dir / "strategies" / "order_block.yaml").read_text()
    data = yaml.safe_load(text)
    assert data["symbols"] == [] and data["overrides"] == {}
    assert "Not chosen" in text and "XAUUSD not enabled" in text and "GBPUSD not enabled" in text
    assert (cfg_dir / "risk.yaml").read_text() == risk_before  # no symbol enabled: no spread written
    load_strategy_config("order_block", cfg_dir)  # what we wrote still validates


def test_write_configs_writes_overrides_and_rollover(tmp_path):
    cfg_dir = _config_copy(tmp_path)
    write_configs(["order_block"], CHOSEN, PARAMS, ["XAUUSD"], {"XAUUSD": 300.0, "GBPUSD": 18.0}, True, D0, D1, DH,
                  False, rollover_utc="22:00", config_dir=cfg_dir)
    text = (cfg_dir / "strategies" / "order_block.yaml").read_text()
    data = yaml.safe_load(text)
    assert data["symbols"] == ["XAUUSD"]
    assert data["overrides"] == {"XAUUSD": {"confirm": "rejection", "exit": {"rr": 3.0},
                                            "session": {"start_utc": "07:00", "end_utc": "12:00"}}}
    assert data["defaults"]["exit"]["rollover_utc"] == "22:00" and "Enabled for XAUUSD" in text
    assert "GBPUSD not enabled: walk-forward OOS PF(R) 0.965 (-0.71R), holdout -4.15R" in text
    assert load_strategy_config("order_block", cfg_dir).params_for("XAUUSD").exit.rollover_utc == "22:00"
    risk = yaml.safe_load((cfg_dir / "risk.yaml").read_text())
    assert risk["symbols"]["XAUUSD"] == {"max_spread_points": 300}
    assert risk["symbols"]["GBPUSD"] == {"max_spread_points": None}  # not enabled: untouched
    assert load_risk_config(cfg_dir).limits.risk_per_trade_pct is None  # limits never written


def test_write_configs_patches_only_spreads_on_active_db_risk(tmp_path, risk_cfg_complete):
    from db.repo import Repo

    cfg_dir = _config_copy(tmp_path)
    repo = Repo("sqlite://")
    repo.create_all()
    owner = risk_cfg_complete.model_dump()
    owner["limits"]["max_daily_loss_pct"] = 1.5  # edited on the dashboard, never in the YAML
    repo.seed_config("risk", owner)
    repo.seed_config("order_block", load_strategy_config("order_block", cfg_dir).model_dump())
    versions = write_configs(["order_block"], CHOSEN, PARAMS, ["XAUUSD"], {"XAUUSD": 300.0, "GBPUSD": 18.0}, True,
                             D0, D1, DH, True, config_dir=cfg_dir, repo=repo, notify=False)
    assert versions == {"order_block": 2}
    v, risk = repo.active_config("risk")
    assert v == 2 and risk["limits"]["max_daily_loss_pct"] == 1.5  # the owner's edit survives
    assert risk["symbols"]["XAUUSD"]["max_spread_points"] == 300.0
    assert risk["symbols"]["GBPUSD"]["max_spread_points"] == 30  # not enabled: untouched
    RiskConfig.model_validate(risk)
    assert repo.active_config("order_block")[1]["symbols"] == ["XAUUSD"]
    assert repo.active_config("order_block")[1]["overrides"]["XAUUSD"]["exit"] == {"rr": 3.0}


def test_results_cache_round_trip(tmp_path):
    t0 = pd.Timestamp("2024-03-01 10:00", tz="UTC")
    trades = pd.DataFrame([{"symbol": "XAUUSD", "side": "buy", "open_time": t0, "close_time": t0 + pd.Timedelta("2h"),
                            "open_price": 2000.0, "close_price": 2010.0, "sl": 1995.0, "tp": 2015.0, "volume": 0.1,
                            "profit": 100.0, "commission": 0.0, "swap": 0.0, "r_multiple": 2.0, "close_reason": "tp",
                            "spread_at_entry": 25.0, "signal_reason": "x"}], columns=TRADE_COLUMNS)
    results = {("order_block", "XAUUSD"): {'{"a": 1}': trades, '{"a": 2}': pd.DataFrame(columns=TRADE_COLUMNS)},
               ("supply_demand", "XAUUSD"): {'{"b": 1}': pd.DataFrame(columns=TRADE_COLUMNS)}}
    path = save_results(results, tmp_path / "lab_results.parquet", {"quick": True})
    back = load_results(path)
    assert load_meta(path) == {"quick": True} and load_meta(tmp_path / "none.parquet") == {}
    assert set(back) == set(results) and set(back[("order_block", "XAUUSD")]) == {'{"a": 1}', '{"a": 2}'}
    got = back[("order_block", "XAUUSD")]['{"a": 1}']
    assert list(got.columns) == TRADE_COLUMNS and len(got) == 1 and got["open_time"].iloc[0] == t0
    assert got["r_multiple"].iloc[0] == 2.0
    assert len(back[("order_block", "XAUUSD")]['{"a": 2}']) == 0
    assert len(back[("supply_demand", "XAUUSD")]['{"b": 1}']) == 0


def test_holdout_looks_counter(tmp_path):
    """FR-47: every analysis of a holdout window counts (cached re-runs too), a data end moved by days is the same
    window, and older date-keyed entries of the month are counted in."""
    path = tmp_path / "holdout_looks.json"
    path.write_text(json.dumps({"2025-10-16": 1, "2025-10-16:scalp": 1}))  # entries of the older date-keyed form
    assert bump_holdout_looks(path, DH, counted=True) == (2, {"2025-10:scalp": 1})
    assert bump_holdout_looks(path, DH, counted=True) == (3, {"2025-10:scalp": 1})
    assert bump_holdout_looks(path, DH, counted=False) == (3, {"2025-10:scalp": 1})  # --quick / --grid-only
    assert bump_holdout_looks(path, DH - timedelta(days=3), counted=True) == (4, {"2025-10:scalp": 1})
    assert bump_holdout_looks(path, DH + timedelta(days=30), counted=True) == (1, {"2025-10": 4, "2025-10:scalp": 1})
    assert bump_holdout_looks(path, DH, counted=True, tag="scalp") == (2, {"2025-10": 4, "2025-11": 1})
    assert json.loads(path.read_text()) == {"2025-10": 3, "2025-10-16": 1, "2025-10-16:scalp": 1, "2025-10:scalp": 1,
                                            "2025-11": 1}


def test_markdown_states_risk_used(tmp_path):
    rows = [{"strategy": "order_block", "symbol": "XAUUSD", "wf_oos": CHOSEN["XAUUSD"]["wf_oos"],
             "holdout": CHOSEN["XAUUSD"]["holdout"]}]
    chosen = {"XAUUSD": rows[0]}
    md = render_markdown(D0, D1, DH, rows, chosen, ["XAUUSD"], {"trades": 13, "profit_factor": 1.65}, {"pf": True},
                         False, tmp_path / "r.pdf", 10, risk_notes=["XAUUSD: owner max spread not set; lab suggestion "
                                                                     "300 pts used for the holdout"],
                         max_spread={"XAUUSD": 300.0}, written={"XAUUSD": False},
                         looks_text="Holdout evaluated 5 time(s)")
    assert "lab suggestion 300 pts used for the holdout" in md and "suggested; not written" in md
    assert "Holdout evaluated 5 time(s)" in md and "| order_block | XAUUSD | 57 |" in md
    md = render_markdown(D0, D1, DH, rows, chosen, [], {"trades": 0}, {"pf": False}, False, tmp_path / "r.pdf", 10)
    assert "the owner's limits" in md and "hold up out of sample: none" in md


def test_empty_portfolio_pieces_handle_no_trades():
    from bot.analytics.metrics import summarize
    from research.montecarlo import monte_carlo
    from research.stress import news_day_split

    empty = pd.DataFrame(columns=[*TRADE_COLUMNS, "strategy"])
    assert summarize(empty, 10_000.0) == {"trades": 0}
    assert monte_carlo(np.array([]), 10_000.0) == {"trades": 0}
    assert news_day_split(empty, [date(2026, 1, 2)], 10_000.0)["news_days"] == {"trades": 0}


@pytest.mark.parametrize("name", ["order_block", "supply_demand", "session_breakout", "quiet_range",
                                  "volume_profile", "scalp_reversion", "scalp_breakout"])
def test_timeframes_match_the_shipped_configs(name):
    assert load_strategy_config(name, FIXTURE_CONFIG).timeframe == TIMEFRAMES[name]


def test_grid_sizes():
    assert len(combos("order_block")) == 432 and len(combos("supply_demand")) == 288
    assert len(combos("session_breakout")) == 288
    assert len(combos("volume_profile")) == 192
    assert {tuple(p["setups"]) for p in combos("volume_profile")} >= {("va_reversal",), ("breakout",)}
    assert len(combos("quiet_range", [[{"window_start_utc": "22:00"}, {"window_start_utc": "03:00"}]])) == 32
    assert len(combos("scalp_reversion")) == 128  # FR-52: US hours and all day joined the sessions
    assert len(combos("scalp_breakout")) == 72
    assert {p["session.end_utc"] for p in combos("scalp_reversion")} == {"17:00", "21:00", "23:59"}
    assert all("session" not in k for p in combos("order_block") for k in p if k.startswith("session.e")) or \
        {p["session.end_utc"] for p in combos("order_block")} == {"17:00", "12:00"}  # the zone grids unchanged
    assert any(p.get("tz") == "Europe/London" for p in combos("session_breakout"))
    assert any("exit.min_stop_atr" not in p for p in combos("order_block"))  # today's behaviour stays in the grid



def test_volume_profile_configs_carry_the_rollover_and_entry_window():
    from research.run_research import final_config, trading_window

    cfg = final_config("volume_profile", "XAUUSD", {"exit.rr": 3.0, "session.end_utc": "12:00"}, "22:00",
                       config_dir=FIXTURE_CONFIG)
    p = cfg.params_for("XAUUSD")
    assert p.exit.rollover_utc == "22:00" and p.exit.rr == 3.0
    assert trading_window("volume_profile", p) == ("07:00", "12:00", None)


def test_lab_data_cut_keeps_bars_up_to_the_end_time():
    from research.run_research import cut

    idx = pd.date_range("2026-10-15 20:00", periods=6, freq="h", tz="UTC")
    df = pd.DataFrame({"close": range(6)}, index=idx)
    assert cut(df, None) is df
    assert list(cut(df, "2026-10-15T22:00:00+00:00")["close"]) == [0, 1, 2]


# --------------------------------------------------------------------------- tagged runs (scalping, FR-43)


def test_a_tagged_run_counts_its_own_holdout_looks(tmp_path):
    path = tmp_path / "holdout_looks.json"
    bump_holdout_looks(path, DH, counted=True)
    assert bump_holdout_looks(path, DH, counted=True, tag="scalp") == (1, {"2025-10": 1})
    assert json.loads(path.read_text()) == {"2025-10": 1, "2025-10:scalp": 1}
    assert tag_name("scalp") == "scalp"
    with pytest.raises(Exception, match="lower-case"):
        tag_name("../Scalp")


def test_trades_per_day_is_a_research_assumption(risk_cfg_complete):
    same = research_risk_config(risk_cfg_complete, 0.5, ["XAUUSD"])
    assert (same.max_trades_per_symbol_per_day, same.scalp_trades_per_symbol_per_day) == (1, 1)
    six = research_risk_config(risk_cfg_complete, 0.5, ["XAUUSD"], 6)
    assert (six.max_trades_per_day("rule"), six.max_trades_per_day("scalp"), six.max_trades_per_day("ai")) == (6, 6, 1)


def test_the_tagged_lab_result_feeds_the_dashboard(tmp_path):
    from bot.scalping import lab_results

    def scalp_lab(config_dir):
        return lab_results(config_dir).get(("scalp_reversion", "XAUUSD"))

    rows = [{"strategy": "scalp_reversion", "symbol": "XAUUSD", "params": '{"bb_std": 2.5, "exit.rr": 0.8}',
             "wf_oos": {"trades": 900, "win_rate": 0.52, "pf_r": 1.08, "avg_r": 0.03, "sum_r": 27.0},
             "holdout": {"trades": 312, "win_rate": 0.47, "pf_r": 0.9, "avg_r": -0.04, "sum_r": -12.5}}]
    path = write_lab_result(tmp_path / "lab" / "scalp.json", rows, {"pf >= 1.3": False}, False,
                            DH + timedelta(days=364), DH, "docs/research-report-scalp.md")
    data = json.loads(path.read_text())
    (r,) = data["results"]
    assert r["verdict"] == "FAILED the holdout" and r["params"] == {"bb_std": 2.5, "exit.rr": 0.8}
    assert r["trades_per_week"] == 6.0 and data["meets_criteria"] is False and data["criteria"] == {"pf >= 1.3": False}
    shown = scalp_lab(tmp_path)
    assert shown["verdict"] == "FAILED the holdout" and shown["report"] == "docs/research-report-scalp.md"
    assert scalp_lab(tmp_path / "nowhere") is None


# --------------------------------------------------------------------------- lab verdicts for the dashboard (FR-45)


def test_the_main_labs_summary_becomes_the_dashboards_verdicts(tmp_path):
    from research.lab_verdicts import summary_results

    csv_path = tmp_path / "lab_summary.csv"
    csv_path.write_text(
        "strategy,symbol,combos,oos_trades,oos_win_rate,oos_pf_r,oos_avg_r,oos_sum_r,holdout_trades,holdout_win_rate,"
        "holdout_pf_r,holdout_avg_r,holdout_sum_r,chosen,params\n"
        'session_breakout,XAUUSD,288,109,0.41,1.095,0.053,5.75,12,0.5,2.1,0.87,10.44,True,"{""rr"": 1.5}"\n'
        'order_block,USDJPY,432,34,0.3,0.835,-0.098,-3.35,15,0.27,0.7,-0.27,-4.1,False,"{}"\n'
        'volume_profile,EURUSD,192,37,0.4,1.226,0.124,4.58,20,0.35,0.9,-0.09,-1.83,True,""\n')
    doc = summary_results(csv_path, {"data_end": "2026-10-16T20:58:00+00:00",
                                     "holdout_start": "2025-10-16T20:58:00+00:00"})
    by = {(r["strategy"], r["symbol"]): r for r in doc["results"]}
    assert by[("session_breakout", "XAUUSD")]["verdict"] == "holds up"
    assert by[("order_block", "USDJPY")]["verdict"] == "FAILED out of sample"
    assert by[("volume_profile", "EURUSD")]["verdict"] == "FAILED the holdout"
    sb = by[("session_breakout", "XAUUSD")]
    assert (sb["oos_trades"], sb["oos_sum_r"], sb["holdout_trades"], sb["params"]) == (109, 5.75, 12, {"rr": 1.5})
    assert sb["trades_per_week"] == 0.2 and by[("volume_profile", "EURUSD")]["params"] == {}
    assert doc["data_end"].startswith("2026-10-16") and doc["report"] == "docs/research-report.md"
    assert lab_result_name(None) == "main.json" and lab_result_name("scalp") == "scalp.json"
