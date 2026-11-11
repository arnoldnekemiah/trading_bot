"""Canned dashboard data in the real API's shapes (DemoApi): used by the page tests (AppTest) and by
`streamlit run dashboard/demo_app.py` to check the look without the real API, MT5 or a login. Nothing here talks to
the network; actions only answer "demo"."""

from __future__ import annotations

import copy
import math
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bot.config import load_risk_config, load_strategy_config, validate_config

FIXED_NOW = datetime(2026, 10, 28, 13, 5, tzinfo=UTC)
ENABLED = {"order_block": ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"],
           "session_breakout": ["EURUSD", "USDJPY", "XAUUSD"], "supply_demand": ["USDJPY", "XAUUSD"],
           "volume_profile": ["EURUSD", "GBPUSD", "XAUUSD"], "quiet_range": [], "scalp_reversion": ["XAUUSD"],
           "trend_pullback": []}
CAPS = {"XAUUSD": 300.0, "EURUSD": 15.0, "GBPUSD": 18.0, "USDJPY": 17.0}


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _candles(start: datetime, n: int, price: float, step: float) -> dict:
    t, o, h, low, c = [], [], [], [], []
    p = price
    for i in range(n):
        nxt = p + step * math.sin(i / 4.0) + step * 0.3 * math.cos(i / 1.7)
        t.append(_iso(start + timedelta(minutes=5 * i)))
        o.append(round(p, 3))
        c.append(round(nxt, 3))
        h.append(round(max(p, nxt) + step * 0.4, 3))
        low.append(round(min(p, nxt) - step * 0.4, 3))
        p = nxt
    return {"timeframe": "M5", "t": t, "o": o, "h": h, "l": low, "c": c}


def _trade(i: int, symbol: str, strategy: str, side: str, opened: datetime, entry: float, sl: float, tp: float,
           closed: datetime | None = None, exit_: float | None = None, reason: str | None = None,
           profit: float | None = None, r: float | None = None) -> dict:
    return {"id": i, "account_id": 1, "kind": "live", "symbol": symbol, "strategy": strategy, "side": side,
            "status": "closed" if closed else "open", "open_time": _iso(opened),
            "close_time": _iso(closed) if closed else None, "open_price": entry, "close_price": exit_,
            "requested_price": entry, "sl": sl, "tp": tp, "initial_sl": sl, "volume": 0.05, "magic": 260100 + i,
            "close_reason": reason, "profit": profit, "r_multiple": r, "commission": 0.0, "swap": 0.0,
            "slippage_points": 2.0, "spread_at_entry": 12.0, "config_version": 8, "risk_config_version": 10,
            "exit_slippage_points": 0.5 if closed else None, "latency_ms": 380, "attempts": 1,
            "mfe_r": (max(r or 0, 0.4) if closed else None), "mae_r": (0.3 if closed else None),
            "signal_id": f"sig{i}", "position_ticket": 9000 + i, "expires_at": None}


def demo_trades(now: datetime = FIXED_NOW) -> list[dict]:
    d = now - timedelta(days=1)
    return [
        _trade(1, "XAUUSD", "session_breakout", "buy", d.replace(hour=8, minute=15), 4031.2, 4019.6, 4054.4,
               d.replace(hour=10, minute=40), 4054.4, "tp", 92.80, 2.0),
        _trade(2, "EURUSD", "order_block", "sell", d.replace(hour=9, minute=30), 1.11402, 1.11478, 1.11174,
               d.replace(hour=11, minute=5), 1.11478, "sl", -38.10, -1.0),
        _trade(3, "XAUUSD", "ai_chart", "buy", d.replace(hour=14, minute=2), 4040.0, 4028.8, 4057.0,
               d.replace(hour=19, minute=44), 4051.4, "time", 50.90, 1.02),
        _trade(4, "USDJPY", "session_breakout", "sell", now.replace(hour=8, minute=0), 157.92, 158.11, 157.54,
               now.replace(hour=9, minute=10), 157.54, "tp", 76.40, 2.0),
        _trade(5, "GBPUSD", "order_block", "buy", now.replace(hour=12, minute=15), 1.32871, 1.32790, 1.32993),
    ]


