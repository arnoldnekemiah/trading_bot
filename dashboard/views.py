"""Dashboard pages (FR-19 to FR-23)."""

from __future__ import annotations

import difflib
from datetime import UTC, date, datetime, time, timedelta

import pandas as pd
import streamlit as st
import yaml

from bot.news import IMPACT_ICON, affected_symbols, guard_text
from dashboard import charts, fmt, tables
from dashboard.client import Api, ApiError

MODES = ["off", "watch", "approve", "auto"]
MODE_LABEL = {"off": "⚪ Off", "watch": "👀 Watch", "approve": "🟡 Approve", "auto": "🟢 Auto"}


def _api() -> Api:
    return Api.from_session()


def _call(fn, *args, **kwargs):
    """Run an API call; show the error instead of crashing the page."""
    try:
        return fn(*args, **kwargs)
    except ApiError as e:
        st.error(str(e))
        return None


def _report(result: dict | None) -> None:
    """Show a command result and keep it on screen across the Live page's auto-refresh."""
    if result is None:
        return
    ok, msg = bool(result.get("ok")), result.get("message", "")
    st.session_state["last_result"] = (ok, msg, datetime.now(UTC).timestamp())
    st.toast(("✅ " if ok else "❌ ") + msg)


def _last_result() -> None:
    last = st.session_state.get("last_result")
    if last and datetime.now(UTC).timestamp() - last[2] < 60:
        (st.success if last[0] else st.error)(f"Last action: {last[1]}")


# --------------------------------------------------------------------------- Live (FR-19)


