"""Instruments offered to client accounts (FR-39).

The administrator keeps one list of the pairs client accounts may trade: a versioned config named
`client_instruments` (`{"symbols": [...]}`) in the strategy_configs table, saved from Administration -> Instruments
(never overwritten; empty until the administrator saves one, so nothing is offered by default). Every trade on a
client account, rule signal or AI idea, must be on it. Within it each client picks the pairs their AI scanner may
trade (`accounts.ai_symbols`; None = all offered). The administrator's own account (1) is not limited by it.

The bot does not trade crypto (the owner's decision, 2026-11-01, FR-42): crypto pairs are left out of every list
of pairs (watchlist, strategy configs, client instruments, AI pairs) and refused before any order, on every account.
One exception (the owner's decision, 2026-11-07, FR-52): a scalping strategy may trade BTCUSD, on the owner's
account only, once the owner switches it on (Strategies page or Telegram /scalp). `crypto_refused` is the one
place that knows; the lists clients and the watchlist are built from (`normalise`) still never hold crypto.
"""

from __future__ import annotations

CLIENT_INSTRUMENTS = "client_instruments"  # config name; not a strategy, so never in bot.config.CONFIG_MODELS
CRYPTO_CODES = frozenset({"BTC", "ETH", "LTC", "XRP", "BCH", "SOL", "ADA", "DOGE", "DOT", "BNB"})
NO_CRYPTO = "the bot does not trade crypto"
# FR-52: the scalping strategies (their own daily count, bot.risk.trade_group) and the one crypto pair they may trade
SCALP_STRATEGIES = frozenset({"scalp_reversion", "scalp_breakout"})
CRYPTO_SCALP = frozenset({"BTCUSD"})


def is_crypto(symbol) -> bool:
    """BTCUSD, ETHUSD, LTCUSD, XRPUSD, ...: a pair whose base is a crypto coin."""
    sym = str(symbol or "").upper().replace("/", "").strip()
    return any(sym.startswith(c) for c in CRYPTO_CODES)


def crypto_allowed(symbol, strategy) -> bool:
    """FR-52: the one crypto exception: a scalping strategy on BTCUSD."""
    sym = str(symbol or "").upper().replace("/", "").strip()
    return strategy in SCALP_STRATEGIES and sym in CRYPTO_SCALP


def crypto_refused(symbol, strategy=None) -> str | None:
    """Why `strategy` may not trade `symbol` (crypto, apart from the FR-52 exception), else None. Without a
    strategy every crypto pair is refused (manual trades, setups, the assistant, client lists)."""
    if is_crypto(symbol) and not crypto_allowed(symbol, strategy):
        return f"{str(symbol).upper().replace('/', '')}: {NO_CRYPTO}"
    return None


def normalise(symbols) -> list[str]:
    """Upper-case, '/' removed, unique, in the given order; crypto pairs are left out (never traded)."""
    out: list[str] = []
    for s in symbols or []:
        sym = str(s).upper().replace("/", "").strip()
        if sym and sym not in out and not is_crypto(sym):
            out.append(sym)
    return out


def without_crypto(data: dict, strategy: str | None = None) -> dict:
    """A strategy config's data without its crypto pairs (symbols and their overrides); `strategy` (the config's
    name) keeps the pairs the FR-52 exception allows it."""
    syms, over = data.get("symbols") or [], data.get("overrides") or {}
    drop = [s for s in [*syms, *over] if crypto_refused(s, strategy)]
    if not drop:
        return data
    return {**data, "symbols": [s for s in syms if not crypto_refused(s, strategy)],
            "overrides": {s: v for s, v in over.items() if not crypto_refused(s, strategy)}}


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
