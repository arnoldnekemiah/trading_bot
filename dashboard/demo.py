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
           "volume_profile": ["EURUSD", "GBPUSD", "XAUUSD"], "quiet_range": [], "scalp_reversion": ["XAUUSD"]}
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
        "risk_budget": {"daily_loss_used": 0.12, "drawdown_used": 0.04, "open_trades": 1, "max_open_trades": 4},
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
        "ai_limits": {"scalp_trades_per_day": 10},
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
            "by_year": {"2026": g(4, 3, 182.0, 1.0)}}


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
         "open_trades": 1, "pending_approvals": 0, "ai_symbols": None, "offered": None, "ai_pairs": None},
        {**base, "id": 2, "label": "Ann live", "user_id": 1, "user_email": "ann@example.com", "mt5_login": 81234567,
         "mt5_server": "Exness-MT5Real8", "status": "active", "risk_pct": 0.5, "password_on_file": True,
         "online": True, "mode": "approve", "equity": 5_120.40, "trade_mode": "real", "allow_live": True,
         "ai_auto": True, "pnl_today": -12.30, "pnl_pct": -0.24, "open_trades": 0, "pending_approvals": 1,
         "ai_symbols": ["USDJPY", "XAUUSD"], "offered": offered, "ai_pairs": ["XAUUSD", "USDJPY"]},
        {**base, "id": 3, "label": "Bob demo", "user_id": 2, "user_email": "bob@example.com", "mt5_login": 81239999,
         "mt5_server": "Exness-MT5Trial9", "status": "pending", "risk_pct": None, "password_on_file": True,
         "online": False, "heartbeat_age_s": None, "mode": "off", "equity": None, "ai_auto": False,
         "pnl_today": None, "pnl_pct": None, "open_trades": None, "pending_approvals": 0, "ai_symbols": None,
         "offered": offered, "ai_pairs": offered}]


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
                             "strategies": strategies[s], "ai_auto": s in ("XAUUSD", "USDJPY"),
                             "offered": s in offered} for s in strategies]}


def demo_lab() -> list[dict]:
    """GET /lab (FR-45): the lab's verdicts as the main lab gave them for a few live strategies and pairs."""
    def r(strategy, symbol, verdict, oos_trades, oos_sum_r, holdout_trades, holdout_sum_r):
        return {"strategy": strategy, "symbol": symbol, "verdict": verdict, "oos_trades": oos_trades,
                "oos_sum_r": oos_sum_r, "holdout_trades": holdout_trades, "holdout_sum_r": holdout_sum_r,
                "data_end": "2026-10-16T20:58:00+00:00", "report": "docs/research-report.md"}

    return [r("session_breakout", "XAUUSD", "holds up", 109, 5.75, 12, 10.44),
            r("order_block", "XAUUSD", "holds up", 56, 1.2, 13, 6.1),
            r("order_block", "USDJPY", "FAILED out of sample", 34, -3.35, 15, -4.1),
            r("volume_profile", "EURUSD", "FAILED the holdout", 37, 4.58, 20, -1.83),
            r("scalp_reversion", "XAUUSD", "FAILED out of sample", 438, -119.26, 163, 3.51)]


def demo_scalping(enabled: bool = True) -> dict:
    """GET /scalping (FR-43): scalping on Gold with a lab result, or switched off with none."""
    lab = {"strategy": "scalp_reversion", "symbol": "XAUUSD", "verdict": "FAILED the holdout", "oos_trades": 1840,
           "oos_win_rate": 0.49, "oos_pf_r": 1.04, "oos_avg_r": 0.02, "oos_sum_r": 36.8, "holdout_trades": 1310,
           "holdout_sum_r": -21.5, "trades_per_week": 25.2, "data_end": "2026-10-16T20:58:00+00:00",
           "report": "docs/research-report-scalp.md"} if enabled else None
    return {"strategy": "scalp_reversion", "symbol": "XAUUSD", "enabled": enabled, "version": 2 if enabled else 1,
            "switch": True, "timeframe": "M5",
            "params": {"confirm": "reentry", "tp": "rr", "rr": 1.0, "bb_period": 20, "bb_std": 2.0,
                       "max_hold_minutes": 90, "max_spread_stop_frac": 0.25, "trend_filter": "none",
                       "session": "07:00-17:00 UTC"},
            "today": 2 if enabled else 0, "per_day": 10,
            "decision": {"candle_utc": "2026-10-28 12:55", "reason": "no band extreme", "signal": False}
            if enabled else None, "lab": lab}


