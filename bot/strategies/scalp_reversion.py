"""Scalping on a short timeframe (FR-43): fade a Bollinger-band extreme for a small target and a short hold.

Sell (buy mirrors it): with confirm "close", the closed bar ends above the upper band; with "reentry", the bar
before it closed above the upper band and this bar closes back inside. Optional trend filters: only sells below
EMA(ema_period) and buys above it ("ema"), and the H1 / H4 bias (htf_trend). SL above the signal bar's high +
exit.sl_buffer_atr x ATR; TP at exit.rr x risk ("rr") or the middle band ("mid", skipped when it is nearer than
min_target_r R); time exit after exit.max_hold_minutes and before the rollover. A small target is eaten by the
spread, so there is no entry while the spread is more than max_spread_stop_frac of the stop. Daily trade counts
are the scalping strategy's own (bot.risk.trade_group).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from bot.config import ScalpParams, StrategyConfig
from bot.domain import Side, Signal, Timeframe
from bot.indicators import atr, bollinger
from bot.strategies.base import Decision, MarketData
from bot.strategies.structure import clock_minutes, ema, exit_time, htf_bars, htf_block, htf_trend, in_window


class ScalpReversion:
    name = "scalp_reversion"

    def __init__(self) -> None:
        self._params: dict[tuple[int, str], tuple[StrategyConfig, ScalpParams]] = {}

    def params(self, config: StrategyConfig, symbol: str) -> ScalpParams:
        key = (id(config), symbol)
        hit = self._params.get(key)
        if hit is None or hit[0] is not config:
            hit = (config, config.params_for(symbol))
            self._params[key] = hit
        return hit[1]

    def _tf(self, config: StrategyConfig) -> timedelta:
        return timedelta(seconds=Timeframe(config.timeframe).seconds)

    def _warm(self, p: ScalpParams) -> int:
        return max(p.bb_period + 2, 3 * p.atr_period, 30)

    def history_bars(self, config: StrategyConfig, symbol: str) -> int:
        p = self.params(config, symbol)
        warm = 3 * p.ema_period if p.trend_filter == "ema" else 0
        return max(self._warm(p), warm, htf_bars(p.htf_trend, self._tf(config))) + 10

    def wants(self, bar_open: datetime, config: StrategyConfig, symbol: str) -> bool:
        p = self.params(config, symbol)
        close_t = bar_open + self._tf(config)
        return bool(in_window(clock_minutes(close_t, p.session.tz), p.session.start_utc, p.session.end_utc))

    def wanted_mask(self, index: pd.DatetimeIndex, config: StrategyConfig, symbol: str) -> np.ndarray:
        p = self.params(config, symbol)
        close = index + self._tf(config)
        return np.asarray(in_window(clock_minutes(close, p.session.tz), p.session.start_utc, p.session.end_utc))

    def prepare(self, bars: pd.DataFrame, config: StrategyConfig, symbol: str) -> pd.DataFrame:
        p = self.params(config, symbol)
        f = pd.DataFrame(index=bars.index)
        f["atr"] = atr(bars, p.atr_period)
        f["bb_lower"], f["bb_mid"], f["bb_upper"] = bollinger(bars["close"], p.bb_period, p.bb_std)
        f["ema"] = ema(bars["close"], p.ema_period)
        f["htf"] = htf_trend(bars, p.htf_trend, self._tf(config))
        return f

    def context(self, bars: pd.DataFrame, features: pd.DataFrame) -> dict:
        """Plain arrays for evaluate_at(). The backtester builds this once for the whole history."""
        return {"index": bars.index, **{k: bars[k].to_numpy(float) for k in ("high", "low", "close")},
                **{k: features[k].to_numpy(float) for k in ("atr", "bb_lower", "bb_mid", "bb_upper", "ema", "htf")}}

    def generate_signal(self, data: MarketData, config: StrategyConfig) -> Signal | None:
        return self.evaluate(data, config).signal

    def evaluate(self, data: MarketData, config: StrategyConfig) -> Decision:
        """Live path: decide on the last closed bar of `data.bars`."""
        p = self.params(config, data.symbol)
        if len(data.bars) < self._warm(p):
            return Decision(None, "not enough history")
        f = data.features if data.features is not None else self.prepare(data.bars, config, data.symbol)
        return self.evaluate_at(self.context(data.bars, f), len(data.bars) - 1, data.symbol, data.spec, data.tick,
                                config)

    def evaluate_at(self, x: dict, i: int, symbol: str, spec, tick, config: StrategyConfig) -> Decision:
        """The decision for closed bar i, reading only bars <= i (shared by live and backtest)."""
        p = self.params(config, symbol)
        if i + 1 < self._warm(p):  # the same rule as evaluate(): live and backtest decide alike
            return Decision(None, "not enough history")
        h, lo_, c, a = x["high"], x["low"], x["close"], x["atr"]
        upper, mid, lower = x["bb_upper"], x["bb_mid"], x["bb_lower"]
        bar_open = x["index"][i].to_pydatetime()
        close_t = bar_open + self._tf(config)
        if not in_window(clock_minutes(close_t, p.session.tz), p.session.start_utc, p.session.end_utc):
            return Decision(None, "outside session")
        if not a[i] > 0 or np.isnan(upper[i]) or np.isnan(upper[i - 1]):
            return Decision(None, "bands warming up")
        if p.confirm == "close":
            sell, buy = c[i] > upper[i], c[i] < lower[i]
        else:  # the bar before closed outside the band, this one closes back inside
            sell = c[i - 1] > upper[i - 1] and c[i] <= upper[i]
            buy = c[i - 1] < lower[i - 1] and c[i] >= lower[i]
        if not (sell or buy):
            return Decision(None, "no band extreme")
        side = Side.SELL if sell else Side.BUY
        if p.trend_filter == "ema":
            e = x["ema"][i]
            if np.isnan(e):
                return Decision(None, "EMA warming up")
            if (side is Side.BUY and c[i] <= e) or (side is Side.SELL and c[i] >= e):
                return Decision(None, "against the EMA trend")
        why = htf_block(p.htf_trend, side.sign, x["htf"][i])
        if why:
            return Decision(None, why)

        # the extreme the fade must not take out: this bar's, or the outside bar's when entering on the re-entry
        j = i - 1 if p.confirm == "reentry" else i
        buf = p.exit.sl_buffer_atr * a[i]
        if side is Side.SELL:
            entry, sl = tick.bid, max(h[i], h[j]) + buf
        else:
            entry, sl = tick.ask, min(lo_[i], lo_[j]) - buf
        risk = abs(entry - sl)
        if not risk > 0:
            return Decision(None, "price beyond the stop")
        stop_atr = risk / a[i]
        if stop_atr < p.exit.min_stop_atr:
            return Decision(None, f"stop too tight ({stop_atr:.2f} ATR < {p.exit.min_stop_atr})")
        if p.exit.max_stop_atr is not None and stop_atr > p.exit.max_stop_atr:
            return Decision(None, f"stop too wide ({stop_atr:.2f} ATR > {p.exit.max_stop_atr})")
        spread = tick.ask - tick.bid
        if spread > p.max_spread_stop_frac * risk:
            return Decision(None, f"spread {spread / risk:.0%} of the stop (max {p.max_spread_stop_frac:.0%})")
        if p.tp == "mid":
            tp = mid[i]
            if (tp - entry) * side.sign < p.min_target_r * risk:
                return Decision(None, f"middle band nearer than {p.min_target_r:g}R")
            target = "middle band"
        else:
            tp = entry + side.sign * p.exit.rr * risk
            target = f"{p.exit.rr:g}R"
        band = upper[i] if side is Side.SELL else lower[i]
        sig = Signal(
            strategy=self.name, symbol=symbol, side=side, entry=spec.round_price(entry),
            sl=spec.round_price(sl), tp=spec.round_price(tp),
            reason=(f"scalp {side.value}: fade of the {'upper' if sell else 'lower'} band "
                    f"{spec.round_price(band)} ({p.confirm}), ATR {a[i]:.{spec.digits}f}, target {target}, "
                    f"max {p.exit.max_hold_minutes} min"),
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
