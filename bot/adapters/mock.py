"""In-memory broker for tests and for running the whole stack without MT5 (MT5_BRIDGE=mock).

Prices come from bot.synthetic (or any M1 DataFrame you pass in) and are replayed against a clock:
ReplayClock runs at `speed` x real time, ManualClock is advanced by tests. SL/TP fills use bot.fills,
the same rules as the backtester. Failures can be injected with fail_next()/set_connected().
"""

from __future__ import annotations

import itertools
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pandas as pd

from bot import retcodes as rc
from bot.adapters.base import AdapterError, SymbolUnavailable
from bot.domain import (
    AccountInfo,
    AccountTradeMode,
    Deal,
    DealEntry,
    DealReason,
    Filling,
    OrderAction,
    OrderRequest,
    OrderResult,
    Position,
    Side,
    SymbolSpec,
    TerminalInfo,
    Tick,
    Timeframe,
    utcnow,
)
from bot.fills import resolve_bar_exit, resolve_tick_exit
from bot.synthetic import DEFAULT_PROFILES, SymbolProfile, generate_m1, resample


class ManualClock:
    def __init__(self, now: datetime):
        self._now = now

    def now(self) -> datetime:
        return self._now

    def set(self, now: datetime) -> None:
        self._now = now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


class ReplayClock:
    """Simulated time = start + elapsed_real * speed."""

    def __init__(self, start: datetime, speed: float = 1.0):
        self.start, self.speed = start, speed
        self._t0 = time.monotonic()

    def now(self) -> datetime:
        return self.start + timedelta(seconds=(time.monotonic() - self._t0) * self.speed)


@dataclass
class _Pos:
    ticket: int
    symbol: str
    side: Side
    volume: float
    price_open: float
    sl: float
    tp: float
    time: datetime
    magic: int
    comment: str
    checked_until: datetime