def live() -> None:
    api = _api()
    st.title("Live")

    @st.fragment(run_every="2s")
    def status_panel() -> None:
        s = _call(api.get, "/status")
        if s is None:
            return
        state = s.get("state") or {}
        acc = state.get("account") or {}
        today = state.get("today") or {}
        age = s.get("heartbeat_age_s")
        st.markdown(f"**Bot** {'🟢 online' if s['online'] else '🔴 OFFLINE'} · "
                    f"**MT5** {'🟢 connected' if state.get('connected') else '🔴 disconnected'} "
                    f"({state.get('bridge', '?')}, {acc.get('login', '?')} {acc.get('trade_mode', '')}) · "
                    f"heartbeat {'-' if age is None else f'{age:.0f}s ago'}")
        c = st.columns(3)
        c[0].metric("Mode", MODE_LABEL.get(s["mode"], s["mode"]))
        c[1].metric("Equity", fmt.money(acc.get("equity"), acc.get("currency", "")),
                    help=f"balance {fmt.money(acc.get('balance'))}")
        c[2].metric("Today, bot trades", fmt.money(today.get("pnl")),
                    delta=None if today.get("pnl") is None else f"{today.get('pnl'):+.2f}",
                    help="Closed bot trades today plus the floating result of its open positions. Account change "
                         f"today (incl. manual trades, deposits): {fmt.money(today.get('account_change'))}")
        st.caption(f"Kampala {fmt.local(datetime.now(UTC))}  ·  broker "
                   f"{fmt.broker(state.get('server_time'), state.get('broker_offset_s', 0))}")
        _last_result()

        if state.get("risk_missing"):
            st.warning("Risk limits are not set, so Approve and Auto stay disabled. Set them on the Settings page: "
                       + ", ".join(state["risk_missing"]))
        budget = state.get("risk_budget") or {}
        b1, b2, b3 = st.columns(3)
        for col, key, label in ((b1, "daily_loss_used", "Daily loss limit used (bot trades)"),
                                (b2, "drawdown_used", "Max drawdown used (bot trades)")):
            v = budget.get(key)
            col.progress(min(max(v or 0.0, 0.0), 1.0), text=f"{label}: {fmt.pct(v) if v is not None else 'not set'}")
        b3.metric("Open trades", f"{budget.get('open_trades', 0)} / {budget.get('max_open_trades') or '-'}")

        approvals = _call(api.get, "/approvals") or []
        if approvals:
            st.subheader("Pending approvals")
        for a in approvals:
            with st.container(border=True):
                left, yes, no = st.columns([4, 1, 1])
                secs = max(0, int(a.get("expires_ts", 0) - datetime.now(UTC).timestamp()))
                left.markdown(f"**{a['side'].upper()} {a.get('volume')} {a['symbol']}** @ {a['entry']}  "
                              f"SL {a['sl']}  TP {a['tp']}  \n{a.get('reason', '')}  \n"
                              f"_{a.get('risk', '')} · expires in {secs}s_")
                if yes.button("✅ Yes", key=f"ap_{a['signal_id']}", type="primary"):
                    _report(_call(api.post, f"/signals/{a['signal_id']}/approve"))
                if no.button("❌ No", key=f"rj_{a['signal_id']}"):
                    _report(_call(api.post, f"/signals/{a['signal_id']}/reject"))

        st.subheader("Open positions")
        pos = state.get("positions") or []
        if pos:
            df = pd.DataFrame(pos)
            df["time"] = df["time"].map(fmt.local)
            df["owner"] = df.pop("ours").map({True: "bot", False: "manual"})
            st.dataframe(df[["ticket", "symbol", "side", "volume", "price_open", "price_current", "sl", "tp",
                             "profit", "owner", "time"]], hide_index=True)
        else:
            st.caption("No open positions.")
        quotes = state.get("quotes") or {}
        if quotes:
            st.dataframe(pd.DataFrame(quotes).T.rename_axis("symbol"), width="content")
        _events_panel(state)

    status_panel()
    st.divider()

    left, right = st.columns(2)
    with left:
        st.subheader("Mode")
        current = (_call(api.get, "/status") or {}).get("mode", "off")
        choice = st.segmented_control("Switch the bot to", MODES, default=current, format_func=MODE_LABEL.get,
                                      key="mode_choice")
        reason = st.text_input("Reason (goes to the audit log)", key="mode_reason")
        if st.button("Apply mode", type="primary", disabled=choice in (None, current)):
            _report(_call(api.post, "/mode", {"mode": choice, "reason": reason or None}))
    with right:
        st.subheader("Emergency")
        how = st.radio("Stop: switch to Off and...", ["leave open trades (broker SL/TP stay)",
                                                       "close all bot positions"], key="stop_how")
        sure = st.checkbox("I understand", key="stop_sure")
        c1, c2 = st.columns(2)
        if c1.button("⏹ Stop", type="primary", disabled=not sure):
            _report(_call(api.post, "/stop", {"close_positions": how.startswith("close"),
                                              "reason": "stop from dashboard"}))
        if c2.button("Close all", disabled=not sure):
            _report(_call(api.post, "/close-all"))

    st.subheader("Strategy and symbol switches")
    st.caption("Only strategies with symbols in their config are listed (Settings enables symbols).")
    state = ((_call(api.get, "/status") or {}).get("state")) or {}
    switches = state.get("switches", {})

    def toggle(key: str, strat: str, symbol: str | None) -> None:
        _report(_call(api.post, "/switches", {"strategy": strat, "symbol": symbol, "enabled": st.session_state[key]}))

    for strat in [n for n in (_call(api.get, "/configs") or []) if n != "risk"]:
        cfg = _call(api.get, f"/configs/{strat}")
        symbols = (cfg or {}).get("data", {}).get("symbols") or []
        if not symbols:
            continue
        cols = st.columns(len(symbols) + 1)
        k_all = f"sw_{strat}"
        cols[0].toggle(f"{strat} (all)", value=switches.get(strat, True), key=k_all, on_change=toggle,
                       args=(k_all, strat, None))
        for col, sym in zip(cols[1:], symbols, strict=True):
            k = f"sw_{strat}_{sym}"
            col.toggle(sym, value=switches.get(f"{strat}:{sym}", True), key=k, on_change=toggle,
                       args=(k, strat, sym))


# --------------------------------------------------------------------------- Analytics (FR-20)


@st.cache_data(ttl=60, show_spinner=False)
def _events_panel(state: dict) -> None:
    """Upcoming economic events (FR-34) from the bot's state, with the instruments each one touches."""
    st.subheader("Upcoming events")
    events = state.get("calendar") or []
    if not events:
        st.caption("No high or medium-impact events in the next 48 h (or the bot has not loaded the calendar).")
        return
    syms = sorted(set(state.get("enabled_symbols") or []) | set(state.get("watchlist") or []))
    df = pd.DataFrame([{"time": fmt.local(e["time"]), "impact": f"{IMPACT_ICON.get(e['impact'], '')} {e['impact']}",
                        "currency": e["currency"], "event": e["title"],
                        "affects": ", ".join(affected_symbols(e["currency"], syms))} for e in events])
    st.dataframe(df, hide_index=True)
    st.caption(guard_text(state.get("news_guard")))


