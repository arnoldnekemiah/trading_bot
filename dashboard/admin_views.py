"""Administrator pages (FR-28, FR-39, FR-40): the Overview of every account, users (invite, access end date,
suspend, new invite link, 2FA reset), MT5 accounts (activate, suspend, risk %, live trading, AI pairs) and the
instruments offered to clients (with their spread caps). Every action goes through the API, which audits it.
Buttons, never toggles: these pages must not send anything on a rerun."""

from __future__ import annotations

import html
from datetime import UTC, date, datetime, time

import pandas as pd
import streamlit as st

from bot.analysis import ai_trading
from dashboard import fmt, tables, ui
from dashboard.views import MODE_LABEL, _api, _call, go_to_instruments

USER_TONE = {"active": "green", "invited": "orange", "suspended": "red"}
ACCOUNT_TONE = {"active": "green", "pending": "orange", "suspended": "red"}


def _until(d: date | None) -> str | None:
    """End of that day, UTC (access ends after it)."""
    return datetime.combine(d, time.max, UTC).isoformat() if d else None


def _done(msg: str) -> None:
    st.session_state["admin_note"] = msg
    st.session_state.pop("manage_account", None)  # a saved change closes the Manage dialog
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
        role = c[3].selectbox("Role", ["client", "admin"], help="Administrators see and change everything.")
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


COLS = [2.5, 2.0, 2.4, 1.5, 1.0, 1.5]  # account, MT5, state, equity, type, Manage


def _muted(text: str) -> str:
    """Grey text as HTML: markdown would turn an email into a link."""
    return f'<div class="nk-muted">{html.escape(text)}</div>'


def _account_row(a: dict) -> None:
    """One account in the list: what it is and its state at a glance; Edit opens the dialog."""
    aid = a["id"]
    with st.container(border=True):
        c = st.columns(COLS, vertical_alignment="center")
        who = a.get("user_email") or ("administrator" if a.get("user_id") is None else "?")
        with c[0]:
            st.markdown(f"**#{aid} {ui.account_label(a)}**")
            st.html(_muted(who))
        c[1].markdown(f"{a.get('mt5_login') or '-'}  \n:gray[{a.get('mt5_server') or '-'}]")
        with c[2]:
            ui.badges([(a["status"], ACCOUNT_TONE.get(a["status"], "gray")),
                       ("online" if a.get("online") else "offline", "green" if a.get("online") else "gray",
                        ":material/smart_toy:"),
                       (MODE_LABEL.get(a.get("mode"), a.get("mode") or "?"), ui.mode_tone(a.get("mode")))])
        c[3].markdown(fmt.money(a.get("equity"), a.get("currency") or ""))
        with c[4]:
            live = a.get("trade_mode") not in (None, "demo")
            ui.badges([("LIVE" if live else "demo", "orange" if live else "blue")] if a.get("trade_mode") else
                      [("live allowed" if a.get("allow_live") else "demo only",
                        "orange" if a.get("allow_live") else "gray")])
        if c[5].button("Edit", key=f"amanage_{aid}", icon=":material/edit:", width="stretch"):
            st.session_state["manage_account"] = aid


