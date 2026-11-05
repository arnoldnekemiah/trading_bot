"""What every dashboard page shares (FR-51): API access, one way to report an action, account badges and page jumps.

Two feedback patterns, each for its own case:
- report(): the answer of a bot command (mode, stop, approvals, switches), a toast plus a "Last action" line that
  survives the Live page's 2 s refresh;
- done() / act() / note(): a saved setting (users, accounts, risk, instruments): the page re-reads and shows what
  was saved at the top.
Pages never send anything on a rerun: every action is a button (never an on_change inside the Live fragment)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import streamlit as st

from dashboard import ui
from dashboard.client import Api, ApiError

MODES = ["off", "watch", "approve", "auto"]
MODE_LABEL = {"off": "Off", "watch": "Watch", "approve": "Approve", "auto": "Auto"}
MODE_HELP = {"off": "Nothing trades. Analysis and the calendar still work.",
             "watch": "Every closed candle is checked and paper-traded; no orders are sent.",
             "approve": "Every signal asks you Yes/No here and in Telegram before an order is sent.",
             "auto": "Signals are sent within the risk limits."}
ACCOUNT_TONE = {"active": "green", "pending": "orange", "suspended": "red"}
USER_TONE = {"active": "green", "invited": "orange", "suspended": "red"}
# session keys that survive a logout: only the demo app's own (dashboard/demo_app.py)
DEMO_KEYS = ("demo", "demo_role", "me", "role", "api")


def api() -> Api:
    return Api.from_session()


def owner_api() -> Api:
    """The administrator's default scope (account 1, every account's audit and errors), whatever the sidebar
    picked: strategies, risk and users are global."""
    return api().scoped(None)


def call(fn: Callable, *args: Any, **kwargs: Any) -> Any:
    """Run an API call; show the error instead of crashing the page (None on error)."""
    try:
        return fn(*args, **kwargs)
    except ApiError as e:
        st.error(str(e), icon=":material/error:")
        return None


def cache_key(a: Api) -> tuple:
    """Page caches are keyed by the API, the session and the account they read."""
    return (a.base, a.token, getattr(a, "account", None))


def is_admin() -> bool:
    return st.session_state.get("role") == "admin"  # fail closed: no role, no administrator controls


def is_live(a: dict) -> bool:
    """A real-money account (MT5 says so; None while its bot never connected)."""
    return a.get("trade_mode") not in (None, "demo")


def clear_session(demo: bool = False) -> None:
    """Log out: forget everything this browser tab held (codes, invite links, picks), so the next person to log in
    here sees nothing of the previous one's (FR-51). The demo app keeps its canned identity."""
    keep = {k: st.session_state[k] for k in DEMO_KEYS if demo and k in st.session_state}
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    st.session_state.update(keep)


# --------------------------------------------------------------------------- feedback


def report(result: dict | None) -> None:
    """Show a bot command's answer and keep it on screen across the Live page's auto-refresh."""
    if result is None:
        return
    ok, msg = bool(result.get("ok")), result.get("message", "")
    st.session_state["last_result"] = (ok, msg, datetime.now(UTC).timestamp())
    st.toast(msg, icon=":material/check_circle:" if ok else ":material/error:")


def last_result() -> None:
    last = st.session_state.get("last_result")
    if last and datetime.now(UTC).timestamp() - last[2] < 60:
        (st.success if last[0] else st.error)(f"Last action: {last[1]}",
                                               icon=":material/check_circle:" if last[0] else ":material/error:")


def done(msg: str) -> None:
    """A setting was saved: close any open dialog, re-read (the sidebar too) and show `msg` at the top."""
    st.session_state["page_note"] = msg
    for k in ("manage_account", "me"):
        st.session_state.pop(k, None)
    st.rerun()


def act(fn: Callable, path: str, body: dict | None, msg: str) -> bool:
    """Send one action; on success, done(msg)."""
    out = call(fn, path, body) if body is not None else call(fn, path)
    if out is not None:
        done(msg)
    return out is not None


def note() -> None:
    if msg := st.session_state.pop("page_note", None):
        st.success(msg, icon=":material/check_circle:")


# --------------------------------------------------------------------------- accounts and navigation


def account_badges(a: dict, status_text: dict[str, str] | None = None) -> list[tuple]:
    """Status, bot, mode and demo/live of an account, the same on every page."""
    items = [((status_text or {}).get(a.get("status"), a.get("status") or "?"),
              ACCOUNT_TONE.get(a.get("status"), "gray")),
             ("bot online" if a.get("online") else "bot offline", "green" if a.get("online") else "gray",
              ":material/smart_toy:"),
             (f"mode {MODE_LABEL.get(a.get('mode'), a.get('mode') or '?')}", ui.mode_tone(a.get("mode")),
              ui.MODE_ICON.get(a.get("mode")))]
    if a.get("trade_mode"):
        items.append(("LIVE · real money" if is_live(a) else "demo", "orange" if is_live(a) else "blue",
                      ":material/warning:" if is_live(a) else ":material/science:"))
    return items


def owner_of(a: dict) -> str:
    """Who an account belongs to, as people read it."""
    return a.get("user_email") or ("the administrator" if a.get("user_id") is None else "a client")


def go_to(page: str, **state: Any) -> None:
    """Open another page (dashboard/app.py switches before the sidebar is drawn). `state`: what it should open
    with: account (Live), cfg (Config editor), manage (Accounts dialog), user (Users panel)."""
    st.session_state["goto"] = {"page": page, **state}
    st.session_state.pop("manage_account", None)
    st.rerun()
