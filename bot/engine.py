"""The execution bot (PRD Phase 6). One loop, one MT5 owner, boots in Off.

Each step: handle owner commands -> heartbeat -> connection/limit/spread checks (auto fall-back to Off) ->
strategies on newly closed candles -> paper trades -> position management + time exits -> reconcile ->
expire approvals -> equity snapshot -> publish state.

The analysis and trade plans (bot/engine_analysis.py) and the AI chart ideas (bot/engine_ai.py) are mixins of the
same Engine: one object, one MT5 owner, split into files by subject.
"""

from __future__ import annotations

import math
import os
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

import pandas as pd
import redis
from loguru import logger
from sqlalchemy import exc as sa_exc

from bot import retcodes as rc
from bot.adapters.base import AdapterError, SymbolUnavailable
from bot.analysis import (
    AI_MAGIC,
    AI_RETIRED,
    AI_STRATEGY,
    ai_trading,
    forex_open,
)
from bot.bus import Ack, Bus, Command, CommandType, EventType
from bot.config import (
    RiskConfig,
    Settings,
    StrategyConfig,
    deep_merge,
    load_risk_config,
    load_strategy_config,
    uses_trade_exit,
    validate_config,
)
from bot.domain import AccountTradeMode, Mode, Position, Side, Signal, Timeframe
from bot.engine_ai import AiEntry, AiMixin
from bot.engine_analysis import AnalysisMixin
from bot.feed import SignalFeed
from bot.fills import TradeManager, profit_r
from bot.indicators import AtrAsOf, vol_ratio
from bot.instruments import NO_CRYPTO, ai_pairs, client_symbols, crypto_refused, is_crypto, without_crypto
from bot.market import CandleTracker, closed_bars
from bot.modes import ModeController
from bot.mt5_client import MT5Client
from bot.news import event_dict, feed_text, symbol_currencies
from bot.orders import OrderManager, signal_id_from_comment
from bot.paper import PaperTracker
from bot.reconciler import Reconciler
from bot.reporting.charts import chart_from_bars
from bot.risk import (
    SCALP_STRATEGIES,
    AccountState,
    BotResult,
    NewsCalendar,
    Verdict,
    account_breach,
    bot_result,
    check_entry,
    daily_count,
    day_start,
    entry_drift,
    entry_guards,
    max_drift_price,
    open_risk,
    rollover_from_offset,
    split_trade_counts,
    spread_points,
    week_start,
    weekend_blocked,
)
from bot.strategies import STRATEGIES, MarketData, Strategy

# Owner-triggered test trade (Telegram /trade): a Signal like any other, so it passes the same risk checks, sizing,
# SL/TP rules, approval flow, journal, Telegram messages and reconciliation as a strategy signal.
MANUAL_STRATEGY = "manual"
MANUAL_MAGIC = 260199
MANUAL_STOP_PCT = 0.25  # stop distance as % of price when the owner gives no points (clears spreads and noise)
MANUAL_HOLD_MINUTES = 30  # time exit, so a test never lingers
STRATEGY_MAX_FAILURES = 3  # a strategy/pair that raises on this many candles in a row is switched off
ACCESS_CHECK_S = 60.0  # an executor re-reads its account's access (active, user active, access_until) this often
# Redis or Postgres unreachable (not a bug in a query): handled with the risk config's infra_grace_seconds
EXTRA_QUOTE_S = 15.0  # watchlist pairs no strategy trades (AI-only): Market watch quotes them this often
INFRA_ERRORS = (redis.exceptions.ConnectionError, redis.exceptions.TimeoutError, sa_exc.OperationalError,
                sa_exc.InterfaceError, sa_exc.TimeoutError)
HEALTHCHECK_EVERY_S = 60
# commands that can send an order: an unexpected fault in one of them falls back to Off, as a fault in the loop does
ORDER_COMMANDS = frozenset({CommandType.APPROVE, CommandType.EXECUTE_SETUP, CommandType.MANUAL_TRADE,
                            CommandType.AI_TRADE})
# a close, partial close or stop move that failed is tried again after these waits (seconds), then every last one;
# a closed market waits the last one at once (FR-54: no order every 0.5 s through a weekend)
RETRY_BACKOFF_S = (1.0, 2.0, 5.0, 15.0, 30.0, 60.0)


@dataclass
class Retry:
    """One position action that keeps failing: a due time exit, a partial close or a stop move."""

    what: str
    since: float
    next_at: float
    attempts: int = 0
    last_error: str = ""


def http_ping(url: str) -> None:
    """One GET to the dead-man's-switch URL (run in a thread: the loop never waits on the network)."""
    try:
        urllib.request.urlopen(url, timeout=10).close()  # noqa: S310
    except Exception as e:
        logger.warning("healthcheck ping failed: {}", e)


@dataclass
class Managed:
    """The live management state of one position: its trade manager (bot.fills.TradeManager, the same object the
    backtester and the paper tracker run) and the end of the last M1 bar it has seen."""

    mgr: TradeManager
    last: datetime


PNL_REFRESH_S = 60.0  # the bot's own closed results are read again at least this often, and on every trade event
ATR_REREAD_S = 30.0  # the strategy-timeframe bars behind a trailing stop's ATR are read again at most this often


@dataclass
class Timers:
    heartbeat: float = 0.0
    health: float = 0.0
    reconnect: float = 0.0
    healthcheck: float = 0.0
    peak: float = 0.0
    calendar: float = 0.0
    equity: float = 0.0
    state: float = 0.0
    account: float = 0.0
    access: float = 0.0
    configs: float = 0.0
    terminal: float = 0.0


@dataclass(frozen=True)
class Entry:
    """The outcome of Engine._entry. `live`: the signal at the price of now, or None when refused. `reason`: the
    risk text ("0.02 lots risking ...") or why it was refused. `stage`: "market" (switch, instruments, spread
    pause, price drift) or "risk" (limits and sizing); `force_off`: an account limit is breached."""

    live: Signal | None
    reason: str
    volume: float = 0.0
    tick: object | None = None
    stage: str = ""
    force_off: bool = False


