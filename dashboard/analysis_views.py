"""Analyze (FR-32, FR-56): the bot's reading of one pair, and taking a setup it shows, on the web.

What /analyze and its Take button do in Telegram: the chart with the key levels, the trend per timeframe, the open
sessions, the spread against its cap, the news ahead, every strategy's verdict and plan, and for a rule setup that
triggers now a Take button. Take asks to Confirm (it adds risk: the shared rule, bot/commands.py) and the bot then
trades exactly the setup that was shown, by its id, once, and only while it still stands (same candle, same
settings, the rules still signalling that side); otherwise it says why not.

The administrator's own bot (account 1) only: the analysis runs inside that bot, and a setup is taken on the bot
that analysed it. Nothing is sent on a rerun: Analyze and Take are buttons."""

from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import streamlit as st

from bot import commands
from bot.analysis import chart_lines, format_analysis
from dashboard import charts, fmt, reads, tables, ui
from dashboard.client import Api
from dashboard.common import (
    MODE_LABEL,
    ask_confirm,
    command,
    confirmed,
    confirming,
    last_result,
    owner_api,
    pending_panel,
)

BIAS_TONE = {"up": "green", "down": "red", "sideways": "gray", "conflicting": "orange", "unknown": "gray"}
# what the bot answered to a Take, in the reader's words (its own message follows)
TAKE_CODES = {"sent": "Order sent", "blocked": "Not sent, the entry check refused it", "failed": "The order failed",
              "mode": "Not sent", "gone": "Not sent", "config_changed": "Not sent", "stale_candle": "Not sent",
              "no_signal": "Not sent", "taken": "Not sent"}


def _pairs(a: Api, state: dict) -> list[str]:
    """The pairs worth analysing: the bot's watchlist and every pair a strategy trades."""
    out = set(state.get("watchlist") or []) | set(state.get("enabled_symbols") or [])
    for syms in reads.enabled(a).values():
        out |= set(syms)
    return sorted(out) or ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY"]


def _ask(a: Api, online: bool, pairs: list[str]) -> None:
    with st.container(border=True), st.form("analyze_form", border=False):
        c = st.columns([2, 1, 3], vertical_alignment="bottom")
        symbol = c[0].selectbox("Pair", pairs, key="an_symbol")
        go = c[1].form_submit_button("Analyze", type="primary", icon=":material/query_stats:", disabled=not online,
                                     key="an_go", width="stretch")
        c[2].caption("The bot reads the charts now (a few seconds). Nothing is traded by analysing."
                     if online else "The bot is offline: it is the one that reads MT5.")
    if go:
        res = command(a.post, "/analyze", {"symbol": symbol}, wait="Reading the charts… up to 30 s",
                      what=f"Analysis of {symbol}")
        data = res.get("data") or {}
        if res.get("ok") and data.get("symbol"):
            st.session_state["analysis"] = {"data": data, "at": datetime.now(UTC).timestamp()}
            st.session_state.pop("last_result", None)  # the analysis itself is the answer
        else:
            st.session_state.pop("analysis", None)
        st.session_state.pop("confirm", None)  # a question about the previous analysis no longer applies
        st.rerun()


def _summary(d: dict) -> None:
    spread, cap = d.get("spread_points"), d.get("max_spread_points")
    c = st.columns(4)
    ui.kpi(c[0], "Overall bias", str(d.get("bias", "?")).upper(),
           help="Up or down when at least two of H4, H1 and M15 agree; otherwise sideways or conflicting.")
    ui.kpi(c[1], "Price", fmt.price(d.get("bid")), help=f"ask {fmt.price(d.get('ask'))}")
    ui.kpi(c[2], "Spread", f"{spread:g}" + (f" / {cap:g}" if cap is not None else " (no cap)"),
           help="Points now against this pair's cap (Instruments). Above the cap, or with no cap, no order is sent.")
    ui.kpi(c[3], "Sessions open", ", ".join(d.get("sessions") or []) or
           ("none" if d.get("market_open", True) else "market closed"))
    items = [(f"{tf} {str(t.get('bias', '?'))}", BIAS_TONE.get(t.get("bias"), "gray")) for tf, t in
             (d.get("trend") or {}).items()]
    if d.get("spread_ok") is False:
        items.append(("spread above its cap", "red", ":material/swap_vert:"))
    if not d.get("market_open", True):
        items.append(("market closed", "gray", ":material/bedtime:"))
    ui.badges(items)