def _configured_symbols(base: str, token: str | None) -> list[str]:
    """The fixed symbols plus every symbol a strategy config lists (cached a minute: 1 + n API calls)."""
    api = Api(base, token)
    try:
        cfgs = [api.get(f"/configs/{n}") for n in (api.get("/configs") or []) if n != "risk"]
    except ApiError:
        cfgs = []
    return tables.symbol_choices(cfgs)


def _range_filters(prefix: str) -> tuple[str, str | None, str | None, str | None]:
    api = _api()
    c = st.columns([1, 2, 1])
    kind = c[0].segmented_control("Trades", ["live", "paper"], default="live", key=f"{prefix}_kind") or "live"
    rng = c[1].date_input("Period", (date.today() - timedelta(days=30), date.today()), key=f"{prefix}_range")
    sym = c[2].selectbox("Symbol", ["all", *_configured_symbols(api.base, api.token)], key=f"{prefix}_sym")
    start = end = None
    if isinstance(rng, tuple) and len(rng) == 2:
        start = datetime.combine(rng[0], time.min, UTC).isoformat()
        end = datetime.combine(rng[1], time.max, UTC).isoformat()
    return kind, start, end, None if sym == "all" else sym


def analytics() -> None:
    api = _api()
    st.title("Analytics")
    kind, start, end, sym = _range_filters("an")
    if st.button("Build PDF report for this period", icon=":material/picture_as_pdf:"):
        pdf = _call(api.get_bytes, "/reports/performance.pdf", start=start, end=end)
        if pdf:
            st.download_button("Download PDF", pdf, file_name=f"performance_{(end or '')[:10]}.pdf",
                               mime="application/pdf", type="primary")
    m = _call(api.get, "/stats", kind=kind, start=start, end=end, symbol=sym)
    if not m:
        return
    if not m.get("trades"):
        st.info("No closed trades in this period.")
        return
    unit = "R" if m.get("units") == "R" else ""
    c = st.columns(6)
    c[0].metric("Trades", m["trades"])
    c[1].metric("Win rate", fmt.pct(m.get("win_rate")))
    c[2].metric("Profit factor", fmt.num(m.get("profit_factor")) if m.get("profit_factor") is not None else "∞ / -")
    c[3].metric(f"Expectancy {unit}".strip(), fmt.num(m.get("expectancy")))
    c[4].metric("Avg R", fmt.num(m.get("avg_r")))
    c[5].metric("Max drawdown", f"{fmt.num(m.get('max_drawdown_pct'))}%" if m.get("max_drawdown_pct") is not None
                else "-")

    if kind == "live":
        eq = _call(api.get, "/equity", start=start, end=end) or []
        if eq:
            df = pd.DataFrame(eq)
            st.plotly_chart(charts.equity_curve([fmt.local(t, False) for t in df["time"]], df["equity"].tolist(),
                                                "Equity", "account currency"))
    else:
        tr = pd.DataFrame(_call(api.get, "/trades", kind="paper", status="closed", start=start, end=end,
                                symbol=sym) or [])
        if len(tr):
            tr = tr.sort_values("close_time")
            st.plotly_chart(charts.equity_curve([fmt.local(t, False) for t in tr["close_time"]],
                                                tr["r_multiple"].cumsum().tolist(), "Cumulative R (paper)", "R"))

    cols = st.columns(3)
    for col, key, title in ((cols[0], "by_symbol", "Net by symbol"), (cols[1], "by_session", "Net by session"),
                            (cols[2], "by_weekday", "Net by weekday")):
        fig = charts.signed_bars(m.get(key, {}), title, unit or "ccy")
        if fig:
            col.plotly_chart(fig, key=f"chart_{key}")

    st.subheader("Costs")
    c = st.columns(4)
    c[0].metric("Avg spread at entry", f"{fmt.num(m.get('avg_spread_points'), 1)} pts")
    c[1].metric("Avg slippage", f"{fmt.num(m.get('avg_slippage_points'), 1)} pts")
    c[2].metric("Commission", fmt.money(m.get("commission")))
    c[3].metric("Swap", fmt.money(m.get("swap")))
    with st.expander("Table view"):
        rows = [{"group": f"{k}: {g}", **{x: v.get(x) for x in ("trades", "win_rate", "net_profit", "avg_r")}}
                for k in ("by_symbol", "by_session", "by_weekday", "by_year") for g, v in m.get(k, {}).items()]
        st.dataframe(pd.DataFrame(rows), hide_index=True)


