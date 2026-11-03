"""Neketrader dashboard (Streamlit, FR-19 to FR-23, FR-28, FR-29). Talks only to the API; login (password and
2FA) required even locally.

    streamlit run dashboard/app.py        (Docker: http://127.0.0.1:8501)
    streamlit run dashboard/demo_app.py   (canned data, no API or login: to look at the design)

The administrator (FR-40) gets an Overview of every account, the per-account Trading pages (Live, Signals, Journal,
Analytics: the only place with the account picker, and a banner while viewing a client's account), Strategies (their
own bot: strategy monitor and switches, backtest vs live, settings) and Administration (users, accounts,
instruments, errors & audit). Clients get their own account's Trading pages, Analytics and Settings. The look (light
and dark, following the computer) is in .streamlit/config.toml and dashboard/ui.py.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from bot.analysis import ai_trading
from dashboard import admin_views, client_views, login, ui, views
from dashboard.client import Api, ApiError

STATIC = Path(__file__).resolve().parent / "static"
LOGO, MARK = str(STATIC / "logo.svg"), str(STATIC / "mark.svg")
SESSION_KEYS = ("token", "me", "role", "account_id", "mfa", "enrol", "recovery_warning", "account_pick", "goto")
PER_ACCOUNT = {"Live", "Signals", "Journal", "Analytics"}  # administrator pages that follow the account picker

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
            "ai": bool(state.get("ai_auto")), "waiting": state.get("pending_approvals") or 0}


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
    who = a.get("user_email") or ("administrator" if a.get("user_id") is None else "")
    name = ui.account_label(a)
    return f"#{a['id']} {name}" + (f" · {who}" if who and who != name else "")


def _pick_account(me: dict) -> None:
    """Sidebar account picker: the administrator may look at any account (default their own account 1, no
    ?account), a client at any of their own."""
    accts = me.get("accounts") or []
    admin = me.get("role") == "admin"
    if admin:
        ids = [None] + [a["id"] for a in accts if a["id"] != 1]
        labels = {None: "#1 your bot (administrator)", **{a["id"]: _account_label(a) for a in accts}}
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
    live_page = st.Page(views.live, title="Live", icon=":material/monitoring:")
    instruments_page = st.Page(admin_views.instruments, title="Instruments", icon=":material/currency_exchange:")
    nav = st.navigation({
        "": [st.Page(admin_views.overview, title="Overview", icon=":material/dashboard:", default=True)],
        "Trading": [live_page,
                    st.Page(views.signals, title="Signals", icon=":material/notifications_active:"),
                    st.Page(views.journal, title="Journal", icon=":material/menu_book:"),
                    st.Page(views.analytics, title="Analytics", icon=":material/insights:")],
        "Strategies": [st.Page(views.strategies, title="Strategies", icon=":material/rule:"),
                       st.Page(views.backtest_vs_live, title="Backtest vs live", icon=":material/compare_arrows:"),
                       st.Page(views.settings, title="Settings", icon=":material/tune:")],
        "Administration": [st.Page(admin_views.users, title="Users", icon=":material/group:"),
                           st.Page(admin_views.accounts, title="Accounts", icon=":material/account_balance:"),
                           instruments_page,
                           st.Page(views.errors, title="Errors & audit", icon=":material/report:")],
    })
    if goto := st.session_state.pop("goto", None):  # Overview → View (an account's Live), or → Instruments
        if "account" in goto:
            st.session_state["account_id"] = st.session_state["account_pick"] = goto["account"]
        st.switch_page(instruments_page if goto.get("page") == "instruments" else live_page)
elif has_account:
    nav = st.navigation({
        "Trading": [st.Page(views.live, title="Live", icon=":material/monitoring:", default=True),
                    st.Page(views.signals, title="Signals", icon=":material/notifications_active:"),
                    st.Page(views.journal, title="Journal", icon=":material/menu_book:"),
                    st.Page(views.analytics, title="Analytics", icon=":material/insights:")],
        "Account": [st.Page(client_views.my_account, title="Settings", icon=":material/settings:")],
    })
else:  # a new client: connect an MT5 account first
    nav = st.navigation([st.Page(client_views.my_account, title="Settings", icon=":material/settings:",
                                 default=True)])
per_account = role != "admin" or nav.title in PER_ACCOUNT

with st.sidebar:
    ui.badges([("Administrator" if role == "admin" else "Client", "blue" if role == "admin" else "green",
                ":material/shield_person:" if role == "admin" else ":material/person:")])
    if per_account:
        _pick_account(me)
    api = Api.from_session()
    s = _sidebar_status(api, (api.base, api.token, api.account)) if per_account and (role == "admin" or has_account) \
        else {}
    st.divider()
    if s:
        acc = s["account"]
        items = [(f"{views.MODE_LABEL.get(s['mode'], s['mode']).upper()}", ui.mode_tone(s["mode"]),
                  ui.MODE_ICON.get(s["mode"])),
                 ("online" if s["online"] else "OFFLINE", "green" if s["online"] else "red")]
        if s["ai"] and ai_trading():
            items.append(("AI scanner", "violet", ":material/psychology:"))
        if s["waiting"]:
            items.append((f"{s['waiting']} waiting for Yes/No", "orange", ":material/pending_actions:"))
        ui.badges(items)
        if acc:
            st.caption(f"{acc.get('login')} · {acc.get('server', '')} · {acc.get('trade_mode', '')}  \n"
                       f"equity {acc.get('equity', 0):,.2f} {acc.get('currency', '')}")
    if st.session_state.get("demo"):
        ui.badges([("DEMO DATA", "orange", ":material/science:")])
    left = st.session_state.get("recovery_warning")
    if left is not None:
        st.warning(f"You logged in with a recovery code: {left} left.", icon=":material/key:")
    st.caption("Administrator" if role == "admin" else me.get("name", ""))
    if st.button("Log out", type="tertiary", icon=":material/logout:"):
        for k in SESSION_KEYS:
            st.session_state.pop(k, None)
        st.rerun()

if role == "admin" and per_account and st.session_state.get("account_id"):  # looking at a client's account
    a = next((x for x in me.get("accounts") or [] if x["id"] == st.session_state["account_id"]), None)
    if a:
        live = a.get("trade_mode") not in (None, "demo")
        st.warning(f"Viewing client account {_account_label(a)}" + (" · LIVE, real money" if live else "")
                   + ". Actions here go to that account's bot.", icon=":material/visibility:")

nav.run()
