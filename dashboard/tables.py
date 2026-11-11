"""Pure table builders for the dashboard pages (no Streamlit import, so they are unit-tested)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pandas as pd

from bot.instruments import crypto_refused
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
    (the bot does not trade it), apart from BTCUSD when a scalping strategy has it (FR-52)."""
    extra = set()
    for cfg in configs:
        data = (cfg or {}).get("data") or {}
        for s in data.get("symbols") or []:
            if not crypto_refused(s, data.get("name")):
                extra.add(str(s))
    return [s for s in [*SYMBOL_ORDER, *sorted(extra - set(SYMBOL_ORDER))] if not crypto_refused(s) or s in extra]


# --------------------------------------------------------------------------- Neketrader pages (display frames)

STRATEGY_LABEL = {"ai_chart": "🤖 AI chart", "manual": "✋ Manual test", "order_block": "Order blocks",
                  "supply_demand": "Supply & demand", "session_breakout": "Session breakout",
                  "volume_profile": "Volume profile", "quiet_range": "Quiet range",
                  "scalp_reversion": "⚡ Scalp: band fade", "trend_pullback": "Trend pullback (H1)",
                  "scalp_breakout": "⚡ Scalp: US-open breakout"}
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
    """One card per quoted instrument: prices, spread against its cap, trades today against the daily count (per
    pair, or per strategy and pair under trades_per_day_scope "strategy_pair", FR-46), a pause for a wide spread,
    strategies on it, and for a client account whether it is offered to it (the bot's own state: no admin calls)."""
    by_sym = strategies_by_symbol(configs)
    today = (state.get("today") or {}).get("trades_today") or {}
    scalp_today = (state.get("today") or {}).get("scalp_trades_today") or {}
    scalping = set(state.get("scalping") or [])
    lim = state.get("ai_limits") or {}
    per_strategy = lim.get("rule_trades_scope") == "strategy_pair"
    paused = set(state.get("spread_paused") or {})
    open_syms = {p.get("symbol") for p in state.get("positions") or [] if p.get("ours")}
    offered = (state.get("instruments") or {}).get("offered")
    order = {s: i for i, s in enumerate(SYMBOL_ORDER)}
    rows = []
    for sym, q in sorted((state.get("quotes") or {}).items(), key=lambda kv: (order.get(kv[0], 99), kv[0])):
        cap = lim.get("rule_trades_per_day") or 1
        rows.append({"symbol": sym, "bid": q.get("bid"), "ask": q.get("ask"), "spread": q.get("spread_pts"),
                     "cap": caps.get(sym, q.get("max_spread")), "trades_today": today.get(sym, 0),
                     "day_cap": cap, "day_text": (f"{today.get(sym, 0)} today · max {cap} per strategy"
                                                  if per_strategy else f"{today.get(sym, 0)}/{cap} today"),
                     "scalping": sym in scalping, "scalp_today": scalp_today.get(sym, 0),
                     "scalp_day_cap": lim.get("scalp_trades_per_day") or 1, "paused": sym in paused,
                     "open": sym in open_syms, "strategies": [strategy_label(n) for n in by_sym.get(sym, [])],
                     "offered": None if offered is None else sym in offered})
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
    """A Strategies page scalping card from one GET /scalping option: badges, the rule in plain words, today's
    count, the lab's result and the BTC note (FR-43, FR-52)."""
    p, lab, sym = status.get("params") or {}, status.get("lab"), status.get("symbol", "XAUUSD")
    on, switch = bool(status.get("enabled")), status.get("switch", True)
    badges = [("Scalping ON" if on else "Scalping off", "green" if on else "gray", ":material/bolt:")]
    if on and not switch:
        badges.append(("paused (switch)", "orange", ":material/pause_circle:"))
    if lab:
        verdict = lab.get("verdict")
        badges.append((f"lab: {verdict}", VERDICT_TONE.get(verdict, "gray"), ":material/science:"))
    else:
        badges.append(("lab not run", "gray", ":material/science:"))
    if status.get("crypto"):
        badges.append(("crypto exception · 24/7", "orange", ":material/currency_bitcoin:"))
    tf = status.get("timeframe", "M5")
    spread = f"no entry while the spread is over {p.get('max_spread_stop_frac', 0.25):.0%} of the stop"
    if status.get("strategy") == "scalp_breakout":
        stop = {"range_mid": "the middle of the range", "range_opposite": "the other side of the range"}.get(
            p.get("sl"), "an ATR multiple")
        narrow = f"; skips a range narrower than {p['min_range_atr']:g} ATR" if p.get("min_range_atr") else ""
        rule = (f"Buys or sells the first {tf} close beyond the US-open range ({p.get('range', '13:30-14:00 UTC')}) "
                f"on {sym}, entries until {p.get('entry_end', '17:00')}{narrow}. Stop at {stop}; target "
                f"{p.get('rr', 1.5):g}R; closes at {p.get('exit', '20:00')} UTC or after {p.get('max_hold_minutes')} "
                f"minutes; {spread}.")
        engine = "The US-open breakout"
    else:
        rr = p.get("rr", 1)
        target = "the middle band" if p.get("tp") == "mid" else f"{rr:g}R (the stop distance x {rr:g})"
        wait = "waits for the next candle to close back inside the band" if p.get("confirm") == "reentry" else \
            "enters on the close outside the band"
        trend = ", only with the 200-EMA trend" if p.get("trend_filter") == "ema" else ""
        rule = (f"Fades a {tf} Bollinger-band extreme ({p.get('bb_period', 20)}, "
                f"{p.get('bb_std', 2):g} sd) on {sym}: {wait}{trend}. Target {target}; "
                f"closes after {p.get('max_hold_minutes', 90)} minutes at most; {spread}. "
                f"Hours: {p.get('session', '-')}.")
        engine = "The band fade"
    lab_line = None
    if lab:
        lab_line = (f"Lab ({str(lab.get('data_end') or '')[:10]}): walk-forward {lab.get('oos_trades', 0)} trades, "
                    f"win rate {(lab.get('oos_win_rate') or 0):.0%}, average {lab.get('oos_avg_r', 0):+g}R, "
                    f"PF {lab.get('oos_pf_r', '-')}; holdout {lab.get('holdout_trades', 0)} trades "
                    f"({lab.get('trades_per_week', 0):g} a week), {lab.get('holdout_sum_r', 0):+g}R. "
                    f"Report: {lab.get('report', '-')}.")
    d = status.get("decision") or {}
    crypto_note = (" BTCUSD is the one crypto exception to the no-crypto rule (FR-52): it trades any hour, weekends "
                   "included, on your account only; long positions pay swap every night; the spread is about $20, "
                   "so stops stay wide.") if status.get("crypto") else None
    return {"badges": badges, "rule": rule, "lab": lab_line, "on": on, "engine": engine, "crypto_note": crypto_note,
            "today": f"{status.get('today', 0)}/{status.get('per_day', 1)} scalps on {sym} today",
            "decision": (f"{fmt.local(d.get('candle_utc'), False)}: {d.get('reason')}" if d else None)}


