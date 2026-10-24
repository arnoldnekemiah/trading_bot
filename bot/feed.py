"""Published signal feed (multi-account).

The central signal engine (`bot/signal_engine.py`) publishes each signal once; every account's executor reads the
global stream with its own cursor (`bot/bus.py`) and turns each entry into its own `Signal`, with a fresh id and
`published_id` pointing back to the central one. The executor then handles it exactly like a signal from a local
strategy: its own mode, sizing, guards, approvals and orders.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from loguru import logger

from bot.bus import Bus
from bot.domain import Side, Signal


def signal_payload(sig: Signal) -> dict:
    """What goes on the feed: everything an executor needs to rebuild the signal."""
    return {"id": sig.id, "strategy": sig.strategy, "symbol": sig.symbol, "side": sig.side.value,
            "entry": sig.entry, "sl": sig.sl, "tp": sig.tp, "reason": sig.reason,
            "bar_time": sig.bar_time.isoformat(), "created_at": sig.created_at.isoformat(),
            "expires_at": sig.expires_at.isoformat() if sig.expires_at else None,
            "config_version": sig.config_version, "timeframe": sig.timeframe}


def signal_from_payload(d: dict) -> Signal:
    """The account's own copy of a published signal (new id; `published_id` = the central id)."""
    return Signal(strategy=d["strategy"], symbol=d["symbol"], side=Side(d["side"]), entry=float(d["entry"]),
                  sl=float(d["sl"]), tp=float(d["tp"]), reason=d["reason"],
                  bar_time=datetime.fromisoformat(d["bar_time"]),
                  expires_at=datetime.fromisoformat(d["expires_at"]) if d.get("expires_at") else None,
                  config_version=int(d["config_version"]), timeframe=d.get("timeframe", "M5"),
                  created_at=datetime.fromisoformat(d["created_at"]), published_id=d["id"])


@dataclass
class SignalFeed:
    bus: Bus  # the account's bus: its namespace holds the feed cursor
    max_age_s: float = 90.0

    def start(self) -> None:
        """Begin listening (executor boot): signals published from now on are delivered, older ones never."""
        self.bus.feed_cursor()

    def poll(self, now: datetime) -> list[Signal]:
        """New published signals, oldest first. Signals older than max_age_s (an executor that was down or Off)
        are skipped: the market has moved on and their entry price no longer holds."""
        out = []
        for entry_id, payload in self.bus.read_feed():
            try:
                sig = signal_from_payload(payload)
                sig.validate()
            except (KeyError, ValueError) as e:
                logger.error("feed entry {} unreadable: {}", entry_id, e)
                continue
            age = (now - sig.created_at).total_seconds()
            if age > self.max_age_s:
                logger.warning("published signal {} {} {} skipped: {:.0f}s old (max {:.0f}s)", sig.published_id,
                               sig.symbol, sig.side.value, age, self.max_age_s)
                continue
            out.append(sig)
        return out
