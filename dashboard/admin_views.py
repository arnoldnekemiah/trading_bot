"""The administrator's pages (FR-28, FR-39, FR-40, FR-51): the Overview of every account and what needs attention,
Instruments (per-pair settings), Users (invite, access, login and security, role, activity, suspend or withdraw),
Accounts (status, risk, live trading, MT5) and the Audit log. Every action goes through the API, which audits it.
Buttons, never toggles that send: these pages must not change anything on a rerun; anything that locks someone out
or costs real money asks to confirm first."""

from __future__ import annotations

import html
from datetime import UTC, date, datetime, time

import streamlit as st

from bot import commands
from dashboard import fmt, reads, tables, ui
from dashboard.common import (
    ACCOUNT_TONE,
    MODE_LABEL,
    USER_TONE,
    account_badges,
    act,
    ask_confirm,
    call,
    confirmed,
    confirming,
    done,
    go_to,
    is_live,
    note,
    owner_api,
    owner_of,
    saved_note,
)
from dashboard.common import me as common_me


def _until(d: date | None) -> str | None:
    """End of that day, UTC (access ends after it)."""
    return datetime.combine(d, time.max, UTC).isoformat() if d else None


def _muted(text: str) -> str:
    """Grey text as HTML: markdown would turn an email into a link."""
    return f'<div class="nk-muted">{html.escape(text)}</div>'


# --------------------------------------------------------------------------- Overview (FR-40, FR-51)


def _attention(a, rows: list[dict]) -> None:
    users = call(a.get, "/admin/users") or []
    audit = call(a.get, "/audit", action="strategy_paused_losses,strategy_paused_daily_r,strategy_paused_drift",
                 limit=50) or []
    items = tables.attention_items(rows, users, audit, datetime.now(UTC))
    with ui.card(f"Needs attention · {len(items)}" if items else "Needs attention"):
        if not items:
            st.caption("Nothing waits for you: every bot is online, nothing to activate or answer.")
            return
        for i, item in enumerate(items[:12]):
            left, right = st.columns([6, 1], vertical_alignment="center")
            with left:
                ui.badges([(item["text"], item["tone"], item["icon"])])
            if right.button("Open", key=f"att_{i}", icon=":material/arrow_forward:", type="tertiary"):
                go_to(item["page"], **item["state"])
        if len(items) > 12:
            st.caption(f"... and {len(items) - 12} more.")


def overview() -> None:
    a = owner_api()
    ui.header("Overview", "Every account at a glance, and what needs you now. View opens an account's Live page.")
    rows = call(a.get, "/admin/accounts") or []
    if not rows:
        ui.empty("No accounts yet.", ":material/dashboard:")
        return
    online = sum(1 for r in rows if r.get("online"))
    c = st.columns(4)
    ui.kpi(c[0], "Accounts", len(rows), help=f"{sum(1 for r in rows if r['status'] == 'active')} active")
    ui.kpi(c[1], "Bots online", f"{online} / {len(rows)}")
    ui.kpi(c[2], "Live (real money)", sum(1 for r in rows if is_live(r)))
    ui.kpi(c[3], "Waiting for a Yes/No", sum(r.get("pending_approvals") or 0 for r in rows))
    _attention(a, rows)
    cols = st.columns(3)
    for i, r in enumerate(rows):
        with cols[i % 3], st.container(border=True):
            ui.card_title(f"#{r['id']} {ui.account_label(r)} · {owner_of(r)}")
            ui.badges(account_badges(r))
            pnl, pct = r.get("pnl_today"), r.get("pnl_pct")
            st.markdown(f"**{fmt.money(r.get('equity'), r.get('currency') or '')}** equity · today "
                        f"{ui.signed(pnl)}" + (f" ({pct:+.2f}%)" if pct is not None else ""))
            extra = []
            if r.get("spread_paused"):
                extra.append(f"paused for spread: {', '.join(r['spread_paused'])}")
            if r.get("missed_candles"):
                extra.append(f"{r['missed_candles']} missed candle(s)")
            if r.get("disconnects_today"):
                extra.append(f"{r['disconnects_today']} MT5 disconnect(s)")
            st.caption(" · ".join([f"{r.get('open_trades') or 0} open trade(s)",
                                   f"{r.get('pending_approvals') or 0} waiting", *extra]))
            if st.button("View", key=f"ov_{r['id']}", icon=":material/open_in_new:"):
                go_to("live", account=None if r["id"] == 1 else r["id"])