def active_profile(audit_rows: list[dict]) -> tuple[str, str] | None:
    """(profile name, when in Kampala time) of the newest config_profile audit row."""
    rows = [r for r in audit_rows if r.get("action") == "config_profile"]
    if not rows:
        return None
    r = max(rows, key=lambda r: r.get("time") or "")
    return str((r.get("details") or {}).get("profile") or "?"), fmt.local(r.get("time"), False)


# --------------------------------------------------------------------------- FR-51: verdict tones, fidelity, risk


def lab_tone(cell: str) -> str:
    """The tone of a lab column cell (lab_text): the six verdict states (FR-47), gray when not tested."""
    text = str(cell or "").lower()
    for verdict, tone in sorted(VERDICT_TONE.items(), key=lambda kv: -len(kv[0])):
        if verdict.lower() in text:
            return tone
    return "gray"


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


def fidelity_items(state: dict) -> list[tuple]:
    """The same as badges for the Live header strip: orange when something needs a look."""
    missed, drops = state.get("missed_candles") or 0, state.get("disconnects_today") or 0
    paused = sorted(state.get("spread_paused") or {})
    items = [(f"{missed} missed candle(s)", "orange" if missed else "gray", ":material/schedule:"),
             (f"{drops} MT5 disconnect(s) today", "orange" if drops else "gray", ":material/lan:")]
    items.append((f"paused for spread: {', '.join(paused)}", "orange", ":material/pause_circle:") if paused else
                 ("no pair paused for spread", "gray", ":material/swap_vert:"))
    if state.get("rollover_utc"):
        items.append((f"rollover {state['rollover_utc']} UTC", "gray", ":material/event_repeat:"))
    return items


