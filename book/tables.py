"""Tables for the book. Each function takes (BookData, arg) and returns (rows, caption[, column widths]);
rows[0] is the header. Values come from the exported symbol specifications, the price history, the owner's
config and the project's own functions (sizing, strategy rules, backtester), never typed in by hand."""

from __future__ import annotations

import json
from collections.abc import Callable

import numpy as np
import pandas as pd

from book.data import LABEL, PIP, SYMBOLS, BookData, r_values, short
from bot.config import load_strategy_config
from bot.indicators import atr
from bot.risk import size_position

TABLES: dict[str, Callable] = {}


def tab_(name: str):
    def deco(fn):
        TABLES[name] = fn
        return fn
    return deco


def money(v: float, d: int = 2) -> str:
    return f"-${abs(v):,.{d}f}" if v < 0 else f"${v:,.{d}f}"


def pip_value(data: BookData, sym: str, lots: float = 1.0) -> float:
    s = data.spec(sym)
    return PIP[sym] / s.tick_size * s.tick_value * lots


def busy_spread_points(data: BookData, sym: str) -> float:
    m1 = data.last(sym, "M1", 365)
    m1 = m1[(m1.index.hour >= 7) & (m1.index.hour < 17) & (m1.index.weekday < 5 if sym != "BTCUSD" else True)]
    return float(m1["spread"].median())


def typical_stop(data: BookData, sym: str) -> float:
    """A typical order-block stop on the 15-minute chart: about 1.5 x the median ATR(14) of the last year."""
    b = data.last(sym, "M15", 365)
    return 1.5 * float(atr(b, 14).median())


# =========================================================================== Part I


@tab_("instruments")
def instruments(data: BookData, arg: str):
    rows = [["Instrument", "Base / quote", "Exness symbol", "Price digits", "1 pip (this book)", "Contract per lot",
             "Smallest trade"]]
    for s in SYMBOLS:
        sp = data.spec(s)
        unit = {"XAUUSD": "troy ounces", "BTCUSD": "bitcoin"}.get(s, sp.currency_margin or s[:3])
        base, quote = (s[:3], s[3:])
        rows.append([LABEL[s], f"{base} / {quote}", sp.name, str(sp.digits), f"{PIP[s]:g}",
                     f"{sp.contract_size:,.0f} {unit}", f"{sp.volume_min:g} lot"])
    for s in ("USDCHF", "AUDUSD", "USDCAD", "NZDUSD"):
        rows.append([LABEL[s], f"{s[:3]} / {s[3:]}", f"{s}m", "5", "0.0001", f"100,000 {s[:3]}", "0.01 lot"])
    return rows, ("The instruments in this book. The first five come from the exported Exness specifications; the "
                  "other four majors follow the standard forex contract (check your broker's specification).")


@tab_("majors")
def majors(data: BookData, arg: str):
    rows = [["Pair", "Nickname", "Central banks", "What often moves it"],
            ["EUR/USD", "Fiber", "ECB / Fed", "Rate gap between euro area and US; risk mood; the dollar"],
            ["GBP/USD", "Cable", "BoE / Fed", "UK inflation and rates; UK politics; the dollar"],
            ["USD/JPY", "Gopher", "Fed / BoJ", "US-Japan bond yield gap; BoJ policy; safe-haven flows"],
            ["USD/CHF", "Swissy", "Fed / SNB", "Safe-haven flows; SNB actions; euro area news"],
            ["AUD/USD", "Aussie", "RBA / Fed", "China demand; iron ore and gold; global risk appetite"],
            ["USD/CAD", "Loonie", "Fed / BoC", "Oil prices; US-Canada trade and rates"],
            ["NZD/USD", "Kiwi", "RBNZ / Fed", "Dairy prices; China demand; global risk appetite"]]
    return rows, "The seven major currency pairs: every one includes the US dollar."


# =========================================================================== Chapter 2