# --------------------------------------------------------------------------- Instruments (FR-39, FR-46)


INST_COLS = [1.4, 2.6, 1.5, 1.5, 1.3]  # pair, strategies, spread cap, deviation, offer to clients


def _instrument_row(i: dict) -> tuple[bool, float | None, int | None]:
    """One pair: what it is, its spread cap, its order deviation and whether client accounts may trade it."""
    sym = i["symbol"]
    with st.container(border=True):
        c = st.columns(INST_COLS, vertical_alignment="center")
        with c[0]:
            st.markdown(f"**{sym}**")
            st.html(_muted("watched" if i["watched"] else "not on the watchlist"))
        c[1].markdown(", ".join(tables.strategy_label(n) for n in i["strategies"]) or ":gray[no strategy]")
        cap = c[2].number_input(f"{sym} spread cap", min_value=0.0, value=float(i["max_spread_points"] or 0.0),
                                step=1.0, key=f"cap_{sym}", label_visibility="collapsed",
                                help="Points; 0 = no cap, and then every order on this pair is blocked")
        dev = c[3].number_input(f"{sym} deviation", min_value=0, value=int(i.get("deviation_points") or 0), step=1,
                                key=f"dev_{sym}", label_visibility="collapsed",
                                help="Max price deviation a market order accepts, in points (FR-46). 0 = half the "
                                     "spread cap, at least 10.")
        offer = c[4].checkbox("Offer", value=bool(i["offered"]), key=f"offer_{sym}",
                              help="Client accounts may trade this pair (the rule strategies' signals)")
    return offer, (cap or None), (int(dev) or None)


def instruments() -> None:
    a = owner_api()
    ui.header("Instruments", "Every pair the bot knows: its spread cap, its order deviation, and whether client "
                             "accounts may trade it. Change the rows, then Save changes.")
    note()
    t = call(a.get, "/admin/instruments")
    if not t:
        return
    left, right = st.columns([5, 1.4], vertical_alignment="center")
    left.caption("How often the bot trades, the loss limits and the brakes are on Risk & limits.")
    if right.button("Risk & limits", key="inst_go_risk", icon=":material/shield:", width="stretch"):
        go_to("risk_limits")
    rows = t.get("instruments") or []
    offered_now = t.get("offered") or []
    if not offered_now:
        st.info("Nothing is offered to client accounts yet, so they cannot trade any pair. Tick Offer below.",
                icon=":material/info:")
    head = st.columns(INST_COLS)
    for col, title in zip(head, ["pair", "strategies", "spread cap (points)", "deviation (points)",
                                 "offer to clients"], strict=True):
        col.caption(title)
    offered, caps, devs = [], {}, {}
    for i in rows:
        offer, cap, dev = _instrument_row(i)
        if offer:
            offered.append(i["symbol"])
        if cap != i["max_spread_points"]:
            caps[i["symbol"]] = cap
        if dev != i.get("deviation_points"):
            devs[i["symbol"]] = dev
    now_cap = {i["symbol"]: i["max_spread_points"] for i in rows}
    blocked = [s for s in offered if caps.get(s, now_cap.get(s)) is None]
    if blocked:
        st.warning("Offered without a spread cap, so every order on it stays blocked: " + ", ".join(blocked),
                   icon=":material/block:")
    changed = offered != offered_now or bool(caps) or bool(devs)
    st.caption(f"Client list version {t.get('version') or '-'}, risk config v{t.get('risk_version')}. Saved changes "
               "reach client bots within a minute. See an account's current spreads on its Live → Market watch. "
               "Crypto is not listed: the bot does not trade it.")
    # FR-54: a pair that trades (a strategy on it, or offered to clients) and loses its cap blocks its orders and
    # switches a trading bot Off: that asks first
    strategies = {i["symbol"]: i["strategies"] for i in rows}
    uncapped = sorted(s for s, cap in caps.items() if cap is None and (strategies.get(s) or s in offered))
    body = {"symbols": offered, "caps": caps, "deviations": devs, "base_risk_version": t.get("risk_version")}
    if not confirming("inst_save"):
        if st.button("Save changes", type="primary", icon=":material/save:", key="inst_save", disabled=not changed):
            if uncapped:
                ask_confirm("inst_save", **body)
            else:
                _save_instruments(a, body, offered != offered_now)
    elif (parked := confirmed("inst_save", f"{', '.join(uncapped) or 'These pairs'}: without a spread cap every "
                                           "order is blocked, and a bot in Approve or Auto goes Off.",
                              f"{commands.CONFIRM}: save without the cap")) is not None:
        _save_instruments(a, parked, parked["symbols"] != offered_now)