def _flat(d: dict, prefix: str = "") -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in (d or {}).items():
        key = f"{prefix}{k}"
        if isinstance(v, dict) and k != "drift_tolerance":
            out.update(_flat(v, key + "."))
        else:
            out[key] = v
    return out


def risk_diff(old: dict, new: dict) -> list[dict]:
    """Field-by-field changes between two risk configs (dotted names, the version left out), for the Risk & limits
    review before a save (FR-51)."""
    a, b = _flat({k: v for k, v in old.items() if k != "version"}), _flat({k: v for k, v in new.items()
                                                                          if k != "version"})
    rows = []
    for key in sorted(set(a) | set(b)):
        if a.get(key) != b.get(key):
            rows.append({"setting": key, "now": "-" if a.get(key) is None else str(a.get(key)),
                         "new": "-" if b.get(key) is None else str(b.get(key))})
    return rows


# --------------------------------------------------------------------------- FR-51: Overview "Needs attention"


def attention_items(accounts: list[dict], users: list[dict], audit: list[dict], now: datetime) -> list[dict]:
    """What the administrator should look at now, most urgent first: {tone, icon, text, page, state}. Accounts
    waiting for activation, active bots offline, Yes/No waiting, pairs paused for spread, missed candles and MT5
    drops today, strategy-pairs a brake switched off in the last 24 h, risk settings missing, invites running out
    within 48 h and logins locked by failed attempts."""
    out: list[dict] = []

    def add(tone: str, icon: str, text: str, page: str, **state) -> None:
        out.append({"tone": tone, "icon": f":material/{icon}:", "text": text, "page": page, "state": state})

    for a in accounts:
        name = f"#{a['id']} {a.get('label') or ''}".strip()
        if a.get("risk_missing"):
            add("red", "warning", f"{name}: risk settings missing ({', '.join(a['risk_missing'][:3])}), so Approve "
                f"and Auto stay off", "risk_limits")
        if (a.get("status") == "active" or a.get("id") == 1) and not a.get("online"):
            add("red", "smart_toy", f"{name}: bot offline", "live", account=None if a["id"] == 1 else a["id"])
        why = a.get("off_reason") or {}
        if (a.get("mode") == "off" and a.get("online") and why.get("forced") and why.get("source") != "boot"):
            # it switched itself off (a limit, a fault) and is still Off: a restart is not this, nor a person's Stop
            add("red", "power_settings_new", f"{name}: fell back to Off {fmt.short(why.get('at'))}: "
                f"{str(why.get('reason') or 'no reason recorded')[:160]}", "live",
                account=None if a["id"] == 1 else a["id"])
        if a.get("status") == "pending":
            add("orange", "hourglass_top", f"{name}: waiting for activation", "accounts", manage=a["id"])
        if a.get("pending_approvals"):
            add("orange", "pending_actions", f"{name}: {a['pending_approvals']} waiting for Yes/No", "live",
                account=None if a["id"] == 1 else a["id"])
        if a.get("spread_paused"):
            add("orange", "pause_circle", f"{name}: paused for a wide spread on {', '.join(a['spread_paused'])}",
                "live", account=None if a["id"] == 1 else a["id"])
        if a.get("missed_candles") or a.get("disconnects_today"):
            add("gray", "schedule", f"{name}: {a.get('missed_candles') or 0} missed candle(s), "
                f"{a.get('disconnects_today') or 0} MT5 disconnect(s) today", "live",
                account=None if a["id"] == 1 else a["id"])
    day_ago = now - timedelta(days=1)
    for r in audit:
        if str(r.get("action", "")).startswith("strategy_paused") and (fmt.parse(r.get("time")) or now) >= day_ago:
            d = r.get("details") or {}
            add("orange", "front_hand", f"{strategy_label(d.get('strategy'))} {d.get('symbol', '')} switched off by "
                f"a brake: {d.get('reason', '')}", "strategies")
    soon = now + timedelta(hours=48)
    for u in users:
        exp = fmt.parse(u.get("invite_expires_at"))
        if u.get("invite_pending") and exp is not None and exp <= soon:
            add("gray", "link", f"{u['email']}: invite link runs out {fmt.local(exp, False)[:16]}", "users",
                user=u["id"])
        if u.get("locked"):
            add("orange", "lock", f"{u['email']}: login locked after failed attempts", "users", user=u["id"])
    rank = {"red": 0, "orange": 1, "gray": 2}
    return sorted(out, key=lambda i: rank.get(i["tone"], 3))