def _manage(api, a: dict, ceiling: float | None, offered: list[str]) -> None:
    """The account's settings in a pop-up: status, risk, live trading and (a client's) AI pairs. Every button
    saves through the API, then the page re-reads and the dialog closes."""
    aid = a["id"]

    @st.dialog(f"#{aid} {ui.account_label(a)}", width="large", on_dismiss=lambda: st.session_state.pop(
        "manage_account", None))
    def dialog() -> None:
        live = a.get("trade_mode") not in (None, "demo")
        ui.badges([(a["status"], ACCOUNT_TONE.get(a["status"], "gray")),
                   ("bot online" if a.get("online") else "bot offline", "green" if a.get("online") else "gray",
                    ":material/smart_toy:"),
                   (f"mode {MODE_LABEL.get(a.get('mode'), a.get('mode'))}", ui.mode_tone(a.get("mode"))),
                   *([("LIVE · real money" if live else "demo", "orange" if live else "blue")]
                     if a.get("trade_mode") else [])])
        who = a.get("user_email") or ("the administrator" if a.get("user_id") is None else "?")
        risk = f"risk {a['risk_pct']:g}%" if a.get("risk_pct") else "default risk"
        st.html(_muted(f"{who} · {risk} · MT5 {a.get('mt5_login') or '-'} on {a.get('mt5_server') or '-'} · "
                       f"equity {fmt.money(a.get('equity'), a.get('currency') or '')} · password "
                       f"{'on file' if a.get('password_on_file') else 'not stored'}"))
        client = a.get("user_id") is not None
        names = ["Status & risk", "Live trading", *(["AI pairs"] if ai_trading() else [])] if client else \
            ["Status & risk"]
        tabs = st.tabs(names, key=f"mtabs_{aid}")
        with tabs[0]:
            c = st.columns(2)
            with c[0]:
                st.markdown("**Status**")
                if a["status"] != "active":
                    st.caption("Activating lets its bot start; it starts in Off and its client chooses the mode.")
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
                    st.caption("Account 1 is the administrator's own bot: switch it Off on the Live page instead.")
            with c[1]:
                st.markdown("**Risk**")
                default = a.get("default_risk_pct", ceiling)
                use_default = st.checkbox(f"Default risk per trade ({default:g}%)" if default
                                          else "Default risk per trade",
                                          value=a.get("risk_pct") is None, key=f"adef_{aid}")
                pct = st.number_input("Risk per trade %", min_value=0.01, max_value=float(ceiling or 100),
                                      value=float(a.get("risk_pct") or ceiling or 0.5), step=0.05,
                                      key=f"apct_{aid}", disabled=use_default)
                close = st.checkbox("Close its positions when suspended", value=bool(a.get("close_on_suspend")),
                                    key=f"aclose_{aid}")
                if st.button("Save", key=f"asave_{aid}", icon=":material/save:"):
                    _act(api.patch, f"/admin/accounts/{aid}", {"risk_pct": None if use_default else pct,
                                                               "close_on_suspend": close}, f"Account #{aid} saved.")
        if not client:
            return
        with tabs[1]:
            _live_switch(api, a)
        if len(tabs) < 3:  # AI trading retired (FR-44): no AI pairs to choose
            return
        with tabs[2]:
            if not offered:
                st.caption("Nothing is offered to client accounts yet, so this account cannot trade.")
                if st.button("Choose the pairs on Instruments", key=f"ago_inst_{aid}",
                             icon=":material/currency_exchange:"):
                    go_to_instruments()
                return
            every = st.checkbox("Every pair offered to clients", value=a.get("ai_symbols") is None,
                                key=f"aevery_{aid}", help="The client can change this in their own Settings.")
            chosen = st.multiselect("Pairs its AI may trade", offered,
                                    default=[s for s in a.get("ai_pairs") or [] if s in offered],
                                    key=f"apairs_{aid}", disabled=every)
            if st.button("Save AI pairs", key=f"apsave_{aid}", icon=":material/save:"):
                _act(api.patch, f"/admin/accounts/{aid}", {"ai_symbols": None if every else chosen},
                     f"Account #{aid}: AI pairs saved.")

    dialog()


def _live_switch(api, a: dict) -> None:
    """Live (real-money) trading for a client account: off by default, an explicit confirmed choice each way."""
    aid, live = a["id"], bool(a.get("allow_live"))
    ui.badges([("live allowed: real money" if live else "demo only", "orange" if live else "gray",
                ":material/warning:" if live else ":material/science:")])
    st.caption("Its bot also needs ALLOW_LIVE=true on the trading server. Allowing takes effect when its bot next "
               "starts; withdrawing puts a running bot Off within a minute and refuses every live order.")
    sure = st.checkbox("I understand: real money on the client's account" if not live else "I understand",
                       key=f"alive_sure_{aid}")
    if st.button("Withdraw live trading" if live else "Allow live trading", key=f"alive_{aid}", disabled=not sure,
                 icon=":material/block:" if live else ":material/warning:"):
        _act(api.patch, f"/admin/accounts/{aid}", {"allow_live": not live},
             f"Account #{aid}: live trading {'withdrawn' if live else 'allowed'}.")