# --------------------------------------------------------------------------- Journal (FR-21)


def journal() -> None:
    api = _api()
    st.title("Journal")
    kind, start, end, sym = _range_filters("jr")
    rows = _call(api.get, "/trades", kind=kind, start=start, end=end, symbol=sym, limit=500) or []
    if not rows:
        st.info("No trades in this period.")
        return
    df = pd.DataFrame(rows)
    cols = ["id", "strategy", "symbol", "side", "status", "open_time", "close_time", "open_price", "close_price",
            "close_reason", "r_multiple", "profit", "config_version", "risk_config_version"]
    view = df[[c for c in cols if c in df]].copy()
    view["open_time"] = view["open_time"].map(fmt.local)
    view["close_time"] = view["close_time"].map(lambda t: fmt.local(t) if t else "-")
    sel = st.dataframe(view, hide_index=True, on_select="rerun", selection_mode="single-row", key="jr_table")
    picked = sel.selection.rows if sel and sel.selection else []
    if not picked:
        st.caption("Select a trade to see it on the chart.")
        return
    trade = _call(api.get, f"/trades/{int(view.iloc[picked[0]]['id'])}")
    if not trade:
        return
    if trade.get("chart"):
        st.plotly_chart(charts.trade_chart(trade["chart"], trade), key="jr_chart")
    else:
        st.caption("No chart stored for this trade yet (it is stored when the trade closes).")
    sig = trade.get("signal") or {}
    c = st.columns(4)
    c[0].metric("Result", f"{fmt.num(trade.get('r_multiple'))} R")
    c[1].metric("Profit", fmt.money(trade.get("profit")))
    c[2].metric("Slippage", f"{fmt.num(trade.get('slippage_points'), 1)} pts")
    c[3].metric("Spread at entry", f"{fmt.num(trade.get('spread_at_entry'), 1)} pts")
    st.markdown(f"**Signal reason:** {sig.get('reason', '-')}  \n**Config version:** {trade['config_version']}  "
                f"\n**Signal mode:** {sig.get('mode', '-')} · status {sig.get('status', '-')} "
                f"({sig.get('status_reason') or ''})")
    if trade.get("orders"):
        with st.expander("MT5 order attempts and return codes"):
            st.dataframe(pd.DataFrame(trade["orders"]), hide_index=True)


# --------------------------------------------------------------------------- Signals and errors (FR-19, FR-24)

SIGNAL_STATUSES = ["all", "paper", "blocked", "pending", "approved", "rejected", "expired", "filled", "failed"]


def signals() -> None:
    api = _api()
    st.title("Signals")
    st.caption("Every signal the engines produced, what the bot did with it (status) and why (status reason). "
               "Blocked and failed signals are the ones to read when 'nothing trades'.")
    c = st.columns(3)
    status = c[0].selectbox("Status", SIGNAL_STATUSES, key="sg_status")
    sym = c[1].selectbox("Symbol", ["all", *_configured_symbols(api.base, api.token)], key="sg_sym")
    limit = c[2].number_input("Rows", min_value=50, max_value=2000, value=200, step=50, key="sg_limit")
    rows = _call(api.get, "/signals", status=None if status == "all" else status, symbol=None if sym == "all" else sym,
                 limit=int(limit)) or []
    if not rows:
        st.info("No signals yet. The bot evaluates each closed candle in Watch, Approve and Auto; signals appear "
                "when an engine's rules are met inside its session.")
        return
    counts = tables.status_counts(rows)
    st.caption("  ·  ".join(f"{k}: {v}" for k, v in counts.items()))
    st.dataframe(tables.signals_frame(rows), hide_index=True)


def errors() -> None:
    api = _api()
    st.title("Errors & modes")
    st.subheader("Mode changes")
    st.caption("Every switch between Off, Watch, Approve and Auto, who made it and why (automatic fall-backs say "
               "which limit or failure caused them).")
    rows = _call(api.get, "/mode-changes", limit=100) or []
    st.dataframe(tables.mode_changes_frame(rows), hide_index=True)
    st.subheader("Refused mode changes")
    rows = _call(api.get, "/audit", action="mode_change_refused", limit=50) or []
    if rows:
        st.dataframe(tables.refusals_frame(rows), hide_index=True)
    else:
        st.caption("None.")
    st.subheader("Errors")
    rows = _call(api.get, "/errors", limit=100) or []
    if rows:
        st.dataframe(tables.errors_frame(rows), hide_index=True)
    else:
        st.caption("No errors recorded.")


