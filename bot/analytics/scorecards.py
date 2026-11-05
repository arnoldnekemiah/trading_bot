"""Is each strategy working? (FR-23, FR-36)

- drift: every strategy/pair's closed live and paper trades against the newest single-engine backtest of that pair
  (its by-symbol metrics), metric by metric under the risk config's drift_tolerance (compare(): at least 20 trades
  before anything is flagged). The daily Telegram summary lists the pairs outside tolerance; switching one off is
  the owner's tap, never automatic.
- AI scorecard: the AI scanner's ideas (strategy ai_chart) by symbol and grade, live and paper, so the owner can
  see whether its ideas have an edge before trusting them.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import pandas as pd

from bot.analytics.metrics import compare, summarize

AI_STRATEGY = "ai_chart"
GRADE_RE = re.compile(r"\[(strong|moderate|weak)\]")
DRIFT_DAYS = 90
SCORECARD_DAYS = 30


def baselines(runs: list) -> dict[tuple[str, str], object]:
    """(strategy, symbol) -> the newest backtest run of that single engine with by-symbol metrics for the pair.
    `runs` newest first (Repo.backtest_runs)."""
    out: dict[tuple[str, str], object] = {}
    for run in runs:
        strategy = run.strategy or ""
        if not strategy or "+" in strategy or strategy == "none":
            continue
        for sym in ((run.metrics or {}).get("by_symbol") or {}):
            out.setdefault((strategy, sym), run)
    return out


SIGNIFICANT_Z = 2.0  # live average R this many standard errors below the backtest's: drift, not noise (FR-49)


def significance(live_r: pd.Series | None, bt_avg_r: float | None, min_trades: int = 20) -> dict:
    """{z, significant}: how many standard errors the live average R sits below the backtest's average R.
    Significant only with at least min_trades trades, a dispersion to measure and z >= SIGNIFICANT_Z."""
    if live_r is None or bt_avg_r is None:
        return {"z": None, "significant": False}
    r = pd.to_numeric(live_r, errors="coerce").dropna()
    if len(r) < min_trades or len(r) < 2:
        return {"z": None, "significant": False}
    sd = float(r.std(ddof=1))
    if not sd > 0:
        return {"z": None, "significant": False}
    z = (float(bt_avg_r) - float(r.mean())) / (sd / len(r) ** 0.5)
    return {"z": round(z, 2), "significant": bool(z >= SIGNIFICANT_Z)}


def drift_rows(trades: pd.DataFrame, runs: list, tolerance: dict[str, float], min_trades: int = 20) -> list[dict]:
    """One row per (kind, strategy, symbol) with closed trades: its sample, the baseline it is held against and
    the metrics outside tolerance."""
    if trades is None or trades.empty:
        return []
    base = baselines(runs)
    rows = []
    for (kind, strategy, sym), g in trades.groupby(["kind", "strategy", "symbol"]):
        live = summarize(g)
        row = {"kind": kind, "strategy": strategy, "symbol": sym, "trades": live.get("trades", 0),
               "avg_r": live.get("avg_r"), "win_rate": live.get("win_rate"), "run_id": None, "drift": [],
               "enough": (live.get("trades") or 0) >= min_trades, "significant": False, "z": None}
        run = base.get((strategy, sym))
        if run is not None:
            bt = run.metrics["by_symbol"][sym]
            row.update(run_id=run.id, bt_avg_r=bt.get("avg_r"), bt_win_rate=bt.get("win_rate"),
                       drift=[c for c in compare(live, bt, tolerance, min_trades) if c["drift"]])
            row.update(significance(g.get("r_multiple"), bt.get("avg_r"), min_trades))
        rows.append(row)
    return sorted(rows, key=lambda r: (not r["drift"], r["kind"], r["strategy"], r["symbol"]))


def drift_check(repo, tolerance: dict[str, float], now: datetime, days: int = DRIFT_DAYS) -> list[dict]:
    start = now - timedelta(days=days)
    frames = [repo.trades_frame(kind=k, status="closed", start=start, limit=100_000) for k in ("live", "paper")]
    trades = pd.concat([f for f in frames if len(f)], ignore_index=True) if any(len(f) for f in frames) else None
    return drift_rows(trades, repo.backtest_runs(), tolerance)


def _r(v) -> str:
    return "-" if v is None else f"{v:+.2f}R"


def format_drift(rows: list[dict], days: int = DRIFT_DAYS) -> tuple[str, list[tuple[str, str]]] | None:
    """Telegram text for the pairs outside tolerance (+ a switch-off button per live pair), None when none is."""
    bad = [r for r in rows if r["drift"]]
    if not bad:
        return None
    lines = [f"📉 Results drifting from their backtest (last {days} days, closed trades):"]
    buttons = []
    for r in bad:
        metrics = ", ".join(f"{c['metric']} {c['live']:.2f} vs {c['backtest']:.2f}" for c in r["drift"])
        lines.append(f"• {r['strategy'].replace('_', ' ')} {r['symbol']} ({r['kind']}, {r['trades']} trades): "
                     f"{metrics}")
        if r["kind"] == "live" and r["strategy"] != AI_STRATEGY:
            buttons.append((f"⏸ Switch off {r['strategy'].replace('_', ' ')} {r['symbol']}",
                            f"so:{r['strategy']}:{r['symbol']}"))
    waiting = sum(1 for r in rows if not r["enough"])
    if waiting:
        lines.append(f"({waiting} other pair(s) have fewer than 20 trades: too few to judge.)")
    lines.append("Nothing is switched off by itself: tap to switch a pair off, or leave it running.")
    return "\n".join(lines), buttons[:4]


# --------------------------------------------------------------------------- AI scorecard


def grade_of(reason: str | None) -> str:
    m = GRADE_RE.search(reason or "")
    return m.group(1) if m else "?"


def ai_scorecard(trades: pd.DataFrame, reasons: dict[str, str]) -> list[dict]:
    """AI ideas (strategy ai_chart) by kind, symbol and grade: trades, win rate, average R and total R."""
    if trades is None or trades.empty:
        return []
    t = trades[trades["strategy"] == AI_STRATEGY].copy()
    if t.empty:
        return []
    t["grade"] = [grade_of(reasons.get(s)) for s in t["signal_id"]]
    t["r_multiple"] = t["r_multiple"].astype(float)
    rows = []
    for (kind, sym, grade), g in t.groupby(["kind", "symbol", "grade"]):
        r = g["r_multiple"].dropna()
        rows.append({"kind": kind, "symbol": sym, "grade": grade, "trades": len(g),
                     "win_rate": round(float((r > 0).mean()), 3) if len(r) else None,
                     "avg_r": round(float(r.mean()), 3) if len(r) else None,
                     "total_r": round(float(r.sum()), 2) if len(r) else None})
    return sorted(rows, key=lambda r: (r["kind"], r["symbol"], r["grade"]))


def ai_scorecard_from_repo(repo, now: datetime, days: int = SCORECARD_DAYS) -> list[dict]:
    frames = [repo.trades_frame(kind=k, status="closed", start=now - timedelta(days=days), strategy=AI_STRATEGY,
                                limit=20_000) for k in ("live", "paper")]
    trades = pd.concat([f for f in frames if len(f)], ignore_index=True) if any(len(f) for f in frames) else None
    if trades is None:
        return []
    return ai_scorecard(trades, repo.signal_reasons([s for s in trades["signal_id"] if s]))


def format_ai_scorecard(rows: list[dict], days: int = SCORECARD_DAYS) -> str:
    if not rows:
        return f"AI ideas, last {days} days: no closed AI trade or paper trade yet."
    lines = [f"AI ideas, last {days} days (closed; paper = ideas it did not trade):"]
    for r in rows:
        wr = "-" if r["win_rate"] is None else f"{r['win_rate'] * 100:.0f}%"
        lines.append(f"• {r['kind']} {r['symbol']} {r['grade']}: {r['trades']} trades, win {wr}, avg "
                     f"{_r(r['avg_r'])}, total {_r(r['total_r'])}")
    return "\n".join(lines)
