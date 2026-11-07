"""Instruments offered to client accounts (FR-39): the administrator's versioned client list and each client's AI
pairs within it."""

from bot.config import AiLimits, Settings
from bot.instruments import (
    CLIENT_INSTRUMENTS,
    ai_pairs,
    client_symbols,
    crypto_allowed,
    crypto_refused,
    is_crypto,
    normalise,
    without_crypto,
)
from db.repo import Repo


def test_nothing_is_offered_until_the_administrator_saves_a_list():
    repo = Repo("sqlite://")
    repo.create_all()
    assert client_symbols(repo) == []
    repo.save_config(CLIENT_INSTRUMENTS, {"symbols": ["gbpusd", "EUR/USD", "GBPUSD", "BTCUSD"]}, "admin")
    assert client_symbols(repo) == ["GBPUSD", "EURUSD"]  # crypto saved before FR-42 is never offered
    repo.save_config(CLIENT_INSTRUMENTS, {"symbols": ["XAUUSD"]}, "admin")  # a new version, never overwritten
    assert client_symbols(repo) == ["XAUUSD"] and len(repo.config_versions(CLIENT_INSTRUMENTS)) == 2


def test_ai_pairs_are_the_clients_choice_within_the_offered_list():
    offered = ["GBPUSD", "USDJPY", "XAUUSD"]
    assert ai_pairs(None, offered) == offered  # no choice yet: every offered pair
    assert ai_pairs(["usdjpy", "EURUSD", "BTCUSD"], offered) == ["USDJPY"]  # EURUSD is no longer offered
    assert ai_pairs([], offered) == []
    assert normalise([" eur/usd ", "EURUSD", ""]) == ["EURUSD"]


def test_crypto_is_never_a_pair_the_bot_trades():
    """FR-42 (owner, 2026-11-01): crypto pairs are left out of every list of pairs, whoever wrote it."""
    assert all(is_crypto(s) for s in ("BTCUSD", "eth/usd", "LTCUSD", "XRPUSD", "DOGEUSD", "SOLUSD"))
    assert not any(is_crypto(s) for s in ("XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "", None))
    assert normalise(["XAUUSD", "btcusd", "ETH/USD", "USDJPY"]) == ["XAUUSD", "USDJPY"]
    assert Settings(_env_file=None, watchlist="XAUUSD,BTCUSD,EURUSD,XRPUSD").watchlist_symbols == ["XAUUSD", "EURUSD"]
    assert "BTCUSD" not in Settings(_env_file=None).watchlist_symbols
    assert AiLimits().auto_symbols == ["USDJPY", "XAUUSD"]
    assert AiLimits(auto_symbols=["btcusd", "XAUUSD"]).auto_symbols == ["XAUUSD"]
    data = {"symbols": ["EURUSD", "BTCUSD"], "overrides": {"BTCUSD": {"x": 1}, "EURUSD": {"x": 2}}, "magic": 1}
    assert without_crypto(data) == {"symbols": ["EURUSD"], "overrides": {"EURUSD": {"x": 2}}, "magic": 1}
    assert without_crypto({"symbols": ["EURUSD"]}) == {"symbols": ["EURUSD"]}


def test_scalping_on_btcusd_is_the_one_crypto_exception():
    """FR-52 (owner, 2026-11-07): a scalping strategy may trade BTCUSD; every other crypto pair, every other
    strategy and every list without a strategy (watchlist, clients, manual trades) stay crypto-free."""
    assert crypto_allowed("BTCUSD", "scalp_reversion") and crypto_allowed("btc/usd", "scalp_breakout")
    assert not crypto_allowed("ETHUSD", "scalp_reversion") and not crypto_allowed("BTCUSD", "order_block")
    assert not crypto_allowed("BTCUSD", None) and not crypto_allowed("XAUUSD", "order_block")
    assert crypto_refused("BTCUSD", "scalp_reversion") is None and crypto_refused("XAUUSD") is None
    assert crypto_refused("BTCUSD") == "BTCUSD: the bot does not trade crypto"
    assert crypto_refused("ethusd", "scalp_reversion") == "ETHUSD: the bot does not trade crypto"
    data = {"symbols": ["XAUUSD", "BTCUSD", "ETHUSD"], "overrides": {"BTCUSD": {"x": 1}, "ETHUSD": {"x": 2}}}
    assert without_crypto(data, "scalp_reversion") == {"symbols": ["XAUUSD", "BTCUSD"],
                                                       "overrides": {"BTCUSD": {"x": 1}}}
    assert without_crypto(data, "order_block") == {"symbols": ["XAUUSD"], "overrides": {}}
    assert normalise(["BTCUSD", "XAUUSD"]) == ["XAUUSD"]  # client lists and the watchlist: still never crypto
