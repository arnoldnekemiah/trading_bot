"""The trading pages every role shares (FR-19 to FR-21, FR-34, FR-46 to FR-51): Live, Signals, Journal and Analytics
of one account, in the Neketrader look (dashboard/ui.py). Clients see their own account; the administrator any
account they pick in the sidebar. Every action goes through the API; the bot applies and audits it.

The administrator's own pages live in strategy_views (Strategies, Lab & drift, Config editor), risk_views (Risk &
limits) and admin_views (Overview, Instruments, Users, Accounts, Audit log)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pandas as pd
import streamlit as st

from bot import commands
from bot.news import IMPACT_ICON, affected_symbols, feed_text, guard_text
from dashboard import charts, fmt, reads, tables, ui
from dashboard.client import Api
from dashboard.common import (
    MODE_HELP,
    MODE_LABEL,
    MODES,
    api,
    ask_confirm,
    call,
    command,
    confirmed,
    confirming,
    go_to,
    is_admin,
    last_result,
    pending_panel,
)

# --------------------------------------------------------------------------- Live (FR-19)


def _status_badges(s: dict, state: dict) -> list[tuple]:
    acc = state.get("account") or {}
    online, conn, age = s.get("online"), state.get("connected"), s.get("heartbeat_age_s")
    items = [("Bot online" if online else "Bot OFFLINE", "green" if online else "red", ":material/smart_toy:")]
    if not online:  # the state is the last one a stopped bot published: its MT5 link is not known now (FR-54)
        items.append(("MT5: unknown (bot offline)", "gray", ":material/lan:"))
    else:
        items.append(("MT5 connected" if conn else "MT5 disconnected", "green" if conn else "red", ":material/lan:"))
    if acc:
        demo = acc.get("trade_mode") == "demo"
        items.append((f"{str(acc.get('trade_mode', '?')).title()} #{acc.get('login', '?')}",
                      "blue" if demo else "orange", ":material/account_balance:"))
    if state.get("scalping"):  # read-only here: switched on the Strategies page (FR-43)
        items.append((f"Scalping ON · {', '.join(state['scalping'])}", "green", ":material/bolt:"))
    if age is not None:
        late = age > (s.get("stale_after_s") or 20)
        items.append((f"heartbeat {fmt.age(age)}" if late else f"heartbeat {age:.0f}s",
                      "red" if late else "gray" if age < 10 else "orange", ":material/favorite:"))
    return items


def _stale_warning(s: dict, state: dict) -> None:
    """The bot is offline but its last state is still there: say so, before anyone reads it as current."""
    if s.get("online") or not state:
        return
    try:
        when = f"from {fmt.local(datetime.fromtimestamp(float(state['ts']), UTC), False)} Kampala"
    except (KeyError, TypeError, ValueError):
        when = "the bot published"
    st.warning(f"Showing the last state {when}: the bot is offline, so prices, positions and mode are not "
               "current. Open trades keep their SL/TP at the broker.", icon=":material/cloud_off:")


def _next_event(state: dict) -> str:
    now = datetime.now(UTC)
    syms = sorted(set(state.get("enabled_symbols") or []) | set(state.get("watchlist") or []))
    for e in state.get("calendar") or []:
        t = datetime.fromisoformat(e["time"]).astimezone(UTC)
        if e.get("impact") == "high" and t > now:
            mins = int((t - now).total_seconds() // 60)
            pairs = ", ".join(affected_symbols(e["currency"], syms)) or "no pair you trade"
            return (f"**{e['currency']} {e['title']}** in {mins // 60}h {mins % 60:02d}m, "
                    f"{fmt.local(e['time'], False)[11:16]} Kampala · affects {pairs}")
    return "No high-impact event ahead in the calendar."


def _approvals(a: Api) -> None:
    """Yes/No requests first on the page: they expire within minutes."""
    approvals = call(a.get, "/approvals") or []
    if not approvals:
        return
    ui.card_title(f"Waiting for your answer · {len(approvals)}")
    for p in approvals:
        with st.container(border=True):
            left, yes, no = st.columns([5, 1, 1], vertical_alignment="center")
            secs = max(0, int(p.get("expires_ts", 0) - datetime.now(UTC).timestamp()))
            with left:
                buy = p["side"] == "buy"
                ui.badges([(p["side"].upper(), "green" if buy else "red",
                            ":material/trending_up:" if buy else ":material/trending_down:"),
                           (p["symbol"], "blue"), (tables.strategy_label(p.get("strategy")), "gray"),
                           (f"expires in {secs}s", "orange", ":material/timer:")])
                st.markdown(f"**{p.get('volume')} lots @ {p['entry']}** · SL {p['sl']} · TP {p['tp']}  \n"
                            f"{p.get('reason', '')}")
                st.caption(p.get("risk", ""))
            if yes.button(commands.APPROVE_YES, key=f"ap_{p['signal_id']}", type="primary", icon=":material/check:",
                          width="stretch"):
                command(a.post, f"/signals/{p['signal_id']}/approve", wait="Sending the order…",
                        what=f"Yes on {p['side'].upper()} {p['symbol']}")
                reads.clear_status()
            if no.button(commands.APPROVE_NO, key=f"rj_{p['signal_id']}", icon=":material/close:", width="stretch"):
                command(a.post, f"/signals/{p['signal_id']}/reject", what=f"No on {p['side'].upper()} {p['symbol']}")
                reads.clear_status()


def _budget_bars(budget: dict) -> None:
    """Every loss limit and brake that is set, as a share used (FR-10, FR-49)."""
    bars = [("daily_loss_used", "Daily loss limit"), ("drawdown_used", "Max drawdown")]
    if budget.get("weekly_loss_used") is not None:
        bars.append(("weekly_loss_used", "Weekly loss limit"))
    if budget.get("open_risk_used") is not None:
        bars.append(("open_risk_used", "Risk open at once"))
    for key, label in bars:
        v = budget.get(key)
        st.progress(min(max(v or 0.0, 0.0), 1.0),
                    text=f"{label}: {fmt.pct(v) + ' used' if v is not None else 'not set'}")


def _trades_today_help(lim: dict) -> str:
    per = "each rule strategy its own count" if lim.get("rule_trades_scope") == "strategy_pair" else \
        "one count shared by the rule strategies"
    return (f"Rule setups and test trades: up to {lim.get('rule_trades_per_day') or 1} per pair a day ({per}); "
            f"scalping: up to {lim.get('scalp_trades_per_day') or 1} per pair a day, counted apart. Set on "
            "Risk & limits.")


def _viewed_account() -> dict | None:
    """The account this page shows, from who is logged in (dashboard/app.py keeps it in the session)."""
    accounts = (st.session_state.get("me") or {}).get("accounts") or []
    wanted = st.session_state.get("account_id") or (1 if is_admin() else None)
    return next((x for x in accounts if x.get("id") == wanted), None)


def _not_running_yet(acct: dict | None) -> bool:
    """A pending or suspended account has no bot to show or to command: say why instead of an OFFLINE page with
    blank numbers (FR-54)."""
    status = (acct or {}).get("status")
    if status not in ("pending", "suspended"):
        return False
    name = f"#{acct['id']} {ui.account_label(acct)}"
    ui.header("Live", name, [(status, "orange" if status == "pending" else "red", ":material/hourglass_top:")])
    if status == "pending":
        st.info(("This account is waiting to be activated (Accounts → Edit → Activate). " if is_admin() else
                 f"This account is waiting for {ui.ADMIN} to activate it. ") + "Its bot then starts in Off.",
                icon=":material/hourglass_top:")
    else:
        st.warning(("This account is suspended (Accounts → Edit). " if is_admin() else
                    f"This account is suspended by {ui.ADMIN}. ") + "Its bot is Off and takes no commands; open "
                   "trades keep their SL/TP at the broker.", icon=":material/block:")
    return True


def _why_off(a: Api) -> None:
    """Above the 2 s refresh (FR-56): why the bot is Off, for the administrator and for a client alike. Since
    when and what switched it (itself, with its reason: a limit or a fault; a person; or a restart, with the mode
    in force before it), that open trades are still managed, and any close it keeps trying. After a restart,
    and only then, a Resume button for the last mode a person chose (bot.commands.resume_offer, the rule Telegram
    uses; the API applies it): resuming Auto asks to Confirm like any switch to Auto. After a limit or a fault
    there is no Resume: the reason is shown and the mode is chosen again deliberately, below."""
    s = reads.status(a)
    if not s or not s.get("online"):
        return  # offline: the panel says so, and the last state is not the present
    state = {**(s.get("state") or {}), "mode": s.get("mode", "off")}
    for line in tables.retry_lines(state):
        st.warning(line, icon=":material/sync_problem:")
    tone, lines = tables.off_reason_lines(state, datetime.now(UTC))
    if not lines:
        return
    resume = s.get("resume") or {}
    left, right = st.columns([4, 1.4], vertical_alignment="center") if resume else (st.container(), None)
    box = left.error if tone == "red" else left.info
    box("  \n".join(lines), icon=":material/power_settings_new:")
    if not resume:
        if tone == "red":
            st.caption("Nothing resumes by itself. When you have looked at the reason, choose the mode again below.")
        return
    mode = resume["mode"]
    if right.button(f"Resume {MODE_LABEL.get(mode, mode)}", key="resume_mode", type="primary",
                    icon=":material/play_arrow:", width="stretch", disabled=confirming("mode")):
        body = {"mode": mode, "reason": "resumed after a restart"}
        if commands.needs_confirm("set_mode", body, state["mode"]):
            ask_confirm("mode", bot_mode=state["mode"], **body)  # the Mode card below asks, as for any Auto
        else:
            _send(a, "/mode", body, what=f"Resume {MODE_LABEL.get(mode, mode)}")
    own = not (is_admin() and st.session_state.get("account_id"))
    right.caption(("Your last choice. " if own else "The mode last chosen for this account. ")
                  + f"Valid until {fmt.short(resume.get('valid_until'))}.")


def _seen(account, s: dict) -> tuple:
    """What of the bot's status the parts drawn outside the 2 s refresh depend on (the Mode card, the controls,
    the "why it is Off" banner): when any of it changes elsewhere, the page is redrawn once."""
    state = s.get("state") or {}
    why = state.get("off_reason") or {}
    return (account, s.get("mode", "off"), bool(s.get("online")), why.get("at"), (s.get("resume") or {}).get("mode"),
            len(state.get("close_retrying") or []), bool(state.get("managing_in_off")))


def live() -> None:
    a = api()
    if _not_running_yet(_viewed_account()):
        return
    account = getattr(a, "account", None)
    _why_off(a)

    @st.fragment(run_every="2s")
    def status_panel() -> None:
        if not st.session_state.get("token"):  # the session ended (expired, suspended): back to the login, not an
            st.rerun()  # error every 2 s from a refresh that still holds the old token (FR-54)
        s = call(reads.status, a, strict=True)
        if s is None:
            return
        state = s.get("state") or {}
        acc = state.get("account") or {}
        today = state.get("today") or {}
        budget = state.get("risk_budget") or {}
        mode = s.get("mode", "off")
        online = bool(s.get("online"))
        # the Mode card, the controls and the "why it is Off" banner are drawn outside this refresh: when the
        # bot's mode, its being online or its reason for being Off changed elsewhere (Telegram, a fall-back to
        # Off, a restart), redraw the page once. A read, never a send.
        seen, now_seen = st.session_state.get("live_seen"), _seen(account, s)
        st.session_state["live_seen"] = now_seen
        if seen is not None and seen[0] == account and seen != now_seen:
            st.rerun()
        ui.header("Live", f"Kampala {fmt.local(datetime.now(UTC))} · broker "
                          f"{fmt.broker(state.get('server_time'), state.get('broker_offset_s', 0))}",
                  _status_badges(s, state))
        if state:
            ui.badges(tables.fidelity_items(state))  # FR-46 / FR-50: how faithfully it runs today
        _stale_warning(s, state)
        _approvals(a)

        c = st.columns(5)
        if online:
            ui.kpi(c[0], "Mode", MODE_LABEL.get(mode, mode).upper(), help=MODE_HELP.get(mode))
        else:  # a stopped bot's mode key is its last one: a restarted bot always starts in Off (FR-54)
            ui.kpi(c[0], "Mode", "OFFLINE", help=f"Last published: {MODE_LABEL.get(mode, mode)}. A restarted bot "
                                                  "starts in Off.")
        ui.kpi(c[1], f"Equity · {acc.get('currency', '')}".rstrip(" ·"), fmt.money(acc.get("equity")),
               help=f"Balance {fmt.money(acc.get('balance'))}. Lots are sized from the current equity.",
               chart=reads.equity_spark(a))
        pnl, pct = today.get("pnl"), today.get("pnl_pct")
        ui.kpi(c[2], "Today · bot trades", ui.signed(pnl), delta=f"{pct:+.2f}%" if pct is not None else None,
               help="Closed bot trades today plus the floating result of its open positions; the % counts each "
                    "trade against the equity it was sized on, so deposits and manual trades do not move it. "
                    "Account change today (incl. manual trades and deposits): "
                    f"{fmt.money(today.get('account_change'))}")
        ui.kpi(c[3], "Open trades", f"{budget.get('open_trades', 0)} / {budget.get('max_open_trades') or '-'}")
        per_sym, scalp_sym = today.get("trades_today") or {}, today.get("scalp_trades_today") or {}
        ui.kpi(c[4], "Trades today", sum(per_sym.values()) + sum(scalp_sym.values()),
               help=_trades_today_help(state.get("ai_limits") or {}))

        if state.get("risk_missing"):
            st.warning("Risk limits are not set, so Approve and Auto stay disabled. " +
                       ("Set them on Risk & limits: " + ", ".join(state["risk_missing"]) if is_admin()
                        else f"Waiting for {ui.ADMIN} to finish the risk settings."), icon=":material/warning:")
        left, right = st.columns([3, 2])
        with left, ui.card("Risk budget · bot trades only"):
            _budget_bars(budget)
            st.caption(guard_text(state.get("news_guard")))
            if feed_text(state.get("news_status")):
                st.warning(feed_text(state.get("news_status")), icon=":material/warning:")
        with right, ui.card("Next high-impact news"):
            st.markdown(_next_event(state))
            last_result()

        tabs = st.tabs(["Positions", "Market watch", "Calendar"], key="live_tabs")
        with tabs[0]:
            _positions(state)
        with tabs[1]:
            _market_watch(a, state)
        with tabs[2]:
            _events_panel(state)

    status_panel()
    pending_panel()  # a command the bot has not answered yet: its late answer, looked for every 3 s (FR-56)
    st.space("small")
    _controls(a)


def _positions(state: dict) -> None:
    pos = state.get("positions") or []
    if not pos:
        ui.empty("No open positions.", ":material/check_circle:")
        return
    df = pd.DataFrame(pos)
    df["opened"] = df["time"].map(fmt.short)
    df["opened by"] = df["ours"].map({True: "bot", False: "manual"})
    df["side"] = df["side"].map(lambda s: tables.SIDE_LABEL.get(s, s))
    cols = ["symbol", "side", "volume", "price_open", "price_current", "sl", "tp", "profit", "opened by", "opened",
            "ticket"]
    st.dataframe(ui.styled(df[[c for c in cols if c in df]], ("profit",),
                           {"profit": "{:+,.2f}", "volume": "{:.2f}", "price_open": fmt.price,
                            "price_current": fmt.price, "sl": fmt.price, "tp": fmt.price}), hide_index=True)


def _market_watch(a: Api, state: dict) -> None:
    # clients get caps and pairs from their bot's state: the strategy and risk configs are the administrator's
    admin = is_admin()
    if (state.get("instruments") or {}).get("offered") == []:  # a client account with nothing offered to it
        if admin:
            left, right = st.columns([4, 1.4], vertical_alignment="center")
            left.info("No pair is offered to client accounts yet, so this account cannot trade. Choose the pairs on "
                      "Instruments.", icon=":material/info:")
            if right.button("Choose pairs", key="mw_go_inst", icon=":material/currency_exchange:", width="stretch"):
                go_to("instruments")
        else:
            st.info(f"No pair is offered to your account yet: {ui.ADMIN} chooses them.", icon=":material/info:")
    rows = tables.market_watch(state, reads.caps(a) if admin else {}, reads.enabled(a) if admin else {})
    if not rows:
        ui.empty("No quotes yet: the bot publishes them while MT5 is connected.", ":material/query_stats:")
        return
    cols = st.columns(min(len(rows), 5))
    for i, r in enumerate(rows):
        with cols[i % len(cols)], st.container(border=True):
            st.html(f'<div class="nk-card-title"><span class="nk-dot" style="background:'
                    f'{charts.symbol_color(r["symbol"])}"></span>{r["symbol"]}</div>'
                    f'<div class="nk-big">{fmt.price(r["bid"])}</div>'
                    f'<div class="nk-muted">ask {fmt.price(r["ask"])}</div>')
            spread = f"spread {r['spread']:g}" + (f" / {r['cap']:g}" if r["cap"] else " (no cap)")
            items = [(spread, ui.spread_tone(r["spread"], r["cap"]), ":material/swap_vert:"),
                     (r["day_text"], "green" if r["trades_today"] else "gray")]
            if r["paused"]:
                items.append(("paused: wide spread", "orange", ":material/pause_circle:"))
            if r["scalping"]:
                items.append((f"scalps {r['scalp_today']}/{r['scalp_day_cap']}",
                              "green" if r["scalp_today"] else "gray", ":material/bolt:"))
            if r["open"]:
                items.append(("position open", "blue", ":material/work:"))
            if r["offered"] is False:
                items.append(("not offered", "gray", ":material/block:"))
            ui.badges(items)
            if admin:
                st.caption(" · ".join(r["strategies"]) or "no strategy on this pair")


def _events_panel(state: dict) -> None:
    """Upcoming economic events (FR-34) from the bot's state, with the instruments each one touches."""
    events = state.get("calendar") or []
    if not events:
        ui.empty("No high or medium-impact events in the next 48 h (or the bot has not loaded the calendar).",
                 ":material/event_available:")
        return
    syms = sorted(set(state.get("enabled_symbols") or []) | set(state.get("watchlist") or []))
    df = pd.DataFrame([{"Kampala": fmt.local(e["time"], False)[5:16],
                        "impact": f"{IMPACT_ICON.get(e['impact'], '')} {e['impact']}", "currency": e["currency"],
                        "event": e["title"], "affects": ", ".join(affected_symbols(e["currency"], syms)) or "-"}
                       for e in events])
    st.dataframe(df.style.map(lambda v: ui.tone_css(ui.IMPACT_TONE.get(v.split()[-1], "gray")), subset=["impact"]),
                 hide_index=True, column_config={"event": st.column_config.TextColumn(width="large")})
    st.caption(guard_text(state.get("news_guard")))


