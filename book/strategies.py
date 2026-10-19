"""Teaching strategies for the book (not used for trading): a trend pullback and a range reversal on H1.

They follow the same interface as the strategies in bot/strategies (context / evaluate_at on closed bars, causal),
so the research backtester can test them with the same costs, sizing and exit simulation. Their settings are
textbook defaults, chosen before testing and never tuned, so their whole-history results are not optimised.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from bot.domain import Side, Signal
from bot.indicators import atr, bollinger, rsi
from bot.strategies.base import Decision
from bot.strategies.structure import ema


@dataclass
class TeachingConfig:
    """The few fields the backtester reads from a strategy config, plus the strategy's own parameters."""

    name: str
    timeframe: str
    symbols: list[str]
    params: dict = field(default_factory=dict)
    version: int = 0


def _signal(name: str, sym: str, side: Side, entry: float, sl: float, tp: float, reason: str, bar_open: datetime,
            expires: datetime, spec, tick, cfg) -> Decision:
    sig = Signal(strategy=name, symbol=sym, side=side, entry=spec.round_price(entry), sl=spec.round_price(sl),
                 tp=spec.round_price(tp), reason=reason, bar_time=bar_open, expires_at=expires,
                 config_version=cfg.version, timeframe=cfg.timeframe, created_at=tick.time)
    try:
        sig.validate()
    except ValueError as e:
        return Decision(None, f"price beyond levels: {e}")
    if (side is Side.SELL and sig.sl <= tick.ask) or (side is Side.BUY and sig.sl >= tick.bid):
        return Decision(None, "SL inside the spread")
    return Decision(sig, reason)


class _H1Strategy:
    name = "teaching"
    defaults: dict = {}

    def p(self, cfg: TeachingConfig) -> dict:
        return {**self.defaults, **cfg.params}

    def history_bars(self, cfg, symbol: str) -> int:
        return 400

    def _entry_hours(self, index: pd.DatetimeIndex, cfg) -> np.ndarray:
        p = self.p(cfg)
        close_h = (index + pd.Timedelta(hours=1)).hour
        return np.asarray((close_h >= p["first_hour"]) & (close_h <= p["last_hour"]))

    def wanted_mask(self, index: pd.DatetimeIndex, cfg, symbol: str) -> np.ndarray:
        return self._entry_hours(index, cfg)

    def wants(self, bar_open: datetime, cfg, symbol: str) -> bool:
        return bool(self._entry_hours(pd.DatetimeIndex([bar_open]), cfg)[0])

    def evaluate(self, data, cfg) -> Decision:
        f = data.features if data.features is not None else self.prepare(data.bars, cfg, data.symbol)
        return self.evaluate_at(self.context(data.bars, f), len(data.bars) - 1, data.symbol, data.spec, data.tick,
                                cfg)


class TrendPullback(_H1Strategy):
    """Buy pullbacks to the 50 EMA in an uptrend (sell rallies in a downtrend), on a candle that breaks the
    previous candle's high (low). Uptrend: EMA 50 above EMA 200, EMA 200 rising over 20 bars, and price had moved
    at least 1 ATR above the EMA 50 before pulling back to within 0.3 ATR of it. Stop 0.2 ATR beyond the lowest
    low of the last 5 bars; target 2R; time exit after 72 hours."""

    name = "trend_pullback"
    defaults = {"ema_fast": 50, "ema_slow": 200, "slope_bars": 20, "away_atr": 1.0, "touch_atr": 0.3,
                "stop_bars": 5, "stop_buffer_atr": 0.2, "rr": 2.0, "max_hold_hours": 72, "min_risk_atr": 0.5,
                "max_risk_atr": 3.0, "first_hour": 7, "last_hour": 19}

    def prepare(self, bars: pd.DataFrame, cfg, symbol: str) -> pd.DataFrame:
        p = self.p(cfg)
        f = pd.DataFrame(index=bars.index)
        f["atr"] = atr(bars, 14)
        f["ema_fast"] = ema(bars["close"], p["ema_fast"])
        f["ema_slow"] = ema(bars["close"], p["ema_slow"])
        return f

    def context(self, bars: pd.DataFrame, f: pd.DataFrame) -> dict:
        return {"index": bars.index, **{k: bars[k].to_numpy(float) for k in ("open", "high", "low", "close")},
                **{k: f[k].to_numpy(float) for k in ("atr", "ema_fast", "ema_slow")}}

    def evaluate_at(self, x: dict, i: int, sym: str, spec, tick, cfg) -> Decision:
        p = self.p(cfg)
        o, h, lo, c, a, ef, es = (x[k] for k in ("open", "high", "low", "close", "atr", "ema_fast", "ema_slow"))
        k = p["slope_bars"]
        if i < max(k, 15) or not (a[i] > 0) or np.isnan(es[i - k]):
            return Decision(None, "warming up")
        up = ef[i] > es[i] and es[i] > es[i - k] and c[i] > ef[i]
        down = ef[i] < es[i] and es[i] < es[i - k] and c[i] < ef[i]
        if not (up or down):
            return Decision(None, "no trend")
        tol = p["touch_atr"] * a[i]
        if up:
            touched = min(lo[i], lo[i - 1]) <= ef[i] + tol
            away = h[i - 12:i - 2].max() >= ef[i] + p["away_atr"] * a[i]
            trigger = c[i] > o[i] and c[i] > h[i - 1]
            if not (touched and away and trigger):
                return Decision(None, "no pullback trigger")
            entry = tick.ask
            sl = lo[i - p["stop_bars"] + 1:i + 1].min() - p["stop_buffer_atr"] * a[i]
            side = Side.BUY
        else:
            touched = max(h[i], h[i - 1]) >= ef[i] - tol
            away = lo[i - 12:i - 2].min() <= ef[i] - p["away_atr"] * a[i]
            trigger = c[i] < o[i] and c[i] < lo[i - 1]
            if not (touched and away and trigger):
                return Decision(None, "no pullback trigger")
            entry = tick.bid
            sl = h[i - p["stop_bars"] + 1:i + 1].max() + p["stop_buffer_atr"] * a[i]
            side = Side.SELL
        risk = abs(entry - sl)
        if not p["min_risk_atr"] * a[i] <= risk <= p["max_risk_atr"] * a[i]:
            return Decision(None, "stop distance out of range")
        tp = entry + side.sign * p["rr"] * risk
        bar_open = x["index"][i].to_pydatetime()
        expires = bar_open + timedelta(hours=1 + p["max_hold_hours"])
        reason = (f"trend pullback {side.value}: EMA{p['ema_fast']} {ef[i]:.{spec.digits}f}, "
                  f"EMA{p['ema_slow']} {es[i]:.{spec.digits}f}, ATR {a[i]:.{spec.digits}f}, {p['rr']:g}R")
        return _signal(self.name, sym, side, entry, sl, tp, reason, bar_open, expires, spec, tick, cfg)


