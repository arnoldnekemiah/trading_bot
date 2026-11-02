"""Adapter for the official MetaTrader5 API, reached either in-process (native, Windows VPS) or over
an rpyc classic connection to Windows Python inside MT5's Wine (MT5_BRIDGE=mt5linux on the Mac).

Both backends run bot/adapters/_mt5_helper.py next to MetaTrader5 and exchange JSON, so this class
works with plain dicts and converts them into bot.domain types.
"""

from __future__ import annotations

import contextlib
import importlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from bot.adapters.base import BAR_COLUMNS, AdapterError, SymbolUnavailable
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
)
from bot.instruments import CRYPTO_CODES

HELPER_PATH = Path(__file__).with_name("_mt5_helper.py")

CONST_NAMES = [
    "TIMEFRAME_M1", "TIMEFRAME_M5", "TIMEFRAME_M15", "TIMEFRAME_M30", "TIMEFRAME_H1", "TIMEFRAME_H4",
    "TIMEFRAME_D1", "TRADE_ACTION_DEAL", "TRADE_ACTION_SLTP", "ORDER_TYPE_BUY", "ORDER_TYPE_SELL",
    "ORDER_FILLING_FOK", "ORDER_FILLING_IOC", "ORDER_FILLING_RETURN", "ORDER_TIME_GTC",
    "ACCOUNT_TRADE_MODE_DEMO", "ACCOUNT_TRADE_MODE_CONTEST", "ACCOUNT_TRADE_MODE_REAL", "POSITION_TYPE_BUY",
    "DEAL_TYPE_BUY", "DEAL_TYPE_SELL", "DEAL_ENTRY_IN", "DEAL_ENTRY_OUT", "DEAL_ENTRY_INOUT", "DEAL_ENTRY_OUT_BY",
    "DEAL_REASON_CLIENT", "DEAL_REASON_EXPERT", "DEAL_REASON_SL", "DEAL_REASON_TP", "DEAL_REASON_SO",
    "COPY_TICKS_ALL",
]


# RES_E_INTERNAL_FAIL*: the IPC session to the terminal is dead, and it is dead for every client of the bridge.
IPC_ERRORS = frozenset(range(-10005, -9999))


class NativeBackend:
    """In-process MetaTrader5 (Windows only)."""

    def __init__(self) -> None:
        self._h = importlib.import_module("bot.adapters._mt5_helper")
        if self._h.mt5 is None:
            raise AdapterError("MetaTrader5 package is not installed (native bridge needs Windows Python with "
                               "`pip install -e '.[native]'`; on a Mac use MT5_BRIDGE=mt5linux)")

    def call(self, fn: str, *args: Any, **kwargs: Any) -> dict:
        return json.loads(self._h._tb_call(fn, json.dumps(args), json.dumps(kwargs)))

    def consts(self, names: list[str]) -> dict:
        return json.loads(self._h._tb_consts(json.dumps(names)))

    def close(self) -> None:
        with contextlib.suppress(Exception):  # single process: closing the backend ends the terminal session
            self.call("shutdown")


class RpycBackend:
    """rpyc classic connection to Windows Python in MT5's Wine (bridge/start_bridge.sh)."""

    def __init__(self, host: str, port: int, timeout: float = 30.0) -> None:
        try:
            from rpyc.core.service import ClassicClient
            from rpyc.utils import factory
        except ImportError as e:  # pragma: no cover
            raise AdapterError("rpyc is not installed: pip install -e '.[bridge]'") from e
        try:
            # ClassicClient: we drive the Windows side; it gets no access to this Mac process.
            self._conn = factory.connect(host, port, ClassicClient, keepalive=True,
                                         config={"sync_request_timeout": timeout})
            self._conn.execute(HELPER_PATH.read_text())
            self._call = self._conn.namespace["_tb_call"]
            self._consts = self._conn.namespace["_tb_consts"]
        except Exception as e:
            raise AdapterError(f"bridge connect to {host}:{port} failed: {e}") from e

    def call(self, fn: str, *args: Any, **kwargs: Any) -> dict:
        try:
            return json.loads(self._call(fn, json.dumps(args), json.dumps(kwargs)))
        except Exception as e:
            raise AdapterError(f"bridge call {fn} failed: {e}") from e

    def consts(self, names: list[str]) -> dict:
        try:
            return json.loads(self._consts(json.dumps(names)))
        except Exception as e:
            raise AdapterError(f"bridge consts failed: {e}") from e

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._conn.close()


