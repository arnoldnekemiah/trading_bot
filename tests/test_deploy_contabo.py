"""Static checks of the Contabo deployment files (deploy/contabo): what is exposed, which settings exist, script
syntax. They cannot start servers; docs/deploy-contabo.md has the end-to-end checks."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy" / "contabo"
COMPOSE = yaml.safe_load((DEPLOY / "docker-compose.yml").read_text())
SERVICES = COMPOSE["services"]


def env_example_keys() -> set[str]:
    return {ln.split("=", 1)[0] for ln in (DEPLOY / "services.env.example").read_text().splitlines()
            if re.match(r"^[A-Z0-9_]+=", ln)}


def test_only_caddy_is_public_and_the_databases_stay_on_the_tunnel():
    assert SERVICES["caddy"]["ports"] == ["80:80", "443:443"]
    for name in ("postgres", "redis"):
        (port,) = SERVICES[name]["ports"]
        assert port.startswith("${WG_SERVER_IP:-10.8.0.1}:"), f"{name} must bind to the WireGuard address only"
    for name in ("api", "dashboard", "telegram"):
        assert "ports" not in SERVICES[name], f"{name} must not publish ports (Caddy/Docker network only)"


def test_redis_requires_a_password_and_the_apps_use_it():
    assert "--requirepass" in " ".join(SERVICES["redis"]["command"])
    for name in ("api", "telegram"):
        env = SERVICES[name]["environment"]
        assert env["REDIS_URL"].startswith("redis://:${REDIS_PASSWORD")
        assert "@postgres:5432/" in env["DATABASE_URL"]


def test_every_compose_and_caddy_variable_is_in_the_env_template():
    text = (DEPLOY / "docker-compose.yml").read_text()
    used = set(re.findall(r"\$\{([A-Z0-9_]+)", text))
    assert used <= env_example_keys(), used - env_example_keys()
    caddy_vars = set(re.findall(r"\{\$([A-Z0-9_]+)\}", (DEPLOY / "Caddyfile").read_text()))
    assert caddy_vars <= set(SERVICES["caddy"]["environment"]), caddy_vars - set(SERVICES["caddy"]["environment"])


def test_telegram_is_opt_in_and_migrations_run_on_api_start():
    assert SERVICES["telegram"]["profiles"] == ["telegram"]
    assert "alembic upgrade head" in " ".join(SERVICES["api"]["command"])


def test_the_real_env_files_are_git_ignored():
    for path in ("deploy/contabo/.env", ".env"):
        r = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT)
        assert r.returncode == 0, f"{path} must be git-ignored (it holds secrets)"
    r = subprocess.run(["git", "check-ignore", "-q", "deploy/contabo/services.env.example"], cwd=ROOT)
    assert r.returncode == 1  # the template is committed


@pytest.mark.parametrize("script", sorted((DEPLOY / "linux").glob("*.sh")) + sorted((DEPLOY / "mac").glob("*.sh")),
                         ids=lambda p: p.name)
def test_shell_scripts_parse_and_are_executable(script):
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    assert script.stat().st_mode & 0o111


@pytest.mark.parametrize("script", sorted((DEPLOY / "windows").glob("*.ps1")), ids=lambda p: p.name)
def test_powershell_scripts_avoid_known_pitfalls(script):
    text = script.read_text()
    # "$name:" inside a string is a scope/drive qualifier in PowerShell (a parse error), except $env: and ${name}:
    assert not re.findall(r"\$(?!env:)[A-Za-z_][A-Za-z0-9_]*:[^:\\]", text)
    assert text.count('@"') == len(re.findall(r'(?m)^"@', text)), "unclosed here-string"
    for token in ("??", " && ", " || "):  # not available in Windows PowerShell 5.1 (the Windows Server default)
        assert token not in text, f"{token.strip()} is PowerShell 7 only"
    if shutil.which("pwsh"):
        cmd = f"$e=$null; [System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$null, [ref]$e) " \
              "| Out-Null; if ($e) { $e | ForEach-Object { $_.Message }; exit 1 }"
        assert subprocess.run(["pwsh", "-NoProfile", "-Command", cmd]).returncode == 0


def test_node_scripts_never_switch_a_trading_mode():
    for script in (DEPLOY / "windows").glob("*.ps1"):
        text = script.read_text().lower()
        for forbidden in ("set_mode", "commandtype.set_mode", "mode=auto", "mode=approve"):
            assert forbidden not in text, f"{script.name} must not change the trading mode"