@tab_("pip_values")
def pip_values(data: BookData, arg: str):
    rows = [["Instrument", "1 pip", "Value of 1 pip: 1 lot", "0.10 lot", "0.01 lot"]]
    for s in SYMBOLS:
        rows.append([LABEL[s], f"{PIP[s]:g}", money(pip_value(data, s)), money(pip_value(data, s, 0.1)),
                     money(pip_value(data, s, 0.01), 3)])
    return rows, ("Value of one pip for a US-dollar account, from each symbol's tick size and tick value. USD/JPY's "
                  "value changes with the exchange rate (shown at the rate when the specification was exported).")


@tab_("pnl_examples")
def pnl_examples(data: BookData, arg: str):
    rows = [["Instrument", "Trade", "Entry", "Exit", "Move", "Lots", "Profit / loss"]]
    for s, side, move_pips, lots in (("EURUSD", "buy", 25, 0.5), ("USDJPY", "sell", -40, 0.3),
                                     ("XAUUSD", "buy", -60, 0.05), ("BTCUSD", "sell", 900, 0.02)):
        sp = data.spec(s)
        entry = round(data.price(s), sp.digits)
        exit_ = round(entry + move_pips * PIP[s], sp.digits)
        sign = 1 if side == "buy" else -1
        pnl = (exit_ - entry) * sign / sp.tick_size * sp.tick_value * lots
        rows.append([LABEL[s], side, f"{entry:,.{sp.digits}f}", f"{exit_:,.{sp.digits}f}",
                     f"{move_pips:+,} pips", f"{lots:g}", money(pnl)])
    return rows, ("Worked profit and loss: (exit - entry) x direction / tick size x tick value x lots. Entry prices "
                  "are the last prices in the data; the moves are examples.")


@tab_("spread_costs")
def spread_costs(data: BookData, arg: str):
    rows = [["Instrument", "Typical spread (07-17 UTC)", "Bad minutes at rollover (21:00 UTC)", "Cost per 1 lot",
             "Cost per 0.01 lot"]]
    for s in SYMBOLS:
        sp = data.spec(s)
        m1 = data.last(s, "M1", 365)
        busy = busy_spread_points(data, s)
        roll = float(m1[m1.index.hour == 21]["spread"].quantile(0.9))
        cost = busy * sp.tick_value * (sp.point / sp.tick_size)
        rows.append([LABEL[s], f"{busy * sp.point / PIP[s]:.1f} pips", f"{roll * sp.point / PIP[s]:.1f} pips",
                     money(cost), money(cost / 100, 3)])
    return rows, ("Typical spread = the median minute between 07:00 and 17:00 UTC; bad minutes at rollover = the "
                  "90th percentile between 21:00 and 22:00 UTC (one minute in ten is worse). Costs are for one round "
                  f"trip (open + close) at the typical spread, last 12 months. {data.source()}")


@tab_("swaps")
def swaps(data: BookData, arg: str):
    rows = [["Instrument", "Swap long, per lot per night", "Swap short, per lot per night"]]
    for s in SYMBOLS:
        sp = data.spec(s)
        per_point = sp.tick_value * (sp.point / sp.tick_size)
        rows.append([LABEL[s], money(sp.swap_long * per_point), money(sp.swap_short * per_point)])
    return rows, ("Overnight financing from the exported Exness specifications (quoted in points and converted to "
                  "dollars). Negative = you pay. Forex charges three nights on Wednesday; swaps change often, so "
                  "check the specification in MT5 before holding overnight.")


# =========================================================================== Chapter 3


@tab_("leverage")
def leverage(data: BookData, arg: str):
    price = data.price("EURUSD")
    notional = 100_000 * price
    rows = [["Leverage", "Margin for 1 lot EUR/USD", "Margin for 0.1 lot", "1 lot: account change if EUR/USD moves 1%"]]
    for lev in (1, 10, 30, 100, 500):
        rows.append([f"1:{lev}", money(notional / lev, 0), money(notional / lev / 10, 0),
                     f"{notional * 0.01 / 10_000 * 100:,.0f}% of a $10,000 account"])
    return rows, (f"Leverage changes the deposit (margin), not the risk: 1 lot of EUR/USD at {price:.4f} is worth "
                  f"{money(notional, 0)} and a 1% move is {money(notional * 0.01, 0)} at any leverage.")


