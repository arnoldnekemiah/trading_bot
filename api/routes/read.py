"""Read endpoints (FR-16): status, positions, signals, trades, stats, equity, approvals, logs.

Each reads one account (`?account=<id>`, api/access.py): clients their own, admins any (default account 1). The
audit log and errors are admin-only and cover every account unless one is given."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from api.access import Scope, scope_for, scoped
from api.auth import Principal, require_admin
from bot import commands
from bot.analytics.metrics import summarize
from db.repo import row_to_dict

router = APIRouter()


@router.get("/status")
def get_status(request: Request, sc: Scope = Depends(scoped)) -> dict:
    """`state` is the bot's last published state and stays in Redis when the bot stops, so the answer says how old
    it is (`state_age_s`) and whether to trust it (`stale`: the bot is offline, or its state is older than
    `stale_after_s`): a dashboard must not show a dead bot's quotes, positions and mode as current (FR-54).
    `resume` (FR-56): the mode a restarted bot may be resumed to, by the one rule Telegram also uses
    (bot.commands.resume_offer); only while the bot runs. The actor in `state.off_reason` is shown as every other
    actor is (the administrator's login becomes "Administrator": clients read this too)."""
    b = sc.bus
    age = b.heartbeat_age()
    stale = request.app.state.settings.heartbeat_stale_s
    online = age is not None and age <= stale
    state = b.read_state()
    now = datetime.now(UTC).timestamp()
    try:
        state_age = max(0.0, now - float(state["ts"])) if state else None
    except (KeyError, TypeError, ValueError):
        state_age = None
    resume = commands.resume_offer(state, b.owner_choice(), now) if online else None
    if state and state.get("off_reason"):
        state = {**state, "off_reason": shown_off_reason(request, state["off_reason"])}
    return {"online": online, "heartbeat_age_s": age, "heartbeat": b.heartbeat(),
            "state": state, "mode": b.read_mode().value, "ai_scan": b.read_ai_scan(),
            "account_id": sc.account_id, "state_age_s": state_age, "stale_after_s": stale,
            "stale": not online or (state_age is not None and state_age > stale), "resume": resume}


@router.get("/positions")
def get_positions(sc: Scope = Depends(scoped)) -> list[dict]:
    return (sc.bus.read_state() or {}).get("positions", [])


@router.get("/calendar")
def get_calendar(hours: float = Query(48, gt=0, le=168), sc: Scope = Depends(scoped)) -> dict:
    """Economic events the bot published in its state (FR-34): the next `hours`, with the news-guard settings."""
    state = sc.bus.read_state() or {}
    cut = datetime.now(UTC) + timedelta(hours=hours)
    events = [e for e in state.get("calendar") or [] if datetime.fromisoformat(e["time"]) <= cut]
    return {"events": events, "news_guard": state.get("news_guard"),
            "symbols": sorted(set(state.get("enabled_symbols") or []) | set(state.get("watchlist") or []))}


@router.get("/approvals")
def get_approvals(sc: Scope = Depends(scoped)) -> list[dict]:
    return sc.bus.pending_approvals()


def _shown(request: Request, actor):
    """An actor as the dashboard shows it: the administrator's login becomes "Administrator" (clients never see the
    administrator's login name)."""
    if actor is None:
        return None
    base = actor.split(":", 1)[1] if actor.startswith("telegram:") else actor
    return "Administrator" if base in ("owner", request.app.state.settings.owner_username) else actor


def shown_off_reason(request: Request, why: dict | None) -> dict | None:
    """The bot's `off_reason` with its actors as the dashboard shows them (also the one before a restart)."""
    if not why:
        return None
    out = {**why, "by": _shown(request, why.get("by"))}
    before = why.get("before_restart")
    if before:
        out["before_restart"] = {**before, "by": _shown(request, before.get("by"))}
    return out


@router.get("/signals")
def get_signals(request: Request, status: str | None = None, symbol: str | None = None,
                limit: int = Query(200, le=2000), sc: Scope = Depends(scoped)) -> list[dict]:
    return [{**d, "decided_by": _shown(request, d.get("decided_by"))}
            for d in (row_to_dict(r) for r in sc.repo.signals(limit, status, symbol))]


@router.get("/trades")
def get_trades(kind: str | None = None, symbol: str | None = None, status: str | None = None,
               start: datetime | None = None, end: datetime | None = None,
               limit: int = Query(500, le=20000), sc: Scope = Depends(scoped)) -> list[dict]:
    rows = sc.repo.trades(kind, symbol, status, start, end, limit, with_chart=False)  # the list never shows it
    return [row_to_dict(r, exclude=("chart",)) for r in rows]


@router.get("/trades/{trade_id}")
def get_trade(trade_id: int, sc: Scope = Depends(scoped)) -> dict:
    row = sc.repo.get_trade(trade_id)
    if row is None:
        raise HTTPException(404, "trade not found")
    out = row_to_dict(row)
    sig = sc.repo.get_signal(row.signal_id) if row.signal_id else None
    out["signal"] = row_to_dict(sig) if sig else None
    out["orders"] = [row_to_dict(o) for o in sc.repo.orders(row.signal_id)] if row.signal_id else []
    return out


CURVE_POINTS = 1000  # the most points of a result curve: more closed trades than this are thinned evenly


def result_curve(df, kind: str, max_points: int = CURVE_POINTS) -> dict:
    """The cumulative result of closed trades by close time, for a chart: {"t": [ISO times], "y": [values]}.
    Live: the bot's own net result (profit + commission + swap) in the account currency; paper: cumulative R.
    Every trade is in the sum; only the POINTS are thinned above `max_points` (the first and last always kept),
    so the curve ends on the true total."""
    if df is None or not len(df) or "close_time" not in df:
        return {"t": [], "y": []}
    d = df[df["close_time"].notna()].sort_values("close_time")
    if kind == "live":
        y = d.reindex(columns=["profit", "commission", "swap"]).astype(float).fillna(0).sum(axis=1).cumsum().round(2)
    else:
        y = d["r_multiple"].astype(float).fillna(0).cumsum()
    t = [v.isoformat() for v in d["close_time"]]
    y = [float(v) for v in y]
    if len(y) > max_points:
        keep = sorted({round(i * (len(y) - 1) / (max_points - 1)) for i in range(max_points)})
        t, y = [t[i] for i in keep], [y[i] for i in keep]
    return {"t": t, "y": y}


@router.get("/stats")
def get_stats(kind: str = "live", symbol: str | None = None, start: datetime | None = None,
              end: datetime | None = None, curve: bool = False, sc: Scope = Depends(scoped)) -> dict:
    """The period's statistics. `curve=1` adds `curve`, the cumulative result by close time (result_curve), from
    the same trades: the Analytics page draws it from this one answer instead of a second request for up to
    20,000 trade rows (FR-57)."""
    r = sc.repo
    df = r.trades_frame(kind=kind, symbol=symbol, status="closed", start=start, end=end, limit=100_000)
    starting = r.first_equity_since(start or datetime(1970, 1, 1, tzinfo=UTC)) if kind == "live" else None
    out = summarize(df, starting)
    if curve:
        out["curve"] = result_curve(df, kind)
    return out


@router.get("/equity")
def get_equity(start: datetime | None = None, end: datetime | None = None,
               sc: Scope = Depends(scoped)) -> list[dict]:
    df = sc.repo.equity(start, end)
    return df.to_dict("records") if len(df) else []


@router.get("/mode-changes")
def get_mode_changes(request: Request, limit: int = 100, sc: Scope = Depends(scoped)) -> list[dict]:
    return [{**d, "actor": _shown(request, d.get("actor"))}
            for d in (row_to_dict(r) for r in sc.repo.mode_changes(limit))]


def _admin_view(request: Request, p: Principal, account: int | None):
    """Every account's rows, or one account's when given (admins only)."""
    return request.app.state.repo if account is None else scope_for(request, p, account).repo


@router.get("/audit")
def get_audit(request: Request, limit: int = Query(200, ge=1, le=2000), action: str | None = None,
              account: int | None = None, actor: str | None = None,
              p: Principal = Depends(require_admin)) -> list[dict]:
    """Audit rows newest first. `action`: one action or a comma-separated list (FR-51 audit page groups);
    `actor`: one actor."""
    actions = [a.strip() for a in action.split(",") if a.strip()] if action and "," in action else action
    return [row_to_dict(r) for r in _admin_view(request, p, account).audit_log(limit, actions, actor)]


@router.get("/errors")
def get_errors(request: Request, limit: int = 100, account: int | None = None,
               p: Principal = Depends(require_admin)) -> list[dict]:
    return [row_to_dict(r) for r in _admin_view(request, p, account).errors(limit)]


@router.get("/reports/performance.pdf")
def performance_pdf(days: int = Query(7, ge=1, le=365), start: datetime | None = None,
                    end: datetime | None = None, sc: Scope = Depends(scoped)) -> Response:
    """Performance PDF (live + paper trades, equity, breakdowns, signals) for a period (default last 7 days)."""
    from bot.reporting.live import period_report

    end = end or datetime.now(UTC)
    start = start or end - timedelta(days=days)
    pdf = period_report(sc.repo, start, end, "Performance report")
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="performance_{end:%Y%m%d_%H%M}.pdf"'})
