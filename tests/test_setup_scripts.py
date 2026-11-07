import importlib.util
import re
import sys
from pathlib import Path

import fakeredis
import pytest
from dotenv import dotenv_values

from bot.bus import Bus
from bot.main import head_revision, wait_for_services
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
    monkeypatch.setattr(mod, "pg_volume_exists", lambda *a: False)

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
    from api.mfa import valid_key

    assert valid_key(v["AUTH_ENC_KEY"]) and v2["AUTH_ENC_KEY"] == v["AUTH_ENC_KEY"]  # never replaced once set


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
    assert wait_for_services(repo, bus, max_wait_s=5, sleep=sleeps.append) is False  # schema behind the code
    with repo.engine.begin() as c:
        c.exec_driver_sql(f"UPDATE alembic_version SET version_num = '{head_revision()}'")
    assert wait_for_services(repo, bus, max_wait_s=5, sleep=sleeps.append) is True


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _repo_with_configs(config_dir=None) -> Repo:
    from bot.config import load_risk_config, load_strategy_config
    from tests.conftest import FIXTURE_CONFIG

    config_dir = config_dir or FIXTURE_CONFIG
    repo = Repo("sqlite://")
    repo.create_all()
    repo.seed_config("order_block", load_strategy_config("order_block", config_dir).model_dump())
    repo.seed_config("risk", load_risk_config(config_dir).model_dump())
    return repo


def test_enable_strategy_saves_a_new_version():
    mod = _load_script("enable_strategy")
    repo = _repo_with_configs()
    assert mod.set_symbols(repo, "order_block", ["xauusd"], max_spread={"xauusd": 300}) == (2, 2)
    assert repo.active_config("order_block")[1]["symbols"] == ["XAUUSD"]
    assert mod.set_symbols(repo, "order_block", []) == (3, None)
    assert repo.active_config("order_block")[1]["symbols"] == []
    assert [r.version for r in repo.config_versions("order_block")] == [3, 2, 1]  # old versions are kept
    with pytest.raises(SystemExit):
        mod.set_symbols(repo, "risk", ["XAUUSD"])


def test_enable_strategy_refuses_symbol_without_max_spread():
    mod = _load_script("enable_strategy")
    repo = _repo_with_configs()
    with pytest.raises(SystemExit, match=r"symbols\.XAUUSD\.max_spread_points"):
        mod.set_symbols(repo, "order_block", ["XAUUSD"])
    assert repo.active_config("order_block")[0] == 1 and repo.active_config("risk")[0] == 1  # nothing saved
    assert mod.parse_spreads(["xauusd=300", "GBPUSD=18.5"]) == {"XAUUSD": 300.0, "GBPUSD": 18.5}
    with pytest.raises(SystemExit):
        mod.parse_spreads(["XAUUSD"])


def test_enable_strategy_saves_owner_max_spread_as_new_risk_version():
    mod = _load_script("enable_strategy")
    repo = _repo_with_configs()
    version, risk_version = mod.set_symbols(repo, "order_block", ["XAUUSD"], max_spread={"XAUUSD": 300})
    assert (version, risk_version) == (2, 2)
    risk = repo.active_config("risk")[1]
    assert risk["symbols"]["XAUUSD"] == {"max_spread_points": 300.0}
    assert risk["symbols"]["EURUSD"] == {"max_spread_points": None, "deviation_points": None}  # nothing else touched
    assert risk["limits"]["risk_per_trade_pct"] is None  # limits are never written by the CLI
    assert any(r.action == "config_max_spread" and r.details["version"] == 2 for r in repo.audit_log())
    # already enabled with a cap: no new risk version, no cap needed
    assert mod.set_symbols(repo, "order_block", ["XAUUSD"]) == (3, None)