def _status_now(a: Api) -> dict:
    """What the controls need of the bot's status: its mode, whether it is online, and its state as the Confirm
    questions read it (open bot trades, demo or live). The same read the Live panel and the sidebar use
    (reads.status, FR-55)."""
    s = reads.status(a)
    if s is None:
        return {"mode": "off", "online": False, "state": {}}
    return {"mode": s.get("mode", "off"), "online": bool(s.get("online")),
            "state": {**(s.get("state") or {}), "mode": s.get("mode", "off")}}


def _send(a: Api, path: str, body: dict | None = None, wait: str = "Sending to the bot…",
          what: str | None = None) -> None:
    """One command from the controls: send, then redraw the page with the bot's new mode."""
    command(a.post, path, body, wait=wait, what=what)
    reads.clear_status()
    st.rerun()


def _controls(a: Api) -> None:
    """Mode, emergency stop and close all (FR-54). What only reduces risk is instant (Off, Watch, Approve, Stop);
    what adds risk or closes trades asks first (Auto, Stop and close, Close all): the rule is bot/commands.py,
    the same as in Telegram. Outside the 2 s refresh, so a question is never redrawn under the pointer."""
    now = _status_now(a)
    current, online, state = now["mode"], now["online"], now["state"]
    n = commands.bot_positions(state) if online else None
    if not online:
        st.info("The bot is offline: commands cannot reach it. Open trades keep their SL/TP at the broker.",
                icon=":material/cloud_off:")
    left, right = st.columns([3, 2])
    with left, ui.card("Mode"):
        choice = st.segmented_control("Switch the bot to", MODES, default=current, key=f"mode_pick_{current}",
                                      format_func=lambda m: f"{ui.MODE_ICON[m]} {MODE_LABEL[m]}",
                                      disabled=not online)
        st.caption(MODE_HELP.get(choice or current, ""))
        reason = st.text_input("Reason (goes to the audit log)", key="mode_reason", placeholder="optional",
                               disabled=not online)
        if not confirming("mode"):
            if st.button("Apply mode", type="primary", disabled=not online or choice in (None, current),
                         icon=":material/check:", key="mode_apply"):
                body = {"mode": choice, "reason": reason or None}
                if commands.needs_confirm("set_mode", body, current):
                    ask_confirm("mode", bot_mode=current, **body)  # reruns: the question replaces the button
                else:
                    _send(a, "/mode", body, what=commands.label("set_mode", body))
        elif (body := confirmed("mode", commands.confirm_question("set_mode", {"mode": "auto"}, state),
                                f"{commands.CONFIRM}: switch to Auto", bot_mode=current)) is not None:
            # `confirmed`: the API enforces the same rule for every client and asks whoever did not say so (428)
            _send(a, "/mode", {**body, "confirmed": True}, what=commands.label("set_mode", body))
    with right:
        with ui.card("Emergency"):
            ui.badges([("stops new entries at once", "red", ":material/warning:")])
            if not confirming("stop_close"):
                c1, c2 = st.columns(2)
                if c1.button("Stop", type="primary", disabled=not online, icon=":material/stop_circle:",
                             width="stretch", key="stop_now"):
                    _send(a, "/stop", {"close_positions": False, "reason": "stop from dashboard"},
                          wait="Stopping…", what=commands.label("stop", {}))
                if c2.button("Stop and close…", disabled=not online, icon=":material/cancel:", width="stretch",
                             key="stop_close"):
                    ask_confirm("stop_close", bot_mode=current)
                st.caption("Stop: mode Off now; open trades keep their SL/TP. Stop and close: also closes every "
                           "bot position at market.")
            elif confirmed("stop_close", commands.confirm_question("stop", {"close_positions": True}, state),
                           f"{commands.CONFIRM}: stop and close", bot_mode=current) is not None:
                _send(a, "/stop", {"close_positions": True, "reason": "stop from dashboard", "confirmed": True},
                      wait="Stopping and closing (up to 30 s)…",
                      what=commands.label("stop", {"close_positions": True}))
        with ui.card("Open positions"):
            if not confirming("close_all"):
                st.caption((f"{n} bot position(s) open. " if n is not None else "") + "Close all closes the bot's "
                           "positions at market and leaves the mode as it is.")
                if st.button("Close all…", disabled=not online or n == 0, icon=":material/cancel:",
                             key="close_all"):
                    ask_confirm("close_all", bot_mode=current)
            elif confirmed("close_all", commands.confirm_question("close_all", {}, state),
                           f"{commands.CONFIRM}: close all", bot_mode=current) is not None:
                _send(a, "/close-all", {"confirmed": True}, wait="Closing (up to 30 s)…",
                      what=commands.label("close_all"))