# --------------------------------------------------------------------------- FR-56: why the bot is Off


def off_reason_lines(state: dict, now: datetime) -> tuple[str, list[str]]:
    """(tone, lines) for the Live page's banner while the bot is Off, from its published `off_reason`: since
    when, the reason, and who or what switched it; after a restart also what was in force before it; and what the
    bot still does while Off. The same facts and words as Telegram's /status (bot.telegram_text.off_reason_lines),
    in the dashboard's local time. ("gray", []) when there is nothing to say."""
    why = state.get("off_reason")
    if state.get("mode") != "off" or not why:
        return "gray", []
    at = fmt.parse(why.get("at"))
    since = f"Off since {fmt.short(at)}" + (f" ({fmt.age((now - at).total_seconds())} ago)" if at else "")
    reason = str(why.get("reason") or "").strip()
    if why.get("source") == "boot":
        tone, line = "blue", f"{since}: the bot restarted (it always starts in Off)."
        before = why.get("before_restart")
        if before:
            line += (f" Before that: {str(before.get('to', '?')).upper()}"
                     + (f", {before['reason']}" if before.get("reason") else "") + ".")
    elif why.get("forced"):
        tone, line = "red", f"{since}: the bot switched itself off: {reason or 'no reason recorded'}."
    else:
        tone = "gray"
        line = (f"{since}: switched off by {why.get('by') or '?'} via {why.get('source', '?')}"
                + (f" ({reason})" if reason else "") + ".")
    lines = [line]
    managing = state.get("managing_in_off")
    if managing:
        nxt = fmt.parse(managing.get("next_time_exit"))
        lines.append(f"Still managing {managing.get('positions', 0)} open bot trade(s): time exits and stop moves"
                     + (f"; next time exit {fmt.short(nxt)}" if nxt else "") + ". Nothing new is opened.")
    return tone, lines


def retry_lines(state: dict) -> list[str]:
    """One line per close, partial close or stop move the bot keeps trying (its `close_retrying`, FR-54)."""
    return [f"Still trying: {r.get('what')} ({r.get('attempts', 0)} failed attempt(s): {r.get('last_error')}); "
            f"next try in {fmt.age(r.get('next_try_in_s'))}. The position keeps its SL/TP at the broker."
            for r in state.get("close_retrying") or []]


def drift_switch_offs(rows: list[dict], switches: dict[str, bool]) -> list[tuple[str, str]]:
    """The (strategy, symbol) pairs of the drift table that may be switched off from it (FR-23, FR-56): live
    results significantly below the backtest, and still switched on (the strategy and the pair)."""
    out = []
    for r in rows:
        strat, sym = str(r.get("strategy")), str(r.get("symbol"))
        on = switches.get(strat, True) and switches.get(f"{strat}:{sym}", True)
        if r.get("kind") == "live" and r.get("significant") and on and (strat, sym) not in out:
            out.append((strat, sym))
    return out


def brake_pauses(audit: list[dict], now: datetime, hours: int = 24) -> dict[tuple[str, str], str]:
    """(strategy, symbol) -> why a brake switched it off in the last `hours` (FR-49), for the switches."""
    since = now - timedelta(hours=hours)
    out: dict[tuple[str, str], str] = {}
    for r in audit:
        if str(r.get("action", "")).startswith("strategy_paused") and (fmt.parse(r.get("time")) or now) >= since:
            d = r.get("details") or {}
            out.setdefault((str(d.get("strategy")), str(d.get("symbol"))), str(d.get("reason") or "a brake"))
    return out


# --------------------------------------------------------------------------- FR-51: Lab & drift


