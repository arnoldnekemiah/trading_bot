"""MT5 trade server return codes (MqlTradeResult.retcode). Kept here so nothing outside adapters imports MT5."""

from __future__ import annotations

CHECK_OK = 0  # order_check: the request is valid (order_send never returns 0)
REQUOTE = 10004
REJECT = 10006
CANCEL = 10007
PLACED = 10008
DONE = 10009
DONE_PARTIAL = 10010
ERROR = 10011
TIMEOUT = 10012
INVALID = 10013
INVALID_VOLUME = 10014
INVALID_PRICE = 10015
INVALID_STOPS = 10016
TRADE_DISABLED = 10017
MARKET_CLOSED = 10018
NO_MONEY = 10019
PRICE_CHANGED = 10020
PRICE_OFF = 10021
INVALID_EXPIRATION = 10022
ORDER_CHANGED = 10023
TOO_MANY_REQUESTS = 10024
NO_CHANGES = 10025
SERVER_DISABLES_AT = 10026
CLIENT_DISABLES_AT = 10027
LOCKED = 10028
FROZEN = 10029
INVALID_FILL = 10030
CONNECTION = 10031
ONLY_REAL = 10032
LIMIT_ORDERS = 10033
LIMIT_VOLUME = 10034
INVALID_ORDER = 10035
POSITION_CLOSED = 10036
INVALID_CLOSE_VOLUME = 10038
CLOSE_ORDER_EXIST = 10039
LIMIT_POSITIONS = 10040
REJECT_CANCEL = 10041
LONG_ONLY = 10042
SHORT_ONLY = 10043
CLOSE_ONLY = 10044
FIFO_CLOSE = 10045

# Local codes for failures that never reached the trade server.
LOCAL_NO_RESULT = -1  # order_send returned None (see last_error)
LOCAL_DISCONNECTED = -2
LOCAL_REFUSED = -3  # refused by our own checks
LOCAL_UNKNOWN = -4  # order_send raised (bridge timeout): the request may have reached the server, result lost
LOCAL_ACCOUNT_REFUSED = -5  # never sent: the terminal is on another login, or on a live account that is not allowed

NAMES = {v: k for k, v in globals().items() if k.isupper() and isinstance(v, int)}

SUCCESS = frozenset({DONE, PLACED, DONE_PARTIAL})
# Transient: retry with a fresh price (FR-12).
RETRYABLE = frozenset({REQUOTE, REJECT, PRICE_CHANGED, PRICE_OFF, TIMEOUT, CONNECTION, TOO_MANY_REQUESTS, LOCKED})
# AutoTrading off or trading disabled: retrying cannot help and the owner must act.
NEEDS_OWNER = frozenset({CLIENT_DISABLES_AT, SERVER_DISABLES_AT, TRADE_DISABLED})


def name(code: int) -> str:
    return NAMES.get(code, f"UNKNOWN_{code}")
