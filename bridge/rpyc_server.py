"""Runs under WINDOWS Python inside MT5 for Mac's Wine (started by bridge/start_bridge.sh).

An rpyc classic server: the bot on macOS connects to it and calls the MetaTrader5 package through
bot/adapters/_mt5_helper.py. Classic mode can execute code, so it binds to 127.0.0.1 only.
Needs: pip install MetaTrader5 rpyc==6.0.2 (same rpyc version as the Mac venv).
"""

import argparse

from rpyc import SlaveService
from rpyc.utils.server import ThreadedServer

parser = argparse.ArgumentParser()
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", type=int, default=18812)
args = parser.parse_args()

if args.host not in ("127.0.0.1", "localhost"):
    raise SystemExit("refusing to expose the MT5 bridge beyond localhost")

print(f"MT5 rpyc bridge listening on {args.host}:{args.port}", flush=True)
ThreadedServer(SlaveService, hostname=args.host, port=args.port, reuse_addr=True,
               protocol_config={"sync_request_timeout": 60}).start()