def demo_state(now: datetime = FIXED_NOW, ai_auto: bool = True) -> dict:
    cal = [{"time": _iso(now + timedelta(hours=h)), "currency": c, "impact": imp, "title": t}
           for h, c, imp, t in ((-0.3, "GBP", "high", "Annual Budget Release"),
                                (4.9, "USD", "high", "Federal Funds Rate"),
                                (5.4, "USD", "high", "FOMC Press Conference"),
                                (23.4, "EUR", "medium", "German Prelim CPI"),
                                (27.4, "USD", "high", "Advance GDP q/q"))]
    decisions = {
        "order_block:XAUUSD": {"candle_utc": "2026-10-28 12:45", "reason": "no fresh order block touched",
                               "signal": False},
        "order_block:GBPUSD": {"candle_utc": "2026-10-28 12:15", "reason": "touched bullish block 1.3279-1.3287, "
                               "rejection candle", "signal": True},
        "order_block:EURUSD": {"candle_utc": "2026-10-28 12:45", "reason": "outside its entry hours", "signal": False},
        "session_breakout:XAUUSD": {"candle_utc": "2026-10-28 10:45", "reason": "range wider than 5 ATR: no trade "
                                    "today", "signal": False},
        "session_breakout:USDJPY": {"candle_utc": "2026-10-28 08:00", "reason": "breakout below the Asian low",
                                    "signal": True},
        "supply_demand:USDJPY": {"candle_utc": "2026-10-28 12:45", "reason": "no fresh supply/demand touched",
                                 "signal": False},
        "volume_profile:GBPUSD": {"candle_utc": "2026-10-28 12:45", "reason": "VAL broken: waiting for the pullback "
                                  "and a new low", "signal": False},
        "scalp_reversion:XAUUSD": {"candle_utc": "2026-10-28 12:55", "reason": "no band extreme", "signal": False},
    }
    return {
        "ts": time.time(), "mode": "auto", "connected": True, "bridge": "mt5linux", "ai_auto": ai_auto,
        "account": {"login": 10012345, "server": "Exness-MT5Trial9", "currency": "USD", "balance": 10_437.66,
                    "equity": 10_441.20, "margin_free": 10_110.0, "trade_mode": "demo", "leverage": 200},
        "today": {"day_start_equity": 10_361.26, "pnl": 79.94, "pnl_pct": 0.77, "account_change": 79.94,
                  "bot_drawdown": 0.0, "daily_loss_pct": 0.0, "drawdown_pct": 0.0,
                  "trades_today": {"USDJPY": 1, "GBPUSD": 1, "XAUUSD": 0, "EURUSD": 0},
                  "scalp_trades_today": {"XAUUSD": 2}},
        "risk_budget": {"daily_loss_used": 0.12, "drawdown_used": 0.04, "weekly_loss_used": 0.3,
                        "weekly_loss_pct": 1.2, "open_risk_used": 0.25, "open_risk_pct": 0.5, "open_trades": 1,
                        "max_open_trades": 4},
        "positions": [{"ticket": 9005, "symbol": "GBPUSD", "side": "buy", "volume": 0.05, "price_open": 1.32871,
                       "price_current": 1.32905, "sl": 1.32790, "tp": 1.32993, "profit": 3.54, "ours": True,
                       "time": _iso(now.replace(hour=12, minute=15)), "magic": 260105}],
        "quotes": {"XAUUSD": {"bid": 4046.807, "ask": 4047.047, "spread_pts": 240.0},
                   "EURUSD": {"bid": 1.11296, "ask": 1.11304, "spread_pts": 8.0},
                   "GBPUSD": {"bid": 1.32903, "ask": 1.32917, "spread_pts": 14.0},
                   "USDJPY": {"bid": 157.877, "ask": 157.896, "spread_pts": 19.0}},
        "decisions": decisions, "enabled_symbols": sorted({s for v in ENABLED.values() for s in v}),
        "watchlist": ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY"],
        "instruments": {"offered": None, "ai": None}, "calendar": cal, "scalping": ["XAUUSD"],
        "ai_limits": {"scalp_trades_per_day": 10, "rule_trades_per_day": 1, "rule_trades_scope": "pair"},
        "spread_paused": {"XAUUSD": _iso(now - timedelta(minutes=4))}, "missed_candles": 1, "disconnects_today": 2,
        "rollover_utc": "21:00", "trading_day": "utc",
        "news_guard": {"enabled": True, "feed": True, "minutes_before": 30, "minutes_after": 30, "impact": ["high"]},
        "switches": {"quiet_range": False, "volume_profile:EURUSD": False}, "risk_missing": [],
        "server_time": _iso(now), "broker_offset_s": 0, "connection_grace_s": 60, "connection_lost_for_s": None,
        "configs": {"order_block": 9, "session_breakout": 4, "supply_demand": 5, "volume_profile": 3,
                    "scalp_reversion": 2, "risk": 10},
        "pending_approvals": 1,
    }


def demo_stats() -> dict:
    def g(n, w, net, r):
        return {"trades": n, "wins": w, "losses": n - w, "win_rate": w / n, "net_profit": net, "avg_r": r}

    return {"trades": 4, "wins": 3, "losses": 1, "win_rate": 0.75, "net_profit": 182.0, "gross_profit": 220.1,
            "gross_loss": -38.1, "profit_factor": 5.78, "expectancy": 45.5, "avg_win": 73.37, "avg_loss": -38.1,
            "avg_r": 1.0, "max_drawdown_pct": 0.37, "units": "money", "commission": 0.0, "swap": 0.0,
            "avg_spread_points": 12.0, "avg_slippage_points": 2.0, "avg_exit_slippage_points": 0.5,
            "avg_latency_ms": 380, "avg_attempts": 1.0, "avg_mfe_r": 1.2, "avg_mae_r": 0.3,
            "losers_avg_mfe_r": 0.4, "winners_avg_mae_r": 0.3,
            "by_symbol": {"XAUUSD": g(2, 2, 143.7, 1.51), "EURUSD": g(1, 0, -38.1, -1.0),
                          "USDJPY": g(1, 1, 76.4, 2.0)},
            "by_strategy": {"session_breakout": g(2, 2, 169.2, 2.0), "order_block": g(1, 0, -38.1, -1.0),
                            "ai_chart": g(1, 1, 50.9, 1.02)},
            "by_session": {"London": g(3, 2, 131.1, 1.0), "New York": g(1, 1, 50.9, 1.02)},
            "by_weekday": {"Tue": g(3, 2, 105.6, 0.67), "Wed": g(1, 1, 76.4, 2.0)},
            "by_year": {"2026": g(4, 3, 182.0, 1.0)},
            "by_close_reason": {"tp": g(2, 2, 169.2, 2.0), "sl": g(1, 0, -38.1, -1.0), "time": g(1, 1, 50.9, 1.02)}}


FIXTURE_CONFIG = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "config"  # never the owner's config/


def _configs() -> dict[str, dict]:
    out = {}
    for name, syms in ENABLED.items():
        data = load_strategy_config(name, FIXTURE_CONFIG).model_dump()
        data["symbols"] = syms
        data["overrides"] = {k: v for k, v in (data.get("overrides") or {}).items() if k in syms}
        out[name] = {"name": name, "version": 9, "data": {**validate_config(name, data).model_dump(), "version": 9}}
    risk = load_risk_config(FIXTURE_CONFIG).model_dump()
    risk["symbols"] = {s: {"max_spread_points": v} for s, v in CAPS.items()}
    out["risk"] = {"name": "risk", "version": 10, "data": {**risk, "version": 10}}
    return out


def demo_accounts(now: datetime = FIXED_NOW) -> list[dict]:
    base = {"broker": "exness", "node": "local", "allow_live": False, "close_on_suspend": False,
            "created_at": _iso(now - timedelta(days=20)), "heartbeat_age_s": 1.2, "currency": "USD",
            "trade_mode": "demo"}
    offered = list(CLIENT_INSTRUMENTS)
    return [
        {**base, "id": 1, "label": "owner", "user_id": None, "user_email": None, "mt5_login": 413344907,
         "mt5_server": "Exness-MT5Trial9", "status": "active", "risk_pct": None, "password_on_file": False,
         "online": True, "mode": "auto", "equity": 10_442.18, "ai_auto": True, "pnl_today": 79.94, "pnl_pct": 0.77,
         "open_trades": 1, "pending_approvals": 0, "ai_symbols": None, "offered": None, "ai_pairs": None,
         "spread_paused": ["XAUUSD"], "missed_candles": 1, "disconnects_today": 2, "risk_missing": []},
        {**base, "id": 2, "label": "Ann live", "user_id": 1, "user_email": "ann@example.com", "mt5_login": 81234567,
         "mt5_server": "Exness-MT5Real8", "status": "active", "risk_pct": 0.5, "password_on_file": True,
         "online": True, "mode": "approve", "equity": 5_120.40, "trade_mode": "real", "allow_live": True,
         "ai_auto": True, "pnl_today": -12.30, "pnl_pct": -0.24, "open_trades": 0, "pending_approvals": 1,
         "ai_symbols": ["USDJPY", "XAUUSD"], "offered": offered, "ai_pairs": ["XAUUSD", "USDJPY"],
         "spread_paused": [], "missed_candles": 0, "disconnects_today": 0, "risk_missing": []},
        {**base, "id": 3, "label": "Bob demo", "user_id": 2, "user_email": "bob@example.com", "mt5_login": 81239999,
         "mt5_server": "Exness-MT5Trial9", "status": "pending", "risk_pct": None, "password_on_file": True,
         "online": False, "heartbeat_age_s": None, "mode": "off", "equity": None, "ai_auto": False,
         "pnl_today": None, "pnl_pct": None, "open_trades": None, "pending_approvals": 0, "ai_symbols": None,
         "offered": offered, "ai_pairs": offered, "spread_paused": [], "missed_candles": None,
         "disconnects_today": None, "risk_missing": []}]