def _save_instruments(a, body: dict, list_changed: bool) -> None:
    """One request for everything the page changed: the API validates it all, then saves the client list and the
    risk config's per-pair values together (both or neither) and asks the bot to reload once."""
    res = call(a.put, "/admin/instruments", body)
    if res is None:
        return
    reads.clear()
    caps, devs = body.get("caps") or {}, body.get("deviations") or {}
    saved = (["pairs offered to clients: " + (", ".join(body["symbols"]) or "none")] if list_changed else []) + \
        ([f"spread caps: {', '.join(caps)}"] if caps else []) + ([f"deviation: {', '.join(devs)}"] if devs else [])
    text = "Saved " + "; ".join(saved) + (f" (risk version {res['risk_version']})" if caps or devs else "")
    if caps or devs:
        done(*saved_note(text, res.get("reload")))
    done(text + ".")


# --------------------------------------------------------------------------- Users (FR-28, FR-51)


def _invite_form(a) -> None:
    n = st.session_state.get("invite_form_n", 0)  # a new form key empties the fields after a successful invite
    with st.expander("Invite someone", icon=":material/person_add:", expanded=False), \
            st.form(f"invite_{n}", border=False):
        c = st.columns([3, 2, 2, 1.4], vertical_alignment="bottom")
        email = c[0].text_input("Email", key=f"inv_email_{n}")
        name = c[1].text_input("Name", placeholder="optional", key=f"inv_name_{n}")
        until = c[2].date_input("Access until", value=None, min_value=date.today(), help="Empty: no end date",
                                key=f"inv_until_{n}")
        role = c[3].selectbox("Role", ["client", "admin"], key=f"inv_role_{n}",
                              help="Administrators see and change everything: every account, risk and user.")
        sure = st.checkbox("I understand: an administrator sees and changes everything", key=f"inv_sure_{n}")
        if st.form_submit_button("Create invite link", type="primary", icon=":material/person_add:"):
            if role == "admin" and not sure:
                st.error("Tick the box to invite an administrator.", icon=":material/error:")
            else:
                r = call(a.post, "/admin/users", {"email": email, "name": name or None, "access_until": _until(until),
                                                  "role": role})
                if r:
                    st.session_state["last_invite"] = (r["email"], r["invite_url"])
                    st.session_state["invite_form_n"] = n + 1
                    st.session_state["user_pick"] = r["id"]
                    st.rerun()
    if last := st.session_state.get("last_invite"):
        st.success(f"Invite link for **{last[0]}**: send it yourself (WhatsApp, Telegram, email). It works once, "
                   f"for 7 days; they choose a password and set up 2FA there.", icon=":material/link:")
        st.code(last[1], language=None)


def _user_badges(u: dict) -> list[tuple]:
    items = [(u["status"], USER_TONE.get(u["status"], "gray")),
             (u["role"], "violet" if u["role"] == "admin" else "blue", ":material/shield_person:"),
             ("2FA on" if u.get("mfa") else "no 2FA yet", "green" if u.get("mfa") else "gray",
              ":material/verified_user:"),
             ("Telegram linked" if u.get("telegram_linked") else "no Telegram", "green" if u.get("telegram_linked")
              else "gray", ":material/send:"),
             (f"{u.get('accounts', 0)} account(s)", "blue", ":material/account_balance:")]
    if u.get("locked"):
        items.append((f"login locked {int((u.get('lock_seconds') or 0) / 60) + 1} min", "red", ":material/lock:"))
    if u.get("invite_pending"):
        items.append((f"invite until {fmt.local(u['invite_expires_at'], False)[:10]}", "orange", ":material/link:"))
    return items


def _user_accounts(u: dict, accounts: list[dict]) -> None:
    mine = [x for x in accounts if x.get("user_id") == u["id"]]
    if not mine:
        st.caption("No MT5 account yet: they connect one on their My account page.")
        return
    for x in mine:
        left, right = st.columns([6, 1.3], vertical_alignment="center")
        with left:
            st.markdown(f"**#{x['id']} {ui.account_label(x)}** · MT5 {x.get('mt5_login') or '-'}")
            ui.badges(account_badges(x))
        if right.button("Manage", key=f"uacct_{x['id']}", icon=":material/edit:", width="stretch"):
            go_to("accounts", manage=x["id"])


