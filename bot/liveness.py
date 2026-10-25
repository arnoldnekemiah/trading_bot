"""Is the bot alive? For ops/supervise.sh: a hung loop keeps its process but stops heart-beating (FR-7).

    .venv/bin/python -m bot.liveness --max-age 180 [--kill] [--verbose]

The heartbeat carries the bot's own pid, so no command-line pattern matching is needed (the bot shows up as the
framework "Python -m bot.main" on macOS, and patterns also match the shells that run them). Exit codes:
0 = alive; 1 = stale (the heartbeat's pid is running but its heartbeat is older than --max-age: the loop is
hung; with --kill it is sent SIGTERM, then SIGKILL after a grace period, so the supervisor's restart loop starts
a fresh bot, which boots in Off); 2 = unknown (no Redis, no heartbeat yet, or the heartbeat's pid is not running,
i.e. a bot that is restarting): never acted on.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
from collections.abc import Callable

from bot.bus import CENTRAL_NS, Bus
from bot.config import get_settings


def process_alive(pid: int) -> bool:
    if os.name == "nt":  # os.kill(pid, 0) would send CTRL_C_EVENT (= 0) on Windows, not test the pid
        return _windows_process_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _windows_process_alive(pid: int) -> bool:
    import ctypes

    process_query_limited_information, still_active = 0x1000, 259
    k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = k32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == still_active
    finally:
        k32.CloseHandle(handle)


def check(bus: Bus, max_age: float, now: float | None = None,
          alive: Callable[[int], bool] = process_alive) -> tuple[int, str, int | None]:
    try:
        hb = bus.heartbeat()
    except Exception as e:
        return 2, f"redis unavailable: {e}", None
    if hb is None:
        return 2, "no heartbeat yet", None
    age = (now if now is not None else time.time()) - float(hb.get("ts", 0))
    pid = hb.get("pid")
    if not isinstance(pid, int) or not alive(pid):
        return 2, f"last heartbeat ({age:.0f}s ago) came from pid {pid}, which is not running (bot restarting?)", None
    if age > max_age:
        return 1, f"heartbeat from pid {pid} is {age:.0f}s old (> {max_age:.0f}s): the bot loop is hung", pid
    return 0, f"alive: heartbeat {age:.0f}s ago from pid {pid}, mode {hb.get('mode')}", pid


def terminate(pid: int, grace_s: float = 20.0, kill: Callable[[int, int], None] = os.kill,
              sleep: Callable[[float], None] = time.sleep, alive: Callable[[int], bool] = process_alive) -> str:
    """SIGTERM (the bot falls back to Off and writes its session report), SIGKILL if it is still there after
    grace_s. Returns what happened."""
    kill(pid, signal.SIGTERM)
    for _ in range(max(1, int(grace_s / 0.5))):
        if not alive(pid):
            return f"pid {pid} terminated"
        sleep(0.5)
    if alive(pid):
        kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))  # Windows: SIGTERM is already TerminateProcess
        return f"pid {pid} killed (did not stop within {grace_s:.0f}s)"
    return f"pid {pid} terminated"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--max-age", type=float, default=180.0, help="seconds a heartbeat may be old")
    ap.add_argument("--kill", action="store_true", help="on a stale heartbeat, terminate that pid")
    ap.add_argument("--verbose", action="store_true", help="also print when the bot is alive")
    args = ap.parse_args(argv)
    s = get_settings()
    bus = Bus.from_url(s.redis_url, account_id=s.account_id, namespace=CENTRAL_NS if s.role == "signal" else None)
    code, msg, pid = check(bus, args.max_age)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if code != 0 or args.verbose:
        print(f"{stamp} liveness: {msg}", flush=True)
    if code == 1 and args.kill and pid is not None:
        print(f"{stamp} liveness: {terminate(pid)}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
