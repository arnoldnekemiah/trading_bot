"""Backtest runs and the backtest-vs-live comparison with drift flags (FR-23)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request

from api.auth import current_user
from api.deps import repo
from bot.analytics.metrics import compare, summarize
from bot.analytics.scorecards import ai_scorecard_from_repo, drift_check
from bot.config import RiskConfig, load_risk_config
from db.repo import row_to_dict

router = APIRouter(dependencies=[Depends(current_user)])

HEADLINE = ("trades", "win_rate", "profit_factor", "expectancy", "avg_r", "net_profit", "max_drawdown_pct",
            "units")


def _headline(m: dict) -> dict:
    return {k: m.get(k) for k in HEADLINE}


@router.get("/backtests")
def list_runs(request: Request) -> list[dict]:
    return [row_to_dict(r, exclude=("config",)) for r in repo(request).backtest_runs()]


@router.get("/backtests/{run_id}/compare")
def compare_run(run_id: int, request: Request, kind: str = "live", config_version: int | None = None,
                since: datetime | None = None) -> dict:
    r = repo(request)
    run = r.get_backtest(run_id)
    if run is None:
        raise HTTPException(404, "backtest run not found")
    df = r.trades_frame(kind=kind, status="closed", start=since, limit=100_000)
    if len(df):  # compare like with like: only the engine(s) and symbols the run backtested
        strategies = [s for s in (run.strategy or "").split("+") if s and s != "none"]
        symbols = (run.symbols or {}).get("symbols") or []
        if strategies and "strategy" in df:
            df = df[df["strategy"].isin(strategies)]
        if symbols:
            df = df[df["symbol"].isin(symbols)]
    if config_version is not None and len(df):
        df = df[df["config_version"] == config_version]
    starting = r.first_equity_since(since or datetime(1970, 1, 1, tzinfo=UTC)) if kind == "live" else None
    live = summarize(df, starting)
    active = r.active_config("risk")
    risk = RiskConfig.model_validate(active[1]) if active else load_risk_config(request.app.state.settings.config_dir)
    return {"run": row_to_dict(run, exclude=("config",)), "live": _headline(live),
            "backtest": _headline(run.metrics), "drift": compare(live, run.metrics, risk.drift_tolerance),
            "live_by_symbol": live.get("by_symbol", {}), "backtest_by_symbol": run.metrics.get("by_symbol", {})}


def _risk(request: Request) -> RiskConfig:
    active = repo(request).active_config("risk")
    return RiskConfig.model_validate(active[1]) if active else load_risk_config(request.app.state.settings.config_dir)


@router.get("/scorecards/drift")
def drift(request: Request, days: int = 90) -> list[dict]:
    """FR-23: closed live/paper results per strategy/pair against that pair's newest backtest."""
    return drift_check(repo(request), _risk(request).drift_tolerance, datetime.now(UTC), days)


@router.get("/scorecards/ai")
def ai_scorecard(request: Request, days: int = 30) -> list[dict]:
    """FR-36: the AI scanner's ideas by symbol and grade, live and paper."""
    return ai_scorecard_from_repo(repo(request), datetime.now(UTC), days)
