"""Dashboard pages (FR-19 to FR-23, FR-34, FR-36, FR-37) in the Neketrader look (dashboard/ui.py). Every page talks
only to the API (dashboard/client.py); the bot applies and audits every action.

Clients see the same Live, Signals, Journal and Analytics pages for their own account (with their own AI scanner),
without the administrator's controls (Strategies, Settings, Administration): those are admin-only in the API too
(FR-40)."""

from __future__ import annotations

import difflib
from datetime import UTC, date, datetime, time, timedelta

import pandas as pd
import streamlit as st
import yaml

from bot.analysis import ai_trading
from bot.news import IMPACT_ICON, affected_symbols, feed_text, guard_text
from dashboard import charts, fmt, tables, ui
from dashboard.client import Api, ApiError

MODES = ["off", "watch", "approve", "auto"]
MODE_LABEL = {"off": "Off", "watch": "Watch", "approve": "Approve", "auto": "Auto"}
MODE_HELP = {"off": "Nothing trades. Analysis and the calendar still work.",
             "watch": "Every closed candle is checked and paper-traded; no orders are sent.",
             "approve": "Every signal asks you Yes/No here and in Telegram before an order is sent.",
             "auto": "Signals are sent within the risk limits."}


def _api() -> Api:
    return Api.from_session()


def _call(fn, *args, **kwargs):
    """Run an API call; show the error instead of crashing the page."""
    try:
        return fn(*args, **kwargs)
    except ApiError as e:
        st.error(str(e), icon=":material/error:")
        return None


def _report(result: dict | None) -> None:
    """Show a command result and keep it on screen across the Live page's auto-refresh."""
    if result is None:
        return
    ok, msg = bool(result.get("ok")), result.get("message", "")
    st.session_state["last_result"] = (ok, msg, datetime.now(UTC).timestamp())
    st.toast(msg, icon=":material/check_circle:" if ok else ":material/error:")


def _last_result() -> None:
    last = st.session_state.get("last_result")
    if last and datetime.now(UTC).timestamp() - last[2] < 60:
        (st.success if last[0] else st.error)(f"Last action: {last[1]}",
                                               icon=":material/check_circle:" if last[0] else ":material/error:")


# --------------------------------------------------------------------------- cached reads (keyed by API + token)


@st.cache_data(ttl=60, show_spinner=False)
def _enabled(_api: Api, key: tuple) -> dict[str, list[str]]:
    """{strategy: symbols} of every strategy config (1 + n API calls, so cached a minute)."""
    out = {}
    try:
        for n in _api.get("/configs") or []:
            if n != "risk":
                out[n] = list(((_api.get(f"/configs/{n}") or {}).get("data") or {}).get("symbols") or [])
    except ApiError:
        pass
    return out


@st.cache_data(ttl=60, show_spinner=False)
def _lab(_api: Api, key: tuple) -> dict[tuple[str, str], dict]:
    """The lab's verdict per (strategy, symbol) (FR-45), cached a minute."""
    try:
        return {(r.get("strategy"), r.get("symbol")): r for r in _api.get("/lab") or []}
    except ApiError:
        return {}


@st.cache_data(ttl=60, show_spinner=False)
def _caps(_api: Api, key: tuple) -> dict[str, float | None]:
    try:
        syms = ((_api.get("/configs/risk") or {}).get("data") or {}).get("symbols") or {}
    except ApiError:
        return {}
    return {s: (v or {}).get("max_spread_points") for s, v in syms.items()}


@st.cache_data(ttl=60, show_spinner=False)
def _profile(_api: Api, key: tuple) -> tuple[str, str] | None:
    try:
        return tables.active_profile(_api.get("/audit", action="config_profile", limit=5) or [])
    except ApiError:
        return None


@st.cache_data(ttl=60, show_spinner=False)
def _equity_spark(_api: Api, key: tuple) -> list[float]:
    try:
        rows = _api.get("/equity", start=(datetime.now(UTC) - timedelta(days=7)).isoformat()) or []
    except ApiError:
        return []
    return [r["equity"] for r in sorted(rows, key=lambda r: r["time"])][-60:]


@st.cache_data(ttl=30, show_spinner=False)
def _ai_trades_today(_api: Api, key: tuple) -> list[dict]:
    start = datetime.combine(datetime.now(UTC).date(), time.min, UTC).isoformat()
    try:
        return [t for t in (_api.get("/trades", kind="live", start=start) or []) if t.get("strategy") == "ai_chart"]
    except ApiError:
        return []


@st.cache_data(ttl=300, show_spinner=False)
def _ai_scorecard(_api: Api, key: tuple) -> list[dict]:
    try:
        return _api.get("/ai-scorecard", days=30) or []
    except ApiError:
        return []


def _k(api: Api) -> tuple:
    return (api.base, api.token, getattr(api, "account", None))


def _is_admin() -> bool:
    return st.session_state.get("role") == "admin"  # fail closed: no role, no administrator controls


