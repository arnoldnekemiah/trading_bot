"""Dashboard table builders and symbol choices (pure; the Streamlit pages are thin wrappers around them)."""

from dashboard import tables
from dashboard.charts import SYMBOL_ORDER, symbol_color


def test_signals_frame_and_errors_frame():
    rows = [{"id": "abc", "created_at": "2026-10-20T07:15:00+00:00", "strategy": "order_block", "symbol": "XAUUSD",
             "side": "buy", "entry": 4100.5, "sl": 4090.0, "tp": 4120.0, "mode": "auto", "status": "blocked",
             "status_reason": "spread 350 pts > max 300", "decided_by": None, "timeframe": "M15"},
            {"id": "def", "created_at": "2026-10-20T08:15:00+00:00", "strategy": "order_block", "symbol": "XAUUSD",
             "side": "sell", "entry": 4105.0, "sl": 4115.0, "tp": 4085.0, "mode": "auto", "status": "filled",
             "status_reason": "ticket 42", "decided_by": "bot"}]
    df = tables.signals_frame(rows)
    assert list(df.columns) == tables.SIGNAL_COLUMNS and len(df) == 2
    assert df["created_at"].iloc[0] == "2026-10-20 10:15:00 EAT"  # Kampala time
    assert tables.status_counts(rows) == {"blocked": 1, "filled": 1}
    assert list(tables.signals_frame([]).columns) == tables.SIGNAL_COLUMNS
    err = tables.errors_frame([{"id": 1, "time": "2026-10-20T11:56:24+00:00", "component": "mt5",
                                "message": "IPC send failed", "details": {"signal_id": "abc"}}])
    assert err["details"].iloc[0] == '{"signal_id": "abc"}' and err["time"].iloc[0].endswith("EAT")
    modes = tables.mode_changes_frame([{"time": "2026-10-20T11:56:25+00:00", "from_mode": "auto", "to_mode": "off",
                                        "actor": "system", "source": "bot", "reason": "MT5 connection or login lost"}])
    assert modes.iloc[0]["to_mode"] == "off" and "lost" in modes.iloc[0]["reason"]
    ref = tables.refusals_frame([{"time": "2026-10-19T10:01:30+00:00", "actor": "owner", "source": "telegram",
                                  "action": "mode_change_refused",
                                  "details": {"to": "approve", "why": "Algo Trading is disabled"}}])
    assert ref.iloc[0]["to"] == "approve" and "Algo Trading" in ref.iloc[0]["why"]


def test_symbol_choices_include_configured_symbols():
    cfgs = [{"name": "order_block", "data": {"symbols": ["XAUUSD", "GBPUSD"]}},
            {"name": "quiet_range", "data": {"symbols": []}}, None]
    choices = tables.symbol_choices(cfgs)
    assert choices[: len(SYMBOL_ORDER)] == SYMBOL_ORDER and "XAUUSD" in choices and len(set(choices)) == len(choices)
    assert tables.symbol_choices([{"data": {"symbols": ["XAGUSD"]}}])[-1] == "XAGUSD"
    assert "BTCUSD" not in tables.symbol_choices([{"data": {"name": "order_block", "symbols": ["BTCUSD", "XAUUSD"]}}])
    assert "BTCUSD" in tables.symbol_choices([{"data": {"name": "scalp_reversion", "symbols": ["BTCUSD"]}}])  # FR-52
    assert symbol_color("XAUUSD") != symbol_color("EURUSD")


def test_open_trade_close_time_shows_a_dash_not_an_error():
    """The journal crashed on an open trade: pandas turns its missing close time into NaN, not None."""
    from datetime import UTC, datetime

    import pandas as pd

    from dashboard import fmt

    df = pd.DataFrame([{"close_time": "2026-10-28T10:00:00+00:00"}, {"close_time": None}, {}])
    shown = df["close_time"].map(fmt.local).tolist()
    assert shown == ["2026-10-28 13:00:00 EAT", "-", "-"]
    assert fmt.local(pd.NaT) == "-" and fmt.local("") == "-" and fmt.broker(float("nan")) == "-"
    assert fmt.local(pd.Timestamp("2026-10-28 10:00", tz="UTC")) == "2026-10-28 13:00:00 EAT"
    assert fmt.local(datetime(2026, 10, 28, 10, 0)) == "2026-10-28 13:00:00 EAT"  # naive = UTC
    assert fmt.local(datetime(2026, 10, 28, 10, 0, tzinfo=UTC), with_tz=False) == "2026-10-28 13:00:00"