class MockAdapter:
    name = "mock"

    def __init__(
        self,
        clock: ManualClock | ReplayClock,
        *,
        profiles: dict[str, SymbolProfile] | None = None,
        m1: dict[str, pd.DataFrame] | None = None,
        seed: int = 7,
        history_days: int = 40,
        forward_days: int = 30,
        balance: float = 10_000.0,
        currency: str = "USD",
        trade_mode: AccountTradeMode = AccountTradeMode.DEMO,
        commission_per_lot_side: float = 0.0,
    ):
        self.clock = clock
        self.profiles = {p.broker_name: p for p in (profiles or DEFAULT_PROFILES).values()}
        now = clock.now()
        if m1 is None:
            start, end = now - timedelta(days=history_days), now + timedelta(days=forward_days)
            m1 = {name: generate_m1(p, start, end, seed) for name, p in self.profiles.items()}
        self._m1 = m1
        self._tf_cache: dict[tuple[str, int], pd.DataFrame] = {}
        self.balance = balance
        self.currency = currency
        self.trade_mode = trade_mode
        self.commission_per_lot_side = commission_per_lot_side
        self.algo_trading = True
        self._connected = False
        self._down = False
        self._fail: deque[int] = deque()
        self._fail_check: deque[int] = deque()
        self._positions: dict[int, _Pos] = {}
        self._deals: list[Deal] = []
        self._tickets = itertools.count(1000)
        self._last_error = (1, "Success")
        self.sent: list[OrderRequest] = []

    # ------------------------------------------------------------------ failure injection

    def fail_next(self, retcode: int, times: int = 1) -> None:
        self._fail.extend([retcode] * times)

    def fail_check_next(self, retcode: int, times: int = 1) -> None:
        """Make the next order_check(s) answer `retcode` (LOCAL_NO_RESULT = the package returned None)."""
        self._fail_check.extend([retcode] * times)

    def set_connected(self, up: bool) -> None:
        """Simulate the terminal/bridge going away (False) or coming back (True)."""
        self._down = not up
        if not up:
            self._connected = False

    def inject_position(self, symbol: str, side: Side, volume: float, sl: float, tp: float, magic: int,
                        comment: str = "") -> int:
        """Create a position the bot did not open (reconciler tests)."""
        tick = self.tick(symbol)
        ticket = next(self._tickets)
        self._positions[ticket] = _Pos(ticket, symbol, side, volume, tick.price_for(side), sl, tp,
                                       self.clock.now(), magic, comment, self.clock.now())
        return ticket

    def m1_bars(self, name: str) -> pd.DataFrame:
        """The full generated/replayed M1 series (research helpers)."""
        return self._m1[name]

    # ------------------------------------------------------------------ connection

    def connect(self) -> None:
        if self._down:
            self._last_error = (-10004, "No IPC connection")
            raise AdapterError("mock terminal is down")
        self._connected = True

    def shutdown(self) -> None:
        self._connected = False

    def ping(self) -> bool:
        up = self._connected and not self._down
        if not up:
            self._last_error = (-10004, "No IPC connection")
        return up

    def last_error(self) -> tuple[int, str]:
        return self._last_error

    def _require(self) -> None:
        if self._down or not self._connected:
            raise AdapterError("mock terminal not connected")

    # ------------------------------------------------------------------ market data

    def _profile(self, name: str) -> SymbolProfile:
        if name not in self.profiles:
            raise SymbolUnavailable(f"unknown symbol {name}")
        return self.profiles[name]

    def _closed_bars(self, name: str, seconds: int) -> pd.DataFrame:
        key = (name, seconds)
        if key not in self._tf_cache:
            self._tf_cache[key] = resample(self._m1[name], seconds)
        return self._tf_cache[key]

    def _minute_row(self, name: str, at: datetime) -> tuple[pd.Timestamp, pd.Series] | None:
        m1 = self._m1[name]
        ts = pd.Timestamp(at).floor("min")
        i = m1.index.searchsorted(ts, side="right") - 1
        if i < 0:
            return None
        return m1.index[i], m1.iloc[i]

    def _market_open(self, name: str, at: datetime) -> bool:
        ts = pd.Timestamp(at).floor("min")
        return ts in self._m1[name].index

    def _price_at(self, name: str, at: datetime) -> tuple[float, float]:
        """(bid, spread_price) at `at`: inside a minute, interpolate open -> close."""
        p = self._profile(name)
        row = self._minute_row(name, at)
        if row is None:
            raise AdapterError(f"no data for {name} at {at}")
        ts, r = row
        frac = min(max((pd.Timestamp(at) - ts).total_seconds() / 60.0, 0.0), 1.0)
        if not self._market_open(name, at):
            frac = 1.0  # market closed: frozen at last close
        bid = round(r["open"] + (r["close"] - r["open"]) * frac, p.digits)
        return bid, r["spread"] * p.point

    def tick(self, name: str) -> Tick:
        self._require()
        now = self.clock.now()
        bid, spr = self._price_at(name, now)
        p = self._profile(name)
        return Tick(name, now, bid, round(bid + spr, p.digits))

    def server_time(self) -> datetime:
        return self.clock.now()

    def bars(self, name: str, timeframe: str, start_pos: int, count: int) -> pd.DataFrame:
        self._require()
        seconds = Timeframe(timeframe).seconds
        now = pd.Timestamp(self.clock.now())
        closed = self._closed_bars(name, seconds)
        forming_start = now.floor(f"{seconds // 60}min") if seconds < 86400 else now.floor("D")
        end_i = closed.index.searchsorted(forming_start)  # bars strictly before the forming bar
        hist = closed.iloc[max(0, end_i - (count + start_pos + 1)):end_i]
        frames = [hist]
        if self._market_open(name, now.to_pydatetime()):
            m1 = self._m1[name]
            part = m1.iloc[m1.index.searchsorted(forming_start):m1.index.searchsorted(now.floor("min"), side="right")]
            if len(part):
                bid, _ = self._price_at(name, now.to_pydatetime())
                highs = [*part["high"].iloc[:-1], bid]
                lows = [*part["low"].iloc[:-1], bid]
                forming = pd.DataFrame(
                    {"open": [part["open"].iloc[0]], "high": [max(highs)], "low": [min(lows)], "close": [bid],
                     "tick_volume": [part["tick_volume"].sum()], "spread": [part["spread"].iloc[-1]]},
                    index=pd.DatetimeIndex([forming_start]),
                )
                frames.append(forming)
        allbars = pd.concat(frames) if len(frames) > 1 else hist
        end = len(allbars) - start_pos
        return allbars.iloc[max(end - count, 0):max(end, 0)].copy()

    def bars_range(self, name: str, timeframe: str, start: datetime, end: datetime) -> pd.DataFrame:
        self._require()
        closed = self._closed_bars(name, Timeframe(timeframe).seconds)
        now = pd.Timestamp(self.clock.now())
        return closed[(closed.index >= start) & (closed.index <= min(pd.Timestamp(end), now))].copy()

    def ticks_range(self, name: str, start: datetime, end: datetime) -> pd.DataFrame:
        """One synthetic tick per minute (the close). Enough for plumbing, not for tick research."""
        self._require()
        p = self._profile(name)
        m1 = self._m1[name]
        part = m1[(m1.index >= start) & (m1.index <= end)]
        return pd.DataFrame({"bid": part["close"], "ask": (part["close"] + part["spread"] * p.point).round(p.digits)})

    # ------------------------------------------------------------------ account / symbols

    def _profit(self, name: str, side: Side, volume: float, open_: float, close: float) -> float:
        p = self._profile(name)
        raw = (close - open_) * side.sign * volume * p.contract_size
        if p.currency_profit == self.currency:
            return raw
        if p.currency_base == self.currency:
            return raw / close
        raise AdapterError(f"mock cannot convert {p.currency_profit} to {self.currency}")

    def _floating(self) -> float:
        total = 0.0
        for pos in self._positions.values():
            t = self.tick(pos.symbol)
            total += self._profit(pos.symbol, pos.side, pos.volume, pos.price_open, t.price_for(pos.side, closing=True))
        return total

    def account_info(self) -> AccountInfo:
        self._require()
        self._advance()
        equity = self.balance + self._floating()
        return AccountInfo(login=12345678, server="Mock-Demo", currency=self.currency, balance=round(self.balance, 2),
                           equity=round(equity, 2), margin=0.0, margin_free=round(equity, 2), leverage=200,
                           trade_mode=self.trade_mode, trade_allowed=True, trade_expert=True)

    def terminal_info(self) -> TerminalInfo:
        self._require()
        return TerminalInfo(connected=True, trade_allowed=self.algo_trading, name="MockTerminal", build=1)

    def symbol_names(self) -> list[str]:
        self._require()
        return [*self.profiles, "EURGBPm", "XAUUSDm"]

    def symbol_spec(self, name: str, base: str) -> SymbolSpec:
        self._require()
        p = self._profile(name)
        tick_value = p.point * p.contract_size
        if p.currency_profit != self.currency:
            tick_value /= self.tick(name).bid
        return SymbolSpec(
            name=name, base=base, digits=p.digits, point=p.point, tick_size=p.point, tick_value=tick_value,
            contract_size=p.contract_size, volume_min=p.volume_min, volume_max=p.volume_max,
            volume_step=p.volume_step, stops_level=p.stops_level, freeze_level=0, filling_flags=2,
            swap_long=-5.0, swap_short=1.0, swap_mode=1, swap_rollover3days=3,
            currency_profit=p.currency_profit, currency_margin=p.currency_base, category=p.category,
        )

    def loss_per_lot(self, name: str, side: str, price_open: float, price_sl: float) -> float | None:
        return abs(self._profit(name, Side(side), 1.0, price_open, price_sl))

    # ------------------------------------------------------------------ positions / history

    def _advance(self) -> None:
        """Fill SL/TP for open positions over the minutes elapsed since the last check."""
        now = self.clock.now()
        for pos in list(self._positions.values()):
            p = self._profile(pos.symbol)
            m1 = self._m1[pos.symbol]
            lo, hi = pd.Timestamp(pos.checked_until).floor("min"), pd.Timestamp(now).floor("min")
            window = m1[(m1.index >= lo) & (m1.index < hi)]
            hit, when = None, None
            for ts, r in window.iterrows():
                if ts <= pd.Timestamp(pos.time):
                    continue  # the opening minute's range includes prices from before the fill
                hit = resolve_bar_exit(pos.side, pos.sl, pos.tp, r["high"], r["low"], r["spread"] * p.point)
                if hit:
                    when = ts + timedelta(seconds=59)
                    break
            if hit is None and self._market_open(pos.symbol, now):
                t = self.tick(pos.symbol)
                hit, when = resolve_tick_exit(pos.side, pos.sl, pos.tp, t.bid, t.ask), now
            pos.checked_until = now
            if hit:
                reason = DealReason.SL if hit.reason == "sl" else DealReason.TP
                self._close(pos, round(hit.price, p.digits), when, reason)

    def _close(self, pos: _Pos, price: float, when: datetime, reason: DealReason, volume: float | None = None) -> Deal:
        """Close the position, or `volume` lots of it (a partial close leaves the rest open, as MT5 does)."""
        lots = pos.volume if volume is None or volume >= pos.volume - 1e-9 else volume
        profit = round(self._profit(pos.symbol, pos.side, lots, pos.price_open, price), 2)
        commission = -round(self.commission_per_lot_side * lots, 2)
        deal = Deal(ticket=next(self._tickets), order=next(self._tickets), position_id=pos.ticket,
                    symbol=pos.symbol, side=pos.side.opposite, entry=DealEntry.OUT, volume=lots, price=price,
                    time=when, magic=pos.magic, comment=pos.comment, profit=profit, commission=commission, swap=0.0,
                    fee=0.0, reason=reason)
        self._deals.append(deal)
        self.balance += profit + commission
        if lots < pos.volume - 1e-9:
            pos.volume = round(pos.volume - lots, 6)
        else:
            del self._positions[pos.ticket]
        return deal

    def positions(self) -> list[Position]:
        self._require()
        self._advance()
        out = []
        for pos in self._positions.values():
            t = self.tick(pos.symbol)
            cur = t.price_for(pos.side, closing=True)
            profit = round(self._profit(pos.symbol, pos.side, pos.volume, pos.price_open, cur), 2)
            out.append(Position(pos.ticket, pos.symbol, pos.side, pos.volume, pos.price_open, pos.sl, pos.tp,
                                pos.time, pos.magic, pos.comment, profit, 0.0, cur))
        return out

    def history_deals(self, start: datetime, end: datetime, position: int | None = None) -> list[Deal]:
        self._require()
        self._advance()
        return [d for d in self._deals
                if (position is None or d.position_id == position) and (position is not None or start <= d.time <= end)]

    # ------------------------------------------------------------------ trading

    def _validate(self, req: OrderRequest) -> int:
        if not self.algo_trading:
            return rc.CLIENT_DISABLES_AT
        p = self._profile(req.symbol)
        now = self.clock.now()
        if not self._market_open(req.symbol, now):
            return rc.MARKET_CLOSED
        if req.action is OrderAction.OPEN:
            steps = round(req.volume / p.volume_step, 6)
            if req.volume < p.volume_min or req.volume > p.volume_max or abs(steps - round(steps)) > 1e-6:
                return rc.INVALID_VOLUME
            if req.filling is Filling.FOK or req.filling is Filling.RETURN:
                return rc.INVALID_FILL  # mock symbols allow IOC only (filling_flags=2)
        t = self.tick(req.symbol)
        if req.action in (OrderAction.OPEN, OrderAction.MODIFY):
            side = req.side
            if req.action is OrderAction.MODIFY:
                pos = self._positions.get(req.position or -1)
                if pos is None:
                    return rc.POSITION_CLOSED
                side = pos.side
            ref = t.price_for(side, closing=True)
            min_dist = p.stops_level * p.point
            buy = side is Side.BUY
            if req.sl and ((buy and req.sl >= ref - min_dist) or (not buy and req.sl <= ref + min_dist)):
                return rc.INVALID_STOPS
            if req.tp and ((buy and req.tp <= ref + min_dist) or (not buy and req.tp >= ref - min_dist)):
                return rc.INVALID_STOPS
        if req.action is OrderAction.OPEN:
            market = t.price_for(req.side)
            if abs(req.price - market) > req.deviation * p.point:
                return rc.REQUOTE
        if req.action is OrderAction.CLOSE and (req.position not in self._positions):
            return rc.POSITION_CLOSED
        return 0

    def order_check(self, request: OrderRequest) -> OrderResult:
        self._require()
        if self._fail_check:
            code = self._fail_check.popleft()
            return OrderResult(retcode=code, comment=rc.name(code))
        code = self._validate(request)
        return OrderResult(retcode=code, comment="Done" if code == 0 else rc.name(code))

    def order_send(self, request: OrderRequest) -> OrderResult:
        self._require()
        self.sent.append(request)
        self._advance()
        if self._fail:
            code = self._fail.popleft()
            return OrderResult(retcode=code, comment=rc.name(code))
        code = self._validate(request)
        if code:
            return OrderResult(retcode=code, comment=rc.name(code))
        t = self.tick(request.symbol)
        now = self.clock.now()
        p = self._profile(request.symbol)
        if request.action is OrderAction.OPEN:
            price = t.price_for(request.side)
            ticket = next(self._tickets)
            self._positions[ticket] = _Pos(ticket, request.symbol, request.side, request.volume, price,
                                           request.sl, request.tp, now, request.magic, request.comment, now)
            commission = -round(self.commission_per_lot_side * request.volume, 2)
            self.balance += commission
            deal = Deal(ticket=next(self._tickets), order=ticket, position_id=ticket, symbol=request.symbol,
                        side=request.side, entry=DealEntry.IN, volume=request.volume, price=price, time=now,
                        magic=request.magic, comment=request.comment, profit=0.0, commission=commission, swap=0.0,
                        fee=0.0, reason=DealReason.EXPERT)
            self._deals.append(deal)
            return OrderResult(rc.DONE, "Request executed", order=ticket, deal=deal.ticket, volume=request.volume,
                               price=price, bid=t.bid, ask=t.ask)
        if request.action is OrderAction.CLOSE:
            pos = self._positions[request.position]
            price = round(t.price_for(pos.side, closing=True), p.digits)
            deal = self._close(pos, price, now, DealReason.EXPERT, volume=request.volume)
            return OrderResult(rc.DONE, "Request executed", order=deal.order, deal=deal.ticket, volume=deal.volume,
                               price=price, bid=t.bid, ask=t.ask)
        pos = self._positions[request.position]
        pos.sl, pos.tp = request.sl, request.tp
        return OrderResult(rc.DONE, "Request executed", order=0, bid=t.bid, ask=t.ask)


def mock_start_time(spec: str | None) -> datetime:
    now = utcnow().replace(second=0, microsecond=0)
    if not spec:
        return now
    if len(spec) <= 5 and ":" in spec:
        h, m = (int(x) for x in spec.split(":"))
        return now.replace(hour=h, minute=m)
    return datetime.fromisoformat(spec).astimezone(UTC)


def mock_from_settings(settings) -> MockAdapter:
    """Replay clock (MOCK_SPEED x real time) from MOCK_START (default now); synthetic history behind it."""
    start = mock_start_time(settings.mock_start)
    return MockAdapter(ReplayClock(start, speed=settings.mock_speed), seed=settings.mock_seed)


