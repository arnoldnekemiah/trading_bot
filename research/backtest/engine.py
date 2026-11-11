"""Event-driven backtester on closed bars (PRD Phase 4).

It calls the SAME strategy (bot/strategies), the SAME risk checks and sizing (bot/risk.py) and the SAME exit
rules (bot/fills.py) as the live bot. Entries fill at the bar close on the real bid/ask spread recorded in the
data; SL/TP are resolved inside M1 bars when given (else inside the M5 bar), SL first when both are touched;
time exits happen at the close of the bar that ends the window.

Open-trade management (break-even / trailing, FR-13) moves the stop after each fine bar with the same
bot.fills.managed_sl as the live bot and the paper tracker: the stop is checked first, then moved using the bar's
closing price and the strategy-timeframe ATR of the last closed bar. Each trade also records how far it went for
and against it (mfe_r / mae_r, in R of the initial stop).

Speed: only bars the strategy wants (its window) are visited, indicators are precomputed once
(strategy.prepare), and each trade's exit is simulated when it opens. That is equivalent to bar-by-bar
replay because an exit never depends on other positions: account limits only block NEW entries (as live,
where falling back to Off leaves positions with their SL/TP). Account limits use realized equity.
"""

from __future__ import annotations

import heapq
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from bot.analytics.metrics import summarize
from bot.config import RiskConfig, StrategyConfig
from bot.domain import Side, Signal, SymbolSpec, Tick, Timeframe
from bot.fills import (
    TradeManager,
    blended_exit,
    exit_label,
    partial_hit,
    partial_level,
    r_multiple,
    resolve_bar_exit,
)
from bot.indicators import AtrAsOf, vol_ratio
from bot.risk import AccountState, NewsCalendar, Verdict, check_entry, spread_points, trade_group
from bot.risk import day_start as risk_day_start
from bot.strategies.base import MarketData, Strategy
from research.backtest.costs import CostModel


def trading_day(t: datetime, risk: RiskConfig):
    """The day a backtest's daily trade count and daily loss run on at `t`: the live rule (bot.risk.day_start,
    FR-56). UTC dates by default, as before; the broker's day when the risk config says so and names its rollover
    (with rollover "auto" there is no terminal to ask: UTC dates)."""
    if risk.trading_day == "broker" and not risk.rollover_is_auto:
        return risk_day_start(t, "broker", risk.rollover_utc)
    return t.date()


@dataclass
class SymbolData:
    bars: pd.DataFrame  # strategy timeframe (M5), bid OHLC + spread (points), UTC open-time index
    m1: pd.DataFrame | None = None  # finer bars for exit resolution


@dataclass
class _Open:
    symbol: str
    signal: Signal
    volume: float
    open_time: datetime
    open_price: float
    spread_pts: float
    exit_time: datetime
    exit_price: float
    exit_reason: str
    mfe_r: float = 0.0
    mae_r: float = 0.0


@dataclass
class BacktestResult:
    trades: pd.DataFrame
    metrics: dict
    skips: Counter = field(default_factory=Counter)
    blocks: Counter = field(default_factory=Counter)
    forced_off: list[tuple[datetime, str]] = field(default_factory=list)


TRADE_COLUMNS = ["symbol", "side", "open_time", "close_time", "open_price", "close_price", "sl", "tp", "volume",
                 "profit", "commission", "swap", "r_multiple", "close_reason", "spread_at_entry", "signal_reason"]
GROUP_FIELD = {"rule": "trades_today", "scalp": "scalp_trades_today", "ai": "ai_trades_today"}  # AccountState
EXCURSION_COLUMNS = ["mfe_r", "mae_r"]  # best / worst point each trade reached, in R (not in the lab cache)