# --------------------------------------------------------------------------- Live (FR-19)


def _status_badges(s: dict, state: dict) -> list[tuple]:
    acc = state.get("account") or {}
    online, conn, age = s.get("online"), state.get("connected"), s.get("heartbeat_age_s")
    items = [("Bot online" if online else "Bot OFFLINE", "green" if online else "red", ":material/smart_toy:"),
             ("MT5 connected" if conn else "MT5 disconnected", "green" if conn else "red", ":material/lan:")]
    if acc:
        demo = acc.get("trade_mode") == "demo"
        items.append((f"{str(acc.get('trade_mode', '?')).title()} #{acc.get('login', '?')}",
                      "blue" if demo else "orange", ":material/account_balance:"))
    if ai_trading():
        on = bool(state.get("ai_auto"))
        items.append((f"AI scanner {'ON' if on else 'off'}", "violet" if on else "gray", ":material/psychology:"))
    else:  # FR-44: the bot trades its rule strategies only
        items.append(("AI trading retired", "gray", ":material/psychology:"))
    if state.get("scalping"):  # read-only here: switched on the Strategies page (FR-43)
        items.append((f"Scalping ON · {', '.join(state['scalping'])}", "green", ":material/bolt:"))
    if age is not None:
        items.append((f"heartbeat {age:.0f}s", "gray" if age < 10 else "orange", ":material/favorite:"))
    return items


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


def _approvals(api: Api) -> None:
    """Yes/No requests first on the page: they expire within minutes."""
    approvals = _call(api.get, "/approvals") or []
    if not approvals:
        return
    ui.card_title(f"Waiting for your answer · {len(approvals)}")
    for a in approvals:
        with st.container(border=True):
            left, yes, no = st.columns([5, 1, 1], vertical_alignment="center")
            secs = max(0, int(a.get("expires_ts", 0) - datetime.now(UTC).timestamp()))
            with left:
                buy = a["side"] == "buy"
                ui.badges([(a["side"].upper(), "green" if buy else "red",
                            ":material/trending_up:" if buy else ":material/trending_down:"),
                           (a["symbol"], "blue"), (tables.strategy_label(a.get("strategy")), "gray"),
                           (f"expires in {secs}s", "orange", ":material/timer:")])
                st.markdown(f"**{a.get('volume')} lots @ {a['entry']}** · SL {a['sl']} · TP {a['tp']}  \n"
                            f"{a.get('reason', '')}")
                st.caption(a.get("risk", ""))
            if yes.button("Yes", key=f"ap_{a['signal_id']}", type="primary", icon=":material/check:",
                          width="stretch"):
                _report(_call(api.post, f"/signals/{a['signal_id']}/approve"))
            if no.button("No", key=f"rj_{a['signal_id']}", icon=":material/close:", width="stretch"):
                _report(_call(api.post, f"/signals/{a['signal_id']}/reject"))


def fidelity_text(state: dict) -> str:
    """One line on how faithfully the bot is running today (FR-46, FR-50): candles seen too late, MT5 link losses,
    pairs paused for a wide spread, the rollover its time exits follow."""
    paused = state.get("spread_paused") or {}
    parts = [f"{state.get('missed_candles', 0)} missed candle(s)",
             f"{state.get('disconnects_today', 0)} MT5 disconnect(s) today",
             ("paused for spread: " + ", ".join(sorted(paused))) if paused else "no pair paused for spread"]
    if state.get("rollover_utc"):
        parts.append(f"rollover {state['rollover_utc']} UTC ({state.get('trading_day', 'utc')} day)")
    return "Fidelity: " + " · ".join(parts) + "."