# --------------------------------------------------------------------------- filters


def _range_filters(prefix: str) -> tuple[str, str | None, str | None, str | None]:
    a = api()
    with st.container(border=True):
        c = st.columns([1, 2, 1], vertical_alignment="bottom")
        kind = c[0].segmented_control("Trades", ["live", "paper"], default="live", key=f"{prefix}_kind") or "live"
        rng = c[1].date_input("Period", (date.today() - timedelta(days=30), date.today()), key=f"{prefix}_range")
        syms = tables.symbol_choices([{"data": {"symbols": v}} for v in reads.enabled(a).values()])
        sym = c[2].selectbox("Symbol", ["all", *syms], key=f"{prefix}_sym")
    start = end = None
    if isinstance(rng, tuple) and len(rng) == 2:
        start = datetime.combine(rng[0], time.min, UTC).isoformat()
        end = datetime.combine(rng[1], time.max, UTC).isoformat()
    return kind, start, end, None if sym == "all" else sym


# --------------------------------------------------------------------------- Analytics (FR-20)

BREAKDOWNS = (("by_symbol", "Pair"), ("by_strategy", "Strategy"), ("by_close_reason", "Exit"),
              ("by_session", "Session"), ("by_weekday", "Weekday"), ("by_year", "Year"))


def _execution_card(m: dict) -> None:
    with ui.card("Costs and execution"):
        c = st.columns(4)
        c[0].metric("Avg spread at entry", f"{fmt.num(m.get('avg_spread_points'), 1)} pts")
        c[1].metric("Avg slippage", f"{fmt.num(m.get('avg_slippage_points'), 1)} pts")
        c[2].metric("Commission", fmt.money(m.get("commission")))
        c[3].metric("Swap", fmt.money(m.get("swap")))
        if any(m.get(k) is not None for k in ("avg_exit_slippage_points", "avg_latency_ms", "avg_mfe_r")):
            c = st.columns(4)
            c[0].metric("Avg exit slippage", f"{fmt.num(m.get('avg_exit_slippage_points'), 1)} pts",
                        help="Exit fill vs the stop/target level or the price asked; positive = worse")
            c[1].metric("Avg send-to-fill", f"{fmt.num(m.get('avg_latency_ms'), 0)} ms",
                        help=f"Order attempts per trade: {fmt.num(m.get('avg_attempts'), 2)}")
            c[2].metric("Best point (MFE)", f"{ui.signed(m.get('avg_mfe_r'))} R",
                        help=f"How far trades went in their favour on average. Losers alone: "
                             f"{ui.signed(m.get('losers_avg_mfe_r'))} R, the case for break-even or a partial "
                             "take-profit")
            c[3].metric("Worst point (MAE)", f"-{fmt.num(m.get('avg_mae_r'), 2)} R" if m.get("avg_mae_r") is not None
                        else "-", help=f"How far trades went against the entry first. Winners alone: "
                                       f"-{fmt.num(m.get('winners_avg_mae_r'), 2)} R")


