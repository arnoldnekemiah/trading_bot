"""Every dashboard page renders (no exception) on canned API data (dashboard/demo.py), with data and when empty:
the Neketrader look must never cost a working page (the Journal once crashed on an open trade's NaN close time)."""

import pytest
from streamlit.testing.v1 import AppTest

PAGES = ["live", "analytics", "journal", "signals", "errors", "settings", "backtest_vs_live", "strategies"]
ADMIN_PAGES = ["admin_views.overview", "admin_views.users", "admin_views.accounts", "admin_views.instruments"]
CLIENT_PAGES = ["live", "analytics", "journal", "signals", "client_views.my_account"]


def _page(name: str, empty: bool, role: str = "admin") -> None:
    import importlib

    import streamlit as st

    from dashboard import client
    from dashboard.demo import DemoApi

    api = DemoApi(empty=empty, role=role)
    client.Api.from_session = classmethod(lambda cls: api)
    st.session_state["token"] = "demo"
    st.session_state["role"] = role
    module, _, fn = name.rpartition(".")
    getattr(importlib.import_module(f"dashboard.{module or 'views'}"), fn)()


def _run(name: str, empty: bool = False, role: str = "admin") -> AppTest:
    at = AppTest.from_function(_page, args=(name, empty, role), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


@pytest.mark.parametrize("name", PAGES + ADMIN_PAGES)
def test_page_renders_with_data(name):
    at = _run(name)
    assert at.title and at.title[0].value


@pytest.mark.parametrize("name", PAGES + ADMIN_PAGES)
def test_page_renders_without_data(name):
    _run(name, empty=True)


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.parametrize("name", CLIENT_PAGES)
def test_client_pages_render(name, empty):
    at = _run(name, empty=empty, role="client")
    assert at.title and at.title[0].value


def test_client_gets_a_telegram_link_code():
    """The button once shared its key with the stored code: StreamlitWidgetAlreadyInstantiatedError on click."""
    at = _run("client_views.my_account", role="client")
    at.button(key="tg_code_btn").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(c.value == "/start t_demo123" for c in at.code)
    assert at.get("image") and any("Scan it with your phone" in c.value for c in at.caption)  # the QR code


@pytest.mark.usefixtures("ai_trading")  # the dormant AI controls (retired, FR-44)
def test_accounts_are_changed_in_a_manage_dialog():
    """Each account row has Edit: a pop-up with status, risk, live trading and AI pairs (2026-11-01)."""
    def page() -> None:
        import streamlit as st

        from dashboard import admin_views, client
        from dashboard.demo import DemoApi

        if "api" not in st.session_state:
            st.session_state["api"] = DemoApi()
        client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
        st.session_state["token"], st.session_state["role"] = "demo", "admin"
        admin_views.accounts()

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert {b.key for b in at.button} >= {"amanage_1", "amanage_2", "amanage_3"}
    assert [c.key for c in at.checkbox] == ["live_def_unset"]  # no account controls until a dialog opens
    at.button(key="amanage_3").click().run()  # Bob's demo: pending, live not allowed yet
    assert not at.exception, [e.value for e in at.exception]
    assert at.button(key="aact_3").label == "Activate"
    assert at.button(key="alive_3").label == "Allow live trading" and at.button(key="alive_3").disabled
    at.checkbox(key="alive_sure_3").check().run()
    assert not at.button(key="alive_3").disabled
    at.button(key="alive_3").click().run()
    api = at.session_state["api"]
    assert ("/admin/accounts/3", {"allow_live": True}) in api.posted
    assert "manage_account" not in at.session_state  # saved: the dialog closed
    at.button(key="amanage_2").click().run()
    at.multiselect(key="apairs_2").set_value(["USDJPY"])
    at.checkbox(key="aevery_2").uncheck().run()
    at.button(key="apsave_2").click().run()
    assert ("/admin/accounts/2", {"ai_symbols": ["USDJPY"]}) in api.posted


@pytest.mark.usefixtures("ai_trading")  # the dormant AI controls (retired, FR-44)
def test_clients_get_their_own_ai_scanner_but_not_the_owner_controls():
    """Owner decision 2026-10-31: clients switch the AI scanner for their own account; strategies stay the owner's."""
    at = _run("live", role="client")
    assert [t.label for t in at.tabs] == ["Positions", "Market watch", "AI scanner", "Calendar"]
    assert at.button(key="ai_switch") and not at.toggle  # their AI switch; no strategy switches


def test_admin_pages_show_users_accounts_and_invites():
    at = _run("admin_views.users")
    assert any("cy@example.com" in d.value["email"].tolist() for d in at.dataframe)
    at = _run("admin_views.accounts")
    assert any("waiting for activation" in i.value for i in at.info)


def _login_screen(state: dict, invite: str | None) -> None:
    import streamlit as st

    from dashboard import client, login
    from dashboard.demo import DemoApi

    client.Api.from_session = classmethod(lambda cls: DemoApi())
    for k, v in state.items():
        st.session_state.setdefault(k, v)
    if invite:
        st.query_params["invite"] = invite
    login.show()


@pytest.mark.parametrize("state,invite,first_label", [
    ({}, None, "Email or username"),
    ({"mfa": {"token": "t", "enroll": False, "name": "owner"}}, None, "6-digit code from your authenticator app"),
    ({"mfa": {"token": "t", "enroll": True, "name": "owner"}}, None, "6-digit code"),
    ({}, "i_demo", "Password (at least 10 characters)"),
])
def test_login_screens(state, invite, first_label):
    at = AppTest.from_function(_login_screen, args=(state, invite), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.text_input[0].label == first_label


def test_enrolment_shows_the_recovery_codes_once_then_logs_in():
    state = {"mfa": {"token": "t", "enroll": True, "name": "owner"}}
    at = AppTest.from_function(_login_screen, args=(state, None), default_timeout=30)
    at.run()
    at.text_input[0].input("123456")
    at.button[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert "a1b2c-3d4e0" in at.code[0].value and "token" not in at.session_state
    at.checkbox(key="codes_saved").check().run()
    at.button[-1].click().run()
    assert at.session_state["token"] == "demo" and "recovery_codes" not in at.session_state


@pytest.mark.usefixtures("ai_trading")  # the dormant AI controls (retired, FR-44)
def test_live_shows_kpis_tabs_and_the_ai_switch():
    at = _run("live")
    labels = [m.label for m in at.metric]
    assert {"Mode", "Equity · USD", "Today · bot trades", "Open trades", "Trades today"} <= set(labels)
    assert next(m for m in at.metric if m.label == "Mode").value == "AUTO"
    assert at.tabs and [t.label for t in at.tabs][:4] == ["Positions", "Market watch", "AI scanner", "Calendar"]
    assert at.button(key="ai_switch").label == "Turn off"  # the scanner is on in the demo state


@pytest.mark.usefixtures("ai_trading")  # the dormant AI controls (retired, FR-44)
def test_ai_switch_sends_one_command_only_when_clicked():
    """The Live panel refreshes every 2 s: the AI scanner must never be switched by a rerun, only by a click."""

    def page() -> None:
        import streamlit as st

        from dashboard import client, views
        from dashboard.demo import DemoApi

        if "api" not in st.session_state:
            st.session_state["api"] = DemoApi()
        client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
        st.session_state["token"] = "demo"
        views.live()

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    at.run()
    api = at.session_state["api"]
    assert not [p for p in api.posted if p[0] == "/ai-scanner"]
    at.button(key="ai_switch").click().run()
    assert [p for p in api.posted if p[0] == "/ai-scanner"] == [("/ai-scanner", {"enabled": False})]


def test_trade_detail_of_a_closed_and_an_open_trade():
    def detail(trade_id: int) -> None:
        from dashboard import views
        from dashboard.demo import DemoApi

        views.trade_detail(DemoApi(), trade_id)

    for trade_id in (1, 5):  # 5 is still open: no close time, no result
        at = AppTest.from_function(detail, args=(trade_id,), default_timeout=30)
        at.run()
        assert not at.exception, [e.value for e in at.exception]
        assert {m.label for m in at.metric} >= {"Result", "Profit"}


def test_login_page_and_the_shell():
    at = AppTest.from_file("../dashboard/app.py", default_timeout=30)
    at.run()
    assert not at.exception
    assert at.text_input[0].label == "Email or username" and at.button  # the login form (form submit button)


@pytest.mark.usefixtures("ai_trading")  # the dormant AI controls (retired, FR-44)
def test_live_ai_tab_shows_the_ai_scorecard():
    at = _run("live")
    frames = [d.value for d in at.dataframe]
    assert any("grade" in f.columns and "total_r" in f.columns for f in frames)


def test_a_refused_session_returns_to_the_login_with_the_reason():
    """A suspended user's next call (even from the 2 s Live refresh) ends the session and keeps the reason for the
    login page."""

    def page() -> None:
        import httpx
        import streamlit as st

        from dashboard.client import Api, ApiError

        real = httpx.request
        httpx.request = lambda *a, **k: httpx.Response(401, json={"detail": "your access is suspended"})
        st.session_state["token"] = "t"
        try:
            Api("http://api", "t").get("/status")
        except ApiError as e:
            st.write(str(e))
        finally:
            httpx.request = real

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert at.session_state["login_error"] == "your access is suspended" and "token" not in at.session_state



# --------------------------------------------------------------------------- FR-39 / FR-40 pages


def test_overview_shows_every_account_and_view_opens_it():
    at = _run("admin_views.overview")
    assert {m.label for m in at.metric} >= {"Accounts", "Bots online", "Live (real money)", "Waiting for a Yes/No"}
    assert next(m for m in at.metric if m.label == "Live (real money)").value == "1"
    assert {b.key for b in at.button} >= {"ov_1", "ov_2", "ov_3"}
    at.button(key="ov_2").click().run()
    assert at.session_state["goto"] == {"page": "live", "account": 2}


def test_instruments_page_offers_pairs_and_sets_caps_in_one_save():
    """One row per pair: tick Offer, set the spread cap, Save changes (2026-11-01: the old cards were missed)."""
    def page() -> None:
        import streamlit as st

        from dashboard import admin_views, client
        from dashboard.demo import DemoApi

        if "api" not in st.session_state:
            st.session_state["api"] = DemoApi()
        client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
        st.session_state["token"], st.session_state["role"] = "demo", "admin"
        admin_views.instruments()

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.button(key="inst_save").disabled  # nothing changed yet
    assert at.checkbox(key="offer_EURUSD").value and not at.checkbox(key="offer_XAGUSD").value
    assert not [c for c in at.checkbox if "BTC" in str(c.key)]  # FR-42: crypto is not listed
    at.checkbox(key="offer_XAGUSD").check().run()
    assert any("XAGUSD" in w.value and "blocked" in w.value for w in at.warning)  # offered without a cap
    at.number_input(key="cap_XAGUSD").set_value(250.0).run()
    assert not any("XAGUSD" in w.value for w in at.warning)
    at.button(key="inst_save").click().run()
    api = at.session_state["api"]
    assert ("/admin/instruments", {"symbols": ["XAUUSD", "EURUSD", "USDJPY", "XAGUSD"]}) in api.posted
    saved = [b for p, b in api.posted if p == "/configs/risk"]
    assert saved and saved[0]["data"]["symbols"]["XAGUSD"]["max_spread_points"] == 250.0


def test_market_watch_points_the_administrator_to_instruments_when_nothing_is_offered():
    def page() -> None:
        import streamlit as st

        from dashboard import client, views
        from dashboard.demo import DemoApi

        class Empty(DemoApi):
            def get(self, path, **params):
                out = super().get(path, **params)
                if path == "/status" and out.get("state"):
                    out["state"]["instruments"] = {"offered": [], "ai": []}  # a client account, nothing offered
                return out

        client.Api.from_session = classmethod(lambda cls: Empty())
        st.session_state["token"], st.session_state["role"] = "demo", "admin"
        views._market_watch(Empty(), Empty().get("/status")["state"])

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("No pair is offered" in i.value for i in at.info)
    at.button(key="mw_go_inst").click().run()
    assert at.session_state["goto"] == {"page": "instruments"}


@pytest.mark.usefixtures("ai_trading")  # the dormant AI controls (retired, FR-44)
def test_client_settings_choose_ai_pairs_within_the_offered_list():
    def page() -> None:
        import streamlit as st

        from dashboard import client, client_views
        from dashboard.demo import DemoApi

        if "api" not in st.session_state:
            st.session_state["api"] = DemoApi(role="client")
        client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
        st.session_state["token"], st.session_state["role"] = "demo", "client"
        client_views.my_account()

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert [t.label for t in at.tabs][:4] == ["Trading", "MT5 account", "Telegram", "Security"]
    assert at.multiselect(key="cpairs_2").options == ["XAUUSD", "EURUSD", "USDJPY"]
    at.multiselect(key="cpairs_2").set_value(["USDJPY"]).run()
    at.button(key="cpsave_2").click().run()
    assert ("/accounts/2", {"ai_symbols": ["USDJPY"]}) in at.session_state["api"].posted


def test_strategies_page_is_the_administrators_own_bot():
    at = _run("strategies")
    assert at.title[0].value == "Strategies" and not at.exception


def test_accounts_page_sets_the_default_risk_for_live_client_accounts():
    def page() -> None:
        import streamlit as st

        from dashboard import admin_views, client
        from dashboard.demo import DemoApi

        if "api" not in st.session_state:
            st.session_state["api"] = DemoApi()
        client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
        st.session_state["token"], st.session_state["role"] = "demo", "admin"
        admin_views.accounts()

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    at.checkbox(key="live_def_unset").uncheck().run()
    at.number_input(key="live_def_pct").set_value(0.25).run()
    at.button(key="live_def_save").click().run()
    saved = [b for p, b in at.session_state["api"].posted if p == "/configs/risk"]
    assert saved and saved[0]["data"]["live_default_risk_pct"] == 0.25


def _instruments_page() -> None:
    import streamlit as st

    from dashboard import admin_views, client
    from dashboard.demo import DemoApi

    if "api" not in st.session_state:
        st.session_state["api"] = DemoApi()
    client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
    st.session_state["token"], st.session_state["role"] = "demo", "admin"
    admin_views.instruments()


@pytest.mark.usefixtures("ai_trading")  # the dormant AI controls (retired, FR-44)
def test_instruments_page_sets_how_often_the_bot_trades():
    """FR-41: the trade limits card shows today's values and saves them as one risk config version."""
    at = AppTest.from_function(_instruments_page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.number_input(key="tf_rules_day").value == 1 and at.number_input(key="tf_ai_scan").value == 1
    assert at.multiselect(key="tf_sessions").value == ["London", "New York"]
    at.number_input(key="tf_ai_day").set_value(3).run()
    at.number_input(key="tf_per_pair").set_value(2).run()
    at.multiselect(key="tf_grades").select("weak").run()
    at.button(key="tf_save").click().run()
    (saved,) = [b for p, b in at.session_state["api"].posted if p == "/configs/risk"]
    data = saved["data"]
    assert data["ai"]["max_trades_per_symbol_per_day"] == 3 and data["ai"]["auto_grades"][-1] == "weak"
    assert data["limits"]["max_open_trades_per_symbol"] == 2 and data["max_trades_per_symbol_per_day"] == 1
    assert data["ai"]["auto_symbols"] == ["USDJPY", "XAUUSD"]  # kept
    assert "tf_c_from" not in [n.key for n in at.number_input]  # FR-42: no crypto scan hours
    assert "trade limits" in saved["comment"]


@pytest.mark.usefixtures("ai_trading")  # the dormant AI controls (retired, FR-44)
def test_instruments_page_picks_the_pairs_the_ai_trades_by_itself():
    at = AppTest.from_function(_instruments_page, default_timeout=30)
    at.run()
    assert at.checkbox(key="aiauto_XAUUSD").value and not at.checkbox(key="aiauto_EURUSD").value
    at.checkbox(key="aiauto_EURUSD").check().run()
    assert not at.button(key="inst_save").disabled
    at.button(key="inst_save").click().run()
    (saved,) = [b for p, b in at.session_state["api"].posted if p == "/configs/risk"]
    assert saved["data"]["ai"]["auto_symbols"] == ["EURUSD", "USDJPY", "XAUUSD"]
    assert "AI trades by itself: EURUSD, USDJPY, XAUUSD" in saved["comment"]



def test_scalping_button_asks_to_confirm_and_posts_once():
    """FR-43: the administrator's On/Off button posts only after Confirm, and a rerun never sends it again; the card
    shows the lab's result. Client accounts have no Strategies page."""

    def page() -> None:
        import streamlit as st

        from dashboard import client, views
        from dashboard.demo import DemoApi

        if "api" not in st.session_state:
            st.session_state["api"] = DemoApi()
        client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
        st.session_state["token"] = "demo"
        st.session_state["role"] = "admin"
        views.strategies()

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    api = at.session_state["api"]
    assert at.button(key="scalp_switch").label == "Turn scalping off"  # on in the demo
    assert any("lab: FAILED the holdout" in m.value for m in at.markdown)
    at.button(key="scalp_switch").click().run()
    assert not [p for p, _ in api.posted if p == "/scalping"]  # Confirm first
    at.button(key="scalp_confirm_yes").click().run()
    assert [j for p, j in api.posted if p == "/scalping"] == [{"enabled": False}]
    at.run()
    assert len([p for p, _ in api.posted if p == "/scalping"]) == 1
    assert "views.strategies" not in str(CLIENT_PAGES)


# --------------------------------------------------------------------------- AI trading retired (FR-44)


def test_with_ai_trading_retired_the_pages_have_no_ai_controls():
    """Owner decision 2026-11-03: the Live page says AI trading is retired and has no AI switch or tab; the client's
    Settings have no AI scanner or AI pairs; Instruments has no By-itself ticks or AI limits, and saving the trade
    limits keeps the (unused) AI block as it was."""
    at = _run("live")
    assert [t.label for t in at.tabs][:3] == ["Positions", "Market watch", "Calendar"]
    assert "AI scanner" not in [t.label for t in at.tabs]
    assert not [b for b in at.button if b.key == "ai_switch"]
    assert any("AI trading retired" in m.value for m in at.markdown)

    def client_page() -> None:
        import streamlit as st

        from dashboard import client, client_views
        from dashboard.demo import DemoApi

        if "api" not in st.session_state:
            st.session_state["api"] = DemoApi(role="client")
        client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
        st.session_state["token"], st.session_state["role"] = "demo", "client"
        client_views.my_account()

    at = AppTest.from_function(client_page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert not [b for b in at.button if b.key.startswith("cai_")]
    assert not [m for m in at.multiselect if m.key.startswith("cpairs_")]
    assert any("AI trading is retired" in c.value for c in at.caption)

    at = AppTest.from_function(_instruments_page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert not [c for c in at.checkbox if c.key.startswith("aiauto_")]
    assert not [n for n in at.number_input if n.key.startswith("tf_ai_")]
    assert not [m for m in at.multiselect if m.key in ("tf_grades", "tf_sessions")]
    at.number_input(key="tf_rules_day").set_value(2).run()
    assert at.selectbox(key="tf_scope").value == "pair"  # FR-46: today's shared count per pair
    at.selectbox(key="tf_scope").select("strategy_pair").run()
    at.button(key="tf_save").click().run()
    (saved,) = [b for p, b in at.session_state["api"].posted if p == "/configs/risk"]
    assert saved["data"]["max_trades_per_symbol_per_day"] == 2
    assert saved["data"]["trades_per_day_scope"] == "strategy_pair"
    assert saved["data"]["ai"]["auto_symbols"] == ["USDJPY", "XAUUSD"]  # kept as it was


def test_strategies_page_shows_the_lab_verdicts():
    """FR-45: the monitor has the lab column, from GET /lab."""
    at = _run("strategies")
    (df,) = [d.value for d in at.dataframe if "lab" in d.value.columns]
    assert "✅ holds up · 109 trades +5.8R" in set(df["lab"])
    assert any("held up in testing" in c.value for c in at.caption)
