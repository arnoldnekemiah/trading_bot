"""A client's own page (FR-29): their MT5 accounts (connect one, risk %, replace the password), Telegram and 2FA.
The MT5 password is sealed by the API at once; nothing here can show it again."""

from __future__ import annotations

import streamlit as st

from dashboard import fmt, ui
from dashboard.admin_views import ACCOUNT_TONE
from dashboard.views import MODE_LABEL, _api, _call

STATUS_TEXT = {"pending": "waiting for the owner to activate it", "active": "active",
               "suspended": "suspended by the owner"}


def _done(msg: str) -> None:
    st.session_state["client_note"] = msg
    st.session_state.pop("me", None)  # the sidebar re-reads the accounts
    st.rerun()


def _act(call, path: str, body: dict, msg: str) -> None:
    if _call(call, path, body) is not None:
        _done(msg)


def _account_card(api, a: dict, ceiling: float | None) -> None:
    with ui.card(f"#{a['id']} · {a['label']}"):
        ui.badges([(STATUS_TEXT.get(a["status"], a["status"]), ACCOUNT_TONE.get(a["status"], "gray")),
                   ("bot online" if a.get("online") else "bot offline", "green" if a.get("online") else "gray",
                    ":material/smart_toy:"),
                   (f"mode {MODE_LABEL.get(a.get('mode'), a.get('mode'))}", ui.mode_tone(a.get("mode")),
                    ui.MODE_ICON.get(a.get("mode")))])
        st.caption(f"MT5 {a.get('mt5_login')} on {a.get('mt5_server')} · equity "
                   f"{fmt.money(a.get('equity'), a.get('currency') or '')}")
        c = st.columns(2)
        with c[0]:
            use_default = st.checkbox(f"The owner's risk per trade ({ceiling:g}%)" if ceiling else
                                      "The owner's risk per trade", value=a.get("risk_pct") is None,
                                      key=f"cdef_{a['id']}")
            pct = st.number_input("My risk per trade %", min_value=0.01, max_value=float(ceiling or 100),
                                  value=float(a.get("risk_pct") or ceiling or 0.5), step=0.05, key=f"cpct_{a['id']}",
                                  disabled=use_default,
                                  help="How much of the account's equity one trade may lose at its stop loss. Never "
                                       "more than the owner's setting.")
            if st.button("Save risk", key=f"csave_{a['id']}", icon=":material/save:"):
                _act(api.patch, f"/accounts/{a['id']}", {"risk_pct": None if use_default else pct}, "Risk saved.")
        with c[1], st.form(f"pw_{a['id']}", border=False, clear_on_submit=True):
            pw = st.text_input("New MT5 password", type="password", help="After you changed it at Exness.")
            if st.form_submit_button("Replace MT5 password", icon=":material/key:") and pw:
                _act(api.post, f"/accounts/{a['id']}/password", {"password": pw}, "MT5 password replaced.")


def _connect_form(api) -> None:
    with ui.card("Connect an MT5 account"), st.form("connect", border=False, clear_on_submit=True):
        st.caption("Exness only for now; start with a demo account. Your MT5 password is encrypted at once so that "
                   "only the trading server can use it: nobody can read it back, not even here.")
        c = st.columns(2)
        label = c[0].text_input("Name for it", placeholder="e.g. My demo")
        login = c[1].text_input("MT5 login (account number)")
        server = c[0].text_input("Server", placeholder="e.g. Exness-MT5Trial9")
        pw = c[1].text_input("MT5 password", type="password")
        if st.form_submit_button("Connect", type="primary", icon=":material/link:"):
            if not (label and login.strip().isdigit() and server and pw):
                st.error("Fill in every field; the login is the account number.", icon=":material/error:")
            elif _call(api.post, "/accounts", {"label": label, "mt5_login": int(login.strip()), "mt5_server": server,
                                               "password": pw}):
                _done("Connected. The owner activates it; the bot then starts in Off.")


def _telegram(api, me: dict) -> None:
    with ui.card("Telegram"):
        linked = me.get("telegram_linked")
        ui.badges([("linked" if linked else "not linked", "green" if linked else "gray", ":material/send:")])
        bot = me.get("telegram_bot")
        st.caption("Alerts, trades and Yes/No approvals for your accounts, in Telegram"
                   + (f" (bot @{bot})." if bot else "."))
        # the button's key must differ from "tg_code": Streamlit refuses writes to a widget's own state key
        if st.button("Get a link code", key="tg_code_btn", icon=":material/qr_code:"):
            st.session_state["tg_code"] = _call(api.post, "/me/telegram-code")
        if code := st.session_state.get("tg_code"):
            if code.get("link"):
                if code.get("qr_svg"):
                    st.image(code["qr_svg"], width=200)
                    st.caption("Scan it with your phone's camera: Telegram opens the bot, then tap Start.")
                st.link_button("Open the bot in Telegram", code["link"], icon=":material/open_in_new:")
                st.markdown("Or send this message to the bot (valid 30 minutes):")
            else:
                st.warning("The bot's Telegram name is not known yet (the owner's Telegram service is not running "
                           "or TELEGRAM_BOT_USERNAME is not set): ask the owner for the bot's @name, then send it "
                           "this message (valid 30 minutes):", icon=":material/warning:")
            st.code(f"/start {code['code']}", language=None)
        if linked and st.button("Unlink Telegram", key="tg_unlink", type="tertiary", icon=":material/link_off:"):
            st.session_state.pop("tg_code", None)
            _act(api.post, "/me/telegram-unlink", {}, "Telegram unlinked.")


def my_account() -> None:
    api = _api()
    me = _call(api.get, "/me") or {}
    until = me.get("access_until")
    ui.header("My account", f"{me.get('name', '')} · access " +
              (f"until {fmt.local(until, False)[:10]}" if until else "without end date"),
              [("2FA on", "green", ":material/verified_user:")])
    if msg := st.session_state.pop("client_note", None):
        st.success(msg, icon=":material/check_circle:")
    accts = me.get("accounts") or []
    if not accts:
        st.info("Connect your Exness MT5 account below to start. The bot starts in Off; you choose Watch, Approve or "
                "Auto on the Live page once the owner has activated it.", icon=":material/info:")
    for a in accts:
        _account_card(api, a, me.get("risk_ceiling_pct"))
    left, right = st.columns([3, 2])
    with left:
        _connect_form(api)
    with right:
        _telegram(api, me)
        with ui.card("Security"):
            st.caption("You log in with your password and the code from your authenticator app. Lost your phone? "
                       "Use a recovery code, or ask the owner to reset your 2FA. Forgot your password? Ask the "
                       "owner for a new invite link.")