def analytics() -> None:
    a = api()
    ui.header("Analytics", "Closed trades in the period: how often it wins, how much, and where the result comes "
                           "from.")
    kind, start, end, sym = _range_filters("an")
    m = call(a.get, "/stats", kind=kind, start=start, end=end, symbol=sym)
    if not m:
        return
    if not m.get("trades"):
        ui.empty("No closed trades in this period.", ":material/query_stats:")
        return
    unit = "R" if m.get("units") == "R" else ""
    c = st.columns(6)
    ui.kpi(c[0], "Trades", m["trades"], help=f"{m.get('wins', 0)} won, {m.get('losses', 0)} lost")
    ui.kpi(c[1], "Win rate", fmt.pct(m.get("win_rate")))
    ui.kpi(c[2], f"Net {unit}".strip(), ui.signed(m.get("net_profit")),
           help=f"Expectancy {fmt.num(m.get('expectancy'))} per trade")
    ui.kpi(c[3], "Profit factor", fmt.num(m.get("profit_factor")) if m.get("profit_factor") is not None else "∞ / -")
    ui.kpi(c[4], "Avg R", ui.signed(m.get("avg_r")))
    ui.kpi(c[5], "Max drawdown", f"{fmt.num(m.get('max_drawdown_pct'))}%" if m.get("max_drawdown_pct") is not None
           else "-")

    with st.container(border=True):
        # the bot's own trades only: deposits, withdrawals and manual trades are not in this curve
        tr = pd.DataFrame(call(a.get, "/trades", kind=kind, status="closed", start=start, end=end, symbol=sym,
                               limit=20000) or [])
        if len(tr):
            tr = tr.sort_values("close_time")
            x = [fmt.local(t, False) for t in tr["close_time"]]
            if kind == "live":
                net = tr.reindex(columns=["profit", "commission", "swap"]).fillna(0).sum(axis=1).cumsum()
                fig = charts.equity_curve(x, net.round(2).tolist(), "Bot net result (its own trades)",
                                          "account currency")
            else:
                fig = charts.equity_curve(x, tr["r_multiple"].cumsum().tolist(), "Cumulative R (paper)", "R")
            st.plotly_chart(fig, theme="streamlit")

    ui.card_title("Where the result comes from")
    for tab, (key, title) in zip(st.tabs([t for _, t in BREAKDOWNS], key="an_tabs"), BREAKDOWNS, strict=True):
        with tab:
            data = m.get(key, {})
            if key == "by_strategy":
                data = {tables.strategy_label(k): v for k, v in data.items()}
            fig = charts.signed_bars(data, f"Net by {title.lower()}", unit or "ccy")
            if fig:
                st.plotly_chart(fig, key=f"chart_{key}", theme="streamlit")
            else:
                st.caption("No data.")
            if key == "by_close_reason":
                st.caption("tp target · sl stop · be stop at entry · trail trailed stop · time time exit · stale "
                           "closed while going nowhere (FR-48) · manual closed by hand")

    _execution_card(m)
    c1, c2 = st.columns([3, 1], vertical_alignment="center")
    with c1, st.expander("Table view", icon=":material/table:"):
        rows = [{"group": f"{k.removeprefix('by_')}: {g}", **{x: v.get(x) for x in ("trades", "win_rate", "net_profit",
                                                                                   "avg_r")}}
                for k, _ in BREAKDOWNS for g, v in m.get(k, {}).items()]
        st.dataframe(ui.styled(pd.DataFrame(rows), ("net_profit", "avg_r"),
                               {"win_rate": "{:.0%}", "net_profit": "{:+,.2f}", "avg_r": "{:+.2f}"}), hide_index=True)
    if c2.button("PDF report", icon=":material/picture_as_pdf:", width="stretch"):
        pdf = call(a.get_bytes, "/reports/performance.pdf", start=start, end=end)
        if pdf:
            c2.download_button("Download", pdf, file_name=f"performance_{(end or '')[:10]}.pdf",
                               mime="application/pdf", type="primary", icon=":material/download:", width="stretch")


