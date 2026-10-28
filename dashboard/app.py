"""Neketrader owner dashboard (Streamlit, FR-19 to FR-23). Talks only to the API; login required even locally.

    streamlit run dashboard/app.py        (Docker: http://127.0.0.1:8501)
    streamlit run dashboard/demo_app.py   (canned data, no API or login: to look at the design)

The look (light and dark, following the computer) is in .streamlit/config.toml and dashboard/ui.py.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from dashboard import ui, views
from dashboard.client import Api, ApiError

STATIC = Path(__file__).resolve().parent / "static"
LOGO, MARK = str(STATIC / "logo.svg"), str(STATIC / "mark.svg")

st.set_page_config(page_title="Neketrader", page_icon=MARK, layout="wide")
ui.inject_css()
st.logo(LOGO, icon_image=MARK, size="large")


def login() -> None:
    _, mid, _ = st.columns([1, 1.1, 1])
    with mid:
        st.space("large")
        st.image(LOGO, width=260)
        st.html('<div class="nk-sub" style="margin-top:.4rem">Owner dashboard · trading bot control room</div>')
        with st.container(border=True), st.form("login", border=False):
            user = st.text_input("Username", value="owner")
            pw = st.text_input("Password", type="password")
            if st.form_submit_button("Log in", type="primary", icon=":material/login:", width="stretch"):
                try:
                    st.session_state["token"] = Api.from_session().login(user, pw)
                    st.rerun()
                except ApiError as e:
                    st.error(str(e), icon=":material/lock:")
        st.caption("Password from OWNER_PASSWORD in .env. Every action here is audited.")


@st.cache_data(ttl=5, show_spinner=False)
def _sidebar_status(_api: Api, key: tuple) -> dict:
    try:
        s = _api.get("/status") or {}
    except ApiError:
        return {}
    state = s.get("state") or {}
    return {"mode": s.get("mode", "off"), "online": s.get("online"), "account": state.get("account") or {},
            "ai": bool(state.get("ai_auto"))}


if not st.session_state.get("token"):
    login()
    st.stop()

nav = st.navigation({
    "Trading": [st.Page(views.live, title="Live", icon=":material/monitoring:", default=True),
                st.Page(views.signals, title="Signals", icon=":material/notifications_active:"),
                st.Page(views.journal, title="Journal", icon=":material/menu_book:")],
    "Performance": [st.Page(views.analytics, title="Analytics", icon=":material/insights:"),
                    st.Page(views.backtest_vs_live, title="Backtest vs live", icon=":material/compare_arrows:")],
    "System": [st.Page(views.errors, title="Errors & modes", icon=":material/report:"),
               st.Page(views.settings, title="Settings", icon=":material/tune:")],
})

with st.sidebar:
    api = Api.from_session()
    s = _sidebar_status(api, (api.base, api.token))
    st.divider()
    if s:
        acc = s["account"]
        items = [(f"{views.MODE_LABEL.get(s['mode'], s['mode']).upper()}", ui.mode_tone(s["mode"]),
                  ui.MODE_ICON.get(s["mode"])),
                 ("online" if s["online"] else "OFFLINE", "green" if s["online"] else "red")]
        if s["ai"]:
            items.append(("AI scanner", "violet", ":material/psychology:"))
        ui.badges(items)
        if acc:
            st.caption(f"{acc.get('login')} · {acc.get('server', '')} · {acc.get('trade_mode', '')}  \n"
                       f"equity {acc.get('equity', 0):,.2f} {acc.get('currency', '')}")
    if st.session_state.get("demo"):
        ui.badges([("DEMO DATA", "orange", ":material/science:")])
    if st.button("Log out", type="tertiary", icon=":material/logout:"):
        st.session_state.pop("token", None)
        st.rerun()

nav.run()