LAB_COLUMNS = ["strategy", "pair", "verdict", "OOS trades", "OOS sum R", "t", "avg R 5-95%", "p best-of-N",
               "spread x1.5", "with news", "folds +", "plateau", "holdout trades", "holdout sum R"]


def _r(v, digits: int = 2) -> str:
    return "-" if v is None or v != v else f"{float(v):+.{digits}f}"


def lab_evidence_frame(results: list[dict]) -> pd.DataFrame:
    """Every lab result with the evidence behind its verdict (FR-47): one row per strategy and pair."""
    rows = []
    for r in results:
        st = r.get("stability") or {}
        news = r.get("oos_news") or {}
        lo, hi = r.get("oos_avg_r_p05"), r.get("oos_avg_r_p95")
        rows.append({"strategy": strategy_label(r.get("strategy")), "pair": r.get("symbol"),
                     "verdict": r.get("verdict") or "?", "OOS trades": r.get("oos_trades") or 0,
                     "OOS sum R": _r(r.get("oos_sum_r")), "t": _r(r.get("oos_t_stat")),
                     "avg R 5-95%": f"{_r(lo, 3)} .. {_r(hi, 3)}" if lo is not None else "-",
                     "p best-of-N": "-" if r.get("pick_p_best_of_n") is None else f"{r['pick_p_best_of_n']:.2f}",
                     "spread x1.5": _r(r.get("oos_stressed_sum_r")),
                     "with news": _r(news.get("sum_r")) if news else "-",
                     "folds +": "-" if st.get("folds_positive") is None else f"{st['folds_positive']:.0%}",
                     "plateau": "-" if st.get("plateau_share") is None else f"{st['plateau_share']:.0%}",
                     "holdout trades": r.get("holdout_trades") or 0, "holdout sum R": _r(r.get("holdout_sum_r"))})
    return pd.DataFrame(rows, columns=LAB_COLUMNS)


def regime_frame(table: dict | None) -> pd.DataFrame:
    """A lab result's walk-forward trades by market regime at entry (FR-47 oos_by_regime)."""
    rows = [{"regime": f"{kind} · {name}", "trades": v.get("trades", 0), "avg R": _r(v.get("avg_r"), 3),
             "sum R": _r(v.get("sum_r")), "win rate": "-" if v.get("win_rate") is None else f"{v['win_rate']:.0%}"}
            for kind, by in (table or {}).items() for name, v in by.items()]
    return pd.DataFrame(rows, columns=["regime", "trades", "avg R", "sum R", "win rate"])


def drift_frame(rows: list[dict]) -> pd.DataFrame:
    """GET /scorecards/drift: live (and paper) results against the backtest per strategy and pair, with the FR-49
    significance (z = standard errors below the backtest's average R)."""
    out = [{"kind": r.get("kind"), "strategy": strategy_label(r.get("strategy")), "pair": r.get("symbol"),
            "trades": r.get("trades") or 0, "avg R": _r(r.get("avg_r")), "backtest avg R": _r(r.get("bt_avg_r")),
            "z": "-" if r.get("z") is None else f"{r['z']:.1f}",
            "status": ("significantly below" if r.get("significant") else
                       "outside tolerance" if r.get("drift") else
                       "too few trades" if not r.get("enough") else
                       "no backtest" if r.get("run_id") is None else "within tolerance")} for r in rows]
    return pd.DataFrame(out, columns=["kind", "strategy", "pair", "trades", "avg R", "backtest avg R", "z", "status"])


DRIFT_TONE = {"significantly below": "red", "outside tolerance": "orange", "too few trades": "gray",
              "no backtest": "gray", "within tolerance": "green"}


# --------------------------------------------------------------------------- FR-51: strategies' exits, read-only


TP_TEXT = {"rr": "{rr:g}R target", "structure": "next opposing level (else {rr:g}R)", "mid": "middle band",
           "prev_day": "previous day's extreme (else {rr:g}R)", "opposite": "opposite range edge"}