def _access_tab(a, u: dict) -> None:
    uid = u["id"]
    c = st.columns(2)
    with c[0]:
        name = st.text_input("Name", u.get("name") or "", key=f"uname_{uid}")
        if st.button("Save name", key=f"uname_save_{uid}", icon=":material/badge:",
                     disabled=name.strip() == (u.get("name") or "")):
            act(a.patch, f"/admin/users/{uid}", {"name": name.strip() or None}, f"Name of {u['email']} saved.")
    with c[1]:
        current = fmt.parse(u.get("access_until"))
        no_end = st.checkbox("No end date", value=current is None, key=f"noend_{uid}")
        day = st.date_input("Access until (end of that day, UTC)", value=current.date() if current else date.today(),
                            key=f"until_{uid}", disabled=no_end)
        ending = not no_end and day <= date.today()
        sure = True
        if ending:
            st.warning("That ends their access today or already: they are logged out and their bots stop within a "
                       "minute.", icon=":material/warning:")
            sure = st.checkbox("Yes, end their access", key=f"until_sure_{uid}")
        if st.button("Save access", key=f"save_until_{uid}", icon=":material/event:", disabled=not sure):
            act(a.patch, f"/admin/users/{uid}", {"access_until": None if no_end else _until(day)},
                f"Access of {u['email']} saved.")


def _security_tab(a, u: dict) -> None:
    uid = u["id"]
    c = st.columns(2)
    with c[0]:
        st.markdown("**New invite link**")
        st.caption("Sets a new password through a one-time link (7 days): for a forgotten password, or an invite "
                   "that ran out. It replaces any older link; the current password keeps working until the link is "
                   "used.")
        sure = st.checkbox("Make a new link", key=f"reinv_sure_{uid}", disabled=u["status"] == "suspended")
        if st.button("New invite link", key=f"reinvite_{uid}", icon=":material/link:", disabled=not sure):
            r = call(a.post, f"/admin/users/{uid}/reinvite")
            if r:
                st.session_state["last_invite"] = (r["email"], r["invite_url"])
                done(f"New invite link for {u['email']} (top of the page).")
        if u["status"] == "suspended":
            st.caption("Lift the suspension first (Suspend / withdraw).")
        st.markdown("**Login lock**")
        if u.get("locked"):
            st.caption("Locked after 5 wrong passwords or codes in 15 minutes; it opens by itself after that.")
            if st.button("Clear the lock", key=f"unlock_{uid}", icon=":material/lock_open:"):
                act(a.post, f"/admin/users/{uid}/unlock", None, f"Login of {u['email']} unlocked.")
        else:
            st.caption("Not locked.")
    with c[1]:
        st.markdown("**Two-step verification**")
        sure_2fa = st.checkbox("They lost their phone", key=f"sure2fa_{uid}", disabled=not u.get("mfa"))
        if st.button("Reset 2FA", key=f"reset2fa_{uid}", icon=":material/phonelink_erase:",
                     disabled=not (u.get("mfa") and sure_2fa)):
            act(a.post, f"/admin/users/{uid}/reset-2fa", None,
                f"2FA of {u['email']} removed: they set it up again at their next login.")
        st.markdown("**Telegram**")
        if u.get("telegram_linked"):
            sure_tg = st.checkbox("Unlink their chat", key=f"tg_sure_{uid}")
            if st.button("Unlink Telegram", key=f"tg_unlink_{uid}", icon=":material/link_off:", disabled=not sure_tg):
                act(a.post, f"/admin/users/{uid}/telegram-unlink", None,
                    f"Telegram of {u['email']} unlinked: they link again from My account.")
        else:
            st.caption("Not linked: they link it from My account → Telegram.")


def _role_tab(a, u: dict, me: dict) -> None:
    uid = u["id"]
    if me.get("user_id") == uid:
        st.caption("This is you: another administrator changes your role.")
        return
    other = "client" if u["role"] == "admin" else "admin"
    st.markdown(f"**{u['email']}** is a **{u['role']}**.")
    if other == "admin":
        st.warning("An administrator sees and changes everything: every account, the risk settings and the users.",
                   icon=":material/warning:")
    else:
        st.caption("As a client they see only their own accounts.")
    sure = st.checkbox(f"Make them a {other}", key=f"role_sure_{uid}")
    if st.button(f"Change to {other}", key=f"role_{uid}", icon=":material/swap_horiz:", disabled=not sure):
        act(a.patch, f"/admin/users/{uid}", {"role": other}, f"{u['email']} is now a {other}.")