# --------------------------------------------------------------------------- Journal (FR-21)


def journal() -> None:
    a = api()
    ui.header("Journal", "Every trade with its chart, the signal that opened it and the MT5 order replies.")
    kind, start, end, sym = _range_filters("jr")
    rows = call(a.get, "/trades", kind=kind, start=start, end=end, symbol=sym, limit=500) or []
    if not rows:
        ui.empty("No trades in this period.", ":material/menu_book:")
        return
    s = tables.journal_summary(rows)
    c = st.columns(4)
    ui.kpi(c[0], "Trades", s["trades"], help=f"{s['open']} open, {s['closed']} closed")
    ui.kpi(c[1], "Win rate", fmt.pct(s["win_rate"]))
    ui.kpi(c[2], "Net (closed)", ui.signed(s["net"]))
    ui.kpi(c[3], "Net R (closed)", ui.signed(s["net_r"]))
    view = tables.journal_frame(rows)
    small = st.column_config.Column(width="small")
    sel = st.dataframe(ui.styled(view, ("R", "profit"), {"R": "{:+.2f}", "profit": "{:+,.2f}", "entry": fmt.price,
                                                        "exit": fmt.price}),
                       hide_index=True, on_select="rerun", selection_mode="single-row", key="jr_table",
                       column_config={"id": st.column_config.NumberColumn("#", width="small"), "side": small,
                                      "status": small, "R": small, "symbol": small, "exit reason": small})
    picked = sel.selection.rows if sel and sel.selection else []
    if not picked:
        st.caption("Select a trade to see it on the chart.")
        return
    trade_detail(a, int(view.iloc[picked[0]]["id"]))


