"""Admin pages (FR-28): users (invite, access end date, suspend, new invite link, 2FA reset) and MT5 accounts
(activate, suspend, risk %). Every action goes through the API, which audits it. Buttons, never toggles: these pages
must not send anything on a rerun."""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pandas as pd
import streamlit as st

from dashboard import fmt, ui
from dashboard.views import MODE_LABEL, _api, _call

USER_TONE = {"active": "green", "invited": "orange", "suspended": "red"}
ACCOUNT_TONE = {"active": "green", "pending": "orange", "suspended": "red"}


def _until(d: date | None) -> str | None:
    """End of that day, UTC (access ends after it)."""
    return datetime.combine(d, time.max, UTC).isoformat() if d else None


def _done(msg: str) -> None:
    st.session_state["admin_note"] = msg
    st.rerun()


def _act(call, path: str, body: dict | None, msg: str) -> None:
    """Send one admin action; on success show `msg` after the page re-reads."""
    if (_call(call, path, body) if body is not None else _call(call, path)) is not None:
        _done(msg)


def _note() -> None:
    if msg := st.session_state.pop("admin_note", None):
        st.success(msg, icon=":material/check_circle:")


# --------------------------------------------------------------------------- Users


def _invite_form(api) -> None:
    with ui.card("Invite someone"), st.form("invite", border=False, clear_on_submit=True):
        c = st.columns([3, 2, 2, 1.4], vertical_alignment="bottom")
        email = c[0].text_input("Email")
        name = c[1].text_input("Name", placeholder="optional")
        until = c[2].date_input("Access until", value=None, min_value=date.today(), help="Empty: no end date")
        role = c[3].selectbox("Role", ["client", "admin"], help="Admins see and change everything, like you.")
        if st.form_submit_button("Create invite link", type="primary", icon=":material/person_add:"):
            r = _call(api.post, "/admin/users", {"email": email, "name": name or None, "access_until": _until(until),
                                                 "role": role})
            if r:
                st.session_state["last_invite"] = (r["email"], r["invite_url"])
    if last := st.session_state.get("last_invite"):
        st.success(f"Invite link for **{last[0]}**: send it yourself (WhatsApp, Telegram, email). It works once, "
                   f"for 7 days; they choose a password and set up 2FA there.", icon=":material/link:")
        st.code(last[1], language=None)


def _users_frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{
        "email": u["email"], "name": u.get("name") or "", "role": u["role"], "status": u["status"],
        "2FA": "on" if u.get("mfa") else "-", "Telegram": "linked" if u.get("telegram_linked") else "-",
        "accounts": u.get("accounts", 0),
        "access until": fmt.local(u["access_until"], False)[:10] if u.get("access_until") else "no end",
        "last login": fmt.short(u.get("last_login_at")) if u.get("last_login_at") else "-",
        "invite": f"pending until {fmt.local(u['invite_expires_at'], False)[:10]}" if u.get("invite_pending") else "",
    } for u in rows])


