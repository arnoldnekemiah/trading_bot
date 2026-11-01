"""AI replay (FR-38): how good are the AI scanner's ideas? The same model, prompt, chart and checks as the live
scanner (bot/ai_scanner.decide), on past moments of the lab data; each idea is then traded on the M1 bars with the
live rules (SL/TP, 8 h / rollover time exit, slippage). Uses the owner's OpenRouter credits, capped by --max-usd.

    .venv/bin/python -u -m research.ai_replay --n 400 --max-usd 10

- Moments: --n moments, the same number per instrument, drawn (fixed seed) from the lab's holdout year at 2
  minutes past the hour inside the scanner's hours (London / New York for forex and gold, 07-21 UTC for BTC).
  There is no historical economic calendar, so news is not filtered (as in the lab), except NFP Fridays
  11:00-15:00 UTC.
- What the model sees is the live scanner's view (market_view + the M15 chart) with every date moved 5 x 364 days
  ahead (same weekday and hour), so it cannot recall the real price path.
- Baseline: each idea's mirror (the other side, the same stop and target distances) is traded too: an idea only
  shows skill if it beats its mirror.
- Results go to research/reports/ai_replay.csv as they come (a rerun continues where it stopped) and to
  docs/ai-replay-report.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from bot.ai_scanner import decide, entry_hours, entry_kind
from bot.analysis import AI_MAX_HOLD_MINUTES, ANALYSIS_TIMEFRAMES, forex_open, market_view, open_sessions
from bot.config import PROJECT_ROOT, AiLimits, load_risk_config
from bot.domain import Side
from bot.fills import r_multiple, resolve_bar_exit
from bot.strategies.structure import exit_time
from bot.synthetic import resample
from research.data_io import load_bars, load_spec

REPORTS = PROJECT_ROOT / "research" / "reports"
OUT_CSV = REPORTS / "ai_replay.csv"
DOCS_MD = PROJECT_ROOT / "docs" / "ai-replay-report.md"
SYMBOLS = ["XAUUSD", "BTCUSD", "EURUSD", "GBPUSD", "USDJPY"]
SHIFT = timedelta(days=5 * 364)  # what the model sees: same weekday and hour, years ahead
# about 0.15 x the median M1 spread of the 2023-2026 export, as for BTCUSD (300 / 2040) and XAUUSD (30 / 200)
SLIPPAGE_POINTS = {"XAUUSD": 30, "GBPUSD": 3, "EURUSD": 2, "USDJPY": 3, "BTCUSD": 300, "ETHUSD": 27,
                   "LTCUSD": 15, "XRPUSD": 40}
TF_SECONDS = {"M15": 900, "H1": 3600, "H4": 14400}


# --------------------------------------------------------------------------- moments and views (pure)


def eligible(now: datetime, is_crypto: bool, lim: AiLimits | None = None) -> bool:
    """Inside the live scanner's hours (its default AI limits); NFP Fridays 11:00-15:00 UTC are left out (no
    historical calendar)."""
    lim = lim or AiLimits()
    if is_crypto:
        return lim.crypto_start_utc <= now.hour < lim.crypto_end_utc
    if not forex_open(now) or not any(s in lim.sessions for s in open_sessions(now)):
        return False
    return not (now.weekday() == 4 and now.day <= 7 and 11 <= now.hour < 15)


def moments(start: datetime, end: datetime, symbols: list[str], n: int, crypto: set[str], seed: int = 7) -> list:
    """(symbol, time) pairs: n spread evenly over the symbols, drawn from the eligible hours."""
    rng = random.Random(seed)
    hours = pd.date_range(start.replace(minute=0, second=0, microsecond=0), end, freq="1h", tz=UTC)
    out = []
    per = max(1, n // len(symbols))
    for sym in symbols:
        pool = [h.to_pydatetime() + timedelta(minutes=2) for h in hours
                if eligible(h.to_pydatetime() + timedelta(minutes=2), sym in crypto)]
        out += [(sym, t) for t in sorted(rng.sample(pool, min(per, len(pool))))]
    return out


def closed(bars: pd.DataFrame, seconds: int, now: datetime, count: int) -> pd.DataFrame:
    tf = pd.Timedelta(seconds=seconds)
    i = bars.index.searchsorted(pd.Timestamp(now) - tf, side="right")
    return bars.iloc[max(0, i - count):i]


def view(symbol: str, frames_all: dict[str, pd.DataFrame], m1: pd.DataFrame, spec, now: datetime,
         max_spread: float | None, is_crypto: bool) -> dict | None:
    """The scanner's analysis at `now`, every timestamp moved by SHIFT (what the model is shown)."""
    j = m1.index.searchsorted(pd.Timestamp(now), side="right") - 1
    if j < 0:
        return None
    bar = m1.iloc[j]
    bid = float(bar["close"])
    ask = spec.round_price(bid + float(bar["spread"]) * spec.point)
    frames = {}
    for tf, n in ANALYSIS_TIMEFRAMES:
        f = closed(frames_all[tf], TF_SECONDS[tf], now, n).copy()
        f.index = f.index + SHIFT
        frames[tf] = f
    if len(frames["M15"]) < 100:
        return None
    from bot.reporting.charts import chart_from_bars

    a = market_view(symbol, frames, bid, ask, spec.point, spec.digits, now + SHIFT, max_spread, is_crypto)
    a.update({"events": [], "strategies": [], "mode": "auto", "chart": chart_from_bars(frames["M15"], "M15", 120)})
    return a