def trade_detail(a: Api, trade_id: int) -> None:
    trade = call(a.get, f"/trades/{trade_id}")
    if not trade:
        return
    left, right = st.columns([2, 1])
    with left, st.container(border=True):
        if trade.get("chart"):
            st.plotly_chart(charts.trade_chart(trade["chart"], trade), key="jr_chart", theme="streamlit")
        else:
            st.caption("No chart stored for this trade yet (it is stored when the trade closes).")
    sig = trade.get("signal") or {}
    with right, ui.card(f"Trade #{trade['id']} · {trade['symbol']}"):
        buy = trade.get("side") == "buy"
        items = [(tables.SIDE_LABEL.get(trade.get("side"), trade.get("side")), "green" if buy else "red"),
                 (trade.get("status", "?"), ui.status_tone(trade.get("status"))),
                 (tables.strategy_label(trade.get("strategy")), "gray")]
        if trade.get("close_reason"):
            items.append((f"exit: {trade['close_reason']}", "gray"))
        ui.badges(items)
        c = st.columns(2)
        c[0].metric("Result", f"{ui.signed(trade.get('r_multiple'))} R")
        c[1].metric("Profit", ui.signed(trade.get("profit")))
        c = st.columns(2)
        c[0].metric("Slippage", f"{fmt.num(trade.get('slippage_points'), 1)} pts")
        c[1].metric("Spread at entry", f"{fmt.num(trade.get('spread_at_entry'), 1)} pts")
        if trade.get("mfe_r") is not None or trade.get("exit_slippage_points") is not None:
            c = st.columns(2)
            c[0].metric("Exit slippage", f"{fmt.num(trade.get('exit_slippage_points'), 1)} pts")
            mae = trade.get("mae_r")
            worst = "-" if mae is None else f"-{mae:.2f}"
            c[1].metric("Best / worst point", f"{ui.signed(trade.get('mfe_r'))} / {worst} R",
                        help="How far the trade went for and against the entry (MFE / MAE), against the stop")
        if trade.get("latency_ms") is not None:
            st.caption(f"Sent in {fmt.num(trade.get('latency_ms'), 0)} ms, {trade.get('attempts') or 1} attempt(s)")
        st.markdown(f"**Why:** {sig.get('reason', '-')}")
        versions = (f" · config v{trade.get('config_version')}, risk v{trade.get('risk_config_version')}"
                    if is_admin() else "")  # the administrator's config versions mean nothing to a client
        st.caption(f"Opened {fmt.local(trade.get('open_time'))} · closed {fmt.local(trade.get('close_time'))}  \n"
                   f"Signal {sig.get('mode', '-')} · {sig.get('status', '-')} ({sig.get('status_reason') or ''})"
                   + versions)
    if trade.get("orders"):
        with st.expander("MT5 order attempts and return codes", icon=":material/receipt_long:"):
            st.dataframe(pd.DataFrame(trade["orders"]), hide_index=True)


