"""Redis live state and the command/event bus (FR-15).

- keys: mode (written only by the bot), heartbeat (FR-7), state snapshot, per-strategy/symbol switches,
  pending approvals (TTL = approval timeout);
- channels: commands (API/Telegram -> bot), acks (bot -> sender), events (bot -> dashboard/Telegram).

Commands are fire-and-forget pub/sub on purpose: a command sent while the bot is down is lost, so a
restarted bot can never pick up a stale "auto" and must boot in Off.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

import redis

from bot.domain import Mode

MODE_KEY = "bot:mode"
HEARTBEAT_KEY = "bot:heartbeat"
STATE_KEY = "bot:state"
SWITCHES_KEY = "bot:switches"
APPROVAL_PREFIX = "bot:approval:"
APPROVALS_INDEX = "bot:approvals"
CMD_CHANNEL = "bot:commands"
ACK_CHANNEL = "bot:acks"
EVENT_CHANNEL = "bot:events"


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


class Bus:
    def __init__(self, r: redis.Redis):
        self.r = r

    @classmethod
    def from_url(cls, url: str) -> Bus:
        return cls(redis.Redis.from_url(url, decode_responses=True))

    def ping(self) -> bool:
        try:
            return bool(self.r.ping())
        except redis.RedisError:
            return False

    # ------------------------------------------------------------------ heartbeat / mode / state

    def beat(self, **payload: Any) -> None:
        self.r.set(HEARTBEAT_KEY, json.dumps({"ts": time.time(), **payload}))

    def heartbeat(self) -> dict | None:
        raw = self.r.get(HEARTBEAT_KEY)
        return json.loads(raw) if raw else None

    def heartbeat_age(self, now: float | None = None) -> float | None:
        hb = self.heartbeat()
        return None if hb is None else (now or time.time()) - hb["ts"]

    def bot_online(self, stale_s: float) -> bool:
        age = self.heartbeat_age()
        return age is not None and age <= stale_s

    def write_mode(self, mode: Mode) -> None:
        self.r.set(MODE_KEY, mode.value)

    def read_mode(self) -> Mode:
        raw = self.r.get(MODE_KEY)
        return Mode(raw) if raw else Mode.OFF

    def write_state(self, state: dict) -> None:
        self.r.set(STATE_KEY, json.dumps(state, default=str))

    def read_state(self) -> dict | None:
        raw = self.r.get(STATE_KEY)
        return json.loads(raw) if raw else None

    # ------------------------------------------------------------------ switches (FR: per-strategy/symbol)

    def switches(self) -> dict[str, bool]:
        return {k: v == "1" for k, v in self.r.hgetall(SWITCHES_KEY).items()}

    def set_switch(self, strategy: str, symbol: str | None, enabled: bool) -> None:
        self.r.hset(SWITCHES_KEY, switch_key(strategy, symbol), "1" if enabled else "0")

    def is_enabled(self, strategy: str, symbol: str) -> bool:
        sw = self.switches()
        return sw.get(strategy, True) and sw.get(switch_key(strategy, symbol), True)

    # ------------------------------------------------------------------ approvals

    def put_approval(self, signal_id: str, payload: dict, ttl_s: int) -> None:
        expires = time.time() + ttl_s
        self.r.set(APPROVAL_PREFIX + signal_id, json.dumps({**payload, "expires_ts": expires}, default=str), ex=ttl_s)
        self.r.zadd(APPROVALS_INDEX, {signal_id: expires})

    def take_approval(self, signal_id: str) -> dict | None:
        """Atomically claim a pending approval (so dashboard + Telegram can't both approve)."""
        raw = self.r.getdel(APPROVAL_PREFIX + signal_id)
        self.r.zrem(APPROVALS_INDEX, signal_id)
        return json.loads(raw) if raw else None

    def pending_approvals(self) -> list[dict]:
        """Approvals still inside their window. Expired ids are left in the index for expired_approval_ids(),
        the only remover, so the bot can mark their signals expired whoever polls first."""
        out = []
        for sid in self.r.zrangebyscore(APPROVALS_INDEX, time.time(), "+inf"):
            raw = self.r.get(APPROVAL_PREFIX + sid)
            if raw:
                out.append(json.loads(raw))
        return out

    def clear_approvals(self) -> list[str]:
        """Drop every pending approval (bot start-up: approvals from a previous session must never execute)."""
        ids = list(self.r.zrange(APPROVALS_INDEX, 0, -1))
        for sid in ids:
            self.r.delete(APPROVAL_PREFIX + sid)
        self.r.delete(APPROVALS_INDEX)
        return ids

    def expired_approval_ids(self) -> list[str]:
        """Signal ids whose approval window has passed (caller marks them expired)."""
        ids = self.r.zrangebyscore(APPROVALS_INDEX, 0, time.time())
        if ids:
            self.r.zrem(APPROVALS_INDEX, *ids)
        return list(ids)

    # ------------------------------------------------------------------ events / commands

    def publish_event(self, type_: EventType, data: dict | None = None) -> None:
        self.r.publish(EVENT_CHANNEL, json.dumps({"type": type_.value, "ts": time.time(), "data": data or {}},
                                                 default=str))

    def subscribe_commands(self) -> redis.client.PubSub:
        ps = self.r.pubsub(ignore_subscribe_messages=True)
        ps.subscribe(CMD_CHANNEL)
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

    def ack(self, ack: Ack) -> None:
        self.r.publish(ACK_CHANNEL, json.dumps(asdict(ack), default=str))

    def send_command(self, cmd: Command, timeout: float = 5.0) -> Ack | None:
        """Publish a command and wait for the bot's ack (None on timeout)."""
        ps = self.r.pubsub(ignore_subscribe_messages=True)
        ps.subscribe(ACK_CHANNEL)
        try:
            self.r.publish(CMD_CHANNEL, cmd.to_json())
            deadline = time.time() + timeout
            while time.time() < deadline:
                msg = ps.get_message(timeout=0.1)
                if msg and msg.get("type") == "message":
                    d = json.loads(msg["data"])
                    if d.get("id") == cmd.id:
                        return Ack(**d)
            return None
        finally:
            ps.close()
