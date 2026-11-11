"""The one interface the bot uses for MT5 (FR-1, FR-2, FR-3).

- picks the adapter from MT5_BRIDGE, reconnects with exponential backoff, exposes connection state;
- refuses non-demo accounts unless ALLOW_LIVE=true;
- an executor (expect_login) trades only a terminal on its own account's MT5 login, checked at connect and before
  every order;
- maps our symbol names (EURUSD) to broker names (EURUSDm) discovered each session, never hardcoded;
- serializes every MT5 call (the MetaTrader5 package is not thread-safe) and logs each call + retcode;
- inside a loop step (begin_step) positions and server time are read once: the bridge answers each call over
  Wine/rpyc, so the loop asks for the same snapshot only once per step (every order_send clears it);
- counts calls and their latency per name; a summary is logged at INFO every CALL_SUMMARY_S.
"""

from __future__ import annotations

import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from enum import StrEnum
from typing import Any

import pandas as pd
from loguru import logger

from bot import retcodes as rc
from bot.adapters.base import AdapterError, MT5Adapter, SymbolUnavailable
from bot.domain import (
    AccountInfo,
    AccountTradeMode,
    Deal,
    OrderRequest,
    OrderResult,
    Position,
    SymbolSpec,
    TerminalInfo,
    Tick,
)

CALL_SUMMARY_S = 60.0


