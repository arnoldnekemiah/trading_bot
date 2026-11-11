"""Order manager (FR-11, FR-12, FR-13).

- market orders always carry SL and TP (NFR-1), magic per strategy, comment = short signal id;
- filling mode from the symbol's allowed flags, falling back on "unsupported filling";
- order_check before order_send; bounded retries with a fresh price for transient retcodes;
- every attempt and its MT5 return code is recorded (orders table) and logged.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from loguru import logger

from bot import retcodes as rc
from bot.adapters.base import AdapterError
from bot.domain import Filling, OrderAction, OrderRequest, OrderResult, Position, Side, Signal, SymbolSpec, Tick
from bot.fills import managed_sl  # noqa: F401  (re-exported: the live manage loop and tests import it here)
from bot.mt5_client import ORDER_REFUSALS, MT5Client

STRATEGY_PREFIX = {"quiet_range": "qr"}

Recorder = Callable[..., object]


@dataclass(frozen=True)
class OrderOutcome:
    ok: bool
    retcode: int
    message: str
    attempts: int
    ticket: int | None = None  # position ticket (open) / closed position (close)
    deal: int | None = None
    price: float | None = None
    volume: float = 0.0
    requested: float | None = None  # the price of the request that filled (exit slippage, FR-46)

    @property
    def needs_owner(self) -> bool:
        return self.retcode in rc.NEEDS_OWNER

    @property
    def unknown(self) -> bool:
        """order_send failed in the bridge: the order may still have been executed (the reconciler finds out)."""
        return self.retcode == rc.LOCAL_UNKNOWN


PROBE_MIN_POINTS = 300


def probe_levels(spec: SymbolSpec, tick: Tick, side: Side,
                 min_points: int = PROBE_MIN_POINTS) -> tuple[float, float, float]:
    """(entry, sl, tp) for a minimum-size probe or smoke order: stops max(min_points, 2 x stops_level + 50) points
    away on the correct side. Shared by scripts/check_connection.py --order-check and scripts/smoke_trade.py."""
    dist = max(min_points, spec.stops_level * 2 + 50) * spec.point
    entry = tick.price_for(side)
    return (spec.round_price(entry), spec.round_price(entry - side.sign * dist),
            spec.round_price(entry + side.sign * dist))


def comment_for(signal: Signal) -> str:
    return f"{STRATEGY_PREFIX.get(signal.strategy, signal.strategy[:4])}:{signal.id}"[:31]


def signal_id_from_comment(comment: str) -> str | None:
    return comment.split(":", 1)[1] if ":" in comment else None


def filling_order(spec: SymbolSpec) -> list[Filling]:
    """Allowed filling modes in preference order (symbol filling flags: 1 = FOK, 2 = IOC)."""
    out = []
    if spec.filling_flags & 1:
        out.append(Filling.FOK)
    if spec.filling_flags & 2:
        out.append(Filling.IOC)
    out.append(Filling.RETURN)
    return out


def stops_problem(spec: SymbolSpec, side: Side, tick: Tick, sl: float, tp: float) -> str | None:
    """MT5 checks a buy's SL/TP against bid and a sell's against ask, at least stops_level points away."""
    gap = max(spec.stops_level, spec.freeze_level) * spec.point
    ref = tick.bid if side is Side.BUY else tick.ask
    if side is Side.BUY and not (sl <= ref - gap and tp >= ref + gap):
        return f"buy stops too close/wrong side: sl={sl} tp={tp} bid={ref} min_gap={gap}"
    if side is Side.SELL and not (sl >= ref + gap and tp <= ref - gap):
        return f"sell stops too close/wrong side: sl={sl} tp={tp} ask={ref} min_gap={gap}"
    return None


class OrderManager:
    def __init__(self, client: MT5Client, record: Recorder | None = None, *, max_attempts: int = 3,
                 deviation_points: int | Callable[[str], int] = 10, retry_delay_s: float = 0.25,
                 sleep: Callable[[float], None] = time.sleep):
        self.client = client
        self.record = record or (lambda **kw: None)
        self.max_attempts = max_attempts
        # points, or a function of the symbol (the risk config's per-symbol deviation, FR-46)
        self.deviation = deviation_points
        self.retry_delay_s = retry_delay_s
        self.sleep = sleep

    def deviation_for(self, symbol: str) -> int:
        return self.deviation(symbol) if callable(self.deviation) else self.deviation

    def _log(self, req: OrderRequest, res: OrderResult, attempt: int, signal_id: str | None) -> None:
        try:
            self.record(signal_id=signal_id, action=req.action.value, symbol=req.symbol, side=req.side.value,
                        volume=req.volume, requested_price=req.price, sl=req.sl, tp=req.tp, magic=req.magic,
                        comment=req.comment, attempt=attempt, retcode=res.retcode, retcode_name=rc.name(res.retcode),
                        result_comment=res.comment, position_ticket=res.order or req.position,
                        deal_ticket=res.deal or None, fill_price=res.price or None)
        except Exception as e:  # recording must never block trading decisions
            logger.error("could not record order attempt: {}", e)

    def _send(self, build: Callable[[Tick, Filling], OrderRequest | str], spec: SymbolSpec,
              signal_id: str | None, check: bool = True) -> OrderOutcome:
        fillings = filling_order(spec)
        fi = 0
        res = OrderResult(rc.LOCAL_NO_RESULT, "not sent")
        attempt = 0
        while attempt < self.max_attempts:
            attempt += 1
            try:  # the link failed before anything was sent: a clear "not sent", never a signal left undecided
                tick = self.client.tick(spec.base)
                req = build(tick, fillings[fi])
                chk = self.client.order_check(req) if check and not isinstance(req, str) else None
            except AdapterError as e:
                logger.error("order for {} not sent, the MT5 link failed before the send: {}", spec.base, e)
                return OrderOutcome(False, rc.LOCAL_DISCONNECTED, f"not sent, the MT5 link failed: {e}", attempt)
            if isinstance(req, str):
                return OrderOutcome(False, rc.LOCAL_REFUSED, req, attempt)
            if chk is not None and chk.retcode not in (0, rc.DONE):
                res = chk
                self._log(req, chk, attempt, signal_id)
                if chk.retcode == rc.INVALID_FILL and fi + 1 < len(fillings):
                    fi += 1
                    continue
                if chk.retcode in rc.RETRYABLE:
                    self.sleep(self.retry_delay_s * attempt)
                    continue
                break
            try:
                res = self.client.order_send(req)
            except AdapterError as e:  # never retried: a second send could double the position
                res = OrderResult(rc.LOCAL_UNKNOWN, f"result unknown, the bridge failed: {e}")
                self._log(req, res, attempt, signal_id)
                logger.error("order_send {} {}: {}", req.action.value, req.symbol, res.comment)
                return OrderOutcome(False, res.retcode, f"{rc.name(res.retcode)}: {res.comment}", attempt)
            except ORDER_REFUSALS as e:  # our own account check refused it: nothing reached the terminal
                res = OrderResult(rc.LOCAL_ACCOUNT_REFUSED, str(e))
                self._log(req, res, attempt, signal_id)
                logger.error("order_send {} {} refused: {}", req.action.value, req.symbol, e)
                return OrderOutcome(False, res.retcode, str(e), attempt)
            self._log(req, res, attempt, signal_id)
            if res.retcode in rc.SUCCESS:
                return OrderOutcome(True, res.retcode, res.comment, attempt, ticket=res.order or req.position,
                                    deal=res.deal, price=res.price or req.price, volume=res.volume or req.volume,
                                    requested=req.price or None)
            if res.retcode == rc.INVALID_FILL and fi + 1 < len(fillings):
                fi += 1
                continue
            if res.retcode in rc.RETRYABLE:
                self.sleep(self.retry_delay_s * attempt)
                continue
            break
        msg = f"{rc.name(res.retcode)}: {res.comment}"
        logger.warning("order failed after {} attempt(s): {}", attempt, msg)
        return OrderOutcome(False, res.retcode, msg, attempt)

    # ------------------------------------------------------------------ public

    def open(self, signal: Signal, volume: float, magic: int, max_drift: float | None = None) -> OrderOutcome:
        """Market order with the signal's SL/TP. `max_drift` (price units): refuse an attempt whose fresh price is
        further than that from `signal.entry` (a retry after a requote must not buy a different trade, FR-46)."""
        try:
            signal.validate()
        except ValueError as e:
            return OrderOutcome(False, rc.LOCAL_REFUSED, f"refused: {e}", 0)
        spec = self.client.spec(signal.symbol)
        sl, tp = spec.round_price(signal.sl), spec.round_price(signal.tp)
        deviation = self.deviation_for(signal.symbol)

        def build(tick: Tick, filling: Filling) -> OrderRequest | str:
            price = tick.price_for(signal.side)
            if max_drift is not None and abs(price - signal.entry) > max_drift + 1e-12:
                return (f"refused: price moved {abs(price - signal.entry) / spec.point:.0f} pts since the signal "
                        f"(max {max_drift / spec.point:.0f})")
            problem = stops_problem(spec, signal.side, tick, sl, tp)
            if problem:
                return f"refused: {problem}"
            return OrderRequest(OrderAction.OPEN, signal.symbol, signal.side, volume, price, sl, tp, magic,
                                comment_for(signal), deviation, filling)

        return self._send(build, spec, signal.id)

    def close(self, position: Position, signal_id: str | None = None, volume: float | None = None) -> OrderOutcome:
        """Close the position, or `volume` lots of it (a partial take-profit, FR-48; the rest stays open with its
        SL/TP)."""
        spec = self.client.spec(position.symbol)
        deviation = self.deviation_for(position.symbol)
        lots = position.volume if volume is None else min(volume, position.volume)

        def build(tick: Tick, filling: Filling) -> OrderRequest:
            return OrderRequest(OrderAction.CLOSE, position.symbol, position.side.opposite, lots,
                                tick.price_for(position.side, closing=True), 0.0, 0.0, position.magic,
                                position.comment, deviation, filling, position=position.ticket)

        out = self._send(build, spec, signal_id, check=False)
        if out.retcode == rc.POSITION_CLOSED:  # already gone (SL/TP hit meanwhile): the reconciler records it
            return OrderOutcome(True, out.retcode, "position already closed", out.attempts, ticket=position.ticket)
        return out

    def modify(self, position: Position, sl: float, tp: float, signal_id: str | None = None) -> OrderOutcome:
        spec = self.client.spec(position.symbol)
        sl, tp = spec.round_price(sl), spec.round_price(tp)
        deviation = self.deviation_for(position.symbol)

        def build(tick: Tick, filling: Filling) -> OrderRequest | str:
            problem = stops_problem(spec, position.side, tick, sl, tp)
            if problem:
                return f"refused: {problem}"
            return OrderRequest(OrderAction.MODIFY, position.symbol, position.side, position.volume, 0.0, sl, tp,
                                position.magic, position.comment, deviation, filling, position=position.ticket)

        return self._send(build, spec, signal_id, check=False)

    def close_all(self, positions: list[Position]) -> list[tuple[Position, OrderOutcome]]:
        return [(p, self.close(p, signal_id_from_comment(p.comment))) for p in positions]


