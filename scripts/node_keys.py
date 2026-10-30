"""Make the trading node's key pair for client MT5 passwords (FR-29, bot/sealed.py). Run once, on the server that
will run the client terminals:

    .venv/bin/python scripts/node_keys.py [--out ~/.trading_bot/node_private.key]

- writes the PRIVATE key to --out (mode 600; refuses to overwrite one): only the node agent reads it, to log each
  client's terminal in. Keep a copy in your password manager: without it, stored MT5 passwords cannot be unsealed and
  every client has to enter theirs again;
- prints the PUBLIC key line to put in the API's .env (NODE_PUBLIC_KEY=...): the API seals with it, never unseals.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.sealed import key_id, new_keypair  # noqa: E402

DEFAULT_OUT = Path.home() / ".trading_bot" / "node_private.key"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"private key file (default {DEFAULT_OUT})")
    args = ap.parse_args(argv)
    if args.out.exists():
        print(f"{args.out} exists: keeping it (delete it first to make a new pair; stored passwords are then lost)")
        return 1
    public, private = new_keypair()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(private + "\n")
    print(f"private key written to {args.out} (mode 600, key id {key_id(public)})")
    print("put this line in the API's .env, then restart the API:")
    print(f"NODE_PUBLIC_KEY={public}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
