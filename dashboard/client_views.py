"""My account (FR-29, FR-40, FR-51), for everyone who logs in, in tabs:

- a client: Trading (risk per trade of each account), MT5 account (connect one, replace the password), Telegram and
  Security;
- an administrator: Telegram (an invited administrator links their own chat; the .env administrator's chat is
  TELEGRAM_CHAT_ID) and Security.

The MT5 password is sealed by the API at once; nothing here can show it again."""

from __future__ import annotations

import streamlit as st

from dashboard import fmt, ui
from dashboard.common import account_badges, act, api, call, done, note
from dashboard.common import me as common_me

STATUS_TEXT = {"pending": f"waiting for {ui.ADMIN} to activate it", "active": "active",
               "suspended": f"suspended by {ui.ADMIN}"}


def _trading_card(a, x: dict, ceiling: float | None, offered: list[str]) -> None:
    """One account's trading settings: risk per trade and the pairs it trades."""
    aid = x["id"]
    with ui.card(f"#{aid} · {x['label']}"):
        ui.badges(account_badges(x, STATUS_TEXT))
        c = st.columns(2)
        with c[0]:
            st.markdown("**Risk per trade**")
            default = x.get("default_risk_pct", ceiling)
            use_default = st.checkbox(f"Default ({default:g}%)" if default else "Default",
                                      value=x.get("risk_pct") is None, key=f"cdef_{aid}")
            pct = st.number_input("My risk per trade %", min_value=0.01, max_value=float(ceiling or 100),
                                  value=float(x.get("risk_pct") or ceiling or 0.5), step=0.05, key=f"cpct_{aid}",
                                  disabled=use_default,
                                  help="How much of the account's equity one trade may lose at its stop loss. Never "
                                       f"more than {ui.ADMIN}'s setting.")
            if st.button("Save risk", key=f"csave_{aid}", icon=":material/save:"):
                act(a.patch, f"/accounts/{aid}", {"risk_pct": None if use_default else pct}, "Risk saved.")
        with c[1]:
            st.markdown("**Pairs**")
            st.caption("Offered to your account: " + (", ".join(offered) or "none yet") + ". The bot trades its rule "
                       "strategies' signals on these pairs.")


def _mt5_card(a, x: dict) -> None:
    with ui.card(f"#{x['id']} · {x['label']}"):
        ui.badges(account_badges(x, STATUS_TEXT))
        st.caption(f"MT5 {x.get('mt5_login')} on {x.get('mt5_server')} · equity "
                   f"{fmt.money(x.get('equity'), x.get('currency') or '')}")
        c = st.columns(2)
        with c[0]:
            label = st.text_input("Name", x.get("label") or "", key=f"clabel_{x['id']}")
            if st.button("Rename", key=f"crename_{x['id']}", icon=":material/badge:",
                         disabled=not label.strip() or label.strip() == (x.get("label") or "")):
                act(a.patch, f"/accounts/{x['id']}", {"label": label.strip()}, "Account renamed.")
        with c[1], st.form(f"pw_{x['id']}", border=False, clear_on_submit=True):
            pw = st.text_input("New MT5 password", type="password", help="After you changed it at Exness.")
            if st.form_submit_button("Replace MT5 password", icon=":material/key:") and pw:
                act(a.post, f"/accounts/{x['id']}/password", {"password": pw}, "MT5 password replaced.")


def _connect_form(a) -> None:
    # the form's key changes after every successful connect, so the browser tab forgets what was typed: the MT5
    # password must not stay in the widget state once it is sealed on the server (FR-54). A refused connect keeps
    # the fields, so a typo does not mean typing everything again.
    n = st.session_state.get("connect_n", 0)
    with ui.card("Connect an MT5 account"), st.form(f"connect_{n}", border=False, clear_on_submit=False):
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
            elif call(a.post, "/accounts", {"label": label, "mt5_login": int(login.strip()), "mt5_server": server,
                                            "password": pw}):
                st.session_state["connect_n"] = n + 1
                done(f"Connected. {ui.ADMIN.capitalize()} activates it; the bot then starts in Off.")