@tab_("sessions")
def sessions(data: BookData, arg: str):
    rows = [["Session", "Local opening hours", "UTC, northern summer", "UTC, northern winter",
             "Kampala time (summer / winter)"],
            ["Sydney", "about 08:00-17:00", "22:00-07:00", "21:00-06:00", "01:00-10:00 / 00:00-09:00"],
            ["Tokyo", "about 09:00-18:00", "00:00-09:00", "00:00-09:00", "03:00-12:00"],
            ["London", "about 08:00-17:00", "07:00-16:00", "08:00-17:00", "10:00-19:00 / 11:00-20:00"],
            ["New York", "about 08:00-17:00", "12:00-21:00", "13:00-22:00", "15:00-24:00 / 16:00-01:00"]]
    return rows, ("Approximate session hours. Sydney's summer is the northern winter, so its shift runs the other "
                  "way; Japan and Uganda do not use daylight saving.")


# =========================================================================== Part IV-V


@tab_("ob_rules")
def ob_rules(data: BookData, arg: str):
    d = load_strategy_config("order_block", data.config_dir) if data.config_dir else load_strategy_config(
        "order_block")
    p = d.defaults
    tuned = data.chosen_params("order_block", "XAUUSD")
    meaning = {
        "displacement_atr": ("Impulse size", "the impulse candle's body must be at least this many ATRs"),
        "require_bos": ("Break of structure required", "the impulse must close beyond the last confirmed swing"),
        "swing_len": ("Swing width", "candles on each side that confirm a swing"),
        "max_zone_age_bars": ("Zone life", "the zone expires after this many 15-minute candles"),
        "confirm": ("Entry trigger", "touch = enter on contact; rejection = wait for a close back out"),
        "trend_filter": ("Trend filter", "ema = buy only above the EMA, sell only below"),
        "ema_period": ("Trend EMA", "length of the trend-filter EMA"),
        "session.start_utc": ("Trading starts", "first candle close that may trade (UTC)"),
        "session.end_utc": ("Trading ends", "last time a new trade may open (UTC)"),
        "exit.rr": ("Target", "target = this many times the risk"),
        "exit.sl_buffer_atr": ("Stop buffer", "the stop sits this many ATRs beyond the zone"),
        "exit.max_hold_minutes": ("Time stop", "minutes after which the trade is closed"),
        "exit.exit_before_rollover": ("Flat before rollover", "close before 21:00 UTC to avoid swap"),
    }

    def get(dotted: str):
        cur = p
        for k in dotted.split("."):
            cur = cur.get(k, "") if isinstance(cur, dict) else ""
        return cur

    def show(v):
        return {True: "yes", False: "no"}.get(v, str(v)) if isinstance(v, bool) else str(v)

    rows = [["Setting", "Standard rules", "Walk-forward choice for gold", "Meaning"]]
    for key, (label, desc) in meaning.items():
        rows.append([label, show(get(key)), show(tuned.get(key, get(key))), desc])
    return rows, ("The order-block rules used in this chapter's tests, and the settings a walk-forward test chose "
                  "for gold on out-of-sample data."), None


STRATEGY_NAMES = {"order_block": "order blocks", "supply_demand": "supply and demand",
                  "session_breakout": "Asian-range breakout", "volume_profile": "volume profile",
                  "quiet_range": "quiet-hours range"}


def strategy_name(key: str) -> str:
    return STRATEGY_NAMES.get(key, key.replace("_", " "))


