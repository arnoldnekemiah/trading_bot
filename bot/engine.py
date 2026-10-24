"""The execution bot (PRD Phase 6). One loop, one MT5 owner, boots in Off.

Each step: handle owner commands -> heartbeat -> connection/limit/spread checks (auto fall-back to Off) ->
strategies on newly closed candles -> paper trades -> position management + time exits -> reconcile ->
expire approvals -> equity snapshot -> publish state.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
from loguru import logger

from bot import retcodes as rc
from bot.adapters.base import AdapterError
from bot.bus import Ack, Bus, Command, CommandType, EventType
from bot.config import (
    PARAMS_BY_STRATEGY,
    RiskConfig,
    Settings,
    StrategyConfig,
    ZoneParams,
    load_risk_config,
    load_strategy_config,
    validate_config,
)
from bot.domain import Mode, Position, Side, Signal
from bot.feed import SignalFeed
from bot.indicators import atr
from bot.market import CandleTracker, closed_bars
from bot.modes import ModeController
from bot.mt5_client import MT5Client
from bot.orders import OrderManager, managed_sl, signal_id_from_comment
from bot.paper import PaperTracker
from bot.reconciler import Reconciler
from bot.reporting.charts import chart_from_bars
from bot.risk import (
    AccountState,
    NewsCalendar,
    Verdict,
    account_breach,
    check_entry,
    entry_guards,
    size_position,
    spread_points,
)
from bot.strategies import STRATEGIES, MarketData, Strategy

# Owner-triggered test trade (Telegram /trade): a Signal like any other, so it passes the same risk checks, sizing,
# SL/TP rules, approval flow, journal, Telegram messages and reconciliation as a strategy signal.
MANUAL_STRATEGY = "manual"
MANUAL_MAGIC = 260199
MANUAL_STOP_PCT = 0.25  # stop distance as % of price when the owner gives no points (clears spreads and noise)
MANUAL_HOLD_MINUTES = 30  # time exit, so a test never lingers


@dataclass
class Timers:
    heartbeat: float = 0.0
    health: float = 0.0
    reconnect: float = 0.0
    equity: float = 0.0
    state: float = 0.0
    account: float = 0.0


def _zone_key(z: dict) -> tuple:
    return z["side"], z["low"], z["high"]


class Engine:
    def __init__(self, settings: Settings, client: MT5Client, repo, bus: Bus, *, news: NewsCalendar | None = None,
                 strategies: dict[str, Strategy] | None = None, wall: Callable[[], float] = time.time,
                 order_sleep: Callable[[float], None] = time.sleep, feed: SignalFeed | None = None):
        self.settings, self.client, self.repo, self.bus = settings, client, repo, bus
        self.feed = feed  # executor: trade the central engine's published signals instead of running strategies
        self._news_source = news  # the active risk config decides whether it is used (news.enabled)
        self.news = news
        self.strategies = strategies or STRATEGIES
        self.wall = wall
        self.modes = ModeController(bus, repo, precondition=self._mode_precondition)
        self.orders = OrderManager(client, record=repo.add_order, sleep=order_sleep)
        self.paper = PaperTracker(client, repo, bus)
        self.candles = CandleTracker()
        self.t = Timers()
        self.risk_cfg: RiskConfig = load_risk_config(settings.config_dir)
        self.strat_cfgs: dict[str, StrategyConfig] = {}
        self.reconciler = Reconciler(client, repo, set())
        self._ps = None
        self._spread_breach: dict[str, float] = {}
        self._down_since: float | None = None  # wall time the MT5 link was first seen down (connection grace)
        self._day: object = None
        self._day_start_equity = 0.0
        self._peak_equity = 0.0
        self._login: int | None = None
        self._stop = False
        self.session_start = datetime.now(UTC)
        self._charts: dict[str, dict] = {}  # signal id -> setup chart for Telegram
        self._zones_seen: dict[tuple[str, str], set] = {}  # (strategy, symbol) -> fresh zones already announced
        self.last_report = None

    # ------------------------------------------------------------------ config

    def load_configs(self) -> None:
        """Active versions from the DB; seeded from repo YAML the first time (versioned, never overwritten)."""
        _, risk = self.repo.seed_config("risk", load_risk_config(self.settings.config_dir).model_dump())
        self.risk_cfg = self._account_risk(validate_config("risk", risk))  # type: ignore[arg-type]
        for name in self.strategies:
            _, data = self.repo.seed_config(name, load_strategy_config(name, self.settings.config_dir).model_dump())
            self.strat_cfgs[name] = validate_config(name, data)  # type: ignore[assignment]
        self.reconciler.magics = {c.magic for c in self.strat_cfgs.values()} | {MANUAL_MAGIC}
        self.news = self._news_source if self.risk_cfg.news.enabled else None  # the active (DB) risk config decides
        if hasattr(self.news, "use_feed"):
            self.news.use_feed = self.risk_cfg.news.feed
        self._peak_equity = 0.0  # re-read with the (possibly new) drawdown_peak_since on the next refresh
        for name, cfg in self.strat_cfgs.items():  # zone time exits must stay ahead of the broker rollover
            if PARAMS_BY_STRATEGY.get(name) is ZoneParams:
                for sym in cfg.symbols:
                    roll = cfg.params_for(sym).exit.rollover_utc
                    if roll != self.risk_cfg.rollover_utc:
                        self._error("config", f"{name} {sym}: exit.rollover_utc {roll} differs from the risk "
                                              f"config's rollover_utc {self.risk_cfg.rollover_utc}")

    def _account_risk(self, cfg: RiskConfig) -> RiskConfig:
        """An account's own risk per trade (set by its client), never above the active risk config's value, which
        is the ceiling the owner set. Accounts without one use the ceiling itself."""
        get = getattr(self.repo, "get_account", None)
        acct = get(self.settings.account_id) if get else None
        ceiling = cfg.limits.risk_per_trade_pct
        if acct is None or acct.risk_pct is None or ceiling is None:
            return cfg
        pct = min(float(acct.risk_pct), float(ceiling))
        return cfg.model_copy(update={"limits": cfg.limits.model_copy(update={"risk_per_trade_pct": pct})})

    @property
    def magics(self) -> dict[int, str]:
        return {**{c.magic: n for n, c in self.strat_cfgs.items()}, MANUAL_MAGIC: MANUAL_STRATEGY}

    def _magic_for(self, strategy: str) -> int:
        cfg = self.strat_cfgs.get(strategy)
        return cfg.magic if cfg is not None else MANUAL_MAGIC

    def enabled_symbols(self) -> list[str]:
        out = []
        for name, cfg in self.strat_cfgs.items():
            out += [s for s in cfg.symbols if self.bus.is_enabled(name, s)]
        return sorted(set(out))

    # ------------------------------------------------------------------ lifecycle

    def boot(self, connect_attempts: int | None = None) -> None:
        self.modes.boot()  # Off before anything else
        for sid in self.bus.clear_approvals():
            self.repo.set_signal_status(sid, "expired", "bot restarted before an answer")
        self.load_configs()
        self._ps = self.bus.subscribe_commands()
        if self.feed is not None:
            self.feed.start()
        if self.client.connect(attempts=connect_attempts):
            self._on_connected("Bot started (mode Off)")
        self.paper_resume()
        self.heartbeat(force=True)
        self.publish_state(force=True)

    def _on_connected(self, title: str = "MT5 reconnected (mode Off)") -> None:
        acc = self.client.account
        self._login = acc.login if acc else None
        self.refresh_account(self.now())  # day-start equity for the daily loss limit
        self.t.equity = 0.0
        self.equity_snapshot()
        report = self.reconciler.run(self.now())
        self.last_report = report
        msg = f"boot reconcile: {report.summary()}"
        logger.info(msg)
        self.repo.audit("system", "bot", "reconcile_boot", {
            "summary": report.summary(), "closed": report.closed,
            "unexplained": [p.ticket for p in report.unexplained], "manual": [p.ticket for p in report.manual]})
        self.bus.publish_event(EventType.ALERT, {"title": title, "message": msg})
        for sym in self.enabled_symbols():
            for cfg in self.strat_cfgs.values():
                if sym in cfg.symbols:
                    self.candles.new_closed(self.client, sym, cfg.timeframe, self.now())  # baseline
        self._recheck_preconditions("reconnect")

    def paper_resume(self) -> None:
        n = len(self.repo.open_trades("paper"))
        if n:
            logger.info("resuming {} open paper trade(s)", n)

    def stop(self) -> None:
        self._stop = True

    def run_forever(self) -> None:
        import signal as sig

        sig.signal(sig.SIGTERM, lambda *_: self.stop())
        sig.signal(sig.SIGINT, lambda *_: self.stop())
        self.boot(connect_attempts=1)  # keep heartbeating while MT5 is down; the loop retries every 10 s
        while not self._stop:
            started = time.monotonic()
            self._safe_step()
            time.sleep(max(0.0, self.settings.loop_interval_s - (time.monotonic() - started)))
        self.modes.force_off("bot shutting down", source="bot")
        self.client.shutdown()
        self.end_session()
        logger.info("bot stopped")

    def _safe_step(self) -> None:
        try:
            self.step()
        except AdapterError as e:  # an MT5 call failed mid-step: the client is disconnected now; the grace decides
            logger.warning("step interrupted by an MT5 error: {}", e)
            self._error("mt5", str(e))
        except Exception as e:  # never die silently with trading on
            logger.exception("step failed: {}", e)
            self._error("engine", str(e))
            self.modes.force_off(f"engine error: {e}")

    def end_session(self) -> Path | None:
        """After every bot run: write the session's performance PDF and announce it (Telegram sends it too)."""
        start, end = self.session_start, datetime.now(UTC)
        path = None
        try:
            from bot.reporting.live import period_report

            active = ", ".join(f"{n} {c.symbols}" for n, c in self.strat_cfgs.items() if c.symbols) or "none enabled"
            pdf = period_report(self.repo, start, end, "Bot session report",
                                notes=[f"Session {start:%Y-%m-%d %H:%M} -> {end:%Y-%m-%d %H:%M} UTC",
                                       f"Strategies: {active}"])
            folder = self.settings.reports_dir / "sessions"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"session_{start:%Y%m%d_%H%M}_{end:%H%M}.pdf"
            path.write_bytes(pdf)
            logger.info("session report written to {}", path)
        except Exception as e:
            logger.error("session report failed: {}", e)
        try:
            self.bus.publish_event(EventType.SESSION_ENDED, {"start": start.isoformat(), "end": end.isoformat(),
                                                             "report": str(path) if path else None})
        except Exception as e:
            logger.error("could not announce session end: {}", e)
        return path

    def now(self) -> datetime:
        """Market time (UTC). The mock replays faster than wall time, so never use the wall clock for bars."""
        try:
            return self.client.server_time() if self.client.connected else datetime.now(UTC)
        except Exception:
            return datetime.now(UTC)

    # ------------------------------------------------------------------ the loop

    def step(self) -> None:
        self.process_commands()
        self.heartbeat()
        if not self.check_connection():
            self.publish_state()
            return
        self.refresh_news()
        now = self.now()
        self.refresh_account(now)
        self.check_limits()
        self.check_spreads(now)
        self.collect_signals(now)
        self.paper.update(now)
        self.manage_positions(now)
        self.reconcile(now)
        self.expire_approvals()
        self.equity_snapshot()
        self.publish_state()

    # ------------------------------------------------------------------ heartbeat / health

    def heartbeat(self, force: bool = False) -> None:
        w = self.wall()
        if not force and w - self.t.heartbeat < self.settings.heartbeat_interval_s:
            return
        self.t.heartbeat = w
        try:
            self.bus.beat(pid=os.getpid(), mode=self.modes.mode.value, connected=self.client.connected,
                          bridge=self.client.adapter.name)
        except Exception as e:
            logger.error("heartbeat to redis failed: {}", e)
            self.modes.force_off("heartbeat to redis failed")
        if not self.repo.ping():
            self.modes.force_off("database unavailable (heartbeat)")

    def check_connection(self) -> bool:
        """Health-check the MT5 link. A lost link keeps the owner's mode for `connection_grace_seconds` (no
        orders can be sent meanwhile; broker-side SL/TP protect open positions), then falls back to Off."""
        w = self.wall()
        if self.client.connected and w - self.t.health >= 5:
            self.t.health = w
            self.client.healthy()
        if self.client.connected:
            self._down_since = None
            return True
        grace = self.risk_cfg.connection_grace_seconds
        if self._down_since is None:
            self._down_since = w
            if self.modes.trading and grace:
                logger.warning("MT5 link lost; keeping mode {} for up to {} s", self.modes.mode.value, grace)
        if self.modes.trading and w - self._down_since >= grace:
            self.modes.force_off("MT5 connection or login lost" + (f" for more than {grace} s" if grace else ""))
        if w - self.t.reconnect >= 10:
            self.t.reconnect = w
            if self.client.connect(attempts=1):
                self._down_since = None
                self._on_connected(f"MT5 reconnected (mode {self.modes.mode.value})")
                return True
        return False

    def refresh_news(self) -> None:
        """Fetch the calendar between candles (throttled inside), not at the moment a signal needs it."""
        refresh = getattr(self.news, "refresh", None)
        if refresh is None:
            return
        try:
            refresh()
        except Exception as e:
            logger.warning("news refresh failed: {}", e)

    def refresh_account(self, now: datetime) -> None:
        acc = self.client.account_info()
        if self._login is not None and acc.login != self._login:
            self.modes.force_off(f"account changed from {self._login} to {acc.login}")
            self._login = acc.login
        day = now.date()
        if day != self._day:
            self._day = day
            start = datetime(day.year, day.month, day.day, tzinfo=UTC)
            self._day_start_equity = self.repo.first_equity_since(start) or acc.equity
        since = self.risk_cfg.drawdown_peak_since_dt
        self._peak_equity = max(self._peak_equity, self.repo.peak_equity(since) or 0.0, acc.equity)

    def account_state(self, now: datetime) -> AccountState:
        acc = self.client.account
        positions = self.client.positions(set(self.magics))
        by_sym: dict[str, int] = {}
        for p in positions:
            by_sym[p.symbol] = by_sym.get(p.symbol, 0) + 1
        start = datetime(now.year, now.month, now.day, tzinfo=UTC)
        today = {s: self.repo.count_trades_since(s, start, ("live",)) for s in self.enabled_symbols()}
        return AccountState(equity=acc.equity, day_start_equity=self._day_start_equity or acc.equity,
                            peak_equity=self._peak_equity or acc.equity, open_total=len(positions),
                            open_by_symbol=by_sym, trades_today=today)

    def check_limits(self) -> None:
        if not self.modes.places_orders:
            return
        breach = account_breach(self.account_state(self.now()), self.risk_cfg)
        if breach:
            self.modes.force_off(breach)

    def check_spreads(self, now: datetime) -> None:
        """Spread above the symbol max for longer than spread_breach_seconds while it matters -> Off."""
        if not self.modes.places_orders:
            self._spread_breach.clear()
            return
        open_syms = {p.symbol for p in self.client.positions(set(self.magics))}
        for name, cfg in self.strat_cfgs.items():
            for sym in cfg.symbols:
                max_pts = self.risk_cfg.symbol(sym).max_spread_points
                relevant = sym in open_syms or self.strategies[name].wants(now - timedelta(minutes=5), cfg, sym)
                if max_pts is None or not relevant:
                    self._spread_breach.pop(sym, None)
                    continue
                spr = spread_points(self.client.tick(sym), self.client.spec(sym))
                if spr <= max_pts:
                    self._spread_breach.pop(sym, None)
                    continue
                since = self._spread_breach.setdefault(sym, self.wall())
                if self.wall() - since >= self.risk_cfg.spread_breach_seconds:
                    self.modes.force_off(f"{sym} spread {spr:g} > {max_pts:g} pts for "
                                         f"{self.risk_cfg.spread_breach_seconds}s")
                    self._spread_breach.clear()

    # ------------------------------------------------------------------ strategies

    def collect_signals(self, now: datetime) -> None:
        """Signals from the local strategies (single-owner bot) or the central feed (executor)."""
        if self.feed is None:
            self.run_strategies(now)
            return
        try:
            signals = self.feed.poll(now)  # read even in Off: the cursor advances, nothing old is replayed later
        except Exception as e:
            logger.error("signal feed read failed: {}", e)
            return
        for sig in signals:
            if not self.modes.trading:
                continue
            if not self.bus.is_enabled(sig.strategy, sig.symbol):
                logger.info("published signal {} {} {} skipped: switched off for this account", sig.published_id,
                            sig.strategy, sig.symbol)
                continue
            self.handle_signal(sig, self.strat_cfgs.get(sig.strategy))

    def run_strategies(self, now: datetime) -> None:
        for name, cfg in self.strat_cfgs.items():
            strat = self.strategies[name]
            for sym in cfg.symbols:
                bar_open = self.candles.new_closed(self.client, sym, cfg.timeframe, now)
                if bar_open is None or not self.modes.trading or not self.bus.is_enabled(name, sym):
                    continue
                zones = hasattr(strat, "active_zones")
                wants = strat.wants(bar_open, cfg, sym)
                if not wants and not zones:
                    continue
                bars = closed_bars(self.client, sym, cfg.timeframe, strat.history_bars(cfg, sym), now)
                if zones:  # zones form at any hour; they are traded inside the session
                    self.announce_new_zones(name, cfg, sym, bars, now)
                if not wants:
                    continue
                tick = self.client.tick(sym)
                decision = strat.evaluate(MarketData(sym, bars, tick, self.client.spec(sym)), cfg)
                logger.debug("{} {} {}: {}", name, sym, bar_open, decision.reason)
                if decision.signal is not None:
                    self.handle_signal(decision.signal, cfg, bars)

    def handle_signal(self, signal: Signal, cfg: StrategyConfig | None = None,
                      bars: pd.DataFrame | None = None) -> None:
        mode = self.modes.mode
        now = self.now()
        spec, tick = self.client.spec(signal.symbol), self.client.tick(signal.symbol)
        self.repo.add_signal(signal, mode.value, "new")
        chart = chart_from_bars(bars, cfg.timeframe if cfg else signal.timeframe) if bars is not None and len(bars) \
            else None
        if chart is not None:  # shown with the approval request and the "trade opened" message
            self._charts[signal.id] = chart
            while len(self._charts) > 50:
                self._charts.pop(next(iter(self._charts)))
        event = {"signal_id": signal.id, "symbol": signal.symbol, "side": signal.side.value, "entry": signal.entry,
                 "sl": signal.sl, "tp": signal.tp, "reason": signal.reason, "mode": mode.value,
                 "strategy": signal.strategy}
        self.bus.publish_event(EventType.SIGNAL, event)

        if mode is Mode.WATCH:
            start = datetime(now.year, now.month, now.day, tzinfo=UTC)
            guard = entry_guards(signal, spec, tick, self.risk_cfg, now, self.news,
                                 self.repo.count_trades_since(signal.symbol, start, ("paper",)), strict=False)
            if guard:
                logger.info("signal {} {} {} {} not papered: {}", signal.id, signal.strategy, signal.symbol,
                            signal.side.value, guard)
                self.repo.set_signal_status(signal.id, "blocked", guard)
                return
            self.paper.open(signal, tick, spread_points(tick, spec), risk_version=self.risk_cfg.version)
            self.repo.set_signal_status(signal.id, "paper")
            return

        decision = check_entry(signal, spec, tick, self.risk_cfg, self.account_state(now), now, self.news,
                               self._loss_per_lot(signal))
        if decision.verdict is Verdict.FORCE_OFF:
            self._signal_blocked(signal, event, decision.reason)
            self.modes.force_off(decision.reason)
            return
        if not decision.allowed:
            self._signal_blocked(signal, event, decision.reason)
            return

        if mode is Mode.APPROVE:
            if any(a.get("symbol") == signal.symbol for a in self.bus.pending_approvals()):
                self._signal_blocked(signal, event, "an approval for this symbol is already pending")
                return
            ttl = self.risk_cfg.approval_timeout_seconds
            self.bus.put_approval(signal.id, {**event, "volume": decision.volume, "risk": decision.reason,
                                              "strategy": signal.strategy, "expires_in": ttl}, ttl)
            self.repo.set_signal_status(signal.id, "pending", decision.reason)
            self.bus.publish_event(EventType.APPROVAL_REQUEST, {**event, "volume": decision.volume,
                                                                "risk": decision.reason, "expires_in": ttl,
                                                                "chart": chart})
            return
        self.execute(signal, decision.volume, self._magic_for(signal.strategy), actor="bot")

    # ------------------------------------------------------------------ owner-triggered test trade

    def manual_signal(self, symbol: str, side: Side, stop_points: float | None, actor: str) -> Signal:
        """A minimum-fuss signal at the current price: stop `stop_points` away, else max(300 points,
        2 x stops_level + 50, 3 x spread, MANUAL_STOP_PCT of price); target 1R; time exit MANUAL_HOLD_MINUTES."""
        spec, tick = self.client.spec(symbol), self.client.tick(symbol)
        entry = tick.price_for(side)
        spread_pts = (tick.ask - tick.bid) / spec.point
        pts = stop_points or max(300, spec.stops_level * 2 + 50, math.ceil(3 * spread_pts),
                                 math.ceil(entry * MANUAL_STOP_PCT / 100 / spec.point))
        dist = pts * spec.point
        now = self.now()
        sl, tp = spec.round_price(entry - side.sign * dist), spec.round_price(entry + side.sign * dist)
        why = f"manual test trade by {actor}: {pts:g}-point stop, 1R target, {MANUAL_HOLD_MINUTES} min time exit"
        return Signal(MANUAL_STRATEGY, symbol, side, spec.round_price(entry), sl, tp, why, now,
                      now + timedelta(minutes=MANUAL_HOLD_MINUTES), 0, created_at=tick.time)

    def manual_trade(self, symbol: str, side: str, stop_points: float | None, actor: str) -> tuple[bool, str]:
        """Telegram /trade: one test trade through the normal pipeline. Approve mode asks Yes/No, Auto sends it;
        Off and Watch refuse (the owner's mode decides whether orders may be placed at all)."""
        if not self.client.connected:
            return False, "MT5 not connected"
        if not self.modes.places_orders:
            return False, f"mode is {self.modes.mode.value}: switch to Approve (asks Yes/No) or Auto first"
        symbol = symbol.upper()
        try:
            sig = self.manual_signal(symbol, Side(side.lower()), stop_points, actor)
        except (ValueError, KeyError, AdapterError) as e:
            return False, f"cannot build a {side} on {symbol}: {e}"
        self.handle_signal(sig)
        row = self.repo.get_signal(sig.id)
        status, why = (row.status, row.status_reason or "") if row else ("?", "")
        head = f"{sig.side.value.upper()} {symbol} @ {sig.entry} sl {sig.sl} tp {sig.tp}: {status}"
        if status == "pending":
            return True, head + " (answer the Yes/No message)"
        if status == "filled":
            return True, head + f" ({why}); it closes at SL, TP or after {MANUAL_HOLD_MINUTES} min"
        return False, head + (f" ({why})" if why else "")

    def _signal_blocked(self, signal: Signal, event: dict, reason: str) -> None:
        """A signal the bot refused in Approve/Auto: DB status, WARNING log and an event the owner can see."""
        logger.warning("signal {} {} {} {} blocked in {}: {}", signal.id, signal.strategy, signal.symbol,
                       signal.side.value, self.modes.mode.value, reason)
        self.repo.set_signal_status(signal.id, "blocked", reason)
        self.bus.publish_event(EventType.SIGNAL_BLOCKED, {**event, "reason": reason})

    # ------------------------------------------------------------------ trade plan (zones being watched)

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
            size = size_position(acc.equity if acc else 0.0, risk_pct, z["entry"], z["sl"], spec)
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

    def publish_plan(self, reason: str) -> list[dict]:
        """The trade plan of every enabled zone engine/symbol as one PLAN event (Telegram /plan, mode changes)."""
        now = self.now()
        items = []
        for name, cfg in self.strat_cfgs.items():
            strat = self.strategies[name]
            if not hasattr(strat, "active_zones"):
                continue
            for sym in cfg.symbols:
                if not self.bus.is_enabled(name, sym):
                    continue
                bars = closed_bars(self.client, sym, cfg.timeframe, strat.history_bars(cfg, sym), now)
                item = self.plan_item(name, cfg, sym, bars)
                if item is not None:
                    items.append(item)
                    self._zones_seen[(name, sym)] = {_zone_key(z) for z in item["zones"]}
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

    def _loss_per_lot(self, signal: Signal) -> float | None:
        try:
            return self.client.loss_per_lot(signal.symbol, signal.side.value, signal.entry, signal.sl)
        except Exception:
            return None

    def execute(self, signal: Signal, volume: float, magic: int, actor: str) -> bool:
        if not self.modes.places_orders:
            self.repo.set_signal_status(signal.id, "blocked", f"mode is {self.modes.mode.value}")
            return False
        out = self.orders.open(signal, volume, magic)
        if not out.ok:
            logger.warning("signal {} {} {} {}: order failed: {}", signal.id, signal.strategy, signal.symbol,
                           signal.side.value, out.message)
            self.repo.set_signal_status(signal.id, "failed", out.message)
            self._error("orders", f"open {signal.symbol} failed: {out.message}", {"signal_id": signal.id})
            if out.needs_owner:
                self.modes.force_off(f"terminal refuses trading ({rc.name(out.retcode)}): enable Algo Trading")
            return False
        spec = self.client.spec(signal.symbol)
        tick = self.client.tick(signal.symbol)
        slippage = round((out.price - signal.entry) * signal.side.sign / spec.point, 1)
        trade_id = self.repo.open_trade(
            kind="live", signal_id=signal.id, strategy=signal.strategy, config_version=signal.config_version,
            risk_config_version=self.risk_cfg.version,
            symbol=signal.symbol, side=signal.side.value, magic=magic, position_ticket=out.ticket, volume=out.volume,
            open_time=self.now(), open_price=out.price, requested_price=signal.entry, sl=spec.round_price(signal.sl),
            tp=spec.round_price(signal.tp), initial_sl=spec.round_price(signal.sl), expires_at=signal.expires_at,
            spread_at_entry=spread_points(tick, spec), slippage_points=slippage)
        self.repo.set_signal_status(signal.id, "filled", f"ticket {out.ticket}", decided_by=actor)
        self.bus.publish_event(EventType.TRADE_OPENED, {
            "trade_id": trade_id, "signal_id": signal.id, "symbol": signal.symbol, "side": signal.side.value,
            "volume": out.volume, "price": out.price, "sl": signal.sl, "tp": signal.tp, "ticket": out.ticket,
            "strategy": signal.strategy, "reason": signal.reason, "by": actor,
            "chart": self._charts.pop(signal.id, None)})
        return True

    # ------------------------------------------------------------------ positions

    def manage_positions(self, now: datetime) -> None:
        trades = {t.position_ticket: t for t in self.repo.open_trades("live")}
        for p in self.client.positions(set(self.magics)):
            t = trades.get(p.ticket)
            if t is None:
                continue
            if t.expires_at is not None and now >= t.expires_at:
                self.close_position(p, "time")
                continue
            cfg = self.strat_cfgs.get(self.magics.get(p.magic, ""))
            if cfg is None:
                continue
            mgmt = getattr(cfg.params_for(p.symbol), "management", None)  # zone/breakout engines have none
            if mgmt is None or (mgmt.breakeven_at_r is None and mgmt.trail_atr_mult is None):
                continue
            trail = None
            if mgmt.trail_atr_mult is not None:
                bars = closed_bars(self.client, p.symbol, cfg.timeframe, 50, now)
                trail = float(atr(bars).iloc[-1]) * mgmt.trail_atr_mult if len(bars) > 20 else None
            tick = self.client.tick(p.symbol)
            new_sl = managed_sl(p.side, p.price_open, t.initial_sl, p.sl, tick.price_for(p.side, closing=True),
                                mgmt.breakeven_at_r, trail)
            if new_sl is not None:
                out = self.orders.modify(p, new_sl, p.tp, t.signal_id)
                if out.ok:
                    self.repo.update_trade(t.id, sl=self.client.spec(p.symbol).round_price(new_sl))

    def close_position(self, p: Position, reason: str) -> bool:
        out = self.orders.close(p, signal_id_from_comment(p.comment))
        if out.ok:
            self.reconciler.pending_reasons[p.ticket] = reason
        else:
            self._error("orders", f"close {p.ticket} failed: {out.message}")
        return out.ok

    def close_all(self, reason: str) -> tuple[int, int]:
        positions = self.client.positions(set(self.magics))
        ok = sum(self.close_position(p, reason) for p in positions)
        self.reconcile(self.now())
        return ok, len(positions)

    def reconcile(self, now: datetime) -> None:
        rep = self.reconciler.run(now)
        self.last_report = rep
        for info in rep.closed:
            self.bus.publish_event(EventType.TRADE_CLOSED, info)
            if info.get("signal_id"):
                self.repo.set_signal_status(info["signal_id"], "filled", f"closed: {info['close_reason']}")
        if rep.unexplained:
            tickets = [p.ticket for p in rep.unexplained]
            self._error("reconciler", f"unexplained positions {tickets}")
            self.modes.force_off(f"reconciler found positions it cannot explain: {tickets}")

    # ------------------------------------------------------------------ approvals

    def expire_approvals(self) -> None:
        for sid in self.bus.expired_approval_ids():
            self.repo.set_signal_status(sid, "expired", "no answer before the approval timeout")
            self.bus.publish_event(EventType.APPROVAL_RESOLVED, {"signal_id": sid, "result": "expired"})

    def approve(self, signal_id: str, actor: str) -> tuple[bool, str]:
        if not self.client.connected:
            return False, "MT5 not connected; try again when the link is back"
        pending = self.bus.take_approval(signal_id)
        if pending is None:
            return False, "approval expired or already handled"
        row = self.repo.get_signal(signal_id)
        if row is None:
            return False, "unknown signal"
        if self.modes.mode is not Mode.APPROVE:
            self.repo.set_signal_status(signal_id, "rejected", f"mode changed to {self.modes.mode.value}")
            return False, f"mode is {self.modes.mode.value}, not approve"
        signal = Signal(strategy=row.strategy, symbol=row.symbol, side=Side(row.side), entry=row.entry, sl=row.sl,
                        tp=row.tp, reason=row.reason, bar_time=row.bar_time, expires_at=row.expires_at,
                        config_version=row.config_version, timeframe=row.timeframe, created_at=row.created_at,
                        id=row.id, published_id=row.published_id)
        # re-validate against the market NOW (price, spread, limits) before sending
        now = self.now()
        spec, tick = self.client.spec(signal.symbol), self.client.tick(signal.symbol)
        moved = abs(tick.price_for(signal.side) - signal.entry)
        drift_r = moved / signal.risk_distance if signal.risk_distance else 0.0
        pts = moved / spec.point
        cap = self.risk_cfg.max_entry_drift_points
        if drift_r > self.risk_cfg.max_entry_drift_r or (cap is not None and pts > cap):
            why = f"price moved {pts:.0f} pts ({drift_r:.2f} of the stop distance) since the signal"
            self.repo.set_signal_status(signal_id, "rejected", why)
            return False, why + "; not sent"
        # size and send at the price of NOW, with the signal's SL/TP: the risk is what the owner approved
        live = replace(signal, entry=spec.round_price(tick.price_for(signal.side)))
        try:
            live.validate()
        except ValueError as e:
            why = f"price crossed the stop or target since the signal ({e})"
            self.repo.set_signal_status(signal_id, "rejected", why)
            return False, why + "; not sent"
        decision = check_entry(live, spec, tick, self.risk_cfg, self.account_state(now), now, self.news,
                               self._loss_per_lot(live))
        if not decision.allowed:
            self.repo.set_signal_status(signal_id, "blocked", decision.reason)
            if decision.verdict is Verdict.FORCE_OFF:
                self.modes.force_off(decision.reason)
            return False, decision.reason
        self.repo.set_signal_status(signal_id, "approved", decided_by=actor)
        ok = self.execute(live, decision.volume, self._magic_for(signal.strategy), actor)
        self.bus.publish_event(EventType.APPROVAL_RESOLVED,
                               {"signal_id": signal_id, "result": "sent" if ok else "failed", "by": actor})
        return ok, "order sent" if ok else "order failed (see errors)"

    def reject(self, signal_id: str, actor: str) -> tuple[bool, str]:
        if self.bus.take_approval(signal_id) is None:
            return False, "approval expired or already handled"
        self.repo.set_signal_status(signal_id, "rejected", "rejected by owner", decided_by=actor)
        self.bus.publish_event(EventType.APPROVAL_RESOLVED, {"signal_id": signal_id, "result": "rejected", "by": actor})
        return True, "rejected"

    # ------------------------------------------------------------------ commands

    def process_commands(self) -> None:
        if self._ps is None:
            return
        try:
            commands = self.bus.poll_commands(self._ps)
        except Exception as e:
            logger.error("command poll failed: {}", e)
            self.modes.force_off("redis command channel failed")
            return
        for cmd in commands:
            self.handle_command(cmd)

    def handle_command(self, cmd: Command) -> Ack:
        try:
            self.repo.audit(cmd.actor, cmd.source, f"cmd:{cmd.type.value}", cmd.args)
        except Exception as e:
            logger.error("audit failed: {}", e)
        try:
            ok, msg = self._dispatch(cmd)
        except Exception as e:
            logger.exception("command {} failed", cmd.type)
            ok, msg = False, f"error: {e}"
        ack = Ack(cmd.id, ok, msg, {"mode": self.modes.mode.value})
        self.bus.ack(ack)
        self.publish_state(force=True)
        return ack

    def _dispatch(self, cmd: Command) -> tuple[bool, str]:
        a = cmd.args
        if cmd.type is CommandType.SET_MODE:
            ok, msg = self.modes.request(Mode(a["mode"]), cmd.actor, cmd.source, a.get("reason"))
            if ok and self.modes.trading and self.client.connected and self.feed is None:
                try:  # show the owner what the bot is now watching for
                    self.publish_plan("mode")
                except Exception as e:
                    logger.error("plan after mode change failed: {}", e)
            return ok, msg
        if cmd.type is CommandType.STOP:
            self.modes.request(Mode.OFF, cmd.actor, cmd.source, a.get("reason") or "stop")
            if a.get("close_positions"):
                ok, n = self.close_all("stop")
                return ok == n, f"stopped; closed {ok}/{n} position(s)"
            return True, "stopped; open positions left with their SL/TP"
        if cmd.type is CommandType.CLOSE_ALL:
            if not self.client.connected:
                return False, "MT5 not connected"
            ok, n = self.close_all("close_all")
            return ok == n, f"closed {ok}/{n} position(s)"
        if cmd.type is CommandType.APPROVE:
            return self.approve(a["signal_id"], cmd.actor)
        if cmd.type is CommandType.REJECT:
            return self.reject(a["signal_id"], cmd.actor)
        if cmd.type is CommandType.SET_SWITCH:
            self.bus.set_switch(a["strategy"], a.get("symbol"), bool(a["enabled"]))
            target = f"{a['strategy']}:{a['symbol']}" if a.get("symbol") else a["strategy"]
            msg = f"{target} {'on' if a['enabled'] else 'off'}"
            problem = self._recheck_preconditions("switch change")
            return True, msg + (f"; fell back to Off: {problem}" if problem else "")
        if cmd.type is CommandType.RELOAD_CONFIG:
            self.load_configs()
            msg = "configs reloaded: " + ", ".join(f"{n} v{c.version}" for n, c in self.strat_cfgs.items()) + \
                f", risk v{self.risk_cfg.version}"
            problem = self._recheck_preconditions("config reload")
            return True, msg + (f"; fell back to Off: {problem}" if problem else "")
        if cmd.type is CommandType.PLAN:
            if self.feed is not None:
                return False, "trade plans come from the signal engine"
            if not self.client.connected:
                return False, "MT5 not connected"
            items = self.publish_plan("requested")
            if not items:
                return True, "no zone engine (order block / supply-demand) is enabled"
            n = sum(len(i["zones"]) for i in items)
            return True, f"{n} fresh zone(s) on {len(items)} symbol(s); plan follows"
        if cmd.type is CommandType.MANUAL_TRADE:
            return self.manual_trade(str(a.get("symbol", "")), str(a.get("side", "")), a.get("stop_points"),
                                     cmd.actor)
        if cmd.type is CommandType.PING:
            return True, "pong"
        return False, f"unknown command {cmd.type}"

    def _recheck_preconditions(self, why: str) -> str | None:
        """After a switch, a config reload or a reconnect: a trading mode whose preconditions no longer hold
        (risk settings missing for an enabled symbol, Algo Trading off) falls back to Off with the reason,
        instead of every later signal being blocked silently."""
        if not self.modes.trading:
            return None
        problem = self._mode_precondition(self.modes.mode)
        if problem:
            logger.warning("mode {} no longer allowed after {}: {}", self.modes.mode.value, why, problem)
            self.modes.force_off(f"{problem} (after {why})")
        return problem

    def _mode_precondition(self, to: Mode) -> str | None:
        if not self.client.connected:
            return "MT5 is not connected"
        if to in (Mode.APPROVE, Mode.AUTO):
            missing = self.risk_cfg.missing(self.enabled_symbols())
            if missing:
                return "risk settings not set by the owner: " + ", ".join(missing)
            try:
                term = self.client.terminal_info()
                if not term.trade_allowed:
                    return "Algo Trading is disabled in the MT5 terminal"
            except Exception as e:
                return f"terminal check failed: {e}"
        return None

    # ------------------------------------------------------------------ snapshots / state

    def equity_snapshot(self) -> None:
        w = self.wall()
        if w - self.t.equity < 60:
            return
        self.t.equity = w
        acc = self.client.account
        if acc is None:
            return
        self.repo.add_equity(balance=acc.balance, equity=acc.equity, margin=acc.margin, free_margin=acc.margin_free,
                             open_positions=len(self.client.positions(set(self.magics))), mode=self.modes.mode.value)

    def publish_state(self, force: bool = False) -> None:
        w = self.wall()
        if not force and w - self.t.state < 1.0:
            return
        self.t.state = w
        state: dict = {"ts": w, "mode": self.modes.mode.value, "connected": self.client.connected,
                       "bridge": self.client.adapter.name, "switches": self.bus.switches(),
                       "configs": {**{n: c.version for n, c in self.strat_cfgs.items()}, "risk": self.risk_cfg.version},
                       "risk_missing": self.risk_cfg.missing(self.enabled_symbols()) if self.strat_cfgs else [],
                       "pending_approvals": len(self.bus.pending_approvals()),
                       "connection_lost_for_s": (round(w - self._down_since, 1) if self._down_since is not None
                                                 else None),
                       "connection_grace_s": self.risk_cfg.connection_grace_seconds}
        if self.client.connected and self.client.account is not None:
            try:
                now = self.now()
                acc = self.client.account
                positions = self.client.positions()
                st = self.account_state(now)
                lim = self.risk_cfg.limits
                state.update({
                    "server_time": now.isoformat(),
                    "broker_offset_s": getattr(self.client.adapter, "offset_s", 0),
                    "account": {"login": acc.login, "server": acc.server, "currency": acc.currency,
                                "balance": acc.balance, "equity": acc.equity, "margin_free": acc.margin_free,
                                "trade_mode": acc.trade_mode.value, "leverage": acc.leverage},
                    "positions": [{"ticket": p.ticket, "symbol": p.symbol, "side": p.side.value, "volume": p.volume,
                                   "price_open": p.price_open, "price_current": p.price_current, "sl": p.sl,
                                   "tp": p.tp, "profit": p.profit, "magic": p.magic, "ours": p.magic in self.magics,
                                   "time": p.time.isoformat()} for p in positions],
                    "today": {"day_start_equity": st.day_start_equity,
                              "pnl": round(acc.equity - st.day_start_equity, 2),
                              "daily_loss_pct": round(st.daily_loss_pct, 3), "drawdown_pct": round(st.drawdown_pct, 3),
                              "peak_equity": st.peak_equity, "trades_today": st.trades_today},
                    "risk_budget": {"daily_loss_used": (round(st.daily_loss_pct / lim.max_daily_loss_pct, 3)
                                                        if lim.max_daily_loss_pct else None),
                                    "drawdown_used": (round(st.drawdown_pct / lim.max_drawdown_pct, 3)
                                                      if lim.max_drawdown_pct else None),
                                    "open_trades": st.open_total, "max_open_trades": lim.max_open_trades_total},
                    "quotes": {s: self._quote(s) for s in self.enabled_symbols()},
                })
            except Exception as e:
                state["state_error"] = str(e)
        try:
            self.bus.write_state(state)
            self.bus.publish_event(EventType.STATE, {"mode": state["mode"], "connected": state["connected"]})
        except Exception as e:
            logger.error("publish state failed: {}", e)

    def _quote(self, sym: str) -> dict:
        t = self.client.tick(sym)
        return {"bid": t.bid, "ask": t.ask, "spread_pts": spread_points(t, self.client.spec(sym))}

    def _error(self, component: str, message: str, details: dict | None = None) -> None:
        try:
            self.repo.add_error(component, message, details)
            self.bus.publish_event(EventType.ERROR, {"component": component, "message": message})
        except Exception as e:
            logger.error("could not record error: {}", e)
