"""Owner dashboard (Streamlit, FR-19 to FR-23). Talks only to the API; login required even locally.

    streamlit run dashboard/app.py        (Docker: http://127.0.0.1:8501)
"""

from __future__ import annotations

import streamlit as st

from dashboard import views
from dashboard.client import Api, ApiError

st.set_page_config(page_title="MT5 bot", page_icon="📈", layout="wide")


def login() -> None:
    st.title("MT5 bot")
    with st.form("login"):
        user = st.text_input("Username", value="owner")
        pw = st.text_input("Password", type="password")
        if st.form_submit_button("Log in", type="primary"):
            try:
                st.session_state["token"] = Api.from_session().login(user, pw)
                st.rerun()
            except ApiError as e:
                st.error(str(e))


if not st.session_state.get("token"):
    login()
    st.stop()

with st.sidebar:
    if st.button("Log out"):
        st.session_state.pop("token", None)
        st.rerun()

nav = st.navigation([
    st.Page(views.live, title="Live", icon=":material/monitoring:", default=True),
    st.Page(views.analytics, title="Analytics", icon=":material/insights:"),
    st.Page(views.journal, title="Journal", icon=":material/menu_book:"),
    st.Page(views.signals, title="Signals", icon=":material/notifications_active:"),
    st.Page(views.errors, title="Errors & modes", icon=":material/report:"),
    st.Page(views.settings, title="Settings", icon=":material/tune:"),
    st.Page(views.backtest_vs_live, title="Backtest vs live", icon=":material/compare_arrows:"),
])
nav.run()
