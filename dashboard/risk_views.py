"""Risk & limits (FR-8 to FR-10, FR-41, FR-46, FR-49, FR-51): every risk setting of the active risk config on one
page, in tabs, saved once as one new version after a field-by-field review. Before FR-51 these sat in five places
(the YAML editor, two Instruments cards, the Instruments rows and an Accounts card), each save its own version.

Per-pair settings (spread caps, deviation, the pairs offered to clients) stay on Instruments; the YAML of anything
is in the Config editor. The values are the administrator's: nothing here suggests or fills one."""

from __future__ import annotations

import copy
import re
from datetime import UTC, date, datetime, time

import pandas as pd
import streamlit as st

from dashboard import reads, tables, ui
from dashboard.common import call, done, note, owner_api, saved_note

HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
SCOPES = {"pair": "One count per pair, shared by the rule strategies (the first to fire takes the day)",
          "strategy_pair": "Each rule strategy its own count per pair (as the lab tested them)"}
TRADING_DAYS = {"utc": "UTC calendar day", "broker": "Broker day: from one rollover to the next"}


def _opt(col, label: str, value, key: str, help: str, *, hi: float = 100.0, step: float = 0.5,
         integer: bool = False) -> float | int | None:
    """A number where 0 means "not set" / "off" (saved as null)."""
    if integer:
        v = col.number_input(label, min_value=0, max_value=int(hi), value=int(value or 0), step=1, key=key,
                             help=help + " 0 = not set.")
        return int(v) or None
    v = col.number_input(label, min_value=0.0, max_value=float(hi), value=float(value or 0), step=step, key=key,
                         help=help + " 0 = not set.", format="%g")
    return float(v) or None


def _int(col, label: str, value, key: str, help: str, lo: int = 1, hi: int = 20) -> int:
    return int(col.number_input(label, min_value=lo, max_value=hi, value=int(value if value is not None else lo),
                                step=1, key=key, help=help))


def _steps_text(steps: list) -> str:
    return ", ".join(f"{dd:g}:{m:g}" for dd, m in steps or [])


def _parse_steps(text: str) -> list[list[float]] | None:
    """ "5:0.5, 10:0.25" -> [[5, 0.5], [10, 0.25]]; None when it does not parse."""
    out = []
    for part in [p.strip() for p in text.split(",") if p.strip()]:
        try:
            dd, m = (float(x) for x in part.split(":"))
        except ValueError:
            return None
        if dd <= 0 or not 0 < m <= 1:
            return None
        out.append([dd, m])
    return out


def _limits(new: dict, v: int) -> None:
    lim = new.setdefault("limits", {})
    st.caption("Without the five limits the bot refuses Approve and Auto. The loss limits count the bot's own trades "
               "only, each against the equity it was sized on: deposits, withdrawals and manual trades never trip "
               "them.")
    c = st.columns(3)
    lim["risk_per_trade_pct"] = _opt(c[0], "Risk per trade (%)", lim.get("risk_per_trade_pct"), f"rk_rpt_{v}",
                                     "Equity lost at the stop loss of one trade; also the ceiling of every client "
                                     "account's own value.", hi=10, step=0.05)
    lim["max_daily_loss_pct"] = _opt(c[1], "Daily loss limit (%)", lim.get("max_daily_loss_pct"), f"rk_dl_{v}",
                                     "The bot's result today; hit -> Off (open trades keep SL/TP).")
    lim["max_drawdown_pct"] = _opt(c[2], "Max drawdown (%)", lim.get("max_drawdown_pct"), f"rk_dd_{v}",
                                   "The bot's drop from its peak; hit -> Off.", step=1.0)
    c = st.columns(3)
    lim["max_open_trades_total"] = _opt(c[0], "Open trades in total", lim.get("max_open_trades_total"),
                                        f"rk_ot_{v}", "Across every pair.", hi=50, integer=True)
    lim["max_open_trades_per_symbol"] = _opt(c[1], "Open trades per pair", lim.get("max_open_trades_per_symbol"),
                                             f"rk_op_{v}", "On one pair at once.", hi=20, integer=True)
    new["min_lot_max_risk_pct"] = _opt(c[2], "Minimum lot: max risk (%)", new.get("min_lot_max_risk_pct"),
                                       f"rk_ml_{v}", "Small accounts: when the risk-based size is below the broker's "
                                       "minimum lot, trade the minimum lot anyway if it risks at most this. Off "
                                       "refuses such signals.")
    if (new.get("min_lot_max_risk_pct") or 0) > (lim.get("risk_per_trade_pct") or 0) * 4:
        st.warning("The minimum-lot rule lets one trade risk far more than the risk per trade.",
                   icon=":material/warning:")
    c = st.columns(3)
    new["live_default_risk_pct"] = _opt(c[0], "Live client accounts: default risk (%)",
                                        new.get("live_default_risk_pct"), f"rk_ld_{v}",
                                        "A client account allowed to trade live whose client kept \"Default\"; never "
                                        "above the risk per trade.", hi=10, step=0.01)
    since = new.get("drawdown_peak_since")
    from_date = c[1].checkbox("Count the drawdown from a date", value=since is not None, key=f"rk_dps_on_{v}",
                              help="Off: from the bot's all-time peak. On: from the start of that day (UTC), e.g. a "
                                   "new account.")
    day = c[2].date_input("Drawdown counted from", value=datetime.fromisoformat(since).date() if since
                          else date.today(), key=f"rk_dps_{v}", disabled=not from_date)
    new["drawdown_peak_since"] = datetime.combine(day, time.min, UTC).isoformat() if from_date else None
    if since and from_date and datetime.fromisoformat(since).date() == day:
        new["drawdown_peak_since"] = since  # unchanged: keep the stored instant