def _activity_tab(a, u: dict) -> None:
    rows = call(a.get, f"/admin/users/{u['id']}/activity", limit=100) or []
    if not rows:
        ui.empty("No activity recorded yet.", ":material/history:")
        return
    st.dataframe(tables.audit_frame(rows), hide_index=True,
                 column_config={"details": st.column_config.TextColumn(width="large")})


def _suspend_tab(a, u: dict, me: dict) -> None:
    uid = u["id"]
    if u["status"] == "suspended":
        if not u.get("accepted"):
            st.caption("They never accepted their invite: restoring them makes a new invite link.")
            if st.button("Restore with a new invite link", key=f"activate_{uid}", type="primary",
                         icon=":material/how_to_reg:"):
                r = call(a.post, f"/admin/users/{uid}/activate")
                if r:
                    st.session_state["last_invite"] = (r["email"], r["invite_url"])
                    done(f"{u['email']} restored: send them the new invite link (top of the page).")
        else:
            with_accounts = st.checkbox("Also re-activate their accounts", value=True, key=f"act_accts_{uid}",
                                        disabled=not u.get("accounts"),
                                        help="Their suspended accounts with an MT5 login and password start again "
                                             "(in Off).")
            if st.button("Activate user", key=f"activate_{uid}", type="primary", icon=":material/how_to_reg:"):
                r = call(a.post, f"/admin/users/{uid}/activate", {"accounts": with_accounts})
                if r:
                    done(f"{u['email']} can log in again" + (f"; accounts {r.get('accounts_activated')} active."
                                                              if r.get("accounts_activated") else "."))
    elif me.get("user_id") == uid:
        st.caption("This is you: another administrator suspends you.")
    else:
        st.caption("No login, no Telegram; each of their accounts is suspended and its bot goes Off (open positions "
                   "keep their SL/TP at the broker).")
        sure = st.checkbox("I understand", key=f"suresus_{uid}")
        if st.button("Suspend user", key=f"suspend_{uid}", disabled=not sure, icon=":material/block:"):
            r = call(a.post, f"/admin/users/{uid}/suspend")
            if r:
                done(f"{u['email']} suspended; bots: {r.get('accounts_stopped') or 'none running'}.")
    if not u.get("accepted") and not u.get("accounts"):
        st.divider()
        st.markdown("**Withdraw the invite**")
        st.caption("Removes them completely: they never set a password and have no account.")
        sure_w = st.checkbox("Withdraw it", key=f"withdraw_sure_{uid}")
        withdraw = st.button("Withdraw invite", key=f"withdraw_{uid}", icon=":material/person_remove:",
                             disabled=not sure_w)
        if withdraw and call(a.delete, f"/admin/users/{uid}") is not None:
            st.session_state.pop("user_pick", None)
            st.session_state.pop("last_invite", None)
            done(f"Invite of {u['email']} withdrawn.")


def _user_panel(a, u: dict, accounts: list[dict], me: dict) -> None:
    with ui.card(f"{u['email']}" + (f" · {u['name']}" if u.get("name") else "")):
        ui.badges(_user_badges(u))
        st.caption(f"Created {fmt.short(u.get('created_at'))} · last login "
                   f"{fmt.short(u.get('last_login_at')) if u.get('last_login_at') else 'never'} · access "
                   + (f"until {fmt.local(u['access_until'], False)[:10]}" if u.get("access_until") else "no end date"))
        _user_accounts(u, accounts)
        tabs = st.tabs(["Access", "Login & security", "Role", "Activity", "Suspend / withdraw"], key=f"utabs_{u['id']}")
        with tabs[0]:
            _access_tab(a, u)
        with tabs[1]:
            _security_tab(a, u)
        with tabs[2]:
            _role_tab(a, u, me)
        with tabs[3]:
            _activity_tab(a, u)
        with tabs[4]:
            _suspend_tab(a, u, me)


