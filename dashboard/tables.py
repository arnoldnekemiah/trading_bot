"""Pure table builders for the dashboard pages (no Streamlit import, so they are unit-tested)."""

from __future__ import annotations

import json

import pandas as pd

from bot.instruments import is_crypto
from dashboard import fmt
from dashboard.charts import SYMBOL_ORDER

SIGNAL_COLUMNS = ["created_at", "strategy", "symbol", "side", "entry", "sl", "tp", "mode", "status", "status_reason",
                  "decided_by", "id"]
ERROR_COLUMNS = ["time", "account", "component", "message", "details"]
MODE_COLUMNS = ["time", "from_mode", "to_mode", "actor", "source", "reason"]
REFUSAL_COLUMNS = ["time", "account", "actor", "source", "to", "why"]


def _frame(rows: list[dict], columns: list[str], time_cols: tuple[str, ...]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=columns)
    df = pd.DataFrame(rows)
    for c in time_cols:
        if c in df:
            df[c] = df[c].map(fmt.local)
    for c in columns:
        if c not in df:
            df[c] = None
    return df[columns]


def signals_frame(rows: list[dict]) -> pd.DataFrame:
    """Signals newest first with what the bot did with each one (status) and why (status_reason)."""
    return _frame(rows, SIGNAL_COLUMNS, ("created_at",))


def _account(v) -> str:
    return "-" if v is None else f"#{v}"


def errors_frame(rows: list[dict]) -> pd.DataFrame:
    df = _frame([{**r, "account": _account(r.get("account_id"))} for r in rows], ERROR_COLUMNS, ("time",))
    if len(df):
        df["details"] = df["details"].map(lambda d: json.dumps(d, default=str) if d else "")
    return df


def mode_changes_frame(rows: list[dict]) -> pd.DataFrame:
    return _frame(rows, MODE_COLUMNS, ("time",))


def refusals_frame(audit_rows: list[dict]) -> pd.DataFrame:
    """Audit rows of action mode_change_refused: who asked for which mode and why the bot said no."""
    rows = [{"time": r.get("time"), "account": _account(r.get("account_id")), "actor": r.get("actor"),
             "source": r.get("source"),
             "to": (r.get("details") or {}).get("to"), "why": (r.get("details") or {}).get("why")}
            for r in audit_rows]
    return _frame(rows, REFUSAL_COLUMNS, ("time",))


