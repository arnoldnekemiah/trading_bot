"""Trend pullback on H1 (FR-48): a trend-following family beside the M15 breakout and reversion engines.

Uptrend: EMA(mid) above EMA(slow) and the close above EMA(mid). Setup: within the last pullback_bars bars the low came
within buffer_atr x ATR of EMA(fast), and the decision bar closes back above EMA(fast) with a bullish body. Entry at
the ask, SL below the pullback's low minus exit.sl_buffer_atr x ATR, TP at exit.rr x risk (or a structure target),
time exit after exit.max_hold_minutes (days). Downtrends mirror it. Decides on the last closed bar only; the
backtester calls evaluate_at() on the same arrays.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from bot.config import StrategyConfig, TrendPullbackParams
from bot.domain import Side, Signal, Timeframe
from bot.indicators import atr, atr_percentile
from bot.strategies.base import Decision, MarketData
from bot.strategies.structure import ema, exit_time, htf_bars, htf_block, htf_trend


class TrendPullback:
    name = "trend_pullback"

    def __init__(self) -> None:
        self._params: dict[tuple, tuple] = {}

    def params(self, config: StrategyConfig, symbol: str) -> TrendPullbackParams:
        key = (id(config), symbol)
        hit = self._params.get(key)
        if hit is None or hit[0] is not config:
            hit = (config, config.params_for(symbol))
            self._params[key] = hit
        return hit[1]

    @staticmethod
    def _tf(config: StrategyConfig) -> timedelta:
        return timedelta(seconds=Timeframe(config.timeframe).seconds)

    def _warm(self, p: TrendPullbackParams) -> int:
        return max(3 * p.ema_slow, 5 * p.atr_period, 30)

    def history_bars(self, config: StrategyConfig, symbol: str) -> int:
        p = self.params(config, symbol)
        band = p.vol_band.lookback_bars if p.vol_band else 0
        return self._warm(p) + band + htf_bars(p.htf_trend, self._tf(config)) + 10

    def wants(self, bar_open: datetime, config: StrategyConfig, symbol: str) -> bool:
        return True  # every closed bar the market produces; the trend and the pullback decide

    def wanted_mask(self, index: pd.DatetimeIndex, config: StrategyConfig, symbol: str) -> np.ndarray:
        return np.ones(len(index), dtype=bool)

    def prepare(self, bars: pd.DataFrame, config: StrategyConfig, symbol: str) -> pd.DataFrame:
        p = self.params(config, symbol)
        f = pd.DataFrame(index=bars.index)
        f["atr"] = atr(bars, p.atr_period)
        for name, period in (("fast", p.ema_fast), ("mid", p.ema_mid), ("slow", p.ema_slow)):
            f[name] = ema(bars["close"], period)
        f["htf"] = htf_trend(bars, p.htf_trend, self._tf(config))
        f["atr_pct"] = atr_percentile(f["atr"], p.vol_band.lookback_bars) if p.vol_band else np.nan
        return f

    def context(self, bars: pd.DataFrame, features: pd.DataFrame) -> dict:
        return {"index": bars.index, **{k: bars[k].to_numpy(float) for k in ("open", "high", "low", "close")},
                **{k: features[k].to_numpy(float) for k in ("atr", "fast", "mid", "slow", "htf", "atr_pct")}}

    def generate_signal(self, data: MarketData, config: StrategyConfig) -> Signal | None:
        return self.evaluate(data, config).signal

    def evaluate(self, data: MarketData, config: StrategyConfig) -> Decision:
        p = self.params(config, data.symbol)
        if len(data.bars) < self._warm(p):
            return Decision(None, "not enough history")
        f = data.features if data.features is not None else self.prepare(data.bars, config, data.symbol)
        return self.evaluate_at(self.context(data.bars, f), len(data.bars) - 1, data.symbol, data.spec, data.tick,
                                config)

    def evaluate_at(self, x: dict, i: int, symbol: str, spec, tick, config: StrategyConfig) -> Decision:
        """The decision for closed bar i, reading only bars <= i (shared by live and backtest)."""
        p = self.params(config, symbol)
        if i + 1 < self._warm(p):
            return Decision(None, "not enough history")
        o, h, lo_, c, a = x["open"], x["high"], x["low"], x["close"], x["atr"]
        fast, mid, slow = x["fast"], x["mid"], x["slow"]
        if not a[i] > 0 or np.isnan(slow[i]) or np.isnan(fast[i]):
            return Decision(None, "indicators warming up")
        if p.vol_band is not None:
            pct = x["atr_pct"][i]
            if np.isnan(pct):
                return Decision(None, "volatility rank warming up")
            if not p.vol_band.min_percentile <= pct <= p.vol_band.max_percentile:
                return Decision(None, f"volatility outside band (p{pct:.0f})")
        if mid[i] > slow[i] and c[i] > mid[i]:
            side = Side.BUY
        elif mid[i] < slow[i] and c[i] < mid[i]:
            side = Side.SELL
        else:
            return Decision(None, "no trend")
        start = max(0, i - p.pullback_bars + 1)
        buf = p.buffer_atr * a[i]
        if side is Side.BUY:
            touched = bool((lo_[start:i + 1] <= fast[start:i + 1] + buf).any())
            rejected = c[i] > o[i] and c[i] > fast[i]
        else:
            touched = bool((h[start:i + 1] >= fast[start:i + 1] - buf).any())
            rejected = c[i] < o[i] and c[i] < fast[i]
        if not touched:
            return Decision(None, "no pullback to the fast EMA")
        if not rejected:
            return Decision(None, "no rejection candle back across the fast EMA")
        why = htf_block(p.htf_trend, side.sign, x["htf"][i])
        if why:
            return Decision(None, why)
        sl_buf = p.exit.sl_buffer_atr * a[i]
        if side is Side.BUY:
            entry, sl = tick.ask, float(lo_[start:i + 1].min()) - sl_buf
            tp = entry + p.exit.rr * (entry - sl)
        else:
            entry, sl = tick.bid, float(h[start:i + 1].max()) + sl_buf
            tp = entry - p.exit.rr * (sl - entry)
        risk = abs(entry - sl)
        if not risk > 0:
            return Decision(None, "zero risk")
        stop_atr = risk / a[i]
        if stop_atr < p.exit.min_stop_atr:
            return Decision(None, f"stop too tight ({stop_atr:.2f} ATR < {p.exit.min_stop_atr})")
        if p.exit.max_stop_atr is not None and stop_atr > p.exit.max_stop_atr:
            return Decision(None, f"stop too wide ({stop_atr:.2f} ATR > {p.exit.max_stop_atr})")
        bar_open = x["index"][i].to_pydatetime()
        close_t = bar_open + self._tf(config)
        d = spec.digits
        sig = Signal(
            strategy=self.name, symbol=symbol, side=side, entry=spec.round_price(entry), sl=spec.round_price(sl),
            tp=spec.round_price(tp),
            reason=(f"trend pullback {side.value}: EMA{p.ema_mid} {mid[i]:.{d}f} {'>' if side is Side.BUY else '<'} "
                    f"EMA{p.ema_slow} {slow[i]:.{d}f}, pullback to EMA{p.ema_fast} {fast[i]:.{d}f}, ATR {a[i]:.{d}f}, "
                    f"{p.exit.rr}R"),
            bar_time=bar_open,
            expires_at=exit_time(close_t, p.exit.max_hold_minutes, p.exit.exit_before_rollover, p.exit.rollover_utc),
            config_version=config.version, timeframe=config.timeframe, created_at=tick.time,
        )
        try:
            sig.validate()
        except ValueError as e:
            return Decision(None, f"price beyond levels: {e}")
        if (side is Side.SELL and sig.sl <= tick.ask) or (side is Side.BUY and sig.sl >= tick.bid):
            return Decision(None, "SL inside the spread")
        return Decision(sig, sig.reason)