def _telegram(a, me: dict) -> None:
    with ui.card("Telegram"):
        linked = me.get("telegram_linked")
        ui.badges([("linked" if linked else "not linked", "green" if linked else "gray", ":material/send:")])
        if me.get("role") == "admin" and me.get("user_id") is None:  # the .env administrator
            st.caption("Your chat is TELEGRAM_CHAT_ID in the server's .env: alerts, approvals, the briefing and every "
                       "account's events reach it. Change it there and restart the Telegram service.")
            return
        bot = me.get("telegram_bot")
        st.caption("Alerts, trades and Yes/No approvals for your accounts, in Telegram"
                   + (f" (bot @{bot})." if bot else "."))
        # the button's key must differ from "tg_code": Streamlit refuses writes to a widget's own state key
        if st.button("Get a link code", key="tg_code_btn", icon=":material/qr_code:"):
            st.session_state["tg_code"] = call(a.post, "/me/telegram-code")
        if code := st.session_state.get("tg_code"):
            if code.get("link"):
                if code.get("qr_svg"):
                    st.image(code["qr_svg"], width=200)
                    st.caption("Scan it with your phone's camera: Telegram opens the bot, then tap Start.")
                st.link_button("Open the bot in Telegram", code["link"], icon=":material/open_in_new:")
                st.markdown("Or send this message to the bot (valid 30 minutes):")
            else:
                st.warning(f"The bot's Telegram name is not known yet: ask {ui.ADMIN} for the bot's @name, then "
                           "send it this message (valid 30 minutes):", icon=":material/warning:")
            st.code(f"/start {code['code']}", language=None)
        if linked and st.button("Unlink Telegram", key="tg_unlink", type="tertiary", icon=":material/link_off:"):
            st.session_state.pop("tg_code", None)
            act(a.post, "/me/telegram-unlink", {}, "Telegram unlinked.")


def _security(me: dict) -> None:
    with ui.card("Security"):
        mfa = me.get("mfa", True)
        ui.badges([("2FA on" if mfa else "2FA not set up", "green" if mfa else "orange", ":material/verified_user:")])
        if me.get("role") == "admin" and me.get("user_id") is None:
            st.caption("You log in with OWNER_PASSWORD from .env and your authenticator. Lost your phone? Use a "
                       "recovery code, or on the server: python -m api.auth reset-2fa (then set it up again at the "
                       "next login). New password: python -m api.auth set-password.")
            return
        st.caption("You log in with your password and the code from your authenticator app. Lost your phone? Use a "
                   f"recovery code, or ask {ui.ADMIN} to reset your 2FA. Forgot your password? Ask {ui.ADMIN} for a "
                   "new invite link. Five wrong attempts lock the login for 15 minutes.")


def my_account() -> None:
    a = api()
    me = common_me(a)
    admin = me.get("role") == "admin"
    until = me.get("access_until")
    ui.header("My account", f"{me.get('name', '')} · " + ("administrator" if admin else "access " + (
        f"until {fmt.local(until, False)[:10]}" if until else "without end date")),
        [("2FA on" if me.get("mfa", True) else "2FA not set up", "green" if me.get("mfa", True) else "orange",
          ":material/verified_user:")])
    note()
    if admin:
        tabs = st.tabs(["Telegram", "Security"], key="settings_tabs")
        with tabs[0]:
            _telegram(a, me)
        with tabs[1]:
            _security(me)
        return
    accts = me.get("accounts") or []
    if not accts:
        st.info("Connect your Exness MT5 account (MT5 account tab) to start. The bot starts in Off; you choose "
                f"Watch, Approve or Auto on the Live page once {ui.ADMIN} has activated it.", icon=":material/info:")
    tabs = st.tabs(["Trading", "MT5 account", "Telegram", "Security"], key="settings_tabs")
    with tabs[0]:
        if not accts:
            ui.empty("No account yet.", ":material/account_balance:")
        for x in accts:
            _trading_card(a, x, me.get("risk_ceiling_pct"), me.get("client_instruments") or [])
    with tabs[1]:
        for x in accts:
            _mt5_card(a, x)
        _connect_form(a)
    with tabs[2]:
        _telegram(a, me)
    with tabs[3]:
        _security(me)
