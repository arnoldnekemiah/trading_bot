"""Mode controller (FR-5): Off / Watch / Approve / Auto. Boots in Off, every change audited.

The bot process is the only writer of the mode key. Owner requests arrive as bus commands; automatic
fall-backs (limits, disconnects, spread, unexplained positions, heartbeat/DB failure) call force_off().
"""

from __future__ import annotations

from collections.abc import Callable

from loguru import logger

from bot.bus import Bus, EventType
from bot.domain import Mode

Precondition = Callable[[Mode], str | None]


class ModeController:
    def __init__(self, bus: Bus, repo, precondition: Precondition | None = None):
        self.bus = bus
        self.repo = repo
        self.precondition = precondition or (lambda m: None)
        self.mode = Mode.OFF

    @property
    def trading(self) -> bool:
        """True when signals are being analysed (Watch, Approve, Auto)."""
        return self.mode is not Mode.OFF

    @property
    def places_orders(self) -> bool:
        return self.mode in (Mode.APPROVE, Mode.AUTO)

    def boot(self) -> None:
        """Always start in Off, whatever the previous run left behind (NFR-2)."""
        try:
            previous = self.bus.read_mode()
        except Exception:
            previous = Mode.OFF
        self.mode = previous  # so the recorded change shows where we came from
        self._set(Mode.OFF, actor="system", source="boot", reason=f"startup (previous mode: {previous.value})",
                  force_record=True)

    def request(self, to: Mode, actor: str, source: str, reason: str | None = None) -> tuple[bool, str]:
        if to is self.mode:
            return True, f"already {to.value}"
        problem = self.precondition(to) if to is not Mode.OFF else None
        if problem:
            logger.warning("mode change to {} by {} via {} refused: {}", to.value, actor, source, problem)
            self._audit(actor, source, "mode_change_refused", {"to": to.value, "why": problem})
            return False, problem
        self._set(to, actor, source, reason)
        return True, f"mode {to.value}"

    def force_off(self, reason: str, source: str = "bot") -> bool:
        """Automatic fall back to Off with an alert. Returns True if the mode actually changed."""
        if self.mode is Mode.OFF:
            return False
        self._set(Mode.OFF, actor="system", source=source, reason=reason)
        self._publish(EventType.LIMIT_BREACH, {"reason": reason, "mode": Mode.OFF.value})
        return True

    # ------------------------------------------------------------------ internals

    def _set(self, to: Mode, actor: str, source: str, reason: str | None, force_record: bool = False) -> None:
        old = self.mode
        self.mode = to  # in memory first: a Redis/DB failure must never leave us trading
        logger.warning("mode {} -> {} by {} via {}: {}", old.value, to.value, actor, source, reason)
        try:
            self.bus.write_mode(to)
        except Exception as e:
            logger.error("could not write mode to redis: {}", e)
        if actor != "system" and old is not to:  # the owner's own choice, offered again after a restart
            try:
                self.bus.remember_owner_choice(mode=to.value)
            except Exception as e:
                logger.error("could not remember the owner's mode: {}", e)
        if old is not to or force_record:
            try:
                self.repo.add_mode_change(old.value, to.value, actor, source, reason)
            except Exception as e:
                logger.error("could not record mode change: {}", e)
            self._audit(actor, source, "mode_change", {"from": old.value, "to": to.value, "reason": reason})
            self._publish(EventType.MODE_CHANGED, {"from": old.value, "to": to.value, "actor": actor,
                                                   "source": source, "reason": reason})

    def _audit(self, actor: str, source: str, action: str, details: dict) -> None:
        try:
            self.repo.audit(actor, source, action, details)
        except Exception as e:
            logger.error("could not write audit log: {}", e)

    def _publish(self, type_: EventType, data: dict) -> None:
        try:
            self.bus.publish_event(type_, data)
        except Exception as e:
            logger.error("could not publish event: {}", e)
