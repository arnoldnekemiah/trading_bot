"""Market analysis on demand (FR-32): what the chart says now, in numbers the owner and the AI can read.

Pure functions over CLOSED bars, used by the bot's ANALYZE command (the bot is the only MT5 user), the Telegram
briefing and the assistant:
- trend per timeframe: close vs EMA, EMA slope, the last confirmed swings (higher highs / lower lows) and a close
  through the last swing (break of structure);
- ATR; key levels: previous day high/low/close, today's range, today's Asian range, the previous day's volume
  profile (POC / value area) - each with its distance from price in ATR;
- forex sessions open now; spread vs the owner's cap.
The engine adds every strategy's verdict on the instrument (bot/engine.py `analyze`).

AI trade ideas (FR-33) are checked here before they can become an order: SL/TP on the correct sides of price, a
stop of 0.5-4 x ATR(H1) and reward:risk >= 1.2. The risk manager still sizes and guards every order.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from bot.indicators import atr
from bot.strategies.structure import ema
from bot.strategies.volume_profile import volume_profile

# (name, clock, local open hour, local close hour): the usual trading-centre hours, on their own clocks (DST-proof)
SESSIONS = (("Sydney", "Australia/Sydney", 7, 16), ("Tokyo", "Asia/Tokyo", 9, 18),
            ("London", "Europe/London", 8, 17), ("New York", "America/New_York", 8, 17))
ANALYSIS_TIMEFRAMES = (("H4", 300), ("H1", 300), ("M15", 400))  # timeframe, closed bars fetched
ASIAN_END_UTC = 7  # the Asian range: 00:00-07:00 UTC (the breakout engine's default range)

AI_STRATEGY = "ai_chart"
AI_MAGIC = 260198
# AI trading is retired (owner decision 2026-11-03, FR-44): no AI idea trades on any account, by itself or after a
# Confirm, and the hourly AI scanner does not run. The bot trades its rule strategies only. The code stays dormant:
# switching it back on is a code change here, never a setting. AI analysis that does not trade (/analyze, the chat
# assistant, the briefing) stays.
AI_TRADING = False
# said to clients too, so it names no "owner" (FR-40, FR-55); the decision is the owner's of 2026-11-03 (FR-44)
AI_RETIRED = "AI trading is retired: the bot trades its rule strategies only"


def ai_trading() -> bool:
    """Whether AI ideas may trade (FR-44: no). Read at call time, so the dormant code's tests can switch it on."""
    return AI_TRADING
AI_MIN_STOP_ATR, AI_MAX_STOP_ATR, AI_MIN_RR = 0.5, 4.0, 1.2
AI_MAX_HOLD_MINUTES = 8 * 60  # AI trades close after 8 h, and before the daily rollover
# AI entry plans (FR-41): an entry at a level (limit: a pull-back to it, stop: a break through it) the bot watches
# for at most this long, no further than this many ATR(H1) from the price when it is made
AI_ENTRY_MAX_HOURS = 4
AI_ENTRY_MAX_ATR = 2.0


def forex_open(now: datetime) -> bool:
    """Spot FX trades from Sunday 17:00 to Friday 17:00 New York time."""
    ny = now.astimezone(ZoneInfo("America/New_York"))
    wd, h = ny.weekday(), ny.hour
    return not ((wd == 4 and h >= 17) or wd == 5 or (wd == 6 and h < 17))


def open_sessions(now: datetime) -> list[str]:
    if not forex_open(now):
        return []
    out = []
    for name, tz, a, b in SESSIONS:
        lt = now.astimezone(ZoneInfo(tz))
        if lt.weekday() < 5 and a <= lt.hour < b:
            out.append(name)
    return out


def session_times(day: datetime) -> list[dict]:
    """Each session's open and close in UTC on the date of `day` (for the briefing)."""
    out = []
    for name, tz, a, b in SESSIONS:
        z = ZoneInfo(tz)
        local_day = day.astimezone(z).date()
        start = datetime(local_day.year, local_day.month, local_day.day, a, tzinfo=z).astimezone(UTC)
        end = datetime(local_day.year, local_day.month, local_day.day, b, tzinfo=z).astimezone(UTC)
        out.append({"name": name, "open_utc": start.isoformat(), "close_utc": end.isoformat()})
    return out


# --------------------------------------------------------------------------- trend