def _levels(d: dict) -> None:
    near = d.get("nearby") or {}
    rows = [{"where": where, "level": r["name"], "price": fmt.price(r["price"]), "ATR away": f"{r['distance_atr']:g}"}
            for where, key in (("above", "above"), ("below", "below")) for r in near.get(key) or []]
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True)
    else:
        st.caption("No key level near the price.")
    atr = d.get("atr") or {}
    st.caption(f"ATR H1 {fmt.price(atr.get('H1'))} · M15 {fmt.price(atr.get('M15'))}. Distances are in ATR(H1).")


def _news(d: dict) -> None:
    events = d.get("events") or []
    if not events:
        st.caption("No high or medium-impact news for this pair in the next 24 h.")
        return
    st.dataframe(pd.DataFrame([{"Kampala": fmt.short(e["time"]), "currency": e["currency"], "event": e["title"],
                                "impact": e["impact"]} for e in events[:6]]), hide_index=True)


def _take(a: Api, d: dict, s: dict, mode: str, online: bool, age_s: float) -> None:
    """The Take button of one setup, with its Confirm step. Disabled when it cannot work: the bot is offline or
    not in Approve / Auto, or the setup has expired (the bot keeps it `expires_in` seconds)."""
    g = s["signal"]
    setup_id = g.get("setup_id")
    args = {"setup_id": setup_id, "symbol": d["symbol"], "strategy": s["strategy"], "side": g["side"]}
    label = commands.label("execute_setup", args)
    if not setup_id:
        st.caption(f"Cannot be taken: {g.get('not_tradable') or 'the bot that analysed it places no orders'}.")
        return
    left = float(g.get("expires_in") or 0) - age_s
    why = ("the bot is offline" if not online else
           f"the mode is {MODE_LABEL.get(mode, mode)}: a setup is taken in Approve or Auto" if mode not in
           ("approve", "auto") else "this analysis is too old: analyze again" if left <= 0 else "")
    cid = f"take_{setup_id}"
    if not confirming(cid):
        if st.button(f"{label}…", key=f"an_take_{setup_id}", type="primary", icon=":material/bolt:",
                     disabled=bool(why)):
            ask_confirm(cid, bot_mode=mode, **args)
        st.caption(f"Not available: {why}." if why else
                   f"Asks to Confirm. The setup stands for about {max(1, round(left / 60))} more min, and only on "
                   "this candle.")
        return
    state = {"mode": mode, "account": (reads.status(a) or {}).get("state", {}).get("account") or {}}
    body = confirmed(cid, commands.confirm_question("execute_setup", args, state),
                     f"{commands.CONFIRM}: {label[0].lower()}{label[1:]}", bot_mode=mode)
    if body is not None:
        res = command(a.post, f"/setups/{setup_id}/take",
                      {"confirmed": True, "symbol": body["symbol"], "strategy": body["strategy"],
                       "side": body["side"]}, wait="Sending the order… up to 30 s", what=label)
        code = (res.get("data") or {}).get("code")
        if code and not res.get("pending"):  # say what became of it in plain words, then the bot's own message
            st.session_state["last_result"] = (bool(res.get("ok")), f"{TAKE_CODES.get(code, code)}: "
                                               f"{res.get('message', '')}", datetime.now(UTC).timestamp())
        reads.clear_status()
        st.rerun()