@tab_("lab_results")
def lab_results(data: BookData, arg: str):
    """arg = comma-separated strategies to show (default: order blocks and supply/demand)."""
    lab = data.lab_summary()
    rows = [["Strategy", "Instrument", "Trades out of sample", "Profit factor (R)", "Total R", "Holdout trades",
             "Holdout total R", "Chosen"]]
    if not len(lab):
        rows.append(["(not available in this build)"] + [""] * 7)
        return rows, "Walk-forward results."
    shown = [x for x in (arg or "order_block,supply_demand").split(",") if x]
    tested = len(lab["strategy"].unique())
    backtests = int(lab["combos"].sum()) if "combos" in lab else 0
    lab = lab[lab["strategy"].isin(shown)]
    lab = lab.assign(_o=lab["strategy"].map(shown.index)).sort_values(["symbol", "_o"])
    for _, r in lab.iterrows():
        rows.append([strategy_name(r["strategy"]), short(r["symbol"]), f"{int(r.get('oos_trades', 0) or 0)}",
                     f"{float(r.get('oos_pf_r', float('nan'))):.2f}", f"{float(r.get('oos_sum_r', 0)):+.1f}",
                     f"{int(r.get('holdout_trades', 0) or 0)}", f"{float(r.get('holdout_sum_r', 0)):+.1f}",
                     "yes" if r.get("chosen") in (True, "True") else ""])
    names = " and ".join(strategy_name(x) for x in shown)
    return rows, (f"Walk-forward results for {names} on Exness data, part of one test of {tested} strategies "
                  f"({backtests:,} backtests, Standard-account costs): {', '.join(strategy_name(x) for x in TESTED)}. "
                  f"Profit factor = winning R / losing R; above 1 means the winners outweighed the losers. Chosen = "
                  f"the best (or least bad) out-of-sample result on that instrument among the {tested}.")


@tab_("ob_stats")
def ob_stats(data: BookData, arg: str):
    t = data.backtest("order_block", "XAUUSD", data.chosen_params("order_block", "XAUUSD"))
    r = r_values(t)
    rows = [["Measure", "Value"]]
    if not len(r):
        return rows + [["trades", "0"]], "No trades."
    wins, losses = r[r > 0], r[r < 0]
    cum = np.cumsum(r)
    dd = float((np.maximum.accumulate(np.concatenate([[0], cum]))[1:] - cum).max())
    streak = cur = 0
    for v in r:
        cur = cur + 1 if v < 0 else 0
        streak = max(streak, cur)
    rows += [["Trades", f"{len(r)}"], ["Win rate", f"{len(wins) / len(r):.0%}"],
             ["Average R per trade (expectancy)", f"{r.mean():+.2f}R"],
             ["Average win / average loss", f"{wins.mean():+.2f}R / {losses.mean():+.2f}R" if len(losses) else "-"],
             ["Profit factor (R)", f"{wins.sum() / -losses.sum():.2f}" if len(losses) else "-"],
             ["Largest drawdown", f"{dd:.1f}R"], ["Longest losing streak", f"{streak} trades"]]
    return rows, ("The walk-forward choice of order-block settings for gold over the whole exported history, with "
                  "real costs. Includes the period the settings were chosen on, so expect live results to be "
                  "weaker.")


@tab_("sizing")
def sizing(data: BookData, arg: str):
    rows = [["Instrument", "Typical stop", "Lots at 0.5% of $10,000", "Actual risk", "Lots at 1%",
             "Actual risk"]]
    for s in SYMBOLS:
        sp = data.spec(s)
        stop = typical_stop(data, s)
        entry = data.price(s)
        cells = [LABEL[s], f"{stop / PIP[s]:,.0f} pips"]
        for pct in (0.5, 1.0):
            res = size_position(10_000, pct, entry, entry - stop, sp)
            cells += [f"{res.volume:g}", money(res.volume * res.loss_per_lot) if res.volume else res.reason]
        rows.append(cells)
    return rows, ("Position sizes from the sizing formula: lots = risk money / "
                  "loss per lot at the stop, rounded DOWN to the lot step. Typical stop = 1.5 x the median "
                  "15-minute ATR of the last year.")


@tab_("small_account")
def small_account(data: BookData, arg: str):
    sym = arg or "XAUUSD"
    sp = data.spec(sym)
    stop = typical_stop(data, sym)
    entry = data.price(sym)
    rows = [["Account", "1% risk", "Lots needed", "Smallest lot", "Risk with the smallest lot"]]
    for eq in (100, 500, 1_000, 5_000, 10_000):
        res = size_position(eq, 1.0, entry, entry - stop, sp)
        loss_min = sp.volume_min * (stop / sp.tick_size) * sp.tick_value
        raw = eq * 0.01 / ((stop / sp.tick_size) * sp.tick_value)
        rows.append([money(eq, 0), money(eq * 0.01), f"{raw:.3f}", f"{sp.volume_min:g}",
                     f"{money(loss_min)} = {loss_min / eq:.1%} of the account"
                     + ("" if res.volume else " (too big: skip)")])
    return rows, (f"The minimum-lot problem on {LABEL[sym]} with a typical {stop / PIP[sym]:,.0f}-pip stop: below "
                  "a certain account size even the smallest trade risks far more than 1%.")


