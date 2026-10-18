"""Reconciler (FR-6, NFR-2): every loop, compare MT5 positions with the bot's open trades in the database.

- trade open in DB but gone at the broker (SL/TP hit, closed manually, stop-out) -> close it from deal history;
- position with one of our magic numbers but no DB trade -> unexplained (the engine falls back to Off);
- SL/TP changed at the broker (e.g. by hand) -> DB updated and reported;
- positions with other magic numbers are manual trades: reported, never touched.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from loguru import logger

from bot.domain import DealEntry, DealReason, Position, Side
from bot.fills import r_multiple
from bot.market import chart_payload
from bot.mt5_client import MT5Client

REASONS = {DealReason.SL: "sl", DealReason.TP: "tp", DealReason.STOP_OUT: "stop_out", DealReason.CLIENT: "manual",
           DealReason.EXPERT: "expert", DealReason.OTHER: "unknown"}


@dataclass
class ReconcileReport:
    matched: int = 0
    closed: list[dict] = field(default_factory=list)
    unexplained: list[Position] = field(default_factory=list)
    manual: list[Position] = field(default_factory=list)
    stops_changed: list[dict] = field(default_factory=list)
    awaiting_history: list[int] = field(default_factory=list)

    def summary(self) -> str:
        return (f"{self.matched} open trade(s) matched, {len(self.closed)} closed at broker, "
                f"{len(self.unexplained)} unexplained, {len(self.manual)} manual position(s)")


class Reconciler:
    def __init__(self, client: MT5Client, repo, magics: set[int]):
        self.client, self.repo, self.magics = client, repo, magics
        self.pending_reasons: dict[int, str] = {}  # ticket -> reason for closes the bot itself sent

    def finalize(self, trade, now: datetime, reason: str | None = None) -> dict | None:
        """Close a DB trade from MT5 deal history. None if the broker has no exit deal (yet)."""
        deals = self.client.deals(trade.open_time - timedelta(days=2), now, position=trade.position_ticket)
        outs = [d for d in deals if d.entry in (DealEntry.OUT, DealEntry.OUT_BY, DealEntry.INOUT)]
        if not outs:
            return None
        vol = sum(d.volume for d in outs)
        price = sum(d.price * d.volume for d in outs) / vol
        close_time = max(d.time for d in outs)
        reason = reason or self.pending_reasons.pop(trade.position_ticket, None) or REASONS[outs[-1].reason]
        side = Side(trade.side)
        info = {
            "close_time": close_time, "close_price": round(price, 6), "close_reason": reason,
            "profit": round(sum(d.profit for d in deals), 2), "commission": round(sum(d.commission for d in deals), 2),
            "swap": round(sum(d.swap for d in deals), 2),
            "r_multiple": round(r_multiple(side, trade.open_price, price, trade.initial_sl), 3),
        }
        self.repo.close_trade(trade.id, chart=chart_payload(self.client, trade.symbol, trade.open_time, close_time),
                              **info)
        return {"trade_id": trade.id, "signal_id": trade.signal_id, "symbol": trade.symbol, "side": trade.side,
                "ticket": trade.position_ticket, **info}

    def run(self, now: datetime) -> ReconcileReport:
        rep = ReconcileReport()
        positions = self.client.positions()
        ours = [p for p in positions if p.magic in self.magics]
        rep.manual = [p for p in positions if p.magic not in self.magics]
        db_open = self.repo.open_trades("live")
        by_ticket = {t.position_ticket: t for t in db_open}

        for p in ours:
            t = by_ticket.get(p.ticket)
            if t is None:
                rep.unexplained.append(p)
                continue
            rep.matched += 1
            if abs((p.sl or 0) - (t.sl or 0)) > 1e-9 or abs((p.tp or 0) - (t.tp or 0)) > 1e-9:
                self.repo.update_trade(t.id, sl=p.sl, tp=p.tp)
                rep.stops_changed.append({"trade_id": t.id, "sl": p.sl, "tp": p.tp})

        live = {p.ticket for p in ours}
        for t in db_open:
            if t.position_ticket in live:
                continue
            info = self.finalize(t, now)
            if info:
                rep.closed.append(info)
            else:
                rep.awaiting_history.append(t.position_ticket)
                logger.warning("trade {} (ticket {}) gone at broker but no exit deal yet", t.id, t.position_ticket)
        return rep