class ConnectionState(StrEnum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"


class LiveAccountRefused(RuntimeError):
    pass


class WrongLogin(RuntimeError):
    """The terminal is on another MT5 login than the executor's account: no order may reach it."""


# order_send refuses before anything reaches the terminal. Deliberately not AdapterErrors: the order manager would
# report "result unknown" for an order that was never sent (FR-54)
ORDER_REFUSALS = (WrongLogin, LiveAccountRefused)


class NotConnected(AdapterError):
    pass


_SUFFIX = re.compile(r"^[._-]?[a-z0-9]{0,4}$")


def resolve_symbol(base: str, names: list[str]) -> str:
    """Broker name for `base`: exact match, else base + short lowercase suffix (EURUSDm, EURUSD.r).
    Uppercase continuations are different instruments (BTCUSDT is not BTCUSD)."""
    if base in names:
        return base
    candidates = sorted((n for n in names if n.startswith(base) and _SUFFIX.match(n[len(base):])), key=len)
    if not candidates:
        raise KeyError(f"no broker symbol for {base}")
    return candidates[0]


class MT5Client:
    def __init__(self, adapter: MT5Adapter, *, allow_live: bool = False, sleep: Callable[[float], None] = time.sleep,
                 backoff_base: float = 1.0, backoff_max: float = 60.0,
                 on_state_change: Callable[[ConnectionState, ConnectionState], None] | None = None,
                 expect_login: int | None = None, live_refusal: str = "ALLOW_LIVE is not true"):
        self.adapter = adapter
        self.allow_live = allow_live
        self.live_refusal = live_refusal  # why live is not allowed, in the refusal message
        # an executor: the MT5 login its terminal must be on (it only attaches; whoever logged the terminal in may
        # switch it to another account, and then this one must not trade it)
        self.expect_login = expect_login
        self._sleep = sleep
        self._backoff_base, self._backoff_max = backoff_base, backoff_max
        self._on_state_change = on_state_change
        self._lock = threading.RLock()
        self.state = ConnectionState.DISCONNECTED
        self.account: AccountInfo | None = None
        self._names: dict[str, str] = {}  # base -> broker
        self._unknown: set[str] = set()  # bases this broker does not list (this session): no symbols_get each time
        self._bases: dict[str, str] = {}  # broker -> base
        self._specs: dict[str, SymbolSpec] = {}
        self._step: dict[str, Any] | None = None  # per-step snapshot (positions, server time); None = no caching
        self.calls: dict[str, int] = defaultdict(int)  # MT5 calls by name since start (budget tests, summaries)
        self._window: dict[str, list[float]] = defaultdict(list)  # call latencies (ms) since the last summary
        self._window_start = time.monotonic()

    def begin_step(self) -> None:
        """A new loop step: positions and server time are read again, once, for the whole step."""
        self._step = {}

    def end_step(self) -> None:
        self._step = None

    def _forget_step(self) -> None:
        if self._step is not None:
            self._step.clear()

    # ------------------------------------------------------------------ connection

    def _set_state(self, new: ConnectionState) -> None:
        old, self.state = self.state, new
        self._forget_step()
        if old != new:
            logger.info("mt5 connection {} -> {}", old.value, new.value)
            if self._on_state_change:
                self._on_state_change(old, new)

    def login_problem(self, acc: AccountInfo) -> str | None:
        if self.expect_login and acc.login != self.expect_login:
            return f"terminal is logged in to {acc.login or 'no account'}, not {self.expect_login}"
        return None

    def check_account(self, acc: AccountInfo) -> None:
        if acc.trade_mode is not AccountTradeMode.DEMO and not self.allow_live:
            raise LiveAccountRefused(
                f"account {acc.login} on {acc.server} is {acc.trade_mode.value}; refusing ({self.live_refusal})")

    def connect(self, attempts: int | None = None) -> bool:
        """Connect with exponential backoff. attempts=None retries forever. Raises LiveAccountRefused."""
        attempt = 0
        while True:
            attempt += 1
            self._set_state(ConnectionState.CONNECTING)
            try:
                with self._lock:
                    self.adapter.connect()
                    acc = self.adapter.account_info()
                if problem := self.login_problem(acc):
                    raise AdapterError(f"{problem} (still logging in?)")
                self.check_account(acc)
                self.account = acc
                self._names.clear()
                self._unknown.clear()
                self._bases.clear()
                self._specs.clear()  # contract specs are re-read every session (FR-2)
                self._set_state(ConnectionState.CONNECTED)
                logger.info("connected via {} to {} on {} ({})", self.adapter.name, acc.login, acc.server,
                            acc.trade_mode.value)
                return True
            except LiveAccountRefused:
                self.adapter.shutdown()
                self._set_state(ConnectionState.DISCONNECTED)
                raise
            except AdapterError as e:
                self._set_state(ConnectionState.DISCONNECTED)
                delay = min(self._backoff_base * 2 ** (attempt - 1), self._backoff_max)
                logger.warning("mt5 connect attempt {} failed: {} (last_error={})", attempt, e,
                               self.adapter.last_error())
                if attempts is not None and attempt >= attempts:
                    return False
                self._sleep(delay)

    def shutdown(self) -> None:
        with self._lock:
            self.adapter.shutdown()
        self._set_state(ConnectionState.DISCONNECTED)

    @property
    def connected(self) -> bool:
        return self.state is ConnectionState.CONNECTED

    def healthy(self) -> bool:
        """Ping bridge + terminal; flips state to DISCONNECTED if it fails."""
        if not self.connected:
            return False
        with self._lock:
            ok = self.adapter.ping()
        if not ok:
            logger.warning("mt5 health check failed: {}", self.adapter.last_error())
            self._set_state(ConnectionState.DISCONNECTED)
        return ok

    def _call(self, name: str, fn: Callable[..., Any], *args: Any) -> Any:
        if not self.connected:
            raise NotConnected(f"{name}: not connected")
        t0 = time.perf_counter()
        self.calls[name] += 1
        try:
            with self._lock:
                result = fn(*args)
        except SymbolUnavailable as e:  # one instrument, not the link: the connection stays up
            logger.bind(mt5_call=name).warning("mt5 {} failed for one instrument: {}", name, e)
            raise
        except AdapterError as e:
            logger.bind(mt5_call=name).error("mt5 {} failed: {}", name, e)
            self._set_state(ConnectionState.DISCONNECTED)
            raise
        ms = round((time.perf_counter() - t0) * 1000, 1)
        logger.bind(mt5_call=name, ms=ms).debug("mt5 {}", name)
        self._window[name].append(ms)
        if time.monotonic() - self._window_start >= CALL_SUMMARY_S:
            self._summarize()
        return result

    def _summarize(self) -> None:
        """One INFO line per minute: calls and p95 latency per MT5 call (DEBUG logs every single call)."""
        secs = time.monotonic() - self._window_start
        parts = []
        for name, ms in sorted(self._window.items(), key=lambda kv: -len(kv[1])):
            ms.sort()
            parts.append(f"{name} {len(ms)} (p95 {ms[min(len(ms) - 1, int(len(ms) * 0.95))]:g} ms, "
                         f"max {ms[-1]:g})")
        if parts:
            logger.bind(mt5_summary=True).info("mt5 calls in the last {:.0f} s: {}", secs, "; ".join(parts))
        self._window.clear()
        self._window_start = time.monotonic()

    # ------------------------------------------------------------------ symbols

    def broker_name(self, base: str) -> str:
        if base in self._unknown:
            raise KeyError(f"{base}: not listed by this broker")
        if base not in self._names:
            names = self._call("symbols_get", self.adapter.symbol_names)
            try:
                broker = resolve_symbol(base, names)
            except KeyError:
                self._unknown.add(base)
                raise
            self._names[base], self._bases[broker] = broker, base
        return self._names[base]

    def base_name(self, broker: str) -> str:
        return self._bases.get(broker, broker)

    def spec(self, base: str) -> SymbolSpec:
        if base not in self._specs:
            self._specs[base] = self._call("symbol_info", self.adapter.symbol_spec, self.broker_name(base), base)
        return self._specs[base]

    # ------------------------------------------------------------------ data

    def account_info(self) -> AccountInfo:
        self.account = self._call("account_info", self.adapter.account_info)
        return self.account

    def terminal_info(self) -> TerminalInfo:
        return self._call("terminal_info", self.adapter.terminal_info)

    def tick(self, base: str) -> Tick:
        t = self._call("symbol_info_tick", self.adapter.tick, self.broker_name(base))
        return replace(t, symbol=base)

    def bars(self, base: str, timeframe: str, start_pos: int, count: int) -> pd.DataFrame:
        return self._call("copy_rates_from_pos", self.adapter.bars, self.broker_name(base), timeframe, start_pos, count)

    def bars_range(self, base: str, timeframe: str, start: datetime, end: datetime) -> pd.DataFrame:
        return self._call("copy_rates_range", self.adapter.bars_range, self.broker_name(base), timeframe, start, end)

    def ticks_range(self, base: str, start: datetime, end: datetime) -> pd.DataFrame:
        return self._call("copy_ticks_range", self.adapter.ticks_range, self.broker_name(base), start, end)

    def _cached(self, key: str, name: str, fn: Callable[[], Any]) -> Any:
        if self._step is not None and key in self._step:
            return self._step[key]
        out = self._call(name, fn)
        if self._step is not None:
            self._step[key] = out
        return out

    def server_time(self) -> datetime:
        return self._cached("server_time", "server_time", self.adapter.server_time)

    def positions(self, magics: set[int] | None = None) -> list[Position]:
        out = self._cached("positions", "positions_get", self.adapter.positions)
        return [replace(p, symbol=self.base_name(p.symbol)) for p in out if magics is None or p.magic in magics]

    def deals(self, start: datetime, end: datetime, position: int | None = None) -> list[Deal]:
        out = self._call("history_deals_get", self.adapter.history_deals, start, end, position)
        return [replace(d, symbol=self.base_name(d.symbol)) for d in out]

    def loss_per_lot(self, base: str, side: str, price_open: float, price_sl: float) -> float | None:
        return self._call("order_calc_profit", self.adapter.loss_per_lot, self.broker_name(base), side, price_open,
                          price_sl)

    # ------------------------------------------------------------------ trading

    def order_check(self, request: OrderRequest) -> OrderResult:
        req = replace(request, symbol=self.broker_name(request.symbol))
        res = self._call("order_check", self.adapter.order_check, req)
        logger.bind(mt5_call="order_check", retcode=res.retcode).info(
            "order_check {} {} -> {} {}", req.action.value, req.symbol, res.retcode, res.comment)
        return res

    def order_send(self, request: OrderRequest) -> OrderResult:
        req = replace(request, symbol=self.broker_name(request.symbol))
        if self.account is not None:
            if problem := self.login_problem(self.account):
                raise WrongLogin(f"order refused: {problem}")
            self.check_account(self.account)
        self._forget_step()  # positions change: the next read in this step goes to the terminal
        try:
            res = self._call("order_send", self.adapter.order_send, req)
        finally:
            self._forget_step()
        logger.bind(mt5_call="order_send", retcode=res.retcode).info(
            "order_send {} {} {} {} @ {} sl={} tp={} -> {} ({}) {}", req.action.value, req.side.value, req.volume,
            req.symbol, req.price, req.sl, req.tp, res.retcode, rc.name(res.retcode), res.comment)
        return res
