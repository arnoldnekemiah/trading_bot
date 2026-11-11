"""Display helpers: Kampala time (UTC+3) and broker time (NFR-8); everything is stored in UTC."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo(os.environ.get("DISPLAY_TZ", "Africa/Kampala"))


def missing(v) -> bool:
    """None, "" and the NaN / NaT pandas puts in a column for an open trade's close time."""
    return v is None or v == "" or v != v  # NaN and NaT are the only values unequal to themselves


def parse(ts: str | None) -> datetime | None:
    if missing(ts):
        return None
    dt = datetime.fromisoformat(ts)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def local(ts: str | datetime | None, with_tz: bool = True) -> str:
    if missing(ts):
        return "-"
    dt = parse(ts) if isinstance(ts, str) else ts
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S") + (" EAT" if with_tz else "")


def short(ts: str | datetime | None) -> str:
    """Kampala month-day and minute for tables: '10-28 13:00'."""
    s = local(ts, with_tz=False)
    return s if s == "-" else s[5:16]


def broker(ts: str | None, offset_s: int = 0) -> str:
    dt = parse(ts)
    if dt is None:
        return "-"
    return (dt + timedelta(seconds=offset_s)).strftime("%Y-%m-%d %H:%M:%S") + " broker"


def price(v: float | None) -> str:
    """A quote with its own precision: 4,046.807 / 1.11296 / 81,282.95."""
    if missing(v):
        return "-"
    return f"{v:,.5f}".rstrip("0").rstrip(".")


def money(v: float | None, ccy: str = "") -> str:
    return "-" if v is None else f"{v:,.2f} {ccy}".strip()


def pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:.1f}%"


def num(v: float | None, digits: int = 2) -> str:
    return "-" if v is None else f"{v:,.{digits}f}"


def age(seconds: float | None) -> str:
    """How long ago, in the largest unit that reads well: 45 s, 6 min, 3 h, 2 d."""
    if seconds is None:
        return "-"
    s = max(0.0, float(seconds))
    if s < 90:
        return f"{s:.0f} s"
    if s < 5400:
        return f"{s / 60:.0f} min"
    if s < 2 * 86400:
        return f"{s / 3600:.0f} h"
    return f"{s / 86400:.0f} d"
