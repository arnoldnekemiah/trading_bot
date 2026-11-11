"""Plotly figures for the dashboard. Colors follow the dataviz reference palette: categorical slots in fixed
order per symbol, blue/red diverging pair for P&L sign, status colors only with a label. One y-axis per chart,
2px lines, recessive grid, hover on every mark."""

from __future__ import annotations

import zlib

import pandas as pd
import plotly.graph_objects as go

SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#4a3aa7", "#e34948"]
SYMBOL_ORDER = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]  # the fixed slots; color follows the symbol, never its
# rank. Crypto is not traded (FR-42) apart from BTCUSD scalping when switched on (FR-52): it takes the next slot
POS, NEG = "#2a78d6", "#e34948"  # diverging poles (blue = gain, red = loss)
GOOD, CRITICAL = "#0ca30c", "#d03b3b"
GRID = "rgba(128,128,128,0.18)"
MARKER = "#14b8a6"  # entry/exit markers: the theme's teal, outlined, visible on light and dark
FONT = "Inter, -apple-system, 'Segoe UI', Roboto, sans-serif"


def symbol_color(symbol: str) -> str:
    # an unlisted symbol: a stable hash (str hash() changes per process), so its colour survives restarts
    i = SYMBOL_ORDER.index(symbol) if symbol in SYMBOL_ORDER else zlib.crc32(symbol.encode())
    return SERIES[i % len(SERIES)]


def _layout(fig: go.Figure, title: str, y_title: str = "", height: int = 320) -> go.Figure:
    fig.update_layout(title={"text": title, "x": 0, "font": {"size": 14, "weight": 600}}, height=height,
                      margin={"l": 8, "r": 8, "t": 44 if title else 12, "b": 8}, showlegend=False,
                      hovermode="closest", font={"family": FONT, "size": 12},
                      hoverlabel={"font": {"family": FONT, "size": 12}, "bordercolor": GRID},
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
    fig.update_xaxes(showgrid=False, zeroline=False)
    fig.update_yaxes(gridcolor=GRID, zeroline=True, zerolinecolor=GRID, title=y_title)
    return fig


def equity_curve(x: list, y: list, title: str, y_title: str) -> go.Figure:
    fig = go.Figure(go.Scatter(x=x, y=y, mode="lines", line={"width": 2, "color": SERIES[0]}, fill="tozeroy",
                               fillcolor="rgba(42,120,214,0.10)", hovertemplate="%{x}<br>%{y:,.2f}<extra></extra>"))
    lo, hi = (min(y), max(y)) if y else (0, 1)
    pad = (hi - lo) * 0.15 or abs(hi) * 0.01 or 1
    fig.update_yaxes(range=[lo - pad, hi + pad])  # zoom on the curve, not on zero
    fig.update_layout(hovermode="x unified")
    return _layout(fig, title, y_title)


def signed_bars(groups: dict, title: str, unit: str) -> go.Figure | None:
    """Net result per group; color by sign (diverging pair), value in the tooltip."""
    if not groups:
        return None
    names = list(groups)
    vals = [groups[n].get("net_profit") or 0 for n in names]
    trades = [groups[n].get("trades") or 0 for n in names]
    fig = go.Figure(go.Bar(
        x=names, y=vals, marker={"color": [POS if v >= 0 else NEG for v in vals], "cornerradius": 4,
                                 "line": {"width": 0}},
        customdata=trades, hovertemplate=f"%{{x}}<br>net %{{y:,.2f}} {unit}<br>%{{customdata}} trades<extra></extra>"))
    fig.update_layout(bargap=0.35)
    return _layout(fig, title, unit)


def trade_chart(chart: dict, trade: dict) -> go.Figure:
    """Candles around one trade with entry/exit markers and SL/TP levels (FR-21)."""
    t = pd.to_datetime(chart["t"], format="ISO8601")
    fig = go.Figure(go.Candlestick(x=t, open=chart["o"], high=chart["h"], low=chart["l"], close=chart["c"],
                                   increasing={"line": {"color": POS, "width": 1}, "fillcolor": POS},
                                   decreasing={"line": {"color": NEG, "width": 1}, "fillcolor": NEG},
                                   name="price"))
    for level, label, color in ((trade.get("sl"), "SL", CRITICAL), (trade.get("tp"), "TP", GOOD),
                                (trade.get("initial_sl"), "initial SL", "#888888")):
        if level and (label != "initial SL" or level != trade.get("sl")):
            fig.add_hline(y=level, line={"color": color, "width": 1, "dash": "dash"},
                          annotation_text=f"{label} {level}", annotation_position="top left")
    pts = [(trade["open_time"], trade["open_price"], "Entry", "triangle-up" if trade["side"] == "buy" else
            "triangle-down")]
    if trade.get("close_time"):
        pts.append((trade["close_time"], trade["close_price"], f"Exit ({trade.get('close_reason')})", "x"))
    for when, price, label, symbol in pts:
        fig.add_trace(go.Scatter(x=[pd.to_datetime(when)], y=[price], mode="markers+text", text=[label],
                                 textposition="top center",
                                 marker={"size": 13, "symbol": symbol, "color": MARKER,
                                         "line": {"width": 2, "color": "#ffffff"}},
                                 hovertemplate=f"{label}<br>%{{x}}<br>%{{y}}<extra></extra>"))
    fig.update_layout(xaxis_rangeslider_visible=False)
    return _layout(fig, f"{trade['symbol']} {trade['side']} - trade {trade['id']}", height=460)


def analysis_chart(chart: dict, lines: dict[str, float] | None, title: str) -> go.Figure:
    """Candles of an analysis (the bot's ANALYZE answer, FR-56) with its levels as labelled lines: the nearest key
    levels in a quiet gray, a setup's entry in the marker teal, its stop in the critical red and its target in the
    good green (each line carries its name and price, so colour is never the only cue)."""
    t = pd.to_datetime(chart["t"], format="ISO8601")
    fig = go.Figure(go.Candlestick(x=t, open=chart["o"], high=chart["h"], low=chart["l"], close=chart["c"],
                                   increasing={"line": {"color": POS, "width": 1}, "fillcolor": POS},
                                   decreasing={"line": {"color": NEG, "width": 1}, "fillcolor": NEG},
                                   name="price"))
    for name, level in (lines or {}).items():
        if level is None:
            continue
        kind = name.rsplit(" ", 1)[-1]
        color = {"SL": CRITICAL, "TP": GOOD, "entry": MARKER}.get(kind, "#888888")
        setup = kind in ("SL", "TP", "entry")
        fig.add_hline(y=level, line={"color": color, "width": 1.5 if setup else 1, "dash": "dash" if setup else "dot"},
                      annotation_text=f"{name.replace('_', ' ')} {level:g}",
                      annotation_position="top left" if setup else "bottom right",
                      annotation_font={"size": 11, "color": color})
    fig.update_layout(xaxis_rangeslider_visible=False)
    return _layout(fig, title, height=460)