def _user_actions(api, rows: list[dict]) -> None:
    with ui.card("Change a user"):
        uid = st.selectbox("User", [u["id"] for u in rows], key="user_pick",
                           format_func=lambda i: next(u["email"] for u in rows if u["id"] == i))
        u = next(r for r in rows if r["id"] == uid)
        ui.badges([(u["status"], USER_TONE.get(u["status"], "gray")),
                   ("2FA on" if u.get("mfa") else "no 2FA yet", "green" if u.get("mfa") else "gray",
                    ":material/verified_user:"),
                   (f"{u.get('accounts', 0)} account(s)", "blue", ":material/account_balance:")])
        c = st.columns(3)
        with c[0]:
            st.markdown("**Access**")
            current = fmt.parse(u.get("access_until"))
            no_end = st.checkbox("No end date", value=current is None, key=f"noend_{uid}")
            day = st.date_input("Access until", value=current.date() if current else date.today(),
                                key=f"until_{uid}", disabled=no_end)
            if st.button("Save access", key=f"save_until_{uid}", icon=":material/event:"):
                _act(api.patch, f"/admin/users/{uid}", {"access_until": None if no_end else _until(day)},
                     f"Access of {u['email']} saved.")
        with c[1]:
            st.markdown("**Invite / password**")
            st.caption("A new link replaces any older one; it also resets a forgotten password.")
            if st.button("New invite link", key=f"reinvite_{uid}", icon=":material/link:",
                         disabled=u["status"] == "suspended"):
                r = _call(api.post, f"/admin/users/{uid}/reinvite")
                if r:
                    st.session_state["last_invite"] = (r["email"], r["invite_url"])
                    _done(f"New invite link for {u['email']} (top of the page).")
            st.markdown("**Two-step verification**")
            sure_2fa = st.checkbox("They lost their phone", key=f"sure2fa_{uid}", disabled=not u.get("mfa"))
            if st.button("Reset 2FA", key=f"reset2fa_{uid}", icon=":material/phonelink_erase:",
                         disabled=not (u.get("mfa") and sure_2fa)):
                _act(api.post, f"/admin/users/{uid}/reset-2fa", None,
                     f"2FA of {u['email']} removed: they set it up again at their next login.")
        with c[2]:
            st.markdown("**Suspend**")
            if u["status"] == "suspended":
                st.caption("Lifting the suspension does not restart their accounts: activate those on the Accounts "
                           "page.")
                if st.button("Activate user", key=f"activate_{uid}", type="primary", icon=":material/how_to_reg:"):
                    _act(api.post, f"/admin/users/{uid}/activate", None, f"{u['email']} can log in again.")
            else:
                st.caption("No login, no Telegram; each of their accounts is suspended and its bot goes Off "
                           "(open positions keep their SL/TP at the broker).")
                sure = st.checkbox("I understand", key=f"suresus_{uid}")
                if st.button("Suspend user", key=f"suspend_{uid}", disabled=not sure, icon=":material/block:"):
                    r = _call(api.post, f"/admin/users/{uid}/suspend")
                    if r:
                        _done(f"{u['email']} suspended; bots: {r.get('accounts_stopped') or 'none running'}.")


def users() -> None:
    api = _api()
    ui.header("Users", "Invite people, choose when their access ends, suspend them. Everyone logs in with a password "
                       "and an authenticator code.")
    _note()
    _invite_form(api)
    rows = _call(api.get, "/admin/users") or []
    if not rows:
        ui.empty("No users yet: invite someone above.", ":material/group:")
        return
    st.dataframe(_users_frame(rows).style.map(lambda v: ui.tone_css(USER_TONE.get(v, "gray")), subset=["status"]),
                 hide_index=True)
    _user_actions(api, rows)


# --------------------------------------------------------------------------- Accounts


def _accounts_frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{
        "id": a["id"], "label": a["label"],
        "user": a.get("user_email") or ("owner" if a.get("user_id") is None else "?"),
        "MT5": f"{a.get('mt5_login') or '-'} · {a.get('mt5_server') or '-'}", "status": a["status"],
        "bot": "online" if a.get("online") else "offline", "mode": MODE_LABEL.get(a.get("mode"), a.get("mode")),
        "equity": fmt.money(a.get("equity"), a.get("currency") or ""),
        "risk %": f"{a['risk_pct']:g}" if a.get("risk_pct") else "default",
        "password": "on file" if a.get("password_on_file") else "-",
        "live allowed": "yes" if a.get("allow_live") else "no",
    } for a in rows])


