"""Figures for the book. Each function takes (BookData, arg) and returns (matplotlib figure, caption).

Market figures use the exported Exness history and the project's code (indicators, swing detection, strategy
engines, backtester). Diagrams that are drawn rather than measured say "Illustration" in their caption.
Teaching-only indicators and detectors (MACD, Fibonacci, sweeps, fair value gaps) are computed here.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.patches import FancyArrowPatch, Rectangle  # noqa: E402

from book.data import LABEL, PIP, SYMBOLS, BookData, r_values, short  # noqa: E402
from bot.domain import Tick  # noqa: E402
from bot.indicators import atr, bollinger, rsi  # noqa: E402
from bot.strategies.structure import ema  # noqa: E402

NAVY, GOLD, INK, MUTED, GRID = "#14213d", "#c9a227", "#1f1f1d", "#6b6a66", "#e6e5e1"
UP, DOWN = "#1f7a5c", "#c0392b"
TEAL, RED, BLUE, PURPLE, ORANGE = "#0f6e56", "#a32d2d", "#1b4f72", "#534ab7", "#d4762c"
SERIES = [NAVY, GOLD, TEAL, RED, PURPLE]
FIGURES: dict[str, Callable] = {}

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8.5, "axes.titlesize": 9.5, "axes.titleweight": "bold",
    "axes.titlelocation": "left", "axes.edgecolor": "#bdbab3", "axes.labelcolor": INK, "xtick.color": MUTED,
    "ytick.color": MUTED, "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.6, "legend.frameon": False, "legend.fontsize": 7.8,
})


def fig_(name: str):
    def deco(fn):
        FIGURES[name] = fn
        return fn
    return deco


def _fig(h: float = 3.2, w: float = 7.2, rows: int = 1, cols: int = 1, **kw):
    return plt.subplots(rows, cols, figsize=(w, h), **kw)


# --------------------------------------------------------------------------- candle helpers


def candles(ax, bars: pd.DataFrame, x0: int = 0, width: float = 0.62, alpha: float = 1.0,
            highlight: dict[int, str] | None = None) -> np.ndarray:
    """OHLC candles at integer x positions (no weekend gaps). Returns the x positions."""
    o, h, lo, c = (bars[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    xs = np.arange(len(bars)) + x0
    for k, x in enumerate(xs):
        col = UP if c[k] >= o[k] else DOWN
        if highlight and k in highlight:
            ax.axvspan(x - 0.5, x + 0.5, color=highlight[k], alpha=0.16, lw=0)
        ax.vlines(x, lo[k], h[k], color=col, lw=0.8, alpha=alpha)
        body = abs(c[k] - o[k]) or (h[k] - lo[k]) * 0.03 or 1e-9
        ax.add_patch(Rectangle((x - width / 2, min(o[k], c[k])), width, body, color=col, lw=0, alpha=alpha))
    ax.set_xlim(xs[0] - 1, xs[-1] + 1)
    return xs


def time_ticks(ax, index: pd.DatetimeIndex, n: int = 6, fmt: str = "%d %b %H:%M") -> None:
    if len(index) == 0:
        return
    pos = np.linspace(0, len(index) - 1, min(n, len(index))).astype(int)
    ax.set_xticks(pos)
    ax.set_xticklabels([index[p].strftime(fmt) for p in pos], fontsize=7.2)


def price_axis(ax, digits: int) -> None:
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:,.{min(digits, 5)}f}"))


def _pos(index: pd.DatetimeIndex, ts) -> int:
    return int(index.searchsorted(pd.Timestamp(ts)))


def _tick(bars: pd.DataFrame, k: int, spec) -> Tick:
    bid = float(bars["close"].iat[k])
    spread = float(bars["spread"].iat[k]) * spec.point if "spread" in bars else spec.point * 10
    ts = bars.index[k].to_pydatetime()
    return Tick(spec.base, ts, bid, bid + spread)


def _zone_from_reason(reason: str) -> tuple[float, float] | None:
    m = re.search(r"zone ([\d.]+)-([\d.]+)", str(reason))
    return (float(m.group(1)), float(m.group(2))) if m else None


def _num(text: str) -> str:
    v = float(text)
    return f"{v + 1e-7:,.2f}" if abs(v) >= 1000 else text


def plain_reason(reason: str) -> str:
    """A signal's reason text in reader-friendly form: rounded prices, dates spelled out, '2R' not '2.0R'."""
    s = str(reason)
    m = re.fullmatch(r"(order block|supply/demand) (buy|sell) zone ([\d.]+)-([\d.]+) from (\d\d)-(\d\d) "
                     r"(\d\d:\d\d), ATR ([\d.]+), (\w+), ([\d.]+)R", s)
    if m:
        kind, side, lo, hi, mon, day, hm, av, trig, rr = m.groups()
        when = pd.Timestamp(f"2000-{mon}-{day}").strftime("%d %b")
        name = "demand" if kind == "supply/demand" and side == "buy" else (
            "supply" if kind == "supply/demand" else ("bullish" if side == "buy" else "bearish") + " order block")
        av = f"{float(av):,.2f}" if float(av) >= 1 else av
        return (f"{name} zone {_num(lo)}-{_num(hi)}, impulse at {when} {hm} UTC, ATR {av}, "
                f"{trig} trigger, {float(rr):g}R target")
    for key, label in VP_SETUPS.items():
        s = s.replace(f"volume profile {key} ", f"{label} ")
    s = re.sub(r"\d+\.\d{3,}", lambda k: _num(k.group(0)), s)
    return re.sub(r"(\d+)\.0R\b", r"\1R", s)


def _year(data: BookData, sym: str, tf: str) -> pd.DataFrame:
    return data.last(sym, tf, 365)


# =========================================================================== Part I: market basics


@fig_("quote_ladder")
def quote_ladder(data: BookData, arg: str):
    sym = arg or "EURUSD"
    spec, b = data.spec(sym), data.last(sym, "M1", 3)
    b = b[(b.index.hour >= 8) & (b.index.hour < 16)]
    bid = float(b["close"].iat[-1])
    spr = float(b["spread"].median()) * spec.point
    ask = bid + spr
    fig, ax = _fig(2.6)
    ax.set_xlim(0, 10)
    pad = spr * 3
    ax.set_ylim(bid - pad, ask + pad)
    ax.hlines(ask, 0, 7.6, color=RED, lw=2)
    ax.hlines(bid, 0, 7.6, color=TEAL, lw=2)
    d = spec.digits
    ax.text(0.2, ask + spr * 0.25, f"ASK {ask:.{d}f}: the price you BUY at", color=RED, fontsize=9, weight="bold")
    ax.text(0.2, bid - spr * 0.55, f"BID {bid:.{d}f}: the price you SELL at", color=TEAL, fontsize=9, weight="bold")
    ax.add_patch(FancyArrowPatch((7.8, bid), (7.8, ask), arrowstyle="<->", mutation_scale=10, color=INK))
    pips = spr / PIP[sym]
    ax.text(8.05, (bid + ask) / 2, f"spread\n{spr / spec.point:.0f} points\n= {pips:.1f} pips", va="center",
            fontsize=8.5)
    ax.set_yticks([])
    ax.set_xticks([])
    ax.grid(False)
    ax.set_title(f"{LABEL[sym]}: one quote, two prices")
    return fig, (f"Bid, ask and spread on {LABEL[sym]} using the median London-session spread of the last three "
                 f"days. {data.source(sym)}")


@fig_("daily_range")
def daily_range(data: BookData, arg: str):
    rows = []
    for s in SYMBOLS:
        d = _year(data, s, "D1")
        rng = (d["high"] - d["low"]) / d["close"] * 100
        rows.append((short(s), float(rng.median()), float(((d["high"] - d["low"]) / PIP[s]).median())))
    fig, ax = _fig(2.8)
    names = [r[0] for r in rows]
    ax.bar(names, [r[1] for r in rows], color=[NAVY, NAVY, NAVY, GOLD, PURPLE], width=0.55)
    for k, r in enumerate(rows):
        ax.text(k, r[1], f"{r[1]:.2f}%\n({r[2]:,.0f} pips)", ha="center", va="bottom", fontsize=7.6)
    ax.set_ylabel("median daily range, % of price")
    ax.set_ylim(0, max(r[1] for r in rows) * 1.3)
    ax.set_title("How far each instrument moves in a typical day")
    return fig, ("Median daily high-to-low range over the last 12 months, as a percentage of price and in pips "
                 f"(book pip convention, see Table 2.1). {data.source()}")


@fig_("session_map")
def session_map(data: BookData, arg: str):
    sessions = [("Sydney", 22, 7, "#7f8fa6"), ("Tokyo", 0, 9, PURPLE), ("London", 7, 16, NAVY),
                ("New York", 12, 21, GOLD)]
    fig, ax = _fig(2.7)
    for k, (name, a, b, col) in enumerate(sessions):
        y = len(sessions) - k
        spans = [(a, b)] if a < b else [(a, 24), (0, b)]
        for s, e in spans:
            ax.add_patch(Rectangle((s, y - 0.32), e - s, 0.64, color=col, alpha=0.85, lw=0))
        ax.text(a + 0.2 if a < b else 0.2, y, name, va="center", color="white", fontsize=8.5, weight="bold")
    ax.axvspan(12, 16, color=GOLD, alpha=0.12, lw=0)
    ax.text(14, 4.62, "London-New York\noverlap", ha="center", fontsize=7.5, color=INK)
    ax.axvline(21, color=RED, lw=1, ls="--")
    ax.text(21.1, 0.45, "rollover\n21:00 UTC", fontsize=7.2, color=RED)
    ax.set_xlim(0, 24)
    ax.set_ylim(0.3, 5.1)
    ax.set_yticks([])
    ax.set_xticks(range(0, 25, 2))
    ax.set_xticklabels([f"{h:02d}" for h in range(0, 25, 2)])
    ax.set_xlabel("UTC hour")
    sec = ax.secondary_xaxis("top", functions=(lambda x: x, lambda x: x))
    sec.set_xticks(range(0, 25, 2))
    sec.set_xticklabels([f"{(h + 3) % 24:02d}" for h in range(0, 25, 2)], fontsize=7.2)
    sec.set_xlabel("Kampala time (UTC+3)", fontsize=7.5)
    ax.grid(axis="y", visible=False)
    return fig, ("Illustration: the four trading sessions in UTC (bottom axis) and Kampala time (top axis), using "
                 "northern-summer hours. Each session shifts by about one hour when daylight saving changes in "
                 "Europe, the US and Australia; Kampala has no daylight saving.")