def test_tones_and_number_display():
    import pandas as pd

    from dashboard import fmt, ui

    assert ui.mode_tone("auto") == "green" and ui.mode_tone("weird") == "gray"
    assert ui.status_tone("blocked") == "red" and ui.status_tone("filled") == "green"
    assert ui.spread_tone(8, 15) == "green" and ui.spread_tone(14, 15) == "orange"
    assert ui.spread_tone(19, 17) == "red" and ui.spread_tone(5, None) == "gray"
    assert ui.pnl_tone(2.0) == "green" and ui.pnl_tone(-1) == "red" and ui.pnl_tone(float("nan")) == "gray"
    assert ui.signed(3.456) == "+3.46" and ui.signed(None) == "-" and ui.signed(-1, 1, "R") == "-1.0 R"
    df = pd.DataFrame({"profit": [12.5, None, -3.0], "price": [1.11296, float("nan"), 4046.807]})
    shown = ui.display(df, {"profit": "{:+,.2f}", "price": fmt.price})
    assert shown["profit"].tolist() == ["+12.50", "-", "-3.00"] and shown["price"].tolist() == ["1.11296", "-",
                                                                                               "4,046.807"]
    assert "#16a34a" in ui._number_css("+12.50") and ui._number_css("-") == ""
    assert fmt.short("2026-10-28T10:00:00+00:00") == "10-28 13:00" and fmt.short(None) == "-"


def test_journal_frame_and_summary_show_open_trades_with_dashes():
    from dashboard.demo import demo_trades

    rows = demo_trades()
    df = tables.journal_frame(rows)
    open_row = df[df["status"] == "open"].iloc[0]
    assert open_row["closed"] == "-" and open_row["exit reason"] == "-" and open_row["R"] != open_row["R"]  # NaN
    assert df[df["strategy"] == "🤖 AI chart"].iloc[0]["side"] == "▲ Buy"
    s = tables.journal_summary(rows)
    assert s == {"trades": 5, "open": 1, "closed": 4, "win_rate": 0.75, "net": 182.0, "net_r": 4.02}


def test_market_watch_strategy_monitor_and_profile():
    from dashboard.demo import CAPS, ENABLED, demo_state

    state = demo_state()
    cards = tables.market_watch(state, CAPS, ENABLED)
    assert [c["symbol"] for c in cards] == ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]  # fixed order, no crypto
    assert next(c for c in cards if c["symbol"] == "XAUUSD")["offered"] is None  # the administrator's own account
    gbp = next(c for c in cards if c["symbol"] == "GBPUSD")
    assert gbp["open"] and gbp["trades_today"] == 1 and gbp["cap"] == 18.0
    assert "Order blocks" in gbp["strategies"] and "Volume profile" in gbp["strategies"]
    mon = tables.strategy_monitor(state, ENABLED)
    row = mon[(mon["strategy"] == "Order blocks") & (mon["pair"] == "GBPUSD")].iloc[0]
    assert row["signal"] == "✅ signal" and row["last candle"] == "2026-10-28 15:15:00"
    paused = mon[(mon["strategy"] == "Volume profile") & (mon["pair"] == "EURUSD")].iloc[0]
    assert paused["switch"] == "paused" and paused["decision"] == "waiting for the next closed candle"
    assert tables.active_profile([{"action": "config_profile", "time": "2026-10-28T10:15:00+00:00",
                                   "details": {"profile": "active"}}]) == ("active", "2026-10-28 13:15:00")
    assert tables.active_profile([]) is None


