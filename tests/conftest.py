from __future__ import annotations

from datetime import UTC, datetime

import pytest

from api.mfa import new_key
from bot.adapters.mock import ManualClock, MockAdapter
from bot.config import PROJECT_ROOT, Settings, load_risk_config, load_strategy_config
from bot.mt5_client import MT5Client
from bot.sealed import new_keypair

# A Wednesday, mid-London session: forex market open.
T0 = datetime(2026, 10, 14, 10, 0, tzinfo=UTC)
# Fixed copies of the configs: tests must not depend on the owner's limits or research output in config/.
FIXTURE_CONFIG = PROJECT_ROOT / "tests" / "fixtures" / "config"
AUTH_ENC_KEY = new_key()
NODE_PUBLIC_KEY, NODE_PRIVATE_KEY = new_keypair()  # the test "trading node": unseals client MT5 passwords


@pytest.fixture
def ai_trading(monkeypatch) -> None:
    """The dormant AI trading code switched back on for its own tests: the owner retired AI trading on 2026-11-03
    (FR-44, bot.analysis.AI_TRADING = False), and tests/test_ai_retired.py checks that default."""
    import bot.analysis

    monkeypatch.setattr(bot.analysis, "AI_TRADING", True)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(_env_file=None, mt5_bridge="mock", database_url="sqlite://", redis_url="redis://fake",
                    log_dir=tmp_path / "logs", config_dir=FIXTURE_CONFIG,
                    jwt_secret="test-secret-test-secret-test-secret-0123", auth_enc_key=AUTH_ENC_KEY,
                    node_public_key=NODE_PUBLIC_KEY, public_url="https://bot.example.test")


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(T0)


@pytest.fixture
def broker(clock) -> MockAdapter:
    return MockAdapter(clock, history_days=25, forward_days=5)


@pytest.fixture
def client(broker) -> MT5Client:
    c = MT5Client(broker, sleep=lambda s: None)
    assert c.connect(attempts=1)
    return c


@pytest.fixture
def risk_cfg():
    return load_risk_config(FIXTURE_CONFIG)


@pytest.fixture
def risk_cfg_complete(risk_cfg):
    """The shipped risk.yaml with test-only values filled in (owner sets real ones)."""
    data = risk_cfg.model_dump()
    data["limits"] = {"risk_per_trade_pct": 1.0, "max_daily_loss_pct": 3.0, "max_drawdown_pct": 10.0,
                      "max_open_trades_total": 3, "max_open_trades_per_symbol": 1}
    data["symbols"] = {s: {"max_spread_points": v} for s, v in
                       {"EURUSD": 30, "GBPUSD": 30, "USDJPY": 30, "BTCUSD": 5000}.items()}
    return type(risk_cfg).model_validate(data)


@pytest.fixture
def strat_cfg():
    return load_strategy_config("quiet_range", FIXTURE_CONFIG)
