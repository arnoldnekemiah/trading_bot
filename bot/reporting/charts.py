"""Candlestick chart of a setup or trade (PNG) for Telegram approvals/openings and trade-report PDFs.

`chart` payloads are plain dicts so they can travel on the Redis bus and live in the trades table:
{"timeframe": "M15", "t": [iso...], "o": [...], "h": [...], "l": [...], "c": [...]}.
"""

from __future__ import annotations

import io

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

UP, DOWN = "#2a78d6", "#e34948"
GOOD, CRITICAL, INK, MUTED, GRID = "#0ca30c", "#d03b3b", "#1f1f1d", "#6b6a66", "#e6e5e1"


def chart_from_bars(bars: pd.DataFrame, timeframe: str, last: int = 96) -> dict:
    b = bars.iloc[-last:]
    return {"timeframe": timeframe, "t": [ts.isoformat() for ts in b.index],
            **{k[0]: [round(float(x), 6) for x in b[k]] for k in ("open", "high", "low", "close")}}


def setup_figure(chart: dict, title: str, side: str | None = None, entry: float | None = None,
                 sl: float | None = None, tp: float | None = None, exit_price: float | None = None,
                 entry_time: str | None = None, exit_time: str | None = None, zones: list[dict] | None = None,
                 lines: dict[str, float] | None = None):
    t = pd.to_datetime(chart["t"], utc=True, format="ISO8601")
    o, h, lo, c = chart["o"], chart["h"], chart["l"], chart["c"]
    fig, ax = plt.subplots(figsize=(8, 4), dpi=140)
    width = (t[1] - t[0]) * 0.7 if len(t) > 1 else pd.Timedelta(minutes=10)
    for k in range(len(t)):
        col = UP if c[k] >= o[k] else DOWN
        ax.vlines(t[k], lo[k], h[k], color=col, linewidth=0.8)
        ax.bar(t[k], abs(c[k] - o[k]) or (h[k] - lo[k]) * 0.02, bottom=min(o[k], c[k]), width=width, color=col,
               linewidth=0)
    for n, z in enumerate(zones or [], 1):  # trade plan: fresh zones, from the bar that formed them
        start = max(pd.Timestamp(z["formed"]), t[0]) if z.get("formed") else t[0]
        col = UP if z["side"] == "buy" else DOWN
        ax.fill_between([start, t[-1] + width], z["low"], z["high"], color=col, alpha=0.18, linewidth=0)
        ax.annotate(f" {n}) {z['side']} {z['low']}-{z['high']}", xy=(1, (z["low"] + z["high"]) / 2),
                    xycoords=("axes fraction", "data"), fontsize=7, color=col, va="center")
    for label, level in (lines or {}).items():  # trade plan of a level-based engine: triggers and reference levels
        ax.axhline(level, color=MUTED, linewidth=0.9, linestyle=":")
        ax.annotate(f" {label} {level}", xy=(1, level), xycoords=("axes fraction", "data"), fontsize=7, color=INK,
                    va="center")
    levels = ((entry, "entry", INK), (sl, "SL", CRITICAL), (tp, "TP", GOOD), (exit_price, "exit", MUTED))
    for level, label, col in levels:
        if level:
            ax.axhline(level, color=col, linewidth=1, linestyle="--" if label != "entry" else "-")
            ax.annotate(f" {label} {level}", xy=(1, level), xycoords=("axes fraction", "data"), fontsize=7,
                        color=col, va="center")
    for when, marker in ((entry_time, "^" if side == "buy" else "v"), (exit_time, "x")):
        if when:
            ts = pd.to_datetime(when, utc=True, format="ISO8601")
            px = entry if marker != "x" else exit_price
            if px:
                ax.scatter([ts], [px], s=60, marker=marker, color=INK, zorder=5)
    ax.set_title(title, loc="left", fontsize=10, color=INK)
    ax.tick_params(labelsize=7, colors=MUTED)
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    fig.autofmt_xdate()
    fig.tight_layout()
    return fig


def setup_png(chart: dict, title: str, **levels) -> bytes:
    fig = setup_figure(chart, title, **levels)
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()