# --------------------------------------------------------------------------- Signals (FR-19)


def signals() -> None:
    a = api()
    ui.header("Signals", "Every signal the strategies produced, what the bot did with it and why. Blocked and failed "
                         "ones explain a quiet day.")
    with st.container(border=True):
        c = st.columns([1, 1], vertical_alignment="bottom")
        syms = tables.symbol_choices([{"data": {"symbols": v}} for v in reads.enabled(a).values()])
        sym = c[0].selectbox("Symbol", ["all", *syms], key="sg_sym")
        limit = c[1].number_input("Rows", min_value=50, max_value=2000, value=200, step=50, key="sg_limit")
    rows = call(a.get, "/signals", symbol=None if sym == "all" else sym, limit=int(limit)) or []
    if not rows:
        ui.empty("No signals yet. The bot checks each closed candle in Watch, Approve and Auto; signals appear when "
                 "a strategy's rules are met inside its entry hours.", ":material/notifications_none:")
        return
    counts = tables.status_counts(rows)
    status = st.pills("Status", ["all", *counts], default="all", key="sg_status",
                      format_func=lambda k: f"all · {len(rows)}" if k == "all" else f"{k} · {counts[k]}") or "all"
    shown = rows if status == "all" else [r for r in rows if r.get("status") == status]
    df = tables.signals_frame(shown)
    df["created_at"] = [fmt.short(r.get("created_at")) for r in shown]
    df["strategy"] = df["strategy"].map(tables.strategy_label)
    df["side"] = df["side"].map(lambda v: tables.SIDE_LABEL.get(v, v))
    df = ui.display(df.drop(columns=["id"]), {c: fmt.price for c in ("entry", "sl", "tp")})
    small = st.column_config.Column(width="small")
    st.dataframe(df.style.map(lambda v: ui.tone_css(ui.status_tone(v)), subset=["status"]), hide_index=True,
                 column_config={"status_reason": st.column_config.TextColumn("why", width="large"),
                                "created_at": st.column_config.TextColumn("time"), "side": small, "mode": small,
                                "decided_by": st.column_config.TextColumn("by", width="small")})