def live() -> None:
    api = _api()

    @st.fragment(run_every="2s")
    def status_panel() -> None:
        s = _call(api.get, "/status")
        if s is None:
            return
        state = s.get("state") or {}
        acc = state.get("account") or {}
        today = state.get("today") or {}
        budget = state.get("risk_budget") or {}
        mode = s.get("mode", "off")
        ui.header("Live", f"Kampala {fmt.local(datetime.now(UTC))} · broker "
                          f"{fmt.broker(state.get('server_time'), state.get('broker_offset_s', 0))}",
                  _status_badges(s, state))
        _approvals(api)

        c = st.columns(5)
        ui.kpi(c[0], "Mode", MODE_LABEL.get(mode, mode).upper(), help=MODE_HELP.get(mode))
        ui.kpi(c[1], f"Equity · {acc.get('currency', '')}".rstrip(" ·"), fmt.money(acc.get("equity")),
               help=f"Balance {fmt.money(acc.get('balance'))}. Lots are sized from the current equity.",
               chart=_equity_spark(api, _k(api)))
        pnl, pct = today.get("pnl"), today.get("pnl_pct")
        ui.kpi(c[2], "Today · bot trades", ui.signed(pnl), delta=f"{pct:+.2f}%" if pct is not None else None,
               help="Closed bot trades today plus the floating result of its open positions; the % counts each "
                    "trade against the equity it was sized on, so deposits and manual trades do not move it. "
                    "Account change today (incl. manual trades and deposits): "
                    f"{fmt.money(today.get('account_change'))}")
        ui.kpi(c[3], "Open trades", f"{budget.get('open_trades', 0)} / {budget.get('max_open_trades') or '-'}")
        per_sym, ai_sym = today.get("trades_today") or {}, today.get("ai_trades_today") or {}
        scalp_sym = today.get("scalp_trades_today") or {}
        lim = state.get("ai_limits") or {}
        ai_part = (f"the AI scanner: up to {lim.get('max_trades_per_symbol_per_day') or 1}, " if ai_trading()
                   else "")
        ui.kpi(c[4], "Trades today", sum(per_sym.values()) + sum(ai_sym.values()) + sum(scalp_sym.values()),
               help=f"Rule setups and test trades: up to {lim.get('rule_trades_per_day') or 1} per pair a day; "
                    f"{ai_part}scalping: up to {lim.get('scalp_trades_per_day') or 1} per pair a day, each counted "
                    "apart (Administration → Instruments).")

        if state.get("risk_missing"):
            st.warning("Risk limits are not set, so Approve and Auto stay disabled. " +
                       ("Set them on Strategies → Settings: " + ", ".join(state["risk_missing"]) if _is_admin()
                        else f"Waiting for {ui.ADMIN} to finish the risk settings."), icon=":material/warning:")
        left, right = st.columns([3, 2])
        with left, ui.card("Risk budget · bot trades only"):
            for key, label in (("daily_loss_used", "Daily loss limit"), ("drawdown_used", "Max drawdown")):
                v = budget.get(key)
                st.progress(min(max(v or 0.0, 0.0), 1.0),
                            text=f"{label}: {fmt.pct(v) + ' used' if v is not None else 'not set'}")
            st.caption(guard_text(state.get("news_guard")))
            if feed_text(state.get("news_status")):
                st.warning(feed_text(state.get("news_status")), icon=":material/warning:")
            st.caption(fidelity_text(state))
        with right, ui.card("Next high-impact news"):
            st.markdown(_next_event(state))
            _last_result()

        names = ["Positions", "Market watch", *(["AI scanner"] if ai_trading() else []), "Calendar"]
        tabs = dict(zip(names, st.tabs(names, key="live_tabs"), strict=True))
        with tabs["Positions"]:
            _positions(state)
        with tabs["Market watch"]:
            _market_watch(api, state)
        if "AI scanner" in tabs:  # retired (FR-44): no AI tab
            with tabs["AI scanner"]:
                _ai_panel(api, state, s.get("ai_scan"))
        with tabs["Calendar"]:
            _events_panel(state)

    status_panel()
    st.space("small")
    _controls(api)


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


def go_to_instruments() -> None:
    """Administrator: open Administration → Instruments (dashboard/app.py switches page)."""
    st.session_state["goto"] = {"page": "instruments"}
    st.session_state.pop("manage_account", None)
    st.rerun()


def _market_watch(api: Api, state: dict) -> None:
    # clients get caps and pairs from their bot's state: the strategy and risk configs are the administrator's
    admin = _is_admin()
    if (state.get("instruments") or {}).get("offered") == []:  # a client account with nothing offered to it
        if admin:
            left, right = st.columns([4, 1.4], vertical_alignment="center")
            left.info("No pair is offered to client accounts yet, so this account cannot trade. Choose the pairs on "
                      "Administration → Instruments.", icon=":material/info:")
            if right.button("Choose pairs", key="mw_go_inst", icon=":material/currency_exchange:", width="stretch"):
                go_to_instruments()
        else:
            st.info(f"No pair is offered to your account yet: {ui.ADMIN} chooses them.", icon=":material/info:")
    rows = tables.market_watch(state, _caps(api, _k(api)) if admin else {}, _enabled(api, _k(api)) if admin else {})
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
                     (f"{r['trades_today']}/{r['day_cap']} today" + (f" · AI {r['ai_today']}/{r['ai_day_cap']}"
                                                                         if r["ai_today"] else ""),
                      "green" if r["trades_today"] or r["ai_today"] else "gray")]
            if r["scalping"]:
                items.append((f"scalps {r['scalp_today']}/{r['scalp_day_cap']}",
                              "green" if r["scalp_today"] else "gray", ":material/bolt:"))
            if r["open"]:
                items.append(("position open", "blue", ":material/work:"))
            if r["offered"] is False:
                items.append(("not offered", "gray", ":material/block:"))
            elif r["ai"] and ai_trading():
                items.append(("AI pair", "violet", ":material/psychology:"))
            ui.badges(items)
            if admin:
                st.caption(" · ".join(r["strategies"]) or "no strategy on this pair")


