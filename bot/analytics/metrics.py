"""Performance metrics shared by the backtester, the API/dashboard analytics (FR-20) and drift checks (FR-23).

Input is a trades DataFrame with at least: profit, open_time, close_time, symbol; optional: commission,
swap, r_multiple, spread_at_entry, slippage_points. Net P&L = profit + commission + swap.
All outputs are JSON-safe (no inf/NaN).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def session_of(hour: int) -> str:
    if 7 <= hour < 12:
        return "London"
    if 12 <= hour < 21:
        return "New York"
    if hour == 21:
        return "Rollover"
    return "Asia"


def _num(x: Any) -> float | None:
    if x is None:
        return None
    x = float(x)
    return None if math.isnan(x) or math.isinf(x) else round(x, 6)


def units(trades: pd.DataFrame) -> str:
    """Paper trades have no size: they are measured in R instead of account currency."""
    has_money = "profit" in trades and pd.to_numeric(trades["profit"], errors="coerce").notna().any()
    return "money" if has_money or "r_multiple" not in trades else "R"


def net_pnl(trades: pd.DataFrame) -> pd.Series:
    if units(trades) == "R":
        return trades["r_multiple"].astype(float).fillna(0.0)
    out = trades["profit"].astype(float).fillna(0.0)
    for col in ("commission", "swap"):
        if col in trades:
            out = out + trades[col].astype(float).fillna(0.0)
    return out


def max_drawdown(equity: pd.Series) -> tuple[float, float]:
    """(absolute, percent of running peak)."""
    if equity.empty:
        return 0.0, 0.0
    peak = equity.cummax()
    dd = peak - equity
    pct = (dd / peak.replace(0, np.nan)).fillna(0.0) * 100
    return float(dd.max()), float(pct.max())


def equity_curve(trades: pd.DataFrame, starting_equity: float) -> pd.Series:
    if trades.empty:
        return pd.Series(dtype=float)
    t = trades.assign(_net=net_pnl(trades)).sort_values("close_time")
    return starting_equity + t["_net"].cumsum().set_axis(pd.to_datetime(t["close_time"], utc=True, format="ISO8601"))


def _core(net: pd.Series, r: pd.Series | None) -> dict:
    wins, losses = net[net > 0], net[net < 0]
    gp, gl = float(wins.sum()), float(losses.sum())
    return {
        "trades": int(len(net)),
        "wins": int(len(wins)),
        "losses": int(len(losses)),
        "win_rate": _num(len(wins) / len(net)) if len(net) else None,
        "net_profit": _num(net.sum()),
        "gross_profit": _num(gp),
        "gross_loss": _num(gl),
        "profit_factor": _num(gp / -gl) if gl < 0 else None,
        "expectancy": _num(net.mean()) if len(net) else None,
        "avg_win": _num(wins.mean()) if len(wins) else None,
        "avg_loss": _num(losses.mean()) if len(losses) else None,
        "avg_r": _num(r.mean()) if r is not None and r.notna().any() else None,
    }


def summarize(trades: pd.DataFrame, starting_equity: float | None = None) -> dict:
    if trades is None or trades.empty:
        return {"trades": 0}
    t = trades.copy()
    t["open_time"] = pd.to_datetime(t["open_time"], utc=True, format="ISO8601")
    t["close_time"] = pd.to_datetime(t["close_time"], utc=True, format="ISO8601")
    t["net"] = net_pnl(t)
    r = t["r_multiple"].astype(float) if "r_multiple" in t else None
    out = _core(t["net"], r)
    out["units"] = units(t)

    if starting_equity is not None and out["units"] == "money":
        eq = equity_curve(t, starting_equity)
        dd_abs, dd_pct = max_drawdown(pd.concat([pd.Series([starting_equity]), eq.reset_index(drop=True)]))
        out["max_drawdown"] = _num(dd_abs)
        out["max_drawdown_pct"] = _num(dd_pct)
        out["return_pct"] = _num(t["net"].sum() / starting_equity * 100)
    out["commission"] = _num(t["commission"].sum()) if "commission" in t else None
    out["swap"] = _num(t["swap"].sum()) if "swap" in t else None
    if "spread_at_entry" in t:
        out["avg_spread_points"] = _num(t["spread_at_entry"].astype(float).mean())
    if "slippage_points" in t:
        out["avg_slippage_points"] = _num(t["slippage_points"].astype(float).mean())
    # execution quality (FR-46): exit fills, send-to-fill time, attempts, and the excursions behind exit research
    # (how far losers were in profit first, how deep winners went under water)
    for col, key in (("exit_slippage_points", "avg_exit_slippage_points"), ("latency_ms", "avg_latency_ms"),
                     ("attempts", "avg_attempts"), ("mfe_r", "avg_mfe_r"), ("mae_r", "avg_mae_r")):
        if col in t and t[col].notna().any():
            out[key] = _num(pd.to_numeric(t[col], errors="coerce").mean())
    if "mfe_r" in t and t["mfe_r"].notna().any():
        losers = pd.to_numeric(t.loc[t["net"] < 0, "mfe_r"], errors="coerce")
        out["losers_avg_mfe_r"] = _num(losers.mean()) if losers.notna().any() else None
    if "mae_r" in t and t["mae_r"].notna().any():
        winners = pd.to_numeric(t.loc[t["net"] > 0, "mae_r"], errors="coerce")
        out["winners_avg_mae_r"] = _num(winners.mean()) if winners.notna().any() else None

    def by(key: pd.Series) -> dict:
        return {str(k): _core(g["net"], g["r_multiple"].astype(float) if "r_multiple" in g else None)
                for k, g in t.groupby(key)}

    out["by_symbol"] = by(t["symbol"])
    if "strategy" in t:  # rule strategies, scalping, the AI and manual trades apart (FR-43)
        out["by_strategy"] = by(t["strategy"])
    out["by_session"] = by(t["open_time"].dt.hour.map(session_of))
    out["by_weekday"] = by(t["open_time"].dt.weekday.map(lambda d: WEEKDAYS[d]))
    out["by_year"] = by(t["open_time"].dt.year)
    if "close_reason" in t:  # tp / sl / be / trail / time / stale ... (FR-48 exits, FR-51 Analytics "Exit" tab)
        out["by_close_reason"] = by(t["close_reason"].fillna("open").astype(str))
    out["first_trade"] = t["open_time"].min().isoformat()
    out["last_trade"] = t["close_time"].max().isoformat()
    return out


def compare(live: dict, backtest: dict, tolerance: dict[str, float], min_trades: int = 20) -> list[dict]:
    """FR-23: live vs backtest per metric; drift when |live - backtest| > tolerance."""
    rows = []
    enough = (live.get("trades") or 0) >= min_trades
    for metric, tol in tolerance.items():
        lv, bv = live.get(metric), backtest.get(metric)
        diff = None if lv is None or bv is None else lv - bv
        rows.append({"metric": metric, "live": lv, "backtest": bv, "diff": _num(diff), "tolerance": tol,
                     "drift": bool(enough and diff is not None and abs(diff) > tol),
                     "note": None if enough else f"fewer than {min_trades} live trades"})
    return rows