class RangeReversal(_H1Strategy):
    """Fade the edges of a sideways market: when the 200 EMA is flat (it moved less than 1.5 ATR over 50 bars),
    sell a candle that reaches the upper Bollinger Band (20, 2) with RSI(14) at or above 70 and closes bearish back
    inside the band (buy the mirror image). Stop 0.3 ATR beyond the last 3 candles' extreme; target the middle band,
    taken only if it is at least 1R away; time exit after 24 hours."""

    name = "range_reversal"
    defaults = {"flat_bars": 50, "flat_atr": 1.5, "bb_period": 20, "bb_std": 2.0, "rsi_high": 70, "rsi_low": 30,
                "stop_bars": 3, "stop_buffer_atr": 0.3, "min_rr": 1.0, "max_hold_hours": 24, "first_hour": 7,
                "last_hour": 19}

    def prepare(self, bars: pd.DataFrame, cfg, symbol: str) -> pd.DataFrame:
        p = self.p(cfg)
        f = pd.DataFrame(index=bars.index)
        f["atr"] = atr(bars, 14)
        f["ema_slow"] = ema(bars["close"], 200)
        lower, mid, upper = bollinger(bars["close"], p["bb_period"], p["bb_std"])
        f["bb_lower"], f["bb_mid"], f["bb_upper"] = lower, mid, upper
        f["rsi"] = rsi(bars["close"], 14)
        return f

    def context(self, bars: pd.DataFrame, f: pd.DataFrame) -> dict:
        return {"index": bars.index, **{k: bars[k].to_numpy(float) for k in ("open", "high", "low", "close")},
                **{k: f[k].to_numpy(float) for k in ("atr", "ema_slow", "bb_lower", "bb_mid", "bb_upper", "rsi")}}

    def evaluate_at(self, x: dict, i: int, sym: str, spec, tick, cfg) -> Decision:
        p = self.p(cfg)
        o, h, lo, c, a = (x[k] for k in ("open", "high", "low", "close", "atr"))
        es, bl, bm, bu, r = (x[k] for k in ("ema_slow", "bb_lower", "bb_mid", "bb_upper", "rsi"))
        n = p["flat_bars"]
        if i < n or not (a[i] > 0) or np.isnan(es[i - n]) or np.isnan(bu[i]):
            return Decision(None, "warming up")
        if abs(es[i] - es[i - n]) > p["flat_atr"] * a[i]:
            return Decision(None, "trending, not ranging")
        if h[i] >= bu[i] and r[i] >= p["rsi_high"] and c[i] < o[i] and c[i] < bu[i]:
            side, entry = Side.SELL, tick.bid
            sl = h[i - p["stop_bars"] + 1:i + 1].max() + p["stop_buffer_atr"] * a[i]
        elif lo[i] <= bl[i] and r[i] <= p["rsi_low"] and c[i] > o[i] and c[i] > bl[i]:
            side, entry = Side.BUY, tick.ask
            sl = lo[i - p["stop_bars"] + 1:i + 1].min() - p["stop_buffer_atr"] * a[i]
        else:
            return Decision(None, "no band rejection")
        tp = bm[i]
        risk, reward = abs(entry - sl), (tp - entry) * side.sign
        if risk <= 0 or reward < p["min_rr"] * risk:
            return Decision(None, "middle band too close")
        bar_open = x["index"][i].to_pydatetime()
        reason = (f"range reversal {side.value}: band {bl[i]:.{spec.digits}f}-{bu[i]:.{spec.digits}f}, "
                  f"RSI {r[i]:.0f}, target middle band, ATR {a[i]:.{spec.digits}f}")
        return _signal(self.name, sym, side, entry, sl, tp, reason, bar_open,
                       bar_open + timedelta(hours=1 + p["max_hold_hours"]), spec, tick, cfg)


TEACHING = {"trend_pullback": TrendPullback(), "range_reversal": RangeReversal()}