def users() -> None:
    a = owner_api()
    ui.header("Users", "Invite people, choose when their access ends, help them back in, change roles, suspend them. "
                       "Everyone logs in with a password and an authenticator code.")
    note()
    rows = call(a.get, "/admin/users") or []
    c = st.columns(5)
    ui.kpi(c[0], "Users", len(rows))
    ui.kpi(c[1], "Active", sum(1 for u in rows if u["status"] == "active"))
    ui.kpi(c[2], "Invited", sum(1 for u in rows if u["status"] == "invited"))
    ui.kpi(c[3], "Suspended", sum(1 for u in rows if u["status"] == "suspended"))
    ui.kpi(c[4], "Logins locked", sum(1 for u in rows if u.get("locked")))
    _invite_form(a)
    if not rows:
        ui.empty("No users yet: invite someone above.", ":material/group:")
        return
    st.dataframe(tables.users_frame(rows).style.map(lambda v: ui.tone_css(USER_TONE.get(v, "gray")),
                                                    subset=["status"])
                 .map(lambda v: ui.tone_css("red") if v == "locked" else "", subset=["login"]), hide_index=True)
    ids = [u["id"] for u in rows]
    if st.session_state.get("user_pick") not in ids:
        st.session_state["user_pick"] = ids[0]
    uid = st.selectbox("User", ids, key="user_pick",
                       format_func=lambda i: next(f"{u['email']} · {u['status']}" for u in rows if u["id"] == i))
    accounts = call(a.get, "/admin/accounts") or []
    _user_panel(a, next(u for u in rows if u["id"] == uid), accounts, common_me(a))


# --------------------------------------------------------------------------- Accounts (FR-28, FR-51)


COLS = [2.5, 2.0, 2.4, 1.5, 1.0, 1.5]  # account, MT5, state, equity, type, Manage


def _account_row(x: dict) -> None:
    """One account in the list: what it is and its state at a glance; Edit opens the dialog."""
    aid = x["id"]
    with st.container(border=True):
        c = st.columns(COLS, vertical_alignment="center")
        with c[0]:
            st.markdown(f"**#{aid} {ui.account_label(x)}**")
            st.html(_muted(owner_of(x)))
        c[1].markdown(f"{x.get('mt5_login') or '-'}  \n:gray[{x.get('mt5_server') or '-'}]")
        with c[2]:
            ui.badges([(x["status"], ACCOUNT_TONE.get(x["status"], "gray")),
                       ("online" if x.get("online") else "offline", "green" if x.get("online") else "gray",
                        ":material/smart_toy:"),
                       (MODE_LABEL.get(x.get("mode"), x.get("mode") or "?"), ui.mode_tone(x.get("mode")))])
        c[3].markdown(fmt.money(x.get("equity"), x.get("currency") or ""))
        with c[4]:
            ui.badges([("LIVE" if is_live(x) else "demo", "orange" if is_live(x) else "blue")] if x.get("trade_mode")
                      else [("live allowed" if x.get("allow_live") else "demo only",
                             "orange" if x.get("allow_live") else "gray")])
        if c[5].button("Edit", key=f"amanage_{aid}", icon=":material/edit:", width="stretch"):
            st.session_state["manage_account"] = aid


def _status_risk(a, x: dict, ceiling: float | None) -> None:
    aid = x["id"]
    c = st.columns(2)
    with c[0]:
        st.markdown("**Status**")
        if x["status"] != "active":
            st.caption("Activating lets its bot start; it starts in Off and its client chooses the mode. The client "
                       "gets a Telegram message.")
            if st.button("Activate", key=f"aact_{aid}", type="primary", icon=":material/play_circle:"):
                act(a.post, f"/admin/accounts/{aid}/activate", None, f"Account #{aid} activated.")
        elif aid != 1:
            st.caption("Its bot goes Off; open positions keep their SL/TP unless 'close on suspend' is set.")
            sure = st.checkbox("I understand", key=f"asure_{aid}")
            if st.button("Suspend", key=f"asus_{aid}", disabled=not sure, icon=":material/block:"):
                r = call(a.post, f"/admin/accounts/{aid}/suspend")
                if r:
                    done(f"Account #{aid} suspended ({r.get('bot')}).")
        else:
            st.caption("Account 1 is the administrator's own bot: switch it Off on the Live page instead.")
    with c[1]:
        st.markdown("**Risk**")
        default = x.get("default_risk_pct", ceiling)
        use_default = st.checkbox(f"Default risk per trade ({default:g}%)" if default else "Default risk per trade",
                                  value=x.get("risk_pct") is None, key=f"adef_{aid}",
                                  help="The default for live client accounts is set on Risk & limits.")
        pct = st.number_input("Risk per trade %", min_value=0.01, max_value=float(ceiling or 100),
                              value=float(x.get("risk_pct") or ceiling or 0.5), step=0.05, key=f"apct_{aid}",
                              disabled=use_default)
        close = st.checkbox("Close its positions when suspended", value=bool(x.get("close_on_suspend")),
                            key=f"aclose_{aid}")
        if st.button("Save", key=f"asave_{aid}", icon=":material/save:"):
            act(a.patch, f"/admin/accounts/{aid}", {"risk_pct": None if use_default else pct,
                                                     "close_on_suspend": close}, f"Account #{aid} saved.")