def test_enable_strategy_carries_yaml_overrides_for_new_symbols(tmp_path):
    import shutil

    from tests.conftest import FIXTURE_CONFIG

    cfg_dir = tmp_path / "config"
    shutil.copytree(FIXTURE_CONFIG, cfg_dir)
    yml = cfg_dir / "strategies" / "order_block.yaml"
    text = yml.read_text().replace("symbols: []", "symbols: [XAUUSD, GBPUSD]")  # the lab lists what it tuned
    yml.write_text(text.replace("overrides: {}", "overrides:\n  XAUUSD: {displacement_atr: 2.0}\n"
                                                 "  GBPUSD: {exit: {rr: 3.0}}\n"))
    mod = _load_script("enable_strategy")
    repo = _repo_with_configs(cfg_dir)
    mod.set_symbols(repo, "order_block", ["XAUUSD"], max_spread={"XAUUSD": 300}, from_yaml=True, config_dir=cfg_dir)
    assert repo.active_config("order_block")[1]["overrides"] == {"XAUUSD": {"displacement_atr": 2.0}}
    # without --from-yaml a newly enabled symbol gets no overrides; existing DB overrides are kept
    mod.set_symbols(repo, "order_block", ["XAUUSD", "GBPUSD"], max_spread={"GBPUSD": 18}, config_dir=cfg_dir)
    assert repo.active_config("order_block")[1]["overrides"] == {"XAUUSD": {"displacement_atr": 2.0}}
    # --from-yaml also fills an already-enabled symbol that has no overrides yet (the DB's own ones still win)
    data = repo.active_config("order_block")[1]
    repo.save_config("order_block", {**data, "overrides": {"XAUUSD": {"displacement_atr": 1.2}}}, "owner")
    mod.set_symbols(repo, "order_block", ["XAUUSD", "GBPUSD"], from_yaml=True, config_dir=cfg_dir)
    assert repo.active_config("order_block")[1]["overrides"] == {"XAUUSD": {"displacement_atr": 1.2},
                                                                 "GBPUSD": {"exit": {"rr": 3.0}}}
    # removing a symbol drops its overrides
    mod.set_symbols(repo, "order_block", ["GBPUSD"], from_yaml=True, config_dir=cfg_dir)
    assert repo.active_config("order_block")[1]["overrides"] == {"GBPUSD": {"exit": {"rr": 3.0}}}


def test_check_connection_order_check_sends_nothing(settings, broker, monkeypatch, capsys):
    mod = _load_script("check_connection")
    monkeypatch.setattr(mod, "get_settings", lambda: settings)
    monkeypatch.setattr(mod, "make_adapter", lambda s: broker)
    monkeypatch.setattr(sys, "argv", ["check_connection.py", "--attach-only", "--order-check", "eurusd"])
    assert mod.main() == 0
    assert broker.sent == []  # order_check only, never order_send
    out = capsys.readouterr().out
    assert "order_check (nothing is sent): BUY 0.01 EURUSDm" in out and "order_check OK" in out
    assert "loss per lot" in out and "fallbacks" in out


def test_init_env_writes_compose_project_name(init_env):
    run, tmp = init_env
    v = run()
    assert v["COMPOSE_PROJECT_NAME"] == "trading_bot"  # the database volume stays trading_bot_pgdata after a move


def test_liveness_exit_codes():
    from bot.liveness import check, terminate

    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    running = {42}
    alive = running.__contains__
    assert check(bus, 180, now=1000.0, alive=alive)[0] == 2  # no heartbeat yet
    bus.r.set("bot:heartbeat", '{"ts": 990.0, "pid": 42, "mode": "watch"}')
    assert check(bus, 180, now=1000.0, alive=alive) == (0, "alive: heartbeat 10s ago from pid 42, mode watch", 42)
    assert check(bus, 180, now=1400.0, alive=alive)[0] == 1  # stale and the process is still there: hung
    assert check(bus, 180, now=1400.0, alive=alive)[2] == 42
    running.clear()
    assert check(bus, 180, now=1400.0, alive=alive)[0] == 2  # stale but the pid is gone: a bot restarting, never act

    class Broken:
        def heartbeat(self):
            raise ConnectionError("redis down")

    assert check(Broken(), 180)[0] == 2

    sent, present = [], {42}

    def kill(pid, sig):
        sent.append(sig)
        if len(sent) == 2:  # only SIGKILL makes it go away in this scenario
            present.discard(pid)

    out = terminate(42, grace_s=1.0, kill=kill, sleep=lambda s: None, alive=present.__contains__)
    assert "killed" in out and [int(x) for x in sent] == [15, 9]
    sent.clear()
    present.add(7)
    assert "terminated" in terminate(7, grace_s=1.0, kill=lambda p, s: (sent.append(s), present.discard(p)),
                                     sleep=lambda s: None, alive=present.__contains__)
    assert [int(x) for x in sent] == [15]


