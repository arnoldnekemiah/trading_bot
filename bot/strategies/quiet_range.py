"""Baseline quiet-hours range engine (PRD "Strategy").

1. Window: a low-volatility period per symbol (from research, configured per symbol).
2. Volatility filter: ATR or Bollinger width at this time of day is below its N-day percentile.
3. Range: high/low of the N bars before the window opens.
4. Entry: fade price at the range edge, confirmed by RSI or a Bollinger extreme.
5. Exit: TP at the range midpoint or opposite edge; SL a fixed ATR multiple beyond the range; time exit
   when the window closes.
Guards (spread, news, one trade per day, limits) live in bot/risk.py so live and backtest share them.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from bot.config import QuietRangeParams, StrategyConfig, parse_hhmm
from bot.domain import Side, Signal, Timeframe
from bot.indicators import atr, bb_width, bollinger, percentile_rank, rsi
from bot.strategies.base import Decision, MarketData


def window_bounds(bar_open: datetime, params: QuietRangeParams) -> tuple[datetime, datetime] | None:
    """(start, end) of the window containing `bar_open`, or None. Handles windows that cross midnight."""
    h, m = parse_hhmm(params.window_start_utc)
    day = bar_open.replace(hour=0, minute=0, second=0, microsecond=0)
    for d in (day, day - timedelta(days=1)):
        start = d + timedelta(hours=h, minutes=m)
        end = start + timedelta(minutes=params.window_minutes)
        if start <= bar_open < end:
            return start, end
    return None


class QuietRange:
    name = "quiet_range"

    def __init__(self) -> None:
        self._params: dict[tuple[int, str], tuple[StrategyConfig, QuietRangeParams]] = {}

    def params(self, config: StrategyConfig, symbol: str) -> QuietRangeParams:
        """params_for() is a pydantic validation; cache it per config object (backtests call this a lot)."""
        key = (id(config), symbol)
        hit = self._params.get(key)
        if hit is None or hit[0] is not config:
            hit = (config, config.params_for(symbol))
            self._params[key] = hit
        return hit[1]

    def history_bars(self, config: StrategyConfig, symbol: str) -> int:
        p = self.params(config, symbol)
        per_day = 86400 // Timeframe(config.timeframe).seconds
        return (p.vol_filter.lookback_days + 2) * per_day + p.range_bars

    def wants(self, bar_open: datetime, config: StrategyConfig, symbol: str) -> bool:
        """Cheap pre-check: is this closed bar inside the symbol's window? Saves fetching history otherwise."""
        win = window_bounds(bar_open, self.params(config, symbol))
        return win is not None and bar_open + timedelta(seconds=Timeframe(config.timeframe).seconds) <= win[1]

    def generate_signal(self, data: MarketData, config: StrategyConfig) -> Signal | None:
        return self.evaluate(data, config).signal

    def evaluate(self, data: MarketData, config: StrategyConfig) -> Decision:
        p = self.params(config, data.symbol)
        bars = data.bars
        if len(bars) < p.range_bars + p.vol_filter.period + 2:
            return Decision(None, "not enough history")
        tf = timedelta(seconds=Timeframe(config.timeframe).seconds)
        bar_open = bars.index[-1].to_pydatetime()
        win = window_bounds(bar_open, p)
        if win is None or bar_open + tf > win[1]:
            return Decision(None, "outside window")
        w_start, w_end = win

        pre = bars[bars.index < w_start].iloc[-p.range_bars:]
        if len(pre) < p.range_bars:
            return Decision(None, "not enough bars before window")
        if pre.index[0] < w_start - 2 * p.range_bars * tf:
            return Decision(None, "range spans a market gap")
        range_high, range_low = float(pre["high"].max()), float(pre["low"].min())

        a = atr(bars, p.vol_filter.period)
        atr_now = float(a.iloc[-1])
        if not atr_now > 0:
            return Decision(None, "ATR unavailable")
        vol = a if p.vol_filter.method == "atr" else bb_width(bars["close"], p.entry.bb_period, p.entry.bb_std)
        secs = vol.index.as_unit("s").asi8  # pandas index resolution varies (ns/us); compare in seconds
        tod = secs % 86_400
        same_time = vol[(tod == tod[-1]) & (secs < secs[-1] - tod[-1])]
        history = same_time.iloc[-p.vol_filter.lookback_days:]
        if len(history.dropna()) < 5:
            return Decision(None, "not enough volatility history")
        rank = percentile_rank(history, float(vol.iloc[-1]))
        if rank > p.vol_filter.max_percentile:
            return Decision(None, f"volatility too high (p{rank:.0f} > p{p.vol_filter.max_percentile:.0f})")

        close = float(bars["close"].iloc[-1])
        tail = bars["close"].iloc[-max(10 * p.entry.rsi_period, 10 * p.entry.bb_period, 200):]
        if p.entry.confirm == "rsi":
            r = float(rsi(tail, p.entry.rsi_period).iloc[-1])
            sell_ok, buy_ok = r >= p.entry.rsi_sell_above, r <= p.entry.rsi_buy_below
            conf = f"RSI {r:.1f}"
        else:
            lower, _, upper = bollinger(tail, p.entry.bb_period, p.entry.bb_std)
            sell_ok, buy_ok = close >= float(upper.iloc[-1]), close <= float(lower.iloc[-1])
            conf = "Bollinger extreme"

        tol = p.entry.edge_tolerance_atr * atr_now
        sl_dist = p.exit.sl_atr_mult * atr_now
        mid = (range_high + range_low) / 2
        spec, tick = data.spec, data.tick
        if close >= range_high - tol and sell_ok:
            side, entry = Side.SELL, tick.bid
            sl, tp = range_high + sl_dist, (mid if p.exit.tp == "mid" else range_low)
            edge = "high"
        elif close <= range_low + tol and buy_ok:
            side, entry = Side.BUY, tick.ask
            sl, tp = range_low - sl_dist, (mid if p.exit.tp == "mid" else range_high)
            edge = "low"
        else:
            return Decision(None, f"no confirmed edge touch ({conf})")

        sig = Signal(
            strategy=self.name, symbol=data.symbol, side=side, entry=spec.round_price(entry),
            sl=spec.round_price(sl), tp=spec.round_price(tp),
            reason=(f"fade {side.value} at range {edge} "
                    f"[{spec.round_price(range_low)}-{spec.round_price(range_high)}], "
                    f"ATR {atr_now:.{spec.digits}f} p{rank:.0f}, {conf}"),
            bar_time=bar_open, expires_at=w_end, config_version=config.version, timeframe=config.timeframe,
            created_at=tick.time,
        )
        try:
            sig.validate()
        except ValueError as e:
            return Decision(None, f"price beyond levels: {e}")
        # a sell's SL triggers on the ask, a buy's on the bid: SL inside the spread = instant stop-out
        if (side is Side.SELL and sig.sl <= tick.ask) or (side is Side.BUY and sig.sl >= tick.bid):
            return Decision(None, "SL inside the spread")
        return Decision(sig, sig.reason)