def swing_points(high: np.ndarray, low: np.ndarray, k: int = 3) -> tuple[list[tuple[int, float]],
                                                                          list[tuple[int, float]]]:
    """Confirmed swing highs/lows (index, price): the extreme of 2k+1 bars, so the last k bars cannot hold one."""
    win = 2 * k + 1
    hi_max = pd.Series(high).rolling(win, center=True).max().to_numpy()
    lo_min = pd.Series(low).rolling(win, center=True).min().to_numpy()
    return _distinct(high, np.flatnonzero(high == hi_max), k), _distinct(low, np.flatnonzero(low == lo_min), k)


def _distinct(price: np.ndarray, idx: np.ndarray, k: int) -> list[tuple[int, float]]:
    """One swing per extreme: equal highs/lows within k bars of each other are the same swing (the later one)."""
    out: list[tuple[int, float]] = []
    for j in idx:
        if out and j - out[-1][0] <= k and price[j] == out[-1][1]:
            out[-1] = (int(j), float(price[j]))
        else:
            out.append((int(j), float(price[j])))
    return out


def trend(bars: pd.DataFrame, ema_period: int = 200, k: int = 3) -> dict:
    """Bias of one timeframe: +1/-1 votes from close vs EMA, the EMA slope, the swing structure and a break of the
    last swing; 2 or more votes one way = up/down, else sideways."""
    if len(bars) < 30:
        return {"bias": "unknown", "note": "not enough history"}
    period = ema_period if len(bars) >= ema_period + 10 else 50
    c = bars["close"]
    e = ema(c, period)
    a = float(atr(bars).iloc[-1])
    close, e_now = float(c.iloc[-1]), float(e.iloc[-1])
    slope = (e_now - float(e.iloc[-6])) / a if a > 0 else 0.0
    highs, lows = swing_points(bars["high"].to_numpy(float), bars["low"].to_numpy(float), k)
    structure, votes = "unclear", 0
    if len(highs) >= 2 and len(lows) >= 2:
        hh, hl = highs[-1][1] > highs[-2][1], lows[-1][1] > lows[-2][1]
        if hh and hl:
            structure, votes = "higher highs and higher lows", 1
        elif not hh and not hl:
            structure, votes = "lower highs and lower lows", -1
        else:
            structure = "mixed swings (range)"
    brk = None
    if highs and close > highs[-1][1]:
        brk, votes = f"closed above the last swing high {highs[-1][1]:g}", votes + 1
    elif lows and close < lows[-1][1]:
        brk, votes = f"closed below the last swing low {lows[-1][1]:g}", votes - 1
    votes += (1 if close > e_now else -1) + (1 if slope > 0.05 else -1 if slope < -0.05 else 0)
    bias = "up" if votes >= 2 else "down" if votes <= -2 else "sideways"
    return {"bias": bias, "votes": votes, "close": close, "ema": round(e_now, 6), "ema_period": period,
            "above_ema": close > e_now, "ema_slope_atr": round(slope, 2), "structure": structure,
            "swing_high": highs[-1][1] if highs else None, "swing_low": lows[-1][1] if lows else None,
            "break": brk, "atr": round(a, 6)}


# --------------------------------------------------------------------------- key levels


def key_levels(h1: pd.DataFrame, m15: pd.DataFrame, now: datetime, rows: int = 50,
               va_pct: float = 0.7) -> dict[str, float]:
    """Previous trading day's high/low/close and volume profile, today's range and Asian range (UTC days)."""
    out: dict[str, float] = {}
    today = pd.Timestamp(now.astimezone(UTC).date(), tz=UTC)
    past = h1[h1.index < today]
    if len(past):
        day = past.index[-1].normalize()
        prev = past[past.index >= day]
        out.update({"prev day high": float(prev["high"].max()), "prev day low": float(prev["low"].min()),
                    "prev day close": float(prev["close"].iloc[-1])})
        pm = m15[(m15.index >= day) & (m15.index < today)]
        if len(pm) >= 8:
            vol = pm["tick_volume"].to_numpy(float) if "tick_volume" in pm else np.ones(len(pm))
            prof = volume_profile(pm["high"].to_numpy(float), pm["low"].to_numpy(float), vol, rows, va_pct, 0.7)
            if prof is not None:
                out.update({"prev day POC": prof["poc"], "prev day VAH": prof["vah"], "prev day VAL": prof["val"]})
    cur = m15[m15.index >= today]
    if len(cur):
        out.update({"today high": float(cur["high"].max()), "today low": float(cur["low"].min())})
        asia = cur[cur.index < today + timedelta(hours=ASIAN_END_UTC)]
        if len(asia) >= 4:
            out.update({"Asian high": float(asia["high"].max()), "Asian low": float(asia["low"].min())})
    return out


