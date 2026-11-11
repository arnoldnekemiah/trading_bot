"""Risk manager (FR-8, FR-9, FR-10). The only place position size is computed; shared with the backtester.

check_entry() is the strict path for real orders: incomplete owner config, an account limit, an open-trade
cap or any guard blocks the order, and account limits ask for a fall back to Off. entry_guards() is the
lenient path for Watch-mode paper signals (no sizing, unset spread limits skipped).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Protocol

from bot.analysis import AI_STRATEGY
from bot.config import AdaptiveRisk, RiskConfig, WeekendGuard, parse_hhmm
from bot.domain import Signal, SymbolSpec, Tick
from bot.instruments import SCALP_STRATEGIES  # their trades have their own daily count (FR-43, FR-52)


def trade_group(strategy: str) -> str:
    """The daily-count group of a strategy's trades: "ai" (the AI scanner, FR-41), "scalp" (the scalping strategy,
    FR-43) or "rule" (every other rule strategy and manual test trades). Each group has its own trades per pair per
    day, so one never uses up another's turn."""
    if strategy == AI_STRATEGY:
        return "ai"
    return "scalp" if strategy in SCALP_STRATEGIES else "rule"


def split_trade_counts(counts: dict[tuple[str, str], int]) -> dict[str, dict[str, int]]:
    """{(symbol, strategy): n} -> {group: {symbol: n}} for the groups of trade_group."""
    out: dict[str, dict[str, int]] = {"rule": {}, "ai": {}, "scalp": {}}
    for (sym, strategy), n in counts.items():
        g = out[trade_group(strategy)]
        g[sym] = g.get(sym, 0) + n
    return out


def daily_count(counts: dict[tuple[str, str], int], signal: Signal, cfg: RiskConfig) -> tuple[int, list[str]]:
    """(trades today that use up `signal`'s turn, the strategies that made them) from {(symbol, strategy): n}.
    The signal's trade group counts (rule / scalp / ai); with trades_per_day_scope "strategy_pair" a rule
    strategy counts only its own trades on the pair (FR-46), as its single-engine backtest did."""
    group = trade_group(signal.strategy)
    if group == "rule" and cfg.trades_per_day_scope == "strategy_pair":
        n = counts.get((signal.symbol, signal.strategy), 0)
        return n, [signal.strategy] if n else []
    used = [(s, n) for (sym, s), n in counts.items() if sym == signal.symbol and trade_group(s) == group and n]
    return sum(n for _, n in used), sorted(s for s, _ in used)


def rollover_from_offset(offset_s: int) -> str:
    """The broker's server midnight as HH:MM UTC, from server time minus UTC in seconds (a server on UTC+3 rolls
    over at 21:00 UTC; UTC+2 in its winter: 22:00)."""
    secs = (-int(offset_s)) % 86400
    return f"{secs // 3600:02d}:{secs % 3600 // 60:02d}"