def accounts() -> None:
    api = _api()
    ui.header("Accounts", "Every MT5 account. Clients connect theirs; it waits for you to activate it. Live trading "
                          "stays off for a client account until you allow it. Edit opens an account's settings.")
    _note()
    rows = _call(api.get, "/admin/accounts") or []
    if not rows:
        ui.empty("No accounts yet.", ":material/account_balance:")
        return
    pending = [a for a in rows if a["status"] == "pending"]
    if pending:
        st.info(f"{len(pending)} account(s) waiting for activation: "
                + ", ".join(f"#{a['id']} {ui.account_label(a)}" for a in pending), icon=":material/hourglass_top:")
    _live_default(api)
    head = st.columns(COLS)
    for col, title in zip(head, ["account", "MT5", "state", "equity", "type", ""], strict=True):
        col.caption(title)
    for a in rows:
        _account_row(a)
    picked = next((a for a in rows if a["id"] == st.session_state.get("manage_account")), None)
    if picked is not None:
        me = _call(api.get, "/me") or {}
        _manage(api, picked, me.get("risk_ceiling_pct"), me.get("client_instruments") or [])


# --------------------------------------------------------------------------- Overview (FR-40)


def _go_to(account_id: int | None) -> None:
    """Open that account's Live page (dashboard/app.py switches page before the sidebar is drawn)."""
    st.session_state["goto"] = {"page": "live", "account": account_id}
    st.rerun()


def overview() -> None:
    api = _api()
    ui.header("Overview", "Every account at a glance: its bot, mode, AI scanner, today's bot result and what waits "
                          "for an answer. View opens its Live page.")
    rows = _call(api.get, "/admin/accounts") or []
    if not rows:
        ui.empty("No accounts yet.", ":material/dashboard:")
        return
    online = sum(1 for a in rows if a.get("online"))
    waiting = sum(a.get("pending_approvals") or 0 for a in rows)
    c = st.columns(4)
    ui.kpi(c[0], "Accounts", len(rows), help=f"{sum(1 for a in rows if a['status'] == 'active')} active")
    ui.kpi(c[1], "Bots online", f"{online} / {len(rows)}")
    ui.kpi(c[2], "Live (real money)", sum(1 for a in rows if a.get("trade_mode") not in (None, "demo")))
    ui.kpi(c[3], "Waiting for a Yes/No", waiting)
    if pending := [a for a in rows if a["status"] == "pending"]:
        st.info(f"{len(pending)} account(s) waiting for activation on Accounts: "
                + ", ".join(f"#{a['id']} {a['label']}" for a in pending), icon=":material/hourglass_top:")
    cols = st.columns(3)
    for i, a in enumerate(rows):
        with cols[i % 3], st.container(border=True):
            who = a.get("user_email") or ("administrator" if a.get("user_id") is None else "client")
            ui.card_title(f"#{a['id']} {ui.account_label(a)} · {who}")
            live = a.get("trade_mode") not in (None, "demo")
            items = [("online" if a.get("online") else "OFFLINE", "green" if a.get("online") else "red",
                      ":material/smart_toy:"),
                     (MODE_LABEL.get(a.get("mode"), a.get("mode") or "?").upper(), ui.mode_tone(a.get("mode")))]
            if a.get("trade_mode"):
                items.append(("LIVE" if live else "demo", "orange" if live else "blue",
                              ":material/warning:" if live else ":material/science:"))
            if a.get("ai_auto") and ai_trading():
                items.append(("AI on", "violet", ":material/psychology:"))
            if a["status"] != "active":
                items.append((a["status"], ACCOUNT_TONE.get(a["status"], "gray")))
            ui.badges(items)
            pnl, pct = a.get("pnl_today"), a.get("pnl_pct")
            st.markdown(f"**{fmt.money(a.get('equity'), a.get('currency') or '')}** equity · today "
                        f"{ui.signed(pnl)}" + (f" ({pct:+.2f}%)" if pct is not None else ""))
            ai_pairs = (" · AI pairs: " + ("all" if a.get("user_id") is None else ", ".join(a.get("ai_pairs") or [])
                                           or "none")) if ai_trading() else ""
            st.caption(f"{a.get('open_trades') or 0} open trade(s) · {a.get('pending_approvals') or 0} waiting"
                       + ai_pairs)
            if st.button("View", key=f"ov_{a['id']}", icon=":material/open_in_new:"):
                _go_to(None if a["id"] == 1 else a["id"])


