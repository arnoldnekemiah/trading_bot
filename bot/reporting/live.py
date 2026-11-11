"""Performance PDF for a period from the database: the bot's live trades (money) and Watch-mode paper trades (R)."""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from bot.reporting.pdf import PdfReport, add_performance


def period_report(repo, start: datetime, end: datetime, title: str, subtitle: str = "",
                  notes: list[str] | None = None, by: str = "open") -> bytes:
    """`by`: "open" takes the trades opened in [start, end] (as before); "close" takes the trades CLOSED in
    [start, end), which is what a daily report needs: each closed trade in exactly one day's report."""
    rep = PdfReport(title, subtitle or f"{start:%Y-%m-%d %H:%M} -> {end:%Y-%m-%d %H:%M} UTC")
    if notes:
        rep.bullets(notes)
    window = {"closed_start": start, "closed_end": end} if by == "close" else {"start": start, "end": end}
    live = repo.trades_frame(kind="live", status="closed", limit=100_000, **window)
    paper = repo.trades_frame(kind="paper", status="closed", limit=100_000, **window)
    # no account equity curve: it moves with deposits, withdrawals and manual trades; the curve is the bot's own result
    starting = repo.first_equity_since(start)
    add_performance(rep, live, starting, None, heading="Live trades (the bot's own)")
    rep.page_break()
    add_performance(rep, paper, None, None, heading="Paper trades (Watch mode, measured in R)")
    sig = repo.signals(limit=5000)
    sig = [s for s in sig if start <= s.created_at <= end]
    if sig:
        rep.page_break()
        rep.heading("Signals in the period")
        counts: dict[tuple[str, str], int] = {}
        for s in sig:
            counts[(s.strategy, s.status)] = counts.get((s.strategy, s.status), 0) + 1
        rep.table([{"strategy": k[0], "status": k[1], "signals": v} for k, v in sorted(counts.items())])
        rep.table([{"time": s.created_at, "symbol": s.symbol, "strategy": s.strategy, "side": s.side,
                    "status": s.status, "why": (s.status_reason or "")[:60]} for s in sig[:40]])
    return rep.build()


def trade_report(repo, trade_id: int) -> bytes:
    """One closed trade (details + chart) followed by the running live performance to date."""
    from bot.reporting.charts import setup_figure

    t = repo.get_trade(trade_id)
    if t is None:
        raise ValueError(f"trade {trade_id} not found")
    net = (t.profit or 0) + (t.commission or 0) + (t.swap or 0)
    rep = PdfReport(f"Trade report #{t.id}: {t.side.upper()} {t.symbol}",
                    f"{t.strategy} - {t.close_reason or 'open'} - {net:+.2f} ({(t.r_multiple or 0):+.2f}R)")
    sig = repo.get_signal(t.signal_id) if t.signal_id else None
    rep.kv({"strategy": t.strategy, "config version": t.config_version, "symbol": t.symbol, "side": t.side,
            "volume (lots)": t.volume, "opened (UTC)": t.open_time, "entry": t.open_price,
            "requested entry": t.requested_price, "slippage (points)": t.slippage_points,
            "spread at entry (points)": t.spread_at_entry, "stop loss": t.initial_sl, "take profit": t.tp,
            "closed (UTC)": t.close_time, "exit": t.close_price, "close reason": t.close_reason,
            "exit slippage (points)": t.exit_slippage_points, "send-to-fill (ms)": t.latency_ms,
            "order attempts": t.attempts, "best point (R)": t.mfe_r, "worst point (R)": t.mae_r,
            "result (R)": t.r_multiple, "profit": t.profit, "commission": t.commission, "swap": t.swap,
            "net": net, "approved by": sig.decided_by if sig else None})
    if sig is not None:
        rep.para(f"Why the bot took it: {sig.reason}")
    if t.chart:
        rep.chart(setup_figure(t.chart, f"{t.symbol} {t.chart.get('timeframe', '')}", side=t.side,
                               entry=t.open_price, sl=t.initial_sl, tp=t.tp, exit_price=t.close_price,
                               entry_time=t.open_time.isoformat(),
                               exit_time=t.close_time.isoformat() if t.close_time else None))
    rep.page_break()
    live = repo.trades_frame(kind="live", status="closed", limit=100_000)
    first = live["open_time"].min() if len(live) else None
    starting = repo.first_equity_since(pd.Timestamp(first).to_pydatetime()) if first is not None else None
    add_performance(rep, live, starting, None, heading="Your progress: all the bot's live trades to date")
    return rep.build()