def _strategy_monitor(api: Api, state: dict) -> None:
    prof = _profile(api, _k(api))
    items = [(f"Profile: {prof[0]}", "violet", ":material/tune:"), (f"applied {prof[1]}", "gray")] if prof else \
        [("Profile: custom", "gray", ":material/tune:")]
    ui.badges(items)
    df = tables.strategy_monitor(state, _enabled(api, _k(api)), _lab(api, _k(api)))
    if df.empty:
        ui.empty("No strategy has an instrument enabled (Settings, or scripts/set_profile.py).", ":material/rule:")
        return
    sty = df.style.map(lambda v: ui.tone_css("green") if v else "", subset=["signal"]) \
        .map(lambda v: ui.tone_css("orange") if v == "paused" else "", subset=["switch"]) \
        .map(lambda v: ui.tone_css("green" if v.startswith("✅") else "red" if v.startswith("❌") else "gray"),
             subset=["lab"])
    st.dataframe(sty, hide_index=True,
                 column_config={"decision": st.column_config.TextColumn(width="large"),
                                "lab": st.column_config.TextColumn(
                                    help="The strategy lab's verdict on this strategy and pair: walk-forward trades "
                                         "and R out of sample, then the holdout year. It tested the lab's own best "
                                         "settings for the pair; the live settings may differ (the profile)."),
                                "last candle": st.column_config.TextColumn(help="Kampala time of the last closed "
                                                                                 "candle the strategy checked")})
    st.caption("Each strategy checks its rules on every closed candle inside its entry hours; the decision says why "
               "it did or did not trade. Lab: ✅ held up in testing, ❌ did not (its live results are the forward "
               "test). Trades per pair per day: the administrator's limit.")


def _ai_panel(api: Api, state: dict, scan: dict | None) -> None:
    on = bool(state.get("ai_auto"))
    trade_mode = (state.get("account") or {}).get("trade_mode")
    left, right = st.columns([2, 3])
    with left, ui.card("AI scanner"):
        account = ([("demo account", "gray")] if trade_mode == "demo" else
                   [("LIVE account · real money", "orange", ":material/warning:")] if trade_mode else [])
        ui.badges([("ON" if on else "off", "violet" if on else "gray", ":material/psychology:"), *account])
        # an explicit button, not a toggle: the panel refreshes every 2 s and must never send a command by itself
        if st.button("Turn off" if on else "Turn on", key="ai_switch", type="secondary" if on else "primary",
                     icon=":material/power_settings_new:",
                     help="Every hour, 2 minutes past, the AI reads each open market's chart. In Auto it trades its "
                          "best idea itself (on a live account too: real money), in Approve it asks Yes/No. Off "
                          "after every bot restart."):
            _report(_call(api.post, "/ai-scanner", {"enabled": not on}))
        trades = _ai_trades_today(api, _k(api))
        closed = [t for t in trades if t.get("status") == "closed"]
        c = st.columns(2)
        ui.kpi(c[0], "AI trades today", len(trades))
        ui.kpi(c[1], "AI net today", ui.signed(sum((t.get("profit") or 0) for t in closed)))
    with right, ui.card("Last scan"):
        if not scan:
            ui.empty("No scan yet: it runs hourly while the scanner is on and the mode is Approve or Auto.",
                     ":material/schedule:")
            return
        st.caption(f"{fmt.local(scan.get('at'))}")
        df = tables.ai_scan_frame(scan)
        st.dataframe(df.style.map(lambda v: ui.tone_css(tables.ai_result_tone(v)), subset=["result"]),
                     hide_index=True, column_config={"result": st.column_config.TextColumn(width="large")})
    if entries := state.get("ai_entries"):
        with ui.card("AI entry plans waiting for their price"):
            st.dataframe(tables.ai_entries_frame(entries), hide_index=True)
            st.caption("The bot enters when price reaches the level before the time shown (Kampala), through the "
                       "normal risk checks; paper plans become paper trades. A restart drops them.")
    with ui.card("AI ideas, last 30 days · paper = ideas it did not trade"):
        rows = _ai_scorecard(api, _k(api))
        if not rows:
            ui.empty("No closed AI trade or paper trade yet.", ":material/psychology:")
        else:
            st.dataframe(pd.DataFrame(rows), hide_index=True, column_config={
                "win_rate": st.column_config.NumberColumn("win rate", format="percent"),
                "avg_r": st.column_config.NumberColumn("avg R", format="%+.2f"),
                "total_r": st.column_config.NumberColumn("total R", format="%+.2f")})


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


