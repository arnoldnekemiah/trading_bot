"""Asian-range breakout at the London open.

Range = high/low of the bars opening in [range_start_utc, range_end_utc) of the day. Between range_end_utc and
entry_end_utc, the first close beyond the range +/- buffer_atr x ATR enters in the breakout direction (optional EMA
trend filter, optional cap on the range width in ATR). SL at the range midpoint, the opposite side, or an ATR
multiple; TP at rr x risk; time exit at exit_utc. One trade per symbol per day comes from the risk guards.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from bot.config import SessionBreakoutParams, StrategyConfig
from bot.domain import Side, Signal, Timeframe
from bot.indicators import atr, atr_percentile
from bot.strategies.base import Decision, MarketData
from bot.strategies.structure import clock_minutes, ema, htf_bars, htf_block, htf_trend, minutes


class SessionBreakout:
    name = "session_breakout"
    range_name = "Asian"  # what the range is called in signals and plans (the US open for scalp_breakout, FR-52)

    def __init__(self) -> None:
        self._params: dict[tuple[int, str], tuple[StrategyConfig, SessionBreakoutParams]] = {}

    def params(self, config: StrategyConfig, symbol: str) -> SessionBreakoutParams:
        key = (id(config), symbol)
        hit = self._params.get(key)
        if hit is None or hit[0] is not config:
            hit = (config, config.params_for(symbol))
            self._params[key] = hit
        return hit[1]

    def _tf(self, config: StrategyConfig) -> timedelta:
        return timedelta(seconds=Timeframe(config.timeframe).seconds)

    def history_bars(self, config: StrategyConfig, symbol: str) -> int:
        p = self.params(config, symbol)
        per_day = 86400 // Timeframe(config.timeframe).seconds
        warm = 3 * p.ema_period if p.trend_filter == "ema" else 5 * p.atr_period
        band = p.vol_band.lookback_bars if p.vol_band else 0
        return 2 * per_day + max(warm, band, htf_bars(p.htf_trend, self._tf(config)))

    def _entry_mask(self, close_mod: np.ndarray | int, p: SessionBreakoutParams):
        """Closed bars ending in (range_end, entry_end]: the bar ending exactly at range_end is part of the range."""
        s, e = minutes(p.range_end_utc), minutes(p.entry_end_utc)
        return (np.asarray(close_mod) > s) & (np.asarray(close_mod) <= e)

    def wants(self, bar_open: datetime, config: StrategyConfig, symbol: str) -> bool:
        p = self.params(config, symbol)
        close_t = bar_open + self._tf(config)
        return bool(self._entry_mask(clock_minutes(close_t, p.tz), p))

    def wanted_mask(self, index: pd.DatetimeIndex, config: StrategyConfig, symbol: str) -> np.ndarray:
        p = self.params(config, symbol)
        close = index + self._tf(config)
        return np.asarray(self._entry_mask(clock_minutes(close, p.tz), p))

    def prepare(self, bars: pd.DataFrame, config: StrategyConfig, symbol: str) -> pd.DataFrame:
        p = self.params(config, symbol)
        f = pd.DataFrame(index=bars.index)
        f["atr"] = atr(bars, p.atr_period)
        f["ema"] = ema(bars["close"], p.ema_period)
        f["htf"] = htf_trend(bars, p.htf_trend, self._tf(config))
        f["atr_pct"] = atr_percentile(f["atr"], p.vol_band.lookback_bars) if p.vol_band else np.nan
        return f

    def generate_signal(self, data: MarketData, config: StrategyConfig) -> Signal | None:
        return self.evaluate(data, config).signal

    def plan_levels(self, bars: pd.DataFrame, config: StrategyConfig, symbol: str, spec) -> dict:
        """What the breakout is waiting for today (trade plan): the range, the trigger prices, the window, the
        filters. Reads the same rules as evaluate_at(); `bars` are closed bars ending now."""
        p = self.params(config, symbol)
        x = self.context(bars, self.prepare(bars, config, symbol))
        i = len(bars) - 1
        d = spec.digits
        close_t = x["index"][i].to_pydatetime() + self._tf(config)
        zone = ZoneInfo(p.tz) if p.tz else UTC
        clock = "London time" if p.tz == "Europe/London" else (p.tz or "UTC")
        day = close_t.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
        r0 = (day + timedelta(minutes=minutes(p.range_start_utc))).astimezone(UTC)
        r1 = (day + timedelta(minutes=minutes(p.range_end_utc))).astimezone(UTC)
        idx = x["index"]
        a0, a1 = int(idx.searchsorted(pd.Timestamp(r0))), int(idx.searchsorted(pd.Timestamp(min(r1, close_t))))
        now_min = clock_minutes(close_t, p.tz)
        s, e = minutes(p.range_end_utc), minutes(p.entry_end_utc)
        if now_min <= s:
            window = f"Entries {p.range_end_utc}-{p.entry_end_utc} {clock}: opens when the range closes"
        elif now_min <= e:
            window = f"Entries {p.range_end_utc}-{p.entry_end_utc} {clock}: OPEN NOW"
        else:
            window = f"Entries {p.range_end_utc}-{p.entry_end_utc} {clock}: closed for today (next window tomorrow)"
        if a1 <= a0:
            return {"lines": [f"The range ({p.range_start_utc}-{p.range_end_utc} {clock}) has not started yet.",
                              window], "levels": {}}
        rh, rl = float(x["h"][a0:a1].max()), float(x["l"][a0:a1].min())
        av = float(x["atr"][i])
        buf = p.buffer_atr * av
        up, down = rh + buf, rl - buf
        width = (rh - rl) / av if av > 0 else float("nan")
        lines = [f"{self.range_name} range {rl:,.{d}f}-{rh:,.{d}f} ({width:.1f} ATR)"
                 + ("" if close_t >= r1 else f", still forming until {p.range_end_utc} {clock}"),
                 f"Buy on a close above {up:,.{d}f}; sell on a close below {down:,.{d}f}", window]
        if p.max_range_atr is not None and width > p.max_range_atr:
            lines.append(f"Range wider than {p.max_range_atr:g} ATR: no trade today")
        if p.min_range_atr is not None and close_t >= r1 and width < p.min_range_atr:
            lines.append(f"Range narrower than {p.min_range_atr:g} ATR: no trade today")
        if p.trend_filter == "ema" and not np.isnan(x["ema"][i]):
            above = x["c"][i] > x["ema"][i]
            lines.append(f"200 EMA {x['ema'][i]:,.{d}f}: price {'above' if above else 'below'} it, so "
                         f"{'buys' if above else 'sells'} only")
        c = x["c"][i]
        if c > up or c < down:
            lines.append("Price is already beyond a trigger: a new signal needs the FIRST close beyond it, so it "
                         "comes back inside first")
        stop = {"range_mid": f"the range middle ({(rh + rl) / 2:,.{d}f})", "range_opposite": "the other side",
                "atr": f"{p.sl_atr_mult:g} ATR (~{p.sl_atr_mult * av:,.{d}f}) from the entry"}[p.sl]
        hold = f" or {p.max_hold_minutes} min after the entry" if p.max_hold_minutes is not None else ""
        lines.append(f"Stop at {stop}, target {p.rr:g}R, exit at {p.exit_utc} {clock}{hold}")
        return {"lines": lines, "levels": {"buy above": up, "range high": rh, "range low": rl, "sell below": down}}

    def context(self, bars: pd.DataFrame, features: pd.DataFrame) -> dict:
        return {"index": bars.index, "h": bars["high"].to_numpy(float), "l": bars["low"].to_numpy(float),
                "c": bars["close"].to_numpy(float), "atr": features["atr"].to_numpy(float),
                "ema": features["ema"].to_numpy(float),
                "htf": features["htf"].to_numpy(float) if "htf" in features else np.zeros(len(bars)),
                "atr_pct": (features["atr_pct"].to_numpy(float) if "atr_pct" in features
                            else np.full(len(bars), np.nan))}

    def evaluate(self, data: MarketData, config: StrategyConfig) -> Decision:
        """Live path: decide on the last closed bar of `data.bars`."""
        p = self.params(config, data.symbol)
        if len(data.bars) < max(3 * p.atr_period, 30):
            return Decision(None, "not enough history")
        f = data.features if data.features is not None else self.prepare(data.bars, config, data.symbol)
        return self.evaluate_at(self.context(data.bars, f), len(data.bars) - 1, data.symbol, data.spec, data.tick,
                                config)

    def evaluate_at(self, x: dict, i: int, symbol: str, spec, tick, config: StrategyConfig) -> Decision:
        """The decision for closed bar i, reading only bars <= i (shared by live and backtest)."""
        p = self.params(config, symbol)
        if i + 1 < max(3 * p.atr_period, 30):  # the same rule as evaluate(): live and backtest decide alike
            return Decision(None, "not enough history")
        tf = self._tf(config)
        idx = x["index"]
        bar_open = idx[i].to_pydatetime()
        close_t = bar_open + tf
        if not self.wants(bar_open, config, symbol):
            return Decision(None, "outside entry window")
        # the day, range and exit are anchored on the clock of p.tz (wall-clock arithmetic, then back to UTC)
        zone = ZoneInfo(p.tz) if p.tz else UTC
        day = close_t.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
        r0 = (day + timedelta(minutes=minutes(p.range_start_utc))).astimezone(UTC)
        r1 = (day + timedelta(minutes=minutes(p.range_end_utc))).astimezone(UTC)
        a0, a1 = int(idx.searchsorted(pd.Timestamp(r0))), int(idx.searchsorted(pd.Timestamp(r1)))
        if a1 - a0 < 0.8 * ((r1 - r0) / tf) or a1 > i:
            return Decision(None, "range incomplete (market gap)")
        h, lo_, c = x["h"], x["l"], x["c"]
        rh, rl = float(h[a0:a1].max()), float(lo_[a0:a1].min())
        mid = (rh + rl) / 2
        av = float(x["atr"][i])
        if not av > 0:
            return Decision(None, "ATR unavailable")
        if p.vol_band is not None:  # FR-48
            pct = x["atr_pct"][i]
            if np.isnan(pct):
                return Decision(None, "volatility rank warming up")
            if not p.vol_band.min_percentile <= pct <= p.vol_band.max_percentile:
                return Decision(None, f"volatility outside band (p{pct:.0f})")
        if p.max_range_atr is not None and (rh - rl) > p.max_range_atr * av:
            return Decision(None, f"range too wide ({(rh - rl) / av:.1f} ATR)")
        if p.min_range_atr is not None and (rh - rl) < p.min_range_atr * av:  # FR-52
            return Decision(None, f"range too narrow ({(rh - rl) / av:.1f} ATR < {p.min_range_atr:g})")
        buf = p.buffer_atr * av
        if i - 1 >= a1:  # "first close beyond": the previous bar did not qualify by ITS OWN buffer
            prev, prev_buf = c[i - 1], p.buffer_atr * float(x["atr"][i - 1])
        else:  # the first bar after the range compares with the range itself
            prev, prev_buf = mid, 0.0
        if c[i] > rh + buf and prev <= rh + prev_buf:
            side = Side.BUY
        elif c[i] < rl - buf and prev >= rl - prev_buf:
            side = Side.SELL
        else:
            return Decision(None, "no breakout")
        if p.trend_filter == "ema":
            e = x["ema"][i]
            if np.isnan(e):
                return Decision(None, "EMA warming up")
            if (side is Side.BUY and c[i] <= e) or (side is Side.SELL and c[i] >= e):
                return Decision(None, "against the EMA trend")
        why = htf_block(p.htf_trend, side.sign, x["htf"][i])
        if why:
            return Decision(None, why)
        if side is Side.BUY:
            entry = tick.ask
            sl = {"range_mid": mid, "range_opposite": rl, "atr": entry - p.sl_atr_mult * av}[p.sl]
            tp = entry + p.rr * (entry - sl)
        else:
            entry = tick.bid
            sl = {"range_mid": mid, "range_opposite": rh, "atr": entry + p.sl_atr_mult * av}[p.sl]
            tp = entry - p.rr * (sl - entry)
        target_note = f"{p.rr}R"
        risk = abs(entry - sl)
        if not risk > 0:
            return Decision(None, "price beyond the stop")
        if p.max_spread_stop_frac is not None:  # FR-52: a small target is eaten by the spread
            spread = tick.ask - tick.bid
            if spread > p.max_spread_stop_frac * risk:
                return Decision(None, f"spread {spread / risk:.0%} of the stop (max {p.max_spread_stop_frac:.0%})")
        if p.tp == "prev_day":  # FR-48: the previous day's extreme when it is far enough away
            d0, d1 = idx.searchsorted(pd.Timestamp(day.astimezone(UTC) - timedelta(days=1))), a0
            if d1 > d0:
                level = float(h[d0:d1].max()) if side is Side.BUY else float(lo_[d0:d1].min())
                if abs(level - entry) >= p.min_target_r * abs(entry - sl) and (level - entry) * side.sign > 0:
                    tp = level
                    target_note = f"previous day's {'high' if side is Side.BUY else 'low'} {spec.round_price(level)}"
        expires = (day + timedelta(minutes=minutes(p.exit_utc))).astimezone(UTC)
        if p.max_hold_minutes is not None:  # FR-52: the earlier of the day's exit and the hold
            expires = min(expires, close_t + timedelta(minutes=p.max_hold_minutes))
        if expires <= close_t:
            return Decision(None, "after the time exit")
        sig = Signal(
            strategy=self.name, symbol=symbol, side=side, entry=spec.round_price(entry),
            sl=spec.round_price(sl), tp=spec.round_price(tp),
            reason=(f"breakout {side.value} of {self.range_name} range {spec.round_price(rl)}-{spec.round_price(rh)} "
                    f"({(rh - rl) / av:.1f} ATR), SL {p.sl}, {target_note}"),
            bar_time=bar_open, expires_at=expires, config_version=config.version, timeframe=config.timeframe,
            created_at=tick.time,
        )
        try:
            sig.validate()
        except ValueError as e:
            return Decision(None, f"price beyond levels: {e}")
        if (side is Side.SELL and sig.sl <= tick.ask) or (side is Side.BUY and sig.sl >= tick.bid):
            return Decision(None, "SL inside the spread")
        return Decision(sig, sig.reason)
