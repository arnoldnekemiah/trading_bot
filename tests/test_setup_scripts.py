import importlib.util
import re
import sys
from pathlib import Path

import fakeredis
import pytest
from dotenv import dotenv_values

from bot.bus import Bus
from bot.main import wait_for_services
from db.repo import Repo

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def init_env(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("init_env", ROOT / "scripts" / "init_env.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "ENV", tmp_path / ".env")
    monkeypatch.setattr(mod, "EXAMPLE", ROOT / ".env.example")
    monkeypatch.setattr(mod, "pg_volume_exists", lambda: False)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["init_env.py", *args])
        assert mod.main() == 0
        return dotenv_values(tmp_path / ".env")

    return run, tmp_path


def test_init_env_creates_secrets_and_keeps_user_values(init_env):
    run, tmp = init_env
    v = run("--login", "123", "--server", "Srv", "--bridge", "mt5linux")
    assert len(v["JWT_SECRET"]) >= 32 and len(v["POSTGRES_PASSWORD"]) >= 20
    assert f":{v['POSTGRES_PASSWORD']}@localhost:5433/" in v["DATABASE_URL"]
    assert v["MT5_LOGIN"] == "123" and v["MT5_SERVER"] == "Srv" and v["MT5_BRIDGE"] == "mt5linux"
    assert v["MT5_PASSWORD"] == "" and v["OWNER_PASSWORD"] == ""
    assert (tmp / ".env").stat().st_mode & 0o777 == 0o600
    # the user fills credentials; a second run keeps them and the generated secrets
    text = re.sub(r"(?m)^MT5_PASSWORD=", "MT5_PASSWORD=s3cret!", (tmp / ".env").read_text())
    (tmp / ".env").write_text(text)
    v2 = run()
    assert v2["MT5_PASSWORD"] == "s3cret!"
    assert v2["JWT_SECRET"] == v["JWT_SECRET"] and v2["POSTGRES_PASSWORD"] == v["POSTGRES_PASSWORD"]


def test_init_env_replaces_placeholder_db_password(init_env):
    run, tmp = init_env
    (tmp / ".env").write_text("POSTGRES_PASSWORD=change-me\nDATABASE_URL=postgresql+psycopg://bot:change-me@x/y\n")
    v = run()
    assert v["POSTGRES_PASSWORD"] != "change-me" and "change-me" not in v["DATABASE_URL"]
    assert "TELEGRAM_TOKEN" in v  # keys added from the example


def test_wait_for_services(tmp_path):
    repo = Repo(f"sqlite:///{tmp_path / 'w.sqlite'}")
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    sleeps = []
    assert wait_for_services(repo, bus, max_wait_s=5, sleep=sleeps.append) is False  # no schema yet
    assert sleeps
    with repo.engine.begin() as c:
        c.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32))")
        c.exec_driver_sql("INSERT INTO alembic_version VALUES ('0001')")
    assert wait_for_services(repo, bus, max_wait_s=5, sleep=sleeps.append) is True


def test_enable_strategy_saves_a_new_version():
    from bot.config import load_strategy_config
    from tests.conftest import FIXTURE_CONFIG

    spec = importlib.util.spec_from_file_location("enable_strategy", ROOT / "scripts" / "enable_strategy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    repo = Repo("sqlite://")
    repo.create_all()
    repo.seed_config("order_block", load_strategy_config("order_block", FIXTURE_CONFIG).model_dump())
    v = mod.set_symbols(repo, "order_block", ["xauusd"])
    assert v == 2 and repo.active_config("order_block")[1]["symbols"] == ["XAUUSD"]
    assert mod.set_symbols(repo, "order_block", []) == 3 and repo.active_config("order_block")[1]["symbols"] == []
    assert [r.version for r in repo.config_versions("order_block")] == [3, 2, 1]  # old versions are kept
    with pytest.raises(SystemExit):
        mod.set_symbols(repo, "risk", ["XAUUSD"])