def _frequency(new: dict, v: int) -> None:
    st.caption("More trades also put more at risk at once: only the loss limits and the brakes stop a losing run.")
    c = st.columns(3)
    new["max_trades_per_symbol_per_day"] = _int(c[0], "Rule strategies: trades per pair per day",
                                                new.get("max_trades_per_symbol_per_day"), f"rk_tpd_{v}",
                                                "Rule strategies and manual test trades.")
    scope = new.get("trades_per_day_scope") or "pair"
    new["trades_per_day_scope"] = c[1].selectbox("Whose turn the daily count is", list(SCOPES),
                                                 index=list(SCOPES).index(scope if scope in SCOPES else "pair"),
                                                 format_func=SCOPES.get, key=f"rk_scope_{v}")
    new["scalp_trades_per_symbol_per_day"] = _int(c[2], "Scalping: trades per pair per day",
                                                  new.get("scalp_trades_per_symbol_per_day"), f"rk_spd_{v}",
                                                  "The scalping strategies' own count per pair (Gold, BTCUSD; "
                                                  "switched on on Strategies).", hi=50)


def _brakes(new: dict, v: int) -> None:
    st.caption("Each brake is off until you set it. A pause switches one strategy and pair off by itself (audited, "
               "on Telegram); switch it back on on Strategies once you have looked at it.")
    c = st.columns(3)
    new["max_weekly_loss_pct"] = _opt(c[0], "Weekly loss limit (%)", new.get("max_weekly_loss_pct"), f"rk_wl_{v}",
                                      "The bot's own trades since Monday's trading day; hit -> Off.")
    new["max_open_risk_pct"] = _opt(c[1], "Max risk open at once (%)", new.get("max_open_risk_pct"), f"rk_or_{v}",
                                    "Open positions' risk to their stops plus the new trade's, % of equity.")
    new["max_same_currency_direction"] = _opt(c[2], "Currency cap (trades per currency direction)",
                                              new.get("max_same_currency_direction"), f"rk_cc_{v}",
                                              "No new entry when this many open trades already hold the same currency "
                                              "the same way (EURUSD sell + GBPUSD sell are both long USD).", hi=20,
                                              integer=True)
    sp = new.setdefault("strategy_pause", {})
    c = st.columns(3)
    losses = _opt(c[0], "Pause a pair after N losses in a row", sp.get("max_consecutive_losses"), f"rk_cl_{v}",
                  "Closed live trades of that strategy and pair (2 or more).", hi=50, integer=True)
    sp["max_consecutive_losses"] = None if losses is None else max(2, losses)
    sp["max_daily_loss_r"] = _opt(c[1], "Pause a pair after R lost today", sp.get("max_daily_loss_r"),
                                  f"rk_dr_{v}", "Summed R of that strategy and pair's trades closed today.", hi=50)
    new["drift_auto_pause"] = c[2].toggle("Drift auto-pause", value=bool(new.get("drift_auto_pause")),
                                          key=f"rk_drift_{v}",
                                          help="Once a trading day, switch off a live pair whose average R is at "
                                               "least two standard errors below its backtest's (20+ trades). Off: "
                                               "the daily Telegram message with its switch-off buttons only.")
    ad = new.setdefault("adaptive", {})
    c = st.columns(3)
    text = c[0].text_input("Less risk in a drawdown", _steps_text(ad.get("drawdown_steps")), key=f"rk_steps_{v}",
                           placeholder="e.g. 5:0.5, 10:0.25",
                           help="drawdown %:multiplier pairs: at 5% drawdown half the risk, at 10% a quarter. Empty "
                                "= off.")
    steps = _parse_steps(text)
    if steps is None:
        st.error("Write the drawdown steps as drawdown%:multiplier, e.g. 5:0.5, 10:0.25 (multiplier above 0, at "
                 "most 1).", icon=":material/error:")
        st.session_state["rk_invalid"] = True
    else:
        ad["drawdown_steps"] = steps
    ad["high_vol_atr_ratio"] = _opt(c[1], "High volatility at ATR ratio", ad.get("high_vol_atr_ratio"),
                                    f"rk_hv_{v}", "The strategy's ATR over the median ATR of its history bars.",
                                    hi=10, step=0.1)
    ad["high_vol_multiplier"] = float(c[2].number_input("Risk multiplier in high volatility", min_value=0.05,
                                                        max_value=1.0, value=float(ad.get("high_vol_multiplier") or 1),
                                                        step=0.05, key=f"rk_hvm_{v}"))


