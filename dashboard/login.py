"""Login screens (FR-28): the password, then the authenticator code; the first time, the 2FA set-up and the recovery
codes; and the invite page (`?invite=...`) where a new user sets a password. The API decides every step."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from dashboard import ui
from dashboard.client import Api, ApiError

STATIC = Path(__file__).resolve().parent / "static"
LOGO = str(STATIC / "logo.svg")


def _frame(subtitle: str):
    """The centred column every login screen uses."""
    _, mid, _ = st.columns([1, 1.1, 1])
    with mid:
        st.space("large")
        st.image(LOGO, width=260)
        st.html(f'<div class="nk-sub" style="margin-top:.4rem">{subtitle}</div>')
    return mid


def _restart(key: str = "restart") -> None:
    if st.button("Start again", key=key, type="tertiary", icon=":material/arrow_back:"):
        for k in ("mfa", "enrol"):
            st.session_state.pop(k, None)
        st.rerun()


def _enter(token: str) -> None:
    st.session_state["token"] = token
    for k in ("mfa", "enrol", "me"):
        st.session_state.pop(k, None)
    st.rerun()


def password_step() -> None:
    with _frame("Trading bot control room"), st.container(border=True), st.form("login_form", border=False):
        user = st.text_input("Email or username")
        pw = st.text_input("Password", type="password")
        if st.form_submit_button("Continue", type="primary", icon=":material/login:", width="stretch"):
            try:
                r = Api.from_session().login(user.strip(), pw)
            except ApiError as e:
                st.error(str(e), icon=":material/lock:")
            else:
                st.session_state["mfa"] = {"token": r["mfa_token"], "enroll": bool(r["enroll_required"]),
                                           "name": user.strip()}
                st.rerun()
    st.caption("Every action here is audited. Forgot your password? Ask the administrator for a new invite link.")


def code_step(mfa: dict) -> None:
    with _frame(f"Two-step verification · {mfa['name']}"):
        with st.container(border=True), st.form("mfa_form", border=False):
            code = st.text_input("6-digit code from your authenticator app", max_chars=12, key="mfa_code")
            if st.form_submit_button("Log in", type="primary", icon=":material/verified_user:", width="stretch"):
                try:
                    r = Api.from_session().mfa(mfa["token"], code)
                except ApiError as e:
                    st.error(str(e), icon=":material/lock:")
                else:
                    left = r.get("recovery_codes_left")
                    if left is not None:
                        st.session_state["recovery_warning"] = left
                    _enter(r["access_token"])
        st.caption("Lost your phone? Type one of your recovery codes instead (each works once), or ask the "
                   "administrator to reset your 2FA.")
        _restart()


def enrol_step(mfa: dict) -> None:
    with _frame(f"Set up two-step verification · {mfa['name']}"):
        if "enrol" not in st.session_state:
            try:
                st.session_state["enrol"] = Api.from_session().enroll_start(mfa["token"])
            except ApiError as e:
                st.error(str(e), icon=":material/error:")
                _restart()
                return
        e = st.session_state["enrol"]
        with st.container(border=True):
            ui.card_title("1 · Install an authenticator app")
            st.caption("Google Authenticator, Microsoft Authenticator or any TOTP app, on your phone.")
            ui.card_title("2 · Scan this code with it")
            st.image(e["qr_svg"], width=220)
            st.caption("Can't scan? Add an account by hand with this key:")
            st.code(e["secret"], language=None)
            ui.card_title("3 · Type the code the app shows")
            with st.form("enrol_form", border=False):
                code = st.text_input("6-digit code", max_chars=8, key="enrol_code")
                if st.form_submit_button("Turn on 2FA", type="primary", icon=":material/verified_user:",
                                         width="stretch"):
                    try:
                        r = Api.from_session().enroll_confirm(mfa["token"], code)
                    except ApiError as err:
                        st.error(str(err), icon=":material/lock:")
                    else:
                        st.session_state["recovery_codes"] = r["recovery_codes"]
                        st.session_state["pending_token"] = r["access_token"]
                        for k in ("mfa", "enrol"):
                            st.session_state.pop(k, None)
                        st.rerun()
        _restart()


def recovery_codes_step() -> None:
    codes = st.session_state["recovery_codes"]
    with _frame("Two-step verification is on"), st.container(border=True):
        ui.card_title("Your recovery codes")
        st.markdown("If you lose your phone, each of these codes logs you in **once** in place of the 6-digit code. "
                    "They are shown only now: save them somewhere safe (a password manager, or printed).")
        st.code("\n".join(codes), language=None)
        st.download_button("Download", "\n".join(codes) + "\n", file_name="neketrader-recovery-codes.txt",
                           icon=":material/download:")
        saved = st.checkbox("I saved them", key="codes_saved")
        if st.button("Continue", type="primary", disabled=not saved, icon=":material/arrow_forward:", width="stretch"):
            token = st.session_state.pop("pending_token")
            st.session_state.pop("recovery_codes", None)
            _enter(token)


def invite_step(code: str) -> None:
    """The invite page: whose login it sets up (FR-51), then the password. A used, expired or ended link says so
    before anything is typed."""
    try:
        info = Api.from_session().invite_info(code)
    except ApiError as e:
        with _frame("Invite link"), st.container(border=True):
            st.error(str(e), icon=":material/link_off:")
            st.caption("Ask the administrator for a new invite link.")
        return
    who = info.get("name") or info.get("email", "")
    with _frame(f"Welcome {who} · choose your password"), st.container(border=True):
        st.markdown(f"Login: **{info.get('email', '')}**")
        st.caption(f"This link works once, until {str(info.get('expires_at') or '')[:10]}.")
        with st.form("invite_form", border=False):
            pw = st.text_input("Password (at least 10 characters)", type="password")
            again = st.text_input("Repeat it", type="password")
            if st.form_submit_button("Set password", type="primary", icon=":material/key:", width="stretch"):
                if pw != again:
                    st.error("The two passwords differ.", icon=":material/error:")
                elif len(pw) < 10:
                    st.error("Use at least 10 characters.", icon=":material/error:")
                else:
                    try:
                        r = Api.from_session().accept_invite(code, pw)
                    except ApiError as e:
                        st.error(str(e), icon=":material/error:")
                    else:
                        st.session_state["mfa"] = {"token": r["mfa_token"], "enroll": bool(r["enroll_required"]),
                                                   "name": r.get("email", "")}
                        st.query_params.clear()
                        st.rerun()
    st.caption("Next you set up two-step verification with an authenticator app on your phone.")


def show() -> None:
    """The login screen for where this session is (only reached without a token)."""
    if st.session_state.get("recovery_codes"):
        recovery_codes_step()
    elif mfa := st.session_state.get("mfa"):
        (enrol_step if mfa["enroll"] else code_step)(mfa)
    elif invite := st.query_params.get("invite"):
        invite_step(invite)
    else:
        password_step()