def exits_summary(params: dict) -> list[str]:
    """A strategy's exits and trade management in plain words, from its merged parameters (FR-48)."""
    ex = params.get("exit") or {}
    rr = ex.get("rr", params.get("rr", 1))
    tp = ex.get("tp") if isinstance(ex.get("tp"), str) else params.get("tp", "rr")
    parts = [TP_TEXT.get(tp or "rr", "{rr:g}R target").format(rr=rr or 1)]
    if ex.get("max_hold_minutes"):
        parts.append(f"time exit after {ex['max_hold_minutes'] / 60:g} h")
    elif params.get("exit_utc"):
        parts.append(f"time exit {params['exit_utc']}")
    m = params.get("management") or {}
    if m.get("breakeven_at_r"):
        parts.append(f"break-even at {m['breakeven_at_r']:g}R")
    if m.get("trail_atr_mult"):
        parts.append(f"trail {m['trail_atr_mult']:g} ATR" + (f" after {m['trail_after_r']:g}R"
                                                            if m.get("trail_after_r") else ""))
    if m.get("partial_tp_r"):
        parts.append(f"take {m.get('partial_fraction', 0.5):.0%} at {m['partial_tp_r']:g}R")
    if m.get("stale_after_bars"):
        parts.append(f"close if under {m.get('stale_min_r', 0.3):g}R after {m['stale_after_bars']} bars")
    if band := params.get("vol_band"):
        parts.append(f"volatility band p{band.get('min_percentile', 0):g}-p{band.get('max_percentile', 100):g}")
    return parts


# --------------------------------------------------------------------------- FR-51: users and the audit log


def users_frame(rows: list[dict]) -> pd.DataFrame:
    cols = ["email", "name", "role", "status", "2FA", "Telegram", "accounts", "access until", "last login", "invite",
            "login"]
    return pd.DataFrame([{
        "email": u["email"], "name": u.get("name") or "", "role": u["role"], "status": u["status"],
        "2FA": "on" if u.get("mfa") else "-", "Telegram": "linked" if u.get("telegram_linked") else "-",
        "accounts": u.get("accounts", 0),
        "access until": fmt.local(u["access_until"], False)[:10] if u.get("access_until") else "no end",
        "last login": fmt.short(u.get("last_login_at")) if u.get("last_login_at") else "-",
        "invite": f"pending until {fmt.local(u['invite_expires_at'], False)[:10]}" if u.get("invite_pending") else "",
        "login": "locked" if u.get("locked") else "",
    } for u in rows], columns=cols)


AUDIT_GROUPS: dict[str, tuple[str, ...]] = {
    "Logins & security": ("login", "login_failed", "login_recovery_code", "mfa_failed", "mfa_enrolled",
                          "mfa_enroll_failed", "mfa_reset", "user_unlocked", "access_ended"),
    "Users": ("user_invited", "user_reinvited", "invite_accepted", "user_activated", "user_suspended", "user_updated",
              "user_role_changed", "user_invite_withdrawn", "telegram_code", "telegram_linked", "telegram_unlinked"),
    "Accounts": ("account_connected", "account_activated", "account_suspended", "account_updated",
                 "account_password_replaced", "live_withdrawn"),
    "Config": ("config_saved", "config_profile", "config_symbols", "config_max_spread", "instruments_saved",
               "scalping", "config_reloaded"),
    "Mode": ("mode_change", "mode_change_refused"),
    "Brakes & pauses": ("strategy_paused_losses", "strategy_paused_daily_r", "strategy_paused_drift",
                        "strategy_switched_off", "spread_pause", "spread_resume", "partial_close", "drift_check",
                        "retry_resolved"),
}


def audit_group(action: str) -> str:
    for group, actions in AUDIT_GROUPS.items():
        if action in actions:
            return group
    # cmd: what a bot received; api: and tg: what the API or Telegram sent (tg: only when it was not answered)
    return "Commands" if action.startswith(("api:", "cmd:", "tg:")) else "Other"


def _details_text(d) -> str:
    if not d:
        return ""
    if not isinstance(d, dict):
        return str(d)
    return ", ".join(f"{k}: {v}" for k, v in d.items() if v not in (None, "", [], {}))[:300]


def audit_frame(rows: list[dict]) -> pd.DataFrame:
    cols = ["time", "account", "actor", "group", "action", "details"]
    out = [{"time": fmt.local(r.get("time")), "account": _account(r.get("account_id")), "actor": r.get("actor") or "",
            "group": audit_group(str(r.get("action") or "")), "action": r.get("action") or "",
            "details": _details_text(r.get("details"))} for r in rows]
    return pd.DataFrame(out, columns=cols)