# --------------------------------------------------------------------------- Instruments (FR-39)


def _risk_update(api, update: dict, comment: str) -> int | None:
    """Fields of the risk config saved as a new version (the bots reload it; client bots within a minute)."""
    owner = api.scoped(None)
    risk = _call(owner.get, "/configs/risk")
    if not risk:
        return None
    data = {k: v for k, v in risk["data"].items() if k != "version"}
    r = _call(owner.post, "/configs/risk", {"data": {**data, **update}, "comment": comment})
    return r["version"] if r else None


def _save_risk(api, update: dict, comment: str, msg: str) -> None:
    version = _risk_update(api, update, comment)
    if version is not None:
        _done(f"{msg} Saved as risk version {version}.")


def _live_default(api) -> None:
    """The risk per trade of live client accounts whose client kept "Default" (the administrator's choice)."""
    risk = _call(api.scoped(None).get, "/configs/risk") or {}
    data = risk.get("data") or {}
    ceiling = (data.get("limits") or {}).get("risk_per_trade_pct")
    current = data.get("live_default_risk_pct")
    with ui.card("Default risk for live client accounts"):
        st.caption("Used by a client account allowed to trade live while its client keeps \"Default\" in Settings; "
                   f"never above the risk per trade ({ceiling:g}%). A client's own value always wins. Below the "
                   "broker's minimum lot (0.01) the risk config's minimum-lot rule decides whether the trade is "
                   "taken." if ceiling else "Used by live client accounts whose client kept \"Default\".")
        c = st.columns([2, 1], vertical_alignment="bottom")
        unset = c[0].checkbox(f"Same as the risk per trade ({ceiling:g}%)" if ceiling else "Same as the risk per "
                              "trade", value=current is None, key="live_def_unset")
        pct = c[0].number_input("Risk per trade % for live client accounts", min_value=0.01,
                                max_value=float(ceiling or 100), value=float(current or min(ceiling or 0.5, 0.5)),
                                step=0.01, key="live_def_pct", disabled=unset)
        if c[1].button("Save", key="live_def_save", icon=":material/save:"):
            _save_risk(api, {"live_default_risk_pct": None if unset else pct},
                       "default risk for live client accounts", "Default risk for live client accounts saved.")


def _caps_update(api, edits: dict[str, float | None], auto_symbols: list[str] | None = None) -> int | None:
    """Spread caps (and the pairs the AI trades by itself) are risk settings: saved as a new risk config version (the
    bots reload it)."""
    risk = _call(api.scoped(None).get, "/configs/risk")
    if not risk:
        return None
    syms = {k: dict(v) for k, v in (risk["data"].get("symbols") or {}).items()}
    for sym, cap in edits.items():
        syms.setdefault(sym, {})["max_spread_points"] = cap
    update: dict = {"symbols": syms}
    what = [f"spread caps: {', '.join(edits)}"] if edits else []
    if auto_symbols is not None:
        update["ai"] = {**(risk["data"].get("ai") or {}), "auto_symbols": auto_symbols}
        what.append("AI trades by itself: " + (", ".join(auto_symbols) or "no pair"))
    return _risk_update(api, update, "Administration → Instruments: " + "; ".join(what))


INST_COLS = [1.5, 2.7, 1.5, 1.7, 1.4]  # pair, strategies, AI, spread cap, offer to clients


