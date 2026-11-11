"""What a command needs before it is sent, and the words every surface uses for it (FR-54).

The dashboard, the API, Telegram (the administrator's chat and clients' chats) and the assistant all ask here whether
a command needs a Confirm step and how to word the question, the buttons and the outcome, so the same action reads
and behaves the same everywhere. No Telegram, FastAPI or Streamlit import: every surface can use it.

The rule (owner decision 2026-11-11): a Confirm for what adds risk or closes trades (switching to Auto, a manual
trade, taking a setup, Close all, Stop-and-close); what only reduces risk stays instant (Off, Watch, plain Stop),
and so does Approve, where every trade still waits for its own Yes.
"""

from __future__ import annotations

from bot.bus import CommandType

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
