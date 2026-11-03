"""A client's Settings (FR-29, FR-39, FR-40), in tabs: Trading (risk %, the AI scanner and its pairs, per account),
MT5 account (connect one, replace the password), Telegram and Security. The MT5 password is sealed by the API at
once; nothing here can show it again."""

from __future__ import annotations

import streamlit as st

from bot.analysis import ai_trading
from dashboard import fmt, ui
from dashboard.admin_views import ACCOUNT_TONE
from dashboard.views import MODE_LABEL, _api, _call

STATUS_TEXT = {"pending": f"waiting for {ui.ADMIN} to activate it", "active": "active",
               "suspended": f"suspended by {ui.ADMIN}"}


def _done(msg: str) -> None:
    st.session_state["client_note"] = msg
    st.session_state.pop("me", None)  # the sidebar re-reads the accounts
    st.rerun()


def _act(call, path: str, body: dict, msg: str) -> None:
    if _call(call, path, body) is not None:
        _done(msg)


def _badges(a: dict) -> None:
    live = a.get("trade_mode") not in (None, "demo")
    items = [(STATUS_TEXT.get(a["status"], a["status"]), ACCOUNT_TONE.get(a["status"], "gray")),
             ("bot online" if a.get("online") else "bot offline", "green" if a.get("online") else "gray",
              ":material/smart_toy:"),
             (f"mode {MODE_LABEL.get(a.get('mode'), a.get('mode'))}", ui.mode_tone(a.get("mode")),
              ui.MODE_ICON.get(a.get("mode")))]
    if a.get("trade_mode"):
        items.append(("LIVE · real money" if live else "demo", "orange" if live else "blue"))
    ui.badges(items)


def _trading_card(api, a: dict, ceiling: float | None, offered: list[str]) -> None:
    """One account's trading settings: risk per trade, the AI scanner and the pairs it may trade."""
    aid = a["id"]
    with ui.card(f"#{aid} · {a['label']}"):
        _badges(a)
        c = st.columns(2)
        with c[0]:
            st.markdown("**Risk per trade**")
            default = a.get("default_risk_pct", ceiling)
            use_default = st.checkbox(f"Default ({default:g}%)" if default else "Default",
                                      value=a.get("risk_pct") is None, key=f"cdef_{aid}")
            pct = st.number_input("My risk per trade %", min_value=0.01, max_value=float(ceiling or 100),
                                  value=float(a.get("risk_pct") or ceiling or 0.5), step=0.05, key=f"cpct_{aid}",
                                  disabled=use_default,
                                  help="How much of the account's equity one trade may lose at its stop loss. Never "
                                       f"more than {ui.ADMIN}'s setting.")
            if st.button("Save risk", key=f"csave_{aid}", icon=":material/save:"):
                _act(api.patch, f"/accounts/{aid}", {"risk_pct": None if use_default else pct}, "Risk saved.")
        if not ai_trading():  # retired (FR-44): rule-strategy signals only
            with c[1]:
                st.markdown("**Pairs**")
                st.caption("Offered to your account: " + (", ".join(offered) or "none yet") + ". The bot trades its "
                           "rule strategies' signals on these pairs. AI trading is retired.")
            return
        with c[1]:
            on = bool(a.get("ai_auto"))
            st.markdown("**AI scanner**")
            ui.badges([("ON" if on else "off", "violet" if on else "gray", ":material/psychology:")])
            st.caption("Every hour the AI reads each open market among your AI pairs. In Auto it trades its best "
                       "idea itself, in Approve it asks Yes/No here and in Telegram. Off after every bot restart.")
            if st.button("Turn off" if on else "Turn on", key=f"cai_{aid}", icon=":material/power_settings_new:",
                         type="secondary" if on else "primary", disabled=not a.get("online") and not on):
                _act(api.scoped(aid).post, "/ai-scanner", {"enabled": not on},
                     f"AI scanner {'off' if on else 'on'}.")
        st.markdown("**AI pairs**")
        if not offered:
            st.caption(f"No pairs are offered to client accounts yet: {ui.ADMIN} chooses them.")
            return
        every = st.checkbox("Every pair offered to me", value=a.get("ai_symbols") is None, key=f"cevery_{aid}",
                            help="New pairs offered later are included too.")
        chosen = st.multiselect("Pairs the AI may trade", offered, default=a.get("ai_pairs") or [],
                                key=f"cpairs_{aid}", disabled=every)
        st.caption("Offered to your account: " + ", ".join(offered) + ". Rule-strategy signals on these pairs "
                   "reach your account too.")
        if st.button("Save AI pairs", key=f"cpsave_{aid}", icon=":material/save:"):
            _act(api.patch, f"/accounts/{aid}", {"ai_symbols": None if every else chosen}, "AI pairs saved.")


def _mt5_card(api, a: dict) -> None:
    with ui.card(f"#{a['id']} · {a['label']}"):
        _badges(a)
        st.caption(f"MT5 {a.get('mt5_login')} on {a.get('mt5_server')} · equity "
                   f"{fmt.money(a.get('equity'), a.get('currency') or '')}")
        with st.form(f"pw_{a['id']}", border=False, clear_on_submit=True):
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
                _done(f"Connected. {ui.ADMIN.capitalize()} activates it; the bot then starts in Off.")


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
                st.warning(f"The bot's Telegram name is not known yet: ask {ui.ADMIN} for the bot's @name, then "
                           "send it this message (valid 30 minutes):", icon=":material/warning:")
            st.code(f"/start {code['code']}", language=None)
        if linked and st.button("Unlink Telegram", key="tg_unlink", type="tertiary", icon=":material/link_off:"):
            st.session_state.pop("tg_code", None)
            _act(api.post, "/me/telegram-unlink", {}, "Telegram unlinked.")


def my_account() -> None:
    """The client's Settings page."""
    api = _api()
    me = _call(api.get, "/me") or {}
    until = me.get("access_until")
    mfa = me.get("mfa", True)
    ui.header("Settings", f"{me.get('name', '')} · access " +
              (f"until {fmt.local(until, False)[:10]}" if until else "without end date"),
              [("2FA on" if mfa else "2FA not set up", "green" if mfa else "orange", ":material/verified_user:")])
    if msg := st.session_state.pop("client_note", None):
        st.success(msg, icon=":material/check_circle:")
    accts = me.get("accounts") or []
    if not accts:
        st.info("Connect your Exness MT5 account (MT5 account tab) to start. The bot starts in Off; you choose "
                f"Watch, Approve or Auto on the Live page once {ui.ADMIN} has activated it.", icon=":material/info:")
    tabs = st.tabs(["Trading", "MT5 account", "Telegram", "Security"], key="settings_tabs")
    with tabs[0]:
        if not accts:
            ui.empty("No account yet.", ":material/account_balance:")
        for a in accts:
            _trading_card(api, a, me.get("risk_ceiling_pct"), me.get("client_instruments") or [])
    with tabs[1]:
        for a in accts:
            _mt5_card(api, a)
        _connect_form(api)
    with tabs[2]:
        _telegram(api, me)
    with tabs[3], ui.card("Security"):
        st.caption("You log in with your password and the code from your authenticator app. Lost your phone? "
                   f"Use a recovery code, or ask {ui.ADMIN} to reset your 2FA. Forgot your password? Ask "
                   f"{ui.ADMIN} for a new invite link.")
