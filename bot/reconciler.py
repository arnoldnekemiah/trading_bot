"""Reconciler (FR-6, NFR-2): every loop, compare MT5 positions with the bot's open trades in the database.

- trade open in DB but gone at the broker (SL/TP hit, closed manually, stop-out) -> close it from deal history;
- position with one of our magic numbers but no DB trade -> adopted when its comment names a signal of ours (the
  order's result was lost: a bridge timeout after the fill, or the DB write after it failed), else unexplained (the
  engine falls back to Off);
- SL/TP changed at the broker (e.g. by hand) -> DB updated and reported;
- positions with other magic numbers are manual trades: reported, never touched.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from loguru import logger

from bot.domain import DealEntry, DealReason, Position, Side
from bot.fills import r_multiple, stop_label
from bot.market import chart_payload
from bot.mt5_client import MT5Client
from bot.orders import signal_id_from_comment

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
    adopted: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        return (f"{self.matched} open trade(s) matched, {len(self.closed)} closed at broker, "
                + (f"{len(self.adopted)} adopted, " if self.adopted else "")
                + f"{len(self.unexplained)} unexplained, {len(self.manual)} manual position(s)")


class Reconciler:
    def __init__(self, client: MT5Client, repo, magics: set[int]):
        self.client, self.repo, self.magics = client, repo, magics
        self.pending_reasons: dict[int, str] = {}  # ticket -> reason for closes the bot itself sent
        self.pending_requested: dict[int, float] = {}  # ticket -> the close price the bot asked for (FR-46)
        self.risk_version: int | None = None  # the active risk config, recorded on adopted trades

    def excursions(self, trade, close_time: datetime) -> tuple[float | None, float | None]:
        """(MFE, MAE) in R of a closed trade from the M1 bars it was open through (FR-46): how far it went for and
        against the entry, against the initial stop. None when the bars are unavailable."""
        risk = abs(trade.open_price - trade.initial_sl)
        if not risk:
            return None, None
        try:
            bars = self.client.bars_range(trade.symbol, "M1", trade.open_time, close_time)
        except Exception:
            return None, None
        if bars is None or bars.empty:
            return None, None
        sign = Side(trade.side).sign
        hi, lo = float(bars["high"].max()), float(bars["low"].min())
        favour = (hi - trade.open_price) if sign > 0 else (trade.open_price - lo)
        adverse = (trade.open_price - lo) if sign > 0 else (hi - trade.open_price)
        return round(max(0.0, favour) / risk, 3), round(max(0.0, adverse) / risk, 3)

    @staticmethod
    def exit_slippage(trade, reason: str, price: float, requested: float | None, point: float) -> float | None:
        """Points the exit filled worse than asked (negative = better): the bot's own close price, or the SL/TP
        level the broker was holding (FR-46)."""
        expected = requested if requested is not None else {"sl": trade.sl, "tp": trade.tp}.get(reason)
        if not expected:
            return None
        return round((expected - price) * Side(trade.side).sign / point, 1)

    def adopt(self, p: Position) -> dict | None:
        """Journal a bot position that has no trade row from the signal its comment names (None if none matches):
        the broker filled the order but its result never reached the journal."""
        sid = signal_id_from_comment(p.comment)
        sig = self.repo.get_signal(sid) if sid else None
        if sig is None or sig.symbol != p.symbol or sig.side != p.side.value:
            return None
        spec = self.client.spec(p.symbol)
        trade_id = self.repo.open_trade(
            kind="live", signal_id=sig.id, strategy=sig.strategy, config_version=sig.config_version,
            risk_config_version=self.risk_version, symbol=p.symbol, side=p.side.value, magic=p.magic,
            position_ticket=p.ticket, volume=p.volume, open_time=p.time, open_price=p.price_open,
            requested_price=sig.entry, sl=p.sl, tp=p.tp, initial_sl=spec.round_price(sig.sl),
            expires_at=sig.expires_at,
            slippage_points=round((p.price_open - sig.entry) * p.side.sign / spec.point, 1))
        self.repo.set_signal_status(sig.id, "filled", f"ticket {p.ticket} (adopted: the order result was lost)")
        logger.warning("adopted position {} as trade {} (signal {} {} {})", p.ticket, trade_id, sig.id, sig.strategy,
                       p.symbol)
        return {"trade_id": trade_id, "signal_id": sig.id, "strategy": sig.strategy, "symbol": p.symbol,
                "side": p.side.value, "ticket": p.ticket, "volume": p.volume, "price": p.price_open}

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
        requested = self.pending_requested.pop(trade.position_ticket, None)
        side = Side(trade.side)
        mfe, mae = self.excursions(trade, close_time)
        # FR-56: a stop the bot had moved in the trade's favour is "be" (at the entry) or "trail", as the paper
        # tracker and the backtester call it, so exit reasons compare across the three. A stop widened by hand
        # stays "sl". The slippage below is still measured against the stop level the broker held ("sl").
        label = stop_label(side, trade.open_price, trade.initial_sl, trade.sl, reason)
        info = {
            "close_time": close_time, "close_price": round(price, 6), "close_reason": label,
            "profit": round(sum(d.profit for d in deals), 2), "commission": round(sum(d.commission for d in deals), 2),
            "swap": round(sum(d.swap for d in deals), 2),
            "r_multiple": round(r_multiple(side, trade.open_price, price, trade.initial_sl), 3),
            "exit_slippage_points": self.exit_slippage(trade, reason, price, requested,
                                                       self.client.spec(trade.symbol).point),
            "mfe_r": mfe, "mae_r": mae,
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
                adopted = self.adopt(p)
                if adopted is None:
                    rep.unexplained.append(p)
                else:
                    rep.adopted.append(adopted)
                    rep.matched += 1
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
