"""Neketrader dashboard (Streamlit, FR-19 to FR-23, FR-28, FR-29, FR-40, FR-51). Talks only to the API; login
(password and 2FA) required even locally.

    streamlit run dashboard/app.py        (Docker: http://127.0.0.1:8501)
    streamlit run dashboard/demo_app.py   (canned data, no API or login: to look at the design)

The pages per role and their groups are in dashboard/nav.py: the administrator's Overview, Trading (per account,
the only pages with the account picker and a banner while viewing a client's account), Strategies, Risk, People,
System and Account; a client's own account's Trading pages and My account. The look (light and dark, following the
computer) is in .streamlit/config.toml and dashboard/ui.py.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from dashboard import login, nav, reads, ui
from dashboard.client import Api, ApiError, ApiUnreachable
from dashboard.common import MODE_LABEL, clear_session, go_to, is_live, read_me

STATIC = Path(__file__).resolve().parent / "static"
LOGO, MARK = str(STATIC / "logo.svg"), str(STATIC / "mark.svg")

st.set_page_config(page_title="Neketrader", page_icon=MARK, layout="wide")
ui.inject_css()
st.logo(LOGO, icon_image=MARK, size="large")


def _sidebar_status(api: Api) -> dict:
    """The viewed account's bot for the sidebar, from the page's one status read (dashboard/reads.py, FR-55)."""
    s = reads.status(api)
    if s is None:
        return {}
    state = s.get("state") or {}
    return {"mode": s.get("mode", "off"), "online": s.get("online"), "account": state.get("account") or {},
            "waiting": state.get("pending_approvals") or 0}


@st.fragment(run_every="5s")
def _sidebar_bot(on_live: bool) -> None:
    """The viewed account's bot in the sidebar of EVERY page, re-read every 5 s (FR-56): its mode, whether it is
    online, and trade ideas waiting for a Yes or No, with a button to the Live page where they are answered.
    They used to show on Live only, and the sidebar stood still until the next click. Read-only: it sends
    nothing; the button only opens a page."""
    s = _sidebar_status(Api.from_session())
    if not s:
        return
    acc = s["account"]
    items = [(f"{MODE_LABEL.get(s['mode'], s['mode']).upper()}" if s["online"] else "OFFLINE",
              ui.mode_tone(s["mode"]) if s["online"] else "red", ui.MODE_ICON.get(s["mode"]) if s["online"] else None),
             ("online" if s["online"] else "bot not running", "green" if s["online"] else "red")]
    if s["waiting"] and s["online"]:
        items.append((f"{s['waiting']} waiting for Yes/No", "orange", ":material/pending_actions:"))
    viewed = st.session_state.get("account_id")
    if st.session_state.get("role") == "admin" and viewed:  # a client's account: say whose bot this is
        row = next((x for x in (st.session_state.get("me") or {}).get("accounts") or [] if x.get("id") == viewed), {})
        st.caption(f"Account #{viewed} {ui.account_label(row) if row else ''}".strip())
    ui.badges(items)
    if s["waiting"] and s["online"] and not on_live and st.button(
            "Answer", key="sidebar_answer", type="primary", icon=":material/pending_actions:", width="stretch"):
        go_to("live", account=st.session_state.get("account_id"))
    if acc:
        st.caption(f"{acc.get('login')} · {acc.get('server', '')} · {acc.get('trade_mode', '')}  \n"
                   f"equity {acc.get('equity', 0):,.2f} {acc.get('currency', '')}")


def _me() -> dict | None:
    """Who is logged in (role, accounts), read once per page load. None when the session is over (back to the
    login) or, with `api_down` set, when the API could not be reached: the session is then kept (FR-54: an API
    restart used to log everyone out, and each login costs a password and a 2FA code)."""
    try:
        me = read_me(Api(Api.from_session().base, st.session_state.get("token")))
    except ApiUnreachable as e:
        st.session_state["api_down"] = str(e)
        return None
    except ApiError as e:
        st.session_state.pop("token", None)
        st.session_state.setdefault("login_error", str(e))
        return None
    st.session_state["role"] = me.get("role", "client")
    st.session_state["me"] = me  # the pages read the viewed account's status from it (dashboard/views.py)
    return me


def _server_down() -> None:
    st.title("Neketrader")
    st.warning("Cannot reach the server. Your session is kept: nothing was logged out, and the bot keeps running "
               "by itself.", icon=":material/cloud_off:")
    st.caption(st.session_state.pop("api_down", ""))
    if st.button("Try again", type="primary", icon=":material/refresh:", key="api_retry"):
        st.rerun()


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
        if st.session_state.get("account_pick") not in ids:  # the widget's own state wins (goto sets it)
            st.session_state["account_pick"] = current
        current = st.selectbox("Account", ids, format_func=lambda i: labels[i], key="account_pick")
    st.session_state["account_id"] = current


def _login_page() -> None:
    if err := st.session_state.pop("login_error", None):  # why the last session ended (suspended, expired...)
        st.warning(err, icon=":material/lock:")
    login.show()


def _follow_goto(pages: dict[str, st.Page]) -> None:
    """A page asked to open another (common.go_to): set what it should open with, then switch."""
    goto = st.session_state.pop("goto", None)
    if not goto or goto.get("page") not in pages:
        return
    if "account" in goto:
        st.session_state["account_id"] = st.session_state["account_pick"] = goto["account"]
    if goto.get("cfg"):
        st.session_state["cfg_pick"] = goto["cfg"]
    if goto.get("manage") is not None:
        st.session_state["manage_account"] = goto["manage"]
    if goto.get("user") is not None:
        st.session_state["user_pick"] = goto["user"]
    st.switch_page(pages[goto["page"]])


if not st.session_state.get("token"):
    # the only page while logged out: no links to the other pages in the sidebar
    st.navigation([st.Page(_login_page, title="Log in", default=True)], position="hidden").run()
    st.stop()

me = st.session_state.get("me") if st.session_state.get("demo") else _me()
if me is None and st.session_state.get("api_down") and st.session_state.get("token"):
    st.navigation([st.Page(_server_down, title="Server unreachable", default=True)], position="hidden").run()
    st.stop()
if me is None:
    st.rerun()
role = me.get("role", "client")
has_account = bool(me.get("accounts"))
specs = nav.pages_for(role, has_account)
pages = {s.key: st.Page(s.function(), title=s.title, icon=s.icon, url_path=s.key, default=s.default)
         for group in specs.values() for s in group}
navigation = st.navigation({group: [pages[s.key] for s in items] for group, items in specs.items()})
_follow_goto(pages)
per_account_titles = {s.title for group in specs.values() for s in group if s.per_account}
per_account = role != "admin" or navigation.title in per_account_titles  # the account picker's pages

with st.sidebar:
    ui.badges([("Administrator" if role == "admin" else "Client", "blue" if role == "admin" else "green",
                ":material/shield_person:" if role == "admin" else ":material/person:")])
    if per_account:
        _pick_account(me)
    st.divider()
    if role == "admin" or has_account:  # on every page: the account the picker last chose (the administrator's
        _sidebar_bot(navigation.title == "Live")  # own bot by default)
    if st.session_state.get("demo"):
        ui.badges([("DEMO DATA", "orange", ":material/science:")])
    left = st.session_state.get("recovery_warning")
    if left is not None:
        st.warning(f"You logged in with a recovery code: {left} left.", icon=":material/key:")
    st.caption(me.get("name", "") if role != "admin" or me.get("user_id") else "Administrator")
    if st.button("Log out", type="tertiary", icon=":material/logout:"):
        clear_session(demo=bool(st.session_state.get("demo")))
        st.rerun()

if role == "admin" and per_account and st.session_state.get("account_id"):  # looking at a client's account
    a = next((x for x in me.get("accounts") or [] if x["id"] == st.session_state["account_id"]), None)
    if a:
        st.warning(f"Viewing client account {_account_label(a)}" + (" · LIVE, real money" if is_live(a) else "")
                   + ". Actions here go to that account's bot.", icon=":material/visibility:")

navigation.run()