def test_windows_scripts_exist_and_reference_what_they_need():
    for name in ("start", "stop", "status"):
        text = (ROOT / "scripts" / "windows" / f"{name}.ps1").read_text()
        assert "bot.main" in text or name == "status"
    start = (ROOT / "scripts" / "windows" / "start.ps1").read_text()
    assert "init_env.py --bridge native" in start and "docker compose" in start and "TradingBot" in start
    doc = (ROOT / "docs" / "vps-windows.md").read_text()
    assert "MT5_BRIDGE=native" in doc and "not been executed on a" in doc and "ALLOW_LIVE=false" in doc


def test_liveness_never_signals_a_pid_on_windows(monkeypatch):
    """os.kill(pid, 0) sends CTRL_C_EVENT on Windows: the Windows branch must use the process API instead."""
    import bot.liveness as lv

    calls = []
    monkeypatch.setattr(lv.os, "name", "nt")
    monkeypatch.setattr(lv, "_windows_process_alive", lambda pid: calls.append(pid) or True)
    monkeypatch.setattr(lv.os, "kill", lambda *a: pytest.fail("os.kill used to probe a pid on Windows"))
    assert lv.process_alive(42) is True and calls == [42]


def test_liveness_kill_falls_back_without_sigkill(monkeypatch):
    import signal as real_signal

    import bot.liveness as lv

    class NoKill:
        SIGTERM = real_signal.SIGTERM

    monkeypatch.setattr(lv, "signal", NoKill)
    sent = []
    msg = lv.terminate(7, grace_s=0.5, kill=lambda pid, sig: sent.append(sig), sleep=lambda s: None,
                       alive=lambda pid: True)
    assert sent == [real_signal.SIGTERM, real_signal.SIGTERM] and "killed" in msg


def test_liveness_reads_the_heartbeat_of_its_role(monkeypatch):
    import bot.liveness as lv

    r = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(lv.Bus, "from_url", classmethod(lambda cls, url, account_id=1, namespace=None:
                                                        Bus(r, namespace or ("bot" if account_id == 1
                                                                             else f"acct:{account_id}"))))
    seen = []
    monkeypatch.setattr(lv, "check", lambda bus, max_age: seen.append(bus.namespace) or (2, "x", None))
    for role, acct, ns in (("single", 1, "bot"), ("executor", 5, "acct:5"), ("signal", 1, "central")):
        monkeypatch.setattr(lv, "get_settings", lambda role=role, acct=acct: type(
            "S", (), {"redis_url": "redis://x", "role": role, "account_id": acct})())
        lv.main([])
        assert seen[-1] == ns


def test_init_env_for_a_trading_node_with_remote_services(init_env, monkeypatch):
    run, tmp = init_env
    monkeypatch.setenv("TB_POSTGRES_PASSWORD", "a" * 48)
    monkeypatch.setenv("TB_REDIS_PASSWORD", "b" * 48)
    v = run("--bridge", "native", "--remote-services", "10.8.0.1", "--role", "single", "--account-id", "1",
            "--mt5-path", r"C:\Program Files\MetaTrader 5\terminal64.exe")
    assert v["DATABASE_URL"] == f"postgresql+psycopg://bot:{'a' * 48}@10.8.0.1:5432/trading"
    assert v["REDIS_URL"] == f"redis://:{'b' * 48}@10.8.0.1:6379/0"
    assert v["POSTGRES_PASSWORD"] == ""  # no local database on a node
    assert v["MT5_BRIDGE"] == "native" and v["ROLE"] == "single" and v["ACCOUNT_ID"] == "1"
    assert v["MT5_PATH"].endswith("terminal64.exe")
    monkeypatch.delenv("TB_POSTGRES_PASSWORD")  # a second run keeps the URLs and asks for nothing
    monkeypatch.delenv("TB_REDIS_PASSWORD")
    assert run("--remote-services", "10.8.0.1")["DATABASE_URL"] == v["DATABASE_URL"]


def test_init_env_refuses_passwords_that_break_urls(init_env, monkeypatch):
    run, tmp = init_env
    monkeypatch.setenv("TB_POSTGRES_PASSWORD", "pa@ss/word")
    with pytest.raises(SystemExit, match="breaks a connection URL"):
        run("--remote-services", "10.8.0.1")


