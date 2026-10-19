"""PDF reports: reportlab layout + matplotlib charts (research runs, bot sessions, Telegram /report, dashboard).

Charts follow the dashboard palette: one categorical hue per series in fixed order, blue/red for gain/loss,
thin lines, recessive grids, one y-axis per chart. Text uses only Latin-1 characters (built-in PDF fonts).
"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from xml.sax.saxutils import escape

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle  # noqa: E402

from bot.analytics.metrics import WEEKDAYS, max_drawdown, net_pnl, summarize  # noqa: E402

SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#4a3aa7", "#e34948"]
POS, NEG = "#2a78d6", "#e34948"
INK, MUTED, GRID = "#1f1f1d", "#6b6a66", "#e6e5e1"
CONTENT_W = 180 * mm


# --------------------------------------------------------------------------- charts


def _axes(title: str, ylabel: str = "", h: float = 2.6):
    fig, ax = plt.subplots(figsize=(7.2, h), dpi=150)
    ax.set_title(title, loc="left", fontsize=10, color=INK)
    ax.set_ylabel(ylabel, fontsize=8, color=MUTED)
    ax.tick_params(labelsize=7, colors=MUTED)
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    return fig, ax


def line_figure(series: dict[str, pd.Series], title: str, ylabel: str = ""):
    fig, ax = _axes(title, ylabel)
    for k, (label, s) in enumerate(series.items()):
        ax.plot(s.index, s.to_numpy(float), linewidth=1.6, color=SERIES[k % len(SERIES)], label=label)
    if len(series) > 1:
        ax.legend(fontsize=7, frameon=False, loc="upper left")
    fig.autofmt_xdate()
    fig.tight_layout()
    return fig


def drawdown_figure(equity: pd.Series, title: str = "Drawdown from peak (%)"):
    fig, ax = _axes(title, "%", h=1.9)
    peak = equity.cummax()
    dd = (equity - peak) / peak.replace(0, np.nan) * 100
    ax.fill_between(dd.index, dd.to_numpy(float), 0, color=NEG, alpha=0.35, linewidth=0)
    fig.autofmt_xdate()
    fig.tight_layout()
    return fig


def signed_bars_figure(values: dict[str, float], title: str, ylabel: str = ""):
    fig, ax = _axes(title, ylabel, h=2.2)
    names, vals = list(values), [float(v or 0) for v in values.values()]
    ax.bar(names, vals, color=[POS if v >= 0 else NEG for v in vals], width=0.6)
    ax.axhline(0, color=MUTED, linewidth=0.6)
    fig.tight_layout()
    return fig


def r_hist_figure(r: pd.Series, title: str = "Result per trade (R)"):
    fig, ax = _axes(title, "trades", h=2.0)
    vals = r.dropna().to_numpy(float)
    if len(vals):
        bins = np.linspace(min(vals.min(), -1.5), max(vals.max(), 1.5), 25)
        ax.hist(vals[vals < 0], bins=bins, color=NEG, alpha=0.85)
        ax.hist(vals[vals >= 0], bins=bins, color=POS, alpha=0.85)
    ax.axvline(0, color=MUTED, linewidth=0.6)
    fig.tight_layout()
    return fig


# --------------------------------------------------------------------------- document


def _fmt(v) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    if isinstance(v, bool | np.bool_):
        return "yes" if v else "no"
    if isinstance(v, int | np.integer):
        return f"{int(v):,}"
    if isinstance(v, float | np.floating):
        a = abs(float(v))
        return f"{v:,.2f}" if a >= 100 else f"{v:.3f}" if a >= 1 else f"{v:.4f}" if a > 0 else "0"
    if isinstance(v, datetime | pd.Timestamp):
        return pd.Timestamp(v).strftime("%Y-%m-%d %H:%M")
    return str(v)


class PdfReport:
    def __init__(self, title: str, subtitle: str = ""):
        ss = getSampleStyleSheet()
        self.s = {
            "title": ParagraphStyle("t", parent=ss["Title"], fontSize=18, leading=22, alignment=0, textColor=INK),
            "sub": ParagraphStyle("s", parent=ss["Normal"], fontSize=9, textColor=MUTED, leading=12),
            "h1": ParagraphStyle("h1", parent=ss["Heading2"], fontSize=13, textColor=INK, spaceBefore=10),
            "h2": ParagraphStyle("h2", parent=ss["Heading3"], fontSize=11, textColor=INK, spaceBefore=6),
            "p": ParagraphStyle("p", parent=ss["Normal"], fontSize=9, leading=12.5, textColor=INK),
            "cell": ParagraphStyle("c", parent=ss["Normal"], fontSize=7.5, leading=9, textColor=INK),
        }
        self.title = title
        self.story: list = [Paragraph(escape(title), self.s["title"])]
        stamp = f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC"
        self.story.append(Paragraph(escape(f"{subtitle} - {stamp}" if subtitle else stamp), self.s["sub"]))
        self.story.append(Spacer(1, 6))

    def heading(self, text: str, level: int = 1) -> None:
        self.story.append(Paragraph(escape(text), self.s["h1" if level == 1 else "h2"]))

    def para(self, text: str, bold: bool = False) -> None:
        t = escape(text)
        self.story.append(Paragraph(f"<b>{t}</b>" if bold else t, self.s["p"]))
        self.story.append(Spacer(1, 3))

    def bullets(self, items: list[str]) -> None:
        for it in items:
            self.story.append(Paragraph("- " + escape(it), self.s["p"]))
        self.story.append(Spacer(1, 3))

    def table(self, rows: list[dict] | pd.DataFrame, max_rows: int = 45, widths: list[float] | None = None) -> None:
        df = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
        if df.empty:
            self.para("(none)")
            return
        df = df.head(max_rows)
        data = [[Paragraph(f"<b>{escape(str(c))}</b>", self.s["cell"]) for c in df.columns]]
        data += [[Paragraph(escape(_fmt(v)), self.s["cell"]) for v in r] for r in df.itertuples(index=False)]
        t = Table(data, colWidths=widths or [CONTENT_W / len(df.columns)] * len(df.columns), repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0efec")),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#c9c8c3")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#fafaf8")]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        self.story += [t, Spacer(1, 6)]

    def kv(self, pairs: dict) -> None:
        self.table(pd.DataFrame({"metric": list(pairs), "value": [_fmt(v) for v in pairs.values()]}),
                   widths=[70 * mm, 60 * mm])

    def chart(self, fig, width: float = CONTENT_W) -> None:
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=150)
        plt.close(fig)
        buf.seek(0)
        w, h = fig.get_size_inches()
        self.story += [Image(buf, width=width, height=width * h / w), Spacer(1, 4)]

    def page_break(self) -> None:
        self.story.append(PageBreak())

    def build(self) -> bytes:
        out = io.BytesIO()
        title = self.title

        def footer(canvas, doc) -> None:
            canvas.saveState()
            canvas.setFont("Helvetica", 7)
            canvas.setFillColor(colors.HexColor(MUTED))
            canvas.drawString(15 * mm, 10 * mm, title)
            canvas.drawRightString(195 * mm, 10 * mm, f"page {doc.page}")
            canvas.restoreState()

        doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                                bottomMargin=18 * mm, title=title, author="MT5 trading bot")
        doc.build(self.story, onFirstPage=footer, onLaterPages=footer)
        return out.getvalue()


# --------------------------------------------------------------------------- performance report


HEADLINE = ("trades", "win_rate", "profit_factor", "expectancy", "avg_r", "net_profit", "return_pct",
            "max_drawdown_pct", "commission", "swap", "avg_spread_points", "avg_slippage_points", "units")


def _group_table(t: pd.DataFrame, key: str) -> pd.DataFrame:
    rows = []
    for k, g in t.groupby(key):
        m = summarize(g)
        rows.append({key: k, "trades": m["trades"], "win_rate": m.get("win_rate"),
                     "profit_factor": m.get("profit_factor"), "avg_r": m.get("avg_r"), "net": m.get("net_profit")})
    return pd.DataFrame(rows)


def performance_report(trades: pd.DataFrame, title: str, subtitle: str = "", starting_equity: float | None = None,
                       equity: pd.DataFrame | None = None, notes: list[str] | None = None) -> bytes:
    """Closed trades -> PDF: headline metrics, equity/drawdown, R distribution, breakdowns, trade list."""
    rep = PdfReport(title, subtitle)
    if notes:
        rep.bullets(notes)
    add_performance(rep, trades, starting_equity, equity)
    return rep.build()


def add_performance(rep: PdfReport, trades: pd.DataFrame | None, starting_equity: float | None = None,
                    equity: pd.DataFrame | None = None, heading: str | None = None) -> None:
    """Append one performance section (summary, charts, breakdowns, trade list) to a report."""
    if heading:
        rep.heading(heading)
    if trades is None or trades.empty:
        rep.para("No closed trades in this period.")
        if equity is not None and len(equity):
            eq = pd.Series(equity["equity"].to_numpy(float), index=pd.to_datetime(equity["time"], utc=True))
            rep.chart(line_figure({"equity": eq}, "Account equity"))
        return

    t = trades.copy()
    t["open_time"] = pd.to_datetime(t["open_time"], utc=True, format="ISO8601")
    t["close_time"] = pd.to_datetime(t["close_time"], utc=True, format="ISO8601")
    t = t.sort_values("close_time")
    m = summarize(t, starting_equity)
    units = m.get("units", "money")
    rep.heading("Summary")
    rep.kv({k: m.get(k) for k in HEADLINE if k in m})

    net = net_pnl(t)
    if equity is not None and len(equity) and units == "money":
        eq = pd.Series(equity["equity"].to_numpy(float), index=pd.to_datetime(equity["time"], utc=True))
    else:
        base = starting_equity if (starting_equity and units == "money") else 0.0
        eq = pd.Series(base + net.cumsum().to_numpy(float), index=t["close_time"])
    rep.chart(line_figure({"equity" if units == "money" else "cumulative R": eq},
                          "Equity" if units == "money" else "Cumulative result (R)",
                          "account currency" if units == "money" else "R"))
    if units == "money" and len(eq) > 1 and eq.iloc[0] > 0:
        rep.chart(drawdown_figure(eq))
        dd_abs, dd_pct = max_drawdown(eq)
        rep.para(f"Max drawdown on this curve: {dd_abs:,.2f} ({dd_pct:.2f}%).")
    if "r_multiple" in t:
        rep.chart(r_hist_figure(t["r_multiple"].astype(float)))

    rep.heading("Breakdowns")
    for key in ("strategy", "symbol"):
        if key in t and t[key].nunique() > 0:
            g = _group_table(t, key)
            rep.heading(f"By {key}", 2)
            rep.table(g)
    if len(m.get("by_session", {})) > 1:
        rep.chart(signed_bars_figure({k: v.get("net_profit") for k, v in m["by_session"].items()},
                                     "Net result by session (UTC)", "R" if units == "R" else ""))
    if len(m.get("by_weekday", {})) > 1:
        wd = {d: m["by_weekday"][d].get("net_profit") for d in WEEKDAYS if d in m["by_weekday"]}
        rep.chart(signed_bars_figure(wd, "Net result by weekday", "R" if units == "R" else ""))

    rep.page_break()
    rep.heading("Trades (most recent first)")
    widths = {"open_time": 27, "symbol": 16, "strategy": 27, "side": 10, "volume": 13, "open_price": 19,
              "close_price": 19, "close_reason": 17, "r_multiple": 15, "profit": 17}
    cols = [c for c in widths if c in t]
    scale = 180 / sum(widths[c] for c in cols)
    rep.table(t.sort_values("open_time", ascending=False)[cols], max_rows=60,
              widths=[widths[c] * scale * mm for c in cols])