class Engine(AnalysisMixin, AiMixin):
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
        self.orders = OrderManager(client, record=repo.add_order, sleep=order_sleep,
                                   deviation_points=lambda sym: self.risk_cfg.deviation_for(sym))
        self.paper = PaperTracker(client, repo, bus)
        self.paper.management = self._management
        self.candles = CandleTracker(catch_up=timedelta(seconds=getattr(settings, "candle_catch_up_s", 120)))
        self.t = Timers()
        self.risk_cfg: RiskConfig = load_risk_config(settings.config_dir)
        self.strat_cfgs: dict[str, StrategyConfig] = {}
        self.reconciler = Reconciler(client, repo, set())
        self._ps = None
        self._spread_breach: dict[str, float] = {}  # symbol -> wall time its spread first exceeded the cap
        self._spread_paused: dict[str, datetime] = {}  # symbol -> market time its entries were paused (FR-46)
        self._rollover: str | None = None  # the effective rollover HH:MM UTC applied to the zone exits
        self._disconnects_today = 0  # MT5 link losses this trading day (FR-50 uptime line)
        self._down_since: float | None = None  # wall time the MT5 link was first seen down (connection grace)
        self._day: object = None
        self._day_start_equity = 0.0
        self._peak_equity = 0.0
        # since -> (wall time read, closed bot trades, {ticket: equity at entry} of the open ones); None = read again
        self._pnl_cache: dict | None = None
        self._login: int | None = None
        self._stop = False
        self.session_start = datetime.now(UTC)
        self._charts: dict[str, dict] = {}  # signal id -> setup chart for Telegram
        self._zones_seen: dict[tuple[str, str], set] = {}  # (strategy, symbol) -> fresh zones already announced
        # "strategy:symbol" -> the latest check on a closed candle (why there is or is not a trade), in the state
        self._decisions: dict[str, dict] = {}
        self._near_sent: set[tuple] = set()  # (day, strategy, symbol, level) already announced as "setup forming"
        self._strategy_failures: dict[tuple[str, str], int] = {}  # (strategy, symbol) -> faults in a row
        # (position ticket, "close" | "partial" | "modify") -> the action that keeps failing and when to try again
        self._retries: dict[tuple[int, str], Retry] = {}
        self._managing: dict | None = None  # the bot's open trades it manages: {positions, next_time_exit}
        self._managed: dict[int, Managed] = {}  # position ticket -> its live management state (FR-56)
        # wall time since the MT5 terminal could not be read after a reconnect (FR-58): the mode is kept, no new
        # entries are taken, and it is read again every 5 s until it answers or connection_grace_seconds pass
        self._terminal_unchecked_since: float | None = None
        # (strategy, symbol) -> (wall time read, the ATR of the strategy timeframe as known at any moment)
        self._atr_asof: dict[tuple[str, str], tuple[float, AtrAsOf | None]] = {}
        self._cfg_seen: dict[str, int] = {}  # the active config versions last looked at (refresh_configs)
        self.ai_auto = False  # AI scanner (FR-36): off at every boot, like the mode; only the owner switches it on
        # the AI scanner's entry plans waiting for their price (FR-41), id -> plan; in memory only, so a restart
        # (which boots in Off with the scanner off) drops them
        self.ai_entries: dict[str, AiEntry] = {}
        # a client account's instruments (FR-39), re-read every minute: what it may trade at all (the administrator's
        # client list) and what its AI scanner may trade (the client's choice within it); None = no limit
        self.offered: set[str] | None = None
        self.ai_symbols: set[str] | None = None
        self._settings_key: tuple | None = None  # (risk config version, the account's risk %) last applied
        self._extra_quotes: dict[str, tuple[float, dict | None]] = {}  # watchlist-only pair -> (wall time, quote)
        self._news_stale = False  # the owner was told that the calendar feed is stale
        self._calendar: list[dict] | None = None  # calendar_events() of the last minute
        self._infra_since: float | None = None  # wall time Redis/Postgres were first seen unreachable
        self._infra_failed_now = False  # an infra failure in the current step
        self.pinger: Callable[[str], None] = http_ping
        self.last_report = None

    # ------------------------------------------------------------------ config

    def load_configs(self) -> None:
        """Active versions from the DB; seeded from repo YAML the first time (versioned, never overwritten)."""
        _, risk = self.repo.seed_config("risk", load_risk_config(self.settings.config_dir).model_dump())
        self.risk_cfg = self._account_risk(validate_config("risk", risk))  # type: ignore[arg-type]
        for name in self.strategies:
            _, data = self.repo.seed_config(name, load_strategy_config(name, self.settings.config_dir).model_dump())
            if crypto := [s for s in data.get("symbols") or [] if crypto_refused(s, name)]:
                logger.info("{}: {} left out: {}", name, ", ".join(crypto), NO_CRYPTO)
            self.strat_cfgs[name] = validate_config(name, without_crypto(data, name))  # type: ignore[assignment]
        self.reconciler.magics = {c.magic for c in self.strat_cfgs.values()} | {MANUAL_MAGIC, AI_MAGIC}
        self.reconciler.risk_version = self.risk_cfg.version
        self.apply_client_limits()
        self.news = self._news_source if self.risk_cfg.news.enabled else None  # the active (DB) risk config decides
        if hasattr(self._news_source, "use_feed"):  # the calendar is still shown (state, Telegram) with the guard off
            self._news_source.use_feed = self.risk_cfg.news.feed
        self._peak_equity = 0.0  # re-read with the (possibly new) drawdown_peak_since on the next refresh
        self.t.peak = 0.0
        self._pnl_cache = None
        self._rollover = None
        self._sync_rollover()

    def refresh_configs(self) -> bool:
        """Every minute: load the configs again when a newer version was saved (FR-55). A save used to reach only
        the administrator's bot (the reload command goes to its bus); an executor reloaded for a few risk fields
        only and the signal engine never. RELOAD_CONFIG stays the instant path. True when it reloaded."""
        w = self.wall()
        if w - self.t.configs < 60:
            return False
        self.t.configs = w
        active = self.repo.active_versions()
        mine = {**{n: c.version for n, c in self.strat_cfgs.items()}, "risk": self.risk_cfg.version}
        newer = {n: v for n, v in active.items() if n in mine and v != mine[n] and self._cfg_seen.get(n) != v}
        self._cfg_seen = active
        if not newer:
            return False
        self.load_configs()
        logger.info("configs reloaded by themselves: {}", newer)
        self.repo.audit("system", "bot", "config_reloaded", {"versions": newer})
        self._recheck_preconditions("config change")
        return True

    def rollover_utc(self) -> str:
        """The broker rollover in force, HH:MM UTC: the risk config's value, or with "auto" the broker's server
        midnight from the terminal's time offset (FR-46)."""
        if not self.risk_cfg.rollover_is_auto:
            return self.risk_cfg.rollover_utc
        return rollover_from_offset(getattr(self.client.adapter, "offset_s", 0) or 0)

    def _sync_rollover(self) -> None:
        """Zone/scalp time exits must stay ahead of the broker rollover. With a fixed rollover_utc a differing
        strategy config is reported (the lab states what it tested); with "auto" the strategies' exits follow the
        detected rollover (patched in memory, logged), re-checked every trading day for daylight saving."""
        roll = self.rollover_utc()
        if roll == self._rollover:
            return
        self._rollover = roll
        for name, cfg in self.strat_cfgs.items():
            if not uses_trade_exit(name):
                continue
            for sym in cfg.symbols:
                have = cfg.params_for(sym).exit.rollover_utc
                if have == roll:
                    continue
                if not self.risk_cfg.rollover_is_auto:
                    self._error("config", f"{name} {sym}: exit.rollover_utc {have} differs from the risk "
                                          f"config's rollover_utc {roll}")
                    continue
                overrides = {**cfg.overrides, sym: deep_merge(cfg.overrides.get(sym, {}),
                                                             {"exit": {"rollover_utc": roll}})}
                self.strat_cfgs[name] = cfg = cfg.model_copy(update={"overrides": overrides})
                logger.info("{} {}: time exits follow the broker rollover {} UTC (rollover_utc auto)", name, sym,
                            roll)

    def day_start(self, now: datetime) -> datetime:
        """Start of the trading day (daily loss limit, trades per day): UTC midnight, or the last rollover when the
        risk config's trading_day is "broker" (FR-46)."""
        return day_start(now, self.risk_cfg.trading_day, self.rollover_utc())

    def _account_risk(self, cfg: RiskConfig) -> RiskConfig:
        """An account's own risk per trade (set by its client), never above the active risk config's value, which
        is the ceiling the owner set. Accounts without one use the ceiling itself, except a client account allowed
        to trade live: it uses the owner's live_default_risk_pct when one is set (still capped by the ceiling)."""
        get = getattr(self.repo, "get_account", None)
        acct = get(self.settings.account_id) if get else None
        ceiling = cfg.limits.risk_per_trade_pct
        if acct is None or ceiling is None:
            return cfg
        own = acct.risk_pct
        if own is None and acct.user_id is not None and acct.allow_live:
            own = cfg.live_default_risk_pct
        if own is None:
            return cfg
        pct = min(float(own), float(ceiling))
        return cfg.model_copy(update={"limits": cfg.limits.model_copy(update={"risk_per_trade_pct": pct})})

    @property
    def magics(self) -> dict[int, str]:
        return {**{c.magic: n for n, c in self.strat_cfgs.items()}, MANUAL_MAGIC: MANUAL_STRATEGY,
                AI_MAGIC: AI_STRATEGY}

    def _magic_for(self, strategy: str) -> int:
        cfg = self.strat_cfgs.get(strategy)
        if cfg is not None:
            return cfg.magic
        return AI_MAGIC if strategy == AI_STRATEGY else MANUAL_MAGIC

    def _watchlist(self) -> list[str]:
        return list(getattr(self.settings, "watchlist_symbols", []))

    def enabled_symbols(self) -> list[str]:
        out = []
        for name, cfg in self.strat_cfgs.items():
            out += [s for s in cfg.symbols if self.bus.is_enabled(name, s)]
        return sorted(set(out))

    # ------------------------------------------------------------------ lifecycle

    def boot(self, connect_attempts: int | None = None) -> None:
        try:
            choice = self.bus.owner_choice() or {}
        except Exception:
            choice = {}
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
        self._offer_resume(choice)

    def _offer_resume(self, choice: dict) -> None:
        """After a restart: offer the owner's last choice back (Telegram buttons). Nothing resumes by itself."""
        mode = choice.get("mode") if choice.get("mode") in ("watch", "approve", "auto") else None
        ai = bool(choice.get("ai_auto")) and mode in ("approve", "auto") and ai_trading()  # FR-44
        if mode is None:
            return
        self.bus.publish_event(EventType.ALERT, {
            "title": "Bot restarted in Off",
            "message": f"Before the restart you had chosen {mode.upper()}" + (" with the AI scanner on" if ai else "")
                       + ". Nothing resumes by itself: tap to resume.",
            "resume": {"mode": mode, "ai_auto": ai, "at": time.time()}})

    def _on_connected(self, title: str = "MT5 reconnected (mode Off)") -> None:
        acc = self.client.account
        self._login = acc.login if acc else None
        self.refresh_account(self.now())  # day-start equity for the daily loss limit
        self.t.equity = 0.0
        self.equity_snapshot()
        self._restore_closes()
        report = self.reconciler.run(self.now())
        self._forget_closes(report.closed)
        self.last_report = report
        msg = f"boot reconcile: {report.summary()}"
        logger.info(msg)
        # FR-57: the closed trades carry timestamps, which the audit row cannot store as they are: a start after
        # a trade had closed at the broker while the bot was down failed here, and the bot only came up on the
        # next restart. The row gets plain values, and a failed audit never stops a start.
        closed = [{"trade_id": c.get("trade_id"), "ticket": c.get("ticket"), "symbol": c.get("symbol"),
                   "close_reason": c.get("close_reason"), "close_time": str(c.get("close_time")),
                   "profit": c.get("profit"), "r_multiple": c.get("r_multiple")} for c in report.closed]
        try:
            self.repo.audit("system", "bot", "reconcile_boot", {
                "summary": report.summary(), "closed": closed, "adopted": [a["ticket"] for a in report.adopted],
                "unexplained": [p.ticket for p in report.unexplained], "manual": [p.ticket for p in report.manual]})
        except INFRA_ERRORS:
            raise
        except Exception as e:
            logger.error("could not audit the boot reconcile: {}", e)
        for info in report.closed:  # closed while the bot was down: announced like any other close
            self.bus.publish_event(EventType.TRADE_CLOSED, info)
            if info.get("signal_id"):
                self.repo.set_signal_status(info["signal_id"], "filled", f"closed: {info['close_reason']}")
        self.bus.publish_event(EventType.ALERT, {"title": title, "message": msg})
        self._announce_adopted(report.adopted)
        # no candle baseline here: the tracker itself acts on a bar closed within candle_catch_up_s and counts an
        # older one (closed while the bot was down) as missed (FR-46)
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
        self._infra_failed_now = False
        try:
            self.step()
        except AdapterError as e:  # an MT5 call failed mid-step: the client is disconnected now; the grace decides
            logger.warning("step interrupted by an MT5 error: {}", e)
            self._error("mt5", str(e))
        except INFRA_ERRORS as e:  # Redis/Postgres unreachable: infra_grace_seconds decides
            self._infra_down("redis" if isinstance(e, redis.exceptions.RedisError) else "database", e)
        except Exception as e:  # never die silently with trading on
            logger.exception("step failed: {}", e)
            self._error("engine", str(e))
            self.modes.force_off(f"engine error: {e}")
        if not self._infra_failed_now and self._infra_since is not None:
            logger.info("redis and database reachable again after {:.0f} s", self.wall() - self._infra_since)
            self._infra_since = None

    def _infra_down(self, what: str, e: Exception) -> None:
        """Redis or Postgres failed. With infra_grace_seconds the owner's mode is kept that long (no new entries
        meanwhile), then the bot falls back to Off; with 0 it falls back at once."""
        self._infra_failed_now = True
        w = self.wall()
        grace = self.risk_cfg.infra_grace_seconds
        if self._infra_since is None:
            self._infra_since = w
            logger.error("{} unreachable: {}", what, e)
            if self.modes.trading and grace:
                logger.warning("keeping mode {} for up to {} s (no new entries)", self.modes.mode.value, grace)
        if self.modes.trading and w - self._infra_since >= grace:
            self.modes.force_off(f"{what} unreachable" + (f" for more than {grace} s" if grace else "") + f": {e}")

    @property
    def infra_down(self) -> bool:
        return self._infra_since is not None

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
        self.client.begin_step()  # positions and server time: one read per step
        try:
            self._step()
        finally:
            self.client.end_step()

    def _step(self) -> None:
        self.process_commands()
        self.heartbeat()
        self.refresh_configs()
        if self.check_access():
            return
        if not self.check_connection():
            self.publish_state()
            return
        self.refresh_news()
        now = self.now()
        self.refresh_account(now)
        self.check_limits()
        self.check_spreads(now)
        self.recheck_terminal()
        # Redis/Postgres just failed, or the terminal has not answered since a reconnect: no new entries until
        # they answer again
        if not self.infra_down and self._terminal_unchecked_since is None:
            self.collect_signals(now)
            self.check_ai_entries(now)
        self.paper.update(now)
        self.manage_positions(now)
        self.reconcile(now)
        self.expire_approvals()
        self.equity_snapshot()
        self.publish_state()

    def check_access(self) -> bool:
        """Executor (FR-28, FR-30): every minute, re-read whether this account may still trade (account active, its
        user active and within access_until). If not: Off, close its positions only when the admin chose
        close_on_suspend (otherwise they keep their broker SL/TP), and stop the process. True when it stopped."""
        get = getattr(self.repo, "access_problem", None)
        if self.feed is None or get is None or self._stop:
            return self._stop
        w = self.wall()
        if w - self.t.access < ACCESS_CHECK_S:
            return False
        self.t.access = w
        problem = get(self.settings.account_id)
        if problem is None:
            self.recheck_live()
            self.refresh_account_settings()
            return False
        logger.warning("access ended for account {}: {}", self.settings.account_id, problem)
        self.modes.force_off(f"access ended: {problem}", source="access")
        acct = self.repo.get_account(self.settings.account_id)
        closed = None
        if acct is not None and acct.close_on_suspend and self.client.connected:
            closed = self.close_all(f"access ended: {problem}")
        self.repo.audit("system", "bot", "access_ended", {"why": problem,
                                                          "closed": list(closed) if closed is not None else None})
        self.bus.publish_event(EventType.ALERT, {
            "title": "Account stopped", "message": f"{problem}. The bot is Off" +
            (f" and closed {closed[0]} of {closed[1]} position(s)." if closed is not None
             else "; open positions keep their stop loss and take profit at the broker.")})
        self.stop()
        return True

    def apply_client_limits(self) -> None:
        """A client account (FR-39): only the administrator's client instruments, and for the AI only the client's
        pairs within them. The administrator's own accounts (no user) and the single bot have no such limit."""
        get = getattr(self.repo, "get_account", None)
        acct = get(self.settings.account_id) if get and self.feed is not None else None
        if acct is None or acct.user_id is None:
            self.offered = self.ai_symbols = None
            return
        offered = client_symbols(self.repo)
        self.offered, self.ai_symbols = set(offered), set(ai_pairs(acct.ai_symbols, offered))

    def refresh_account_settings(self) -> None:
        """Executor, every minute: a new risk config version or a new risk % for this account reloads the configs
        (sizing, caps); the client instruments and AI pairs are re-read either way. No restart needed."""
        acct = self.repo.get_account(self.settings.account_id)
        active = self.repo.active_config("risk")
        key = (active[0] if active else None, acct.risk_pct if acct else None, acct.allow_live if acct else None)
        if self._settings_key is not None and key != self._settings_key:
            logger.info("account {}: settings changed {} -> {}: reloading configs", self.settings.account_id,
                        self._settings_key, key)
            self.load_configs()
        else:
            self.apply_client_limits()
        self._settings_key = key

    def not_offered(self, symbol: str, ai: bool = False, strategy: str | None = None) -> str | None:
        """Why this account may not trade `symbol` (crypto on any account, apart from a scalping strategy on
        BTCUSD, FR-52; a client account outside its instruments, which never hold crypto), else None."""
        if why := crypto_refused(symbol, strategy):
            return why
        if self.offered is not None and symbol not in self.offered:
            return f"{symbol} is not offered to this account (the administrator's client instruments)"
        if ai and self.ai_symbols is not None and symbol not in self.ai_symbols:
            return f"{symbol} is not one of this account's AI pairs"
        return None

    def recheck_live(self) -> None:
        """Executor: the admin may withdraw live trading for this account at any time (Administration -> Accounts).
        From the next check on no order reaches a live account (order_send re-checks it) and the bot falls back to
        Off. Allowing it again takes effect at the executor's next start."""
        acct = self.repo.get_account(self.settings.account_id)
        if not self.client.allow_live or (self.settings.allow_live and acct is not None and acct.allow_live):
            return
        self.client.allow_live = False
        self.repo.audit("system", "bot", "live_withdrawn", {"account": self.settings.account_id})
        acc = self.client.account
        if acc is not None and acc.trade_mode is not AccountTradeMode.DEMO:
            self.modes.force_off("live trading withdrawn for this account", source="access")

    # ------------------------------------------------------------------ heartbeat / health

    def heartbeat(self, force: bool = False) -> None:
        w = self.wall()
        if not force and w - self.t.heartbeat < self.settings.heartbeat_interval_s:
            return
        self.t.heartbeat = w
        healthy = True
        try:
            self.bus.beat(pid=os.getpid(), mode=self.modes.mode.value, connected=self.client.connected,
                          bridge=self.client.adapter.name)
        except Exception as e:
            logger.error("heartbeat to redis failed: {}", e)
            self._infra_down("redis heartbeat", e)
            healthy = False
        if not self.repo.ping():
            self._infra_down("database", RuntimeError("ping failed"))
            healthy = False
        if healthy:
            self.ping_healthcheck(w)

    def ping_healthcheck(self, w: float) -> None:
        """Dead-man's switch (HEALTHCHECK_URL): one ping a minute while the loop, Redis and Postgres are healthy."""
        url = getattr(self.settings, "healthcheck_url", "")
        if not url or w - self.t.healthcheck < HEALTHCHECK_EVERY_S:
            return
        self.t.healthcheck = w
        threading.Thread(target=self.pinger, args=(url,), name="healthcheck", daemon=True).start()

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
            self._disconnects_today += 1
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

    def calendar_events(self, hours: float = 48) -> list[dict]:
        """Upcoming medium/high events for the currencies the bot trades (the feed loads even with the guard off).
        The state carries it every second; it is rebuilt once a minute."""
        w = self.wall()
        if hours == 48 and w - self.t.calendar < 60 and self._calendar is not None:
            return self._calendar
        events = self._calendar_events(hours)
        if hours == 48:
            self.t.calendar, self._calendar = w, events
        return events

    def _calendar_events(self, hours: float) -> list[dict]:
        source = self._news_source
        if source is None or not hasattr(source, "upcoming"):
            return []
        currencies = set()
        for sym in {s for c in self.strat_cfgs.values() for s in c.symbols} | set(self._watchlist()):
            currencies |= symbol_currencies(sym)
        try:
            return [event_dict(e) for e in source.upcoming(datetime.now(UTC), hours, currencies or None)]
        except Exception as e:
            logger.error("calendar read failed: {}", e)
            return []

    def refresh_news(self) -> None:
        """Fetch the calendar between candles (throttled inside), not at the moment a signal needs it."""
        refresh = getattr(self._news_source, "refresh", None)
        if refresh is None:
            return
        try:
            refresh()
        except Exception as e:
            logger.warning("news refresh failed: {}", e)
        status = self.news_status()
        if status is None or bool(status["stale"]) == self._news_stale:
            return
        self._news_stale = bool(status["stale"])
        if self._news_stale:
            self._error("news", "calendar feed stale: " + feed_text(status), status)
            self.bus.publish_event(EventType.ALERT, {"title": "News calendar feed is stale",
                                                     "message": feed_text(status)})
        else:
            self.bus.publish_event(EventType.ALERT, {"title": "News calendar feed is back",
                                                     "message": f"{status['events']} events loaded."})

    def news_status(self) -> dict | None:
        status = getattr(self._news_source, "status", None)
        return status() if status is not None else None

    def refresh_account(self, now: datetime) -> None:
        acc = self.client.account_info()
        if self._login is not None and acc.login != self._login:
            self.modes.force_off(f"account changed from {self._login} to {acc.login}")
            self._login = acc.login
        start = self.day_start(now)
        if start != self._day:
            self._day = start
            self._day_start_equity = self.repo.first_equity_since(start) or acc.equity
            self._disconnects_today = 0
            self._sync_rollover()  # a new trading day: the broker's clock may have changed with daylight saving
            self._daily_drift_check(now, start)
        w = self.wall()
        if w - self.t.peak >= 60:  # the recorded peak only grows with the 60 s equity snapshots
            self.t.peak = w
            self._peak_equity = max(self._peak_equity, self.repo.peak_equity(self.risk_cfg.drawdown_peak_since_dt)
                                    or 0.0)
        self._peak_equity = max(self._peak_equity, acc.equity)

    def account_state(self, now: datetime, extra_symbol: str | None = None) -> AccountState:
        acc = self.client.account
        positions = self.client.positions(set(self.magics))
        by_sym: dict[str, int] = {}
        for p in positions:
            by_sym[p.symbol] = by_sym.get(p.symbol, 0) + 1
        start = self.day_start(now)
        syms = set(self.enabled_symbols()) | ({extra_symbol} if extra_symbol else set())
        raw = self.repo.count_trades_by_strategy(start, ("live",))
        counts = split_trade_counts(raw)
        today = {**{s: 0 for s in syms}, **counts["rule"]}  # every pair traded today, enabled or not (AI-only pairs)
        bot = self.bot_pnl(now, positions)
        week = self.bot_pnl(now, positions, since=self.week_start(now)) if self.risk_cfg.max_weekly_loss_pct else None
        risk_pct = 0.0
        if self.risk_cfg.max_open_risk_pct is not None and positions and acc.equity > 0:
            specs = {}
            for p in positions:
                try:
                    specs[p.symbol] = self.client.spec(p.symbol)
                except (AdapterError, KeyError):
                    continue
            risk_pct = round(open_risk(positions, specs) / acc.equity * 100, 3)
        return AccountState(equity=acc.equity, day_start_equity=self._day_start_equity or acc.equity,
                            peak_equity=self._peak_equity or acc.equity, open_total=len(positions),
                            open_by_symbol=by_sym, trades_today=today, ai_trades_today=counts["ai"],
                            scalp_trades_today=counts["scalp"], trade_counts=raw,
                            bot_pnl_today=bot.pnl_today,
                            bot_drawdown=bot.drawdown, bot_day_pct=bot.day_pct, bot_drawdown_pct=bot.drawdown_pct,
                            bot_week_pct=week.day_pct if week is not None else None, open_risk_pct=risk_pct,
                            open_positions=[(p.symbol, p.side.value) for p in positions])

    def week_start(self, now: datetime) -> datetime:
        """Monday's trading-day start of the week `now` is in (FR-49 weekly loss limit)."""
        return week_start(now, self.risk_cfg.trading_day, self.rollover_utc())

    def bot_pnl(self, now: datetime, positions: list[Position], since: datetime | None = None) -> BotResult:
        """Today's result (or the result since `since`, e.g. the week's start) and the drawdown of the bot's OWN
        trades: closed live trades plus the floating result of its open positions, each in % of the equity it was
        sized on. Manual trades, deposits, withdrawals and account switches are not in it, so they never trip the
        loss limits. The drawdown counts from drawdown_peak_since (the risk config) when it is set."""
        day = since or self.day_start(now)
        peak_since = self.risk_cfg.drawdown_peak_since_dt
        since = None if peak_since is None else min(day, peak_since)
        # FR-57: the bot's closed trades are read again when one opens, closes or is adopted (the cache is dropped
        # then), not every 5 s: with no drawdown_peak_since that read scans its whole history. One entry per
        # `since` (the day and the week no longer push each other out), and a slow refresh as a safety net.
        w = self.wall()
        cache = self._pnl_cache if isinstance(self._pnl_cache, dict) else {}
        hit = cache.get(since)
        if hit is None or w - hit[0] > PNL_REFRESH_S:
            hit = cache[since] = (w, self.repo.bot_closed_pnl(since), self.repo.bot_open_equity())
            self._pnl_cache = cache
        _, closed, at_entry = hit
        floating = [(p.profit + p.swap, at_entry.get(p.ticket)) for p in positions]
        return bot_result(closed, floating, self.client.account.equity, day, peak_since)

    def check_limits(self) -> None:
        if not self.modes.places_orders:
            return
        breach = account_breach(self.account_state(self.now()), self.risk_cfg)
        if breach:
            self.modes.force_off(breach)

    def market_open(self, symbol: str, now: datetime) -> bool:
        """Crypto trades every day; anything else only while forex is open and outside the weekend rule."""
        try:
            if self.client.spec(symbol).is_crypto:
                return True
        except (AdapterError, KeyError):
            return False
        return forex_open(now) and not weekend_blocked(now, self.risk_cfg.weekend)

    def check_spreads(self, now: datetime) -> None:
        """Spread above the symbol max for longer than spread_breach_seconds while it matters -> that pair's entries
        are paused (audited, alerted) until its spread is back under the cap; only when every pair that matters is
        paused does the account fall back to Off (FR-9, FR-46). It matters only for an activated pair (enabled in a
        strategy and switched on; a client account: also offered to it, FR-39) or one holding a bot position, while
        its market is open: a closed market's stale quote is never a breach (31 Oct 2026: a client account fell back
        to Off 22 times on closed EURUSD/GBPUSD)."""
        if not self.modes.places_orders:
            self._spread_breach.clear()
            self._spread_paused.clear()
            return
        open_syms = {p.symbol for p in self.client.positions(set(self.magics))}
        active = {s for s in self.enabled_symbols() if self.offered is None or s in self.offered}
        relevant_syms: set[str] = set()
        for name, cfg in self.strat_cfgs.items():
            for sym in cfg.symbols:
                max_pts = self.risk_cfg.symbol(sym).max_spread_points
                relevant = sym in open_syms or (
                    sym in active and self.strategies[name].wants(now - timedelta(minutes=5), cfg, sym))
                if max_pts is None or not relevant or not self.market_open(sym, now):
                    self._spread_breach.pop(sym, None)
                    self._spread_resume(sym, now, "its market closed or the pair is no longer traded")
                    continue
                relevant_syms.add(sym)
                try:
                    spr = spread_points(self.client.tick(sym), self.client.spec(sym))
                except (SymbolUnavailable, KeyError):  # a pair this broker cannot price: never a breach
                    self._spread_breach.pop(sym, None)
                    continue
                if spr <= max_pts:
                    self._spread_breach.pop(sym, None)
                    self._spread_resume(sym, now, f"spread {spr:g} <= {max_pts:g} pts")
                    continue
                since = self._spread_breach.setdefault(sym, self.wall())
                if self.wall() - since >= self.risk_cfg.spread_breach_seconds and sym not in self._spread_paused:
                    self._spread_pause(sym, now, f"spread {spr:g} > {max_pts:g} pts for "
                                                 f"{self.risk_cfg.spread_breach_seconds}s")
        if relevant_syms and relevant_syms <= set(self._spread_paused):
            why = "; ".join(f"{s} spread above max for {self.risk_cfg.spread_breach_seconds}s"
                            for s in sorted(relevant_syms))
            self.modes.force_off(f"every traded pair paused: {why}")
            self._spread_breach.clear()
            self._spread_paused.clear()

    def _spread_pause(self, sym: str, now: datetime, why: str) -> None:
        self._spread_paused[sym] = now
        logger.warning("{} entries paused: {}", sym, why)
        self.repo.audit("system", "bot", "spread_pause", {"symbol": sym, "reason": why})
        self.bus.publish_event(EventType.ALERT, {
            "title": f"{sym} paused: spread too wide",
            "message": f"{why}. No new {sym} entries until the spread is back under the cap; open trades keep "
                       "their SL/TP and the other pairs trade on."})

    def _spread_resume(self, sym: str, now: datetime, why: str) -> None:
        since = self._spread_paused.pop(sym, None)
        if since is None:
            return
        mins = (now - since).total_seconds() / 60
        logger.info("{} entries resumed after {:.0f} min: {}", sym, mins, why)
        self.repo.audit("system", "bot", "spread_resume", {"symbol": sym, "reason": why, "paused_minutes": round(mins)})
        self.bus.publish_event(EventType.ALERT, {"title": f"{sym} trading again",
                                                 "message": f"Paused {mins:.0f} min for a wide spread; {why}."})

    def spread_paused_reason(self, sym: str) -> str | None:
        since = self._spread_paused.get(sym)
        return f"{sym} entries paused since {since:%H:%M} UTC: spread above max" if since else None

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
            why = self.not_offered(sig.symbol, strategy=sig.strategy)
            if why:
                logger.info("published signal {} {} {} skipped: {}", sig.published_id, sig.strategy, sig.symbol, why)
                continue
            self._handle_one(sig)

    def _handle_one(self, sig: Signal) -> None:
        """One published signal, isolated: a pair this broker lacks or a fault in handling it fails that signal
        only; the account keeps its mode and the next signal still runs. A lost link still interrupts the step
        (the connection grace decides)."""
        try:
            self.handle_signal(sig, self.strat_cfgs.get(sig.strategy))
        except (SymbolUnavailable, KeyError) as e:
            self._signal_failed(sig, f"{sig.symbol} not available on this account: {e}")
        except AdapterError:
            if not self.client.connected:
                raise
            self._signal_failed(sig, "MT5 call failed while handling it")
        except INFRA_ERRORS:
            raise
        except Exception as e:
            logger.exception("signal {} {} {} failed", sig.id, sig.strategy, sig.symbol)
            self._error("engine", f"signal {sig.id} {sig.symbol} failed: {e}")
            self._signal_failed(sig, f"failed: {e}")

    def _signal_failed(self, sig: Signal, why: str) -> None:
        logger.warning("published signal {} {} {}: {}", sig.published_id, sig.strategy, sig.symbol, why)
        try:
            if self.repo.get_signal(sig.id) is None:
                self.repo.add_signal(sig, self.modes.mode.value, "failed")
            self.repo.set_signal_status(sig.id, "failed", why[:200])
        except INFRA_ERRORS:
            raise
        except Exception as e:  # recording must not stop the account either
            logger.error("could not record signal {}: {}", sig.id, e)

    def run_strategies(self, now: datetime) -> None:
        for name, cfg in self.strat_cfgs.items():
            strat = self.strategies[name]
            for sym in cfg.symbols:
                try:
                    bar_open = self.candles.new_closed(self.client, sym, cfg.timeframe, now, name)
                except (SymbolUnavailable, KeyError):  # this broker cannot read the pair: skip it, not the bot
                    continue
                if bar_open is None or not self.modes.trading or not self.bus.is_enabled(name, sym):
                    continue
                try:  # a fault in one strategy's code costs that strategy/pair only, not the whole bot
                    decision, bars, tick = self._evaluate(name, cfg, strat, sym, bar_open, now)
                except (SymbolUnavailable, KeyError) as e:  # this broker cannot read the pair: that pair only
                    self._strategy_failed(name, sym, bar_open, e)
                    continue
                except AdapterError:
                    raise  # MT5 failed: the connection grace decides, as for any MT5 call
                except Exception as e:
                    self._strategy_failed(name, sym, bar_open, e)
                    continue
                self._strategy_failures.pop((name, sym), None)
                if decision is None:
                    continue
                if decision.signal is not None:
                    self.handle_signal(decision.signal, cfg, bars)
                else:
                    self.setup_forming(name, cfg, sym, bars, tick, now)

    def _evaluate(self, name: str, cfg: StrategyConfig, strat: Strategy, sym: str, bar_open: datetime,
                  now: datetime) -> tuple:
        """(decision or None outside the entry hours, bars, tick) for one strategy on a newly closed candle."""
        zones = hasattr(strat, "active_zones")
        wants = strat.wants(bar_open, cfg, sym)
        if not wants:
            self._note_decision(name, sym, bar_open, "outside its entry hours")
            if not zones:
                return None, None, None
        bars = closed_bars(self.client, sym, cfg.timeframe, strat.history_bars(cfg, sym), now)
        if zones:  # zones form at any hour; they are traded inside the session
            self.announce_new_zones(name, cfg, sym, bars, now)
        if not wants:
            return None, bars, None
        tick = self.client.tick(sym)
        decision = strat.evaluate(MarketData(sym, bars, tick, self.client.spec(sym)), cfg)
        logger.debug("{} {} {}: {}", name, sym, bar_open, decision.reason)
        self._note_decision(name, sym, bar_open, decision.reason, decision.signal is not None)
        return decision, bars, tick

    def _strategy_failed(self, name: str, sym: str, bar_open: datetime, e: Exception) -> None:
        """Record a strategy fault; after STRATEGY_MAX_FAILURES in a row the pair is switched off (the owner switches
        it back on), and every other strategy/pair keeps trading."""
        n = self._strategy_failures.get((name, sym), 0) + 1
        self._strategy_failures[(name, sym)] = n
        logger.opt(exception=e).error("{} {} failed on the {} candle ({} in a row)", name, sym, bar_open, n)
        self._note_decision(name, sym, bar_open, f"error: {e}")
        self._error("strategy", f"{name} {sym} failed ({n} in a row): {e}", {"strategy": name, "symbol": sym})
        if n < STRATEGY_MAX_FAILURES:
            return
        self.bus.set_switch(name, sym, False)
        self._strategy_failures.pop((name, sym), None)
        self.repo.audit("system", "bot", "strategy_switched_off", {"strategy": name, "symbol": sym, "error": str(e)})
        self.bus.publish_event(EventType.ALERT, {
            "title": f"{name.replace('_', ' ')} {sym} switched off",
            "message": f"It failed on {n} candles in a row ({e}). The other strategies keep trading. Switch it back "
                       "on on the dashboard's Strategies page once the cause is fixed."})

    def _note_decision(self, name: str, sym: str, bar_open: datetime, reason: str, signal: bool = False) -> None:
        self._decisions[f"{name}:{sym}"] = {"candle_utc": f"{bar_open:%Y-%m-%d %H:%M}", "reason": reason,
                                             "signal": signal}

    def handle_signal(self, signal: Signal, cfg: StrategyConfig | None = None,
                      bars: pd.DataFrame | None = None, ask: bool = False) -> None:
        """Watch: paper. Approve (or ask=True, an AI idea that needs a Yes even in Auto): risk check, then a Yes/No
        approval request. Auto: risk check, then the order."""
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
            papered = self.repo.count_trades_by_strategy(self.day_start(now), ("paper",))
            n_today, used_by = daily_count(papered, signal, self.risk_cfg)
            guard = entry_guards(signal, spec, tick, self.risk_cfg, now, self.news, n_today, strict=False,
                                 used_by=used_by, rollover_utc=self.rollover_utc())
            if guard:
                logger.info("signal {} {} {} {} not papered: {}", signal.id, signal.strategy, signal.symbol,
                            signal.side.value, guard)
                self.repo.set_signal_status(signal.id, "blocked", guard)
                return
            self.paper.open(signal, tick, spread_points(tick, spec), risk_version=self.risk_cfg.version)
            self.repo.set_signal_status(signal.id, "paper")
            return

        e = self._entry(signal, cfg, bars, spec=spec, tick=tick)
        if e.live is None:
            self._signal_blocked(signal, event, e.reason)
            if e.force_off:
                self.modes.force_off(e.reason)
            return

        if mode is Mode.APPROVE or ask:
            if any(a.get("symbol") == signal.symbol for a in self.bus.pending_approvals()):
                self._signal_blocked(signal, event, "an approval for this symbol is already pending")
                return
            ttl = self.risk_cfg.approval_timeout_seconds
            self.bus.put_approval(signal.id, {**event, "volume": e.volume, "risk": e.reason,
                                              "strategy": signal.strategy, "expires_in": ttl}, ttl)
            self.repo.set_signal_status(signal.id, "pending", e.reason)
            self.bus.publish_event(EventType.APPROVAL_REQUEST, {**event, "volume": e.volume,
                                                                "risk": e.reason, "expires_in": ttl,
                                                                "chart": chart})
            return
        self.execute(e.live, e.volume, self._magic_for(signal.strategy), actor="bot", tick=e.tick)

    def _entry(self, signal: Signal, cfg: StrategyConfig | None = None, bars: pd.DataFrame | None = None, *,
               spec=None, tick=None, check_switch: bool = False) -> Entry:
        """The one entry decision of every order path (FR-54): a strategy signal in Approve or Auto, the Yes on an
        approval request, a confirmed setup and a manual trade. In this order: the pair's switch (`check_switch`:
        a Yes on a request made before a brake switched the pair off), the account's instruments, a spread pause,
        the price of NOW against the signal (drift), then the full risk check and the size. The size uses the
        volatility ratio on every path, so a Yes sends the size its request showed."""
        if self._terminal_unchecked_since is not None:
            return Entry(None, "the MT5 terminal has not answered since the reconnect; trying again",
                         stage="market")
        if check_switch and not self.bus.is_enabled(signal.strategy, signal.symbol):
            return Entry(None, f"{signal.strategy.replace('_', ' ')} {signal.symbol} was switched off since the "
                               "request", stage="market")
        if why := self.not_offered(signal.symbol, ai=signal.strategy == AI_STRATEGY, strategy=signal.strategy):
            return Entry(None, why, stage="market")
        spec = spec or self.client.spec(signal.symbol)
        tick = tick or self.client.tick(signal.symbol)
        if why := self.spread_paused_reason(signal.symbol):
            return Entry(None, why, stage="market")
        live, why = self._at_market(signal, spec, tick)
        if live is None:
            return Entry(None, why, stage="market")
        now = self.now()
        decision = check_entry(live, spec, tick, self.risk_cfg, self.account_state(now, signal.symbol), now,
                               self.news, self._loss_per_lot(live), atr_ratio=self._vol_ratio(signal, cfg, bars),
                               rollover_utc=self.rollover_utc())
        if not decision.allowed:
            return Entry(None, decision.reason, stage="risk", force_off=decision.verdict is Verdict.FORCE_OFF)
        return Entry(live, decision.reason, decision.volume, tick, stage="risk")

    def _vol_ratio(self, signal: Signal, cfg: StrategyConfig | None, bars: pd.DataFrame | None) -> float | None:
        """The adaptive risk's volatility ratio (FR-49, risk config adaptive.high_vol_atr_ratio): the strategy's
        current ATR over the median ATR of its history bars; read only when the owner set the ratio."""
        if not self.risk_cfg.adaptive.high_vol_atr_ratio:
            return None
        try:
            if bars is None or not len(bars):
                tf = (cfg or self.strat_cfgs.get(signal.strategy))
                if tf is None:
                    return None
                bars = closed_bars(self.client, signal.symbol, tf.timeframe,
                                   self.strategies[signal.strategy].history_bars(tf, signal.symbol), self.now())
            return vol_ratio(bars)
        except Exception as e:  # a missing ratio must never block the trade decision
            logger.warning("volatility ratio unavailable for {} {}: {}", signal.strategy, signal.symbol, e)
            return None

    def _at_market(self, signal: Signal, spec, tick) -> tuple[Signal | None, str]:
        """The signal re-anchored to the price of NOW with its own SL/TP, so it is sized on the real stop distance
        (FR-46, as approve() always did), or (None, why) when the price has drifted past max_entry_drift_r or
        crossed the stop or target since the signal (an executor's feed signal, a delayed loop step)."""
        why, _ = entry_drift(signal, spec, tick, self.risk_cfg)
        if why:
            return None, why
        live = replace(signal, entry=spec.round_price(tick.price_for(signal.side)))
        try:
            live.validate()
        except ValueError as e:
            return None, f"price crossed the stop or target since the signal ({e})"
        return live, ""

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
        if is_crypto(symbol):
            return False, f"{symbol}: {NO_CRYPTO}"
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

    # ------------------------------------------------------------------ owner-confirmed trades (FR-32, FR-33)

    def take_signal(self, signal: Signal, actor: str, cfg: StrategyConfig | None = None,
                    bars: pd.DataFrame | None = None) -> tuple[bool, str]:
        """A trade the owner confirmed (rule setup or AI idea): the confirmation is the approval, so Approve and
        Auto both send it after the full risk check and sizing; Off and Watch never place orders."""
        if not self.modes.places_orders:
            return False, f"mode is {self.modes.mode.value}: switch to Approve or Auto first"
        if is_crypto(signal.symbol):
            return False, f"{signal.symbol}: {NO_CRYPTO}"
        if why := self.not_offered(signal.symbol, strategy=signal.strategy):  # a client account's instruments
            return False, f"{why}; not sent"
        spec, tick = self.client.spec(signal.symbol), self.client.tick(signal.symbol)
        self.repo.add_signal(signal, self.modes.mode.value, "new")
        if bars is not None and len(bars):
            self._charts[signal.id] = chart_from_bars(bars, cfg.timeframe if cfg else signal.timeframe)
        event = {"signal_id": signal.id, "symbol": signal.symbol, "side": signal.side.value, "entry": signal.entry,
                 "sl": signal.sl, "tp": signal.tp, "reason": signal.reason, "mode": self.modes.mode.value,
                 "strategy": signal.strategy}
        self.bus.publish_event(EventType.SIGNAL, event)
        head = f"{signal.side.value.upper()} {signal.symbol} @ {signal.entry} sl {signal.sl} tp {signal.tp}"
        e = self._entry(signal, cfg, bars, spec=spec, tick=tick)
        if e.live is None:
            self._charts.pop(signal.id, None)
            self._signal_blocked(signal, event, e.reason)
            if e.force_off:
                self.modes.force_off(e.reason)
            return False, f"{head}: not sent ({e.reason})"
        self.repo.set_signal_status(signal.id, "approved", e.reason, decided_by=actor)
        ok = self.execute(e.live, e.volume, self._magic_for(signal.strategy), actor, tick=e.tick)
        return ok, f"{head}: " + (f"sent, {e.reason}" if ok else self._order_failed_text(signal.id))

    def _loss_per_lot(self, signal: Signal) -> float | None:
        try:
            return self.client.loss_per_lot(signal.symbol, signal.side.value, signal.entry, signal.sl)
        except Exception:
            return None

    def execute(self, signal: Signal, volume: float, magic: int, actor: str, tick=None) -> bool:
        """Send the order. `tick`: the quote the decision was made on (its spread is recorded; FR-46)."""
        if not self.modes.places_orders:
            self.repo.set_signal_status(signal.id, "blocked", f"mode is {self.modes.mode.value}")
            return False
        if crypto_refused(signal.symbol, signal.strategy):  # the last stop before MT5, whatever asked (FR-42/52)
            self.repo.set_signal_status(signal.id, "blocked", NO_CRYPTO)
            return False
        if signal.strategy == AI_STRATEGY and not ai_trading():  # FR-44: the last stop for an AI idea
            self.repo.set_signal_status(signal.id, "blocked", AI_RETIRED)
            return False
        spec = self.client.spec(signal.symbol)
        t0 = time.perf_counter()
        try:
            out = self.orders.open(signal, volume, magic, max_drift=max_drift_price(signal, spec, self.risk_cfg))
        except Exception as e:  # whatever failed, the signal is never left looking undecided (FR-54)
            self.repo.set_signal_status(signal.id, "failed", f"error while sending: {e}"[:200])
            raise
        latency_ms = int((time.perf_counter() - t0) * 1000)
        if out.unknown:  # the bridge failed during order_send: the reconciler adopts the position if it exists
            self.repo.set_signal_status(signal.id, "unknown", out.message)
            self._error("orders", f"open {signal.symbol}: {out.message}", {"signal_id": signal.id})
            self.bus.publish_event(EventType.ALERT, {
                "title": f"Order result unknown: {signal.side.value.upper()} {signal.symbol}",
                "message": "The MT5 bridge failed while sending the order. The bot checks with the broker when the "
                           "link is back: a filled order is adopted into the journal, otherwise nothing was opened."})
            return False
        if not out.ok:
            logger.warning("signal {} {} {} {}: order failed: {}", signal.id, signal.strategy, signal.symbol,
                           signal.side.value, out.message)
            self.repo.set_signal_status(signal.id, "failed", out.message)
            self._error("orders", f"open {signal.symbol} failed: {out.message}", {"signal_id": signal.id})
            if out.needs_owner:
                self.modes.force_off(f"terminal refuses trading ({rc.name(out.retcode)}): enable Algo Trading")
            elif out.retcode == rc.LOCAL_ACCOUNT_REFUSED:  # wrong MT5 login, or a live account that is not allowed
                self.modes.force_off(out.message)
            return False
        if tick is not None:
            spread = spread_points(tick, spec)  # the spread the trade was decided on, not the one after the fill
        else:
            try:  # the order is filled: a failing quote must not keep it out of the journal
                spread = spread_points(self.client.tick(signal.symbol), spec)
            except AdapterError:
                spread = None
        slippage = round((out.price - signal.entry) * signal.side.sign / spec.point, 1)
        trade_id = self.repo.open_trade(
            kind="live", signal_id=signal.id, strategy=signal.strategy, config_version=signal.config_version,
            risk_config_version=self.risk_cfg.version,
            symbol=signal.symbol, side=signal.side.value, magic=magic, position_ticket=out.ticket, volume=out.volume,
            open_time=self.now(), open_price=out.price, requested_price=signal.entry, sl=spec.round_price(signal.sl),
            tp=spec.round_price(signal.tp), initial_sl=spec.round_price(signal.sl), expires_at=signal.expires_at,
            spread_at_entry=spread, slippage_points=slippage, latency_ms=latency_ms, attempts=out.attempts)
        self._pnl_cache = None  # a new open trade: its equity at entry joins the loss limits' input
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
        positions = self.client.positions(set(self.magics))
        open_tickets = {p.ticket for p in positions}
        for key in [k for k in self._retries if k[0] not in open_tickets]:  # the position is gone: nothing to retry
            del self._retries[key]
        for ticket in [k for k in self._managed if k not in open_tickets]:
            del self._managed[ticket]
        mine = [trades[p.ticket] for p in positions if p.ticket in trades]
        exits = [t.expires_at for t in mine if t.expires_at is not None]
        self._managing = {"positions": len(mine),
                          "next_time_exit": min(exits).isoformat() if exits else None} if mine else None
        for p in positions:
            t = trades.get(p.ticket)
            if t is None:
                continue
            if t.expires_at is not None and now >= t.expires_at:
                self._try_close(p, "time", now)
                continue
            cfg = self.strat_cfgs.get(self.magics.get(p.magic, ""))
            if cfg is None:
                continue
            mgmt = getattr(cfg.params_for(p.symbol), "management", None)
            if mgmt is None or not mgmt.enabled:
                continue
            spec, tick = self.client.spec(p.symbol), self.client.tick(p.symbol)
            price = tick.price_for(p.side, closing=True)
            tf = timedelta(seconds=Timeframe(cfg.timeframe).seconds)
            # FR-48 partial take-profit: once, when the position still has its full size and at least two minimum
            # lots; the rest keeps its SL/TP
            if mgmt.partial_tp_r is not None and p.volume >= t.volume - 1e-9 and p.volume >= 2 * spec.volume_min \
                    and profit_r(p.side, p.price_open, t.initial_sl, price) >= mgmt.partial_tp_r:
                step = Decimal(str(spec.volume_step))
                lots = float((Decimal(str(p.volume * mgmt.partial_fraction)) / step).to_integral_value(ROUND_FLOOR)
                             * step)
                if spec.volume_min <= lots < p.volume:
                    if not self._retry_due((p.ticket, "partial")):
                        continue
                    out = self.orders.close(p, t.signal_id, volume=lots)
                    if out.ok:
                        self._retry_done((p.ticket, "partial"))
                        logger.info("trade {} partial take-profit: {} of {} lots at {}", t.id, lots, p.volume,
                                    out.price)
                        self.repo.audit("system", "bot", "partial_close", {"trade_id": t.id, "lots": lots,
                                                                           "price": out.price})
                    else:
                        self._retry_failed((p.ticket, "partial"), f"partial close of {p.symbol} {p.ticket}", out)
                    continue
            if mgmt.stale_after_bars is None and mgmt.breakeven_at_r is None and mgmt.trail_atr_mult is None:
                continue
            # FR-56: the stale exit, break-even and trailing run once per CLOSED M1 bar in bot.fills.TradeManager,
            # exactly as the backtester and the paper tracker run them. They used to run on every tick, 0.5 s
            # apart, with ATR(14) whatever the strategy's period: stops moved earlier than anything the lab tested.
            st = self._managed.get(p.ticket)
            if st is None:  # first sight (a new trade, or after a restart): from the stop the broker holds now
                st = self._managed[p.ticket] = Managed(
                    TradeManager(p.side, p.price_open, t.initial_sl, mgmt, open_time=p.time, tf=tf,
                                 round_price=spec.round_price, sl=p.sl or t.initial_sl),
                    last=pd.Timestamp(now).floor("min").to_pydatetime())
            mgr = st.mgr
            if p.sl and (p.sl - mgr.sl) * p.side.sign > 0:  # tightened by hand at the broker: start from there
                mgr.sl = p.sl
            if now - st.last >= timedelta(minutes=1):
                m1 = self.client.bars_range(p.symbol, "M1", st.last, now)
                m1 = m1[(m1.index >= pd.Timestamp(st.last)) & (m1.index + timedelta(minutes=1) <= pd.Timestamp(now))]
                atr_of = self._strategy_atr(self.magics.get(p.magic, ""), p.symbol, cfg, now) \
                    if mgmt.trail_atr_mult is not None and len(m1) else None
                is_stale = False
                for ts, r in m1.iterrows():
                    bar_end = ts.to_pydatetime() + timedelta(minutes=1)
                    close_px = float(r["close"]) + (float(r["spread"]) * spec.point if p.side is Side.SELL else 0.0)
                    if mgr.after_bar(bar_end, close_px, atr_of.at(bar_end) if atr_of is not None else None) == "stale":
                        is_stale = True
                        break
                if len(m1):
                    st.last = m1.index[-1].to_pydatetime() + timedelta(minutes=1)
                if is_stale:
                    self._try_close(p, "stale", now)
                    continue
            want = spec.round_price(mgr.sl)
            held = spec.round_price(p.sl) if p.sl else None
            # one modify, and only when the stop the broker holds really differs after rounding and would improve
            if (held is None or (want - held) * p.side.sign > 0) and self._retry_due((p.ticket, "modify")):
                out = self.orders.modify(p, want, p.tp, t.signal_id)
                if out.ok:
                    self._retry_done((p.ticket, "modify"))
                    self.repo.update_trade(t.id, sl=want)
                else:  # a stop too close to the price (our own refusal) is ordinary: wait, no error row
                    self._retry_failed((p.ticket, "modify"), f"stop move of {p.symbol} {p.ticket}", out,
                                       record=out.retcode != rc.LOCAL_REFUSED)

    def _strategy_atr(self, strategy: str, symbol: str, cfg: StrategyConfig, now: datetime) -> AtrAsOf | None:
        """The ATR of the strategy's own timeframe and `atr_period`, as known at any moment (bot.indicators
        AtrAsOf): what a trailing stop's distance is measured in, live, in paper trades and in the backtester."""
        key, w = (strategy, symbol), self.wall()
        cached = self._atr_asof.get(key)
        if cached is not None and w - cached[0] < ATR_REREAD_S:
            return cached[1]
        period = int(getattr(cfg.params_for(symbol), "atr_period", 14) or 14)
        bars = closed_bars(self.client, symbol, cfg.timeframe, max(50, 20 * period), now)
        out = AtrAsOf(bars, Timeframe(cfg.timeframe).seconds, period) if len(bars) > period else None
        self._atr_asof[key] = (w, out)
        return out

    def _management(self, strategy: str, symbol: str) -> tuple | None:
        """(Management, the ATR of the strategy timeframe as known at any moment, the timeframe) for paper trades
        of a strategy with any management rule (break-even, trailing, partial take-profit, stale exit)."""
        cfg = self.strat_cfgs.get(strategy)
        m = getattr(cfg.params_for(symbol), "management", None) if cfg is not None else None
        if m is None or not m.enabled:
            return None
        a = self._strategy_atr(strategy, symbol, cfg, self.now()) if m.trail_atr_mult is not None else None
        return m, a, timedelta(seconds=Timeframe(cfg.timeframe).seconds)

    def close_position(self, p: Position, reason: str) -> bool:
        """Close now (Stop-and-close, Close all): always sent, every failure recorded."""
        out = self.orders.close(p, signal_id_from_comment(p.comment))
        if out.ok:
            self._retry_done((p.ticket, "close"))
            self._note_close(p.ticket, reason, out.requested)
        else:
            self._error("orders", f"close {p.ticket} failed: {out.message}")
        return out.ok

    def _note_close(self, ticket: int, reason: str, requested: float | None) -> None:
        """Why the bot closed this position, for the journal: in memory for the reconciler, and on the bus so a
        restart before the close is journalled does not lose it (FR-57)."""
        self.reconciler.pending_reasons[ticket] = reason
        if requested:
            self.reconciler.pending_requested[ticket] = requested
        try:
            self.bus.remember_close(ticket, reason, requested or None)
        except Exception as e:  # the journal still gets the broker's own reason
            logger.error("could not keep the close reason of {}: {}", ticket, e)

    def _restore_closes(self) -> None:
        """After a start: the closes a previous run sent but had not journalled yet."""
        try:
            kept = self.bus.remembered_closes()
        except Exception as e:
            logger.error("could not read the kept close reasons: {}", e)
            return
        for ticket, c in kept.items():
            self.reconciler.pending_reasons.setdefault(ticket, c.get("reason"))
            if c.get("requested"):
                self.reconciler.pending_requested.setdefault(ticket, c["requested"])

    def can_close_now(self, symbol: str, now: datetime) -> bool:
        """Whether a close can fill: crypto always, anything else while forex is open. Not the weekend rule (its
        Friday cut-off for entries comes before the market's close, and a due exit must still go out then)."""
        try:
            if self.client.spec(symbol).is_crypto:
                return True
        except (AdapterError, KeyError):
            return True  # unknown: try, the broker answers
        return forex_open(now)

    def _try_close(self, p: Position, reason: str, now: datetime) -> bool:
        """A close the bot decided by itself (time exit, stale exit). A closed market waits for its open; a failed
        close is tried again with a growing wait, with one error row and one alert per episode (FR-54)."""
        key = (p.ticket, "close")
        if not self._retry_due(key):
            return False
        if not self.can_close_now(p.symbol, now):
            r = self._retries.get(key)
            if r is None:
                logger.info("{} exit of {} {} waits for the market to open", reason, p.symbol, p.ticket)
                r = self._retries[key] = Retry(f"{reason} exit of {p.symbol} {p.ticket}", self.wall(), 0.0)
            r.last_error, r.next_at = "market closed", self.wall() + RETRY_BACKOFF_S[-1]
            return False
        out = self.orders.close(p, signal_id_from_comment(p.comment))
        if out.ok:
            self._retry_done(key)
            self._note_close(p.ticket, reason, out.requested)
            return True
        first = key not in self._retries or self._retries[key].attempts == 0
        self._retry_failed(key, f"{reason} exit of {p.symbol} {p.ticket}", out)
        if first:
            self.bus.publish_event(EventType.ALERT, {
                "title": f"Could not close {p.symbol} ({reason} exit)",
                "message": f"{out.message}. The bot keeps trying, at most once a minute, and the position keeps its "
                           "SL/TP at the broker meanwhile."})
        return False

    def _forget_closes(self, closed: list[dict]) -> None:
        for info in closed:
            if info.get("ticket") is not None:
                try:
                    self.bus.forget_close(int(info["ticket"]))
                except Exception as e:
                    logger.error("could not clear the kept close reason of {}: {}", info.get("ticket"), e)

    def _retrying(self, w: float) -> list[dict]:
        """The position actions that keep failing, for the published state."""
        return [{"ticket": k[0], "kind": k[1], "what": r.what, "attempts": r.attempts, "last_error": r.last_error,
                 "for_s": round(w - r.since), "next_try_in_s": max(0, round(r.next_at - w))}
                for k, r in self._retries.items()]

    def _retry_due(self, key: tuple[int, str]) -> bool:
        r = self._retries.get(key)
        return r is None or self.wall() >= r.next_at

    def _retry_failed(self, key: tuple[int, str], what: str, out, record: bool = True) -> None:
        """Note a failed position action and when to try again; the error row is written once per episode."""
        w = self.wall()
        r = self._retries.get(key)
        if r is None:
            r = self._retries[key] = Retry(what, w, w)
        if r.attempts == 0 and record:
            self._error("orders", f"{what} failed: {out.message}")
        r.attempts += 1
        r.last_error = out.message
        closed = out.retcode == rc.MARKET_CLOSED
        r.next_at = w + (RETRY_BACKOFF_S[-1] if closed else RETRY_BACKOFF_S[min(r.attempts, len(RETRY_BACKOFF_S)) - 1])

    def _retry_done(self, key: tuple[int, str]) -> None:
        r = self._retries.pop(key, None)
        if r is not None and r.attempts:
            logger.info("{} went through after {} failed attempt(s)", r.what, r.attempts)
            self.repo.audit("system", "bot", "retry_resolved", {"what": r.what, "attempts": r.attempts,
                                                                "waited_s": round(self.wall() - r.since)})

    def close_all(self, reason: str) -> tuple[int, int]:
        positions = self.client.positions(set(self.magics))
        ok = sum(self.close_position(p, reason) for p in positions)
        self.reconcile(self.now())
        return ok, len(positions)

    def reconcile(self, now: datetime) -> None:
        rep = self.reconciler.run(now)
        self.last_report = rep
        self._forget_closes(rep.closed)
        if rep.closed or rep.adopted:
            self._pnl_cache = None  # the bot's own results changed: the loss limits read them again
        self._announce_adopted(rep.adopted)
        for info in rep.closed:
            self.bus.publish_event(EventType.TRADE_CLOSED, info)
            if info.get("signal_id"):
                self.repo.set_signal_status(info["signal_id"], "filled", f"closed: {info['close_reason']}")
            self._check_strategy_pause(info, now)
        if rep.unexplained:
            tickets = [p.ticket for p in rep.unexplained]
            self._error("reconciler", f"unexplained positions {tickets}")
            self.modes.force_off(f"reconciler found positions it cannot explain: {tickets}")

    # ------------------------------------------------------------------ brakes per strategy and pair (FR-49)

    def _pause_strategy(self, strategy: str, symbol: str, why: str, action: str) -> None:
        """Switch a strategy-pair off by itself (the administrator switches it back on on Strategies), audited."""
        if not self.bus.is_enabled(strategy, symbol):
            return
        self.bus.set_switch(strategy, symbol, False)
        self.repo.audit("system", "bot", action, {"strategy": strategy, "symbol": symbol, "reason": why})
        logger.warning("{} {} switched off: {}", strategy, symbol, why)
        self.bus.publish_event(EventType.ALERT, {
            "title": f"{strategy.replace('_', ' ')} {symbol} switched off",
            "message": f"{why}. Its open trades keep their SL/TP and the other pairs trade on. Switch it back on "
                       "on the dashboard's Strategies page when you have looked at it."})

    def _check_strategy_pause(self, closed: dict, now: datetime) -> None:
        """After a closed live trade: the pair's consecutive losses and today's summed R against strategy_pause."""
        sp = self.risk_cfg.strategy_pause
        if sp.max_consecutive_losses is None and sp.max_daily_loss_r is None:
            return
        trade = self.repo.get_trade(closed["trade_id"]) if closed.get("trade_id") is not None else None
        if trade is None or trade.strategy in (AI_STRATEGY, MANUAL_STRATEGY):
            return
        recent = self.repo.trades(kind="live", status="closed", strategy=trade.strategy, symbol=trade.symbol, limit=50,
                                  with_chart=False)  # results only: the charts are never read here (FR-57)
        recent.sort(key=lambda t: t.close_time or t.open_time, reverse=True)

        def net(t) -> float:
            return (t.profit or 0.0) + (t.commission or 0.0) + (t.swap or 0.0)

        if sp.max_consecutive_losses is not None:
            run = 0
            for t in recent:
                if net(t) < 0:
                    run += 1
                else:
                    break
            if run >= sp.max_consecutive_losses:
                self._pause_strategy(trade.strategy, trade.symbol, f"{run} losing trades in a row (limit "
                                     f"{sp.max_consecutive_losses})", "strategy_paused_losses")
                return
        if sp.max_daily_loss_r is not None:
            start = self.day_start(now)
            day_r = sum((t.r_multiple or 0.0) for t in recent if t.close_time is not None and t.close_time >= start)
            if day_r <= -sp.max_daily_loss_r:
                self._pause_strategy(trade.strategy, trade.symbol, f"{day_r:+.2f}R today (limit "
                                     f"-{sp.max_daily_loss_r:g}R)", "strategy_paused_daily_r")

    def _daily_drift_check(self, now: datetime, day: datetime | None = None) -> None:
        """FR-49: once a trading day, switch off the live strategy-pairs whose results are significantly below
        their backtest (bot.analytics.scorecards), when the owner enabled drift_auto_pause. It also runs on the
        first day after a start (FR-54: a bot restarted every day used to never run it); the audit row of the day
        keeps a restart on the same day from running it twice."""
        if not self.risk_cfg.drift_auto_pause:
            return
        day = day or self.day_start(now)
        try:
            from bot.analytics.scorecards import drift_check

            last = self.repo.audit_log(limit=1, action="drift_check")
            if last and (last[0].details or {}).get("day") == day.isoformat():
                return
            rows = drift_check(self.repo, self.risk_cfg.drift_tolerance, now)
            self.repo.audit("system", "bot", "drift_check", {"day": day.isoformat(), "rows": len(rows)})
        except Exception as e:  # a failing check must never stop the loop
            logger.error("drift check failed: {}", e)
            return
        for r in rows:
            if r.get("kind") == "live" and r.get("significant") and r["strategy"] not in (AI_STRATEGY, MANUAL_STRATEGY):
                self._pause_strategy(r["strategy"], r["symbol"],
                                     f"live average {r.get('avg_r'):+.2f}R over {r['trades']} trades is "
                                     f"significantly below the backtest's {r.get('bt_avg_r'):+.2f}R",
                                     "strategy_paused_drift")

    def _announce_adopted(self, adopted: list[dict]) -> None:
        for a in adopted:
            self._error("reconciler", f"adopted position {a['ticket']} ({a['strategy']} {a['symbol']}): its order "
                                      "result was lost", a)
            self.bus.publish_event(EventType.ALERT, {
                "title": f"Trade adopted: {a['side'].upper()} {a['symbol']} ({a['strategy']})",
                "message": f"Position {a['ticket']} ({a['volume']} lots @ {a['price']}) was filled at the broker but "
                           "its order result was lost; it is now in the journal with its SL/TP and managed as usual."})

    # ------------------------------------------------------------------ approvals

    def expire_approvals(self) -> None:
        for sid in self.bus.expired_approval_ids():
            self.repo.set_signal_status(sid, "expired", "no answer before the approval timeout")
            self._approval_resolved(sid, "expired")

    def _approval_resolved(self, signal_id: str, result: str, by: str | None = None, row=None) -> None:
        """Announce what became of an approval request, naming the trade (side and symbol), so the message people
        read is "Trade idea BUY EURUSD expired" and not an internal id (FR-54)."""
        data: dict = {"signal_id": signal_id, "result": result}
        if by:
            data["by"] = by
        try:
            row = row or self.repo.get_signal(signal_id)
        except Exception:
            row = None
        if row is not None:
            data.update(symbol=row.symbol, side=row.side, strategy=row.strategy)
        self.bus.publish_event(EventType.APPROVAL_RESOLVED, data)

    def approve(self, signal_id: str, actor: str) -> tuple[bool, str]:
        if not self.client.connected:
            return False, "MT5 not connected; try again when the link is back"
        pending = self.bus.take_approval(signal_id)
        if pending is None:
            return False, "approval expired or already handled"
        row = self.repo.get_signal(signal_id)
        if row is None:
            return False, "unknown signal"
        why = AI_RETIRED if row.strategy == AI_STRATEGY and not ai_trading() else \
            self.not_offered(row.symbol, ai=row.strategy == AI_STRATEGY, strategy=row.strategy)
        if why:
            self.repo.set_signal_status(signal_id, "rejected", why)
            return False, why + "; not sent"
        if not self.modes.places_orders:  # Auto too: an AI idea asks Yes/No in Auto as well
            self.repo.set_signal_status(signal_id, "rejected", f"mode changed to {self.modes.mode.value}")
            return False, f"mode is {self.modes.mode.value}: switch to Approve or Auto first"
        signal = Signal(strategy=row.strategy, symbol=row.symbol, side=Side(row.side), entry=row.entry, sl=row.sl,
                        tp=row.tp, reason=row.reason, bar_time=row.bar_time, expires_at=row.expires_at,
                        config_version=row.config_version, timeframe=row.timeframe, created_at=row.created_at,
                        id=row.id, published_id=row.published_id)
        # re-validate against the market NOW (switch, price, spread, limits) before sending; size and send at the
        # price of NOW with the signal's SL/TP: the risk is what the owner approved
        try:
            e = self._entry(signal, check_switch=True)
        except Exception as x:  # the request is used up: never leave its signal looking as if it still waits
            self.repo.set_signal_status(signal_id, "failed", f"error while checking the entry: {x}"[:200])
            raise
        if e.live is None:
            if e.stage == "risk":
                self.repo.set_signal_status(signal_id, "blocked", e.reason)
                if e.force_off:
                    self.modes.force_off(e.reason)
                return False, e.reason
            self.repo.set_signal_status(signal_id, "rejected", e.reason)
            return False, e.reason + "; not sent"
        self.repo.set_signal_status(signal_id, "approved", decided_by=actor)
        ok = self.execute(e.live, e.volume, self._magic_for(signal.strategy), actor, tick=e.tick)
        self._approval_resolved(signal_id, "sent" if ok else "failed", actor, row)
        return ok, "order sent" if ok else self._order_failed_text(signal_id)

    def _order_failed_text(self, signal_id: str) -> str:
        """"order failed: <why>" from the signal's recorded reason, so the person who tapped (a client too, who
        cannot open the Errors page) reads what happened."""
        try:
            row = self.repo.get_signal(signal_id)
        except Exception:
            row = None
        why = (row.status_reason or "") if row is not None and row.status in ("failed", "unknown", "blocked") else ""
        return f"order failed: {why}" if why else "order failed"

    def reject(self, signal_id: str, actor: str) -> tuple[bool, str]:
        if self.bus.take_approval(signal_id) is None:
            return False, "approval expired or already handled"
        self.repo.set_signal_status(signal_id, "rejected", f"rejected by {actor}", decided_by=actor)
        self._approval_resolved(signal_id, "rejected", actor)
        return True, "rejected"

    # ------------------------------------------------------------------ commands

    def process_commands(self) -> None:
        if self._ps is None:
            return
        try:
            commands = self.bus.poll_commands(self._ps)
        except Exception as e:
            logger.error("command poll failed: {}", e)
            self._infra_down("redis command channel", e)
            return
        for cmd in commands:
            self.handle_command(cmd)

    def handle_command(self, cmd: Command) -> Ack:
        try:
            self.repo.audit(cmd.actor, cmd.source, f"cmd:{cmd.type.value}", cmd.args)
        except Exception as e:
            logger.error("audit failed: {}", e)
        data: dict = {}
        try:
            ok, msg, *rest = self._dispatch(cmd)
            data = rest[0] if rest else {}
        except AdapterError as e:  # an MT5 call failed mid-command: the connection grace decides, as in the loop
            logger.warning("command {} interrupted by an MT5 error: {}", cmd.type.value, e)
            self._error("mt5", f"command {cmd.type.value}: {e}")
            ok, msg = False, f"MT5 call failed: {e}"
        except INFRA_ERRORS as e:  # Redis/Postgres unreachable: infra_grace_seconds decides, as in the loop
            self._infra_down("redis" if isinstance(e, redis.exceptions.RedisError) else "database", e)
            ok, msg = False, "the database or Redis did not answer; check the status before repeating it"
        except Exception as e:
            logger.exception("command {} failed", cmd.type)
            self._error("commands", f"{cmd.type.value} failed: {e}")
            if cmd.type in ORDER_COMMANDS:  # a fault in an order path never leaves trading on (as _safe_step)
                self.modes.force_off(f"command {cmd.type.value} failed: {e}")
            ok, msg = False, f"error: {e}"
        ack = Ack(cmd.id, ok, msg, {**data, "mode": self.modes.mode.value})
        self.bus.ack(ack)
        self.publish_state(force=True)
        return ack

    def _dispatch(self, cmd: Command) -> tuple[bool, str] | tuple[bool, str, dict]:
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
            return True, ("stopped; open positions keep their SL/TP and the bot still manages them (time exits "
                          "and stop moves), it opens nothing new")
        if cmd.type is CommandType.CLOSE_ALL:
            if not self.client.connected:
                return False, "MT5 not connected"
            ok, n = self.close_all("close_all")
            return ok == n, f"closed {ok}/{n} position(s)"
        if cmd.type is CommandType.APPROVE:
            return self.approve(str(a.get("signal_id", "")), cmd.actor)
        if cmd.type is CommandType.REJECT:
            return self.reject(str(a.get("signal_id", "")), cmd.actor)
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
                return True, "no strategy is enabled for any symbol"
            zones = sum(len(i.get("zones", [])) for i in items if i.get("kind") != "levels")
            fresh = f", {zones} fresh zone(s)" if any(i.get("kind") != "levels" for i in items) else ""
            return True, f"{len(items)} strategy/symbol pair(s){fresh}; plan follows"
        if cmd.type is CommandType.MANUAL_TRADE:
            return self.manual_trade(str(a.get("symbol", "")), str(a.get("side", "")), a.get("stop_points"),
                                     cmd.actor)
        if cmd.type is CommandType.ANALYZE:
            data = self.analyze(str(a.get("symbol", "")))
            return "error" not in data, data.get("error") or f"{data['symbol']} analysed", data
        if cmd.type is CommandType.EXECUTE_SETUP:
            return self.execute_setup(str(a.get("setup_id") or ""), cmd.actor)
        if cmd.type is CommandType.AI_TRADE:
            return self.ai_trade(a, cmd.actor)
        if cmd.type is CommandType.AI_AUTO:
            return self.set_ai_auto(bool(a.get("enabled")), cmd.actor, cmd.source)
        if cmd.type is CommandType.AI_PAPER:
            return self.ai_paper(a)
        if cmd.type is CommandType.AI_ENTRY:
            return self.ai_entry(a)
        if cmd.type is CommandType.PING:
            return True, "pong"
        return False, f"unknown command {cmd.type}"

    def _recheck_preconditions(self, why: str) -> str | None:
        """After a switch, a config reload or a reconnect: a trading mode whose preconditions no longer hold
        (risk settings missing for an enabled symbol, Algo Trading off) falls back to Off with the reason,
        instead of every later signal being blocked silently. A terminal that cannot be READ (a passing IPC error
        just after a reconnect) is not such a reason: the mode is kept and the terminal read again (FR-58)."""
        if not self.modes.trading:
            return None
        problem = self._mode_precondition(self.modes.mode, transient_ok=True)
        if problem:
            logger.warning("mode {} no longer allowed after {}: {}", self.modes.mode.value, why, problem)
            self.modes.force_off(f"{problem} (after {why})")
        return problem

    def _mode_precondition(self, to: Mode, transient_ok: bool = False) -> str | None:
        """Why the mode `to` may not be used now, else None. A change you ask for is strict: a terminal that
        cannot be read refuses it. With `transient_ok` (re-checking a mode already chosen) an unreadable terminal
        only starts the re-check of recheck_terminal(); a terminal that answers "Algo Trading off" is a reason."""
        if not self.client.connected:
            return "MT5 is not connected"
        if to in (Mode.APPROVE, Mode.AUTO):
            missing = self.risk_cfg.missing(self.enabled_symbols())
            if missing:
                return "risk settings not set by the administrator: " + ", ".join(missing)
            try:
                term = self.client.terminal_info()
            except Exception as e:
                if transient_ok and self.risk_cfg.connection_grace_seconds:
                    if self._terminal_unchecked_since is None:
                        self._terminal_unchecked_since = self.wall()
                        logger.warning("terminal check failed ({}): keeping mode {}, no new entries, reading it "
                                       "again for up to {} s", e, to.value, self.risk_cfg.connection_grace_seconds)
                    return None
                return f"terminal check failed: {e}"
            self._terminal_unchecked_since = None
            if not term.trade_allowed:
                return "Algo Trading is disabled in the MT5 terminal"
        return None

    def recheck_terminal(self) -> None:
        """While the terminal has not answered since a reconnect: read it again every 5 s. It answers: entries
        resume (or, Algo Trading off, the bot falls back to Off); still silent after connection_grace_seconds:
        Off, with the reason. It used to fall back to Off at the first failed read (4 Nov 2026)."""
        since = self._terminal_unchecked_since
        if since is None:
            return
        if not self.modes.trading:
            self._terminal_unchecked_since = None
            return
        w = self.wall()
        if w - self.t.terminal < 5:
            return
        self.t.terminal = w
        grace = self.risk_cfg.connection_grace_seconds
        try:
            term = self.client.terminal_info()
        except Exception as e:
            if w - since >= grace:
                self._terminal_unchecked_since = None
                self.modes.force_off(f"the MT5 terminal could not be checked for more than {grace} s: {e}")
            return
        self._terminal_unchecked_since = None
        if not term.trade_allowed:
            self.modes.force_off("Algo Trading is disabled in the MT5 terminal (after reconnect)")
            return
        logger.info("terminal answers again after {:.0f} s: entries resume", w - since)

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
        state: dict = {"ts": w, "published_at": datetime.now(UTC).isoformat(),
                       "mode": self.modes.mode.value, "connected": self.client.connected,
                       # FR-55: why it is Off, what it still does in Off, and closes it keeps trying
                       "off_reason": self.modes.off_reason(),
                       "managing_in_off": self._managing if self.modes.mode is Mode.OFF else None,
                       "close_retrying": self._retrying(w),
                       "bridge": self.client.adapter.name, "switches": self.bus.switches(),
                       "configs": {**{n: c.version for n, c in self.strat_cfgs.items()}, "risk": self.risk_cfg.version},
                       "risk_missing": self.risk_cfg.missing(self.enabled_symbols()) if self.strat_cfgs else [],
                       "pending_approvals": len(self.bus.pending_approvals()),
                       "connection_lost_for_s": (round(w - self._down_since, 1) if self._down_since is not None
                                                 else None),
                       "connection_grace_s": self.risk_cfg.connection_grace_seconds,
                       "decisions": dict(self._decisions), "enabled_symbols": self.enabled_symbols(),
                       "calendar": self.calendar_events(), "news_guard": self.risk_cfg.news.model_dump(),
                       "news_status": self.news_status(),
                       "watchlist": self._watchlist(), "ai_auto": self.ai_auto,
                       "limits": self._limits_state(),
                       "ai_limits": self._limits_state(),  # its name before FR-57 (it holds the rule limits too)
                       # execution fidelity (FR-46): pairs paused for a wide spread, candles seen too late, the
                       # rollover the time exits follow and the day the limits run on
                       "spread_paused": {s: t.isoformat() for s, t in self._spread_paused.items()},
                       "missed_candles": self.candles.missed_total,
                       "disconnects_today": self._disconnects_today,
                       "rollover_utc": self._rollover or self.rollover_utc(),
                       "trading_day": self.risk_cfg.trading_day,
                       "ai_entries": self.entries_state(),
                       "scalping": [s for name, c in self.strat_cfgs.items() if name in SCALP_STRATEGIES
                                    for s in c.symbols if self.bus.is_enabled(name, s)],
                       "instruments": {"offered": sorted(self.offered) if self.offered is not None else None,
                                       "ai": sorted(self.ai_symbols) if self.ai_symbols is not None else None}}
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
                              "pnl": st.bot_pnl_today, "pnl_pct": st.bot_day_pct,
                              "account_change": round(acc.equity - st.day_start_equity, 2),
                              "bot_drawdown": st.bot_drawdown,
                              "daily_loss_pct": round(st.daily_loss_pct, 3), "drawdown_pct": round(st.drawdown_pct, 3),
                              "peak_equity": st.peak_equity, "trades_today": st.trades_today,
                              "ai_trades_today": st.ai_trades_today, "scalp_trades_today": st.scalp_trades_today},
                    "risk_budget": {"daily_loss_used": (round(st.daily_loss_pct / lim.max_daily_loss_pct, 3)
                                                        if lim.max_daily_loss_pct else None),
                                    "drawdown_used": (round(st.drawdown_pct / lim.max_drawdown_pct, 3)
                                                      if lim.max_drawdown_pct else None),
                                    # FR-49 brakes, published when the owner set them (FR-51 Live risk budget)
                                    "weekly_loss_used": (round(st.weekly_loss_pct / self.risk_cfg.max_weekly_loss_pct,
                                                               3) if self.risk_cfg.max_weekly_loss_pct else None),
                                    "weekly_loss_pct": (round(st.weekly_loss_pct, 3)
                                                        if self.risk_cfg.max_weekly_loss_pct else None),
                                    "open_risk_used": (round(st.open_risk_pct / self.risk_cfg.max_open_risk_pct, 3)
                                                       if self.risk_cfg.max_open_risk_pct else None),
                                    "open_risk_pct": (st.open_risk_pct if self.risk_cfg.max_open_risk_pct
                                                      else None),
                                    "open_trades": st.open_total, "max_open_trades": lim.max_open_trades_total},
                    "quotes": self._quotes(),
                })
            except Exception as e:
                state["state_error"] = str(e)
        try:
            self.bus.write_state(state)
            self.bus.publish_event(EventType.STATE, {"mode": state["mode"], "connected": state["connected"]})
        except Exception as e:
            logger.error("publish state failed: {}", e)

    def _limits_state(self) -> dict:
        """How often the bot may trade, as the administrator set it (shown on Live and read by the assistant)."""
        return {**self.risk_cfg.ai.model_dump(),
                "rule_trades_per_day": self.risk_cfg.max_trades_per_symbol_per_day,
                "rule_trades_scope": self.risk_cfg.trades_per_day_scope,
                "scalp_trades_per_day": self.risk_cfg.scalp_trades_per_symbol_per_day,
                "max_open_per_symbol": self.risk_cfg.limits.max_open_trades_per_symbol}

    def _quote(self, sym: str) -> dict:
        spec = self.client.spec(sym)  # first: reading the spec adds the pair to the terminal's Market Watch
        t = self.client.tick(sym)
        return {"bid": t.bid, "ask": t.ask, "spread_pts": spread_points(t, spec),
                "max_spread": self.risk_cfg.symbol(sym).max_spread_points}

    def _quotes(self) -> dict[str, dict]:
        """Market watch: the enabled pairs every time; the other watchlist pairs (AI-only) at most every
        EXTRA_QUOTE_S (every call crosses the Wine bridge: NFR-9). A pair this account's broker cannot price
        (SymbolUnavailable, which keeps the link up, or an unknown name) is left out; a link failure propagates."""
        enabled = set(self.enabled_symbols())
        out = {}
        for sym in sorted(enabled):
            try:
                out[sym] = self._quote(sym)
            except (SymbolUnavailable, KeyError):
                continue
        w = self.wall()
        for sym in sorted(set(self._watchlist()) - enabled):
            at, q = self._extra_quotes.get(sym, (-1e18, None))
            if w - at >= EXTRA_QUOTE_S:
                try:
                    q = self._quote(sym)
                except (SymbolUnavailable, KeyError):
                    q = None
                self._extra_quotes[sym] = (w, q)
            if q is not None:
                out[sym] = q
        return out

    def _error(self, component: str, message: str, details: dict | None = None) -> None:
        try:
            self.repo.add_error(component, message, details)
            self.bus.publish_event(EventType.ERROR, {"component": component, "message": message})
        except Exception as e:
            logger.error("could not record error: {}", e)
