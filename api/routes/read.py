"""Read endpoints (FR-16): status, positions, signals, trades, stats, equity, approvals, logs."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request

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
            "state": b.read_state(), "mode": b.read_mode().value}


@router.get("/positions")
def get_positions(request: Request) -> list[dict]:
    return (bus(request).read_state() or {}).get("positions", [])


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
