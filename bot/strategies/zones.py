"""Smart-money style zone engines: order blocks and supply/demand (single timeframe, causal).

Order block (bullish; bearish mirrors it): an impulse candle (body >= displacement_atr x ATR) that closes above
the last confirmed swing high (break of structure). The zone is the last down-close candle before the impulse
(distal = its low, proximal = its high).

Supply/demand (demand; supply mirrors it): a base of 1..base_max_candles small candles (range <= base_max_range_atr
x ATR) followed by an impulsive leg-out candle. Zone: distal = lowest base low, proximal = highest base body.

Both trade only FRESH zones: the first time price returns to the proximal line after the impulse, within
max_zone_age_bars, while the trend filter agrees. Entry at the close of the touching bar ("touch") or only if
that bar closes back beyond the proximal line ("rejection"). SL beyond the distal line + sl_buffer_atr x ATR,
TP at rr x risk, time exit after max_hold_minutes and before rollover.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from bot.config import StrategyConfig, ZoneParams
from bot.domain import Side, Signal, Timeframe
from bot.indicators import atr, atr_percentile
from bot.strategies.base import Decision, MarketData
from bot.strategies.structure import (
    clock_minutes,
    confirmed_swings,
    ema,
    exit_time,
    htf_bars,
    htf_block,
    htf_trend,
    in_window,
)

OB_LOOKBACK = 5  # how far back from the impulse to look for the opposite candle


@dataclass(frozen=True)
class Zone:
    side: Side  # trade direction at the zone (demand/bullish OB -> BUY)
    distal: float
    proximal: float
    impulse: int  # index of the impulse/leg-out bar; the zone is valid from impulse + 1


class _ZoneStrategy:
    name = "zones"
    kind = "zone"

    def __init__(self) -> None:
        self._params: dict[tuple[int, str], tuple[StrategyConfig, ZoneParams]] = {}

    def params(self, config: StrategyConfig, symbol: str) -> ZoneParams:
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
        warm = 3 * p.ema_period if p.trend_filter == "ema" else 0
        band = p.vol_band.lookback_bars if p.vol_band else 0
        return p.lookback_bars + max(warm, 5 * p.atr_period, band, htf_bars(p.htf_trend, self._tf(config))) + 10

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
        f["ema"] = ema(bars["close"], p.ema_period)
        f["htf"] = htf_trend(bars, p.htf_trend, self._tf(config))
        sh, sl = confirmed_swings(bars["high"].to_numpy(float), bars["low"].to_numpy(float), p.swing_len)
        f["swing_high"], f["swing_low"] = sh, sl
        o, c = bars["open"].to_numpy(float), bars["close"].to_numpy(float)
        body, a = c - o, f["atr"].to_numpy(float)
        big = np.abs(body) >= p.displacement_atr * np.where(a > 0, a, np.inf)
        f["impulse"] = self.impulse_filter(big, body, c, sh, sl, p)  # candidates; find_zones re-checks the rest
        f["atr_pct"] = atr_percentile(f["atr"], p.vol_band.lookback_bars) if p.vol_band else np.nan
        return f

    def impulse_filter(self, big, body, c, sh, sl, p: ZoneParams) -> np.ndarray:
        return big

    def generate_signal(self, data: MarketData, config: StrategyConfig) -> Signal | None:
        return self.evaluate(data, config).signal

    # subclasses: zones created by the candidate impulse bars `cand` (ascending indices)
    def find_zones(self, x: dict, p: ZoneParams, cand: np.ndarray) -> list[Zone]:
        raise NotImplementedError

    def context(self, bars: pd.DataFrame, features: pd.DataFrame) -> dict:
        """Plain arrays for evaluate_at(). The backtester builds this once for the whole history."""
        o, h, lo_, c = (bars[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        return {"index": bars.index, "o": o, "h": h, "l": lo_, "c": c, "body": c - o, "range": h - lo_,
                "atr": features["atr"].to_numpy(float), "ema": features["ema"].to_numpy(float),
                "sh": features["swing_high"].to_numpy(float), "sl": features["swing_low"].to_numpy(float),
                "impulse": features["impulse"].to_numpy(bool),
                "htf": features["htf"].to_numpy(float) if "htf" in features else np.zeros(len(bars)),
                "atr_pct": (features["atr_pct"].to_numpy(float) if "atr_pct" in features
                            else np.full(len(bars), np.nan))}

    def evaluate(self, data: MarketData, config: StrategyConfig) -> Decision:
        """Live path: decide on the last closed bar of `data.bars`."""
        p = self.params(config, data.symbol)
        if len(data.bars) < max(p.atr_period * 3, 30):
            return Decision(None, "not enough history")
        f = data.features if data.features is not None else self.prepare(data.bars, config, data.symbol)
        return self.evaluate_at(self.context(data.bars, f), len(data.bars) - 1, data.symbol, data.spec, data.tick,
                                config)

    def evaluate_at(self, x: dict, i: int, symbol: str, spec, tick, config: StrategyConfig) -> Decision:
        """The decision for closed bar i, reading only bars <= i (shared by live and backtest)."""
        p = self.params(config, symbol)
        if i + 1 < max(p.atr_period * 3, 30):  # the same rule as evaluate(): live and backtest decide alike
            return Decision(None, "not enough history")
        h, lo_, c, a = x["h"], x["l"], x["c"], x["atr"]
        bar_open = x["index"][i].to_pydatetime()
        close_t = bar_open + self._tf(config)
        if not in_window(clock_minutes(close_t, p.session.tz), p.session.start_utc, p.session.end_utc):
            return Decision(None, "outside session")
        if not a[i] > 0:
            return Decision(None, "ATR unavailable")
        if p.vol_band is not None:  # FR-48
            pct = x["atr_pct"][i]
            if np.isnan(pct):
                return Decision(None, "volatility rank warming up")
            if not p.vol_band.min_percentile <= pct <= p.vol_band.max_percentile:
                return Decision(None, f"volatility outside band (p{pct:.0f})")
        start = max(1, i - p.max_zone_age_bars)
        cand = np.flatnonzero(x["impulse"][start:i]) + start
        zones = self.find_zones(x, p, cand)
        hits: list[Zone] = []
        for z in zones:
            seg = slice(z.impulse + 1, i)
            if z.side is Side.BUY:
                fresh = seg.start >= seg.stop or lo_[seg].min() > z.proximal
                touched = lo_[i] <= z.proximal and c[i] > z.distal
                confirmed = p.confirm == "touch" or c[i] > z.proximal
            else:
                fresh = seg.start >= seg.stop or h[seg].max() < z.proximal
                touched = h[i] >= z.proximal and c[i] < z.distal
                confirmed = p.confirm == "touch" or c[i] < z.proximal
            if fresh and touched and confirmed:
                hits.append(z)
        if not hits:
            return Decision(None, f"no fresh {self.kind} touched")
        if len({z.side for z in hits}) > 1:
            return Decision(None, "conflicting zones")
        z = max(hits, key=lambda z: z.impulse)
        if p.trend_filter == "ema":
            e = x["ema"][i]
            if np.isnan(e):
                return Decision(None, "EMA warming up")
            if (z.side is Side.BUY and c[i] <= e) or (z.side is Side.SELL and c[i] >= e):
                return Decision(None, "against the EMA trend")
        why = htf_block(p.htf_trend, z.side.sign, x["htf"][i])
        if why:
            return Decision(None, why)

        buf = p.exit.sl_buffer_atr * a[i]
        if z.side is Side.BUY:
            entry, sl = tick.ask, z.distal - buf
            tp = entry + p.exit.rr * (entry - sl)
        else:
            entry, sl = tick.bid, z.distal + buf
            tp = entry - p.exit.rr * (sl - entry)
        target_note = f"{p.exit.rr}R"
        if p.exit.tp == "structure":  # FR-48: the next opposing level when it is far enough
            level = self.structure_target(x, i, z.side, entry, zones)
            if level is not None and abs(level - entry) >= p.exit.min_target_r * abs(entry - sl):
                tp = level
                reward = abs(level - entry) / abs(entry - sl)
                target_note = f"structure target {spec.round_price(level)} ({reward:.1f}R)"
        stop_atr = abs(entry - sl) / a[i]
        if stop_atr < p.exit.min_stop_atr:
            return Decision(None, f"stop too tight ({stop_atr:.2f} ATR < {p.exit.min_stop_atr})")
        if p.exit.max_stop_atr is not None and stop_atr > p.exit.max_stop_atr:
            return Decision(None, f"stop too wide ({stop_atr:.2f} ATR > {p.exit.max_stop_atr})")
        sig = Signal(
            strategy=self.name, symbol=symbol, side=z.side, entry=spec.round_price(entry),
            sl=spec.round_price(sl), tp=spec.round_price(tp),
            reason=(f"{self.kind} {z.side.value} zone {spec.round_price(min(z.distal, z.proximal))}-"
                    f"{spec.round_price(max(z.distal, z.proximal))} from {x['index'][z.impulse]:%m-%d %H:%M}, "
                    f"ATR {a[i]:.{spec.digits}f}, {p.confirm}, {target_note}"),
            bar_time=bar_open,
            expires_at=exit_time(close_t, p.exit.max_hold_minutes, p.exit.exit_before_rollover, p.exit.rollover_utc),
            config_version=config.version, timeframe=config.timeframe, created_at=tick.time,
        )
        try:
            sig.validate()
        except ValueError as e:
            return Decision(None, f"price beyond levels: {e}")
        if (z.side is Side.SELL and sig.sl <= tick.ask) or (z.side is Side.BUY and sig.sl >= tick.bid):
            return Decision(None, "SL inside the spread")
        return Decision(sig, sig.reason)

    @staticmethod
    def structure_target(x: dict, i: int, side: Side, entry: float, zones: list[Zone]) -> float | None:
        """The nearest opposing level beyond the entry (FR-48 structure target): the near edge of an opposite zone
        or the last confirmed swing high / low; None when there is none."""
        if side is Side.BUY:
            levels = [min(z.distal, z.proximal) for z in zones if z.side is Side.SELL]
            levels.append(float(x["sh"][i]))
            above = [v for v in levels if v == v and v > entry]
            return min(above) if above else None
        levels = [max(z.distal, z.proximal) for z in zones if z.side is Side.BUY]
        levels.append(float(x["sl"][i]))
        below = [v for v in levels if v == v and v < entry]
        return max(below) if below else None

    def active_zones(self, x: dict, i: int, symbol: str, config: StrategyConfig) -> list[dict]:
        """Trade plan: the fresh zones a touch on the NEXT bar would trade (the rules of evaluate_at for bar i+1).

        Planned levels assume entry at the proximal line; the real entry is the market price when the touching
        bar closes, and the SL buffer uses the ATR of that bar."""
        p = self.params(config, symbol)
        h, lo_, c, a = x["h"], x["l"], x["c"], x["atr"]
        if not a[i] > 0:
            return []
        tf = self._tf(config)
        start = max(1, i + 1 - p.max_zone_age_bars)
        cand = np.flatnonzero(x["impulse"][start:i + 1]) + start
        latest: dict[tuple, Zone] = {}
        for z in self.find_zones(x, p, cand):
            seg = slice(z.impulse + 1, i + 1)
            if seg.start < seg.stop and (lo_[seg].min() <= z.proximal if z.side is Side.BUY
                                         else h[seg].max() >= z.proximal):
                continue  # already visited: not fresh
            latest[(z.side, z.distal, z.proximal)] = z
        e = x["ema"][i]
        out = []
        for z in sorted(latest.values(), key=lambda z: z.impulse):
            sign = z.side.sign
            sl = z.distal - sign * p.exit.sl_buffer_atr * a[i]
            trend_ok = p.trend_filter != "ema" or (not np.isnan(e) and (c[i] > e if z.side is Side.BUY else c[i] < e))
            stop_atr = abs(z.proximal - sl) / a[i]  # planned stop at the proximal line (the touch bar's close decides)
            stop_ok = stop_atr >= p.exit.min_stop_atr and (p.exit.max_stop_atr is None
                                                           or stop_atr <= p.exit.max_stop_atr)
            out.append({"side": z.side.value, "low": float(min(z.distal, z.proximal)),
                        "high": float(max(z.distal, z.proximal)), "entry": float(z.proximal), "sl": float(sl),
                        "tp": float(z.proximal + sign * p.exit.rr * abs(z.proximal - sl)),
                        "formed": (x["index"][z.impulse] + tf).to_pydatetime(),
                        "valid_until": (x["index"][z.impulse] + tf * (p.max_zone_age_bars + 1)).to_pydatetime(),
                        "trend_ok": bool(trend_ok), "stop_atr": round(float(stop_atr), 2), "stop_ok": bool(stop_ok)})
        return out


class OrderBlock(_ZoneStrategy):
    name = "order_block"
    kind = "order block"

    def impulse_filter(self, big, body, c, sh, sl, p: ZoneParams) -> np.ndarray:
        if not p.require_bos:
            return big
        prev_sh, prev_sl = np.concatenate([[np.nan], sh[:-1]]), np.concatenate([[np.nan], sl[:-1]])
        return big & (((body > 0) & (c > prev_sh)) | ((body < 0) & (c < prev_sl)))

    def find_zones(self, x: dict, p: ZoneParams, cand: np.ndarray) -> list[Zone]:
        out = []
        o, h, lo_, c, a, sh, sl, body = x["o"], x["h"], x["l"], x["c"], x["atr"], x["sh"], x["sl"], x["body"]
        for d in cand:
            if d < OB_LOOKBACK or not a[d] > 0 or abs(body[d]) < p.displacement_atr * a[d]:
                continue
            bull = body[d] > 0
            if p.require_bos:
                level = sh[d - 1] if bull else sl[d - 1]
                if level != level or (bull and c[d] <= level) or (not bull and c[d] >= level):
                    continue
            for b in range(d - 1, d - 1 - OB_LOOKBACK, -1):
                if (bull and c[b] < o[b]) or (not bull and c[b] > o[b]):
                    out.append(Zone(Side.BUY, lo_[b], h[b], d) if bull else Zone(Side.SELL, h[b], lo_[b], d))
                    break
        return out


class SupplyDemand(_ZoneStrategy):
    name = "supply_demand"
    kind = "supply/demand"

    def find_zones(self, x: dict, p: ZoneParams, cand: np.ndarray) -> list[Zone]:
        out = []
        o, h, lo_, c, a, body, rng = x["o"], x["h"], x["l"], x["c"], x["atr"], x["body"], x["range"]
        for e in cand:
            if e < p.base_max_candles + 1 or not a[e] > 0 or abs(body[e]) < p.displacement_atr * a[e]:
                continue
            base = []
            for b in range(e - 1, e - 1 - p.base_max_candles, -1):
                if a[b] > 0 and rng[b] <= p.base_max_range_atr * a[b]:
                    base.append(b)
                else:
                    break
            if not base:
                continue
            idx = np.array(base)
            if body[e] > 0:  # rally out of the base: demand
                distal, proximal = lo_[idx].min(), np.maximum(o[idx], c[idx]).max()
                if proximal > distal and c[e] > proximal:
                    out.append(Zone(Side.BUY, distal, proximal, e))
            else:  # drop out of the base: supply
                distal, proximal = h[idx].max(), np.minimum(o[idx], c[idx]).min()
                if proximal < distal and c[e] < proximal:
                    out.append(Zone(Side.SELL, distal, proximal, e))
        return out