def test_scalping_card_and_market_watch_counts():
    """FR-43: the Strategies page's card in plain words, and the scalp count on its pair's Market watch card."""
    from dashboard.demo import CAPS, ENABLED, demo_scalping, demo_state

    gold, fade, brk = demo_scalping()["options"]
    on = tables.scalping_card(gold)
    assert on["on"] and ("Scalping ON", "green", ":material/bolt:") in on["badges"] and on["crypto_note"] is None
    assert ("lab: FAILED the holdout", "red", ":material/science:") in on["badges"]
    assert "5-minute" not in on["rule"] and "M5 Bollinger-band extreme (20, 2 sd) on XAUUSD" in on["rule"]
    assert "Target 1R" in on["rule"] and "90 minutes" in on["rule"] and "25% of the stop" in on["rule"]
    assert on["today"] == "2/10 scalps on XAUUSD today" and "25.2 a week" in on["lab"]
    off = tables.scalping_card(demo_scalping(enabled=False)["options"][0])
    assert not off["on"] and ("lab not run", "gray", ":material/science:") in off["badges"] and off["lab"] is None
    # FR-52: the BTC cards say so, and the breakout card reads its own rules
    btc = tables.scalping_card(fade)
    assert ("crypto exception · 24/7", "orange", ":material/currency_bitcoin:") in btc["badges"]
    assert "weekends" in btc["crypto_note"] and "on BTCUSD" in btc["rule"] and "13:00-21:00 UTC" in btc["rule"]
    b = tables.scalping_card(brk)
    assert "US-open range (13:30-14:00 UTC)" in b["rule"] and "other side of the range" in b["rule"]
    assert "1.5R" in b["rule"] and "180 minutes" in b["rule"] and "narrower than 0.5 ATR" in b["rule"]
    assert tables.strategy_label("scalp_reversion") == "⚡ Scalp: band fade"
    assert tables.strategy_label("scalp_breakout") == "⚡ Scalp: US-open breakout"
    cards = {c["symbol"]: c for c in tables.market_watch(demo_state(), CAPS, ENABLED)}
    assert cards["XAUUSD"]["scalping"] and (cards["XAUUSD"]["scalp_today"], cards["XAUUSD"]["scalp_day_cap"]) == (2, 10)
    assert not cards["EURUSD"]["scalping"]


def test_strategy_monitor_shows_the_labs_verdict_beside_each_live_strategy():
    """FR-45 / FR-47: the graded verdict, walk-forward trades and R and the t-stat; "not tested" without a result."""
    from dashboard.demo import ENABLED, demo_lab, demo_state

    lab = {(r["strategy"], r["symbol"]): r for r in demo_lab()}
    mon = tables.strategy_monitor(demo_state(), ENABLED, lab)
    assert list(mon.columns) == ["strategy", "pair", "switch", "lab", "last candle", "decision", "signal"]
    cell = {(r["strategy"], r["pair"]): r["lab"] for _, r in mon.iterrows()}
    assert cell[("Session breakout", "XAUUSD")] == "⚠️ not better than chance · 109 trades +5.8R · t 0.5"
    assert cell[("Order blocks", "USDJPY")] == "❌ failed out of sample · 34 trades -3.4R · t -0.4"
    assert cell[("Volume profile", "EURUSD")] == "❌ failed the holdout · 37 trades +4.6R · t 0.5"
    assert cell[("Session breakout", "USDJPY")].startswith("✅ holds up")
    assert cell[("Supply & demand", "USDJPY")] == "not tested"
    assert set(tables.strategy_monitor(demo_state(), ENABLED)["lab"]) == {"not tested"}
    tones = {v: tables.lab_tone(v) for v in mon["lab"]}
    assert tones[cell[("Session breakout", "XAUUSD")]] == "orange" and tones[cell[("Order blocks", "USDJPY")]] == "red"
    assert tones[cell[("Session breakout", "USDJPY")]] == "green" and tables.lab_tone("not tested") == "gray"
    assert tables.lab_tone("⚪ too few trades · 18 trades +4.0R") == "gray"


# --------------------------------------------------------------------------- FR-51


