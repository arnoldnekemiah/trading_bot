"""MT5 adapters, chosen by MT5_BRIDGE in .env (NFR-3). Only this package imports MetaTrader5/rpyc."""

from __future__ import annotations

from bot.adapters.base import AdapterError, MT5Adapter


def make_adapter(settings) -> MT5Adapter:
    kind = settings.mt5_bridge
    if kind == "mock":
        from bot.adapters.mock import mock_from_settings

        return mock_from_settings(settings)
    if kind == "mt5linux":
        from bot.adapters.mt5_api import rpyc_adapter

        return rpyc_adapter(settings)
    if kind == "native":
        from bot.adapters.mt5_api import native_adapter

        return native_adapter(settings)
    if kind == "ea_files":
        from bot.adapters.ea_files import EAFilesAdapter

        return EAFilesAdapter(settings)  # type: ignore[return-value]
    raise ValueError(f"unknown MT5_BRIDGE {kind!r}")


__all__ = ["AdapterError", "MT5Adapter", "make_adapter"]
