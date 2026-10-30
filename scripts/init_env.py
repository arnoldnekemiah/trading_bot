"""Create or complete .env from .env.example. Idempotent; never prints secret values.

    .venv/bin/python scripts/init_env.py [--login 12345678 --server Exness-MT5Trial9]

Trading node with the database elsewhere (Contabo: Postgres/Redis on the services server, through WireGuard):

    python scripts/init_env.py --bridge native --remote-services 10.8.0.1 [--role single --account-id 1]

  asks for the services server's POSTGRES_PASSWORD and REDIS_PASSWORD (or reads TB_POSTGRES_PASSWORD /
  TB_REDIS_PASSWORD) and writes DATABASE_URL and REDIS_URL for that host; no local database password is made.
  The host is kept as SERVICES_HOST, so later runs (update.ps1) keep the node pointed at it.

- generates POSTGRES_PASSWORD (also written into DATABASE_URL), JWT_SECRET and AUTH_ENC_KEY (2FA secrets at rest)
  if they are empty; an AUTH_ENC_KEY already set is never replaced (enrolled authenticators would stop working);
- sets MT5_LOGIN / MT5_SERVER when given;
- never touches values you already filled in (MT5_PASSWORD, OWNER_PASSWORD, TELEGRAM_*).
"""

from __future__ import annotations

import argparse
import base64
import getpass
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


def remote_password(env_name: str, label: str) -> str:
    """From the environment, else asked for (never echoed, never printed)."""
    value = os.environ.get(env_name) or getpass.getpass(f"{label} (from deploy/contabo/.env on the services server): ")
    if not value or any(c in value for c in "@/:?#"):
        sys.exit(f"{label}: empty, or contains a character that breaks a connection URL")
    return value


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--login")
    ap.add_argument("--server")
    ap.add_argument("--bridge", choices=["mt5linux", "native", "mock", "ea_files"])
    ap.add_argument("--generate-owner-password", action="store_true",
                    help="fill an empty OWNER_PASSWORD with a random one (read it from .env)")
    ap.add_argument("--remote-services", metavar="HOST",
                    help="Postgres (5432) and Redis (6379) run on HOST, e.g. the services server over WireGuard")
    ap.add_argument("--role", choices=["single", "signal", "executor"])
    ap.add_argument("--account-id", type=int)
    ap.add_argument("--mt5-path")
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
    host = args.remote_services or vals.get("SERVICES_HOST", "")  # a node remembers where its database is
    if host:
        lines = set_key(lines, "SERVICES_HOST", host)
        if f"@{host}:5432/" not in vals.get("DATABASE_URL", ""):
            pw = remote_password("TB_POSTGRES_PASSWORD", "POSTGRES_PASSWORD")
            lines = set_key(lines, "DATABASE_URL", f"postgresql+psycopg://bot:{pw}@{host}:5432/trading")
        if f"@{host}:6379/" not in vals.get("REDIS_URL", ""):
            rpw = remote_password("TB_REDIS_PASSWORD", "REDIS_PASSWORD")
            lines = set_key(lines, "REDIS_URL", f"redis://:{rpw}@{host}:6379/0")
    elif not pg or pg.lower().startswith("change-me"):  # placeholder from an older .env.example
        if pg_volume_exists(vals.get("COMPOSE_PROJECT_NAME") or None):
            sys.exit("refusing to change POSTGRES_PASSWORD: the database volume was initialised with the old one")
        pw = secrets.token_urlsafe(24)
        lines = set_key(lines, "POSTGRES_PASSWORD", pw)
        lines = set_key(lines, "DATABASE_URL", f"postgresql+psycopg://bot:{pw}@localhost:5433/trading")
    if len(vals.get("JWT_SECRET", "")) < 32 or vals.get("JWT_SECRET", "").lower().startswith("change-me"):
        lines = set_key(lines, "JWT_SECRET", secrets.token_urlsafe(48))
    if not vals.get("AUTH_ENC_KEY"):
        lines = set_key(lines, "AUTH_ENC_KEY", base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
    if args.generate_owner_password and not vals.get("OWNER_PASSWORD") and not vals.get("OWNER_PASSWORD_HASH"):
        lines = set_key(lines, "OWNER_PASSWORD", secrets.token_urlsafe(12))
        print("generated OWNER_PASSWORD (dashboard login) - see .env; change it any time")
    if args.bridge:
        lines = set_key(lines, "MT5_BRIDGE", args.bridge)
    if args.login:
        lines = set_key(lines, "MT5_LOGIN", args.login)
    if args.server:
        lines = set_key(lines, "MT5_SERVER", args.server)
    if args.role:
        lines = set_key(lines, "ROLE", args.role)
    if args.account_id is not None:
        lines = set_key(lines, "ACCOUNT_ID", str(args.account_id))
    if args.mt5_path:
        lines = set_key(lines, "MT5_PATH", args.mt5_path)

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
