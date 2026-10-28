"""Read endpoints (FR-16): status, positions, signals, trades, stats, equity, approvals, logs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from api.auth import current_user
from api.deps import bus, repo
from bot.analytics.metrics import summarize
from db.repo import row_to_dict

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/status")
def get_status(request: Request) -> dict:
    b = bus(request)
    age = b.heartbeat_age()
    stale = request.app.state.settings.heartbeat_stale_s
    return {"online": age is not None and age <= stale, "heartbeat_age_s": age, "heartbeat": b.heartbeat(),
            "state": b.read_state(), "mode": b.read_mode().value, "ai_scan": b.read_ai_scan()}


@router.get("/positions")
def get_positions(request: Request) -> list[dict]:
    return (bus(request).read_state() or {}).get("positions", [])


@router.get("/calendar")
def get_calendar(request: Request, hours: float = Query(48, gt=0, le=168)) -> dict:
    """Economic events the bot published in its state (FR-34): the next `hours`, with the news-guard settings."""
    state = bus(request).read_state() or {}
    cut = datetime.now(UTC) + timedelta(hours=hours)
    events = [e for e in state.get("calendar") or [] if datetime.fromisoformat(e["time"]) <= cut]
    return {"events": events, "news_guard": state.get("news_guard"),
            "symbols": sorted(set(state.get("enabled_symbols") or []) | set(state.get("watchlist") or []))}


@router.get("/approvals")
def get_approvals(request: Request) -> list[dict]:
    return bus(request).pending_approvals()


@router.get("/signals")
def get_signals(request: Request, status: str | None = None, symbol: str | None = None,
                limit: int = Query(200, le=2000)) -> list[dict]:
    return [row_to_dict(r) for r in repo(request).signals(limit, status, symbol)]


@router.get("/trades")
def get_trades(request: Request, kind: str | None = None, symbol: str | None = None, status: str | None = None,
               start: datetime | None = None, end: datetime | None = None,
               limit: int = Query(500, le=20000)) -> list[dict]:
    rows = repo(request).trades(kind, symbol, status, start, end, limit)
    return [row_to_dict(r, exclude=("chart",)) for r in rows]


@router.get("/trades/{trade_id}")
def get_trade(request: Request, trade_id: int) -> dict:
    row = repo(request).get_trade(trade_id)
    if row is None:
        raise HTTPException(404, "trade not found")
    out = row_to_dict(row)
    sig = repo(request).get_signal(row.signal_id) if row.signal_id else None
    out["signal"] = row_to_dict(sig) if sig else None
    out["orders"] = [row_to_dict(o) for o in repo(request).orders(row.signal_id)] if row.signal_id else []
    return out


@router.get("/stats")
def get_stats(request: Request, kind: str = "live", symbol: str | None = None, start: datetime | None = None,
              end: datetime | None = None) -> dict:
    r = repo(request)
    df = r.trades_frame(kind=kind, symbol=symbol, status="closed", start=start, end=end, limit=100_000)
    starting = r.first_equity_since(start or datetime(1970, 1, 1, tzinfo=UTC)) if kind == "live" else None
    return summarize(df, starting)


@router.get("/equity")
def get_equity(request: Request, start: datetime | None = None, end: datetime | None = None) -> list[dict]:
    df = repo(request).equity(start, end)
    return df.to_dict("records") if len(df) else []


@router.get("/mode-changes")
def get_mode_changes(request: Request, limit: int = 100) -> list[dict]:
    return [row_to_dict(r) for r in repo(request).mode_changes(limit)]


@router.get("/audit")
def get_audit(request: Request, limit: int = 200, action: str | None = None) -> list[dict]:
    return [row_to_dict(r) for r in repo(request).audit_log(limit, action)]


@router.get("/errors")
def get_errors(request: Request, limit: int = 100) -> list[dict]:
    return [row_to_dict(r) for r in repo(request).errors(limit)]


@router.get("/reports/performance.pdf")
def performance_pdf(request: Request, days: int = Query(7, ge=1, le=365), start: datetime | None = None,
                    end: datetime | None = None) -> Response:
    """Performance PDF (live + paper trades, equity, breakdowns, signals) for a period (default last 7 days)."""
    from bot.reporting.live import period_report

    end = end or datetime.now(UTC)
    start = start or end - timedelta(days=days)
    pdf = period_report(repo(request), start, end, "Performance report")
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="performance_{end:%Y%m%d_%H%M}.pdf"'})
