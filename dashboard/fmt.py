"""Display helpers: Kampala time (UTC+3) and broker time (NFR-8); everything is stored in UTC."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo(os.environ.get("DISPLAY_TZ", "Africa/Kampala"))


def parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    dt = datetime.fromisoformat(ts)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def local(ts: str | datetime | None, with_tz: bool = True) -> str:
    dt = parse(ts) if isinstance(ts, str) or ts is None else ts
    if dt is None:
        return "-"
    return dt.astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S") + (" EAT" if with_tz else "")


def broker(ts: str | None, offset_s: int = 0) -> str:
    dt = parse(ts)
    if dt is None:
        return "-"
    return (dt + timedelta(seconds=offset_s)).strftime("%Y-%m-%d %H:%M:%S") + " broker"


def money(v: float | None, ccy: str = "") -> str:
    return "-" if v is None else f"{v:,.2f} {ccy}".strip()


def pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:.1f}%"


def num(v: float | None, digits: int = 2) -> str:
    return "-" if v is None else f"{v:,.{digits}f}"
