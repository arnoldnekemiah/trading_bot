"""FR-57: the dashboard asks the API for less. Each test counts the requests a page makes (the demo API records
every path it is asked for), or the connections a real client opens, not only that the page still renders."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import client, common, reads, tables
from dashboard.demo import DemoApi
from tests.test_dashboard_pages import _run


def _got(at: AppTest) -> list[str]:
    return list(at.session_state["api"].got)


def _forget(at: AppTest) -> None:
    at.session_state["api"].got.clear()


# ------------------------------------------------------------------ one HTTP client, one connection


def test_the_dashboard_keeps_one_connection_to_the_api_open():
    """Three requests used to be three connections (`httpx.request` opens and closes one each time)."""
    connections = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            connections.append(self.client_address)
            super().setup()

        def do_GET(self):
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        api = client.Api(f"http://127.0.0.1:{server.server_address[1]}", "t")
        for path in ("/status", "/me", "/status"):
            assert api.get(path) == {"ok": True}
        assert api.get_bytes("/reports/performance.pdf") == b'{"ok": true}'
    finally:
        server.shutdown()
        server.server_close()
    assert len(connections) == 1, connections
    assert client._http() is client._http()  # one client for the whole process


def test_without_api_url_the_dashboard_looks_for_the_api_where_the_host_publishes_it(monkeypatch):
    monkeypatch.delenv("API_URL", raising=False)
    assert client.DEFAULT_API_URL == "http://localhost:9000"  # docker-compose: 127.0.0.1:9000 -> uvicorn's 8000


# ------------------------------------------------------------------ /me is kept for a few seconds


class Counting:
    base, token, account = "http://count", "tok", None

    def __init__(self):
        self.calls = []

    def get(self, path, **params):
        self.calls.append(path)
        return {"name": "owner", "role": "admin", "accounts": []}


def test_me_is_read_once_for_a_burst_of_page_runs_and_again_after_a_change():
    common.clear_me()
    api = Counting()
    for _ in range(5):  # five page runs within the same seconds (every click is a run)
        assert common.read_me(api)["role"] == "admin"
    assert api.calls == ["/me"]
    common.clear_me()  # what done() and logging out do: a change the page itself made shows at once
    common.read_me(api)
    assert api.calls == ["/me", "/me"]
    other = Counting()
    other.token = "someone-else"
    common.read_me(other)
    assert other.calls == ["/me"]  # never another login's answer


def test_a_failed_read_of_me_is_not_kept():
    from dashboard.client import ApiUnreachable

    common.clear_me()

    class Down(Counting):
        def get(self, path, **params):
            self.calls.append(path)
            raise ApiUnreachable("API unreachable")

    api = Down()
    for _ in range(2):
        with pytest.raises(ApiUnreachable):
            common.read_me(api)
    assert len(api.calls) == 2  # asked again: an outage is never remembered as the answer


# ------------------------------------------------------------------ every config from one request


def test_the_strategies_pairs_every_config_and_the_spread_caps_come_from_one_request():
    import streamlit as st

    st.cache_data.clear()
    api = DemoApi()
    pairs, cfgs, caps = reads.enabled(api), reads.configs(api), reads.caps(api)
    assert api.got == ["/configs/active"]  # it was the list and then each config, three times over
    assert "risk" in cfgs and "risk" not in pairs and set(pairs) == set(cfgs) - {"risk"}
    assert pairs == {n: list(c["data"].get("symbols") or []) for n, c in cfgs.items() if n != "risk"}
    assert caps == {s: (v or {}).get("max_spread_points") for s, v in cfgs["risk"]["data"]["symbols"].items()}
    reads.enabled(api), reads.configs(api), reads.caps(api)
    assert api.got == ["/configs/active"]  # kept for a minute
    reads.clear()  # after the dashboard saved a config
    reads.configs(api)
    assert api.got == ["/configs/active", "/configs/active"]


def test_a_client_who_cannot_read_the_configs_gets_none_and_its_pairs_from_its_own_bot():
    import streamlit as st

    st.cache_data.clear()
    api = DemoApi(role="client")
    assert reads.configs(api) == {} and reads.enabled(api) == {} and reads.caps(api) == {}
    offered = (api.get("/status")["state"]["instruments"] or {})["offered"]
    shown = reads.symbols(api)
    assert set(offered) <= set(shown) and shown[:4] == tables.SYMBOL_ORDER  # its offered pairs, in the fixed order
    extra = [s for s in shown if s not in tables.SYMBOL_ORDER]
    assert extra == sorted(extra)


# ------------------------------------------------------------------ Analytics: one request, kept a minute


def test_analytics_draws_its_curve_from_the_statistics_and_asks_for_no_trade_rows():
    at = _run("views.analytics")
    assert _got(at).count("/stats") == 1 and "/trades" not in _got(at)  # it asked for up to 20,000 rows before
    assert len(at.get("plotly_chart")) >= 1  # the curve is still drawn
    _forget(at)
    at.run()
    at.run()
    assert "/stats" not in _got(at) and "/trades" not in _got(at)  # the same period again: nothing asked
    curve = at.session_state["api"].get("/stats", curve=1)["curve"]
    assert curve["y"] and curve["y"][-1] == pytest.approx(sum(
        float(t.get(k) or 0) for t in at.session_state["api"].get("/trades", status="closed")
        for k in ("profit", "commission", "swap")), abs=0.01)


# ------------------------------------------------------------------ Live: approvals only when some wait


def test_live_asks_for_the_approvals_only_while_the_bot_says_some_are_waiting():
    at = _run("views.live", sim={"waiting": 0})
    assert "/approvals" not in _got(at) and not [b for b in at.button if b.key and b.key.startswith("ap_")]
    waiting = _run("views.live", sim={"waiting": 1})
    assert _got(waiting).count("/approvals") == 1
    assert [b.key for b in waiting.button if b.key and b.key.startswith("ap_")] == ["ap_sigA"]


# ------------------------------------------------------------------ only the selected tab asks the API


def _select(at: AppTest, key: str, tab: str) -> AppTest:
    at.session_state[key] = tab
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_the_audit_log_makes_only_the_selected_tabs_requests():
    at = _run("admin_views.audit")
    first = _got(at)
    assert "/errors" not in first and "/mode-changes" not in first  # they were asked for on every rerun
    assert [t.label for t in at.tabs] == ["Activity", "Mode changes", "Refused", "Errors"]
    _forget(at)
    _select(at, "au_tabs", "Errors")
    assert "/errors" in _got(at) and "/mode-changes" not in _got(at)
    assert any("message" in d.value.columns for d in at.dataframe)
    _forget(at)
    _select(at, "au_tabs", "Mode changes")
    assert "/mode-changes" in _got(at) and "/errors" not in _got(at)
    assert at.selectbox(key="er_account") is not None
    _forget(at)
    _select(at, "au_tabs", "Refused")
    assert _got(at).count("/audit") == 1 and "/errors" not in _got(at)


def test_a_users_activity_is_asked_for_only_when_its_tab_is_open():
    at = _run("admin_views.users")
    assert not [p for p in _got(at) if p.endswith("/activity")]  # the audit search ran on every rerun of the page
    assert at.button(key="role_1") is not None  # the other tabs (no requests of their own) are drawn as before
    _forget(at)
    _select(at, "utabs_1", "Activity")
    assert [p for p in _got(at) if p.endswith("/activity")] == ["/admin/users/1/activity"]
    assert any("action" in d.value.columns for d in at.dataframe)


def test_lab_and_drift_asks_for_the_drift_and_the_comparison_only_on_their_tabs():
    at = _run("strategy_views.lab_drift")
    first = _got(at)
    assert "/scorecards/drift" not in first and "/backtests" not in first
    assert any("p best-of-N" in d.value.columns for d in at.dataframe)  # the lab evidence, the first tab
    _forget(at)
    _select(at, "ld_tabs", "Drift")
    assert "/scorecards/drift" in _got(at) and "/backtests" not in _got(at)
    assert any("z" in d.value.columns for d in at.dataframe)
    _forget(at)
    _select(at, "ld_tabs", "Backtest vs live")
    assert "/backtests" in _got(at) and "/scorecards/drift" not in _got(at)


# ------------------------------------------------------------------ small things


def test_the_bots_limits_are_read_under_their_new_name_and_the_old_one():
    new = {"limits": {"rule_trades_per_day": 2}, "ai_limits": {"rule_trades_per_day": 1}}
    assert tables.bot_limits(new) == {"rule_trades_per_day": 2}
    assert tables.bot_limits({"ai_limits": {"rule_trades_per_day": 1}}) == {"rule_trades_per_day": 1}  # an older bot
    assert tables.bot_limits({}) == {}


def test_the_fidelity_strip_says_what_needs_a_look():
    items = tables.fidelity_items({"missed_candles": 2, "disconnects_today": 1, "spread_paused": {"XAUUSD": "x"},
                                   "rollover_utc": "21:00", "trading_day": "utc"})
    texts = [i[0] for i in items]
    assert texts == ["2 missed candle(s)", "1 MT5 disconnect(s) today", "paused for spread: XAUUSD",
                     "rollover 21:00 UTC"]
    assert [i[1] for i in items][:3] == ["orange", "orange", "orange"]
    quiet = tables.fidelity_items({})
    assert [i[0] for i in quiet] == ["0 missed candle(s)", "0 MT5 disconnect(s) today", "no pair paused for spread"]
    assert {i[1] for i in quiet} == {"gray"}


def test_the_overview_takes_the_brake_pauses_from_the_shared_read():
    at = _run("admin_views.overview")
    assert _got(at).count("/audit") == 1  # reads.brake_audit, kept a minute and shared with Strategies
    _forget(at)
    at.run()
    assert "/audit" not in _got(at)