@fig_("hourly_activity")
def hourly_activity(data: BookData, arg: str):
    fig, ax = _fig(3.0)
    for s, col in zip(SYMBOLS, SERIES, strict=True):
        b = _year(data, s, "M15")
        if s != "BTCUSD":
            b = b[b.index.weekday < 5]
        r = (b["high"] - b["low"]).groupby(b.index.hour).mean()
        ax.plot(r.index, r / r.mean(), color=col, lw=1.6, label=short(s))
    ax.axvspan(7, 16, color=NAVY, alpha=0.05, lw=0)
    ax.axvspan(12, 16, color=GOLD, alpha=0.10, lw=0)
    ax.set_xticks(range(0, 24, 2))
    ax.set_xlabel("UTC hour (Kampala = UTC + 3)")
    ax.set_ylabel("15-min range vs daily average")
    ax.legend(ncol=5, loc="upper left")
    ax.set_title("Markets are busiest in London and New York hours")
    return fig, ("Average 15-minute high-to-low range by UTC hour, divided by each instrument's own average "
                 f"(1.0 = normal), last 12 months; shaded: London hours and the London-New York overlap. "
                 f"{data.source()}")


@fig_("hourly_spread")
def hourly_spread(data: BookData, arg: str):
    fig, axes = _fig(2.8, rows=1, cols=2)
    for ax, s, col in zip(axes, ("GBPUSD", "XAUUSD"), (NAVY, GOLD), strict=True):
        b = _year(data, s, "M1")
        b = b[b.index.weekday < 5]
        g = b["spread"].groupby(b.index.hour)
        k = data.spec(s).point / PIP[s]
        ax.bar(g.median().index, g.median().to_numpy() * k, color=col, width=0.75, label="median minute")
        ax.plot(g.quantile(0.9).index, g.quantile(0.9).to_numpy() * k, color=RED, lw=1.2, marker="o", ms=2.5,
                label="worst 10% of minutes")
        ax.set_title(f"{short(s)}: spread by hour")
        ax.set_xlabel("UTC hour")
        ax.set_ylabel("pips")
        ax.set_xticks(range(0, 24, 3))
        ax.legend(loc="upper left")
    return fig, ("Spread for each UTC hour on weekdays over the last 12 months: bars show the median minute, the "
                 "line the 90th percentile (one minute in ten is worse). The jump around 21:00 UTC is the daily "
                 f"rollover, when liquidity is thinnest; gold also pauses for part of that hour. {data.source()}")


@fig_("btc_week")
def btc_week(data: BookData, arg: str):
    b = _year(data, "BTCUSD", "H1")
    r = ((b["high"] - b["low"]) / b["close"] * 100).groupby(b.index.weekday).mean()
    fig, ax = _fig(2.5)
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    ax.bar([names[i] for i in r.index], r.to_numpy(), color=[PURPLE] * 5 + ["#a9a3e0"] * 2, width=0.55)
    ax.set_ylabel("avg hourly range, % of price")
    ax.set_title("BTC/USD trades every day, but weekends are calmer")
    return fig, f"Average one-hour range of BTC/USD by weekday, last 12 months. {data.source('BTCUSD')}"


# =========================================================================== Part II: fundamentals


def _release_minute(day: pd.Timestamp) -> pd.Timestamp:
    """US data at 08:30 New York time -> UTC (12:30 in US summer time, 13:30 in winter)."""
    local = pd.Timestamp(day.date()).tz_localize(ZoneInfo("America/New_York")) + pd.Timedelta(hours=8, minutes=30)
    return local.tz_convert("UTC")


