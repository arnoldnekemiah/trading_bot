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
from bot.domain import Signal, Timeframe
from bot.indicators import atr
from bot.instruments import NO_CRYPTO, is_crypto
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
        view["strategies"] = [self._strategy_view(name, cfg, symbol, spec, tick, now, store=True)[0]
                              for name, cfg in self.strat_cfgs.items()]
        view["mode"] = self.modes.mode.value
        m15 = frames.get("M15")
        view["chart"] = chart_from_bars(m15, "M15", last=120) if m15 is not None and len(m15) else None
        return view

    def _store_setup(self, signal: Signal, cfg: StrategyConfig, bars: pd.DataFrame, enabled: bool) -> dict:
        """Keep the setup an analysis found under its id (FR-55), so a later "Take" trades exactly this one: what
        is added to the analysis's signal. A pair this account never trades from a setup gets no id, only why."""
        if is_crypto(signal.symbol):
            return {"tradable": False, "not_tradable": NO_CRYPTO}
        ttl = self.risk_cfg.approval_timeout_seconds
        candle = bars.index[-1].to_pydatetime().isoformat()
        self.bus.put_setup(signal.id, {
            "setup_id": signal.id, "symbol": signal.symbol, "strategy": signal.strategy, "side": signal.side.value,
            "entry": signal.entry, "sl": signal.sl, "tp": signal.tp, "reason": signal.reason,
            "timeframe": cfg.timeframe, "candle_utc": candle, "config_version": cfg.version, "enabled": enabled,
            "session": self.session_start.isoformat()}, ttl)
        return {"tradable": True, "setup_id": signal.id, "expires_in": ttl, "candle_utc": candle}

    def _strategy_view(self, name: str, cfg: StrategyConfig, sym: str, spec, tick, now: datetime,
                       store: bool = False) -> tuple[dict, Signal | None, pd.DataFrame | None]:
        """One strategy on one instrument now (enabled there or not): verdict, plan, signal. `store`: an analysis
        keeps each signal it shows as a setup that can be taken by its id."""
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
                if store:
                    out["signal"].update(self._store_setup(signal, cfg, bars, out["enabled"]))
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

    def execute_setup(self, setup_id: str, actor: str) -> tuple[bool, str, dict]:
        """EXECUTE_SETUP {setup_id}: trade the setup an analysis showed, exactly that one (FR-55). It used to name
        only the symbol and strategy and re-run the rules at tap time, so a late tap could trade a different or
        even the opposite setup, and two taps could send two orders. Now the setup is claimed once by its id and
        traded only while it is still the same: the same bot session, the same config, the same newest candle,
        and the rules still signalling the same side. The stored entry, SL and TP are used; the full entry check
        and sizing run as for any order. `data.code` says which step answered."""
        def no(code: str, msg: str) -> tuple[bool, str, dict]:
            return False, msg, {"code": code, "setup_id": setup_id}

        if not setup_id:
            return no("legacy", "this Take request names no setup: run the analysis again and take it from there")
        if not self.client.connected:
            return no("not_connected", "MT5 not connected")
        if not self.modes.places_orders:  # before the claim: the setup stays valid for a tap after the mode change
            return no("mode", f"mode is {self.modes.mode.value}: switch to Approve or Auto first")
        p = self.bus.take_setup(setup_id)
        if p is None or p.get("session") != self.session_start.isoformat():
            return no("gone", "this setup has expired or was already taken: analyse again")
        symbol, strategy = str(p["symbol"]), str(p["strategy"])
        cfg = self.strat_cfgs.get(strategy)
        if cfg is None or cfg.version != p.get("config_version"):
            return no("config_changed", f"the {strategy} settings changed since the analysis: analyse again")
        try:
            spec, tick = self.client.spec(symbol), self.client.tick(symbol)
        except Exception as e:
            return no("unavailable", f"symbol {symbol} not available ({e})")
        view, signal, bars = self._strategy_view(strategy, cfg, symbol, spec, tick, self.now())
        candle = bars.index[-1].to_pydatetime().isoformat() if bars is not None and len(bars) else None
        if candle != p.get("candle_utc"):
            return no("stale_candle", f"a new {cfg.timeframe} candle closed since the analysis: analyse again")
        if signal is None or signal.side.value != p.get("side"):
            return no("no_signal", f"no {strategy} {p.get('side')} setup on {symbol} any more: "
                                   f"{view.get('decision')}")
        claim = f"{strategy}:{symbol}:{candle}"
        if not self.bus.claim_setup_candle(claim, 2 * Timeframe(cfg.timeframe).seconds):
            return no("taken", "this candle's setup was already taken")
        reason = signal.reason if view["enabled"] else \
            f"{signal.reason} [confirmed by the administrator; strategy not enabled on {symbol}]"
        shown = replace(signal, id=setup_id, entry=float(p["entry"]), sl=float(p["sl"]), tp=float(p["tp"]),
                        reason=reason)
        ok, msg = self.take_signal(shown, actor, cfg, bars)
        row = self.repo.get_signal(setup_id)
        status = row.status if row is not None else ""
        if not ok and status != "failed":  # refused before anything was sent: a fresh analysis may try again
            self.bus.release_setup_candle(claim)
        code = "sent" if ok else "failed" if status in ("failed", "unknown") else "blocked"
        return ok, msg, {"code": code, "setup_id": setup_id, "signal_id": setup_id}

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