def _controls(api: Api) -> None:
    left, right = st.columns([3, 2])
    with left, ui.card("Mode"):
        current = (_call(api.get, "/status") or {}).get("mode", "off")
        choice = st.segmented_control("Switch the bot to", MODES, default=current, key="mode_choice",
                                      format_func=lambda m: f"{ui.MODE_ICON[m]} {MODE_LABEL[m]}")
        st.caption(MODE_HELP.get(choice or current, ""))
        reason = st.text_input("Reason (goes to the audit log)", key="mode_reason", placeholder="optional")
        if st.button("Apply mode", type="primary", disabled=choice in (None, current), icon=":material/check:"):
            _report(_call(api.post, "/mode", {"mode": choice, "reason": reason or None}))
    with right, ui.card("Emergency"):
        ui.badges([("stops new entries at once", "red", ":material/warning:")])
        how = st.radio("Switch to Off and...", ["leave open trades (broker SL/TP stay)", "close all bot positions"],
                       key="stop_how")
        sure = st.checkbox("I understand", key="stop_sure")
        c1, c2 = st.columns(2)
        if c1.button("Stop", type="primary", disabled=not sure, icon=":material/stop_circle:", width="stretch"):
            _report(_call(api.post, "/stop", {"close_positions": how.startswith("close"),
                                              "reason": "stop from dashboard"}))
        if c2.button("Close all", disabled=not sure, icon=":material/cancel:", width="stretch"):
            _report(_call(api.post, "/close-all"))



# --------------------------------------------------------------------------- Strategies (administrator, FR-40)


def _owner_api() -> Api:
    """The administrator's own bot (account 1), whatever account the sidebar picked: strategies are global."""
    return _api().scoped(None)


def _switches(api: Api, state: dict) -> None:
    with ui.card("Strategy & pair switches"):
        st.caption("Pause a strategy, or one pair of it, without changing its settings (Settings or a profile "
                   "choose the pairs).")
        switches = state.get("switches", {})

        def toggle(key: str, strat: str, symbol: str | None) -> None:
            _report(_call(api.post, "/switches", {"strategy": strat, "symbol": symbol,
                                                  "enabled": st.session_state[key]}))

        for strat, symbols in _enabled(api, _k(api)).items():
            if not symbols:
                continue
            row = st.columns([2, *([1] * len(symbols))], vertical_alignment="center")
            k_all = f"sw_{strat}"
            row[0].toggle(f"**{tables.strategy_label(strat)}**", value=switches.get(strat, True), key=k_all,
                          on_change=toggle, args=(k_all, strat, None))
            for col, sym in zip(row[1:], symbols, strict=True):
                k = f"sw_{strat}_{sym}"
                col.toggle(sym, value=switches.get(f"{strat}:{sym}", True), key=k, on_change=toggle,
                           args=(k, strat, sym))


def _scalping(api: Api) -> None:
    """Scalping on Gold (FR-43): what it does, today's count, the lab's result, and the administrator's On/Off
    button. The button asks to confirm and only adds or removes XAUUSD (a new config version): trading still
    needs Approve or Auto, like every strategy."""
    status = _call(api.get, "/scalping")
    if not status:
        return
    card = tables.scalping_card(status)
    with ui.card("Scalping on Gold"):
        ui.badges(card["badges"])
        st.write(card["rule"])
        st.caption(card["today"] + (f" · last check {card['decision']}" if card["decision"] else ""))
        if card["lab"]:
            st.caption(card["lab"])
        else:
            st.caption("The lab has not tested it yet: research/run_research.py --symbols XAUUSD --strategies "
                       "scalp_reversion --tag scalp (README).")
        if not _is_admin():
            return
        want = not card["on"]
        if st.session_state.get("scalp_confirm") is None:
            if st.button("Turn scalping on" if want else "Turn scalping off", key="scalp_switch",
                         icon=":material/bolt:", type="primary" if want else "secondary"):
                st.session_state["scalp_confirm"] = want
                st.rerun()
            return
        target = st.session_state["scalp_confirm"]
        lab = status.get("lab")
        if target:
            st.warning(f"Scalping trades XAUUSD by itself in Auto (in Approve it asks Yes/No). Lab: "
                       f"{lab.get('verdict') if lab else 'not run'}. Up to {status.get('per_day', 1)} scalps a day "
                       "(Administration → Instruments).", icon=":material/warning:")
        c1, c2 = st.columns(2)
        if c1.button("Confirm: scalping on" if target else "Confirm: scalping off", key="scalp_confirm_yes",
                     type="primary"):
            st.session_state.pop("scalp_confirm", None)
            res = _call(api.post, "/scalping", {"enabled": target})
            if res is not None:
                _enabled.clear()  # the monitor and the switches show the new pair list at once
                _report({"ok": True, "message": f"scalping {'on' if res.get('enabled') else 'off'} (version "
                                                f"{res.get('version')})"})
            st.rerun()
        if c2.button("Cancel", key="scalp_confirm_no"):
            st.session_state.pop("scalp_confirm", None)
            st.rerun()


def strategies() -> None:
    """The rule strategies of the administrator's bot: why each did or did not trade, and their switches. Client
    accounts trade the signals it publishes, on the pairs offered to clients (Administration → Instruments)."""
    api = _owner_api()
    s = _call(api.get, "/status") or {}
    state = s.get("state") or {}
    ui.header("Strategies", "Your bot (account 1): each strategy's check on its last closed candle, and the "
                            "switches. Client accounts trade the signals it publishes.",
              [("account 1 · your bot", "blue", ":material/smart_toy:")])
    _last_result()
    _scalping(api)
    _strategy_monitor(api, state)
    _switches(api, state)