@fig_("nfp_reaction")
def nfp_reaction(data: BookData, arg: str):
    from research.run_research import nfp_days

    fig, axes = _fig(2.9, rows=1, cols=2)
    for ax, s, col in zip(axes, ("EURUSD", "XAUUSD"), (NAVY, GOLD), strict=True):
        m1 = data.m1(s)
        start, end = m1.index[0].date(), m1.index[-1].date()
        nfp = set(nfp_days(start, end))
        prof_nfp, prof_norm = [], []
        for day in pd.date_range(start, end, freq="D", tz="UTC"):
            if day.weekday() != 4:
                continue
            t0 = _release_minute(day)
            w = m1[(m1.index >= t0 - pd.Timedelta(minutes=60)) & (m1.index < t0 + pd.Timedelta(minutes=60))]
            if len(w) < 100:
                continue
            rel = ((w.index - t0).total_seconds() // 60).astype(int)
            rng = pd.Series(((w["high"] - w["low"]) / PIP[s]).to_numpy(), index=rel)
            (prof_nfp if day.date() in nfp else prof_norm).append(rng)
        if not prof_nfp or not prof_norm:
            continue
        a = pd.concat(prof_nfp, axis=1).mean(axis=1)
        b = pd.concat(prof_norm, axis=1).mean(axis=1)
        ax.plot(b.index, b.to_numpy(), color=MUTED, lw=1.1, label=f"other Fridays ({len(prof_norm)})")
        ax.plot(a.index, a.to_numpy(), color=col, lw=1.4, label=f"NFP Fridays ({len(prof_nfp)})")
        ax.axvline(0, color=RED, lw=0.8, ls="--")
        ax.set_title(short(s))
        ax.set_xlabel("minutes from the release")
        ax.set_ylabel("pips per minute")
        ax.legend(loc="upper right")
    return fig, ("Average one-minute range from an hour before to an hour after 08:30 New York time on US jobs "
                 "report (NFP) Fridays versus other Fridays. NFP days are taken as the first Friday of each month, "
                 f"an approximation. {data.source()}")


@fig_("correlation")
def correlation(data: BookData, arg: str):
    closes = {short(s): _year(data, s, "D1")["close"] for s in SYMBOLS}
    df = pd.DataFrame(closes).dropna()
    ret = df.pct_change().dropna()
    if "USD/JPY" in ret:  # quote the dollar the same way for every forex pair: + = dollar weaker
        ret["USD/JPY"] = -ret["USD/JPY"]
        ret = ret.rename(columns={"USD/JPY": "JPY/USD*"})
    c = ret.corr()
    fig, ax = _fig(3.4, w=4.8)
    im = ax.imshow(c.to_numpy(), cmap="RdBu_r", vmin=-1, vmax=1)
    ax.set_xticks(range(len(c)))
    ax.set_xticklabels(c.columns, rotation=30, ha="right")
    ax.set_yticks(range(len(c)))
    ax.set_yticklabels(c.columns)
    for i in range(len(c)):
        for j in range(len(c)):
            ax.text(j, i, f"{c.iat[i, j]:.2f}", ha="center", va="center", fontsize=7.5,
                    color="white" if abs(c.iat[i, j]) > 0.6 else INK)
    ax.grid(False)
    fig.colorbar(im, ax=ax, shrink=0.8)
    ax.set_title("Daily return correlation")
    return fig, ("Correlation of daily returns over the last 12 months. *USD/JPY is inverted (JPY/USD) so that, "
                 "for every forex pair, a positive move means a weaker US dollar. 1 = always move together, "
                 f"0 = unrelated, -1 = opposite. {data.source()}")


# =========================================================================== Part III: technical analysis


@fig_("candle_anatomy")
def candle_anatomy(data: BookData, arg: str):
    fig, ax = _fig(3.0, w=6.0)
    for x, o, c, h, lo, col, name in ((2, 3, 7, 8.5, 1.8, UP, "Bullish candle (close above open)"),
                                      (6.5, 7, 3, 8.5, 1.8, DOWN, "Bearish candle (close below open)")):
        ax.vlines(x, lo, h, color=col, lw=2)
        ax.add_patch(Rectangle((x - 0.6, min(o, c)), 1.2, abs(c - o), color=col, lw=0))
        ax.text(x, 0.6, name, ha="center", fontsize=8.2, weight="bold", color=col)
        ax.annotate("high", (x, h), (x + 1.0, h + 0.1), fontsize=8, arrowprops={"arrowstyle": "-", "color": MUTED})
        ax.annotate("low", (x, lo), (x + 1.0, lo - 0.1), fontsize=8, arrowprops={"arrowstyle": "-", "color": MUTED})
        ax.annotate("open", (x - 0.6, o), (x - 2.0, o), fontsize=8, va="center",
                    arrowprops={"arrowstyle": "-", "color": MUTED})
        ax.annotate("close", (x - 0.6, c), (x - 2.0, c), fontsize=8, va="center",
                    arrowprops={"arrowstyle": "-", "color": MUTED})
        ax.text(x + 0.75, (o + c) / 2, "body", fontsize=7.5, color=MUTED, va="center")
        ax.text(x + 0.12, (max(o, c) + h) / 2, "upper\nwick", fontsize=7, color=MUTED, va="center")
    ax.set_xlim(-0.5, 9.5)
    ax.set_ylim(0, 9.4)
    ax.axis("off")
    return fig, "Illustration: the four prices every candle shows and the parts of a candle."


def _find_patterns(b: pd.DataFrame) -> dict[str, int]:
    o, h, lo, c = (b[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    rng = h - lo
    body = np.abs(c - o)
    a = atr(b, 14).to_numpy()
    out: dict[str, int] = {}
    for k in range(len(b) - 6, 30, -1):
        if not a[k] > 0 or rng[k] < 0.8 * a[k]:
            continue
        if any(abs(k - j) < 40 for j in out.values()):
            continue
        low20 = lo[k - 20:k].min()
        lower_wick = min(o[k], c[k]) - lo[k]
        if "pin" not in out and lower_wick >= 2.2 * body[k] and lower_wick >= 0.6 * rng[k] and lo[k] <= low20:
            out["pin"] = k
        if ("engulf" not in out and c[k] > o[k] and c[k - 1] < o[k - 1] and c[k] >= o[k - 1] and o[k] <= c[k - 1]
                and body[k] > 1.3 * body[k - 1] and all(c[j] < o[j] for j in (k - 2, k - 3))):
            out["engulf"] = k
        if "doji" not in out and body[k] <= 0.08 * rng[k] and rng[k] >= a[k]:
            out["doji"] = k
        if len(out) == 3:
            break
    return out


@fig_("candle_patterns")
def candle_patterns(data: BookData, arg: str):
    b = _year(data, "XAUUSD", "H1")
    found = _find_patterns(b)
    names = {"pin": "Bullish pin bar", "engulf": "Bullish engulfing", "doji": "Doji"}
    fig, axes = _fig(2.7, rows=1, cols=3)
    for ax, key in zip(axes, ("pin", "engulf", "doji"), strict=True):
        k = found.get(key)
        if k is None:
            ax.set_visible(False)
            continue
        w = b.iloc[k - 16:k + 6]
        candles(ax, w, highlight={16: GOLD} if key != "engulf" else {15: GOLD, 16: GOLD})
        ax.set_title(names[key])
        time_ticks(ax, w.index, 3, "%d %b\n%H:%M")
        price_axis(ax, 1)
    return fig, ("Real examples found in gold's hourly chart by simple rules (pin bar: lower wick at least twice "
                 "the body at a 20-hour low; engulfing: a bullish body swallowing the previous bearish one after a "
                 f"decline; doji: body under 8% of the range). Highlighted: the pattern. {data.source('XAUUSD')}")


def _pivots(h: np.ndarray, lo: np.ndarray, k: int) -> tuple[list[int], list[int]]:
    highs = [j for j in range(k, len(h) - k) if h[j] == h[j - k:j + k + 1].max()]
    lows = [j for j in range(k, len(lo) - k) if lo[j] == lo[j - k:j + k + 1].min()]
    return highs, lows


@fig_("swings_bos")
def swings_bos(data: BookData, arg: str):
    from bot.strategies.structure import confirmed_swings

    b = data.last("XAUUSD", "M15", 30)
    h, lo, c = (b[k].to_numpy(float) for k in ("high", "low", "close"))
    sh, _ = confirmed_swings(h, lo, 3)
    a = atr(b, 14).to_numpy()
    # the most recent bar whose close clearly breaks the last confirmed swing high, with room on both sides
    k_bos = None
    for k in range(len(b) - 12, 60, -1):
        if (not np.isnan(sh[k - 1]) and c[k] > sh[k - 1] + 0.5 * a[k] and c[k - 1] <= sh[k - 1]
                and h[k - 50:k].max() < sh[k - 1] + 3 * a[k]):
            k_bos = k
            break
    k_bos = k_bos or len(b) - 20
    w = b.iloc[k_bos - 50:k_bos + 10]
    wh, wl = w["high"].to_numpy(float), w["low"].to_numpy(float)
    highs, lows = _pivots(wh, wl, 3)
    fig, ax = _fig(3.4)
    xs = candles(ax, w, highlight={50: GOLD})
    ax.scatter(xs[highs], wh[highs] + (wh.max() - wl.min()) * 0.02, marker="v", color=RED, s=22, zorder=5,
               label="swing high")
    ax.scatter(xs[lows], wl[lows] - (wh.max() - wl.min()) * 0.02, marker="^", color=TEAL, s=22, zorder=5,
               label="swing low")
    level = sh[k_bos - 1]
    ax.axhline(level, color=NAVY, lw=1, ls="--")
    ax.text(xs[0], level, " last confirmed swing high", va="bottom", fontsize=7.5, color=NAVY)
    ax.annotate("break of structure:\nclose above the swing high", (xs[50], c[k_bos]), (xs[50] - 22, wh.max()),
                fontsize=7.8, arrowprops={"arrowstyle": "->", "color": INK})
    ax.legend(loc="lower right")
    time_ticks(ax, w.index, 6)
    price_axis(ax, 1)
    ax.set_title("Gold, 15-minute chart: swings and a break of structure")
    return fig, ("Swing highs and lows defined by an exact rule: a high (low) that is the highest (lowest) of "
                 "the 3 candles on each side. A swing only becomes known 3 candles later. The highlighted candle "
                 f"closes above the last confirmed swing high. {data.source('XAUUSD')}")


@fig_("support_resistance")
def support_resistance(data: BookData, arg: str):
    b = data.last("EURUSD", "H4", 120)
    h, lo = b["high"].to_numpy(float), b["low"].to_numpy(float)
    highs, lows = _pivots(h, lo, 4)
    pts = np.array([h[j] for j in highs] + [lo[j] for j in lows])
    a = float(atr(b, 14).median())
    levels = []
    for p in sorted(pts):
        touches = int((np.abs(pts - p) <= a * 0.6).sum())
        if touches >= 3 and all(abs(p - q) > 2 * a for q, _ in levels):
            levels.append((p, touches))
    levels = sorted(levels, key=lambda t: -t[1])[:4]
    fig, ax = _fig(3.4)
    xs = candles(ax, b, width=0.55)
    for p, n in levels:
        ax.axhspan(p - a * 0.25, p + a * 0.25, color=NAVY, alpha=0.12, lw=0)
        ax.text(xs[-1] + 1, p, f" {p:.4f} ({n} touches)", fontsize=7.2, va="center", color=NAVY)
    # trendline through the two most recent rising swing lows
    rising = [(j, lo[j]) for j in lows]
    for i in range(len(rising) - 1, 0, -1):
        (j1, p1), (j0, p0) = rising[i], rising[i - 1]
        if p1 > p0 and j1 - j0 > 8:
            slope = (p1 - p0) / (j1 - j0)
            xx = np.array([j0, len(b) - 1])
            ax.plot(xs[xx], p0 + slope * (xx - j0), color=GOLD, lw=1.4, label="trendline (two rising swing lows)")
            break
    ax.set_xlim(xs[0] - 1, xs[-1] + len(b) * 0.16)
    ax.legend(loc="upper left")
    time_ticks(ax, b.index, 6, "%d %b")
    price_axis(ax, 4)
    ax.set_title("EUR/USD, 4-hour chart: support and resistance zones")
    return fig, ("Zones drawn by a simple rule: prices where at least three swing highs or lows (4 candles each "
                 "side) cluster within about half an ATR. Zones, not exact lines, because price rarely turns at "
                 f"the same tick twice. {data.source('EURUSD')}")


@fig_("chart_patterns")
def chart_patterns(data: BookData, arg: str):
    fig, axes = _fig(4.6, rows=2, cols=2)
    shapes = {
        "Head and shoulders (bearish reversal)": ([0, 2, 3, 2.2, 5, 2.1, 3.1, 2.2, 0.6], [(1.9, 2.3)], "neckline"),
        "Double top (bearish reversal)": ([0, 3, 4.5, 2.4, 4.5, 2.4, 0.8], [(2.4, 2.4)], "support"),
        "Ascending triangle (often breaks up)": ([0, 3, 1.2, 3, 1.9, 3, 2.5, 3, 4.6], [(3, 3)], "flat resistance"),
        "Bull flag (continuation)": ([0, 3.8, 3.4, 3.6, 3.1, 3.3, 2.9, 4.8, 5.6], [], "flag"),
    }
    for ax, (title, (ys, lines, label)) in zip(axes.flat, shapes.items(), strict=True):
        xs = np.arange(len(ys))
        ax.plot(xs, ys, color=NAVY, lw=1.8)
        for y0, y1 in lines:
            ax.plot([0.5, len(ys) - 1.2], [y0, y1], color=GOLD, lw=1.3, ls="--")
            ax.text(len(ys) - 1.2, y1, f" {label}", fontsize=7, color=GOLD, va="bottom")
        if "triangle" in title:
            ax.plot([2, 6], [1.2, 2.5], color=GOLD, lw=1.3, ls="--")
        if "flag" in title:
            ax.plot([1, 6], [3.8, 3.3], color=GOLD, lw=1.0, ls="--")
            ax.plot([2, 6], [3.4, 2.9], color=GOLD, lw=1.0, ls="--")
        ax.set_title(title, fontsize=8.5)
        ax.set_xticks([])
        ax.set_yticks([])
        ax.grid(False)
    fig.tight_layout()
    return fig, ("Illustration: four classic chart patterns in their textbook shape. Real charts are messier; "
                 "treat patterns as context, not as signals on their own.")


def _price_panel(b, title: str, digits: int, h: float = 3.8, ratios=(3, 1.2)):
    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(7.2, h), sharex=True, gridspec_kw={"height_ratios": ratios})
    candles(ax, b, width=0.6)
    ax.set_title(title)
    price_axis(ax, digits)
    return fig, ax, ax2


@fig_("ema_trend")
def ema_trend(data: BookData, arg: str):
    full = data.bars("XAUUSD", "H1")
    e50, e200 = ema(full["close"], 50), ema(full["close"], 200)
    b = full.iloc[-24 * 45:]
    fig, ax = _fig(3.3)
    xs = candles(ax, b, width=0.6)
    ax.plot(xs, e50.iloc[-len(b):].to_numpy(), color=GOLD, lw=1.3, label="EMA 50")
    ax.plot(xs, e200.iloc[-len(b):].to_numpy(), color=NAVY, lw=1.6, label="EMA 200")
    ax.legend(loc="upper left")
    time_ticks(ax, b.index, 6, "%d %b")
    price_axis(ax, 0)
    ax.set_title("Gold, 1-hour chart with exponential moving averages")
    return fig, (f"Gold over the last 45 days with the 50- and 200-period EMAs. {data.source('XAUUSD')}")


@fig_("rsi_panel")
def rsi_panel(data: BookData, arg: str):
    full = data.bars("GBPUSD", "H1")
    r = rsi(full["close"], 14)
    b = full.iloc[-24 * 25:]
    fig, ax, ax2 = _price_panel(b, "GBP/USD, 1-hour chart with RSI(14)", 4)
    xs = np.arange(len(b))
    ax2.plot(xs, r.iloc[-len(b):].to_numpy(), color=PURPLE, lw=1.1)
    ax2.axhline(70, color=RED, lw=0.8, ls="--")
    ax2.axhline(30, color=TEAL, lw=0.8, ls="--")
    ax2.set_ylim(0, 100)
    ax2.set_ylabel("RSI")
    time_ticks(ax2, b.index, 6, "%d %b")
    return fig, ("RSI above 70 is called overbought and below 30 oversold. In a trend RSI can stay there for a long "
                 f"time, so it is a measure of momentum, not a reversal signal. {data.source('GBPUSD')}")


@fig_("macd_panel")
def macd_panel(data: BookData, arg: str):
    full = data.bars("EURUSD", "H4")
    c = full["close"]
    macd = ema(c, 12) - ema(c, 26)
    sig = macd.ewm(span=9, adjust=False).mean()
    b = full.iloc[-6 * 75:]
    fig, ax, ax2 = _price_panel(b, "EUR/USD, 4-hour chart with MACD(12, 26, 9)", 4)
    xs = np.arange(len(b))
    m, s = macd.iloc[-len(b):].to_numpy(), sig.iloc[-len(b):].to_numpy()
    ax2.bar(xs, m - s, color=np.where(m - s >= 0, UP, DOWN), width=0.8, alpha=0.5)
    ax2.plot(xs, m, color=NAVY, lw=1.0, label="MACD")
    ax2.plot(xs, s, color=GOLD, lw=1.0, label="signal")
    ax2.legend(loc="upper left", ncol=2)
    time_ticks(ax2, b.index, 6, "%d %b")
    return fig, ("MACD is the gap between a 12- and a 26-period EMA; the bars show MACD minus its 9-period signal "
                 f"line. {data.source('EURUSD')}")


@fig_("bollinger_panel")
def bollinger_panel(data: BookData, arg: str):
    full = data.bars("EURUSD", "H1")
    lower, mid, upper = bollinger(full["close"], 20, 2.0)
    b = full.iloc[-24 * 12:]
    fig, ax = _fig(3.2)
    xs = candles(ax, b, width=0.6)
    n = len(b)
    ax.plot(xs, mid.iloc[-n:].to_numpy(), color=MUTED, lw=1, label="20-period average")
    ax.fill_between(xs, lower.iloc[-n:].to_numpy(), upper.iloc[-n:].to_numpy(), color=NAVY, alpha=0.08,
                    label="± 2 standard deviations")
    ax.legend(loc="upper left")
    time_ticks(ax, b.index, 6, "%d %b")
    price_axis(ax, 4)
    ax.set_title("EUR/USD, 1-hour chart with Bollinger Bands(20, 2)")
    return fig, ("Bands widen when volatility rises and squeeze when the market is quiet; a squeeze often comes "
                 f"before a breakout. {data.source('EURUSD')}")


@fig_("atr_panel")
def atr_panel(data: BookData, arg: str):
    full = data.bars("XAUUSD", "M15")
    a = atr(full, 14)
    b = full.iloc[-96 * 8:]
    fig, ax, ax2 = _price_panel(b, "Gold, 15-minute chart with ATR(14)", 1)
    ax2.plot(np.arange(len(b)), a.iloc[-len(b):].to_numpy(), color=GOLD, lw=1.1)
    ax2.set_ylabel("ATR ($)")
    time_ticks(ax2, b.index, 6, "%d %b %H:%M")
    return fig, ("ATR (average true range) is the average size of the last 14 candles, in price. Measuring "
                 "impulses, stop buffers and breakout buffers in ATR makes the same rules fit quiet and wild "
                 f"days. {data.source('XAUUSD')}")


@fig_("fibonacci")
def fibonacci(data: BookData, arg: str):
    b = data.last("XAUUSD", "H1", 20)
    h, lo = b["high"].to_numpy(float), b["low"].to_numpy(float)
    i_lo = int(np.argmin(lo[: int(len(b) * 0.7)]))
    i_hi = i_lo + int(np.argmax(h[i_lo:int(len(b) * 0.85)]))
    lo_p, hi_p = lo[i_lo], h[i_hi]
    fig, ax = _fig(3.3)
    xs = candles(ax, b, width=0.6)
    for f, col in ((0.236, MUTED), (0.382, TEAL), (0.5, NAVY), (0.618, GOLD), (0.786, RED)):
        y = hi_p - (hi_p - lo_p) * f
        ax.hlines(y, xs[i_hi], xs[-1], color=col, lw=0.9, ls="--")
        ax.text(xs[-1] + 0.5, y, f" {f * 100:.1f}%  {y:,.1f}", fontsize=7, va="center", color=col)
    ax.plot([xs[i_lo], xs[i_hi]], [lo_p, hi_p], color=INK, lw=0.8, ls=":")
    ax.set_xlim(xs[0] - 1, xs[-1] + 12)
    time_ticks(ax, b.index, 6, "%d %b")
    price_axis(ax, 0)
    ax.set_title("Gold, 1-hour chart: Fibonacci retracement of the last big swing")
    return fig, ("Retracement levels measured from the lowest low to the following high. Traders watch the 38.2%, "
                 "50% and 61.8% levels for pullbacks. "
                 f"{data.source('XAUUSD')}")


@fig_("mtf_gold")
def mtf_gold(data: BookData, arg: str):
    end = data.bars("XAUUSD", "M15").index[-1]
    fig, axes = plt.subplots(3, 1, figsize=(7.2, 6.4))
    for ax, tf, days in zip(axes, ("H4", "H1", "M15"), (40, 10, 2.5), strict=True):
        full = data.bars("XAUUSD", tf)
        e = ema(full["close"], 200)
        b = full[full.index >= end - pd.Timedelta(days=days)]
        xs = candles(ax, b, width=0.6)
        ax.plot(xs, e.iloc[-len(b):].to_numpy(), color=NAVY, lw=1.3)
        ax.set_title(f"{tf}: last {days:g} days, EMA 200", fontsize=8.5)
        time_ticks(ax, b.index, 5, "%d %b %H:%M")
        price_axis(ax, 0)
    fig.tight_layout()
    return fig, ("The same market on three timeframes, ending at the same moment. The higher timeframe gives the "
                 "direction and the key levels; the 15-minute chart gives the entry. "
                 f"{data.source('XAUUSD')}")


# =========================================================================== Part IV: strategies


@fig_("spread_vs_atr")
def spread_vs_atr(data: BookData, arg: str):
    tfs = ["M1", "M5", "M15", "H1", "H4", "D1"]
    fig, ax = _fig(3.0)
    width = 0.2
    for k, (s, col) in enumerate(zip(("EURUSD", "GBPUSD", "XAUUSD", "BTCUSD"), (NAVY, TEAL, GOLD, PURPLE),
                                     strict=True)):
        m1 = _year(data, s, "M1")
        busy = m1[(m1.index.hour >= 7) & (m1.index.hour < 17)]
        spread = float(busy["spread"].median()) * data.spec(s).point
        vals = []
        for tf in tfs:
            b = _year(data, s, tf)
            vals.append(spread / float(atr(b, 14).median()) * 100)
        ax.bar(np.arange(len(tfs)) + (k - 1.5) * width, vals, width, color=col, label=short(s))
    ax.set_xticks(range(len(tfs)))
    ax.set_xticklabels(tfs)
    ax.set_yscale("log")
    ax.set_ylabel("spread as % of a candle (log)")
    ax.legend(ncol=4)
    ax.set_title("The shorter the timeframe, the bigger the spread's bite")
    return fig, ("Median London/New York spread divided by the median ATR(14) of each timeframe, last 12 months. "
                 f"On 1-minute charts the spread can eat a large share of a typical candle. {data.source()}")


@fig_("breakout_example")
def breakout_example(data: BookData, arg: str):
    from bot.strategies import SessionBreakout

    sym = "XAUUSD"
    strat = SessionBreakout()
    cfg = data.strategy_config("session_breakout", sym)
    p = strat.params(cfg, sym)
    bars = data.last(sym, "M15", 90)
    spec = data.spec(sym)
    x = strat.context(bars, strat.prepare(bars, cfg, sym))
    mask = strat.wanted_mask(bars.index, cfg, sym)
    found = None
    for k in np.flatnonzero(mask)[::-1]:
        if k < 200:
            break
        d = strat.evaluate_at(x, int(k), sym, spec, _tick(bars, int(k), spec), cfg)
        if d.signal is not None:
            found = (int(k), d.signal)
            break
    fig, ax = _fig(3.3)
    if found is None:
        return fig, "No breakout signal in the period."
    k, sig = found
    day = bars.index[k].floor("D")
    w = bars[(bars.index >= day) & (bars.index < day + pd.Timedelta(hours=17))]
    xs = candles(ax, w, width=0.6, highlight={int(w.index.searchsorted(bars.index[k])): GOLD})
    a = w[w.index < day + pd.Timedelta(hours=int(p.range_end_utc[:2]))]
    ax.add_patch(Rectangle((xs[0] - 0.5, a["low"].min()), len(a), a["high"].max() - a["low"].min(), color=PURPLE,
                           alpha=0.12, lw=0))
    ax.text(xs[0], a["high"].max(), f" Asian range {p.range_start_utc}-{p.range_end_utc} UTC", fontsize=7.5,
            va="bottom", color=PURPLE)
    for level, col, lab in ((sig.entry, INK, "entry"), (sig.sl, RED, "stop (range middle)"), (sig.tp, TEAL, "target")):
        ax.hlines(level, xs[int(w.index.searchsorted(bars.index[k]))], xs[-1], color=col, lw=1,
                  ls="-" if lab == "entry" else "--")
        ax.text(xs[-1] + 0.5, level, f" {lab} {level:,.2f}", fontsize=7, va="center", color=col)
    ax.set_xlim(xs[0] - 1, xs[-1] + 16)
    time_ticks(ax, w.index, 6, "%H:%M")
    price_axis(ax, 0)
    ax.set_title(f"Breakout trading: Asian-range breakout on gold, {day:%d %b %Y}")
    return fig, (f"The most recent Asian-range breakout signal in the data: {plain_reason(sig.reason)}. "
                 f"{data.source(sym)}")


TF_OF = {"trend_pullback": "H1", "range_reversal": "H1", "session_breakout": "M15", "order_block": "M15",
         "supply_demand": "M15", "volume_profile": "M15"}
LABEL_OF = {"trend_pullback": "trend-pullback", "range_reversal": "range-reversal",
            "session_breakout": "Asian-range breakout", "order_block": "order-block", "supply_demand": "supply/demand",
            "volume_profile": "volume-profile"}
VP_SETUPS = {"breakout": "value-area breakout", "va_reversal": "value-area reversal", "poc_bounce": "POC bounce"}
VP_LEVELS = re.compile(r"POC ([\d.]+) \(zone ([\d.]+)-([\d.]+)\), VA ([\d.]+)-([\d.]+)")


def vp_setup(reason: str) -> str | None:
    m = re.search(r"volume profile (\w+)", str(reason))
    return m.group(1) if m else None


def _trade_chart(data: BookData, t: pd.Series, tf: str = "M15", before: int = 45, after: int = 22, title: str = "",
                 strategy: str = ""):
    """A real trade on its own timeframe: entry, stop, target, exit, and the strategy's own reference marks."""
    from bot.indicators import bollinger as _bb

    sym = t["symbol"]
    spec = data.spec(sym)
    d = 2 if spec.digits <= 3 else spec.digits
    full = data.bars(sym, tf)
    step = pd.Timedelta(seconds={"M15": 900, "H1": 3600}[tf])
    k_in = _pos(full.index, pd.Timestamp(t["open_time"]) - step)
    k_out = max(_pos(full.index, t["close_time"]), k_in + 1)
    lo_i, hi_i = max(0, k_in - before), min(len(full), k_out + after)
    w = full.iloc[lo_i:hi_i]
    fig, ax = _fig(3.6)
    xs = candles(ax, w, width=0.62, highlight={k_in - lo_i: GOLD})
    side = t["side"]
    if strategy == "trend_pullback":
        for n, col in ((50, GOLD), (200, NAVY)):
            ax.plot(xs, ema(full["close"], n).iloc[lo_i:hi_i].to_numpy(), color=col, lw=1.2, label=f"EMA {n}")
        ax.legend(loc="upper left")
    if strategy == "range_reversal":
        lower, mid, upper = _bb(full["close"], 20, 2.0)
        ax.fill_between(xs, lower.iloc[lo_i:hi_i].to_numpy(), upper.iloc[lo_i:hi_i].to_numpy(), color=NAVY,
                        alpha=0.07, lw=0)
        ax.plot(xs, mid.iloc[lo_i:hi_i].to_numpy(), color=MUTED, lw=0.9, label="middle band")
        ax.legend(loc="upper left")
    if strategy == "session_breakout":
        day = pd.Timestamp(t["open_time"]).floor("D")
        a = full[(full.index >= day) & (full.index < day + pd.Timedelta(hours=7))]
        if len(a):
            x0 = _pos(w.index, a.index[0])
            ax.add_patch(Rectangle((xs[min(x0, len(xs) - 1)] - 0.5, a["low"].min()), len(a),
                                   a["high"].max() - a["low"].min(), color=PURPLE, alpha=0.12, lw=0))
            ax.text(xs[min(x0, len(xs) - 1)], a["high"].max(), " Asian range", fontsize=7.3, va="bottom",
                    color=PURPLE)
    if strategy == "volume_profile":
        m = VP_LEVELS.search(str(t.get("signal_reason", "")))
        if m:
            poc, zlo, zhi, val, vah = (float(v) for v in m.groups())
            lo_w, hi_w = float(w["low"].min()), float(w["high"].max())
            margin = 0.6 * (hi_w - lo_w)
            ax.add_patch(Rectangle((xs[0] - 0.5, zlo), xs[-1] - xs[0] + 1, zhi - zlo, color=GOLD, alpha=0.14,
                                   lw=0))
            for level, lab, col, ls in ((poc, "POC", GOLD, "-"), (vah, "VAH", NAVY, "--"), (val, "VAL", NAVY, "--")):
                if lo_w - margin <= level <= hi_w + margin:
                    ax.hlines(level, xs[0], xs[-1], color=col, lw=1.0, ls=ls, alpha=0.9)
                    ax.text(xs[0], level, f"{lab} ", fontsize=7, color=col, ha="right", va="center")
    zone = _zone_from_reason(t.get("signal_reason", "")) if strategy != "volume_profile" else None
    if zone:
        m = re.search(r"from (\d\d)-(\d\d) (\d\d):(\d\d)", str(t["signal_reason"]))
        z0 = 0
        if m:
            ts = pd.Timestamp(year=pd.Timestamp(t["open_time"]).year, month=int(m.group(1)), day=int(m.group(2)),
                              hour=int(m.group(3)), minute=int(m.group(4)), tz="UTC")
            z0 = max(0, _pos(w.index, ts))
            if 0 < z0 < len(xs):
                ax.axvspan(xs[z0] - 0.5, xs[z0] + 0.5, color=PURPLE, alpha=0.12, lw=0)
                ax.text(xs[z0], w["high"].max(), "impulse ", fontsize=7, color=PURPLE, ha="right", va="top")
        col = UP if side == "buy" else DOWN
        ax.add_patch(Rectangle((xs[z0] - 0.5, zone[0]), xs[-1] - xs[z0] + 1, zone[1] - zone[0], color=col,
                               alpha=0.16, lw=0))
        label = "zone" if strategy != "order_block" else "order block"
        ax.text(xs[z0], zone[1] if side == "sell" else zone[0], f" {label}", fontsize=7.3,
                va="bottom" if side == "sell" else "top", color=col)
    xin = xs[min(k_in - lo_i + 1, len(xs) - 1)]
    xout = xs[min(k_out - lo_i, len(xs) - 1)]
    for level, col, lab in ((t["open_price"], INK, "entry"), (t["sl"], RED, "stop loss"), (t["tp"], TEAL, "target")):
        ax.hlines(level, xin, xs[-1], color=col, lw=1.1, ls="-" if lab == "entry" else "--")
        ax.text(xs[-1] + 0.5, level, f" {lab} {level:,.{d}f}", fontsize=7.2, va="center", color=col)
    ax.scatter([xin], [t["open_price"]], marker="^" if side == "buy" else "v", s=55, color=INK, zorder=6)
    ax.scatter([xout], [t["close_price"]], marker="X", s=50, color=TEAL if t["r_multiple"] > 0 else RED, zorder=6)
    ax.set_xlim(xs[0] - 1, xs[-1] + (16 if tf == "M15" else 18))
    time_ticks(ax, w.index, 6, "%d %b %H:%M")
    price_axis(ax, d)
    ax.set_title(title or f"{short(sym)} {side}, {tf} chart - result {t['r_multiple']:+.2f}R ({t['close_reason']})")
    return fig


def pick_trade(trades: pd.DataFrame, which: str, setup: str | None = None) -> pd.Series | None:
    if not len(trades):
        return None
    t = trades.sort_values("open_time")
    if setup:
        t = t[t["signal_reason"].map(vp_setup) == setup]
    if which == "win":
        sel = t[t["close_reason"] == "tp"]
    elif which == "loss":
        sel = t[t["close_reason"] == "sl"]
    elif which == "first_win":
        sel = t[t["close_reason"] == "tp"].iloc[:1]
    else:
        sel = t
    return sel.iloc[-1] if len(sel) else None


@fig_("strategy_trade")
def strategy_trade(data: BookData, arg: str):
    """arg = strategy:SYMBOL:win|loss|recent[:setup] (default settings, whole-history test; setup = a volume
    profile setup)."""
    strategy, sym, which, setup = (arg.split(":") + ["", "", "", ""])[:4]
    t = pick_trade(data.backtest(strategy, sym), which or "recent", setup or None)
    if t is None:
        fig, ax = _fig(2)
        return fig, f"No {LABEL_OF.get(strategy, strategy)} trades on {short(sym)} in this data."
    tf = TF_OF[strategy]
    fig = _trade_chart(data, t, tf, strategy=strategy, before=60 if tf == "H1" else 45,
                       after=30 if tf == "H1" else 22)
    kind = "winning" if t["r_multiple"] > 0 else "losing"
    label = VP_SETUPS.get(setup, LABEL_OF[strategy]) if setup else LABEL_OF[strategy]
    return fig, (f"A real {kind} {label} trade on {short(sym)} ({tf} chart), opened "
                 f"{pd.Timestamp(t['open_time']):%d %b %Y %H:%M} UTC: {plain_reason(t['signal_reason'])}. Result "
                 f"{t['r_multiple']:+.2f}R ({t['close_reason']}). Highlighted: the signal candle; triangle: entry; "
                 f"cross: exit. Taken from the test in this chapter, not chosen for looking good. "
                 f"{data.source(sym)}")


@fig_("volume_profile")
def volume_profile_fig(data: BookData, arg: str):
    """arg = SYMBOL: the previous session's profile (tick volume) and its levels carried into the next session,
    on the day of the latest winning volume-profile trade."""
    from bot.strategies.volume_profile import volume_profile as vp_calc

    sym = arg or "XAUUSD"
    spec = data.spec(sym)
    d = 2 if spec.digits <= 3 else spec.digits
    bars = data.bars(sym, "M15")
    t = pick_trade(data.backtest("volume_profile", sym), "win")
    day = pd.Timestamp(t["open_time"]).floor("D") if t is not None else bars.index[-1].floor("D")
    prev = day - pd.Timedelta(days=1)
    while prev > bars.index[0] and ((bars.index >= prev) & (bars.index < prev + pd.Timedelta(days=1))).sum() < 58:
        prev -= pd.Timedelta(days=1)  # skip weekends and holidays, as the strategy does
    p_bars = bars[(bars.index >= prev) & (bars.index < prev + pd.Timedelta(days=1))]
    d_bars = bars[(bars.index >= day) & (bars.index < day + pd.Timedelta(hours=18))]
    w = pd.concat([p_bars, d_bars])
    prof = vp_calc(p_bars["high"].to_numpy(float), p_bars["low"].to_numpy(float),
                   p_bars["tick_volume"].to_numpy(float), 400, 0.70, 0.5)
    fig, ax = _fig(3.9)
    xs = candles(ax, w, width=0.6)
    if prof is not None:
        n_prev = len(p_bars)
        centers = prof["bottom"] + (np.arange(len(prof["profile"])) + 0.5) * prof["step"]
        in_va = (centers >= prof["val"]) & (centers <= prof["vah"])
        widths = prof["profile"] * (0.55 * n_prev / prof["profile"].max())
        ax.barh(centers[in_va], widths[in_va], left=xs[0] - 0.5, height=prof["step"], color=NAVY, alpha=0.32, lw=0)
        ax.barh(centers[~in_va], widths[~in_va], left=xs[0] - 0.5, height=prof["step"], color=MUTED, alpha=0.18,
                lw=0)
        ax.add_patch(Rectangle((xs[0] - 0.5, prof["zlo"]), xs[-1] - xs[0] + 1, prof["zhi"] - prof["zlo"],
                               color=GOLD, alpha=0.16, lw=0))
        for level, lab, col, ls in ((prof["poc"], "POC", GOLD, "-"), (prof["vah"], "VAH", NAVY, "--"),
                                    (prof["val"], "VAL", NAVY, "--")):
            ax.hlines(level, xs[0] - 0.5, xs[-1], color=col, lw=1.3 if lab == "POC" else 1.0, ls=ls)
            ax.text(xs[-1] + 0.5, level, f" {lab} {level:,.{d}f}", fontsize=7.2, color=col, va="center")
        ax.axvline(xs[n_prev] - 0.5, color=MUTED, lw=0.9, ls=":")
        top = float(w["high"].max())
        ax.text(xs[n_prev // 2], top, "previous session: the profile", fontsize=7.5, ha="center", va="bottom",
                color=MUTED)
        ax.text(xs[min(n_prev + len(d_bars) // 2, len(xs) - 1)], top, "next session: its levels", fontsize=7.5,
                ha="center", va="bottom", color=MUTED)
    ax.set_xlim(xs[0] - 1, xs[-1] + 14)
    time_ticks(ax, w.index, 6, "%d %b %H:%M")
    price_axis(ax, d)
    ax.set_title(f"{short(sym)}, 15-minute chart: a volume profile and its levels")
    return fig, (f"The volume profile of {prev:%a %d %b %Y} (UTC day), built from tick volume with 400 price rows: "
                 f"bars in navy form the value area (70% of the volume), the gold line is the point of control and "
                 f"the gold band the high-volume cluster around it. The levels are carried into {day:%a %d %b}. "
                 f"{data.source(sym)}")


def _ob_trades(data: BookData) -> pd.DataFrame:
    t = data.holdout_trades()
    if len(t):
        t = t[(t["strategy"] == "order_block") & (t["symbol"] == "XAUUSD")]
    if not len(t):
        t = data.backtest("order_block", "XAUUSD", data.chosen_params("order_block", "XAUUSD"))
        if len(t) and "signal_reason" not in t:
            t = t.assign(signal_reason="")
    return t.reset_index(drop=True)


@fig_("walkforward_scheme")
def walkforward_scheme(data: BookData, arg: str):
    a, b = data.period()
    a, b = pd.Timestamp(a), pd.Timestamp(b)
    hold = b - pd.DateOffset(months=12)
    fig, ax = _fig(2.9)
    y, start = 0, a + pd.Timedelta(days=30)
    while True:
        tr_end = start + pd.DateOffset(months=12)
        te_end = tr_end + pd.DateOffset(months=3)
        if te_end > hold:
            break
        ax.barh(y, (tr_end - start).days, left=matplotlib.dates.date2num(start), color=NAVY, alpha=0.75,
                height=0.6)
        ax.barh(y, (te_end - tr_end).days, left=matplotlib.dates.date2num(tr_end), color=GOLD, height=0.6)
        y += 1
        start += pd.DateOffset(months=3)
    ax.axvspan(matplotlib.dates.date2num(hold), matplotlib.dates.date2num(b), color=RED, alpha=0.12, lw=0)
    ax.text(matplotlib.dates.date2num(hold) + 12, -0.4, "holdout:\nlast 12 months,\nchecked once",
            fontsize=7.5, color=RED, va="top")
    ax.xaxis_date()
    ax.set_yticks([])
    ax.invert_yaxis()
    ax.grid(axis="y", visible=False)
    ax.legend(handles=[Rectangle((0, 0), 1, 1, color=NAVY, alpha=0.75), Rectangle((0, 0), 1, 1, color=GOLD)],
              labels=["train: pick the best settings", "test: trade them on unseen data"], loc="upper center",
              bbox_to_anchor=(0.5, -0.12), ncol=2, frameon=False)
    ax.set_title("Walk-forward testing")
    return fig, ("Each row is one fold: settings are chosen on 12 months (navy) and then traded on the next 3 months "
                 "(gold) without changes. Only the gold slices count. The last 12 months (red) are kept aside and "
                 f"looked at once. Dates follow the exported data ({a:%b %Y} to {b:%b %Y}).")


@fig_("wf_folds")
def wf_folds(data: BookData, arg: str):
    f = data.folds()
    fig, ax = _fig(2.9)
    if not len(f):
        return fig, "Walk-forward results are not available in this build."
    f = f[f["symbol"] == (arg or "XAUUSD")]
    tests = list(dict.fromkeys(f["test"]))
    for k, (s, col) in enumerate((("order_block", NAVY), ("supply_demand", GOLD))):
        v = [float(f[(f["strategy"] == s) & (f["test"] == t)]["oos_sum_r"].fillna(0).sum()) for t in tests]
        ax.bar(np.arange(len(tests)) + (k - 0.5) * 0.38, v, 0.38, color=col, label=s.replace("_", " "))
    ax.axhline(0, color=INK, lw=0.6)
    ax.set_xticks(range(len(tests)))
    ax.set_xticklabels(tests, rotation=30, ha="right", fontsize=7)
    ax.set_ylabel("result of the test slice (R)")
    ax.legend()
    ax.set_title(f"Out-of-sample results by test window, {short(arg or 'XAUUSD')}")
    return fig, ("Each pair of bars is one 3-month test slice traded with the settings chosen on the previous 12 "
                 "months, from a walk-forward test of the order-block and supply-and-demand rules on gold.")


def _ob_full(data: BookData) -> pd.DataFrame:
    return data.backtest("order_block", "XAUUSD", data.chosen_params("order_block", "XAUUSD"))


def oos_avg_r(data: BookData, strategy: str = "order_block", sym: str = "XAUUSD") -> float | None:
    lab = data.lab_summary()
    row = lab[(lab["strategy"] == strategy) & (lab["symbol"] == sym)] if len(lab) else lab
    if not len(row) or not row["oos_trades"].iat[0]:
        return None
    return float(row["oos_sum_r"].iat[0]) / float(row["oos_trades"].iat[0])


def realistic_r(data: BookData) -> tuple[np.ndarray, float]:
    """The real order-block results with their average shifted to the out-of-sample average (an honest edge)."""
    r = r_values(_ob_full(data))
    target = oos_avg_r(data)
    if not len(r):
        return r, 0.0
    target = target if target is not None else min(float(r.mean()), 0.05)
    return r - (r.mean() - target), target


@fig_("r_hist")
def r_hist(data: BookData, arg: str):
    r = r_values(_ob_full(data))
    fig, ax = _fig(2.7)
    if not len(r):
        return fig, "No trades."
    bins = np.arange(np.floor(r.min()) - 0.25, np.ceil(r.max()) + 0.5, 0.5)
    n, edges, patches = ax.hist(r, bins=bins, color=NAVY, rwidth=0.85)
    for p, e in zip(patches, edges[:-1], strict=True):
        p.set_facecolor(TEAL if e >= 0 else RED)
    ax.axvline(r.mean(), color=GOLD, lw=1.5)
    ax.text(r.mean(), n.max(), f" average {r.mean():+.2f}R", color=GOLD, fontsize=8)
    ax.set_xlabel("result per trade (R)")
    ax.set_ylabel("trades")
    ax.set_title(f"Order blocks on gold: {len(r)} trades, {np.mean(r > 0):.0%} winners")
    return fig, ("Distribution of results, in R, of the order-block strategy on gold over the whole history "
                 "(including the period the settings were chosen on, so it flatters the strategy). Many small "
                 f"losses and fewer large wins is what a 3R target looks like. {data.source('XAUUSD')}")


@fig_("ob_equity")
def ob_equity(data: BookData, arg: str):
    t = _ob_full(data)
    fig, ax = _fig(2.8)
    if not len(t):
        return fig, "No trades."
    t = t.sort_values("close_time")
    cum = t["r_multiple"].astype(float).cumsum().to_numpy()
    ax.plot(t["close_time"], cum, color=NAVY, lw=1.5)
    _, b = data.period()
    hold = pd.Timestamp(b) - pd.DateOffset(months=12)
    ax.axvspan(hold, pd.Timestamp(b), color=RED, alpha=0.1, lw=0)
    ax.text(hold, cum.max(), " holdout", color=RED, fontsize=7.5, va="top")
    ax.set_ylabel("cumulative R")
    ax.set_title("Order blocks on gold: cumulative result in R")
    return fig, ("Running total of R for the same settings over the whole history. Long flat or falling stretches "
                 f"are normal even for a strategy with an edge. {data.source('XAUUSD')}")


# =========================================================================== Part V and VI: risk, consistency


def _paths(r: np.ndarray, risk: float, n_trades: int, runs: int, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    draws = rng.choice(r, size=(runs, n_trades), replace=True)
    return np.cumprod(np.maximum(1 + draws * risk / 100, 0.0), axis=1) * 10_000


def mc_risk_table(r: np.ndarray, levels=(0.5, 1, 2, 5, 10), n_trades: int = 200, runs: int = 4000) -> list[dict]:
    out = []
    for risk in levels:
        eq = _paths(r, risk, n_trades, runs)
        eq = np.concatenate([np.full((runs, 1), 10_000.0), eq], axis=1)
        peak = np.maximum.accumulate(eq, axis=1)
        dd = ((peak - eq) / peak).max(axis=1) * 100
        out.append({"risk": risk, "median_end": float(np.median(eq[:, -1])),
                    "p5_end": float(np.percentile(eq[:, -1], 5)),
                    "p_dd20": float((dd >= 20).mean()), "p_dd50": float((dd >= 50).mean()),
                    "median_dd": float(np.median(dd))})
    return out


@fig_("risk_paths")
def risk_paths(data: BookData, arg: str):
    r, avg = realistic_r(data)
    fig, ax = _fig(3.2)
    if not len(r):
        return fig, "No trades."
    for risk, col in zip((0.5, 2, 5, 10), (TEAL, NAVY, GOLD, RED), strict=True):
        eq = np.maximum(_paths(r, risk, 200, 3000), 1.0)
        ax.plot(np.median(eq, axis=0), color=col, lw=1.6, label=f"{risk:g}% risk: median")
        ax.plot(np.percentile(eq, 5, axis=0), color=col, lw=0.9, ls="--")
    ax.set_yscale("log")
    ax.axhline(10_000, color=INK, lw=0.6)
    ax.set_xlabel("trades")
    ax.set_ylabel("account ($, log scale)")
    ax.legend(ncol=2, loc="lower left")
    ax.set_title("Same strategy, different risk per trade")
    return fig, ("3,000 simulated sequences of 200 trades drawn from the real test results of the order-block "
                 "strategy on gold, "
                 f"with their average set to the out-of-sample average of {avg:+.2f}R per trade, starting from "
                 "$10,000. Solid: the median outcome; dashed: the unlucky 5%. The edge is the same in every line; "
                 "only the risk per trade changes.")


@fig_("variance_paths")
def variance_paths(data: BookData, arg: str):
    r, avg = realistic_r(data)
    fig, ax = _fig(3.0)
    if not len(r):
        return fig, "No trades."
    rng = np.random.default_rng(5)
    for k in range(20):
        seq = rng.choice(r, size=100, replace=True)
        ax.plot(np.cumsum(seq), color=NAVY if k else GOLD, lw=0.8 if k else 1.8, alpha=0.45 if k else 1)
    ax.axhline(0, color=INK, lw=0.6)
    ax.set_xlabel("trades")
    ax.set_ylabel("cumulative R")
    ax.set_title("Twenty traders, one strategy, twenty different years")
    return fig, ("Twenty random sequences of 100 trades drawn from the same order-block results (average "
                 f"{avg:+.2f}R per trade, as out of sample). Same rules, same edge, very different paths: judging a "
                 "strategy on 10 or 20 trades is mostly judging luck.")


# =========================================================================== Part VII and VIII


@fig_("order_types")
def order_types(data: BookData, arg: str):
    fig, ax = _fig(3.3, w=6.4)
    ax.axhline(5, color=INK, lw=2)
    ax.text(3.3, 5.15, "current price", fontsize=8.5, weight="bold")
    items = [(7.4, "Sell limit", "sell higher than now (expect a turn down)", RED),
             (6.4, "Buy stop", "buy only if price rises to here (breakout)", TEAL),
             (3.6, "Sell stop", "sell only if price falls to here (breakdown)", RED),
             (2.6, "Buy limit", "buy cheaper than now (expect a bounce)", TEAL)]
    for y, name, desc, col in items:
        ax.hlines(y, 3.2, 9.6, color=col, lw=1.4, ls="--")
        ax.text(0.2, y, name, fontsize=8.8, weight="bold", color=col, va="center")
        ax.text(3.3, y + 0.18, desc, fontsize=7.8, va="bottom")
    ax.annotate("", (1.5, 8.6), (1.5, 1.2), arrowprops={"arrowstyle": "->", "color": MUTED})
    ax.text(1.6, 8.6, "higher prices", fontsize=7.5, color=MUTED)
    ax.set_xlim(0, 10)
    ax.set_ylim(1, 9)
    ax.axis("off")
    return fig, ("Illustration: where each pending order sits relative to the current price. Limit orders wait for "
                 "a better price; stop orders wait for confirmation that price is moving.")




# =========================================================================== smart-money concepts (Part V)


def _gold_m15(data: BookData, days: int = 150) -> pd.DataFrame:
    return data.last("XAUUSD", "M15", days)


@fig_("liquidity_sweep")
def liquidity_sweep(data: BookData, arg: str):
    b = _gold_m15(data)
    h, lo, c = (b[k].to_numpy(float) for k in ("high", "low", "close"))
    a = atr(b, 14).to_numpy()
    highs, lows = _pivots(h, lo, 3)
    found = None
    for k in range(len(b) - 25, 80, -1):
        if not a[k] > 0:
            continue
        ph = [j for j in highs if k - 60 <= j <= k - 4]
        for x in range(len(ph)):
            for y in range(x + 1, len(ph)):
                j1, j2 = ph[x], ph[y]
                level = max(h[j1], h[j2])
                if (j2 - j1 >= 6 and abs(h[j1] - h[j2]) <= 0.15 * a[k] and h[j1 + 1:k].max() <= level + 0.05 * a[k]
                        and h[k] > level + 0.1 * a[k] and c[k] < level and c[min(k + 12, len(c) - 1)] < c[k] - a[k]):
                    found = (k, j1, j2, level)
                    break
            if found:
                break
        if found:
            break
    fig, ax = _fig(3.4)
    if not found:
        return fig, "No clean liquidity sweep found in the period."
    k, j1, j2, level = found
    w0 = max(0, j1 - 10)
    w = b.iloc[w0:k + 24]
    xs = candles(ax, w, width=0.62, highlight={k - w0: GOLD})
    ax.hlines(level, xs[j1 - w0], xs[k - w0], color=NAVY, lw=1, ls="--")
    for j in (j1, j2):
        ax.scatter([xs[j - w0]], [h[j] + 0.15 * a[k]], marker="v", color=RED, s=22, zorder=5)
    ax.text(xs[j1 - w0], level, " equal highs: stop orders rest above", fontsize=7.4, va="bottom", color=NAVY)
    ax.annotate("sweep: trades above the highs,\ncloses back below", (xs[k - w0], h[k]),
                (xs[k - w0] + 6, h[k] + 0.6 * a[k]), fontsize=7.6, arrowprops={"arrowstyle": "->", "color": INK})
    ax.set_ylim(w["low"].min() - 0.5 * a[k], h[k] + 1.6 * a[k])
    time_ticks(ax, w.index, 6, "%d %b %H:%M")
    price_axis(ax, 2)
    ax.set_title("Gold, 15-minute chart: a liquidity sweep of equal highs")
    return fig, ("Found by an exact rule: two swing highs within 0.15 ATR of each other, then a candle that trades "
                 "more than 0.1 ATR above them and closes back below, followed by a fall of at least 1 ATR. "
                 f"{data.source('XAUUSD')}")


@fig_("choch")
def choch(data: BookData, arg: str):
    b = _gold_m15(data)
    h, lo, c = (b[k].to_numpy(float) for k in ("high", "low", "close"))
    a = atr(b, 14).to_numpy()
    highs, lows = _pivots(h, lo, 3)
    found = None
    for k in range(len(b) - 20, 100, -1):
        hs = [j for j in highs if j + 3 < k][-3:]
        ls = [j for j in lows if j + 3 < k][-3:]
        if len(hs) < 3 or len(ls) < 3 or k - hs[0] > 90:
            continue
        lower_highs = h[hs[0]] > h[hs[1]] > h[hs[2]]
        lower_lows = lo[ls[0]] > lo[ls[1]] > lo[ls[2]]
        last_lh = h[hs[2]]
        later = c[min(k + 12, len(c) - 1)]
        if (lower_highs and lower_lows and c[k] > last_lh + 0.2 * a[k] and c[k - 1] <= last_lh
                and later > c[k] + 0.5 * a[k]):
            found = (k, hs, ls, last_lh)
            break
    fig, ax = _fig(3.4)
    if not found:
        return fig, "No clean change of character found in the period."
    k, hs, ls, level = found
    w0 = max(0, min(hs[0], ls[0]) - 6)
    w = b.iloc[w0:k + 20]
    xs = candles(ax, w, width=0.62, highlight={k - w0: GOLD})
    span = w["high"].max() - w["low"].min()
    for j in hs:
        ax.scatter([xs[j - w0]], [h[j] + span * 0.02], marker="v", color=RED, s=22, zorder=5)
        ax.text(xs[j - w0], h[j] + span * 0.05, "LH", fontsize=7, ha="center", color=RED)
    for j in ls:
        ax.scatter([xs[j - w0]], [lo[j] - span * 0.02], marker="^", color=TEAL, s=22, zorder=5)
        ax.text(xs[j - w0], lo[j] - span * 0.07, "LL", fontsize=7, ha="center", color=TEAL)
    ax.hlines(level, xs[hs[2] - w0], xs[k - w0] + 3, color=NAVY, lw=1, ls="--")
    ax.annotate("change of character: first close\nabove the last lower high", (xs[k - w0], c[k]),
                (xs[k - w0] + 4, w["low"].min() + span * 0.12), fontsize=7.6,
                arrowprops={"arrowstyle": "->", "color": INK})
    time_ticks(ax, w.index, 6, "%d %b %H:%M")
    price_axis(ax, 2)
    ax.set_title("Gold, 15-minute chart: a downtrend's change of character")
    return fig, ("Lower highs (LH) and lower lows (LL) define the downtrend; the first close above the most recent "
                 "lower high is the first sign that buyers have taken control. Swings use 3 candles on each side. "
                 f"{data.source('XAUUSD')}")


@fig_("fvg")
def fvg(data: BookData, arg: str):
    b = _gold_m15(data, 60)
    o, h, lo, c = (b[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    a = atr(b, 14).to_numpy()
    found = None
    for i in range(len(b) - 30, 30, -1):
        if (a[i] > 0 and lo[i] > h[i - 2] + 0.3 * a[i] and c[i - 1] - o[i - 1] >= 1.5 * a[i]
                and lo[i + 1:i + 25].min() <= h[i - 2] + (lo[i] - h[i - 2]) * 0.5):
            found = i
            break
    fig, ax = _fig(3.4)
    if found is None:
        return fig, "No clear fair value gap found in the period."
    i = found
    w0 = i - 25
    w = b.iloc[w0:i + 28]
    xs = candles(ax, w, width=0.62, highlight={i - 1 - w0: GOLD})
    ax.add_patch(Rectangle((xs[i - 2 - w0] - 0.5, h[i - 2]), xs[-1] - xs[i - 2 - w0] + 1, lo[i] - h[i - 2],
                           color=UP, alpha=0.18, lw=0))
    ax.text(xs[i - 2 - w0], lo[i], " fair value gap", fontsize=7.4, va="bottom", color=UP)
    ax.annotate("displacement candle", (xs[i - 1 - w0], c[i - 1]), (xs[i - 1 - w0] - 22, c[i - 1]),
                fontsize=7.4, arrowprops={"arrowstyle": "->", "color": INK}, va="center")
    time_ticks(ax, w.index, 6, "%d %b %H:%M")
    price_axis(ax, 2)
    ax.set_title("Gold, 15-minute chart: a bullish fair value gap")
    return fig, ("A fair value gap is the gap between the high of the candle before a displacement candle and the low "
                 "of the candle after it: price moved so fast that it traded only one way through that range. Here "
                 f"price later came back into the gap. {data.source('XAUUSD')}")


@fig_("premium_discount")
def premium_discount(data: BookData, arg: str):
    b = data.last("XAUUSD", "H1", 20)
    h, lo = b["high"].to_numpy(float), b["low"].to_numpy(float)
    i_lo = int(np.argmin(lo[: int(len(b) * 0.7)]))
    i_hi = i_lo + int(np.argmax(h[i_lo:int(len(b) * 0.85)]))
    lo_p, hi_p = lo[i_lo], h[i_hi]
    eq = (lo_p + hi_p) / 2
    fig, ax = _fig(3.3)
    xs = candles(ax, b, width=0.6)
    ax.add_patch(Rectangle((xs[i_hi] - 0.5, eq), xs[-1] - xs[i_hi] + 1, hi_p - eq, color=RED, alpha=0.08, lw=0))
    ax.add_patch(Rectangle((xs[i_hi] - 0.5, lo_p), xs[-1] - xs[i_hi] + 1, eq - lo_p, color=TEAL, alpha=0.08, lw=0))
    ax.hlines(eq, xs[i_hi], xs[-1], color=NAVY, lw=1, ls="--")
    ax.text(xs[-1] + 0.5, eq, f" equilibrium {eq:,.1f}", fontsize=7.2, va="center", color=NAVY)
    ax.text(xs[-1] + 0.5, (eq + hi_p) / 2, " premium:\n sell here", fontsize=7.2, va="center", color=RED)
    ax.text(xs[-1] + 0.5, (eq + lo_p) / 2, " discount:\n buy here", fontsize=7.2, va="center", color=TEAL)
    ax.plot([xs[i_lo], xs[i_hi]], [lo_p, hi_p], color=INK, lw=0.8, ls=":")
    ax.set_xlim(xs[0] - 1, xs[-1] + 15)
    time_ticks(ax, b.index, 6, "%d %b")
    price_axis(ax, 0)
    ax.set_title("Gold, 1-hour chart: premium and discount of the last swing")
    return fig, ("The swing from the lowest low to the following high is split at 50%. In an up-move, buyers want to "
                 f"buy in the lower half (discount), not the upper half (premium). {data.source('XAUUSD')}")


@fig_("sd_types")
def sd_types(data: BookData, arg: str):
    fig, axes = _fig(4.4, rows=2, cols=2)
    shapes = {
        "Rally-base-rally: demand (continuation)": ([0, 2.4, 2.3, 2.45, 2.35, 4.6, 5.2], "buy", (2.25, 2.5)),
        "Drop-base-rally: demand (reversal)": ([5, 2.6, 2.5, 2.65, 2.55, 4.6, 5.2], "buy", (2.45, 2.7)),
        "Drop-base-drop: supply (continuation)": ([5.2, 2.8, 2.9, 2.75, 2.85, 0.6, 0.2], "sell", (2.7, 2.95)),
        "Rally-base-drop: supply (reversal)": ([0.2, 2.6, 2.7, 2.55, 2.65, 0.6, 0.2], "sell", (2.5, 2.75)),
    }
    for ax, (title, (ys, side, zone)) in zip(axes.flat, shapes.items(), strict=True):
        ax.plot(range(len(ys)), ys, color=NAVY, lw=1.8)
        ax.axhspan(zone[0], zone[1], xmin=0.2, xmax=1, color=UP if side == "buy" else DOWN, alpha=0.18, lw=0)
        ax.text(len(ys) - 1, zone[1] if side == "sell" else zone[0], "zone ", fontsize=7, ha="right",
                va="bottom" if side == "sell" else "top", color=UP if side == "buy" else DOWN)
        ax.set_title(title, fontsize=8.3)
        ax.set_xticks([])
        ax.set_yticks([])
        ax.grid(False)
    fig.tight_layout()
    return fig, ("Illustration: the four base formations. The base is the pause; the zone covers it; the move away "
                 "(the leg-out) shows how strong the imbalance was.")


# =========================================================================== a complete trading day (Part IX)


def day_trade_row(data: BookData) -> pd.Series | None:
    """The most recent winning order-block trade on gold (default rules) whose 4-hour trend agreed with it."""
    t = data.backtest("order_block", "XAUUSD")
    if not len(t):
        return None
    h4 = data.bars("XAUUSD", "H4")
    e = ema(h4["close"], 200)
    for _, row in t[t["close_reason"] == "tp"].sort_values("open_time", ascending=False).iterrows():
        k = _pos(h4.index, pd.Timestamp(row["open_time"])) - 1
        if k < 200 or np.isnan(e.iat[k]):
            continue
        agree = h4["close"].iat[k] > e.iat[k] if row["side"] == "buy" else h4["close"].iat[k] < e.iat[k]
        if agree:
            return row
    return pick_trade(t, "win")


@fig_("day_context")
def day_context(data: BookData, arg: str):
    t = day_trade_row(data)
    fig, axes = plt.subplots(3, 1, figsize=(7.2, 7.6))
    if t is None:
        return fig, "No example trade available."
    entry_t = pd.Timestamp(t["open_time"])
    day = entry_t.floor("D")
    zone = _zone_from_reason(t.get("signal_reason", ""))
    for ax, tf, start, end in ((axes[0], "H4", entry_t - pd.Timedelta(days=15), entry_t),
                               (axes[1], "H1", entry_t - pd.Timedelta(days=3), entry_t),
                               (axes[2], "M15", entry_t - pd.Timedelta(hours=12), entry_t)):
        full = data.bars("XAUUSD", tf)
        e = ema(full["close"], 200)
        mask = (full.index >= start) & (full.index < end)
        w = full[mask]
        xs = candles(ax, w, width=0.6)
        ax.plot(xs, e[mask].to_numpy(), color=NAVY, lw=1.2)
        if zone:
            ax.axhspan(zone[0], zone[1], color=DOWN if t["side"] == "sell" else UP, alpha=0.15, lw=0)
        ax.set_title(f"{tf}: up to the moment of the decision", fontsize=8.5)
        time_ticks(ax, w.index, 5, "%d %b %H:%M")
        price_axis(ax, 0)
    fig.tight_layout()
    return fig, (f"Gold on {day:%d %b %Y}, top down: four-hour, one-hour and 15-minute charts with the 200 EMA (navy) "
                 f"and the order-block zone (shaded), each ending when the trade was taken. {data.source('XAUUSD')}")


@fig_("day_trade")
def day_trade(data: BookData, arg: str):
    t = day_trade_row(data)
    if t is None:
        fig, ax = _fig(2)
        return fig, "No example trade available."
    fig = _trade_chart(data, t, "M15", strategy="order_block", before=40, after=26)
    return fig, (f"The same trade from entry to exit: {plain_reason(t['signal_reason'])}. "
                 f"Result {t['r_multiple']:+.2f}R. {data.source('XAUUSD')}")