def _hhmm(col, label: str, value: str, key: str, help: str) -> str:
    out = col.text_input(label, value or "", key=key, help=help).strip()
    if not HHMM.match(out):
        st.error(f"{label}: write the time as HH:MM (UTC).", icon=":material/error:")
        st.session_state["rk_invalid"] = True
    return out


def _execution(new: dict, v: int) -> None:
    st.caption("How the bot places orders and follows the broker (FR-46).")
    c = st.columns(3)
    new["max_entry_drift_r"] = float(c[0].number_input("Max entry drift (share of the stop)", min_value=0.05,
                                                       max_value=2.0, value=float(new.get("max_entry_drift_r") or 0.3),
                                                       step=0.05, key=f"rk_edr_{v}",
                                                       help="A signal whose price moved more than this share of its "
                                                            "stop distance is refused (Approve, Auto, Confirm)."))
    new["max_entry_drift_points"] = _opt(c[1], "Max entry drift (points)", new.get("max_entry_drift_points"),
                                         f"rk_edp_{v}", "An absolute cap as well.", hi=100000, step=1.0)
    new["spread_breach_seconds"] = _int(c[2], "Wide spread: pause a pair after (s)", new.get("spread_breach_seconds"),
                                        f"rk_sb_{v}", "A pair's spread above its cap this long pauses its entries.",
                                        hi=3600)
    c = st.columns(3)
    new["connection_grace_seconds"] = _int(c[0], "MT5 link lost: keep the mode for (s)",
                                           new.get("connection_grace_seconds"), f"rk_cg_{v}",
                                           "Then Off. 0 = Off at the first failed check.", lo=0, hi=3600)
    new["infra_grace_seconds"] = _int(c[1], "Redis/Postgres down: keep the mode for (s)",
                                      new.get("infra_grace_seconds"), f"rk_ig_{v}",
                                      "No new entries meanwhile; then Off. 0 = Off at once.", lo=0, hi=600)
    new["approval_timeout_seconds"] = _int(c[2], "Approve: Yes/No expires after (s)",
                                           new.get("approval_timeout_seconds"), f"rk_at_{v}", "", lo=5, hi=3600)
    c = st.columns(3)
    auto = c[0].toggle("Rollover from the broker's clock", value=new.get("rollover_utc") == "auto",
                       key=f"rk_roll_auto_{v}", help="The broker's server midnight, daylight saving included. Off: "
                                                     "a fixed UTC time.")
    if auto:
        new["rollover_utc"] = "auto"
    else:
        current = new.get("rollover_utc") if new.get("rollover_utc") != "auto" else "21:00"
        new["rollover_utc"] = _hhmm(c[1], "Rollover (UTC)", current, f"rk_roll_{v}",
                                    "The broker's swap time; zone and scalp time exits stay ahead of it.")
    day = new.get("trading_day") or "utc"
    new["trading_day"] = c[2].selectbox("The trading day the daily limits use", list(TRADING_DAYS),
                                        index=list(TRADING_DAYS).index(day if day in TRADING_DAYS else "utc"),
                                        format_func=TRADING_DAYS.get, key=f"rk_td_{v}")


