"""What a command needs before it is sent, and the words every surface uses for it (FR-54).

The dashboard, the API, Telegram (the administrator's chat and clients' chats) and the assistant all ask here whether
a command needs a Confirm step and how to word the question, the buttons and the outcome, so the same action reads
and behaves the same everywhere. No Telegram, FastAPI or Streamlit import: every surface can use it.

The rule (owner decision 2026-11-11): a Confirm for what adds risk or closes trades (switching to Auto, a manual
trade, taking a setup, Close all, Stop-and-close); what only reduces risk stays instant (Off, Watch, plain Stop),
and so does Approve, where every trade still waits for its own Yes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

import redis
from loguru import logger

from bot.bus import Bus, Command, CommandType

CONFIRM_TTL_S = 300  # a Confirm button is valid this long
CONFIRM_TRADE_TTL_S = 120  # ... one that sends an order at the price of now: shorter

# button labels
CONFIRM = "Confirm"
CANCEL = "Cancel"
APPROVE_YES = "Yes, trade"
APPROVE_NO = "No"

# outcomes that are the same wherever they happen
EXPIRED = "This button has expired or was already used. Nothing was done."
CANCELLED = "Cancelled. Nothing was changed."
NOT_REQUESTER = "Only the person who asked can confirm this."
NOT_ALLOWED = "You are not allowed to use this control."
WORKING = "Already working on it."
OLD_BUTTON = "This button is from before an update. Send the command again."


# How long a sender waits for the bot's answer (seconds). Commands that send or close orders cross the MT5 bridge
# once per order and get longer; a command that still times out may have been carried out (its late answer follows).
TIMEOUT_S = {CommandType.APPROVE: 20.0, CommandType.CLOSE_ALL: 30.0, CommandType.MANUAL_TRADE: 30.0,
             CommandType.EXECUTE_SETUP: 30.0, CommandType.ANALYZE: 30.0, CommandType.PLAN: 15.0}
DEFAULT_TIMEOUT_S = 10.0


def timeout_for(command: CommandType | str, args: dict | None = None) -> float:
    t = _type(command)
    if t is CommandType.STOP:
        return 30.0 if (args or {}).get("close_positions") else DEFAULT_TIMEOUT_S
    return TIMEOUT_S.get(t, DEFAULT_TIMEOUT_S)


def _type(command: CommandType | str) -> CommandType | None:
    try:
        return command if isinstance(command, CommandType) else CommandType(str(command))
    except ValueError:
        return None


def needs_confirm(command: CommandType | str, args: dict | None = None, current_mode: str | None = None) -> bool:
    """Whether the command waits for a Confirm. `current_mode`: the bot's mode now when known; switching to Auto
    from an unknown mode asks (fail closed), switching to Auto while already in Auto does not."""
    t, a = _type(command), args or {}
    if t is CommandType.SET_MODE:
        return str(a.get("mode", "")).lower() == "auto" and str(current_mode or "").lower() != "auto"
    if t is CommandType.STOP:
        return bool(a.get("close_positions"))
    return t in (CommandType.CLOSE_ALL, CommandType.MANUAL_TRADE, CommandType.EXECUTE_SETUP)


def bot_positions(state: dict | None) -> int | None:
    """How many of the open positions are the bot's own, from its published state (None when unknown)."""
    if not state or "positions" not in state:
        return None
    return sum(1 for p in state["positions"] if p.get("ours"))


def _trades(n: int | None) -> str:
    if n is None:
        return "all bot trades"
    return "the 1 bot trade" if n == 1 else f"all {n} bot trades"


def label(command: CommandType | str, args: dict | None = None) -> str:
    """A few words naming the action: "Switch to AUTO", "Close all trades"."""
    t, a = _type(command), args or {}
    if t is CommandType.SET_MODE:
        return f"Switch to {str(a.get('mode', '?')).upper()}"
    if t is CommandType.STOP:
        return "Stop and close all trades" if a.get("close_positions") else "Stop"
    if t is CommandType.CLOSE_ALL:
        return "Close all trades"
    if t is CommandType.MANUAL_TRADE:
        return f"Test trade {str(a.get('side', '')).upper()} {str(a.get('symbol', '')).upper()}".strip()
    if t is CommandType.EXECUTE_SETUP:
        strategy = str(a.get("strategy", "")).replace("_", " ")
        return " ".join(x for x in ("Take", strategy, str(a.get("side", "")).upper(), str(a.get("symbol", ""))) if x)
    return str(command.value if isinstance(command, CommandType) else command).replace("_", " ")


