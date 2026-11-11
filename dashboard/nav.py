"""Which pages each role gets, and in which groups (FR-40, FR-51). Plain data, so it is tested without Streamlit;
dashboard/app.py turns it into st.navigation.

Administrator, grouped by job:
    Overview · Trading (Live, Signals, Journal, Analytics: per account) · Strategies (Strategies, Analyze, Lab &
    drift) ·
    Risk (Risk & limits, Instruments) · People (Users, Accounts) · System (Audit log, Config editor) · Account
Client: Trading (their own account) · Account (My account); before connecting an account, My account only."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class PageSpec:
    key: str  # stable id and URL path; goto names pages by it
    title: str
    icon: str
    target: str  # "module.function" in dashboard/
    per_account: bool = False  # follows the sidebar's account picker (the administrator's view of any account)
    default: bool = False

    def function(self) -> Callable[[], None]:
        module, fn = self.target.rsplit(".", 1)
        return getattr(importlib.import_module(f"dashboard.{module}"), fn)


def _p(key: str, title: str, icon: str, target: str, **kw) -> PageSpec:
    return PageSpec(key, title, f":material/{icon}:", target, **kw)


TRADING = [_p("live", "Live", "monitoring", "views.live", per_account=True),
           _p("signals", "Signals", "notifications_active", "views.signals", per_account=True),
           _p("journal", "Journal", "menu_book", "views.journal", per_account=True),
           _p("analytics", "Analytics", "insights", "views.analytics", per_account=True)]
MY_ACCOUNT = _p("my_account", "My account", "person", "client_views.my_account")

ADMIN_PAGES: dict[str, list[PageSpec]] = {
    "": [_p("overview", "Overview", "dashboard", "admin_views.overview", default=True)],
    "Trading": TRADING,
    "Strategies": [_p("strategies", "Strategies", "rule", "strategy_views.strategies"),
                   _p("analyze", "Analyze", "query_stats", "analysis_views.analyze"),
                   _p("lab_drift", "Lab & drift", "science", "strategy_views.lab_drift")],
    "Risk": [_p("risk_limits", "Risk & limits", "shield", "risk_views.risk_limits"),
             _p("instruments", "Instruments", "currency_exchange", "admin_views.instruments")],
    "People": [_p("users", "Users", "group", "admin_views.users"),
               _p("accounts", "Accounts", "account_balance", "admin_views.accounts")],
    "System": [_p("audit", "Audit log", "history", "admin_views.audit"),
               _p("config_editor", "Config editor", "code", "strategy_views.config_editor")],
    "Account": [MY_ACCOUNT],
}


def pages_for(role: str, has_account: bool) -> dict[str, list[PageSpec]]:
    """The navigation of a logged-in role: the administrator's grouped pages; a client's own account's trading pages
    and My account (only My account until they connect an MT5 account)."""
    if role == "admin":
        return ADMIN_PAGES
    if not has_account:
        return {"Account": [PageSpec(**{**MY_ACCOUNT.__dict__, "default": True})]}
    trading = [PageSpec(**{**s.__dict__, "default": s.key == "live"}) for s in TRADING]
    return {"Trading": trading, "Account": [MY_ACCOUNT]}


def keys(pages: dict[str, list[PageSpec]]) -> list[str]:
    return [s.key for group in pages.values() for s in group]


def per_account_keys(pages: dict[str, list[PageSpec]]) -> set[str]:
    return {s.key for group in pages.values() for s in group if s.per_account}
