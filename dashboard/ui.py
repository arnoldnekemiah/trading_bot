"""Shared look of the Neketrader dashboard: tones for badges and numbers, page headers, KPI cards, cards and the
small CSS layer. Colours come from the theme (.streamlit/config.toml, light and dark), so nothing here hard-codes a
background; the tone helpers are pure and unit-tested."""

from __future__ import annotations

import html

import pandas as pd
import streamlit as st

from dashboard import fmt

ADMIN = "the administrator"  # client-facing name of the owner (FR-40); never "owner" in what users read


def account_label(a: dict) -> str:
    """An account's name as people read it: account 1 is stored as "owner" (DB value) but shown as "Your bot"."""
    return "Your bot" if a.get("id") == 1 and a.get("label") in (None, "owner") else str(a.get("label") or "")
MODE_TONE = {"off": "gray", "watch": "blue", "approve": "orange", "auto": "green"}
MODE_ICON = {"off": ":material/power_settings_new:", "watch": ":material/visibility:",
             "approve": ":material/front_hand:", "auto": ":material/bolt:"}
STATUS_TONE = {"filled": "green", "approved": "blue", "pending": "orange", "paper": "violet", "blocked": "red",
               "failed": "red", "rejected": "gray", "expired": "gray", "new": "blue", "open": "blue",
               "closed": "gray"}
IMPACT_TONE = {"high": "red", "medium": "orange", "low": "gray", "holiday": "gray"}
# Text colours for numbers in tables: readable on the light and the dark background (always with a sign or arrow).
GAIN, LOSS, MUTED = "#16a34a", "#e5484d", "#8b95a7"
TONE_HEX = {"green": GAIN, "red": LOSS, "orange": "#d97706", "blue": "#3b82f6", "violet": "#8b5cf6",
            "gray": MUTED, "primary": "#14b8a6"}


def tone_css(tone: str) -> str:
    """Table text style for a tone (status columns): coloured and semi-bold."""
    return f"color: {TONE_HEX.get(tone, MUTED)}; font-weight: 600"


def mode_tone(mode: str | None) -> str:
    return MODE_TONE.get(str(mode or "").lower(), "gray")


def status_tone(status: str | None) -> str:
    return STATUS_TONE.get(str(status or "").lower(), "gray")


def spread_tone(spread: float | None, cap: float | None) -> str:
    """Green well under the cap, orange from 80% of it, red above it; gray without a cap."""
    if spread is None or not cap:
        return "gray"
    if spread > cap:
        return "red"
    return "orange" if spread >= 0.8 * cap else "green"


def pnl_tone(v: float | None) -> str:
    if v is None or v != v or v == 0:
        return "gray"
    return "green" if v > 0 else "red"


def signed(v: float | None, digits: int = 2, unit: str = "") -> str:
    if v is None or v != v:
        return "-"
    return f"{v:+,.{digits}f}{(' ' + unit) if unit else ''}"


def _number_css(v) -> str:
    try:
        x = float(str(v).replace(",", "").split()[0])
    except (TypeError, ValueError, IndexError):
        return ""
    if x != x or x == 0:
        return f"color: {MUTED}"
    return f"color: {GAIN if x > 0 else LOSS}; font-weight: 600"


def display(df: pd.DataFrame, formats: dict) -> pd.DataFrame:
    """Format columns as text ("{:+.2f}" or a function), "-" where missing: the table shows exactly this, instead of
    its own "None" for empty number cells."""
    out = df.copy()
    for col, f in formats.items():
        if col in out:
            out[col] = out[col].map(lambda v, f=f: "-" if fmt.missing(v) else f(v) if callable(f) else f.format(v))
    return out


def styled(df: pd.DataFrame, signed_cols: tuple[str, ...] = (), formats: dict | None = None):
    """A Styler: the formatted values (display) with green/red text for the signed columns (P&L, R)."""
    out = display(df, formats or {})
    cols = [c for c in signed_cols if c in out]
    return out.style.map(_number_css, subset=cols) if cols else out.style


# --------------------------------------------------------------------------- Streamlit wrappers

CSS = """
<style>
[data-testid="stMainBlockContainer"] { padding-top: 2.2rem; padding-bottom: 3rem; }
[data-testid="stMetricLabel"] p { text-transform: uppercase; letter-spacing: .06em; font-size: .72rem;
  font-weight: 600; opacity: .72; }
[data-testid="stMetricValue"], [data-testid="stDataFrame"], .nk-num { font-variant-numeric: tabular-nums; }
[data-testid="stMetric"] { min-height: 100%; }
[data-testid="stSidebarNav"] a { border-radius: .5rem; }
.nk-sub { opacity: .68; font-size: .9rem; margin-top: -.6rem; margin-bottom: .35rem; }
.nk-card-title { text-transform: uppercase; letter-spacing: .07em; font-size: .74rem; font-weight: 650;
  opacity: .7; margin-bottom: .2rem; }
.nk-big { font-size: 1.25rem; font-weight: 650; font-variant-numeric: tabular-nums; line-height: 1.3; }
.nk-muted { opacity: .65; font-size: .82rem; }
.nk-dot { display: inline-block; width: .6rem; height: .6rem; border-radius: 50%; margin-right: .45rem; }
</style>
"""


def inject_css() -> None:
    st.html(CSS)


def badges(items: list[tuple[str, str] | tuple[str, str, str | None]], container=None) -> None:
    """A row of st.badge: (text, tone[, material icon])."""
    target = container or st
    with target.container(horizontal=True, gap="small"):
        for item in items:
            text, tone, *icon = item
            st.badge(text, color=tone, icon=icon[0] if icon else None)


def header(title: str, subtitle: str | None = None, items: list[tuple] | None = None) -> None:
    st.title(title)
    if subtitle:  # escaped: subtitles carry names people chose (account labels, logins), never markup (FR-54)
        st.html(f'<div class="nk-sub">{html.escape(subtitle)}</div>')
    if items:
        badges(items)


def card_title(text: str, container=None) -> None:
    (container or st).html(f'<div class="nk-card-title">{html.escape(text)}</div>')


def card(title: str | None = None, height: int | str = "content"):
    """A bordered container with a small uppercase title; use as `with card("Risk budget"):`."""
    c = st.container(border=True, height=height)
    if title:
        card_title(title, c)
    return c


def kpi(col, label: str, value, delta=None, help: str | None = None, delta_color: str = "normal",
        chart: list | None = None) -> None:
    col.metric(label, value, delta, delta_color=delta_color, help=help, border=True,
               chart_data=chart if chart and len(chart) > 1 else None, chart_type="area")


def empty(text: str, icon: str = ":material/inbox:") -> None:
    st.info(text, icon=icon)
