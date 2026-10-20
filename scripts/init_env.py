"""Create or complete .env from .env.example. Idempotent; never prints secret values.

    .venv/bin/python scripts/init_env.py [--login 12345678 --server Exness-MT5Trial9]

- generates POSTGRES_PASSWORD (also written into DATABASE_URL) and JWT_SECRET if they are empty;
- sets MT5_LOGIN / MT5_SERVER when given;
- never touches values you already filled in (MT5_PASSWORD, OWNER_PASSWORD, TELEGRAM_*).
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV, EXAMPLE = ROOT / ".env", ROOT / ".env.example"
FILL_IN = ("MT5_PASSWORD", "OWNER_PASSWORD", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID")
LINE = re.compile(r"^(?P<key>[A-Z0-9_]+)=(?P<value>[^#]*?)(?P<rest>\s+#.*)?$")


def parse(lines: list[str]) -> dict[str, str]:
    out = {}
    for ln in lines:
        m = LINE.match(ln.rstrip("\n"))
        if m:
            out[m["key"]] = m["value"].strip().strip("'\"")
    return out


def set_key(lines: list[str], key: str, value: str) -> list[str]:
    for i, ln in enumerate(lines):
        m = LINE.match(ln.rstrip("\n"))
        if m and m["key"] == key:
            lines[i] = f"{key}={value}{m['rest'] or ''}\n"
            return lines
    return [*lines, f"{key}={value}\n"]


def pg_volume_exists(project: str | None = None) -> bool:
    """Compose names the database volume <project>_pgdata (COMPOSE_PROJECT_NAME, else the folder name)."""
    try:
        r = subprocess.run(["docker", "volume", "inspect", f"{project or ROOT.name}_pgdata"], capture_output=True,
                           timeout=20)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--login")
    ap.add_argument("--server")
    ap.add_argument("--bridge", choices=["mt5linux", "native", "mock", "ea_files"])
    ap.add_argument("--generate-owner-password", action="store_true",
                    help="fill an empty OWNER_PASSWORD with a random one (read it from .env)")
    args = ap.parse_args()

    created = not ENV.exists()
    lines = (ENV if ENV.exists() else EXAMPLE).read_text().splitlines(keepends=True)
    if not created:  # bring in keys added to the example since .env was made
        have = parse(lines)
        for ln in EXAMPLE.read_text().splitlines(keepends=True):
            m = LINE.match(ln.rstrip("\n"))
            if m and m["key"] not in have:
                lines.append(ln)
    vals = parse(lines)

    pg = vals.get("POSTGRES_PASSWORD", "")
    if not pg or pg.lower().startswith("change-me"):  # placeholder from an older .env.example
        if pg_volume_exists(vals.get("COMPOSE_PROJECT_NAME") or None):
            sys.exit("refusing to change POSTGRES_PASSWORD: the database volume was initialised with the old one")
        pw = secrets.token_urlsafe(24)
        lines = set_key(lines, "POSTGRES_PASSWORD", pw)
        lines = set_key(lines, "DATABASE_URL", f"postgresql+psycopg://bot:{pw}@localhost:5433/trading")
    if len(vals.get("JWT_SECRET", "")) < 32 or vals.get("JWT_SECRET", "").lower().startswith("change-me"):
        lines = set_key(lines, "JWT_SECRET", secrets.token_urlsafe(48))
    if args.generate_owner_password and not vals.get("OWNER_PASSWORD") and not vals.get("OWNER_PASSWORD_HASH"):
        lines = set_key(lines, "OWNER_PASSWORD", secrets.token_urlsafe(12))
        print("generated OWNER_PASSWORD (dashboard login) - see .env; change it any time")
    if args.bridge:
        lines = set_key(lines, "MT5_BRIDGE", args.bridge)
    if args.login:
        lines = set_key(lines, "MT5_LOGIN", args.login)
    if args.server:
        lines = set_key(lines, "MT5_SERVER", args.server)

    ENV.write_text("".join(lines))
    os.chmod(ENV, 0o600)
    vals = parse(lines)
    print(f"{'created' if created else 'updated'} {ENV} (mode 600)")
    missing = [k for k in FILL_IN if not vals.get(k)]
    if missing:
        print("still to fill in:", ", ".join(missing))
    return 0


if __name__ == "__main__":
    sys.exit(main())