def levels_around(levels: dict[str, float], price: float, a: float, n: int = 3) -> dict[str, list[dict]]:
    """The `n` nearest levels above and below price, with their distance in ATR."""
    rows = [{"name": k, "price": v, "distance_atr": round(abs(v - price) / a, 2) if a > 0 else None}
            for k, v in levels.items()]
    above = sorted((r for r in rows if r["price"] > price), key=lambda r: r["price"])[:n]
    below = sorted((r for r in rows if r["price"] <= price), key=lambda r: -r["price"])[:n]
    return {"above": above, "below": below}


# --------------------------------------------------------------------------- the whole view


def market_view(symbol: str, frames: dict[str, pd.DataFrame], bid: float, ask: float, point: float, digits: int,
                now: datetime, max_spread_points: float | None = None, is_crypto: bool = False) -> dict:
    """Trend per timeframe, ATR, key levels, sessions and spread for one instrument (no strategy verdicts)."""
    rnd = (lambda v: round(v, digits)) if digits is not None else (lambda v: v)
    mid = (bid + ask) / 2
    trends = {tf: trend(b) for tf, b in frames.items()}
    h1, m15 = frames.get("H1", pd.DataFrame()), frames.get("M15", pd.DataFrame())
    atr_h1 = float(atr(h1).iloc[-1]) if len(h1) > 20 else None
    atr_m15 = float(atr(m15).iloc[-1]) if len(m15) > 20 else None
    lv = {k: rnd(v) for k, v in key_levels(h1, m15, now).items()} if len(h1) and len(m15) else {}
    spread = round((ask - bid) / point, 1)
    biases = [trends[tf]["bias"] for tf in ("H4", "H1", "M15") if tf in trends]
    agree = [b for b in biases if b in ("up", "down")]
    if biases and len(set(agree)) == 1 and len(agree) >= 2:
        overall = agree[0]
    elif len(set(agree)) > 1:
        overall = "conflicting"
    else:
        overall = "sideways"
    market_open = True if is_crypto else forex_open(now)
    return {"symbol": symbol, "time": now.isoformat(), "bid": bid, "ask": ask, "spread_points": spread,
            "max_spread_points": max_spread_points,
            "spread_ok": None if max_spread_points is None else spread <= max_spread_points,
            "market_open": market_open, "is_crypto": is_crypto, "sessions": open_sessions(now), "trend": trends,
            "bias": overall,
            "atr": {"H1": rnd(atr_h1) if atr_h1 else None, "M15": rnd(atr_m15) if atr_m15 else None},
            "levels": lv, "nearby": levels_around(lv, mid, atr_h1 or 0.0)}


def chart_lines(a: dict) -> dict[str, float]:
    """Levels to draw on the analysis chart: the nearest key levels and any setup's entry/SL/TP."""
    near = a.get("nearby") or {}
    out = {r["name"]: r["price"] for r in [*near.get("above", [])[:2], *near.get("below", [])[:2]]}
    for s in a.get("strategies") or []:
        g = s.get("signal")
        if g:
            out.update({f"{s['strategy']} entry": g["entry"], f"{s['strategy']} SL": g["sl"],
                        f"{s['strategy']} TP": g["tp"]})
            break
    return out