def _news(new: dict, v: int) -> None:
    n, w = new.setdefault("news", {}), new.setdefault("weekend", {})
    st.caption("No new entries around high-impact news, nor over the forex weekend.")
    c = st.columns(3)
    n["enabled"] = c[0].toggle("News blackout", value=bool(n.get("enabled", True)), key=f"rk_ne_{v}")
    n["feed"] = c[1].toggle("Use the weekly calendar feed", value=bool(n.get("feed", True)), key=f"rk_nf_{v}",
                            help="config/news.csv always applies; the free feed adds the week's events.")
    n["impact"] = c[2].multiselect("Impacts that pause entries", ["high", "medium", "low"],
                                   default=[i for i in n.get("impact") or ["high"] if i in ("high", "medium", "low")],
                                   key=f"rk_ni_{v}")
    c = st.columns(3)
    n["minutes_before"] = _int(c[0], "Minutes before an event", n.get("minutes_before"), f"rk_nb_{v}", "", lo=0,
                               hi=240)
    n["minutes_after"] = _int(c[1], "Minutes after", n.get("minutes_after"), f"rk_na_{v}", "", lo=0, hi=240)
    c = st.columns(3)
    w["friday_cutoff_utc"] = _hhmm(c[0], "Friday: no entries from (UTC)", w.get("friday_cutoff_utc", "20:00"),
                                   f"rk_wf_{v}", "Forex only.")
    w["sunday_open_utc"] = _hhmm(c[1], "Sunday: entries again from (UTC)", w.get("sunday_open_utc", "22:00"),
                                 f"rk_ws_{v}", "Forex only.")


def _review(a, data: dict, new: dict, version: int) -> None:
    with ui.card("Review and save"):
        changes = tables.risk_diff(data, new)
        invalid = st.session_state.pop("rk_invalid", False)
        if not changes:
            st.caption(f"No changes yet. Active: risk version {version}.")
            return
        st.dataframe(pd.DataFrame(changes), hide_index=True,
                     column_config={"setting": st.column_config.TextColumn(width="medium")})
        gone = [k for k, v in (new.get("limits") or {}).items()
                if v is None and (data.get("limits") or {}).get(k) is not None]
        if gone:  # FR-54: said before the save, not found out from a bot that went Off
            st.warning("Saving this switches a bot in Approve or Auto to Off: without " + ", ".join(gone) + " no "
                       "order can be sized or checked.", icon=":material/warning:")
        comment = st.text_input("What changed and why (audit log)", key=f"rk_comment_{version}")
        if st.button(f"Save as risk version {version + 1}", type="primary", icon=":material/save:",
                     key="rk_save", disabled=invalid):
            body = {k: v for k, v in new.items() if k != "version"}
            checked = call(a.post, "/configs/risk/validate", {"data": body})
            if checked is None:
                return
            if not checked.get("ok"):
                st.error("The risk config was refused:", icon=":material/error:")
                st.dataframe(pd.DataFrame(checked.get("errors") or []), hide_index=True)
                return
            res = call(a.post, "/configs/risk", {"data": body, "comment": comment or "Risk & limits"})
            if res:
                reads.clear()
                done(*saved_note(f"Saved as risk version {res['version']} ({len(changes)} change(s)); client bots "
                                 "load it within a minute", res.get("reload")))


def risk_limits() -> None:
    a = owner_api()
    ui.header("Risk & limits", "Every risk setting in one place: change any tab, review the changes, save once as a "
                               "new version. Per-pair spread caps are on Instruments.")
    note()
    cur = call(a.get, "/configs/risk")
    if not cur:
        return
    data, version = cur["data"], cur["version"]
    new = copy.deepcopy({k: val for k, val in data.items() if k != "version"})
    lim = new.get("limits") or {}
    ui.badges([(f"risk version {version}", "primary", ":material/verified:"),
               *([("limits complete", "green", ":material/check_circle:")] if all(
                   lim.get(k) is not None for k in ("risk_per_trade_pct", "max_daily_loss_pct", "max_drawdown_pct",
                                                    "max_open_trades_total", "max_open_trades_per_symbol"))
                 else [("limits not set: Approve and Auto stay off", "red", ":material/warning:")])])
    tabs = st.tabs(["Limits", "Trade frequency", "Brakes", "Execution", "News & weekend"], key="rk_tabs")
    with tabs[0]:
        _limits(new, version)
    with tabs[1]:
        _frequency(new, version)
    with tabs[2]:
        _brakes(new, version)
    with tabs[3]:
        _execution(new, version)
    with tabs[4]:
        _news(new, version)
    _review(a, data, new, version)