def simulate(m1: pd.DataFrame, spec, side: str, entry: float, sl: float, tp: float, now: datetime,
             rollover_utc: str, slip_pts: float) -> tuple[float, str]:
    """(R, exit reason) of one market trade from `now`, with the live exit rules on M1 bars."""
    s = Side(side)
    until = exit_time(now, AI_MAX_HOLD_MINUTES, True, rollover_utc)
    i0 = m1.index.searchsorted(pd.Timestamp(now))
    i1 = m1.index.searchsorted(pd.Timestamp(until))
    seg = m1.iloc[i0:i1]
    slip = slip_pts * spec.point
    for _, b in seg.iterrows():
        spr = float(b["spread"]) * spec.point
        hit = resolve_bar_exit(s, sl, tp, float(b["high"]), float(b["low"]), spr, open_bid=float(b["open"]))
        if hit:
            price = hit.price - s.sign * slip * (hit.reason == "sl")
            return round(r_multiple(s, entry, price, sl), 3), hit.reason
    if len(seg) == 0:
        return 0.0, "no data"
    last = seg.iloc[-1]
    close = float(last["close"]) + (float(last["spread"]) * spec.point if s is Side.SELL else 0.0)
    return round(r_multiple(s, entry, close - s.sign * slip, sl), 3), "time"


def touch(m1: pd.DataFrame, spec, side: str, kind: str, price: float, start: datetime,
          until: datetime) -> datetime | None:
    """When an entry plan's price is first reached on M1 bars (bid bars; a buy fills at the ask), else None. A buy
    limit needs the ask down to the price, a buy stop the ask up to it; a sell limit the bid up, a sell stop down."""
    seg = m1.iloc[m1.index.searchsorted(pd.Timestamp(start)):m1.index.searchsorted(pd.Timestamp(until))]
    if seg.empty:
        return None
    spr = seg["spread"].astype(float) * spec.point if side == "buy" else 0.0
    low, high = seg["low"].astype(float) + spr, seg["high"].astype(float) + spr
    hit = (low <= price) if (side == "buy") == (kind == "limit") else (high >= price)
    first = hit.to_numpy().nonzero()[0]
    return seg.index[first[0]].to_pydatetime() + timedelta(minutes=1) if len(first) else None


def mirror(side: str, bid: float, ask: float, entry: float, sl: float, tp: float) -> tuple[str, float, float, float]:
    """The opposite trade with the same stop and target distances from its own entry."""
    stop, target = abs(entry - sl), abs(tp - entry)
    if side == "buy":
        e = bid
        return "sell", e, e + stop, e - target
    e = ask
    return "buy", e, e - stop, e + target


def summary(df: pd.DataFrame) -> dict:
    t = df[df["traded"]]
    if t.empty:
        return {"moments": len(df), "ideas": 0}
    r, m = t["r"].astype(float), t["mirror_r"].astype(float)
    loss = -r[r < 0].sum()
    return {"moments": len(df), "ideas": len(t), "no_trade": len(df) - len(t),
            "win_rate": round(float((r > 0).mean()), 3), "avg_r": round(float(r.mean()), 3),
            "sum_r": round(float(r.sum()), 2), "pf_r": round(float(r[r > 0].sum() / loss), 2) if loss else None,
            "mirror_avg_r": round(float(m.mean()), 3), "edge_vs_mirror_r": round(float((r - m).mean()), 3)}


# --------------------------------------------------------------------------- run


