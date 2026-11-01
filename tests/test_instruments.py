"""Instruments offered to client accounts (FR-39): the administrator's versioned client list and each client's AI
pairs within it."""

from bot.instruments import CLIENT_INSTRUMENTS, ai_pairs, client_symbols, normalise
from db.repo import Repo


def test_nothing_is_offered_until_the_administrator_saves_a_list():
    repo = Repo("sqlite://")
    repo.create_all()
    assert client_symbols(repo) == []
    repo.save_config(CLIENT_INSTRUMENTS, {"symbols": ["btcusd", "ETH/USD", "BTCUSD"]}, "admin")
    assert client_symbols(repo) == ["BTCUSD", "ETHUSD"]
    repo.save_config(CLIENT_INSTRUMENTS, {"symbols": ["XAUUSD"]}, "admin")  # a new version, never overwritten
    assert client_symbols(repo) == ["XAUUSD"] and len(repo.config_versions(CLIENT_INSTRUMENTS)) == 2


def test_ai_pairs_are_the_clients_choice_within_the_offered_list():
    offered = ["BTCUSD", "ETHUSD", "XAUUSD"]
    assert ai_pairs(None, offered) == offered  # no choice yet: every offered pair
    assert ai_pairs(["ethusd", "EURUSD"], offered) == ["ETHUSD"]  # EURUSD is no longer offered
    assert ai_pairs([], offered) == []
    assert normalise([" xrp/usd ", "XRPUSD", ""]) == ["XRPUSD"]