def test_init_env_node_keeps_its_remote_database_on_later_runs(init_env, monkeypatch):
    run, tmp = init_env
    monkeypatch.setenv("TB_POSTGRES_PASSWORD", "c" * 48)
    monkeypatch.setenv("TB_REDIS_PASSWORD", "d" * 48)
    v = run("--remote-services", "10.8.0.1")
    monkeypatch.delenv("TB_POSTGRES_PASSWORD")
    monkeypatch.delenv("TB_REDIS_PASSWORD")
    v2 = run()  # update.ps1 runs it without flags: no local database URL may replace the remote one
    assert v2["SERVICES_HOST"] == "10.8.0.1"
    assert v2["DATABASE_URL"] == v["DATABASE_URL"] and v2["REDIS_URL"] == v["REDIS_URL"]
    assert v2["POSTGRES_PASSWORD"] == ""


def test_enable_strategy_from_lab_uses_the_lab_settings(tmp_path):
    import csv

    from bot.strategy_admin import ConfigChangeRefused, lab_overrides

    mod = _load_script("enable_strategy")
    repo = _repo_with_configs()
    summary = tmp_path / "lab_summary.csv"
    with open(summary, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["strategy", "symbol", "oos_trades", "oos_pf_r", "oos_sum_r", "holdout_trades", "holdout_sum_r",
                    "params"])
        w.writerow(["order_block", "XAUUSD", 56, 1.04, 1.2, 13, 6.1,
                    '{"confirm": "rejection", "exit.rr": 3.0, "session.start_utc": "07:00"}'])
        w.writerow(["volume_profile", "GBPUSD", 40, 0.8, -3.0, 9, -1.0, '{"rows": 40}'])
    over = lab_overrides("order_block", ["XAUUSD"], summary)
    assert over == {"XAUUSD": {"confirm": "rejection", "exit": {"rr": 3.0}, "session": {"start_utc": "07:00"}}}
    with pytest.raises(ConfigChangeRefused, match="no order_block result for GBPUSD"):
        lab_overrides("order_block", ["GBPUSD"], summary)
    mod.set_symbols(repo, "order_block", ["XAUUSD"], max_spread={"XAUUSD": 300}, overrides=over)
    data = repo.active_config("order_block")[1]
    assert data["symbols"] == ["XAUUSD"] and data["overrides"]["XAUUSD"]["exit"]["rr"] == 3.0
    from bot.config import validate_config

    params = validate_config("order_block", data).params_for("XAUUSD")
    assert params.confirm == "rejection" and params.exit.rr == 3.0 and params.session.start_utc == "07:00"
    with pytest.raises(SystemExit, match="not in the symbols"):
        mod.set_symbols(repo, "order_block", ["XAUUSD"], overrides={"GBPUSD": {}})
    note = mod.print_evidence("order_block", ["XAUUSD"], summary)
    assert note == "XAUUSD: lab walk-forward 56 trades +1.2R (PF 1.04), holdout 13 trades +6.1R -> holds up"
    mod.set_symbols(repo, "order_block", ["XAUUSD"], overrides=over, note=note)
    assert repo.config_versions("order_block")[0].comment.endswith("-> holds up")


# --------------------------------------------------------------------------- strategy profiles (FR-37)


def _profile_repo():
    from bot.config import load_risk_config, load_strategy_config
    from bot.strategy_admin import strategy_names
    from tests.conftest import FIXTURE_CONFIG

    repo = Repo("sqlite://")
    repo.create_all()
    for name in strategy_names():
        repo.seed_config(name, load_strategy_config(name, FIXTURE_CONFIG).model_dump())
    risk = load_risk_config(FIXTURE_CONFIG).model_dump()
    risk["symbols"] = {"XAUUSD": {"max_spread_points": 300}, "GBPUSD": {"max_spread_points": 18}}
    repo.seed_config("risk", risk)
    return repo


PROFILE = {"name": "active", "description": "test", "strategies": {
    "order_block": {"XAUUSD": {"params": {"confirm": "touch", "exit.rr": 1.5}, "evidence": "XAUUSD: 720 trades"}},
    "session_breakout": {"GBPUSD": {"params": {"entry_end_utc": "11:00", "trend_filter": "none"},
                                    "evidence": "GBPUSD: 600 trades"}}}}


