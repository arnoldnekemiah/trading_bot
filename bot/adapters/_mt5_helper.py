"""Runs NEXT TO the MetaTrader5 package: imported directly by the native adapter, or shipped as source
to the Windows Python behind the rpyc bridge. Must stay self-contained (stdlib + MetaTrader5 only).

Every call returns a JSON string of plain Python data, so nothing MT5-specific (namedtuples, numpy
records, rpyc netrefs) crosses the bridge. Arguments arrive as JSON too, because the MT5 C extension
rejects proxied (netref) dicts.
"""

import json as _tb_json

try:
    import MetaTrader5 as mt5
except ImportError:  # tests / macOS side
    mt5 = None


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


def _tb_call(fn, args_json="[]", kwargs_json="{}"):
    args = _tb_json.loads(args_json)
    kwargs = _tb_json.loads(kwargs_json)
    res = getattr(mt5, fn)(*args, **kwargs)
    out = {"result": _tb_plain(res)}
    if res is None or res is False:
        out["last_error"] = list(mt5.last_error())
    return _tb_json.dumps(out)


def _tb_consts(names_json):
    return _tb_json.dumps({n: getattr(mt5, n, None) for n in _tb_json.loads(names_json)})