@tab_("breakeven")
def breakeven(data: BookData, arg: str):
    rows = [["Reward : risk", "Break-even win rate", "With costs of 0.1R per trade", "Expectancy at 40% wins"]]
    for rr in (0.5, 1, 1.5, 2, 3, 4):
        be = 1 / (1 + rr)
        be_cost = (1 + 0.1) / (1 + rr)
        exp = 0.4 * rr - 0.6
        rows.append([f"{rr:g} : 1", f"{be:.0%}", f"{be_cost:.0%}", f"{exp:+.2f}R"])
    return rows, ("Win rate needed to break even = 1 / (1 + reward:risk). Costs (spread, slippage) raise it. "
                  "Expectancy = win rate x average win - loss rate x average loss.")


@tab_("recovery")
def recovery(data: BookData, arg: str):
    rows = [["Loss from the peak", "Gain needed to get back"]]
    for dd in (5, 10, 20, 30, 50, 75, 90):
        rows.append([f"-{dd}%", f"+{dd / (100 - dd) * 100:.0f}%"])
    return rows, "Recovery math: losses are harder to win back than they were to make."


def _streak_prob(p_loss: float, k: int, n: int) -> float:
    """P(at least one run of >= k consecutive losses in n independent trades)."""
    no = np.zeros(k)
    no[0] = 1.0
    for _ in range(n):
        new = np.zeros(k)
        new[0] = no.sum() * (1 - p_loss)
        new[1:] = no[:-1] * p_loss
        no = new
    return 1 - no.sum()


@tab_("streaks")
def streaks(data: BookData, arg: str):
    rows = [["Win rate", "4+ losses in a row", "6+ in a row", "8+ in a row", "10+ in a row"]]
    for wr in (0.35, 0.45, 0.55):
        rows.append([f"{wr:.0%}"] + [f"{_streak_prob(1 - wr, k, 100):.0%}" for k in (4, 6, 8, 10)])
    return rows, ("Chance of at least one losing streak of that length somewhere in 100 trades (exact calculation, "
                  "independent trades). A 3R strategy that wins about a third of the time will see long streaks.")


@tab_("mc_risk")
def mc_risk(data: BookData, arg: str):
    from book.figures import mc_risk_table, realistic_r

    r, avg = realistic_r(data)
    rows = [["Risk per trade", "Median account after 200 trades", "Unlucky 5%", "Median worst drawdown",
             "Chance of a 20% drawdown", "Chance of a 50% drawdown"]]
    if not len(r):
        return rows, "No trades."
    for m in mc_risk_table(r):
        rows.append([f"{m['risk']:g}%", money(m["median_end"], 0), money(m["p5_end"], 0), f"{m['median_dd']:.0f}%",
                     f"{m['p_dd20']:.0%}", f"{m['p_dd50']:.0%}"])
    return rows, ("4,000 simulated sequences of 200 trades drawn from the real order-block results on gold with "
                  f"their average set to the out-of-sample {avg:+.2f}R per trade, starting at $10,000 and "
                  "compounding. Only the risk per trade changes.")


# =========================================================================== Part VII-VIII, appendices


@tab_("costs")
def costs(data: BookData, arg: str):
    rows = [["Cost", "When you pay it", "Example (Exness Standard)"]]
    sp = data.spec("XAUUSD")
    busy = busy_spread_points(data, "XAUUSD")
    rows += [["Spread", "every trade, on entry", f"gold: about {money(busy * sp.tick_value, 2)} per 1 lot"],
             ["Commission", "Raw/Zero accounts, per lot per side", "none on Standard (cost is in the spread)"],
             ["Swap", "positions open at 21:00 UTC", f"gold long: {money(sp.swap_long * sp.tick_value)} per lot "
                                                     "per night"],
             ["Slippage", "fast markets, stops, news", "fills a few points worse than requested"],
             ["Overtrading", "every unnecessary trade", "all of the above, repeated"]]
    return rows, "Trading costs and where they come from."