# --------------------------------------------------------------------------- filters


def _range_filters(prefix: str) -> tuple[str, str | None, str | None, str | None]:
    api = _api()
    with st.container(border=True):
        c = st.columns([1, 2, 1], vertical_alignment="bottom")
        kind = c[0].segmented_control("Trades", ["live", "paper"], default="live", key=f"{prefix}_kind") or "live"
        rng = c[1].date_input("Period", (date.today() - timedelta(days=30), date.today()), key=f"{prefix}_range")
        syms = tables.symbol_choices([{"data": {"symbols": v}} for v in _enabled(api, _k(api)).values()])
        sym = c[2].selectbox("Symbol", ["all", *syms], key=f"{prefix}_sym")
    start = end = None
    if isinstance(rng, tuple) and len(rng) == 2:
        start = datetime.combine(rng[0], time.min, UTC).isoformat()
        end = datetime.combine(rng[1], time.max, UTC).isoformat()
    return kind, start, end, None if sym == "all" else sym


# --------------------------------------------------------------------------- Analytics (FR-20)


def analytics() -> None:
    api = _api()
    ui.header("Analytics", "Closed trades in the period: how often it wins, how much, and where the result comes "
                           "from.")
    kind, start, end, sym = _range_filters("an")
    m = _call(api.get, "/stats", kind=kind, start=start, end=end, symbol=sym)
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
        tr = pd.DataFrame(_call(api.get, "/trades", kind=kind, status="closed", start=start, end=end, symbol=sym,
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
    groups = (("by_symbol", "Pair"), ("by_strategy", "Strategy"), ("by_session", "Session"),
              ("by_weekday", "Weekday"), ("by_year", "Year"))
    for tab, (key, title) in zip(st.tabs([t for _, t in groups], key="an_tabs"), groups, strict=True):
        with tab:
            data = m.get(key, {})
            if key == "by_strategy":
                data = {tables.strategy_label(k): v for k, v in data.items()}
            fig = charts.signed_bars(data, f"Net by {title.lower()}", unit or "ccy")
            if fig:
                st.plotly_chart(fig, key=f"chart_{key}", theme="streamlit")
            else:
                st.caption("No data.")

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
            c[2].metric("Losers: best point", f"{ui.signed(m.get('losers_avg_mfe_r'))} R",
                        help="How far losing trades were in profit before they lost (average MFE)")
            c[3].metric("Winners: worst point", f"{ui.signed(m.get('winners_avg_mae_r'))} R",
                        help="How far winning trades went against the entry first (average MAE)")
    c1, c2 = st.columns([3, 1], vertical_alignment="center")
    with c1, st.expander("Table view", icon=":material/table:"):
        rows = [{"group": f"{k.removeprefix('by_')}: {g}", **{x: v.get(x) for x in ("trades", "win_rate", "net_profit",
                                                                                   "avg_r")}}
                for k in ("by_symbol", "by_strategy", "by_session", "by_weekday", "by_year")
                for g, v in m.get(k, {}).items()]
        st.dataframe(ui.styled(pd.DataFrame(rows), ("net_profit", "avg_r"),
                               {"win_rate": "{:.0%}", "net_profit": "{:+,.2f}", "avg_r": "{:+.2f}"}), hide_index=True)
    if c2.button("PDF report", icon=":material/picture_as_pdf:", width="stretch"):
        pdf = _call(api.get_bytes, "/reports/performance.pdf", start=start, end=end)
        if pdf:
            c2.download_button("Download", pdf, file_name=f"performance_{(end or '')[:10]}.pdf",
                               mime="application/pdf", type="primary", icon=":material/download:", width="stretch")


# --------------------------------------------------------------------------- Journal (FR-21)


def journal() -> None:
    api = _api()
    ui.header("Journal", "Every trade with its chart, the signal that opened it and the MT5 order replies.")
    kind, start, end, sym = _range_filters("jr")
    rows = _call(api.get, "/trades", kind=kind, start=start, end=end, symbol=sym, limit=500) or []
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
    trade_detail(api, int(view.iloc[picked[0]]["id"]))


def trade_detail(api: Api, trade_id: int) -> None:
    trade = _call(api.get, f"/trades/{trade_id}")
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
                 (tables.strategy_label(trade.get("strategy")), "violet" if trade.get("strategy") == "ai_chart"
                  else "gray")]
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
            sent = f"Sent in {fmt.num(trade.get('latency_ms'), 0)} ms, {trade.get('attempts') or 1} attempt(s)"
            c[0].metric("Exit slippage", f"{fmt.num(trade.get('exit_slippage_points'), 1)} pts", help=sent)
            excursion = f"{ui.signed(trade.get('mfe_r'))} / -{fmt.num(trade.get('mae_r'), 2)} R"
            c[1].metric("Best / worst point", excursion,
                        help="How far the trade went for and against the entry (MFE / MAE), against the stop")
        st.markdown(f"**Why:** {sig.get('reason', '-')}")
        versions = (f" · config v{trade.get('config_version')}, risk v{trade.get('risk_config_version')}"
                    if _is_admin() else "")  # the administrator's config versions mean nothing to a client
        st.caption(f"Opened {fmt.local(trade.get('open_time'))} · closed {fmt.local(trade.get('close_time'))}  \n"
                   f"Signal {sig.get('mode', '-')} · {sig.get('status', '-')} ({sig.get('status_reason') or ''})"
                   + versions)
    if trade.get("orders"):
        with st.expander("MT5 order attempts and return codes", icon=":material/receipt_long:"):
            st.dataframe(pd.DataFrame(trade["orders"]), hide_index=True)


# --------------------------------------------------------------------------- Signals and errors (FR-19, FR-24)


def signals() -> None:
    api = _api()
    ui.header("Signals", "Every signal the strategies produced, what the bot did with it and why. Blocked and failed "
                         "ones explain a quiet day.")
    with st.container(border=True):
        c = st.columns([1, 1], vertical_alignment="bottom")
        syms = tables.symbol_choices([{"data": {"symbols": v}} for v in _enabled(api, _k(api)).values()])
        sym = c[0].selectbox("Symbol", ["all", *syms], key="sg_sym")
        limit = c[1].number_input("Rows", min_value=50, max_value=2000, value=200, step=50, key="sg_limit")
    rows = _call(api.get, "/signals", symbol=None if sym == "all" else sym, limit=int(limit)) or []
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


def errors() -> None:
    """Administration: errors and refusals of every account (an account column), mode changes of one account."""
    api = _owner_api()  # no account: every account's errors and audit rows
    ui.header("Errors & audit", "What went wrong and what the bots refused, on every account; who changed an "
                                "account's mode and why.")
    accts = _call(api.get, "/admin/accounts") or []
    ids = [a["id"] for a in accts] or [1]
    names = {a["id"]: f"#{a['id']} {a['label']}" for a in accts}
    pick = st.selectbox("Mode changes of", ids, format_func=lambda i: names.get(i, f"#{i}"), key="er_account")
    modes = _call(api.scoped(pick).get, "/mode-changes", limit=100) or []
    refused = _call(api.get, "/audit", action="mode_change_refused", limit=50) or []
    errs = _call(api.get, "/errors", limit=100) or []
    fallback = next((r for r in modes if r.get("to_mode") == "off" and r.get("actor") == "system"
                     and r.get("source") != "boot"), None)
    if fallback:
        st.warning(f"Last automatic fall-back to Off: {fmt.local(fallback.get('time'))} · {fallback.get('reason')}",
                   icon=":material/report:")
    tabs = st.tabs([f"Mode changes · {len(modes)}", f"Refused · {len(refused)}", f"Errors · {len(errs)}"],
                   key="er_tabs")
    with tabs[0]:
        st.caption("Every switch between Off, Watch, Approve and Auto, who made it and why (automatic fall-backs say "
                   "which limit or failure caused them).")
        df = tables.mode_changes_frame(modes)
        st.dataframe(df.style.map(lambda v: ui.tone_css(ui.mode_tone(v)), subset=["from_mode", "to_mode"]),
                     hide_index=True, column_config={"reason": st.column_config.TextColumn(width="large")})
    with tabs[1]:
        if refused:
            st.dataframe(tables.refusals_frame(refused), hide_index=True)
        else:
            ui.empty("No refused mode changes.", ":material/check_circle:")
    with tabs[2]:
        if errs:
            st.dataframe(tables.errors_frame(errs), hide_index=True,
                         column_config={"message": st.column_config.TextColumn(width="large")})
        else:
            ui.empty("No errors recorded.", ":material/check_circle:")


# --------------------------------------------------------------------------- Settings (FR-22)


def _config_label(n: str) -> str:
    return "Risk limits" if n == "risk" else tables.strategy_label(n)


def settings() -> None:
    api = _api()
    ui.header("Settings", "Risk limits and strategy settings. Every save is a new version; each trade records the "
                          "version that produced it.")
    names = _call(api.get, "/configs") or ["risk"]
    names = ["risk", *[n for n in names if n != "risk"]]
    name = st.pills("Config", names, default="risk", key="cfg_pick", format_func=_config_label) or "risk"
    cur = _call(api.get, f"/configs/{name}")
    if not cur:
        return
    left, right = st.columns([3, 2])
    with left, ui.card(f"{_config_label(name)} · YAML"):
        current_yaml = yaml.safe_dump(cur["data"], sort_keys=False)
        text = st.text_area("YAML", current_yaml, height=560, key=f"yaml_{name}_{cur['version']}",
                            label_visibility="collapsed")
    with right:
        with ui.card("Save a new version"):
            ui.badges([(f"active v{cur['version']}", "primary", ":material/verified:"),
                       (f"saving creates v{cur['version'] + 1}", "gray")])
            comment = st.text_input("What changed and why", key=f"cmt_{name}")
            try:
                data = yaml.safe_load(text) or {}
            except yaml.YAMLError as e:
                st.error(f"YAML error: {e}")
                return
            c1, c2 = st.columns(2)
            validated = None
            if c1.button("Validate", icon=":material/fact_check:", width="stretch"):
                validated = _call(api.post, f"/configs/{name}/validate", {"data": data})
                st.session_state[f"valid_{name}"] = validated
            validated = validated or st.session_state.get(f"valid_{name}")
            if validated and validated.get("ok"):
                def canon(d: dict) -> list[str]:
                    return yaml.safe_dump({k: v for k, v in d.items() if k != "version"},
                                          sort_keys=True).splitlines(True)

                diff = "".join(difflib.unified_diff(canon(cur["data"]), canon(validated["normalized"]),
                                                    f"v{cur['version']}", "new"))
                if diff:
                    st.code(diff, language="diff")
                    if c2.button(f"Save v{cur['version'] + 1}", type="primary", icon=":material/save:",
                                 width="stretch"):
                        res = _call(api.post, f"/configs/{name}", {"data": data, "comment": comment or None})
                        if res:
                            st.success(f"Saved v{res['version']}.")
                            if res.get("reload"):
                                _report(res["reload"])
                            else:
                                st.info("Bot offline: it will load the new version when it starts.")
                            st.session_state.pop(f"valid_{name}", None)
                else:
                    st.info("No changes.", icon=":material/info:")
            elif validated:
                st.error("Validation failed")
                st.dataframe(pd.DataFrame(validated["errors"]), hide_index=True)
        with ui.card("Version history"):
            vers = _call(api.get, f"/configs/{name}/versions") or []
            if vers:
                df = pd.DataFrame(vers)
                df["created_at"] = df["created_at"].map(fmt.short)
                st.dataframe(df[["version", "created_at", "created_by", "comment"]], hide_index=True,
                             column_config={"comment": st.column_config.TextColumn(width="large")})


# --------------------------------------------------------------------------- Backtest vs live (FR-23)


def backtest_vs_live() -> None:
    api = _api()
    ui.header("Backtest vs live", "Do live results still look like the backtest? Drift beyond the tolerance is "
                                  "flagged.")
    runs = _call(api.get, "/backtests") or []
    if not runs:
        ui.empty("No backtest runs saved yet. Run `python -m research.run_backtest ... --save NAME`.",
                 ":material/science:")
        return
    labels = {r["id"]: f"#{r['id']} {r['name']} ({r['strategy']} v{r['config_version']}, "
                       f"{str(r['start'])[:10]} → {str(r['end'])[:10]})" for r in runs}
    with st.container(border=True):
        run_id = st.selectbox("Backtest run", list(labels), format_func=labels.get)
        c = st.columns(3, vertical_alignment="bottom")
        kind = c[0].segmented_control("Compare with", ["live", "paper"], default="live") or "live"
        since = c[1].date_input("Live trades since", date.today() - timedelta(days=90))
        only_version = c[2].checkbox("Only trades from this config version")
    run = next(r for r in runs if r["id"] == run_id)
    cmp = _call(api.get, f"/backtests/{run_id}/compare", kind=kind,
                since=datetime.combine(since, time.min, UTC).isoformat(),
                config_version=run["config_version"] if only_version else None)
    if not cmp:
        return
    rows = []
    for d in cmp["drift"]:
        status = ("not enough trades" if d.get("note") else "DRIFT" if d["drift"] else "within tolerance")
        rows.append({"metric": d["metric"], "backtest": d["backtest"], kind: d["live"], "difference": d["diff"],
                     "tolerance (±)": d["tolerance"], "status": status})
    if any(d["drift"] for d in cmp["drift"]):
        st.warning("Live results have drifted from the backtest beyond the agreed tolerance.",
                   icon=":material/warning:")
    tone = {"DRIFT": "red", "within tolerance": "green", "not enough trades": "gray"}
    with ui.card("Drift check"):
        df = ui.display(pd.DataFrame(rows), {c: "{:.3f}" for c in ("backtest", kind, "difference", "tolerance (±)")})
        st.dataframe(df.style.map(lambda v: ui.tone_css(tone.get(v, "gray")), subset=["status"]), hide_index=True)
    left, right = st.columns(2)
    with left, ui.card("Headline metrics"):
        st.dataframe(pd.DataFrame({"backtest": cmp["backtest"], kind: cmp["live"]}))
    with right, ui.card("By symbol"):
        bs = pd.DataFrame(cmp.get("backtest_by_symbol", {})).T.add_prefix("bt_")
        ls = pd.DataFrame(cmp.get("live_by_symbol", {})).T.add_prefix(f"{kind}_")
        st.dataframe(bs.join(ls, how="outer"))
