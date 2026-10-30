"""Neketrader dashboard (Streamlit, FR-19 to FR-23, FR-28, FR-29). Talks only to the API; login (password and
2FA) required even locally.

    streamlit run dashboard/app.py        (Docker: http://127.0.0.1:8501)
    streamlit run dashboard/demo_app.py   (canned data, no API or login: to look at the design)

Admins (the owner) see every page, the Admin section (users, accounts) and an account picker; clients see their own
account's Live, Signals, Journal, Analytics and My account. The look (light and dark, following the computer) is in
.streamlit/config.toml and dashboard/ui.py.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from dashboard import admin_views, client_views, login, ui, views
from dashboard.client import Api, ApiError

STATIC = Path(__file__).resolve().parent / "static"
LOGO, MARK = str(STATIC / "logo.svg"), str(STATIC / "mark.svg")
SESSION_KEYS = ("token", "me", "role", "account_id", "mfa", "enrol", "recovery_warning")

st.set_page_config(page_title="Neketrader", page_icon=MARK, layout="wide")
ui.inject_css()
st.logo(LOGO, icon_image=MARK, size="large")


@st.cache_data(ttl=5, show_spinner=False)
def _sidebar_status(_api: Api, key: tuple) -> dict:
    try:
        s = _api.get("/status") or {}
    except ApiError:
        return {}
    state = s.get("state") or {}
    return {"mode": s.get("mode", "off"), "online": s.get("online"), "account": state.get("account") or {},
            "ai": bool(state.get("ai_auto"))}


def _me() -> dict | None:
    """Who is logged in (role, accounts), read once per page load."""
    try:
        me = Api(Api.from_session().base, st.session_state.get("token")).get("/me")
    except ApiError as e:
        st.session_state.pop("token", None)
        st.session_state.setdefault("login_error", str(e))
        return None
    st.session_state["role"] = me.get("role", "client")
    return me


def _account_label(a: dict) -> str:
    who = a.get("user_email") or ("owner" if a.get("user_id") is None else "")
    return f"#{a['id']} {a['label']}" + (f" · {who}" if who and who != a["label"] else "")


def _pick_account(me: dict) -> None:
    """Sidebar account picker: an admin may look at any account (default the owner's account 1, no ?account), a
    client at any of their own."""
    accts = me.get("accounts") or []
    admin = me.get("role") == "admin"
    if admin:
        ids = [None] + [a["id"] for a in accts if a["id"] != 1]
        labels = {None: "#1 owner (your bot)", **{a["id"]: _account_label(a) for a in accts}}
    else:
        ids = [a["id"] for a in accts]
        labels = {a["id"]: _account_label(a) for a in accts}
    if not ids:
        st.session_state.pop("account_id", None)
        return
    current = st.session_state.get("account_id")
    if current not in ids:
        current = ids[0]
    if len(ids) > 1:
        current = st.selectbox("Account", ids, index=ids.index(current), format_func=lambda i: labels[i],
                               key="account_pick")
    st.session_state["account_id"] = current


def _login_page() -> None:
    if err := st.session_state.pop("login_error", None):  # why the last session ended (suspended, expired...)
        st.warning(err, icon=":material/lock:")
    login.show()


if not st.session_state.get("token"):
    # the only page while logged out: no links to the other pages in the sidebar
    st.navigation([st.Page(_login_page, title="Log in", default=True)], position="hidden").run()
    st.stop()

me = st.session_state.get("me") if st.session_state.get("demo") else _me()
if me is None:
    st.rerun()
role = me.get("role", "client")
has_account = bool(me.get("accounts"))

if role == "admin":
    nav = st.navigation({
        "Trading": [st.Page(views.live, title="Live", icon=":material/monitoring:", default=True),
                    st.Page(views.signals, title="Signals", icon=":material/notifications_active:"),
                    st.Page(views.journal, title="Journal", icon=":material/menu_book:")],
        "Performance": [st.Page(views.analytics, title="Analytics", icon=":material/insights:"),
                        st.Page(views.backtest_vs_live, title="Backtest vs live", icon=":material/compare_arrows:")],
        "Admin": [st.Page(admin_views.users, title="Users", icon=":material/group:"),
                  st.Page(admin_views.accounts, title="Accounts", icon=":material/account_balance:")],
        "System": [st.Page(views.errors, title="Errors & modes", icon=":material/report:"),
                   st.Page(views.settings, title="Settings", icon=":material/tune:")],
    })
elif has_account:
    nav = st.navigation({
        "Trading": [st.Page(views.live, title="Live", icon=":material/monitoring:", default=True),
                    st.Page(views.signals, title="Signals", icon=":material/notifications_active:"),
                    st.Page(views.journal, title="Journal", icon=":material/menu_book:")],
        "Performance": [st.Page(views.analytics, title="Analytics", icon=":material/insights:")],
        "Account": [st.Page(client_views.my_account, title="My account", icon=":material/person:")],
    })
else:  # a new client: connect an MT5 account first
    nav = st.navigation([st.Page(client_views.my_account, title="My account", icon=":material/person:",
                                 default=True)])

with st.sidebar:
    _pick_account(me)
    api = Api.from_session()
    s = _sidebar_status(api, (api.base, api.token, api.account)) if role == "admin" or has_account else {}
    st.divider()
    if s:
        acc = s["account"]
        items = [(f"{views.MODE_LABEL.get(s['mode'], s['mode']).upper()}", ui.mode_tone(s["mode"]),
                  ui.MODE_ICON.get(s["mode"])),
                 ("online" if s["online"] else "OFFLINE", "green" if s["online"] else "red")]
        if s["ai"] and role == "admin":
            items.append(("AI scanner", "violet", ":material/psychology:"))
        ui.badges(items)
        if acc:
            st.caption(f"{acc.get('login')} · {acc.get('server', '')} · {acc.get('trade_mode', '')}  \n"
                       f"equity {acc.get('equity', 0):,.2f} {acc.get('currency', '')}")
    if st.session_state.get("demo"):
        ui.badges([("DEMO DATA", "orange", ":material/science:")])
    left = st.session_state.get("recovery_warning")
    if left is not None:
        st.warning(f"You logged in with a recovery code: {left} left.", icon=":material/key:")
    st.caption(me.get("name", ""))
    if st.button("Log out", type="tertiary", icon=":material/logout:"):
        for k in SESSION_KEYS:
            st.session_state.pop(k, None)
        st.rerun()

nav.run()