@tab_("cheat_sheet")
def cheat_sheet(data: BookData, arg: str):
    rows = [["Instrument", "1 pip", "Pip value 0.01 lot", "Typical spread", "Median 15-min ATR", "Median day range",
             "Busiest hours (UTC)"]]
    for s in SYMBOLS:
        sp = data.spec(s)
        m15 = data.last(s, "M15", 365)
        d1 = data.last(s, "D1", 365)
        busy = busy_spread_points(data, s) * sp.point / PIP[s]
        a = float(atr(m15, 14).median()) / PIP[s]
        dr = float((d1["high"] - d1["low"]).median()) / PIP[s]
        r = (m15["high"] - m15["low"]).groupby(m15.index.hour).mean()
        top = sorted(r.sort_values(ascending=False).index[:3])
        rows.append([LABEL[s], f"{PIP[s]:g}", money(pip_value(data, s, 0.01), 3), f"{busy:.1f} pips",
                     f"{a:,.1f} pips", f"{dr:,.0f} pips", ", ".join(f"{h:02d}:00" for h in top)])
    return rows, f"Instrument cheat-sheet, last 12 months. {data.source()}"


# =========================================================================== styles and strategies (Parts IV-V)

FOREX4 = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
TESTED = ["session_breakout", "order_block", "supply_demand", "volume_profile", "quiet_range"]
TF_PIPS = ["M1", "M5", "M15", "H1", "H4", "D1"]


def _r_stats(t) -> dict:
    r = r_values(t)
    if not len(r):
        return {"n": 0}
    wins, losses = r[r > 0], r[r < 0]
    cum = np.cumsum(r)
    dd = float((np.maximum.accumulate(np.concatenate([[0], cum]))[1:] - cum).max())
    return {"n": len(r), "win": float(np.mean(r > 0)), "avg": float(r.mean()),
            "pf": float(wins.sum() / -losses.sum()) if len(losses) else float("nan"), "dd": dd}


@tab_("strategy_stats")
def strategy_stats(data: BookData, arg: str):
    """arg = strategy name; textbook settings, whole history, real costs, 0.5% risk."""
    trades = {s: data.backtest(arg, s) for s in FOREX4}
    years = sorted({int(y) for t in trades.values() if len(t) for y in t["open_time"].dt.year.unique()})
    rows = [["Instrument", "Trades", "Win rate", "Avg R", "Profit factor", "Worst drawdown"]
            + [f"{y} (R)" for y in years]]
    for s, t in trades.items():
        m = _r_stats(t)
        if not m["n"]:
            rows.append([short(s), "0"] + [""] * (4 + len(years)))
            continue
        by_year = t.groupby(t["open_time"].dt.year)["r_multiple"].sum()
        rows.append([short(s), str(m["n"]), f"{m['win']:.0%}", f"{m['avg']:+.2f}", f"{m['pf']:.2f}",
                     f"{m['dd']:.1f}R"] + [f"{by_year.get(y, 0):+.1f}" for y in years])
    return rows, ("Results of the rules exactly as written in this chapter, with the standard settings chosen before "
                  "testing (no optimisation), on Exness data with real spreads, swaps and slippage, at most one trade "
                  "per instrument per day. Avg R = average result per trade; the year columns add up the R of that "
                  "year (the last year is partial).")


@tab_("atr_by_tf")
def atr_by_tf(data: BookData, arg: str):
    rows = [["Instrument"] + [f"{tf}" for tf in TF_PIPS]]
    for s in SYMBOLS:
        cells = [short(s)]
        for tf in TF_PIPS:
            b = data.last(s, tf, 365)
            cells.append(f"{float(atr(b, 14).median()) / PIP[s]:,.1f}")
        rows.append(cells)
    return rows, ("Typical candle size (median ATR(14)) in pips on each timeframe, last 12 months: how far price "
                  f"usually travels in one candle. {data.source()}")