def _strategies(a: Api, d: dict, mode: str, online: bool, age_s: float) -> None:
    rows = d.get("strategies") or []
    if not rows:
        ui.empty("No strategy is configured on this bot.", ":material/rule:")
        return
    setups = [s for s in rows if s.get("signal")]
    ui.card_title(f"Setups that trigger now · {len(setups)}" if setups else "No rule setup triggers now")
    for s in setups:
        g = s["signal"]
        buy = g["side"] == "buy"
        with st.container(border=True):
            left, right = st.columns([3, 2], vertical_alignment="center")
            with left:
                ui.badges([(g["side"].upper(), "green" if buy else "red",
                            ":material/trending_up:" if buy else ":material/trending_down:"),
                           (tables.strategy_label(s["strategy"]), "blue"), (s.get("timeframe", ""), "gray"),
                           ("enabled on this pair" if s.get("enabled") else "NOT enabled on this pair",
                            "green" if s.get("enabled") else "orange")])
                st.markdown(f"**Entry ~{fmt.price(g['entry'])}** · SL {fmt.price(g['sl'])} · TP {fmt.price(g['tp'])}"
                            + (f" · {g['rr']:g}R" if g.get("rr") is not None else "") + f"  \n{g.get('reason', '')}")
                if not s.get("enabled"):
                    st.caption("This strategy is not switched on for this pair: it was not chosen by testing there. "
                               "Taking it is your own decision.")
            with right:
                _take(a, d, s, mode, online, age_s)
    with ui.card("Every strategy's check on its last closed candle"):
        st.dataframe(pd.DataFrame([{
            "strategy": tables.strategy_label(s["strategy"]), "timeframe": s.get("timeframe", ""),
            "on this pair": "enabled" if s.get("enabled") else "not enabled",
            "verdict": (f"{s['signal']['side'].upper()} setup" if s.get("signal") else s.get("decision", "")),
            "plan": " · ".join((s.get("plan") or [])[:2])} for s in rows]), hide_index=True,
            column_config={"verdict": st.column_config.TextColumn(width="medium"),
                           "plan": st.column_config.TextColumn(width="large")})


def analyze() -> None:
    a = owner_api()
    status = reads.status(a) or {}
    state = status.get("state") or {}
    online, mode = bool(status.get("online")), status.get("mode", "off")
    ui.header("Analyze", "Your bot's reading of one pair now: chart and levels, trend, sessions, spread, news, and "
                         "every strategy's verdict. A rule setup that triggers now can be taken from here.",
              [("account 1 · your bot", "blue", ":material/smart_toy:"),
               (f"mode {MODE_LABEL.get(mode, mode)}" if online else "bot OFFLINE", ui.mode_tone(mode) if online
                else "red", ui.MODE_ICON.get(mode) if online else ":material/cloud_off:")])
    last_result()
    pending_panel()
    _ask(a, online, _pairs(a, state))
    kept = st.session_state.get("analysis")
    if not kept:
        ui.empty("Choose a pair and press Analyze. In Telegram the same is /analyze SYMBOL.", ":material/query_stats:")
        return
    d = kept["data"]
    age_s = max(0.0, datetime.now(UTC).timestamp() - float(kept["at"]))
    st.caption(f"{d['symbol']} · analysed {fmt.age(age_s)} ago ({fmt.local(d.get('time'), False)[:16]} Kampala). "
               "Prices move on: analyze again before acting on an old reading.")
    _summary(d)
    left, right = st.columns([3, 2])
    with left, ui.card(f"{d['symbol']} M15"):
        if d.get("chart"):
            st.plotly_chart(charts.analysis_chart(d["chart"], chart_lines(d), ""), key="an_chart",
                            config={"displayModeBar": False})
        else:
            ui.empty("No chart came with this analysis.", ":material/candlestick_chart:")
    with right:
        with ui.card("Key levels near the price"):
            _levels(d)
        with ui.card("News in the next 24 h"):
            _news(d)
    _strategies(a, d, mode, online, age_s)
    with st.expander("The same analysis as Telegram sends it"):
        st.text(format_analysis(d))
