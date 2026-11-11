"""Redis live state and the command/event bus (FR-15).

- keys: mode (written only by the bot), heartbeat (FR-7), state snapshot, per-strategy/symbol switches,
  pending approvals (TTL = approval timeout);
- channels: commands (API/Telegram -> bot), acks (bot -> sender), events (bot -> dashboard/Telegram);
- every event except STATE is also appended to a capped stream that Telegram reads with its own cursor, so nothing
  the bot says while Telegram restarts is lost; every ack is also kept as a key for 10 minutes, so a sender that
  timed out can still learn what the bot did.

Commands are fire-and-forget pub/sub on purpose: a command sent while the bot is down is lost, so a
restarted bot can never pick up a stale "auto" and must boot in Off.

Multi-account: every key and channel lives in a namespace. Account 1 (the owner, and the single-owner setup) keeps
the original `bot:` names; account n uses `acct:n:`; the central signal engine uses `central:`. Published signals go
to one global stream (`signals:published`) that each account's executor reads with its own cursor.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

import redis

from bot.domain import Mode

OWNER_ACCOUNT = 1
CENTRAL_NS = "central"
FEED_STREAM = "signals:published"
FEED_MAXLEN = 10_000
EVENT_STREAM_MAXLEN = 1_000
ACK_TTL_S = 600

# the owner namespace's names (kept for scripts and tests that address account 1 directly)
MODE_KEY = "bot:mode"
HEARTBEAT_KEY = "bot:heartbeat"
STATE_KEY = "bot:state"
SWITCHES_KEY = "bot:switches"
APPROVAL_PREFIX = "bot:approval:"
APPROVALS_INDEX = "bot:approvals"
CMD_CHANNEL = "bot:commands"
ACK_CHANNEL = "bot:acks"
EVENT_CHANNEL = "bot:events"
TELEGRAM_BOT_KEY = "telegram:bot_username"  # one Telegram bot for every account: not namespaced


class CommandType(StrEnum):
    SET_MODE = "set_mode"  # args: mode, reason
    STOP = "stop"  # args: close_positions (bool), reason
    CLOSE_ALL = "close_all"
    APPROVE = "approve"  # args: signal_id
    REJECT = "reject"  # args: signal_id
    SET_SWITCH = "set_switch"  # args: strategy, symbol (optional), enabled
    RELOAD_CONFIG = "reload_config"
    PLAN = "plan"  # publish the trade plan (zones being watched) as a PLAN event
    MANUAL_TRADE = "manual_trade"  # args: symbol, side, stop_points (optional): one owner-triggered test trade
    ANALYZE = "analyze"  # args: symbol -> Ack.data: trend, levels, sessions, news, every strategy's verdict
    EXECUTE_SETUP = "execute_setup"  # args: setup_id (from an ANALYZE): that exact setup, if it still stands (FR-55)
    AI_TRADE = "ai_trade"  # args: symbol, side, sl, tp, reasoning[, auto | ask]: an AI chart idea the owner
    # confirmed, (auto=true) one the AI scanner trades by itself (Auto, the account's scanner on, demo or live
    # account) or (ask=true) one it offers as a Yes/No approval (a client account's scanner on) (FR-36)
    AI_AUTO = "ai_auto"  # args: enabled: the owner switches the AI scanner on/off (off at every boot)
    AI_PAPER = "ai_paper"  # args: symbol, side, sl, tp, reasoning, why: an AI idea not traded, tracked as paper
    AI_ENTRY = "ai_entry"  # args: symbol, side, kind (limit|stop), price, until (ISO UTC), sl, tp, reasoning,
    # paper (bool), why: an AI entry plan the bot watches; at its price it trades (Auto, scanner on) or papers (FR-41)
    PING = "ping"


class EventType(StrEnum):
    SIGNAL = "signal"
    SIGNAL_BLOCKED = "signal_blocked"  # Approve/Auto: a signal the bot refused, with the reason
    APPROVAL_REQUEST = "approval_request"
    APPROVAL_RESOLVED = "approval_resolved"
    TRADE_OPENED = "trade_opened"
    TRADE_CLOSED = "trade_closed"
    PAPER_CLOSED = "paper_closed"
    MODE_CHANGED = "mode_changed"
    LIMIT_BREACH = "limit_breach"
    ERROR = "error"
    ALERT = "alert"
    STATE = "state"
    SESSION_ENDED = "session_ended"  # data: start, end (ISO), report (local PDF path)
    PLAN = "plan"  # data: reason (requested|mode|new zone), items [{symbol, strategy, zones, chart, ...}]


@dataclass
class Command:
    type: CommandType
    args: dict = field(default_factory=dict)
    actor: str = "owner"
    source: str = "api"
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    ts: float = field(default_factory=time.time)

    def to_json(self) -> str:
        return json.dumps({**asdict(self), "type": self.type.value})

    @classmethod
    def from_json(cls, raw: str) -> Command:
        d = json.loads(raw)
        return cls(type=CommandType(d["type"]), args=d.get("args") or {}, actor=d.get("actor", "owner"),
                   source=d.get("source", "api"), id=d["id"], ts=d.get("ts", time.time()))


@dataclass
class Ack:
    id: str
    ok: bool
    message: str = ""
    data: dict = field(default_factory=dict)


def switch_key(strategy: str, symbol: str | None = None) -> str:
    return f"{strategy}:{symbol}" if symbol else strategy


def namespace_for(account_id: int | None) -> str:
    """Key prefix of an account: `bot` for the owner's account 1 (unchanged single-owner names), else `acct:n`."""
    return "bot" if account_id in (None, OWNER_ACCOUNT) else f"acct:{account_id}"