def test_apply_profile_sets_every_strategy_and_switches_the_rest_off():
    from bot.config import validate_config
    from bot.strategy_admin import apply_profile, strategy_names

    repo = _profile_repo()
    versions = apply_profile(repo, PROFILE)
    assert set(versions) == set(strategy_names())
    ob = repo.active_config("order_block")[1]
    assert ob["symbols"] == ["XAUUSD"] and ob["overrides"]["XAUUSD"] == {"confirm": "touch", "exit": {"rr": 1.5}}
    assert validate_config("order_block", ob).params_for("XAUUSD").exit.rr == 1.5
    assert repo.active_config("session_breakout")[1]["symbols"] == ["GBPUSD"]
    for name in set(strategy_names()) - {"order_block", "session_breakout"}:
        assert repo.active_config(name)[1]["symbols"] == []
    comment = max(repo.config_versions("order_block"), key=lambda v: v.version).comment
    assert "profile active" in comment and "XAUUSD: 720 trades" in comment
    (row,) = repo.audit_log(action="config_profile")
    assert row.details["profile"] == "active"


def test_strategies_never_get_a_crypto_pair():
    """FR-42: a crypto pair newly asked for is refused (nothing saved), one still in the active version is dropped,
    and a profile's crypto pairs are skipped (no spread cap needed for them)."""
    from bot.strategy_admin import ConfigChangeRefused, apply_profile, set_symbols

    repo = _profile_repo()
    old = repo.active_config("order_block")[1]
    repo.save_config("order_block", {**old, "symbols": ["BTCUSD"], "overrides": {}}, "owner")  # from before FR-42
    with pytest.raises(ConfigChangeRefused, match="ETHUSD: the bot does not trade crypto"):
        set_symbols(repo, "order_block", ["BTCUSD", "ETHUSD"])
    assert repo.active_config("order_block")[1]["symbols"] == ["BTCUSD"]
    set_symbols(repo, "order_block", ["BTCUSD", "XAUUSD"])
    assert repo.active_config("order_block")[1]["symbols"] == ["XAUUSD"]
    crypto = {"name": "x", "strategies": {"order_block": {**PROFILE["strategies"]["order_block"],
                                                          "BTCUSD": {"params": {}, "evidence": "BTC"}}}}
    apply_profile(repo, crypto)
    assert repo.active_config("order_block")[1]["symbols"] == ["XAUUSD"]
    # FR-52: the scalping strategies may take BTCUSD (with a spread cap, the owner's), never another crypto pair
    with pytest.raises(ConfigChangeRefused, match="no max spread for symbols.BTCUSD"):
        set_symbols(repo, "scalp_reversion", ["BTCUSD"])
    set_symbols(repo, "scalp_reversion", ["BTCUSD"], max_spread={"BTCUSD": 7704})
    assert repo.active_config("scalp_reversion")[1]["symbols"] == ["BTCUSD"]
    with pytest.raises(ConfigChangeRefused, match="ETHUSD: the bot does not trade crypto"):
        set_symbols(repo, "scalp_breakout", ["ETHUSD"])


def test_apply_profile_refuses_without_a_spread_cap_and_saves_nothing():
    from bot.strategy_admin import ConfigChangeRefused, apply_profile

    repo = _profile_repo()
    before = {n: repo.active_config(n)[0] for n in ("order_block", "session_breakout")}
    bad = {"name": "x", "strategies": {"order_block": {"EURUSD": {"params": {}}}}}
    with pytest.raises(ConfigChangeRefused, match="no max spread for EURUSD"):
        apply_profile(repo, bad)
    bad = {"name": "x", "strategies": {"order_block": {"XAUUSD": {"params": {"confirm": "maybe"}}}}}
    with pytest.raises(ConfigChangeRefused, match="invalid order_block settings"):
        apply_profile(repo, bad)
    assert {n: repo.active_config(n)[0] for n in before} == before


