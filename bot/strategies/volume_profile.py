"""Volume profile engine: the previous session's profile (POC, value area) traded on the next session.

Profile of a window (`profile_start_utc`..`profile_end_utc` of each day, the whole day when equal): each candle's
tick volume is spread evenly over the price rows its high-low range covers (the window's range split into `rows`).
POC = the row with the most volume. Value area = rows added around the POC, the larger neighbour first, until
`value_area_pct` of the volume. POC zone = the rows next to the POC holding >= `hvn_pct` of the POC row's volume
(the "high-volume cluster"), kept inside the value area. Windows with too few candles (weekends, holidays) are
skipped. Spot FX and CFDs have no exchange volume: this is the broker's tick volume, a proxy for activity.

A candle uses the most recent complete profile; "this session" is every candle since that profile's window
closed. Setups (long; short mirrors them), checked in `setups` order on each closed candle inside the entry
session; the first that triggers (and passes the POC-sequence filter) is the signal:

- breakout: earlier this session a candle made the first close above VAH, on tick volume >= breakout_volume_mult x
  the average of the previous volume_lookback candles; no close since has been back at or below VAH; price pulled
  back to within retest_atr ATR of VAH; this candle is the first to close above the highest high between the break
  and the pullback (a new higher high), within max_setup_bars of the break. SL below the low since the pullback,
  TP rr x risk.
- va_reversal (only when the previous session closed inside its value area): earlier this session price closed
  below VAL for the first time and got at least min_excursion_atr ATR below it, with no close back inside since;
  this candle closes back inside. SL below the low made outside, TP at VAH (skipped when < min_target_r R).
- poc_bounce (only when the previous session closed above its value area): the first time this session price
  comes down into the POC zone, the candle closes back above the zone with a lower wick >= wick_frac of its range.
  SL below the zone (or the wick, if lower), TP rr x risk.

poc_trend "sequence": the POCs of the last three profiles rising -> longs only; falling -> shorts only; mixed ->
value-area reversals only (a ranging market). Exits: TradeExit (SL buffer, rr, stop size limits, time exit before
the rollover).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from bot.config import StrategyConfig, VolumeProfileParams
from bot.domain import Side, Signal, Timeframe
from bot.indicators import atr
from bot.strategies.base import Decision, MarketData
from bot.strategies.structure import clock_minutes, exit_time, htf_bars, htf_block, htf_trend, in_window, minutes

LEVELS = ("poc", "vah", "val", "zlo", "zhi", "pclose", "poc1", "poc2")


def volume_profile(high: np.ndarray, low: np.ndarray, volume: np.ndarray, rows: int, va_pct: float,
                   hvn_pct: float) -> dict | None:
    """POC, value area and POC zone of one window (None when it has no range or no volume)."""
    top, bottom = float(np.max(high)), float(np.min(low))
    vol = np.asarray(volume, dtype=float)
    if not top > bottom or not vol.sum() > 0:
        return None
    step = (top - bottom) / rows
    lo_i = np.clip(((low - bottom) / step).astype(int), 0, rows - 1)
    hi_i = np.clip(((high - bottom) / step).astype(int), 0, rows - 1)
    per_row = vol / (hi_i - lo_i + 1)
    diff = np.zeros(rows + 1)
    np.add.at(diff, lo_i, per_row)
    np.add.at(diff, hi_i + 1, -per_row)
    prof = np.cumsum(diff[:-1])
    poc = int(np.argmax(prof))
    target, lo, hi, acc = va_pct * prof.sum(), poc, poc, prof[poc]
    while acc < target and (lo > 0 or hi < rows - 1):
        up = prof[hi + 1] if hi < rows - 1 else -1.0
        down = prof[lo - 1] if lo > 0 else -1.0
        if up >= down:
            hi += 1
            acc += up
        else:
            lo -= 1
            acc += down
    zl = zh = poc
    floor = hvn_pct * prof[poc]
    while zl > lo and prof[zl - 1] >= floor:
        zl -= 1
    while zh < hi and prof[zh + 1] >= floor:
        zh += 1
    return {"poc": bottom + (poc + 0.5) * step, "val": bottom + lo * step, "vah": bottom + (hi + 1) * step,
            "zlo": bottom + zl * step, "zhi": bottom + (zh + 1) * step, "profile": prof, "bottom": bottom,
            "step": step}


def profile_windows(index: pd.DatetimeIndex, p: VolumeProfileParams) -> list[tuple[datetime, datetime]]:
    """(start, end) UTC of every profile window that could contain the candles in `index`."""
    if not len(index):
        return []
    zone = ZoneInfo(p.tz) if p.tz else UTC
    s, e = minutes(p.profile_start_utc), minutes(p.profile_end_utc)
    first = index[0].to_pydatetime().astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    last = index[-1].to_pydatetime().astimezone(zone)
    out, day = [], first - timedelta(days=1)
    while day <= last:
        start = day + timedelta(minutes=s)
        end = day + timedelta(minutes=e if e > s else e + 1440)
        out.append((start.astimezone(UTC), end.astimezone(UTC)))
        day += timedelta(days=1)  # wall-clock days: windows follow daylight saving on the clock of tz
    return out


@dataclass(frozen=True)
class Hit:
    setup: str
    side: Side
    sl: float  # before the buffer
    tp: float | None  # None = rr x risk
    detail: str


class VolumeProfile:
    name = "volume_profile"

    def __init__(self) -> None:
        self._params: dict[tuple[int, str], tuple[StrategyConfig, VolumeProfileParams]] = {}

    def params(self, config: StrategyConfig, symbol: str) -> VolumeProfileParams:
        key = (id(config), symbol)
        hit = self._params.get(key)
        if hit is None or hit[0] is not config:
            hit = (config, config.params_for(symbol))
            self._params[key] = hit
        return hit[1]

    def _tf(self, config: StrategyConfig) -> timedelta:
        return timedelta(seconds=Timeframe(config.timeframe).seconds)

    def history_bars(self, config: StrategyConfig, symbol: str) -> int:
        """Four profile days (the current profile and two before it, after a weekend) + ATR warm-up."""
        per_day = 86400 // Timeframe(config.timeframe).seconds
        p = self.params(config, symbol)
        return 6 * per_day + max(5 * p.atr_period, htf_bars(p.htf_trend, self._tf(config)))

    def wants(self, bar_open: datetime, config: StrategyConfig, symbol: str) -> bool:
        p = self.params(config, symbol)
        close_t = bar_open + self._tf(config)
        return bool(in_window(clock_minutes(close_t, p.session.tz), p.session.start_utc, p.session.end_utc))

    def wanted_mask(self, index: pd.DatetimeIndex, config: StrategyConfig, symbol: str) -> np.ndarray:
        p = self.params(config, symbol)
        close = index + self._tf(config)
        return np.asarray(in_window(clock_minutes(close, p.session.tz), p.session.start_utc, p.session.end_utc))

    def generate_signal(self, data: MarketData, config: StrategyConfig) -> Signal | None:
        return self.evaluate(data, config).signal

    def plan_levels(self, bars: pd.DataFrame, config: StrategyConfig, symbol: str, spec) -> dict:
        """What the engine is waiting for (trade plan): the previous session's levels, where it closed, which of
        the configured setups are possible this session and where price is now. Same features as evaluate_at()."""
        p = self.params(config, symbol)
        x = self.context(bars, self.prepare(bars, config, symbol))
        i = len(bars) - 1
        d = spec.digits
        if x["pid"][i] < 0 or np.isnan(x["poc"][i]):
            return {"lines": ["No complete previous session in the recent data yet."], "levels": {}}
        lv = {k: float(x[k][i]) for k in LEVELS}
        poc, vah, val, zlo, zhi, pc = (lv[k] for k in ("poc", "vah", "val", "zlo", "zhi", "pclose"))
        where = "above" if pc > vah else "below" if pc < val else "inside"
        c, s0 = float(x["c"][i]), int(x["seg"][i])
        now = "above VAH" if c > vah else "below VAL" if c < val else "inside the value area"
        lines = [f"Previous session: POC {poc:,.{d}f} (cluster {zlo:,.{d}f}-{zhi:,.{d}f}), value area "
                 f"{val:,.{d}f}-{vah:,.{d}f}; it closed {where} its value area ({pc:,.{d}f})",
                 f"Price now {c:,.{d}f}: {now}"]
        session = x["c"][s0:i + 1]
        if "breakout" in p.setups:
            vol = f" on >= {p.breakout_volume_mult:g}x average tick volume" if p.breakout_volume_mult else ""
            broke = ("VAH has been broken this session: waiting for the pullback and a new high"
                     if (session > vah).any() else
                     "VAL has been broken this session: waiting for the pullback and a new low"
                     if (session < val).any() else "no close beyond either edge yet this session")
            lines.append(f"Breakout: buy after the first close above {vah:,.{d}f}{vol}, a pullback to within "
                         f"{p.retest_atr:g} ATR of it and a new high (sell: below {val:,.{d}f}, new low); stop beyond "
                         f"the pullback, {p.exit.rr:g}R. Now: {broke}")
        if "poc_bounce" in p.setups:
            lows, highs = x["l"][s0:i + 1], x["h"][s0:i + 1]
            if where == "above":
                touched = (lows <= zhi).any()
                lines.append(f"POC bounce: buy the first dip into {zlo:,.{d}f}-{zhi:,.{d}f} that closes back above it "
                             f"with a >= {p.wick_frac:.0%} lower wick"
                             + (" (already touched this session: not again)" if touched else ""))
            elif where == "below":
                touched = (highs >= zlo).any()
                lines.append(f"POC bounce: sell the first rally into {zlo:,.{d}f}-{zhi:,.{d}f} that closes back below "
                             f"it with a >= {p.wick_frac:.0%} upper wick"
                             + (" (already touched this session: not again)" if touched else ""))
            else:
                lines.append("POC bounce: not this session (the previous session closed inside its value area)")
        if "va_reversal" in p.setups:
            lines.append(f"Value-area reversal: after a close at least {p.min_excursion_atr:g} ATR outside "
                         f"{val:,.{d}f}-{vah:,.{d}f}, trade the first close back inside, target the other edge"
                         if where == "inside" else
                         "Value-area reversal: not this session (the previous session closed outside its value area)")
        if p.poc_trend == "sequence":
            trend = self._trend(lv)
            lines.append({"up": "POC sequence rising: longs only", "down": "POC sequence falling: shorts only",
                          "range": "POC sequence mixed: value-area reversals only"}.get(trend or "",
                                                                                         "POC sequence: not enough "
                                                                                         "sessions yet"))
        lines.append(f"Entries on candles closing {p.session.start_utc}-{p.session.end_utc} "
                     f"{p.session.tz or 'UTC'}; one trade per day")
        return {"lines": lines, "levels": {"VAH": vah, "POC": poc, "VAL": val}}

    # ------------------------------------------------------------------ features

    def profiles(self, bars: pd.DataFrame, config: StrategyConfig, symbol: str) -> pd.DataFrame:
        """One row per complete profile window: end time (UTC) and its levels; incomplete windows left out."""
        p = self.params(config, symbol)
        tf = self._tf(config)
        idx = bars.index
        h, lo_, c = (bars[k].to_numpy(float) for k in ("high", "low", "close"))
        vol = bars["tick_volume"].to_numpy(float) if "tick_volume" in bars else np.ones(len(bars))
        rows = []
        for start, end in profile_windows(idx, p):
            a, b = int(idx.searchsorted(pd.Timestamp(start))), int(idx.searchsorted(pd.Timestamp(end)))
            if b - a < max(2, p.min_profile_fill * ((end - start) / tf)):
                continue
            prof = volume_profile(h[a:b], lo_[a:b], vol[a:b], p.rows, p.value_area_pct, p.hvn_pct)
            if prof is None:
                continue
            rows.append({"start": start, "end": end, "close": float(c[b - 1]),
                         **{k: prof[k] for k in ("poc", "vah", "val", "zlo", "zhi")}})
        return pd.DataFrame(rows, columns=["start", "end", "close", "poc", "vah", "val", "zlo", "zhi"])

    def prepare(self, bars: pd.DataFrame, config: StrategyConfig, symbol: str) -> pd.DataFrame:
        """Per candle: the levels of the latest profile complete before it opened, the two POCs before that, and
        the first candle of its session (the first candle that used the same profile)."""
        p = self.params(config, symbol)
        f = pd.DataFrame(index=bars.index)
        f["atr"] = atr(bars, p.atr_period)
        f["htf"] = htf_trend(bars, p.htf_trend, self._tf(config))
        n = len(bars)
        prof = self.profiles(bars, config, symbol)
        ends = pd.DatetimeIndex(pd.to_datetime(prof["end"], utc=True)) if len(prof) else None
        # latest profile whose window ended by the candle's open (timestamps, not raw integers: units may differ)
        k = (np.asarray(ends.searchsorted(bars.index, side="right")) if ends is not None
             else np.zeros(len(bars), dtype=int)) - 1
        for col in ("poc", "vah", "val", "zlo", "zhi"):
            vals = prof[col].to_numpy(float) if len(prof) else np.array([])
            f[col] = np.where(k >= 0, vals[np.clip(k, 0, None)] if len(vals) else np.nan, np.nan)
        closes = prof["close"].to_numpy(float) if len(prof) else np.array([])
        pocs = prof["poc"].to_numpy(float) if len(prof) else np.array([])
        f["pclose"] = np.where(k >= 0, closes[np.clip(k, 0, None)] if len(closes) else np.nan, np.nan)
        f["poc1"] = np.where(k >= 1, pocs[np.clip(k - 1, 0, None)] if len(pocs) else np.nan, np.nan)
        f["poc2"] = np.where(k >= 2, pocs[np.clip(k - 2, 0, None)] if len(pocs) else np.nan, np.nan)
        f["pid"] = k
        f["seg"] = pd.Series(np.arange(n), index=bars.index).groupby(k).transform("min").to_numpy()
        return f

    def context(self, bars: pd.DataFrame, features: pd.DataFrame) -> dict:
        o, h, lo_, c = (bars[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        v = bars["tick_volume"].to_numpy(float) if "tick_volume" in bars else np.ones(len(bars))
        x = {"index": bars.index, "o": o, "h": h, "l": lo_, "c": c, "v": v,
             "atr": features["atr"].to_numpy(float), "pid": features["pid"].to_numpy(int),
             "seg": features["seg"].to_numpy(int),
             "htf": features["htf"].to_numpy(float) if "htf" in features else np.zeros(len(bars))}
        x.update({k: features[k].to_numpy(float) for k in LEVELS})
        return x

    # ------------------------------------------------------------------ decisions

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
        bar_open = x["index"][i].to_pydatetime()
        close_t = bar_open + self._tf(config)
        if not in_window(clock_minutes(close_t, p.session.tz), p.session.start_utc, p.session.end_utc):
            return Decision(None, "outside session")
        if x["pid"][i] < 0 or np.isnan(x["poc"][i]):
            return Decision(None, "no previous profile")
        a = float(x["atr"][i])
        if not a > 0:
            return Decision(None, "ATR unavailable")
        lv = {k: float(x[k][i]) for k in LEVELS}
        s0 = int(x["seg"][i])
        trend = self._trend(lv) if p.poc_trend == "sequence" else None
        blocked = None
        for setup in p.setups:
            hit = getattr(self, f"_{setup}")(x, i, s0, a, lv, p)
            if hit is None:
                continue
            if trend == "up" and hit.side is Side.SELL or trend == "down" and hit.side is Side.BUY:
                blocked = f"{setup} {hit.side.value} against the POC sequence ({trend})"
                continue
            if trend == "range" and setup != "va_reversal":
                blocked = f"{setup} skipped: POCs mixed (ranging)"
                continue
            why = htf_block(p.htf_trend, hit.side.sign, x["htf"][i])
            if why:
                blocked = f"{setup} {hit.side.value} {why}"
                continue
            return self._signal(hit, x, i, a, lv, p, symbol, spec, tick, config, bar_open, close_t)
        return Decision(None, blocked or "no volume profile setup")

    @staticmethod
    def _trend(lv: dict) -> str | None:
        p0, p1, p2 = lv["poc"], lv["poc1"], lv["poc2"]
        if np.isnan(p1) or np.isnan(p2):
            return None
        if p0 > p1 > p2:
            return "up"
        if p0 < p1 < p2:
            return "down"
        return "range"

    def _breakout(self, x: dict, i: int, s0: int, a: float, lv: dict, p: VolumeProfileParams) -> Hit | None:
        c, h, lo_, v = x["c"], x["h"], x["l"], x["v"]
        for side in (Side.BUY, Side.SELL):
            edge = lv["vah"] if side is Side.BUY else lv["val"]
            out = (c[s0:i] > edge) if side is Side.BUY else (c[s0:i] < edge)
            prev = np.concatenate(([c[s0 - 1] if s0 > 0 else edge], c[s0:i - 1])) if i > s0 else np.array([])
            was_in = (prev <= edge) if side is Side.BUY else (prev >= edge)
            first = np.flatnonzero(out & was_in) if len(out) else np.array([], dtype=int)
            if not len(first):
                continue
            b = s0 + int(first[0])  # the first close beyond the edge this session
            if i - b > p.max_setup_bars:
                continue
            held = (c[b:i + 1] > edge).all() if side is Side.BUY else (c[b:i + 1] < edge).all()
            if not held:
                continue
            if p.breakout_volume_mult > 0:
                base = v[max(0, b - p.volume_lookback):b]
                if not len(base) or not v[b] >= p.breakout_volume_mult * base.mean():
                    continue
            near = (lo_[b + 1:i] <= edge + p.retest_atr * a) if side is Side.BUY else \
                (h[b + 1:i] >= edge - p.retest_atr * a)
            pulls = np.flatnonzero(near)
            if not len(pulls):
                continue
            r = b + 1 + int(pulls[0])  # the pullback to the broken edge
            if side is Side.BUY:
                level = float(h[b:r + 1].max())
                fresh = c[i] > level and (c[r + 1:i] <= level).all()
                stop = float(lo_[r:i + 1].min())
            else:
                level = float(lo_[b:r + 1].min())
                fresh = c[i] < level and (c[r + 1:i] >= level).all()
                stop = float(h[r:i + 1].max())
            if i > r and fresh:
                vol_x = v[b] / max(v[max(0, b - p.volume_lookback):b].mean(), 1e-9)
                return Hit("breakout", side, stop, None,
                           f"break {x['index'][b]:%H:%M} on {vol_x:.1f}x volume, retest {x['index'][r]:%H:%M}, "
                           f"new {'high' if side is Side.BUY else 'low'} {level:.5g}")
        return None

    def _va_reversal(self, x: dict, i: int, s0: int, a: float, lv: dict, p: VolumeProfileParams) -> Hit | None:
        if not lv["val"] <= lv["pclose"] <= lv["vah"]:
            return None
        c, h, lo_ = x["c"], x["h"], x["l"]
        for side in (Side.BUY, Side.SELL):  # BUY: back up through VAL; SELL: back down through VAH
            edge, target = (lv["val"], lv["vah"]) if side is Side.BUY else (lv["vah"], lv["val"])
            outside = (c[s0:i] < edge) if side is Side.BUY else (c[s0:i] > edge)
            idx = np.flatnonzero(outside)
            if not len(idx):
                continue
            f = s0 + int(idx[0])  # the first close outside this session
            if side is Side.BUY:
                stayed, back = (c[f:i] < edge).all(), c[i] > edge
                extreme = float(lo_[f:i + 1].min())
                far = edge - extreme >= p.min_excursion_atr * a
            else:
                stayed, back = (c[f:i] > edge).all(), c[i] < edge
                extreme = float(h[f:i + 1].max())
                far = extreme - edge >= p.min_excursion_atr * a
            if stayed and back and far:
                return Hit("va_reversal", side, extreme, target,
                           f"out {x['index'][f]:%H:%M}, {abs(extreme - edge) / a:.1f} ATR beyond, back inside")
        return None

    def _poc_bounce(self, x: dict, i: int, s0: int, a: float, lv: dict, p: VolumeProfileParams) -> Hit | None:
        o, h, lo_, c = x["o"], x["h"], x["l"], x["c"]
        rng = h[i] - lo_[i]
        if not rng > 0:
            return None
        zlo, zhi = lv["zlo"], lv["zhi"]
        if lv["pclose"] > lv["vah"]:  # from above: the POC zone as support
            untouched = (lo_[s0:i] > zhi).all() and (i > s0 or c[i - 1] > zhi)
            wick = min(o[i], c[i]) - lo_[i]
            if untouched and lo_[i] <= zhi and c[i] > zhi and wick >= p.wick_frac * rng:
                return Hit("poc_bounce", Side.BUY, min(zlo, float(lo_[i])), None,
                           f"first touch of the POC zone, wick {wick / rng:.0%} of the candle")
        elif lv["pclose"] < lv["val"]:  # from below: the POC zone as resistance
            untouched = (h[s0:i] < zlo).all() and (i > s0 or c[i - 1] < zlo)
            wick = h[i] - max(o[i], c[i])
            if untouched and h[i] >= zlo and c[i] < zlo and wick >= p.wick_frac * rng:
                return Hit("poc_bounce", Side.SELL, max(zhi, float(h[i])), None,
                           f"first touch of the POC zone, wick {wick / rng:.0%} of the candle")
        return None

    def _signal(self, hit: Hit, x: dict, i: int, a: float, lv: dict, p: VolumeProfileParams, symbol: str, spec,
                tick, config: StrategyConfig, bar_open: datetime, close_t: datetime) -> Decision:
        buf = p.exit.sl_buffer_atr * a
        if hit.side is Side.BUY:
            entry, sl = tick.ask, hit.sl - buf
            tp = hit.tp if hit.tp is not None else entry + p.exit.rr * (entry - sl)
        else:
            entry, sl = tick.bid, hit.sl + buf
            tp = hit.tp if hit.tp is not None else entry - p.exit.rr * (sl - entry)
        risk = abs(entry - sl)
        if not risk > 0:
            return Decision(None, "zero risk")
        stop_atr = risk / a
        if stop_atr < p.exit.min_stop_atr:
            return Decision(None, f"stop too tight ({stop_atr:.2f} ATR < {p.exit.min_stop_atr})")
        if p.exit.max_stop_atr is not None and stop_atr > p.exit.max_stop_atr:
            return Decision(None, f"stop too wide ({stop_atr:.2f} ATR > {p.exit.max_stop_atr})")
        reward_r = abs(tp - entry) / risk
        if hit.tp is not None and reward_r < p.min_target_r:
            return Decision(None, f"target too close ({reward_r:.2f}R < {p.min_target_r}R)")
        d = spec.digits
        target = f"target {'VAH' if hit.side is Side.BUY else 'VAL'} ({reward_r:.1f}R)" if hit.tp is not None \
            else f"{p.exit.rr}R"
        sig = Signal(
            strategy=self.name, symbol=symbol, side=hit.side, entry=spec.round_price(entry),
            sl=spec.round_price(sl), tp=spec.round_price(tp),
            reason=(f"volume profile {hit.setup} {hit.side.value}: POC {lv['poc']:.{d}f} "
                    f"(zone {lv['zlo']:.{d}f}-{lv['zhi']:.{d}f}), VA {lv['val']:.{d}f}-{lv['vah']:.{d}f}, "
                    f"prev close {lv['pclose']:.{d}f}; {hit.detail}; {target}"),
            bar_time=bar_open,
            expires_at=exit_time(close_t, p.exit.max_hold_minutes, p.exit.exit_before_rollover, p.exit.rollover_utc),
            config_version=config.version, timeframe=config.timeframe, created_at=tick.time,
        )
        try:
            sig.validate()
        except ValueError as e:
            return Decision(None, f"price beyond levels: {e}")
        if (hit.side is Side.SELL and sig.sl <= tick.ask) or (hit.side is Side.BUY and sig.sl >= tick.bid):
            return Decision(None, "SL inside the spread")
        return Decision(sig, sig.reason)
