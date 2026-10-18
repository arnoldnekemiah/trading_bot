"""Monte Carlo on a trade list (PRD "Validation"): reshuffle order -> drawdown distribution;
bootstrap with replacement -> return / profit-factor distribution."""

from __future__ import annotations

import numpy as np


def _max_dd_pct(equity: np.ndarray) -> np.ndarray:
    peak = np.maximum.accumulate(equity, axis=1)
    return ((peak - equity) / peak).max(axis=1) * 100


def monte_carlo(net_pnl: np.ndarray | list[float], starting_equity: float, n: int = 5000, seed: int = 1) -> dict:
    pnl = np.asarray(net_pnl, dtype=float)
    if pnl.size == 0:
        return {"trades": 0}
    rng = np.random.default_rng(seed)

    shuffled = np.array([rng.permutation(pnl) for _ in range(n)])
    eq = starting_equity + np.cumsum(shuffled, axis=1)
    eq = np.concatenate([np.full((n, 1), starting_equity), eq], axis=1)
    dd = _max_dd_pct(eq)

    boot = rng.choice(pnl, size=(n, pnl.size), replace=True)
    ret = boot.sum(axis=1) / starting_equity * 100
    gp = np.where(boot > 0, boot, 0).sum(axis=1)
    gl = -np.where(boot < 0, boot, 0).sum(axis=1)
    pf = np.divide(gp, gl, out=np.full(n, np.nan), where=gl > 0)

    def pct(a: np.ndarray, q: float) -> float:
        return round(float(np.nanpercentile(a, q)), 3)

    return {
        "trades": int(pnl.size),
        "runs": n,
        "max_dd_pct_p50": pct(dd, 50),
        "max_dd_pct_p95": pct(dd, 95),
        "max_dd_pct_p99": pct(dd, 99),
        "return_pct_p05": pct(ret, 5),
        "return_pct_p50": pct(ret, 50),
        "profit_factor_p05": pct(pf, 5),
        "profit_factor_p50": pct(pf, 50),
        "prob_loss": round(float((ret < 0).mean()), 4),
    }
