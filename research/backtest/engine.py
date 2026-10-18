"""Event-driven backtester on closed bars (PRD Phase 4).

It calls the SAME strategy (bot/strategies), the SAME risk checks and sizing (bot/risk.py) and the SAME exit
rules (bot/fills.py) as the live bot. Entries fill at the bar close on the real bid/ask spread recorded in the
data; SL/TP are resolved inside M1 bars when given (else inside the M5 bar), SL first when both are touched.
Account limits use realized equity.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pandas as pd

from bot.analytics.metrics import summarize
from bot.config import RiskConfig, StrategyConfig
from bot.domain import Side, Signal, SymbolSpec, Tick, Timeframe
from bot.fills import r_multiple, resolve_bar_exit
from bot.risk import AccountState, NewsCalendar, Verdict, check_entry, spread_points
from bot.strategies.base import MarketData, Strategy
from research.backtest.costs import CostModel


@dataclass
class SymbolData:
    bars: pd.DataFrame  # strategy timeframe (M5), bid OHLC + spread (points), UTC open-time index
    m1: pd.DataFrame | None = None  # finer bars for exit resolution


@dataclass
class _Open:
    signal: Signal
    volume: float
    open_time: datetime
    open_price: float
    spread_pts: float


@dataclass
class BacktestResult:
    trades: pd.DataFrame
    metrics: dict
    skips: Counter = field(default_factory=Counter)
    blocks: Counter = field(default_factory=Counter)
    forced_off: list[tuple[datetime, str]] = field(default_factory=list)


TRADE_COLUMNS = ["symbol", "side", "open_time", "close_time", "open_price", "close_price", "sl", "tp", "volume",
                 "profit", "commission", "swap", "r_multiple", "close_reason", "spread_at_entry", "signal_reason"]


class Backtester:
    def __init__(self, strategy: Strategy, strat_cfg: StrategyConfig, risk_cfg: RiskConfig,
                 specs: dict[str, SymbolSpec], costs: CostModel | None = None, starting_equity: float = 10_000.0,
                 news: NewsCalendar | None = None, halt_on_force_off: bool = False):
        self.strategy, self.cfg, self.risk = strategy, strat_cfg, risk_cfg
        self.specs, self.costs = specs, costs or CostModel()
        self.starting_equity, self.news = starting_equity, news
        self.halt_on_force_off = halt_on_force_off  # live bot goes Off; research usually resumes next day
        self.tf = timedelta(seconds=Timeframe(strat_cfg.timeframe).seconds)

    def _tick(self, symbol: str, close: float, spread_pts: float, at: datetime) -> Tick:
        spec = self.specs[symbol]
        return Tick(symbol, at, close, spec.round_price(close + self.costs.spread_price(spread_pts, spec, at)))

    def _pnl(self, spec: SymbolSpec, side: Side, volume: float, open_: float, close: float) -> float:
        return (close - open_) * side.sign / spec.tick_size * spec.tick_value * volume

    def run(self, data: dict[str, SymbolData], start: datetime | None = None,
            end: datetime | None = None) -> BacktestResult:
        symbols = [s for s in self.cfg.symbols if s in data]
        hist = {s: self.strategy.history_bars(self.cfg, s) for s in symbols}
        timeline = sorted(set().union(*(data[s].bars.index for s in symbols))) if symbols else []
        pos_idx = {s: data[s].bars.index for s in symbols}

        realized = self.starting_equity
        peak = realized
        day, day_start = None, realized
        trades_today: Counter = Counter()
        open_: dict[str, _Open] = {}
        rows: list[dict] = []
        result = BacktestResult(pd.DataFrame(columns=TRADE_COLUMNS), {})
        halted = False

        def close(sym: str, when: datetime, price: float, reason: str) -> None:
            nonlocal realized, peak
            o = open_.pop(sym)
            spec, side = self.specs[sym], o.signal.side
            profit = self._pnl(spec, side, o.volume, o.open_price, price)
            commission = self.costs.commission(o.volume)
            swap = self.costs.swap(spec, side, o.volume, o.open_time, when)
            realized += profit + commission + swap
            peak = max(peak, realized)
            rows.append({"symbol": sym, "side": side.value, "open_time": o.open_time, "close_time": when,
                         "open_price": o.open_price, "close_price": price, "sl": o.signal.sl, "tp": o.signal.tp,
                         "volume": o.volume, "profit": round(profit, 2), "commission": round(commission, 2),
                         "swap": round(swap, 2),
                         "r_multiple": round(r_multiple(side, o.open_price, price, o.signal.sl), 3),
                         "close_reason": reason, "spread_at_entry": o.spread_pts, "signal_reason": o.signal.reason})

        for t in timeline:
            close_t = (t + self.tf).to_pydatetime()
            if close_t.date() != day:
                day, day_start = close_t.date(), realized
                trades_today.clear()

            # 1) exits for open positions inside [t, close_t)
            for sym in list(open_):
                o, spec = open_[sym], self.specs[sym]
                sd = data[sym]
                fine = sd.m1 if sd.m1 is not None else sd.bars
                seg = fine.iloc[fine.index.searchsorted(t):fine.index.searchsorted(close_t)]
                for ts, r in seg.iterrows():
                    if ts + timedelta(seconds=1) <= o.open_time:
                        continue
                    spr = self.costs.spread_price(float(r["spread"]), spec, ts.to_pydatetime())
                    hit = resolve_bar_exit(o.signal.side, o.signal.sl, o.signal.tp, float(r["high"]), float(r["low"]),
                                           spr, open_bid=float(r["open"]))
                    if hit:
                        slip = self.costs.slippage_points * spec.point * (hit.reason == "sl")
                        close(sym, ts.to_pydatetime() + timedelta(seconds=59),
                              spec.round_price(hit.price - o.signal.side.sign * slip), hit.reason)
                        break
                if sym in open_ and o.signal.expires_at is not None and close_t >= o.signal.expires_at \
                        and t in pos_idx[sym]:
                    j = pos_idx[sym].get_loc(t)
                    tick = self._tick(sym, float(sd.bars["close"].iat[j]), float(sd.bars["spread"].iat[j]), close_t)
                    slip = self.costs.slippage_points * spec.point
                    px = tick.price_for(o.signal.side, closing=True) - o.signal.side.sign * slip
                    close(sym, close_t, spec.round_price(px), "time")

            if halted or (end is not None and close_t > end) or (start is not None and close_t <= start):
                continue

            # 2) entries on symbols with a bar closing now
            t_py = t.to_pydatetime()
            for sym in symbols:
                if sym in open_ or t not in pos_idx[sym] or not self.strategy.wants(t_py, self.cfg, sym):
                    continue
                i = pos_idx[sym].get_loc(t)
                bars = data[sym].bars.iloc[max(0, i - hist[sym] + 1): i + 1]
                spec = self.specs[sym]
                tick = self._tick(sym, float(bars["close"].iat[-1]), float(bars["spread"].iat[-1]), close_t)
                decision = self.strategy.evaluate(MarketData(sym, bars, tick, spec), self.cfg)
                if decision.signal is None:
                    if decision.reason != "outside window":
                        result.skips[decision.reason.split(" (")[0].split(":")[0]] += 1
                    continue
                state = AccountState(equity=realized, day_start_equity=day_start, peak_equity=peak,
                                     open_total=len(open_), open_by_symbol={s: 1 for s in open_},
                                     trades_today=dict(trades_today))
                risk = check_entry(decision.signal, spec, tick, self.risk, state, close_t, self.news)
                if risk.verdict is Verdict.FORCE_OFF:
                    result.forced_off.append((close_t, risk.reason))
                    halted = self.halt_on_force_off
                    continue
                if not risk.allowed:
                    result.blocks[risk.reason.split(" ")[0] if "spread" in risk.reason else risk.reason] += 1
                    continue
                slip = self.costs.slippage_points * spec.point
                price = spec.round_price(tick.price_for(decision.signal.side) + decision.signal.side.sign * slip)
                open_[sym] = _Open(decision.signal, risk.volume, close_t, price, spread_points(tick, spec))
                trades_today[sym] += 1

        # close anything left at the last bar
        for sym in list(open_):
            b = data[sym].bars
            tick = self._tick(sym, float(b["close"].iat[-1]), float(b["spread"].iat[-1]),
                              (b.index[-1] + self.tf).to_pydatetime())
            close(sym, tick.time, tick.price_for(open_[sym].signal.side, closing=True), "end")

        trades = pd.DataFrame(rows, columns=TRADE_COLUMNS)
        result.trades = trades
        result.metrics = summarize(trades, self.starting_equity)
        return result


def research_risk_config(cfg: RiskConfig, risk_pct: float, symbols: list[str]) -> RiskConfig:
    """Backtest variant of the owner's risk config: sizing at `risk_pct`, unset limits treated as 'no limit'.
    Never used live."""
    data = cfg.model_dump()
    for sym in symbols:
        data["symbols"].setdefault(sym, {"max_spread_points": None})
    lim = data["limits"]
    lim["risk_per_trade_pct"] = risk_pct
    for k, v in {"max_daily_loss_pct": 100, "max_drawdown_pct": 100, "max_open_trades_total": 100,
                 "max_open_trades_per_symbol": 1}.items():
        if lim[k] is None:
            lim[k] = v
    for s in data["symbols"].values():
        if s["max_spread_points"] is None:
            s["max_spread_points"] = 1e9
    return RiskConfig.model_validate(data)
