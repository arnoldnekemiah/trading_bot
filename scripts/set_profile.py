"""Owner tool: switch every strategy to a saved profile (FR-37) in one step.

    .venv/bin/python scripts/set_profile.py active     # 3-4 trades a weekday, roughly break-even (in-sample)
    .venv/bin/python scripts/set_profile.py patient    # the lab's choice: 2-3 trades a week
    .venv/bin/python scripts/set_profile.py more_trades --dry-run   # what would change, from the database
    .venv/bin/python scripts/set_profile.py more_trades             # more trades (FR-58)

Profiles live in config/profiles/<name>.yaml (written by research/profiles.py, or by hand). Each strategy gets
exactly the profile's instruments and settings as a new config version (never an overwrite; audited as the owner
via "cli"); strategies the profile does not name get no instruments, unless it says `keep_others: true`. A `risk:`
block changes only the risk values it names, as one new risk version; it may not touch loss limits, risk amounts or
spread caps (FR-58). The running bot reloads them. The mode does not change: the bot only trades in Approve/Auto,
which you set.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.bus import Bus, Command, CommandType  # noqa: E402
from bot.config import get_settings  # noqa: E402
from bot.strategy_admin import ConfigChangeRefused, apply_profile, load_profile, profile_changes  # noqa: E402
from db.repo import Repo  # noqa: E402

PROFILES = Path(__file__).resolve().parents[1] / "config" / "profiles"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("profile", help="a name in config/profiles (active, patient) or a path to a profile YAML")
    ap.add_argument("--dry-run", action="store_true", help="print the profile, change nothing")
    args = ap.parse_args()
    path = Path(args.profile) if args.profile.endswith(".yaml") else PROFILES / f"{args.profile}.yaml"
    try:
        profile = load_profile(path)
    except ConfigChangeRefused as e:
        raise SystemExit(str(e)) from None
    print(f"profile {profile.get('name')}: {profile.get('description', '')}")
    for name, per_sym in (profile.get("strategies") or {}).items():
        for v in per_sym.values():
            print(f"  {name} {v.get('evidence', '')}")
    settings = get_settings()
    repo = Repo(settings.database_url)
    if args.dry_run:
        try:
            changes = profile_changes(repo, profile)
        except ConfigChangeRefused as e:
            raise SystemExit(str(e)) from None
        except Exception as e:  # the database is not running: the profile above is all there is to show
            first = (str(e).splitlines() or [type(e).__name__])[0][:160]
            print(f"(cannot read the active versions to compare: is the database running? {first})")
        else:
            print("what would change:" if changes else "nothing would change")
            for line in changes:
                print(f"  {line}")
        print("dry run: nothing saved")
        return
    try:
        versions = apply_profile(repo, profile)
    except ConfigChangeRefused as e:
        raise SystemExit(str(e)) from None
    print("saved: " + ", ".join(f"{n} v{v}" for n, v in versions.items()))
    bus = Bus.from_url(settings.redis_url)
    if not bus.bot_online(settings.heartbeat_stale_s):
        print("bot is offline: it loads the new versions when it starts")
        return
    ack = bus.send_command(Command(CommandType.RELOAD_CONFIG, {}, actor="owner", source="cli"), 15)
    print("bot:", ack.message if ack else "no answer (check scripts/status.sh)")


if __name__ == "__main__":
    main()