def demo_users(now: datetime = FIXED_NOW) -> list[dict]:
    return [
        {"id": 1, "email": "ann@example.com", "name": "Ann", "role": "client", "status": "active",
         "access_until": _iso(now + timedelta(days=60)), "created_at": _iso(now - timedelta(days=20)),
         "last_login_at": _iso(now - timedelta(hours=3)), "telegram_linked": True, "mfa": True,
         "invite_pending": False, "invite_expires_at": None, "accounts": 1},
        {"id": 2, "email": "bob@example.com", "name": None, "role": "client", "status": "active",
         "access_until": None, "created_at": _iso(now - timedelta(days=2)), "last_login_at": None,
         "telegram_linked": False, "mfa": True, "invite_pending": False, "invite_expires_at": None, "accounts": 1},
        {"id": 3, "email": "cy@example.com", "name": "Cy", "role": "client", "status": "invited",
         "access_until": None, "created_at": _iso(now - timedelta(hours=5)), "last_login_at": None,
         "telegram_linked": False, "mfa": False, "invite_pending": True,
         "invite_expires_at": _iso(now + timedelta(days=6)), "accounts": 0}]


DEMO_QR = ('<svg xmlns="http://www.w3.org/2000/svg" width="60" height="60"><rect width="60" height="60" '
           'fill="#fff"/><rect x="10" y="10" width="40" height="40" fill="#111"/></svg>')