def _instrument_row(i: dict) -> tuple[bool, bool, float | None]:
    """One pair: what it is, whether the AI trades it by itself, its spread cap and whether client accounts may trade
    it (all edited in place)."""
    sym = i["symbol"]
    with st.container(border=True):
        c = st.columns(INST_COLS, vertical_alignment="center")
        with c[0]:
            st.markdown(f"**{sym}**")
            st.html(_muted("watched" if i["watched"] else "not on the watchlist"))
        c[1].markdown(", ".join(tables.strategy_label(n) for n in i["strategies"]) or ":gray[no strategy]")
        ai = bool(i["ai_auto"])
        if ai_trading():  # retired (FR-44): the AI trades no pair, so nothing to tick
            ai = c[2].checkbox("By itself", value=ai, key=f"aiauto_{sym}",
                               help="In Auto with the AI scanner on, the AI trades this pair by itself; otherwise "
                                    "its ideas here are paper trades (Approve: Yes/No)")
        cap = c[3].number_input(f"{sym} spread cap", min_value=0.0, value=float(i["max_spread_points"] or 0.0),
                                step=1.0, key=f"cap_{sym}", label_visibility="collapsed",
                                help="Points; 0 = no cap, and then every order on this pair is blocked")
        offer = c[4].checkbox("Offer", value=bool(i["offered"]), key=f"offer_{sym}",
                              help="Client accounts may trade this pair (the rule strategies' signals)")
    return offer, ai, (cap or None)


GRADES = ("strong", "moderate", "weak")
SESSIONS = ("Sydney", "Tokyo", "London", "New York")


def _int_field(col, label: str, current: int | None, help: str, key: str, hi: int = 20) -> int:
    return int(col.number_input(label, min_value=1, max_value=hi, value=int(current or 1), step=1, key=key, help=help))


def _trade_frequency(api, t: dict) -> None:
    """How often the bot may trade (FR-41): the rule strategies' and the AI scanner's limits, saved as one risk
    config version. The administrator sets the values; the defaults are the rules before 2026-11-01."""
    ai, lim = t.get("ai") or {}, t.get("limits") or {}
    with ui.card("How often the bot trades"):
        def pct(key: str) -> str:
            return f"{lim[key]:g}%" if lim.get(key) else "not set"

        st.caption("More trades also put more at risk at the same time: each trade risks the risk per trade "
                   f"({pct('risk_per_trade_pct')}), and only the daily loss limit ({pct('max_daily_loss_pct')}) and "
                   f"the drawdown limit ({pct('max_drawdown_pct')}) stop a losing run. The rule strategies, the AI "
                   "and scalping each count their own trades per pair per day.")
        c = st.columns(3)
        rules_day = _int_field(c[0], "Rule strategies: trades per pair per day", t.get("rule_trades_per_day"),
                               "Rule strategies and manual test trades", "tf_rules_day")
        per_pair = _int_field(c[1], "Open trades per pair (rules + AI)", lim.get("max_open_trades_per_symbol"),
                              "Above 1, the AI and the strategies can hold several trades on one pair", "tf_per_pair")
        total = _int_field(c[2], "Open trades in total", lim.get("max_open_trades_total"),
                           "Across every pair, rules and AI", "tf_total", hi=50)
        new_ai = dict(ai)  # AI trading retired (FR-44): its limits stay as they are, without fields
        if ai_trading():
            c = st.columns(3)
            ai_day = _int_field(c[0], "AI: trades per pair per day", ai.get("max_trades_per_symbol_per_day"),
                                "The AI scanner's own count", "tf_ai_day")
            ai_scan = _int_field(c[1], "AI: ideas acted on per scan", ai.get("max_per_scan"),
                                 "The best ideas of each hourly scan, by grade; the rest are paper trades",
                                 "tf_ai_scan", hi=10)
            ai_open = _int_field(c[2], "AI: trades open or waiting at once", ai.get("max_open"),
                                 "A waiting entry plan holds one too", "tf_ai_open")
        c = st.columns(3)
        scalp_day = _int_field(c[2], "Scalping: trades per pair per day", t.get("scalp_trades_per_day"),
                               "Scalping on Gold's own count (Strategies → Scalping on Gold)", "tf_scalp_day", hi=50)
        scopes = {"pair": "One count per pair, shared by all rule strategies",
                  "strategy_pair": "Each rule strategy its own count per pair (as the lab tested them)"}
        current_scope = t.get("rule_trades_scope") or "pair"
        scope = c[0].selectbox("Rule strategies: whose turn the daily count is", list(scopes),
                               index=list(scopes).index(current_scope if current_scope in scopes else "pair"),
                               format_func=scopes.get, key="tf_scope",
                               help="Shared: the first strategy to fire on a pair takes the day, the others are "
                                    "blocked. Own count: every strategy gets the trades its backtest assumed.")
        if ai_trading():
            grades = c[0].multiselect("AI: grades it trades by itself", GRADES, default=ai.get("auto_grades") or [],
                                      key="tf_grades", help="Other grades ask Yes/No (entry plans: paper)")
            sessions = c[1].multiselect("AI: scan sessions", SESSIONS, default=ai.get("sessions") or [],
                                        key="tf_sessions", help="More sessions: more trades, and more AI calls")
            new_ai = {**ai, "max_trades_per_symbol_per_day": ai_day, "max_per_scan": ai_scan, "max_open": ai_open,
                      "auto_grades": grades, "sessions": sessions}
        if st.button("Save trade limits", key="tf_save", icon=":material/save:"):
            limits = dict(lim)
            for k, v in (("max_open_trades_per_symbol", per_pair), ("max_open_trades_total", total)):
                if lim.get(k) is not None or v != 1:  # an unset limit stays unset unless changed
                    limits[k] = v
            _save_risk(api, {"max_trades_per_symbol_per_day": rules_day, "scalp_trades_per_symbol_per_day": scalp_day,
                             "trades_per_day_scope": scope, "limits": limits, "ai": new_ai},
                       "trade limits from Administration → Instruments", "Trade limits saved.")