def confirm_question(command: CommandType | str, args: dict | None = None, state: dict | None = None) -> str:
    """The question a Confirm step asks. `state`: the bot's published state, for the number of open bot trades,
    the mode it is in and whether the account is live."""
    t, a, st = _type(command), args or {}, state or {}
    mode = str(st.get("mode", "")).upper()
    n = bot_positions(state)
    live = str((st.get("account") or {}).get("trade_mode", "")).lower() not in ("", "demo")
    if t is CommandType.SET_MODE:
        return ("Switch to AUTO? The bot will then place orders by itself, without asking."
                + (" This account is LIVE: real money." if live else ""))
    if t is CommandType.CLOSE_ALL:
        return f"Close {_trades(n)} now at market?" + (f" The mode stays {mode}." if mode else " The mode stays.")
    if t is CommandType.STOP:
        return f"Stop trading (mode OFF) and close {_trades(n)} now at market?"
    if t is CommandType.MANUAL_TRADE:
        pts = a.get("stop_points")
        stop = f"a {pts:g}-point stop" if isinstance(pts, int | float) and pts else "an automatic stop"
        return (f"Place a test trade now? {str(a.get('side', '')).upper()} {str(a.get('symbol', '')).upper()} at "
                f"market, {stop}, 1R target, closes after 30 min."
                + (" In Approve the bot then asks Yes or No." if mode == "APPROVE" else ""))
    if t is CommandType.EXECUTE_SETUP:
        return (f"{label(t, a)}? Sized by the risk limits at the price of now; sent only if the rules still signal."
                + (" This account is LIVE: real money." if live else ""))
    return f"{label(command, a)}?"


# --------------------------------------------------------------------------- one way to send a command (FR-55)
#
# The API, Telegram (administrator and client chats) and the assistant all send through send(): the same check that
# the bot is running, the same time to wait per command, the same words for each outcome, and an audit row when a
# command never reached the bot or got no answer (the bot itself audits every command it receives).


class Outcome(StrEnum):
    DONE = "done"  # the bot carried it out
    REFUSED = "refused"  # the bot answered no (its message says why)
    OFFLINE = "offline"  # not sent: the bot is not running
    UNREACHABLE = "unreachable"  # not sent: Redis cannot be reached
    TIMEOUT = "timeout"  # sent, no answer yet: it may still be carried out (see late())
    LATE_DONE = "late_done"  # the answer found after a timeout: done
    LATE_REFUSED = "late_refused"  # ... refused
    NO_ANSWER = "no_answer"  # still no answer after the late look


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    command: Command
    message: str = ""  # the bot's own answer, when it gave one
    data: dict = field(default_factory=dict)
    last_seen_s: float | None = None  # OFFLINE: how long ago the bot's last heartbeat was (None: never seen)

    @property
    def ok(self) -> bool:
        return self.outcome in (Outcome.DONE, Outcome.LATE_DONE)

    @property
    def answered(self) -> bool:
        return self.outcome in (Outcome.DONE, Outcome.REFUSED, Outcome.LATE_DONE, Outcome.LATE_REFUSED)


Audit = Callable[[str, str, str, dict], object]  # (actor, source, action, details), e.g. Repo.audit


def _audit(audit: Audit | None, cmd: Command, surface: str, details: dict) -> None:
    if audit is None:
        return
    try:
        audit(cmd.actor, cmd.source, f"{surface}:{cmd.type.value}", {"args": cmd.args, **details})
    except Exception as e:  # recording must never change what the sender is told
        logger.error("could not audit {} {}: {}", surface, cmd.type.value, e)


def send(bus: Bus, cmd: Command, *, stale_s: float, timeout: float | None = None, audit: Audit | None = None,
         surface: str = "tg", audit_success: bool = False) -> Result:
    """Send `cmd` to the bot on `bus` and wait for its answer (timeout_for() by default). `audit`: the account's
    audit writer; a command that was not sent or not answered is always recorded through it, an answered one only
    with `audit_success` (the API's own trail; the bot audits what it receives anyway)."""
    try:
        age = bus.heartbeat_age()
    except redis.RedisError as e:
        logger.error("command {} not sent, redis unreachable: {}", cmd.type.value, e)
        return Result(Outcome.UNREACHABLE, cmd)
    if age is None or age > stale_s:
        _audit(audit, cmd, surface, {"result": "bot offline"})
        return Result(Outcome.OFFLINE, cmd, last_seen_s=age)
    try:
        ack = bus.send_command(cmd, timeout if timeout is not None else timeout_for(cmd.type, cmd.args))
    except redis.RedisError as e:
        logger.error("command {} not sent, redis unreachable: {}", cmd.type.value, e)
        return Result(Outcome.UNREACHABLE, cmd)
    if ack is None:
        _audit(audit, cmd, surface, {"result": "timeout", "command_id": cmd.id})
        return Result(Outcome.TIMEOUT, cmd)
    if audit_success:
        _audit(audit, cmd, surface, {"ok": ack.ok, "message": ack.message})
    return Result(Outcome.DONE if ack.ok else Outcome.REFUSED, cmd, ack.message, getattr(ack, "data", None) or {})