STYLES = [("Scalping", "M1", 0), ("Day trading", "M15", 0), ("Swing trading", "H4", 5), ("Position trading", "D1", 20)]


@tab_("style_profile")
def style_profile(data: BookData, arg: str):
    sym = arg or "EURUSD"
    sp = data.spec(sym)
    busy = busy_spread_points(data, sym) * sp.point
    per_point = sp.tick_value * (sp.point / sp.tick_size)
    rows = [["Style", "Chart", "Typical stop", "Spread as % of the stop", "Lots for $1,000 at 1% risk",
             "Swap over a typical hold, in R"]]
    for name, tf, nights in STYLES:
        b = data.last(sym, tf, 365)
        stop = 1.5 * float(atr(b, 14).median())
        res = size_position(1_000, 1.0, data.price(sym), data.price(sym) - stop, sp)
        loss_per_lot = (stop / sp.tick_size) * sp.tick_value  # swap in R does not depend on the position size
        k = nights * 7 / 5 / loss_per_lot * per_point  # trading nights incl. the triple Wednesday, in R per point
        swap_r = (f"long {sp.swap_long * k:+.2f}R / short {sp.swap_short * k:+.2f}R" if nights
                  else "none (closed before rollover)")
        rows.append([name, tf, f"{stop / PIP[sym]:,.1f} pips", f"{busy / stop:.0%}",
                     f"{res.volume:g}" if res.volume else "below 0.01: skip", swap_r])
    return rows, (f"What each style means on {LABEL[sym]}: a typical stop of 1.5 x the median ATR of its chart, the "
                  "typical spread as a share of that stop, the position size for a $1,000 account risking 1%, and "
                  "the swap over a typical holding period (5 trading nights for swing, 20 for position trading), "
                  f"as a fraction of the risk. Last 12 months. {data.source(sym)}")


@tab_("exit_rr")
def exit_rr(data: BookData, arg: str):
    """arg = strategy:SYMBOL; the same entries with different targets."""
    strategy, sym = (arg.split(":") + ["XAUUSD"])[:2]
    rows = [["Target", "Trades", "Win rate", "Avg R", "Profit factor", "Worst drawdown"]]
    key = "exit.rr" if strategy in ("order_block", "supply_demand") else "rr"
    for rr in (1.0, 1.5, 2.0, 3.0):
        m = _r_stats(data.backtest(strategy, sym, {key: rr}))
        if m["n"]:
            rows.append([f"{rr:g}R", str(m["n"]), f"{m['win']:.0%}", f"{m['avg']:+.2f}", f"{m['pf']:.2f}",
                         f"{m['dd']:.1f}R"])
    name = {"order_block": "order-block", "trend_pullback": "trend-pullback"}.get(strategy, strategy)
    return rows, (f"The same {name} entries on {short(sym)} with different fixed targets (everything else unchanged, "
                  "whole history, real costs). A bigger target wins less often; what matters is the average R.")


@tab_("day_trade_table")
def day_trade_table(data: BookData, arg: str):
    from book.figures import day_trade_row, plain_reason

    t = day_trade_row(data)
    rows = [["Item", "Value"]]
    if t is None:
        return rows + [["trade", "not available"]], "The example trade."
    sp = data.spec("XAUUSD")
    risk_pts = abs(t["open_price"] - t["sl"])
    lines = [("Date and time (UTC / Kampala)",
              f"{pd.Timestamp(t['open_time']):%a %d %b %Y, %H:%M} / "
              f"{pd.Timestamp(t['open_time']) + pd.Timedelta(hours=3):%H:%M}"),
             ("Direction", t["side"]), ("Setup", plain_reason(t["signal_reason"])),
             ("Entry (market, at the candle close)", f"{t['open_price']:,.2f}"),
             ("Stop loss", f"{t['sl']:,.2f} (risk {risk_pts:,.2f} per ounce = {risk_pts / PIP['XAUUSD']:,.0f} pips)"),
             ("Take profit", f"{t['tp']:,.2f}")]
    for eq, pct in ((10_000, 0.5), (1_000, 1.0)):
        res = size_position(eq, pct, t["open_price"], t["sl"], sp)
        lines.append((f"Size for ${eq:,} at {pct:g}% risk",
                      f"{res.volume:g} lot (risks {money(res.volume * res.loss_per_lot)})" if res.volume
                      else f"below the 0.01-lot minimum: skip ({res.reason})"))
    lines += [("Exit", f"{t['close_reason']} at {t['close_price']:,.2f}, "
                       f"{pd.Timestamp(t['close_time']):%H:%M} UTC"), ("Result", f"{t['r_multiple']:+.2f}R")]
    rows += [[a, str(b)] for a, b in lines]
    return rows, "The trade, step by step, with the position size for two account sizes."