class Bus:
    def __init__(self, r: redis.Redis, namespace: str = "bot"):
        self.r = r
        self.namespace = ns = namespace
        self.mode_key, self.heartbeat_key, self.state_key = f"{ns}:mode", f"{ns}:heartbeat", f"{ns}:state"
        self.switches_key, self.approval_prefix, self.approvals_index = (f"{ns}:switches", f"{ns}:approval:",
                                                                         f"{ns}:approvals")
        self.cmd_channel, self.ack_channel, self.event_channel = (f"{ns}:commands", f"{ns}:acks", f"{ns}:events")
        self.feed_cursor_key = f"{ns}:feed_cursor"
        self.event_stream = f"{ns}:events:log"
        self.owner_choice_key = f"{ns}:owner_choice"
        self.ai_scan_key = f"{ns}:ai:last_scan"

    @classmethod
    def from_url(cls, url: str, account_id: int | None = OWNER_ACCOUNT, namespace: str | None = None) -> Bus:
        return cls(redis.Redis.from_url(url, decode_responses=True), namespace or namespace_for(account_id))

    def for_account(self, account_id: int | None) -> Bus:
        """The same Redis connection, addressed to another account's keys and channels."""
        return Bus(self.r, namespace_for(account_id))

    def central(self) -> Bus:
        return Bus(self.r, CENTRAL_NS)

    def ping(self) -> bool:
        try:
            return bool(self.r.ping())
        except redis.RedisError:
            return False

    # ------------------------------------------------------------------ heartbeat / mode / state

    def beat(self, **payload: Any) -> None:
        self.r.set(self.heartbeat_key, json.dumps({"ts": time.time(), **payload}))

    def heartbeat(self) -> dict | None:
        raw = self.r.get(self.heartbeat_key)
        return json.loads(raw) if raw else None

    def heartbeat_age(self, now: float | None = None) -> float | None:
        hb = self.heartbeat()
        return None if hb is None else (now or time.time()) - hb["ts"]

    def bot_online(self, stale_s: float) -> bool:
        age = self.heartbeat_age()
        return age is not None and age <= stale_s

    def write_mode(self, mode: Mode) -> None:
        self.r.set(self.mode_key, mode.value)

    def read_mode(self) -> Mode:
        raw = self.r.get(self.mode_key)
        return Mode(raw) if raw else Mode.OFF

    def remember_owner_choice(self, **choice: Any) -> None:
        """The owner's last own choice of mode / AI scanner (never the bot's automatic fall-backs): what a
        restarted bot offers to resume. Only offered: the bot still boots in Off."""
        self.r.set(self.owner_choice_key, json.dumps({**(self.owner_choice() or {}), **choice}))

    def owner_choice(self) -> dict | None:
        raw = self.r.get(self.owner_choice_key)
        return json.loads(raw) if raw else None

    def write_state(self, state: dict) -> None:
        self.r.set(self.state_key, json.dumps(state, default=str))

    def read_state(self) -> dict | None:
        raw = self.r.get(self.state_key)
        return json.loads(raw) if raw else None

    def write_ai_scan(self, at: datetime, results: dict[str, str]) -> None:
        """The AI scanner's last scan (FR-36): what it did per instrument; Telegram /ai and the dashboard read it."""
        self.r.set(self.ai_scan_key, json.dumps({"at": at.isoformat(), "results": results}))

    def read_ai_scan(self) -> dict | None:
        raw = self.r.get(self.ai_scan_key)
        return json.loads(raw) if raw else None

    def write_telegram_bot(self, username: str) -> None:
        """The Telegram bot's @username, as Telegram told the Telegram service at its start: the API builds the
        t.me link (and its QR code) that connects a client's Telegram without TELEGRAM_BOT_USERNAME."""
        self.r.set(TELEGRAM_BOT_KEY, username)

    def read_telegram_bot(self) -> str | None:
        return self.r.get(TELEGRAM_BOT_KEY) or None

    # ------------------------------------------------------------------ switches (FR: per-strategy/symbol)

    def switches(self) -> dict[str, bool]:
        return {k: v == "1" for k, v in self.r.hgetall(self.switches_key).items()}

    def set_switch(self, strategy: str, symbol: str | None, enabled: bool) -> None:
        self.r.hset(self.switches_key, switch_key(strategy, symbol), "1" if enabled else "0")

    def is_enabled(self, strategy: str, symbol: str) -> bool:
        sw = self.switches()
        return sw.get(strategy, True) and sw.get(switch_key(strategy, symbol), True)

    # ------------------------------------------------------------------ approvals

    def put_approval(self, signal_id: str, payload: dict, ttl_s: int) -> None:
        expires = time.time() + ttl_s
        self.r.set(self.approval_prefix + signal_id, json.dumps({**payload, "expires_ts": expires}, default=str),
                   ex=ttl_s)
        self.r.zadd(self.approvals_index, {signal_id: expires})

    def take_approval(self, signal_id: str) -> dict | None:
        """Atomically claim a pending approval (so dashboard + Telegram can't both approve)."""
        raw = self.r.getdel(self.approval_prefix + signal_id)
        self.r.zrem(self.approvals_index, signal_id)
        return json.loads(raw) if raw else None

    def pending_approvals(self) -> list[dict]:
        """Approvals still inside their window. Expired ids are left in the index for expired_approval_ids(),
        the only remover, so the bot can mark their signals expired whoever polls first."""
        out = []
        for sid in self.r.zrangebyscore(self.approvals_index, time.time(), "+inf"):
            raw = self.r.get(self.approval_prefix + sid)
            if raw:
                out.append(json.loads(raw))
        return out

    def clear_approvals(self) -> list[str]:
        """Drop every pending approval (bot start-up: approvals from a previous session must never execute)."""
        ids = list(self.r.zrange(self.approvals_index, 0, -1))
        for sid in ids:
            self.r.delete(self.approval_prefix + sid)
        self.r.delete(self.approvals_index)
        return ids

    def expired_approval_ids(self) -> list[str]:
        """Signal ids whose approval window has passed (caller marks them expired)."""
        ids = self.r.zrangebyscore(self.approvals_index, 0, time.time())
        if ids:
            self.r.zrem(self.approvals_index, *ids)
        return list(ids)

    # ------------------------------------------------------------------ pending confirms (FR-54)

    def confirm_key(self, token: str) -> str:
        return f"{self.namespace}:confirm:{token}"

    def put_confirm(self, token: str, payload: dict, ttl_s: int) -> None:
        """Park an action that waits for a Confirm button. It expires by itself after `ttl_s`."""
        self.r.set(self.confirm_key(token), json.dumps({**payload, "expires_ts": time.time() + ttl_s}, default=str),
                   ex=ttl_s)

    def peek_confirm(self, token: str) -> dict | None:
        """A parked action without claiming it (who asked for it), None when it is gone."""
        raw = self.r.get(self.confirm_key(token))
        return json.loads(raw) if raw else None

    def take_confirm(self, token: str) -> dict | None:
        """Atomically claim a parked action: a second tap, or a tap after the expiry, gets None."""
        raw = self.r.getdel(self.confirm_key(token))
        if not raw:
            return None
        payload = json.loads(raw)
        return payload if float(payload.get("expires_ts", 0)) > time.time() else None

    # ------------------------------------------------------------------ closes the bot sent itself (FR-57)

    @property
    def closes_key(self) -> str:
        return f"{self.namespace}:closes"

    def remember_close(self, ticket: int, reason: str, requested: float | None = None) -> None:
        """Why the bot closed a position (time, stale, stop, close_all) and the price it asked for, kept until the
        close is journalled: a restart in between used to lose it and record the broker's bare "expert"."""
        self.r.hset(self.closes_key, str(ticket), json.dumps({"reason": reason, "requested": requested}))
        self.r.expire(self.closes_key, 7 * 86400)

    def remembered_closes(self) -> dict[int, dict]:
        return {int(k): json.loads(v) for k, v in (self.r.hgetall(self.closes_key) or {}).items()}

    def forget_close(self, ticket: int) -> None:
        self.r.hdel(self.closes_key, str(ticket))

    # ------------------------------------------------------------------ assistant usage per day (FR-56)

    def usage_key(self, day: str) -> str:
        return f"{self.namespace}:assistant:usage:{day}"

    def add_usage(self, day: str, prompt_tokens: int = 0, completion_tokens: int = 0, cost: float = 0.0) -> None:
        """Count one model answer on `day` (YYYYMMDD, UTC): calls, tokens and the cost in USD when it is given."""
        key = self.usage_key(day)
        pipe = self.r.pipeline()
        pipe.hincrby(key, "calls", 1)
        pipe.hincrby(key, "prompt_tokens", int(prompt_tokens or 0))
        pipe.hincrby(key, "completion_tokens", int(completion_tokens or 0))
        pipe.hincrbyfloat(key, "cost", float(cost or 0.0))
        pipe.expire(key, 40 * 86400)
        pipe.execute()

    def usage(self, day: str) -> dict:
        raw = self.r.hgetall(self.usage_key(day)) or {}
        return {"calls": int(raw.get("calls", 0)), "prompt_tokens": int(raw.get("prompt_tokens", 0)),
                "completion_tokens": int(raw.get("completion_tokens", 0)), "cost": float(raw.get("cost", 0.0))}

    # ------------------------------------------------------------------ setups from an analysis (FR-55)

    def setup_key(self, setup_id: str) -> str:
        return f"{self.namespace}:setup:{setup_id}"

    def put_setup(self, setup_id: str, payload: dict, ttl_s: int) -> None:
        """Keep the exact setup an analysis showed (side, entry, SL, TP, candle) so "Take" trades that one."""
        self.r.set(self.setup_key(setup_id), json.dumps({**payload, "expires_ts": time.time() + ttl_s}, default=str),
                   ex=ttl_s)

    def peek_setup(self, setup_id: str) -> dict | None:
        raw = self.r.get(self.setup_key(setup_id))
        return json.loads(raw) if raw else None

    def take_setup(self, setup_id: str) -> dict | None:
        """Atomically claim a setup: a second Take, or one after the expiry, gets None."""
        raw = self.r.getdel(self.setup_key(setup_id)) if setup_id else None
        if not raw:
            return None
        payload = json.loads(raw)
        return payload if float(payload.get("expires_ts", 0)) > time.time() else None

    def claim_setup_candle(self, key: str, ttl_s: int) -> bool:
        """True for the first claim of one strategy's setup on one candle (two analyses of the same candle give
        two ids for the same trade: only one may be taken)."""
        return bool(self.r.set(f"{self.namespace}:setup_done:{key}", "1", nx=True, ex=max(1, int(ttl_s))))

    def release_setup_candle(self, key: str) -> None:
        self.r.delete(f"{self.namespace}:setup_done:{key}")

    # ------------------------------------------------------------------ events / commands

    def publish_event(self, type_: EventType, data: dict | None = None) -> None:
        raw = json.dumps({"type": type_.value, "ts": time.time(), "data": data or {}}, default=str)
        self.r.publish(self.event_channel, raw)
        if type_ is not EventType.STATE:  # the 1 s state pulse is for live views only
            self.r.xadd(self.event_stream, {"data": raw}, maxlen=EVENT_STREAM_MAXLEN, approximate=True)

    def events_cursor_key(self, consumer: str) -> str:
        return f"{self.event_stream}:cursor:{consumer}"

    def events_cursor(self, consumer: str) -> str:
        """A consumer's last handled event id. First use starts at the current end (no replay of old events)."""
        key = self.events_cursor_key(consumer)
        cur = self.r.get(key)
        if cur:
            return cur
        last = self.r.xrevrange(self.event_stream, count=1)
        cur = last[0][0] if last else "0-0"
        self.r.set(key, cur)
        return cur

    def read_events(self, consumer: str, count: int = 50, block_ms: int | None = None) -> list[tuple[str, dict]]:
        """Events after the consumer's cursor, oldest first. The cursor is NOT advanced: the consumer calls
        set_events_cursor after handling each one (at-least-once)."""
        res = self.r.xread({self.event_stream: self.events_cursor(consumer)}, count=count, block=block_ms)
        out = []
        for _stream, entries in res or []:
            for entry_id, fields in entries:
                try:
                    out.append((entry_id, json.loads(fields["data"])))
                except (KeyError, ValueError):
                    out.append((entry_id, {}))
        return out

    def set_events_cursor(self, consumer: str, entry_id: str) -> None:
        self.r.set(self.events_cursor_key(consumer), entry_id)

    def subscribe_commands(self) -> redis.client.PubSub:
        ps = self.r.pubsub(ignore_subscribe_messages=True)
        ps.subscribe(self.cmd_channel)
        return ps

    @staticmethod
    def poll_commands(ps: redis.client.PubSub, max_n: int = 50) -> list[Command]:
        out = []
        for _ in range(max_n):
            msg = ps.get_message(timeout=0)
            if msg is None:
                break
            if msg.get("type") == "message":
                try:
                    out.append(Command.from_json(msg["data"]))
                except (ValueError, KeyError):
                    continue
        return out

    def ack_key(self, command_id: str) -> str:
        return f"{self.ack_channel}:{command_id}"

    def ack(self, ack: Ack) -> None:
        raw = json.dumps(asdict(ack), default=str)
        self.r.set(self.ack_key(ack.id), raw, ex=ACK_TTL_S)
        self.r.publish(self.ack_channel, raw)

    def late_ack(self, command_id: str) -> Ack | None:
        """The bot's ack of a command whose sender timed out (kept ACK_TTL_S), else None."""
        raw = self.r.get(self.ack_key(command_id))
        return Ack(**json.loads(raw)) if raw else None

    def send_command(self, cmd: Command, timeout: float = 5.0) -> Ack | None:
        """Publish a command and wait for the bot's ack (None on timeout)."""
        ps = self.r.pubsub(ignore_subscribe_messages=True)
        ps.subscribe(self.ack_channel)
        try:
            self.r.publish(self.cmd_channel, cmd.to_json())
            deadline = time.time() + timeout
            while time.time() < deadline:
                msg = ps.get_message(timeout=0.1)
                if msg and msg.get("type") == "message":
                    d = json.loads(msg["data"])
                    if d.get("id") == cmd.id:
                        return Ack(**d)
            return self.late_ack(cmd.id)  # answered just as the wait ended
        finally:
            ps.close()

    # ------------------------------------------------------------------ published signal feed (multi-account)

    def publish_signal(self, payload: dict) -> str:
        """Append a central signal to the global feed; returns its stream id."""
        return self.r.xadd(FEED_STREAM, {"data": json.dumps(payload, default=str)}, maxlen=FEED_MAXLEN,
                           approximate=True)

    def feed_cursor(self) -> str:
        """This namespace's last-read feed id. First use starts at the current end, so a new executor never
        replays signals published before it existed."""
        cur = self.r.get(self.feed_cursor_key)
        if cur:
            return cur
        last = self.r.xrevrange(FEED_STREAM, count=1)
        cur = last[0][0] if last else "0-0"
        self.r.set(self.feed_cursor_key, cur)
        return cur

    def read_feed(self, count: int = 50) -> list[tuple[str, dict]]:
        """Signals published after this namespace's cursor, oldest first; advances the cursor."""
        res = self.r.xread({FEED_STREAM: self.feed_cursor()}, count=count)
        out = []
        for _stream, entries in res or []:
            for entry_id, fields in entries:
                try:
                    out.append((entry_id, json.loads(fields["data"])))
                except (KeyError, ValueError):
                    continue
                self.r.set(self.feed_cursor_key, entry_id)
        return out