def test_navigation_per_role():
    from dashboard import nav

    admin = nav.pages_for("admin", True)
    assert list(admin) == ["", "Trading", "Strategies", "Risk", "People", "System", "Account"]
    assert nav.keys(admin) == ["overview", "live", "signals", "journal", "analytics", "strategies", "lab_drift",
                               "risk_limits", "instruments", "users", "accounts", "audit", "config_editor",
                               "my_account"]
    assert nav.per_account_keys(admin) == {"live", "signals", "journal", "analytics"}
    client = nav.pages_for("client", True)
    assert nav.keys(client) == ["live", "signals", "journal", "analytics", "my_account"]
    assert [s.key for g in client.values() for s in g if s.default] == ["live"]
    new = nav.pages_for("client", False)
    assert nav.keys(new) == ["my_account"] and new["Account"][0].default
    assert len({s.title for g in admin.values() for s in g}) == len(nav.keys(admin))  # titles are unique
    for spec in (s for g in admin.values() for s in g):
        assert callable(spec.function()), spec.target


def test_risk_diff_lists_only_what_changed():
    old = {"version": 10, "limits": {"risk_per_trade_pct": 0.5, "max_daily_loss_pct": 2.0},
           "max_weekly_loss_pct": None, "symbols": {"XAUUSD": {"max_spread_points": 300}},
           "drift_tolerance": {"win_rate": 0.1}}
    new = {"limits": {"risk_per_trade_pct": 0.5, "max_daily_loss_pct": 1.5}, "max_weekly_loss_pct": 4.0,
           "symbols": {"XAUUSD": {"max_spread_points": 300}}, "drift_tolerance": {"win_rate": 0.2}}
    rows = tables.risk_diff(old, new)
    assert rows == [{"setting": "drift_tolerance", "now": "{'win_rate': 0.1}", "new": "{'win_rate': 0.2}"},
                    {"setting": "limits.max_daily_loss_pct", "now": "2.0", "new": "1.5"},
                    {"setting": "max_weekly_loss_pct", "now": "-", "new": "4.0"}]
    assert tables.risk_diff(old, {**old, "version": 11}) == []


def test_attention_items_put_the_urgent_first_and_link_their_page():
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 11, 5, 12, tzinfo=UTC)
    accounts = [{"id": 1, "label": "owner", "status": "active", "online": False, "pending_approvals": 0},
                {"id": 2, "label": "Ann", "status": "active", "online": True, "pending_approvals": 2,
                 "spread_paused": ["XAUUSD"], "missed_candles": 1, "disconnects_today": 0, "risk_missing": []},
                {"id": 3, "label": "Bob", "status": "pending", "online": False}]
    users = [{"id": 3, "email": "cy@example.com", "invite_pending": True,
              "invite_expires_at": (now + timedelta(hours=20)).isoformat()},
             {"id": 2, "email": "bob@example.com", "locked": True}]
    audit = [{"action": "strategy_paused_losses", "time": (now - timedelta(hours=2)).isoformat(),
              "details": {"strategy": "order_block", "symbol": "GBPUSD", "reason": "4 losing trades in a row"}},
             {"action": "strategy_paused_drift", "time": (now - timedelta(days=3)).isoformat(), "details": {}}]
    items = tables.attention_items(accounts, users, audit, now)
    assert items[0]["tone"] == "red" and items[0]["page"] == "live" and items[0]["state"] == {"account": None}
    pages = [(i["page"], i["state"]) for i in items]
    assert ("accounts", {"manage": 3}) in pages and ("live", {"account": 2}) in pages
    assert ("users", {"user": 3}) in pages and ("users", {"user": 2}) in pages
    texts = " | ".join(i["text"] for i in items)
    assert "Order blocks GBPUSD switched off by a brake" in texts and texts.count("brake") == 1  # 3 days old: out
    assert "#3 Bob: bot offline" not in texts  # pending accounts are not expected online
    assert tables.brake_pauses(audit, now) == {("order_block", "GBPUSD"): "4 losing trades in a row"}