def status_counts(rows: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        out[r.get("status", "?")] = out.get(r.get("status", "?"), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def symbol_choices(configs: list[dict]) -> list[str]:
    """The fixed symbol order plus every symbol some strategy config lists (e.g. XAUUSD), each once; never crypto
    (the bot does not trade it)."""
    extra = set()
    for cfg in configs:
        for s in ((cfg or {}).get("data") or {}).get("symbols") or []:
            extra.add(str(s))
    return [s for s in [*SYMBOL_ORDER, *sorted(extra - set(SYMBOL_ORDER))] if not is_crypto(s)]


# --------------------------------------------------------------------------- Neketrader pages (display frames)

STRATEGY_LABEL = {"ai_chart": "🤖 AI chart", "manual": "✋ Manual test", "order_block": "Order blocks",
                  "supply_demand": "Supply & demand", "session_breakout": "Session breakout",
                  "volume_profile": "Volume profile", "quiet_range": "Quiet range",
                  "scalp_reversion": "⚡ Scalping (Gold)", "trend_pullback": "Trend pullback (H1)"}
SIDE_LABEL = {"buy": "▲ Buy", "sell": "▼ Sell"}


def strategy_label(name: str | None) -> str:
    return STRATEGY_LABEL.get(str(name), str(name or "-").replace("_", " "))


def journal_frame(rows: list[dict]) -> pd.DataFrame:
    """Trades for the journal table: readable labels, Kampala times, '-' while a trade is open."""
    out = []
    for r in rows:
        out.append({"id": r.get("id"), "opened": fmt.short(r.get("open_time")), "symbol": r.get("symbol"),
                    "strategy": strategy_label(r.get("strategy")),
                    "side": SIDE_LABEL.get(r.get("side"), r.get("side")), "status": r.get("status"),
                    "entry": r.get("open_price"), "exit": r.get("close_price"), "R": r.get("r_multiple"),
                    "profit": r.get("profit"), "closed": fmt.short(r.get("close_time")),
                    "exit reason": r.get("close_reason") or "-"})
    df = pd.DataFrame(out, columns=["id", "opened", "symbol", "strategy", "side", "status", "entry", "exit", "R",
                                    "profit", "closed", "exit reason"])
    num = ["entry", "exit", "R", "profit"]
    df[num] = df[num].apply(pd.to_numeric, errors="coerce")  # None -> NaN, shown as "-"
    return df


def journal_summary(rows: list[dict]) -> dict:
    closed = [r for r in rows if r.get("status") == "closed"]
    wins = [r for r in closed if (r.get("profit") or 0) > 0]
    return {"trades": len(rows), "open": len(rows) - len(closed), "closed": len(closed),
            "win_rate": len(wins) / len(closed) if closed else None,
            "net": sum((r.get("profit") or 0) for r in closed),
            "net_r": sum((r.get("r_multiple") or 0) for r in closed)}


def strategies_by_symbol(configs: dict[str, list[str]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for name, syms in configs.items():
        for s in syms:
            out.setdefault(s, []).append(name)
    return out


def market_watch(state: dict, caps: dict[str, float | None], configs: dict[str, list[str]]) -> list[dict]:
    """One card per quoted instrument: prices, spread against its cap, trades today, strategies on it, and for a
    client account whether it is offered to it and one of its AI pairs (the bot's own state: no admin calls)."""
    by_sym = strategies_by_symbol(configs)
    today = (state.get("today") or {}).get("trades_today") or {}
    ai_today = (state.get("today") or {}).get("ai_trades_today") or {}
    scalp_today = (state.get("today") or {}).get("scalp_trades_today") or {}
    scalping = set(state.get("scalping") or [])
    lim = state.get("ai_limits") or {}
    open_syms = {p.get("symbol") for p in state.get("positions") or [] if p.get("ours")}
    inst = state.get("instruments") or {}
    offered, ai = inst.get("offered"), inst.get("ai")
    order = {s: i for i, s in enumerate(SYMBOL_ORDER)}
    rows = []
    for sym, q in sorted((state.get("quotes") or {}).items(), key=lambda kv: (order.get(kv[0], 99), kv[0])):
        rows.append({"symbol": sym, "bid": q.get("bid"), "ask": q.get("ask"), "spread": q.get("spread_pts"),
                     "cap": caps.get(sym, q.get("max_spread")), "trades_today": today.get(sym, 0),
                     "day_cap": lim.get("rule_trades_per_day") or 1, "ai_today": ai_today.get(sym, 0),
                     "ai_day_cap": lim.get("max_trades_per_symbol_per_day") or 1,
                     "scalping": sym in scalping, "scalp_today": scalp_today.get(sym, 0),
                     "scalp_day_cap": lim.get("scalp_trades_per_day") or 1,
                     "open": sym in open_syms, "strategies": [strategy_label(n) for n in by_sym.get(sym, [])],
                     "offered": None if offered is None else sym in offered,
                     "ai": None if ai is None else sym in ai})
    return rows


LAB_ICON = {"holds up": "✅", "weak evidence": "⚠️", "not better than chance": "⚠️", "too few trades": "⚪",
            "FAILED the holdout": "❌", "FAILED out of sample": "❌"}


def lab_text(result: dict | None) -> str:
    """The lab's verdict on one strategy and pair in a few words (FR-45): walk-forward trades and R, the estimate,
    and (FR-47) the t-stat of the average R when the lab computed it."""
    if not result:
        return "not tested"
    verdict = str(result.get("verdict") or "?")
    t = result.get("oos_t_stat")
    return (f"{LAB_ICON.get(verdict, '')} {verdict.lower()} · {result.get('oos_trades') or 0} trades "
            f"{float(result.get('oos_sum_r') or 0):+.1f}R" + (f" · t {float(t):.1f}" if t is not None else "")).strip()


def strategy_monitor(state: dict, configs: dict[str, list[str]],
                     lab: dict[tuple[str, str], dict] | None = None) -> pd.DataFrame:
    """Every enabled strategy/instrument with its switch, the lab's verdict on it, the last checked candle and the
    decision (why or why not)."""
    decisions = state.get("decisions") or {}
    switches = state.get("switches") or {}
    rows = []
    for name, syms in sorted(configs.items()):
        for sym in syms:
            d = decisions.get(f"{name}:{sym}") or {}
            on = switches.get(name, True) and switches.get(f"{name}:{sym}", True)
            rows.append({"strategy": strategy_label(name), "pair": sym, "switch": "on" if on else "paused",
                         "lab": lab_text((lab or {}).get((name, sym))),
                         "last candle": fmt.local(d.get("candle_utc"), False) if d else "-",
                         "decision": d.get("reason") or "waiting for the next closed candle",
                         "signal": "✅ signal" if d.get("signal") else ""})
    return pd.DataFrame(rows, columns=["strategy", "pair", "switch", "lab", "last candle", "decision", "signal"])


VERDICT_TONE = {"holds up": "green", "weak evidence": "orange", "not better than chance": "orange",
                "too few trades": "gray", "FAILED the holdout": "red", "FAILED out of sample": "red"}


def scalping_card(status: dict) -> dict:
    """The Strategies page's "Scalping on Gold" card from GET /scalping: badges, the rule in plain words, today's
    count and the lab's result (FR-43)."""
    p, lab = status.get("params") or {}, status.get("lab")
    on, switch = bool(status.get("enabled")), status.get("switch", True)
    badges = [("Scalping ON" if on else "Scalping off", "green" if on else "gray", ":material/bolt:")]
    if on and not switch:
        badges.append(("paused (switch)", "orange", ":material/pause_circle:"))
    if lab:
        verdict = lab.get("verdict")
        badges.append((f"lab: {verdict}", VERDICT_TONE.get(verdict, "gray"), ":material/science:"))
    else:
        badges.append(("lab not run", "gray", ":material/science:"))
    rr = p.get("rr", 1)
    target = "the middle band" if p.get("tp") == "mid" else f"{rr:g}R (the stop distance x {rr:g})"
    wait = "waits for the next candle to close back inside the band" if p.get("confirm") == "reentry" else \
        "enters on the close outside the band"
    trend = ", only with the 200-EMA trend" if p.get("trend_filter") == "ema" else ""
    rule = (f"Fades a {status.get('timeframe', 'M5')} Bollinger-band extreme ({p.get('bb_period', 20)}, "
            f"{p.get('bb_std', 2):g} sd) on {status.get('symbol', 'XAUUSD')}: {wait}{trend}. Target {target}; "
            f"closes after {p.get('max_hold_minutes', 90)} minutes at most; no entry while the spread is over "
            f"{p.get('max_spread_stop_frac', 0.25):.0%} of the stop. Hours: {p.get('session', '-')}.")
    lab_line = None
    if lab:
        lab_line = (f"Lab ({str(lab.get('data_end') or '')[:10]}): walk-forward {lab.get('oos_trades', 0)} trades, "
                    f"win rate {(lab.get('oos_win_rate') or 0):.0%}, average {lab.get('oos_avg_r', 0):+g}R, "
                    f"PF {lab.get('oos_pf_r', '-')}; holdout {lab.get('holdout_trades', 0)} trades "
                    f"({lab.get('trades_per_week', 0):g} a week), {lab.get('holdout_sum_r', 0):+g}R. "
                    f"Report: {lab.get('report', '-')}.")
    d = status.get("decision") or {}
    return {"badges": badges, "rule": rule, "lab": lab_line, "on": on,
            "today": f"{status.get('today', 0)}/{status.get('per_day', 1)} scalps on {status.get('symbol')} today",
            "decision": (f"{fmt.local(d.get('candle_utc'), False)}: {d.get('reason')}" if d else None)}


AI_RESULT_TONE = (("traded", "green"), ("sent for", "blue"), ("not traded", "red"), ("idea refused", "orange"),
                  ("paper", "violet"), ("not tracked", "orange"), ("error", "red"), ("no trade", "gray"),
                  ("skipped", "gray"))


def ai_result_tone(text: str) -> str:
    for prefix, tone in AI_RESULT_TONE:
        if text.startswith(prefix):
            return tone
    return "gray"


def ai_scan_frame(scan: dict | None) -> pd.DataFrame:
    rows = [{"pair": sym, "result": what} for sym, what in ((scan or {}).get("results") or {}).items()]
    return pd.DataFrame(rows, columns=["pair", "result"])


def ai_entries_frame(entries: list[dict]) -> pd.DataFrame:
    """The AI entry plans a bot is watching (FR-41), from its state."""
    cols = ["pair", "plan", "SL", "TP", "until", "kind"]
    rows = [{"pair": e.get("symbol"), "plan": f"{str(e.get('side', '')).upper()} {e.get('kind')} at "
                                              f"{fmt.price(e.get('price'))}",
             "SL": fmt.price(e.get("sl")), "TP": fmt.price(e.get("tp")), "until": fmt.local(e.get("until"))[11:16],
             "kind": "paper" if e.get("paper") else "trades"} for e in entries]
    return pd.DataFrame(rows, columns=cols)


def active_profile(audit_rows: list[dict]) -> tuple[str, str] | None:
    """(profile name, when in Kampala time) of the newest config_profile audit row."""
    rows = [r for r in audit_rows if r.get("action") == "config_profile"]
    if not rows:
        return None
    r = max(rows, key=lambda r: r.get("time") or "")
    return str((r.get("details") or {}).get("profile") or "?"), fmt.local(r.get("time"), False)