def _opt_field(col, label: str, current, help: str, key: str, hi: float = 100.0, step: float = 1.0,
               fmt: str = "%g") -> float | None:
    """A number field where 0 means off (saved as null)."""
    v = col.number_input(label, min_value=0.0, max_value=float(hi), value=float(current or 0), step=step, key=key,
                         help=help + " 0 = off.", format=fmt)
    return v or None


def _loss_brakes(api, t: dict) -> None:
    """Portfolio brakes (FR-49): weekly loss, open risk, currency cap, per-strategy pauses and the drift auto-pause.
    All off by default; the administrator switches them on, saved as one risk config version."""
    b = t.get("brakes") or {}
    sp = b.get("strategy_pause") or {}
    with ui.card("Brakes"):
        st.caption("Each brake is off until you set it. The daily loss and drawdown limits (Settings) stay as they "
                   "are; these add a weekly limit, a cap on the risk open at once, a currency cap, and pauses per "
                   "strategy and pair that switch a pair off by itself (you switch it back on from the Live page).")
        c = st.columns(3)
        weekly = _opt_field(c[0], "Weekly loss limit (%)", b.get("max_weekly_loss_pct"),
                            "The bot's own trades since Monday; hit -> Off.", "brk_weekly", step=0.5)
        open_risk = _opt_field(c[1], "Max risk open at once (%)", b.get("max_open_risk_pct"),
                               "Open positions' risk to their stops plus the new trade's, % of equity.", "brk_open",
                               step=0.5)
        cap = _opt_field(c[2], "Currency cap (trades per currency direction)", b.get("max_same_currency_direction"),
                         "No new entry when this many open trades already hold the same currency the same way "
                         "(EURUSD sell + GBPUSD sell are both long USD).", "brk_cap", hi=20)
        c = st.columns(3)
        losses = _opt_field(c[0], "Pause a pair after N losses in a row", sp.get("max_consecutive_losses"),
                            "Closed live trades of that strategy and pair.", "brk_losses", hi=50)
        day_r = _opt_field(c[1], "Pause a pair after R lost today", sp.get("max_daily_loss_r"),
                           "Summed R of that strategy and pair's trades closed today.", "brk_day_r", hi=50,
                           step=0.5)
        auto = c[2].toggle("Drift auto-pause", value=bool(b.get("drift_auto_pause")), key="brk_drift",
                           help="Once a trading day, switch off a live pair whose average R is at least two standard "
                                "errors below its backtest's (20+ trades). Off: the daily Telegram message with its "
                                "switch-off buttons only.")
        if st.button("Save brakes", key="brk_save", icon=":material/save:"):
            _save_risk(api, {"max_weekly_loss_pct": weekly, "max_open_risk_pct": open_risk,
                             "max_same_currency_direction": None if cap is None else int(cap),
                             "strategy_pause": {"max_consecutive_losses": None if losses is None else int(losses),
                                                "max_daily_loss_r": day_r},
                             "drift_auto_pause": bool(auto)},
                       "brakes from Administration → Instruments", "Brakes saved.")