def day_start(now: datetime, trading_day: str, rollover_utc: str) -> datetime:
    """Start of the trading day `now` is in: the UTC midnight, or (trading_day "broker") the last rollover at or
    before `now` (FR-46)."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if trading_day != "broker":
        return midnight
    h, m = parse_hhmm(rollover_utc)
    roll = midnight.replace(hour=h, minute=m)
    return roll if roll <= now else roll - timedelta(days=1)


def trading_date(start: datetime, trading_day: str, rollover_utc: str) -> date:
    """The calendar date of the trading day that begins at `start`. A broker day that rolls over in the evening
    (21:00 UTC is the server's midnight) carries the next UTC date: the day that begins Sunday 21:00 is Monday."""
    if trading_day != "broker":
        return start.date()
    return (start + timedelta(days=1)).date() if parse_hhmm(rollover_utc) >= (12, 0) else start.date()


def week_start(now: datetime, trading_day: str, rollover_utc: str) -> datetime:
    """The start of Monday's trading day of the week `now` is in (FR-49 weekly loss limit). With the broker day
    that is the rollover on Sunday evening, so Monday's trades count for the week they are in (FR-54)."""
    start = day_start(now, trading_day, rollover_utc)
    return start - timedelta(days=trading_date(start, trading_day, rollover_utc).weekday())


class Verdict(StrEnum):
    ALLOW = "allow"
    BLOCK = "block"
    FORCE_OFF = "force_off"


@dataclass(frozen=True)
class SizeResult:
    volume: float
    risk_amount: float
    loss_per_lot: float
    reason: str | None = None


@dataclass(frozen=True)
class RiskDecision:
    verdict: Verdict
    reason: str = ""
    volume: float = 0.0
    risk_pct: float = 0.0

    @property
    def allowed(self) -> bool:
        return self.verdict is Verdict.ALLOW


@dataclass
class AccountState:
    """What the limits see. The live bot sets bot_day_pct / bot_drawdown_pct: the loss limits then measure only the
    bot's OWN trades, each as a % of the account it was sized on, so manual trades, deposits, withdrawals, demo resets
    and a switch to a smaller or bigger account never lock it (the owner's choice). Without them (the backtester,
    where every trade is the bot's) they fall back to the account's equity."""

    equity: float
    day_start_equity: float
    peak_equity: float
    open_total: int = 0
    open_by_symbol: dict[str, int] = field(default_factory=dict)
    trades_today: dict[str, int] = field(default_factory=dict)  # rule strategies' (and manual) trades per pair today
    ai_trades_today: dict[str, int] = field(default_factory=dict)  # the AI scanner's, counted apart (FR-41)
    scalp_trades_today: dict[str, int] = field(default_factory=dict)  # the scalping strategy's, apart too (FR-43)
    bot_pnl_today: float | None = None  # the bot's net result today: trades closed today + floating on its positions
    bot_drawdown: float | None = None  # money below the peak of the bot's cumulative net result (incl. floating)
    bot_day_pct: float | None = None  # bot_pnl_today in % (BotResult.day_pct)
    bot_drawdown_pct: float | None = None  # the bot's drawdown in % (BotResult.drawdown_pct)
    bot_week_pct: float | None = None  # the bot's result this trading week in % (FR-49 weekly loss limit)
    open_risk_pct: float = 0.0  # the open bot positions' risk to their stops, % of equity (FR-49 open-risk cap)
    open_positions: list[tuple[str, str]] = field(default_factory=list)  # (symbol, side) of the bot's open trades
    # {(symbol, strategy): trades today}, the raw counts behind the three dicts above; when set, daily_count()
    # decides whose turn a signal uses (trades_per_day_scope, FR-46)
    trade_counts: dict[tuple[str, str], int] = field(default_factory=dict)

    def today_for(self, group: str) -> dict[str, int]:
        """Trades per pair today of a trade group (trade_group): each group has its own daily count."""
        return {"ai": self.ai_trades_today, "scalp": self.scalp_trades_today}.get(group, self.trades_today)

    @property
    def daily_loss_pct(self) -> float:
        if self.bot_day_pct is not None:
            return max(0.0, -self.bot_day_pct)
        if not self.day_start_equity:
            return 0.0
        return max(0.0, (self.day_start_equity - self.equity) / self.day_start_equity * 100)

    @property
    def drawdown_pct(self) -> float:
        if self.bot_drawdown_pct is not None:
            return self.bot_drawdown_pct
        return max(0.0, (self.peak_equity - self.equity) / self.peak_equity * 100) if self.peak_equity else 0.0

    @property
    def weekly_loss_pct(self) -> float:
        return max(0.0, -self.bot_week_pct) if self.bot_week_pct is not None else 0.0


def open_risk(positions: list, specs: dict) -> float:
    """Money the open positions would lose at their current stops (FR-49): (entry - SL) x lots in account currency,
    nothing for a stop already at or beyond the entry. `specs`: symbol -> SymbolSpec."""
    total = 0.0
    for p in positions:
        spec = specs.get(p.symbol)
        if spec is None or not p.sl:
            continue
        dist = (p.price_open - p.sl) * p.side.sign
        if dist > 0:
            total += dist / spec.tick_size * spec.tick_value * p.volume
    return round(total, 2)


@dataclass(frozen=True)
class BotResult:
    """The bot's own trades, in money and in %. Each trade counts as a % of the account equity when it opened (the
    equity it was sized on) and the %s compound, like a fund's time-weighted return: deposits, withdrawals, manual
    trades and a later switch to a smaller or bigger account change none of the %s."""

    pnl_today: float  # money: trades closed today + floating on the open ones
    drawdown: float  # money below the peak of the cumulative net result
    day_pct: float  # today's result in %
    drawdown_pct: float  # % below the peak of the compounded result


def bot_result(closed: list[tuple[datetime, float, float | None]], open_: list[tuple[float, float | None]],
               equity: float, day: datetime, peak_since: datetime | None = None) -> BotResult:
    """closed: (close time, net, account equity at entry) oldest first; open_: (floating net, equity at entry).
    A trade without a known entry equity counts against the current `equity`. Trades before `peak_since` count
    only for today's result."""
    def ret(net: float, base: float | None) -> float:
        b = base if base and base > 0 else equity
        return net / b if b > 0 else 0.0

    floating = sum(n for n, _ in open_)
    floating_r = sum(ret(n, b) for n, b in open_)
    pnl_today = cum = peak = 0.0
    day_idx = idx = peak_idx = 1.0
    for t, net, base in closed:
        r = ret(net, base)
        if t >= day:
            pnl_today += net
            day_idx *= 1 + r
        if peak_since is not None and t < peak_since:
            continue
        cum += net
        peak = max(peak, cum)
        idx = max(0.0, idx * (1 + r))
        peak_idx = max(peak_idx, idx)
    now_idx = max(0.0, idx * (1 + floating_r))
    return BotResult(round(pnl_today + floating, 2), round(max(0.0, peak - (cum + floating)), 2),
                     round((day_idx * (1 + floating_r) - 1) * 100, 4),
                     round(max(0.0, (peak_idx - now_idx) / peak_idx * 100), 4))


class NewsCalendar(Protocol):
    def blackout(self, symbol: str, at: datetime, minutes_before: int, minutes_after: int,
                 impacts: list[str]) -> str | None:
        """Reason string if `at` is inside a blackout for `symbol`, else None."""


# --------------------------------------------------------------------------- sizing (FR-8)


def size_position(equity: float, risk_pct: float, entry: float, sl: float, spec: SymbolSpec,
                  loss_per_lot: float | None = None, min_lot_max_risk_pct: float | None = None) -> SizeResult:
    """Lots so that hitting SL loses `risk_pct` of equity. Rounds DOWN to the volume step; never up.

    Below the broker's minimum lot the signal is refused, unless the owner set `min_lot_max_risk_pct` (small
    accounts): then the minimum lot is traded when its stop-out costs at most that % of equity; `reason` says so."""
    dist = abs(entry - sl)
    if dist <= 0:
        return SizeResult(0.0, 0.0, 0.0, "zero SL distance")
    ticks = round(dist / spec.tick_size, 6)  # prices sit on the tick grid; drop float noise
    lpl = loss_per_lot if loss_per_lot and loss_per_lot > 0 else ticks * spec.tick_value
    risk_amount = equity * risk_pct / 100
    raw = risk_amount / lpl
    step = Decimal(str(spec.volume_step))
    # round(…, 9) only removes float noise (0.49999999999 -> 0.5); real fractions still round down
    vol = (Decimal(str(round(raw, 9))) / step).to_integral_value(rounding=ROUND_FLOOR) * step
    vol = min(vol, Decimal(str(spec.volume_max)))
    if vol < Decimal(str(spec.volume_min)):
        min_risk = spec.volume_min * lpl
        if min_lot_max_risk_pct is not None and equity > 0 and min_risk <= equity * min_lot_max_risk_pct / 100:
            return SizeResult(spec.volume_min, min_risk, lpl,
                              f"minimum lot: {min_risk / equity * 100:.1f}% of equity at risk (cap "
                              f"{min_lot_max_risk_pct:g}%)")
        why = f"size {raw:.4f} lots is below the minimum {spec.volume_min}"
        if min_lot_max_risk_pct is not None and equity > 0:
            why += f" and the minimum lot would risk {min_risk / equity * 100:.1f}% (cap {min_lot_max_risk_pct:g}%)"
        return SizeResult(0.0, risk_amount, lpl, why)
    return SizeResult(float(vol), risk_amount, lpl)


def effective_risk_pct(base: float, drawdown_pct: float, atr_ratio: float | None, adaptive: AdaptiveRisk) -> float:
    mult = 1.0
    for dd, m in sorted(adaptive.drawdown_steps):
        if drawdown_pct >= dd:
            mult = min(mult, m)
    if adaptive.high_vol_atr_ratio and atr_ratio and atr_ratio >= adaptive.high_vol_atr_ratio:
        mult *= adaptive.high_vol_multiplier
    return base * mult


# --------------------------------------------------------------------------- guards (FR-9)


def spread_points(tick: Tick, spec: SymbolSpec) -> float:
    return round((tick.ask - tick.bid) / spec.point, 1)


def weekend_blocked(now: datetime, guard: WeekendGuard) -> bool:
    fh, fm = parse_hhmm(guard.friday_cutoff_utc)
    sh, sm = parse_hhmm(guard.sunday_open_utc)
    wd, minutes = now.weekday(), now.hour * 60 + now.minute
    return (wd == 4 and minutes >= fh * 60 + fm) or wd == 5 or (wd == 6 and minutes < sh * 60 + sm)


def crosses_rollover(now: datetime, until: datetime, rollover_utc: str) -> bool:
    h, m = parse_hhmm(rollover_utc)
    nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    return nxt <= until


def account_breach(state: AccountState, cfg: RiskConfig) -> str | None:
    lim = cfg.limits
    if lim.max_daily_loss_pct is not None and state.daily_loss_pct >= lim.max_daily_loss_pct:
        return f"daily loss {state.daily_loss_pct:.2f}% >= limit {lim.max_daily_loss_pct}%"
    if lim.max_drawdown_pct is not None and state.drawdown_pct >= lim.max_drawdown_pct:
        return f"drawdown {state.drawdown_pct:.2f}% >= limit {lim.max_drawdown_pct}%"
    if cfg.max_weekly_loss_pct is not None and state.weekly_loss_pct >= cfg.max_weekly_loss_pct:
        return f"weekly loss {state.weekly_loss_pct:.2f}% >= limit {cfg.max_weekly_loss_pct}%"
    return None


def entry_drift(signal: Signal, spec: SymbolSpec, tick: Tick, cfg: RiskConfig) -> tuple[str | None, float]:
    """(why the price has moved too far from the signal's entry to send it, else None; the move in points). The
    cap is max_entry_drift_r of the stop distance and, when set, max_entry_drift_points (FR-12, FR-46: Approve, Auto
    and owner-confirmed trades alike; an executor's signals can be up to feed_max_age_s old)."""
    moved = abs(tick.price_for(signal.side) - signal.entry)
    drift_r = moved / signal.risk_distance if signal.risk_distance else 0.0
    pts = moved / spec.point
    cap = cfg.max_entry_drift_points
    if drift_r > cfg.max_entry_drift_r or (cap is not None and pts > cap):
        return f"price moved {pts:.0f} pts ({drift_r:.2f} of the stop distance) since the signal", pts
    return None, pts


def max_drift_price(signal: Signal, spec: SymbolSpec, cfg: RiskConfig) -> float:
    """The most the fill price may move from `signal.entry` (price units), for the order manager's retries."""
    out = cfg.max_entry_drift_r * signal.risk_distance
    if cfg.max_entry_drift_points is not None:
        out = min(out, cfg.max_entry_drift_points * spec.point)
    return out


def entry_guards(signal: Signal, spec: SymbolSpec, tick: Tick, cfg: RiskConfig, now: datetime,
                 news: NewsCalendar | None, trades_today: int, *, strict: bool,
                 used_by: list[str] | None = None, rollover_utc: str | None = None) -> str | None:
    """`rollover_utc`: the rollover in force (the engine resolves "auto" from the broker clock, FR-46); without it a
    fixed config value is used and with "auto" the crypto rollover guard is skipped (it cannot know the time)."""
    if signal.expires_at is not None and now >= signal.expires_at:
        return "window already closed"
    cap = cfg.max_trades_per_day(trade_group(signal.strategy))
    if trades_today >= cap:
        who = [s for s in used_by or [] if s != signal.strategy]
        return (f"already traded {signal.symbol} today" + (f" ({trades_today} of max {cap})" if cap > 1 else "")
                + (f" (by {', '.join(who)})" if who else ""))
    max_spread = cfg.symbol(signal.symbol).max_spread_points
    spr = spread_points(tick, spec)
    if max_spread is None:
        if strict:
            return f"max spread for {signal.symbol} not set"
    elif spr > max_spread:
        return f"spread {spr:g} pts > max {max_spread:g}"
    if not spec.is_crypto and weekend_blocked(now, cfg.weekend):
        return "forex weekend rule"
    roll = rollover_utc or (None if cfg.rollover_is_auto else cfg.rollover_utc)
    if (spec.is_crypto and cfg.crypto_block_over_rollover and signal.expires_at is not None and roll
            and crosses_rollover(now, signal.expires_at, roll)):
        return "crypto trade would be held over rollover (swap)"
    if news is not None and cfg.news.enabled:
        reason = news.blackout(signal.symbol, now, cfg.news.minutes_before, cfg.news.minutes_after, cfg.news.impact)
        if reason:
            return f"news blackout: {reason}"
    return None


def currency_legs(symbol: str, side: str) -> dict[str, int]:
    """+1 long / -1 short per currency of a trade: EURUSD sell = short EUR, long USD; XAUUSD buy = long XAU."""
    base, quote = symbol[:3], symbol[3:6]
    sign = 1 if side == "buy" else -1
    return {base: sign, quote: -sign} if len(symbol) >= 6 else {symbol: sign}


def exposure_block(symbol: str, side: str, open_positions: list[tuple[str, str]], cap: int | None) -> str | None:
    """Why a new trade breaks the currency exposure cap, else None: `cap` open bot trades already hold one of its
    currencies in the same direction (EURUSD sell + GBPUSD sell are both long USD)."""
    if not cap:
        return None
    for cur, d in currency_legs(symbol, side).items():
        same = [s for s, sd in open_positions if currency_legs(s, sd).get(cur) == d]
        if len(same) >= cap:
            return (f"{'long' if d > 0 else 'short'} {cur} already held by {', '.join(same)} "
                    f"(max {cap} per currency direction)")
    return None


def check_entry(signal: Signal, spec: SymbolSpec, tick: Tick, cfg: RiskConfig, state: AccountState, now: datetime,
                news: NewsCalendar | None = None, loss_per_lot: float | None = None,
                atr_ratio: float | None = None, rollover_utc: str | None = None) -> RiskDecision:
    """Strict pre-order check (FR-10): any breached limit blocks the order; account limits force Off."""
    missing = cfg.missing([signal.symbol])
    if missing:
        return RiskDecision(Verdict.BLOCK, f"risk config incomplete: {', '.join(missing)}")
    breach = account_breach(state, cfg)
    if breach:
        return RiskDecision(Verdict.FORCE_OFF, breach)
    lim = cfg.limits
    if state.open_total >= lim.max_open_trades_total:
        return RiskDecision(Verdict.BLOCK, f"open trades {state.open_total} >= max {lim.max_open_trades_total}")
    if state.open_by_symbol.get(signal.symbol, 0) >= lim.max_open_trades_per_symbol:
        return RiskDecision(Verdict.BLOCK, f"open trades on {signal.symbol} >= max {lim.max_open_trades_per_symbol}")
    if state.trade_counts:
        n_today, used_by = daily_count(state.trade_counts, signal, cfg)
    else:
        n_today, used_by = state.today_for(trade_group(signal.strategy)).get(signal.symbol, 0), []
    guard = entry_guards(signal, spec, tick, cfg, now, news, n_today, strict=True, used_by=used_by,
                         rollover_utc=rollover_utc)
    if guard:
        return RiskDecision(Verdict.BLOCK, guard)
    exposure = exposure_block(signal.symbol, signal.side.value, state.open_positions, cfg.max_same_currency_direction)
    if exposure:
        return RiskDecision(Verdict.BLOCK, exposure)
    risk_pct = effective_risk_pct(lim.risk_per_trade_pct, state.drawdown_pct, atr_ratio, cfg.adaptive)
    size = size_position(state.equity, risk_pct, signal.entry, signal.sl, spec, loss_per_lot,
                         cfg.min_lot_max_risk_pct)
    if size.volume <= 0:
        return RiskDecision(Verdict.BLOCK, size.reason or "zero size", risk_pct=risk_pct)
    if cfg.max_open_risk_pct is not None and state.equity > 0:  # FR-49: the portfolio's risk to the stops
        total = state.open_risk_pct + size.risk_amount / state.equity * 100
        if total > cfg.max_open_risk_pct:
            return RiskDecision(Verdict.BLOCK, f"open risk would be {total:.2f}% of equity > max "
                                               f"{cfg.max_open_risk_pct:g}% ({state.open_risk_pct:.2f}% already open)")
    if size.reason:  # the minimum lot of a small account: more than risk_pct is at risk
        return RiskDecision(Verdict.ALLOW, f"{size.volume} lots risking {size.risk_amount:.2f} ({size.reason})",
                            volume=size.volume, risk_pct=size.risk_amount / state.equity * 100)
    return RiskDecision(Verdict.ALLOW, f"{size.volume} lots risking {size.risk_amount:.2f} ({risk_pct:g}%)",
                        volume=size.volume, risk_pct=risk_pct)
