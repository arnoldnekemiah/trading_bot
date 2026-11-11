"""Cached API reads several pages share (keyed by API, session and account, so one user never sees another's).
Strategy configs, lab verdicts, spread caps and the active profile change rarely: a minute is fresh enough, and
clear() empties them after the dashboard itself saved a change."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import streamlit as st

from dashboard import tables
from dashboard.client import Api, ApiError
from dashboard.common import cache_key


@st.cache_data(ttl=1, show_spinner=False)
def _status(_api: Api, key: tuple) -> dict:
    return _api.get("/status") or {}


def status(api: Api, strict: bool = False) -> dict | None:
    """The bot's status of the account `api` addresses (GET /status), read ONCE per page run however many parts of
    the page ask (the Live panel, its controls, the sidebar: three separate reads before FR-55). Kept for a second
    only, so every 2 s refresh of the Live page reads it fresh. None when it could not be read; with `strict` the
    error is raised instead (an error is never kept)."""
    try:
        return _status(api, cache_key(api))
    except ApiError:
        if strict:
            raise
        return None


def clear_status() -> None:
    """After a command: the next read shows what the bot made of it."""
    _status.clear()


@st.cache_data(ttl=60, show_spinner=False)
def _configs(_api: Api, key: tuple) -> dict[str, dict]:
    """Every active config from ONE request (GET /configs/active, FR-57). The pairs each strategy trades, every
    config and the spread caps were three cached reads that asked for the list and then for each config in turn:
    more than twenty requests for the same nine documents."""
    try:
        return _api.get("/configs/active") or {}
    except ApiError:
        return {}


@st.cache_data(ttl=60, show_spinner=False)
def _lab(_api: Api, key: tuple) -> list[dict]:
    try:
        return _api.get("/lab") or []
    except ApiError:
        return []


@st.cache_data(ttl=60, show_spinner=False)
def _profile(_api: Api, key: tuple) -> tuple[str, str] | None:
    try:
        return tables.active_profile(_api.get("/audit", action="config_profile", limit=5) or [])
    except ApiError:
        return None


@st.cache_data(ttl=60, show_spinner=False)
def _equity_spark(_api: Api, key: tuple) -> list[float]:
    try:
        rows = _api.get("/equity", start=(datetime.now(UTC) - timedelta(days=7)).isoformat()) or []
    except ApiError:
        return []
    return [r["equity"] for r in sorted(rows, key=lambda r: r["time"])][-60:]


@st.cache_data(ttl=60, show_spinner=False)
def _brake_audit(_api: Api, key: tuple) -> list[dict]:
    try:
        return _api.get("/audit", action="strategy_paused_losses,strategy_paused_daily_r,strategy_paused_drift",
                        limit=100) or []
    except ApiError:
        return []


def enabled(api: Api) -> dict[str, list[str]]:
    """{strategy: the pairs it trades} of every strategy config."""
    return {n: list((c.get("data") or {}).get("symbols") or []) for n, c in configs(api).items() if n != "risk"}


def configs(api: Api) -> dict[str, dict]:
    """Every active config (risk and strategies): {name: {name, version, data}}."""
    return _configs(api, cache_key(api))


def lab(api: Api) -> dict[tuple[str, str], dict]:
    """The lab's verdict per (strategy, symbol) (FR-45, FR-47)."""
    return {(r.get("strategy"), r.get("symbol")): r for r in _lab(api, cache_key(api))}


def lab_rows(api: Api) -> list[dict]:
    return list(_lab(api, cache_key(api)))


def caps(api: Api) -> dict[str, float | None]:
    """{pair: its spread cap in points, or None} from the active risk config."""
    syms = ((configs(api).get("risk") or {}).get("data") or {}).get("symbols") or {}
    return {s: (v or {}).get("max_spread_points") for s, v in syms.items()}


@st.cache_data(ttl=60, show_spinner=False)
def _stats(_api: Api, key: tuple, kind: str, start: str | None, end: str | None, symbol: str | None) -> dict:
    return _api.get("/stats", kind=kind, start=start, end=end, symbol=symbol, curve=1) or {}


def stats(api: Api, kind: str, start: str | None, end: str | None, symbol: str | None) -> dict:
    """The period's statistics WITH its result curve (GET /stats?curve=1), kept for a minute per period (FR-57).
    Analytics used to ask for the statistics and then for up to 20,000 trade rows to draw one line, again on
    every click on the page. Raises ApiError (an error is never kept)."""
    return _stats(api, cache_key(api), kind, start, end, symbol)


def symbols(api: Api) -> list[str]:
    """The pairs to offer in a page's symbol filter, in the fixed order. From the strategies' configs for an
    administrator; from the account's own bot for everyone (the pairs it trades, watches and quotes, and a client
    account's offered list), so a client no longer gets only the four fixed pairs because the configs are the
    administrator's to read (FR-57)."""
    state = (status(api) or {}).get("state") or {}
    seen = {*(state.get("enabled_symbols") or []), *(state.get("watchlist") or []), *(state.get("quotes") or {}),
            *((state.get("instruments") or {}).get("offered") or [])}
    cfgs = [{"data": {"symbols": v}} for v in enabled(api).values()]  # (as before: no crypto in the filters)
    return tables.symbol_choices([*cfgs, {"data": {"symbols": sorted(seen)}}])


def profile(api: Api) -> tuple[str, str] | None:
    return _profile(api, cache_key(api))


def equity_spark(api: Api) -> list[float]:
    return _equity_spark(api, cache_key(api))


def brake_audit(api: Api) -> list[dict]:
    """Strategy-pairs a brake switched off (FR-49), newest first."""
    return _brake_audit(api, cache_key(api))


def clear() -> None:
    """After the dashboard saved a config: every page shows the new one at once."""
    for fn in (_configs, _lab, _profile, _brake_audit, _stats):
        fn.clear()