VP_SETUP_NAMES = {"breakout": "Breakout", "va_reversal": "VA reversal", "poc_bounce": "POC bounce"}


@tab_("vp_setups")
def vp_setups(data: BookData, arg: str):
    """The textbook volume-profile test split by setup."""
    rows = [["Instrument"] + [f"{name} {k}" for name in VP_SETUP_NAMES.values() for k in ("trades", "avg R")]]
    for sym in FOREX4:
        t = data.backtest("volume_profile", sym)
        setup = t["signal_reason"].str.extract(r"volume profile (\w+)")[0] if len(t) else pd.Series(dtype=str)
        cells = [short(sym)]
        for key in VP_SETUP_NAMES:
            r = t.loc[setup == key, "r_multiple"] if len(t) else pd.Series(dtype=float)
            cells += [str(len(r)), f"{r.mean():+.2f}" if len(r) else "-"]
        rows.append(cells)
    return rows, ("The same test split by setup: number of trades and average result per trade (R). With one trade "
                  "per instrument per day, a setup that triggers early in the day takes the place of later ones.")


def _vp_settings(params: dict) -> str:
    setups = ", ".join(VP_SETUP_NAMES[x] for x in params.get("setups", list(VP_SETUP_NAMES)))
    window = "London+NY profile" if params.get("profile_start_utc") == "07:00" else "UTC-day profile"
    session = f"entries {params.get('session.start_utc', '07:00')}-{params.get('session.end_utc', '17:00')}"
    extras = [f"{params.get('exit.rr', 2.0):g}R"]
    if params.get("poc_trend") == "sequence":
        extras.append("POC sequence")
    if params.get("breakout_volume_mult", 1.5):
        extras.append("volume filter")
    return f"{setups}; {window}; {session}; " + ", ".join(extras)


@tab_("vp_lab")
def vp_lab(data: BookData, arg: str):
    """Walk-forward results of the volume-profile settings against the other strategies, per instrument."""
    lab = data.lab_summary()
    rows = [["Instrument", "Trades out of sample", "Profit factor (R)", "Total R", "Holdout R",
             "Settings the test chose", "Best strategy overall"]]
    vp = lab[lab["strategy"] == "volume_profile"] if len(lab) else lab
    if not len(vp):
        rows.append(["(not available in this build)"] + [""] * 6)
        return rows, "Walk-forward results of the volume-profile settings."
    for _, r in vp.sort_values("symbol").iterrows():
        best = lab[(lab["symbol"] == r["symbol"]) & lab["chosen"].isin([True, "True"])]
        rows.append([short(r["symbol"]), f"{int(r.get('oos_trades', 0) or 0)}",
                     f"{float(r.get('oos_pf_r', float('nan'))):.2f}", f"{float(r.get('oos_sum_r', 0)):+.1f}",
                     f"{float(r.get('holdout_sum_r', 0)):+.1f}", _vp_settings(json.loads(r["params"])),
                     strategy_name(best["strategy"].iat[0]) if len(best) else "none"])
    n = int(vp["combos"].iat[0]) if "combos" in vp else 0
    return rows, (f"Volume profile in the walk-forward test: {n} combinations of setups, profile session, filters, "
                  f"target and hours per instrument; each 12-month training slice picked the best, which was then "
                  f"traded on the next 3 months. The last 12 months were kept aside and checked once. Best strategy "
                  f"overall = the best (or least bad) out-of-sample result among the strategies tested: "
                  f"{', '.join(strategy_name(x) for x in TESTED)}.")
