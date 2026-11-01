"""Instruments offered to client accounts (FR-39).

The administrator keeps one list of the pairs client accounts may trade: a versioned config named
`client_instruments` (`{"symbols": [...]}`) in the strategy_configs table, saved from Administration -> Instruments
(never overwritten; empty until the administrator saves one, so nothing is offered by default). Every trade on a
client account, rule signal or AI idea, must be on it. Within it each client picks the pairs their AI scanner may
trade (`accounts.ai_symbols`; None = all offered). The administrator's own account (1) is not limited by it.
"""

from __future__ import annotations

CLIENT_INSTRUMENTS = "client_instruments"  # config name; not a strategy, so never in bot.config.CONFIG_MODELS


def normalise(symbols) -> list[str]:
    """Upper-case, '/' removed, unique, in the given order."""
    out: list[str] = []
    for s in symbols or []:
        sym = str(s).upper().replace("/", "").strip()
        if sym and sym not in out:
            out.append(sym)
    return out


def client_symbols(repo) -> list[str]:
    """The administrator's active client list (empty when none was saved yet)."""
    active = repo.active_config(CLIENT_INSTRUMENTS)
    return normalise((active[1] or {}).get("symbols")) if active else []


def ai_pairs(chosen: list[str] | None, offered: list[str]) -> list[str]:
    """A client account's AI pairs: its own choice within the offered list (None = every offered pair)."""
    if chosen is None:
        return list(offered)
    mine = set(normalise(chosen))
    return [s for s in offered if s in mine]
