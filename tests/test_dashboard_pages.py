"""Every dashboard page renders (no exception) on canned API data (dashboard/demo.py), with data and when empty:
the Neketrader look must never cost a working page (the Journal once crashed on an open trade's NaN close time)."""

import pytest
from streamlit.testing.v1 import AppTest

PAGES = ["live", "analytics", "journal", "signals", "errors", "settings", "backtest_vs_live"]


def _page(name: str, empty: bool) -> None:
    import streamlit as st

    from dashboard import client, views
    from dashboard.demo import DemoApi

    api = DemoApi(empty=empty)
    client.Api.from_session = classmethod(lambda cls: api)
    st.session_state["token"] = "demo"
    getattr(views, name)()


def _run(name: str, empty: bool = False) -> AppTest:
    at = AppTest.from_function(_page, args=(name, empty), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


@pytest.mark.parametrize("name", PAGES)
def test_page_renders_with_data(name):
    at = _run(name)
    assert at.title and at.title[0].value


@pytest.mark.parametrize("name", PAGES)
def test_page_renders_without_data(name):
    _run(name, empty=True)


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
    assert at.text_input[0].label == "Username" and at.button  # the login form (form submit button)


def test_live_ai_tab_shows_the_ai_scorecard():
    at = _run("live")
    frames = [d.value for d in at.dataframe]
    assert any("grade" in f.columns and "total_r" in f.columns for f in frames)
