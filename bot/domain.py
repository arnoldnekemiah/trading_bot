"""Broker-neutral types. Adapters convert MT5 structures into these; nothing else sees MT5 objects."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum


class Mode(StrEnum):
    OFF = "off"
    WATCH = "watch"
    APPROVE = "approve"
    AUTO = "auto"


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1

    @property
    def opposite(self) -> Side:
        return Side.SELL if self is Side.BUY else Side.BUY


class AccountTradeMode(StrEnum):
    DEMO = "demo"
    CONTEST = "contest"
    REAL = "real"


class Filling(StrEnum):
    FOK = "fok"
    IOC = "ioc"
    RETURN = "return"


class OrderAction(StrEnum):
    OPEN = "open"
    CLOSE = "close"
    MODIFY = "modify"


class DealEntry(StrEnum):
    IN = "in"
    OUT = "out"
    INOUT = "inout"
    OUT_BY = "out_by"


class DealReason(StrEnum):
    CLIENT = "client"
    EXPERT = "expert"
    SL = "sl"
    TP = "tp"
    STOP_OUT = "stop_out"
    OTHER = "other"


class Timeframe(StrEnum):
    M1 = "M1"
    M5 = "M5"
    M15 = "M15"
    M30 = "M30"
    H1 = "H1"
    H4 = "H4"
    D1 = "D1"

    @property
    def seconds(self) -> int:
        return {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}[self.value]


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    """Short id that fits in an MT5 order comment together with a prefix (comment max 31 chars)."""
    return uuid.uuid4().hex[:12]


@dataclass(frozen=True)
class AccountInfo:
    login: int
    server: str
    currency: str
    balance: float
    equity: float
    margin: float
    margin_free: float
    leverage: int
    trade_mode: AccountTradeMode
    trade_allowed: bool
    trade_expert: bool


@dataclass(frozen=True)
class TerminalInfo:
    connected: bool
    trade_allowed: bool  # the "Algo Trading" button
    name: str = ""
    build: int = 0


@dataclass(frozen=True)
class SymbolSpec:
    name: str  # broker name, e.g. EURUSDm
    base: str  # our name, e.g. EURUSD
    digits: int
    point: float
    tick_size: float
    tick_value: float  # account currency per tick per 1 lot (loss side)
    contract_size: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level: int  # points
    freeze_level: int  # points
    filling_flags: int  # bitmask: 1 = FOK allowed, 2 = IOC allowed
    swap_long: float
    swap_short: float
    swap_mode: int
    swap_rollover3days: int  # weekday (0=Sunday .. 6=Saturday) MT5 convention
    currency_profit: str
    currency_margin: str
    category: str = "forex"  # forex | crypto | other
    visible: bool = True
    trade_allowed: bool = True

    @property
    def is_crypto(self) -> bool:
        return self.category == "crypto"

    def round_price(self, price: float) -> float:
        return round(price, self.digits)


@dataclass(frozen=True)
class Tick:
    symbol: str
    time: datetime
    bid: float
    ask: float

    @property
    def spread(self) -> float:
        return self.ask - self.bid

    def price_for(self, side: Side, *, closing: bool = False) -> float:
        """Price at which `side` executes (opening) or closes."""
        buying = (side is Side.BUY) != closing
        return self.ask if buying else self.bid


@dataclass(frozen=True)
class Position:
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
    profit: float = 0.0
    swap: float = 0.0
    price_current: float = 0.0


@dataclass(frozen=True)
class Deal:
    ticket: int
    order: int
    position_id: int
    symbol: str
    side: Side
    entry: DealEntry
    volume: float
    price: float
    time: datetime
    magic: int
    comment: str
    profit: float
    commission: float
    swap: float
    fee: float
    reason: DealReason


@dataclass(frozen=True)
class OrderRequest:
    action: OrderAction
    symbol: str
    side: Side
    volume: float
    price: float
    sl: float
    tp: float
    magic: int
    comment: str
    deviation: int = 10
    filling: Filling = Filling.IOC
    position: int | None = None  # ticket, for close/modify


@dataclass(frozen=True)
class OrderResult:
    retcode: int
    comment: str = ""
    order: int = 0
    deal: int = 0
    volume: float = 0.0
    price: float = 0.0
    bid: float = 0.0
    ask: float = 0.0
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Signal:
    strategy: str
    symbol: str  # base name
    side: Side
    entry: float
    sl: float
    tp: float
    reason: str
    bar_time: datetime  # open time of the closed bar that produced it
    expires_at: datetime | None  # time exit
    config_version: int
    timeframe: str = "M5"
    created_at: datetime = field(default_factory=utcnow)
    id: str = field(default_factory=new_id)
    published_id: str | None = None  # the central signal an account's executor received it as (multi-account)

    @property
    def risk_distance(self) -> float:
        return abs(self.entry - self.sl)

    def validate(self) -> None:
        """Every order needs SL and TP on the correct side of entry (NFR-1)."""
        if not (self.sl and self.tp):
            raise ValueError("signal must carry SL and TP")
        if self.side is Side.BUY and not (self.sl < self.entry < self.tp):
            raise ValueError(f"buy needs sl < entry < tp, got {self.sl} {self.entry} {self.tp}")
        if self.side is Side.SELL and not (self.tp < self.entry < self.sl):
            raise ValueError(f"sell needs tp < entry < sl, got {self.tp} {self.entry} {self.sl}")
