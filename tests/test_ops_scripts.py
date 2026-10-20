"""Shell wrappers and ops files: they are not executed in tests, but they must parse and keep their contracts."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHELL = sorted([*ROOT.glob("scripts/*.sh"), *ROOT.glob("ops/*.sh"), *ROOT.glob("ops/launchd/*.sh"),
                *ROOT.glob("bridge/*.sh")])


def test_shell_scripts_parse():
    assert SHELL
    for script in SHELL:
        r = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
        assert r.returncode == 0, f"{script}: {r.stderr}"


def test_run_bot_keeps_the_mac_awake_including_display():
    assert "caffeinate -dis" in (ROOT / "ops" / "run_bot.sh").read_text()  # PRD Phase 8


def test_installer_pins_metatrader5_to_the_tested_version():
    text = (ROOT / "bridge" / "install_windows_python.sh").read_text()
    assert 'MT5_VERSION="5.0.6231"' in text and '"MetaTrader5==$MT5_VERSION"' in text
    assert "MetaTrader5==5.0.6231" in (ROOT / "pyproject.toml").read_text()


def test_supervisor_watches_the_heartbeat_and_bridge_wrapper_ignores_pgrep_failures():
    sup = (ROOT / "ops" / "supervise.sh").read_text()
    assert "bot.liveness" in sup and "watch_bot" in sup and "--kill" in sup and "pgrep" not in sup
    bridge = (ROOT / "ops" / "run_bridge.sh").read_text()
    assert "mt5_running()" in bridge and "ignored" in bridge
    start = (ROOT / "bridge" / "start_bridge.sh").read_text()
    assert 'cd "$WINEPREFIX/drive_c/tradingbot"' in start  # Wine writes its caches into the cwd


def test_gitignore_covers_wine_files():
    ignore = (ROOT / ".gitignore").read_text()
    assert "settings.dat" in ignore and "*.dxvk-cache" in ignore
    tracked = subprocess.run(["git", "ls-files", "settings.dat", "msedgewebview2.dxvk-cache"], cwd=ROOT,
                             capture_output=True, text=True).stdout.split()
    assert tracked == []