def _live_switch(a, x: dict) -> None:
    """Live (real-money) trading for a client account: off by default, an explicit confirmed choice each way."""
    aid, live = x["id"], bool(x.get("allow_live"))
    ui.badges([("live allowed: real money" if live else "demo only", "orange" if live else "gray",
                ":material/warning:" if live else ":material/science:")])
    st.caption("Its bot also needs ALLOW_LIVE=true on the trading server. Allowing takes effect when its bot next "
               "starts; withdrawing puts a running bot Off within a minute and refuses every live order.")
    sure = st.checkbox("I understand: real money on the client's account" if not live else "I understand",
                       key=f"alive_sure_{aid}")
    if st.button("Withdraw live trading" if live else "Allow live trading", key=f"alive_{aid}", disabled=not sure,
                 icon=":material/block:" if live else ":material/warning:"):
        act(a.patch, f"/admin/accounts/{aid}", {"allow_live": not live},
            f"Account #{aid}: live trading {'withdrawn' if live else 'allowed'}.")


def _mt5_tab(a, x: dict) -> None:
    aid = x["id"]
    c = st.columns(2)
    with c[0]:
        label = st.text_input("Name", x.get("label") or "", key=f"alabel_{aid}")
        if st.button("Rename", key=f"arename_{aid}", icon=":material/badge:",
                     disabled=not label.strip() or label.strip() == (x.get("label") or "")):
            act(a.patch, f"/admin/accounts/{aid}", {"label": label.strip()}, f"Account #{aid} renamed.")
        st.caption(f"MT5 {x.get('mt5_login') or '-'} on {x.get('mt5_server') or '-'} · password "
                   f"{'on file' if x.get('password_on_file') else 'not stored'}")
    with c[1]:
        if x.get("user_id") is None:
            st.caption("The administrator's own MT5 login is in the server's .env, not stored here.")
            return
        with st.form(f"apw_{aid}", border=False, clear_on_submit=True):
            pw = st.text_input("New MT5 password", type="password", help="After the client changed it at Exness. "
                               "It is sealed at once; nobody can read it back.")
            if st.form_submit_button("Replace MT5 password", icon=":material/key:") and pw:
                act(a.post, f"/accounts/{aid}/password", {"password": pw}, f"Account #{aid}: MT5 password replaced.")
        if st.button("Open its user", key=f"auser_{aid}", icon=":material/person:", type="tertiary"):
            go_to("users", user=x["user_id"])


def _manage(a, x: dict, ceiling: float | None) -> None:
    """The account's settings in a pop-up. Every button saves through the API, then the page re-reads and the
    dialog closes."""
    aid = x["id"]

    @st.dialog(f"#{aid} {ui.account_label(x)}", width="large",
               on_dismiss=lambda: st.session_state.pop("manage_account", None))
    def dialog() -> None:
        ui.badges(account_badges(x))
        risk = f"risk {x['risk_pct']:g}%" if x.get("risk_pct") else "default risk"
        st.html(_muted(f"{owner_of(x)} · {risk} · equity {fmt.money(x.get('equity'), x.get('currency') or '')}"))
        client = x.get("user_id") is not None
        tabs = st.tabs(["Status & risk", "Live trading", "MT5"] if client else ["Status & risk", "MT5"],
                       key=f"mtabs_{aid}")
        with tabs[0]:
            _status_risk(a, x, ceiling)
        if client:
            with tabs[1]:
                _live_switch(a, x)
        with tabs[-1]:
            _mt5_tab(a, x)

    dialog()