def _account_actions(api, rows: list[dict], ceiling: float | None) -> None:
    with ui.card("Change an account"):
        aid = st.selectbox("Account", [a["id"] for a in rows], key="acct_pick",
                           format_func=lambda i: next(f"#{a['id']} {a['label']}" for a in rows if a["id"] == i))
        a = next(r for r in rows if r["id"] == aid)
        ui.badges([(a["status"], ACCOUNT_TONE.get(a["status"], "gray")),
                   ("bot online" if a.get("online") else "bot offline", "green" if a.get("online") else "gray",
                    ":material/smart_toy:"),
                   (f"mode {MODE_LABEL.get(a.get('mode'), a.get('mode'))}", ui.mode_tone(a.get("mode")))])
        c = st.columns(2)
        with c[0]:
            st.markdown("**Status**")
            if a["status"] != "active":
                st.caption("Activating lets its bot start; it starts in Off and its owner chooses the mode.")
                if st.button("Activate", key=f"aact_{aid}", type="primary", icon=":material/play_circle:"):
                    _act(api.post, f"/admin/accounts/{aid}/activate", None, f"Account #{aid} activated.")
            elif aid != 1:
                st.caption("Its bot goes Off; open positions keep their SL/TP unless 'close on suspend' is set.")
                sure = st.checkbox("I understand", key=f"asure_{aid}")
                if st.button("Suspend", key=f"asus_{aid}", disabled=not sure, icon=":material/block:"):
                    r = _call(api.post, f"/admin/accounts/{aid}/suspend")
                    if r:
                        _done(f"Account #{aid} suspended ({r.get('bot')}).")
            else:
                st.caption("Account 1 is your own bot: switch it Off on the Live page instead.")
        with c[1]:
            st.markdown("**Risk**")
            use_default = st.checkbox(f"Your risk per trade ({ceiling:g}%)" if ceiling else "Your risk per trade",
                                      value=a.get("risk_pct") is None, key=f"adef_{aid}")
            pct = st.number_input("Risk per trade %", min_value=0.01, max_value=float(ceiling or 100),
                                  value=float(a.get("risk_pct") or ceiling or 0.5), step=0.05, key=f"apct_{aid}",
                                  disabled=use_default)
            close = st.checkbox("Close its positions when suspended", value=bool(a.get("close_on_suspend")),
                                key=f"aclose_{aid}")
            if st.button("Save", key=f"asave_{aid}", icon=":material/save:"):
                _act(api.patch, f"/admin/accounts/{aid}", {"risk_pct": None if use_default else pct,
                                                           "close_on_suspend": close}, f"Account #{aid} saved.")
        if aid != 1:
            _live_switch(api, a)


def _live_switch(api, a: dict) -> None:
    """Live (real-money) trading for a client account: off by default, an explicit confirmed choice each way."""
    aid, live = a["id"], bool(a.get("allow_live"))
    st.markdown("**Live trading**")
    ui.badges([("live allowed: real money" if live else "demo only", "orange" if live else "gray",
                ":material/warning:" if live else ":material/science:")])
    st.caption("Its executor also needs ALLOW_LIVE=true in its own environment. Allowing takes effect when its bot "
               "next starts; withdrawing puts a running bot Off within a minute and refuses every live order.")
    sure = st.checkbox("I understand: real money on the client's account" if not live else "I understand",
                       key=f"alive_sure_{aid}")
    if st.button("Withdraw live trading" if live else "Allow live trading", key=f"alive_{aid}", disabled=not sure,
                 icon=":material/block:" if live else ":material/warning:"):
        _act(api.patch, f"/admin/accounts/{aid}", {"allow_live": not live},
             f"Account #{aid}: live trading {'withdrawn' if live else 'allowed'}.")


def accounts() -> None:
    api = _api()
    ui.header("Accounts", "Every MT5 account. Clients connect theirs; it waits for you to activate it. Live trading "
                          "stays off for client accounts (demo first).")
    _note()
    rows = _call(api.get, "/admin/accounts") or []
    if not rows:
        ui.empty("No accounts yet.", ":material/account_balance:")
        return
    pending = [a for a in rows if a["status"] == "pending"]
    if pending:
        st.info(f"{len(pending)} account(s) waiting for activation: "
                + ", ".join(f"#{a['id']} {a['label']}" for a in pending), icon=":material/hourglass_top:")
    st.dataframe(_accounts_frame(rows).style.map(lambda v: ui.tone_css(ACCOUNT_TONE.get(v, "gray")),
                                                 subset=["status"]), hide_index=True)
    me = _call(api.get, "/me") or {}
    _account_actions(api, rows, me.get("risk_ceiling_pct"))