class Backtester:
    def __init__(self, strategy: Strategy, strat_cfg: StrategyConfig, risk_cfg: RiskConfig,
                 specs: dict[str, SymbolSpec], costs: CostModel | dict[str, CostModel] | None = None,
                 starting_equity: float = 10_000.0,
                 news: NewsCalendar | None = None, halt_on_force_off: bool = False):
        self.strategy, self.cfg, self.risk = strategy, strat_cfg, risk_cfg
        self.specs = specs
        self._costs = costs or CostModel()
        self.starting_equity, self.news = starting_equity, news
        self.halt_on_force_off = halt_on_force_off  # live bot goes Off; research usually resumes next day
        self.tf = timedelta(seconds=Timeframe(strat_cfg.timeframe).seconds)
        self._atr_cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        params_for = getattr(strat_cfg, "params_for", None)  # the book's teaching configs have no parameters
        self._mgmt = {}
        for s in strat_cfg.symbols if params_for else ():
            mgmt = getattr(params_for(s), "management", None)
            if mgmt is not None and mgmt.enabled:
                self._mgmt[s] = (mgmt, getattr(params_for(s), "atr_period", 14))

    def costs(self, symbol: str) -> CostModel:
        """Per-symbol cost model (slippage in points means very different money on EURUSD and BTCUSD)."""
        return self._costs.get(symbol, CostModel()) if isinstance(self._costs, dict) else self._costs

    def _tick(self, symbol: str, close: float, spread_pts: float, at: datetime) -> Tick:
        spec = self.specs[symbol]
        return Tick(symbol, at, close, spec.round_price(close + self.costs(symbol).spread_price(spread_pts, spec, at)))

    def _pnl(self, spec: SymbolSpec, side: Side, volume: float, open_: float, close: float) -> float:
        return (close - open_) * side.sign / spec.tick_size * spec.tick_value * volume

    def _wanted(self, sym: str, index: pd.DatetimeIndex) -> np.ndarray:
        mask_fn = getattr(self.strategy, "wanted_mask", None)
        if mask_fn is not None:
            return mask_fn(index, self.cfg, sym)
        return np.array([self.strategy.wants(t.to_pydatetime(), self.cfg, sym) for t in index])

    def _simulate_exit(self, sym: str, sd: SymbolData, sig: Signal, open_time: datetime,
                       entry: float | None = None) -> tuple[datetime, float, str, float, float]:
        """Walk forward from the fill until SL/TP (fine bars) or the time exit, managing the stop (break-even /
        trailing) after each fine bar. Returns (time, price, reason, mfe_r, mae_r)."""
        spec, costs = self.specs[sym], self.costs(sym)
        fine = sd.m1 if sd.m1 is not None else sd.bars
        fine_step = timedelta(minutes=1) if sd.m1 is not None else self.tf
        stop = sig.expires_at or fine.index[-1].to_pydatetime() + fine_step
        i0 = fine.index.searchsorted(pd.Timestamp(open_time))
        i1 = fine.index.searchsorted(pd.Timestamp(stop))
        seg = fine.iloc[i0:i1]
        opens, highs, lows, closes, spreads = (seg[c].to_numpy(dtype=float)
                                               for c in ("open", "high", "low", "close", "spread"))
        side, entry = sig.side, sig.entry if entry is None else entry
        risk = abs(entry - sig.sl) or float("nan")
        mgmt = self._mgmt.get(sym)
        m = mgmt[0] if mgmt is not None else None
        atr_of = seg_end = mgr = None
        if mgmt is not None:
            # the stop moves and the stale check: bot.fills.TradeManager, the same object the paper tracker and
            # the live bot run after each closed M1 bar (FR-56); the ATR of the strategy timeframe as it was known
            # at each bar's close (bot.indicators.AtrAsOf)
            if sym not in self._atr_cache:
                self._atr_cache[sym] = AtrAsOf(sd.bars, self.tf.total_seconds(), mgmt[1])
            atr_of = self._atr_cache[sym]
            seg_end = seg.index.as_unit("ns").asi8 + int(fine_step.total_seconds() * 1e9)
            mgr = TradeManager(side, entry, sig.sl, m, open_time=open_time, tf=self.tf,
                               round_price=spec.round_price)
        sl, mfe, mae = sig.sl, 0.0, 0.0
        trails = m is not None and m.trail_atr_mult is not None
        # FR-48: partial take-profit (one blended exit price) and the stale exit
        p_level = partial_level(side, entry, sig.sl, m.partial_tp_r) if m is not None and m.partial_tp_r else None
        p_frac = m.partial_fraction if m is not None else 0.0
        partial_px: float | None = None
        slip_pts = costs.slippage_points * spec.point

        def done(when: datetime, price: float, reason: str) -> tuple[datetime, float, str, float, float]:
            return when, spec.round_price(blended_exit(partial_px, p_frac, price)), reason, mfe, mae

        for k, ts in enumerate(seg.index):
            spr = costs.spread_price(spreads[k], spec, ts.to_pydatetime())
            hit = resolve_bar_exit(side, sl, sig.tp, highs[k], lows[k], spr, open_bid=opens[k])
            fav = (highs[k] - entry) if side is Side.BUY else (entry - (lows[k] + spr))
            adv = (entry - lows[k]) if side is Side.BUY else ((highs[k] + spr) - entry)
            mfe, mae = max(mfe, fav / risk), max(mae, adv / risk)
            if p_level is not None and partial_px is None and not (hit and hit.reason != "tp") \
                    and partial_hit(side, p_level, highs[k], lows[k], spr):
                partial_px = p_level - side.sign * costs.tp_slippage_points * spec.point
            if hit:
                reason = hit.reason if hit.reason == "tp" else exit_label(side, entry, sig.sl, sl)
                slip = (costs.tp_slippage_points if reason == "tp" else costs.slippage_points) * spec.point
                return done(ts.to_pydatetime() + fine_step - timedelta(seconds=1), hit.price - side.sign * slip, reason)
            if mgr is None:
                continue
            price = closes[k] if side is Side.BUY else closes[k] + spr
            # the bar's end is only needed while the stale check is still ahead (it is made once)
            bar_end = ts.to_pydatetime() + fine_step if m.stale_after_bars and not mgr.stale_checked else open_time
            if mgr.after_bar(bar_end, price, atr_of.at_ns(int(seg_end[k])) if trails else None) == "stale":
                return done(bar_end - timedelta(seconds=1), price - side.sign * slip_pts, "stale")
            sl = mgr.sl
        if sig.expires_at is None:
            last, last_t = sd.bars.iloc[-1], sd.bars.index[-1].to_pydatetime() + self.tf
            t = self._tick(sym, float(last["close"]), float(last["spread"]), last_t)
            return done(t.time, t.price_for(side, closing=True), "end")
        # time exit at the close of the strategy bar that ends at expires_at (or the last bar before it)
        j = max(sd.bars.index.searchsorted(pd.Timestamp(sig.expires_at - self.tf), side="right") - 1, 0)
        t = self._tick(sym, float(sd.bars["close"].iat[j]), float(sd.bars["spread"].iat[j]), sig.expires_at)
        return done(sig.expires_at, t.price_for(side, closing=True) - side.sign * slip_pts, "time")

    def run(self, data: dict[str, SymbolData], start: datetime | None = None,
            end: datetime | None = None) -> BacktestResult:
        symbols = [s for s in self.cfg.symbols if s in data]
        hist = {s: self.strategy.history_bars(self.cfg, s) for s in symbols}
        prepare = getattr(self.strategy, "prepare", None)
        feats = {s: prepare(data[s].bars, self.cfg, s) for s in symbols} if prepare else {}
        # fast path: engines exposing context()/evaluate_at() decide on whole-history arrays at index i
        # (the same function their live evaluate() calls on the last bar)
        fast = hasattr(self.strategy, "evaluate_at") and hasattr(self.strategy, "context") and feats
        ctx = {s: self.strategy.context(data[s].bars, feats[s]) for s in symbols} if fast else {}

        cands: list[tuple[pd.Timestamp, str, int]] = []
        for s in symbols:
            idx = data[s].bars.index
            close_times = idx + self.tf
            mask = self._wanted(s, idx)
            if start is not None:
                mask &= np.asarray(close_times > pd.Timestamp(start))
            if end is not None:
                mask &= np.asarray(close_times <= pd.Timestamp(end))
            cands += [(idx[i], s, int(i)) for i in np.flatnonzero(mask)]
        cands.sort()

        result = BacktestResult(pd.DataFrame(columns=TRADE_COLUMNS), {})
        realized = peak = self.starting_equity
        day, day_start = None, realized
        trades_today: Counter = Counter()

        def trading_day_of(t: datetime):
            return trading_day(t, self.risk)
        group = trade_group(self.strategy.name)  # one strategy per run: its own daily count (rule / scalp)
        day_cap = self.risk.max_trades_per_day(group)
        open_: dict[str, _Open] = {}
        exits: list[tuple[datetime, int, str]] = []  # heap of (exit_time, seq, symbol)
        seq = 0
        rows: list[dict] = []
        halted = False

        def realize_until(t: datetime) -> None:
            nonlocal realized, peak
            while exits and exits[0][0] <= t:
                _, _, sym = heapq.heappop(exits)
                o = open_.pop(sym)
                spec, side, costs = self.specs[sym], o.signal.side, self.costs(sym)
                profit = self._pnl(spec, side, o.volume, o.open_price, o.exit_price)
                commission = costs.commission(o.volume)
                swap = costs.swap(spec, side, o.volume, o.open_time, o.exit_time)
                realized += profit + commission + swap
                peak = max(peak, realized)
                rows.append({"symbol": sym, "side": side.value, "open_time": o.open_time, "close_time": o.exit_time,
                             "open_price": o.open_price, "close_price": o.exit_price, "sl": o.signal.sl,
                             "tp": o.signal.tp, "volume": o.volume, "profit": round(profit, 2),
                             "commission": round(commission, 2), "swap": round(swap, 2),
                             "r_multiple": round(r_multiple(side, o.open_price, o.exit_price, o.signal.sl), 3),
                             "close_reason": o.exit_reason, "spread_at_entry": o.spread_pts,
                             "signal_reason": o.signal.reason, "mfe_r": round(o.mfe_r, 3),
                             "mae_r": round(o.mae_r, 3)})

        for t, sym, i in cands:
            close_t = (t + self.tf).to_pydatetime()
            realize_until(close_t)
            today = trading_day_of(close_t)
            if today != day:
                day, day_start = today, realized
                trades_today.clear()
            if halted or sym in open_:
                continue
            if trades_today[sym] >= day_cap:  # the guard would block it: skip
                result.blocks[f"already traded {sym} today"] += 1
                continue
            sd, spec = data[sym], self.specs[sym]
            tick = self._tick(sym, float(sd.bars["close"].iat[i]), float(sd.bars["spread"].iat[i]), close_t)
            if sym in ctx:
                decision = self.strategy.evaluate_at(ctx[sym], i, sym, spec, tick, self.cfg)
            else:
                lo = max(0, i - hist[sym] + 1)
                f = feats[sym].iloc[lo:i + 1] if sym in feats else None
                decision = self.strategy.evaluate(MarketData(sym, sd.bars.iloc[lo:i + 1], tick, spec, f), self.cfg)
            if decision.signal is None:
                if decision.reason != "outside window":
                    result.skips[decision.reason.split(" (")[0].split(":")[0]] += 1
                continue
            state = AccountState(equity=realized, day_start_equity=day_start, peak_equity=peak,
                                 open_total=len(open_), open_by_symbol={s: 1 for s in open_},
                                 **{GROUP_FIELD[group]: dict(trades_today)})
            ratio = None
            if self.risk.adaptive.high_vol_atr_ratio:  # FR-49: the same ratio the live bot computes on its bars
                lo = max(0, i - hist[sym] + 1)
                ratio = vol_ratio(sd.bars.iloc[lo:i + 1])
            risk = check_entry(decision.signal, spec, tick, self.risk, state, close_t, self.news, atr_ratio=ratio)
            if risk.verdict is Verdict.FORCE_OFF:
                result.forced_off.append((close_t, risk.reason))
                halted = self.halt_on_force_off
                continue
            if not risk.allowed:
                key = risk.reason.split(" ")[0] if "spread" in risk.reason else risk.reason
                result.blocks[key] += 1
                continue
            sig = decision.signal
            slip = self.costs(sym).slippage_points * spec.point
            price = spec.round_price(tick.price_for(sig.side) + sig.side.sign * slip)
            ex_time, ex_price, ex_reason, mfe, mae = self._simulate_exit(sym, sd, sig, close_t, price)
            open_[sym] = _Open(sym, sig, risk.volume, close_t, price, spread_points(tick, spec), ex_time, ex_price,
                               ex_reason, mfe, mae)
            heapq.heappush(exits, (ex_time, seq, sym))
            seq += 1
            trades_today[sym] += 1

        realize_until(datetime.max.replace(tzinfo=close_t.tzinfo) if cands else datetime.max)
        trades = pd.DataFrame(rows, columns=[*TRADE_COLUMNS, *EXCURSION_COLUMNS])
        result.trades = trades
        result.metrics = summarize(trades, self.starting_equity)
        return result


def research_risk_config(cfg: RiskConfig, risk_pct: float, symbols: list[str],
                         trades_per_day: int | None = None) -> RiskConfig:
    """Research variant of the owner's risk config for parameter searches: sizing at `risk_pct`, account limits
    that never bind (daily loss, drawdown, open-trade caps) and no spread cap, so every combination is judged on
    its full trade history. Owner limits are applied only in the final portfolio check. Never used live.
    `trades_per_day` (a research assumption, e.g. for scalping) sets the rule and scalp trades per pair per day;
    None keeps the risk config's."""
    data = cfg.model_dump()
    if trades_per_day is not None:
        data["max_trades_per_symbol_per_day"] = data["scalp_trades_per_symbol_per_day"] = trades_per_day
    for sym in symbols:
        data["symbols"].setdefault(sym, {"max_spread_points": None})
    data["limits"] = {"risk_per_trade_pct": risk_pct, "max_daily_loss_pct": 100, "max_drawdown_pct": 100,
                      "max_open_trades_total": 100, "max_open_trades_per_symbol": 1}
    for s in data["symbols"].values():
        s["max_spread_points"] = 1e9
    return RiskConfig.model_validate(data)