class DemoApi:
    """The dashboard's Api with canned answers (same method names, same response shapes). `role="client"` answers
    as the client Ann (account 2)."""

    base, token = "demo", "demo"

    def __init__(self, empty: bool = False, now: datetime = FIXED_NOW, role: str = "admin"):
        self.empty, self.now, self.role = empty, now, role
        self.base = "demo-empty" if empty else "demo"  # page caches are keyed by (base, token, account)
        self.account = None
        self.posted: list[tuple[str, dict | None]] = []
        self._cfg = _configs()

    def me(self) -> dict:
        accts = [] if self.empty else demo_accounts(self.now)
        if self.role == "admin":
            return {"name": "owner", "role": "admin", "user_id": None, "accounts": accts, "telegram_linked": True,
                    "telegram_bot": None, "access_until": None, "risk_ceiling_pct": 1.0,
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

    def get(self, path: str, **params: Any) -> Any:  # noqa: C901 - one switch over the API paths
        now = self.now
        if path == "/me":
            return self.me()
        if path == "/admin/users":
            return [] if self.empty else demo_users(now)
        if path == "/admin/accounts":
            return [] if self.empty else demo_accounts(now)
        if path == "/admin/instruments":
            return demo_instruments([] if self.empty else None)
        if path == "/status":
            state = {} if self.empty else demo_state(now)
            if state and self.role == "client":  # Ann's executor: limited to the client instruments
                state["instruments"] = {"offered": list(CLIENT_INSTRUMENTS), "ai": ["XAUUSD", "USDJPY"]}
                for q in state["quotes"].values():
                    q["max_spread"] = 300.0
            return {"online": not self.empty, "heartbeat_age_s": None if self.empty else 1.4, "heartbeat": None,
                    "state": state, "mode": "off" if self.empty else "auto",
                    "ai_scan": None if self.empty else {
                        "at": _iso(now.replace(minute=2)),
                        "results": {"XAUUSD": "traded: order sent (ticket 9006)",
                                    "EURUSD": "no trade: price mid-range, no level within reach",
                                    "GBPUSD": "skipped: a bot position is open on it",
                                    "USDJPY": "skipped: already traded today (one trade per instrument per day)"}}}
        if path == "/scalping":
            return demo_scalping(enabled=not self.empty)
        if path == "/lab":
            return [] if self.empty else demo_lab()
        if path == "/approvals":
            if self.empty:
                return []
            return [{"signal_id": "sigA", "symbol": "XAUUSD", "side": "sell", "volume": 0.04, "entry": 4046.8,
                     "sl": 4058.1, "tp": 4024.2, "strategy": "order_block", "reason": "touched bearish block "
                     "4049-4056, rejection candle", "risk": "risk 0.5% = 52.20 USD", "expires_ts": time.time() + 240}]
        if path == "/configs":
            return sorted(self._cfg)
        if path.startswith("/configs/") and path.endswith("/versions"):
            name = path.split("/")[2]
            return [{"version": v, "created_at": _iso(now - timedelta(days=9 - v)), "created_by": "owner",
                     "comment": f"profile active; {name} settings" if v == 9 else "strategy lab"} for v in (9, 8, 7)]
        if path.startswith("/configs/"):
            return self._cfg[path.split("/")[2]]
        if path in ("/scorecards/ai", "/ai-scorecard"):
            return [] if self.empty else [
                {"kind": "live", "symbol": "XAUUSD", "grade": "moderate", "trades": 6, "win_rate": 0.5, "avg_r": 0.21,
                 "total_r": 1.26},
                {"kind": "paper", "symbol": "EURUSD", "grade": "strong", "trades": 9, "win_rate": 0.333,
                 "avg_r": -0.18, "total_r": -1.62}]
        if path == "/trades":
            rows = [] if self.empty else demo_trades(now)
            if params.get("symbol"):
                rows = [r for r in rows if r["symbol"] == params["symbol"]]
            if params.get("status"):
                rows = [r for r in rows if r["status"] == params["status"]]
            if params.get("start"):
                rows = [r for r in rows if r["open_time"] >= str(params["start"])[:19]]
            return rows
        if path.startswith("/trades/"):
            t = next(r for r in demo_trades(now) if r["id"] == int(path.split("/")[2]))
            start = datetime.fromisoformat(t["open_time"]) - timedelta(hours=2)
            return {**t, "chart": _candles(start, 60, t["open_price"], (t["tp"] - t["sl"]) / 12),
                    "signal": {"reason": "touched bullish block, rejection candle", "mode": "auto",
                               "status": "filled", "status_reason": f"ticket {t['position_ticket']}"},
                    "orders": [{"action": "open", "retcode": 10009, "comment": "Request executed",
                                "price": t["open_price"], "time": t["open_time"]}]}
        if path == "/stats":
            return {"trades": 0} if self.empty else demo_stats()
        if path == "/equity":
            if self.empty:
                return []
            return [{"time": _iso(now - timedelta(hours=6 * (40 - i))), "equity": 10_255.68 + 4.6 * i
                     + 18 * math.sin(i / 3)} for i in range(41)]
        if path == "/signals":
            if self.empty:
                return []
            st = ["filled", "blocked", "paper", "pending", "expired", "rejected", "failed", "approved"]
            return [{"id": f"s{i}", "created_at": _iso(now - timedelta(minutes=37 * i)), "strategy": "order_block",
                     "symbol": ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY"][i % 4], "side": "buy" if i % 2 else "sell",
                     "entry": 1.1 + i / 1000, "sl": 1.09, "tp": 1.12, "mode": "auto", "status": s,
                     "status_reason": {"blocked": "spread 350 pts > max 300", "failed": "retcode 10018 market closed"}
                     .get(s, "ok"), "decided_by": "bot"} for i, s in enumerate(st * 2)]
        if path == "/mode-changes":
            return [] if self.empty else [
                {"time": _iso(now - timedelta(hours=3)), "from_mode": "approve", "to_mode": "auto",
                 "actor": "telegram:owner", "source": "telegram", "reason": "telegram command"},
                {"time": _iso(now - timedelta(days=2)), "from_mode": "auto", "to_mode": "off", "actor": "system",
                 "source": "bot", "reason": "engine error: symbol_info_tick returned None: IPC send failed"}]
        if path == "/audit":
            if params.get("action") == "config_profile" and not self.empty:
                return [{"time": _iso(now - timedelta(hours=2, minutes=50)), "actor": "owner", "source": "cli",
                         "action": "config_profile", "details": {"profile": "active"}}]
            if params.get("action") == "mode_change_refused" and not self.empty:
                return [{"time": _iso(now - timedelta(days=1)), "actor": "owner", "source": "telegram",
                         "action": "mode_change_refused", "details": {"to": "approve", "why": "Algo Trading is off"}}]
            return []
        if path == "/errors":
            return [] if self.empty else [{"id": 1, "time": _iso(now - timedelta(days=2)), "component": "mt5",
                                           "message": "IPC send failed", "details": {"call": "symbol_info_tick"}}]
        if path == "/backtests":
            return [] if self.empty else [{"id": 3, "name": "lab-2026-10-28", "strategy": "session_breakout",
                                           "config_version": 3, "start": "2025-10-16", "end": "2026-10-16"}]
        if path.startswith("/backtests/"):
            return {"run": {}, "live": {"trades": 4, "win_rate": 0.75, "profit_factor": 5.78, "avg_r": 1.0},
                    "backtest": {"trades": 12, "win_rate": 0.58, "profit_factor": 2.1, "avg_r": 0.87},
                    "drift": [{"metric": "win_rate", "live": 0.75, "backtest": 0.58, "diff": 0.17, "tolerance": 0.1,
                               "drift": False, "note": "fewer than 20 live trades"},
                              {"metric": "avg_r", "live": 1.0, "backtest": 0.87, "diff": 0.13, "tolerance": 0.25,
                               "drift": False, "note": None}],
                    "live_by_symbol": {"XAUUSD": {"trades": 1, "net_profit": 92.8}},
                    "backtest_by_symbol": {"XAUUSD": {"trades": 12, "net_profit": 10.44}}}
        raise KeyError(path)

    def post(self, path: str, json: dict | None = None) -> Any:
        self.posted.append((path, json))
        if path.endswith("/validate"):
            return {"ok": True, "normalized": json.get("data", {}) if json else {}}
        if path == "/admin/users" or path.endswith("/reinvite"):
            email = (json or {}).get("email") or "cy@example.com"
            return {**demo_users(self.now)[2], "email": email, "invite_url": "https://bot.example.com/?invite=i_demo"}
        if path.startswith("/configs/"):  # a saved config: the next version
            return {"name": path.split("/")[2], "version": 11, "reload": None}
        if path == "/scalping":
            return {**demo_scalping(enabled=bool((json or {}).get("enabled"))), "version": 3, "reload": None}
        if path == "/me/telegram-code":
            return {"code": "t_demo123", "expires_at": _iso(self.now + timedelta(minutes=30)), "bot": "neketrader_bot",
                    "link": "https://t.me/neketrader_bot?start=t_demo123", "qr_svg": DEMO_QR}
        return {"ok": True, "message": f"demo: {path} not sent anywhere", "data": {}}

    def patch(self, path: str, json: dict | None = None) -> Any:
        self.posted.append((path, json))
        return {"ok": True}

    def put(self, path: str, json: dict | None = None) -> Any:
        self.posted.append((path, json))
        if path == "/admin/instruments":
            return {**demo_instruments((json or {}).get("symbols") or []), "warnings": []}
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
