"""Engine mixin: analysis on demand (FR-32), trade plans and "setup forming" alerts.

ANALYZE reads the chart in numbers (trend per timeframe, levels, sessions, spread, news) plus every strategy's
verdict on the last closed candle; EXECUTE_SETUP re-runs one strategy and trades only if it still signals; the trade
plan shows the fresh zones / levels each enabled engine is waiting for. Part of bot.engine.Engine.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pandas as pd
from loguru import logger

from bot.analysis import ANALYSIS_TIMEFRAMES, market_view
from bot.bus import EventType
from bot.config import StrategyConfig
from bot.domain import Signal
from bot.indicators import atr
from bot.market import closed_bars
from bot.news import event_dict, symbol_currencies
from bot.reporting.charts import chart_from_bars
from bot.risk import size_position
from bot.strategies import MarketData

NEAR_TRIGGER_ATR = 0.3  # "setup forming": price this close (in ATR) to a strategy's trigger inside its entry hours
TRIGGER_LEVELS = {"buy above", "sell below", "VAH", "VAL", "POC"}  # plan levels that are entry triggers


def _zone_key(z: dict) -> tuple:
    return z["side"], z["low"], z["high"]


class AnalysisMixin:
    def setup_forming(self, name: str, cfg: StrategyConfig, sym: str, bars: pd.DataFrame, tick, now: datetime) -> None:
        """Inside the entry hours with no signal yet: tell the owner when price is within NEAR_TRIGGER_ATR of a
        trigger level (breakout buy/sell trigger, VAH/VAL/POC) or of a fresh zone's entry, once per level per day."""
        strat = self.strategies[name]
        if len(bars) < 50:
            return
        try:
            a = float(atr(bars).iloc[-1])
            mid = (tick.bid + tick.ask) / 2
            spec = self.client.spec(sym)
            near: list[tuple[str, float]] = []
            if hasattr(strat, "plan_levels"):
                lv = strat.plan_levels(bars, cfg, sym, spec)["levels"]
                near = [(k, v) for k, v in lv.items() if k in TRIGGER_LEVELS]
            elif hasattr(strat, "active_zones"):
                item = self.plan_item(name, cfg, sym, bars) or {}
                near = [(f"{z['side']} zone {z['low']}-{z['high']}", z["entry"]) for z in item.get("zones", [])]
        except Exception as e:
            logger.error("setup check {} {} failed: {}", name, sym, e)
            return
        day = now.date()
        self._near_sent = {k for k in self._near_sent if k[0] == day}
        for label, level in near:
            dist = abs(mid - level) / a if a > 0 else None
            key = (day, name, sym, label)
            if dist is None or dist > NEAR_TRIGGER_ATR or key in self._near_sent:
                continue
            self._near_sent.add(key)
            where = "above" if mid > level else "below"
            self.bus.publish_event(EventType.ALERT, {
                "title": f"Setup forming: {sym} {name.replace('_', ' ')}",
                "message": f"Price {spec.round_price(mid)} is {dist:.2f} ATR {where} {label} "
                           f"{spec.round_price(level)}. The rules decide on the next closed {cfg.timeframe} candle"
                           + (" (Approve: you get Yes/No; Auto: it trades)." if self.modes.places_orders
                              else " (Watch: paper trade only).")})

    def analyze(self, symbol: str) -> dict:
        """ANALYZE: the chart in numbers (trend per timeframe, levels, sessions, spread, news) plus every
        strategy's verdict on the last closed candle, its plan, and the exact trade where the rules trigger now."""
        symbol = symbol.upper().replace("/", "").strip()
        if not self.client.connected:
            return {"symbol": symbol, "error": "MT5 not connected"}
        try:
            spec, tick = self.client.spec(symbol), self.client.tick(symbol)
        except Exception as e:
            return {"symbol": symbol, "error": f"symbol not available at the broker ({e})"}
        now = self.now()
        frames = {tf: closed_bars(self.client, symbol, tf, n, now) for tf, n in ANALYSIS_TIMEFRAMES}
        view = market_view(symbol, frames, tick.bid, tick.ask, spec.point, spec.digits, now,
                           self.risk_cfg.symbol(symbol).max_spread_points, spec.is_crypto)
        source = self._news_source
        view["events"] = ([event_dict(e) for e in source.upcoming(now, 24, symbol_currencies(symbol))]
                          if source is not None and hasattr(source, "upcoming") else [])
        view["strategies"] = [self._strategy_view(name, cfg, symbol, spec, tick, now)[0]
                              for name, cfg in self.strat_cfgs.items()]
        view["mode"] = self.modes.mode.value
        m15 = frames.get("M15")
        view["chart"] = chart_from_bars(m15, "M15", last=120) if m15 is not None and len(m15) else None
        return view

    def _strategy_view(self, name: str, cfg: StrategyConfig, sym: str, spec, tick,
                       now: datetime) -> tuple[dict, Signal | None, pd.DataFrame | None]:
        """One strategy on one instrument now (enabled there or not): verdict, plan, signal."""
        strat = self.strategies[name]
        out: dict = {"strategy": name, "timeframe": cfg.timeframe,
                     "enabled": sym in cfg.symbols and self.bus.is_enabled(name, sym)}
        try:
            bars = closed_bars(self.client, sym, cfg.timeframe, strat.history_bars(cfg, sym), now)
            if len(bars) < 50:
                out["decision"] = "not enough history"
                return out, None, None
            signal = None
            if strat.wants(bars.index[-1].to_pydatetime(), cfg, sym):
                d = strat.evaluate(MarketData(sym, bars, tick, spec), cfg)
                out["decision"], signal = d.reason, d.signal
            else:
                out["decision"] = "outside its entry hours"
            if signal is not None:
                out["signal"] = {"side": signal.side.value, "entry": signal.entry, "sl": signal.sl, "tp": signal.tp,
                                 "rr": round(abs(signal.tp - signal.entry) / signal.risk_distance, 2)
                                 if signal.risk_distance else None, "reason": signal.reason}
            if hasattr(strat, "plan_levels"):
                lv = strat.plan_levels(bars, cfg, sym, spec)
                out["plan"] = lv["lines"]
                out["levels"] = {k: spec.round_price(v) for k, v in lv["levels"].items()}
            elif hasattr(strat, "active_zones"):
                zones = (self.plan_item(name, cfg, sym, bars) or {}).get("zones", [])[:3]
                out["plan"] = [f"{z['side'].upper()} zone {z['low']}-{z['high']}: entry ~{z['entry']} SL {z['sl']} "
                               f"TP {z['tp']} ({z['distance_atr']} ATR away)" for z in zones]
            return out, signal, bars
        except Exception as e:
            logger.error("analysis {} {} failed: {}", name, sym, e)
            out["decision"] = f"error: {e}"
            return out, None, None

    def execute_setup(self, symbol: str, strategy: str, actor: str) -> tuple[bool, str]:
        """EXECUTE_SETUP: re-run the strategy on the last closed candle; trade only if it still signals."""
        symbol = symbol.upper().replace("/", "").strip()
        if not self.client.connected:
            return False, "MT5 not connected"
        if not self.modes.places_orders:
            return False, f"mode is {self.modes.mode.value}: switch to Approve or Auto first"
        cfg = self.strat_cfgs.get(strategy)
        if cfg is None:
            return False, f"unknown strategy {strategy}"
        try:
            spec, tick = self.client.spec(symbol), self.client.tick(symbol)
        except Exception as e:
            return False, f"symbol {symbol} not available ({e})"
        view, signal, bars = self._strategy_view(strategy, cfg, symbol, spec, tick, self.now())
        if signal is None:
            return False, f"no {strategy} setup on {symbol} now: {view.get('decision')}"
        if not view["enabled"]:
            signal = replace(signal, reason=f"{signal.reason} [confirmed by the administrator; strategy not enabled "
                                            f"on {symbol}]")
        return self.take_signal(signal, actor, cfg, bars)

    def plan_item(self, name: str, cfg: StrategyConfig, sym: str, bars: pd.DataFrame) -> dict | None:
        """Fresh zones of a zone engine on one symbol with planned entry/SL/TP and size (all, nearest first)."""
        strat = self.strategies[name]
        if not hasattr(strat, "active_zones") or len(bars) < 50:
            return None
        spec, tick = self.client.spec(sym), self.client.tick(sym)
        x = strat.context(bars, strat.prepare(bars, cfg, sym))
        i = len(bars) - 1
        p = strat.params(cfg, sym)
        a = float(x["atr"][i])
        mid = (tick.bid + tick.ask) / 2
        acc = self.client.account
        risk_pct = self.risk_cfg.limits.risk_per_trade_pct or 0.0
        zones = []
        for z in strat.active_zones(x, i, sym, cfg):
            size = size_position(acc.equity if acc else 0.0, risk_pct, z["entry"], z["sl"], spec,
                                 min_lot_max_risk_pct=self.risk_cfg.min_lot_max_risk_pct)
            zones.append({**{k: spec.round_price(z[k]) for k in ("low", "high", "entry", "sl", "tp")},
                          "side": z["side"], "trend_ok": z["trend_ok"], "formed": z["formed"].isoformat(),
                          "valid_until": z["valid_until"].isoformat(), "lots": size.volume,
                          "risk": round(size.risk_amount, 2),
                          "distance_atr": round(abs(z["entry"] - mid) / a, 1) if a > 0 else None})
        zones.sort(key=lambda z: z["distance_atr"] if z["distance_atr"] is not None else 1e9)
        return {"symbol": sym, "strategy": name, "timeframe": cfg.timeframe, "bid": tick.bid, "ask": tick.ask,
                "atr": round(a, spec.digits), "session": f"{p.session.start_utc}-{p.session.end_utc} UTC",
                "confirm": p.confirm, "rr": p.exit.rr, "trend_filter": p.trend_filter, "zones": zones,
                "chart": chart_from_bars(bars, cfg.timeframe)}

    def levels_item(self, name: str, cfg: StrategyConfig, sym: str, bars: pd.DataFrame) -> dict | None:
        """Trade plan of a level-based engine (breakout, volume profile): what it waits for, with its levels."""
        strat = self.strategies[name]
        if not hasattr(strat, "plan_levels") or len(bars) < 50:
            return None
        spec, tick = self.client.spec(sym), self.client.tick(sym)
        lv = strat.plan_levels(bars, cfg, sym, spec)
        return {"kind": "levels", "symbol": sym, "strategy": name, "timeframe": cfg.timeframe, "bid": tick.bid,
                "ask": tick.ask, "lines": lv["lines"],
                "levels": {k: spec.round_price(v) for k, v in lv["levels"].items()},
                "last_decision": self._decisions.get(f"{name}:{sym}"), "chart": chart_from_bars(bars, cfg.timeframe)}

    def publish_plan(self, reason: str) -> list[dict]:
        """The trade plan of every enabled engine/symbol as one PLAN event (Telegram /plan, mode changes): fresh
        zones for zone engines, levels and triggers for the breakout and volume profile."""
        now = self.now()
        items = []
        for name, cfg in self.strat_cfgs.items():
            strat = self.strategies[name]
            if not (hasattr(strat, "active_zones") or hasattr(strat, "plan_levels")):
                continue
            for sym in cfg.symbols:
                if not self.bus.is_enabled(name, sym):
                    continue
                bars = closed_bars(self.client, sym, cfg.timeframe, strat.history_bars(cfg, sym), now)
                if hasattr(strat, "active_zones"):
                    item = self.plan_item(name, cfg, sym, bars)
                    if item is not None:
                        self._zones_seen[(name, sym)] = {_zone_key(z) for z in item["zones"]}
                else:
                    item = self.levels_item(name, cfg, sym, bars)
                if item is not None:
                    items.append(item)
        self.bus.publish_event(EventType.PLAN, {"reason": reason, "time": now.isoformat(), "items": items})
        return items

    def announce_new_zones(self, name: str, cfg: StrategyConfig, sym: str, bars: pd.DataFrame, now: datetime) -> None:
        """After a closed bar while trading: publish zones that were not there before ("new zone")."""
        try:
            item = self.plan_item(name, cfg, sym, bars)
        except Exception as e:
            logger.error("plan {} {} failed: {}", name, sym, e)
            return
        if item is None:
            return
        keys = {_zone_key(z) for z in item["zones"]}
        seen = self._zones_seen.get((name, sym))
        self._zones_seen[(name, sym)] = keys
        new = keys - seen if seen is not None else set()  # first look after start-up: remember, don't announce
        if new:
            item["zones"] = [z for z in item["zones"] if _zone_key(z) in new]
            self.bus.publish_event(EventType.PLAN, {"reason": "new zone", "time": now.isoformat(), "items": [item]})