def instruments() -> None:
    api = _api()
    ui.header("Instruments", ("Every pair the bot knows and how often the bot trades. Tick By itself for the pairs "
                              "the AI trades by itself in Auto, Offer for the pairs client accounts may trade (rule "
                              "signals and AI; each client picks its AI pairs among them) and set each pair's spread "
                              "cap, then Save changes.") if ai_trading() else
              ("Every pair the bot knows and how often the bot trades. Tick Offer for the pairs client accounts may "
               "trade and set each pair's spread cap, then Save changes. AI trading is retired: the bot trades its "
               "rule strategies only."))
    _note()
    t = _call(api.get, "/admin/instruments")
    if not t:
        return
    _trade_frequency(api, t)
    _loss_brakes(api, t)
    rows = t.get("instruments") or []
    offered_now = t.get("offered") or []
    if not offered_now:
        st.info("Nothing is offered to client accounts yet, so they cannot trade any pair. Tick Offer below.",
                icon=":material/info:")
    head = st.columns(INST_COLS)
    for col, title in zip(head, ["pair", "strategies", "AI trades it by itself (Auto)" if ai_trading() else "",
                                 "spread cap (points)", "offer to clients"], strict=True):
        col.caption(title)
    offered, auto, caps = [], [], {}
    for i in rows:
        offer, ai, cap = _instrument_row(i)
        if offer:
            offered.append(i["symbol"])
        if ai:
            auto.append(i["symbol"])
        if cap != i["max_spread_points"]:
            caps[i["symbol"]] = cap
    blocked = [s for s in offered if (caps.get(s, next(i["max_spread_points"] for i in rows if i["symbol"] == s))
                                      is None)]
    if blocked:
        st.warning("Offered without a spread cap, so every order on it stays blocked: " + ", ".join(blocked),
                   icon=":material/block:")
    auto_now = sorted(i["symbol"] for i in rows if i["ai_auto"])
    auto_changed = sorted(auto) != auto_now
    changed = offered != offered_now or bool(caps) or auto_changed
    st.caption(f"Client list version {t.get('version') or '-'}, risk config v{t.get('risk_version')}. Saved changes "
               "reach client bots within a minute. See an account's current spreads on its Live → Market watch. "
               "Crypto is not listed: the bot does not trade it.")
    if st.button("Save changes", type="primary", icon=":material/save:", key="inst_save", disabled=not changed):
        done = []
        if offered != offered_now:
            r = _call(api.put, "/admin/instruments", {"symbols": offered})
            if r is None:
                return
            done.append("pairs offered to clients: " + (", ".join(offered) or "none"))
        if caps or auto_changed:
            version = _caps_update(api, caps, sorted(auto) if auto_changed else None)
            if version is None:
                return
            done.append(" and ".join(w for w, on in (("spread caps", caps), ("AI pairs", auto_changed)) if on)
                        + f" (risk version {version})")
        _done("Saved " + "; ".join(done) + ".")
