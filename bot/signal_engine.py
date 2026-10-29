"""Central signal engine (multi-account, `ROLE=signal`).

Runs the enabled strategies on the owner's data terminal and publishes every signal once, to the global feed
(`signals:published`, read by every account's executor) and to `published_signals` in Postgres. Its mode is an
on/off switch for publishing: Off publishes nothing, Watch publishes. It never places, modifies or closes orders,
and it never touches per-account data: no reconciliation, paper trades, limits, approvals or equity snapshots
(its repo sees all accounts, so those steps would act on other accounts' rows).
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
from loguru import logger

from bot.bus import Command, CommandType, EventType
from bot.config import StrategyConfig
from bot.domain import Mode, Signal
from bot.engine import Engine
from bot.feed import signal_payload
from bot.reporting.charts import chart_from_bars

NO_ORDERS = (CommandType.CLOSE_ALL, CommandType.APPROVE, CommandType.REJECT, CommandType.MANUAL_TRADE,
             CommandType.EXECUTE_SETUP, CommandType.AI_TRADE, CommandType.AI_AUTO, CommandType.AI_PAPER)


class SignalEngine(Engine):
    def step(self) -> None:
        self.process_commands()
        self.heartbeat()
        if not self.check_connection():
            self.publish_state()
            return
        self.refresh_news()
        now = self.now()
        self.check_spreads(now)
        self.run_strategies(now)
        self.publish_state()

    # ------------------------------------------------------------------ publishing instead of trading

    def handle_signal(self, signal: Signal, cfg: StrategyConfig | None = None,
                      bars: pd.DataFrame | None = None) -> None:
        try:
            signal.validate()
        except ValueError as e:
            self._error("signal_engine", f"invalid signal from {signal.strategy} {signal.symbol}: {e}")
            return
        self.repo.add_published_signal(signal)
        entry_id = self.bus.publish_signal(signal_payload(signal))
        chart = chart_from_bars(bars, cfg.timeframe if cfg else signal.timeframe) if bars is not None and len(bars) \
            else None
        logger.info("published {} {} {} {} @ {} sl {} tp {} ({})", signal.id, signal.strategy, signal.symbol,
                    signal.side.value, signal.entry, signal.sl, signal.tp, entry_id)
        self.bus.publish_event(EventType.SIGNAL, {
            "signal_id": signal.id, "symbol": signal.symbol, "side": signal.side.value, "entry": signal.entry,
            "sl": signal.sl, "tp": signal.tp, "reason": signal.reason, "mode": self.modes.mode.value,
            "strategy": signal.strategy, "published": True, "chart": chart})

    # ------------------------------------------------------------------ per-account steps: never here

    def _on_connected(self, title: str = "MT5 reconnected (mode Off)") -> None:
        acc = self.client.account
        self._login = acc.login if acc else None
        self.bus.publish_event(EventType.ALERT, {"title": title.replace("Bot", "Signal engine"),
                                                 "message": f"data terminal {self._login} connected"})
        for sym in self.enabled_symbols():
            for name, cfg in self.strat_cfgs.items():
                if sym in cfg.symbols:
                    self.candles.new_closed(self.client, sym, cfg.timeframe, self.now(), name)  # baseline
        self._recheck_preconditions("reconnect")

    def paper_resume(self) -> None:
        pass

    def end_session(self):
        return None

    def _mode_precondition(self, to: Mode) -> str | None:
        if not self.client.connected:
            return "MT5 is not connected"
        if to in (Mode.APPROVE, Mode.AUTO):
            return "the signal engine never trades: Watch publishes signals, Off stops publishing"
        return None

    def _dispatch(self, cmd: Command) -> tuple[bool, str]:
        if cmd.type in NO_ORDERS:
            return False, "the signal engine places no orders; send this to an account"
        if cmd.type is CommandType.STOP:
            self.modes.request(Mode.OFF, cmd.actor, cmd.source, cmd.args.get("reason") or "stop")
            return True, "signal engine stopped publishing"
        return super()._dispatch(cmd)

    def publish_state(self, force: bool = False) -> None:
        w = self.wall()
        if not force and w - self.t.state < 1.0:
            return
        self.t.state = w
        state: dict = {"ts": w, "role": "signal", "mode": self.modes.mode.value, "connected": self.client.connected,
                       "bridge": self.client.adapter.name, "switches": self.bus.switches(),
                       "configs": {**{n: c.version for n, c in self.strat_cfgs.items()}, "risk": self.risk_cfg.version},
                       "decisions": dict(self._decisions), "calendar": self.calendar_events(),
                       "news_guard": self.risk_cfg.news.model_dump(), "watchlist": self._watchlist()}
        if self.client.connected:
            try:
                now: datetime = self.now()
                state.update({"server_time": now.isoformat(),
                              "quotes": {s: self._quote(s) for s in self.enabled_symbols()}})
            except Exception as e:
                state["state_error"] = str(e)
        try:
            self.bus.write_state(state)
            self.bus.publish_event(EventType.STATE, {"mode": state["mode"], "connected": state["connected"]})
        except Exception as e:
            logger.error("publish state failed: {}", e)