def test_profiles_pick_the_most_active_setting_that_lost_nothing(tmp_path):
    import json
    from datetime import UTC, datetime

    import pandas as pd
    import yaml

    from bot.strategy_admin import load_profile
    from research.profiles import active_profile, write_profile

    start, hold, end = (datetime(2024, 1, 1, tzinfo=UTC), datetime(2025, 1, 1, tzinfo=UTC),
                        datetime(2026, 1, 1, tzinfo=UTC))

    def trades(params, r, n, symbol="XAUUSD", strategy="order_block"):
        times = [start + (end - start) * i / n for i in range(n)]
        return pd.DataFrame({"strategy": strategy, "symbol": symbol, "params": json.dumps(params),
                             "open_time": times, "r_multiple": r})

    t = pd.concat([trades({"a": 1}, 0.05, 150),           # 1.4/week, positive: chosen
                   trades({"a": 2}, -0.05, 400),          # busiest but loses
                   trades({"a": 3}, 0.2, 40),             # best R but < 0.5/week
                   trades({"a": 4}, 0.1, 60, strategy="quiet_range"),  # never in a profile
                   trades({"b": 1}, [0.3, -0.5] * 50, 100, symbol="GBPUSD")])  # loses overall
    prof = active_profile(t, start, hold, end)
    assert prof == {"order_block": {"XAUUSD": {"params": {"a": 1}, "evidence": prof["order_block"]["XAUUSD"]
                                               ["evidence"]}}}
    assert "150 trades (1.4/week)" in prof["order_block"]["XAUUSD"]["evidence"]
    path = tmp_path / "active.yaml"
    write_profile(path, "active", "test", prof)
    assert load_profile(path)["strategies"]["order_block"]["XAUUSD"]["params"] == {"a": 1}
    path.write_text(yaml.safe_dump({"name": "x", "strategies": {"nope": {}}}))
    from bot.strategy_admin import ConfigChangeRefused

    with pytest.raises(ConfigChangeRefused, match="unknown strategies"):
        load_profile(path)


def test_set_profile_dry_run_changes_nothing(tmp_path, capsys):
    import yaml

    mod = _load_script("set_profile")
    path = tmp_path / "active.yaml"
    path.write_text(yaml.safe_dump(PROFILE))
    sys.argv = ["set_profile.py", str(path), "--dry-run"]
    mod.main()
    out = capsys.readouterr().out
    assert "profile active" in out and "XAUUSD: 720 trades" in out and "nothing saved" in out


def test_node_keys_writes_a_private_key_once_and_prints_the_public_one(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("node_keys", ROOT / "scripts" / "node_keys.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from bot.sealed import seal, unseal, valid_public_key

    out = tmp_path / "keys" / "node_private.key"
    assert mod.main(["--out", str(out)]) == 0
    assert out.stat().st_mode & 0o777 == 0o600
    printed = capsys.readouterr().out
    public = re.search(r"^NODE_PUBLIC_KEY=(\S+)$", printed, re.M)[1]
    private = out.read_text().strip()
    assert valid_public_key(public) and private not in printed
    assert unseal(seal("mt5-pw", public), private) == "mt5-pw"
    assert mod.main(["--out", str(out)]) == 1 and out.read_text().strip() == private  # never overwritten


def test_the_installed_dashboard_package_carries_its_images(tmp_path):
    """The Docker image imports `dashboard` from site-packages (a regular, non-editable install): a page that finds
    its logo next to its own module needs dashboard/static in the built package."""
    import subprocess
    import zipfile

    r = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "-q",
                        "-w", str(tmp_path), str(ROOT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    (wheel,) = tmp_path.glob("trading_bot-*.whl")
    names = set(zipfile.ZipFile(wheel).namelist())
    for f in (ROOT / "dashboard" / "static").iterdir():
        assert f"dashboard/static/{f.name}" in names


def test_strategy_admin_seeds_a_strategy_added_after_the_bot_last_started():
    """A new strategy (scalping, FR-43) has no DB row until the bot starts: enabling it or applying a profile seeds it
    from its repo YAML instead of crashing; a profile that does not name it switches it off."""
    from bot.config import load_risk_config
    from bot.strategy_admin import apply_profile, set_symbols
    from tests.conftest import FIXTURE_CONFIG

    repo = Repo("sqlite://")
    repo.create_all()
    risk = load_risk_config(FIXTURE_CONFIG).model_dump()
    risk["symbols"] = {"XAUUSD": {"max_spread_points": 300}, "GBPUSD": {"max_spread_points": 18}}
    repo.seed_config("risk", risk)
    assert repo.active_config("scalp_reversion") is None
    version, _ = set_symbols(repo, "scalp_reversion", ["XAUUSD"], config_dir=FIXTURE_CONFIG, source="test")
    assert repo.active_config("scalp_reversion") == (version, repo.active_config("scalp_reversion")[1])
    assert repo.active_config("scalp_reversion")[1]["symbols"] == ["XAUUSD"] and version == 2  # 1 = the seed
    fresh = Repo("sqlite://")
    fresh.create_all()
    fresh.seed_config("risk", risk)
    apply_profile(fresh, PROFILE, config_dir=FIXTURE_CONFIG)
    assert fresh.active_config("scalp_reversion")[1]["symbols"] == []
