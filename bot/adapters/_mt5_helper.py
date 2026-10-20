"""Runs NEXT TO the MetaTrader5 package: imported directly by the native adapter, or shipped as source
to the Windows Python behind the rpyc bridge. Must stay self-contained (stdlib + MetaTrader5 only).

Every call returns a JSON string of plain Python data, so nothing MT5-specific (namedtuples, numpy
records, rpyc netrefs) crosses the bridge. Arguments arrive as JSON too, because the MT5 C extension
rejects proxied (netref) dicts.

Calling convention: positional arguments are passed positionally, keyword arguments only when there are
any. MetaTrader5 5.0.6xxx refuses order_check/order_send when a keyword mapping is passed beside the
request dict, EVEN AN EMPTY ONE (last_error (-2, 'Unnamed arguments not allowed')), so `f(*args, **{})`
is never used. Should a trade call still be refused with -2, it is retried once with the request's fields
as named arguments: -2 is the argument parser's refusal before any request is dispatched, so the retry can
never send an order twice.

Every rpyc connection shares the ONE MetaTrader5 session of this Windows process, and the package is not
thread-safe: calls are serialized with a lock stored on the MetaTrader5 module object itself, which every
connection's namespace sees through sys.modules.
"""

import json as _tb_json
import threading as _tb_threading

try:
    import MetaTrader5 as mt5
except ImportError:  # tests / macOS side
    mt5 = None

_TB_ORDER_FUNCTIONS = ("order_check", "order_send")
_TB_INVALID_PARAMS = -2  # RES_E_INVALID_PARAMS: refused by the argument parser, nothing was dispatched
_TB_LOCK_TIMEOUT_S = 25.0  # below the Mac side's 30 s sync_request_timeout
_TB_BUSY = (-10005, "mt5 busy: another bridge client holds the lock")  # RES_E_INTERNAL_FAIL_TIMEOUT


def _tb_shared_lock():
    """One lock per process, stored on the MetaTrader5 module (shared by every rpyc connection)."""
    lock = getattr(mt5, "_tb_lock", None)
    if lock is None:
        lock = _tb_threading.Lock()
        try:
            lock = vars(mt5).setdefault("_tb_lock", lock)  # atomic under the GIL for a real module
        except (AttributeError, TypeError):  # test fakes: a class has a read-only __dict__ proxy
            mt5._tb_lock = lock
            lock = mt5._tb_lock
    return lock


def _tb_plain(x):
    if x is None or isinstance(x, (bool, int, float, str)):
        return x
    if hasattr(x, "_asdict"):
        return {k: _tb_plain(v) for k, v in x._asdict().items()}
    if hasattr(x, "dtype") and hasattr(x, "tolist"):
        names = getattr(x.dtype, "names", None)
        if names:
            return {"__records__": list(names), "rows": x.tolist()}
        return x.tolist()
    if isinstance(x, (list, tuple)):
        return [_tb_plain(v) for v in x]
    if isinstance(x, dict):
        return {str(k): _tb_plain(v) for k, v in x.items()}
    return str(x)


def _tb_invoke(f, args, kwargs):
    """Never pass an empty keyword mapping (see the module docstring)."""
    if kwargs:
        return f(*args, **kwargs)
    return f(*args)


def _tb_refused_request(fn, res, args, kwargs):
    """True when a trade call with one positional request dict was refused by the argument parser (-2)."""
    return (res is None and fn in _TB_ORDER_FUNCTIONS and not kwargs and len(args) == 1
            and isinstance(args[0], dict) and list(mt5.last_error())[0] == _TB_INVALID_PARAMS)


def _tb_call(fn, args_json="[]", kwargs_json="{}"):
    args = _tb_json.loads(args_json)
    kwargs = _tb_json.loads(kwargs_json)
    f = getattr(mt5, fn)
    lock = _tb_shared_lock()
    if not lock.acquire(timeout=_TB_LOCK_TIMEOUT_S):
        return _tb_json.dumps({"result": None, "last_error": list(_TB_BUSY)})
    try:
        res = _tb_invoke(f, args, kwargs)
        out = {"result": _tb_plain(res)}
        if _tb_refused_request(fn, res, args, kwargs):
            print(f"mt5 {fn} refused the positional request {list(mt5.last_error())}; retrying with named fields",
                  flush=True)
            res = f(**args[0])
            out = {"result": _tb_plain(res), "fallback": "named_fields"}
        if res is None or res is False:
            out["last_error"] = list(mt5.last_error())
        return _tb_json.dumps(out)
    finally:
        lock.release()


def _tb_consts(names_json):
    return _tb_json.dumps({n: getattr(mt5, n, None) for n in _tb_json.loads(names_json)})