def late(bus: Bus, cmd: Command) -> Result:
    """The bot's answer to a command that timed out, looked up again (the bot keeps every answer for 10 minutes on
    the bus the command was sent on): LATE_DONE, LATE_REFUSED or NO_ANSWER."""
    try:
        ack = bus.late_ack(cmd.id)
    except redis.RedisError:
        ack = None
    if ack is None:
        return Result(Outcome.NO_ANSWER, cmd)
    return Result(Outcome.LATE_DONE if ack.ok else Outcome.LATE_REFUSED, cmd, ack.message, ack.data or {})


def _ago(seconds: float | None) -> str:
    if seconds is None:
        return "never seen"
    if seconds < 90:
        return f"last seen {seconds:.0f} s ago"
    if seconds < 5400:
        return f"last seen {seconds / 60:.0f} min ago"
    return f"last seen {seconds / 3600:.0f} h ago"


OFFLINE = "Not sent: the bot is offline. Nothing was changed."
UNREACHABLE = "Not sent: the link to the bot (Redis) cannot be reached. Nothing was changed."
TIMEOUT = "Sent, but the bot has not answered yet. Check the status before repeating it."
LATE_WAIT_S = 30  # a sender that promises a late answer looks again after this long


def text(result: Result, *, follow_up: bool = False) -> str:
    """The words for an outcome, the same on every surface. `follow_up`: a late answer has been scheduled, so a
    timeout says it is coming (and never promises one that is not)."""
    o, what = result.outcome, label(result.command.type, result.command.args)
    if o is Outcome.DONE:
        return f"✅ {result.message}"
    if o is Outcome.REFUSED:
        return f"❌ {result.message}"
    if o is Outcome.OFFLINE:
        return f"Not sent: the bot is offline ({_ago(result.last_seen_s)}). Nothing was changed."
    if o is Outcome.UNREACHABLE:
        return UNREACHABLE
    if o is Outcome.TIMEOUT:
        if follow_up:
            return (f"Sent, but the bot has not answered yet. I will tell you here within {LATE_WAIT_S} seconds. "
                    "Do not repeat it yet.")
        return TIMEOUT
    if o is Outcome.LATE_DONE:
        return f'Late answer for "{what}": ✅ {result.message}'
    if o is Outcome.LATE_REFUSED:
        return f'Late answer for "{what}": ❌ {result.message}'
    return (f'⚠️ Still no answer for "{what}". It may or may not have been carried out: check the status before '
            "repeating it.")


# --------------------------------------------------------------------------- Resume after a restart (FR-56)

RESUME_VALID_S = 12 * 3600  # an offer to resume the last chosen mode stands this long after the restart


def resume_offer(state: dict | None, owner_choice: dict | None, now: float) -> dict | None:
    """The mode a restarted bot may be resumed to, or None: {"mode", "valid_until" (ISO UTC), "since" (ISO UTC)}.
    One rule for Telegram and the dashboard: offered only after a restart (the bot always starts in Off), only for
    the last mode a person chose themselves (never after their own Stop, never after the bot switched itself off
    for a limit or a fault: then the reason is shown and the mode is chosen again deliberately), and only for
    RESUME_VALID_S. Nothing resumes by itself; resuming Auto still asks to Confirm."""
    st, why = state or {}, (state or {}).get("off_reason") or {}
    mode = str((owner_choice or {}).get("mode") or "")
    if st.get("mode") != "off" or why.get("source") != "boot" or mode not in ("watch", "approve", "auto"):
        return None
    try:
        at = datetime.fromisoformat(str(why.get("at")))
    except (TypeError, ValueError):
        return None
    if now - at.timestamp() > RESUME_VALID_S:
        return None
    until = datetime.fromtimestamp(at.timestamp() + RESUME_VALID_S, UTC)
    return {"mode": mode, "since": at.isoformat(), "valid_until": until.isoformat()}
