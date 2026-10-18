"""Fallback bridge (PRD Phase 2): a small MQL5 EA exchanges JSON request/response files with the bot
through a shared folder. Built only if the rpyc bridge proves unstable; see bridge/ea/README.md."""

from __future__ import annotations

from bot.adapters.base import AdapterError


class EAFilesAdapter:
    name = "ea_files"

    def __init__(self, settings) -> None:
        self.settings = settings

    def connect(self) -> None:
        raise AdapterError("ea_files bridge is not built yet: use MT5_BRIDGE=mt5linux or mock")

    def shutdown(self) -> None:
        pass

    def ping(self) -> bool:
        return False

    def last_error(self) -> tuple[int, str]:
        return (-1, "ea_files bridge not implemented")
