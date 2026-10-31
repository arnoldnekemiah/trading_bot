"""Every dashboard page renders (no exception) on canned API data (dashboard/demo.py), with data and when empty:
the Neketrader look must never cost a working page (the Journal once crashed on an open trade's NaN close time)."""

import pytest
from streamlit.testing.v1 import AppTest

PAGES = ["live", "analytics", "journal", "signals", "errors", "settings", "backtest_vs_live"]
ADMIN_PAGES = ["admin_views.users", "admin_views.accounts"]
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


def test_live_trading_switch_needs_a_confirmation():
    at = _run("admin_views.accounts")
    at.selectbox(key="acct_pick").set_value(2).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.button(key="alive_2").label == "Allow live trading" and at.button(key="alive_2").disabled
    at.checkbox(key="alive_sure_2").check().run()
    assert not at.button(key="alive_2").disabled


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


def test_live_shows_kpis_tabs_and_the_ai_switch():
    at = _run("live")
    labels = [m.label for m in at.metric]
    assert {"Mode", "Equity · USD", "Today · bot trades", "Open trades", "Trades today"} <= set(labels)
    assert next(m for m in at.metric if m.label == "Mode").value == "AUTO"
    assert at.tabs and [t.label for t in at.tabs][:5] == ["Positions", "Market watch", "Strategy monitor",
                                                          "AI scanner", "Calendar"]
    assert at.button(key="ai_switch").label == "Turn off"  # the scanner is on in the demo state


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
