"""Who may do what in the administrator's Telegram chat, and which messages are too old to act on (FR-54).

Pure rules, no Telegram import (bot/alerts.py applies them):

- a private chat (TELEGRAM_CHAT_ID is a person): that person is the administrator, as before, no new setting;
- TELEGRAM_ADMIN_IDS set: only those Telegram user ids are administrators, in a private chat or a group;
- a group without that list: the group's own Telegram admins are administrators. Every other member may still read
  the status and reduce risk (/off, /watch, /stop), so anyone there can stop the bot but only an administrator can
  switch it to Approve or Auto, trade, close trades or change settings;
- a message that reaches the service long after it was written (the service was down) is not carried out, except
  /stop and /off: an old "/auto" must never run when the service comes back.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

LATE_S = 120  # a command older than this when it arrives is not carried out
ALWAYS_RUN = frozenset({"stop", "off"})  # ... except these: stopping is never refused for being late
# what a member of the admin group who is not an administrator may use: reads, and what only reduces risk
MEMBER_COMMANDS = frozenset({"help", "start", "status", "news", "whoami", "off", "watch", "stop"})


def parse_ids(raw) -> frozenset[int]:
    """TELEGRAM_ADMIN_IDS ("123, 456") as user ids; anything unreadable is left out."""
    out = set()
    for part in str(raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return frozenset(out)


@dataclass
class Access:
    chat_id: int | None
    admin_ids: frozenset[int] = frozenset()
    # the admin chat's own Telegram admins, once fetched (a group chat without TELEGRAM_ADMIN_IDS); None = not known
    group_admins: frozenset[int] | None = None

    @property
    def is_group(self) -> bool:
        return self.chat_id is not None and self.chat_id < 0

    def role(self, chat_id: int | None, user_id: int | None) -> str:
        """"admin", "member" (in the admin chat, not an administrator) or "other" (any other chat)."""
        if self.chat_id is None or chat_id != self.chat_id:
            return "other"
        if self.admin_ids:
            return "admin" if user_id in self.admin_ids else "member"
        if not self.is_group:
            return "admin"  # a private chat is one person: the chat id is their user id
        if self.group_admins is None:
            return "admin"  # the group's admins could not be read yet: as before this rule, never a lock-out
        return "admin" if user_id in self.group_admins else "member"

    def may(self, role: str, word: str, closes: bool = False) -> bool:
        """Whether `role` may use the command `word` (`closes`: "/stop close", which closes trades)."""
        if role == "admin":
            return True
        return role == "member" and word in MEMBER_COMMANDS and not closes

    def describe(self) -> str:
        """One line for the start-up message: who controls the bot from this chat."""
        if self.admin_ids:
            return f"Controls: {len(self.admin_ids)} Telegram user id(s) from TELEGRAM_ADMIN_IDS."
        if not self.is_group:
            return ""
        if self.group_admins is None:
            return ("Controls: every member of this group (its admins could not be read). Set TELEGRAM_ADMIN_IDS "
                    "to limit them: /whoami shows your id.")
        return (f"Controls: this group's {len(self.group_admins)} Telegram admin(s); other members can read the "
                "status and stop the bot. Set TELEGRAM_ADMIN_IDS to choose them yourself: /whoami shows your id.")


def age_s(sent: datetime | None, now: datetime) -> float:
    """Seconds between a message being written and now (0 when unknown)."""
    if sent is None:
        return 0.0
    return max(0.0, (now - sent).total_seconds())


def too_late(word: str, age: float) -> bool:
    return age > LATE_S and word not in ALWAYS_RUN


def late_text(age: float) -> str:
    mins = max(1, round(age / 60))
    return (f"That arrived {mins} min late (the service was not running) and was not carried out. Send it again if "
            "you still want it.")