def test_lab_drift_exits_users_and_audit_frames():
    from dashboard.demo import demo_activity, demo_drift, demo_lab, demo_users

    lab = tables.lab_evidence_frame(demo_lab())
    assert list(lab.columns) == tables.LAB_COLUMNS
    row = lab[(lab["strategy"] == "Session breakout") & (lab["pair"] == "XAUUSD")].iloc[0]
    assert (row["t"], row["p best-of-N"], row["folds +"], row["plateau"]) == ("+0.45", "1.00", "83%", "100%")
    assert tables.lab_evidence_frame([{"strategy": "x", "symbol": "Y", "verdict": "holds up"}]).iloc[0]["t"] == "-"
    reg = tables.regime_frame(demo_lab()[0]["oos_by_regime"])
    assert list(reg["regime"]) == ["trend · up", "trend · range", "vol · mid"]
    drift = tables.drift_frame(demo_drift())
    assert list(drift["status"]) == ["significantly below", "too few trades", "no backtest"]
    assert tables.exits_summary({"exit": {"rr": 2.0, "tp": "structure", "max_hold_minutes": 480},
                                 "management": {"partial_tp_r": 1.0, "stale_after_bars": 8},
                                 "vol_band": {"min_percentile": 10, "max_percentile": 90}}) == [
        "next opposing level (else 2R)", "time exit after 8 h", "take 50% at 1R",
        "close if under 0.3R after 8 bars", "volatility band p10-p90"]
    assert tables.exits_summary({"rr": 1.5, "tp": "prev_day", "exit_utc": "16:00"}) == [
        "previous day's extreme (else 1.5R)", "time exit 16:00"]
    users = tables.users_frame(demo_users())
    assert list(users["login"]) == ["", "locked", ""] and users.iloc[2]["invite"].startswith("pending until")
    audit = tables.audit_frame(demo_activity(1))
    assert set(audit["group"]) >= {"Logins & security", "Users", "Accounts"}
    assert tables.audit_group("api:set_mode") == "Commands" and tables.audit_group("weird") == "Other"


def test_market_watch_follows_the_daily_count_scope_and_flags_a_paused_pair():
    from dashboard.demo import CAPS, ENABLED, demo_state

    state = demo_state()
    cards = {c["symbol"]: c for c in tables.market_watch(state, CAPS, ENABLED)}
    assert cards["GBPUSD"]["day_text"] == "1/1 today" and cards["XAUUSD"]["paused"]
    state["ai_limits"]["rule_trades_scope"] = "strategy_pair"
    cards = {c["symbol"]: c for c in tables.market_watch(state, CAPS, ENABLED)}
    assert cards["GBPUSD"]["day_text"] == "1 today · max 1 per strategy"
    assert tables.fidelity_items({})[0][0] == "0 missed candle(s)"


def test_the_status_is_read_once_however_many_parts_of_a_page_ask():
    """FR-55: the Live panel, its controls and the sidebar each read /status; now one read serves a page run."""
    import pytest

    from dashboard import reads
    from dashboard.client import ApiError

    class Api:
        base, token, account = "count", "t", None

        def __init__(self):
            self.calls, self.fail = 0, False

        def get(self, path, **params):
            self.calls += 1
            if self.fail:
                raise ApiError("503: down", 503, "down")
            return {"mode": "watch", "online": True, "state": {"mode": "watch"}}

    reads.clear_status()
    api = Api()
    assert [reads.status(api)["mode"] for _ in range(3)] == ["watch"] * 3 and api.calls == 1
    reads.clear_status()  # after a command: the next read is fresh
    assert reads.status(api)["online"] and api.calls == 2
    other = Api()
    other.account = 2  # another account is another read
    assert reads.status(other) is not None and other.calls == 1
    reads.clear_status()
    api.fail = True
    assert reads.status(api) is None  # could not be read: None, and the error is not kept
    with pytest.raises(ApiError):
        reads.status(api, strict=True)
    api.fail = False
    assert reads.status(api)["mode"] == "watch"
    reads.clear_status()


def test_api_errors_carry_their_status_and_the_apis_own_words():
    from dashboard.client import ApiError, ApiPending

    e = ApiError("503: Not sent: the bot is offline.", 503, "Not sent: the bot is offline.")
    assert str(e).startswith("503:") and e.status == 503 and e.detail == "Not sent: the bot is offline."
    plain = ApiError("API unreachable")
    assert plain.status is None and plain.detail == "API unreachable"
    p = ApiPending("Sent, but the bot has not answered yet.", "a" * 32, "close_all")
    assert isinstance(p, ApiError) and p.status == 504 and p.command_id == "a" * 32 and p.command == "close_all"
    assert p.detail == "Sent, but the bot has not answered yet."