CLIENT_INSTRUMENTS = ("XAUUSD", "EURUSD", "USDJPY")  # offered to clients in the demo


def demo_instruments(offered: list[str] | None = None) -> dict:
    offered = list(CLIENT_INSTRUMENTS) if offered is None else offered
    strategies = {s: [n for n, syms in ENABLED.items() if s in syms] for s in
                  ("XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "XAGUSD")}  # silver: watched, no cap yet
    risk = load_risk_config(FIXTURE_CONFIG)
    return {"version": 2, "risk_version": 10, "offered": offered, "ai": risk.ai.model_dump(),
            "rule_trades_per_day": risk.max_trades_per_symbol_per_day, "rule_trades_scope": risk.trades_per_day_scope,
            "scalp_trades_per_day": risk.scalp_trades_per_symbol_per_day, "limits": risk.limits.model_dump(),
            "brakes": {"max_weekly_loss_pct": risk.max_weekly_loss_pct, "max_open_risk_pct": risk.max_open_risk_pct,
                       "max_same_currency_direction": risk.max_same_currency_direction,
                       "strategy_pause": risk.strategy_pause.model_dump(), "drift_auto_pause": risk.drift_auto_pause},
            "instruments": [{"symbol": s, "watched": True, "max_spread_points": CAPS.get(s),
                             "deviation_points": 150 if s == "XAUUSD" else None,
                             "strategies": strategies[s], "ai_auto": s in ("XAUUSD", "USDJPY"),
                             "offered": s in offered} for s in strategies]}


def demo_lab() -> list[dict]:
    """GET /lab (FR-45, FR-47): verdicts with the evidence behind them, one of every state."""
    def r(strategy, symbol, verdict, oos_trades, oos_sum_r, holdout_trades, holdout_sum_r, t=None, p=None,
          stressed=None, news=None, folds=None, plateau=None):
        out = {"strategy": strategy, "symbol": symbol, "verdict": verdict, "oos_trades": oos_trades,
               "oos_sum_r": oos_sum_r, "holdout_trades": holdout_trades, "holdout_sum_r": holdout_sum_r,
               "data_end": "2026-10-16T20:58:00+00:00", "report": "docs/research-report.md",
               "params": {"exit.rr": 1.5, "trend_filter": "ema"}}
        if t is not None:
            avg, half = oos_sum_r / oos_trades, 1.64 * 1.2 / oos_trades ** .5
            out.update({"oos_t_stat": t, "oos_avg_r_p05": round(avg - half, 3), "oos_avg_r_p95": round(avg + half, 3),
                        "pick_p_best_of_n": p, "oos_stressed_sum_r": stressed,
                        "oos_news": {"trades": oos_trades - 3, "sum_r": news},
                        "pick": "stability", "stability": {"pick": "stability", "folds_positive": folds,
                                                           "plateau_share": plateau, "median_fold_avg_r": 0.05,
                                                           "oos_trades": oos_trades, "neighbours": 8},
                        "insample_best_params": '{"exit.rr": 3.0}',
                        "insample_best_holdout": {"trades": holdout_trades, "sum_r": round(holdout_sum_r - 4, 2)},
                        "oos_by_regime": {"trend": {"up": {"trades": oos_trades // 2, "avg_r": 0.12, "sum_r": 6.1,
                                                           "win_rate": 0.48},
                                                    "range": {"trades": oos_trades - oos_trades // 2,
                                                              "avg_r": -0.02, "sum_r": -0.4, "win_rate": 0.41}},
                                          "vol": {"mid": {"trades": oos_trades, "avg_r": 0.05, "sum_r": 5.7,
                                                          "win_rate": 0.45}}}})
        return out

    return [r("session_breakout", "XAUUSD", "not better than chance", 109, 5.75, 12, 5.94, 0.45, 1.0, 3.28, 5.75,
              0.83, 1.0),
            r("order_block", "XAUUSD", "not better than chance", 56, 1.2, 13, 10.71, 0.12, 1.0, 0.15, 1.2, 0.67, 1.0),
            r("volume_profile", "USDJPY", "FAILED the holdout", 32, 5.14, 14, -1.13, 0.64, 1.0, 4.44, 5.14, 0.67,
              0.88),
            r("order_block", "USDJPY", "FAILED out of sample", 34, -3.35, 15, -1.1, -0.41, 1.0, -4.15, -2.34, 0.83,
              1.0),
            r("volume_profile", "EURUSD", "FAILED the holdout", 37, 4.58, 20, -9.64, 0.54, 1.0, 3.22, 4.58, 0.67,
              0.88),
            r("supply_demand", "XAUUSD", "weak evidence", 88, 14.2, 22, 3.1, 1.31, 0.42, 9.8, 13.5, 0.67, 0.75),
            r("session_breakout", "USDJPY", "holds up", 140, 31.5, 41, 8.2, 2.21, 0.06, 22.4, 30.1, 0.83, 0.88),
            r("volume_profile", "GBPUSD", "too few trades", 18, 4.0, 9, 1.2, 1.4, 0.5, 3.1, 4.0, 1.0, 0.62),
            r("scalp_reversion", "XAUUSD", "FAILED out of sample", 438, -119.26, 163, 3.51, -3.1, 1.0, -140.2,
              -118.0, 0.17, 0.2)]


def demo_drift() -> list[dict]:
    """GET /scorecards/drift (FR-23, FR-49): live and paper results against the backtest per strategy and pair."""
    return [{"kind": "live", "strategy": "order_block", "symbol": "GBPUSD", "trades": 24, "avg_r": -0.31,
             "win_rate": 0.29, "run_id": 3, "bt_avg_r": 0.21, "drift": [{"metric": "avg_r"}], "enough": True,
             "significant": True, "z": 2.4},
            {"kind": "live", "strategy": "session_breakout", "symbol": "XAUUSD", "trades": 9, "avg_r": 0.4,
             "win_rate": 0.55, "run_id": 3, "bt_avg_r": 0.05, "drift": [], "enough": False, "significant": False,
             "z": None},
            {"kind": "paper", "strategy": "volume_profile", "symbol": "EURUSD", "trades": 31, "avg_r": 0.02,
             "win_rate": 0.42, "run_id": None, "drift": [], "enough": True, "significant": False, "z": None}]


DEMO_SETUP = "9f3a1c0b7d2e"  # the id of the one setup the demo analysis shows


def demo_analysis(symbol: str = "XAUUSD", now: datetime = FIXED_NOW) -> dict:
    """The `data` of POST /analyze (the bot's ANALYZE answer, FR-32, FR-56): the view of one pair, every
    strategy's verdict and plan, and one rule setup that triggers now with the id it is taken by."""
    gold = symbol == "XAUUSD"
    px, step = (4046.8, 1.6) if gold else (1.0842, 0.0004)
    atr = round(step * 5, 4)

    def lv(mult: float) -> float:
        return round(px + mult * atr, 5)

    trend = {tf: {"bias": bias, "above_ema": bias == "up", "ema_period": 50, "ema_slope_atr": slope,
                  "structure": structure, "break": ""}
             for tf, bias, slope, structure in (("H4", "down", -0.42, "lower highs, lower lows"),
                                                ("H1", "down", -0.18, "lower highs"),
                                                ("M15", "sideways", 0.03, "inside yesterday's range"))}
    setup = {"side": "sell", "entry": px, "sl": lv(1.4), "tp": lv(-2.8), "rr": 2.0,
             "reason": "touched bearish block, rejection candle", "tradable": True, "setup_id": DEMO_SETUP,
             "expires_in": 300, "candle_utc": _iso(now - timedelta(minutes=4))}
    strategies = [
        {"strategy": "order_block", "timeframe": "M15", "enabled": symbol in ENABLED["order_block"],
         "decision": "touched bearish block, rejection candle", "signal": setup,
         "plan": [f"SELL zone {lv(0.2)}-{lv(1.0)}: entry ~{px} SL {lv(1.4)} TP {lv(-2.8)} (0.2 ATR away)"]},
        {"strategy": "session_breakout", "timeframe": "M15", "enabled": symbol in ENABLED["session_breakout"],
         "decision": "no close beyond the Asian range yet",
         "plan": [f"Asian range {lv(-1.6)} - {lv(1.9)}", "buys a close above it, sells a close below it"],
         "levels": {"range high": lv(1.9), "range low": lv(-1.6)}},
        {"strategy": "volume_profile", "timeframe": "M15", "enabled": symbol in ENABLED["volume_profile"],
         "decision": "outside its entry hours"}]
    return {"symbol": symbol, "time": _iso(now), "bid": px, "ask": round(px + step / 8, 5),
            "spread_points": 212.0 if gold else 9.0, "max_spread_points": CAPS.get(symbol),
            "spread_ok": True, "market_open": True, "is_crypto": False, "sessions": ["London", "New York"],
            "trend": trend, "bias": "down", "atr": {"H1": atr, "M15": round(atr / 2, 5)},
            "levels": {"prev day high": lv(3.1), "prev day low": lv(-2.4)},
            "nearby": {"above": [{"name": "prev day high", "price": lv(3.1), "distance_atr": 3.1}],
                       "below": [{"name": "prev day low", "price": lv(-2.4), "distance_atr": 2.4}]},
            "events": [{"time": _iso(now + timedelta(hours=4.9)), "currency": "USD", "impact": "high",
                        "title": "Federal Funds Rate"}],
            "strategies": strategies, "mode": "auto",
            "chart": {**_candles(now - timedelta(hours=30), 120, px + 6 * step, step), "timeframe": "M15"}}


def demo_activity(user_id: int, now: datetime = FIXED_NOW) -> list[dict]:
    """GET /admin/users/{id}/activity (FR-51)."""
    email = next((u["email"] for u in demo_users(now) if u["id"] == user_id), "ann@example.com")
    rows = [("login", email, None), ("login_failed", email, None), ("telegram_linked", email, {"chat_id": 4242}),
            ("account_connected", email, {"label": "Ann live", "mt5_login": 81234567}),
            ("mfa_enrolled", email, None), ("invite_accepted", email, None),
            ("user_invited", "owner", {"user_id": user_id, "email": email, "role": "client"})]
    return [{"id": 100 - i, "time": _iso(now - timedelta(hours=3 + 20 * i)), "account_id": 2 if "account" in a else
             None, "actor": who, "source": "dashboard", "action": a, "details": d or {}}
            for i, (a, who, d) in enumerate(rows)]


def demo_scalping(enabled: bool = True) -> dict:
    """GET /scalping (FR-43, FR-52): the three options; Gold on with a lab result, the BTC band fade off with a
    lab result, the BTC US-open breakout off and untested (or everything off and untested when `enabled` is False)."""
    gold_lab = {"strategy": "scalp_reversion", "symbol": "XAUUSD", "verdict": "FAILED the holdout",
                "oos_trades": 1840, "oos_win_rate": 0.49, "oos_pf_r": 1.04, "oos_avg_r": 0.02, "oos_sum_r": 36.8,
                "holdout_trades": 1310, "holdout_sum_r": -21.5, "trades_per_week": 25.2,
                "data_end": "2026-10-16T20:58:00+00:00", "report": "docs/research-report-scalp.md"}
    btc_lab = {"strategy": "scalp_reversion", "symbol": "BTCUSD", "verdict": "not better than chance",
               "oos_trades": 610, "oos_win_rate": 0.47, "oos_pf_r": 1.01, "oos_avg_r": 0.0, "oos_sum_r": 2.1,
               "holdout_trades": 190, "holdout_sum_r": 3.4, "trades_per_week": 3.7,
               "data_end": "2026-10-16T20:58:00+00:00", "report": "docs/research-report-scalp_btc.md",
               "params": {"bb_std": 2.5, "session.start_utc": "13:00", "session.end_utc": "21:00"}}
    gold = {"strategy": "scalp_reversion", "symbol": "XAUUSD", "key": "gold", "title": "Scalping on Gold",
            "engine": "band fade", "crypto": False, "enabled": enabled, "version": 2 if enabled else 1,
            "switch": True, "timeframe": "M5",
            "params": {"confirm": "reentry", "tp": "rr", "rr": 1.0, "bb_period": 20, "bb_std": 2.0,
                       "max_hold_minutes": 90, "max_spread_stop_frac": 0.25, "trend_filter": "none",
                       "session": "07:00-17:00 UTC"},
            "today": 2 if enabled else 0, "per_day": 10,
            "decision": {"candle_utc": "2026-10-28 12:55", "reason": "no band extreme", "signal": False}
            if enabled else None, "lab": gold_lab if enabled else None, "lab_tag": "scalp"}
    fade = {"strategy": "scalp_reversion", "symbol": "BTCUSD", "key": "btc fade",
            "title": "Scalping on BTCUSD: band fade", "engine": "band fade", "crypto": True, "enabled": False,
            "version": 2 if enabled else 1, "switch": True, "timeframe": "M5",
            "params": {"confirm": "reentry", "tp": "rr", "rr": 1.0, "bb_period": 20, "bb_std": 2.5,
                       "max_hold_minutes": 90, "max_spread_stop_frac": 0.25, "trend_filter": "none",
                       "session": "13:00-21:00 UTC"},
            "today": 0, "per_day": 10, "decision": None, "lab": btc_lab if enabled else None, "lab_tag": "scalp_btc"}
    breakout = {"strategy": "scalp_breakout", "symbol": "BTCUSD", "key": "btc breakout",
                "title": "Scalping on BTCUSD: US-open breakout", "engine": "US-open breakout", "crypto": True,
                "enabled": False, "version": 1, "switch": True, "timeframe": "M5",
                "params": {"range": "13:30-14:00 UTC", "entry_end": "17:00", "exit": "20:00", "buffer_atr": 0.1,
                           "min_range_atr": 0.5, "max_range_atr": None, "sl": "range_opposite", "rr": 1.5,
                           "max_hold_minutes": 180, "max_spread_stop_frac": 0.25, "trend_filter": "none"},
                "today": 0, "per_day": 10, "decision": None, "lab": None, "lab_tag": "scalp_btc"}
    return {"options": [gold, fade, breakout]}


def demo_users(now: datetime = FIXED_NOW) -> list[dict]:
    return [
        {"id": 1, "email": "ann@example.com", "name": "Ann", "role": "client", "status": "active",
         "access_until": _iso(now + timedelta(days=60)), "created_at": _iso(now - timedelta(days=20)),
         "last_login_at": _iso(now - timedelta(hours=3)), "telegram_linked": True, "mfa": True,
         "invite_pending": False, "invite_expires_at": None, "accounts": 1, "accepted": True, "locked": False,
         "lock_seconds": None},
        {"id": 2, "email": "bob@example.com", "name": None, "role": "client", "status": "active",
         "access_until": None, "created_at": _iso(now - timedelta(days=2)), "last_login_at": None,
         "telegram_linked": False, "mfa": True, "invite_pending": False, "invite_expires_at": None, "accounts": 1,
         "accepted": True, "locked": True, "lock_seconds": 540},
        {"id": 3, "email": "cy@example.com", "name": "Cy", "role": "client", "status": "invited",
         "access_until": None, "created_at": _iso(now - timedelta(hours=5)), "last_login_at": None,
         "telegram_linked": False, "mfa": False, "invite_pending": True,
         "invite_expires_at": _iso(now + timedelta(days=1)), "accounts": 0, "accepted": False, "locked": False,
         "lock_seconds": None}]


DEMO_QR = ('<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60"><rect width="60" height="60" '
           'fill="#fff"/><rect x="10" y="10" width="40" height="40" fill="#111"/></svg>')


RELOADED = {"status": "ok", "ok": True, "message": "configs reloaded: risk v11", "fell_back": False, "data": {}}


class DemoApi:
    """The dashboard's Api with canned answers (same method names, same response shapes). `role="client"` answers
    as the client Ann (account 2); with `pending` as Bob, whose account 3 still waits to be activated.

    `sim` is the little the buttons change, so a page shows what it just did (FR-54): the bot's mode, whether it
    is online, its switches, how old a stopped bot's last state is (`state_age_s`), the answer a saved config's
    reload gets (`reload`), and `fail` ({path: message}: that POST or PUT is refused), for the page tests. FR-56:
    why the bot is Off (`off_reason`, with `managing_in_off` and `close_retrying`, published while its mode is
    off), the `resume` the API offers, the late answers of commands (`late`: {command id: answer}), and the answer
    a Take gets (`take`). FR-57: `waiting`, how many trade ideas wait for an answer (None: the canned one), and
    `got`, every path that was read, so the page tests can count the requests a page makes."""

    base, token = "demo", "demo"

    def __init__(self, empty: bool = False, now: datetime = FIXED_NOW, role: str = "admin", pending: bool = False):
        self.empty, self.now, self.role, self.pending = empty, now, role, pending
        self.base = "demo-empty" if empty else "demo"  # page caches are keyed by (base, token, account)
        self.account = None
        self.posted: list[tuple[str, dict | None]] = []
        self.got: list[str] = []  # every path read (GET), shared by scoped() copies: the page tests count them
        self._cfg = _configs()
        # a dict on purpose: scoped() copies the object and every copy must share it
        self.sim: dict[str, Any] = {"mode": "off" if empty else "auto", "online": not empty, "switches": None,
                                    "state_age_s": 600.0, "reload": dict(RELOADED), "fail": {},
                                    "off_reason": None, "managing_in_off": None, "close_retrying": [],
                                    "resume": None, "late": {}, "take": None, "waiting": None}

    def me(self) -> dict:
        accts = [] if self.empty else demo_accounts(self.now)
        if self.role == "admin":
            return {"name": "owner", "role": "admin", "user_id": None, "accounts": accts, "telegram_linked": True,
                    "telegram_bot": None, "access_until": None, "risk_ceiling_pct": 1.0,
                    "client_instruments": list(CLIENT_INSTRUMENTS), "mfa": True}
        if self.pending:
            return {"name": "bob@example.com", "role": "client", "user_id": 2,
                    "accounts": [a for a in accts if a["user_id"] == 2], "telegram_linked": False,
                    "telegram_bot": "neketrader_bot", "access_until": None, "risk_ceiling_pct": 1.0,
                    "client_instruments": list(CLIENT_INSTRUMENTS), "mfa": True}
        return {"name": "ann@example.com", "role": "client", "user_id": 1,
                "accounts": [a for a in accts if a["user_id"] == 1], "telegram_linked": not self.empty,
                "telegram_bot": "neketrader_bot", "access_until": _iso(self.now + timedelta(days=60)),
                "risk_ceiling_pct": 1.0, "client_instruments": [] if self.empty else list(CLIENT_INSTRUMENTS),
                "mfa": True}

    def scoped(self, account: int | None) -> DemoApi:
        out = copy.copy(self)  # shares `posted`: tests see every call
        out.account = account
        return out

    # ------------------------------------------------------------------ GET: exact paths, then path prefixes

    def _status(self, params: dict) -> dict:
        now = self.now
        state = {} if self.empty else demo_state(now)
        if state and self.role == "client":  # Ann's executor: limited to the client instruments
            state["instruments"] = {"offered": list(CLIENT_INSTRUMENTS), "ai": ["XAUUSD", "USDJPY"]}
            for q in state["quotes"].values():
                q["max_spread"] = 300.0
        sim = self.sim
        online, age = bool(sim["online"]), None
        if state:
            state["mode"] = sim["mode"]
            if sim.get("trade_mode"):  # a real-money account, for the pages' LIVE wording
                state["account"]["trade_mode"] = sim["trade_mode"]
            if sim["switches"] is None:  # the first read: the canned switches, then whatever the buttons made of them
                sim["switches"] = dict(state["switches"])
            state["switches"] = dict(sim["switches"])
            if not online:  # a stopped bot: its last state stays, and gets older
                state["ts"] = time.time() - float(sim["state_age_s"])
            age = max(0.0, time.time() - state["ts"])
            off = sim["mode"] == "off"
            state["off_reason"] = sim["off_reason"] if off else None
            state["managing_in_off"] = sim["managing_in_off"] if off else None
            state["close_retrying"] = list(sim["close_retrying"])
            if sim["waiting"] is not None:  # how many trade ideas wait for a Yes or No (the canned state: one)
                state["pending_approvals"] = int(sim["waiting"])
        beat = None if self.empty else (1.4 if online else float(sim["state_age_s"]))
        resume = sim["resume"] if online and sim["mode"] == "off" else None  # the API's rule decides; here: given
        return {"online": online, "heartbeat_age_s": beat, "heartbeat": None, "state": state, "mode": sim["mode"],
                "ai_scan": None, "state_age_s": age, "stale_after_s": 20.0, "stale": not online, "resume": resume}

    def _approvals(self, params: dict) -> list:
        if self.empty or self.sim["waiting"] == 0:
            return []
        return [{"signal_id": "sigA", "symbol": "XAUUSD", "side": "sell", "volume": 0.04, "entry": 4046.8,
                 "sl": 4058.1, "tp": 4024.2, "strategy": "order_block", "reason": "touched bearish block "
                 "4049-4056, rejection candle", "risk": "risk 0.5% = 52.20 USD", "expires_ts": time.time() + 240}]

    def _trades(self, params: dict) -> list:
        rows = [] if self.empty else demo_trades(self.now)
        if params.get("symbol"):
            rows = [r for r in rows if r["symbol"] == params["symbol"]]
        if params.get("status"):
            rows = [r for r in rows if r["status"] == params["status"]]
        if params.get("start"):
            rows = [r for r in rows if r["open_time"] >= str(params["start"])[:19]]
        return rows

    def _equity(self, params: dict) -> list:
        if self.empty:
            return []
        return [{"time": _iso(self.now - timedelta(hours=6 * (40 - i))), "equity": 10_255.68 + 4.6 * i
                 + 18 * math.sin(i / 3)} for i in range(41)]

    def _signals(self, params: dict) -> list:
        if self.empty:
            return []
        st = ["filled", "blocked", "paper", "pending", "expired", "rejected", "failed", "approved"]
        return [{"id": f"s{i}", "created_at": _iso(self.now - timedelta(minutes=37 * i)), "strategy": "order_block",
                 "symbol": ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY"][i % 4], "side": "buy" if i % 2 else "sell",
                 "entry": 1.1 + i / 1000, "sl": 1.09, "tp": 1.12, "mode": "auto", "status": s,
                 "status_reason": {"blocked": "spread 350 pts > max 300", "failed": "retcode 10018 market closed"}
                 .get(s, "ok"), "decided_by": "bot"} for i, s in enumerate(st * 2)]

    def _mode_changes(self, params: dict) -> list:
        now = self.now
        return [] if self.empty else [
            {"time": _iso(now - timedelta(hours=3)), "from_mode": "approve", "to_mode": "auto",
             "actor": "telegram:owner", "source": "telegram", "reason": "telegram command"},
            {"time": _iso(now - timedelta(days=2)), "from_mode": "auto", "to_mode": "off", "actor": "system",
             "source": "bot", "reason": "engine error: symbol_info_tick returned None: IPC send failed"}]

    def _audit(self, params: dict) -> list:
        if self.empty:
            return []
        now = self.now
        rows = [{"id": 9, "time": _iso(now - timedelta(hours=2, minutes=50)), "account_id": 1, "actor": "owner",
                 "source": "cli", "action": "config_profile", "details": {"profile": "active"}},
                # a brake's pause is shown for 24 h of the real clock: the demo's one is always recent
                {"id": 8, "time": _iso(datetime.now(UTC) - timedelta(hours=5)), "account_id": 1, "actor": "system",
                 "source": "bot", "action": "strategy_paused_losses",
                 "details": {"strategy": "order_block", "symbol": "GBPUSD",
                             "reason": "4 losing trades in a row (limit 4)"}},
                {"id": 7, "time": _iso(now - timedelta(days=1)), "account_id": 1, "actor": "owner",
                 "source": "telegram", "action": "mode_change_refused",
                 "details": {"to": "approve", "why": "Algo Trading is off"}},
                {"id": 6, "time": _iso(now - timedelta(days=1, hours=2)), "account_id": None, "actor": "owner",
                 "source": "dashboard", "action": "user_invited",
                 "details": {"user_id": 3, "email": "cy@example.com", "role": "client"}},
                {"id": 5, "time": _iso(now - timedelta(days=1, hours=3)), "account_id": None,
                 "actor": "bob@example.com", "source": "dashboard", "action": "login_failed", "details": {}},
                {"id": 4, "time": _iso(now - timedelta(days=2)), "account_id": 1, "actor": "owner",
                 "source": "dashboard", "action": "api:set_mode", "details": {"args": {"mode": "auto"}, "ok": True}}]
        actions = str(params.get("action") or "")
        if actions:
            wanted = set(actions.split(","))
            rows = [r for r in rows if r["action"] in wanted]
        if params.get("actor"):
            rows = [r for r in rows if r["actor"] == params["actor"]]
        return rows

    def _errors(self, params: dict) -> list:
        return [] if self.empty else [{"id": 1, "time": _iso(self.now - timedelta(days=2)), "component": "mt5",
                                       "message": "IPC send failed", "details": {"call": "symbol_info_tick"}}]

    def _backtests(self, params: dict) -> list:
        return [] if self.empty else [{"id": 3, "name": "lab-2026-10-28", "strategy": "session_breakout",
                                       "config_version": 3, "start": "2025-10-16", "end": "2026-10-16"}]

    def _compare(self, path: str, params: dict) -> dict:
        return {"run": {}, "live": {"trades": 4, "win_rate": 0.75, "profit_factor": 5.78, "avg_r": 1.0},
                "backtest": {"trades": 12, "win_rate": 0.58, "profit_factor": 2.1, "avg_r": 0.87},
                "drift": [{"metric": "win_rate", "live": 0.75, "backtest": 0.58, "diff": 0.17, "tolerance": 0.1,
                           "drift": False, "note": "fewer than 20 live trades"},
                          {"metric": "avg_r", "live": 1.0, "backtest": 0.87, "diff": 0.13, "tolerance": 0.25,
                           "drift": False, "note": None}],
                "live_by_symbol": {"XAUUSD": {"trades": 1, "net_profit": 92.8}},
                "backtest_by_symbol": {"XAUUSD": {"trades": 12, "net_profit": 10.44}}}

    def _trade(self, path: str, params: dict) -> dict:
        t = next(r for r in demo_trades(self.now) if r["id"] == int(path.split("/")[2]))
        start = datetime.fromisoformat(t["open_time"]) - timedelta(hours=2)
        return {**t, "chart": _candles(start, 60, t["open_price"], (t["tp"] - t["sl"]) / 12),
                "signal": {"reason": "touched bullish block, rejection candle", "mode": "auto",
                           "status": "filled", "status_reason": f"ticket {t['position_ticket']}"},
                "orders": [{"action": "open", "retcode": 10009, "comment": "Request executed",
                            "price": t["open_price"], "time": t["open_time"]}]}

    def _config(self, path: str, params: dict) -> Any:
        name = path.split("/")[2]
        if path.endswith("/versions"):
            return [{"version": v, "created_at": _iso(self.now - timedelta(days=9 - v)), "created_by": "owner",
                     "comment": f"profile active; {name} settings" if v == 9 else "strategy lab"} for v in (9, 8, 7)]
        return self._cfg[name]

    def _active_configs(self) -> dict:
        """GET /configs/active: every config in one answer (administrators only, as the real route)."""
        if self.role != "admin":
            from dashboard.client import ApiError

            raise ApiError("403: administrator only", 403, "administrator only")
        return dict(self._cfg)

    def _activity(self, path: str, params: dict) -> list:
        return [] if self.empty else demo_activity(int(path.split("/")[3]), self.now)

    def _stats(self, params: dict) -> dict:
        """GET /stats; with `curve` the cumulative net result by close time, as the API builds it (FR-57)."""
        if self.empty:
            return {"trades": 0}
        out = demo_stats()
        if params.get("curve"):
            closed = sorted((t for t in demo_trades(self.now) if t.get("status") == "closed" and t.get("close_time")),
                            key=lambda t: t["close_time"])
            total, ys = 0.0, []
            for t in closed:
                total += sum(float(t.get(k) or 0) for k in ("profit", "commission", "swap"))
                ys.append(round(total, 2))
            out["curve"] = {"t": [t["close_time"] for t in closed], "y": ys}
        return out

    def get(self, path: str, **params: Any) -> Any:
        empty = self.empty
        self.got.append(path)
        exact = {
            "/me": lambda p: self.me(),
            "/admin/users": lambda p: [] if empty else demo_users(self.now),
            "/admin/accounts": lambda p: [] if empty else demo_accounts(self.now),
            "/admin/instruments": lambda p: demo_instruments([] if empty else None),
            "/status": self._status,
            "/scalping": lambda p: demo_scalping(enabled=not empty),
            "/lab": lambda p: [] if empty else demo_lab(),
            "/scorecards/drift": lambda p: [] if empty else demo_drift(),
            "/approvals": self._approvals,
            "/configs": lambda p: sorted(self._cfg),
            "/configs/active": lambda p: self._active_configs(),
            "/trades": self._trades,
            "/stats": self._stats,
            "/equity": self._equity,
            "/signals": self._signals,
            "/mode-changes": self._mode_changes,
            "/audit": self._audit,
            "/errors": self._errors,
            "/backtests": self._backtests,
        }
        if path in exact:
            return exact[path](params)
        if path.startswith("/commands/"):  # the late answer of a command the bot had not answered (FR-55)
            late = self.sim["late"].get(path.split("/")[2])
            return ({"status": "done", "data": {}, **late, "command_id": path.split("/")[2]} if late else
                    {"status": "pending", "command_id": path.split("/")[2], "online": bool(self.sim["online"])})
        for prefix, handler in (("/configs/", self._config), ("/trades/", self._trade),
                                ("/backtests/", self._compare), ("/admin/users/", self._activity)):
            if path.startswith(prefix):
                return handler(path, params)
        raise KeyError(path)

    def _refused(self, path: str) -> None:
        """`sim["fail"][path]`: the message of a refusal, or an ApiError to raise as it is (e.g. an ApiPending:
        the bot has not answered yet)."""
        if path in self.sim["fail"]:
            from dashboard.client import ApiError

            why = self.sim["fail"][path]
            raise why if isinstance(why, ApiError) else ApiError(why)

    def _confirm_first(self, path: str, body: dict) -> None:
        """The API's confirm rule (FR-55, api/routes/control.py): what adds risk or closes trades answers 428
        with the question unless the request says `confirmed`; only while the bot runs."""
        from bot import commands
        from dashboard.client import ApiError

        kind = {"/mode": "set_mode", "/stop": "stop", "/close-all": "close_all"}.get(path)
        if kind is None and path.startswith("/setups/") and path.endswith("/take"):
            kind = "execute_setup"  # taking a setup adds risk: the same rule (FR-56, api/routes/analysis.py)
        if kind is None or body.get("confirmed") or not self.sim["online"]:
            return
        if commands.needs_confirm(kind, body, self.sim["mode"]):
            q = commands.confirm_question(kind, body, {"mode": self.sim["mode"]})
            raise ApiError(f"428: {q}", 428, q)

    def _command(self, path: str, body: dict) -> dict | None:
        """The bot commands that change what the pages then show."""
        sim = self.sim
        if path == "/mode":
            sim["mode"] = body.get("mode", sim["mode"])
            return {"ok": True, "message": f"mode {sim['mode']}", "data": {"mode": sim["mode"]}}
        if path == "/stop":
            sim["mode"] = "off"
            closed = "closed 1/1 position(s)" if body.get("close_positions") else "open positions keep their SL/TP"
            return {"ok": True, "message": f"stopped; {closed}", "data": {"mode": "off"}}
        if path == "/close-all":
            return {"ok": True, "message": "closed 1/1 position(s)", "data": {"mode": sim["mode"]}}
        if path == "/switches":
            key = body["strategy"] + (f":{body['symbol']}" if body.get("symbol") else "")
            sim["switches"] = {**(sim["switches"] or {}), key: bool(body.get("enabled"))}
            return {"ok": True, "message": f"{key} {'on' if body.get('enabled') else 'off'}",
                    "data": {"mode": sim["mode"]}}
        if path.startswith("/signals/"):
            done = "order sent" if path.endswith("/approve") else "rejected"
            return {"ok": True, "message": done, "data": {"mode": sim["mode"]}}
        if path == "/analyze":  # the bot's reading of one pair (FR-56)
            sym = str(body.get("symbol", "")).upper()
            return {"ok": True, "message": f"{sym} analysed", "data": demo_analysis(sym, self.now)}
        if path.startswith("/setups/") and path.endswith("/take"):
            setup_id = path.split("/")[2]
            if sim["take"] is not None:  # what a test wants the bot to answer
                return {"data": {"setup_id": setup_id, "mode": sim["mode"]}, **sim["take"]}
            if sim["mode"] not in ("approve", "auto"):
                return {"ok": False, "message": f"mode is {sim['mode']}: switch to Approve or Auto first",
                        "data": {"code": "mode", "setup_id": setup_id, "mode": sim["mode"]}}
            return {"ok": True, "message": "SELL XAUUSD @ 4046.8 sl 4058.0 tp 4024.4: sent, 0.04 lots risking "
                                           "52.20 (0.5%)",
                    "data": {"code": "sent", "setup_id": setup_id, "signal_id": setup_id, "mode": sim["mode"]}}
        return None

    def post(self, path: str, json: dict | None = None) -> Any:
        self.posted.append((path, json))
        self._refused(path)
        self._confirm_first(path, json or {})
        if (answer := self._command(path, json or {})) is not None:
            return {**answer, "command_id": "d" * 32}
        if path.endswith("/validate"):
            return {"ok": True, "normalized": json.get("data", {}) if json else {}}
        if path == "/admin/users" or path.endswith("/reinvite"):
            email = (json or {}).get("email") or "cy@example.com"
            return {**demo_users(self.now)[2], "email": email, "invite_url": "https://bot.example.com/?invite=i_demo"}
        if path.startswith("/admin/users/") and path.endswith("/activate"):
            uid = int(path.split("/")[3])
            u = next(u for u in demo_users(self.now) if u["id"] == uid)
            if not u["accepted"]:
                return {**u, "status": "invited", "invite_url": "https://bot.example.com/?invite=i_demo"}
            return {**u, "status": "active", "accounts_activated": [2] if (json or {}).get("accounts") else []}
        if path.startswith("/admin/users/"):
            uid = int(path.split("/")[3])
            return next(u for u in demo_users(self.now) if u["id"] == uid)
        if path.startswith("/configs/"):  # a saved config: the next version
            return {"name": path.split("/")[2], "version": 11, "reload": dict(self.sim["reload"])}
        if path == "/scalping":
            body = json or {}
            options = demo_scalping()["options"]
            asked = (body.get("strategy", "scalp_reversion"), body.get("symbol", "XAUUSD"))
            this = next((o for o in options if (o["strategy"], o["symbol"]) == asked), options[0])
            return {**this, "enabled": bool(body.get("enabled")), "version": 3, "options": options,
                    "reload": dict(self.sim["reload"])}
        if path == "/me/telegram-code":
            return {"code": "t_demo123", "expires_at": _iso(self.now + timedelta(minutes=30)), "bot": "neketrader_bot",
                    "link": "https://t.me/neketrader_bot?start=t_demo123", "qr_svg": DEMO_QR}
        return {"ok": True, "message": f"demo: {path} not sent anywhere", "data": {}}

    def patch(self, path: str, json: dict | None = None) -> Any:
        self.posted.append((path, json))
        return {"ok": True}

    def delete(self, path: str) -> Any:
        self.posted.append((path, None))
        return {"ok": True}

    def put(self, path: str, json: dict | None = None) -> Any:
        self.posted.append((path, json))
        self._refused(path)
        if path == "/admin/instruments":
            body = json or {}
            risk = bool(body.get("caps") or body.get("deviations"))
            return {**demo_instruments(body.get("symbols") or []), "warnings": [], "risk_version": 11 if risk else 10,
                    "reload": dict(self.sim["reload"]) if risk else None}
        return {"ok": True}

    def get_bytes(self, path: str, **params: Any) -> bytes:
        return b"%PDF-1.4 demo"

    def login(self, username: str, password: str) -> dict:
        return {"mfa_token": "demo-mfa", "mfa_required": True, "enroll_required": False}

    def mfa(self, mfa_token: str, code: str) -> dict:
        return {"access_token": "demo", "token_type": "bearer"}

    def enroll_start(self, mfa_token: str) -> dict:
        return {"secret": "JBSWY3DPEHPK3PXP", "uri": "otpauth://totp/Neketrader:owner?secret=JBSWY3DPEHPK3PXP",
                "qr_svg": DEMO_QR}

    def enroll_confirm(self, mfa_token: str, code: str) -> dict:
        return {"access_token": "demo", "token_type": "bearer",
                "recovery_codes": [f"a1b2c-3d4e{i}" for i in range(10)]}

    def accept_invite(self, code: str, password: str) -> dict:
        return {"mfa_token": "demo-mfa", "mfa_required": False, "enroll_required": True, "email": "cy@example.com"}

    def invite_info(self, code: str) -> dict:
        if code != "i_demo":
            from dashboard.client import ApiError

            raise ApiError("400: this invite link is invalid or has expired: ask for a new one")
        return {"email": "cy@example.com", "name": "Cy", "expires_at": _iso(self.now + timedelta(days=6)),
                "first_time": True}