def _px(v) -> str:
    return f"{v:.5f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def format_analysis(a: dict) -> str:
    """Telegram text for ANALYZE data: the view, then each strategy's verdict and any setup available now."""
    if a.get("error"):
        return f"Cannot analyse {a.get('symbol', '?')}: {a['error']}"
    lines = [f"🔎 {a['symbol']} analysis ({a['time'][:16].replace('T', ' ')} UTC)",
             f"Price {_px(a['bid'])} / {_px(a['ask'])} | spread {a['spread_points']:g} pts"
             + (f" (cap {a['max_spread_points']:g})" if a.get("max_spread_points") is not None else ""),
             "Sessions open: " + (", ".join(a["sessions"]) if a.get("sessions") else
                                  "none" + ("" if a.get("market_open") else " (market closed)"))]
    for tf, t in a["trend"].items():
        if t.get("bias") == "unknown":
            lines.append(f"{tf}: not enough history")
            continue
        lines.append(f"{tf}: {t['bias'].upper()} - {'above' if t['above_ema'] else 'below'} EMA{t['ema_period']} "
                     f"(slope {t['ema_slope_atr']:+.2f} ATR), {t['structure']}" + (f", {t['break']}" if t["break"]
                                                                                    else ""))
    lines.append(f"Overall bias: {a['bias'].upper()} | ATR H1 {_px(a['atr']['H1'])}, M15 {_px(a['atr']['M15'])}")
    near = a.get("nearby") or {}
    if near.get("above") or near.get("below"):
        lines.append("Levels above: " + ("; ".join(f"{r['name']} {_px(r['price'])} ({r['distance_atr']:g} ATR)"
                                                    for r in near.get("above", [])) or "none"))
        lines.append("Levels below: " + ("; ".join(f"{r['name']} {_px(r['price'])} ({r['distance_atr']:g} ATR)"
                                                    for r in near.get("below", [])) or "none"))
    events = a.get("events") or []
    if events:
        lines.append("News ahead: " + "; ".join(f"{e['time'][11:16]} UTC {e['currency']} {e['title']} ({e['impact']})"
                                                for e in events[:4]))
    setups = a.get("strategies") or []
    if setups:
        lines.append("\nStrategies:")
    for s in setups:
        tag = "enabled" if s["enabled"] else f"not enabled on {a['symbol']}"
        if s.get("signal"):
            g = s["signal"]
            lines.append(f"✅ {s['strategy']} ({tag}): {g['side'].upper()} @ {_px(g['entry'])} SL {_px(g['sl'])} "
                         f"TP {_px(g['tp'])} ({g['rr']:g}R) - {g['reason']}")
        else:
            lines.append(f"• {s['strategy']} ({tag}): {s['decision']}")
        for ln in (s.get("plan") or [])[:3]:
            lines.append(f"   {ln}")
    if not any(s.get("signal") for s in setups) and setups:
        lines.append("No rule-based setup right now.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- AI trade ideas (FR-33)


def check_ai_trade(side: str, entry: float, sl: float, tp: float, atr_h1: float | None) -> str | None:
    """Why an AI idea cannot be traded, else None. `entry` is the current price it would fill at."""
    if side not in ("buy", "sell"):
        return "side must be buy or sell"
    if not (sl and tp and entry):
        return "the idea needs a stop loss and a take profit"
    sign = 1 if side == "buy" else -1
    if (entry - sl) * sign <= 0:
        return f"the stop {sl:g} is on the wrong side of the price {entry:g} for a {side}"
    if (tp - entry) * sign <= 0:
        return f"the target {tp:g} is on the wrong side of the price {entry:g} for a {side}"
    if not atr_h1:
        return "no H1 ATR to judge the stop"
    stop = abs(entry - sl)
    if not AI_MIN_STOP_ATR <= stop / atr_h1 <= AI_MAX_STOP_ATR:
        return (f"the stop is {stop / atr_h1:.2f} x ATR(H1); it must be between {AI_MIN_STOP_ATR:g} and "
                f"{AI_MAX_STOP_ATR:g} (ATR {atr_h1:g})")
    rr = abs(tp - entry) / stop
    if rr < AI_MIN_RR:
        return f"reward:risk is {rr:.2f}; at least {AI_MIN_RR:g} is required"
    return None


def check_ai_entry(side: str, kind: str, price: float, current: float, sl: float, tp: float,
                   atr_h1: float | None) -> str | None:
    """Why an AI entry plan cannot be watched, else None: a limit is a pull-back (a buy below the price, a sell
    above it), a stop a break (a buy above, a sell below), at most AI_ENTRY_MAX_ATR x ATR(H1) from the current price
    `current`, and the trade at `price` passes check_ai_trade."""
    if kind not in ("limit", "stop"):
        return f"the entry must be market, limit or stop, not {kind!r}"
    if side not in ("buy", "sell"):
        return "side must be buy or sell"
    if not (price and current):
        return "the entry plan needs a price"
    if not atr_h1:
        return "no H1 ATR to judge the entry"
    ahead = (price - current) * (1 if side == "buy" else -1)  # > 0: above the price for a buy, below for a sell
    if kind == "limit" and ahead >= 0:
        return f"a {side} limit must be {'below' if side == 'buy' else 'above'} the price {current:g}, not {price:g}"
    if kind == "stop" and ahead <= 0:
        return f"a {side} stop must be {'above' if side == 'buy' else 'below'} the price {current:g}, not {price:g}"
    away = abs(price - current) / atr_h1
    if away > AI_ENTRY_MAX_ATR:
        return f"the entry is {away:.2f} x ATR(H1) from the price; at most {AI_ENTRY_MAX_ATR:g}"
    return check_ai_trade(side, price, sl, tp, atr_h1)