def spent_usd(llm, usd_in: float, usd_out: float) -> float:
    total = 0.0
    for u in llm.usage:
        if u.get("cost") is not None:
            total += float(u["cost"])
        else:
            total += (u.get("prompt_tokens") or 0) / 1e6 * usd_in + (u.get("completion_tokens") or 0) / 1e6 * usd_out
    return total


async def replay(llm, todo: list, data: dict, specs: dict, caps: dict, rollover: str, max_usd: float,
                 usd_in: float, usd_out: float, out_csv: Path, concurrency: int = 4) -> int:
    from bot.ai_scanner import analysis_skip
    from bot.analysis import chart_lines
    from bot.reporting.charts import setup_png

    sem = asyncio.Semaphore(concurrency)
    done, stop = 0, False

    async def one(sym: str, now: datetime) -> None:
        nonlocal done, stop
        async with sem:
            if stop:
                return
            if spent_usd(llm, usd_in, usd_out) >= max_usd:
                stop = True
                return
            m1, frames, spec = data[sym]["m1"], data[sym], specs[sym]
            crypto = sym == "BTCUSD"
            a = view(sym, frames, m1, spec, now, caps.get(sym), crypto)
            row = {"symbol": sym, "time": now.isoformat(), "traded": False}
            if a is None:
                row["note"] = "not enough data"
            elif analysis_skip(a, now + SHIFT):
                row["note"] = f"skipped: {analysis_skip(a, now + SHIFT)}"
            else:
                png = setup_png(a["chart"], f"{sym} M15: bias {a['bias']}", lines=chart_lines(a))  # not threaded
                idea, note = await decide(llm, a, png)
                row["note"] = note
                if idea is not None:
                    side, sl, tp = idea["side"], float(idea["stop_loss"]), float(idea["take_profit"])
                    kind, at, bid, ask = entry_kind(idea), now, a["bid"], a["ask"]
                    entry = ask if side == "buy" else bid
                    row["entry_kind"] = kind
                    if kind != "market":  # an entry plan (FR-41): traded at its price, if it comes in time
                        entry = float(idea["entry_price"])
                        at = touch(m1, spec, side, kind, entry, now, now + timedelta(hours=entry_hours(idea)))
                        spr = float(a.get("spread_points") or 0) * spec.point
                        bid, ask = (entry - spr, entry) if side == "buy" else (entry, entry + spr)
                    if at is None:
                        row["note"] = f"entry plan ({kind} at {entry:g}) not reached"
                    else:
                        slip = SLIPPAGE_POINTS.get(sym, 2)
                        r, why = simulate(m1, spec, side, entry, sl, tp, at, rollover, slip)
                        ms, me, msl, mtp = mirror(side, bid, ask, entry, sl, tp)
                        mr, _ = simulate(m1, spec, ms, me, msl, mtp, at, rollover, slip)
                        row.update({"traded": True, "side": side, "grade": str(idea.get("grade", "?")).lower(),
                                    "entry": entry, "sl": sl, "tp": tp,
                                    "rr": round(abs(tp - entry) / abs(entry - sl), 2), "r": r, "exit": why,
                                    "mirror_r": mr, "h1": a["trend"].get("H1", {}).get("bias"),
                                    "h4": a["trend"].get("H4", {}).get("bias"), "reasoning": idea.get("reasoning", "")})
            pd.DataFrame([row]).to_csv(out_csv, mode="a", header=not out_csv.exists(), index=False)
            done += 1
            if done % 10 == 0:
                print(f"  {done}/{len(todo)} moments, ${spent_usd(llm, usd_in, usd_out):.2f} spent", flush=True)

    await asyncio.gather(*(one(s, t) for s, t in todo))
    return done