def accounts() -> None:
    a = owner_api()
    ui.header("Accounts", "Every MT5 account. Clients connect theirs; it waits for you to activate it. Live trading "
                          "stays off for a client account until you allow it. Edit opens an account's settings.")
    note()
    rows = call(a.get, "/admin/accounts") or []
    if not rows:
        ui.empty("No accounts yet.", ":material/account_balance:")
        return
    pending = [x for x in rows if x["status"] == "pending"]
    if pending:
        st.info(f"{len(pending)} account(s) waiting for activation: "
                + ", ".join(f"#{x['id']} {ui.account_label(x)}" for x in pending), icon=":material/hourglass_top:")
    head = st.columns(COLS)
    for col, title in zip(head, ["account", "MT5", "state", "equity", "type", ""], strict=True):
        col.caption(title)
    for x in rows:
        _account_row(x)
    picked = next((x for x in rows if x["id"] == st.session_state.get("manage_account")), None)
    if picked is not None:
        _manage(a, picked, common_me(a).get("risk_ceiling_pct"))


# --------------------------------------------------------------------------- Audit log (FR-18, FR-24, FR-51)


def _activity(a, accts: list[dict]) -> None:
    groups = ["All", *tables.AUDIT_GROUPS, "Commands", "Other"]
    with st.container(border=True):
        c = st.columns([3, 2, 2, 1], vertical_alignment="bottom")
        group = c[0].pills("What", groups, default="All", key="au_group") or "All"
        ids = [None] + [x["id"] for x in accts]
        names = {None: "every account", **{x["id"]: f"#{x['id']} {ui.account_label(x)}" for x in accts}}
        account = c[1].selectbox("Account", ids, format_func=names.get, key="au_account")
        actor = c[2].text_input("Who (exact)", key="au_actor", placeholder="e.g. ann@example.com")
        limit = c[3].number_input("Rows", min_value=50, max_value=2000, value=200, step=50, key="au_limit")
    actions = ",".join(tables.AUDIT_GROUPS[group]) if group in tables.AUDIT_GROUPS else None
    rows = call(a.get, "/audit", action=actions, account=account, actor=actor.strip() or None, limit=int(limit)) or []
    if group in ("Commands", "Other"):
        rows = [r for r in rows if tables.audit_group(str(r.get("action") or "")) == group]
    if not rows:
        ui.empty("Nothing recorded for this filter.", ":material/history:")
        return
    st.dataframe(tables.audit_frame(rows), hide_index=True,
                 column_config={"details": st.column_config.TextColumn(width="large")})


def audit() -> None:
    """What happened on every account and to every user: who did what, the bots' fall-backs and refusals, errors."""
    a = owner_api()
    ui.header("Audit log", "Every action, by whom and from where (dashboard, Telegram, the bot itself); mode "
                           "changes, refusals and errors of every account.")
    accts = call(a.get, "/admin/accounts") or []
    tabs = st.tabs(["Activity", "Mode changes", "Refused", "Errors"], key="au_tabs")
    with tabs[0]:
        _activity(a, accts)
    with tabs[1]:
        ids = [x["id"] for x in accts] or [1]
        names = {x["id"]: f"#{x['id']} {ui.account_label(x)}" for x in accts}
        pick = st.selectbox("Mode changes of", ids, format_func=lambda i: names.get(i, f"#{i}"), key="er_account")
        modes = call(a.scoped(pick).get, "/mode-changes", limit=100) or []
        fallback = next((r for r in modes if r.get("to_mode") == "off" and r.get("actor") == "system"
                         and r.get("source") != "boot"), None)
        if fallback:
            st.warning(f"Last automatic fall-back to Off: {fmt.local(fallback.get('time'))} · "
                       f"{fallback.get('reason')}", icon=":material/report:")
        st.caption("Every switch between Off, Watch, Approve and Auto, who made it and why (automatic fall-backs say "
                   "which limit or failure caused them).")
        df = tables.mode_changes_frame(modes)
        st.dataframe(df.style.map(lambda v: ui.tone_css(ui.mode_tone(v)), subset=["from_mode", "to_mode"]),
                     hide_index=True, column_config={"reason": st.column_config.TextColumn(width="large")})
    with tabs[2]:
        refused = call(a.get, "/audit", action="mode_change_refused", limit=50) or []
        if refused:
            st.dataframe(tables.refusals_frame(refused), hide_index=True)
        else:
            ui.empty("No refused mode changes.", ":material/check_circle:")
    with tabs[3]:
        errs = call(a.get, "/errors", limit=100) or []
        if errs:
            st.dataframe(tables.errors_frame(errs), hide_index=True,
                         column_config={"message": st.column_config.TextColumn(width="large")})
        else:
            ui.empty("No errors recorded.", ":material/check_circle:")