# --------------------------------------------------------------------------- Settings (FR-22)


def settings() -> None:
    api = _api()
    st.title("Settings")
    names = _call(api.get, "/configs") or ["risk"]
    names = ["risk", *[n for n in names if n != "risk"]]
    name = st.selectbox("Config", names, format_func=lambda n: "Risk limits" if n == "risk"
                        else f"Strategy: {n.replace('_', ' ')}")
    cur = _call(api.get, f"/configs/{name}")
    if not cur:
        return
    st.caption(f"Active version: v{cur['version']}. Saving creates v{cur['version'] + 1}; old versions are kept "
               "and every trade records the version that produced it.")
    current_yaml = yaml.safe_dump(cur["data"], sort_keys=False)
    text = st.text_area("YAML", current_yaml, height=520, key=f"yaml_{name}_{cur['version']}")
    comment = st.text_input("What changed and why", key=f"cmt_{name}")
    c1, c2 = st.columns([1, 5])
    validated = None
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        st.error(f"YAML error: {e}")
        return
    if c1.button("Validate"):
        validated = _call(api.post, f"/configs/{name}/validate", {"data": data})
        st.session_state[f"valid_{name}"] = validated
    validated = validated or st.session_state.get(f"valid_{name}")
    if validated and validated.get("ok"):
        def canon(d: dict) -> list[str]:
            return yaml.safe_dump({k: v for k, v in d.items() if k != "version"}, sort_keys=True).splitlines(True)

        diff = "".join(difflib.unified_diff(canon(cur["data"]), canon(validated["normalized"]),
                                            f"v{cur['version']}", "new"))
        if diff:
            st.markdown("**Changes against the current version**")
            st.code(diff, language="diff")
            if c2.button(f"Save as v{cur['version'] + 1}", type="primary"):
                res = _call(api.post, f"/configs/{name}", {"data": data, "comment": comment or None})
                if res:
                    st.success(f"Saved v{res['version']}.")
                    if res.get("reload"):
                        _report(res["reload"])
                    else:
                        st.info("Bot offline: it will load the new version when it starts.")
                    st.session_state.pop(f"valid_{name}", None)
        else:
            st.info("No changes.")
    elif validated:
        st.error("Validation failed")
        st.dataframe(pd.DataFrame(validated["errors"]), hide_index=True)

    with st.expander("Version history"):
        vers = _call(api.get, f"/configs/{name}/versions") or []
        if vers:
            st.dataframe(pd.DataFrame(vers)[["version", "created_at", "created_by", "comment"]], hide_index=True)


# --------------------------------------------------------------------------- Backtest vs live (FR-23)


def backtest_vs_live() -> None:
    api = _api()
    st.title("Backtest vs live")
    runs = _call(api.get, "/backtests") or []
    if not runs:
        st.info("No backtest runs saved yet. Run `python -m research.run_backtest ... --save NAME`.")
        return
    labels = {r["id"]: f"#{r['id']} {r['name']} ({r['strategy']} v{r['config_version']}, "
                       f"{r['start'][:10]} → {r['end'][:10]})" for r in runs}
    run_id = st.selectbox("Backtest run", list(labels), format_func=labels.get)
    c = st.columns(3)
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
        status = ("ℹ️ not enough trades" if d.get("note") else "⚠️ DRIFT" if d["drift"] else "✅ within tolerance")
        rows.append({"metric": d["metric"], "backtest": d["backtest"], kind: d["live"], "difference": d["diff"],
                     "tolerance (±)": d["tolerance"], "status": status})
    st.dataframe(pd.DataFrame(rows), hide_index=True)
    if any(d["drift"] for d in cmp["drift"]):
        st.warning("Live results have drifted from the backtest beyond the agreed tolerance.")
    st.subheader("Headline metrics")
    st.dataframe(pd.DataFrame({"backtest": cmp["backtest"], kind: cmp["live"]}))
    st.subheader("By symbol")
    bs = pd.DataFrame(cmp.get("backtest_by_symbol", {})).T.add_prefix("bt_")
    ls = pd.DataFrame(cmp.get("live_by_symbol", {})).T.add_prefix(f"{kind}_")
    st.dataframe(bs.join(ls, how="outer"))