def write_report(df: pd.DataFrame, spent: float, meta: dict, note: str = "") -> str:
    df = df.copy()
    df["traded"] = df["traded"].astype(str).str.lower() == "true"
    t = df[df["traded"]].copy()
    rows = [{"group": "all", **summary(df)}]
    rows += [{"group": f"grade {g}", **summary(df[df.get("grade") == g])} for g in ("strong", "moderate", "weak")
             if "grade" in df]
    rows += [{"group": s, **summary(df[df["symbol"] == s])} for s in SYMBOLS]
    if "entry_kind" in df:  # entry plans (FR-41) apart from market entries; a plan not reached is not traded
        rows += [{"group": f"{k} entries", **summary(df[df["entry_kind"] == k])} for k in ("market", "limit", "stop")
                 if (df["entry_kind"] == k).any()]
    if len(t):
        aligned = (((t["side"] == "buy") & (t["h1"] == "up")) | ((t["side"] == "sell") & (t["h1"] == "down")))
        h4_ok = ~(((t["side"] == "buy") & (t["h4"] == "down")) | ((t["side"] == "sell") & (t["h4"] == "up")))
        rule = aligned & h4_ok & t["grade"].isin(["strong", "moderate"])
        rows += [{"group": "with the H1 trend", **summary(df[df.index.isin(t[aligned].index)])},
                 {"group": "not with the H1 trend", **summary(df[df.index.isin(t[~aligned].index)])},
                 {"group": "passes the scanner's rules", **summary(df[df.index.isin(t[rule].index)])},
                 {"group": "fails the scanner's rules", **summary(df[df.index.isin(t[~rule].index)])}]
        rows += [{"group": f"passes the rules: {s}", **summary(df[df.index.isin(t[rule & (t["symbol"] == s)].index)])}
                 for s in SYMBOLS]
    cols = list(rows[0])
    for r in rows:
        cols += [c for c in r if c not in cols]
    md = ["# AI replay: the scanner's ideas on past charts", "",
          f"Data {meta.get('holdout_start', '')[:10]} -> {meta.get('data_end', '')[:10]} (the lab's holdout year), "
          f"{len(df)} moments, OpenRouter spend about ${spent:.2f}. Same model, prompt, chart and checks as the live "
          "scanner; dates shown to the model moved 5 x 364 days ahead; each idea traded on M1 bars with the live "
          "exits. edge_vs_mirror_r: average R minus the R of the opposite trade with the same distances (above 0 = "
          "the side choice adds something). No historical news filter except NFP. The scanner's rules: with the H1 "
          "trend, not against the H4 trend, grade strong or moderate. Not financial advice." + (f" {note}" if note
                                                                                            else ""), "",
          "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    md += ["| " + " | ".join(str(r.get(c, "")) for c in cols) + " |" for r in rows]
    text = "\n".join(md) + "\n"
    DOCS_MD.write_text(text)
    return text


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=400)
    ap.add_argument("--max-usd", type=float, default=10.0)
    ap.add_argument("--usd-in-per-m", type=float, default=3.0, help="estimate when OpenRouter gives no cost")
    ap.add_argument("--usd-out-per-m", type=float, default=15.0)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--report-only", action="store_true")
    args = ap.parse_args()
    meta = json.loads((REPORTS / "lab_results.meta.json").read_text())
    if args.report_only:
        print(write_report(pd.read_csv(OUT_CSV), float("nan"), meta))
        return
    from bot.assistant import OpenRouterChat
    from bot.config import get_settings

    s = get_settings()
    if not s.openrouter_api_key:
        raise SystemExit("OPENROUTER_API_KEY is not set in .env")
    models = [s.openrouter_model, *[m.strip() for m in s.openrouter_fallback_models.split(",") if m.strip()]]
    llm = OpenRouterChat(s.openrouter_api_key.get_secret_value(), models, s.openrouter_app_url, timeout_s=90,
                         max_tokens=600)
    start, end = pd.Timestamp(meta["holdout_start"]).to_pydatetime(), pd.Timestamp(meta["data_end"]).to_pydatetime()
    todo = moments(start, end - timedelta(hours=9), SYMBOLS, args.n, {"BTCUSD"})
    if OUT_CSV.exists():  # continue an interrupted run
        seen = set(zip(*[pd.read_csv(OUT_CSV)[c] for c in ("symbol", "time")], strict=True))
        todo = [(sym, t) for sym, t in todo if (sym, t.isoformat()) not in seen]
    data, specs = {}, {}
    risk = load_risk_config()
    caps = {sym: risk.symbol(sym).max_spread_points for sym in SYMBOLS}
    for sym in SYMBOLS:
        m1 = load_bars(sym, "M1")
        m1 = m1[m1.index <= pd.Timestamp(end)]
        data[sym] = {"m1": m1, **{tf: resample(m1, sec) for tf, sec in TF_SECONDS.items()}}
        specs[sym] = load_spec(sym)
    print(f"replaying {len(todo)} moments (max ${args.max_usd:.2f})...", flush=True)
    asyncio.run(replay(llm, todo, data, specs, caps, risk.rollover_utc, args.max_usd, args.usd_in_per_m,
                       args.usd_out_per_m, OUT_CSV, args.concurrency))
    spent = spent_usd(llm, args.usd_in_per_m, args.usd_out_per_m)
    print(write_report(pd.read_csv(OUT_CSV), spent, meta))
    print(f"spent about ${spent:.2f} of OpenRouter credits this run")


if __name__ == "__main__":
    np.seterr(all="ignore")
    main()