def empty_frame(columns: list[str] | None = None) -> pd.DataFrame:
    """No rows, but the same UTC `time` index as a filled frame, so callers can still compare or slice it by time
    (a plain empty frame raised in the paper tracker when no new M1 bar had closed yet)."""
    return pd.DataFrame(columns=columns, index=pd.DatetimeIndex([], tz="UTC", name="time"))


def records_frame(data: Any, offset_s: int, time_col: str = "time", unit: str = "s") -> pd.DataFrame:
    if not data or not data.get("rows"):
        return empty_frame()
    df = pd.DataFrame(data["rows"], columns=data["__records__"])
    scale = 1 if unit == "s" else 1000
    df.index = pd.to_datetime(df[time_col] - offset_s * scale, unit=unit, utc=True)
    df.index.name = "time"
    return df


class MT5ApiAdapter:
    def __init__(self, backend_factory, *, name: str, path: str | None = None, login: int | None = None,
                 password: str | None = None, server: str | None = None, server_utc_offset_hours: float | None = None):
        self.name = name
        self._backend_factory = backend_factory
        self._b: NativeBackend | RpycBackend | None = None
        self._init_kwargs = {k: v for k, v in
                             {"path": path, "login": login, "password": password, "server": server}.items() if v}
        self._fixed_offset = None if server_utc_offset_hours is None else int(server_utc_offset_hours * 3600)
        self.offset_s = 0
        self.c: dict[str, int] = {}
        self._last_error: tuple[int, str] = (0, "")
        self.session_suspect = False  # an IPC error was seen: the shared terminal session must be reset
        self.fallbacks = 0  # trade calls the helper had to retry with named fields

    # ------------------------------------------------------------------ plumbing

    def _call(self, fn: str, *args: Any, **kwargs: Any) -> Any:
        if self._b is None:
            raise AdapterError("not connected")
        out = self._b.call(fn, *args, **kwargs)
        if "last_error" in out:
            self._last_error = tuple(out["last_error"])  # type: ignore[assignment]
            if self._last_error[0] in IPC_ERRORS:
                self.session_suspect = True
        if out.get("fallback"):
            self.fallbacks += 1
        return out["result"]

    def _must(self, fn: str, *args: Any, **kwargs: Any) -> Any:
        res = self._call(fn, *args, **kwargs)
        if res is None:
            raise AdapterError(f"{fn} returned None: {self._last_error}")
        return res

    def connect(self) -> None:
        """Attach to the running terminal first; log in with .env credentials only when it is not already on
        the configured account (avoids re-login churn and never sends the password needlessly).

        Over the rpyc bridge the terminal session is shared by every client (the bot and any script), so it is
        reset (mt5.shutdown + initialize) only when this client saw it die or a plain initialize fails."""
        self._close_backend()
        self._b = self._backend_factory()
        path = {"path": self._init_kwargs["path"]} if self._init_kwargs.get("path") else {}
        reset = self.session_suspect
        if reset:
            self._reset_session()
        attached = self._call("initialize", **path)
        if not attached and not reset:
            self._reset_session()
            attached = self._call("initialize", **path)
        want = self._init_kwargs.get("login")
        if attached and want:
            acc = self._call("account_info")
            if not acc or acc.get("login") != want:
                creds = {k: v for k, v in self._init_kwargs.items() if k in ("password", "server")}
                attached = self._call("login", want, **creds)
        elif not attached and want:
            attached = self._call("initialize", **self._init_kwargs)
        if not attached:
            err = self._last_error
            self._close_backend()
            raise AdapterError(f"initialize/login failed: {err}")
        self.c = self._b.consts(CONST_NAMES)
        self.offset_s = self._fixed_offset if self._fixed_offset is not None else self._detect_offset()

    def _reset_session(self) -> None:
        """mt5.shutdown(), only when the shared session is known or suspected dead (then it is dead for all)."""
        with contextlib.suppress(Exception):
            self._call("shutdown")
        self.session_suspect = False

    def _close_backend(self) -> None:
        if self._b is not None:
            with contextlib.suppress(Exception):
                self._b.close()
        self._b = None

    def shutdown(self) -> None:
        """Close this client's backend. Over rpyc the terminal session stays up for the other clients (the
        running bot); the native backend ends it itself."""
        self._close_backend()

    def ping(self) -> bool:
        """Cheap liveness check; the reason for a failure is left in last_error()."""
        try:
            info = self._call("terminal_info")
        except AdapterError as e:
            self._last_error = (-1, f"bridge: {e}")
            return False
        if not info:
            return False  # terminal_info returned None: last_error already holds the package's reason
        if not info.get("connected"):
            self._last_error = (0, "terminal is not connected to the trade server")
            return False
        return True

    def last_error(self) -> tuple[int, str]:
        return self._last_error

    def _detect_offset(self) -> int:
        """Broker server time minus UTC, from the freshest tick among visible symbols (0 if unclear)."""
        names = [s["name"] for s in (self._call("symbols_get") or []) if s.get("visible")][:50]
        latest = 0
        for n in names:
            t = self._call("symbol_info_tick", n)
            if t:
                latest = max(latest, int(t["time"]))
        if not latest:
            return 0
        delta = latest - int(datetime.now(UTC).timestamp())
        rounded = round(delta / 1800) * 1800
        return rounded if abs(delta - rounded) < 120 else 0

    def _to_utc(self, server_ts: float) -> datetime:
        return datetime.fromtimestamp(server_ts - self.offset_s, tz=UTC)

    def _server_ts(self, dt: datetime) -> int:
        return int(dt.timestamp()) + self.offset_s

    def _tf(self, timeframe: str) -> int:
        return self.c[f"TIMEFRAME_{timeframe}"]

    # ------------------------------------------------------------------ info

    def account_info(self) -> AccountInfo:
        a = self._must("account_info")
        modes = {self.c["ACCOUNT_TRADE_MODE_DEMO"]: AccountTradeMode.DEMO,
                 self.c["ACCOUNT_TRADE_MODE_CONTEST"]: AccountTradeMode.CONTEST}
        mode = modes.get(a["trade_mode"], AccountTradeMode.REAL)
        return AccountInfo(login=a["login"], server=a["server"], currency=a["currency"], balance=a["balance"],
                           equity=a["equity"], margin=a["margin"], margin_free=a["margin_free"],
                           leverage=a["leverage"], trade_mode=mode, trade_allowed=bool(a["trade_allowed"]),
                           trade_expert=bool(a["trade_expert"]))

    def terminal_info(self) -> TerminalInfo:
        t = self._must("terminal_info")
        return TerminalInfo(connected=bool(t["connected"]), trade_allowed=bool(t["trade_allowed"]),
                            name=t.get("name", ""), build=t.get("build", 0))

    def symbol_names(self) -> list[str]:
        return [s["name"] for s in self._must("symbols_get")]

    def symbol_spec(self, name: str, base: str) -> SymbolSpec:
        self._call("symbol_select", name, True)
        s = self._must("symbol_info", name)
        path = (s.get("path") or "").lower()
        if "crypto" in path or s.get("currency_base") in CRYPTO_CODES:
            category = "crypto"
        elif "forex" in path or (len(base) == 6 and base.isalpha()):
            category = "forex"
        else:
            category = "other"
        tick_value = s.get("trade_tick_value_loss") or s["trade_tick_value"]
        return SymbolSpec(
            name=name, base=base, digits=s["digits"], point=s["point"], tick_size=s["trade_tick_size"],
            tick_value=tick_value, contract_size=s["trade_contract_size"], volume_min=s["volume_min"],
            volume_max=s["volume_max"], volume_step=s["volume_step"], stops_level=s["trade_stops_level"],
            freeze_level=s["trade_freeze_level"], filling_flags=s["filling_mode"], swap_long=s["swap_long"],
            swap_short=s["swap_short"], swap_mode=s["swap_mode"], swap_rollover3days=s["swap_rollover3days"],
            currency_profit=s["currency_profit"], currency_margin=s["currency_margin"], category=category,
            visible=bool(s["visible"]), trade_allowed=s.get("trade_mode", 4) != 0,
        )

    def tick(self, name: str) -> Tick:
        t = self._call("symbol_info_tick", name)
        if t is None:  # "Not found": not in this account's Market Watch yet; select it once and ask again
            self._call("symbol_select", name, True)
            t = self._call("symbol_info_tick", name)
        if t is None:
            raise SymbolUnavailable(f"symbol_info_tick {name} returned None: {self._last_error}")
        ts = t["time_msc"] / 1000 if t.get("time_msc") else t["time"]
        return Tick(name, self._to_utc(ts), t["bid"], t["ask"])

    def server_time(self) -> datetime:
        return datetime.now(UTC)

    # ------------------------------------------------------------------ history

    def bars(self, name: str, timeframe: str, start_pos: int, count: int) -> pd.DataFrame:
        data = self._call("copy_rates_from_pos", name, self._tf(timeframe), start_pos, count)
        df = records_frame(data, self.offset_s)
        return df[BAR_COLUMNS] if len(df) else empty_frame(BAR_COLUMNS)

    def bars_range(self, name: str, timeframe: str, start: datetime, end: datetime) -> pd.DataFrame:
        data = self._call("copy_rates_range", name, self._tf(timeframe), self._server_ts(start), self._server_ts(end))
        df = records_frame(data, self.offset_s)
        return df[BAR_COLUMNS] if len(df) else empty_frame(BAR_COLUMNS)

    def ticks_range(self, name: str, start: datetime, end: datetime) -> pd.DataFrame:
        data = self._call("copy_ticks_range", name, self._server_ts(start), self._server_ts(end),
                          self.c["COPY_TICKS_ALL"])
        df = records_frame(data, self.offset_s, time_col="time_msc", unit="ms")
        return df[["bid", "ask"]] if len(df) else empty_frame(["bid", "ask"])

    def positions(self) -> list[Position]:
        out = []
        for p in self._call("positions_get") or []:
            side = Side.BUY if p["type"] == self.c["POSITION_TYPE_BUY"] else Side.SELL
            out.append(Position(ticket=p["ticket"], symbol=p["symbol"], side=side, volume=p["volume"],
                                price_open=p["price_open"], sl=p["sl"], tp=p["tp"], time=self._to_utc(p["time"]),
                                magic=p["magic"], comment=p["comment"], profit=p["profit"], swap=p["swap"],
                                price_current=p["price_current"]))
        return out

    def history_deals(self, start: datetime, end: datetime, position: int | None = None) -> list[Deal]:
        if position is not None:
            raw = self._call("history_deals_get", position=position)
        else:
            raw = self._call("history_deals_get", self._server_ts(start), self._server_ts(end))
        entries = {self.c["DEAL_ENTRY_IN"]: DealEntry.IN, self.c["DEAL_ENTRY_OUT"]: DealEntry.OUT,
                   self.c["DEAL_ENTRY_INOUT"]: DealEntry.INOUT, self.c["DEAL_ENTRY_OUT_BY"]: DealEntry.OUT_BY}
        reasons = {self.c["DEAL_REASON_CLIENT"]: DealReason.CLIENT, self.c["DEAL_REASON_EXPERT"]: DealReason.EXPERT,
                   self.c["DEAL_REASON_SL"]: DealReason.SL, self.c["DEAL_REASON_TP"]: DealReason.TP,
                   self.c["DEAL_REASON_SO"]: DealReason.STOP_OUT}
        out = []
        for d in raw or []:
            if d["type"] not in (self.c["DEAL_TYPE_BUY"], self.c["DEAL_TYPE_SELL"]):
                continue  # balance/credit operations
            out.append(Deal(ticket=d["ticket"], order=d["order"], position_id=d["position_id"], symbol=d["symbol"],
                            side=Side.BUY if d["type"] == self.c["DEAL_TYPE_BUY"] else Side.SELL,
                            entry=entries.get(d["entry"], DealEntry.IN), volume=d["volume"], price=d["price"],
                            time=self._to_utc(d["time"]), magic=d["magic"], comment=d["comment"],
                            profit=d["profit"], commission=d["commission"], swap=d["swap"], fee=d.get("fee", 0.0),
                            reason=reasons.get(d["reason"], DealReason.OTHER)))
        return out

    # ------------------------------------------------------------------ trading

    def _request(self, r: OrderRequest) -> dict:
        filling = {Filling.FOK: "ORDER_FILLING_FOK", Filling.IOC: "ORDER_FILLING_IOC",
                   Filling.RETURN: "ORDER_FILLING_RETURN"}[r.filling]
        if r.action is OrderAction.MODIFY:
            return {"action": self.c["TRADE_ACTION_SLTP"], "symbol": r.symbol, "position": r.position,
                    "sl": r.sl, "tp": r.tp, "magic": r.magic}
        req = {"action": self.c["TRADE_ACTION_DEAL"], "symbol": r.symbol, "volume": r.volume,
               "type": self.c["ORDER_TYPE_BUY"] if r.side is Side.BUY else self.c["ORDER_TYPE_SELL"],
               "price": r.price, "deviation": r.deviation, "magic": r.magic, "comment": r.comment[:31],
               "type_time": self.c["ORDER_TIME_GTC"], "type_filling": self.c[filling]}
        if r.action is OrderAction.OPEN:
            req.update(sl=r.sl, tp=r.tp)
        else:
            req["position"] = r.position
        return req

    @staticmethod
    def _result(res: dict | None, fallback_err: tuple[int, str]) -> OrderResult:
        from bot import retcodes as rc

        if not res:
            return OrderResult(retcode=rc.LOCAL_NO_RESULT, comment=f"last_error={fallback_err}")
        return OrderResult(retcode=res.get("retcode", rc.LOCAL_NO_RESULT), comment=res.get("comment", ""),
                           order=res.get("order", 0), deal=res.get("deal", 0), volume=res.get("volume", 0.0),
                           price=res.get("price", 0.0), bid=res.get("bid", 0.0), ask=res.get("ask", 0.0),
                           raw={k: v for k, v in res.items() if k != "request"})

    def order_check(self, request: OrderRequest) -> OrderResult:
        return self._result(self._call("order_check", self._request(request)), self._last_error)

    def order_send(self, request: OrderRequest) -> OrderResult:
        return self._result(self._call("order_send", self._request(request)), self._last_error)

    def loss_per_lot(self, name: str, side: str, price_open: float, price_sl: float) -> float | None:
        action = self.c["ORDER_TYPE_BUY"] if side == Side.BUY.value else self.c["ORDER_TYPE_SELL"]
        res = self._call("order_calc_profit", action, name, 1.0, price_open, price_sl)
        return abs(res) if res is not None else None


def rpyc_adapter(settings) -> MT5ApiAdapter:
    host, port, timeout = settings.mt5_bridge_host, settings.mt5_bridge_port, settings.mt5_bridge_timeout_s
    return MT5ApiAdapter(lambda: RpycBackend(host, port, timeout), name="mt5linux", **_init_args(settings))


def native_adapter(settings) -> MT5ApiAdapter:
    return MT5ApiAdapter(NativeBackend, name="native", **_init_args(settings))


def _init_args(settings) -> dict:
    return {"path": settings.mt5_path, "login": settings.mt5_login,
            "password": settings.mt5_password.get_secret_value() if settings.mt5_password else None,
            "server": settings.mt5_server, "server_utc_offset_hours": settings.mt5_server_utc_offset_hours}
